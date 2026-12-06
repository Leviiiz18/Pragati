from datetime import date, datetime
from flask import Blueprint, render_template, request, flash, redirect, url_for, jsonify, send_file
from flask_login import login_required, current_user
from flask_bcrypt import Bcrypt
from sqlalchemy import func

from models import (
    db, User, Department, Course, FeeRecord, PlacementDrive, Institution,
    Enrollment, AttendanceRecord, DocumentRequest, PlacementApplication,
    ExamResult, AIRiskAlert, Subject, StudentNote, Notification,
    AcademicTerm, AuditLog
)
from services.audit import auto_enroll_student_subjects, log_audit
from services.bulk_enrollment import (
    STUDENT_COLUMNS,
    FACULTY_COLUMNS,
    build_student_template_bytes,
    build_faculty_template_bytes,
    bulk_enroll_students,
    bulk_enroll_faculty,
)
from services.compliance_exports import (
    build_attendance_shortage_xlsx,
    build_audit_log_xlsx,
    build_cia_grades_xlsx,
    build_hall_ticket_eligibility_xlsx,
    build_naac_compliance_pack_xlsx,
    compute_student_attendance_stats,
)
from services.mailer import send_attendance_warning_email, send_welcome_email

super_admin_bp = Blueprint('super_admin', __name__)
bcrypt = Bcrypt()


@super_admin_bp.before_request
@login_required
def check_permission():
    if current_user.role not in ['super_admin', 'principal']:
        flash('Unauthorized access to Executive Super Admin Portal.', 'danger')
        return redirect(url_for('auth.login'))


def _get_institution():
    return Institution.query.first() or Institution(
        name='Pragati Institution',
        code='PRG',
        domain='pragati.edu',
        address='',
    )


def generate_registration_id(course_code='UCA', admission_year=2026):
    inst = Institution.query.first()
    univ_code = inst.code if inst else 'PRG'
    yy = str(admission_year)[-2:]
    prefix = f'{univ_code.upper()}{yy}{course_code.upper()}'

    existing_students = User.query.filter(User.registration_id.like(f'{prefix}%')).all()
    max_num = 0
    for s in existing_students:
        if s.registration_id and s.registration_id.startswith(prefix):
            suffix = s.registration_id[len(prefix):]
            if suffix.isdigit():
                max_num = max(max_num, int(suffix))
    return f'{prefix}{max_num + 1:03d}'


def generate_employee_id(dept_code='CSE', joining_year=2026, role='faculty'):
    inst = Institution.query.first()
    univ_code = inst.code if inst else 'PRG'
    yy = str(joining_year)[-2:]
    tag = 'HOD' if role == 'hod' else 'FAC'
    prefix = f'{univ_code.upper()}{yy}{tag}'

    existing_staff = User.query.filter(User.employee_id.like(f'{prefix}%')).all()
    max_num = 0
    for staff in existing_staff:
        if staff.employee_id and staff.employee_id.startswith(prefix):
            suffix = staff.employee_id[len(prefix):]
            if suffix.isdigit():
                max_num = max(max_num, int(suffix))
    return f'{prefix}{max_num + 1:03d}'


def delete_user_cascading(user_id):
    user = db.session.get(User, int(user_id)) if user_id else None
    if not user:
        return False, 'User not found'

    before_snap = {
        'name': user.name,
        'email': user.email,
        'role': user.role,
        'department': user.department,
        'id_code': user.registration_id or user.employee_id,
    }

    if user.role == 'student':
        Enrollment.query.filter_by(student_id=user.id).delete()
        FeeRecord.query.filter_by(student_id=user.id).delete()
        DocumentRequest.query.filter_by(student_id=user.id).delete()
        PlacementApplication.query.filter_by(student_id=user.id).delete()
        AttendanceRecord.query.filter_by(student_id=user.id).delete()
        ExamResult.query.filter_by(student_id=user.id).delete()
        AIRiskAlert.query.filter_by(student_id=user.id).delete()
        StudentNote.query.filter_by(student_id=user.id).delete()

    Notification.query.filter_by(user_id=user.id).delete()

    if user.role in ['faculty', 'hod']:
        subjects = Subject.query.filter_by(faculty_id=user.id).all()
        for subj in subjects:
            subj.faculty_id = None
        for dept in Department.query.filter_by(hod_id=user.id).all():
            dept.hod_id = None

    name = user.name
    role = user.role
    reg_id = user.registration_id or user.employee_id or f'User {user.id}'
    db.session.delete(user)
    log_audit(
        action=f'{role}.deleted',
        entity_type='student' if role == 'student' else 'faculty',
        entity_id=reg_id,
        summary=f'Deleted {role} {name} ({reg_id})',
        before=before_snap,
    )
    db.session.commit()
    return True, f'{name} ({reg_id}) deleted successfully'


@super_admin_bp.route('/profile', methods=['GET', 'POST'])
def profile():
    inst = _get_institution()
    if request.method == 'POST':
        action = request.form.get('action')
        if action == 'update_profile':
            current_user.phone = request.form.get('phone', current_user.phone)
            current_user.personal_email = request.form.get('personal_email', current_user.personal_email)
            current_user.current_address = request.form.get('current_address', current_user.current_address)
            log_audit('admin.profile_updated', 'user', current_user.id, f'Updated profile for {current_user.name}')
            db.session.commit()
            flash('Executive Admin credentials updated successfully.', 'success')
            return redirect(url_for('super_admin.profile'))
    return render_template('super_admin/profile.html', institution=inst)


