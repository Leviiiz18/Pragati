"""Excel (.xlsx / .csv) template generation and bulk enrollment engine for Students & Faculty."""
import csv
import io
import re
from datetime import date, datetime

from openpyxl import Workbook, load_workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.datavalidation import DataValidation

from models import Course, Department, Institution, User, db
from services.audit import auto_enroll_student_subjects

EMAIL_RE = re.compile(r'^[^@\s]+@[^@\s]+\.[^@\s]+$')

VALID_GENDERS = ['Male', 'Female', 'Other']
VALID_CATEGORIES = ['General', 'OBC', 'SC', 'ST']
VALID_FACULTY_ROLES = ['faculty', 'hod']
VALID_DESIGNATIONS = [
    'Assistant Professor',
    'Associate Professor',
    'Professor',
    'Head of Department',
]

# ---------------------------------------------------------------------------
# Column definitions (source of truth for templates + UI hints)
# ---------------------------------------------------------------------------
STUDENT_COLUMNS = [
    {
        'header': 'First Name *',
        'key': 'first_name',
        'required': True,
        'width': 18,
        'format': 'Text',
        'default': '—',
        'notes': 'Student first name (required unless Full Name is provided).',
    },
    {
        'header': 'Last Name *',
        'key': 'last_name',
        'required': True,
        'width': 18,
        'format': 'Text',
        'default': '—',
        'notes': 'Student last / family name.',
    },
    {
        'header': 'Department *',
        'key': 'department',
        'required': True,
        'width': 24,
        'format': 'Dropdown (Institution Dept)',
        'default': '—',
        'notes': 'Must match an existing department name or code.',
    },
    {
        'header': 'Course Code *',
        'key': 'course_code',
        'required': True,
        'width': 16,
        'format': 'Dropdown (Program Code)',
        'default': '—',
        'notes': 'Must match an existing course code (e.g. UCA, CSE, BBA).',
    },
    {
        'header': 'Semester *',
        'key': 'semester',
        'required': True,
        'width': 13,
        'format': 'Integer (1–8)',
        'default': '1',
        'notes': 'Current semester number between 1 and 8.',
    },
    {
        'header': 'Admission Year',
        'key': 'admission_year',
        'required': False,
        'width': 16,
        'format': 'YYYY (e.g. 2026)',
        'default': 'Current Year',
        'notes': 'Used to generate the Registration ID prefix.',
    },
    {
        'header': 'Gender',
        'key': 'gender',
        'required': False,
        'width': 13,
        'format': 'Male / Female / Other',
        'default': 'Male',
        'notes': 'Select from dropdown.',
    },
    {
        'header': 'DOB (YYYY-MM-DD)',
        'key': 'dob',
        'required': False,
        'width': 19,
        'format': 'YYYY-MM-DD',
        'default': 'Blank',
        'notes': 'Date of birth.',
    },
    {
        'header': 'Institutional Email',
        'key': 'email',
        'required': False,
        'width': 28,
        'format': 'Email',
        'default': 'Auto-generated',
        'notes': 'Leave blank to auto-generate from Registration ID.',
    },
    {
        'header': 'Personal Email',
        'key': 'personal_email',
        'required': False,
        'width': 26,
        'format': 'Email',
        'default': 'Blank',
        'notes': 'Optional personal contact email.',
    },
    {
        'header': 'Student Phone',
        'key': 'student_phone',
        'required': False,
        'width': 18,
        'format': 'Phone Number',
        'default': 'Blank',
        'notes': 'Student contact number.',
    },
    {
        'header': 'Parent Phone',
        'key': 'parent_phone',
        'required': False,
        'width': 18,
        'format': 'Phone Number',
        'default': 'Blank',
        'notes': 'Parent or guardian phone number.',
    },
    {
        'header': 'Category',
        'key': 'category',
        'required': False,
        'width': 14,
        'format': 'General / OBC / SC / ST',
        'default': 'General',
        'notes': 'Admission category.',
    },
    {
        'header': 'CGPA',
        'key': 'cgpa',
        'required': False,
        'width': 10,
        'format': '0.00 – 10.00',
        'default': 'Blank (N/A for Sem 1)',
        'notes': 'Ignored for Semester 1 students.',
    },
    {
        'header': 'Permanent Address',
        'key': 'permanent_address',
        'required': False,
        'width': 30,
        'format': 'Text',
        'default': 'Blank',
        'notes': 'Permanent residential address.',
    },
    {
        'header': 'Current Address',
        'key': 'current_address',
        'required': False,
        'width': 30,
        'format': 'Text',
        'default': 'Blank',
        'notes': 'Hostel or local residential address.',
    },
]

