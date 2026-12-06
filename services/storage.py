"""S3-compatible object storage backend (Cloudflare R2, AWS S3, Spaces, MinIO) with local fallback."""
import mimetypes
import os
from flask import abort, current_app, redirect, send_from_directory

try:
    import boto3
    from botocore.config import Config as BotoConfig
    from botocore.exceptions import ClientError
except ImportError:  # pragma: no cover
    boto3 = None
    BotoConfig = None
    ClientError = Exception


def is_s3_enabled():
    """True when S3-compatible object storage should be used for uploads."""
    mode = (current_app.config.get('STORAGE_BACKEND') or 'auto').strip().lower()
    bucket = (current_app.config.get('S3_BUCKET') or '').strip()
    if mode == 'local':
        return False
    if mode == 's3':
        if not bucket:
            raise RuntimeError('STORAGE_BACKEND=s3 requires S3_BUCKET to be configured.')
        return True
    # 'auto': use S3 whenever S3_BUCKET is configured
    return bool(bucket)


def _get_s3_client():
    if boto3 is None:
        raise RuntimeError('boto3 is required when S3 storage is enabled.')
    return boto3.client(
        's3',
        region_name=current_app.config.get('S3_REGION') or 'auto',
        endpoint_url=current_app.config.get('S3_ENDPOINT_URL') or None,
        aws_access_key_id=current_app.config.get('S3_ACCESS_KEY_ID') or None,
        aws_secret_access_key=current_app.config.get('S3_SECRET_ACCESS_KEY') or None,
        config=BotoConfig(signature_version='s3v4'),
    )


def _s3_key(category, stored_filename):
    prefix = (current_app.config.get('S3_PREFIX') or 'pragati/').strip().lstrip('/')
    if prefix and not prefix.endswith('/'):
        prefix += '/'
    return f'{prefix}{category}/{stored_filename}'


def _local_dir(category):
    base_dir = current_app.config.get('UPLOAD_FOLDER') or os.path.join(current_app.root_path, 'uploads')
    return os.path.join(base_dir, category)


def store_file_bytes(category, stored_filename, raw_bytes, content_type=None):
    """Persist validated file bytes to S3/R2 or local UPLOAD_FOLDER."""
    ctype = content_type or mimetypes.guess_type(stored_filename)[0] or 'application/octet-stream'

    if is_s3_enabled():
        client = _get_s3_client()
        bucket = current_app.config['S3_BUCKET']
        key = _s3_key(category, stored_filename)
        client.put_object(
            Bucket=bucket,
            Key=key,
            Body=raw_bytes,
            ContentType=ctype,
        )
        return {'backend': 's3', 'bucket': bucket, 'key': key}

    target_dir = _local_dir(category)
    os.makedirs(target_dir, exist_ok=True)
    full_path = os.path.join(target_dir, stored_filename)
    with open(full_path, 'wb') as fp:
        fp.write(raw_bytes)
    return {'backend': 'local', 'path': full_path}


def serve_stored_file(category, stored_filename, as_attachment=True):
    """Serve an authorized file via short-lived S3 presigned URL or local disk."""
    if is_s3_enabled():
        client = _get_s3_client()
        bucket = current_app.config['S3_BUCKET']
        key = _s3_key(category, stored_filename)
        try:
            client.head_object(Bucket=bucket, Key=key)
        except ClientError as exc:
            code = str(getattr(exc, 'response', {}).get('Error', {}).get('Code', ''))
            if code in ('404', 'NoSuchKey', 'NotFound'):
                abort(404)
            raise

        disposition = f'attachment; filename="{stored_filename}"' if as_attachment else f'inline; filename="{stored_filename}"'
        expiry = int(current_app.config.get('S3_PRESIGNED_EXPIRY', 300))
        signed_url = client.generate_presigned_url(
            'get_object',
            Params={
                'Bucket': bucket,
                'Key': key,
                'ResponseContentDisposition': disposition,
            },
            ExpiresIn=expiry,
        )
        resp = redirect(signed_url, code=302)
        resp.headers['Cache-Control'] = 'private, no-store'
        return resp

    target_dir = _local_dir(category)
    full_path = os.path.join(target_dir, stored_filename)
    if not os.path.isfile(full_path):
        abort(404)

    resp = send_from_directory(target_dir, stored_filename, as_attachment=as_attachment)
    resp.headers['X-Content-Type-Options'] = 'nosniff'
    resp.headers['Cache-Control'] = 'private, no-store'
    return resp


def delete_stored_file(category, stored_filename):
    """Delete a file from S3/R2 or local disk cleanly."""
    if is_s3_enabled():
        client = _get_s3_client()
        bucket = current_app.config['S3_BUCKET']
        key = _s3_key(category, stored_filename)
        try:
            client.delete_object(Bucket=bucket, Key=key)
            return True
        except Exception:
            return False

    full_path = os.path.join(_local_dir(category), stored_filename)
    if os.path.isfile(full_path):
        try:
            os.remove(full_path)
            return True
        except Exception:
            return False
    return False
