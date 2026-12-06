"""Secure file upload validation (extension + magic bytes + UUID names) and authorized file serving."""
import os
import uuid
from flask import Blueprint, abort, current_app
from flask_login import current_user, login_required
from werkzeug.utils import secure_filename

from models import AssignmentSubmission, AttendanceRecord, StudentNote
from services.storage import serve_stored_file, store_file_bytes

files_bp = Blueprint('files', __name__)

# Allowed extensions mapped to expected file header signatures (magic bytes)
# Empty tuple means validated as clean UTF-8 text (e.g. .txt, .csv)
MAGIC_SIGNATURES = {
    'pdf': (b'%PDF-',),
    'png': (b'\x89PNG\r\n\x1a\n',),
    'jpg': (b'\xff\xd8\xff',),
    'jpeg': (b'\xff\xd8\xff',),
    'gif': (b'GIF87a', b'GIF89a'),
    'webp': (b'RIFF',),
    'zip': (b'PK\x03\x04', b'PK\x05\x06', b'PK\x07\x08'),
    'docx': (b'PK\x03\x04',),
    'pptx': (b'PK\x03\x04',),
    'xlsx': (b'PK\x03\x04',),
    'doc': (b'\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1',),
    'ppt': (b'\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1',),
    'txt': (),
    'csv': (),
}

SAFE_INLINE_EXTS = {'pdf', 'png', 'jpg', 'jpeg', 'gif', 'webp'}

UPLOAD_CATEGORIES = {
    'course_files',
    'assignments',
    'submissions',
    'student_notes',
    'attendance_concerns',
}


def validate_and_save_upload(file_storage, category, allowed_exts=None):
    """
    Validate an uploaded FileStorage object (extension + magic-byte content check),
    save it outside static/ under UPLOAD_FOLDER/<category>/ with a UUID prefix,
    and return (stored_filename, secure_download_url, extension).
    Raises ValueError with a user-friendly message on invalid files.
    """
    if category not in UPLOAD_CATEGORIES:
        raise ValueError('Invalid upload category.')

    if not file_storage or not file_storage.filename:
        raise ValueError('No file provided.')

    orig_name = secure_filename(file_storage.filename)
    if not orig_name or '.' not in orig_name:
        raise ValueError('File must have a valid name and extension.')

    ext = orig_name.rsplit('.', 1)[-1].lower()
    permitted = set(allowed_exts) if allowed_exts is not None else set(
        current_app.config.get('ALLOWED_EXTENSIONS', MAGIC_SIGNATURES.keys())
    )
    if ext not in permitted or ext not in MAGIC_SIGNATURES:
        raise ValueError(
            f'File type ".{ext}" is not permitted. Allowed types: {", ".join(sorted(permitted))}.'
        )

    # Read header bytes for magic-byte inspection without exhausting the stream
    stream = file_storage.stream
    stream.seek(0)
    head = stream.read(32)
    if not head:
        raise ValueError('Uploaded file is empty.')

    expected_sigs = MAGIC_SIGNATURES[ext]
    if expected_sigs:
        if not any(head.startswith(sig) for sig in expected_sigs):
            raise ValueError(f'File content does not match the ".{ext}" file format.')
        if ext == 'webp' and head[8:12] != b'WEBP':
            raise ValueError('File content is not a valid WebP image.')
    else:
        # Text files (.txt, .csv): ensure no null bytes (binary masquerading as text)
        if b'\x00' in head:
            raise ValueError(f'Binary content is not allowed inside ".{ext}" files.')

    stream.seek(0)
    raw_bytes = stream.read()

    # Randomized UUID prefix prevents overwrites, collisions, and guessable URLs
    stored_filename = f'{uuid.uuid4().hex[:12]}_{orig_name}'
    store_file_bytes(category, stored_filename, raw_bytes, content_type=file_storage.mimetype)

    download_url = f'/files/{category}/{stored_filename}'
    return stored_filename, download_url, ext


@files_bp.route('/files/<category>/<path:filename>')
@login_required
def serve_protected_file(category, filename):
    """Serve uploaded files with strict authentication and ownership/role authorization."""
    if category not in UPLOAD_CATEGORIES:
        abort(404)

    safe_name = secure_filename(os.path.basename(filename))
    if not safe_name or safe_name != filename:
        abort(404)

    expected_url = f'/files/{category}/{safe_name}'
    is_privileged = current_user.role in ('super_admin', 'principal', 'hod', 'faculty')

    if category == 'submissions':
        if not is_privileged:
            owned = AssignmentSubmission.query.filter_by(
                student_id=current_user.id, file_path=expected_url
            ).first()
            if not owned:
                abort(403)
    elif category == 'student_notes':
        if current_user.role not in ('super_admin', 'principal'):
            owned = StudentNote.query.filter_by(
                student_id=current_user.id, attachment_path=expected_url
            ).first()
            if not owned:
                abort(403)
    elif category == 'attendance_concerns':
        if not is_privileged:
            owned = AttendanceRecord.query.filter_by(
                student_id=current_user.id, concern_doc=expected_url
            ).first()
            if not owned:
                abort(403)
    # course_files and assignments are accessible to any authenticated campus user

    ext = safe_name.rsplit('.', 1)[-1].lower() if '.' in safe_name else ''
    as_attachment = ext not in SAFE_INLINE_EXTS
    return serve_stored_file(category, safe_name, as_attachment=as_attachment)
