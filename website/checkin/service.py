"""Phase 5: enrollment approval checklist and registrar check-in.

Every path that makes a student 'Enrolled' for a term goes through `check_in`:
the review page's Approve button, the status dropdown and bulk status update.
Callers commit or roll back; nothing here commits.
"""

import json
from datetime import datetime

from sqlalchemy import text
from sqlalchemy.orm import joinedload

from website import db
from website.models import (AcademicTerm, Applicant, RegistrationForm, Section, StudentUser,
                            EnrollmentChecklistRequirement, EnrollmentChecklistItem, EnrollmentCheckin,
                            EnrollmentAuditLog, EnrollmentOverride)

CHECKIN_ROLES = ('registrar', 'admin')
# 2026-12: only a Registrar account may enroll a student whose approvals are incomplete
OVERRIDE_ROLES = ('registrar',)
OVERRIDE_REASON_MIN = 10
ADMISSION_ROLES = ('admin', 'registrar', 'accounting', 'cashier', 'guidance', 'osa', 'secretary')
KINDS = {'manual': 'Approved by an office', 'regform': 'Registration form finalized (automatic)',
         'payment': 'Enrollment payment policy (automatic)',
         # 2026-12-C (CR-4): checked automatically from the term's down payment (cashier)
         'down_payment': 'Down payment of the term (automatic)'}
APPLIES = {'all': 'All students', 'new': 'New students only', 'existing': 'Existing students only'}
CHECKIN_STATUSES = ('Enrolling', 'Enrolled')
# 2026-12 (G): Accounting may pre-clear students who have not submitted the enrollment form yet
PRECLEAR_STATUS = 'Eligible for Enrollment'


def norm_role(role):
    """Role strings are compared lower-case and trimmed ('Accounting ' == 'accounting')."""
    return (role or '').strip().lower()


def auto_status(item):
    """Read-only label for a line the office cannot tick by hand (payment computed from payments)."""
    if item.get('dp'):
        return 'Auto \u2014 %s' % item['dp']['label'].lower()
    if item['met']:
        return 'Auto \u2014 met'
    return 'Auto \u2014 waiting for down payment'


def line_notice(req, policy_mode, role=None):
    """Warning shown on the settings page (and printed by scripts/diagnose_checklist.py) when a line
    assigned to an office can never be approved by it by hand. Pure apart from its arguments."""
    if req.kind == 'payment' and policy_mode != 'clearance' and (role is None or norm_role(role) in req.roles):
        return ('This line is met automatically from payments under the current policy (%s). Accounting can only '
                "approve it when the policy is 'Accounting clearance'." % policy_mode)
    if req.kind == 'regform':
        return 'Met automatically when the registration form is finalized; no office approves it by hand.'
    if req.kind == 'down_payment':
        return ('Checked automatically when the Cashier records the down payment of the term (and un-checked when it is '
                'reversed); no office ticks it by hand.')
    return None


class CheckinError(Exception):
    def __init__(self, *messages):
        self.messages = [m for m in messages if m]
        super().__init__('; '.join(self.messages))


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------

def _q(sql, **params):
    return db.session.execute(text(sql), params)


def _audit(action, actor, applicant=None, term_id=None, details=None, student_user_id=None):
    db.session.add(EnrollmentAuditLog(
        action=action, student_user_id=student_user_id or (applicant.student_user_id if applicant else None),
        applicant_id=applicant.applicant_id if applicant else None, academic_term_id=term_id,
        details=json.dumps(details, default=str, ensure_ascii=False) if details is not None else None,
        performed_by=actor.name, performed_role=actor.role, performed_at=datetime.now()))


def _raw_cursor():
    """A mysql-connector cursor on the SQLAlchemy session's own connection, so the
    existing raw-SQL helpers of auth.py run inside the same transaction."""
    return db.session.connection().connection.cursor(dictionary=True)


def active_term():
    return AcademicTerm.query.filter_by(is_active=True).first()


def student_kind(applicant, term_id=None):
    """'new' or 'existing' (enrollment_student_type, else the student account type).

    Round 3 (QA): a student who was officially enrolled (checked in) in an EARLIER
    term is 'existing' even when the first enrollment stored 'New' - otherwise a
    continuing student was asked again for the "new students only" lines (PSA, SHS
    card ...) every semester."""
    t = (applicant.enrollment_student_type or '').strip().lower()
    if t == 'new' and applicant.student_user_id and _checked_in_before(applicant.student_user_id, term_id):
        return 'existing'
    if t in ('new', 'existing'):
        return t
    su = db.session.get(StudentUser, applicant.student_user_id) if applicant.student_user_id else None
    return 'existing' if su and (su.student_type or '').lower() == 'old' else 'new'


def _checked_in_before(student_user_id, term_id=None):
    """Has the student an active check-in in a term other than `term_id`?"""
    q = EnrollmentCheckin.query.filter(EnrollmentCheckin.student_user_id == student_user_id,
                                       EnrollmentCheckin.active.is_(True))
    if term_id:
        q = q.filter(EnrollmentCheckin.academic_term_id != int(term_id))
    return db.session.query(q.exists()).scalar()


def requirements(include_inactive=False):
    q = EnrollmentChecklistRequirement.query
    if not include_inactive:
        q = q.filter_by(is_active=True)
    return q.order_by(EnrollmentChecklistRequirement.sort_order, EnrollmentChecklistRequirement.id).all()


def active_checkin(student_user_id, term_id):
    return EnrollmentCheckin.query.filter_by(student_user_id=student_user_id, academic_term_id=term_id,
                                             active=True).first()


def is_checked_in(student_user_id, term_id):
    return active_checkin(student_user_id, term_id) is not None


def _control_number(student_user_id, term_id):
    from website.checkin.control import for_student_term
    cn = for_student_term(student_user_id, term_id)
    return cn.number if cn else None


def _form(student_user_id, term_id):
    return RegistrationForm.query.filter_by(student_user_id=student_user_id, academic_term_id=term_id).first()


def _applicant(applicant_id, lock=False):
    if lock:
        # serialises approvals / check-ins of one student
        _q("SELECT applicant_id FROM applicants WHERE applicant_id = :a FOR UPDATE", a=applicant_id)
    a = db.session.get(Applicant, applicant_id)
    if a is None:
        raise CheckinError('Student application not found.')
    if not a.student_user_id:
        raise CheckinError('This application is not linked to a student account.')
    return a


def _term(term_id):
    t = db.session.get(AcademicTerm, int(term_id)) if term_id else None
    if t is None:
        raise CheckinError('Academic term not found.')
    return t


# ---------------------------------------------------------------------------
# check-in preflight (round 3 QA)
# ---------------------------------------------------------------------------

def _home_section_error(form):
    """Error text when the finalized form's home section cannot be used, else None."""
    if form is None or not form.section_id:
        return None
    from website.sections.year_rules import check_section_for_student
    return check_section_for_student(db.session.get(Section, form.section_id), form.year_level, form.program_id)


def _unscheduled_subjects(form):
    """Subject codes of the finalized form that have no PUBLISHED class in their section (drafts do not count)."""
    from types import SimpleNamespace
    from website.registration.service import offerings_for
    offerings = offerings_for(SimpleNamespace(term=form.term, semester=form.semester))
    return [ln.subject_code for ln in form.lines
            if not ln.section_id or not offerings.loads(ln.code_key, ln.section_id)]


def checkin_blockers(applicant, term, form):
    """Reasons the check-in would fail although every checklist line is met.

    Before round 3 these surfaced only after the registrar clicked "Check in & Enroll"
    (or not at all in the bulk action): an inactive or wrong-year home section on the
    registration form, a missing year level, a school year the control number cannot
    be made from, or a status that cannot be checked in."""
    from website.checkin import control
    from website.sections.year_rules import year_number
    out = []
    if applicant.application_status not in CHECKIN_STATUSES:
        out.append('Student status is "%s"; only students who are Enrolling can be checked in'
                   % applicant.application_status)
    if term is None:
        return out + ['Academic term not found']
    try:
        control.year_code(term.year_name)
    except control.ControlNumberError as e:
        out.append(' '.join(e.messages).rstrip('.') + ' (correct the academic term name)')
    if form is not None and form.status == 'finalized':
        err = _home_section_error(form)
        if err:
            out.append('Home section on the registration form: %s Reopen the form and choose a valid section'
                       % err.rstrip('.') + '.')
        missing = _unscheduled_subjects(form)
        if missing:
            out.append('No published class schedule yet for %s. The student can be enrolled once the schedule '
                       'is complete (or after the form is reopened and another section chosen)' % ', '.join(missing))
    elif year_number(applicant.enrollment_year_level) is None:
        out.append("The student's year level is not set")
    return out


