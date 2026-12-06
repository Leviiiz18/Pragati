"""Institutional Compliance, NAAC/NBA, Attendance Shortage, Hall Ticket, CIA, & Audit Excel Exports."""
import io
import math
from collections import defaultdict
from datetime import datetime

from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

from models import (
    AcademicTerm,
    AttendanceRecord,
    AuditLog,
    Course,
    Department,
    ExamResult,
    Institution,
    Subject,
    User,
)

THIN_BORDER = Border(
    left=Side(border_style='thin', color='CBD5E1'),
    right=Side(border_style='thin', color='CBD5E1'),
    top=Side(border_style='thin', color='CBD5E1'),
    bottom=Side(border_style='thin', color='CBD5E1'),
)


def compute_student_attendance_stats(student, records_by_student=None):
    """
    Compute real attendance stats for a student from AttendanceRecord rows when present,
    falling back to student.attendance_percentage if no session records exist yet.
    Returns dict: {attended, total, pct, deficit_classes, has_records}.
    """
    recs = records_by_student.get(student.id, []) if records_by_student is not None else (
        AttendanceRecord.query.filter_by(student_id=student.id).all()
    )
    if recs:
        total = len(recs)
        attended = sum(1 for r in recs if (r.status or '').lower() in ('present', 'late'))
        pct = round((attended / total) * 100.0, 1) if total else 0.0
        deficit = max(0, math.ceil(3 * total - 4 * attended)) if pct < 75.0 else 0
        return {
            'attended': attended,
            'total': total,
            'pct': pct,
            'deficit_classes': deficit,
            'has_records': True,
        }

    pct_val = student.attendance_percentage
    if pct_val is None:
        return {'attended': 0, 'total': 0, 'pct': None, 'deficit_classes': 0, 'has_records': False}

    pct = round(float(pct_val), 1)
    # Estimate recovery classes against a 40-session baseline when only aggregate % exists
    if pct < 75.0:
        est_total = 40
        est_att = round((pct / 100.0) * est_total)
        deficit = max(1, math.ceil(3 * est_total - 4 * est_att))
    else:
        deficit = 0
    return {'attended': 0, 'total': 0, 'pct': pct, 'deficit_classes': deficit, 'has_records': False}


def _records_map():
    grouped = defaultdict(list)
    for rec in AttendanceRecord.query.all():
        grouped[rec.student_id].append(rec)
    return grouped


def _inst_meta():
    inst = Institution.query.first()
    term = AcademicTerm.query.filter_by(is_active=True).first()
    return {
        'name': inst.name if inst else 'Pragati Institution',
        'code': inst.code if inst else 'PRG',
        'domain': inst.domain if inst and inst.domain else 'pragati.edu',
        'term': term.name if term else 'Current Academic Session',
        'generated_at': datetime.utcnow().strftime('%Y-%m-%d %H:%M UTC'),
    }


def _style_banner(ws, title, subtitle, num_cols):
    end_col = get_column_letter(max(1, num_cols))
    ws.merge_cells(f'A1:{end_col}1')
    ws['A1'] = title
    ws['A1'].font = Font(name='Calibri', size=14, bold=True, color='FFFFFF')
    ws['A1'].fill = PatternFill(start_color='1E293B', end_color='1E293B', fill_type='solid')
    ws['A1'].alignment = Alignment(horizontal='left', vertical='center', indent=1)
    ws.row_dimensions[1].height = 30

    ws.merge_cells(f'A2:{end_col}2')
    ws['A2'] = subtitle
    ws['A2'].font = Font(name='Calibri', size=10, italic=True, color='334155')
    ws['A2'].fill = PatternFill(start_color='EEF2FF', end_color='EEF2FF', fill_type='solid')
    ws['A2'].alignment = Alignment(horizontal='left', vertical='center', indent=1)
    ws.row_dimensions[2].height = 22