@super_admin_bp.route('/dashboard', methods=['GET', 'POST'])
def dashboard():
    inst = Institution.query.first()
    if not inst:
        inst = Institution(name='Pragati Institution', code='PRG', domain='pragati.edu')
        db.session.add(inst)
        db.session.commit()

    if request.method == 'POST':
        action = request.form.get('action')

        if action == 'update_institution':
            before = {'name': inst.name, 'code': inst.code, 'domain': inst.domain}
            inst.name = (request.form.get('name') or inst.name).strip()
            inst.code = (request.form.get('code') or inst.code).strip().upper()
            if request.form.get('domain'):
                inst.domain = request.form.get('domain').strip().lower()
            inst.address = (request.form.get('address') or inst.address or '').strip()
            log_audit(
                'institution.updated', 'institution', inst.id,
                f'Updated institution details: {inst.name} ({inst.code})',
                before=before, after={'name': inst.name, 'code': inst.code, 'domain': inst.domain},
            )
            db.session.commit()
            flash(f'Institution details updated: {inst.name} ({inst.code})', 'success')
            return redirect(url_for('super_admin.dashboard'))

        elif action == 'add_department':
            d_name = (request.form.get('name') or '').strip()
            d_code = (request.form.get('code') or '').strip().upper()
            if not d_name or not d_code:
                flash('Department Name and Code are required.', 'danger')
            elif Department.query.filter((func.lower(Department.name) == d_name.lower()) | (func.upper(Department.code) == d_code)).first():
                flash(f'Department "{d_name}" or code "{d_code}" already exists.', 'warning')
            else:
                new_d = Department(name=d_name, code=d_code)
                db.session.add(new_d)
                log_audit('department.created', 'department', d_code, f'Created department {d_name} ({d_code})')
                db.session.commit()
                flash(f'Department {d_name} ({d_code}) added.', 'success')
            return redirect(url_for('super_admin.dashboard'))

        elif action == 'add_course':
            c_name = (request.form.get('name') or '').strip()
            c_code = (request.form.get('code') or 'UCA').strip().upper()
            dept = (request.form.get('department') or 'Computer Science').strip()
            if not c_name or not c_code:
                flash('Course Name and Code are required.', 'danger')
            elif Course.query.filter(func.upper(Course.code) == c_code).first():
                flash(f'Course code "{c_code}" already exists.', 'warning')
            else:
                new_c = Course(name=c_name, code=c_code, department=dept)
                db.session.add(new_c)
                log_audit('course.created', 'course', c_code, f'Added degree program {c_name} ({c_code}) under {dept}')
                db.session.commit()
                flash(f'Course {c_name} ({c_code}) added to institutional catalog.', 'success')
            return redirect(url_for('super_admin.dashboard'))

        elif action == 'post_notice':
            title = (request.form.get('title') or '').strip()
            message = (request.form.get('message') or '').strip()
            target_role = request.form.get('target_role', 'all')
            if title and message:
                if target_role == 'all':
                    recipients = User.query.filter(User.role != 'platform_admin').all()
                else:
                    recipients = User.query.filter_by(role=target_role).all()
                for r in recipients:
                    db.session.add(Notification(user_id=r.id, title=title, message=message))
                log_audit(
                    'notice.broadcast', 'notification', target_role,
                    f'Broadcasted "{title}" to {len(recipients)} user(s) ({target_role})',
                )
                db.session.commit()
                flash(f'Institutional notice "{title}" broadcasted to {len(recipients)} user(s).', 'success')
            return redirect(url_for('super_admin.dashboard'))

    students = User.query.filter_by(role='student').order_by(User.id.desc()).all()
    faculties = User.query.filter(User.role.in_(['faculty', 'hod'])).order_by(User.name.asc()).all()
    departments = Department.query.order_by(Department.name.asc()).all()
    courses = Course.query.order_by(Course.code.asc()).all()
    active_term = AcademicTerm.query.filter_by(is_active=True).first()

    total_students = len(students)
    active_students = sum(1 for s in students if (s.status or 'active') == 'active')
    suspended_students = sum(1 for s in students if s.status == 'suspended')

    total_faculty = sum(1 for f in faculties if f.role == 'faculty')
    total_hods = sum(1 for f in faculties if f.role == 'hod')

    # Real institutional metrics (no hardcoded mock fallbacks)
    total_fees_collected = round(sum((f.paid_amount or 0.0) for f in FeeRecord.query.all()), 2)
    placements_count = PlacementDrive.query.filter_by(status='Active').count()

    att_values = [float(s.attendance_percentage) for s in students if s.attendance_percentage is not None and (s.status or 'active') != 'graduated']
    avg_attendance = round(sum(att_values) / len(att_values), 1) if att_values else 0.0
    at_risk_students = [
        s for s in students
        if (s.status or 'active') != 'graduated'
        and ((s.attendance_percentage is not None and s.attendance_percentage < 75.0) or s.status == 'suspended')
    ]
    placement_ready = sum(
        1 for s in students
        if (s.status or 'active') == 'active'
        and (s.cgpa or 0) >= 7.5
        and (s.attendance_percentage or 0) >= 75.0
    )
    total_subjects = Subject.query.count()

    return render_template(
        'super_admin/dashboard.html',
        institution=inst,
        active_term=active_term,
        students=students,
        faculties=faculties,
        departments=departments,
        courses=courses,
        total_students=total_students,
        active_students=active_students,
        suspended_students=suspended_students,
        total_faculty=total_faculty,
        total_hods=total_hods,
        total_fees_collected=total_fees_collected,
        placements_count=placements_count,
        today_date=date.today(),
        avg_attendance=avg_attendance,
        at_risk_students=at_risk_students,
        placement_ready=placement_ready,
        total_subjects=total_subjects,
    )


