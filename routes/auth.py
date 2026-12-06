"""Hardened authentication, password change, forced first-login reset, and token-based recovery."""
import re
import secrets
import smtplib
from email.message import EmailMessage

from flask import (
    Blueprint,
    current_app,
    flash,
    redirect,
    render_template,
    request,
    session,
    url_for,
)
from flask_bcrypt import Bcrypt
from flask_login import current_user, login_required, login_user, logout_user
from itsdangerous import BadSignature, SignatureExpired, URLSafeTimedSerializer
from sqlalchemy import func

from extensions import limiter
from models import User, db
from services.mailer import send_email

auth_bp = Blueprint('auth', __name__)
bcrypt = Bcrypt()


def get_role_redirect(role):
    if role == 'platform_admin':
        return url_for('platform_admin.dashboard')
    if role in ['super_admin', 'principal']:
        return url_for('super_admin.dashboard')
    if role == 'hod':
        return url_for('hod.dashboard')
    if role == 'faculty':
        return url_for('faculty.dashboard')
    return url_for('student.dashboard')


def validate_password_strength(password):
    """Enforce production-grade password complexity rules."""
    if not password or len(password) < 8:
        return False, 'Password must be at least 8 characters long.'
    if len(password) > 128:
        return False, 'Password must be 128 characters or fewer.'
    if not re.search(r'[A-Za-z]', password) or not re.search(r'\d', password):
        return False, 'Password must contain at least one letter and one number.'
    if password.lower() in {'password123', 'admin123', '12345678', 'qwerty123', 'pragati123'}:
        return False, 'Please choose a stronger password than a common default.'
    return True, None


def _make_reset_serializer():
    return URLSafeTimedSerializer(current_app.config['SECRET_KEY'])


def _generate_reset_token(user):
    """Sign reset token with a salt derived from the user's current password hash so tokens self-invalidate once used."""
    s = _make_reset_serializer()
    pw_fingerprint = (user.password or '')[:20]
    return s.dumps({'uid': user.id, 'fp': pw_fingerprint}, salt='pragati-password-reset-v1')


def _verify_reset_token(token):
    s = _make_reset_serializer()
    max_age = current_app.config.get('PASSWORD_RESET_MAX_AGE_SECONDS', 1800)
    try:
        data = s.loads(token, salt='pragati-password-reset-v1', max_age=max_age)
    except (SignatureExpired, BadSignature):
        return None

    user = db.session.get(User, data.get('uid'))
    if not user or (user.status and user.status.lower() == 'suspended'):
        return None
    if (user.password or '')[:20] != data.get('fp'):
        return None
    return user


def _dispatch_reset_email(user, reset_url):
    """Send password reset email via configured SMTP, or log cleanly in local development."""
    recipient = user.personal_email or user.email
    if not recipient:
        return False
    if not (current_app.config.get('MAIL_HOST') or '').strip():
        if not current_app.config.get('IS_PRODUCTION'):
            current_app.logger.info('[DEV Password Reset] %s -> %s', recipient, reset_url)
        return False
    body = (
        f"Hello {user.name},\n\n"
        f"We received a request to reset your Pragati password. "
        f"Open the link below within 30 minutes to choose a new password:\n\n"
        f"{reset_url}\n\n"
        f"If you did not request this, you can safely ignore this message.\n\n"
        f"— Pragati Academic OS"
    )
    return send_email(recipient, 'Reset your Pragati account password', body)


