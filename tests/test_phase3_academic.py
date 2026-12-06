"""Phase 3 tests: Auto-enrollment, bulk promotion/graduation, faculty edit, AcademicTerm, AuditLog, & NAAC/Compliance exports."""
import io
import os
import pathlib
import sys
import unittest
from datetime import date, timedelta

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), '..')))

from flask_bcrypt import Bcrypt
from openpyxl import load_workbook

from app import create_app
from models import (
    AcademicTerm,
    AttendanceRecord,
    AuditLog,
    Course,
    Department,
    Enrollment,
    Exam,
    ExamResult,
    Institution,
    Notification,
    Subject,
    User,
    db,
)


class Phase3AcademicTestCase(unittest.TestCase):
    def setUp(self):
        self.app = create_app({
            'TESTING': True,
            'SQLALCHEMY_DATABASE_URI': 'sqlite:///:memory:',
            'ACCESS_GATE_ENABLED': False,
            'WTF_CSRF_ENABLED': False,
            'RATELIMIT_ENABLED': False,
            'AUTO_SEED': False,
            'AUTO_CREATE_TABLES': True,
            'SECRET_KEY': 'test-phase3-secret-key-for-unit-tests-only-555555',
        })
        self.bcrypt = Bcrypt(self.app)
        self.ctx = self.app.app_context()
        self.ctx.push()
        db.create_all()

        self.inst = Institution(name='Apex College', code='APX', domain='apex.edu.in', address='Bengaluru')
        self.dept_cs = Department(name='Computer Science', code='CSE')
        self.dept_mgt = Department(name='Management', code='MGT')
        self.course_bca = Course(name='BCA', code='UCA', department='Computer Science')
        self.admin = User(
            name='Apex Principal',
            email='principal@apex.edu.in',
            password=self.bcrypt.generate_password_hash('PrincipalPass2026!').decode('utf-8'),
            role='super_admin',
            department='Administration',
            status='active',
        )
        db.session.add_all([self.inst, self.dept_cs, self.dept_mgt, self.course_bca, self.admin])
        db.session.flush()

        self.sub_sem1 = Subject(name='Programming Basics', code='CS101', course_id=self.course_bca.id, semester=1)
        self.sub_sem2 = Subject(name='Data Structures', code='CS201', course_id=self.course_bca.id, semester=2)
        db.session.add_all([self.sub_sem1, self.sub_sem2])
        db.session.commit()

        self.client = self.app.test_client()
        with self.client.session_transaction() as sess:
            sess['_user_id'] = str(self.admin.id)
            sess['_fresh'] = True

    def tearDown(self):
        db.session.remove()
        db.drop_all()
        self.ctx.pop()

    def test_single_enrollment_auto_enrolls_subjects_and_logs_audit(self):
        res = self.client.post('/super_admin/students', data={
            'action': 'add_student',
            'first_name': 'Kiran',
            'last_name': 'Rao',
            'department': 'Computer Science',
            'course_code': 'UCA',
            'semester': '1',
            'admission_year': '2026',
        })
        self.assertEqual(res.status_code, 302)

        stu = User.query.filter_by(name='Kiran Rao').first()
        self.assertIsNotNone(stu)
        self.assertTrue(stu.email.endswith('@apex.edu.in'))
        self.assertTrue(stu.must_change_password)

        # Auto-enrolled in Sem 1 subject (CS101), not Sem 2 (CS201)
        enrolled_ids = {e.subject_id for e in Enrollment.query.filter_by(student_id=stu.id).all()}
        self.assertEqual(enrolled_ids, {self.sub_sem1.id})

        # Audit entry recorded
        audit = AuditLog.query.filter_by(action='student.enrolled').first()
        self.assertIsNotNone(audit)
        self.assertIn('Kiran Rao', audit.summary)

    def test_bulk_promote_and_graduate_rollover(self):
        pw = self.bcrypt.generate_password_hash('password123').decode('utf-8')
        s1 = User(name='Active One', email='a1@apex.edu.in', registration_id='APX26UCA001', password=pw, role='student', department='Computer Science', course_code='UCA', semester=1, status='active')
        s2 = User(name='Suspended Two', email='s2@apex.edu.in', registration_id='APX26UCA002', password=pw, role='student', department='Computer Science', course_code='UCA', semester=1, status='suspended')
        s3 = User(name='Final Year', email='f3@apex.edu.in', registration_id='APX23UCA001', password=pw, role='student', department='Computer Science', course_code='UCA', semester=6, status='active')
        db.session.add_all([s1, s2, s3])
        db.session.commit()

        # Bulk promote Sem 1 -> Sem 2
        res_p = self.client.post('/super_admin/students', data={
            'action': 'bulk_promote',
            'from_semester': '1',
            'rollover_mode': 'promote',
            'department': 'all',
            'course_code': 'all',
        })
        self.assertEqual(res_p.status_code, 302)
        self.assertEqual(db.session.get(User, s1.id).semester, 2)
        self.assertEqual(db.session.get(User, s2.id).semester, 1)  # suspended skipped

        # Promoted student auto-enrolled in Sem 2 subject (CS201)
        s1_subs = {e.subject_id for e in Enrollment.query.filter_by(student_id=s1.id).all()}
        self.assertIn(self.sub_sem2.id, s1_subs)

        # Bulk graduate Sem 6 -> Alumni
        res_g = self.client.post('/super_admin/students', data={
            'action': 'bulk_promote',
            'from_semester': '6',
            'rollover_mode': 'graduate',
            'department': 'Computer Science',
            'course_code': 'UCA',
        })
        self.assertEqual(res_g.status_code, 302)
        self.assertEqual(db.session.get(User, s3.id).status, 'graduated')
        self.assertIsNotNone(AuditLog.query.filter_by(action='student.bulk_graduated').first())

    def test_edit_faculty_updates_role_and_department_hod_link(self):
        pw = self.bcrypt.generate_password_hash('password123').decode('utf-8')
        fac = User(
            name='Dr. Sneha', email='sneha@apex.edu.in', employee_id='APX26FAC001',
            password=pw, role='faculty', department='Computer Science',
            designation='Assistant Professor', status='active',
        )
        db.session.add(fac)
        db.session.commit()

        res = self.client.post('/super_admin/faculty', data={
            'action': 'edit_faculty',
            'faculty_id': str(fac.id),
            'name': 'Dr. Sneha Kulkarni',
            'email': 'sneha.hod@apex.edu.in',
            'role': 'hod',
            'department': 'Management',
            'designation': 'Head of Department',
            'qualifications': 'Ph.D. Management',
            'status': 'active',
        })
        self.assertEqual(res.status_code, 302)
        updated = db.session.get(User, fac.id)
        self.assertEqual(updated.role, 'hod')
        self.assertEqual(updated.department, 'Management')
        self.assertEqual(updated.qualifications, 'Ph.D. Management')
        self.assertEqual(db.session.get(Department, self.dept_mgt.id).hod_id, fac.id)
        self.assertIsNotNone(AuditLog.query.filter_by(action='faculty.updated').first())

    def test_compliance_exports_terms_alerts_and_audit_viewer(self):
        pw = self.bcrypt.generate_password_hash('password123').decode('utf-8')
        s_low = User(name='Low Att Student', email='low@apex.edu.in', registration_id='APX26UCA010', password=pw, role='student', department='Computer Science', course_code='UCA', semester=1, status='active', attendance_percentage=50.0)
        s_ok = User(name='Good Att Student', email='ok@apex.edu.in', registration_id='APX26UCA011', password=pw, role='student', department='Computer Science', course_code='UCA', semester=1, status='active', attendance_percentage=90.0, cgpa=8.9)
        db.session.add_all([s_low, s_ok])
        db.session.flush()

        # 6 present out of 10 classes = 60% -> needs 3*10 - 4*6 = 6 consecutive classes to reach 75%
        for i in range(10):
            db.session.add(AttendanceRecord(
                student_id=s_low.id,
                subject_id=self.sub_sem1.id,
                date=date.today() - timedelta(days=i),
                status='present' if i < 6 else 'absent',
            ))
        ex = Exam(title='CIA 1', subject_id=self.sub_sem1.id, date=date.today(), max_marks=50.0, type='Internal')
        db.session.add(ex)
        db.session.flush()
        db.session.add(ExamResult(exam_id=ex.id, student_id=s_ok.id, marks_obtained=45.0, grade='A+'))
        db.session.commit()

        # Create active academic term
        r_term = self.client.post('/super_admin/compliance', data={
            'action': 'create_term',
            'name': '2026-27 Odd Semester',
            'code': 'AY26-ODD',
            'start_date': '2026-08-01',
            'end_date': '2026-12-15',
            'make_active': '1',
        })
        self.assertEqual(r_term.status_code, 302)
        self.assertIsNotNone(AcademicTerm.query.filter_by(code='AY26-ODD', is_active=True).first())

        # Compliance page renders
        r_comp = self.client.get('/super_admin/compliance')
        self.assertEqual(r_comp.status_code, 200)
        self.assertIn('2026-27 Odd Semester', r_comp.get_data(as_text=True))

        # 1. Attendance shortage Excel export -> verifies exact recovery math (6 classes)
        r_short = self.client.get('/super_admin/exports/attendance-shortage')
        self.assertEqual(r_short.status_code, 200)
        wb_short = load_workbook(io.BytesIO(r_short.data))
        ws_short = wb_short.active
        self.assertEqual(ws_short['B5'].value, 'Low Att Student')
        self.assertEqual(ws_short['F5'].value, '6 / 10')
        self.assertEqual(ws_short['G5'].value, '60.0%')
        self.assertEqual(ws_short['H5'].value, 6)

        # 2. Hall ticket eligibility Excel export
        r_hall = self.client.get('/super_admin/exports/hall-ticket-eligibility')
        self.assertEqual(r_hall.status_code, 200)
        wb_hall = load_workbook(io.BytesIO(r_hall.data))
        self.assertEqual(wb_hall.sheetnames, ['Hall Ticket Eligibility', 'Department Summary'])

        # 3. CIA & GPA Excel export
        r_cia = self.client.get('/super_admin/exports/cia-grades')
        self.assertEqual(r_cia.status_code, 200)
        wb_cia = load_workbook(io.BytesIO(r_cia.data))
        self.assertEqual(wb_cia.sheetnames, ['Student CGPA Roster', 'CIA & Exam Marks'])

        # 4. NAAC 4-sheet compliance binder
        r_naac = self.client.get('/super_admin/exports/naac-pack')
        self.assertEqual(r_naac.status_code, 200)
        wb_naac = load_workbook(io.BytesIO(r_naac.data))
        self.assertEqual(wb_naac.sheetnames, ['Institutional Overview', 'Faculty Qualifications', 'Student Demographics', 'Audit Trail Extract'])

        # 5. Send <75% shortage alerts creates in-app notification for s_low only
        r_alert = self.client.post('/super_admin/compliance', data={'action': 'send_shortage_alerts'})
        self.assertEqual(r_alert.status_code, 302)
        self.assertEqual(Notification.query.filter_by(user_id=s_low.id).count(), 1)
        self.assertEqual(Notification.query.filter_by(user_id=s_ok.id).count(), 0)

        # 6. Audit logs UI & export
        r_audit = self.client.get('/super_admin/audit-logs')
        self.assertEqual(r_audit.status_code, 200)
        self.assertIn('export.naac_pack', r_audit.get_data(as_text=True))
        r_audit_xl = self.client.get('/super_admin/exports/audit-logs')
        self.assertEqual(r_audit_xl.status_code, 200)

    def test_no_mock_fees_and_no_kalpkrats_branding_typo(self):
        # Dashboard must NOT show hardcoded 1450000 mock fee fallback when FeeRecord is empty
        r_dash = self.client.get('/super_admin/dashboard')
        self.assertEqual(r_dash.status_code, 200)
        self.assertNotIn('1450000', r_dash.get_data(as_text=True))

        # Zero 'Kalpkrats' typos remaining across templates
        root = pathlib.Path(__file__).resolve().parent.parent / 'templates'
        leftovers = [str(p) for p in root.rglob('*.html') if 'kalpkrats' in p.read_text(encoding='utf-8').lower()]
        self.assertEqual(leftovers, [])


if __name__ == '__main__':
    unittest.main()