def _write_table_headers(ws, row_idx, headers, fill_hex='4338CA'):
    ws.row_dimensions[row_idx].height = 26
    for idx, text in enumerate(headers, start=1):
        c = ws.cell(row=row_idx, column=idx, value=text)
        c.fill = PatternFill(start_color=fill_hex, end_color=fill_hex, fill_type='solid')
        c.font = Font(name='Calibri', size=10, bold=True, color='FFFFFF')
        c.alignment = Alignment(horizontal='center', vertical='center', wrap_text=True)
        c.border = THIN_BORDER


def _write_row(ws, row_idx, values, highlight_hex=None):
    for idx, val in enumerate(values, start=1):
        c = ws.cell(row=row_idx, column=idx, value=val)
        c.font = Font(name='Calibri', size=10, color='0F172A')
        c.alignment = Alignment(vertical='center', wrap_text=True)
        c.border = THIN_BORDER
        if highlight_hex:
            c.fill = PatternFill(start_color=highlight_hex, end_color=highlight_hex, fill_type='solid')


def _auto_fit_columns(ws, widths):
    for idx, w in enumerate(widths, start=1):
        ws.column_dimensions[get_column_letter(idx)].width = w


def _filter_students(department=None, semester=None, include_graduated=False):
    q = User.query.filter_by(role='student')
    if not include_graduated:
        q = q.filter(User.status != 'graduated')
    if department and department != 'all':
        q = q.filter(User.department == department)
    if semester and str(semester) != 'all':
        try:
            q = q.filter(User.semester == int(semester))
        except ValueError:
            pass
    return q.order_by(User.department.asc(), User.semester.asc(), User.registration_id.asc()).all()


def _wb_to_bytes(wb):
    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    return buf


# ---------------------------------------------------------------------------
# 1. Attendance Shortage Roster (< 75%)
# ---------------------------------------------------------------------------
def build_attendance_shortage_xlsx(department=None, semester=None):
    meta = _inst_meta()
    students = _filter_students(department=department, semester=semester)
    rec_map = _records_map()

    wb = Workbook()
    ws = wb.active
    ws.title = 'Shortage Roster (<75%)'
    ws.freeze_panes = 'A5'

    headers = [
        'Registration ID', 'Student Name', 'Department', 'Program', 'Sem',
        'Attended / Total', 'Attendance %', 'Classes Needed (75%)',
        'Student Phone', 'Parent Phone', 'Official Email', 'Account Status',
    ]
    _style_banner(
        ws,
        f"{meta['name']} — Statutory Attendance Shortage Roster (< 75%)",
        f"Term: {meta['term']}  |  Generated: {meta['generated_at']}  |  Rule: UGC Mandatory 75% Attendance Cutoff",
        len(headers),
    )
    _write_table_headers(ws, 4, headers, fill_hex='BE123C')

    row_idx = 5
    for s in students:
        stats = compute_student_attendance_stats(s, rec_map)
        if stats['pct'] is None or stats['pct'] >= 75.0:
            continue
        att_str = f"{stats['attended']} / {stats['total']}" if stats['has_records'] else 'Aggregate'
        highlight = 'FFE4E6' if stats['pct'] < 65.0 else 'FEF3C7'
        _write_row(ws, row_idx, [
            s.registration_id or '—',
            s.name,
            s.department or '—',
            s.course_code or '—',
            s.semester or 1,
            att_str,
            f"{stats['pct']:.1f}%",
            stats['deficit_classes'],
            s.student_phone or s.phone or '—',
            s.parent_phone or '—',
            s.email,
            (s.status or 'active').upper(),
        ], highlight_hex=highlight)
        row_idx += 1

    if row_idx == 5:
        _write_row(ws, 5, ['All students meet the >= 75% attendance compliance threshold.'] + [''] * (len(headers) - 1), highlight_hex='DCFCE7')

    _auto_fit_columns(ws, [18, 24, 22, 12, 8, 16, 14, 20, 16, 16, 28, 15])
    return _wb_to_bytes(wb)


