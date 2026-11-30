"""Enrollment assessment, balances and payments - Phase 4.

Ledger (unchanged, source of truth):
  assessments  = charges  (total_amount; amount_paid/balance are kept in sync
                 from the payment rows by `resync_assessment`)
  payments     = money received AND credits: payment_method 'Discount' and
                 'Voucher' (organisation discounts / Garciano voucher) are
                 credits, 'Reversal' rows are contra entries of a reversed payment.

Balance for a term (all Decimal, never float):
  Remaining = Total Assessment + Previous Balance - Discounts - Payments
  * Total Assessment: charges linked to the term's registration form
  * Previous Balance: every other charge of the student (earlier terms, legacy
    rows) minus every credit/payment on them (negative = credit)
  * Discounts: Discount/Voucher credits on this term's charges
  * Payments: other payments on this term's charges, net of reversals

Fees come ONLY from the existing accounting fee rules (batch_assessments_log:
semester / program / year level / resident scope). Nothing is invented: if no
rule matches, the assessment is 0 and accounting is told to set up the fees.
"""

import json
import re
import secrets
from datetime import date, datetime
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP

from sqlalchemy import bindparam, text
from sqlalchemy.exc import IntegrityError

from website import db
from website.models import (AcademicTerm, DownPayment, DownPaymentGuard, EnrollmentAssessment, FeeDescription, EnrollmentAssessmentItem,
                            FinanceAuditLog, PaymentReversal, PaymentRevision, PaymentSubmission, PaymentVerification,
                            RegistrationForm, YEAR_LABELS)

CENT = Decimal('0.01')
CREDIT_METHODS = ('Discount', 'Voucher')
PAYMENT_METHODS = ('Cash', 'GCash', 'Bank Transfer', 'Check')
POLICY_MODES = {
    'clearance': 'Accounting clearance (the Accounting item of the approval checklist)',
    'full': 'Full payment of the term assessment',
    'partial': 'Any payment toward the term assessment',
    'minimum': 'Minimum down payment',
}
# 2026-12: the official assessment is generated AT enrollment, so "full payment before
# enrollment" can no longer be met (there is nothing to pay in full yet, and only one down
# payment is accepted before enrollment). It cannot be chosen any more; a stored 'full'
# setting keeps working for assessments that already exist and is explained otherwise.
SELECTABLE_POLICY_MODES = {k: v for k, v in POLICY_MODES.items() if k != 'full'}


class FinanceError(Exception):
    def __init__(self, *messages):
        self.messages = [m for m in messages if m]
        super().__init__('; '.join(self.messages))


def money(value):
    if value is None or value == '':
        return Decimal('0.00')
    text = value if not isinstance(value, str) else value.strip().replace(',', '').replace('\u20b1', '').replace('PHP', '').strip()
    try:
        d = Decimal(str(text))
        if not d.is_finite():
            raise InvalidOperation
        return d.quantize(CENT, rounding=ROUND_HALF_UP)
    except InvalidOperation:
        raise FinanceError(f"'{value}' is not a valid amount.")


def peso(value):
    return f"₱{money(value):,.2f}"


def _audit(action, actor, applicant_id=None, payment_id=None, ea_id=None, details=None):
    db.session.add(FinanceAuditLog(action=action, applicant_id=applicant_id, payment_id=payment_id,
                                   enrollment_assessment_id=ea_id, performed_by=actor.name, performed_role=actor.role,
                                   details=json.dumps(details, default=str, ensure_ascii=False) if details is not None else None,
                                   performed_at=datetime.now()))


def _q(sql, **params):
    stmt = text(sql)
    for k, v in params.items():
        if isinstance(v, (list, tuple, set)):
            stmt = stmt.bindparams(bindparam(k, expanding=True))
    return db.session.execute(stmt, {k: (list(v) if isinstance(v, (set, tuple)) else v) for k, v in params.items()})


# ---------------------------------------------------------------------------
# settings: enrollment payment policy
# ---------------------------------------------------------------------------

def _setting(key, default=None):
    row = _q("SELECT setting_value FROM system_settings WHERE setting_key = :k", k=key).fetchone()
    return row[0] if row and row[0] not in (None, '') else default


def _set_setting(key, value):
    _q("INSERT INTO system_settings (setting_key, setting_value) VALUES (:k, :v) "
       "ON DUPLICATE KEY UPDATE setting_value = VALUES(setting_value)", k=key, v=value)


def get_policy():
    mode = _setting('enrollment_payment_policy', 'clearance')
    if mode not in POLICY_MODES:
        mode = 'clearance'
    raw_min = _setting('enrollment_approval_min_payment')   # key already used by the uploaded code
    try:
        minimum = money(raw_min) if raw_min is not None else None
    except FinanceError:
        minimum = None
    return {'mode': mode, 'label': POLICY_MODES[mode], 'min_down_payment': minimum,
            'require_verification': _setting('enrollment_require_payment_verification', '1') == '1'}


def save_policy(actor, mode, min_down_payment, require_verification):
    if mode not in POLICY_MODES:
        raise FinanceError('Choose a payment policy.')
    if mode not in SELECTABLE_POLICY_MODES:
        raise FinanceError('"Full payment" cannot be required before enrollment: the official assessment is generated '
                           'when the student is enrolled. Use "Minimum down payment" instead.')
    minimum = None
    if mode == 'minimum':
        minimum = money(min_down_payment)
        if minimum <= 0:
            raise FinanceError('Enter the minimum down payment amount.')
    before = get_policy()
    _set_setting('enrollment_payment_policy', mode)
    if minimum is not None:
        _set_setting('enrollment_approval_min_payment', str(minimum))
    _set_setting('enrollment_require_payment_verification', '1' if require_verification else '0')
    _audit('policy', actor, details={'before': before, 'after': get_policy()})


# ---------------------------------------------------------------------------
# assessment generation from a finalized registration form
# ---------------------------------------------------------------------------

def residency_of(applicant):
    # Same rule the existing batch fees use (scope 'garciano' / 'non_garciano').
    return 'resident' if 'padre garcia' in (applicant.permanent_address_city_municipality or '').lower() else 'non_resident'


def matching_fee_rules(form):
    return fee_rules_for(form.term.semester, form.program.title, YEAR_LABELS.get(form.year_level),
                         residency_of(form.applicant) == 'resident', academic_year=form.term.year_name)


def fee_rules_for(semester, program_title, year_label, resident, academic_year=None):
    """Accounting's ACTIVE fee rules (batch_assessments_log) that apply to an academic year /
    program / year / semester / residency. Shared by the assessment and the down-payment
    ceiling. 2026-12: deactivated rules are skipped and a rule's academic year
    (target_year) must match when it is set."""
    title = (program_title or '').strip()
    yl = year_label
    rules = []
    for r in _q("SELECT id, description, amount, target_year, semester, course, year_level, scope FROM batch_assessments_log "
                "WHERE COALESCE(is_active, 1) = 1 ORDER BY id").mappings():
        def ok(v, want):
            return v in (None, '', 'All') or (want is not None and str(v).strip() == str(want).strip())
        if not (ok(r['semester'], semester) and ok(r['course'], title) and ok(r['year_level'], yl)):
            continue
        if academic_year is not None and not ok(r['target_year'], academic_year):
            continue
        if r['scope'] == 'garciano' and not resident:
            continue
        if r['scope'] == 'non_garciano' and resident:
            continue
        rules.append(dict(r))
    return rules


def _student_applicant_ids(student_user_id):
    return [r[0] for r in _q("SELECT applicant_id FROM applicants WHERE student_user_id = :s", s=student_user_id)]