# ---------------------------------------------------------------------------
# Dedicated Full Management Pages: Students & Academic Lifecycle
# ---------------------------------------------------------------------------
@super_admin_bp.route('/students', methods=['GET', 'POST'])
def students():
    if request.method == 'POST':
        action = request.form.get('action')

        if action == 'add_student':
            first_name = (request.form.get('first_name') or '').strip()
            last_name = (request.form.get('last_name') or '').strip()
            full_name = f'{first_name} {last_name}'.strip() or (request.form.get('name') or 'Student').strip()

            dept = (request.form.get('department') or 'Computer Science').strip()
            course_code = (request.form.get('course_code') or 'UCA').strip().upper()
            sem = int(request.form.get('semester', 1))
            adm_year = int(request.form.get('admission_year', date.today().year))

            reg_id = generate_registration_id(course_code=course_code, admission_year=adm_year)
            inst_obj = _get_institution()
            email_domain = (inst_obj.domain or 'pragati.edu').strip().lower()
            inst_email = (request.form.get('email') or f'{reg_id.lower()}@{email_domain}').strip().lower()

            if User.query.filter(func.lower(User.email) == inst_email).first():
                inst_email = f'{reg_id.lower()}.student@{email_domain}'

            hashed_pw = bcrypt.generate_password_hash('password123').decode('utf-8')
            cgpa_val = None if sem == 1 else request.form.get('cgpa', type=float, default=None)

            new_student = User(
                name=full_name,
                first_name=first_name,
                last_name=last_name,
                email=inst_email,
                password=hashed_pw,
                role='student',
                department=dept,
                semester=sem,
                cgpa=cgpa_val,
                registration_id=reg_id,
                course_code=course_code,
                admission_year=adm_year,
                gender=request.form.get('gender', 'Male'),
                dob=request.form.get('dob'),
                student_phone=request.form.get('student_phone'),
                parent_phone=request.form.get('parent_phone'),
                personal_email=request.form.get('personal_email'),
                permanent_address=request.form.get('permanent_address'),
                current_address=request.form.get('current_address'),
                category=request.form.get('category', 'General'),
                status='active',
                must_change_password=True,
            )
            db.session.add(new_student)
            db.session.flush()
            enrolled_subjs = auto_enroll_student_subjects(new_student)
            log_audit(
                'student.enrolled', 'student', reg_id,
                f'Enrolled student {full_name} ({reg_id}, {course_code} Sem {sem}); auto-linked {enrolled_subjs} subject(s)',
                after={'registration_id': reg_id, 'department': dept, 'course_code': course_code, 'semester': sem},
            )
            db.session.commit()
            send_welcome_email(new_student, 'password123', url_for('auth.login', _external=True), inst_obj.name)
            flash(f'Student {full_name} enrolled! Registration ID: {reg_id} ({enrolled_subjs} subject(s) auto-linked)', 'success')
            return redirect(url_for('super_admin.students'))

        elif action == 'edit_student':
            student_id = request.form.get('student_id') or request.form.get('user_id')
            student = db.session.get(User, int(student_id)) if student_id else None
            if student and student.role == 'student':
                before = {
                    'name': student.name, 'email': student.email, 'department': student.department,
                    'course_code': student.course_code, 'semester': student.semester,
                    'cgpa': student.cgpa, 'status': student.status,
                }
                student.name = (request.form.get('name') or student.name).strip()
                new_email = (request.form.get('email') or student.email).strip().lower()
                if new_email != student.email and User.query.filter(func.lower(User.email) == new_email).first():
                    flash(f'Email "{new_email}" is already in use by another account.', 'danger')
                    return redirect(url_for('super_admin.students'))
                student.email = new_email
                student.department = request.form.get('department', student.department)
                student.course_code = (request.form.get('course_code') or student.course_code or 'UCA').upper()
                student.semester = int(request.form.get('semester', student.semester or 1))
                if request.form.get('cgpa'):
                    student.cgpa = float(request.form.get('cgpa'))
                student.student_phone = request.form.get('student_phone', student.student_phone)
                student.status = request.form.get('status', student.status)
                auto_enroll_student_subjects(student)
                log_audit(
                    'student.updated', 'student', student.registration_id or student.id,
                    f'Updated record for {student.name} ({student.registration_id})',
                    before=before,
                    after={
                        'name': student.name, 'email': student.email, 'department': student.department,
                        'course_code': student.course_code, 'semester': student.semester,
                        'cgpa': student.cgpa, 'status': student.status,
                    },
                )
                db.session.commit()
                flash(f'Student records for {student.name} ({student.registration_id}) updated successfully.', 'success')
            return redirect(url_for('super_admin.students'))

        elif action == 'delete_student':
            student_id = request.form.get('student_id') or request.form.get('user_id')
            success, msg = delete_user_cascading(student_id)
            flash(msg, 'warning' if success else 'danger')
            return redirect(url_for('super_admin.students'))

        elif action == 'suspend_student':
            student_id = request.form.get('student_id') or request.form.get('user_id')
            student = db.session.get(User, int(student_id)) if student_id else None
            if student and student.role == 'student':
                prev = student.status or 'active'
                student.status = 'suspended' if prev == 'active' else 'active'
                log_audit(
                    'student.status_changed', 'student', student.registration_id or student.id,
                    f'Changed status for {student.name}: {prev} -> {student.status}',
                    before={'status': prev}, after={'status': student.status},
                )
                db.session.commit()
                flash(f'Student {student.name} status updated to {student.status.upper()}.', 'info')
            return redirect(url_for('super_admin.students'))

        elif action == 'promote_student':
            student_id = request.form.get('student_id') or request.form.get('user_id')
            student = db.session.get(User, int(student_id)) if student_id else None
            if student and student.role == 'student':
                prev_sem = student.semester or 1
                student.semester = min(8, prev_sem + 1)
                linked = auto_enroll_student_subjects(student)
                log_audit(
                    'student.promoted', 'student', student.registration_id or student.id,
                    f'Promoted {student.name} from Sem {prev_sem} to Sem {student.semester} (+{linked} subjects)',
                    before={'semester': prev_sem}, after={'semester': student.semester},
                )
                db.session.commit()
                flash(f'Student {student.name} promoted to Semester {student.semester}.', 'success')
            return redirect(url_for('super_admin.students'))

        elif action == 'bulk_promote':
            from_sem = request.form.get('from_semester', type=int)
            course_filter = (request.form.get('course_code') or 'all').strip().upper()
            dept_filter = (request.form.get('department') or 'all').strip()
            mode = (request.form.get('rollover_mode') or 'promote').strip().lower()

            if not from_sem or from_sem < 1 or from_sem > 8:
                flash('Please choose a valid semester (1–8) for bulk rollover.', 'danger')
                return redirect(url_for('super_admin.students'))

            q = User.query.filter_by(role='student', semester=from_sem, status='active')
            if course_filter != 'ALL':
                q = q.filter(func.upper(User.course_code) == course_filter)
            if dept_filter.lower() != 'all':
                q = q.filter(User.department == dept_filter)
            targets = q.all()

            if not targets:
                flash(f'No active students found in Semester {from_sem} matching those filters.', 'warning')
                return redirect(url_for('super_admin.students'))

            if mode == 'graduate':
                for stu in targets:
                    stu.status = 'graduated'
                log_audit(
                    'student.bulk_graduated', 'student', f'sem-{from_sem}',
                    f'Graduated {len(targets)} Sem {from_sem} student(s) (Dept: {dept_filter}, Program: {course_filter})',
                    after={'graduated_count': len(targets), 'from_semester': from_sem},
                )
                db.session.commit()
                flash(f'Graduated & archived {len(targets)} student(s) from Semester {from_sem} as Alumni.', 'success')
            else:
                if from_sem >= 8:
                    flash('Semester 8 students cannot be promoted further — use "Graduate / Archive as Alumni" instead.', 'warning')
                    return redirect(url_for('super_admin.students'))
                total_linked = 0
                for stu in targets:
                    stu.semester = from_sem + 1
                    total_linked += auto_enroll_student_subjects(stu)
                log_audit(
                    'student.bulk_promoted', 'student', f'sem-{from_sem}-to-{from_sem + 1}',
                    f'Bulk promoted {len(targets)} student(s) from Sem {from_sem} to Sem {from_sem + 1} (+{total_linked} subject enrollments)',
                    after={'promoted_count': len(targets), 'from_semester': from_sem, 'to_semester': from_sem + 1},
                )
                db.session.commit()
                flash(f'Bulk promoted {len(targets)} student(s) from Semester {from_sem} to Semester {from_sem + 1}.', 'success')
            return redirect(url_for('super_admin.students'))

    # Server-side filtering, search, and pagination (scales to 10,000+ students)
    page = max(1, request.args.get('page', 1, type=int))
    per_page = min(100, max(10, request.args.get('per_page', 25, type=int)))
    q_text = (request.args.get('q') or '').strip()
    dept_filter = (request.args.get('dept') or 'all').strip()
    course_filter = (request.args.get('course') or 'all').strip()
    status_filter = (request.args.get('status') or 'all').strip().lower()
    sem_filter = (request.args.get('sem') or 'all').strip()

    base_q = User.query.filter_by(role='student')
    total_students = base_q.count()
    active_students = base_q.filter((User.status == 'active') | (User.status.is_(None))).count()
    suspended_students = base_q.filter(User.status == 'suspended').count()
    graduated_students = base_q.filter(User.status == 'graduated').count()

    avg_att_row = db.session.query(func.avg(User.attendance_percentage)).filter(
        User.role == 'student',
        User.attendance_percentage.isnot(None),
        (User.status != 'graduated') | (User.status.is_(None)),
    ).scalar()
    avg_attendance = round(float(avg_att_row), 1) if avg_att_row is not None else 0.0

    sem_counts = {i: 0 for i in range(1, 9)}
    for sem_val, cnt in db.session.query(User.semester, func.count(User.id)).filter(User.role == 'student').group_by(User.semester).all():
        if sem_val in sem_counts:
            sem_counts[sem_val] = cnt

    filtered_q = base_q
    if q_text:
        like_pat = f'%{q_text}%'
        filtered_q = filtered_q.filter(
            (User.name.ilike(like_pat))
            | (User.registration_id.ilike(like_pat))
            | (User.email.ilike(like_pat))
        )
    if dept_filter != 'all':
        filtered_q = filtered_q.filter(User.department == dept_filter)
    if course_filter != 'all':
        filtered_q = filtered_q.filter(func.upper(User.course_code) == course_filter.upper())
    if status_filter != 'all':
        if status_filter == 'active':
            filtered_q = filtered_q.filter((User.status == 'active') | (User.status.is_(None)))
        else:
            filtered_q = filtered_q.filter(User.status == status_filter)
    if sem_filter != 'all':
        try:
            filtered_q = filtered_q.filter(User.semester == int(sem_filter))
        except ValueError:
            pass

    pagination = filtered_q.order_by(User.id.desc()).paginate(page=page, per_page=per_page, error_out=False)
    departments = Department.query.order_by(Department.name.asc()).all()
    courses = Course.query.order_by(Course.code.asc()).all()

    return render_template(
        'super_admin/students.html',
        students=pagination.items,
        pagination=pagination,
        sem_counts=sem_counts,
        q_text=q_text,
        dept_filter=dept_filter,
        course_filter=course_filter,
        status_filter=status_filter,
        sem_filter=sem_filter,
        departments=departments,
        courses=courses,
        total_students=total_students,
        active_students=active_students,
        suspended_students=suspended_students,
        graduated_students=graduated_students,
        avg_attendance=avg_attendance,
        student_bulk_columns=STUDENT_COLUMNS,
    )