@auth_bp.route('/login', methods=['GET', 'POST'])
@limiter.limit('15 per 5 minutes', methods=['POST'])
def login():
    # Early-access gate: an activation key must be unlocked in this browser first
    from routes.landing import has_platform_access
    if not has_platform_access():
        flash('Pragati is in early access. Enter your activation key to continue.', 'info')
        return redirect(url_for('landing.activate'))

    if request.method == 'POST':
        if current_user.is_authenticated:
            logout_user()

        login_input = (
            request.form.get('campus_id')
            or request.form.get('email')
            or request.form.get('login_id')
            or request.form.get('username')
            or ''
        ).strip()
        password = request.form.get('password') or ''
        clean_input = login_input.lower()

        # Strict exact lookup across Email, Registration ID, Employee ID, or Personal Email
        user = None
        if clean_input:
            user = User.query.filter(
                (func.lower(User.email) == clean_input)
                | (func.lower(User.registration_id) == clean_input)
                | (func.lower(User.employee_id) == clean_input)
                | (func.lower(User.personal_email) == clean_input)
            ).first()

        # Strict cryptographic password verification (bcrypt only; no demo bypasses)
        is_valid_pw = False
        if user and user.password and password:
            try:
                if user.password.startswith(('$2b$', '$2a$', '$2y$')):
                    is_valid_pw = bcrypt.check_password_hash(user.password, password)
            except Exception:
                is_valid_pw = False

        if user and is_valid_pw:
            if user.status and user.status.lower() == 'suspended':
                flash('Your account has been deactivated or suspended. Please contact institutional administration.', 'danger')
                return render_template('login.html', entered_id=login_input), 403

            remember = bool(request.form.get('remember'))
            login_user(user, remember=remember)
            session['access_granted'] = True

            if getattr(user, 'must_change_password', False):
                flash('Welcome! Please set a new personal password to activate your account.', 'warning')
                return redirect(url_for('auth.change_password'))

            next_page = request.args.get('next')
            if next_page and next_page.startswith('/') and not next_page.startswith(('//', '/login')):
                return redirect(next_page)
            return redirect(get_role_redirect(user.role))

        flash('Invalid credentials. Please verify your Email or Campus ID and password.', 'danger')
        return render_template('login.html', entered_id=login_input), 401

    if current_user.is_authenticated:
        return redirect(get_role_redirect(current_user.role))

    return render_template('login.html', initial_mode='signin')


@auth_bp.route('/register', methods=['GET', 'POST'])
@auth_bp.route('/signup', methods=['GET', 'POST'])
@limiter.limit('10 per 15 minutes', methods=['POST'])
def register():
    if current_user.is_authenticated:
        return redirect(get_role_redirect(current_user.role))

    # Institutional accounts are provisioned by Super Admin; block open public signup unless explicitly enabled
    if not current_app.config.get('PUBLIC_REGISTRATION_ENABLED', False):
        flash('Self-registration is disabled. Accounts are provisioned by your institutional administrator.', 'warning')
        return redirect(url_for('auth.login'))

    from routes.landing import has_platform_access
    if not has_platform_access():
        return redirect(url_for('landing.activate'))

    if request.method == 'POST':
        name = (request.form.get('name') or '').strip()
        email = (request.form.get('email') or '').strip().lower()
        password = request.form.get('password') or ''
        department = (request.form.get('department') or 'Computer Science').strip()

        if not name or not email or not password:
            flash('All fields are required for registration.', 'danger')
            return redirect(url_for('auth.login'))

        ok_pw, pw_err = validate_password_strength(password)
        if not ok_pw:
            flash(pw_err, 'danger')
            return redirect(url_for('auth.login'))

        if User.query.filter(func.lower(User.email) == email).first():
            flash('An account with this email already exists. Please sign in.', 'danger')
            return redirect(url_for('auth.login'))

        hashed_password = bcrypt.generate_password_hash(password).decode('utf-8')

        # Strictly force lowest privilege ('student'); elevated roles can NEVER be self-registered
        reg_id = f"NU26STD{secrets.randbelow(9000) + 1000}"
        new_user = User(
            name=name,
            email=email,
            password=hashed_password,
            role='student',
            department=department,
            registration_id=reg_id,
            status='active',
            must_change_password=False,
        )

        try:
            db.session.add(new_user)
            db.session.commit()
            login_user(new_user)
            flash(f'Account created successfully! Welcome to Pragati, {name}.', 'success')
            return redirect(get_role_redirect(new_user.role))
        except Exception:
            db.session.rollback()
            flash('Could not complete registration. Please try again.', 'danger')
            return redirect(url_for('auth.login'))

    return redirect(url_for('auth.login'))


