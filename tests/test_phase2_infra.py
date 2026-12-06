"""Phase 2 tests: Platform Master Admin console, key lifecycle, S3 storage backend, CLI provisioning, & /health."""
import io
import os
import re
import sys
import tempfile
import unittest
from unittest.mock import MagicMock, patch

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), '..')))

from flask_bcrypt import Bcrypt
from app import create_app
from models import AccessRequest, Assignment, AssignmentSubmission, Course, Department, Institution, Module, Subject, User, db
from services.storage import delete_stored_file


class Phase2InfraTestCase(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.mkdtemp(prefix='pragati_p2_test_')
        self.app = create_app({
            'TESTING': True,
            'SQLALCHEMY_DATABASE_URI': 'sqlite:///:memory:',
            'ACCESS_GATE_ENABLED': True,
            'MASTER_ACTIVATION_KEY': 'PRG-TEST-MAST-2026',
            'WTF_CSRF_ENABLED': True,
            'RATELIMIT_ENABLED': False,
            'AUTO_SEED': False,
            'AUTO_CREATE_TABLES': True,
            'UPLOAD_FOLDER': self.tmpdir,
            'SECRET_KEY': 'test-phase2-secret-key-for-unit-tests-only-987654',
        })
        self.bcrypt = Bcrypt(self.app)
        self.ctx = self.app.app_context()
        self.ctx.push()
        db.create_all()

        self.inst = Institution(name='Alpha College', code='AC', domain='alpha.edu.in', address='Bengaluru')
        self.platform_admin = User(
            name='KalpKrafts Master',
            email='master@kalpkrafts.com',
            password=self.bcrypt.generate_password_hash('MasterPass2026!').decode('utf-8'),
            role='platform_admin',
            department='Platform Ops',
            status='active',
        )
        self.super_admin = User(
            name='Alpha Principal',
            email='principal@alpha.edu.in',
            password=self.bcrypt.generate_password_hash('PrincipalPass2026!').decode('utf-8'),
            role='super_admin',
            department='Administration',
            status='active',
        )
        self.pending_req = AccessRequest(
            full_name='Dr. Dean',
            email='dean@beta.edu.in',
            institution='Beta Institute',
            role='Administrator / Principal',
            purpose='Pilot evaluation',
            status='pending',
        )
        db.session.add_all([self.inst, self.platform_admin, self.super_admin, self.pending_req])
        db.session.commit()
        self.client = self.app.test_client()

    def tearDown(self):
        db.session.remove()
        db.drop_all()
        self.ctx.pop()

    def _get_csrf(self, url):
        res = self.client.get(url)
        html = res.get_data(as_text=True)
        m = re.search(r'name="csrf_token"\s+value="([^"]+)"', html) or re.search(r'name="csrf-token"\s+content="([^"]+)"', html)
        self.assertIsNotNone(m, f'CSRF token not found at {url}')
        return m.group(1)

    def _unlock_and_login(self, email, password):
        with self.client.session_transaction() as sess:
            sess['access_granted'] = True
        tok = self._get_csrf('/login')
        return self.client.post('/login', data={
            'csrf_token': tok,
            'campus_id': email,
            'password': password,
        }, follow_redirects=False)

    def test_health_endpoint(self):
        res = self.client.get('/health')
        self.assertEqual(res.status_code, 200)
        data = res.get_json()
        self.assertEqual(data['status'], 'ok')
        self.assertEqual(data['database'], 'ok')
        self.assertEqual(data['storage'], 'local')

    def test_institutional_super_admin_cannot_access_platform_console(self):
        res_login = self._unlock_and_login('principal@alpha.edu.in', 'PrincipalPass2026!')
        self.assertEqual(res_login.status_code, 302)
        self.assertIn('/super_admin/dashboard', res_login.location)

        res_plat = self.client.get('/platform/dashboard', follow_redirects=False)
        self.assertEqual(res_plat.status_code, 302)
        self.assertIn('/login', res_plat.location)

    def test_platform_admin_approve_activate_and_revoke_key(self):
        res_login = self._unlock_and_login('master@kalpkrafts.com', 'MasterPass2026!')
        self.assertEqual(res_login.status_code, 302)
        self.assertIn('/platform/dashboard', res_login.location)

        csrf_tok = self._get_csrf('/platform/dashboard')

        # Approve pending access request -> generates key
        res_approve = self.client.post(
            f'/platform/access-requests/{self.pending_req.id}/approve',
            data={'csrf_token': csrf_tok, 'review_note': 'Approved for pilot'},
            follow_redirects=False,
        )
        self.assertEqual(res_approve.status_code, 302)
        refreshed = db.session.get(AccessRequest, self.pending_req.id)
        self.assertEqual(refreshed.status, 'approved')
        self.assertTrue(refreshed.activation_key.startswith('PRG-'))

        # Separate visitor browser activates using the issued key (clear cached g state in shared test app_ctx)
        from flask import g
        g.pop('_login_user', None)
        g.pop('csrf_token', None)
        visitor = self.app.test_client()
        act_res = visitor.get('/activate')
        self.assertEqual(act_res.status_code, 200)
        act_html = act_res.get_data(as_text=True)
        act_csrf = re.search(r'name="csrf_token"\s+value="([^"]+)"', act_html).group(1)
        r_act = visitor.post('/activate', data={'csrf_token': act_csrf, 'activation_key': refreshed.activation_key})
        self.assertEqual(r_act.status_code, 302)
        self.assertIn('/login', r_act.location)
        self.assertEqual(visitor.get('/login').status_code, 200)

        # Platform Admin revokes the key -> visitor loses access immediately
        g.pop('_login_user', None)
        g.pop('csrf_token', None)
        r_rev = self.client.post(
            f'/platform/access-requests/{self.pending_req.id}/revoke',
            data={'csrf_token': csrf_tok},
            follow_redirects=False,
        )
        self.assertEqual(r_rev.status_code, 302)
        g.pop('_login_user', None)
        g.pop('csrf_token', None)
        r_blocked = visitor.get('/login', follow_redirects=False)
        self.assertEqual(r_blocked.status_code, 302)
        self.assertIn('/activate', r_blocked.location)

    def test_platform_admin_ip_allowlist_enforcement(self):
        self._unlock_and_login('master@kalpkrafts.com', 'MasterPass2026!')
        self.app.config['PLATFORM_ADMIN_ALLOWED_IPS'] = ['203.0.113.10']
        res_blocked = self.client.get('/platform/dashboard', environ_base={'REMOTE_ADDR': '198.51.100.7'})
        self.assertEqual(res_blocked.status_code, 403)
        res_allowed = self.client.get('/platform/dashboard', environ_base={'REMOTE_ADDR': '203.0.113.10'})
        self.assertEqual(res_allowed.status_code, 200)

    def test_college_provisioning_and_cli_commands(self):
        self._unlock_and_login('master@kalpkrafts.com', 'MasterPass2026!')
        csrf_tok = self._get_csrf('/platform/dashboard')

        # Update college config via UI
        self.client.post('/platform/college/provision', data={
            'csrf_token': csrf_tok,
            'action': 'update_instance_college',
            'name': 'Gamma Engineering College',
            'code': 'GEC',
            'domain': 'gec.edu.in',
            'address': 'Mysuru, Karnataka',
        })
        inst = Institution.query.first()
        self.assertEqual(inst.code, 'GEC')
        self.assertEqual(inst.domain, 'gec.edu.in')

        # Provision a new Super Admin via UI -> must_change_password=True
        self.client.post('/platform/college/provision', data={
            'csrf_token': csrf_tok,
            'action': 'create_super_admin',
            'admin_name': 'Dr. Gamma Principal',
            'admin_email': 'dean@gec.edu.in',
            'admin_password': 'TempPassword2026',
        })
        new_sa = User.query.filter_by(email='dean@gec.edu.in').first()
        self.assertIsNotNone(new_sa)
        self.assertEqual(new_sa.role, 'super_admin')
        self.assertTrue(new_sa.must_change_password)

        # Verify CLI commands against clean app context
        runner = self.app.test_cli_runner()
        r_cli = runner.invoke(args=[
            'create-platform-admin',
            '--email', 'ops2@kalpkrafts.com',
            '--password', 'OpsStrongPass2026',
            '--name', 'KalpKrafts Ops 2',
        ])
        self.assertEqual(r_cli.exit_code, 0, r_cli.output)
        self.assertIsNotNone(User.query.filter_by(email='ops2@kalpkrafts.com', role='platform_admin').first())

    @patch('services.storage._get_s3_client')
    def test_s3_storage_upload_presigned_download_and_delete(self, mock_s3_factory):
        mock_s3 = MagicMock()
        mock_s3.generate_presigned_url.return_value = 'https://r2.example.com/signed-pdf-url'
        mock_s3_factory.return_value = mock_s3

        self.app.config['STORAGE_BACKEND'] = 's3'
        self.app.config['S3_BUCKET'] = 'pragati-test-bucket'
        self.app.config['S3_PREFIX'] = 'campus/'

        dept = Department(name='Computer Science', code='CSE')
        course = Course(name='BCA', code='UCA', department='Computer Science')
        student = User(
            name='S3 Student',
            email='s3stud@alpha.edu.in',
            password=self.bcrypt.generate_password_hash('StudentPass2026!').decode('utf-8'),
            role='student',
            department='Computer Science',
            status='active',
        )
        db.session.add_all([dept, course, student])
        db.session.flush()
        subj = Subject(name='Cloud', code='CLD101', course_id=course.id)
        db.session.add(subj)
        db.session.flush()
        mod = Module(subject_id=subj.id, title='Mod 1')
        db.session.add(mod)
        db.session.flush()
        from datetime import date, timedelta
        asg = Assignment(module_id=mod.id, title='Lab 1', due_date=date.today() + timedelta(days=2))
        db.session.add(asg)
        db.session.commit()

        # Upload submission as student -> stored in S3
        self._unlock_and_login('s3stud@alpha.edu.in', 'StudentPass2026!')
        csrf_tok = self._get_csrf(f'/student/module/{mod.id}')
        pdf_bytes = io.BytesIO(b'%PDF-1.4\n%Cloud test')
        self.client.post(
            f'/student/module/{mod.id}',
            data={
                'csrf_token': csrf_tok,
                'action': 'submit_assignment',
                'assignment_id': str(asg.id),
                'submission_text': 'S3 test',
                'file': (pdf_bytes, 'lab1.pdf'),
            },
            content_type='multipart/form-data',
        )
        sub = AssignmentSubmission.query.filter_by(student_id=student.id).first()
        self.assertIsNotNone(sub)
        mock_s3.put_object.assert_called_once()
        put_kwargs = mock_s3.put_object.call_args.kwargs
        self.assertEqual(put_kwargs['Bucket'], 'pragati-test-bucket')
        self.assertTrue(put_kwargs['Key'].startswith('campus/submissions/'))

        # Authorized download returns 302 redirect to presigned URL
        r_dl = self.client.get(sub.file_path, follow_redirects=False)
        self.assertEqual(r_dl.status_code, 302)
        self.assertEqual(r_dl.location, 'https://r2.example.com/signed-pdf-url')
        mock_s3.head_object.assert_called_once()
        mock_s3.generate_presigned_url.assert_called_once()

        # Delete object calls S3 delete_object
        fname = sub.file_path.split('/')[-1]
        self.assertTrue(delete_stored_file('submissions', fname))
        mock_s3.delete_object.assert_called_once()


if __name__ == '__main__':
    unittest.main()