# ---------------------------------------------------------------------------
# checklist read model
# ---------------------------------------------------------------------------

def checklist(applicant, term_id, actor_role=None):
    """Every active checklist line for this student and term, with its state.

    Returns a dict: items, ready (all required lines met), blockers (labels),
    checkin (active EnrollmentCheckin or None), history, form, summary, policy."""
    from website.finance import service as finance
    actor_role = norm_role(actor_role) or None
    kind = student_kind(applicant, term_id)
    form = _form(applicant.student_user_id, term_id)
    fin = finance.summary(applicant.student_user_id, term_id)
    pol_ok, pol_why = finance.check_policy(applicant.student_user_id, term_id, fin)
    policy = finance.get_policy()
    rows = {i.requirement_id: i for i in EnrollmentChecklistItem.query.filter_by(
        student_user_id=applicant.student_user_id, academic_term_id=term_id).all()}
    items, blockers = [], []
    dp_state = None
    for req in requirements():
        if req.applies_to != 'all' and req.applies_to != kind:
            continue
        row = rows.get(req.id)
        approved = bool(row and row.status == 'approved')
        if req.kind == 'regform':
            met = bool(form and form.status == 'finalized')
            detail = ('Finalized by %s, %s' % (form.finalized_by, form.finalized_at.strftime('%b %d, %Y %I:%M %p'))
                      if met and form.finalized_at else
                      ('Registration form is %s.' % form.status if form else 'No registration form for this term yet.'))
        elif req.kind == 'payment':
            met = bool(pol_ok)
            detail = pol_why
        elif req.kind == 'down_payment':
            dp_state = finance.down_payment_checklist_state(applicant.student_user_id, term_id)
            met, detail = dp_state['met'], dp_state['detail']
        else:
            met = approved
            detail = (row.notes or '') if approved else (
                'Revoked by %s: %s' % (row.revoked_by, row.revoke_reason) if row and row.status == 'revoked' else 'Waiting for approval.')
        # who may tick it: manual lines, and the clearance line while the policy is 'Accounting clearance'
        approvable = req.kind == 'manual' or (req.kind == 'payment' and policy['mode'] == 'clearance')
        # 2026-12 (G): 'mine' = the line is assigned to this office, even when it cannot tick it by
        # hand (payment line outside 'Accounting clearance'); such lines are shown read-only.
        mine = actor_role is not None and actor_role in req.roles and req.kind != 'regform'
        items.append({
            'dp': dp_state if req.kind == 'down_payment' else None,
            'req': req, 'met': met, 'required': req.is_required, 'detail': detail, 'row': row,
            'approved': approved, 'approvable': approvable, 'mine': mine,
            'can_act': approvable and mine,
            'by': row.approved_by if approved else None, 'at': row.approved_at if approved else None,
        })
        if req.is_required and not met:
            blockers.append(req.label)
    history = EnrollmentCheckin.query.filter_by(student_user_id=applicant.student_user_id, academic_term_id=term_id) \
        .order_by(EnrollmentCheckin.id.desc()).all()
    # Round 3 (QA): what would stop the check-in itself is shown with the checklist, so
    # "Ready for check-in" is only shown when the click will really enroll the student.
    preflight = [] if any(h.active for h in history) else checkin_blockers(
        applicant, db.session.get(AcademicTerm, int(term_id)), form)
    blockers.extend(preflight)
    active_ci = next((h for h in history if h.active), None)
    return {'items': items, 'ready': not blockers, 'blockers': blockers, 'preflight': preflight,
            'checkin': active_ci, 'history': history,
            'override': override_for(active_ci.id) if active_ci else None,
            'form': form, 'summary': fin, 'policy': policy, 'policy_ok': pol_ok, 'policy_why': pol_why,
            'control_number': _control_number(applicant.student_user_id, term_id),
            'kind': kind}


# ---------------------------------------------------------------------------
# approving / revoking lines
# ---------------------------------------------------------------------------

def _requirement(code):
    req = EnrollmentChecklistRequirement.query.filter_by(code=code, is_active=True).first()
    if req is None:
        raise CheckinError('Unknown or inactive checklist item.')
    return req


def _check_can_act(actor, req, applicant, term_id):
    if norm_role(actor.role) not in req.roles:
        raise CheckinError('Only %s can approve "%s".' % (' or '.join(req.roles), req.label))
    if req.kind == 'regform':
        raise CheckinError('"%s" is met automatically when the registration form is finalized.' % req.label)
    if req.kind == 'down_payment':
        raise CheckinError('"%s" is checked automatically when the Cashier records the down payment.' % req.label)
    if req.kind == 'payment':
        from website.finance import service as finance
        if finance.get_policy()['mode'] != 'clearance':
            raise CheckinError('The enrollment payment policy is not "Accounting clearance"; '
                               'this item is met automatically from the payments.')
    if is_checked_in(applicant.student_user_id, term_id):
        raise CheckinError('The student is already checked in for this term. Undo the check-in first.')


def _set_accounting_flag(applicant, term_id, value):
    """Keep the existing per-term Accounting flag (read by the finance policy and old screens) in step."""
    _q("""INSERT INTO student_enrollment_records (student_user_id, academic_term_id, is_approved_by_accounting, accounting_approval_date)
          VALUES (:s, :t, :v, :d)
          ON DUPLICATE KEY UPDATE is_approved_by_accounting = VALUES(is_approved_by_accounting),
                                  accounting_approval_date = VALUES(accounting_approval_date)""",
       s=applicant.student_user_id, t=term_id, v=1 if value else 0, d=datetime.now() if value else None)


def approve_item(actor, applicant_id, term_id, code, notes=None):
    applicant = _applicant(applicant_id, lock=True)
    term = _term(term_id)
    req = _requirement(code)
    if req.applies_to != 'all' and req.applies_to != student_kind(applicant, term.id):
        raise CheckinError('"%s" does not apply to this student.' % req.label)
    _check_can_act(actor, req, applicant, term.id)
    row = EnrollmentChecklistItem.query.filter_by(student_user_id=applicant.student_user_id, academic_term_id=term.id,
                                                  requirement_id=req.id).with_for_update().first()
    if row and row.status == 'approved':
        raise CheckinError('"%s" is already approved.' % req.label)
    if row is None:
        row = EnrollmentChecklistItem(student_user_id=applicant.student_user_id, academic_term_id=term.id, requirement_id=req.id)
        db.session.add(row)
    row.status, row.notes = 'approved', ((notes or '').strip()[:500] or None)
    row.approved_by, row.approved_role, row.approved_at = actor.name, actor.role, datetime.now()
    row.revoked_by = row.revoked_at = row.revoke_reason = None
    if req.kind == 'payment':
        _set_accounting_flag(applicant, term.id, True)
    _audit('approve_item', actor, applicant, term.id, {'code': req.code, 'label': req.label, 'notes': row.notes})
    return row


def revoke_item(actor, applicant_id, term_id, code, reason):
    applicant = _applicant(applicant_id, lock=True)
    term = _term(term_id)
    req = _requirement(code)
    reason = (reason or '').strip()
    if not reason:
        raise CheckinError('Give a reason for revoking "%s".' % req.label)
    _check_can_act(actor, req, applicant, term.id)
    row = EnrollmentChecklistItem.query.filter_by(student_user_id=applicant.student_user_id, academic_term_id=term.id,
                                                  requirement_id=req.id).with_for_update().first()
    if not row or row.status != 'approved':
        raise CheckinError('"%s" is not approved.' % req.label)
    row.status = 'revoked'
    row.revoked_by, row.revoked_at, row.revoke_reason = actor.name, datetime.now(), reason[:500]
    if req.kind == 'payment':
        _set_accounting_flag(applicant, term.id, False)
    _audit('revoke_item', actor, applicant, term.id, {'code': req.code, 'label': req.label, 'reason': reason,
                                                      'approved_by': row.approved_by, 'approved_at': row.approved_at})
    return row


# ---------------------------------------------------------------------------
# 2026-12: registrar enrollment override
# ---------------------------------------------------------------------------

def is_overridable(item, policy_mode):
    """Approval lines given by an office can be overridden by the Registrar. NOT overridable:
    the registration form (it decides the subjects and the assessment), and the payment line
    when it is computed from the payments (minimum down payment / any payment) - those are
    financial requirements, not approvals. The Accounting CLEARANCE line is an approval."""
    kind = item['req'].kind
    return kind == 'manual' or (kind == 'payment' and policy_mode == 'clearance')


