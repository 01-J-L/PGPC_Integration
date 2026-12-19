"""Security review 2026-12-18 (H-3): student "Downloads" files.

Before: staff could upload ANY file type (an .html or .svg page ran script on the site's own
domain), and every file was public under /static/uploads/downloads/ whatever program, year
or section it was meant for.

Now:
* ``check_upload`` accepts only documents, spreadsheets, slides and images, by extension
  AND content (magic bytes), so a renamed .html file is refused.
* the files stay in the same folder (complete backups already include it), but they are
  sent only by ``/student/downloads/file/<id>``: staff, or a student the file is targeted
  at. The direct /static URL answers 404 from Flask; nginx must refuse it too (see
  deploy/nginx_pgpc_security.conf), because nginx serves /static/ itself in production.
* the file is always sent as an attachment, except PDF and images, which are shown inline
  with their real type (never text/html).
"""
import os

DOWNLOAD_SUBDIR = ('uploads', 'downloads')
STATIC_PREFIX = '/static/uploads/downloads/'
STAFF_ROLES = ('admin', 'registrar', 'secretary')          # the roles that manage Downloads

OLE = b'\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1'          # .doc / .xls / .ppt (Office 97-2003)
ZIP = (b'PK\x03\x04',)                              # .docx / .xlsx / .pptx (Office Open XML)

# extension -> (allowed magic prefixes, mimetype used when sending, may be shown inline)
ALLOWED = {
    '.pdf': ((b'%PDF-',), 'application/pdf', True),
    '.png': ((b'\x89PNG\r\n\x1a\n',), 'image/png', True),
    '.jpg': ((b'\xff\xd8\xff',), 'image/jpeg', True),
    '.jpeg': ((b'\xff\xd8\xff',), 'image/jpeg', True),
    '.webp': ((b'RIFF',), 'image/webp', True),
    '.doc': ((OLE,), 'application/msword', False),
    '.xls': ((OLE,), 'application/vnd.ms-excel', False),
    '.ppt': ((OLE,), 'application/vnd.ms-powerpoint', False),
    '.docx': (ZIP, 'application/vnd.openxmlformats-officedocument.wordprocessingml.document', False),
    '.xlsx': (ZIP, 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet', False),
    '.pptx': (ZIP, 'application/vnd.openxmlformats-officedocument.presentationml.presentation', False),
}
MAX_BYTES = 25 * 1024 * 1024
ALLOWED_TEXT = 'PDF, Word, Excel, PowerPoint, JPG, PNG or WEBP'


def folder(static_folder):
    return os.path.join(static_folder, *DOWNLOAD_SUBDIR)


def check_upload(file_storage):
    """None when the uploaded file may be published, else the message to show."""
    name = getattr(file_storage, 'filename', '') or ''
    ext = os.path.splitext(name)[1].lower()
    if ext not in ALLOWED:
        return 'This file type is not allowed. Allowed: %s.' % ALLOWED_TEXT
    stream = file_storage.stream
    head = stream.read(16)
    stream.seek(0, os.SEEK_END)
    size = stream.tell()
    stream.seek(0)
    if size == 0:
        return 'The file is empty.'
    if size > MAX_BYTES:
        return 'The file is too large (max %d MB).' % (MAX_BYTES // (1024 * 1024))
    magics = ALLOWED[ext][0]
    if not any(head.startswith(m) for m in magics) or (ext == '.webp' and head[8:12] != b'WEBP'):
        return "The file's content does not match its extension (%s). Allowed: %s." % (ext, ALLOWED_TEXT)
    return None


def send_info(filename):
    """(mimetype, inline allowed) for a stored file; unknown types download only."""
    ext = os.path.splitext(filename or '')[1].lower()
    if ext in ALLOWED:
        return ALLOWED[ext][1], ALLOWED[ext][2]
    return 'application/octet-stream', False


def student_may_see(row, program, year_level, section_name):
    """The same targeting rule as the student's Downloads page (views.student_downloads)."""
    def ok(target, mine):
        return (target or 'All') == 'All' or target == mine
    return (ok(row.get('target_program'), program) and ok(row.get('target_year_level'), year_level)
            and ok(row.get('target_section'), section_name or 'Unassigned'))


def init_app(app):
    """Refuse the direct /static URL of these files when Flask serves /static itself."""
    from flask import request, abort

    @app.before_request
    def _block_direct_download_files():
        if request.path.startswith(STATIC_PREFIX):
            abort(404)