@super_admin_bp.route('/students/bulk-template')
def download_student_template():
    buf = build_student_template_bytes()
    return send_file(
        buf,
        mimetype='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
        as_attachment=True,
        download_name='Pragati_Student_Bulk_Template.xlsx',
    )


@super_admin_bp.route('/students/bulk-upload', methods=['POST'])
def bulk_upload_students():
    is_ajax = request.headers.get('X-Requested-With') == 'XMLHttpRequest' or request.accept_mimetypes.best == 'application/json'
    uploaded = request.files.get('excel_file')
    if not uploaded or not uploaded.filename:
        if is_ajax:
            return jsonify({'ok': False, 'error': 'Please choose an Excel (.xlsx) or CSV (.csv) file to upload.'}), 400
        flash('Please choose an Excel (.xlsx) or CSV (.csv) file to upload.', 'danger')
        return redirect(url_for('super_admin.students'))

    try:
        result = bulk_enroll_students(uploaded, bcrypt)
        if result.get('enrolled_count', 0) > 0:
            log_audit(
                'student.bulk_enrolled', 'student', f"batch-{result['enrolled_count']}",
                f"Bulk enrolled {result['enrolled_count']} student(s) from {uploaded.filename} ({result['skipped_count']} skipped)",
                after={'enrolled': result['enrolled_count'], 'skipped': result['skipped_count'], 'file': uploaded.filename},
                commit=True,
            )
    except ValueError as err:
        if is_ajax:
            return jsonify({'ok': False, 'error': str(err)}), 400
        flash(str(err), 'danger')
        return redirect(url_for('super_admin.students'))
    except Exception as err:
        db.session.rollback()
        if is_ajax:
            return jsonify({'ok': False, 'error': f'Import failed unexpectedly: {err}'}), 500
        flash(f'Import failed unexpectedly: {err}', 'danger')
        return redirect(url_for('super_admin.students'))

    if is_ajax:
        return jsonify(result), 200

    msg = f"Bulk enrollment finished: {result['enrolled_count']} student(s) enrolled"
    if result['skipped_count']:
        msg += f", {result['skipped_count']} row(s) skipped due to validation errors."
    else:
        msg += '.'
    flash(msg, 'success' if result['enrolled_count'] else 'warning')
    return redirect(url_for('super_admin.students'))


