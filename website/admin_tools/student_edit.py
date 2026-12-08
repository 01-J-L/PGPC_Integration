"""F3 (2026-12-D): Admin and Registrar edit a student's information and Student ID at any time.

* Every personal, family, address and education field of the student's application, whatever
  the application / enrollment status.
* The Student ID lives in TWO places - applicants.old_student_id (every application of the
  student; control_number too when it mirrors the ID) and student_users.old_student_id. Both are
  updated in ONE transaction. Format: the rule used when IDs are generated (P + 9 digits).
  Uniqueness is checked across both tables while holding the row lock of the student-number
  counter (system_settings.last_sequence_number), the same lock _generate_student_id takes, so
  two staff edits - or an edit and a check-in issuing a new number - cannot both take one ID.
* Everything else in the system keys students by integer ids (applicant_id, student_user_id):
  payments, receipts, assessments, grades, control numbers, regforms and check-ins all read the
  ID live from `applicants`, so they show the new value at once. Logins use the e-mail address.
* Audited in enrollment_audit_log ('student_info_edit', 'student_id_change') with old -> new
  values; a reason is required for an ID change.
"""

import re
from datetime import date, datetime

from sqlalchemy import text

from website import db
from website.admin_tools.common import AdminToolError, audit

STUDENT_ID_PATTERN = re.compile(r'^P\d{9}$')
STUDENT_ID_RULE = 'Student ID must start with P followed by 9 digits (e.g., P202400000).'
EMAIL = re.compile(r'^[^@\s]+@[^@\s]+\.[^@\s]+$')
MOBILE = re.compile(r'^09\d{9}$')

# (column, label, group, required_non_empty)
FIELDS = [
    ('last_name', 'Last Name', 'Personal', True), ('first_name', 'First Name', 'Personal', True),
    ('middle_name', 'Middle Name', 'Personal', False), ('date_of_birth', 'Date of Birth', 'Personal', True),
    ('place_of_birth', 'Place of Birth', 'Personal', False), ('sex', 'Sex', 'Personal', False),
    ('civil_status', 'Civil Status', 'Personal', False), ('religion', 'Religion', 'Personal', False),
    ('citizenship', 'Citizenship', 'Personal', False), ('mobile_number', 'Mobile No.', 'Personal', False),
    ('email_address', 'Email Address (application)', 'Personal', True),
    ('cultural_minority_group', 'Cultural Minority Group', 'Personal', False),
    ('physical_disability', 'Physical Disability', 'Personal', False),
    ('average_family_income', 'Average Family Income', 'Personal', False),
    ('permanent_address_street_barangay', 'Street / Barangay', 'Address', False),
    ('permanent_address_city_municipality', 'City / Municipality', 'Address', False),
    ('permanent_address_province', 'Province', 'Address', False),
    ('permanent_address_postal_code', 'Postal Code', 'Address', False),
    ('father_name', "Father's Name", 'Family', False), ('father_occupation', "Father's Occupation", 'Family', False),
    ('father_company_address', "Father's Address", 'Family', False),
    ('father_contact_number', "Father's Contact No.", 'Family', False),
    ('mother_maiden_name', "Mother's Maiden Name", 'Family', False),
    ('mother_occupation', "Mother's Occupation", 'Family', False),
    ('mother_company_address', "Mother's Address", 'Family', False),
    ('mother_contact_number', "Mother's Contact No.", 'Family', False),
    ('guardian_name', "Guardian's Name", 'Family', False), ('guardian_occupation', "Guardian's Occupation", 'Family', False),
    ('guardian_company_address', "Guardian's Address", 'Family', False),
    ('guardian_contact_number', "Guardian's Contact No.", 'Family', False),
    ('senior_high_school', 'Senior High School', 'Education', False),
    ('senior_high_school_address', 'SHS Address', 'Education', False),
    ('senior_high_school_track_strand', 'Strand', 'Education', False),
    ('senior_high_school_year_from', 'SHS Year From', 'Education', False),
    ('senior_high_school_year_to', 'SHS Year To', 'Education', False),
    ('tertiary_school', 'Tertiary School', 'Education', False),
    ('tertiary_school_address', 'Tertiary School Address', 'Education', False),
    ('tertiary_course', 'Tertiary Course', 'Education', False),
    ('tertiary_year_from', 'Tertiary Year From', 'Education', False),
    ('tertiary_year_to', 'Tertiary Year To', 'Education', False),
]
COLUMNS = [f[0] for f in FIELDS]
GROUPS = ['Personal', 'Address', 'Family', 'Education']
# NOT NULL text columns of `applicants`: an emptied value is stored as '' (never NULL)
NOT_NULL = {'sex', 'civil_status', 'religion', 'citizenship', 'mobile_number', 'email_address',
            'permanent_address_city_municipality', 'permanent_address_province', 'permanent_address_postal_code',
            'average_family_income', 'guardian_name', 'guardian_occupation', 'guardian_contact_number',
            'senior_high_school_track_strand', 'senior_high_school_year_from', 'senior_high_school_year_to'}
