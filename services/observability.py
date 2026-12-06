"""Structured JSON logging, request correlation IDs, latency metrics, and optional Sentry monitoring."""
import json
import logging
import os
import time
import uuid
from datetime import datetime, timezone

from flask import g, request
from flask_login import current_user


class JsonLogFormatter(logging.Formatter):
    def format(self, record):
        payload = {
            'timestamp': datetime.now(timezone.utc).isoformat(),
            'level': record.levelname,
            'logger': record.name,
            'message': record.getMessage(),
        }
        for attr in ('request_id', 'method', 'path', 'status', 'duration_ms', 'user_id', 'remote_addr'):
            val = getattr(record, attr, None)
            if val is not None:
                payload[attr] = val
        if record.exc_info:
            payload['exception'] = self.formatException(record.exc_info)
        return json.dumps(payload, ensure_ascii=False)


def init_observability(app):
    """Configure structured logging, X-Request-ID tracing, and optional Sentry error tracking."""
    level_name = (os.environ.get('LOG_LEVEL') or 'INFO').upper()
    log_level = getattr(logging, level_name, logging.INFO)

    if app.config.get('IS_PRODUCTION') and not app.config.get('TESTING'):
        handler = logging.StreamHandler()
        handler.setFormatter(JsonLogFormatter())
        app.logger.handlers = [handler]
        app.logger.setLevel(log_level)
        app.logger.propagate = False
    else:
        app.logger.setLevel(log_level)

    # Optional Sentry SDK integration when SENTRY_DSN is configured
    sentry_dsn = (os.environ.get('SENTRY_DSN') or '').strip()
    if sentry_dsn and not app.config.get('TESTING'):
        try:
            import sentry_sdk
            from sentry_sdk.integrations.flask import FlaskIntegration

            sentry_sdk.init(
                dsn=sentry_dsn,
                integrations=[FlaskIntegration()],
                traces_sample_rate=float(os.environ.get('SENTRY_TRACES_SAMPLE_RATE', '0.1')),
                environment=os.environ.get('FLASK_ENV', 'production'),
            )
            app.logger.info('Sentry error monitoring initialized.')
        except ImportError:
            app.logger.warning('SENTRY_DSN is set, but sentry-sdk[flask] is not installed.')

    @app.before_request
    def _start_request_timer():
        g.request_id = (request.headers.get('X-Request-ID') or uuid.uuid4().hex[:12])[:64]
        g.request_start = time.perf_counter()

    @app.after_request
    def _record_request_log(response):
        req_id = getattr(g, 'request_id', None)
        if req_id:
            response.headers['X-Request-ID'] = req_id

        if app.config.get('IS_PRODUCTION') and not request.path.startswith('/static/'):
            duration_ms = round((time.perf_counter() - getattr(g, 'request_start', time.perf_counter())) * 1000.0, 2)
            uid = current_user.id if (current_user and current_user.is_authenticated) else None
            app.logger.info(
                'http_request',
                extra={
                    'request_id': req_id,
                    'method': request.method,
                    'path': request.path,
                    'status': response.status_code,
                    'duration_ms': duration_ms,
                    'user_id': uid,
                    'remote_addr': request.remote_addr,
                },
            )
        return response