def payment_item(cl):
    """The unmet payment-policy line that a financial exception (deferral) could cover:
    only when the policy is computed from payments (not 'Accounting clearance')."""
    if cl['policy']['mode'] == 'clearance':
        return None
    return next((i for i in cl['items'] if i['req'].kind == 'payment' and i['required'] and not i['met']), None)


def override_status(cl, defer_payment=False):
    """Split what blocks the check-in: (overridable incomplete APPROVAL lines, labels that can
    never be overridden - non-overridable lines and the preflight checks). With defer_payment
    the unmet payment line is not counted as a blocker (it is covered by a deferred-payment
    financial exception, recorded separately)."""
    mode = cl['policy']['mode']
    pay = payment_item(cl) if defer_payment else None
    soft, hard = [], []
    for i in cl['items']:
        if i['required'] and not i['met'] and i is not pay:
            (soft if is_overridable(i, mode) else hard).append(i)
    return soft, [i['req'].label for i in hard] + list(cl.get('preflight') or [])


def can_override(role, cl):
    """True when this role may use the override for this checklist (for showing the form):
    incomplete approvals and/or an unmet payment requirement that can be deferred, and
    nothing that can never be overridden."""
    if role not in OVERRIDE_ROLES or not cl or cl.get('ready') or cl.get('checkin'):
        return False
    soft, hard = override_status(cl, defer_payment=True)
    return (bool(soft) or payment_item(cl) is not None) and not hard


def _validate_override(actor, cl, override):
    """Returns (reason, incomplete approval lines, payment line to defer or None)."""
    if actor.role not in OVERRIDE_ROLES:
        raise CheckinError('Only a Registrar account can enroll a student with incomplete approvals (override).')
    reason = (override.get('reason') or '').strip()
    if len(reason) < OVERRIDE_REASON_MIN:
        raise CheckinError('Give the reason for the override (at least %d characters).' % OVERRIDE_REASON_MIN)
    if not override.get('confirmed'):
        raise CheckinError('Confirm the override: the student will be enrolled although approvals are incomplete.')
    defer = bool(override.get('defer_payment'))
    pay = payment_item(cl) if defer else None
    if defer and pay is None:
        raise CheckinError('There is no unmet payment requirement to defer (under "Accounting clearance" the '
                           'Accounting line is an approval).')
    soft, hard = override_status(cl, defer_payment=defer)
    if hard:
        raise CheckinError('These requirements cannot be overridden: ' + '; '.join(hard) + '.')
    if not soft and pay is None:
        raise CheckinError('There is no incomplete approval to override.')
    return reason[:1000], soft, pay


# ---------------------------------------------------------------------------
# check-in
# ---------------------------------------------------------------------------

