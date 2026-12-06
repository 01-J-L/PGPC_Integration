"""F8 (2026-12-D): Student Assistants (SA) - no enrollment down payment.

Accounting tags a student as SA for ONE academic term (by student number / control number).
For that term:

* the required enrollment down payment is 0 (``finance.service.required_down_payment`` returns
  ``{'amount': 0, 'source': 'student_assistant'}``), so the checklist's Down Payment line is met,
  the payment policy ('Minimum down payment' / Accounting's down payment rules) does not block
  the check-in and the student is left out of Pending Down Payments;
* tuition is still assessed; 2026-12-E (CR-3a): the miscellaneous (non-tuition) fees are waived
  with 'Waiver' credits (finance/sa_waivers.py) - the charges stay visible on the Statement of Account;
* an "SA" badge is shown on the Accounting, Cashier, Registrar and check-in screens and the SOA.

Removing the tag (is_active = 0) restores the normal rules from then on; payments already
recorded are never touched. Every tag/untag is written to finance_audit_log.
"""

from datetime import datetime

from sqlalchemy import text

from website import db

SA_ROLES = ('accounting', 'admin')
SA_LABEL = 'SA'


class StudentAssistantError(Exception):
    def __init__(self, *messages):
        self.messages = [m for m in messages if m]
        super().__init__('; '.join(self.messages))


def _rows(sql, **params):
    # table missing on a server where migration 0025 has not run yet: nobody is an SA
    from website.schema_guard import table_exists
    if not table_exists('student_assistants'):
        return None
    return db.session.execute(text(sql), params)


def _request_cache():
    """A dict scoped to the current request, or None outside one (2026-12 perf)."""
    try:
        from flask import g, has_request_context
    except Exception:
        return None
    if not has_request_context():
        return None
    store = getattr(g, '_sa_request_cache', None)
    if store is None:
        store = {}
        g._sa_request_cache = store
    return store


def is_student_assistant(student_user_id, term_id):
    if not student_user_id or not term_id:
        return False
    cache = _request_cache()
    if cache is not None:
        key = ('sa', int(term_id))
        if key not in cache:
            cache[key] = sa_student_ids(term_id)
        return int(student_user_id) in cache[key]
    res = _rows("SELECT 1 FROM student_assistants WHERE student_user_id = :s AND academic_term_id = :t AND is_active = 1",
                s=int(student_user_id), t=int(term_id))
    return bool(res is not None and res.fetchone())


def sa_student_ids(term_id):
    """{student_user_id} of the active SAs of a term (for badges in lists: one query)."""
    if not term_id:
        return set()
    res = _rows("SELECT student_user_id FROM student_assistants WHERE academic_term_id = :t AND is_active = 1", t=int(term_id))
    return {r[0] for r in res} if res is not None else set()


def active_term_id():
    cache = _request_cache()
    if cache is not None and 'active_term' in cache:
        return cache['active_term']
    row = db.session.execute(text("SELECT id FROM academic_terms WHERE is_active = 1 ORDER BY id DESC LIMIT 1")).fetchone()
    term_id = row[0] if row else None
    if cache is not None:
        cache['active_term'] = term_id
    return term_id


def sa_ids_active_term():
    return sa_student_ids(active_term_id())


def rows(term_id, include_inactive=True):
    sql = ("SELECT s.*, a.applicant_id, a.first_name, a.last_name, a.old_student_id, a.control_number, a.program_choice, "
           "a.enrollment_year_level FROM student_assistants s "
           "LEFT JOIN applicants a ON a.applicant_id = (SELECT MAX(a2.applicant_id) FROM applicants a2 "
           "WHERE a2.student_user_id = s.student_user_id) WHERE s.academic_term_id = :t")
    if not include_inactive:
        sql += " AND s.is_active = 1"
    sql += " ORDER BY s.is_active DESC, a.last_name, a.first_name"
    res = _rows(sql, t=int(term_id)) if term_id else None
    return [dict(r) for r in res.mappings()] if res is not None else []


def _require(actor):
    if (actor.role or '').strip().lower() not in SA_ROLES:
        raise StudentAssistantError('Only Accounting can tag Student Assistants.')