MAX_LEN = {'last_name': 100, 'first_name': 100, 'middle_name': 100, 'sex': 20, 'civil_status': 50, 'religion': 100,
           'citizenship': 100, 'mobile_number': 30, 'email_address': 255, 'permanent_address_city_municipality': 100,
           'permanent_address_province': 100, 'permanent_address_postal_code': 20, 'average_family_income': 100,
           'father_name': 255, 'father_occupation': 100, 'father_contact_number': 30, 'mother_maiden_name': 255,
           'mother_occupation': 100, 'mother_contact_number': 30, 'guardian_name': 255, 'guardian_occupation': 100,
           'guardian_contact_number': 30, 'senior_high_school_track_strand': 100, 'senior_high_school_year_from': 10,
           'senior_high_school_year_to': 10, 'tertiary_year_from': 10, 'tertiary_year_to': 10}


def valid_student_id(value):
    return bool(STUDENT_ID_PATTERN.fullmatch(str(value or '').strip().upper()))


def _q(sql, **p):
    return db.session.execute(text(sql), p)


def load(applicant_id, lock=False):
    cols = ', '.join(['applicant_id', 'student_user_id', 'old_student_id', 'control_number', 'application_status',
                      'program_choice', 'enrollment_year_level', 'section_id'] + COLUMNS)
    row = _q("SELECT %s FROM applicants WHERE applicant_id = :a%s" % (cols, ' FOR UPDATE' if lock else ''),
             a=applicant_id).mappings().first()
    return dict(row) if row else None


def _clean(col, raw):
    val = re.sub(r'[\x00-\x08\x0b\x0c\x0e-\x1f]', '', str(raw if raw is not None else '')).strip()
    if col == 'date_of_birth':
        if not val:
            raise AdminToolError('Date of Birth is required.')
        try:
            d = date.fromisoformat(val)
        except ValueError:
            raise AdminToolError('Date of Birth must be a valid date (YYYY-MM-DD).')
        if d >= date.today() or d.year < 1900:
            raise AdminToolError('Date of Birth is not a plausible date.')
        return d
    limit = MAX_LEN.get(col)
    if limit and len(val) > limit:
        raise AdminToolError('%s is too long (at most %d characters).' % (dict((f[0], f[1]) for f in FIELDS)[col], limit))
    if not val:
        return '' if col in NOT_NULL else None
    return val


def _same(a, b):
    norm = lambda v: '' if v is None else (v.isoformat() if isinstance(v, (date, datetime)) else str(v).strip())
    return norm(a) == norm(b)


def check_id_available(new_id, student_user_id, applicant_id):
    """Raise when another student already holds `new_id` (applicants or student_users)."""
    other = _q("SELECT applicant_id, last_name, first_name FROM applicants WHERE (old_student_id = :i OR control_number = :i) "
               "AND applicant_id <> :a AND (student_user_id IS NULL OR student_user_id <> :s) LIMIT 1",
               i=new_id, a=applicant_id, s=student_user_id or 0).mappings().first()
    if other is None and student_user_id:
        other = _q("SELECT id FROM student_users WHERE old_student_id = :i AND id <> :s LIMIT 1",
                   i=new_id, s=student_user_id).mappings().first()
    elif other is None:
        other = _q("SELECT id FROM student_users WHERE old_student_id = :i LIMIT 1", i=new_id).mappings().first()
    if other is not None:
        who = (' (%s, %s)' % (other['last_name'], other['first_name'])) if other.get('last_name') else ''
        raise AdminToolError('The Student ID %s is already used by another student%s. Choose a different ID.' % (new_id, who))


def _lock_id_counter():
    """The row lock _generate_student_id takes; created when missing so it always exists."""
    _q("INSERT IGNORE INTO system_settings (setting_key, setting_value) VALUES ('last_sequence_number', '0')")
    _q("SELECT setting_value FROM system_settings WHERE setting_key = 'last_sequence_number' FOR UPDATE").fetchone()


def edit_student(actor, applicant_id, form, reason=None, address=None, street=None):
    """See _edit_student. 2026-12-H: two staff saving at the same moment can deadlock on the ID counter; the one the database
    stops gets a message instead of an error page. Nothing of that save is stored."""
    from sqlalchemy.exc import DBAPIError
    try:
        return _edit_student(actor, applicant_id, form, reason, address, street)
    except DBAPIError as e:
        if getattr(e.orig, 'errno', None) not in (1205, 1213):           # lock wait timeout, deadlock
            raise
        db.session.rollback()
        raise AdminToolError('Another staff member saved at the same moment, so nothing was changed. Please save again.')


