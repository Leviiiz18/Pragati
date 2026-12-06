"""KalpKrafts Platform Master Admin Console (key licensing, access reviews, & college provisioning)."""
import smtplib
from datetime import datetime
from email.message import EmailMessage

from flask import (
    Blueprint,
    abort,
    current_app,
    flash,
    redirect,
    render_template,
    request,
    url_for,
)
from flask_bcrypt import Bcrypt
from flask_login import current_user, login_required
from sqlalchemy import func

from extensions import get_client_ip
from models import AccessRequest, Institution, User, db
from routes.auth import validate_password_strength
from routes.landing import generate_activation_key
from services.audit import log_audit
from services.mailer import send_email
from services.storage import is_s3_enabled

platform_admin_bp = Blueprint('platform_admin', __name__)
bcrypt = Bcrypt()


@platform_admin_bp.before_request
@login_required
def check_platform_permission():
    # Strict isolation: institutional super_admin / principal CANNOT enter platform console
    if current_user.role != 'platform_admin':
        flash('Access restricted to KalpKrafts Platform Master Administrators.', 'danger')
        return redirect(url_for('auth.login'))

    allowed_ips = current_app.config.get('PLATFORM_ADMIN_ALLOWED_IPS') or []
    if allowed_ips and get_client_ip() not in allowed_ips:
        abort(403)


def _send_activation_key_email(req_obj):
    if not req_obj.email or not req_obj.activation_key:
        return False
    activate_url = url_for('landing.activate', key=req_obj.activation_key, _external=True)
    body = (
        f"Hello {req_obj.full_name},\n\n"
        f"Your access request ({req_obj.reference}) for {req_obj.institution} has been approved.\n\n"
        f"Activation Key: {req_obj.activation_key}\n"
        f"Activate directly: {activate_url}\n\n"
        f"— KalpKrafts Platform Operations"
    )
    return send_email(req_obj.email, 'Your Pragati Institutional Activation Key', body)


@platform_admin_bp.route('/dashboard')
def dashboard():
    requests_list = AccessRequest.query.order_by(AccessRequest.created_at.desc()).all()
    institution = Institution.query.first()
    super_admins = User.query.filter(User.role.in_(['super_admin', 'principal'])).order_by(User.id.asc()).all()

    pending_count = sum(1 for r in requests_list if r.status == 'pending')
    approved_count = sum(1 for r in requests_list if r.status == 'approved')
    revoked_count = sum(1 for r in requests_list if r.status == 'revoked')
    total_activations = sum((r.activation_count or 0) for r in requests_list)

    db_uri = current_app.config.get('SQLALCHEMY_DATABASE_URI', '')
    db_engine_label = 'PostgreSQL' if 'postgres' in db_uri.lower() else 'SQLite'
    storage_label = f"S3 ({current_app.config.get('S3_BUCKET')})" if is_s3_enabled() else 'Local Disk'

    return render_template(
        'platform_admin/dashboard.html',
        access_requests=requests_list,
        institution=institution,
        super_admins=super_admins,
        pending_count=pending_count,
        approved_count=approved_count,
        revoked_count=revoked_count,
        total_activations=total_activations,
        db_engine_label=db_engine_label,
        storage_label=storage_label,
        is_production=bool(current_app.config.get('IS_PRODUCTION')),
    )


@platform_admin_bp.route('/access-requests/<int:req_id>/<action>', methods=['POST'])
def access_request_action(req_id, action):
    req_obj = AccessRequest.query.get_or_404(req_id)
    note = (request.form.get('review_note') or '').strip()[:300]

    if action == 'approve':
        if not req_obj.activation_key:
            req_obj.activation_key = generate_activation_key()
        req_obj.status = 'approved'
        req_obj.reviewed_by = current_user.id
        req_obj.reviewed_at = datetime.utcnow()
        if note:
            req_obj.review_note = note
        log_audit('key.approved', 'key', req_obj.activation_key, f'Approved {req_obj.reference} ({req_obj.institution})')
        db.session.commit()
        emailed = _send_activation_key_email(req_obj)
        email_note = f' Email sent to {req_obj.email}.' if emailed else ' (SMTP not configured — copy & share key manually.)'
        flash(f'Approved {req_obj.reference} ({req_obj.institution}). Issued key: {req_obj.activation_key}.{email_note}', 'success')

    elif action == 'reject':
        req_obj.status = 'rejected'
        req_obj.reviewed_by = current_user.id
        req_obj.reviewed_at = datetime.utcnow()
        if note:
            req_obj.review_note = note
        db.session.commit()
        flash(f'Rejected access request {req_obj.reference}.', 'warning')

    elif action == 'revoke':
        req_obj.status = 'revoked'
        req_obj.reviewed_by = current_user.id
        req_obj.reviewed_at = datetime.utcnow()
        if note:
            req_obj.review_note = note
        log_audit('key.revoked', 'key', req_obj.activation_key, f'Revoked key for {req_obj.institution} ({req_obj.reference})')
        db.session.commit()
        flash(f'Revoked activation key for {req_obj.institution} ({req_obj.activation_key}). Access terminated immediately.', 'warning')

    else:
        flash('Unknown action requested.', 'danger')

    return redirect(url_for('platform_admin.dashboard'))


