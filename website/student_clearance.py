"""Student "Clearance" page (2026-12 enrollment flow, H).

GET /student/clearance shows the signed-in student, for the ACTIVE term, every office whose
approval they need, from the same checklist the staff see (checkin.service.checklist, read-only,
actor_role=None), so the two never drift apart. The student only ever sees their own record:
the applicant comes from the session; query-string ids are ignored.

Never shown to the student: staff names, internal approval notes, revoke author. Shown: the
office, the line, its status (Approved + date / Pending / Returned + the revoke reason /
Automatic + a plain explanation) and a one-line "what to do".

`clearance_view` is pure (unit-tested in tests_unit/test_student_clearance.py).
"""

import re

from flask import Blueprint, g, redirect, render_template, session, url_for
from sqlalchemy import text

from website import db

student_clearance = Blueprint('student_clearance', __name__)

OFFICE_NAMES = {'accounting': 'Accounting Office', 'registrar': "Registrar's Office", 'guidance': 'Guidance Office',
                'osa': 'Office of Student Affairs', 'cashier': 'Cashier', 'admin': 'Administration',
                'secretary': 'Secretary'}
OFFICE_ORDER = ('registrar', 'accounting', 'cashier', 'guidance', 'osa', 'secretary', 'admin')
PERSONAL_LINES = ('dean', 'president')          # shown under their own label
VISIBLE_STATUSES = ('Eligible for Enrollment', 'Enrolling', 'Enrolled')


# ---------------------------------------------------------------------------
# pure view model
# ---------------------------------------------------------------------------

def office_for(code, label, kind, roles):
    if code in PERSONAL_LINES:
        return label
    if kind == 'regform':
        return OFFICE_NAMES['registrar']
    if kind == 'payment':
        return OFFICE_NAMES['accounting']
    if kind == 'down_payment':                 # 2026-12-C (CR-4)
        return OFFICE_NAMES['cashier']
    for r in OFFICE_ORDER:
        if r in (roles or []) and r != 'admin':
            return OFFICE_NAMES[r]
    return OFFICE_NAMES['admin'] if 'admin' in (roles or []) else (label or 'Office')


_STAFF_NAME = re.compile(r'\s*(authorized|approved|finalized|revoked|recorded) by [^.;:]*', re.I)


def _clean(text_):
    """Remove 'by <staff name>' fragments from an automatic line's explanation."""
    return re.sub(r'\s{2,}', ' ', _STAFF_NAME.sub('', text_ or '')).strip(' :;,')


def _hint(line, office):
    code, kind, state = line['code'], line['kind'], line['state']
    if state in ('approved', 'met'):
        return None
    if state == 'revoked':
        return 'Fix what is described above, then contact the %s.' % office
    if code == 'documents':
        return 'Submit your documents in My Documents.'
    if kind == 'regform':
        return "Wait for the Registrar's Office to finalize your registration form."
    if kind == 'payment':
        return ('See the Accounting Office for your clearance.' if line['approvable']
                else 'Pay the down payment at the Cashier.')
    if kind == 'down_payment':
        return 'Pay the down payment at the Cashier.'
    return 'Wait for the %s to approve.' % office


def clearance_view(lines, status, checked_in):
    """lines: dicts with code, label, description, kind, roles, approvable, met, row_status
    ('approved' / 'revoked' / None), approved_at, revoke_reason, detail, required.
    Returns {'lines': [...], 'cleared', 'total', 'percent', 'state'}."""
    out = []
    for ln in lines:
        automatic = ln['kind'] in ('regform', 'down_payment') or (ln['kind'] == 'payment' and not ln['approvable'])
        if automatic:
            state = 'met' if ln['met'] else 'auto_pending'
        elif ln['met']:
            state = 'approved'
        elif ln.get('row_status') == 'revoked':
            state = 'revoked'
        else:
            state = 'pending'
        office = office_for(ln['code'], ln['label'], ln['kind'], ln.get('roles'))
        item = {'code': ln['code'], 'office': office, 'label': ln['label'], 'description': ln.get('description'),
                'required': ln.get('required', True), 'state': state, 'automatic': automatic,
                'date': ln.get('approved_at') if state == 'approved' else None,
                'reason': (ln.get('revoke_reason') or '').strip() if state == 'revoked' else None,
                'detail': _clean(ln.get('detail')) if automatic else None,
                'kind': ln['kind'], 'approvable': ln['approvable'],
                'dp_state': ln.get('dp_state')}           # 2026-12-C: paid / deferred / partial / waiting
        item['what_to_do'] = _hint(item, office)
        out.append(item)
    total = len(out)
    cleared = sum(1 for i in out if i['state'] in ('approved', 'met'))
    required_left = [i for i in out if i['required'] and i['state'] not in ('approved', 'met')]
    if checked_in or status == 'Enrolled':
        state = 'Enrolled'
    elif not required_left and status == 'Enrolling':
        state = 'Ready for enrollment'
    elif cleared == 0:
        state = 'Not started'
    else:
        state = 'In progress'
    return {'lines': out, 'cleared': cleared, 'total': total,
            'percent': int(round(100.0 * cleared / total)) if total else 0, 'state': state}


