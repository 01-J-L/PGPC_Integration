"""2026-12-I (3.1): staff correct a student account that has not submitted any form yet.

Registered Accounts (website/auth.py) lists the `student_users` rows without an `applicants` row. Only those can be
edited here, and that is checked again in the save with the account row locked: submitting a form needs the same row
(foreign key), so an account that submits at the same moment is refused and keeps what the student sees.

* The rules are the ones of the sign-up page: a new student has no Student ID, an old student has one (P + 9 digits)
  that nobody else uses (student_users and applicants, behind the same counter lock as every other ID change).
* Drafts belong to the account id, not to the e-mail address, so they stay with the account.
* A changed e-mail address cancels a waiting OTP and a waiting reset link: both were sent to the old address.
* A password is never typed, shown or stored here. Staff can only send the normal reset link to the student.
* Audited in enrollment_audit_log ('account_edit', 'account_reset_link'), before -> after, without secrets.
"""

import secrets
from datetime import datetime, timedelta

from sqlalchemy import text
from sqlalchemy.exc import DBAPIError, IntegrityError

from website import db
from website.admin_tools.common import AdminToolError, audit
from website.admin_tools.student_edit import STUDENT_ID_RULE, _lock_id_counter, check_id_available, valid_student_id

FLAG = 'i1_registered_account_edit'
TYPES = {'new': 'New', 'old': 'Old'}
LABELS = {'email': 'E-mail', 'student_type': 'Type', 'old_student_id': 'Student ID', 'is_verified': 'Verified'}
HAS_FORM = 'This account has submitted a form in the meantime, so it can no longer be changed here. Use the Applications pages.'


def enabled():
    from website import feature_flags
    return feature_flags.enabled(FLAG)


def stamp(value):
    """updated_at as the page sends it back, to notice a change made in another tab."""
    return value.strftime('%Y%m%d%H%M%S') if value else ''


def _locked(student_user_id):
    """The account row, locked, or AdminToolError when it is gone or has an application."""
    row = db.session.execute(text("SELECT id, email, old_student_id, student_type, is_verified, updated_at FROM student_users "
                                  "WHERE id = :i FOR UPDATE"), {'i': student_user_id}).mappings().first()
    if row is None:
        raise AdminToolError('That account no longer exists.')
    if db.session.execute(text("SELECT 1 FROM applicants WHERE student_user_id = :i LIMIT 1 LOCK IN SHARE MODE"),
                          {'i': student_user_id}).first():
        raise AdminToolError(HAS_FORM)
    return dict(row)


def clean_email(raw):
    from email_validator import EmailNotValidError, validate_email
    try:
        return validate_email((raw or '').strip(), check_deliverability=False).normalized
    except EmailNotValidError:
        raise AdminToolError('Enter a valid e-mail address.')


def edit(actor, student_user_id, form):
    """Apply the posted values. Returns [(label, before, after)]. The caller commits, or rolls back on AdminToolError."""
    try:
        return _edit(actor, student_user_id, form)
    except IntegrityError:                               # somebody registered the address between the check and the save
        db.session.rollback()
        raise AdminToolError('That e-mail address is already used by another account. Nothing was changed.')
    except DBAPIError as e:
        if getattr(e.orig, 'errno', None) not in (1205, 1213):           # lock wait timeout, deadlock
            raise
        db.session.rollback()
        raise AdminToolError('Another staff member saved at the same moment, so nothing was changed. Please save again.')


def _edit(actor, student_user_id, form):
    kind = (form.get('student_type') or '').strip().lower()
    if kind not in TYPES:
        raise AdminToolError('Choose the student type (new or old).')
    if form.get('is_verified') not in ('0', '1'):
        raise AdminToolError('Choose the account status.')
    cur = _locked(student_user_id)
    if form.get('seen') is not None and form.get('seen') != stamp(cur['updated_at']):
        raise AdminToolError('This account changed since you opened the page. Nothing was saved; check it and try again.')
    old = {'email': cur['email'], 'student_type': cur['student_type'], 'old_student_id': cur['old_student_id'] or None,
           'is_verified': bool(cur['is_verified'])}
    # a value that is not touched is kept as it is, also when it is older than today's rules
    typed = (form.get('email') or '').strip()
    email = old['email'] if typed.lower() == old['email'].lower() else clean_email(typed)
    student_id = (form.get('old_student_id') or '').strip().upper() or None
    if kind == 'new':                                                    # sign-up rule: a new student has no ID yet
        student_id = old['old_student_id'] if old['student_type'] == 'new' else None
    elif (student_id != old['old_student_id'] or old['student_type'] != 'old') and not valid_student_id(student_id):
        raise AdminToolError(STUDENT_ID_RULE)
    new = {'email': email, 'student_type': kind, 'old_student_id': student_id, 'is_verified': form.get('is_verified') == '1'}
    changed = [k for k in new if new[k] != old[k]]
    if not changed:
        return []
    if 'email' in changed and db.session.execute(text("SELECT 1 FROM student_users WHERE email = :e AND id <> :i LIMIT 1"),
                                                 {'e': email, 'i': student_user_id}).first():
        raise AdminToolError('The e-mail address %s is already used by another account.' % email)
    if 'old_student_id' in changed and student_id:
        _lock_id_counter()
        check_id_available(student_id, student_user_id, 0)
    sets = ''.join(', %s = :%s' % (k, k) for k in changed)
    if 'email' in changed:
        sets += ', otp_code = NULL, otp_expiry = NULL, reset_token = NULL, reset_token_expiry = NULL'
    db.session.execute(text("UPDATE student_users SET updated_at = NOW()%s WHERE id = :i" % sets),
                       dict({k: new[k] for k in changed}, i=student_user_id))
    audit('account_edit', actor, {'changes': [{'field': k, 'before': old[k], 'after': new[k]} for k in changed]},
          student_user_id=student_user_id)
    db.session.flush()
    show = lambda k, v: {True: 'yes', False: 'no', None: 'none'}.get(v, v) if k != 'student_type' else TYPES.get(v, v)
    return [(LABELS[k], show(k, old[k]), show(k, new[k])) for k in changed]


def new_reset_token(actor, student_user_id):
    """(e-mail, token) of a fresh reset link, valid for one hour as on the Forgot Password page. The caller commits, then
    sends the e-mail. The token itself is never shown to staff and never logged."""
    cur = _locked(student_user_id)
    token = secrets.token_urlsafe(32)
    db.session.execute(text("UPDATE student_users SET reset_token = :t, reset_token_expiry = :e WHERE id = :i"),
                       {'t': token, 'e': datetime.now() + timedelta(hours=1), 'i': student_user_id})
    audit('account_reset_link', actor, {'email': cur['email']}, student_user_id=student_user_id)
    db.session.flush()
    return cur['email'], token