FACULTY_COLUMNS = [
    {
        'header': 'Full Name *',
        'key': 'name',
        'required': True,
        'width': 26,
        'format': 'Text (with Title)',
        'default': '—',
        'notes': 'Full name and academic title (e.g. Dr. Priya Nair).',
    },
    {
        'header': 'Role *',
        'key': 'role',
        'required': True,
        'width': 14,
        'format': 'faculty / hod',
        'default': 'faculty',
        'notes': 'Use "faculty" for teaching staff or "hod" for Department Head.',
    },
    {
        'header': 'Department *',
        'key': 'department',
        'required': True,
        'width': 24,
        'format': 'Dropdown (Institution Dept)',
        'default': '—',
        'notes': 'Must match an existing department name or code.',
    },
    {
        'header': 'Designation',
        'key': 'designation',
        'required': False,
        'width': 22,
        'format': 'Dropdown',
        'default': 'Assistant Professor',
        'notes': 'Defaults to Head of Department when Role is hod.',
    },
    {
        'header': 'Official Email',
        'key': 'email',
        'required': False,
        'width': 28,
        'format': 'Email',
        'default': 'Auto-generated',
        'notes': 'Leave blank to auto-generate from Employee ID.',
    },
    {
        'header': 'Phone',
        'key': 'phone',
        'required': False,
        'width': 18,
        'format': 'Phone Number',
        'default': 'Blank',
        'notes': 'Direct phone number.',
    },
    {
        'header': 'Specialization',
        'key': 'specialization',
        'required': False,
        'width': 28,
        'format': 'Text',
        'default': 'Blank',
        'notes': 'Research or subject specialization.',
    },
    {
        'header': 'Qualifications',
        'key': 'qualifications',
        'required': False,
        'width': 24,
        'format': 'Text',
        'default': 'Blank',
        'notes': 'Degrees / certifications (e.g. Ph.D. CS, M.Tech).',
    },
    {
        'header': 'Experience (Years)',
        'key': 'work_experience_years',
        'required': False,
        'width': 18,
        'format': 'Number (e.g. 6.5)',
        'default': '0',
        'notes': 'Total teaching / industry experience in years.',
    },
    {
        'header': 'Joining Date (YYYY-MM-DD)',
        'key': 'joining_date',
        'required': False,
        'width': 24,
        'format': 'YYYY-MM-DD',
        'default': 'Blank',
        'notes': 'Date of appointment.',
    },
]

# Flexible header alias lookup
STUDENT_HEADER_ALIASES = {
    'first_name': 'first_name',
    'firstname': 'first_name',
    'fname': 'first_name',
    'last_name': 'last_name',
    'lastname': 'last_name',
    'lname': 'last_name',
    'surname': 'last_name',
    'full_name': 'full_name',
    'fullname': 'full_name',
    'name': 'full_name',
    'student_name': 'full_name',
    'department': 'department',
    'dept': 'department',
    'department_name': 'department',
    'course_code': 'course_code',
    'course': 'course_code',
    'program': 'course_code',
    'program_code': 'course_code',
    'degree_program': 'course_code',
    'semester': 'semester',
    'sem': 'semester',
    'admission_year': 'admission_year',
    'adm_year': 'admission_year',
    'batch_year': 'admission_year',
    'year': 'admission_year',
    'gender': 'gender',
    'sex': 'gender',
    'dob': 'dob',
    'dob_yyyy_mm_dd': 'dob',
    'date_of_birth': 'dob',
    'birth_date': 'dob',
    'institutional_email': 'email',
    'email': 'email',
    'official_email': 'email',
    'college_email': 'email',
    'personal_email': 'personal_email',
    'contact_email': 'personal_email',
    'student_phone': 'student_phone',
    'phone': 'student_phone',
    'mobile': 'student_phone',
    'phone_number': 'student_phone',
    'parent_phone': 'parent_phone',
    'guardian_phone': 'parent_phone',
    'category': 'category',
    'cgpa': 'cgpa',
    'gpa': 'cgpa',
    'permanent_address': 'permanent_address',
    'current_address': 'current_address',
    'address': 'current_address',
}

FACULTY_HEADER_ALIASES = {
    'full_name': 'name',
    'fullname': 'name',
    'name': 'name',
    'faculty_name': 'name',
    'staff_name': 'name',
    'full_name_academic_title': 'name',
    'role': 'role',
    'role_classification': 'role',
    'department': 'department',
    'dept': 'department',
    'department_name': 'department',
    'designation': 'designation',
    'title': 'designation',
    'position': 'designation',
    'official_email': 'email',
    'work_email': 'email',
    'email': 'email',
    'institutional_email': 'email',
    'phone': 'phone',
    'phone_number': 'phone',
    'mobile': 'phone',
    'contact': 'phone',
    'specialization': 'specialization',
    'academic_specialization': 'specialization',
    'qualifications': 'qualifications',
    'qualification': 'qualifications',
    'degrees': 'qualifications',
    'experience_years': 'work_experience_years',
    'work_experience_years': 'work_experience_years',
    'work_experience': 'work_experience_years',
    'experience': 'work_experience_years',
    'joining_date': 'joining_date',
    'joining_date_yyyy_mm_dd': 'joining_date',
    'date_of_joining': 'joining_date',
}


# ---------------------------------------------------------------------------
# Excel styling helpers
# ---------------------------------------------------------------------------
def _apply_header_style(cell, required=False):
    fill_color = '4338CA' if required else '475569'
    cell.fill = PatternFill(start_color=fill_color, end_color=fill_color, fill_type='solid')
    cell.font = Font(name='Calibri', size=11, bold=True, color='FFFFFF')
    cell.alignment = Alignment(horizontal='center', vertical='center', wrap_text=True)
    thin = Side(border_style='thin', color='CBD5E1')
    cell.border = Border(left=thin, right=thin, top=thin, bottom=thin)


