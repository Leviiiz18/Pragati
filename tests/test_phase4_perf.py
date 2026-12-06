"""Phase 4 tests: Server-side pagination, compiled Tailwind CSS, custom error pages, CSP, X-Request-ID, & lean AI."""
import os
import pathlib
import sys
import unittest

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), '..')))

from flask_bcrypt import Bcrypt

from app import create_app
from models import Course, Department, Institution, User, db
from rag_utils import get_similarity


class Phase4PerfTestCase(unittest.TestCase):
    def setUp(self):
        self.app = create_app({
            'TESTING': True,
            'SQLALCHEMY_DATABASE_URI': 'sqlite:///:memory:',
            'ACCESS_GATE_ENABLED': False,
            'WTF_CSRF_ENABLED': False,
            'RATELIMIT_ENABLED': False,
            'AUTO_SEED': False,
            'AUTO_CREATE_TABLES': True,
            'SECRET_KEY': 'test-phase4-secret-key-for-unit-tests-only-444444',
        })
        self.bcrypt = Bcrypt(self.app)
        self.ctx = self.app.app_context()
        self.ctx.push()
        db.create_all()

        inst = Institution(name='Scale College', code='SCL', domain='scale.edu.in')
        dept = Department(name='Computer Science', code='CSE')
        course = Course(name='BCA', code='UCA', department='Computer Science')
        admin = User(
            name='Scale Admin',
            email='admin@scale.edu.in',
            password=self.bcrypt.generate_password_hash('AdminPass2026!').decode('utf-8'),
            role='super_admin',
            department='Administration',
            status='active',
        )
        db.session.add_all([inst, dept, course, admin])

        pw = self.bcrypt.generate_password_hash('password123').decode('utf-8')
        bulk_students = [
            User(
                name=f'Student {i:03d}',
                email=f'stud{i:03d}@scale.edu.in',
                registration_id=f'SCL26UCA{i:03d}',
                password=pw,
                role='student',
                department='Computer Science',
                course_code='UCA',
                semester=(1 if i <= 20 else 3),
                status='active',
            )
            for i in range(1, 36)
        ]
        bulk_faculty = [
            User(
                name=f'Prof Member {i:02d}',
                email=f'prof{i:02d}@scale.edu.in',
                employee_id=f'SCL26FAC{i:03d}',
                password=pw,
                role='faculty',
                department='Computer Science',
                status='active',
            )
            for i in range(1, 31)
        ]
        db.session.add_all(bulk_students + bulk_faculty)
        db.session.commit()

        self.client = self.app.test_client()
        with self.client.session_transaction() as sess:
            sess['_user_id'] = str(admin.id)
            sess['_fresh'] = True

    def tearDown(self):
        db.session.remove()
        db.drop_all()
        self.ctx.pop()

    def test_students_server_side_pagination_and_filtering(self):
        r1 = self.client.get('/super_admin/students?page=1')
        self.assertEqual(r1.status_code, 200)
        h1 = r1.get_data(as_text=True)
        self.assertEqual(h1.count('class="student-row'), 25)
        self.assertIn('of <strong class="text-slate-800">35</strong>', h1)

        r2 = self.client.get('/super_admin/students?page=2')
        self.assertEqual(r2.status_code, 200)
        h2 = r2.get_data(as_text=True)
        self.assertEqual(h2.count('class="student-row'), 10)

        # Server-side search + semester filter
        r_search = self.client.get('/super_admin/students?q=SCL26UCA033&sem=3')
        self.assertEqual(r_search.status_code, 200)
        hs = r_search.get_data(as_text=True)
        self.assertEqual(hs.count('class="student-row'), 1)
        self.assertIn('Student 033', hs)

    def test_faculty_server_side_pagination(self):
        r1 = self.client.get('/super_admin/faculty?page=1')
        self.assertEqual(r1.status_code, 200)
        self.assertEqual(r1.get_data(as_text=True).count('class="faculty-row'), 25)

        r2 = self.client.get('/super_admin/faculty?page=2')
        self.assertEqual(r2.status_code, 200)
        self.assertEqual(r2.get_data(as_text=True).count('class="faculty-row'), 5)

    def test_compiled_tailwind_no_cdn_and_tightened_csp(self):
        root = pathlib.Path(__file__).resolve().parent.parent
        css_file = root / 'static' / 'css' / 'tailwind.min.css'
        self.assertTrue(css_file.is_file())
        self.assertGreater(css_file.stat().st_size, 10_000)

        cdn_hits = [
            str(p) for p in (root / 'templates').rglob('*.html')
            if 'cdn.tailwindcss.com' in p.read_text(encoding='utf-8')
        ]
        self.assertEqual(cdn_hits, [])

        res = self.client.get('/super_admin/students')
        csp = res.headers.get('Content-Security-Policy', '')
        self.assertNotIn('cdn.tailwindcss.com', csp)
        self.assertNotIn('unsafe-eval', csp)
        self.assertTrue(res.headers.get('X-Request-ID'))

    def test_custom_error_pages_html_and_json(self):
        r_html = self.client.get('/this-route-does-not-exist-404')
        self.assertEqual(r_html.status_code, 404)
        html = r_html.get_data(as_text=True)
        self.assertIn('Page Not Found', html)
        self.assertIn('Reference ID:', html)
        self.assertTrue(r_html.headers.get('X-Request-ID'))

        r_json = self.client.get('/api/nonexistent-endpoint')
        self.assertEqual(r_json.status_code, 404)
        self.assertFalse(r_json.get_json()['ok'])

    def test_lean_requirements_and_pure_python_similarity(self):
        root = pathlib.Path(__file__).resolve().parent.parent
        pkg_lines = [
            ln.strip().lower()
            for ln in (root / 'requirements.txt').read_text(encoding='utf-8').splitlines()
            if ln.strip() and not ln.strip().startswith('#')
        ]
        joined = '\n'.join(pkg_lines)
        self.assertNotIn('torch', joined)
        self.assertNotIn('sentence-transformers', joined)
        self.assertTrue((root / 'requirements-ai.txt').is_file())

        self.assertAlmostEqual(get_similarity([1.0, 0.0], [1.0, 0.0]), 1.0, places=5)
        self.assertAlmostEqual(get_similarity([1.0, 0.0], [0.0, 1.0]), 0.0, places=5)


if __name__ == '__main__':
    unittest.main()
