"""F10 (2026-12-D): an administrator deletes ONE student completely.

* Admin / superadmin only (checked on the server).
* Preview first: rows per table, and whether money is involved (valid payments, O.R. numbers,
  control numbers). The user types the student's ID (or full name) and a reason; with payments
  or issued numbers a second confirmation box is required.
* Before deleting, every row of the student is copied as JSON into `deleted_student_archive`
  (actor, reason, time, row counts) - in the SAME transaction, so there is never a delete without
  its archive.
* The delete runs in ONE transaction, in the table order of scripts/delete_one_student.sql
  (plus the 2026-12-D tables); any error rolls everything back.
* Counters are never touched: student-number, admission-number and control-number sequences live
  in system_settings / control_number_sequences, so deleted numbers are not reused.
"""

import base64
import json
from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import bindparam, text

from website import db
from website.admin_tools.common import AdminToolError, audit

REASON_MIN = 10

# (table, WHERE clause) in the order of scripts/delete_one_student.sql. Placeholders:
# :s = student_user_ids, :a = applicant_ids, :f = registration form ids, :p = payment ids.
PLAN = [
    ('financial_exceptions', "student_user_id IN :s OR applicant_id IN :a"),
    ('payment_verifications', "payment_id IN :p"),
    ('payment_submissions', "payment_id IN :p"),
    ('payment_revisions', "original_payment_id IN :p OR reversal_payment_id IN :p OR new_payment_id IN :p"),
    ('payment_reversals', "payment_id IN :p OR reversal_payment_id IN :p"),
    ('enrollment_overrides', "student_user_id IN :s OR applicant_id IN :a"),
    ('enrollment_assessment_items', "enrollment_assessment_id IN (SELECT id FROM enrollment_assessments WHERE "
                                    "student_user_id IN :s) OR assessment_id IN (SELECT id FROM assessments WHERE student_id IN :a)"),
    ('down_payments', "student_user_id IN :s OR applicant_id IN :a"),
    ('down_payment_guards', "student_user_id IN :s"),
    ('registration_form_subjects', "registration_form_id IN :f"),
    ('regform_post_checkin_changes', "registration_form_id IN :f OR student_user_id IN :s"),      # 2026-12-D
    ('payments', "student_id IN :a"),
    ('enrollment_checkins', "student_user_id IN :s OR applicant_id IN :a OR registration_form_id IN :f"),
    ('enrollment_assessments', "student_user_id IN :s OR applicant_id IN :a OR registration_form_id IN :f"),
    ('control_numbers', "student_user_id IN :s OR applicant_id IN :a OR registration_form_id IN :f"),
    ('voucher_returns', "student_id IN :a"),
    ('student_discounts_applied', "student_id IN :a"),
    ('section_assignment_batch_items', "applicant_id IN :a"),
    ('section_assignment_snapshots', "applicant_id IN :a"),                                       # 2026-12-H
    ('registration_forms', "id IN :f"),
    ('grade_edit_audit', "student_id IN :a"),                                                     # 2026-12-I
    ('grades', "student_id IN :a"),
    ('form_drafts', "student_user_id IN :s OR applicant_id IN :a"),
    ('enrollment_returns', "student_user_id IN :s OR applicant_id IN :a"),
    ('document_history', "applicant_id IN :a"),
    ('status_snapshots', "applicant_id IN :a"),                                                   # 2026-12-H
    ('assessments', "student_id IN :a"),
    ('application_messages', "applicant_id IN :a"),
    ('applicant_addresses', "applicant_id IN :a"),                                                # 2026-12-D
    ('student_payments', "student_user_id IN :s"),
    ('student_grades', "student_user_id IN :s"),
    ('student_curricula', "student_user_id IN :s"),
    ('applicants', "applicant_id IN :a"),
    ('student_enrollment_records', "student_user_id IN :s"),
    ('student_assessments', "student_user_id IN :s"),
    ('grade_holds', "student_user_id IN :s"),
    ('enrollment_checklist_items', "student_user_id IN :s"),
    ('down_payment_requirements', "student_user_id IN :s"),
    ('student_assistants', "student_user_id IN :s"),                                              # 2026-12-D
    ('sa_fee_waivers', "student_user_id IN :s"),                                                  # 2026-12-E
    ('archived_students', "student_user_id IN :s"),                                               # 2026-12-E
    ('student_users', "id IN :s"),
    ('enrollment_audit_log', "student_user_id IN :s OR applicant_id IN :a"),
    ('finance_audit_log', "applicant_id IN :a"),
    ('registration_form_changes', "registration_form_id IN :f"),
]
# Big binary columns are archived as base64 (documents/photos stay recoverable).
LABELS = {'payments': 'Payments / receipts', 'assessments': 'Charges', 'registration_forms': 'Registration forms',
          'enrollment_checkins': 'Check-ins', 'control_numbers': 'Control numbers', 'grades': 'Class-record grades',
          'student_grades': 'Grades', 'application_messages': 'Messages', 'applicants': 'Applications',
          'student_users': 'Student account', 'document_history': 'Replaced documents'}