def _style_instructions_sheet(ws, title, subtitle, columns, departments, courses=None, examples=None, default_pw_note=''):
    thin = Side(border_style='thin', color='CBD5E1')
    border = Border(left=thin, right=thin, top=thin, bottom=thin)

    ws.merge_cells('A1:E1')
    ws['A1'] = title
    ws['A1'].font = Font(name='Calibri', size=15, bold=True, color='FFFFFF')
    ws['A1'].fill = PatternFill(start_color='1E293B', end_color='1E293B', fill_type='solid')
    ws['A1'].alignment = Alignment(horizontal='left', vertical='center', indent=1)
    ws.row_dimensions[1].height = 32

    ws.merge_cells('A2:E2')
    ws['A2'] = subtitle
    ws['A2'].font = Font(name='Calibri', size=10, italic=True, color='334155')
    ws['A2'].fill = PatternFill(start_color='EEF2FF', end_color='EEF2FF', fill_type='solid')
    ws['A2'].alignment = Alignment(horizontal='left', vertical='center', indent=1)
    ws.row_dimensions[2].height = 22

    if default_pw_note:
        ws.merge_cells('A3:E3')
        ws['A3'] = default_pw_note
        ws['A3'].font = Font(name='Calibri', size=10, bold=True, color='3730A3')
        ws['A3'].fill = PatternFill(start_color='E0E7FF', end_color='E0E7FF', fill_type='solid')
        ws['A3'].alignment = Alignment(horizontal='left', vertical='center', indent=1)
        ws.row_dimensions[3].height = 22

    row = 5
    ws.cell(row=row, column=1, value='Column Reference').font = Font(name='Calibri', size=12, bold=True, color='0F172A')
    row += 1

    headers = ['Column Header', 'Required?', 'Accepted Format', 'Default if Blank', 'Notes']
    for idx, h in enumerate(headers, start=1):
        c = ws.cell(row=row, column=idx, value=h)
        _apply_header_style(c, required=True)
    ws.row_dimensions[row].height = 24
    row += 1

    for col in columns:
        vals = [
            col['header'],
            'Required' if col['required'] else 'Optional',
            col['format'],
            col['default'],
            col['notes'],
        ]
        for idx, v in enumerate(vals, start=1):
            c = ws.cell(row=row, column=idx, value=v)
            c.font = Font(
                name='Calibri',
                size=10,
                bold=(idx in (1, 2) and col['required']),
                color='B91C1C' if (idx == 2 and col['required']) else '1E293B',
            )
            c.alignment = Alignment(vertical='center', wrap_text=True)
            c.border = border
        ws.row_dimensions[row].height = 20
        row += 1

    row += 1
    ws.cell(row=row, column=1, value='Valid Institution Departments').font = Font(name='Calibri', size=12, bold=True, color='0F172A')
    row += 1
    for idx, h in enumerate(['Department Name', 'Department Code'], start=1):
        c = ws.cell(row=row, column=idx, value=h)
        _apply_header_style(c, required=False)
    row += 1
    for d in departments:
        for idx, v in enumerate([d['name'], d['code']], start=1):
            c = ws.cell(row=row, column=idx, value=v)
            c.font = Font(name='Calibri', size=10, color='1E293B')
            c.border = border
        row += 1

    if courses is not None:
        row += 1
        ws.cell(row=row, column=1, value='Valid Degree Programs / Course Codes').font = Font(name='Calibri', size=12, bold=True, color='0F172A')
        row += 1
        for idx, h in enumerate(['Course Code', 'Program Name', 'Department'], start=1):
            c = ws.cell(row=row, column=idx, value=h)
            _apply_header_style(c, required=False)
        row += 1
        for cr in courses:
            for idx, v in enumerate([cr['code'], cr['name'], cr['department']], start=1):
                c = ws.cell(row=row, column=idx, value=v)
                c.font = Font(name='Calibri', size=10, color='1E293B')
                c.border = border
            row += 1

    if examples:
        row += 1
        ws.cell(row=row, column=1, value='Example Rows (Copy Format Into First Sheet)').font = Font(name='Calibri', size=12, bold=True, color='0F172A')
        row += 1
        ex_headers = list(examples[0].keys())
        for idx, h in enumerate(ex_headers, start=1):
            c = ws.cell(row=row, column=idx, value=h)
            _apply_header_style(c, required=False)
        row += 1
        for ex in examples:
            for idx, h in enumerate(ex_headers, start=1):
                c = ws.cell(row=row, column=idx, value=ex[h])
                c.font = Font(name='Calibri', size=10, color='334155')
                c.border = border
            row += 1

    col_widths = [26, 16, 26, 20, 48]
    for idx, w in enumerate(col_widths, start=1):
        ws.column_dimensions[get_column_letter(idx)].width = w


def _fetch_reference_lists():
    inst = Institution.query.first()
    inst_name = inst.name if inst else 'Pragati Institution'

    depts = Department.query.order_by(Department.name.asc()).all()
    dept_list = [{'name': d.name, 'code': d.code} for d in depts]
    if not dept_list:
        dept_list = [{'name': 'Computer Science', 'code': 'CSE'}]

    courses = Course.query.order_by(Course.code.asc()).all()
    course_list = [{'code': c.code.upper(), 'name': c.name, 'department': c.department} for c in courses]
    if not course_list:
        course_list = [{'code': 'UCA', 'name': 'BCA', 'department': dept_list[0]['name']}]

    return inst_name, dept_list, course_list