def generate_for_form(form, actor):
    """Create (or top up) the term assessment of a FINALIZED registration form.

    Charges already put on the student's ledger for this enrollment by the
    existing automatic fee step (same fee rule, created after the term was set
    up / after the student's previous assessment, not linked to any term yet)
    are ADOPTED instead of charged twice. Returns (assessment, report)."""
    if form.status != 'finalized':
        raise FinanceError('The registration form must be finalized before the assessment is generated.')
    ea = EnrollmentAssessment.query.filter_by(student_user_id=form.student_user_id,
                                              academic_term_id=form.academic_term_id).with_for_update().first()
    created_ea = ea is None
    if ea is None:
        ea = EnrollmentAssessment(registration_form_id=form.id, student_user_id=form.student_user_id,
                                  applicant_id=form.applicant_id, academic_term_id=form.academic_term_id,
                                  residency=residency_of(form.applicant), total_units=form.total_units,
                                  total_assessment=Decimal('0'), generated_by=actor.name, generated_at=datetime.now())
        db.session.add(ea)
        db.session.flush()
    else:
        ea.registration_form_id = form.id
        ea.total_units = form.total_units
        ea.regenerated_at = datetime.now()

    aids = _student_applicant_ids(form.student_user_id)
    prev = _q("SELECT MAX(generated_at) FROM enrollment_assessments WHERE student_user_id = :s AND id <> :e",
              s=form.student_user_id, e=ea.id).scalar()
    cutoff = max([d for d in (form.term.created_at, prev) if d is not None], default=None)

    rules = matching_fee_rules(form)
    have = {i.batch_id for i in ea.items if i.batch_id}
    created, adopted = [], []
    for r in rules:
        if r['id'] in have:
            continue
        params = {'aids': aids, 'b': r['id']}
        sql = ("SELECT a.id, a.description, a.total_amount FROM assessments a "
               "LEFT JOIN enrollment_assessment_items i ON i.assessment_id = a.id "
               "WHERE a.student_id IN :aids AND a.batch_id = :b AND i.id IS NULL")
        if cutoff is not None:
            sql += " AND a.created_at >= :cut"
            params['cut'] = cutoff
        sql += " ORDER BY a.id LIMIT 1 FOR UPDATE"
        row = _q(sql, **params).mappings().first()
        if row:
            aid, desc, amount, was_adopted = row['id'], row['description'], money(row['total_amount']), True
            adopted.append(desc)
        else:
            amount = money(r['amount'])
            res = _q("INSERT INTO assessments (student_id, description, total_amount, amount_paid, balance, status, created_at, batch_id) "
                     "VALUES (:sid, :d, :t, 0, :t, 'unpaid', NOW(), :b)", sid=form.applicant_id, d=r['description'], t=amount, b=r['id'])
            aid, desc, was_adopted = res.lastrowid, r['description'], False
            created.append(desc)
        item = EnrollmentAssessmentItem(enrollment_assessment_id=ea.id, assessment_id=aid, batch_id=r['id'],
                                        description=desc, amount=amount, adopted=was_adopted)
        ea.items.append(item)
    db.session.flush()
    ea.total_assessment = sum((money(i.amount) for i in ea.items), Decimal('0.00'))
    matched = {r['id'] for r in rules}
    no_longer = [i.description for i in ea.items if i.batch_id and i.batch_id not in matched]
    report = {'created': created, 'adopted': adopted, 'rules_matched': len(rules), 'no_longer_matching': no_longer,
              'total_assessment': ea.total_assessment, 'first_generation': created_ea}
    _audit('generate_assessment' if created_ea else 'regenerate_assessment', actor, applicant_id=form.applicant_id,
           ea_id=ea.id, details=report)
    db.session.flush()
    report['down_payments_applied'] = apply_down_payments(actor, form.student_user_id, form.academic_term_id)
    return ea, report


def regenerate(form_id, actor):
    form = db.session.get(RegistrationForm, form_id)
    if form is None:
        raise FinanceError('Registration form not found.')
    # 2026-12: the official assessment exists only once the student is enrolled.
    from website.checkin.service import is_checked_in
    if not is_checked_in(form.student_user_id, form.academic_term_id):
        raise FinanceError(ASSESSMENT_NOT_GENERATED + ': the official assessment is generated when the student is '
                           'officially enrolled (checked in). Fees cannot be re-applied before that.')
    return generate_for_form(form, actor)


def pre_enrollment_locked_ids(applicant_id):
    """2026-12: before enrollment only ONE payment is taken for the enrolling term - the
    enrollment down payment. Charges that belong to the term the student is enrolling in
    (a provisional charge, or an item of an assessment generated before check-in by the old
    flow) cannot take a separate payment until the student is enrolled. Charges of EARLIER
    terms (previous balance) can always be paid.
    Returns (set of locked charge ids, term or None)."""
    app = _q("SELECT student_user_id, application_status FROM applicants WHERE applicant_id = :a",
             a=applicant_id).mappings().first()
    if not app or not app['student_user_id'] or app['application_status'] != 'Enrolling':
        return set(), None
    term = AcademicTerm.query.filter_by(is_active=True).first()
    if term is None:
        return set(), None
    from website.checkin.service import is_checked_in
    if is_checked_in(app['student_user_id'], term.id):
        return set(), None
    ea = EnrollmentAssessment.query.filter_by(student_user_id=app['student_user_id'], academic_term_id=term.id).first()
    ids = provisional_charge_ids(app['student_user_id'], term) if ea is None else {i.assessment_id for i in ea.items}
    return ids, term


def pre_enrollment_charge_block(applicant_id, assessment_id):
    """The refusal message when `assessment_id` is locked before enrollment, else None."""
    ids, term = pre_enrollment_locked_ids(applicant_id)
    if term is not None and int(assessment_id) in ids:
        return ('The student is not yet enrolled for %s %s. Before enrollment only the single enrollment down payment '
                'is accepted; record further payments on this term\'s fees after the student is officially enrolled.'
                % (term.year_name, term.semester))
    return None


def charge_term_labels(assessment_ids):
    """{charge id: 'YYYY-YYYY Nth Semester'} for charges linked to a term assessment."""
    if not assessment_ids:
        return {}
    return {r[0]: '%s %s' % (r[1] or '', r[2] or '') for r in _q(
        "SELECT i.assessment_id, t.year_name, t.semester FROM enrollment_assessment_items i "
        "JOIN enrollment_assessments e ON e.id = i.enrollment_assessment_id "
        "JOIN academic_terms t ON t.id = e.academic_term_id WHERE i.assessment_id IN :ids", ids=list(assessment_ids))}


# ---------------------------------------------------------------------------
# balances / statuses
# ---------------------------------------------------------------------------

def _term_key(term):
    sem = (term.semester or '').lower()
    s = 3 if 'summer' in sem else (2 if sem.startswith('2') else 1)
    return (term.year_name or '', s)


def payment_rows(applicant_ids):
    if not applicant_ids:
        return []
    return [dict(r) for r in _q("""
        SELECT p.id, p.student_id, p.assessment_id, p.amount_paid, p.payment_method, p.payment_date, p.receipt_number,
               p.remark, p.cashier_username, p.created_at,
               COALESCE(orig.payment_method, p.payment_method) AS category_method,
               (pr_in.id IS NOT NULL) AS is_reversal, (pr_out.id IS NOT NULL) AS is_reversed,
               pr_out.reason AS reversal_reason, pr_out.reversed_by AS reversed_by,
               pv.status AS verification, pv.verified_by, pv.verified_at,
               dp.academic_term_id AS dp_term_id, dp.status AS dp_status, dpa.description AS dp_applied_to,
               rv_out.revised_amount AS revised_to, rv_out.new_payment_id AS revised_by_payment,
               rv_in.original_payment_id AS revision_of, rv_in.previous_amount AS revision_previous_amount,
               rv_in.reason AS revision_reason, rv_in.revised_by AS revision_user, rv_in.revised_at AS revision_at,
               ch.description AS charge_description, pt.year_name AS term_year, pt.semester AS term_semester
        FROM payments p
        LEFT JOIN payment_reversals pr_in ON pr_in.reversal_payment_id = p.id
        LEFT JOIN payments orig ON orig.id = pr_in.payment_id
        LEFT JOIN payment_reversals pr_out ON pr_out.payment_id = p.id
        LEFT JOIN payment_verifications pv ON pv.payment_id = p.id
        LEFT JOIN down_payments dp ON dp.payment_id = COALESCE(pr_in.payment_id, p.id)
        LEFT JOIN assessments dpa ON dpa.id = dp.applied_assessment_id
        LEFT JOIN payment_revisions rv_out ON rv_out.original_payment_id = p.id
        LEFT JOIN payment_revisions rv_in ON rv_in.new_payment_id = p.id
        LEFT JOIN assessments ch ON ch.id = p.assessment_id
        LEFT JOIN enrollment_assessment_items ei ON ei.assessment_id = p.assessment_id
        LEFT JOIN enrollment_assessments ee ON ee.id = ei.enrollment_assessment_id
        LEFT JOIN academic_terms pt ON pt.id = COALESCE(ee.academic_term_id, dp.academic_term_id)
        WHERE p.student_id IN :aids
        ORDER BY p.payment_date, p.id
    """, aids=applicant_ids).mappings()]


