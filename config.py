import os
from datetime import timedelta
from dotenv import load_dotenv

# Automatically load local .env file if present (never overrides real host env vars)
load_dotenv(override=False)

db_url = os.environ.get('DATABASE_URL')
if db_url and db_url.startswith('postgres://'):
    db_url = db_url.replace('postgres://', 'postgresql://', 1)

_IS_PROD = (
    os.environ.get('FLASK_ENV', '').lower() == 'production'
    or os.environ.get('ENV', '').lower() == 'production'
    or os.environ.get('RENDER', '').lower() == 'true'
)

_DEV_SECRET_FALLBACK = 'pragati-local-dev-secret-change-in-production'
_DEV_MASTER_KEY_FALLBACK = 'PRG-TEAM-CORE-2026'


def _env_bool(name, default=False):
    val = os.environ.get(name)
    if val is None or val == '':
        return default
    return val.strip().lower() in ('true', '1', 'yes', 'on')


class Config:
    IS_PRODUCTION = _IS_PROD

    # Secrets: strict env var enforcement in production (validated in create_app)
    SECRET_KEY = os.environ.get('SECRET_KEY') or ('' if _IS_PROD else _DEV_SECRET_FALLBACK)
    SQLALCHEMY_DATABASE_URI = db_url or 'sqlite:///studysync.db'
    SQLALCHEMY_TRACK_MODIFICATIONS = False

    # Uploads (stored outside static/ so downloads require authorization)
    UPLOAD_FOLDER = os.path.join(os.path.abspath(os.path.dirname(__file__)), 'uploads')
    ALLOWED_EXTENSIONS = {'pdf', 'ppt', 'pptx', 'doc', 'docx', 'png', 'jpg', 'jpeg', 'gif', 'webp', 'txt', 'zip'}
    MAX_CONTENT_LENGTH = 16 * 1024 * 1024  # 16 MB max payload

    # Session & Cookie Security
    SESSION_COOKIE_HTTPONLY = True
    SESSION_COOKIE_SAMESITE = 'Lax'
    SESSION_COOKIE_SECURE = _env_bool('SESSION_COOKIE_SECURE', default=_IS_PROD)
    REMEMBER_COOKIE_HTTPONLY = True
    REMEMBER_COOKIE_SAMESITE = 'Lax'
    REMEMBER_COOKIE_SECURE = _env_bool('REMEMBER_COOKIE_SECURE', default=_IS_PROD)
    PERMANENT_SESSION_LIFETIME = timedelta(days=7)

    # Global CSRF Protection (Flask-WTF)
    WTF_CSRF_ENABLED = True
    WTF_CSRF_TIME_LIMIT = 4 * 3600  # 4 hours

    # Rate Limiting (uses REDIS_URL / RATELIMIT_STORAGE_URI in production)
    RATELIMIT_ENABLED = _env_bool('RATELIMIT_ENABLED', default=True)
    RATELIMIT_STORAGE_URI = os.environ.get('RATELIMIT_STORAGE_URI') or os.environ.get('REDIS_URL') or 'memory://'
    RATELIMIT_HEADERS_ENABLED = True

    # Auth & Onboarding Controls
    ACCESS_GATE_ENABLED = _env_bool('ACCESS_GATE_ENABLED', default=True)
    MASTER_ACTIVATION_KEY = os.environ.get('MASTER_ACTIVATION_KEY') or ('' if _IS_PROD else _DEV_MASTER_KEY_FALLBACK)
    PUBLIC_REGISTRATION_ENABLED = _env_bool('PUBLIC_REGISTRATION_ENABLED', default=False)
    DEMO_AUTOFILL_ENABLED = _env_bool('DEMO_AUTOFILL_ENABLED', default=(not _IS_PROD))
    AUTO_CREATE_TABLES = _env_bool('AUTO_CREATE_TABLES', default=(not _IS_PROD))
    AUTO_SEED = _env_bool('AUTO_SEED', default=(not _IS_PROD))
    PASSWORD_RESET_MAX_AGE_SECONDS = 1800  # 30 minutes
    PLATFORM_ADMIN_ALLOWED_IPS = [
        ip.strip() for ip in os.environ.get('PLATFORM_ADMIN_ALLOWED_IPS', '').split(',') if ip.strip()
    ]

    # S3-Compatible Cloud Object Storage (Cloudflare R2, AWS S3, DigitalOcean Spaces, MinIO)
    # Automatically falls back to local UPLOAD_FOLDER when S3_BUCKET is blank (local dev)
    STORAGE_BACKEND = os.environ.get('STORAGE_BACKEND', 'auto').strip().lower()  # auto | s3 | local
    S3_BUCKET = os.environ.get('S3_BUCKET', '').strip()
    S3_REGION = os.environ.get('S3_REGION', 'auto').strip()
    S3_ENDPOINT_URL = os.environ.get('S3_ENDPOINT_URL', '').strip() or None
    S3_ACCESS_KEY_ID = os.environ.get('S3_ACCESS_KEY_ID', '').strip() or None
    S3_SECRET_ACCESS_KEY = os.environ.get('S3_SECRET_ACCESS_KEY', '').strip() or None
    S3_PREFIX = os.environ.get('S3_PREFIX', 'pragati/').strip().lstrip('/')
    S3_PRESIGNED_EXPIRY = int(os.environ.get('S3_PRESIGNED_EXPIRY', '300'))

    # Optional SMTP Mail Settings (for password resets & onboarding emails)
    MAIL_HOST = os.environ.get('MAIL_HOST', '')
    MAIL_PORT = int(os.environ.get('MAIL_PORT', '587'))
    MAIL_USERNAME = os.environ.get('MAIL_USERNAME', '')
    MAIL_PASSWORD = os.environ.get('MAIL_PASSWORD', '')
    MAIL_FROM = os.environ.get('MAIL_FROM', 'no-reply@pragati.kalpkrafts.com')
    MAIL_USE_TLS = _env_bool('MAIL_USE_TLS', default=True)
    KALPKRAFTS_NOTIFY_EMAIL = os.environ.get('KALPKRAFTS_NOTIFY_EMAIL', 'contact@kalpkrafts.com').strip()