def _edit_student(actor, applicant_id, form, reason=None, address=None, street=None):
    """Apply the posted Edit Student form. `form` maps column -> new value (only posted columns are
    considered), plus 'old_student_id'. `address`/`street`: a resolved PSGC address (website.psgc),
    or None to keep the typed address fields. Returns {'changed': [...], 'id_change': (old, new) | None}.
    The caller commits (or rolls back on AdminToolError)."""
    cur = load(applicant_id, lock=True)
    if cur is None:
        raise AdminToolError('Student application not found.')
    reason = (reason or '').strip()
    updates, changed = {}, []
    labels = dict((f[0], f[1]) for f in FIELDS)
    required = {f[0] for f in FIELDS if f[3]}
    for col in COLUMNS:
        if col not in form:
            continue
        val = _clean(col, form.get(col))
        if col in required and (val is None or val == ''):
            raise AdminToolError('%s is required.' % labels[col])
        if not _same(val, cur[col]):
            if col == 'email_address' and val and not EMAIL.match(val):
                raise AdminToolError('Enter a valid e-mail address.')
            if col in ('mobile_number', 'guardian_contact_number', 'father_contact_number', 'mother_contact_number') \
                    and val and not MOBILE.match(val):
                raise AdminToolError('%s must be 11 digits starting with 09 (e.g., 09123456789).' % labels[col])
            updates[col] = val
            changed.append({'field': col, 'label': labels[col], 'before': cur[col], 'after': val})
    if address is not None:
        from website.psgc import legacy_columns
        for col, val in legacy_columns(address, street).items():
            if not _same(val, cur[col]):
                updates[col] = val
                if not any(c['field'] == col for c in changed):
                    changed.append({'field': col, 'label': labels[col], 'before': cur[col], 'after': val})
                else:
                    next(c for c in changed if c['field'] == col)['after'] = val

    # --- Student ID -----------------------------------------------------------------------------
    id_change = None
    if 'old_student_id' in form:
        new_id = (form.get('old_student_id') or '').strip().upper() or None
        old_id = (cur['old_student_id'] or '').strip().upper() or None
        if new_id != old_id:
            if new_id is None:
                raise AdminToolError('The Student ID cannot be removed; enter the corrected ID.')
            if not valid_student_id(new_id):
                raise AdminToolError(STUDENT_ID_RULE)
            if len(reason) < 5:
                raise AdminToolError('Give the reason for changing the Student ID (at least 5 characters).')
            _lock_id_counter()
            check_id_available(new_id, cur['student_user_id'], applicant_id)
            id_change = (old_id, new_id)

    if not updates and id_change is None and address is None:
        return {'changed': [], 'id_change': None}

    if updates:
        sets = ', '.join('`%s` = :%s' % (c, c) for c in updates)
        _q("UPDATE applicants SET %s, last_updated_at = NOW() WHERE applicant_id = :applicant_id" % sets,
           applicant_id=applicant_id, **updates)
    if address is not None:
        from website.psgc import save_address
        save_address(applicant_id, address, street, actor.name)

    if id_change is not None:
        old_id, new_id = id_change
        suid = cur['student_user_id']
        # every application of the student that carried the old ID (or no ID yet: this one)
        if suid:
            _q("UPDATE applicants SET old_student_id = :n, last_updated_at = NOW() WHERE student_user_id = :s "
               "AND (applicant_id = :a OR old_student_id = :o OR (:o IS NULL AND old_student_id IS NULL))",
               n=new_id, s=suid, a=applicant_id, o=old_id)
            # the permanent ID is mirrored into control_number when it is issued (_assign_permanent_student_id)
            if old_id:
                _q("UPDATE applicants SET control_number = :n WHERE student_user_id = :s AND control_number = :o",
                   n=new_id, s=suid, o=old_id)
            _q("UPDATE student_users SET old_student_id = :n, updated_at = NOW() WHERE id = :s", n=new_id, s=suid)
        else:
            _q("UPDATE applicants SET old_student_id = :n, last_updated_at = NOW() WHERE applicant_id = :a",
               n=new_id, a=applicant_id)
            if old_id:
                _q("UPDATE applicants SET control_number = :n WHERE applicant_id = :a AND control_number = :o",
                   n=new_id, a=applicant_id, o=old_id)
        audit('student_id_change', actor, {'before': old_id, 'after': new_id, 'reason': reason,
                                           'tables': ['applicants.old_student_id', 'applicants.control_number (when equal)',
                                                      'student_users.old_student_id']},
              applicant_id=applicant_id, student_user_id=suid)
    if changed:
        audit('student_info_edit', actor, {'changes': [{k: v for k, v in c.items() if k != 'label'} for c in changed],
                                           'reason': reason or None,
                                           'status_at_edit': cur['application_status'],
                                           'psgc_address': address and {k: address[k] for k in
                                                                        ('region_code', 'province_code', 'city_code',
                                                                         'barangay_code')}},
              applicant_id=applicant_id, student_user_id=cur['student_user_id'])
    db.session.flush()
    return {'changed': changed, 'id_change': id_change}


def history(applicant_id, limit=30):
    import json as _json
    rows = _q("SELECT action, details, performed_by, performed_role, performed_at FROM enrollment_audit_log "
              "WHERE applicant_id = :a AND action IN ('student_info_edit', 'student_id_change', 'edit_student_ids', "
              "'section_transfer') ORDER BY id DESC LIMIT %d" % int(limit), a=applicant_id).mappings().all()
    out = []
    for r in rows:
        try:
            d = _json.loads(r['details'] or '{}')
        except ValueError:
            d = {}
        out.append(dict(r, data=d))
    return out