def _existing_tables():
    rows = db.session.execute(text("SELECT TABLE_NAME FROM information_schema.TABLES WHERE TABLE_SCHEMA = DATABASE()"))
    return {r[0] for r in rows}


def _exec(sql, params):
    """Run `sql` with the list parameters it uses (each bound as an expanding IN list)."""
    import re
    used = {k: v for k, v in params.items() if re.search(r':%s\b' % k, sql)}
    stmt = text(sql)
    for k in used:
        stmt = stmt.bindparams(bindparam(k, expanding=True))
    return db.session.execute(stmt, used)


def _ids(applicant_id):
    row = db.session.execute(text("SELECT applicant_id, student_user_id FROM applicants WHERE applicant_id = :a"),
                             {'a': applicant_id}).mappings().first()
    if row is None:
        raise AdminToolError('Student application not found.')
    s = [row['student_user_id']] if row['student_user_id'] else []
    a = [r[0] for r in db.session.execute(text("SELECT applicant_id FROM applicants WHERE student_user_id IN :s")
                                          .bindparams(bindparam('s', expanding=True)), {'s': s or [0]})] if s else []
    if applicant_id not in a:
        a.append(applicant_id)
    f = [r[0] for r in _exec("SELECT id FROM registration_forms WHERE student_user_id IN :s OR applicant_id IN :a",
                             {'s': s or [0], 'a': a})]
    a = sorted(set(a) | {r[0] for r in _exec("SELECT applicant_id FROM registration_forms WHERE id IN :f",
                                             {'f': f or [0]})})
    p = [r[0] for r in _exec("SELECT id FROM payments WHERE student_id IN :a", {'a': a})]
    return {'s': s or [0], 'a': a or [0], 'f': f or [0], 'p': p or [0]}


def _jsonable(v):
    if isinstance(v, (bytes, bytearray)):
        return {'__b64__': base64.b64encode(bytes(v)).decode('ascii')}
    if isinstance(v, (datetime, date)):
        return v.isoformat()
    if isinstance(v, Decimal):
        return str(v)
    return v