# ---------------------------------------------------------------------------
# Dedicated Full Management Pages: Faculty & HODs
# ---------------------------------------------------------------------------
@super_admin_bp.route('/faculty', methods=['GET', 'POST'])
def faculty():
    if request.method == 'POST':
        action = request.form.get('action')

        if action == 'add_faculty':
            name = (request.form.get('name') or 'Faculty Member').strip()
            role = (request.form.get('role') or 'faculty').strip().lower()
            if role not in ('faculty', 'hod'):
                role = 'faculty'
            dept = (request.form.get('department') or 'Computer Science').strip()
            email = (request.form.get('email') or '').strip().lower()
            phone = (request.form.get('phone') or '').strip()
            spec = (request.form.get('specialization') or '').strip()
            qualifications = (request.form.get('qualifications') or '').strip()
            designation = (request.form.get('designation') or ('Head of Department' if role == 'hod' else 'Assistant Professor')).strip()

            emp_id = generate_employee_id(dept_code='FAC', joining_year=date.today().year, role=role)
            inst_obj = _get_institution()
            email_domain = (inst_obj.domain or 'pragati.edu').strip().lower()
            if not email:
                email = f'{emp_id.lower()}@{email_domain}'

            if User.query.filter(func.lower(User.email) == email).first():
                flash(f'An account with email "{email}" already exists.', 'danger')
                return redirect(url_for('super_admin.faculty'))

            default_pw = 'admin123' if role == 'hod' else 'password123'
            hashed_pw = bcrypt.generate_password_hash(default_pw).decode('utf-8')

            new_fac = User(
                name=name,
                email=email,
                password=hashed_pw,
                role=role,
                department=dept,
                employee_id=emp_id,
                phone=phone,
                specialization=spec,
                qualifications=qualifications or None,
                designation=designation,
                status='active',
                must_change_password=True,
            )
            db.session.add(new_fac)
            db.session.flush()

            if role == 'hod':
                d_obj = Department.query.filter_by(name=dept).first()
                if d_obj:
                    d_obj.hod_id = new_fac.id

            log_audit(
                'faculty.onboarded', 'faculty', emp_id,
                f'Onboarded {role.upper()} {name} ({emp_id}) in {dept}',
                after={'employee_id': emp_id, 'role': role, 'department': dept, 'designation': designation},
            )
            db.session.commit()
            send_welcome_email(new_fac, default_pw, url_for('auth.login', _external=True), inst_obj.name)
            flash(f'{role.upper()} {name} onboarded! Employee ID: {emp_id}', 'success')
            return redirect(url_for('super_admin.faculty'))

        elif action == 'edit_faculty':
            faculty_id = request.form.get('faculty_id') or request.form.get('user_id')
            fac = db.session.get(User, int(faculty_id)) if faculty_id else None
            if fac and fac.role in ('faculty', 'hod'):
                before = {
                    'name': fac.name, 'email': fac.email, 'role': fac.role,
                    'department': fac.department, 'designation': fac.designation, 'status': fac.status,
                }
                new_email = (request.form.get('email') or fac.email).strip().lower()
                if new_email != fac.email and User.query.filter(func.lower(User.email) == new_email).first():
                    flash(f'Email "{new_email}" is already registered to another user.', 'danger')
                    return redirect(url_for('super_admin.faculty'))

                new_role = (request.form.get('role') or fac.role).strip().lower()
                if new_role not in ('faculty', 'hod'):
                    new_role = fac.role
                new_dept = (request.form.get('department') or fac.department).strip()

                # Detach old HOD link if role or department changed
                if fac.role == 'hod' and (new_role != 'hod' or new_dept != fac.department):
                    for d_old in Department.query.filter_by(hod_id=fac.id).all():
                        d_old.hod_id = None

                fac.name = (request.form.get('name') or fac.name).strip()
                fac.email = new_email
                fac.role = new_role
                fac.department = new_dept
                fac.designation = (request.form.get('designation') or fac.designation or 'Assistant Professor').strip()
                fac.phone = (request.form.get('phone') or '').strip() or None
                fac.specialization = (request.form.get('specialization') or '').strip() or None
                fac.qualifications = (request.form.get('qualifications') or '').strip() or None
                fac.status = request.form.get('status', fac.status or 'active')

                if new_role == 'hod':
                    d_new = Department.query.filter_by(name=new_dept).first()
                    if d_new:
                        d_new.hod_id = fac.id

                log_audit(
                    'faculty.updated', 'faculty', fac.employee_id or fac.id,
                    f'Updated academic staff record for {fac.name} ({fac.employee_id})',
                    before=before,
                    after={
                        'name': fac.name, 'email': fac.email, 'role': fac.role,
                        'department': fac.department, 'designation': fac.designation, 'status': fac.status,
                    },
                )
                db.session.commit()
                flash(f'Staff record for {fac.name} ({fac.employee_id}) updated successfully.', 'success')
            return redirect(url_for('super_admin.faculty'))

        elif action == 'delete_faculty':
            faculty_id = request.form.get('faculty_id') or request.form.get('user_id')
            success, msg = delete_user_cascading(faculty_id)
            flash(msg, 'warning' if success else 'danger')
            return redirect(url_for('super_admin.faculty'))

        elif action == 'suspend_faculty':
            faculty_id = request.form.get('faculty_id') or request.form.get('user_id')
            fac = db.session.get(User, int(faculty_id)) if faculty_id else None
            if fac:
                prev = fac.status or 'active'
                fac.status = 'suspended' if prev == 'active' else 'active'
                log_audit(
                    'faculty.status_changed', 'faculty', fac.employee_id or fac.id,
                    f'Changed status for {fac.name}: {prev} -> {fac.status}',
                    before={'status': prev}, after={'status': fac.status},
                )
                db.session.commit()
                flash(f'Faculty member {fac.name} status updated to {fac.status.upper()}.', 'info')
            return redirect(url_for('super_admin.faculty'))

    # Server-side filtering, search, and pagination
    page = max(1, request.args.get('page', 1, type=int))
    per_page = min(100, max(10, request.args.get('per_page', 25, type=int)))
    q_text = (request.args.get('q') or '').strip()
    dept_filter = (request.args.get('dept') or 'all').strip()
    role_filter = (request.args.get('role') or 'all').strip().lower()
    status_filter = (request.args.get('status') or 'all').strip().lower()

    base_q = User.query.filter(User.role.in_(['faculty', 'hod']))
    total_faculty = base_q.filter(User.role == 'faculty').count()
    total_hods = base_q.filter(User.role == 'hod').count()
    active_staff = base_q.filter((User.status == 'active') | (User.status.is_(None))).count()

    filtered_q = base_q
    if q_text:
        like_pat = f'%{q_text}%'
        filtered_q = filtered_q.filter(
            (User.name.ilike(like_pat))
            | (User.employee_id.ilike(like_pat))
            | (User.email.ilike(like_pat))
        )
    if dept_filter != 'all':
        filtered_q = filtered_q.filter(User.department == dept_filter)
    if role_filter in ('faculty', 'hod'):
        filtered_q = filtered_q.filter(User.role == role_filter)
    if status_filter != 'all':
        if status_filter == 'active':
            filtered_q = filtered_q.filter((User.status == 'active') | (User.status.is_(None)))
        else:
            filtered_q = filtered_q.filter(User.status == status_filter)

    pagination = filtered_q.order_by(User.name.asc()).paginate(page=page, per_page=per_page, error_out=False)
    departments = Department.query.order_by(Department.name.asc()).all()

    return render_template(
        'super_admin/faculty.html',
        faculties=pagination.items,
        pagination=pagination,
        q_text=q_text,
        dept_filter=dept_filter,
        role_filter=role_filter,
        status_filter=status_filter,
        departments=departments,
        total_faculty=total_faculty,
        total_hods=total_hods,
        active_staff=active_staff,
        faculty_bulk_columns=FACULTY_COLUMNS,
    )


