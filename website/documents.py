"""Student documents (2026-11 audit, Phase 5 and file-upload security).

One registry of the document columns on `applicants`, with which ones are REQUIRED
for a new student and for an existing (continuing / old) student. Existing students'
admission documents are normally already on file, so for them every document is
optional: a missing optional document never blocks enrollment, and it can be
uploaded later. Required documents for new students are still enforced.

Uploads are validated by their CONTENT (magic bytes), never by the browser-supplied
Content-Type, and served back only with an allow-listed type, so an uploaded HTML
or script file cannot be delivered as a page (stored XSS).
"""

import os

# key: (column prefix on applicants, label, required for NEW, required for EXISTING, stage)
DOCUMENTS = {
    'diploma': ('shs_diploma', 'Good Moral Certificate / SHS Diploma', True, False, 'application'),
    'card': ('shs_card', 'Barangay Certificate / SHS Card', True, False, 'application'),
    'birth_cert': ('birth_certificate', 'PSA Birth Certificate', True, False, 'application'),
    'enrollment_card': ('enrollment_shs_card', 'Form 138 (SHS Card)', False, False, 'enrollment'),
    'enrollment_diploma': ('enrollment_shs_diploma', 'SHS Diploma', False, False, 'enrollment'),
    'enrollment_good_moral': ('enrollment_good_moral', 'Good Moral Certificate', False, False, 'enrollment'),
    'enrollment_psa': ('enrollment_psa_birth', 'PSA Birth Certificate', False, False, 'enrollment'),
    'enrollment_photos': ('enrollment_photos_2x2', '2x2 Photos', False, False, 'enrollment'),
    'enrollment_fee': ('enrollment_entrance_fee_proof', 'Entrance Fee Proof', False, False, 'enrollment'),
    'enrollment_voters': ('enrollment_voters_id', "Voter's ID / Certificate", False, False, 'enrollment'),
    'enrollment_cbs': ('enrollment_cbs', 'Verified CBS', False, False, 'enrollment'),
    'enrollment_brgy': ('enrollment_brgy_cert', 'Barangay Certification', False, False, 'enrollment'),
}

# form field name of the application form -> registry key
APPLICATION_FIELDS = {'shs_diploma_file_input': 'diploma', 'shs_card_file_input': 'card',
                      'birth_certificate_file_input': 'birth_cert'}

SAFE_MIMETYPES = {'pdf': 'application/pdf', 'png': 'image/png', 'jpeg': 'image/jpeg', 'webp': 'image/webp'}
EXTENSIONS = {'pdf': ('.pdf',), 'png': ('.png',), 'jpeg': ('.jpg', '.jpeg'), 'webp': ('.webp',)}

# Students may add or replace their own documents while their application is open.
STUDENT_UPLOAD_STATUSES = ('Pending', 'In Review', 'Approved', 'Scheduled', 'Passed', 'Eligible for Enrollment',
                           'Enrolling')


def sniff(head):
    """'pdf' / 'png' / 'jpeg' / 'webp' from the first bytes, else None."""
    if head.startswith(b'%PDF-'):
        return 'pdf'
    if head.startswith(b'\x89PNG\r\n\x1a\n'):
        return 'png'
    if head[:3] == b'\xff\xd8\xff':
        return 'jpeg'
    if head[:4] == b'RIFF' and head[8:12] == b'WEBP':
        return 'webp'
    return None


def content_type(data, filename=None):
    """(kind, safe mimetype) of file bytes, or (None, None) when not an allowed type or
    when the extension contradicts the content."""
    kind = sniff(data[:16] if data else b'')
    if kind is None:
        return None, None
    if filename:
        ext = os.path.splitext(filename)[1].lower()
        if ext and ext not in EXTENSIONS[kind]:
            return None, None
    return kind, SAFE_MIMETYPES[kind]


def serve_mimetype(stored_mimetype, data):
    """Mimetype used when SENDING a stored document: from the content when possible,
    else the stored value only if allow-listed, else a download-only type."""
    kind = sniff(data[:16] if data else b'')
    if kind:
        return SAFE_MIMETYPES[kind]
    if stored_mimetype in SAFE_MIMETYPES.values():
        return stored_mimetype
    return 'application/octet-stream'


def is_required(key, is_existing):
    _, _, new_req, existing_req, _ = DOCUMENTS[key]
    return existing_req if is_existing else new_req


def checklist(applicant, is_existing, stages=('application', 'enrollment')):
    """[{'key','label','required','uploaded','filename','stage'}] for the student's documents."""
    get = (lambda k: applicant.get(k)) if isinstance(applicant, dict) else (lambda k: getattr(applicant, k, None))
    out = []
    for key, (prefix, label, _, _, stage) in DOCUMENTS.items():
        if stage not in stages:
            continue
        out.append({'key': key, 'label': label, 'required': is_required(key, is_existing), 'stage': stage,
                    'uploaded': bool(get(prefix + '_filename')), 'filename': get(prefix + '_filename')})
    return out


def missing_required(applicant, is_existing):
    return [d['label'] for d in checklist(applicant, is_existing) if d['required'] and not d['uploaded']]


def replace_document(cursor, applicant_id, key, data, filename, mimetype, actor_name, actor_role):
    """Store a document, keeping the previous file in document_history. Uses the caller's
    cursor/transaction (mysql-connector); the caller commits."""
    prefix = DOCUMENTS[key][0]
    cursor.execute(f"SELECT `{prefix}_file` AS f, `{prefix}_filename` AS n, `{prefix}_mimetype` AS m "
                   f"FROM applicants WHERE applicant_id = %s FOR UPDATE", (applicant_id,))
    row = cursor.fetchone()
    if row is None:
        raise ValueError('Application not found.')
    old = row if isinstance(row, dict) else {'f': row[0], 'n': row[1], 'm': row[2]}
    if old.get('f'):
        cursor.execute("""INSERT INTO document_history (applicant_id, column_prefix, file_data, filename, mimetype,
                                                        replaced_by, replaced_role, replaced_at)
                          VALUES (%s, %s, %s, %s, %s, %s, %s, NOW())""",
                       (applicant_id, prefix, old['f'], old.get('n'), old.get('m'), actor_name or 'unknown', actor_role))
    cursor.execute(f"UPDATE applicants SET `{prefix}_file` = %s, `{prefix}_filename` = %s, `{prefix}_mimetype` = %s, "
                   f"last_updated_at = NOW() WHERE applicant_id = %s", (data, filename, mimetype, applicant_id))
    return bool(old.get('f'))