ASSESSMENT_NOT_GENERATED = 'Assessment Not Yet Generated'


def _ea_cutoff(student_user_id, term, exclude_ea_id=None):
    """Charges created at/after this moment can belong to the term's enrollment: the
    later of the term's creation and the student's previous assessment."""
    sql = "SELECT MAX(generated_at) FROM enrollment_assessments WHERE student_user_id = :s"
    params = {'s': student_user_id}
    if exclude_ea_id:
        sql += " AND id <> :e"
        params['e'] = exclude_ea_id
    prev = _q(sql, **params).scalar()
    return max([d for d in (getattr(term, 'created_at', None), prev) if d is not None], default=None)


def provisional_charge_ids(student_user_id, term, aids=None):
    """2026-11 audit (2.3/2.6): charges put on the ledger for THIS enrollment before the
    official assessment exists (the legacy automatic fee step), i.e. charges not linked to
    any term assessment and created since the cutoff. The term assessment adopts them when
    the registration form is finalized; until then they are shown as provisional and the
    payments made on them count toward this term (not as an old-balance credit)."""
    if term is None:
        return set()
    aids = aids if aids is not None else _student_applicant_ids(student_user_id)
    if not aids:
        return set()
    sql = ("SELECT a.id FROM assessments a LEFT JOIN enrollment_assessment_items i ON i.assessment_id = a.id "
           "WHERE a.student_id IN :aids AND i.id IS NULL")
    params = {'aids': aids}
    cutoff = _ea_cutoff(student_user_id, term)
    if cutoff is not None:
        sql += " AND a.created_at >= :cut"
        params['cut'] = cutoff
    return {r[0] for r in _q(sql, **params)}


def split_balance(gross):
    """2026-12 fix: (remaining, unapplied_credit) from a signed balance.

    The remaining balance is never negative. When more was paid/credited than is owed,
    the excess is reported as an unapplied credit (advance payment) instead of a
    negative remaining balance. Pure; Decimal in, Decimals out."""
    gross = money(gross)
    return (gross, Decimal('0.00')) if gross >= 0 else (Decimal('0.00'), -gross)


def summary(student_user_id, term_id):
    """Balance and statuses of one student for one term (dict of Decimals).

    2026-12 fix (negative balance). Rules:
    * Before the official assessment exists, the term's held enrollment down payment is
      NOT deducted from anything: there is no tuition to deduct it from yet. It is reported
      separately in `held_down_payments` (and counts toward the enrollment payment policy
      via `enrollment_paid`). Before this fix it was subtracted from 0 and produced a
      negative "Remaining Balance" (e.g. -P2,000.00 for a P2,000 down payment).
    * A credit on earlier charges (overpayment, unlinked legacy payment) is never netted
      against this term: `previous_balance` is only what is still OWED (>= 0); the credit is
      part of `unapplied_credit`.
    * `remaining` is never negative; any excess is `unapplied_credit`.
    """
    term = db.session.get(AcademicTerm, term_id)
    aids = _student_applicant_ids(student_user_id)
    ea = EnrollmentAssessment.query.filter_by(student_user_id=student_user_id, academic_term_id=term_id).first()
    current = {i.assessment_id for i in ea.items} if ea else set()
    # charges of LATER terms are not "previous" when looking at an older term
    later = set()
    newest = True
    if term is not None:
        for other in EnrollmentAssessment.query.filter(EnrollmentAssessment.student_user_id == student_user_id,
                                                       EnrollmentAssessment.academic_term_id != term_id).all():
            if _term_key(db.session.get(AcademicTerm, other.academic_term_id)) > _term_key(term):
                later |= {i.assessment_id for i in other.items}
                newest = False
    # Before the official assessment exists, charges already made for this enrollment are
    # provisional: never an unexplained "previous balance", and payments on them count here.
    provisional = provisional_charge_ids(student_user_id, term, aids) if (ea is None and newest) else set()
    charges = {r[0]: money(r[1]) for r in _q("SELECT id, total_amount FROM assessments WHERE student_id IN :aids", aids=aids)} if aids else {}
    total = sum((v for k, v in charges.items() if k in current), Decimal('0.00'))
    provisional_total = sum((v for k, v in charges.items() if k in provisional), Decimal('0.00'))
    prev_charges = sum((v for k, v in charges.items() if k not in current and k not in later and k not in provisional),
                       Decimal('0.00'))
    discounts = payments = prev_credits = verified_paid = Decimal('0.00')
    unverified = verified = 0
    latest = None
    rows = payment_rows(aids)
    held = Decimal('0.00')
    other_term_held = Decimal('0.00')
    for p in rows:
        amt = money(p['amount_paid'])
        aid = p['assessment_id']
        if aid in later:
            continue
        down_payment_here = aid is None and p['dp_term_id'] is not None
        if down_payment_here and p['dp_term_id'] != term_id:
            # a down payment of another term that was never applied: it is NOT moved to
            # this term. If that term is an earlier one, the money is reported as an
            # unapplied credit so it is not silently lost from view.
            other = db.session.get(AcademicTerm, p['dp_term_id'])
            if term is not None and other is not None and _term_key(other) < _term_key(term) and not p['is_reversed']:
                other_term_held += amt if not p['is_reversal'] else Decimal('0.00')
            continue
        if down_payment_here:
            held += amt
        if aid in current or aid in provisional or down_payment_here:
            if p['category_method'] in CREDIT_METHODS:
                discounts += amt
            else:
                if not (down_payment_here and ea is None):
                    payments += amt          # a held down payment is deducted only once an assessment exists
                if amt > 0 and not p['is_reversed']:
                    if p['verification'] == 'verified':
                        verified += 1
                        verified_paid += amt
                    else:
                        unverified += 1
                    if latest is None or (p['payment_date'], p['id']) > (latest['payment_date'], latest['id']):
                        latest = p
        else:
            prev_credits += amt
    # a reversed payment and its contra entry cancel out in `payments`; the verified figure
    # only ever counts payments that were not reversed
    previous, previous_credit = split_balance(prev_charges - prev_credits)
    held_pending = held if ea is None else Decimal('0.00')      # shown apart, not deducted
    remaining, excess = split_balance(total + provisional_total + previous - discounts - payments)
    unapplied_credit = excess + previous_credit + other_term_held
    if ea is None:
        pay_status = ASSESSMENT_NOT_GENERATED
    elif remaining <= 0 and total > 0:
        pay_status = 'Fully Paid'
    elif payments + discounts > 0:
        pay_status = 'Partially Paid'
    elif total == 0:
        pay_status = 'No Fees Assessed'
    else:
        pay_status = 'Unpaid'
    ver_status = 'For Verification' if unverified else ('Payment Verified' if verified else None)
    return {
        'assessment': ea, 'total_assessment': total, 'previous_balance': previous, 'discounts': discounts,
        'payments': payments, 'remaining': remaining, 'payment_status': pay_status,
        'verification_status': ver_status, 'unverified_count': unverified, 'verified_count': verified,
        'verified_payments': verified_paid, 'latest_payment': latest, 'term': term,
        'held_down_payments': held_pending, 'provisional_charges': provisional_total,
        'assessment_generated': ea is not None,
        # 2026-12: never-negative balance and where the excess went
        'unapplied_credit': unapplied_credit, 'previous_credit': previous_credit,
        'other_term_held_down_payments': other_term_held,
        # what counts for the enrollment payment policy: payments toward this term,
        # including the held down payment (which is not yet deducted from anything)
        'enrollment_paid': payments + held_pending,
    }