# ---------------------------------------------------------------------------
# 2. Exam Hall Ticket Eligibility Sheet
# ---------------------------------------------------------------------------
def build_hall_ticket_eligibility_xlsx(department=None, semester=None):
    meta = _inst_meta()
    students = _filter_students(department=department, semester=semester)
    rec_map = _records_map()

    wb = Workbook()
    ws = wb.active
    ws.title = 'Hall Ticket Eligibility'
    ws.freeze_panes = 'A5'

    headers = [
        'Registration ID', 'Student Name', 'Department', 'Program', 'Sem',
        'Attendance %', 'Fee Status', 'Account Status', 'Hall Ticket Verdict', 'Remarks',
    ]
    _style_banner(
        ws,
        f"{meta['name']} — Examination Hall Ticket Eligibility Sheet",
        f"Term: {meta['term']}  |  Generated: {meta['generated_at']}",
        len(headers),
    )
    _write_table_headers(ws, 4, headers, fill_hex='1E40AF')

    dept_stats = defaultdict(lambda: {'total': 0, 'eligible': 0, 'detained': 0, 'hold': 0})

    row_idx = 5
    for s in students:
        stats = compute_student_attendance_stats(s, rec_map)
        pct = stats['pct']
        dept_key = s.department or 'Unassigned'
        dept_stats[dept_key]['total'] += 1

        if (s.status or 'active').lower() == 'suspended':
            verdict = 'HOLD (SUSPENDED)'
            remark = 'Administrative hold active'
            hl = 'FFE4E6'
            dept_stats[dept_key]['hold'] += 1
        elif pct is not None and pct < 75.0:
            verdict = 'DETAINED / CONDONATION'
            remark = f"Shortage: attend {stats['deficit_classes']} class(es) or submit condonation"
            hl = 'FEF3C7'
            dept_stats[dept_key]['detained'] += 1
        else:
            verdict = 'ELIGIBLE'
            remark = 'Cleared for examination hall ticket'
            hl = 'ECFDF5'
            dept_stats[dept_key]['eligible'] += 1

        _write_row(ws, row_idx, [
            s.registration_id or '—',
            s.name,
            dept_key,
            s.course_code or '—',
            s.semester or 1,
            f"{pct:.1f}%" if pct is not None else 'N/A',
            s.fee_status or 'Clear',
            (s.status or 'active').upper(),
            verdict,
            remark,
        ], highlight_hex=hl)
        row_idx += 1

    _auto_fit_columns(ws, [18, 24, 22, 12, 8, 14, 12, 15, 24, 42])

    # Sheet 2: Department Summary
    ws_sum = wb.create_sheet(title='Department Summary')
    sum_headers = ['Department', 'Total Students', 'Eligible', 'Detained (<75%)', 'Suspended Hold', 'Eligibility Rate %']
    _style_banner(ws_sum, f"{meta['name']} — Departmental Eligibility Summary", f"Term: {meta['term']}", len(sum_headers))
    _write_table_headers(ws_sum, 4, sum_headers, fill_hex='334155')
    r = 5
    for d_name, st in sorted(dept_stats.items()):
        rate = round((st['eligible'] / st['total']) * 100.0, 1) if st['total'] else 0.0
        _write_row(ws_sum, r, [d_name, st['total'], st['eligible'], st['detained'], st['hold'], f'{rate:.1f}%'])
        r += 1
    _auto_fit_columns(ws_sum, [26, 16, 14, 18, 16, 18])

    return _wb_to_bytes(wb)


