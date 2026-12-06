"""Immutable audit logging and automatic subject enrollment helpers."""
import json
from datetime import datetime
from flask_login import current_user

from extensions import get_client_ip
from models import AuditLog, Course, Enrollment, Subject, db


def _safe_json(payload):
    if payload is None:
        return None
    try:
        return json.dumps(payload, default=str, ensure_ascii=False)[:4000]
    except Exception:
        return None


def log_audit(action, entity_type, entity_id=None, summary='', before=None, after=None, commit=False):
    """Record a tamper-evident audit entry for sensitive institutional or platform operations."""
    actor_id = None
    actor_name = 'System'
    actor_role = 'system'
    try:
        if current_user and current_user.is_authenticated:
            actor_id = current_user.id
            actor_name = current_user.name or current_user.email or f'User #{current_user.id}'
            actor_role = current_user.role or 'user'
    except Exception:
        pass

    try:
        ip_addr = get_client_ip()
    except Exception:
        ip_addr = None

    entry = AuditLog(
        actor_id=actor_id,
        actor_name=actor_name[:120],
        actor_role=actor_role[:30],
        action=action[:80],
        entity_type=entity_type[:50],
        entity_id=str(entity_id)[:64] if entity_id is not None else None,
        summary=(summary or action)[:350],
        before_json=_safe_json(before),
        after_json=_safe_json(after),
        ip_address=ip_addr,
        created_at=datetime.utcnow(),
    )
    db.session.add(entry)
    if commit:
        db.session.commit()
    return entry


def auto_enroll_student_subjects(student):
    """
    Automatically enroll a student in all subjects belonging to their course_code and semester.
    Idempotent: skips subjects the student is already enrolled in.
    Returns count of newly created enrollments.
    """
    if not student or student.role != 'student' or not student.id:
        return 0

    course = None
    if student.course_code:
        course = Course.query.filter(db.func.upper(Course.code) == student.course_code.upper()).first()
    if not course and student.department:
        course = Course.query.filter_by(department=student.department).first()
    if not course:
        return 0

    sem = student.semester or 1
    subjects = Subject.query.filter_by(course_id=course.id, semester=sem).all()
    if not subjects:
        # Fallback: if course subjects haven't been tagged with semester > 1 yet, match course subjects for sem 1
        if sem == 1:
            subjects = Subject.query.filter_by(course_id=course.id).all()
        else:
            return 0

    existing_sub_ids = {
        e.subject_id for e in Enrollment.query.with_entities(Enrollment.subject_id).filter_by(student_id=student.id).all()
    }
    created = 0
    for subj in subjects:
        if subj.id not in existing_sub_ids:
            db.session.add(Enrollment(student_id=student.id, subject_id=subj.id))
            existing_sub_ids.add(subj.id)
            created += 1
    return created