def check_in(actor, applicant_id, term_id=None, manual_section_id=None, override=None):
    """Officially enroll the student for the ACTIVE term, once every required checklist line is met.

    Replaces the steps of the old Approve button (section, permanent student ID,
    fees, status 'Enrolled', per-term record) and records who checked the student
    in, with a snapshot of the checklist. Returns a dict for the caller's message/email."""
    if actor.role not in CHECKIN_ROLES:
        raise CheckinError('Only the registrar or an administrator can check a student in.')
    term = active_term()
    if term is None:
        raise CheckinError('There is no active academic term.')
    if term_id and int(term_id) != term.id:
        raise CheckinError('Check-in is only possible for the active term (%s %s).' % (term.year_name, term.semester))
    applicant = _applicant(applicant_id, lock=True)
    if applicant.application_status not in CHECKIN_STATUSES:
        raise CheckinError('Only students who are enrolling can be checked in (status: %s).' % applicant.application_status)
    if is_checked_in(applicant.student_user_id, term.id):
        raise CheckinError('%s %s is already checked in for this term.' % (applicant.first_name, applicant.last_name))

    cl = checklist(applicant, term.id, actor.role)
    override_reason = override_items = deferred_item = deferral = None
    if override is not None:
        # 2026-12: Registrar override. Only the incomplete APPROVAL lines are bypassed and,
        # if chosen, the unmet PAYMENT requirement is deferred through a separate financial
        # exception (not a payment; nothing is marked paid or approved). Every other
        # validation below (status, duplicates, section, control number, fees) still runs.
        if cl['ready']:
            raise CheckinError('Every required item is complete; use the normal check-in.')
        override_reason, override_items, deferred_item = _validate_override(actor, cl, override)
        if deferred_item is not None:
            from website.finance import service as _fin
            req = _fin.enrollment_requirement(applicant.student_user_id, term.id, cl['summary'])
            amount = req['still_to_pay'] if req['still_to_pay'] is not None else (req['required'] or 0)
            try:
                deferral = _fin.create_financial_exception(
                    actor, applicant.applicant_id, term.id, 'deferred_payment', amount,
                    'Deferred at enrollment by Registrar override: ' + override_reason,
                    user_id=override.get('user_id'), via_override=True)
            except _fin.FinanceError as e:
                raise CheckinError(*e.messages)
    elif not cl['ready']:
        raise CheckinError('Not ready for check-in. Still needed: ' + '; '.join(cl['blockers']) + '.')

    form = cl['form']
    from website import auth as legacy
    from website.models import YEAR_LABELS
    from website.sections.year_rules import check_section_for_student, year_number
    from website.models import Program as _Program
    _prog = _Program.query.filter(db.func.trim(_Program.title) == (applicant.program_choice or '').strip()).first()
    # Round 3 (QA): the FINALIZED registration form decides the year level and program the
    # student is enrolled in. The application's own year level could be stale (changed
    # after the form was made, or never updated for a continuing student) and used to
    # refuse the check-in although every checklist line was met.
    finalized = form is not None and form.status == 'finalized'
    student_year = YEAR_LABELS.get(form.year_level) if finalized else applicant.enrollment_year_level
    student_program = form.program_id if finalized else (_prog.program_id if _prog else None)
    synced = {}
    if finalized:
        if year_number(applicant.enrollment_year_level) != form.year_level:
            synced['enrollment_year_level'] = (applicant.enrollment_year_level, student_year)
        if (applicant.enrollment_semester or '').strip() != (term.semester or '').strip():
            synced['enrollment_semester'] = (applicant.enrollment_semester, term.semester)
    # 2026-12 QA: the values the per-term record is written with. `applicant` is the ORM row
    # loaded BEFORE the raw UPDATE below, so its year level / semester could be the stale ones.
    record_year = student_year if finalized else applicant.enrollment_year_level
    record_semester = term.semester if finalized else applicant.enrollment_semester
    cur = _raw_cursor()
    try:
        if synced:
            cur.execute("UPDATE applicants SET enrollment_year_level = %s, enrollment_semester = %s WHERE applicant_id = %s",
                        (student_year, term.semester, applicant.applicant_id))
        # 2026-12 QA: the student is enrolled in THIS term's academic year (a new student's
        # application could still carry the school year they applied for)
        if (applicant.academic_year or '').strip() != (term.year_name or '').strip():
            synced['academic_year'] = (applicant.academic_year, term.year_name)
            cur.execute("UPDATE applicants SET academic_year = %s WHERE applicant_id = %s",
                        (term.year_name, applicant.applicant_id))
        # A. section: explicit choice > the registration form's block section > keep / auto-assign
        section_id = None
        if manual_section_id not in (None, '', 'None'):
            sec = db.session.get(Section, int(manual_section_id))
            if sec is None or not sec.is_active:
                raise CheckinError('The selected section does not exist or is not active.')
            # 2026-11 audit (4.2): strict year level, enforced at check-in too
            err = check_section_for_student(sec, student_year, student_program)
            if err:
                raise CheckinError(err)
            section_id = sec.id
        elif form is not None and form.section_id:
            err = check_section_for_student(db.session.get(Section, form.section_id), student_year, student_program)
            if err:
                raise CheckinError("The registration form's home section is not valid for this student: " + err)
            section_id = form.section_id
        if section_id:
            cur.execute("UPDATE applicants SET section_id = %s, is_section_permanent = TRUE WHERE applicant_id = %s",
                        (section_id, applicant.applicant_id))
        elif not applicant.section_id and student_program:
            legacy._assign_section_automatically(cur, applicant.applicant_id, student_program, student_year)

        # B. permanent student ID for new students (unchanged rule of the uploaded system)
        new_id = legacy._assign_permanent_student_id(cur, applicant.applicant_id)

        # C. fees: the Phase 4 assessment of the finalized form (idempotent); the old
        #    automatic fee step only when the registration form line is switched off
        fee_note = ''
        if form is not None and form.status == 'finalized':
            from website.finance import service as finance
            _, rep = finance.generate_for_form(form, actor)
            if rep['created']:
                fee_note = ' %d new charge(s) added.' % len(rep['created'])
            for amt, charge in rep.get('down_payments_applied') or []:
                fee_note += ' Down payment of %s deducted from %s.' % (finance.peso(amt), charge)
            # 2026-12-C (CR-1): no rate -> no tuition (never a P0 tuition); said plainly
            if rep.get('tuition_missing'):
                fee_note += (' WARNING: %s. No Tuition Fee was charged; Accounting must set it in Tuition per Unit '
                             'and apply it (any down payment stays an advance until then).' % rep['tuition_missing'])
            ch = rep.get('tuition_change')
            if ch and ch.get('refused'):
                fee_note += ' WARNING: tuition not recomputed for the new units: ' + ch['refused']
            elif ch:
                fee_note += ' Tuition recomputed for %s units: %s -> %s.' % (finance.fmt_units(ch['units_after']),
                                                                          finance.peso(ch['before']), finance.peso(ch['after']))
        else:
            cur.execute("""SELECT student_user_id, first_name, last_name, email_address, program_choice,
                                  enrollment_year_level, enrollment_semester, enrollment_student_type, section_id,
                                  old_student_id, control_number, academic_year, permanent_address_city_municipality
                           FROM applicants WHERE applicant_id = %s""", (applicant.applicant_id,))
            added = legacy._auto_assign_fees(cur, applicant.applicant_id, cur.fetchone())
            if added:
                fee_note = ' %d new assessment(s) added to the ledger.' % added

        # D. status and the per-term record
        cur.execute("""UPDATE applicants SET application_status = 'Enrolled', original_enrollment_status = NULL,
                              last_updated_at = NOW() WHERE applicant_id = %s""", (applicant.applicant_id,))
        cur.execute("""INSERT INTO student_enrollment_records
                           (student_user_id, academic_term_id, year_level, enrollment_semester, enrollment_status)
                       VALUES (%s, %s, %s, %s, 'Enrolled')
                       ON DUPLICATE KEY UPDATE enrollment_status = 'Enrolled',
                           year_level = COALESCE(VALUES(year_level), year_level),
                           enrollment_semester = COALESCE(VALUES(enrollment_semester), enrollment_semester)""",
                    (applicant.student_user_id, term.id, record_year, record_semester))
    finally:
        cur.close()

    # Down payments taken before enrollment go to the Tuition Fee now at the latest
    from website.finance import service as _finance
    for amt, charge in _finance.apply_down_payments(actor, applicant.student_user_id, term.id):
        fee_note += ' Down payment of %s deducted from %s.' % (_finance.peso(amt), charge)

    # E. Phase 6: the PGPC-YY-NNNN enrollment control number (kept if the check-in is redone)
    from website.checkin import control
    try:
        cn, _ = control.issue(actor, applicant, term, form)
    except control.ControlNumberError as e:
        raise CheckinError(*e.messages)

    snapshot = [{'code': i['req'].code, 'label': i['req'].label, 'required': i['required'], 'met': i['met'],
                 'detail': i['detail'], 'by': i['by'], 'at': i['at']} for i in cl['items']]
    # 2026-12: the official assessment was generated above; record its figures, not the
    # pre-enrollment ones (before enrollment there is no assessment).
    db.session.flush()
    fin_after = _finance.summary(applicant.student_user_id, term.id)
    snapshot.append({'code': '_finance', 'total_assessment': fin_after['total_assessment'],
                     'remaining': fin_after['remaining'], 'unapplied_credit': fin_after['unapplied_credit'],
                     'policy': cl['policy']['mode'], 'control_number': cn.number,
                     'before_enrollment': {'held_down_payment': cl['summary']['held_down_payments'],
                                           'enrollment_paid': cl['summary']['enrollment_paid']}})
    incomplete = None
    if override_items is not None:
        incomplete = [{'code': i['req'].code, 'label': i['req'].label,
                       'status': i['row'].status if i['row'] is not None else 'pending', 'detail': i['detail']}
                      for i in override_items]
        if deferred_item is not None:
            incomplete.append({'code': deferred_item['req'].code, 'label': deferred_item['req'].label,
                               'status': 'payment deferred', 'detail': deferred_item['detail'],
                               'financial_exception_id': deferral.id, 'deferred_amount': deferral.amount})
        snapshot.append({'code': '_override', 'reason': override_reason, 'incomplete': incomplete,
                         'by': actor.name, 'user_id': override.get('user_id')})
    ci = EnrollmentCheckin(student_user_id=applicant.student_user_id, applicant_id=applicant.applicant_id,
                           academic_term_id=term.id, registration_form_id=form.id if form else None, active=True,
                           checklist_snapshot=json.dumps(snapshot, default=str, ensure_ascii=False),
                           checked_in_by=actor.name, checked_in_role=actor.role, checked_in_at=datetime.now())
    db.session.add(ci)
    db.session.flush()
    if incomplete is not None:
        db.session.add(EnrollmentOverride(checkin_id=ci.id, student_user_id=applicant.student_user_id,
                                          applicant_id=applicant.applicant_id, academic_term_id=term.id,
                                          registrar_user_id=override.get('user_id'), registrar_name=actor.name,
                                          registrar_role=actor.role, reason=override_reason,
                                          incomplete_items=json.dumps(incomplete, default=str, ensure_ascii=False),
                                          created_at=datetime.now()))
        db.session.flush()
        if deferral is not None:
            deferral.override_id = EnrollmentOverride.query.filter_by(checkin_id=ci.id).first().id
            db.session.flush()
    db.session.expire_all()
    a = db.session.get(Applicant, applicant_id)
    _audit('check_in', actor, a, term.id, {'checkin_id': ci.id, 'new_student_id': new_id or None, 'control_number': cn.number,
                                           'section_id': a.section_id, 'checked_in_by': actor.name,
                                           'level_synced_from_regform': synced or None,
                                           'override': incomplete is not None})
    if incomplete is not None:
        _audit('check_in_override', actor, a, term.id, {'checkin_id': ci.id, 'reason': override_reason,
                                                        'incomplete': incomplete, 'registrar_user_id': override.get('user_id'),
                                                        'at': datetime.now()})
    return {'checkin': ci, 'new_id': new_id, 'fee_note': fee_note, 'email': a.email_address, 'control_number': cn.number,
            'name': '%s %s' % (a.first_name, a.last_name), 'applicant_id': a.applicant_id,
            'form_id': form.id if form is not None else None,
            'override': incomplete is not None}


def override_for(checkin_id):
    """The override record of a check-in, or None."""
    return EnrollmentOverride.query.filter_by(checkin_id=checkin_id).first() if checkin_id else None


def undo_check_in(actor, applicant_id, term_id, reason):
    """Withdraw a check-in (e.g. done by mistake). The check-in row, student ID,
    section and charges stay; the student returns to 'Enrolling'."""
    if actor.role not in CHECKIN_ROLES:
        raise CheckinError('Only the registrar or an administrator can undo a check-in.')
    reason = (reason or '').strip()
    if not reason:
        raise CheckinError('Give a reason for undoing the check-in.')
    applicant = _applicant(applicant_id, lock=True)
    term = _term(term_id)
    ci = EnrollmentCheckin.query.filter_by(student_user_id=applicant.student_user_id, academic_term_id=term.id,
                                           active=True).with_for_update().first()
    if ci is None:
        raise CheckinError('The student is not checked in for this term.')
    ci.active = None
    ci.undone_by, ci.undone_role, ci.undone_at, ci.undo_reason = actor.name, actor.role, datetime.now(), reason[:500]
    if applicant.application_status == 'Enrolled':
        applicant.application_status = 'Enrolling'
        _q("UPDATE applicants SET last_updated_at = NOW() WHERE applicant_id = :a", a=applicant.applicant_id)
    _q("UPDATE student_enrollment_records SET enrollment_status = 'Enrolling' WHERE student_user_id = :s AND academic_term_id = :t",
       s=applicant.student_user_id, t=term.id)
    _audit('undo_check_in', actor, applicant, term.id, {'checkin_id': ci.id, 'reason': reason})
    return ci


# ---------------------------------------------------------------------------
# 2026-12 (D): the registrar returns (rejects) a submitted enrollment
# ---------------------------------------------------------------------------

RETURN_REASON_MAX = 1000