def check_policy(student_user_id, term_id, s=None):
    """Does the student meet the configured enrollment payment policy?
    Returns (satisfied: bool, explanation: str)."""
    s = s or summary(student_user_id, term_id)
    pol = get_policy()
    if pol['mode'] == 'clearance':
        # Accounting's explicit decision; it does not depend on a generated assessment.
        row = _q("SELECT is_approved_by_accounting FROM student_enrollment_records WHERE student_user_id = :s AND academic_term_id = :t",
                 s=student_user_id, t=term_id).fetchone()
        ok = bool(row and row[0])
        return ok, ('Accounting has cleared the student.' if ok else 'Waiting for accounting clearance.')
    if s['assessment'] is None and pol['mode'] == 'full':
        return False, (ASSESSMENT_NOT_GENERATED + ': the official assessment is generated at enrollment, so the '
                       '"Full payment" policy cannot be met before it. Accounting should switch the enrollment '
                       'payment policy to "Minimum down payment".')
    counted = s['verified_payments'] if pol['require_verification'] else s.get('enrollment_paid', s['payments'])
    note = ' (verified payments only)' if pol['require_verification'] else ''
    if pol['mode'] == 'full':
        left = max(s['total_assessment'] + s['previous_balance'] - s['discounts'] - counted, money(0))
        return left <= 0, (f'Fully paid{note}.' if left <= 0 else f'{peso(left)} still to pay{note}.')
    if pol['mode'] == 'partial':
        return counted > 0, (f'Payment received{note}.' if counted > 0 else f'No payment yet{note}.')
    minimum = pol['min_down_payment']
    if minimum is None:
        return False, 'The minimum down payment is not configured.'
    ok = counted + s['discounts'] >= minimum
    return ok, (f'{peso(counted + s["discounts"])} paid of the {peso(minimum)} down payment{note}.')


def enrollment_requirement(student_user_id, term_id, s=None):
    """What the student still has to do at Accounting/Cashier before the Registrar can
    check them in, in plain words (for the cashier's page and the student's dashboard).

    Returns {'mode', 'ok', 'why', 'required' (Decimal or None), 'paid', 'still_to_pay' (Decimal or None),
             'message' (for the student)}."""
    s = s or summary(student_user_id, term_id)
    pol = get_policy()
    ok, why = check_policy(student_user_id, term_id, s)
    counted = s['verified_payments'] if pol['require_verification'] else s.get('enrollment_paid', s['payments'])
    paid = counted + s['discounts']
    required = still = None
    if pol['mode'] == 'minimum' and pol['min_down_payment'] is not None:
        required = pol['min_down_payment']
        still = max(required - paid, money(0))
        msg = ('Down payment of %s is complete.' % peso(required) if ok else
               'Pay at least %s at the Cashier before you can be enrolled (still to pay: %s).' % (peso(required), peso(still)))
    elif pol['mode'] == 'full':
        if s['assessment'] is not None:
            required = s['total_assessment'] + s['previous_balance'] - s['discounts']
            still = max(required - counted, money(0))
        msg = ('Your assessment is fully paid.' if ok else
               ('Pay your full assessment at the Cashier before you can be enrolled (still to pay: %s).' % peso(still)
                if still is not None else ASSESSMENT_NOT_GENERATED + '. Your assessment is prepared when the Registrar '
                                          'finalizes your registration form.'))
    elif pol['mode'] == 'partial':
        msg = ('Your payment has been received.' if ok else
               'Make a payment toward your assessment at the Cashier before you can be enrolled.')
    else:
        msg = 'Accounting has cleared your account.' if ok else 'Accounting must clear your account before you can be enrolled.'
    if pol['require_verification'] and not ok and s['unverified_count']:
        msg += ' Payments are counted once Accounting has verified them.'
    return {'mode': pol['mode'], 'label': pol['label'], 'ok': ok, 'why': why, 'required': required,
            'paid': paid, 'still_to_pay': still, 'message': msg, 'verified_only': pol['require_verification']}


# ---------------------------------------------------------------------------
# payments
# ---------------------------------------------------------------------------

def new_submission_token():
    return secrets.token_hex(16)


def resync_assessment(assessment_id):
    """amount_paid / balance / status recomputed from the payment rows."""
    row = _q("SELECT a.total_amount, COALESCE(SUM(p.amount_paid), 0) FROM assessments a "
             "LEFT JOIN payments p ON p.assessment_id = a.id WHERE a.id = :a GROUP BY a.id, a.total_amount", a=assessment_id).fetchone()
    if not row:
        return
    total, paid = money(row[0]), money(row[1])
    balance = max(Decimal('0.00'), total - paid)
    status = 'paid' if paid >= total and total > 0 else ('partial' if paid > 0 else 'unpaid')
    _q("UPDATE assessments SET amount_paid = :p, balance = :b, status = :s WHERE id = :a", p=paid, b=balance, s=status, a=assessment_id)


def _payment_input(actor, amount, payment_date, method, receipt_number, token):
    """Checks shared by every way of taking money. Returns (duplicate_payment_id or None, amt, date, receipt)."""
    if not token or not re.fullmatch(r'[0-9a-f]{32}', str(token)):
        raise FinanceError('This payment form has expired. Reload the page and enter the payment again.')
    try:
        with db.session.begin_nested():
            db.session.add(PaymentSubmission(token=token, submitted_by=actor.name, created_at=datetime.now()))
            db.session.flush()
    except IntegrityError:
        prior = db.session.get(PaymentSubmission, token)
        return ('dup', prior.payment_id if prior else None), None, None, None
    amt = money(amount)
    if amt <= 0:
        raise FinanceError('Payment amount must be greater than zero.')
    try:
        pdate = datetime.strptime(str(payment_date), '%Y-%m-%d').date()
    except ValueError:
        raise FinanceError('Enter a valid payment date.')
    if pdate > date.today():
        raise FinanceError('The payment date cannot be in the future.')
    if method not in PAYMENT_METHODS:
        raise FinanceError('Choose a valid payment method.')
    receipt_number = (receipt_number or '').strip() or None
    if receipt_number:
        if len(receipt_number) > 50:
            raise FinanceError('Official receipt number is too long.')
        dup = _q("SELECT id FROM payments WHERE receipt_number = :r", r=receipt_number).fetchone()
        if dup:
            raise FinanceError(f'Official receipt no. {receipt_number} is already used by payment #{dup[0]}.')
    return None, amt, pdate, receipt_number


def record_payment(actor, applicant_id, assessment_id, amount, payment_date, method, remark=None, receipt_number=None, token=None):
    """Returns (payment_id, duplicate: bool)."""
    dup, amt, pdate, receipt_number = _payment_input(actor, amount, payment_date, method, receipt_number, token)
    if dup:
        return dup[1], True
    a = _q("SELECT id, description, total_amount FROM assessments WHERE id = :a AND student_id = :s FOR UPDATE",
           a=assessment_id, s=applicant_id).mappings().first()
    if not a:
        raise FinanceError('Invalid assessment selected for this student.')
    blocked = pre_enrollment_charge_block(applicant_id, assessment_id)
    if blocked:
        raise FinanceError(blocked)
    paid = money(_q("SELECT COALESCE(SUM(amount_paid), 0) FROM payments WHERE assessment_id = :a", a=assessment_id).scalar())
    remaining = money(a['total_amount']) - paid
    if remaining <= 0:
        raise FinanceError(f"'{a['description']}' is already fully paid.")
    if amt > remaining:
        raise FinanceError(f"Payment of {peso(amt)} exceeds the remaining balance of {peso(remaining)} for '{a['description']}'.")
    res = _q("INSERT INTO payments (student_id, assessment_id, amount_paid, payment_date, payment_method, remark, receipt_number, cashier_username) "
             "VALUES (:s, :a, :amt, :d, :m, :r, :o, :c)", s=applicant_id, a=assessment_id, amt=amt, d=pdate, m=method,
             r=(remark or '')[:100] or None, o=receipt_number, c=actor.name)
    pid = res.lastrowid
    db.session.get(PaymentSubmission, token).payment_id = pid
    resync_assessment(assessment_id)
    _audit('record_payment', actor, applicant_id=applicant_id, payment_id=pid,
           details={'assessment': a['description'], 'amount': amt, 'method': method, 'receipt_number': receipt_number})
    return pid, False


def _payment(payment_id, lock=True):
    sql = "SELECT * FROM payments WHERE id = :p" + (" FOR UPDATE" if lock else "")
    p = _q(sql, p=payment_id).mappings().first()
    if not p:
        raise FinanceError('Payment not found.')
    return dict(p)