@super_admin_bp.route('/faculty/bulk-template')
def download_faculty_template():
    buf = build_faculty_template_bytes()
    return send_file(
        buf,
        mimetype='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
        as_attachment=True,
        download_name='Pragati_Faculty_Bulk_Template.xlsx',
    )


@super_admin_bp.route('/faculty/bulk-upload', methods=['POST'])
def bulk_upload_faculty():
    is_ajax = request.headers.get('X-Requested-With') == 'XMLHttpRequest' or request.accept_mimetypes.best == 'application/json'
    uploaded = request.files.get('excel_file')
    if not uploaded or not uploaded.filename:
        if is_ajax:
            return jsonify({'ok': False, 'error': 'Please choose an Excel (.xlsx) or CSV (.csv) file to upload.'}), 400
        flash('Please choose an Excel (.xlsx) or CSV (.csv) file to upload.', 'danger')
        return redirect(url_for('super_admin.faculty'))

    try:
        result = bulk_enroll_faculty(uploaded, bcrypt)
        if result.get('enrolled_count', 0) > 0:
            log_audit(
                'faculty.bulk_onboarded', 'faculty', f"batch-{result['enrolled_count']}",
                f"Bulk onboarded {result['enrolled_count']} staff member(s) from {uploaded.filename} ({result['skipped_count']} skipped)",
                after={'enrolled': result['enrolled_count'], 'skipped': result['skipped_count'], 'file': uploaded.filename},
                commit=True,
            )
    except ValueError as err:
        if is_ajax:
            return jsonify({'ok': False, 'error': str(err)}), 400
        flash(str(err), 'danger')
        return redirect(url_for('super_admin.faculty'))
    except Exception as err:
        db.session.rollback()
        if is_ajax:
            return jsonify({'ok': False, 'error': f'Import failed unexpectedly: {err}'}), 500
        flash(f'Import failed unexpectedly: {err}', 'danger')
        return redirect(url_for('super_admin.faculty'))

    if is_ajax:
        return jsonify(result), 200

    msg = f"Bulk onboarding finished: {result['enrolled_count']} staff member(s) onboarded"
    if result['skipped_count']:
        msg += f", {result['skipped_count']} row(s) skipped due to validation errors."
    else:
        msg += '.'
    flash(msg, 'success' if result['enrolled_count'] else 'warning')
    return redirect(url_for('super_admin.faculty'))


