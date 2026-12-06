"""Comprehensive P0 security & authentication hardening tests."""
import io
import os
import re
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), '..')))

from flask_bcrypt import Bcrypt
from app import create_app
from models import Assignment, AssignmentSubmission, Course, Department, Module, Subject, User, db
from routes.auth import _generate_reset_token


class SecurityP0TestCase(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.mkdtemp(prefix='pragati_sec_test_')
        self.app = create_app({
            'TESTING': True,
            'SQLALCHEMY_DATABASE_URI': 'sqlite:///:memory:',
            'ACCESS_GATE_ENABLED': False,
            'WTF_CSRF_ENABLED': True,
            'RATELIMIT_ENABLED': False,
            'DEMO_AUTOFILL_ENABLED': False,
            'PUBLIC_REGISTRATION_ENABLED': False,
            'UPLOAD_FOLDER': self.tmpdir,
            'SECRET_KEY': 'test-super-secret-key-for-unit-tests-only-123456',
        })
        self.bcrypt = Bcrypt(self.app)
        self.ctx = self.app.app_context()
        self.ctx.push()
        db.create_all()

        self.dept = Department(name='Computer Science', code='CSE')
        self.course = Course(name='BCA', code='UCA', department='Computer Science')
        self.admin = User(
            name='Campus Admin',
            email='admin@college.edu',
            password=self.bcrypt.generate_password_hash('AdminRealPass99!').decode('utf-8'),
            role='super_admin',
            department='Administration',
            status='active',
        )
        self.faculty = User(
            name='Dr. Faculty',
            email='fac@college.edu',
            employee_id='NU26FAC001',
            password=self.bcrypt.generate_password_hash('FacRealPass88!').decode('utf-8'),
            role='faculty',
            department='Computer Science',
            status='active',
        )
        self.student_a = User(
            name='Alice Student',
            email='alice@college.edu',
            registration_id='NU26UCA001',
            password=self.bcrypt.generate_password_hash('AlicePass77!').decode('utf-8'),
            role='student',
            department='Computer Science',
            status='active',
        )
        self.student_b = User(
            name='Bob Student',
            email='bob@college.edu',
            registration_id='NU26UCA002',
            password=self.bcrypt.generate_password_hash('BobPass66!').decode('utf-8'),
            role='student',
            department='Computer Science',
            status='active',
            must_change_password=True,
        )
        db.session.add_all([self.dept, self.course, self.admin, self.faculty, self.student_a, self.student_b])
        db.session.commit()
        self.client = self.app.test_client()

    def tearDown(self):
        db.session.remove()
        db.drop_all()
        self.ctx.pop()

    def _get_csrf(self, url='/login'):
        res = self.client.get(url)
        html = res.get_data(as_text=True)
        m = re.search(r'name="csrf_token"\s+value="([^"]+)"', html) or re.search(r'name="csrf-token"\s+content="([^"]+)"', html)
        self.assertIsNotNone(m, f'CSRF token not found on {url}')
        return m.group(1)

    def test_production_startup_rejects_weak_secrets(self):
        with self.assertRaises(RuntimeError):
            create_app({
                'IS_PRODUCTION': True,
                'TESTING': False,
                'SQLALCHEMY_DATABASE_URI': 'sqlite:///:memory:',
                'SECRET_KEY': 'dev-secret',
            })

    def test_security_headers_and_no_demo_autofill_in_login(self):
        res = self.client.get('/login')
        self.assertEqual(res.status_code, 200)
        self.assertIn('Content-Security-Policy', res.headers)
        self.assertEqual(res.headers.get('X-Content-Type-Options'), 'nosniff')
        html = res.get_data(as_text=True)
        self.assertNotIn('password123', html)
        self.assertNotIn('Continue with Google (Demo)', html)

    def test_csrf_blocks_unprotected_post_and_allows_valid_token(self):
        # Missing CSRF token -> rejected
        res_bad = self.client.post(
            '/login',
            data={'campus_id': 'admin@college.edu', 'password': 'AdminRealPass99!'},
            headers={'X-Requested-With': 'XMLHttpRequest'},
        )
        self.assertEqual(res_bad.status_code, 400)

        # Valid CSRF token -> succeeds
        token = self._get_csrf('/login')
        res_ok = self.client.post(
            '/login',
            data={'csrf_token': token, 'campus_id': 'admin@college.edu', 'password': 'AdminRealPass99!'},
            follow_redirects=False,
        )
        self.assertEqual(res_ok.status_code, 302)
        self.assertIn('/super_admin/dashboard', res_ok.location)

    def test_demo_password_backdoor_and_alias_fallbacks_removed(self):
        token = self._get_csrf('/login')

        # admin123 / password123 must NEVER unlock an account with a real password
        for fake_pw in ('admin123', 'password123'):
            res = self.client.post('/login', data={
                'csrf_token': token,
                'campus_id': 'admin@college.edu',
                'password': fake_pw,
            })
            self.assertEqual(res.status_code, 401)

        # Demo aliases ('admin', 'student') must NOT match
        res_alias = self.client.post('/login', data={
            'csrf_token': token,
            'campus_id': 'admin',
            'password': 'AdminRealPass99!',
        })
        self.assertEqual(res_alias.status_code, 401)

        # Exact registration_id with exact password works
        res_id = self.client.post('/login', data={
            'csrf_token': token,
            'campus_id': 'NU26UCA001',
            'password': 'AlicePass77!',
        })
        self.assertEqual(res_id.status_code, 302)
        self.assertIn('/student/dashboard', res_id.location)

    def test_public_registration_disabled_and_no_role_escalation(self):
        token = self._get_csrf('/login')
        res = self.client.post('/register', data={
            'csrf_token': token,
            'name': 'Attacker',
            'email': 'evil@college.edu',
            'password': 'StrongPassword99',
            'role': 'hod',
        })
        self.assertEqual(res.status_code, 302)
        self.assertIsNone(User.query.filter_by(email='evil@college.edu').first())

        # Even if explicitly enabled, role is strictly forced to student
        self.app.config['PUBLIC_REGISTRATION_ENABLED'] = True
        res2 = self.client.post('/register', data={
            'csrf_token': token,
            'name': 'New Student',
            'email': 'newstud@college.edu',
            'password': 'StrongPassword99',
            'role': 'hod',
        })
        self.assertEqual(res2.status_code, 302)
        created = User.query.filter_by(email='newstud@college.edu').first()
        self.assertIsNotNone(created)
        self.assertEqual(created.role, 'student')

    def test_forced_first_login_password_change(self):
        token = self._get_csrf('/login')
        res = self.client.post('/login', data={
            'csrf_token': token,
            'campus_id': 'bob@college.edu',
            'password': 'BobPass66!',
        })
        self.assertEqual(res.status_code, 302)
        self.assertIn('/change-password', res.location)

        # Guard blocks dashboard until password is changed
        res_dash = self.client.get('/student/dashboard')
        self.assertEqual(res_dash.status_code, 302)
        self.assertIn('/change-password', res_dash.location)

        # Weak default password rejected
        cp_token = self._get_csrf('/change-password')
        res_weak = self.client.post('/change-password', data={
            'csrf_token': cp_token,
            'current_password': 'BobPass66!',
            'new_password': 'password123',
            'confirm_password': 'password123',
        })
        self.assertEqual(res_weak.status_code, 400)

        # Strong personal password succeeds and unlocks dashboard
        res_ok = self.client.post('/change-password', data={
            'csrf_token': cp_token,
            'current_password': 'BobPass66!',
            'new_password': 'BobNewSecure2026',
            'confirm_password': 'BobNewSecure2026',
        })
        self.assertEqual(res_ok.status_code, 302)
        self.assertIn('/student/dashboard', res_ok.location)
        refreshed = db.session.get(User, self.student_b.id)
        self.assertFalse(refreshed.must_change_password)

    def test_password_reset_token_is_single_use(self):
        reset_token = _generate_reset_token(self.student_a)
        csrf_tok = self._get_csrf(f'/reset-password/{reset_token}')

        res = self.client.post(f'/reset-password/{reset_token}', data={
            'csrf_token': csrf_tok,
            'new_password': 'AliceReset2026!',
            'confirm_password': 'AliceReset2026!',
        })
        self.assertEqual(res.status_code, 302)
        self.assertIn('/login', res.location)

        # Reusing the same token must now fail (password hash changed)
        res_reuse = self.client.get(f'/reset-password/{reset_token}')
        self.assertEqual(res_reuse.status_code, 302)
        self.assertIn('/forgot-password', res_reuse.location)

    def test_file_upload_magic_bytes_and_download_authorization(self):
        from datetime import date, timedelta
        subj = Subject(name='AI', code='AI101', course_id=self.course.id, faculty_id=self.faculty.id)
        db.session.add(subj)
        db.session.flush()
        mod = Module(subject_id=subj.id, title='Unit 1')
        db.session.add(mod)
        db.session.flush()
        asg = Assignment(module_id=mod.id, title='HW1', due_date=date.today() + timedelta(days=3))
        db.session.add(asg)
        db.session.commit()

        # Log in as Alice
        token = self._get_csrf('/login')
        self.client.post('/login', data={
            'csrf_token': token,
            'campus_id': 'alice@college.edu',
            'password': 'AlicePass77!',
        })

        # 1. Spoofed HTML disguised as .pdf must be rejected
        csrf_tok = self._get_csrf(f'/student/module/{mod.id}')
        spoofed = io.BytesIO(b'<script>alert(1)</script>')
        self.client.post(
            f'/student/module/{mod.id}',
            data={
                'csrf_token': csrf_tok,
                'action': 'submit_assignment',
                'assignment_id': str(asg.id),
                'submission_text': 'spoof test',
                'file': (spoofed, 'malicious.pdf'),
            },
            content_type='multipart/form-data',
        )
        self.assertIsNone(AssignmentSubmission.query.filter_by(student_id=self.student_a.id).first())

        # 2. Valid PDF succeeds and is saved outside static/
        valid_pdf = io.BytesIO(b'%PDF-1.4\n%Valid test PDF content')
        self.client.post(
            f'/student/module/{mod.id}',
            data={
                'csrf_token': csrf_tok,
                'action': 'submit_assignment',
                'assignment_id': str(asg.id),
                'submission_text': 'real pdf',
                'file': (valid_pdf, 'homework.pdf'),
            },
            content_type='multipart/form-data',
        )
        sub = AssignmentSubmission.query.filter_by(student_id=self.student_a.id).first()
        self.assertIsNotNone(sub)
        self.assertTrue(sub.file_path.startswith('/files/submissions/'))

        # Alice can download her own submission
        r_owner = self.client.get(sub.file_path)
        self.assertEqual(r_owner.status_code, 200)
        self.assertEqual(r_owner.headers.get('X-Content-Type-Options'), 'nosniff')
        r_owner.close()

        # Bob (another student) gets 403 Forbidden!
        self.student_b.must_change_password = False
        db.session.commit()
        self.client.get('/logout')
        tok2 = self._get_csrf('/login')
        self.client.post('/login', data={
            'csrf_token': tok2,
            'campus_id': 'bob@college.edu',
            'password': 'BobPass66!',
        })
        r_other = self.client.get(sub.file_path)
        self.assertEqual(r_other.status_code, 403)

        # Faculty gets 200 OK
        self.client.get('/logout')
        tok3 = self._get_csrf('/login')
        self.client.post('/login', data={
            'csrf_token': tok3,
            'campus_id': 'fac@college.edu',
            'password': 'FacRealPass88!',
        })
        r_fac = self.client.get(sub.file_path)
        self.assertEqual(r_fac.status_code, 200)
        r_fac.close()


if __name__ == '__main__':
    unittest.main()