def verify_payment(actor, payment_id, notes=None):
    if actor.role != 'accounting':
        raise FinanceError('Only accounting personnel can verify payments.')
    p = _payment(payment_id)
    if money(p['amount_paid']) <= 0 or _q("SELECT 1 FROM payment_reversals WHERE reversal_payment_id = :p", p=payment_id).fetchone():
        raise FinanceError('A reversal entry is not a payment to verify.')
    if p['payment_method'] in CREDIT_METHODS:
        raise FinanceError('Discounts and vouchers are credits, not payments to verify.')
    if _q("SELECT 1 FROM payment_reversals WHERE payment_id = :p", p=payment_id).fetchone():
        raise FinanceError('This payment was reversed.')
    if db.session.query(PaymentVerification).filter_by(payment_id=payment_id).first():
        raise FinanceError('This payment is already verified.')
    if (p['cashier_username'] or '') == actor.name:
        raise FinanceError('You recorded this payment; another accounting staff member must verify it.')
    db.session.add(PaymentVerification(payment_id=payment_id, status='verified', verified_by=actor.name,
                                       verified_role=actor.role, verified_at=datetime.now(), notes=(notes or '').strip()[:255] or None))
    _audit('verify_payment', actor, applicant_id=p['student_id'], payment_id=payment_id,
           details={'amount': p['amount_paid'], 'receipt_number': p['receipt_number'], 'notes': notes})


def reverse_payment(actor, payment_id, reason):
    reason = (reason or '').strip()
    if not reason:
        raise FinanceError('Give the reason for the reversal.')
    p = _payment(payment_id)
    if money(p['amount_paid']) <= 0 or _q("SELECT 1 FROM payment_reversals WHERE reversal_payment_id = :p", p=payment_id).fetchone():
        raise FinanceError('A reversal entry cannot be reversed.')
    if _q("SELECT 1 FROM payment_reversals WHERE payment_id = :p", p=payment_id).fetchone():
        raise FinanceError('This payment was already reversed.')
    if p['payment_method'] in CREDIT_METHODS:
        raise FinanceError('Discounts and vouchers are removed from Discount Management / Return Voucher, not reversed here.')
    verified = db.session.query(PaymentVerification).filter_by(payment_id=payment_id).first()
    if actor.role == 'cashier':
        recorded_today = p['created_at'] is not None and p['created_at'].date() == date.today()
        if verified or (p['cashier_username'] or '') != actor.name or not recorded_today:
            raise FinanceError('A cashier can only reverse their own unverified payment on the day it was recorded. '
                               'Ask accounting to process this correction.')
    elif actor.role != 'accounting':
        raise FinanceError('Only cashier or accounting personnel can reverse payments.')
    amt = money(p['amount_paid'])
    res = _q("INSERT INTO payments (student_id, assessment_id, amount_paid, payment_date, payment_method, remark, receipt_number, cashier_username) "
             "VALUES (:s, :a, :amt, :d, 'Reversal', :r, NULL, :c)", s=p['student_id'], a=p['assessment_id'], amt=-amt,
             d=date.today(), r=f"Reversal of #{payment_id}"[:100], c=actor.name)
    rid = res.lastrowid
    db.session.add(PaymentReversal(payment_id=payment_id, reversal_payment_id=rid, reason=reason[:255], reversed_by=actor.name,
                                   reversed_role=actor.role, reversed_at=datetime.now()))
    if p['assessment_id']:
        resync_assessment(p['assessment_id'])
    dp = DownPayment.query.filter_by(payment_id=payment_id).first()
    if dp is not None and dp.status == 'held':
        dp.status = 'reversed'
    if dp is not None:
        # the down payment no longer counts: a new one may be taken for the term
        _q("DELETE FROM down_payment_guards WHERE payment_id = :p", p=payment_id)
    _audit('reverse_payment', actor, applicant_id=p['student_id'], payment_id=payment_id,
           details={'amount': amt, 'reversal_payment_id': rid, 'reason': reason, 'was_verified': bool(verified)})
    return rid


def revise_payment(actor, payment_id, new_amount, reason, token=None, receipt_number=None):
    """2026-11 audit (2.2): correct the amount of a recorded payment WITHOUT editing it.

    In one transaction: the original payment is reversed (contra entry, both kept), the
    corrected amount is recorded as a new payment on the same charge (or as the same
    enrollment down payment), and a payment_revisions row records the previous amount,
    revised amount, reason, user and time. Collections therefore count the corrected
    amount once and never subtract the original twice. Returns the new payment id."""
    reason = (reason or '').strip()
    if not reason:
        raise FinanceError('Give the reason for the revision.')
    p = _payment(payment_id)
    if db.session.query(PaymentRevision).filter_by(original_payment_id=payment_id).first():
        raise FinanceError('This payment was already revised; revise the corrected payment instead.')
    new_amt = money(new_amount)
    old_amt = money(p['amount_paid'])
    if new_amt <= 0:
        raise FinanceError('The revised amount must be greater than zero. To cancel a payment, reverse it.')
    if new_amt == old_amt:
        raise FinanceError('The revised amount is the same as the recorded amount.')
    if p['payment_method'] not in PAYMENT_METHODS:
        raise FinanceError('Only cash, GCash, bank transfer and check payments can be revised.')
    dp = DownPayment.query.filter_by(payment_id=payment_id).first()
    rid = reverse_payment(actor, payment_id, 'Revision: ' + reason)      # permission + state checks happen here
    db.session.flush()
    pdate = p['payment_date'].strftime('%Y-%m-%d') if hasattr(p['payment_date'], 'strftime') else str(p['payment_date'])
    if pdate > date.today().strftime('%Y-%m-%d'):
        pdate = date.today().strftime('%Y-%m-%d')
    token = token or new_submission_token()
    remark = 'Revision of #%s' % payment_id
    if dp is not None and (p['assessment_id'] is None or dp.status == 'applied'):
        # a down payment stays a down payment of the same term
        if dp.status == 'applied':
            # its money sits on a charge now: put the corrected amount on that same charge
            new_id, _ = record_payment(actor, p['student_id'], p['assessment_id'], new_amt, pdate, p['payment_method'],
                                       remark, receipt_number, token)
        else:
            new_id, _ = record_down_payment(actor, p['student_id'], dp.academic_term_id, new_amt, pdate, p['payment_method'],
                                            remark, receipt_number, token)
    elif p['assessment_id']:
        new_id, _ = record_payment(actor, p['student_id'], p['assessment_id'], new_amt, pdate, p['payment_method'],
                                   remark, receipt_number, token)
    else:
        raise FinanceError('This payment is not linked to a charge or a down payment and cannot be revised here.')
    db.session.add(PaymentRevision(original_payment_id=payment_id, reversal_payment_id=rid, new_payment_id=new_id,
                                   previous_amount=old_amt, revised_amount=new_amt, reason=reason[:255],
                                   revised_by=actor.name, revised_role=actor.role, revised_at=datetime.now()))
    db.session.flush()
    _audit('revise_payment', actor, applicant_id=p['student_id'], payment_id=payment_id,
           details={'previous_amount': old_amt, 'revised_amount': new_amt, 'reason': reason,
                    'reversal_payment_id': rid, 'new_payment_id': new_id})
    return new_id


# ---------------------------------------------------------------------------
# collections (dashboards, reports, statements)
# ---------------------------------------------------------------------------

# A payment is a COLLECTION when it is money actually received and still valid:
# positive, not a discount/voucher credit, not a reversal contra entry, and not itself
# reversed. Summing these can never go negative and never subtracts a payment twice.
VALID_COLLECTION_WHERE = (
    "p.amount_paid > 0 AND COALESCE(p.payment_method, '') NOT IN ('Discount', 'Voucher', 'Reversal') "
    "AND NOT EXISTS (SELECT 1 FROM payment_reversals rv WHERE rv.payment_id = p.id) "
    "AND NOT EXISTS (SELECT 1 FROM payment_reversals rc WHERE rc.reversal_payment_id = p.id)")