def build_student_template_bytes():
    """Generate a pre-formatted, institution-aware Student Bulk Enrollment .xlsx workbook."""
    inst_name, dept_list, course_list = _fetch_reference_lists()
    wb = Workbook()

    # Sheet 1: Students (Data Entry)
    ws = wb.active
    ws.title = 'Students'
    ws.freeze_panes = 'A2'
    ws.row_dimensions[1].height = 30

    for idx, col in enumerate(STUDENT_COLUMNS, start=1):
        cell = ws.cell(row=1, column=idx, value=col['header'])
        _apply_header_style(cell, required=col['required'])
        ws.column_dimensions[get_column_letter(idx)].width = col['width']

    # Hidden Sheet 3: Valid Values (powers Excel dropdowns cleanly)
    ws_ref = wb.create_sheet(title='Valid Values')
    ws_ref['A1'] = 'Departments'
    ws_ref['B1'] = 'CourseCodes'
    for i, d in enumerate(dept_list, start=2):
        ws_ref.cell(row=i, column=1, value=d['name'])
    for i, c in enumerate(course_list, start=2):
        ws_ref.cell(row=i, column=2, value=c['code'])
    ws_ref.sheet_state = 'hidden'

    dept_end = len(dept_list) + 1
    course_end = len(course_list) + 1

    # Add Excel dropdown validations for rows 2..500
    dv_dept = DataValidation(type='list', formula1=f"='Valid Values'!$A$2:$A${dept_end}", allow_blank=False)
    dv_dept.error = 'Select a valid department from the dropdown list.'
    dv_dept.errorTitle = 'Invalid Department'
    ws.add_data_validation(dv_dept)
    dv_dept.add('C2:C500')

    dv_course = DataValidation(type='list', formula1=f"='Valid Values'!$B$2:$B${course_end}", allow_blank=False)
    dv_course.error = 'Select a valid course code from the dropdown list.'
    dv_course.errorTitle = 'Invalid Course Code'
    ws.add_data_validation(dv_course)
    dv_course.add('D2:D500')

    dv_sem = DataValidation(type='list', formula1='"1,2,3,4,5,6,7,8"', allow_blank=False)
    dv_sem.error = 'Semester must be an integer between 1 and 8.'
    dv_sem.errorTitle = 'Invalid Semester'
    ws.add_data_validation(dv_sem)
    dv_sem.add('E2:E500')

    dv_gender = DataValidation(type='list', formula1='"' + ','.join(VALID_GENDERS) + '"', allow_blank=True)
    ws.add_data_validation(dv_gender)
    dv_gender.add('G2:G500')

    dv_cat = DataValidation(type='list', formula1='"' + ','.join(VALID_CATEGORIES) + '"', allow_blank=True)
    ws.add_data_validation(dv_cat)
    dv_cat.add('M2:M500')

    # Sheet 2: Instructions & Valid Values Guide
    ws_info = wb.create_sheet(title='Instructions', index=1)
    sample_dept = dept_list[0]['name']
    sample_course = course_list[0]['code']
    examples = [
        {
            'First Name *': 'Aarav',
            'Last Name *': 'Sharma',
            'Department *': sample_dept,
            'Course Code *': sample_course,
            'Semester *': 1,
        },
        {
            'First Name *': 'Meera',
            'Last Name *': 'Nair',
            'Department *': sample_dept,
            'Course Code *': sample_course,
            'Semester *': 3,
        },
    ]
    _style_instructions_sheet(
        ws_info,
        title=f'{inst_name} — Bulk Student Enrollment Template',
        subtitle='Fill rows starting from Row 2 in the "Students" sheet. Indigo headers (*) are required; slate headers are optional.',
        columns=STUDENT_COLUMNS,
        departments=dept_list,
        courses=course_list,
        examples=examples,
        default_pw_note='System Behavior: Registration IDs and Institutional Emails (if left blank) are auto-generated. Initial student password defaults to "password123".',
    )

    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    return buf