@platform_admin_bp.route('/access-requests/issue', methods=['POST'])
def issue_direct_key():
    full_name = (request.form.get('full_name') or '').strip()
    email = (request.form.get('email') or '').strip().lower()
    institution_name = (request.form.get('institution') or '').strip()
    role = (request.form.get('role') or 'Administrator / Principal').strip()
    note = (request.form.get('review_note') or 'Direct partner key issued by Platform Admin').strip()[:300]

    if not full_name or not email or not institution_name:
        flash('Full name, email, and institution name are required to issue a key.', 'danger')
        return redirect(url_for('platform_admin.dashboard'))

    key = generate_activation_key()
    req_obj = AccessRequest(
        full_name=full_name[:150],
        email=email[:150],
        institution=institution_name[:200],
        role=role[:50],
        purpose='Direct platform provisioning',
        status='approved',
        activation_key=key,
        review_note=note,
        reviewed_by=current_user.id,
        reviewed_at=datetime.utcnow(),
    )
    db.session.add(req_obj)
    db.session.commit()
    emailed = _send_activation_key_email(req_obj)
    email_note = f' Email sent to {req_obj.email}.' if emailed else ' (SMTP not configured — copy & share key manually.)'
    flash(f'Direct key issued for {institution_name}: {key}.{email_note}', 'success')
    return redirect(url_for('platform_admin.dashboard'))


@platform_admin_bp.route('/college/provision', methods=['POST'])
def provision_college():
    action = request.form.get('action')

    if action == 'update_instance_college':
        name = (request.form.get('name') or '').strip()
        code = (request.form.get('code') or '').strip().upper()
        domain = (request.form.get('domain') or 'pragati.edu').strip().lower()
        address = (request.form.get('address') or '').strip()

        if not name or not code:
            flash('Institution Name and Campus Code are required.', 'danger')
            return redirect(url_for('platform_admin.dashboard'))

        inst = Institution.query.first()
        if not inst:
            inst = Institution(name=name, code=code, domain=domain, address=address)
            db.session.add(inst)
        else:
            inst.name = name
            inst.code = code
            inst.domain = domain
            inst.address = address
        db.session.commit()
        flash(f'Instance institution configured: {inst.name} ({inst.code}) — @{inst.domain}', 'success')
        return redirect(url_for('platform_admin.dashboard'))

    elif action == 'create_super_admin':
        name = (request.form.get('admin_name') or '').strip()
        email = (request.form.get('admin_email') or '').strip().lower()
        temp_pw = request.form.get('admin_password') or ''

        if not name or not email or not temp_pw:
            flash('Admin name, email, and initial password are required.', 'danger')
            return redirect(url_for('platform_admin.dashboard'))

        ok_pw, pw_err = validate_password_strength(temp_pw)
        if not ok_pw:
            flash(pw_err, 'danger')
            return redirect(url_for('platform_admin.dashboard'))

        if User.query.filter(func.lower(User.email) == email).first():
            flash(f'An account with email "{email}" already exists.', 'danger')
            return redirect(url_for('platform_admin.dashboard'))

        new_admin = User(
            name=name,
            email=email,
            password=bcrypt.generate_password_hash(temp_pw).decode('utf-8'),
            role='super_admin',
            department='Administration',
            status='active',
            must_change_password=True,
        )
        db.session.add(new_admin)
        db.session.commit()
        flash(f'Institutional Super Admin "{name}" ({email}) provisioned. They will be prompted to set a personal password on first sign-in.', 'success')
        return redirect(url_for('platform_admin.dashboard'))

    flash('Unsupported provisioning action.', 'danger')
    return redirect(url_for('platform_admin.dashboard'))