def collection_totals(date_from=None, date_to=None, cashier=None):
    """{'total', 'verified', 'unverified', 'count', 'reversed_count', 'reversed_amount'} for the period
    (payment_date between the two dates, inclusive)."""
    where, params = ["1=1"], {}
    if date_from:
        where.append("DATE(p.payment_date) >= :df")
        params['df'] = date_from
    if date_to:
        where.append("DATE(p.payment_date) <= :dt")
        params['dt'] = date_to
    if cashier:
        where.append("p.cashier_username = :c")
        params['c'] = cashier
    base = " AND ".join(where)
    row = _q(f"""SELECT COUNT(*) AS n, COALESCE(SUM(p.amount_paid), 0) AS total,
                        COALESCE(SUM(CASE WHEN pv.status = 'verified' THEN p.amount_paid ELSE 0 END), 0) AS verified
                 FROM payments p LEFT JOIN payment_verifications pv ON pv.payment_id = p.id
                 WHERE {base} AND {VALID_COLLECTION_WHERE}""", **params).mappings().first()
    rev = _q(f"""SELECT COUNT(*) AS n, COALESCE(SUM(p.amount_paid), 0) AS total FROM payments p
                 JOIN payment_reversals r ON r.payment_id = p.id WHERE {base}""", **params).mappings().first()
    total, verified = money(row['total']), money(row['verified'])
    return {'total': total, 'verified': verified, 'unverified': total - verified, 'count': int(row['n'] or 0),
            'reversed_count': int(rev['n'] or 0), 'reversed_amount': money(rev['total'])}


# ---------------------------------------------------------------------------
# enrollment down payments
# ---------------------------------------------------------------------------

DOWN_PAYMENT_REMARK = 'Enrollment down payment'


def record_down_payment(actor, applicant_id, term_id, amount, payment_date, method, remark=None, receipt_number=None, token=None):
    """Money taken before enrollment, before the term's fees exist. Counts toward the
    payment policy at once; applied to the Tuition Fee when that charge exists.
    Returns (payment_id, duplicate: bool)."""
    if actor.role not in ('cashier', 'accounting'):
        raise FinanceError('Only cashier or accounting personnel can take payments.')
    dup, amt, pdate, receipt_number = _payment_input(actor, amount, payment_date, method, receipt_number, token)
    if dup:
        return dup[1], True
    term = db.session.get(AcademicTerm, int(term_id)) if term_id else None
    if term is None:
        raise FinanceError('There is no active academic term for a down payment.')
    app = _q("SELECT applicant_id, student_user_id FROM applicants WHERE applicant_id = :a FOR UPDATE", a=applicant_id).mappings().first()
    if not app or not app['student_user_id']:
        raise FinanceError('This student has no student account; a down payment cannot be linked to them.')
    from website.checkin.service import is_checked_in
    if is_checked_in(app['student_user_id'], term.id):
        raise FinanceError('The student is already enrolled for this term: pay against the fees instead.')
    existing = valid_down_payment(app['student_user_id'], term.id)
    if existing is not None:
        # 2026-11 audit (2.1): one valid enrollment down payment per student and term. A
        # refreshed/re-submitted page, or a second click after the down payment was moved
        # to the Tuition Fee, must not take (and later apply) the money twice.
        where = ('already deducted from %s' % existing['applied_to']) if existing['status'] == 'applied' else 'held for this term'
        raise FinanceError('An enrollment down payment of %s (payment #%s, %s) is already recorded for %s %s. '
                           'Record any further payment against the student\'s charges instead.'
                           % (peso(existing['amount']), existing['payment_id'], where, term.year_name, term.semester))
    # Round 3: the enrollment down payment may not exceed the Tuition Fee it is deducted from.
    check_down_payment_amount(amt, *tuition_ceiling(app['student_user_id'], applicant_id, term))
    note = (remark or '').strip()
    res = _q("INSERT INTO payments (student_id, assessment_id, amount_paid, payment_date, payment_method, remark, receipt_number, cashier_username) "
             "VALUES (:s, NULL, :amt, :d, :m, :r, :o, :c)", s=applicant_id, amt=amt, d=pdate, m=method,
             r=(DOWN_PAYMENT_REMARK + (' - ' + note if note else ''))[:100], o=receipt_number, c=actor.name)
    pid = res.lastrowid
    db.session.get(PaymentSubmission, token).payment_id = pid
    db.session.add(DownPayment(payment_id=pid, student_user_id=app['student_user_id'], applicant_id=applicant_id,
                               academic_term_id=term.id, amount=amt, status='held', created_by=actor.name,
                               created_at=datetime.now()))
    try:
        with db.session.begin_nested():
            # database-level safeguard: a concurrent second request fails on the primary key
            db.session.add(DownPaymentGuard(student_user_id=app['student_user_id'], academic_term_id=term.id,
                                            payment_id=pid, created_at=datetime.now()))
            db.session.flush()
    except IntegrityError:
        raise FinanceError('An enrollment down payment is already recorded for this student and term.')
    db.session.flush()
    _audit('record_down_payment', actor, applicant_id=applicant_id, payment_id=pid,
           details={'term': '%s %s' % (term.year_name, term.semester), 'amount': amt, 'method': method,
                    'receipt_number': receipt_number})
    apply_down_payments(actor, app['student_user_id'], term.id)       # at once if the tuition fee already exists
    return pid, False


def is_tuition(description):
    return 'tuition' in (description or '').lower()


def tuition_ceiling(student_user_id, applicant_id, term):
    """Round 3: the most an enrollment down payment may be - the term's Tuition Fee.

    Returns (amount or None, where it came from):
    * the term assessment exists: what is still unpaid on its Tuition Fee charge(s);
    * not yet: the Tuition Fee rule(s) of Accounting that match the registration form
      (or, before there is one, the student's program / year level / semester / residency).
    None means no Tuition Fee is set up for this student, so no ceiling can be checked."""
    ea = EnrollmentAssessment.query.filter_by(student_user_id=student_user_id, academic_term_id=term.id).first()
    if ea is not None:
        ids = [i.assessment_id for i in ea.items if is_tuition(i.description)]
        if ids:
            total = money(_q("SELECT COALESCE(SUM(total_amount), 0) FROM assessments WHERE id IN :ids", ids=ids).scalar())
            paid = money(_q("SELECT COALESCE(SUM(amount_paid), 0) FROM payments WHERE assessment_id IN :ids", ids=ids).scalar())
            return max(total - paid, money(0)), 'assessment'
    form = RegistrationForm.query.filter_by(student_user_id=student_user_id, academic_term_id=term.id).first()
    if form is not None:
        rules = matching_fee_rules(form)
    else:
        from website.models import Applicant
        from website.sections.year_rules import year_number
        app = db.session.get(Applicant, applicant_id)
        if app is None:
            return None, None
        rules = fee_rules_for(term.semester, app.program_choice, YEAR_LABELS.get(year_number(app.enrollment_year_level)),
                              residency_of(app) == 'resident', academic_year=term.year_name)
    tuition = sum((money(r['amount']) for r in rules if is_tuition(r['description'])), Decimal('0.00'))
    return (tuition, 'fee rules') if tuition > 0 else (None, None)


def check_down_payment_amount(amount, ceiling, source=None):
    """Raise FinanceError unless 0 < amount <= the Tuition Fee ceiling (pure)."""
    amt = money(amount)
    if amt <= 0:
        raise FinanceError('Payment amount must be greater than zero.')
    if ceiling is None:
        raise FinanceError('No Tuition Fee is set up for this student\'s program, year level and semester, so the '
                           'down payment cannot be checked against it. Accounting must add the Tuition Fee in '
                           'Assessments first.')
    if amt > money(ceiling):
        raise FinanceError('The enrollment down payment of %s exceeds the %s of %s. Enter at most %s.'
                           % (peso(amt), 'unpaid Tuition Fee' if source == 'assessment' else 'Tuition Fee',
                              peso(ceiling), peso(ceiling)))
    return amt


def valid_down_payment(student_user_id, term_id):
    """The enrollment down payment of the term that still counts (not reversed), or None.
    Returns {'payment_id', 'amount', 'status', 'applied_to'}."""
    row = _q("""SELECT d.payment_id, d.amount, d.status, a.description AS applied_to
                FROM down_payments d
                LEFT JOIN payment_reversals r ON r.payment_id = d.payment_id
                LEFT JOIN assessments a ON a.id = d.applied_assessment_id
                WHERE d.student_user_id = :s AND d.academic_term_id = :t AND d.status <> 'reversed' AND r.id IS NULL
                ORDER BY d.id LIMIT 1""", s=student_user_id, t=term_id).mappings().first()
    return dict(row) if row else None


def held_down_payments(student_user_id, term_id):
    """Down payments of the term still waiting for the tuition fee (reversed ones excluded)."""
    rows = DownPayment.query.filter_by(student_user_id=student_user_id, academic_term_id=term_id, status='held') \
        .order_by(DownPayment.id).all()
    return [d for d in rows if not _q("SELECT 1 FROM payment_reversals WHERE payment_id = :p", p=d.payment_id).fetchone()]