# ---------------------------------------------------------------------------
# 3. CIA & GPA Transcript Pack
# ---------------------------------------------------------------------------
def build_cia_grades_xlsx(department=None, semester=None):
    meta = _inst_meta()
    students = _filter_students(department=department, semester=semester, include_graduated=True)
    student_ids = {s.id for s in students}

    wb = Workbook()

    # Sheet 1: Student CGPA Roster
    ws_gpa = wb.active
    ws_gpa.title = 'Student CGPA Roster'
    ws_gpa.freeze_panes = 'A5'
    gpa_headers = ['Registration ID', 'Student Name', 'Department', 'Program', 'Semester', 'CGPA', 'Placement Status', 'Account Status']
    _style_banner(ws_gpa, f"{meta['name']} — CIA & GPA Institutional Transcript Roster", f"Term: {meta['term']}  |  Generated: {meta['generated_at']}", len(gpa_headers))
    _write_table_headers(ws_gpa, 4, gpa_headers, fill_hex='4338CA')

    row_idx = 5
    for s in students:
        _write_row(ws_gpa, row_idx, [
            s.registration_id or '—',
            s.name,
            s.department or '—',
            s.course_code or '—',
            s.semester or 1,
            round(s.cgpa, 2) if s.cgpa is not None else 'N/A',
            s.placement_status or 'Eligible',
            (s.status or 'active').upper(),
        ])
        row_idx += 1
    _auto_fit_columns(ws_gpa, [18, 24, 22, 12, 11, 10, 18, 15])

    # Sheet 2: Detailed Exam / CIA Marks
    ws_res = wb.create_sheet(title='CIA & Exam Marks')
    ws_res.freeze_panes = 'A5'
    res_headers = ['Registration ID', 'Student Name', 'Subject Code', 'Subject Name', 'Assessment', 'Type', 'Marks Obtained', 'Max Marks', 'Percentage', 'Grade']
    _style_banner(ws_res, f"{meta['name']} — Continuous Internal Assessment (CIA) & Exam Marksheet", f"Term: {meta['term']}", len(res_headers))
    _write_table_headers(ws_res, 4, res_headers, fill_hex='0F766E')

    results = ExamResult.query.all()
    r = 5
    for er in results:
        if er.student_id not in student_ids:
            continue
        exam = er.exam
        subj = exam.subject if exam else None
        stu = er.student
        max_m = exam.max_marks if exam and exam.max_marks else 100.0
        pct = round((er.marks_obtained / max_m) * 100.0, 1) if max_m else 0.0
        _write_row(ws_res, r, [
            stu.registration_id if stu else '—',
            stu.name if stu else '—',
            subj.code if subj else '—',
            subj.name if subj else '—',
            exam.title if exam else '—',
            exam.type if exam else 'Internal',
            er.marks_obtained,
            max_m,
            f'{pct:.1f}%',
            er.grade or '—',
        ])
        r += 1
    if r == 5:
        _write_row(ws_res, 5, ['No individual exam/CIA marks recorded for the selected filters yet.'] + [''] * (len(res_headers) - 1))
    _auto_fit_columns(ws_res, [18, 24, 14, 26, 24, 12, 15, 12, 12, 10])

    return _wb_to_bytes(wb)