def tag(actor, identifier, term_id, remarks=None):
    """Tag the student (found by student number / control number) as SA for the term. Re-tagging an
    untagged student re-activates the same row. Returns the applicant."""
    from website.finance import service
    from website.models import AcademicTerm, StudentAssistant
    _require(actor)
    term = db.session.get(AcademicTerm, int(term_id)) if term_id else None
    if term is None:
        raise StudentAssistantError('Choose the academic year and semester.')
    app = service.find_student(identifier)
    if app is None or not app.student_user_id:
        raise StudentAssistantError('No student with the ID "%s". Enter the student number or control number.'
                                    % (identifier or '').strip())
    remarks = (remarks or '').strip()[:255] or None
    row = StudentAssistant.query.filter_by(student_user_id=app.student_user_id, academic_term_id=term.id) \
        .with_for_update().first()
    now = datetime.now()
    if row is not None and row.is_active:
        raise StudentAssistantError('%s %s is already a Student Assistant for %s %s.'
                                    % (app.first_name, app.last_name, term.year_name, term.semester))
    if row is None:
        row = StudentAssistant(student_user_id=app.student_user_id, academic_term_id=term.id, is_active=True,
                               remarks=remarks, created_by=actor.name, created_at=now)
        db.session.add(row)
    else:
        row.is_active, row.remarks, row.updated_by, row.updated_at = True, remarks or row.remarks, actor.name, now
    db.session.flush()
    service._audit('student_assistant_tag', actor, applicant_id=app.applicant_id, details={
        'student_assistant_id': row.id, 'student_user_id': app.student_user_id, 'term_id': term.id,
        'term': '%s %s' % (term.year_name, term.semester), 'student_number': app.old_student_id or app.control_number,
        'remarks': remarks, 'effect': 'enrollment down payment waived for this term; fees still assessed'})
    # 2026-12-E (CR-3a): the miscellaneous fees of an assessment generated after the deployment are
    # waived now; an older assessment is listed in the preview for Accounting to apply
    from website.finance import sa_waivers
    sa_waivers.apply_if_automatic(actor, app.student_user_id, term.id)
    return app


def untag(actor, sa_id, reason):
    from website.finance import service
    from website.models import StudentAssistant
    _require(actor)
    row = db.session.get(StudentAssistant, int(sa_id)) if sa_id else None
    if row is None or not row.is_active:
        raise StudentAssistantError('That Student Assistant tag does not exist or is already removed.')
    reason = (reason or '').strip()
    if len(reason) < 3:
        raise StudentAssistantError('Give the reason for removing the Student Assistant tag.')
    row.is_active, row.updated_by, row.updated_at = False, actor.name, datetime.now()
    app_id = db.session.execute(text("SELECT MAX(applicant_id) FROM applicants WHERE student_user_id = :s"),
                                {'s': row.student_user_id}).scalar()
    service._audit('student_assistant_untag', actor, applicant_id=app_id, details={
        'student_assistant_id': row.id, 'student_user_id': row.student_user_id, 'term_id': row.academic_term_id,
        'reason': reason, 'note': 'normal down payment rules apply again; recorded payments are unchanged'})
    db.session.flush()
    # 2026-12-E (CR-3a): the SA miscellaneous-fee waivers are reversed (contra entries, audited)
    from website.finance import sa_waivers
    sa_waivers.reverse_all(actor, row.student_user_id, row.academic_term_id, reason)
    return row


def student_flags(student_user_id, term_id=None):
    """Badges for one student in a term (default: the active term), for the templates:
    {'sa': bool, 'post_checkin': bool}. Cheap; safe before the migrations.

    2026-12 perf: the SA set and the flagged set are cached per request, so a list of many
    students costs two queries instead of two per row."""
    out = {'sa': False, 'post_checkin': False}
    if not student_user_id:
        return out
    try:
        term_id = term_id or active_term_id()
        if not term_id:
            return out
        cache = _request_cache()
        key = ('flags', int(term_id), int(student_user_id))
        if cache is not None and key in cache:
            return cache[key]
        out['sa'] = is_student_assistant(student_user_id, term_id)
        if cache is not None:
            fkey = ('flagged', int(term_id))
            if fkey not in cache:
                from website.registration.service import flagged_student_ids
                cache[fkey] = flagged_student_ids(term_id)
            out['post_checkin'] = int(student_user_id) in cache[fkey]
        else:
            from website.registration.service import flagged_student_ids
            out['post_checkin'] = int(student_user_id) in flagged_student_ids(term_id)
        if cache is not None:
            cache[key] = out
    except Exception as e:          # a badge never breaks the page it decorates
        print('[WARN] student badges unavailable: %s' % e)
    return out
