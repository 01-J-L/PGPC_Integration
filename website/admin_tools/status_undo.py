"""2026-12-H (CR-4): undo an accidental 'Dropped' / 'Not Enrolled'.

`capture()` runs inside the transaction of each of the three places that set one of those statuses
(registrar's Drop, the single status change, the bulk change) and stores the state right before it.
`restore()` puts exactly that state back. It only writes the applicant's status fields, the term
record and (if needed) the section: no check-in runs, no fee, no student number and no payment is
created or changed.

What may have changed since the drop:

* already undone, or the status changed again     -> refused
* another term is active now                      -> exact undo refused; 'Eligible for Enrollment' is offered
* the section is full / inactive / archived       -> restored without a section, and said so
* the check-in was withdrawn in the meantime       -> 'Enrolling' instead of 'Enrolled', and said so

A student dropped before this release has no snapshot: staff choose the status from `legacy_options`.
Callers commit or roll back.
"""

import uuid
from datetime import datetime

from sqlalchemy import bindparam, text

from website import db
from website.admin_tools.common import AdminToolError, active_term, audit
from website.enrollment_status import ELIGIBLE
from website.models import StatusSnapshot
from website.sections.placement import SEAT_STATUSES, seat_counts, sync_current_students

CLOSING = ('Dropped', 'Not Enrolled')
ROLES = ('admin', 'registrar')
REASON_MIN = 5


def ready():
    from website.schema_guard import table_exists
    return table_exists('status_snapshots')


def enabled():
    from website import feature_flags
    return feature_flags.enabled('h4_undo_drop') and ready()


def reason_error(status, reason):
    """Why a closing status change is refused before anything is written, or None."""
    if status in CLOSING and enabled() and len((reason or '').strip()) < REASON_MIN:
        return 'Give the reason for setting "%s" (at least %d characters). Nothing was changed.' % (status, REASON_MIN)
    return None


# ---------------------------------------------------------------------------
# writing the snapshot (mysql-connector cursor of the caller, same transaction)
# ---------------------------------------------------------------------------

def capture(cursor, applicant_ids, new_status, actor_name, actor_role, reason, record_term_id=None):
    """Lock the students and store their state. Returns {'batch_id', 'ids', 'already', 'sections'}:
    `ids` are the students the caller may change, `already` those who already have that status."""
    ids = sorted({int(i) for i in applicant_ids})
    marks = ', '.join(['%s'] * len(ids))
    cursor.execute("SELECT applicant_id, student_user_id, application_status, decision_date, section_id, is_section_permanent, "
                   "original_enrollment_status, original_academic_term FROM applicants WHERE applicant_id IN (%s) "
                   "ORDER BY applicant_id FOR UPDATE" % marks, tuple(ids))
    rows = cursor.fetchall()
    todo = [r for r in rows if r['application_status'] != new_status]
    out = {'batch_id': None, 'ids': [r['applicant_id'] for r in todo],
           'already': [r['applicant_id'] for r in rows if r['application_status'] == new_status],
           'sections': sorted({r['section_id'] for r in todo if r['section_id']})}
    if not todo or not ready():
        return out
    cursor.execute("SELECT id FROM academic_terms WHERE is_active = 1 ORDER BY id LIMIT 1")
    t = cursor.fetchone()
    term_id = t['id'] if t else None
    rec_term = int(record_term_id) if record_term_id else term_id
    users = [r['student_user_id'] for r in todo if r['student_user_id']]
    records, checked = {}, set()
    if users and rec_term:
        um = ', '.join(['%s'] * len(users))
        cursor.execute("SELECT student_user_id, enrollment_status FROM student_enrollment_records WHERE academic_term_id = %%s "
                       "AND student_user_id IN (%s) FOR UPDATE" % um, (rec_term, *users))
        records = {r['student_user_id']: r['enrollment_status'] for r in cursor.fetchall()}
        cursor.execute("SELECT student_user_id FROM enrollment_checkins WHERE academic_term_id = %%s AND active = 1 "
                       "AND student_user_id IN (%s) LOCK IN SHARE MODE" % um, (term_id, *users))
        checked = {r['student_user_id'] for r in cursor.fetchall()}
    out['batch_id'] = str(uuid.uuid4())
    cursor.executemany(
        "INSERT INTO status_snapshots (batch_id, applicant_id, student_user_id, new_status, prev_status, prev_decision_date, "
        "prev_section_id, prev_section_permanent, prev_original_status, prev_original_term, academic_term_id, record_term_id, "
        "had_term_record, prev_term_record_status, had_active_checkin, reason, created_by, created_role, created_at) "
        "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
        [(out['batch_id'], r['applicant_id'], r['student_user_id'], new_status, r['application_status'], r['decision_date'],
          r['section_id'], r['is_section_permanent'], r['original_enrollment_status'], r['original_academic_term'], term_id,
          rec_term, r['student_user_id'] in records, records.get(r['student_user_id']), r['student_user_id'] in checked,
          (reason or '').strip()[:500] or None, (actor_name or 'unknown')[:150], (actor_role or '')[:30], datetime.now())
         for r in todo])
    import json
    cursor.executemany(
        "INSERT INTO enrollment_audit_log (action, student_user_id, applicant_id, academic_term_id, details, performed_by, "
        "performed_role, performed_at) VALUES ('status_close', %s, %s, %s, %s, %s, %s, NOW())",
        [(r['student_user_id'], r['applicant_id'], term_id,
          json.dumps({'before': r['application_status'], 'after': new_status, 'section_id': r['section_id'],
                      'reason': (reason or '').strip(), 'batch_id': out['batch_id']}, ensure_ascii=False),
          (actor_name or 'unknown')[:150], (actor_role or '')[:30]) for r in todo])
    return out