# ---------------------------------------------------------------------------
# 4. NAAC / NBA Accreditation Compliance Pack (Multi-Sheet)
# ---------------------------------------------------------------------------
def build_naac_compliance_pack_xlsx():
    meta = _inst_meta()
    all_students = User.query.filter_by(role='student').order_by(User.department.asc(), User.registration_id.asc()).all()
    all_staff = User.query.filter(User.role.in_(['faculty', 'hod'])).order_by(User.department.asc(), User.name.asc()).all()
    depts = Department.query.order_by(Department.name.asc()).all()
    courses = Course.query.order_by(Course.code.asc()).all()
    subjects_count = Subject.query.count()
    rec_map = _records_map()

    active_students = [s for s in all_students if (s.status or 'active') == 'active']
    graduated_students = [s for s in all_students if s.status == 'graduated']
    suspended_students = [s for s in all_students if s.status == 'suspended']
    active_staff = [f for f in all_staff if (f.status or 'active') == 'active']

    att_vals = []
    compliant_count = 0
    for s in active_students:
        st = compute_student_attendance_stats(s, rec_map)
        if st['pct'] is not None:
            att_vals.append(st['pct'])
            if st['pct'] >= 75.0:
                compliant_count += 1
    avg_att = round(sum(att_vals) / len(att_vals), 1) if att_vals else 0.0
    comp_rate = round((compliant_count / len(att_vals)) * 100.0, 1) if att_vals else 100.0
    sfr = f"{round(len(active_students) / len(active_staff), 1)} : 1" if active_staff else 'N/A'

    wb = Workbook()

    # Sheet 1: Institutional Overview (Criteria 1, 2 & 6 Summary)
    ws1 = wb.active
    ws1.title = 'Institutional Overview'
    _style_banner(
        ws1,
        f"{meta['name']} — NAAC / NBA Institutional Compliance Binder",
        f"Campus Code: {meta['code']}  |  Term: {meta['term']}  |  Generated: {meta['generated_at']}",
        3,
    )
    _write_table_headers(ws1, 4, ['Metric / NAAC Indicator', 'Value', 'Notes'], fill_hex='1E293B')
    overview_rows = [
        ('Institution Name', meta['name'], f"Code: {meta['code']} | Domain: @{meta['domain']}"),
        ('Active Academic Term', meta['term'], 'Current reporting cycle'),
        ('Total Departments', len(depts), ', '.join(d.name for d in depts) or '—'),
        ('Degree Programs / Courses', len(courses), ', '.join(c.code for c in courses) or '—'),
        ('Total Curriculum Subjects', subjects_count, 'Structured syllabus modules'),
        ('Active Students', len(active_students), f"Graduated: {len(graduated_students)} | Suspended: {len(suspended_students)}"),
        ('Active Academic Staff (Faculty & HODs)', len(active_staff), f"Total on record: {len(all_staff)}"),
        ('Student-Faculty Ratio (SFR)', sfr, 'NAAC Criterion 2.4 indicator'),
        ('Average Campus Attendance', f'{avg_att:.1f}%', 'Computed from AttendanceRecord / student telemetry'),
        ('Students Meeting >= 75% Rule', f'{comp_rate:.1f}% ({compliant_count}/{len(att_vals)})', 'UGC statutory compliance rate'),
    ]
    for idx, row_vals in enumerate(overview_rows, start=5):
        _write_row(ws1, idx, row_vals)
    _auto_fit_columns(ws1, [36, 26, 52])

    # Sheet 2: Faculty Roster & Qualifications (Criterion 2.4)
    ws2 = wb.create_sheet(title='Faculty Qualifications')
    ws2.freeze_panes = 'A5'
    f_headers = ['Employee ID', 'Name', 'Role', 'Department', 'Designation', 'Qualifications', 'Specialization', 'Experience (Yrs)', 'Joining Date', 'Status']
    _style_banner(ws2, f"{meta['name']} — Faculty Roster & Qualifications (NAAC 2.4)", f"Generated: {meta['generated_at']}", len(f_headers))
    _write_table_headers(ws2, 4, f_headers, fill_hex='4338CA')
    for idx, f in enumerate(all_staff, start=5):
        _write_row(ws2, idx, [
            f.employee_id or '—',
            f.name,
            f.role.upper(),
            f.department or '—',
            f.designation or '—',
            f.qualifications or '—',
            f.specialization or '—',
            f.work_experience_years or 0.0,
            f.joining_date or '—',
            (f.status or 'active').upper(),
        ])
    _auto_fit_columns(ws2, [16, 24, 10, 22, 22, 24, 24, 16, 15, 12])

    # Sheet 3: Student Demographics (Criterion 2.1 / 2.2)
    ws3 = wb.create_sheet(title='Student Demographics')
    ws3.freeze_panes = 'A5'
    d_headers = ['Department', 'Total Active', 'Male', 'Female', 'Other', 'General', 'OBC', 'SC', 'ST']
    _style_banner(ws3, f"{meta['name']} — Student Enrollment & Diversity Matrix (NAAC 2.1)", f"Generated: {meta['generated_at']}", len(d_headers))
    _write_table_headers(ws3, 4, d_headers, fill_hex='0F766E')
    demo = defaultdict(lambda: defaultdict(int))
    for s in active_students:
        dk = s.department or 'Unassigned'
        demo[dk]['total'] += 1
        demo[dk][f"g_{(s.gender or 'Other').lower()}"] += 1
        demo[dk][f"c_{(s.category or 'General').lower()}"] += 1
    for idx, (dk, c) in enumerate(sorted(demo.items()), start=5):
        _write_row(ws3, idx, [
            dk, c['total'], c['g_male'], c['g_female'], c['g_other'],
            c['c_general'], c['c_obc'], c['c_sc'], c['c_st'],
        ])
    _auto_fit_columns(ws3, [26, 14, 10, 10, 10, 12, 10, 10, 10])

    # Sheet 4: Audit Trail Extract (Criterion 6 Governance)
    ws4 = wb.create_sheet(title='Audit Trail Extract')
    ws4.freeze_panes = 'A5'
    a_headers = ['Timestamp (UTC)', 'Actor', 'Role', 'Action', 'Entity Type', 'Entity ID', 'Summary', 'IP Address']
    _style_banner(ws4, f"{meta['name']} — Institutional Governance Audit Trail (NAAC 6)", f"Latest 500 immutable events", len(a_headers))
    _write_table_headers(ws4, 4, a_headers, fill_hex='334155')
    logs = AuditLog.query.order_by(AuditLog.created_at.desc()).limit(500).all()
    for idx, lg in enumerate(logs, start=5):
        _write_row(ws4, idx, [
            lg.created_at.strftime('%Y-%m-%d %H:%M:%S') if lg.created_at else '—',
            lg.actor_name,
            lg.actor_role,
            lg.action,
            lg.entity_type,
            lg.entity_id or '—',
            lg.summary,
            lg.ip_address or '—',
        ])
    _auto_fit_columns(ws4, [20, 22, 14, 24, 14, 14, 48, 16])

    return _wb_to_bytes(wb)


