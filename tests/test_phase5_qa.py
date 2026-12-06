"""Phase 5 QA tests: Full RBAC authorization matrix, statutory 75% attendance math, & DPDP legal pages."""
import os
import sys
import unittest
from datetime import date, timedelta

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), '..')))

from flask_bcrypt import Bcrypt

from app import create_app
from models import AttendanceRecord, Course, Department, Institution, Subject, User, db
from services.compliance_exports import compute_student_attendance_stats


class Phase5QATestCase(unittest.TestCase):
    def setUp(self):
        self.app = create_app({
            'TESTING': True,
            'SQLALCHEMY_DATABASE_URI': 'sqlite:///:memory:',
            'ACCESS_GATE_ENABLED': False,
            'WTF_CSRF_ENABLED': False,
            'RATELIMIT_ENABLED': False,
            'AUTO_SEED': False,
            'AUTO_CREATE_TABLES': True,
            'SECRET_KEY': 'test-phase5-secret-key-for-unit-tests-only-777777',
        })
        self.bcrypt = Bcrypt(self.app)
        self.ctx = self.app.app_context()
        self.ctx.push()
        db.create_all()

        inst = Institution(name='QA College', code='QAC', domain='qa.edu.in')
        dept = Department(name='Computer Science', code='CSE')
        course = Course(name='BCA', code='UCA', department='Computer Science')
        db.session.add_all([inst, dept, course])
        db.session.flush()

        pw = self.bcrypt.generate_password_hash('StrongPass2026!').decode('utf-8')
        self.users = {
            'student': User(name='QA Student', email='stu@qa.edu.in', registration_id='QAC26UCA001', password=pw, role='student', department='Computer Science', course_code='UCA', semester=1, status='active'),
            'faculty': User(name='QA Faculty', email='fac@qa.edu.in', employee_id='QAC26FAC001', password=pw, role='faculty', department='Computer Science', status='active'),
            'hod': User(name='QA HOD', email='hod@qa.edu.in', employee_id='QAC26HOD001', password=pw, role='hod', department='Computer Science', status='active'),
            'super_admin': User(name='QA Admin', email='admin@qa.edu.in', password=pw, role='super_admin', department='Administration', status='active'),
            'platform_admin': User(name='QA Master', email='master@kalpkrafts.com', password=pw, role='platform_admin', department='Platform Ops', status='active'),
        }
        db.session.add_all(self.users.values())
        db.session.flush()

        self.subject = Subject(name='Algorithms', code='CS301', course_id=course.id, faculty_id=self.users['faculty'].id, semester=1)
        db.session.add(self.subject)
        db.session.commit()

    def tearDown(self):
        db.session.remove()
        db.drop_all()
        self.ctx.pop()

    def _client_for(self, role_key=None):
        from flask import g
        g.pop('_login_user', None)
        g.pop('csrf_token', None)
        client = self.app.test_client()
        if role_key:
            with client.session_transaction() as sess:
                sess['_user_id'] = str(self.users[role_key].id)
                sess['_fresh'] = True
        return client

    def test_rbac_authorization_matrix_blocks_cross_role_access(self):
        # 1. Anonymous visitor is redirected from every protected portal
        anon = self._client_for(None)
        for path in (
            '/student/dashboard',
            '/faculty/dashboard',
            '/hod/dashboard',
            '/super_admin/dashboard',
            '/super_admin/students',
            '/super_admin/compliance',
            '/super_admin/audit-logs',
            '/platform/dashboard',
        ):
            r = anon.get(path, follow_redirects=False)
            self.assertEqual(r.status_code, 302, f'Anonymous should be blocked from {path}')

        # 2. Student cannot access Faculty, HOD, Super Admin, or Platform Admin portals
        stu = self._client_for('student')
        self.assertEqual(stu.get('/student/dashboard').status_code, 200)
        for forbidden in (
            '/faculty/dashboard',
            '/faculty/attendance',
            '/hod/dashboard',
            '/super_admin/dashboard',
            '/super_admin/students',
            '/super_admin/faculty',
            '/super_admin/compliance',
            '/super_admin/audit-logs',
            '/platform/dashboard',
        ):
            r = stu.get(forbidden, follow_redirects=False)
            self.assertIn(r.status_code, (302, 403), f'Student should be blocked from {forbidden}')

        # 3. Faculty cannot access HOD, Super Admin, or Platform Admin portals
        fac = self._client_for('faculty')
        self.assertEqual(fac.get('/faculty/dashboard').status_code, 200)
        for forbidden in ('/hod/dashboard', '/super_admin/dashboard', '/super_admin/students', '/platform/dashboard'):
            r = fac.get(forbidden, follow_redirects=False)
            self.assertIn(r.status_code, (302, 403), f'Faculty should be blocked from {forbidden}')

        # 4. HOD cannot access Super Admin or Platform Admin portals
        hod = self._client_for('hod')
        self.assertEqual(hod.get('/hod/dashboard').status_code, 200)
        for forbidden in ('/super_admin/dashboard', '/super_admin/compliance', '/platform/dashboard'):
            r = hod.get(forbidden, follow_redirects=False)
            self.assertIn(r.status_code, (302, 403), f'HOD should be blocked from {forbidden}')

        # 5. Institutional Super Admin can access Super Admin pages, NOT Platform Master Console
        sa = self._client_for('super_admin')
        self.assertEqual(sa.get('/super_admin/dashboard').status_code, 200)
        self.assertEqual(sa.get('/super_admin/compliance').status_code, 200)
        self.assertIn(sa.get('/platform/dashboard', follow_redirects=False).status_code, (302, 403))

        # 6. Platform Admin can access Platform Console, NOT institutional portals
        pa = self._client_for('platform_admin')
        self.assertEqual(pa.get('/platform/dashboard').status_code, 200)
        for forbidden in ('/super_admin/dashboard', '/hod/dashboard', '/faculty/dashboard'):
            r = pa.get(forbidden, follow_redirects=False)
            self.assertIn(r.status_code, (302, 403), f'Platform Admin should be isolated from {forbidden}')

    def test_statutory_75_percent_attendance_and_deficit_recovery_math(self):
        stu = self.users['student']
        stu.attendance_percentage = None
        db.session.commit()

        # 0 records + None aggregate -> pct None, deficit 0
        st0 = compute_student_attendance_stats(stu)
        self.assertIsNone(st0['pct'])
        self.assertEqual(st0['deficit_classes'], 0)

        cases = [
            # (present, late, absent, expected_pct, expected_deficit)
            (3, 0, 1, 75.0, 0),    # Exact 75% -> 0 needed
            (2, 1, 1, 75.0, 0),    # Late counts as attended -> 3/4 = 75%
            (2, 0, 2, 50.0, 4),    # 2/4 -> (2+4)/(4+4) = 6/8 = 75%
            (7, 0, 3, 70.0, 2),    # 7/10 -> (7+2)/(10+2) = 9/12 = 75%
            (29, 0, 11, 72.5, 4),  # 29/40 -> (29+4)/(40+4) = 33/44 = 75%
        ]
        for present, late, absent, exp_pct, exp_def in cases:
            AttendanceRecord.query.filter_by(student_id=stu.id).delete()
            statuses = (['present'] * present) + (['late'] * late) + (['absent'] * absent)
            for idx, st_val in enumerate(statuses):
                db.session.add(AttendanceRecord(
                    student_id=stu.id,
                    subject_id=self.subject.id,
                    date=date.today() - timedelta(days=idx),
                    status=st_val,
                ))
            db.session.commit()

            stats = compute_student_attendance_stats(stu)
            self.assertEqual(stats['pct'], exp_pct, f'Failed pct for {present}/{late}/{absent}')
            self.assertEqual(stats['deficit_classes'], exp_def, f'Failed deficit for {present}/{late}/{absent}')
            # Verify mathematical invariant: attending `deficit` consecutive classes reaches >= 75%
            if exp_def > 0:
                new_pct = (stats['attended'] + exp_def) / (stats['total'] + exp_def)
                self.assertGreaterEqual(new_pct, 0.75)

    def test_dpdp_legal_pages_and_homepage_compliance_accuracy(self):
        client = self._client_for(None)

        r_priv = client.get('/privacy')
        self.assertEqual(r_priv.status_code, 200)
        h_priv = r_priv.get_data(as_text=True)
        self.assertIn('DPDP Act', h_priv)
        self.assertIn('grievance@kalpkrafts.com', h_priv)

        r_terms = client.get('/terms')
        self.assertEqual(r_terms.status_code, 200)
        h_terms = r_terms.get_data(as_text=True)
        self.assertIn('Terms of Institutional Service', h_terms)

        r_home = client.get('/')
        self.assertEqual(r_home.status_code, 200)
        h_home = r_home.get_data(as_text=True)
        self.assertIn('href="/privacy"', h_home)
        self.assertIn('href="/terms"', h_home)
        self.assertNotIn('SOC-2', h_home)
        self.assertIn('DPDP Act (2023)', h_home)

        r_login = client.get('/login')
        self.assertEqual(r_login.status_code, 200)
        h_login = r_login.get_data(as_text=True)
        self.assertIn('href="/terms"', h_login)
        self.assertIn('href="/privacy"', h_login)


if __name__ == '__main__':
    unittest.main()