# ---------------------------------------------------------------------------
# planning and undoing (SQLAlchemy session)
# ---------------------------------------------------------------------------

def _q(sql, **params):
    stmt = text(sql)
    for k, v in params.items():
        if isinstance(v, (list, tuple, set)):
            stmt = stmt.bindparams(bindparam(k, expanding=True))
            params[k] = list(v)
    return db.session.execute(stmt, params)


def batch_members(batch_id):
    return [r[0] for r in db.session.query(StatusSnapshot.applicant_id).filter_by(batch_id=batch_id).all()]


def recent_batches(limit=20):
    if not ready():
        return []
    return _q("SELECT batch_id, MIN(new_status) AS new_status, MIN(reason) AS reason, MIN(created_by) AS created_by, "
              "MIN(created_at) AS created_at, COUNT(*) AS n, SUM(undone_at IS NOT NULL) AS undone FROM status_snapshots "
              "GROUP BY batch_id ORDER BY MIN(id) DESC LIMIT :n", n=limit).mappings().all()


def _section_problem(section_id, taken):
    """Why the student cannot sit in that section again, or None."""
    from website.sections.protection import is_archived
    s = _q("SELECT s.id, s.section_name, s.max_students, s.is_active, p.program_code FROM sections s "
           "LEFT JOIN programs p ON p.program_id = s.program_id WHERE s.id = :s", s=section_id).mappings().first()
    if s is None:
        return None, 'the section no longer exists'
    label = ('%s %s' % (s['program_code'] or '', s['section_name'])).strip()
    if not s['is_active'] or is_archived(section_id):
        return label, 'section %s is no longer active' % label
    if s['max_students'] and taken >= int(s['max_students']):
        return label, 'section %s is full (%d/%d)' % (label, taken, int(s['max_students']))
    return label, None