# ---------------------------------------------------------------------------
# 5. Standalone Audit Trail Export
# ---------------------------------------------------------------------------
def build_audit_log_xlsx(limit=1000):
    meta = _inst_meta()
    wb = Workbook()
    ws = wb.active
    ws.title = 'Audit Log'
    ws.freeze_panes = 'A5'
    headers = ['ID', 'Timestamp (UTC)', 'Actor', 'Role', 'Action', 'Entity Type', 'Entity ID', 'Summary', 'Before', 'After', 'IP Address']
    _style_banner(ws, f"{meta['name']} — Immutable Audit Log Export", f"Generated: {meta['generated_at']}  |  Limit: {limit} latest events", len(headers))
    _write_table_headers(ws, 4, headers, fill_hex='1E293B')

    logs = AuditLog.query.order_by(AuditLog.created_at.desc()).limit(limit).all()
    for idx, lg in enumerate(logs, start=5):
        _write_row(ws, idx, [
            lg.id,
            lg.created_at.strftime('%Y-%m-%d %H:%M:%S') if lg.created_at else '—',
            lg.actor_name,
            lg.actor_role,
            lg.action,
            lg.entity_type,
            lg.entity_id or '—',
            lg.summary,
            lg.before_json or '',
            lg.after_json or '',
            lg.ip_address or '—',
        ])
    _auto_fit_columns(ws, [8, 20, 22, 14, 24, 14, 14, 42, 30, 30, 16])
    return _wb_to_bytes(wb)
