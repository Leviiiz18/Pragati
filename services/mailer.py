"""Unified transactional email dispatcher (SMTP in production, clean structured logging in dev)."""
import smtplib
from email.message import EmailMessage
from flask import current_app


def send_email(to_email, subject, body):
    """Send a plain-text transactional email via configured SMTP settings. Returns True if sent."""
    if not to_email:
        return False
    host = (current_app.config.get('MAIL_HOST') or '').strip()
    if not host:
        if not current_app.config.get('IS_PRODUCTION'):
            current_app.logger.info('[DEV Email Preview] To=%s | Subject=%s', to_email, subject)
        return False

    msg = EmailMessage()
    msg['Subject'] = subject
    msg['From'] = current_app.config.get('MAIL_FROM', 'no-reply@pragati.kalpkrafts.com')
    msg['To'] = to_email
    msg.set_content(body)

    try:
        port = int(current_app.config.get('MAIL_PORT', 587))
        username = (current_app.config.get('MAIL_USERNAME') or '').strip()
        password = (current_app.config.get('MAIL_PASSWORD') or '').strip()
        if port == 465:
            with smtplib.SMTP_SSL(host, port, timeout=12) as server:
                if username and password:
                    server.login(username, password)
                server.send_message(msg)
        else:
            with smtplib.SMTP(host, port, timeout=12) as server:
                if current_app.config.get('MAIL_USE_TLS', True):
                    server.starttls()
                if username and password:
                    server.login(username, password)
                server.send_message(msg)
        return True
    except Exception as exc:
        current_app.logger.error('SMTP send failed (%s -> %s): %s', subject, to_email, exc)
        return False


def send_welcome_email(user, temp_password, login_url, institution_name='Pragati Institution'):
    recipient = user.personal_email or user.email
    campus_id = user.registration_id or user.employee_id or user.email
    body = (
        f"Hello {user.name},\n\n"
        f"Your {institution_name} account on Pragati has been provisioned.\n\n"
        f"Campus ID: {campus_id}\n"
        f"Official Email: {user.email}\n"
        f"Temporary Password: {temp_password}\n"
        f"Sign In: {login_url}\n\n"
        f"For your security, you will be prompted to set a personal password on first sign-in.\n\n"
        f"— {institution_name} Academic Administration"
    )
    return send_email(recipient, f'Welcome to {institution_name} — Pragati Account Ready', body)


def send_demo_request_notifications(req_obj):
    notify_to = current_app.config.get('KALPKRAFTS_NOTIFY_EMAIL', 'contact@kalpkrafts.com')
    if notify_to:
        send_email(
            notify_to,
            f'[Pragati Access Request] {req_obj.institution} ({req_obj.reference})',
            f"New institutional onboarding / demo request received:\n\n"
            f"Reference: {req_obj.reference}\n"
            f"Institution: {req_obj.institution}\n"
            f"Requester: {req_obj.full_name} ({req_obj.role})\n"
            f"Email: {req_obj.email}\n"
            f"Phone: {req_obj.phone or '—'}\n"
            f"Purpose: {req_obj.purpose or '—'}\n\n"
            f"Review and issue an activation key from /platform/dashboard.",
        )
    if req_obj.email:
        send_email(
            req_obj.email,
            f'Pragati Access Request Received ({req_obj.reference})',
            f"Hello {req_obj.full_name},\n\n"
            f"Thank you for requesting access to Pragati for {req_obj.institution}.\n"
            f"Your request reference is {req_obj.reference}. Our onboarding team will review your details "
            f"and send your activation key shortly.\n\n"
            f"— KalpKrafts Technologies",
        )


def send_attendance_warning_email(student, att_pct, deficit_classes, institution_name='Pragati Institution'):
    recipients = [r for r in (student.personal_email, student.email) if r]
    sent_any = False
    for to_addr in dict.fromkeys(recipients):
        ok = send_email(
            to_addr,
            f'Attendance Compliance Alert ({att_pct:.1f}%) — {institution_name}',
            f"Dear {student.name} ({student.registration_id or 'Student'}),\n\n"
            f"Your current attendance stands at {att_pct:.1f}%, which is below the mandatory 75% statutory threshold.\n"
            f"Action Required: Attend at least {deficit_classes} consecutive upcoming lecture(s) without absence "
            f"to recover exam eligibility.\n\n"
            f"— {institution_name} Academic Office",
        )
        sent_any = sent_any or ok
    return sent_any
