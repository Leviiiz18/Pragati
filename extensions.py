"""Shared Flask extensions (CSRF protection, distributed rate limiting, and DB migrations)."""
import os
from flask import request
from flask_wtf.csrf import CSRFProtect
from flask_limiter import Limiter
from flask_migrate import Migrate


def get_client_ip():
    """Resolve real client IP safely behind ProxyFix / reverse proxies."""
    forwarded = request.headers.get('X-Forwarded-For', '')
    if forwarded:
        return forwarded.split(',')[0].strip()
    return request.remote_addr or '127.0.0.1'


csrf = CSRFProtect()
migrate = Migrate()
limiter = Limiter(
    key_func=get_client_ip,
    storage_uri=os.environ.get('RATELIMIT_STORAGE_URI') or os.environ.get('REDIS_URL') or 'memory://',
    default_limits=[],
)