# ---------------------------------------------------------------------------
# Compliance Exports, Academic Terms & Attendance Shortage Alerts
# ---------------------------------------------------------------------------
@super_admin_bp.route('/compliance', methods=['GET', 'POST'])
def compliance():
    if request.method == 'POST':
        action = request.form.get('action')

        if action == 'create_term':
            name = (request.form.get('name') or '').strip()
            code = (request.form.get('code') or '').strip().upper()
            start_str = (request.form.get('start_date') or '').strip()
            end_str = (request.form.get('end_date') or '').strip()
            make_active = bool(request.form.get('make_active'))

            if not name or not code:
                flash('Academic Term Name and Code are required.', 'danger')
                return redirect(url_for('super_admin.compliance'))

            if AcademicTerm.query.filter((func.lower(AcademicTerm.name) == name.lower()) | (func.upper(AcademicTerm.code) == code)).first():
                flash(f'Academic term "{name}" or code "{code}" already exists.', 'warning')
                return redirect(url_for('super_admin.compliance'))

            start_d = datetime.strptime(start_str, '%Y-%m-%d').date() if start_str else None
            end_d = datetime.strptime(end_str, '%Y-%m-%d').date() if end_str else None

            if make_active:
                AcademicTerm.query.update({AcademicTerm.is_active: False})

            term = AcademicTerm(name=name, code=code, start_date=start_d, end_date=end_d, is_active=make_active)
            db.session.add(term)
            log_audit('term.created', 'term', code, f'Created academic term {name} ({code}), active={make_active}')
            db.session.commit()
            flash(f'Academic term "{name}" created.', 'success')
            return redirect(url_for('super_admin.compliance'))

        elif action == 'activate_term':
            term_id = request.form.get('term_id', type=int)
            term = db.session.get(AcademicTerm, term_id) if term_id else None
            if term:
                AcademicTerm.query.update({AcademicTerm.is_active: False})
                term.is_active = True
                log_audit('term.activated', 'term', term.code, f'Activated academic term {term.name} ({term.code})')
                db.session.commit()
                flash(f'Active academic term switched to "{term.name}".', 'success')
            return redirect(url_for('super_admin.compliance'))

        elif action == 'send_shortage_alerts':
            inst = _get_institution()
            active_students = User.query.filter_by(role='student', status='active').all()
            notified = 0
            emailed = 0
            for stu in active_students:
                st = compute_student_attendance_stats(stu)
                if st['pct'] is not None and st['pct'] < 75.0:
                    db.session.add(Notification(
                        user_id=stu.id,
                        title=f"Attendance Compliance Warning ({st['pct']:.1f}%)",
                        message=(
                            f"Your current attendance ({st['pct']:.1f}%) is below the mandatory 75% UGC threshold. "
                            f"Attend at least {st['deficit_classes']} consecutive class(es) to recover exam eligibility."
                        ),
                        link=url_for('student.attendance'),
                    ))
                    notified += 1
                    if send_attendance_warning_email(stu, st['pct'], st['deficit_classes'], inst.name):
                        emailed += 1
            log_audit(
                'compliance.shortage_alerts_sent', 'attendance', 'batch',
                f'Dispatched <75% attendance alerts to {notified} student(s) ({emailed} email(s) sent)',
                after={'notified': notified, 'emailed': emailed},
            )
            db.session.commit()
            if notified:
                flash(f'Dispatched <75% shortage warnings to {notified} student(s) ({emailed} via email).', 'success')
            else:
                flash('All active students currently meet the 75% attendance cutoff — no alerts needed.', 'info')
            return redirect(url_for('super_admin.compliance'))

    departments = Department.query.order_by(Department.name.asc()).all()
    terms = AcademicTerm.query.order_by(AcademicTerm.is_active.desc(), AcademicTerm.created_at.desc()).all()
    active_students = User.query.filter_by(role='student', status='active').all()
    shortage_count = 0
    eligible_count = 0
    for stu in active_students:
        st = compute_student_attendance_stats(stu)
        if st['pct'] is not None and st['pct'] < 75.0:
            shortage_count += 1
        else:
            eligible_count += 1

    audit_count = AuditLog.query.count()
    return render_template(
        'super_admin/compliance.html',
        departments=departments,
        terms=terms,
        total_active_students=len(active_students),
        shortage_count=shortage_count,
        eligible_count=eligible_count,
        audit_count=audit_count,
    )


