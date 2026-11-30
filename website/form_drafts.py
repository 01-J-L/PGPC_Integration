"""Server-side autosave of student forms (2026-11 audit, 6.1).

Drafts live in the database (form_drafts), one per student account and form, never
in browser storage. A draft is accepted only while the form can still be submitted,
so an old draft can never overwrite a finalized/approved record, and it is deleted
in the same transaction that submits the form.
"""

import json
import re

FORM_KEYS = ('admission', 'enrollment', 're_enrollment')
MAX_FIELDS = 400
MAX_VALUE_LEN = 4000
MAX_BYTES = 200 * 1024
# never stored: secrets, one-time tokens, uploads
_SKIP = re.compile(r'(password|passwd|csrf|token|captcha|otp|_file_input$|^photo$)', re.I)
_NAME = re.compile(r'^[A-Za-z0-9_\-\[\]\.]{1,80}$')

# when may a draft still be saved?
ADMISSION_BLOCKING_STATUSES = ('Pending', 'In Review', 'Approved', 'Scheduled', 'Passed', 'Enrolling',
                               'Eligible for Enrollment')
ENROLLMENT_OPEN_STATUSES = ('Passed', 'Eligible for Enrollment', 'Enrolling')


class DraftError(Exception):
    def __init__(self, message, status=400):
        super().__init__(message)
        self.message, self.status = message, status


def clean(data):
    """Keep only plain form fields: {name: str | [str, ...]}."""
    if not isinstance(data, dict):
        raise DraftError('Invalid draft.')
    out = {}
    for name, value in data.items():
        if not isinstance(name, str) or not _NAME.match(name) or _SKIP.search(name):
            continue
        if isinstance(value, list):
            vals = [str(v)[:MAX_VALUE_LEN] for v in value[:50] if isinstance(v, (str, int, float, bool))]
            out[name] = vals
        elif isinstance(value, (str, int, float, bool)) or value is None:
            out[name] = '' if value is None else str(value)[:MAX_VALUE_LEN]
        if len(out) >= MAX_FIELDS:
            break
    encoded = json.dumps(out, ensure_ascii=False)
    if len(encoded.encode('utf-8')) > MAX_BYTES:
        raise DraftError('The draft is too large to save.', 413)
    return out, encoded


def can_save(form_key, applications, applicant_id=None):
    """None when a draft of `form_key` may be saved for this student, else why not.

    applications: the student's applicant rows [{'applicant_id', 'application_status'}]."""
    if form_key not in FORM_KEYS:
        return 'Unknown form.'
    if form_key == 'admission':
        if any(a['application_status'] in ADMISSION_BLOCKING_STATUSES for a in applications):
            return 'Your application was already submitted.'
        return None
    mine = next((a for a in applications if a['applicant_id'] == applicant_id), None)
    if mine is None:
        return 'Application not found.'
    if mine['application_status'] not in ENROLLMENT_OPEN_STATUSES:
        return 'This enrollment form can no longer be changed (status: %s).' % mine['application_status']
    return None
