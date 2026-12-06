from flask import Flask, g, render_template, redirect, url_for, flash, request, jsonify
from flask_sqlalchemy import SQLAlchemy
from flask_login import LoginManager, current_user
from flask_bcrypt import Bcrypt
from flask_wtf.csrf import CSRFError
from sqlalchemy import inspect, text
import click
import os

from config import Config
from extensions import csrf, limiter, migrate
from models import db, User
from services.observability import init_observability


def create_app(config_override=None):
    app = Flask(__name__)
    app.config.from_object(Config)
    if config_override:
        app.config.update(config_override)

    # Strict production secret guard: fail fast if weak or missing secrets in production
    if app.config.get('IS_PRODUCTION') and not app.config.get('TESTING'):
        secret = (app.config.get('SECRET_KEY') or '').strip()
        if not secret or len(secret) < 24 or 'dev-secret' in secret.lower():
            raise RuntimeError(
                'Production startup aborted: SECRET_KEY environment variable must be set to a strong random value (24+ chars).'
            )
        if app.config.get('ACCESS_GATE_ENABLED'):
            mkey = (app.config.get('MASTER_ACTIVATION_KEY') or '').strip()
            if not mkey or mkey == 'PRG-TEAM-CORE-2026':
                raise RuntimeError(
                    'Production startup aborted: MASTER_ACTIVATION_KEY must be set explicitly in production.'
                )

    # ProxyFix ensures correct client IP and HTTPS protocol behind Render/cloud reverse proxies
    from werkzeug.middleware.proxy_fix import ProxyFix
    app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1, x_prefix=1)

    # OWASP Security Headers + Tightened Content-Security-Policy (no Play CDN or unsafe-eval)
    @app.after_request
    def apply_security_headers(response):
        response.headers['X-Frame-Options'] = 'SAMEORIGIN'
        response.headers['X-Content-Type-Options'] = 'nosniff'
        response.headers['X-XSS-Protection'] = '1; mode=block'
        response.headers['Referrer-Policy'] = 'strict-origin-when-cross-origin'
        response.headers['Permissions-Policy'] = 'geolocation=(), microphone=(), camera=(self)'
        response.headers.setdefault(
            'Content-Security-Policy',
            "default-src 'self'; "
            "script-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net https://cdnjs.cloudflare.com; "
            "style-src 'self' 'unsafe-inline' https://fonts.googleapis.com https://cdnjs.cloudflare.com https://cdn.jsdelivr.net; "
            "font-src 'self' data: https://fonts.gstatic.com https://cdnjs.cloudflare.com; "
            "img-src 'self' data: blob: https:; "
            "connect-src 'self' https:; "
            "object-src 'none'; "
            "base-uri 'self'; "
            "frame-ancestors 'self';"
        )
        if request.is_secure or app.config.get('IS_PRODUCTION'):
            response.headers['Strict-Transport-Security'] = 'max-age=31536000; includeSubDomains'
        return response

    db.init_app(app)
    migrate.init_app(app, db)
    csrf.init_app(app)
    limiter.init_app(app)
    init_observability(app)
    bcrypt = Bcrypt(app)
    login_manager = LoginManager(app)
    login_manager.login_view = 'auth.login'
    login_manager.login_message_category = 'info'

    @login_manager.user_loader
    def load_user(user_id):
        return db.session.get(User, int(user_id))

    # Enforce mandatory password change on first login for newly provisioned accounts
    @app.before_request
    def enforce_password_change_guard():
        if not current_user.is_authenticated:
            return None
        if not getattr(current_user, 'must_change_password', False):
            return None
        allowed_endpoints = {'auth.change_password', 'auth.logout', 'static'}
        if request.endpoint in allowed_endpoints or (request.endpoint and request.endpoint.startswith('static')):
            return None
        flash('Please set a new personal password before accessing your workspace.', 'warning')
        return redirect(url_for('auth.change_password'))

    # Clean CSRF failure handler (JSON for AJAX requests, toast redirect for browser forms)
    @app.errorhandler(CSRFError)
    def handle_csrf_error(e):
        is_ajax = (
            request.headers.get('X-Requested-With') == 'XMLHttpRequest'
            or request.is_json
            or request.accept_mimetypes.best == 'application/json'
        )
        msg = 'Your session security token expired or was invalid. Please refresh and try again.'
        if is_ajax:
            return jsonify({'ok': False, 'error': msg}), 400
        flash(msg, 'danger')
        return redirect(request.referrer or url_for('auth.login'))

    # Clean Rate Limit (429) handler
    @app.errorhandler(429)
    def handle_rate_limit(e):
        is_ajax = (
            request.headers.get('X-Requested-With') == 'XMLHttpRequest'
            or request.is_json
            or request.accept_mimetypes.best == 'application/json'
        )
        msg = 'Too many attempts detected. Please wait a few minutes before trying again.'
        if is_ajax:
            return jsonify({'ok': False, 'error': msg}), 429
        flash(msg, 'danger')
        return redirect(request.referrer or url_for('auth.login')), 429

    def _wants_json_error():
        return (
            request.path.startswith('/api/')
            or request.headers.get('X-Requested-With') == 'XMLHttpRequest'
            or request.is_json
            or request.accept_mimetypes.best == 'application/json'
        )

    @app.errorhandler(403)
    def handle_403(e):
        if _wants_json_error():
            return jsonify({'ok': False, 'error': 'Access forbidden.'}), 403
        return render_template(
            'errors/error.html',
            code=403,
            title='Access Restricted',
            message='You do not have permission to view this resource or perform this action.',
            request_id=getattr(g, 'request_id', None),
        ), 403

    @app.errorhandler(404)
    def handle_404(e):
        if _wants_json_error():
            return jsonify({'ok': False, 'error': 'Resource not found.'}), 404
        return render_template(
            'errors/error.html',
            code=404,
            title='Page Not Found',
            message='The page or campus record you requested could not be found.',
            request_id=getattr(g, 'request_id', None),
        ), 404

    @app.errorhandler(500)
    def handle_500(e):
        db.session.rollback()
        app.logger.exception('Unhandled internal server error')
        if _wants_json_error():
            return jsonify({'ok': False, 'error': 'Internal server error.', 'request_id': getattr(g, 'request_id', None)}), 500
        return render_template(
            'errors/error.html',
            code=500,
            title='Something Went Wrong',
            message='An unexpected server error occurred. Please try again or share the reference ID below with support.',
            request_id=getattr(g, 'request_id', None),
        ), 500

    @app.context_processor
    def inject_globals():
        ctx = {
            'user_notifications': [],
            'unread_notif_count': 0,
            'demo_autofill_enabled': bool(app.config.get('DEMO_AUTOFILL_ENABLED', False)),
            'public_registration_enabled': bool(app.config.get('PUBLIC_REGISTRATION_ENABLED', False)),
        }
        if current_user.is_authenticated:
            from models import Notification
            try:
                notifs = Notification.query.filter_by(user_id=current_user.id).order_by(Notification.created_at.desc()).limit(10).all()
                ctx['user_notifications'] = notifs
                ctx['unread_notif_count'] = sum(1 for n in notifs if not n.is_read)
            except Exception:
                pass
        return ctx

    # Register blueprints
    from routes.auth import auth_bp
    from routes.super_admin import super_admin_bp
    from routes.platform_admin import platform_admin_bp
    from routes.hod import hod_bp
    from routes.faculty import faculty_bp
    from routes.student import student_bp
    from routes.events import events_bp
    from routes.ai_api import ai_api_bp
    from routes.landing import landing_bp
    from services.upload_security import files_bp
    from services.storage import is_s3_enabled

    app.register_blueprint(auth_bp)
    app.register_blueprint(super_admin_bp, url_prefix='/super_admin')
    app.register_blueprint(platform_admin_bp, url_prefix='/platform')
    app.register_blueprint(hod_bp, url_prefix='/hod')
    app.register_blueprint(faculty_bp, url_prefix='/faculty')
    app.register_blueprint(student_bp, url_prefix='/student')
    app.register_blueprint(events_bp)
    app.register_blueprint(ai_api_bp)
    app.register_blueprint(landing_bp)
    app.register_blueprint(files_bp)

    # Lightweight health probe for cloud load balancers & uptime monitors
    @app.route('/health')
    def health_check():
        try:
            db.session.execute(text('SELECT 1'))
            db_ok = True
        except Exception:
            db_ok = False
        status_code = 200 if db_ok else 503
        return jsonify({
            'status': 'ok' if db_ok else 'degraded',
            'database': 'ok' if db_ok else 'error',
            'storage': 's3' if is_s3_enabled() else 'local',
        }), status_code

    # Production Provisioning CLI Commands
    @app.cli.command('init-college')
    @click.option('--name', required=True, help='Full institution name (e.g. "Nitte University")')
    @click.option('--code', required=True, help='Short campus code for IDs (e.g. "NU")')
    @click.option('--domain', default='pragati.edu', help='Official college email domain (e.g. "nitte.edu.in")')
    @click.option('--address', default='', help='Campus address')
    @click.option('--admin-email', required=True, help='Institutional Super Admin email')
    @click.option('--admin-password', required=True, help='Temporary password for Super Admin (forced change on first login)')
    @click.option('--admin-name', default='Campus Administrator', help='Institutional Super Admin display name')
    def init_college_cli(name, code, domain, address, admin_email, admin_password, admin_name):
        """Initialize a clean single-tenant college instance with an Institutional Super Admin (no demo accounts)."""
        from models import Institution
        from routes.auth import validate_password_strength

        ok_pw, pw_err = validate_password_strength(admin_password)
        if not ok_pw:
            raise click.ClickException(pw_err)

        db.create_all()
        ensure_schema_columns()

        inst = Institution.query.first()
        if not inst:
            inst = Institution(name=name.strip(), code=code.strip().upper(), domain=domain.strip().lower(), address=address.strip())
            db.session.add(inst)
        else:
            inst.name = name.strip()
            inst.code = code.strip().upper()
            inst.domain = domain.strip().lower()
            if address.strip():
                inst.address = address.strip()

        email_clean = admin_email.strip().lower()
        existing = User.query.filter_by(email=email_clean).first()
        if existing:
            raise click.ClickException(f'User "{email_clean}" already exists.')

        admin_user = User(
            name=admin_name.strip(),
            email=email_clean,
            password=bcrypt.generate_password_hash(admin_password).decode('utf-8'),
            role='super_admin',
            department='Administration',
            status='active',
            must_change_password=True,
        )
        db.session.add(admin_user)
        db.session.commit()
        click.echo(f'College initialized: {inst.name} ({inst.code}, @{inst.domain}) | Super Admin: {email_clean}')

    @app.cli.command('create-platform-admin')
    @click.option('--email', required=True, help='KalpKrafts Platform Master Admin email')
    @click.option('--password', required=True, help='Strong password (8+ chars with letters & numbers)')
    @click.option('--name', default='KalpKrafts Platform Master', help='Display name')
    def create_platform_admin_cli(email, password, name):
        """Provision a KalpKrafts Platform Master Admin for /platform/dashboard."""
        from routes.auth import validate_password_strength

        ok_pw, pw_err = validate_password_strength(password)
        if not ok_pw:
            raise click.ClickException(pw_err)

        db.create_all()
        ensure_schema_columns()

        email_clean = email.strip().lower()
        if User.query.filter_by(email=email_clean).first():
            raise click.ClickException(f'User "{email_clean}" already exists.')

        master = User(
            name=name.strip(),
            email=email_clean,
            password=bcrypt.generate_password_hash(password).decode('utf-8'),
            role='platform_admin',
            department='KalpKrafts Platform Ops',
            status='active',
            must_change_password=False,
        )
        db.session.add(master)
        db.session.commit()
        click.echo(f'Platform Master Admin created: {email_clean}')

    if not os.path.exists(app.config.get('UPLOAD_FOLDER', 'uploads')):
        os.makedirs(app.config.get('UPLOAD_FOLDER', 'uploads'))

    def ensure_schema_columns():
        """Idempotently add new columns on existing SQLite/Postgres databases."""
        try:
            inspector = inspect(db.engine)
            tables = set(inspector.get_table_names())
            if 'user' in tables:
                cols = {c['name'] for c in inspector.get_columns('user')}
                if 'must_change_password' not in cols:
                    db.session.execute(text('ALTER TABLE "user" ADD COLUMN must_change_password BOOLEAN DEFAULT 0'))
                    db.session.commit()
            if 'institution' in tables:
                inst_cols = {c['name'] for c in inspector.get_columns('institution')}
                if 'domain' not in inst_cols:
                    db.session.execute(text("ALTER TABLE institution ADD COLUMN domain VARCHAR(120) DEFAULT 'pragati.edu'"))
                    db.session.commit()
        except Exception as exc:
            db.session.rollback()
            print(f"[Notice] Schema column check: {exc}")

    def ensure_default_accounts():
        try:
            from models import Department, Course, Institution

            # 1. Ensure Institution exists
            inst = Institution.query.first()
            if not inst:
                inst = Institution(name="Nitte University", code="NU", address="Mangaluru, Karnataka, India")
                db.session.add(inst)
                db.session.commit()

            # 2. Ensure basic Departments exist (check both name and code to avoid unique conflicts)
            depts_data = [
                ("Computer Science", "CSE"),
                ("Management", "MGT"),
                ("Science", "SCI")
            ]
            for d_name, d_code in depts_data:
                exists = Department.query.filter(
                    (Department.name == d_name) | (Department.code == d_code)
                ).first()
                if not exists:
                    db.session.add(Department(name=d_name, code=d_code))
            db.session.commit()

            # 3. Ensure basic Courses exist
            courses_data = [
                ("BCA", "UCA", "Computer Science"),
                ("B.Tech Computer Science", "CSE", "Computer Science"),
                ("BBA", "BBA", "Management")
            ]
            for c_name, c_code, c_dept in courses_data:
                if not Course.query.filter_by(code=c_code).first():
                    db.session.add(Course(name=c_name, code=c_code, department=c_dept))
            db.session.commit()

            admin_pw = bcrypt.generate_password_hash('admin123').decode('utf-8')
            pass_pw = bcrypt.generate_password_hash('password123').decode('utf-8')

            # 4. Super Admin
            admin = User.query.filter(User.role.in_(['super_admin', 'principal'])).first()
            if not admin:
                admin = User(
                    name='System Administrator',
                    email='admin@studysync.pro',
                    password=admin_pw,
                    role='super_admin',
                    department='Administration',
                    status='active'
                )
                db.session.add(admin)

            # 5. HOD
            hod = User.query.filter_by(role='hod').first()
            if not hod:
                hod = User(
                    name='Dr. BCA HOD',
                    email='hod@studysync.pro',
                    employee_id='NU26HOD001',
                    password=admin_pw,
                    role='hod',
                    department='Computer Science',
                    status='active'
                )
                db.session.add(hod)
                db.session.flush()
                cs_dept = Department.query.filter_by(name='Computer Science').first()
                if cs_dept:
                    cs_dept.hod_id = hod.id

            # 6. Faculty
            faculty = User.query.filter_by(role='faculty').first()
            if not faculty:
                faculty = User(
                    name='Prof. Jane Doe',
                    email='faculty@studysync.pro',
                    employee_id='NU26FAC001',
                    password=pass_pw,
                    role='faculty',
                    department='Computer Science',
                    designation='Assistant Professor',
                    status='active'
                )
                db.session.add(faculty)

            # 7. Student
            student = User.query.filter_by(role='student').first()
            if not student:
                student = User(
                    name='John Student',
                    email='student@studysync.pro',
                    registration_id='NU23UCA001',
                    password=pass_pw,
                    role='student',
                    department='Computer Science',
                    course_code='UCA',
                    semester=3,
                    cgpa=8.85,
                    status='active'
                )
                db.session.add(student)

            # 8. Dev Platform Master Admin (local dev only)
            p_admin = User.query.filter_by(role='platform_admin').first()
            if not p_admin:
                p_admin = User(
                    name='KalpKrafts Platform Master',
                    email='master@kalpkrafts.com',
                    password=bcrypt.generate_password_hash('master123').decode('utf-8'),
                    role='platform_admin',
                    department='KalpKrafts Platform Ops',
                    status='active'
                )
                db.session.add(p_admin)

            db.session.commit()
        except Exception as e:
            db.session.rollback()
            print(f"[Notice] Auto-seed status: {e}")

    with app.app_context():
        try:
            if app.config.get('AUTO_CREATE_TABLES'):
                db.create_all()
                ensure_schema_columns()
            if app.config.get('AUTO_SEED') and not app.config.get('IS_PRODUCTION') and not app.config.get('TESTING'):
                ensure_default_accounts()
        except Exception:
            pass

    return app


app = create_app()

if __name__ == '__main__':
    app.run(host='0.0.0.0', port=5000, debug=not app.config.get('IS_PRODUCTION'))