def return_enrollment(actor, applicant_id, term_id, reason):
    """Send an 'Enrolling' student back to 'Eligible for Enrollment' with a reason.

    Kept: program_choice, enrollment_year_level and section_id (what was submitted) and every
    checklist approval of the term (history). Released: the section seat (seats count only
    Enrolling / Enrolled students; sections.current_students is recomputed). A finalized
    registration form of the term is reopened through registration.service.reopen so it is
    finalized again (the automatic regform line) before the next check-in."""
    from website.enrollment_status import ELIGIBLE, check_transition
    from website.models import EnrollmentReturn
    if norm_role(actor.role) not in CHECKIN_ROLES:
        raise CheckinError('Only the registrar or an administrator can return an enrollment.')
    reason = (reason or '').strip()
    if not reason:
        raise CheckinError('Give the reason the enrollment is returned; the student sees it.')
    applicant = _applicant(applicant_id, lock=True)
    term = _term(term_id)
    if is_checked_in(applicant.student_user_id, term.id):
        raise CheckinError('The student is checked in for this term. Undo the check-in first.')
    if applicant.application_status != 'Enrolling':
        raise CheckinError('Only a submitted enrollment (status Enrolling) can be returned (status: %s).'
                           % applicant.application_status)
    why = check_transition(applicant.application_status, ELIGIBLE, True)
    if why:
        raise CheckinError(why)
    reopened = False
    form = _form(applicant.student_user_id, term.id)
    if form is not None and form.status == 'finalized':
        from website.registration import service as regsvc
        try:
            regsvc.reopen(form.id, actor, 'Enrollment returned to the student: ' + reason[:400])
        except regsvc.RegformError as e:
            raise CheckinError(*getattr(e, 'messages', [str(e)]))
        reopened = True
    old_section = applicant.section_id
    now = datetime.now()
    note = '\n[%s] Enrollment returned by %s: %s' % (now.strftime('%Y-%m-%d'), actor.name, reason)
    applicant.application_status = ELIGIBLE
    applicant.admin_notes = ((applicant.admin_notes or '') + note)[-60000:]
    _q("UPDATE applicants SET last_updated_at = NOW() WHERE applicant_id = :a", a=applicant.applicant_id)
    db.session.add(EnrollmentReturn(
        applicant_id=applicant.applicant_id, student_user_id=applicant.student_user_id, academic_term_id=term.id,
        reason=reason[:RETURN_REASON_MAX], program_choice=applicant.program_choice,
        year_level=applicant.enrollment_year_level, section_id=old_section, regform_reopened=reopened,
        returned_by=actor.name or '', returned_role=norm_role(actor.role), returned_at=now))
    _q("""INSERT INTO student_enrollment_records (student_user_id, academic_term_id, year_level, enrollment_semester, enrollment_status)
          VALUES (:s, :t, :y, :sem, :st)
          ON DUPLICATE KEY UPDATE enrollment_status = VALUES(enrollment_status)""",
       s=applicant.student_user_id, t=term.id, y=applicant.enrollment_year_level, sem=applicant.enrollment_semester,
       st=ELIGIBLE)
    db.session.flush()
    from website.sections.placement import sync_current_students
    sync_current_students([old_section])
    _audit('return_enrollment', actor, applicant, term.id, {'reason': reason, 'section_id': old_section,
                                                            'program': applicant.program_choice,
                                                            'year_level': applicant.enrollment_year_level,
                                                            'regform_reopened': reopened})
    return {'name': '%s %s' % (applicant.first_name, applicant.last_name), 'email': applicant.email_address,
            'regform_reopened': reopened, 'applicant_id': applicant.applicant_id}


def latest_return(applicant, term):
    """The return shown to the student: only while they are Eligible again in that same term."""
    from website.enrollment_status import ELIGIBLE
    from website.models import EnrollmentReturn
    if applicant is None or term is None or applicant.application_status != ELIGIBLE:
        return None
    return EnrollmentReturn.query.filter_by(applicant_id=applicant.applicant_id, academic_term_id=term.id) \
        .order_by(EnrollmentReturn.id.desc()).first()


# ---------------------------------------------------------------------------
# registrar queue
# ---------------------------------------------------------------------------

def matches_search(applicant, search, control_number=None):
    """Student no., applicant control no., PGPC control no. or name contains the search text."""
    q = (search or '').strip().lower()
    if not q:
        return True
    hay = [applicant.old_student_id, applicant.control_number, control_number, applicant.last_name, applicant.first_name,
           '%s, %s' % (applicant.last_name or '', applicant.first_name or ''), '%s %s' % (applicant.first_name or '', applicant.last_name or '')]
    return any(q in (h or '').lower() for h in hay)


# ---------------------------------------------------------------------------
# Checklist Approvals: one bulk read of everything the page needs
# ---------------------------------------------------------------------------
# The approvals page used to call queue() -> checklist() once per student, and every
# checklist() ran finance.summary() (~40 queries) even though the page only needs "is the
# office's line pending?". On the live data that was 33,280 queries / 28 s for 247 rows.
# These helpers load the same facts with one query per table and build the lines in memory.
# The review page keeps using checklist(), so its behaviour is untouched.

def _approval_context(term, apps):
    """Prefetch the per-student data of the approvals page (one query per table)."""
    from website.finance import service as finance
    from website.finance.student_assistants import sa_student_ids
    from website.models import (ControlNumber, DownPaymentRequirement, DownPaymentRule, FinancialException,
                                Program, StudentUser)
    ctx = {
        'term': term, 'policy': finance.get_policy(), 'requirements': requirements(),
        'forms': {}, 'checkins': {}, 'checked_before': set(), 'student_types': {},
        'items': {}, 'control_numbers': {}, 'sa_ids': set(), 'rules': [],
        'dp_reqs': {}, 'down_payments': {}, 'deferrals': {}, 'clearance': {}, 'snapshots': {},
        'programs': {}, 'program_by_title': {}, 'latest_applicants': {},
        'sections': {}, 'overrides': {},
    }
    programs = Program.query.all()
    ctx['programs'] = {p.program_id: p for p in programs}
    ctx['program_by_title'] = {(p.title or '').strip().lower(): p for p in programs}
    suids = list({a.student_user_id for a in apps if a.student_user_id})
    if not suids:
        return ctx
    for form in RegistrationForm.query.filter(
            RegistrationForm.student_user_id.in_(suids),
            RegistrationForm.academic_term_id == term.id).order_by(RegistrationForm.id):
        ctx['forms'].setdefault(form.student_user_id, form)
    # the queue's pre-flight check reads the form's home section: load them with the forms
    sids = {f.section_id for f in ctx['forms'].values() if f.section_id}
    if sids:
        ctx['sections'] = {s.id: s for s in Section.query.filter(Section.id.in_(sids))}
    for ci in EnrollmentCheckin.query.filter(
            EnrollmentCheckin.student_user_id.in_(suids),
            EnrollmentCheckin.academic_term_id == term.id,
            EnrollmentCheckin.active.is_(True)).order_by(EnrollmentCheckin.id):
        ctx['checkins'].setdefault(ci.student_user_id, ci)
    if ctx['checkins']:
        for o in EnrollmentOverride.query.filter(
                EnrollmentOverride.checkin_id.in_([ci.id for ci in ctx['checkins'].values()])) \
                .order_by(EnrollmentOverride.id):
            ctx['overrides'].setdefault(o.checkin_id, o)
    ctx['checked_before'] = {r[0] for r in db.session.query(EnrollmentCheckin.student_user_id).filter(
        EnrollmentCheckin.student_user_id.in_(suids),
        EnrollmentCheckin.active.is_(True),
        EnrollmentCheckin.academic_term_id != term.id).distinct()}
    ctx['student_types'] = {u.id: (u.student_type or '').lower()
                            for u in StudentUser.query.filter(StudentUser.id.in_(suids))}
    # student_program_id()/the down-payment rule target read the LATEST application, whatever
    # its status: one light row per student (ordered ascending, last one wins)
    for row in finance._q("SELECT student_user_id, program_choice, enrollment_year_level FROM applicants "
                          "WHERE student_user_id IN :suids ORDER BY applicant_id",
                          suids=suids).mappings():
        ctx['latest_applicants'][row['student_user_id']] = dict(row)
    for item in EnrollmentChecklistItem.query.filter(
            EnrollmentChecklistItem.student_user_id.in_(suids),
            EnrollmentChecklistItem.academic_term_id == term.id):
        ctx['items'][(item.student_user_id, item.requirement_id)] = item
    for cn in ControlNumber.query.filter(
            ControlNumber.student_user_id.in_(suids),
            ControlNumber.academic_term_id == term.id):
        ctx['control_numbers'][cn.student_user_id] = cn.number
    ctx['sa_ids'] = sa_student_ids(term.id)
    # ascending id, like matching_down_payment_rule(), so ties keep the same rule
    ctx['rules'] = DownPaymentRule.query.filter_by(is_active=True).order_by(DownPaymentRule.id).all()
    ctx['dp_reqs'] = {r.scope_key: r for r in DownPaymentRequirement.query.filter_by(
        academic_term_id=term.id, is_active=True).all()}
    # same rows/filters as finance.valid_down_payment(), first (lowest id) per student
    for row in finance._q("""
            SELECT d.student_user_id, d.payment_id, d.amount, d.status,
                   p.receipt_number, p.payment_date
            FROM down_payments d
            LEFT JOIN payment_reversals r ON r.payment_id = d.payment_id
            LEFT JOIN payments p ON p.id = d.payment_id
            WHERE d.student_user_id IN :suids AND d.academic_term_id = :t
              AND d.status <> 'reversed' AND r.id IS NULL
            ORDER BY d.id""", suids=suids, t=term.id).mappings():
        ctx['down_payments'].setdefault(row['student_user_id'], dict(row))
    for e in FinancialException.query.filter(
            FinancialException.student_user_id.in_(suids),
            FinancialException.academic_term_id == term.id,
            FinancialException.status == 'active').order_by(FinancialException.id):
        if e.exception_type in finance.DEFERRAL_TYPES:
            ctx['deferrals'].setdefault(e.student_user_id, {
                'id': e.id, 'type': e.exception_type,
                'label': finance.EXCEPTION_TYPES.get(e.exception_type, e.exception_type),
                'amount': finance.money(e.amount), 'by': e.authorized_by, 'role': e.authorized_role,
                'at': e.approved_at, 'period_end': e.period_end, 'reason': e.reason})
    if ctx['policy']['mode'] == 'clearance':
        ctx['clearance'] = {r[0]: bool(r[1]) for r in finance._q(
            "SELECT student_user_id, is_approved_by_accounting FROM student_enrollment_records "
            "WHERE academic_term_id = :t AND student_user_id IN :suids", t=term.id, suids=suids)}
    # money totals are only needed when the policy (or a down-payment rule) is payment-based;
    # 'full' also needs the previous balance, so that legacy mode still uses summary() per row
    if ctx['rules'] or ctx['policy']['mode'] in ('minimum', 'partial'):
        ctx['snapshots'] = finance.policy_snapshot_bulk(suids, term.id)
    return ctx