def _tuition_targets(ea):
    """Charges of the term assessment in the order a down payment goes to them:
    the Tuition Fee first, then the other charges, largest first."""
    out = []
    for item in ea.items:
        row = _q("SELECT a.id, a.description, a.total_amount, COALESCE(SUM(p.amount_paid), 0) AS paid FROM assessments a "
                 "LEFT JOIN payments p ON p.assessment_id = a.id WHERE a.id = :a GROUP BY a.id, a.description, a.total_amount FOR UPDATE",
                 a=item.assessment_id).mappings().first()
        if row:
            out.append({'id': row['id'], 'description': row['description'],
                        'remaining': money(row['total_amount']) - money(row['paid'])})
    return sorted(out, key=lambda c: ('tuition' not in (c['description'] or '').lower(), -c['remaining']))


def apply_down_payments(actor, student_user_id, term_id):
    """Put every held down payment of the term on the Tuition Fee (or, if it does not fit
    there, on another charge of the term that can take it whole). The payment keeps its
    amount, receipt and verification; only the charge it belongs to is filled in.
    Returns [(amount, charge description)] applied; a payment that fits nowhere stays held
    (it still counts as a credit in the term balance)."""
    ea = EnrollmentAssessment.query.filter_by(student_user_id=student_user_id, academic_term_id=term_id).first()
    if ea is None:
        return []
    applied = []
    for dp in held_down_payments(student_user_id, term_id):
        amt = money(dp.amount)
        target = next((c for c in _tuition_targets(ea) if c['remaining'] >= amt), None)
        if target is None:
            continue
        n = _q("UPDATE payments SET assessment_id = :a WHERE id = :p AND assessment_id IS NULL", a=target['id'], p=dp.payment_id).rowcount
        if not n:
            continue
        dp.status, dp.applied_assessment_id, dp.applied_by, dp.applied_at = 'applied', target['id'], actor.name, datetime.now()
        resync_assessment(target['id'])
        _audit('apply_down_payment', actor, applicant_id=dp.applicant_id, payment_id=dp.payment_id,
               details={'amount': amt, 'charge': target['description'], 'assessment_id': target['id']})
        applied.append((amt, target['description']))
    db.session.flush()
    return applied


# ---------------------------------------------------------------------------
# fee descriptions (dropdown of the batch assessment form)
# ---------------------------------------------------------------------------

def fee_descriptions(include_hidden=False):
    q = FeeDescription.query
    if not include_hidden:
        q = q.filter_by(is_active=True)
    return q.order_by(FeeDescription.name).all()


def add_fee_description(actor, name):
    """Accounting adds a name to the dropdown. A hidden name with the same spelling is shown again."""
    if actor.role != 'accounting':
        raise FinanceError('Only accounting can add fee descriptions.')
    name = ' '.join((name or '').split())
    if not name:
        raise FinanceError('Enter the fee description.')
    if len(name) > 150:
        raise FinanceError('The fee description is too long (150 characters at most).')
    existing = FeeDescription.query.filter(db.func.lower(FeeDescription.name) == name.lower()).first()
    if existing is not None:
        if existing.is_active:
            raise FinanceError(f'"{existing.name}" is already in the list.')
        existing.is_active, existing.updated_by, existing.updated_at = True, actor.name, datetime.now()
        _audit('fee_description_show', actor, details={'name': existing.name})
        return existing, False
    fd = FeeDescription(name=name, is_active=True, created_by=actor.name, created_at=datetime.now())
    db.session.add(fd)
    db.session.flush()
    _audit('fee_description_add', actor, details={'name': name})
    return fd, True


def set_fee_description_active(actor, fee_description_id, active):
    if actor.role != 'accounting':
        raise FinanceError('Only accounting can change fee descriptions.')
    fd = db.session.get(FeeDescription, int(fee_description_id))
    if fd is None:
        raise FinanceError('Fee description not found.')
    fd.is_active, fd.updated_by, fd.updated_at = bool(active), actor.name, datetime.now()
    _audit('fee_description_show' if active else 'fee_description_hide', actor, details={'name': fd.name})
    return fd


def check_fee_description(name, current=None):
    """The description chosen on the batch form must come from the list (or stay the
    rule's current one when editing). Returns the stored spelling."""
    name = ' '.join((name or '').split())
    if current is not None and name == ' '.join(current.split()):
        return current
    fd = FeeDescription.query.filter(db.func.lower(FeeDescription.name) == name.lower(),
                                     FeeDescription.is_active.is_(True)).first()
    if fd is None:
        raise FinanceError('Choose the fee description from the list. Accounting can add new descriptions.')
    return fd.name


def last_reversible_payment(applicant_id):
    row = _q("""SELECT p.id FROM payments p
                LEFT JOIN payment_reversals r1 ON r1.payment_id = p.id
                LEFT JOIN payment_reversals r2 ON r2.reversal_payment_id = p.id
                WHERE p.student_id = :s AND p.amount_paid > 0 AND r1.id IS NULL AND r2.id IS NULL
                  AND p.payment_method NOT IN ('Discount', 'Voucher')
                ORDER BY p.id DESC LIMIT 1""", s=applicant_id).fetchone()
    return row[0] if row else None


# ---------------------------------------------------------------------------
# 2026-12: Accounting fee management (fee rules = batch_assessments_log) and
# authorized adjustments of charges in an official assessment
# ---------------------------------------------------------------------------

FEE_SCOPES = ('All', 'garciano', 'non_garciano')
FEE_SEMESTERS = ('All', '1st Semester', '2nd Semester', 'Summer')
FEE_ROLES = ('accounting',)


def _require_accounting(actor, what='manage fees'):
    if actor.role not in FEE_ROLES:
        raise FinanceError('Only accounting personnel can %s.' % what)


def _all(value):
    value = ' '.join(str(value or '').split())
    return value or 'All'


def fee_rule_input(data, current_description=None):
    """Validate a fee rule from a form (dict). Returns the normalised values. Pure except
    for the fee-description lookup."""
    desc = check_fee_description(data.get('description'), current=current_description)
    amount = money(data.get('amount') if data.get('amount') not in (None, '') else data.get('total_amount'))
    if amount <= 0:
        raise FinanceError('The fee amount must be greater than zero.')
    if amount > Decimal('99999999.99'):
        raise FinanceError('The fee amount is too large.')
    ay = _all(data.get('academic_year') or data.get('target_year'))
    if ay != 'All' and not re.fullmatch(r'\d{4}-\d{4}', ay):
        raise FinanceError('The academic year must look like 2026-2027 (or All).')
    sem = _all(data.get('semester'))
    if sem not in FEE_SEMESTERS:
        raise FinanceError('Choose a valid semester.')
    scope = _all(data.get('scope'))
    if scope not in FEE_SCOPES:
        raise FinanceError('Choose a valid scope.')
    return {'description': desc, 'amount': amount, 'target_year': ay, 'semester': sem,
            'course': _all(data.get('course')), 'year_level': _all(data.get('year_level')), 'scope': scope}


def _duplicate_rule(v, exclude_id=None):
    sql = ("SELECT id FROM batch_assessments_log WHERE COALESCE(is_active, 1) = 1 AND LOWER(TRIM(description)) = LOWER(:d) "
           "AND COALESCE(NULLIF(target_year, ''), 'All') = :y AND COALESCE(NULLIF(semester, ''), 'All') = :s "
           "AND COALESCE(NULLIF(course, ''), 'All') = :c AND COALESCE(NULLIF(year_level, ''), 'All') = :l "
           "AND COALESCE(NULLIF(scope, ''), 'All') = :sc")
    params = {'d': v['description'], 'y': v['target_year'], 's': v['semester'], 'c': v['course'],
              'l': v['year_level'], 'sc': v['scope']}
    if exclude_id:
        sql += " AND id <> :x"
        params['x'] = exclude_id
    return _q(sql + " LIMIT 1", **params).scalar()


def _fee_rule(rule_id, lock=True):
    row = _q("SELECT * FROM batch_assessments_log WHERE id = :i" + (" FOR UPDATE" if lock else ""), i=rule_id).mappings().first()
    if not row:
        raise FinanceError('Fee rule not found.')
    return dict(row)