def build_faculty_template_bytes():
    """Generate a pre-formatted, institution-aware Faculty / HOD Bulk Onboarding .xlsx workbook."""
    inst_name, dept_list, _ = _fetch_reference_lists()
    wb = Workbook()

    # Sheet 1: Faculty (Data Entry)
    ws = wb.active
    ws.title = 'Faculty'
    ws.freeze_panes = 'A2'
    ws.row_dimensions[1].height = 30

    for idx, col in enumerate(FACULTY_COLUMNS, start=1):
        cell = ws.cell(row=1, column=idx, value=col['header'])
        _apply_header_style(cell, required=col['required'])
        ws.column_dimensions[get_column_letter(idx)].width = col['width']

    # Hidden Sheet 3: Valid Values
    ws_ref = wb.create_sheet(title='Valid Values')
    ws_ref['A1'] = 'Departments'
    for i, d in enumerate(dept_list, start=2):
        ws_ref.cell(row=i, column=1, value=d['name'])
    ws_ref.sheet_state = 'hidden'

    dept_end = len(dept_list) + 1

    dv_role = DataValidation(type='list', formula1='"' + ','.join(VALID_FACULTY_ROLES) + '"', allow_blank=False)
    dv_role.error = 'Role must be either "faculty" or "hod".'
    dv_role.errorTitle = 'Invalid Role'
    ws.add_data_validation(dv_role)
    dv_role.add('B2:B500')

    dv_dept = DataValidation(type='list', formula1=f"='Valid Values'!$A$2:$A${dept_end}", allow_blank=False)
    dv_dept.error = 'Select a valid department from the dropdown list.'
    dv_dept.errorTitle = 'Invalid Department'
    ws.add_data_validation(dv_dept)
    dv_dept.add('C2:C500')

    dv_desig = DataValidation(type='list', formula1='"' + ','.join(VALID_DESIGNATIONS) + '"', allow_blank=True)
    ws.add_data_validation(dv_desig)
    dv_desig.add('D2:D500')

    # Sheet 2: Instructions
    ws_info = wb.create_sheet(title='Instructions', index=1)
    sample_dept = dept_list[0]['name']
    examples = [
        {
            'Full Name *': 'Dr. Priya Nair',
            'Role *': 'faculty',
            'Department *': sample_dept,
            'Designation': 'Associate Professor',
            'Official Email': '',
        },
        {
            'Full Name *': 'Dr. Rajesh Kulkarni',
            'Role *': 'hod',
            'Department *': sample_dept,
            'Designation': 'Head of Department',
            'Official Email': '',
        },
    ]
    _style_instructions_sheet(
        ws_info,
        title=f'{inst_name} — Bulk Faculty & HOD Onboarding Template',
        subtitle='Fill rows starting from Row 2 in the "Faculty" sheet. Indigo headers (*) are required; slate headers are optional.',
        columns=FACULTY_COLUMNS,
        departments=dept_list,
        courses=None,
        examples=examples,
        default_pw_note='System Behavior: Employee IDs and Official Emails (if blank) are auto-generated. Initial passwords default to "password123" (faculty) and "admin123" (HOD).',
    )

    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    return buf


# ---------------------------------------------------------------------------
# Spreadsheet parsing helpers
# ---------------------------------------------------------------------------
def _normalize_header(raw):
    text = str(raw or '').strip().lower()
    text = text.replace('*', '').strip()
    text = re.sub(r'[^a-z0-9]+', '_', text).strip('_')
    return text


def _clean_cell_str(value):
    if value is None:
        return ''
    if isinstance(value, (datetime, date)):
        return value.strftime('%Y-%m-%d')
    if isinstance(value, float):
        if value.is_integer():
            return str(int(value))
        return str(value).strip()
    return str(value).strip()


def _read_uploaded_rows(file_storage, preferred_sheet_name):
    """Return (headers_list, rows_with_numbers) from an uploaded .xlsx or .csv file."""
    filename = (file_storage.filename or '').strip()
    ext = filename.rsplit('.', 1)[-1].lower() if '.' in filename else ''
    if ext not in ('xlsx', 'csv'):
        raise ValueError('Unsupported file format. Please upload an Excel (.xlsx) or CSV (.csv) file.')

    raw_bytes = file_storage.read()
    if not raw_bytes:
        raise ValueError('The uploaded file is empty.')

    if ext == 'csv':
        try:
            text = raw_bytes.decode('utf-8-sig')
        except UnicodeDecodeError:
            text = raw_bytes.decode('latin-1')
        reader = list(csv.reader(io.StringIO(text)))
        if not reader:
            raise ValueError('The uploaded CSV file has no rows.')
        headers = [_normalize_header(h) for h in reader[0]]
        rows = []
        for idx, row_vals in enumerate(reader[1:], start=2):
            if not any(_clean_cell_str(v) for v in row_vals):
                continue
            rows.append((idx, row_vals))
        return headers, rows

    # .xlsx via openpyxl
    try:
        wb = load_workbook(io.BytesIO(raw_bytes), data_only=True, read_only=True)
    except Exception as exc:
        raise ValueError(f'Could not read Excel workbook: {exc}')

    try:
        sheet = None
        for name in wb.sheetnames:
            if name.strip().lower() == preferred_sheet_name.lower():
                sheet = wb[name]
                break
        if sheet is None:
            for name in wb.sheetnames:
                if name.strip().lower() not in ('instructions', 'valid values'):
                    sheet = wb[name]
                    break
        if sheet is None:
            sheet = wb.active

        all_rows = list(sheet.iter_rows(values_only=True))
    finally:
        wb.close()

    if not all_rows:
        raise ValueError('The Excel sheet is empty.')

    headers = [_normalize_header(h) for h in all_rows[0]]
    rows = []
    for idx, row_vals in enumerate(all_rows[1:], start=2):
        if not any(_clean_cell_str(v) for v in row_vals):
            continue
        rows.append((idx, row_vals))
    return headers, rows


def _map_row(headers, row_vals, aliases):
    mapped = {}
    for col_idx, norm_h in enumerate(headers):
        canonical = aliases.get(norm_h)
        if not canonical:
            continue
        val = row_vals[col_idx] if col_idx < len(row_vals) else None
        cleaned = _clean_cell_str(val)
        if canonical not in mapped or not mapped[canonical]:
            mapped[canonical] = cleaned
    return mapped


