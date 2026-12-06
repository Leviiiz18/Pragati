"""Tests for Super Admin bulk Excel enrollment (students & faculty/HOD)."""
import io
import os
import sys
import unittest

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), '..')))

from openpyxl import Workbook, load_workbook
from flask_bcrypt import Bcrypt

from app import create_app
from models import Course, Department, Institution, User, db


class BulkEnrollmentTestCase(unittest.TestCase):
    def setUp(self):
        self.app = create_app({
            'TESTING': True,
            'SQLALCHEMY_DATABASE_URI': 'sqlite:///:memory:',
            'WTF_CSRF_ENABLED': False,
            'ACCESS_GATE_ENABLED': False,
        })
        self.bcrypt = Bcrypt(self.app)

        self.ctx = self.app.app_context()
        self.ctx.push()
        db.drop_all()
        db.create_all()

        inst = Institution(name='Test University', code='TU', address='Bengaluru')
        d1 = Department(name='Computer Science', code='CSE')
        d2 = Department(name='Management', code='MGT')
        c1 = Course(name='BCA', code='UCA', department='Computer Science')
        c2 = Course(name='BBA', code='BBA', department='Management')
        admin = User(
            name='Super Admin',
            email='admin@test.edu',
            password=self.bcrypt.generate_password_hash('admin123').decode('utf-8'),
            role='super_admin',
            department='Administration',
            status='active',
        )
        db.session.add_all([inst, d1, d2, c1, c2, admin])
        db.session.commit()

        self.client = self.app.test_client()
        with self.client.session_transaction() as sess:
            sess['_user_id'] = str(admin.id)
            sess['_fresh'] = True

    def tearDown(self):
        db.session.remove()
        db.drop_all()
        self.ctx.pop()

    def test_pages_render_bulk_ui(self):
        res_s = self.client.get('/super_admin/students')
        self.assertEqual(res_s.status_code, 200)
        html_s = res_s.get_data(as_text=True)
        self.assertIn('bulkStudentModal', html_s)
        self.assertIn('/super_admin/students/bulk-template', html_s)

        res_f = self.client.get('/super_admin/faculty')
        self.assertEqual(res_f.status_code, 200)
        html_f = res_f.get_data(as_text=True)
        self.assertIn('bulkFacultyModal', html_f)
        self.assertIn('/super_admin/faculty/bulk-template', html_f)

    def test_download_student_template_and_upload_roundtrip(self):
        # 1. Download template
        res = self.client.get('/super_admin/students/bulk-template')
        self.assertEqual(res.status_code, 200)
        self.assertIn('spreadsheetml.sheet', res.content_type)

        wb = load_workbook(io.BytesIO(res.data))
        self.assertEqual(wb.sheetnames, ['Students', 'Instructions', 'Valid Values'])
        ws = wb['Students']
        self.assertGreaterEqual(len(ws.data_validations.dataValidation), 4)

        # Verify institution's live departments & courses are embedded in Valid Values
        ws_ref = wb['Valid Values']
        ref_depts = [ws_ref.cell(row=r, column=1).value for r in range(2, ws_ref.max_row + 1)]
        ref_courses = [ws_ref.cell(row=r, column=2).value for r in range(2, ws_ref.max_row + 1)]
        self.assertIn('Computer Science', ref_depts)
        self.assertIn('Management', ref_depts)
        self.assertIn('UCA', ref_courses)
        self.assertIn('BBA', ref_courses)

        # 2. Fill template with 2 valid rows, 1 blank row, and 2 invalid rows
        ws.append(['Aarav', 'Sharma', 'Computer Science', 'UCA', 1, 2026, 'Male', '2007-05-14', '', 'aarav@gmail.com', 9876543210, '', 'General', 9.5, 'Addr1', 'Addr2'])
        ws.append(['Meera', 'Nair', 'MGT', 'BBA', 3, 2025, 'Female', '', 'meera.nair@test.edu', '', '9123456789', '', 'OBC', 8.75, '', ''])
        ws.append(['', '', '', '', '', '', '', '', '', '', '', '', '', '', '', ''])  # blank row (ignored)
        ws.append(['Bad', 'Dept', 'Nonexistent Dept', 'UCA', 2, 2026, 'Male', '', '', '', '', '', '', '', '', ''])
        ws.append(['Dup', 'Email', 'Computer Science', 'UCA', 9, 2026, 'Male', '', 'meera.nair@test.edu', '', '', '', '', '', '', ''])

        out = io.BytesIO()
        wb.save(out)
        out.seek(0)

        upload_res = self.client.post(
            '/super_admin/students/bulk-upload',
            data={'excel_file': (out, 'students_filled.xlsx')},
            content_type='multipart/form-data',
            headers={'X-Requested-With': 'XMLHttpRequest'},
        )
        self.assertEqual(upload_res.status_code, 200)
        payload = upload_res.get_json()
        self.assertTrue(payload['ok'])
        self.assertEqual(payload['total_rows'], 4)
        self.assertEqual(payload['enrolled_count'], 2)
        self.assertEqual(payload['skipped_count'], 2)

        # Verify DB records
        aarav = User.query.filter_by(name='Aarav Sharma').first()
        meera = User.query.filter_by(name='Meera Nair').first()
        self.assertIsNotNone(aarav)
        self.assertIsNotNone(meera)
        self.assertEqual(aarav.registration_id, 'TU26UCA001')
        self.assertEqual(aarav.email, 'tu26uca001@pragati.edu')
        self.assertIsNone(aarav.cgpa)  # Sem 1 ignores CGPA
        self.assertEqual(aarav.student_phone, '9876543210')
        self.assertTrue(self.bcrypt.check_password_hash(aarav.password, 'password123'))

        self.assertEqual(meera.registration_id, 'TU25BBA001')
        self.assertEqual(meera.department, 'Management')  # canonicalized from MGT code
        self.assertEqual(meera.cgpa, 8.75)

        # Check error rows reported accurate row numbers (5 and 6)
        err_rows = [e['row'] for e in payload['errors']]
        self.assertEqual(err_rows, [5, 6])

    def test_sequential_ids_for_same_course_in_one_batch(self):
        csv_data = (
            "First Name *,Last Name *,Department *,Course Code *,Semester *\n"
            "Student,One,Computer Science,UCA,1\n"
            "Student,Two,Computer Science,UCA,1\n"
            "Student,Three,Computer Science,UCA,1\n"
        ).encode('utf-8')

        res = self.client.post(
            '/super_admin/students/bulk-upload',
            data={'excel_file': (io.BytesIO(csv_data), 'batch.csv')},
            content_type='multipart/form-data',
            headers={'X-Requested-With': 'XMLHttpRequest'},
        )
        self.assertEqual(res.status_code, 200)
        data = res.get_json()
        self.assertEqual(data['enrolled_count'], 3)
        ids = [item['id'] for item in data['enrolled']]
        self.assertEqual(len(set(ids)), 3)
        self.assertTrue(ids[0].endswith('001'))
        self.assertTrue(ids[1].endswith('002'))
        self.assertTrue(ids[2].endswith('003'))

    def test_download_faculty_template_and_upload_roundtrip(self):
        res = self.client.get('/super_admin/faculty/bulk-template')
        self.assertEqual(res.status_code, 200)
        wb = load_workbook(io.BytesIO(res.data))
        self.assertEqual(wb.sheetnames, ['Faculty', 'Instructions', 'Valid Values'])
        ws = wb['Faculty']

        ws.append(['Dr. Priya Nair', 'faculty', 'Computer Science', 'Associate Professor', '', '9988776655', 'AI & ML', 'Ph.D.', 8.5, '2026-07-01'])
        ws.append(['Dr. Rajesh Kulkarni', 'hod', 'Management', '', 'rajesh.hod@test.edu', '', 'Finance', 'Ph.D.', 15, '2024-06-01'])
        ws.append(['Invalid Role User', 'dean', 'Computer Science', 'Professor', '', '', '', '', '', ''])

        out = io.BytesIO()
        wb.save(out)
        out.seek(0)

        upload_res = self.client.post(
            '/super_admin/faculty/bulk-upload',
            data={'excel_file': (out, 'faculty_filled.xlsx')},
            content_type='multipart/form-data',
            headers={'X-Requested-With': 'XMLHttpRequest'},
        )
        self.assertEqual(upload_res.status_code, 200)
        payload = upload_res.get_json()
        self.assertTrue(payload['ok'])
        self.assertEqual(payload['enrolled_count'], 2)
        self.assertEqual(payload['skipped_count'], 1)

        priya = User.query.filter_by(name='Dr. Priya Nair').first()
        rajesh = User.query.filter_by(name='Dr. Rajesh Kulkarni').first()
        self.assertIsNotNone(priya)
        self.assertIsNotNone(rajesh)
        self.assertIn('FAC001', priya.employee_id)
        self.assertIn('HOD001', rajesh.employee_id)
        self.assertEqual(rajesh.designation, 'Head of Department')
        self.assertTrue(self.bcrypt.check_password_hash(priya.password, 'password123'))
        self.assertTrue(self.bcrypt.check_password_hash(rajesh.password, 'admin123'))

        mgt_dept = Department.query.filter_by(name='Management').first()
        self.assertEqual(mgt_dept.hod_id, rajesh.id)

    def test_missing_required_columns_returns_400(self):
        wb = Workbook()
        ws = wb.active
        ws.append(['Random Col 1', 'Random Col 2'])
        ws.append(['Val 1', 'Val 2'])
        out = io.BytesIO()
        wb.save(out)
        out.seek(0)

        res = self.client.post(
            '/super_admin/students/bulk-upload',
            data={'excel_file': (out, 'bad.xlsx')},
            content_type='multipart/form-data',
            headers={'X-Requested-With': 'XMLHttpRequest'},
        )
        self.assertEqual(res.status_code, 400)
        payload = res.get_json()
        self.assertFalse(payload['ok'])
        self.assertIn('missing required columns', payload['error'].lower())


if __name__ == '__main__':
    unittest.main()