def _approval_kind(applicant, ctx):
    """student_kind() without a query per student."""
    t = (applicant.enrollment_student_type or '').strip().lower()
    suid = applicant.student_user_id
    if t == 'new' and suid in ctx['checked_before']:
        return 'existing'
    if t in ('new', 'existing'):
        return t
    return 'existing' if ctx['student_types'].get(suid) == 'old' else 'new'


def _approval_dp_rule(applicant, ctx):
    """required_down_payment() for one student using the prefetched rules/requirements."""
    from website.finance import service as finance
    suid = applicant.student_user_id
    if suid in ctx['sa_ids']:
        return {'amount': finance.money(0), 'source': 'student_assistant', 'requirement_id': None, 'rule_id': None}
    term, form = ctx['term'], ctx['forms'].get(suid)
    if form is not None:
        prog = ctx['programs'].get(form.program_id)
        target = (term.year_name, term.semester, prog.title if prog else None,
                  finance.YEAR_LABELS.get(form.year_level))
    else:
        app = ctx['latest_applicants'].get(suid) or {}
        choice, year_level = app.get('program_choice'), app.get('enrollment_year_level')
        prog = ctx['program_by_title'].get((choice or '').strip().lower())
        target = (term.year_name, term.semester, (prog.title if prog and prog.title else choice), year_level)
    rule = finance.match_down_payment_rule(target, ctx['rules'])
    if rule is not None:
        return {'amount': finance.money(rule.amount), 'source': 'rule', 'requirement_id': None, 'rule_id': rule.id}
    prog_id = form.program_id if form is not None else (prog.program_id if prog else None)
    for key, label in (('student:%s' % suid, 'student'), ('program:%s' % prog_id, 'program'), ('term', 'term')):
        r = ctx['dp_reqs'].get(key)
        if r is not None:
            return {'amount': finance.money(r.amount), 'source': label, 'requirement_id': r.id, 'rule_id': None}
    if ctx['policy']['min_down_payment'] is not None:
        return {'amount': ctx['policy']['min_down_payment'], 'source': 'policy', 'requirement_id': None, 'rule_id': None}
    return None


def _approval_dp_state(applicant, ctx, req):
    """down_payment_checklist_state() for one student using the prefetched payments/deferrals."""
    from website.finance import service as finance
    out = {'state': 'waiting', 'met': False, 'label': 'Waiting', 'detail': '', 'amount': None, 'required': None,
           'receipt_number': None, 'payment_date': None, 'payment_id': None, 'deferral': None}
    out['required'] = finance.money(req['amount']) if req else None
    if req is not None and req.get('source') == 'student_assistant':
        out.update(state='waived', met=True, label='Waived (SA)',
                   detail='Student Assistant this term: no down payment required.')
        return out
    dp = ctx['down_payments'].get(applicant.student_user_id)
    if dp is not None:
        out.update(amount=finance.money(dp['amount']), payment_id=dp['payment_id'],
                   receipt_number=dp['receipt_number'], payment_date=dp['payment_date'])
    paid_enough = dp is not None and (out['required'] is None or out['amount'] >= out['required'])
    deferral = ctx['deferrals'].get(applicant.student_user_id)
    when = ''
    if dp is not None:
        from website.timeutil import fmt_date
        when = ' — O.R. %s, %s' % (out['receipt_number'] or 'none', fmt_date(out['payment_date']))
    if paid_enough:
        out.update(state='paid', met=True, label='Paid', detail='Paid %s%s' % (finance.peso(out['amount']), when))
    elif deferral is not None:
        out.update(state='deferred', met=True, label='Deferred', deferral=deferral,
                   detail='Deferred (%s #%s) by %s: %s' % (deferral['label'].lower(), deferral['id'],
                                                           deferral['by'], deferral.get('reason') or ''))
    elif dp is not None:
        out.update(state='partial', label='Below minimum',
                   detail='%s paid of the %s minimum%s' % (finance.peso(out['amount']),
                                                           finance.peso(out['required']), when))
    else:
        out['detail'] = ('Waiting for the down payment (minimum %s).' % finance.peso(out['required'])
                         if out['required'] else 'Waiting for the down payment.')
    return out


def _approval_policy(applicant, ctx, req):
    """check_policy() for one student using the batched policy snapshot.

    The legacy 'full' mode also needs the previous balance, so only that mode (or a missing
    snapshot) falls back to summary()/check_policy() for the row."""
    from website.finance import service as finance
    suid, term_id = applicant.student_user_id, ctx['term'].id
    if req is not None and req.get('source') == 'student_assistant':
        return True, finance.SA_POLICY_MESSAGE
    pol = ctx['policy']
    if pol['mode'] == 'full':
        return finance.check_policy(suid, term_id, finance.summary(suid, term_id))

    def deferred(why):
        d = ctx['deferrals'].get(suid)
        if d is None:
            return False, why
        return True, '%s: %s #%s authorized by %s (not a payment).' % (
            why.rstrip('.'), d['label'], d['id'], d['by'])

    if req is not None and req.get('source') == 'rule':
        snap = (ctx.get('snapshots') or {}).get(suid)
        if snap is None:
            return finance.check_policy(suid, term_id, finance.summary(suid, term_id))
        counted = snap['enrollment_paid'] + snap['discounts']
        why = '%s paid of the %s down payment.' % (finance.peso(counted), finance.peso(req['amount']))
        return (True, why) if counted >= req['amount'] else deferred(why)
    if pol['mode'] == 'clearance':
        ok = ctx['clearance'].get(suid, False)
        return ok, ('Accounting has cleared the student.' if ok else 'Waiting for accounting clearance.')
    snap = (ctx.get('snapshots') or {}).get(suid)
    if snap is None:
        return finance.check_policy(suid, term_id, finance.summary(suid, term_id))
    counted = snap['verified_payments'] if pol['require_verification'] else snap['enrollment_paid']
    note = ' (verified payments only)' if pol['require_verification'] else ''
    if pol['mode'] == 'partial':
        return (True, 'Payment received%s.' % note) if counted > 0 else deferred('No payment yet%s.' % note)
    if req is None:
        return deferred('The required down payment is not configured for this term.')
    ok = counted + snap['discounts'] >= req['amount']
    why = '%s paid of the %s down payment%s.' % (finance.peso(counted + snap['discounts']),
                                                 finance.peso(req['amount']), note)
    return (True, why) if ok else deferred(why)