def plans(applicant_ids, lock=False, choices=None):
    """What an undo would do for each student: a list of dicts in name order.

    Keys: applicant_id, name, display_id, current, snapshot (or None), target (the status that will be
    restored, None when refused), section_id / section_label, notes [..], refusal, options (statuses staff may
    choose instead of the exact undo). `choices` = {applicant_id: status} picked on the page."""
    choices = choices or {}
    ids = sorted({int(i) for i in applicant_ids})
    if not ids:
        return []
    tail = " ORDER BY applicant_id FOR UPDATE" if lock else " ORDER BY applicant_id"
    apps = [dict(r) for r in _q(
        "SELECT applicant_id, student_user_id, first_name, last_name, old_student_id, control_number, application_status, "
        "decision_date, section_id, is_section_permanent, original_enrollment_status, original_academic_term, academic_year, "
        "enrollment_semester, enrollment_student_type, email_address FROM applicants WHERE applicant_id IN :ids" + tail,
        ids=ids).mappings().all()]
    q = StatusSnapshot.query.filter(StatusSnapshot.applicant_id.in_(ids)).order_by(StatusSnapshot.id)
    if lock:
        q = q.with_for_update().populate_existing()
    latest = {s.applicant_id: s for s in q.all()}             # ordered by id: the last one wins
    term = active_term()
    users = [a['student_user_id'] for a in apps if a['student_user_id']]
    checked = set()
    if term and users:
        checked = {r[0] for r in _q("SELECT student_user_id FROM enrollment_checkins WHERE academic_term_id = :t AND active = 1 "
                                    "AND student_user_id IN :u" + (" LOCK IN SHARE MODE" if lock else ""), t=term.id, u=users)}
    want_sections = {(latest[a['applicant_id']].prev_section_id if a['applicant_id'] in latest else a['section_id']) for a in apps}
    want_sections.discard(None)
    if lock and want_sections:
        from website.sections.placement import lock_sections
        lock_sections(want_sections)
    seats = seat_counts(want_sections, lock=lock) if want_sections else {}
    out = []
    for a in sorted(apps, key=lambda r: ((r['last_name'] or '').lower(), (r['first_name'] or '').lower(), r['applicant_id'])):
        snap = latest.get(a['applicant_id'])
        p = {'applicant_id': a['applicant_id'], 'student_user_id': a['student_user_id'], 'row': a, 'snapshot': snap,
             'name': '%s, %s' % (a['last_name'] or '', a['first_name'] or ''), 'current': a['application_status'],
             'display_id': a['old_student_id'] or a['control_number'] or 'App #%d' % a['applicant_id'],
             'target': None, 'section_id': None, 'section_label': None, 'notes': [], 'refusal': None, 'options': [],
             'suggestion': None, 'exact': False}
        out.append(p)
        if a['application_status'] not in CLOSING:
            p['refusal'] = ('Already restored by %s.' % snap.undone_by if snap is not None and snap.undone_at else
                            'The status is "%s" now; there is nothing to undo.' % a['application_status'])
            continue
        in_term = a['student_user_id'] in checked
        usable = snap is not None and snap.undone_at is None and snap.new_status == a['application_status']
        if usable and term is not None and snap.academic_term_id == term.id:
            p['exact'], p['target'] = True, snap.prev_status or ELIGIBLE
            if p['target'] == 'Enrolled' and snap.had_active_checkin and not in_term:
                p['target'] = 'Enrolling'
                p['notes'].append('The check-in was withdrawn after the drop, so the status becomes Enrolling.')
        else:
            p['options'], p['suggestion'] = legacy_options(a, term, in_term)
            if usable:
                p['options'], p['suggestion'] = [ELIGIBLE], ELIGIBLE
                p['notes'].append('The academic term changed since the drop (it was "%s"), so the exact state cannot come back.'
                                  % snap.prev_status)
            else:
                p['notes'].append('No saved state (changed before this feature existed). Choose the status to restore.')
            chosen = choices.get(a['applicant_id'], p['suggestion'])
            if chosen not in p['options']:
                p['refusal'] = 'Choose one of: %s.' % ', '.join(p['options'])
                continue
            p['target'] = chosen
        sec = snap.prev_section_id if p['exact'] else a['section_id']
        p['section_id'] = sec
        if sec:
            label, problem = _section_problem(sec, seats.get(sec, 0))
            p['section_label'] = label
            if problem and p['target'] in SEAT_STATUSES:
                p['section_id'], p['section_label'] = None, None
                p['notes'].append('Restored WITHOUT a section: %s. Assign a section afterwards.' % problem)
            elif p['target'] in SEAT_STATUSES:
                seats[sec] = seats.get(sec, 0) + 1            # the next student of the same batch sees this seat taken
    return out


def legacy_options(a, term, checked_in):
    """(allowed statuses, suggestion) for a student without a usable snapshot. 'Enrolled' only with an active check-in."""
    options = [ELIGIBLE]
    same_term = term is not None and (a['academic_year'] or '').strip() == term.year_name \
        and (a['enrollment_semester'] or '').strip() == term.semester
    if same_term:
        options.append('Enrolling')
    if checked_in:
        options.append('Enrolled')
    existing = (a['enrollment_student_type'] or '') == 'Existing' or a['original_enrollment_status'] == 'Enrolled'
    if not existing:
        options.append('Passed')
    if checked_in:
        return options, 'Enrolled'
    rec = _q("SELECT enrollment_status FROM student_enrollment_records WHERE student_user_id = :s AND academic_term_id = :t",
             s=a['student_user_id'] or 0, t=term.id if term else 0).scalar()
    last = _q("SELECT action FROM enrollment_audit_log WHERE applicant_id = :a AND action IN ('force_enrolling', "
              "'re_enrollment_section', 'undo_check_in', 'enrollment_return') ORDER BY id DESC LIMIT 1", a=a['applicant_id']).scalar()
    if same_term and (rec == 'Enrolling' or last in ('force_enrolling', 're_enrollment_section', 'undo_check_in')):
        return options, 'Enrolling'
    if not existing and not same_term:
        return options, 'Passed'
    return options, ELIGIBLE