def preview(applicant_id):
    """Rows per table that the delete would remove + the money facts."""
    ids = _ids(applicant_id)
    have = _existing_tables()
    counts = {}
    for table, where in PLAN:
        if table not in have:
            continue
        n = _exec("SELECT COUNT(*) FROM `%s` WHERE %s" % (table, where), ids).scalar()
        if n:
            counts[table] = int(n)
    st = db.session.execute(text(
        "SELECT a.applicant_id, a.student_user_id, a.first_name, a.middle_name, a.last_name, a.old_student_id, a.control_number, "
        "a.program_choice, a.application_status, su.email FROM applicants a LEFT JOIN student_users su ON su.id = a.student_user_id "
        "WHERE a.applicant_id = :a"), {'a': applicant_id}).mappings().first()
    money = _exec("SELECT COUNT(*) AS n, COALESCE(SUM(p.amount_paid), 0) AS total, "
                  "SUM(CASE WHEN p.receipt_number IS NOT NULL AND p.receipt_number <> '' THEN 1 ELSE 0 END) AS receipts "
                  "FROM payments p LEFT JOIN payment_reversals r ON r.payment_id = p.id "
                  "WHERE p.student_id IN :a AND p.amount_paid > 0 AND r.id IS NULL", {'a': ids['a']}).mappings().first()
    cns = [r[0] for r in _exec("SELECT number FROM control_numbers WHERE student_user_id IN :s OR applicant_id IN :a",
                               {'s': ids['s'], 'a': ids['a']})] if 'control_numbers' in have else []
    ors = [r[0] for r in _exec("SELECT receipt_number FROM payments WHERE student_id IN :a AND receipt_number IS NOT NULL "
                               "AND receipt_number <> ''", {'a': ids['a']})]
    has_money = bool(money['n']) or bool(cns) or bool(ors)
    # 2026-12-E (delete fix): money ever RECEIVED (cash, GCash, bank, check - reversed ones included, they
    # still appear in the reversed-payments report and the O.R. sequence). Credits (voucher, discount,
    # waiver) and contra entries are not money received.
    received = _exec("SELECT COUNT(*) AS n, COALESCE(SUM(p.amount_paid), 0) AS total FROM payments p "
                     "WHERE p.student_id IN :a AND p.amount_paid > 0 "
                     "AND COALESCE(p.payment_method, '') NOT IN ('Discount', 'Voucher', 'Waiver', 'Reversal')",
                     {'a': ids['a']}).mappings().first()
    from website import feature_flags
    blocked = bool(received['n']) and feature_flags.enabled('delete_block_with_payments')
    return {'student': dict(st) if st else None, 'ids': ids, 'counts': counts, 'labels': LABELS,
            'payments': {'count': int(money['n'] or 0), 'total': money['total'], 'receipts': int(money['receipts'] or 0)},
            'control_numbers': cns, 'receipt_numbers': ors, 'has_money': has_money,
            'money_received': {'count': int(received['n'] or 0), 'total': received['total']}, 'delete_blocked': blocked,
            'archived': is_archived(ids['s'][0]) if ids['s'] and ids['s'][0] else None,
            'confirm_tokens': [t for t in ((st or {}).get('old_student_id'), (st or {}).get('control_number')) if t]}


def _confirmation_ok(student, typed):
    typed = ' '.join((typed or '').split()).lower()
    if not typed:
        return False
    ids = {str(x).strip().lower() for x in (student.get('old_student_id'), student.get('control_number')) if x}
    names = {('%s %s' % (student['first_name'], student['last_name'])).lower(),
             ('%s, %s' % (student['last_name'], student['first_name'])).lower()}
    names = {' '.join(n.split()) for n in names}
    return typed in ids or typed in names


CREDIT_METHODS_NOT_MONEY = ('Discount', 'Voucher', 'Waiver', 'Reversal')


def _money_received_locked(applicant_ids):
    """Money ever received from these applicants, read with a LOCKING read (latest rows). 2026-12-G."""
    if not applicant_ids:
        return False
    rows = _exec("SELECT payment_method, amount_paid FROM payments WHERE student_id IN :a FOR UPDATE",
                 {'a': applicant_ids}).fetchall()
    return any((r[1] or 0) > 0 and (r[0] or '') not in CREDIT_METHODS_NOT_MONEY for r in rows)


def feature_flags_enabled(flag):
    from website import feature_flags
    return feature_flags.enabled(flag)