@auth_bp.route('/change-password', methods=['GET', 'POST'])
@login_required
@limiter.limit('10 per 15 minutes', methods=['POST'])
def change_password():
    was_forced = bool(getattr(current_user, 'must_change_password', False))

    if request.method == 'POST':
        current_pw = request.form.get('current_password') or ''
        new_pw = request.form.get('new_password') or ''
        confirm_pw = request.form.get('confirm_password') or ''
        return_to = request.form.get('next') or ''

        if not bcrypt.check_password_hash(current_user.password, current_pw):
            flash('Current password is incorrect.', 'danger')
            if return_to and return_to.startswith('/') and not return_to.startswith('//') and not was_forced:
                return redirect(return_to)
            return render_template('change_password.html', forced=was_forced), 400

        if new_pw != confirm_pw:
            flash('New password and confirmation do not match.', 'danger')
            if return_to and return_to.startswith('/') and not return_to.startswith('//') and not was_forced:
                return redirect(return_to)
            return render_template('change_password.html', forced=was_forced), 400

        if new_pw == current_pw:
            flash('New password must be different from your current password.', 'danger')
            if return_to and return_to.startswith('/') and not return_to.startswith('//') and not was_forced:
                return redirect(return_to)
            return render_template('change_password.html', forced=was_forced), 400

        ok_pw, pw_err = validate_password_strength(new_pw)
        if not ok_pw:
            flash(pw_err, 'danger')
            if return_to and return_to.startswith('/') and not return_to.startswith('//') and not was_forced:
                return redirect(return_to)
            return render_template('change_password.html', forced=was_forced), 400

        current_user.password = bcrypt.generate_password_hash(new_pw).decode('utf-8')
        current_user.must_change_password = False
        db.session.commit()

        flash('Your password has been updated successfully.', 'success')
        if return_to and return_to.startswith('/') and not return_to.startswith('//') and not was_forced:
            return redirect(return_to)
        return redirect(get_role_redirect(current_user.role))

    return render_template('change_password.html', forced=was_forced)


@auth_bp.route('/forgot-password', methods=['GET', 'POST'])
@limiter.limit('5 per 15 minutes', methods=['POST'])
def forgot_password():
    if current_user.is_authenticated:
        return redirect(get_role_redirect(current_user.role))

    if request.method == 'POST':
        identifier = (request.form.get('identifier') or '').strip().lower()
        if identifier:
            user = User.query.filter(
                (func.lower(User.email) == identifier)
                | (func.lower(User.registration_id) == identifier)
                | (func.lower(User.employee_id) == identifier)
                | (func.lower(User.personal_email) == identifier)
            ).first()
            if user and (not user.status or user.status.lower() != 'suspended'):
                token = _generate_reset_token(user)
                reset_url = url_for('auth.reset_password', token=token, _external=True)
                _dispatch_reset_email(user, reset_url)

        # Always return generic message to prevent account enumeration
        flash('If an active account matches those details, a password reset link has been sent.', 'info')
        return redirect(url_for('auth.login'))

    return render_template('forgot_password.html')


@auth_bp.route('/reset-password/<token>', methods=['GET', 'POST'])
@limiter.limit('10 per 15 minutes', methods=['POST'])
def reset_password(token):
    if current_user.is_authenticated:
        return redirect(get_role_redirect(current_user.role))

    user = _verify_reset_token(token)
    if not user:
        flash('This password reset link is invalid or has expired. Please request a new one.', 'danger')
        return redirect(url_for('auth.forgot_password'))

    if request.method == 'POST':
        new_pw = request.form.get('new_password') or ''
        confirm_pw = request.form.get('confirm_password') or ''

        if new_pw != confirm_pw:
            flash('New password and confirmation do not match.', 'danger')
            return render_template('reset_password.html', token=token), 400

        ok_pw, pw_err = validate_password_strength(new_pw)
        if not ok_pw:
            flash(pw_err, 'danger')
            return render_template('reset_password.html', token=token), 400

        user.password = bcrypt.generate_password_hash(new_pw).decode('utf-8')
        user.must_change_password = False
        db.session.commit()

        flash('Password reset successfully. You can now sign in with your new password.', 'success')
        return redirect(url_for('auth.login'))

    return render_template('reset_password.html', token=token)


@auth_bp.route('/logout')
def logout():
    access_key = session.get('access_key')
    logout_user()
    if access_key:
        session['access_key'] = access_key
    session['access_granted'] = True
    flash('You have been signed out successfully.', 'info')
    return redirect(url_for('auth.login'))