def _parse_int(value, field_name):
    if not value:
        return None
    cleaned = re.sub(r'^(sem|semester)\s*', '', value, flags=re.IGNORECASE).strip()
    try:
        fval = float(cleaned)
        if not fval.is_integer():
            raise ValueError()
        return int(fval)
    except ValueError:
        raise ValueError(f'{field_name} must be a whole number (got "{value}").')


def _parse_float(value, field_name):
    if not value:
        return None
    try:
        return float(value)
    except ValueError:
        raise ValueError(f'{field_name} must be a valid number (got "{value}").')


def _build_prefix_counter(existing_ids, prefix):
    max_num = 0
    for item in existing_ids:
        if item and item.startswith(prefix):
            suffix = item[len(prefix):]
            if suffix.isdigit():
                max_num = max(max_num, int(suffix))
    return max_num


# ---------------------------------------------------------------------------
# Bulk Enrollment Executors
# ---------------------------------------------------------------------------
def bulk_enroll_students(file_storage, bcrypt):
    """Parse an uploaded Excel/CSV sheet and bulk enroll valid students."""
    headers, rows = _read_uploaded_rows(file_storage, preferred_sheet_name='Students')

    canonical_present = {STUDENT_HEADER_ALIASES.get(h) for h in headers if STUDENT_HEADER_ALIASES.get(h)}
    has_name_col = 'first_name' in canonical_present or 'full_name' in canonical_present
    missing_cols = []
    if not has_name_col:
        missing_cols.append('First Name * (or Full Name)')
    if 'department' not in canonical_present:
        missing_cols.append('Department *')
    if 'course_code' not in canonical_present:
        missing_cols.append('Course Code *')
    if missing_cols:
        raise ValueError(
            'Uploaded file is missing required columns: ' + ', '.join(missing_cols) +
            '. Please download and use the latest Student Excel Template.'
        )

    if not rows:
        raise ValueError('No student records found below the header row.')

    inst = Institution.query.first()
    univ_code = (inst.code if inst else 'NU').upper()
    email_domain = (inst.domain if inst and inst.domain else 'pragati.edu').strip().lower()

    departments = Department.query.all()
    dept_lookup = {}
    for d in departments:
        dept_lookup[d.name.strip().lower()] = d.name
        dept_lookup[d.code.strip().lower()] = d.name
    valid_dept_names = [d.name for d in departments]

    courses = Course.query.all()
    course_lookup = {}
    for c in courses:
        course_lookup[c.code.strip().lower()] = c.code.upper()
        course_lookup[c.name.strip().lower()] = c.code.upper()
    valid_course_codes = [c.code.upper() for c in courses]

    existing_emails = {u.email.lower() for u in User.query.with_entities(User.email).all() if u.email}
    existing_reg_ids = {
        u.registration_id for u in User.query.with_entities(User.registration_id).all() if u.registration_id
    }
    prefix_counters = {}

    # Pre-hash default password once for high throughput
    hashed_default_pw = bcrypt.generate_password_hash('password123').decode('utf-8')
    current_year = date.today().year

    enrolled = []
    errors = []
    new_users = []

    for row_num, row_vals in rows:
        data = _map_row(headers, row_vals, STUDENT_HEADER_ALIASES)

        first_name = data.get('first_name', '')
        last_name = data.get('last_name', '')
        full_name_raw = data.get('full_name', '')

        if not first_name and full_name_raw:
            parts = full_name_raw.split(None, 1)
            first_name = parts[0]
            last_name = parts[1] if len(parts) > 1 else ''

        full_name = f'{first_name} {last_name}'.strip()
        row_label = full_name or f'Row {row_num}'

        row_errors = []
        if not full_name:
            row_errors.append('First Name is required.')

        # Department
        raw_dept = data.get('department', '')
        dept_name = dept_lookup.get(raw_dept.lower()) if raw_dept else None
        if not raw_dept:
            row_errors.append('Department is required.')
        elif dept_lookup and not dept_name:
            row_errors.append(f'Unknown department "{raw_dept}" (valid: {", ".join(valid_dept_names)}).')
        elif not dept_lookup:
            dept_name = raw_dept

        # Course code
        raw_course = data.get('course_code', '')
        course_code = course_lookup.get(raw_course.lower()) if raw_course else None
        if not raw_course:
            row_errors.append('Course Code is required.')
        elif course_lookup and not course_code:
            row_errors.append(f'Unknown course code "{raw_course}" (valid: {", ".join(valid_course_codes)}).')
        elif not course_lookup:
            course_code = raw_course.upper()

        # Semester
        sem_val = 1
        raw_sem = data.get('semester', '')
        if raw_sem:
            try:
                sem_val = _parse_int(raw_sem, 'Semester')
                if sem_val < 1 or sem_val > 8:
                    row_errors.append(f'Semester must be between 1 and 8 (got {sem_val}).')
            except ValueError as e:
                row_errors.append(str(e))

        # Admission Year
        adm_year = current_year
        raw_year = data.get('admission_year', '')
        if raw_year:
            try:
                adm_year = _parse_int(raw_year, 'Admission Year')
                if adm_year < 2000 or adm_year > 2100:
                    row_errors.append(f'Admission Year looks invalid (got {adm_year}).')
            except ValueError as e:
                row_errors.append(str(e))

        # Gender
        raw_gender = data.get('gender', '')
        gender = 'Male'
        if raw_gender:
            matched_gender = next((g for g in VALID_GENDERS if g.lower() == raw_gender.lower()), None)
            if not matched_gender:
                row_errors.append(f'Invalid gender "{raw_gender}" (use Male, Female, or Other).')
            else:
                gender = matched_gender

        # Category
        raw_cat = data.get('category', '')
        category = 'General'
        if raw_cat:
            matched_cat = next((c for c in VALID_CATEGORIES if c.lower() == raw_cat.lower()), None)
            if not matched_cat:
                row_errors.append(f'Invalid category "{raw_cat}" (use General, OBC, SC, or ST).')
            else:
                category = matched_cat

        # CGPA
        cgpa_val = None
        raw_cgpa = data.get('cgpa', '')
        if raw_cgpa and sem_val != 1:
            try:
                cgpa_val = _parse_float(raw_cgpa, 'CGPA')
                if cgpa_val < 0.0 or cgpa_val > 10.0:
                    row_errors.append(f'CGPA must be between 0 and 10 (got {cgpa_val}).')
            except ValueError as e:
                row_errors.append(str(e))

        # Explicit Institutional Email
        raw_email = data.get('email', '').lower()
        if raw_email:
            if not EMAIL_RE.match(raw_email):
                row_errors.append(f'Invalid institutional email "{raw_email}".')
            elif raw_email in existing_emails:
                row_errors.append(f'Email "{raw_email}" already exists in the system or sheet.')

        # Personal Email
        raw_personal_email = data.get('personal_email', '').lower()
        if raw_personal_email and not EMAIL_RE.match(raw_personal_email):
            row_errors.append(f'Invalid personal email "{raw_personal_email}".')

        if row_errors:
            errors.append({'row': row_num, 'name': row_label, 'reason': ' '.join(row_errors)})
            continue

        # Generate sequential, collision-free Registration ID
        yy = str(adm_year)[-2:]
        prefix = f'{univ_code}{yy}{course_code}'
        if prefix not in prefix_counters:
            prefix_counters[prefix] = _build_prefix_counter(existing_reg_ids, prefix)
        prefix_counters[prefix] += 1
        reg_id = f'{prefix}{prefix_counters[prefix]:03d}'
        while reg_id in existing_reg_ids:
            prefix_counters[prefix] += 1
            reg_id = f'{prefix}{prefix_counters[prefix]:03d}'
        existing_reg_ids.add(reg_id)

        # Auto-generate institutional email if blank
        inst_email = raw_email or f'{reg_id.lower()}@{email_domain}'
        if not raw_email and inst_email in existing_emails:
            inst_email = f'{reg_id.lower()}.student@{email_domain}'
        existing_emails.add(inst_email)

        student = User(
            name=full_name,
            first_name=first_name,
            last_name=last_name,
            email=inst_email,
            password=hashed_default_pw,
            role='student',
            department=dept_name,
            semester=sem_val,
            cgpa=cgpa_val,
            registration_id=reg_id,
            course_code=course_code,
            admission_year=adm_year,
            gender=gender,
            dob=data.get('dob') or None,
            student_phone=data.get('student_phone') or None,
            parent_phone=data.get('parent_phone') or None,
            personal_email=raw_personal_email or None,
            permanent_address=data.get('permanent_address') or None,
            current_address=data.get('current_address') or None,
            category=category,
            status='active',
            must_change_password=True,
        )
        new_users.append(student)
        enrolled.append({
            'row': row_num,
            'name': full_name,
            'id': reg_id,
            'email': inst_email,
            'department': dept_name,
            'meta': f'{course_code} • Sem {sem_val}',
        })

    if new_users:
        db.session.add_all(new_users)
        db.session.flush()
        for stu in new_users:
            auto_enroll_student_subjects(stu)
        db.session.commit()

    return {
        'ok': True,
        'total_rows': len(rows),
        'enrolled_count': len(enrolled),
        'skipped_count': len(errors),
        'enrolled': enrolled,
        'errors': errors,
    }