def delete(actor, applicant_id, typed_confirmation, reason, money_confirmed=False, fail_after=None):
    """Archive then delete. `fail_after` (tests only): raise after deleting that table, to prove the
    rollback. Returns {'archive_id', 'counts'}. The caller commits; on any exception it must roll back."""
    if (actor.role or '') not in ('admin', 'superadmin'):
        raise AdminToolError('Only an administrator can delete a student.')
    info = preview(applicant_id)
    st = info['student']
    if st is None:
        raise AdminToolError('Student application not found.')
    if not _confirmation_ok(st, typed_confirmation):
        raise AdminToolError("Type the student's ID or full name exactly to confirm.")
    reason = (reason or '').strip()
    if len(reason) < REASON_MIN:
        raise AdminToolError('Give the reason for deleting the student (at least %d characters).' % REASON_MIN)
    if info['delete_blocked']:
        # 2026-12-E (delete fix): deleting would remove remitted money from past collection totals
        raise AdminToolError('This student has %d payment(s) of money received (%s). A student with payments cannot be '
                             'deleted, because that would change past collection totals and daily cash reports. '
                             'Archive the student instead (hidden, cannot log in; payments and reports stay as they are).'
                             % (info['money_received']['count'], '{:,.2f}'.format(info['money_received']['total'] or 0)))
    if info['has_money'] and not money_confirmed:
        raise AdminToolError('This student has posted payments, O.R. numbers or control numbers. Tick the second '
                             'confirmation to delete them too.')
    ids = info['ids']
    have = _existing_tables()
    # lock the student's rows first so nothing is added while we copy
    _exec("SELECT applicant_id FROM applicants WHERE applicant_id IN :a FOR UPDATE", {'a': ids['a']}).fetchall()
    # 2026-12-G (BUG-G06): preview() used plain reads (REPEATABLE READ snapshot). A cash payment committed
    # by a cashier between the preview and this point was invisible to the money check AND to the archive
    # copy, yet the DELETE below (a current read) would remove it: money lost without a trace. Lock the
    # student's payments (this also blocks new ones until we finish) and decide again on the latest rows.
    if _money_received_locked(ids['a']) and feature_flags_enabled('delete_block_with_payments'):
        raise AdminToolError('A payment was just recorded for this student, so the student cannot be deleted. '
                             'Archive the student instead.')
    payload, counts = {}, {}
    for table, where in PLAN:
        if table not in have:
            continue
        rows = [{k: _jsonable(v) for k, v in r.items()}
                for r in _exec("SELECT * FROM `%s` WHERE %s FOR UPDATE" % (table, where), ids).mappings()]
        # (a locking read: the archive copy is exactly what the DELETE below removes - 2026-12-G, BUG-G06)
        if rows:
            payload[table] = rows
            counts[table] = len(rows)
    from website.models import DeletedStudentArchive
    arch = DeletedStudentArchive(
        student_user_id=ids['s'][0] or None, applicant_ids=','.join(str(a) for a in ids['a'])[:255],
        student_number=(st.get('old_student_id') or st.get('control_number') or '')[:255],
        student_name=('%s, %s %s' % (st['last_name'], st['first_name'], st.get('middle_name') or '')).strip()[:255],
        reason=reason[:1000], had_payments=bool(info['has_money']),
        row_counts=json.dumps(counts), payload=json.dumps(payload, ensure_ascii=False, default=str),
        deleted_by=actor.name[:150], deleted_role=(actor.role or '')[:30], deleted_at=datetime.now())
    db.session.add(arch)
    db.session.flush()
    for table, where in PLAN:
        if table not in have or table not in counts:
            continue
        _exec("DELETE FROM `%s` WHERE %s" % (table, where), ids)
        if fail_after and fail_after == table:
            raise RuntimeError('forced failure after %s (test)' % table)
    # The trail of the deletion itself (the student's own audit rows are in the archive).
    audit('student_deleted', actor, {'archive_id': arch.id, 'student_user_id': ids['s'][0] or None,
                                     'applicant_ids': ids['a'], 'student_number': arch.student_number,
                                     'name': arch.student_name, 'reason': reason, 'counts': counts,
                                     'had_payments': bool(info['has_money']),
                                     'receipt_numbers': info['receipt_numbers'], 'control_numbers': info['control_numbers']})
    db.session.flush()
    return {'archive_id': arch.id, 'counts': counts, 'name': arch.student_name}