def _approval_items(applicant, ctx, role, kind, dp_state, policy_ok, policy_why):
    """The checklist lines of one student (the same dicts checklist() builds)."""
    suid = applicant.student_user_id
    form = ctx['forms'].get(suid)
    pol = ctx['policy']
    items = []
    for req in ctx['requirements']:
        if req.applies_to != 'all' and req.applies_to != kind:
            continue
        row = ctx['items'].get((suid, req.id))
        approved = bool(row and row.status == 'approved')
        if req.kind == 'regform':
            met = bool(form and form.status == 'finalized')
            detail = ('Finalized by %s, %s' % (form.finalized_by, form.finalized_at.strftime('%b %d, %Y %I:%M %p'))
                      if met and form.finalized_at else
                      ('Registration form is %s.' % form.status if form else 'No registration form for this term yet.'))
        elif req.kind == 'payment':
            met, detail = bool(policy_ok), policy_why
        elif req.kind == 'down_payment':
            met, detail = dp_state['met'], dp_state['detail']
        else:
            met = approved
            detail = (row.notes or '') if approved else (
                'Revoked by %s: %s' % (row.revoked_by, row.revoke_reason)
                if row and row.status == 'revoked' else 'Waiting for approval.')
        approvable = req.kind == 'manual' or (req.kind == 'payment' and pol['mode'] == 'clearance')
        mine = role is not None and role in req.roles and req.kind != 'regform'
        items.append({
            'dp': dp_state if req.kind == 'down_payment' else None,
            'req': req, 'met': met, 'required': req.is_required, 'detail': detail, 'row': row,
            'approved': approved, 'approvable': approvable, 'mine': mine,
            'can_act': approvable and mine,
            'by': row.approved_by if approved else None, 'at': row.approved_at if approved else None,
        })
    return items


def approvals_for(role, term, search=None, show='pending', filters=None, include_eligible=False):
    """Checklist lines this office may approve, per student enrolling in the term (not yet checked in).

    2026-11 audit (2.4 / 3.5): `filters` (website.checkin.filters) narrows the students by
    program, year level, academic year, semester, student type and search text, and the
    lines by approval status ('' all / pending / approved). They combine with AND.

    2026-12 perf: the page only needs the office's own lines, so the per-student facts are
    prefetched once and finance.summary() is called only when the payment policy really
    depends on money totals. Same rows and same line dicts as before."""
    from website.checkin import filters as F
    if term is None:
        return []
    role = norm_role(role) or None
    f = dict(filters or {})
    if search and not f.get('q'):
        f['q'] = search
    if 'approval_status' not in f or f['approval_status'] is None:
        f['approval_status'] = 'pending' if show == 'pending' else ''
    statuses = CHECKIN_STATUSES + ((PRECLEAR_STATUS,) if include_eligible else ())
    pre = {k: f.get(k) for k in ('program', 'year_level', 'academic_year', 'semester', 'section',
                                 'enrollment_status', 'q')}
    apps = Applicant.query.filter(Applicant.application_status.in_(statuses),
                                  Applicant.student_user_id.isnot(None)) \
        .order_by(Applicant.last_name, Applicant.first_name, Applicant.applicant_id.desc()) \
        .options(joinedload(Applicant.section).joinedload(Section.program)).all()
    ctx = _approval_context(term, apps)
    candidates = apps
    if any(pre.values()):
        cheap = {k: v for k, v in pre.items() if k != 'q'}
        candidates = [a for a in apps if not cheap or F.row_matches({'applicant': a}, cheap)]
    out = []
    for a in candidates:
        suid = a.student_user_id
        if ctx['checkins'].get(suid) is not None:
            continue                       # already checked in: not waiting for an approval
        if a.application_status == 'Enrolled' and ctx['forms'].get(suid) is None:
            continue                       # enrolled in an earlier term, not enrolling for this one
        kind = _approval_kind(a, ctx)
        if f.get('student_type') and kind != f['student_type']:
            continue
        control_number = ctx['control_numbers'].get(suid)
        if f.get('q') and not matches_search(a, f['q'], control_number):
            continue
        if not F.row_matches({'applicant': a, 'cl': {'kind': kind, 'control_number': control_number}},
                             {k: v for k, v in f.items() if k != 'checklist_status'}):
            continue
        # only students with a line of this office can appear on the page
        mine_reqs = [r for r in ctx['requirements'] if role in r.roles and r.kind != 'regform'
                     and (r.applies_to == 'all' or r.applies_to == kind)]
        if not mine_reqs:
            continue
        needs_dp = any(r.kind == 'down_payment' for r in ctx['requirements']
                       if r.applies_to == 'all' or r.applies_to == kind)
        needs_policy = any(r.kind == 'payment' for r in mine_reqs)
        dp_rule = _approval_dp_rule(a, ctx) if (needs_dp or needs_policy) else None
        dp_state = _approval_dp_state(a, ctx, dp_rule) if needs_dp else None
        policy_ok, policy_why = _approval_policy(a, ctx, dp_rule) if needs_policy else (False, '')
        items = _approval_items(a, ctx, role, kind, dp_state, policy_ok, policy_why)
        # 2026-12 (G): every line assigned to the office; lines it cannot tick are shown read-only
        mine = F.filter_items([i for i in items if i['mine']], f.get('approval_status') or '')
        if mine:
            out.append({'applicant': a, 'items': mine,
                        'cl': {'items': items, 'kind': kind, 'policy': ctx['policy'],
                               'control_number': control_number}})
    return out


def approvals_empty_reasons(role, term, include_eligible=False):
    """Why the Checklist Approvals page of `role` has no rows (2026-12, G step 4).
    Never a blank table: each reason is a sentence for the page."""
    role = norm_role(role)
    if term is None:
        return ['There is no active academic term.']
    from website.finance import service as finance
    mode = finance.get_policy()['mode']
    lines = [r for r in requirements() if role in r.roles and r.kind != 'regform']
    out = []
    if not lines:
        return ['No checklist line is assigned to %s. An administrator assigns lines under Enrollment Checklist.'
                % role.title()]
    base = Applicant.query.filter(Applicant.student_user_id.isnot(None))
    enrolling = base.filter(Applicant.application_status == 'Enrolling').count()
    eligible = base.filter(Applicant.application_status == PRECLEAR_STATUS).count()
    if not enrolling:
        out.append('No students are enrolling in %s %s.' % (term.year_name, term.semester))
    if eligible and not include_eligible:
        out.append('%d student(s) are Eligible for Enrollment but have not submitted the enrollment form yet; '
                   'tick "Include not-yet-submitted" to pre-clear them.' % eligible)
    if all(r.kind == 'payment' for r in lines) and mode != 'clearance':
        out.append('Your lines are automatic under the current payment policy (%s); they are met from the '
                   'payments and cannot be approved by hand.' % mode)
    for r in lines:
        if r.applies_to != 'all':
            out.append('"%s" applies to %s.' % (r.label, APPLIES[r.applies_to]))
    return out


def section_label(applicant):
    """'BSCS 1A' for the applicant's section (None when unassigned)."""
    sec = getattr(applicant, 'section', None)
    if sec is None:
        return None
    code = sec.program.program_code if sec.program else ''
    name = (sec.name or '').strip()
    if code and name.lower().startswith(code.lower()):
        return name
    label = ('%s %s' % (code, name)).strip()
    return label + (' (inactive)' if sec.is_active is False else '')


def filter_option_rows():
    """Light rows (no checklist) for the filter dropdowns of the queue / approval pages."""
    return [{'applicant': a} for a in Applicant.query.filter(Applicant.application_status.in_(CHECKIN_STATUSES),
                                                              Applicant.student_user_id.isnot(None)).all()]


def _queue_row(applicant, ctx, role):
    """One queue row built from the prefetched context (same dicts checklist() returns)."""
    suid = applicant.student_user_id
    kind = _approval_kind(applicant, ctx)
    needs_dp = any(r.kind == 'down_payment' for r in ctx['requirements']
                   if r.applies_to == 'all' or r.applies_to == kind)
    needs_policy = any(r.kind == 'payment' for r in ctx['requirements']
                       if r.applies_to == 'all' or r.applies_to == kind)
    dp_rule = _approval_dp_rule(applicant, ctx) if (needs_dp or needs_policy) else None
    dp_state = _approval_dp_state(applicant, ctx, dp_rule) if needs_dp else None
    policy_ok, policy_why = _approval_policy(applicant, ctx, dp_rule) if needs_policy else (False, '')
    items = _approval_items(applicant, ctx, role, kind, dp_state, policy_ok, policy_why)
    ci, form = ctx['checkins'].get(suid), ctx['forms'].get(suid)
    blockers = [i['req'].label for i in items if i['required'] and not i['met']]
    preflight = [] if ci is not None else checkin_blockers(applicant, ctx['term'], form)
    blockers.extend(preflight)
    return {
        'applicant': applicant,
        'cl': {'items': items, 'ready': not blockers, 'blockers': blockers, 'preflight': preflight,
               'checkin': ci, 'history': [], 'override': ctx['overrides'].get(ci.id) if ci else None,
               'form': form, 'summary': None, 'policy': ctx['policy'], 'policy_ok': policy_ok,
               'policy_why': policy_why, 'control_number': ctx['control_numbers'].get(suid), 'kind': kind},
        'checkin': ci,
        'done': sum(1 for i in items if i['met']),
        'total': len(items),
    }