def bulk_enroll_faculty(file_storage, bcrypt):
    """Parse an uploaded Excel/CSV sheet and bulk onboard valid Faculty & HODs."""
    headers, rows = _read_uploaded_rows(file_storage, preferred_sheet_name='Faculty')

    canonical_present = {FACULTY_HEADER_ALIASES.get(h) for h in headers if FACULTY_HEADER_ALIASES.get(h)}
    missing_cols = []
    if 'name' not in canonical_present:
        missing_cols.append('Full Name *')
    if 'department' not in canonical_present:
        missing_cols.append('Department *')
    if missing_cols:
        raise ValueError(
            'Uploaded file is missing required columns: ' + ', '.join(missing_cols) +
            '. Please download and use the latest Faculty Excel Template.'
        )

    if not rows:
        raise ValueError('No faculty records found below the header row.')

    inst = Institution.query.first()
    univ_code = (inst.code if inst else 'NU').upper()
    email_domain = (inst.domain if inst and inst.domain else 'pragati.edu').strip().lower()

    departments = Department.query.all()
    dept_lookup = {}
    dept_obj_by_name = {}
    for d in departments:
        dept_lookup[d.name.strip().lower()] = d.name
        dept_lookup[d.code.strip().lower()] = d.name
        dept_obj_by_name[d.name] = d
    valid_dept_names = [d.name for d in departments]

    existing_emails = {u.email.lower() for u in User.query.with_entities(User.email).all() if u.email}
    existing_emp_ids = {
        u.employee_id for u in User.query.with_entities(User.employee_id).all() if u.employee_id
    }
    prefix_counters = {}

    hashed_fac_pw = bcrypt.generate_password_hash('password123').decode('utf-8')
    hashed_hod_pw = bcrypt.generate_password_hash('admin123').decode('utf-8')
    current_year = date.today().year

    enrolled = []
    errors = []
    staged = []

    for row_num, row_vals in rows:
        data = _map_row(headers, row_vals, FACULTY_HEADER_ALIASES)

        name = data.get('name', '').strip()
        row_label = name or f'Row {row_num}'
        row_errors = []

        if not name:
            row_errors.append('Full Name is required.')

        # Role
        raw_role = (data.get('role') or 'faculty').strip().lower()
        if raw_role in ('teaching faculty', 'professor', 'instructor', 'staff'):
            role = 'faculty'
        elif raw_role in ('head of department', 'dept head'):
            role = 'hod'
        elif raw_role in VALID_FACULTY_ROLES:
            role = raw_role
        else:
            role = None
            row_errors.append(f'Invalid role "{raw_role}" (use "faculty" or "hod").')

        # Department
        raw_dept = data.get('department', '')
        dept_name = dept_lookup.get(raw_dept.lower()) if raw_dept else None
        if not raw_dept:
            row_errors.append('Department is required.')
        elif dept_lookup and not dept_name:
            row_errors.append(f'Unknown department "{raw_dept}" (valid: {", ".join(valid_dept_names)}).')
        elif not dept_lookup:
            dept_name = raw_dept

        # Designation
        raw_desig = data.get('designation', '')
        if raw_desig:
            matched_desig = next((d for d in VALID_DESIGNATIONS if d.lower() == raw_desig.lower()), raw_desig)
            designation = matched_desig
        else:
            designation = 'Head of Department' if role == 'hod' else 'Assistant Professor'

        # Experience
        exp_years = 0.0
        raw_exp = data.get('work_experience_years', '')
        if raw_exp:
            try:
                exp_years = _parse_float(raw_exp, 'Experience (Years)')
                if exp_years < 0 or exp_years > 70:
                    row_errors.append(f'Experience must be between 0 and 70 years (got {exp_years}).')
            except ValueError as e:
                row_errors.append(str(e))

        # Email
        raw_email = data.get('email', '').lower()
        if raw_email:
            if not EMAIL_RE.match(raw_email):
                row_errors.append(f'Invalid official email "{raw_email}".')
            elif raw_email in existing_emails:
                row_errors.append(f'Email "{raw_email}" already exists in the system or sheet.')

        if row_errors:
            errors.append({'row': row_num, 'name': row_label, 'reason': ' '.join(row_errors)})
            continue

        # Generate sequential Employee ID
        yy = str(current_year)[-2:]
        tag = 'HOD' if role == 'hod' else 'FAC'
        prefix = f'{univ_code}{yy}{tag}'
        if prefix not in prefix_counters:
            prefix_counters[prefix] = _build_prefix_counter(existing_emp_ids, prefix)
        prefix_counters[prefix] += 1
        emp_id = f'{prefix}{prefix_counters[prefix]:03d}'
        while emp_id in existing_emp_ids:
            prefix_counters[prefix] += 1
            emp_id = f'{prefix}{prefix_counters[prefix]:03d}'
        existing_emp_ids.add(emp_id)

        email = raw_email or f'{emp_id.lower()}@{email_domain}'
        if not raw_email and email in existing_emails:
            email = f'{emp_id.lower()}.staff@{email_domain}'
        existing_emails.add(email)

        fac = User(
            name=name,
            email=email,
            password=hashed_hod_pw if role == 'hod' else hashed_fac_pw,
            role=role,
            department=dept_name,
            employee_id=emp_id,
            phone=data.get('phone') or None,
            specialization=data.get('specialization') or None,
            qualifications=data.get('qualifications') or None,
            work_experience_years=exp_years,
            designation=designation,
            joining_date=data.get('joining_date') or None,
            status='active',
            must_change_password=True,
        )
        staged.append((fac, role, dept_name))
        enrolled.append({
            'row': row_num,
            'name': name,
            'id': emp_id,
            'email': email,
            'department': dept_name,
            'meta': f'{role.upper()} • {designation}',
        })

    if staged:
        db.session.add_all([item[0] for item in staged])
        db.session.flush()
        for fac, role, dept_name in staged:
            if role == 'hod' and dept_name in dept_obj_by_name:
                dept_obj_by_name[dept_name].hod_id = fac.id
        db.session.commit()

    return {
        'ok': True,
        'total_rows': len(rows),
        'enrolled_count': len(enrolled),
        'skipped_count': len(errors),
        'enrolled': enrolled,
        'errors': errors,
    }