@super_admin_bp.route('/exports/attendance-shortage')
def export_attendance_shortage():
    dept = request.args.get('department', 'all')
    sem = request.args.get('semester', 'all')
    buf = build_attendance_shortage_xlsx(department=dept, semester=sem)
    log_audit('export.attendance_shortage', 'export', 'xlsx', f'Exported Attendance Shortage Roster (dept={dept}, sem={sem})', commit=True)
    return send_file(
        buf,
        mimetype='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
        as_attachment=True,
        download_name=f'Pragati_Attendance_Shortage_{date.today().isoformat()}.xlsx',
    )


@super_admin_bp.route('/exports/hall-ticket-eligibility')
def export_hall_ticket_eligibility():
    dept = request.args.get('department', 'all')
    sem = request.args.get('semester', 'all')
    buf = build_hall_ticket_eligibility_xlsx(department=dept, semester=sem)
    log_audit('export.hall_ticket', 'export', 'xlsx', f'Exported Exam Hall Ticket Eligibility (dept={dept}, sem={sem})', commit=True)
    return send_file(
        buf,
        mimetype='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
        as_attachment=True,
        download_name=f'Pragati_Hall_Ticket_Eligibility_{date.today().isoformat()}.xlsx',
    )


@super_admin_bp.route('/exports/cia-grades')
def export_cia_grades():
    dept = request.args.get('department', 'all')
    sem = request.args.get('semester', 'all')
    buf = build_cia_grades_xlsx(department=dept, semester=sem)
    log_audit('export.cia_grades', 'export', 'xlsx', f'Exported CIA & GPA Transcripts (dept={dept}, sem={sem})', commit=True)
    return send_file(
        buf,
        mimetype='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
        as_attachment=True,
        download_name=f'Pragati_CIA_GPA_Transcripts_{date.today().isoformat()}.xlsx',
    )


@super_admin_bp.route('/exports/naac-pack')
def export_naac_pack():
    buf = build_naac_compliance_pack_xlsx()
    log_audit('export.naac_pack', 'export', 'xlsx', 'Exported NAAC / NBA Accreditation Compliance Binder', commit=True)
    return send_file(
        buf,
        mimetype='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
        as_attachment=True,
        download_name=f'Pragati_NAAC_Compliance_Pack_{date.today().isoformat()}.xlsx',
    )


# ---------------------------------------------------------------------------
# Immutable Institutional Audit Trail Viewer & Export
# ---------------------------------------------------------------------------
@super_admin_bp.route('/audit-logs')
def audit_logs():
    entity_filter = (request.args.get('entity') or 'all').strip().lower()
    q_text = (request.args.get('q') or '').strip()

    query = AuditLog.query.order_by(AuditLog.created_at.desc())
    if entity_filter != 'all':
        query = query.filter(AuditLog.entity_type == entity_filter)
    if q_text:
        like_pat = f'%{q_text}%'
        query = query.filter(
            (AuditLog.summary.ilike(like_pat))
            | (AuditLog.actor_name.ilike(like_pat))
            | (AuditLog.action.ilike(like_pat))
        )

    logs = query.limit(250).all()
    entity_types = sorted({r[0] for r in db.session.query(AuditLog.entity_type).distinct().all() if r[0]})
    return render_template(
        'super_admin/audit_logs.html',
        logs=logs,
        entity_types=entity_types,
        entity_filter=entity_filter,
        search_query=q_text,
    )


@super_admin_bp.route('/exports/audit-logs')
def export_audit_logs():
    buf = build_audit_log_xlsx(limit=1000)
    return send_file(
        buf,
        mimetype='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
        as_attachment=True,
        download_name=f'Pragati_Audit_Log_{date.today().isoformat()}.xlsx',
    )


# ---------------------------------------------------------------------------
# Platform Access Requests & Key Issuing (Reserved for Platform Master Admin)
# ---------------------------------------------------------------------------
@super_admin_bp.route('/access-requests')
def access_requests():
    flash('Platform activation key management is reserved for KalpKrafts Platform Master Administrators.', 'info')
    return redirect(url_for('super_admin.dashboard'))


@super_admin_bp.route('/access-requests/<int:req_id>/<action>', methods=['POST'])
def access_request_action(req_id, action):
    flash('Institutional administrators cannot issue or approve platform keys.', 'warning')
    return redirect(url_for('super_admin.dashboard'))