def create_fee_rule(actor, data):
    """Add a fee rule. Students already ENROLLED for the active term whose registration form
    it matches get the charge on their official assessment at once (linked to that term and
    audited, via generate_for_form); everyone else gets it when they are enrolled.
    Returns (rule_id, number of assessments it was added to)."""
    _require_accounting(actor)
    v = fee_rule_input(data)
    dup = _duplicate_rule(v)
    if dup:
        raise FinanceError('The same fee (%s, %s, %s, %s, %s, %s) is already set up as rule #%s. Edit that rule instead.'
                           % (v['description'], v['target_year'], v['semester'], v['course'], v['year_level'], v['scope'], dup))
    res = _q("INSERT INTO batch_assessments_log (description, amount, target_year, semester, course, year_level, scope, "
             "student_count, created_at, is_active, updated_by) VALUES (:d, :a, :y, :s, :c, :l, :sc, 0, NOW(), 1, :u)",
             d=v['description'], a=v['amount'], y=v['target_year'], s=v['semester'], c=v['course'], l=v['year_level'],
             sc=v['scope'], u=actor.name)
    rule_id = res.lastrowid
    _audit('fee_rule_create', actor, details=dict(v, id=rule_id))
    applied = 0
    term = AcademicTerm.query.filter_by(is_active=True).first()
    if term is not None:
        from website.checkin.service import is_checked_in
        for ea in EnrollmentAssessment.query.filter_by(academic_term_id=term.id).all():
            if ea.registration_form is None or not is_checked_in(ea.student_user_id, term.id):
                continue
            if any(r['id'] == rule_id for r in matching_fee_rules(ea.registration_form)):
                _, rep = generate_for_form(ea.registration_form, actor)
                applied += 1 if (rep['created'] or rep['adopted']) else 0
    _q("UPDATE batch_assessments_log SET student_count = :n WHERE id = :i", n=applied, i=rule_id)
    return rule_id, applied


def _assessed_charge_ids(rule_id):
    return {r[0] for r in _q("SELECT a.id FROM assessments a JOIN enrollment_assessment_items i ON i.assessment_id = a.id "
                             "WHERE a.batch_id = :b", b=rule_id)}


def update_fee_rule(actor, rule_id, data, adjustment_reason=None):
    """Edit a fee rule. Charges NOT yet in an official assessment (provisional, unpaid or
    partly paid) follow the new description/amount as before. Charges inside an official
    assessment are changed ONLY when an adjustment reason is given (authorized adjustment,
    one audit row per charge); otherwise they are left unchanged and counted.
    Returns {'provisional_updated', 'assessed_adjusted', 'assessed_unchanged'}."""
    _require_accounting(actor)
    old = _fee_rule(rule_id)
    v = fee_rule_input(data, current_description=old['description'])
    dup = _duplicate_rule(v, exclude_id=rule_id)
    if dup:
        raise FinanceError('Another active rule (#%s) already has the same fee and target.' % dup)
    _q("UPDATE batch_assessments_log SET description = :d, amount = :a, target_year = :y, semester = :s, course = :c, "
       "year_level = :l, scope = :sc, updated_by = :u WHERE id = :i", d=v['description'], a=v['amount'], y=v['target_year'],
       s=v['semester'], c=v['course'], l=v['year_level'], sc=v['scope'], u=actor.name, i=rule_id)
    assessed = _assessed_charge_ids(rule_id)
    out = {'provisional_updated': 0, 'assessed_adjusted': 0, 'assessed_unchanged': 0}
    rows = _q("SELECT id, total_amount, description FROM assessments WHERE (batch_id = :b OR (batch_id IS NULL AND description = :od)) "
              "FOR UPDATE", b=rule_id, od=old['description']).mappings().all()
    reason = (adjustment_reason or '').strip()
    for r in rows:
        if r['id'] in assessed:
            if reason and (money(r['total_amount']) != v['amount'] or r['description'] != v['description']):
                adjust_charge(actor, r['id'], v['amount'], 'Fee rule #%s edited: %s' % (rule_id, reason), description=v['description'])
                out['assessed_adjusted'] += 1
            elif money(r['total_amount']) != v['amount'] or r['description'] != v['description']:
                out['assessed_unchanged'] += 1
            continue
        paid = money(_q("SELECT COALESCE(SUM(amount_paid), 0) FROM payments WHERE assessment_id = :a", a=r['id']).scalar())
        if paid >= money(r['total_amount']) and money(r['total_amount']) > 0:
            continue                                   # fully paid history is not rewritten
        if v['amount'] < paid:
            continue                                   # would turn into a credit: leave for an adjustment
        _q("UPDATE assessments SET description = :d, total_amount = :t WHERE id = :a", d=v['description'], t=v['amount'], a=r['id'])
        resync_assessment(r['id'])
        out['provisional_updated'] += 1
    _audit('fee_rule_update', actor, details={'id': rule_id, 'before': {k: old.get(k) for k in v}, 'after': v,
                                              'adjustment_reason': reason or None, 'result': out})
    return out


def set_fee_rule_active(actor, rule_id, active, reason=None):
    """Deactivate (or reactivate) a fee rule. It is no longer applied to new assessments;
    charges already made are kept (financial history is never deleted)."""
    _require_accounting(actor)
    rule = _fee_rule(rule_id)
    reason = (reason or '').strip()
    if not active and not reason:
        raise FinanceError('Give the reason for deactivating the fee.')
    if active:
        v = {k: _all(rule.get(k)) for k in ('target_year', 'semester', 'course', 'year_level', 'scope')}
        v['description'] = rule['description']
        if _duplicate_rule(v, exclude_id=rule_id):
            raise FinanceError('An active rule with the same fee and target already exists.')
        _q("UPDATE batch_assessments_log SET is_active = 1, deactivated_by = NULL, deactivated_at = NULL, updated_by = :u "
           "WHERE id = :i", u=actor.name, i=rule_id)
    else:
        _q("UPDATE batch_assessments_log SET is_active = 0, deactivated_by = :u, deactivated_at = NOW(), updated_by = :u "
           "WHERE id = :i", u=actor.name, i=rule_id)
    _audit('fee_rule_activate' if active else 'fee_rule_deactivate', actor,
           details={'id': rule_id, 'description': rule['description'], 'amount': rule['amount'], 'reason': reason or None})


def adjust_charge(actor, assessment_id, new_amount, reason, description=None):
    """Authorized adjustment of ONE charge (e.g. inside a finalized official assessment).
    The charge amount may not go below what was already paid/credited on it (that money
    would otherwise vanish; reverse the payment first). The assessment item and total are
    kept in step, and the before/after values are written to finance_audit_log."""
    _require_accounting(actor, 'adjust charges')
    reason = (reason or '').strip()
    if not reason:
        raise FinanceError('Give the reason for the adjustment.')
    new = money(new_amount)
    if new < 0:
        raise FinanceError('A charge cannot be negative.')
    row = _q("SELECT id, student_id, description, total_amount FROM assessments WHERE id = :a FOR UPDATE", a=assessment_id).mappings().first()
    if not row:
        raise FinanceError('Charge not found.')
    paid = money(_q("SELECT COALESCE(SUM(amount_paid), 0) FROM payments WHERE assessment_id = :a", a=assessment_id).scalar())
    if new < paid:
        raise FinanceError('%s is already paid/credited on "%s"; the charge cannot be set below that. Reverse the payment first.'
                           % (peso(paid), row['description']))
    before = money(row['total_amount'])
    desc = description or row['description']
    if new == before and desc == row['description']:
        raise FinanceError('The amount is unchanged.')
    _q("UPDATE assessments SET total_amount = :t, description = :d WHERE id = :a", t=new, d=desc, a=assessment_id)
    resync_assessment(assessment_id)
    item = EnrollmentAssessmentItem.query.filter_by(assessment_id=assessment_id).first()
    ea_id = None
    if item is not None:
        item.amount, item.description = new, desc
        ea = db.session.get(EnrollmentAssessment, item.enrollment_assessment_id)
        db.session.flush()
        ea.total_assessment = sum((money(i.amount) for i in ea.items), Decimal('0.00'))
        ea_id = ea.id
    _audit('adjust_charge', actor, applicant_id=row['student_id'], ea_id=ea_id,
           details={'assessment_id': assessment_id, 'description_before': row['description'], 'description_after': desc,
                    'amount_before': before, 'amount_after': new, 'paid': paid, 'reason': reason})
    db.session.flush()
    return before, new