def fill_queue_summaries(rows, term_id):
    """Load the balance of the rows about to be displayed (the queue page shows one page).

    2026-12 perf: the balance is not used to filter or sort the queue, so only the visible
    rows run finance.summary() instead of every student of the term."""
    from website.finance import service as finance
    for r in rows:
        if r['cl'].get('summary') is None:
            r['cl']['summary'] = finance.summary(r['applicant'].student_user_id, term_id)
    return rows


def queue(term, only=None, role=None, search=None, filters=None, include_eligible=False, light=False):
    """Students enrolling in (or checked in for) the term, with checklist progress.
    2026-11 audit (3.3): `filters` adds program / year level / academic year / semester /
    enrollment status / checklist status / student type / search, combined with AND.

    2026-12 perf: the page used to run the full checklist() - and finance.summary() - once per
    student before paginating (~38 queries per row, 14,256 queries for 372 rows). The facts are
    now prefetched once and the rows built in memory; `light=True` (the page) also leaves the
    balance out until the displayed rows are known (fill_queue_summaries)."""
    from website.checkin import filters as F
    if term is None:
        return []
    f = dict(filters or {})
    if only and not f.get('checklist_status'):
        f['checklist_status'] = only
    if search and not f.get('q'):
        f['q'] = search
    pre = {k: f.get(k) for k in ('program', 'year_level', 'academic_year', 'semester', 'section', 'enrollment_status', 'q')}
    statuses = CHECKIN_STATUSES + ((PRECLEAR_STATUS,) if include_eligible else ())
    apps = Applicant.query.filter(Applicant.application_status.in_(statuses),
                                  Applicant.student_user_id.isnot(None)) \
        .order_by(Applicant.last_name, Applicant.first_name, Applicant.applicant_id.desc()).all()
    ctx = _approval_context(term, apps)
    rows = []
    for a in apps:
        # cheap filters first: no checklist is built for students filtered out
        if any(pre.values()) and not F.row_matches({'applicant': a}, {k: v for k, v in pre.items() if k != 'q'}):
            continue
        ci, form = ctx['checkins'].get(a.student_user_id), ctx['forms'].get(a.student_user_id)
        if a.application_status == 'Enrolled' and ci is None and form is None:
            continue          # enrolled in an earlier term and not (yet) enrolling for this one
        kind = _approval_kind(a, ctx)
        if f.get('student_type') and kind != f['student_type']:
            continue
        if f.get('q') and not matches_search(a, f['q'], ctx['control_numbers'].get(a.student_user_id)):
            continue
        row = _queue_row(a, ctx, role)
        state = 'checked_in' if ci else ('ready' if row['cl']['ready'] else 'pending')
        if f.get('checklist_status') and state != f['checklist_status']:
            continue
        row['state'] = state
        rows.append(row)
    if light:
        return rows
    from website.finance import service as finance
    for r in rows:
        r['cl']['summary'] = finance.summary(r['applicant'].student_user_id, term.id)
        r['cl']['history'] = EnrollmentCheckin.query.filter_by(
            student_user_id=r['applicant'].student_user_id, academic_term_id=term.id) \
            .order_by(EnrollmentCheckin.id.desc()).all()
    return rows


# ---------------------------------------------------------------------------
# administrator: checklist lines
# ---------------------------------------------------------------------------

def save_requirement(actor, data, requirement_id=None):
    if actor.role != 'admin':
        raise CheckinError('Only an administrator can change the enrollment checklist.')
    label = (data.get('label') or '').strip()
    if not label:
        raise CheckinError('Enter a label.')
    roles = list(dict.fromkeys(norm_role(r) for r in data.get('approver_roles', []) if norm_role(r) in ADMISSION_ROLES))
    applies = data.get('applies_to') or 'all'
    if applies not in APPLIES:
        raise CheckinError('Choose who the item applies to.')
    if requirement_id:
        req = db.session.get(EnrollmentChecklistRequirement, int(requirement_id))
        if req is None:
            raise CheckinError('Checklist item not found.')
        before = {'label': req.label, 'roles': req.approver_roles, 'applies_to': req.applies_to,
                  'required': req.is_required, 'active': req.is_active}
    else:
        req, before = EnrollmentChecklistRequirement(kind='manual'), None
        code = ''.join(c if c.isalnum() else '_' for c in label.lower())[:30].strip('_') or 'item'
        base, n = code, 2
        while EnrollmentChecklistRequirement.query.filter_by(code=code).first():
            code, n = '%s_%d' % (base, n), n + 1
        req.code = code
        db.session.add(req)
    if req.kind != 'regform' and not roles:
        raise CheckinError('Choose at least one role that approves this item.')
    req.label = label[:150]
    req.updated_by = actor.name
    req.description = (data.get('description') or '').strip()[:500] or None
    if req.kind != 'regform':
        req.approver_roles = ','.join(roles)
    req.applies_to = applies
    req.is_required = bool(data.get('is_required'))
    req.is_active = bool(data.get('is_active'))
    try:
        req.sort_order = int(data.get('sort_order') or req.sort_order or 100)
    except ValueError:
        raise CheckinError('Order must be a whole number.')
    db.session.flush()
    _audit('requirement', actor, None, None, {'id': req.id, 'code': req.code, 'before': before,
                                              'after': {'label': req.label, 'roles': req.approver_roles,
                                                        'applies_to': req.applies_to, 'required': req.is_required,
                                                        'active': req.is_active}})
    return req


# ---------------------------------------------------------------------------
# 2026-11 audit (3.4): delete / archive checklist lines
# ---------------------------------------------------------------------------

BUILT_IN_CODES = ('regform', 'documents', 'payment', 'dean', 'president', 'down_payment')


def requirement_usage(req):
    """How many student approvals reference this line (they are history and are kept)."""
    return EnrollmentChecklistItem.query.filter_by(requirement_id=req.id).count()


def requirement_rows():
    """Every line with what may be done to it, for the settings page."""
    out = []
    for r in requirements(include_inactive=True):
        used = requirement_usage(r)
        custom = r.kind == 'manual' and r.code not in BUILT_IN_CODES
        out.append({'req': r, 'used': used, 'custom': custom,
                    'can_delete': custom and used == 0, 'can_archive': r.is_active and (used > 0 or not custom)})
    return out


def delete_requirement(actor, requirement_id):
    """Delete a custom line that no student approval references. A line that was used is
    archived instead (deleting it would lose the approval history)."""
    if actor.role != 'admin':
        raise CheckinError('Only an administrator can change the enrollment checklist.')
    req = db.session.get(EnrollmentChecklistRequirement, int(requirement_id)) if str(requirement_id).isdigit() else None
    if req is None:
        raise CheckinError('Checklist item not found.')
    if req.kind != 'manual' or req.code in BUILT_IN_CODES:
        raise CheckinError('"%s" is a built-in line; switch it off (archive) instead of deleting it.' % req.label)
    used = requirement_usage(req)
    if used:
        raise CheckinError('"%s" is referenced by %d student approval(s) and cannot be deleted. Archive it instead; '
                           'the approvals stay in the history.' % (req.label, used))
    snapshot = {'id': req.id, 'code': req.code, 'label': req.label, 'roles': req.approver_roles,
                'applies_to': req.applies_to, 'required': req.is_required, 'active': req.is_active}
    db.session.delete(req)
    db.session.flush()
    _audit('requirement_delete', actor, None, None, {'deleted': snapshot})
    return snapshot


def set_requirement_archived(actor, requirement_id, archived=True):
    """Archive (deactivate) or restore a line. Approvals already given are kept."""
    if actor.role != 'admin':
        raise CheckinError('Only an administrator can change the enrollment checklist.')
    req = db.session.get(EnrollmentChecklistRequirement, int(requirement_id)) if str(requirement_id).isdigit() else None
    if req is None:
        raise CheckinError('Checklist item not found.')
    before = req.is_active
    req.is_active = not archived
    req.updated_by = actor.name
    db.session.flush()
    _audit('requirement_archive' if archived else 'requirement_restore', actor, None, None,
           {'id': req.id, 'code': req.code, 'label': req.label, 'active_before': before, 'active_after': req.is_active,
            'approvals_kept': requirement_usage(req)})
    return req