# ---------------------------------------------------------------------------
# 2026-12-E (delete fix): archive instead of delete
# ---------------------------------------------------------------------------

def _archive_ready():
    from website.schema_guard import table_exists
    return table_exists('archived_students')


def is_archived(student_user_id):
    """The open archive row of a student, or None."""
    if not student_user_id or not _archive_ready():
        return None
    from website.models import ArchivedStudent
    return ArchivedStudent.query.filter_by(student_user_id=int(student_user_id), restored_at=None).first()


def archived_filter_sql(alias='a'):
    """SQL fragment that leaves archived students out of a list (empty before migration 0031)."""
    if not _archive_ready():
        return ''
    return (" NOT EXISTS (SELECT 1 FROM archived_students x WHERE x.student_user_id = %s.student_user_id "
            "AND x.restored_at IS NULL)" % alias)


def archive(actor, applicant_id, typed_confirmation, reason):
    """Hide a student (typically one with payments) without deleting anything. Admin only, typed
    confirmation + reason, audited. Payments, receipts, O.R./control numbers and reports are untouched."""
    if (actor.role or '') not in ('admin', 'superadmin'):
        raise AdminToolError('Only an administrator can archive a student.')
    if not _archive_ready():
        raise AdminToolError('Archiving needs database migration 0031 (python scripts/migrate.py apply).')
    info = preview(applicant_id)
    st = info['student']
    if st is None or not st.get('student_user_id'):
        raise AdminToolError('Student application not found.')
    if not _confirmation_ok(st, typed_confirmation):
        raise AdminToolError("Type the student's ID or full name exactly to confirm.")
    reason = (reason or '').strip()
    if len(reason) < REASON_MIN:
        raise AdminToolError('Give the reason for archiving the student (at least %d characters).' % REASON_MIN)
    _exec("SELECT id FROM student_users WHERE id IN :s FOR UPDATE", {'s': info['ids']['s']}).fetchall()
    # 2026-12-G: a locking read, so a second Archive press (other tab) sees the first one's row
    if _exec("SELECT id FROM archived_students WHERE student_user_id IN :s AND restored_at IS NULL LIMIT 1 FOR UPDATE",
             {'s': [st['student_user_id']]}).fetchall():
        raise AdminToolError('This student is already archived.')
    from website.models import ArchivedStudent
    row = ArchivedStudent(student_user_id=st['student_user_id'],
                          applicant_ids=','.join(str(a) for a in info['ids']['a'])[:255],
                          student_number=(st.get('old_student_id') or st.get('control_number') or '')[:255],
                          student_name=('%s, %s %s' % (st['last_name'], st['first_name'], st.get('middle_name') or '')).strip()[:255],
                          reason=reason[:1000], archived_by=actor.name[:150], archived_role=(actor.role or '')[:30],
                          archived_at=datetime.now())
    db.session.add(row)
    db.session.flush()
    audit('student_archived', actor, {'archive_id': row.id, 'student_user_id': st['student_user_id'],
                                      'applicant_ids': info['ids']['a'], 'name': row.student_name, 'reason': reason,
                                      'money_received': info['money_received'],
                                      'note': 'nothing deleted; payments and reports unchanged'})
    return row


def restore(actor, archive_id, reason):
    if (actor.role or '') not in ('admin', 'superadmin'):
        raise AdminToolError('Only an administrator can restore an archived student.')
    from website.models import ArchivedStudent
    row = ArchivedStudent.query.filter_by(id=int(archive_id)).with_for_update().first() if archive_id else None
    if row is None or row.restored_at is not None:
        raise AdminToolError('That archive entry does not exist or was already restored.')
    reason = (reason or '').strip()
    if len(reason) < 5:
        raise AdminToolError('Give the reason for restoring the student.')
    row.restored_by, row.restored_at, row.restore_reason = actor.name[:150], datetime.now(), reason[:1000]
    audit('student_restored', actor, {'archive_id': row.id, 'student_user_id': row.student_user_id, 'reason': reason})
    db.session.flush()
    return row