def _student_dp_detail(dp):
    """2026-12-C (CR-4): the Down Payment line as the student sees it - receipt no. and date when
    paid, 'Deferred' (never 'Paid') under a deferral, and no staff name."""
    from website.timeutil import fmt_date
    if dp['state'] == 'paid':
        return 'Paid \u20b1{:,.2f} \u2014 O.R. {}, {}'.format(dp['amount'], dp['receipt_number'] or 'none',
                                                                fmt_date(dp['payment_date']))
    if dp['state'] == 'deferred':
        return 'Deferred (authorized financial exception) \u2014 this is not a payment.'
    return dp['detail']


def lines_from_checklist(cl):
    """Adapter: checkin.service.checklist() items -> clearance_view() input (no ORM objects)."""
    out = []
    for i in cl['items']:
        req, row = i['req'], i['row']
        out.append({'code': req.code, 'label': req.label, 'description': req.description, 'kind': req.kind,
                    'roles': req.roles, 'approvable': i['approvable'], 'met': i['met'], 'required': i['required'],
                    'row_status': row.status if row is not None else None,
                    'approved_at': row.approved_at if (row is not None and i['approved']) else None,
                    'revoke_reason': row.revoke_reason if row is not None else None,
                    'detail': _student_dp_detail(i['dp']) if i.get('dp') else i['detail'],
                    'dp_state': i['dp']['state'] if i.get('dp') else None})
    return out


# ---------------------------------------------------------------------------
# route
# ---------------------------------------------------------------------------

def _own_applicant(student_user_id):
    from website.models import Applicant
    return Applicant.query.filter_by(student_user_id=student_user_id) \
        .order_by(Applicant.submitted_at.desc(), Applicant.applicant_id.desc()).first()


@student_clearance.route('/student/clearance')
def clearance():
    if 'student_id' not in session:
        return redirect(url_for('auth.student_login_page'))
    from website.checkin import service as cis
    applicant = _own_applicant(session['student_id'])       # never from the query string
    term = cis.active_term()
    view = message = None
    if applicant is None:
        message = 'You have no application yet.'
    elif term is None:
        message = 'There is no active academic term right now. Your clearance appears here once enrollment opens.'
    elif applicant.application_status not in VISIBLE_STATUSES:
        message = ('Your clearance appears here once you may enroll for %s %s (your status is %s).'
                   % (term.year_name, term.semester, applicant.application_status))
    else:
        checked_in = cis.is_checked_in(applicant.student_user_id, term.id)
        if applicant.application_status == 'Enrolled' and not checked_in:
            message = 'You are not enrolling for %s %s yet.' % (term.year_name, term.semester)
        else:
            cl = cis.checklist(applicant, term.id, None)
            view = clearance_view(lines_from_checklist(cl), applicant.application_status, checked_in)
    db.session.rollback()
    return render_template('student_clearance.html', application=applicant, term=term, view=view, message=message,
                           student_logged_in=True)


# ---------------------------------------------------------------------------
# sidebar badge (cheap: one count query, office approval lines only)
# ---------------------------------------------------------------------------

PENDING_SQL = """
SELECT COUNT(*) FROM enrollment_checklist_requirements r
WHERE r.is_active = 1 AND r.is_required = 1 AND r.kind = 'manual' AND r.applies_to IN ('all', :kind)
  AND NOT EXISTS (SELECT 1 FROM enrollment_checklist_items i WHERE i.requirement_id = r.id
                  AND i.student_user_id = :s AND i.academic_term_id = :t AND i.status = 'approved')
"""


def pending_count(student_user_id):
    row = db.session.execute(text(
        "SELECT a.application_status, a.enrollment_student_type, t.id AS term_id FROM applicants a "
        "JOIN academic_terms t ON t.is_active = 1 WHERE a.student_user_id = :s "
        "ORDER BY a.submitted_at DESC, a.applicant_id DESC LIMIT 1"), {'s': student_user_id}).mappings().first()
    if not row or row['application_status'] not in ('Eligible for Enrollment', 'Enrolling'):
        return 0
    if db.session.execute(text("SELECT 1 FROM enrollment_checkins WHERE student_user_id = :s AND academic_term_id = :t "
                               "AND active = 1"), {'s': student_user_id, 't': row['term_id']}).first():
        return 0
    kind = 'existing' if (row['enrollment_student_type'] or '').strip().lower() == 'existing' else 'new'
    return int(db.session.execute(text(PENDING_SQL), {'kind': kind, 's': student_user_id, 't': row['term_id']}).scalar() or 0)


def register(app):
    app.register_blueprint(student_clearance)

    @app.context_processor
    def _clearance_badge():
        def student_clearance_pending():
            if 'student_id' not in session:
                return 0
            if not hasattr(g, '_clearance_pending'):
                try:
                    g._clearance_pending = pending_count(session['student_id'])
                except Exception as e:      # noqa: BLE001 - a badge must never break a page
                    print(f"[WARN] clearance badge unavailable: {e}")
                    g._clearance_pending = 0
            return g._clearance_pending
        return {'student_clearance_pending': student_clearance_pending}
