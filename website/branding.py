"""Institution branding for printed documents (2026-11 audit, 2.5 / 4.1 / 8).

Receipts, statements of account and section masterlists print the complete
institution name - never the abbreviation "PGPC-" alone - and the college logo.
The logo and the receipt template image are uploaded by authorized staff on the
receipt designer page and stored under static/images/uploads.
"""

import os

from flask import url_for

INSTITUTION_NAME = 'PADRE GARCIA POLYTECHNIC COLLEGE'
INSTITUTION_ADDRESS = 'Brgy. Castillo, Padre Garcia, Batangas 4224'
DEFAULT_LOGO = 'logopgpc.png'                 # in /static
LOGO_KEY = 'print_logo_file'                  # system_settings
RECEIPT_BG_KEY = 'receipt_background_file'
RECEIPT_PRINT_BG_KEY = 'receipt_print_background'
RECEIPT_SHOW_HEADER_KEY = 'receipt_show_header'

ALLOWED_IMAGE_EXTENSIONS = ('.png', '.jpg', '.jpeg')
MAX_IMAGE_BYTES = 2 * 1024 * 1024


def _setting(key):
    try:
        from sqlalchemy import text
        from website import db
        return db.session.execute(text("SELECT setting_value FROM system_settings WHERE setting_key = :k"),
                                  {'k': key}).scalar()
    except Exception:          # printing must never fail because of branding
        return None


def upload_exists(filename):
    if not filename:
        return False
    from flask import current_app
    return os.path.isfile(os.path.join(current_app.config['UPLOAD_FOLDER'], os.path.basename(filename)))


def branding():
    """Jinja global: {'name', 'address', 'logo_url', 'custom_logo'}."""
    logo = _setting(LOGO_KEY)
    if logo and upload_exists(logo):
        url = url_for('static', filename='images/uploads/' + os.path.basename(logo))
        custom = True
    else:
        url = url_for('static', filename=DEFAULT_LOGO)
        custom = False
    return {'name': INSTITUTION_NAME, 'address': INSTITUTION_ADDRESS, 'logo_url': url, 'custom_logo': custom}


def sniff_image(head):
    """'png' / 'jpeg' from the first bytes of a file, else None (the client-sent
    filename and Content-Type are not trusted)."""
    if head.startswith(b'\x89PNG\r\n\x1a\n'):
        return 'png'
    if head[:3] == b'\xff\xd8\xff':
        return 'jpeg'
    return None


def validate_image_upload(file_storage, max_bytes=MAX_IMAGE_BYTES):
    """Returns (error or None, kind). Checks extension, real image signature and size."""
    if not file_storage or not file_storage.filename:
        return 'Choose an image file.', None
    ext = os.path.splitext(file_storage.filename)[1].lower()
    if ext not in ALLOWED_IMAGE_EXTENSIONS:
        return 'Only PNG, JPG and JPEG images are allowed.', None
    stream = file_storage.stream
    stream.seek(0, os.SEEK_END)
    size = stream.tell()
    stream.seek(0)
    if size == 0:
        return 'The image file is empty.', None
    if size > max_bytes:
        return 'The image is too large (maximum %d MB).' % (max_bytes // (1024 * 1024)), None
    kind = sniff_image(stream.read(16))
    stream.seek(0)
    if kind is None:
        return 'The file is not a valid PNG or JPEG image.', None
    if (kind == 'png') != (ext == '.png'):
        return 'The file extension does not match the image type.', None
    return None, kind