def restore(actor, applicant_ids, reason, choices=None):
    """Undo for one or many students in ONE transaction. Students who cannot be restored are left exactly as
    they are and returned with the reason. Returns (done, refused): lists of plans."""
    if (actor.role or '') not in ROLES + ('superadmin',):
        raise AdminToolError('Only the registrar or an administrator can undo this.')
    if not enabled():
        raise AdminToolError('Undo is switched off or the database migration 0033 has not been applied.')
    reason = (reason or '').strip()
    if len(reason) < REASON_MIN:
        raise AdminToolError('Give the reason for the undo (at least %d characters).' % REASON_MIN)
    # REPEATABLE READ: begin from a fresh snapshot, then lock before deciding anything
    db.session.rollback()
    done, refused, touched, now = [], [], set(), datetime.now()
    for p in plans(applicant_ids, lock=True, choices=choices):
        if p['refusal']:
            refused.append(p)
            continue
        a, snap = p['row'], p['snapshot']
        before = {k: a[k] for k in ('application_status', 'section_id', 'decision_date', 'original_enrollment_status',
                                    'original_academic_term')}
        after = {'application_status': p['target'], 'section_id': p['section_id']}
        if p['exact']:
            after.update(decision_date=snap.prev_decision_date, original_enrollment_status=snap.prev_original_status,
                         original_academic_term=snap.prev_original_term, is_section_permanent=snap.prev_section_permanent)
        else:
            after.update(decision_date=None, is_section_permanent=a['is_section_permanent'],
                         original_enrollment_status=a['original_enrollment_status'],
                         original_academic_term=a['original_academic_term'])
            if p['target'] == ELIGIBLE and snap is not None and snap.prev_status == 'Enrolled' and snap.undone_at is None:
                # what opening the new term did for every classmate who was still Enrolled
                after['original_enrollment_status'] = 'Enrolled'
                after['original_academic_term'] = '%s - %s' % (a['academic_year'] or '', a['enrollment_semester'] or '')
        _q("UPDATE applicants SET application_status = :application_status, section_id = :section_id, "
           "decision_date = :decision_date, original_enrollment_status = :original_enrollment_status, "
           "original_academic_term = :original_academic_term, is_section_permanent = :is_section_permanent, "
           "last_updated_at = NOW() WHERE applicant_id = :a", a=a['applicant_id'], **after)
        if p['exact'] and snap.record_term_id and a['student_user_id']:
            _restore_term_record(a['student_user_id'], snap)
        touched.update(x for x in (before['section_id'], p['section_id']) if x)
        if snap is not None and snap.undone_at is None:
            snap.undone_by, snap.undone_at, snap.undo_result = actor.name, now, p['target']
        audit('status_undo', actor, {'before': before, 'after': after, 'reason': reason, 'exact': p['exact'],
                                     'snapshot_id': snap.id if snap is not None else None, 'notes': p['notes']},
              applicant_id=a['applicant_id'], student_user_id=a['student_user_id'],
              term_id=snap.academic_term_id if snap is not None else None)
        done.append(p)
    db.session.flush()
    sync_current_students(touched)
    return done, refused


def _restore_term_record(student_user_id, snap):
    key = dict(s=student_user_id, t=snap.record_term_id)
    if snap.had_term_record:
        _q("UPDATE student_enrollment_records SET enrollment_status = :v WHERE student_user_id = :s AND academic_term_id = :t "
           "AND enrollment_status = :n", v=snap.prev_term_record_status, n=snap.new_status, **key)
        return
    # the drop itself created the row: remove it, unless an office approved something on it since
    _q("DELETE FROM student_enrollment_records WHERE student_user_id = :s AND academic_term_id = :t AND enrollment_status = :n "
       "AND COALESCE(is_approved_by_accounting, 0) = 0 AND COALESCE(is_approved_by_president, 0) = 0 "
       "AND COALESCE(is_approved_by_dean, 0) = 0", n=snap.new_status, **key)
    _q("UPDATE student_enrollment_records SET enrollment_status = :v WHERE student_user_id = :s AND academic_term_id = :t "
       "AND enrollment_status = :n", v=snap.prev_status or 'Enrolling', n=snap.new_status, **key)
