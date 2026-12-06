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
from website.timeutil import now_ph, today_ph
from website.models import (AcademicTerm, DownPayment, DownPaymentGuard, EnrollmentAssessment, FeeDescription, EnrollmentAssessmentItem,
                            FinanceAuditLog, TuitionUnitRate, PaymentReversal, PaymentRevision, PaymentSubmission, PaymentVerification,
                            RegistrationForm, YEAR_LABELS)

CENT = Decimal('0.01')
CREDIT_METHODS = ('Discount', 'Voucher', 'Waiver')   # credits, never money received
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


def whole_money(value, label='amount'):
    """Money typed into a finance SETUP field: whole pesos only (no centavos).

    Used for fee rules, down-payment requirements/policy, exceptions and charge
    adjustments. Payments and daily reconciliation are parsed with money() instead: a
    balance created by an older rule may end in .50/.75 and must still be settleable
    or countable exactly.
    """
    amt = money(value)
    if amt != amt.to_integral_value():
        raise FinanceError(f"The {label} must be a whole number of pesos (decimals are not allowed).")
    return amt


def peso(value):
    return f"₱{money(value):,.2f}"


def _audit(action, actor, applicant_id=None, payment_id=None, ea_id=None, details=None):
    db.session.add(FinanceAuditLog(action=action, applicant_id=applicant_id, payment_id=payment_id,
                                   enrollment_assessment_id=ea_id, performed_by=actor.name, performed_role=actor.role,
                                   details=json.dumps(details, default=str, ensure_ascii=False) if details is not None else None,
                                   performed_at=now_ph()))


def _q(sql, **params):
    stmt = text(sql)
    for k, v in params.items():
        if isinstance(v, (list, tuple, set)):
            stmt = stmt.bindparams(bindparam(k, expanding=True))
    return db.session.execute(stmt, {k: (list(v) if isinstance(v, (set, tuple)) else v) for k, v in params.items()})


def _request_cache(key):
    """A dict scoped to the current request, or None outside one.

    2026-12 perf: list pages look up the same fee rules / tuition rates for many students;
    caching them for the request removes those repeated queries without changing the result."""
    try:
        from flask import g, has_request_context
    except Exception:            # service used outside Flask (scripts, tests)
        return None
    if not has_request_context():
        return None
    store = getattr(g, '_finance_request_cache', None)
    if store is None:
        store = {}
        g._finance_request_cache = store
    return store.setdefault(key, {})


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
        minimum = whole_money(min_down_payment, 'minimum down payment')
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
    # 2026-12-D (F9): one helper decides Garciano everywhere (PSGC address, else the typed city).
    from website.garciano import residency
    return residency(applicant)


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
    cache = _request_cache('fee_rules')
    ckey = (semester, title, yl, bool(resident), academic_year)
    if cache is not None and ckey in cache:
        return cache[ckey]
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
    if cache is not None:
        cache[ckey] = rules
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
                                  total_assessment=Decimal('0'), generated_by=actor.name, generated_at=now_ph())
        db.session.add(ea)
        db.session.flush()
    else:
        ea.registration_form_id = form.id
        ea.total_units = form.total_units
        ea.regenerated_at = now_ph()

    aids = _student_applicant_ids(form.student_user_id)
    prev = _q("SELECT MAX(generated_at) FROM enrollment_assessments WHERE student_user_id = :s AND id <> :e",
              s=form.student_user_id, e=ea.id).scalar()
    cutoff = max([d for d in (form.term.created_at, prev) if d is not None], default=None)

    rules = matching_fee_rules(form)
    created, adopted = [], []
    # 2026-12-C (CR-1): Tuition = units on the Reg Form x Accounting's rate per unit for the
    # student's residency. An assessment that already has a unit-based tuition keeps ITS rate
    # (a later rate change never touches it); only a change of units is recomputed (audited).
    # An older assessment whose tuition came from a flat fee rule keeps that charge as it is.
    unit = unit_tuition_for_form(form)
    unit_item = next((i for i in ea.items if i.rate_per_unit is not None), None)
    legacy_item = next((i for i in ea.items if i.rate_per_unit is None and is_tuition(i.description)), None)
    tuition_change = None
    if unit_item is not None:
        tuition_change = _recompute_unit_tuition(ea, unit_item, form, actor)
    elif legacy_item is None and unit['ok']:
        res = _q("INSERT INTO assessments (student_id, description, total_amount, amount_paid, balance, status, created_at, batch_id) "
                 "VALUES (:sid, :d, :t, 0, :t, 'unpaid', :now, NULL)", sid=form.applicant_id, d=unit['description'],
                 t=unit['amount'], now=now_ph())
        ea.items.append(EnrollmentAssessmentItem(enrollment_assessment_id=ea.id, assessment_id=res.lastrowid, batch_id=None,
                                                 description=unit['description'], amount=unit['amount'], adopted=False,
                                                 units=unit['units'], rate_per_unit=unit['rate'],
                                                 residency=unit['residency'], tuition_rate_id=unit['rate_id']))
        created.append(unit['description'])
        unit_item = ea.items[-1]
    if unit_item is not None or legacy_item is not None:
        # the tuition is decided: a flat tuition fee rule (retired by migration 0022) never adds a second one
        rules = [r for r in rules if not is_tuition(r['description'])]
    have = {i.batch_id for i in ea.items if i.batch_id}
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
    has_tuition = any(is_tuition(i.description) for i in ea.items)
    report = {'created': created, 'adopted': adopted, 'rules_matched': len(rules), 'no_longer_matching': no_longer,
              'total_assessment': ea.total_assessment, 'first_generation': created_ea,
              'tuition_missing': None if has_tuition else unit['message'],
              'tuition_change': tuition_change}
    _audit('generate_assessment' if created_ea else 'regenerate_assessment', actor, applicant_id=form.applicant_id,
           ea_id=ea.id, details=report)
    db.session.flush()
    # 2026-12-E (CR-3a): a Student Assistant's miscellaneous fees are waived on assessments generated
    # after the deployment (older ones: preview + Accounting apply, finance/sa_waivers.py)
    from website.finance import sa_waivers
    report['sa_misc_waived'] = sa_waivers.apply_if_automatic(actor, form.student_user_id, form.academic_term_id)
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
    rows = [dict(r) for r in _q("""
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
               ch.description AS charge_description, pt.year_name AS term_year, pt.semester AS term_semester,
               dpt.year_name AS dp_year, dpt.semester AS dp_semester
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
        LEFT JOIN academic_terms dpt ON dpt.id = dp.academic_term_id
        WHERE p.student_id IN :aids
        ORDER BY p.payment_date, p.id
    """, aids=applicant_ids).mappings()]
    for r in rows:
        r['description'] = payment_description(r)
        r['dp_status_label'] = DOWN_PAYMENT_STATUS.get(r['dp_status']) if r.get('dp_term_id') else None
    return rows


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


def assessment_breakdown(items):
    """2026-12 (tuition / other charges): split an official assessment into its parts.

    `items` is [(description, amount)] - the charges of ONE term assessment, each charge
    once. Pure; Decimal arithmetic only.

        Tuition          = SUM(charges whose description is a Tuition Fee, see is_tuition)
        Other Charges    = SUM(every other assessment fee)
        Total Assessment = Tuition + Other Charges

    Tuition and Other Charges are two views of the SAME charges, never a second set of
    charges or a separate payment section: payments keep going to the ledger as before.
    Returns {'tuition', 'tuition_items', 'other_charges', 'other_items', 'total'};
    the item lists keep the given order."""
    zero = Decimal('0.00')
    tuition_items, other_items = [], []
    for desc, amount in items:
        (tuition_items if is_tuition(desc) else other_items).append((desc, money(amount)))
    tuition = sum((a for _, a in tuition_items), zero)
    other = sum((a for _, a in other_items), zero)
    return {'tuition': tuition, 'tuition_items': tuition_items, 'other_charges': other,
            'other_items': other_items, 'total': tuition + other}


# ---------------------------------------------------------------------------
# 2026-12: one combined account per term (Tuition + other assessment fees)
# ---------------------------------------------------------------------------
# The other assessment fees of a term are part of the Tuition: the student pays ONE balance
# (no separate payment line per fee). The charges stay separate rows so the Registration Form
# can itemize them and fee-rule history stays intact. Allocation, used everywhere a balance
# is computed:
#   1. every payment / credit first fills the charge it is linked to (as before);
#   2. what exceeds that charge flows to the other charges of the SAME term assessment,
#      Tuition Fee first, then the other fees in Accounting's order;
#   3. only what exceeds the whole term is unapplied credit.
# Payments that never exceeded their charge (all payments before this change) are allocated
# exactly as before, so historical balances do not move.

def allocate_group(charges, linked):
    """Pure. `charges` [(charge_id, amount)] in allocation order; `linked` {charge_id: amount
    linked to that charge}. Returns ({charge_id: amount allocated}, leftover) - leftover > 0 is
    money beyond the whole group, < 0 is a net negative (reversal) that adds to what is owed."""
    zero = Decimal('0.00')
    alloc, pool = {}, zero
    for cid, amount in charges:
        amount = max(money(amount), zero)
        got = money(linked.get(cid, zero))
        take = min(max(got, zero), amount)
        alloc[cid] = take
        pool += got - take
    if pool > 0:
        for cid, amount in charges:
            room = max(money(amount), zero) - alloc[cid]
            if room > 0:
                add = min(room, pool)
                alloc[cid] += add
                pool -= add
                if pool <= 0:
                    break
    return alloc, pool


def charge_groups(charge_ids):
    """[[charge ids]] - the charges of one term assessment form one group (Tuition Fee first,
    then the other fees in item order); a charge outside any term assessment is its own group."""
    ids = sorted({int(k) for k in charge_ids})
    if not ids:
        return []
    rows = _q("SELECT i.assessment_id, i.enrollment_assessment_id, i.id, a.description FROM enrollment_assessment_items i "
              "JOIN assessments a ON a.id = i.assessment_id WHERE i.assessment_id IN :ids", ids=ids).fetchall()
    by_ea, grouped = {}, set()
    for aid, ea_id, item_id, desc in rows:
        by_ea.setdefault(ea_id, []).append((not is_tuition(desc), item_id, aid))
        grouped.add(aid)
    groups = [[aid for _, _, aid in sorted(v)] for _, v in sorted(by_ea.items())]
    return groups + [[k] for k in ids if k not in grouped]


def _group_members(assessment_id):
    """All charges of the term assessment `assessment_id` belongs to (in allocation order)."""
    ea_id = _q("SELECT enrollment_assessment_id FROM enrollment_assessment_items WHERE assessment_id = :a",
               a=assessment_id).scalar()
    if ea_id is None:
        return [int(assessment_id)]
    ids = [r[0] for r in _q("SELECT assessment_id FROM enrollment_assessment_items WHERE enrollment_assessment_id = :e",
                            e=ea_id)]
    return charge_groups(ids)[0]


def _linked_totals(ids):
    """({charge: amount}, {charge: linked payments+credits}) for charge ids."""
    amounts = {r[0]: money(r[1]) for r in _q("SELECT id, total_amount FROM assessments WHERE id IN :ids", ids=list(ids))}
    linked = {r[0]: money(r[1]) for r in _q("SELECT assessment_id, COALESCE(SUM(amount_paid), 0) FROM payments "
                                             "WHERE assessment_id IN :ids GROUP BY assessment_id", ids=list(ids))}
    return amounts, linked


def charge_allocation(charge_ids):
    """{charge_id: (amount, allocated payments+credits)} for the given charges, allocated
    within their term groups (see allocate_group)."""
    out = {}
    for group in charge_groups(charge_ids):
        amounts, linked = _linked_totals(group)
        alloc, _ = allocate_group([(k, amounts.get(k, Decimal('0.00'))) for k in group], linked)
        for k in group:
            out[k] = (amounts.get(k, Decimal('0.00')), alloc[k])
    return out


def group_balance(assessment_id):
    """(payable charge id, what is still owed on the whole term account) - the payable charge
    is the term's Tuition Fee (the first charge of the group)."""
    group = _group_members(assessment_id)
    amounts, linked = _linked_totals(group)
    alloc, _ = allocate_group([(k, amounts.get(k, Decimal('0.00'))) for k in group], linked)
    return group[0], sum((amounts.get(k, Decimal('0.00')) - alloc[k] for k in group), Decimal('0.00'))


def payable_items(charge_ids):
    """For the cashier: {charge_id: {'primary': payable charge of its group, 'balance': group
    balance, 'members': number of charges, 'other_charges': sum of the non-primary charges}}."""
    out = {}
    for group in charge_groups(charge_ids):
        full = _group_members(group[0]) if len(group) >= 1 else group
        amounts, linked = _linked_totals(full)
        alloc, _ = allocate_group([(k, amounts.get(k, Decimal('0.00'))) for k in full], linked)
        balance = sum((amounts.get(k, Decimal('0.00')) - alloc[k] for k in full), Decimal('0.00'))
        others = sum((amounts.get(k, Decimal('0.00')) for k in full[1:]), Decimal('0.00'))
        for k in full:
            out[k] = {'primary': full[0], 'balance': balance, 'members': len(full), 'other_charges': others}
    return out


def payable_accounts(charge_ids):
    """One row per term account for lists such as the cashier's "Unpaid Assessments".

    A term assessment's charges are ONE payable item (the Tuition Fee, with the other
    assessment fees included), so the same fees are never listed as separate debts.
    Each row: {'id' (payable charge), 'description', 'total', 'balance', 'status',
    'members', 'other_charges', 'term_label', 'created_at'}."""
    ids = sorted({int(c) for c in charge_ids})
    if not ids:
        return []
    rows = {r['id']: dict(r) for r in _q(
        "SELECT id, description, total_amount, balance, status, created_at FROM assessments WHERE id IN :ids",
        ids=ids).mappings()}
    labels = charge_term_labels(ids)
    out = []
    for group in charge_groups(ids):
        primary_id = group[0]
        primary = rows.get(primary_id)
        if primary is None:
            continue
        full = _group_members(primary_id)
        amounts, linked = _linked_totals(full)
        alloc, _ = allocate_group([(k, amounts.get(k, Decimal('0.00'))) for k in full], linked)
        total = sum((amounts.get(k, Decimal('0.00')) for k in full), Decimal('0.00'))
        due = sum((amounts.get(k, Decimal('0.00')) - alloc[k] for k in full), Decimal('0.00'))
        balance = max(due, Decimal('0.00'))
        if total <= 0:
            status = primary['status']
        elif balance <= 0:
            status = 'paid'
        elif balance >= total:
            status = 'unpaid'
        else:
            status = 'partial'
        out.append({
            'id': primary_id, 'description': primary['description'], 'total': money(total),
            'balance': money(balance), 'status': status, 'members': len(full),
            'other_charges': money(total - amounts.get(primary_id, Decimal('0.00'))),
            'term_label': labels.get(primary_id), 'created_at': primary['created_at'],
        })
    return out


def term_fee_items(ea):
    """[(description, amount)] of a term assessment's charges, read from the ledger (the
    `assessments` rows summary() totals), in Accounting's order. Each charge once: an
    assessment item is unique per charge (enrollment_assessment_items.assessment_id).
    Used by the Registration Form so it always shows the official figures."""
    if ea is None or not ea.items:
        return []
    order = [i.assessment_id for i in sorted(ea.items, key=lambda i: i.id or 0)]
    rows = {r[0]: (r[1], money(r[2])) for r in _q("SELECT id, description, total_amount FROM assessments WHERE id IN :ids",
                                                   ids=order)}
    return [rows[k] for k in dict.fromkeys(order) if k in rows]


def summary(student_user_id, term_id):
    """Balance and statuses of one student for one term (dict of Decimals).

    Per-charge allocation (2026-12, master prompt phase 9). For every charge:
        net = amount - discounts/waivers on it - payments on it
    what is still owed is max(net, 0); a negative net is money received beyond the charge
    (e.g. a down payment larger than the Tuition Fee) and is reported as UNAPPLIED CREDIT,
    never subtracted from another charge or term:

        Remaining = sum(owed on this term's charges) + Previous Balance (owed on earlier
                    terms' charges)                                        (never negative)
        Total Allocated Payments = payments actually absorbed by the charges

    * Before the official assessment exists the term's held enrollment down payment is NOT
      deducted from anything; it is reported in `held_down_payments` (an advance payment)
      and counts for the enrollment payment policy through `enrollment_paid`.
    * Credits on other terms' charges, unlinked legacy payments and unused down payments of
      earlier terms are part of `unapplied_credit`; they are not moved to this term.
    * A waiver (financial exception) reduces what is owed but is not a payment.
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
    charge_rows = _q("SELECT id, total_amount, description FROM assessments WHERE student_id IN :aids", aids=aids).fetchall() if aids else []
    charges = {r[0]: money(r[1]) for r in charge_rows}
    descriptions = {r[0]: r[2] for r in charge_rows}
    this_term = current | provisional
    previous_ids = {k for k in charges if k not in this_term and k not in later}
    total = sum((charges[k] for k in current), Decimal('0.00'))
    # 2026-12: Tuition / Other Charges are the same charges as `total`, split for display
    item_order = [i.assessment_id for i in sorted(ea.items, key=lambda i: i.id or 0)] if ea else []
    breakdown = assessment_breakdown([(descriptions[k], charges[k]) for k in item_order if k in charges])
    provisional_total = sum((charges[k] for k in provisional), Decimal('0.00'))

    zero = Decimal('0.00')
    paid_on = {}            # charge id -> payments (net of reversals)
    credit_on = {}          # charge id -> discounts / vouchers / waivers
    discounts = waivers = payments = verified_paid = vouchers = zero
    loose_credit = zero     # payments not linked to any charge (legacy) - never this term's
    unverified = verified = 0
    latest = None
    held = other_term_held = zero
    rows = payment_rows(aids)
    for p in rows:
        amt = money(p['amount_paid'])
        aid = p['assessment_id']
        if aid in later:
            continue
        down_payment_here = aid is None and p['dp_term_id'] is not None
        if down_payment_here and p['dp_term_id'] != term_id:
            # a down payment of another term that was never applied: it is NOT moved to
            # this term. If that term is an earlier one, it is reported as unapplied credit.
            other = db.session.get(AcademicTerm, p['dp_term_id'])
            if term is not None and other is not None and _term_key(other) < _term_key(term) and not p['is_reversed']:
                other_term_held += amt if not p['is_reversal'] else zero
            continue
        if down_payment_here:
            held += amt
        is_credit = p['category_method'] in CREDIT_METHODS
        if aid is not None and aid in charges:
            bucket = credit_on if is_credit else paid_on
            bucket[aid] = bucket.get(aid, zero) + amt
        elif aid is None and not down_payment_here:
            loose_credit += amt
            continue
        if aid in this_term or down_payment_here:
            if is_credit:
                if p['category_method'] == 'Waiver':
                    waivers += amt
                else:
                    discounts += amt
                    if p['category_method'] == 'Voucher':
                        vouchers += amt          # 2026-12-C (CR-3): shown as its own line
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

    def owed(ids):
        """(due, excess, allocated payments, {charge: due}). 2026-12: the charges of one term
        assessment are one account - credits, then payments, overflow from the charge they are
        linked to onto the term's other charges (allocate_group); single charges as before."""
        due = excess = allocated = zero
        per = {}
        for group in charge_groups(ids):
            order = [(k, charges[k]) for k in group]
            c_alloc, c_left = allocate_group(order, {k: credit_on.get(k, zero) for k in group})
            rest = [(k, charges[k] - c_alloc[k]) for k in group]
            p_alloc, p_left = allocate_group(rest, {k: paid_on.get(k, zero) for k in group})
            for left in (c_left, p_left):
                if left > 0:
                    excess += left
                else:
                    due += -left
            for k, r in rest:
                per[k] = r - p_alloc[k]
                due += per[k]
                allocated += p_alloc[k]
        return due, excess, allocated, per

    term_due, term_excess, allocated, _ = owed(this_term)
    previous, previous_credit, _, previous_per = owed(previous_ids)
    previous_credit += loose_credit if loose_credit > 0 else zero
    # previous balance kept identifiable by its original term
    labels = charge_term_labels(previous_ids)
    by_term = {}
    for k in previous_ids:
        d = previous_per.get(k, zero)
        if d > 0:
            key = labels.get(k) or 'Earlier charges (no term recorded)'
            by_term[key] = by_term.get(key, zero) + d
    held_pending = held if ea is None else zero      # advance payment: shown apart, not deducted
    held_unapplied = held if ea is not None else zero  # assessment exists but the DP fits nowhere
    remaining = money(term_due + previous)
    unapplied_credit = money(term_excess + previous_credit + other_term_held + max(held_unapplied, zero))
    if ea is None:
        pay_status = ASSESSMENT_NOT_GENERATED
    elif remaining <= 0 and total > 0:
        pay_status = 'Fully Paid'
    elif payments + discounts + waivers > 0:
        pay_status = 'Partially Paid'
    elif total == 0:
        pay_status = 'No Fees Assessed'
    else:
        pay_status = 'Unpaid'
    ver_status = 'For Verification' if unverified else ('Payment Verified' if verified else None)
    return {
        'assessment': ea, 'total_assessment': total, 'previous_balance': previous, 'discounts': discounts,
        'tuition': breakdown['tuition'], 'other_charges': breakdown['other_charges'],
        'tuition_items': breakdown['tuition_items'], 'other_items': breakdown['other_items'],
        'waivers': waivers, 'payments': payments, 'allocated_payments': allocated,
        'vouchers': vouchers, 'other_discounts': discounts - vouchers,   # discounts = both (unchanged)
        'remaining': remaining, 'payment_status': pay_status,
        'verification_status': ver_status, 'unverified_count': unverified, 'verified_count': verified,
        'verified_payments': verified_paid, 'latest_payment': latest, 'term': term,
        'held_down_payments': held_pending, 'provisional_charges': provisional_total,
        'assessment_generated': ea is not None,
        'unapplied_credit': unapplied_credit, 'previous_credit': previous_credit,
        'other_term_held_down_payments': other_term_held,
        'previous_by_term': sorted(by_term.items()),
        # what counts for the enrollment payment policy: payments toward this term,
        # including the held down payment (which is not yet deducted from anything)
        'enrollment_paid': payments + held_pending,
        'exceptions': active_exceptions(student_user_id, term_id),
    }


def _summary_context(term_id, student_user_ids):
    """Every fact summary() reads, loaded for MANY students with a fixed number of queries.

    2026-12 perf: the Accounting list pages called summary() once per student (~14 queries
    each). This prefetch mirrors exactly the rows summary() reads so _summary_from_context()
    can compute the same dicts in memory.
    """
    ids = [int(s) for s in set(student_user_ids or []) if s]
    term = db.session.get(AcademicTerm, term_id) if term_id else None
    ctx = {'term': term, 'terms': {}, 'aids': {}, 'eas': {}, 'ea_items': {},
           'charges': {}, 'payments': {}, 'exceptions': {}, 'linked': set()}
    if not ids or term is None:
        return ctx
    ctx['terms'] = {t.id: t for t in AcademicTerm.query.all()}
    for aid, suid in _q("SELECT applicant_id, student_user_id FROM applicants WHERE student_user_id IN :ids", ids=ids):
        ctx['aids'].setdefault(suid, []).append(aid)
    for e in EnrollmentAssessment.query.filter(EnrollmentAssessment.student_user_id.in_(ids)) \
            .order_by(EnrollmentAssessment.id).all():
        ctx['eas'].setdefault(e.student_user_id, []).append(e)
    ea_ids = [e.id for rows in ctx['eas'].values() for e in rows]
    if ea_ids:
        for r in _q("SELECT id, enrollment_assessment_id, assessment_id FROM enrollment_assessment_items "
                    "WHERE enrollment_assessment_id IN :ids ORDER BY id", ids=ea_ids):
            ctx['ea_items'].setdefault(r[1], []).append({'id': r[0], 'assessment_id': r[2]})
    all_aids = [aid for rows in ctx['aids'].values() for aid in rows]
    if all_aids:
        for cid, aid, amount, desc, created in _q(
                "SELECT id, student_id, total_amount, description, created_at FROM assessments WHERE student_id IN :ids",
                ids=all_aids):
            ctx['charges'][cid] = {'student_id': aid, 'amount': money(amount), 'description': desc,
                                   'created_at': created}
    ctx['linked'] = {it['assessment_id'] for rows in ctx['ea_items'].values() for it in rows}
    aid_to_suid = {aid: suid for suid, rows in ctx['aids'].items() for aid in rows}
    if all_aids:
        for p in payment_rows(all_aids):
            suid = aid_to_suid.get(p['student_id'])
            if suid is not None:
                ctx['payments'].setdefault(suid, []).append(p)
    from website.models import FinancialException as F
    for e in F.query.filter(F.student_user_id.in_(ids), F.academic_term_id == term_id,
                           F.status == 'active').order_by(F.id).all():
        ctx['exceptions'].setdefault(e.student_user_id, []).append({
            'id': e.id, 'type': e.exception_type, 'label': EXCEPTION_TYPES.get(e.exception_type, e.exception_type),
            'amount': money(e.amount), 'by': e.authorized_by, 'role': e.authorized_role, 'at': e.approved_at,
            'period_end': e.period_end, 'reason': e.reason})
    return ctx


def _summary_from_context(student_user_id, term_id, ctx):
    """summary() of one student, computed from _summary_context() data (same result)."""
    term = ctx['term'] if ctx.get('term') is not None and ctx['term'].id == term_id else ctx['terms'].get(term_id)
    aids = ctx['aids'].get(student_user_id, [])
    student_eas = ctx['eas'].get(student_user_id, [])
    ea = next((e for e in student_eas if e.academic_term_id == term_id), None)
    current = {it['assessment_id'] for it in ctx['ea_items'].get(ea.id, [])} if ea else set()
    later, newest = set(), True
    if term is not None:
        tkey = _term_key(term)
        for other in student_eas:
            if other.academic_term_id == term_id:
                continue
            other_term = ctx['terms'].get(other.academic_term_id)
            if other_term is not None and _term_key(other_term) > tkey:
                later |= {it['assessment_id'] for it in ctx['ea_items'].get(other.id, [])}
                newest = False
    charges = {cid: c['amount'] for cid, c in ctx['charges'].items() if c['student_id'] in set(aids)}
    descriptions = {cid: c['description'] for cid, c in ctx['charges'].items() if c['student_id'] in set(aids)}
    provisional = set()
    if ea is None and newest and term is not None and aids:
        cutoff = getattr(term, 'created_at', None)
        for other in student_eas:
            if other.generated_at and (cutoff is None or other.generated_at > cutoff):
                cutoff = other.generated_at
        for cid, charge in ctx['charges'].items():
            if charge['student_id'] not in set(aids) or cid in ctx['linked']:
                continue
            if cutoff is None or (charge['created_at'] is not None and charge['created_at'] >= cutoff):
                provisional.add(cid)
    this_term = current | provisional
    previous_ids = {k for k in charges if k not in this_term and k not in later}
    total = sum((charges[k] for k in current), Decimal('0.00'))
    item_order = [it['assessment_id'] for it in sorted(ctx['ea_items'].get(ea.id, []), key=lambda it: it['id'] or 0)] if ea else []
    breakdown = assessment_breakdown([(descriptions[k], charges[k]) for k in item_order if k in charges])
    provisional_total = sum((charges[k] for k in provisional), Decimal('0.00'))

    zero = Decimal('0.00')
    paid_on, credit_on = {}, {}
    discounts = waivers = payments = verified_paid = vouchers = zero
    loose_credit = zero
    unverified = verified = 0
    latest = None
    held = other_term_held = zero
    for p in ctx['payments'].get(student_user_id, []):
        amt = money(p['amount_paid'])
        aid = p['assessment_id']
        if aid in later:
            continue
        down_payment_here = aid is None and p['dp_term_id'] is not None
        if down_payment_here and p['dp_term_id'] != term_id:
            other = ctx['terms'].get(p['dp_term_id'])
            if term is not None and other is not None and _term_key(other) < _term_key(term) and not p['is_reversed']:
                other_term_held += amt if not p['is_reversal'] else zero
            continue
        if down_payment_here:
            held += amt
        is_credit = p['category_method'] in CREDIT_METHODS
        if aid is not None and aid in charges:
            bucket = credit_on if is_credit else paid_on
            bucket[aid] = bucket.get(aid, zero) + amt
        elif aid is None and not down_payment_here:
            loose_credit += amt
            continue
        if aid in this_term or down_payment_here:
            if is_credit:
                if p['category_method'] == 'Waiver':
                    waivers += amt
                else:
                    discounts += amt
                    if p['category_method'] == 'Voucher':
                        vouchers += amt
            else:
                if not (down_payment_here and ea is None):
                    payments += amt
                if amt > 0 and not p['is_reversed']:
                    if p['verification'] == 'verified':
                        verified += 1
                        verified_paid += amt
                    else:
                        unverified += 1
                    if latest is None or (p['payment_date'], p['id']) > (latest['payment_date'], latest['id']):
                        latest = p

    # Pure equivalent of charge_groups(): the term assessment's charges are one group,
    # Tuition Fee first then the other fees in item order; unlinked charges stand alone.
    info = {}
    for e in student_eas:
        for it in ctx['ea_items'].get(e.id, []):
            if it['assessment_id'] in charges:
                info[it['assessment_id']] = (e.id, it['id'])

    def groups_for(ids):
        ids = sorted({int(k) for k in ids})
        if not ids:
            return []
        by_ea, grouped = {}, set()
        for aid in ids:
            rec = info.get(aid)
            if rec:
                by_ea.setdefault(rec[0], []).append((not is_tuition(descriptions.get(aid) or ''), rec[1], aid))
                grouped.add(aid)
        groups = [[aid for _, _, aid in sorted(v)] for _, v in sorted(by_ea.items())]
        return groups + [[k] for k in ids if k not in grouped]

    def owed(ids):
        due = excess = allocated = zero
        per = {}
        for group in groups_for(ids):
            order = [(k, charges[k]) for k in group]
            c_alloc, c_left = allocate_group(order, {k: credit_on.get(k, zero) for k in group})
            rest = [(k, charges[k] - c_alloc[k]) for k in group]
            p_alloc, p_left = allocate_group(rest, {k: paid_on.get(k, zero) for k in group})
            for left in (c_left, p_left):
                if left > 0:
                    excess += left
                else:
                    due += -left
            for k, r in rest:
                per[k] = r - p_alloc[k]
                due += per[k]
                allocated += p_alloc[k]
        return due, excess, allocated, per

    term_due, term_excess, allocated, _ = owed(this_term)
    previous, previous_credit, _, previous_per = owed(previous_ids)
    previous_credit += loose_credit if loose_credit > 0 else zero
    labels = {}
    for aid in previous_ids:
        rec = info.get(aid)
        if rec:
            e = next((x for x in student_eas if x.id == rec[0]), None)
            t = ctx['terms'].get(e.academic_term_id) if e else None
            if t is not None:
                labels[aid] = '%s %s' % (t.year_name or '', t.semester or '')
    by_term = {}
    for k in previous_ids:
        d = previous_per.get(k, zero)
        if d > 0:
            key = labels.get(k) or 'Earlier charges (no term recorded)'
            by_term[key] = by_term.get(key, zero) + d
    held_pending = held if ea is None else zero
    held_unapplied = held if ea is not None else zero
    remaining = money(term_due + previous)
    unapplied_credit = money(term_excess + previous_credit + other_term_held + max(held_unapplied, zero))
    if ea is None:
        pay_status = ASSESSMENT_NOT_GENERATED
    elif remaining <= 0 and total > 0:
        pay_status = 'Fully Paid'
    elif payments + discounts + waivers > 0:
        pay_status = 'Partially Paid'
    elif total == 0:
        pay_status = 'No Fees Assessed'
    else:
        pay_status = 'Unpaid'
    ver_status = 'For Verification' if unverified else ('Payment Verified' if verified else None)
    return {
        'assessment': ea, 'total_assessment': total, 'previous_balance': previous, 'discounts': discounts,
        'tuition': breakdown['tuition'], 'other_charges': breakdown['other_charges'],
        'tuition_items': breakdown['tuition_items'], 'other_items': breakdown['other_items'],
        'waivers': waivers, 'payments': payments, 'allocated_payments': allocated,
        'vouchers': vouchers, 'other_discounts': discounts - vouchers,
        'remaining': remaining, 'payment_status': pay_status,
        'verification_status': ver_status, 'unverified_count': unverified, 'verified_count': verified,
        'verified_payments': verified_paid, 'latest_payment': latest, 'term': term,
        'held_down_payments': held_pending, 'provisional_charges': provisional_total,
        'assessment_generated': ea is not None,
        'unapplied_credit': unapplied_credit, 'previous_credit': previous_credit,
        'other_term_held_down_payments': other_term_held,
        'previous_by_term': sorted(by_term.items()),
        'enrollment_paid': payments + held_pending,
        'exceptions': ctx['exceptions'].get(student_user_id, []),
    }


def summary_bulk(student_user_ids, term_id):
    """{student_user_id: summary()} for many students with a fixed number of queries."""
    ids = [int(s) for s in set(student_user_ids or []) if s]
    if not ids:
        return {}
    if not term_id:
        return {s: summary(s, term_id) for s in ids}
    ctx = _summary_context(term_id, ids)
    return {s: _summary_from_context(s, term_id, ctx) for s in ids}


def policy_snapshot_bulk(student_user_ids, term_id):
    """The payment facts check_policy() needs, for MANY students with a fixed number of queries.

    Returns {student_user_id: {'enrollment_paid', 'payments', 'discounts', 'verified_payments',
             'unverified_count', 'has_assessment', 'total_assessment'}}.

    It mirrors summary() for exactly these fields (same payment loop, same provisional-charge
    cutoff and later-term rule), so list pages do not run the full summary once per student.
    'full' payment mode also needs the previous balance, which this does not compute: callers
    fall back to summary() for that (legacy) mode.
    """
    ids = [int(s) for s in set(student_user_ids or []) if s]
    zero = Decimal('0.00')
    out = {s: {'enrollment_paid': zero, 'payments': zero, 'discounts': zero, 'verified_payments': zero,
               'unverified_count': 0, 'has_assessment': False, 'total_assessment': zero} for s in ids}
    term = db.session.get(AcademicTerm, term_id) if term_id else None
    if not ids or term is None:
        return out
    terms = {t.id: t for t in AcademicTerm.query.all()}
    term_key = _term_key(term)
    aids = {}
    for aid, suid in _q("SELECT applicant_id, student_user_id FROM applicants WHERE student_user_id IN :ids", ids=ids):
        aids.setdefault(suid, []).append(aid)
    eas = {}
    for e in EnrollmentAssessment.query.filter(EnrollmentAssessment.student_user_id.in_(ids)).all():
        eas.setdefault(e.student_user_id, []).append(e)
    ea_ids = [e.id for rows in eas.values() for e in rows]
    items = {}
    if ea_ids:
        for eid, aid in _q("SELECT enrollment_assessment_id, assessment_id FROM enrollment_assessment_items "
                           "WHERE enrollment_assessment_id IN :ids", ids=ea_ids):
            items.setdefault(eid, []).append(aid)
    all_aids = [aid for rows in aids.values() for aid in rows]
    charges = {}
    if all_aids:
        for aid, amount, created_at in _q(
                "SELECT id, total_amount, created_at FROM assessments WHERE student_id IN :ids", ids=all_aids):
            charges[aid] = {'amount': money(amount), 'created_at': created_at}
    linked = {aid for group in items.values() for aid in group}
    aid_to_suid = {aid: suid for suid, rows in aids.items() for aid in rows}
    by_student = {}
    for p in payment_rows(all_aids) if all_aids else []:
        suid = aid_to_suid.get(p['student_id'])
        if suid is not None:
            by_student.setdefault(suid, []).append(p)
    for suid in ids:
        rec = out[suid]
        student_eas = eas.get(suid, [])
        ea = next((e for e in student_eas if e.academic_term_id == term_id), None)
        rec['has_assessment'] = ea is not None
        later, newest = set(), True
        for other in student_eas:
            if other.academic_term_id == term_id:
                continue
            other_term = terms.get(other.academic_term_id)
            if other_term is not None and _term_key(other_term) > term_key:
                later |= set(items.get(other.id, []))
                newest = False
        current = set(items.get(ea.id, [])) if ea is not None else set()
        provisional = set()
        if ea is None and newest:
            cutoff = term.created_at
            for other in student_eas:
                if other.generated_at and (cutoff is None or other.generated_at > cutoff):
                    cutoff = other.generated_at
            for aid in aids.get(suid, []):
                charge = charges.get(aid)
                if charge is None or aid in linked:
                    continue
                if cutoff is None or (charge['created_at'] is not None and charge['created_at'] >= cutoff):
                    provisional.add(aid)
        this_term = current | provisional
        rec['total_assessment'] = money(sum((charges[a]['amount'] for a in current if a in charges), zero))
        payments = discounts = verified_paid = held = zero
        unverified = 0
        for p in by_student.get(suid, []):
            amt, aid = money(p['amount_paid']), p['assessment_id']
            if aid in later:
                continue
            down_payment_here = aid is None and p['dp_term_id'] is not None
            if down_payment_here and p['dp_term_id'] != term_id:
                continue
            if down_payment_here:
                held += amt
            is_credit = p['category_method'] in CREDIT_METHODS
            if aid is None and not down_payment_here:
                continue
            if aid in this_term or down_payment_here:
                if is_credit:
                    if p['category_method'] != 'Waiver':
                        discounts += amt
                else:
                    if not (down_payment_here and ea is None):
                        payments += amt
                    if amt > 0 and not p['is_reversed']:
                        if p['verification'] == 'verified':
                            verified_paid += amt
                        else:
                            unverified += 1
        rec['payments'] = money(payments)
        rec['discounts'] = money(discounts)
        rec['enrollment_paid'] = money(payments + (held if ea is None else zero))
        rec['verified_payments'] = money(verified_paid)
        rec['unverified_count'] = unverified
    return out


SA_POLICY_MESSAGE = 'Student Assistant this term: no enrollment down payment required.'


def check_policy(student_user_id, term_id, s=None):
    """Does the student meet the configured enrollment payment policy?
    Returns (satisfied: bool, explanation: str).

    2026-12: in 'minimum' mode the amount is the down payment Accounting requires of THIS
    enrollment (student > program > term requirement, else the policy minimum). An active
    deferred payment / payment arrangement (financial exception) satisfies the payment
    requirement without being a payment. In 'clearance' mode the line is an approval and
    only Accounting's clearance (or the Registrar's approval override) applies."""
    s = s or summary(student_user_id, term_id)
    pol = get_policy()
    deferral = active_deferral(student_user_id, term_id)

    def deferred(why):
        if deferral is None:
            return False, why
        return True, '%s: %s #%s authorized by %s (not a payment).' % (why.rstrip('.'), deferral['label'], deferral['id'], deferral['by'])
    # 2026-12: the minimum down payment set on the Assessments page is THE enrollment
    # requirement, whatever the legacy payment policy says. A recorded down payment counts
    # at once (no separate verification); paying it lets the Registrar enroll the student.
    dp_rule = required_down_payment(student_user_id, term_id)
    # 2026-12-D (F8): Accounting tagged the student as Student Assistant for this term - the
    # enrollment down payment is waived, so the payment requirement does not block enrollment.
    if dp_rule is not None and dp_rule.get('source') == 'student_assistant':
        return True, SA_POLICY_MESSAGE
    if dp_rule is not None and dp_rule.get('source') == 'rule':
        counted = s.get('enrollment_paid', s['payments']) + s['discounts']
        ok = counted >= dp_rule['amount']
        why = f'{peso(counted)} paid of the {peso(dp_rule["amount"])} down payment.'
        return (True, why) if ok else deferred(why)
    if pol['mode'] == 'clearance':
        # Accounting's explicit decision; it does not depend on a generated assessment.
        row = _q("SELECT is_approved_by_accounting FROM student_enrollment_records WHERE student_user_id = :s AND academic_term_id = :t",
                 s=student_user_id, t=term_id).fetchone()
        ok = bool(row and row[0])
        return ok, ('Accounting has cleared the student.' if ok else 'Waiting for accounting clearance.')
    counted = s['verified_payments'] if pol['require_verification'] else s.get('enrollment_paid', s['payments'])
    note = ' (verified payments only)' if pol['require_verification'] else ''
    if s['assessment'] is None and pol['mode'] == 'full':
        return deferred(ASSESSMENT_NOT_GENERATED + ': the official assessment is generated at enrollment, so the '
                        '"Full payment" policy cannot be met before it. Accounting should switch the enrollment '
                        'payment policy to "Minimum down payment".')
    if pol['mode'] == 'full':
        left = max(s['total_assessment'] + s['previous_balance'] - s['discounts'] - counted, money(0))
        return (True, f'Fully paid{note}.') if left <= 0 else deferred(f'{peso(left)} still to pay{note}.')
    if pol['mode'] == 'partial':
        return (True, f'Payment received{note}.') if counted > 0 else deferred(f'No payment yet{note}.')
    req = required_down_payment(student_user_id, term_id)
    if req is None:
        return deferred('The required down payment is not configured for this term.')
    ok = counted + s['discounts'] >= req['amount']
    why = f'{peso(counted + s["discounts"])} paid of the {peso(req["amount"])} down payment{note}.'
    return (True, why) if ok else deferred(why)


def enrollment_requirement(student_user_id, term_id, s=None):
    """What the student still has to do at Accounting/Cashier before the Registrar can
    check them in, in plain words (for the cashier's page and the student's dashboard).

    Returns {'mode', 'ok', 'why', 'required' (Decimal or None), 'paid', 'still_to_pay' (Decimal or None),
             'message' (for the student), 'deferral'}."""
    s = s or summary(student_user_id, term_id)
    pol = get_policy()
    ok, why = check_policy(student_user_id, term_id, s)
    counted = s['verified_payments'] if pol['require_verification'] else s.get('enrollment_paid', s['payments'])
    paid = counted + s['discounts']
    required = still = None
    deferral = active_deferral(student_user_id, term_id)
    # 2026-12: the minimum set on the Assessments page wins over the legacy policy.
    dp_rule = required_down_payment(student_user_id, term_id)
    if dp_rule is not None and dp_rule.get('source') == 'student_assistant':
        return {'mode': pol['mode'], 'label': 'Enrollment down payment', 'ok': True, 'why': why,
                'required': money(0), 'paid': paid, 'still_to_pay': None,
                'message': 'You are a Student Assistant this term: no enrollment down payment is required.',
                'verified_only': False, 'deferral': None, 'student_assistant': True}
    if dp_rule is not None and dp_rule.get('source') == 'rule':
        recorded = s.get('enrollment_paid', s['payments']) + s['discounts']
        required = dp_rule['amount']
        still = max(required - recorded, money(0))
        msg = ('Down payment of %s is complete.' % peso(required) if still == 0 else
               'Pay at least %s at the Cashier before you can be enrolled (still to pay: %s).'
               % (peso(required), peso(still)))
        if deferral is not None and still:
            msg += ' Your payment requirement is deferred (%s), so it does not stop your enrollment.' % deferral['label'].lower()
        return {'mode': 'minimum', 'label': 'Enrollment down payment', 'ok': still == 0, 'why': why,
                'required': required, 'paid': recorded, 'still_to_pay': None if still == 0 else still,
                'message': msg, 'verified_only': False, 'deferral': deferral}
    if pol['mode'] == 'minimum':
        req = required_down_payment(student_user_id, term_id)
        if req is not None:
            required = req['amount']
            still = max(required - paid, money(0))
            msg = ('Down payment of %s is complete.' % peso(required) if still == 0 else
                   'Pay at least %s at the Cashier before you can be enrolled (still to pay: %s).' % (peso(required), peso(still)))
        else:
            msg = 'The required down payment for this term is not configured yet. Please check with Accounting.'
    elif pol['mode'] == 'full':
        if s['assessment'] is not None:
            required = s['total_assessment'] + s['previous_balance'] - s['discounts']
            still = max(required - counted, money(0))
        msg = ('Your assessment is fully paid.' if ok else
               ('Pay your full assessment at the Cashier before you can be enrolled (still to pay: %s).' % peso(still)
                if still is not None else ASSESSMENT_NOT_GENERATED + '. Your assessment is prepared when you are enrolled.'))
    elif pol['mode'] == 'partial':
        msg = ('Your payment has been received.' if counted > 0 else
               'Make a payment toward your assessment at the Cashier before you can be enrolled.')
    else:
        msg = 'Accounting has cleared your account.' if ok else 'Accounting must clear your account before you can be enrolled.'
    if deferral is not None and pol['mode'] != 'clearance' and still:
        msg += ' Your payment requirement is deferred (%s), so it does not stop your enrollment.' % deferral['label'].lower()
    if pol['require_verification'] and not ok and s['unverified_count']:
        msg += ' Payments are counted once Accounting has verified them.'
    return {'mode': pol['mode'], 'label': pol['label'], 'ok': ok, 'why': why, 'required': required,
            'paid': paid, 'still_to_pay': still, 'message': msg, 'verified_only': pol['require_verification'],
            'deferral': deferral if pol['mode'] != 'clearance' else None}


# ---------------------------------------------------------------------------
# payments
# ---------------------------------------------------------------------------

def new_submission_token():
    return secrets.token_hex(16)


def resync_assessment(assessment_id):
    """amount_paid / balance / status recomputed from the payment rows.

    2026-12: for a charge of a term assessment the whole term account is recomputed, because a
    payment beyond its own charge is allocated to the term's other charges (allocate_group).
    A single charge's amount_paid is the money linked to it, as before."""
    group = _group_members(assessment_id)
    amounts, linked = _linked_totals(group)
    if not amounts:
        return
    if len(group) > 1:
        alloc, left = allocate_group([(k, amounts.get(k, Decimal('0.00'))) for k in group], linked)
        if left > 0:                      # beyond the whole term: kept on the payable charge (unapplied credit)
            alloc[group[0]] += left
    else:
        alloc = {group[0]: linked.get(group[0], Decimal('0.00'))}
    for k in group:
        if k not in amounts:
            continue
        total, paid = amounts[k], alloc[k]
        balance = max(Decimal('0.00'), total - paid)
        status = 'paid' if paid >= total and total > 0 else ('partial' if paid > 0 else 'unpaid')
        _q("UPDATE assessments SET amount_paid = :p, balance = :b, status = :s WHERE id = :a", p=paid, b=balance, s=status, a=k)


def _payment_input(actor, amount, payment_date, method, receipt_number, token):
    """Checks shared by every way of taking money. Returns (duplicate_payment_id or None, amt, date, receipt)."""
    if not token or not re.fullmatch(r'[0-9a-f]{32}', str(token)):
        raise FinanceError('This payment form has expired. Reload the page and enter the payment again.')
    try:
        with db.session.begin_nested():
            db.session.add(PaymentSubmission(token=token, submitted_by=actor.name, created_at=now_ph()))
            db.session.flush()
    except IntegrityError:
        prior = db.session.get(PaymentSubmission, token)
        return ('dup', prior.payment_id if prior else None), None, None, None
    # A payment MAY carry centavos: a balance created by an older fee rule can end in
    # .50 / .75, and the student must be able to settle it exactly. The cashier's form
    # only offers whole-peso input; this keeps existing centavo balances payable.
    amt = money(amount)
    if amt <= 0:
        raise FinanceError('Payment amount must be greater than zero.')
    try:
        pdate = datetime.strptime(str(payment_date), '%Y-%m-%d').date()
    except ValueError:
        raise FinanceError('Enter a valid payment date.')
    if pdate > today_ph():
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
        _claim_receipt_number(actor, receipt_number)
    return None, amt, pdate, receipt_number


def _claim_receipt_number(actor, receipt_number):
    """2026-12-E (BUG-E01): the SELECT above cannot see a payment another cashier is saving at the same
    moment (check-then-insert race). Inserting the O.R. number into receipt_number_guards (PRIMARY KEY)
    makes the second transaction wait for the first and then fail cleanly. Skipped before migration 0032."""
    from website.schema_guard import table_exists
    if not table_exists('receipt_number_guards'):
        return
    try:
        with db.session.begin_nested():
            _q("INSERT INTO receipt_number_guards (receipt_number, created_by, created_at) VALUES (:r, :b, :t)",
               r=receipt_number, b=actor.name, t=now_ph())
    except IntegrityError:
        raise FinanceError(f'Official receipt no. {receipt_number} was just used by another payment. Check the receipt booklet.')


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
    # 2026-12: a term's other assessment fees are part of the Tuition - one balance for the term
    _, remaining = group_balance(assessment_id)
    label = a['description'] if len(_group_members(assessment_id)) == 1 else \
        '%s (incl. other assessment fees)' % a['description']
    if remaining <= 0:
        raise FinanceError(f"'{label}' is already fully paid.")
    if amt > remaining:
        raise FinanceError(f"Payment of {peso(amt)} exceeds the remaining balance of {peso(remaining)} for '{label}'.")
    res = _q("INSERT INTO payments (student_id, assessment_id, amount_paid, payment_date, payment_method, remark, receipt_number, cashier_username) "
             "VALUES (:s, :a, :amt, :d, :m, :r, :o, :c)", s=applicant_id, a=assessment_id, amt=amt, d=pdate, m=method,
             r=(remark or '')[:100] or None, o=receipt_number, c=actor.name)
    pid = res.lastrowid
    db.session.get(PaymentSubmission, token).payment_id = pid
    resync_assessment(assessment_id)
    _audit('record_payment', actor, applicant_id=applicant_id, payment_id=pid,
           details={'assessment': a['description'], 'amount': amt, 'method': method, 'receipt_number': receipt_number})
    return pid, False


def apply_organization_discount(actor, applicant_id, org_discount_id, amount, organization_name):
    """Record an organization discount (a credit) against the term account that owes the most.

    The credit is capped at what that term still owes: a discount larger than the balance
    clears it, and the remainder is NOT recorded - there is no unapplied excess left over.
    Returns (payment_id, applied_amount)."""
    from website.models import StudentDiscountApplied
    if actor.role not in ('cashier', 'accounting'):
        raise FinanceError('Only cashier or accounting personnel can apply discounts.')
    amt = whole_money(amount, 'discount amount')
    if amt <= 0:
        raise FinanceError('The organization discount must be greater than zero.')
    # 2026-12-G (BUG-G05): one discount per student and organization, even on a double click or with two
    # cashiers: serialise on the student's row, then check with a LOCKING read (a plain SELECT would
    # still read the transaction's first snapshot and miss the discount the other request just saved).
    _q("SELECT applicant_id FROM applicants WHERE applicant_id = :a FOR UPDATE", a=applicant_id)
    if org_discount_id is not None and _q("SELECT id FROM student_discounts_applied WHERE student_id = :s "
                                          "AND org_discount_id = :o LIMIT 1 FOR UPDATE",
                                          s=applicant_id, o=org_discount_id).fetchone():
        raise FinanceError('This organization discount was already applied to the student.')
    accounts = payable_accounts([r[0] for r in _q(
        "SELECT id FROM assessments WHERE student_id = :s", s=applicant_id)])
    best = max((a for a in accounts if a['balance'] > 0), key=lambda a: a['balance'], default=None)
    if best is None:
        raise FinanceError('The student has no unpaid assessment to apply the discount to.')
    applied = min(amt, money(best['balance']))
    res = _q("INSERT INTO payments (student_id, assessment_id, amount_paid, payment_date, payment_method, remark, cashier_username) "
             "VALUES (:s, :a, :amt, :d, 'Discount', :r, :c)",
             s=applicant_id, a=best['id'], amt=applied, d=today_ph(),
             r=('Org Discount: %s' % (organization_name or 'Organization'))[:100], c=actor.name)
    pid = res.lastrowid
    db.session.add(StudentDiscountApplied(student_id=applicant_id, org_discount_id=org_discount_id,
                                          applied_by=actor.name))
    resync_assessment(best['id'])
    _audit('apply_organization_discount', actor, applicant_id=applicant_id, payment_id=pid,
           details={'organization': organization_name, 'org_discount_id': org_discount_id,
                    'rule_amount': amt, 'applied': applied, 'unused': amt - applied,
                    'charge': best['description'], 'term': best['term_label']})
    return pid, applied


# ---------------------------------------------------------------------------
# 2026-12-C (CR-3): the Garciano voucher covers the FULL tuition of the term
# ---------------------------------------------------------------------------
# The voucher is a CREDIT (payment_method 'Voucher'), never money received. Its amount is
# computed by the system: the term's tuition minus the credits (discount / voucher / waiver,
# net of reversals) already on the Tuition Fee charge(s). It is linked to the Tuition Fee and,
# being at most what the credits have left of the tuition, never spills onto another fee.
# Cash already paid on the tuition (e.g. the down payment) is then beyond the tuition and
# flows to the term's other fees (allocate_group) - the student never loses it; only money
# beyond the WHOLE term is shown as unapplied credit.
# Eligibility is unchanged: Garciano (residency_of = 'resident') students; one voucher per
# student and term (voucher_returns).

VOUCHER_ROLES = ('cashier', 'accounting')
VOUCHER_REMARK = 'Voucher - Tuition Fee (full)'
VOUCHER_LABEL = 'Voucher \u2013 Tuition Fee (full)'
_CREDIT_NET_ON = ("SELECT COALESCE(SUM(p.amount_paid), 0) FROM payments p "
                  "LEFT JOIN payment_reversals rv ON rv.reversal_payment_id = p.id "
                  "LEFT JOIN payments o ON o.id = rv.payment_id "
                  "WHERE p.assessment_id IN :ids AND COALESCE(o.payment_method, p.payment_method) IN ('Discount', 'Voucher', 'Waiver')")


def voucher_amount(tuition, credits_on_tuition):
    """Pure: what the voucher covers = the tuition not yet covered by credits (never < 0)."""
    return max(money(tuition) - money(credits_on_tuition), Decimal('0.00'))


def voucher_coverage(form, tuition_items, tuition_total):
    """2026-12-E (CR-3b): how much of the term's tuition the Garciano voucher may cover.

    Regular student (no back subject on the form): the whole tuition (unchanged).
    Irregular student: only the tuition of the NORMAL subjects (advanced subjects count as
    normal); the tuition of the BACK subjects (registration.back_subjects - the one shared
    definition) stays payable. normal units x the rate stored on the assessment's unit tuition.
    A flat (legacy) tuition without a rate cannot be split: the whole tuition, flagged.
    Returns {'rule', 'covered_tuition', 'normal_units', 'back_units', 'back_tuition', 'back_codes'}."""
    tuition_total = money(tuition_total)
    out = {'rule': 'full_tuition', 'covered_tuition': tuition_total, 'normal_units': None,
           'back_units': Decimal('0'), 'back_tuition': Decimal('0.00'), 'back_codes': []}
    from website import feature_flags
    if form is None or not feature_flags.enabled('cr3b_irregular_voucher'):
        return out
    from website.registration.back_subjects import split_form
    sp = split_form(form)
    out['normal_units'] = sp['normal_units']
    if sp['back_units'] <= 0:
        return out
    out.update(back_units=sp['back_units'], back_codes=sp['back_codes'])
    unit = next((i for i in tuition_items if i.rate_per_unit is not None), None)
    if unit is None:
        out['rule'] = 'full_tuition_legacy_rate'
        return out
    covered = min(unit_tuition_amount(sp['normal_units'], money(unit.rate_per_unit)), tuition_total)
    out.update(rule='normal_subjects_only', covered_tuition=covered, back_tuition=tuition_total - covered)
    return out


def tuition_split(student_user_id, term_id):
    """2026-12-E (CR-3b): 'Tuition - regular subjects' / 'Tuition - back subjects' for the SOA and the
    printed regform, so an irregular Garciano student sees why tuition is still owed after the
    voucher. Display only (the charge itself is one Tuition Fee). None when the form has no back
    subject, there is no unit-based tuition, or the flag is off."""
    from website import feature_flags
    if not student_user_id or not term_id or not feature_flags.enabled('cr3b_irregular_voucher'):
        return None
    ea = EnrollmentAssessment.query.filter_by(student_user_id=student_user_id, academic_term_id=term_id).first()
    form = RegistrationForm.query.filter_by(student_user_id=student_user_id, academic_term_id=term_id).first()
    if ea is None or form is None:
        return None
    items = [i for i in ea.items if is_tuition(i.description)]
    unit = next((i for i in items if i.rate_per_unit is not None), None)
    if unit is None:
        return None
    total = money(_q("SELECT COALESCE(SUM(total_amount), 0) FROM assessments WHERE id IN :ids",
                     ids=[i.assessment_id for i in items]).scalar())
    cov = voucher_coverage(form, items, total)
    if cov['rule'] != 'normal_subjects_only':
        return None
    return {'regular_units': cov['normal_units'], 'regular_amount': cov['covered_tuition'],
            'back_units': cov['back_units'], 'back_amount': cov['back_tuition'], 'back_codes': cov['back_codes'],
            'rate': money(unit.rate_per_unit)}


def voucher_amount_for(tuition, credits_on_tuition, covered_tuition):
    """Pure: the voucher = the tuition not yet covered by credits, but never more than the part of
    the tuition the voucher may cover (CR-3b), never below 0."""
    return max(min(voucher_amount(tuition, credits_on_tuition), money(covered_tuition)), Decimal('0.00'))


def voucher_returned(applicant_id, term, locking=False):
    return _q("SELECT id, amount, returned_by, returned_at FROM voucher_returns WHERE student_id = :s "
              "AND school_year = :y AND semester = :m ORDER BY id LIMIT 1" + (" FOR UPDATE" if locking else ""),
              s=applicant_id, y=term.year_name, m=term.semester).mappings().first()


def voucher_quote(applicant_id, term, locking=False):
    """What a voucher for this student and term would be. Read-only.

    locking=True (apply_voucher, after the applicant row lock): the voucher return, the tuition and
    the credits are read with LOCKING reads. 2026-12-G (BUG-G04): under MySQL's REPEATABLE READ a
    plain SELECT after the lock still reads the snapshot taken at the transaction's FIRST read -
    from before another cashier's voucher was committed - so the 'already returned' check passed
    and a second voucher was recorded. A locking read always sees the latest committed rows.
    Returns {'ok', 'message', 'amount', 'tuition', 'credits', 'charge_id', 'description', 'units',
             'rate', 'returned'}."""
    out = {'ok': False, 'message': None, 'amount': Decimal('0.00'), 'tuition': Decimal('0.00'),
           'credits': Decimal('0.00'), 'charge_id': None, 'description': None, 'units': None, 'rate': None,
           'returned': None, 'coverage': None}
    app = _q("SELECT applicant_id, student_user_id, permanent_address_city_municipality FROM applicants "
             "WHERE applicant_id = :a", a=applicant_id).mappings().first()
    if not app or not app['student_user_id']:
        out['message'] = 'Student not found.'
        return out
    if term is None:
        out['message'] = 'Choose an academic term.'
        return out
    out['returned'] = voucher_returned(applicant_id, term, locking=locking)
    from website.garciano import is_garciano
    if not is_garciano(dict(app)):
        out['message'] = 'Only Garciano students (permanent address in Padre Garcia) receive the voucher.'
        return out
    ea = EnrollmentAssessment.query.filter_by(student_user_id=app['student_user_id'], academic_term_id=term.id).first()
    if ea is None:
        out['message'] = 'Not assessed for %s %s yet (the assessment is generated at enrollment).' % (term.year_name, term.semester)
        return out
    items = sorted((i for i in ea.items if is_tuition(i.description)), key=lambda i: i.id or 0)
    if not items:
        out['message'] = 'No Tuition Fee on the %s %s assessment yet (Tuition per Unit).' % (term.year_name, term.semester)
        return out
    ids = [i.assessment_id for i in items]
    amounts = {r[0]: money(r[1]) for r in _q("SELECT id, total_amount FROM assessments WHERE id IN :ids" + (" FOR UPDATE" if locking else ""), ids=ids)}
    out['tuition'] = sum(amounts.values(), Decimal('0.00'))
    out['credits'] = money(_q(_CREDIT_NET_ON + (" FOR UPDATE" if locking else ""), ids=ids).scalar())
    form = RegistrationForm.query.filter_by(student_user_id=app['student_user_id'], academic_term_id=term.id).first()
    out['coverage'] = voucher_coverage(form, items, out['tuition'])          # 2026-12-E (CR-3b)
    out['amount'] = voucher_amount_for(out['tuition'], out['credits'], out['coverage']['covered_tuition'])
    unit = next((i for i in items if i.rate_per_unit is not None), None)
    if unit is not None:
        out['units'], out['rate'] = unit.units, money(unit.rate_per_unit)
    out['charge_id'] = _group_members(ids[0])[0]          # the term account's first Tuition Fee charge
    out['description'] = '; '.join(i.description for i in items)
    if out['returned']:
        out['message'] = 'Voucher already returned for %s %s.' % (term.year_name, term.semester)
        return out
    if out['amount'] <= 0:
        out['message'] = (('Every subject on the %s %s registration form is a back subject; the voucher covers the tuition '
                           'of normal subjects only.' % (term.year_name, term.semester))
                          if out['coverage']['covered_tuition'] <= 0 else
                          'The tuition of %s %s is already fully covered by credits.' % (term.year_name, term.semester))
        return out
    out['ok'] = True
    return out


def voucher_quotes_bulk(applicant_ids, term):
    """voucher_quote() for MANY students with a fixed number of queries (2026-12 perf).

    The voucher page used to run voucher_quote() per Garciano student (~16 queries each:
    applicant + address + voucher return + assessment + items + amounts + credits + group)."""
    ids = [int(a) for a in (applicant_ids or []) if a]
    out = {}
    if not ids:
        return out

    def blank():
        return {'ok': False, 'message': None, 'amount': Decimal('0.00'), 'tuition': Decimal('0.00'),
                'credits': Decimal('0.00'), 'charge_id': None, 'description': None, 'units': None, 'rate': None,
                'returned': None, 'coverage': None}

    if term is None:
        for a in ids:
            q = blank()
            q['message'] = 'Choose an academic term.'
            out[a] = q
        return out
    apps = {r['applicant_id']: dict(r) for r in _q(
        "SELECT applicant_id, student_user_id, permanent_address_city_municipality FROM applicants "
        "WHERE applicant_id IN :ids", ids=ids).mappings()}
    from website.garciano import address_table_ready, is_garciano
    addresses = {}
    if address_table_ready():
        for r in _q("SELECT applicant_id, city_code, city_name, province_name FROM applicant_addresses "
                    "WHERE applicant_id IN :ids", ids=ids).mappings():
            addresses[r['applicant_id']] = dict(r)
    returned = {}
    for r in _q("SELECT student_id, id, amount, returned_by, returned_at FROM voucher_returns "
                "WHERE school_year = :y AND semester = :m AND student_id IN :ids ORDER BY id",
                y=term.year_name, m=term.semester, ids=ids).mappings():
        returned.setdefault(r['student_id'], dict(r))
    suids = {a['student_user_id'] for a in apps.values() if a.get('student_user_id')}
    eas = {}
    if suids:
        for e in EnrollmentAssessment.query.filter(EnrollmentAssessment.academic_term_id == term.id,
                                                   EnrollmentAssessment.student_user_id.in_(suids)) \
                .order_by(EnrollmentAssessment.id).all():
            eas.setdefault(e.student_user_id, e)
    items = {}
    if eas:
        for it in EnrollmentAssessmentItem.query.filter(
                EnrollmentAssessmentItem.enrollment_assessment_id.in_([e.id for e in eas.values()])) \
                .order_by(EnrollmentAssessmentItem.id).all():
            items.setdefault(it.enrollment_assessment_id, []).append(it)
    tuition_ids = [it.assessment_id for rows in items.values() for it in rows if is_tuition(it.description)]
    amounts = {r[0]: money(r[1]) for r in _q("SELECT id, total_amount FROM assessments WHERE id IN :ids",
                                             ids=tuition_ids)} if tuition_ids else {}
    credits = {r[0]: money(r[1]) for r in _q(
        "SELECT p.assessment_id, COALESCE(SUM(p.amount_paid), 0) FROM payments p "
        "LEFT JOIN payment_reversals rv ON rv.reversal_payment_id = p.id "
        "LEFT JOIN payments o ON o.id = rv.payment_id "
        "WHERE p.assessment_id IN :ids AND COALESCE(o.payment_method, p.payment_method) IN ('Discount', 'Voucher', 'Waiver') "
        "GROUP BY p.assessment_id", ids=tuition_ids)} if tuition_ids else {}
    # 2026-12-E (CR-3b): the registration forms (with their lines) of these students, in one query
    forms = {}
    if suids:
        from sqlalchemy.orm import selectinload
        for f in RegistrationForm.query.options(selectinload(RegistrationForm.lines)).filter(
                RegistrationForm.academic_term_id == term.id, RegistrationForm.student_user_id.in_(suids)).all():
            forms[f.student_user_id] = f

    for a in ids:
        q = blank()
        out[a] = q
        app = apps.get(a)
        if not app or not app['student_user_id']:
            q['message'] = 'Student not found.'
            continue
        q['returned'] = returned.get(a)
        if not is_garciano(app, address=addresses.get(a) or {}):
            q['message'] = 'Only Garciano students (permanent address in Padre Garcia) receive the voucher.'
            continue
        ea = eas.get(app['student_user_id'])
        if ea is None:
            q['message'] = 'Not assessed for %s %s yet (the assessment is generated at enrollment).' % (term.year_name, term.semester)
            continue
        tu_items = sorted((it for it in items.get(ea.id, []) if is_tuition(it.description)),
                          key=lambda it: it.id or 0)
        if not tu_items:
            q['message'] = 'No Tuition Fee on the %s %s assessment yet (Tuition per Unit).' % (term.year_name, term.semester)
            continue
        tids = [it.assessment_id for it in tu_items]
        q['tuition'] = sum((amounts.get(i, Decimal('0.00')) for i in tids), Decimal('0.00'))
        q['credits'] = sum((credits.get(i, Decimal('0.00')) for i in tids), Decimal('0.00'))
        q['coverage'] = voucher_coverage(forms.get(app['student_user_id']), tu_items, q['tuition'])
        q['amount'] = voucher_amount_for(q['tuition'], q['credits'], q['coverage']['covered_tuition'])
        unit = next((it for it in tu_items if it.rate_per_unit is not None), None)
        if unit is not None:
            q['units'], q['rate'] = unit.units, money(unit.rate_per_unit)
        q['charge_id'] = tids[0]
        q['description'] = '; '.join(it.description for it in tu_items)
        if q['returned']:
            q['message'] = 'Voucher already returned for %s %s.' % (term.year_name, term.semester)
            continue
        if q['amount'] <= 0:
            q['message'] = (('Every subject on the %s %s registration form is a back subject; the voucher covers the tuition '
                             'of normal subjects only.' % (term.year_name, term.semester))
                            if q['coverage']['covered_tuition'] <= 0 else
                            'The tuition of %s %s is already fully covered by credits.' % (term.year_name, term.semester))
            continue
        q['ok'] = True
    return out


def apply_voucher(actor, applicant_id, term_id, token=None):
    """Record the Garciano voucher for one student and term: a 'Voucher' credit on the Tuition Fee
    equal to the tuition not yet covered by credits (computed, never typed). One per student
    and term. Returns (payment_id, amount, duplicate)."""
    if actor.role not in VOUCHER_ROLES:
        raise FinanceError('Only cashier or accounting personnel can return vouchers.')
    if token is not None:
        if not re.fullmatch(r'[0-9a-f]{32}', str(token)):
            raise FinanceError('This voucher form has expired. Reload the page and try again.')
        try:
            with db.session.begin_nested():
                db.session.add(PaymentSubmission(token=token, submitted_by=actor.name, created_at=now_ph()))
                db.session.flush()
        except IntegrityError:
            prior = db.session.get(PaymentSubmission, token)
            return (prior.payment_id if prior else None), None, True
    term = db.session.get(AcademicTerm, int(term_id)) if term_id else None
    if term is None:
        raise FinanceError('Choose a specific academic year and semester.')
    # serialises vouchers / payments of one student (one voucher per term even on a double click)
    _q("SELECT applicant_id FROM applicants WHERE applicant_id = :a FOR UPDATE", a=applicant_id)
    q = voucher_quote(applicant_id, term, locking=True)          # 2026-12-G (BUG-G04): latest rows, not the snapshot
    if not q['ok']:
        raise FinanceError(q['message'] or 'The voucher cannot be applied.')
    _q("INSERT INTO voucher_returns (student_id, school_year, semester, returned_by, amount) VALUES (:s, :y, :m, :b, :a)",
       s=applicant_id, y=term.year_name, m=term.semester, b=actor.name, a=q['amount'])
    res = _q("INSERT INTO payments (student_id, assessment_id, amount_paid, payment_date, payment_method, remark, cashier_username) "
             "VALUES (:s, :a, :amt, :d, 'Voucher', :r, :c)", s=applicant_id, a=q['charge_id'], amt=q['amount'],
             d=today_ph(), r=VOUCHER_REMARK, c=actor.name)
    pid = res.lastrowid
    if token is not None:
        db.session.get(PaymentSubmission, token).payment_id = pid
    resync_assessment(q['charge_id'])
    _audit('apply_voucher', actor, applicant_id=applicant_id, payment_id=pid,
           details={'term': '%s %s' % (term.year_name, term.semester), 'amount': q['amount'], 'tuition': q['tuition'],
                    'credits_before': q['credits'], 'units': q['units'], 'rate_per_unit': q['rate'],
                    'charge': q['description'],
                    'rule': (q['coverage'] or {}).get('rule'),                       # 2026-12-E (CR-3b)
                    'back_units': (q['coverage'] or {}).get('back_units'),
                    'back_tuition_payable': (q['coverage'] or {}).get('back_tuition'),
                    'back_subjects': (q['coverage'] or {}).get('back_codes')})
    return pid, q['amount'], False


# ---------------------------------------------------------------------------
# 2026-12-E (CR-3b): vouchers returned BEFORE the irregular rule - preview + Accounting adjustment
# ---------------------------------------------------------------------------

def _active_voucher_payments(applicant_ids, term, locking=False):
    """Voucher credits (not reversed, not reversal rows) on the student's term tuition."""
    from website.models import EnrollmentAssessment as _EA  # noqa: F401
    return [dict(r) for r in _q("""
        SELECT p.id, p.student_id, p.assessment_id, p.amount_paid, p.payment_date, p.cashier_username
        FROM payments p
        JOIN enrollment_assessment_items ei ON ei.assessment_id = p.assessment_id
        JOIN enrollment_assessments ee ON ee.id = ei.enrollment_assessment_id
        WHERE p.student_id IN :aids AND ee.academic_term_id = :t AND p.payment_method = 'Voucher' AND p.amount_paid > 0
          AND NOT EXISTS (SELECT 1 FROM payment_reversals r WHERE r.payment_id = p.id)
        ORDER BY p.id""" + (" FOR UPDATE" if locking else ""), aids=applicant_ids, t=term.id).mappings()]


def irregular_voucher_check(student_user_id, term, locking=False):
    """Read-only: for a student whose voucher is already returned this term, what the CR-3b rule
    would give. None when nothing differs. {'payment_id', 'current', 'rule_amount', 'difference', 'coverage', ...}"""
    aids = _student_applicant_ids(student_user_id)
    if not aids or term is None:
        return None
    vouchers = _active_voucher_payments(aids, term, locking=locking)
    if not vouchers:
        return None
    ea = EnrollmentAssessment.query.filter_by(student_user_id=student_user_id, academic_term_id=term.id).first()
    form = RegistrationForm.query.filter_by(student_user_id=student_user_id, academic_term_id=term.id).first()
    if ea is None or form is None:
        return None
    items = sorted((i for i in ea.items if is_tuition(i.description)), key=lambda i: i.id or 0)
    ids = [i.assessment_id for i in items]
    if not ids:
        return None
    tuition = money(_q("SELECT COALESCE(SUM(total_amount), 0) FROM assessments WHERE id IN :ids", ids=ids).scalar())
    cov = voucher_coverage(form, items, tuition)
    if cov['rule'] != 'normal_subjects_only':
        return None
    current = sum((money(v['amount_paid']) for v in vouchers), Decimal('0.00'))
    other_credits = money(_q(_CREDIT_NET_ON + (" FOR UPDATE" if locking else ""), ids=ids).scalar()) - current
    rule_amount = voucher_amount_for(tuition, other_credits, cov['covered_tuition'])
    if rule_amount >= current:
        return None
    return {'payment_id': vouchers[-1]['id'], 'payment_ids': [v['id'] for v in vouchers], 'current': current,
            'rule_amount': rule_amount, 'difference': current - rule_amount, 'coverage': cov, 'tuition': tuition,
            'returned_on': vouchers[-1]['payment_date'], 'returned_by': vouchers[-1]['cashier_username']}


def irregular_voucher_preview(term):
    """Read-only report (Accounting): irregular Garciano students whose voucher, returned before the
    rule, also covered back-subject tuition - current voucher, the rule's amount, the difference.
    Nothing is changed; Accounting decides per student (adjust_irregular_voucher)."""
    if term is None:
        return []
    out = []
    rows = _q("SELECT DISTINCT a.student_user_id, a.applicant_id, a.first_name, a.last_name, a.old_student_id, a.control_number "
              "FROM voucher_returns v JOIN applicants a ON a.applicant_id = v.student_id "
              "WHERE v.school_year = :y AND v.semester = :m AND a.student_user_id IS NOT NULL",
              y=term.year_name, m=term.semester).mappings()
    for r in rows:
        chk = irregular_voucher_check(r['student_user_id'], term)
        if chk:
            out.append(dict(chk, student_user_id=r['student_user_id'], applicant_id=r['applicant_id'],
                            name='%s, %s' % (r['last_name'] or '', r['first_name'] or ''),
                            student_number=r['old_student_id'] or r['control_number'] or ''))
    out.sort(key=lambda x: x['name'].lower())
    return out


def adjust_irregular_voucher(actor, student_user_id, term_id, reason, token=None):
    """Accounting's decision for ONE already-returned voucher: the voucher credit is reversed (kept)
    and a new voucher credit of the rule's amount is recorded (PaymentRevision) - never an edit.
    When the rule gives 0 (only back subjects) the voucher is only reversed. Returns the new amount."""
    if (actor.role or '').strip().lower() != 'accounting':
        raise FinanceError('Only Accounting can adjust a voucher that was already returned.')
    reason = (reason or '').strip()
    if len(reason) < 5:
        raise FinanceError('Give the reason for the voucher adjustment.')
    if token is not None:
        if not re.fullmatch(r'[0-9a-f]{32}', str(token)):
            raise FinanceError('This form has expired. Reload the page and try again.')
        try:
            with db.session.begin_nested():
                db.session.add(PaymentSubmission(token=token, submitted_by=actor.name, created_at=now_ph()))
                db.session.flush()
        except IntegrityError:
            return None
    term = db.session.get(AcademicTerm, int(term_id)) if term_id else None
    aids = _student_applicant_ids(student_user_id)
    if term is None or not aids:
        raise FinanceError('Student or term not found.')
    _q("SELECT applicant_id FROM applicants WHERE applicant_id = :a FOR UPDATE", a=aids[-1])
    chk = irregular_voucher_check(student_user_id, term, locking=True)     # 2026-12-G (BUG-G04): latest rows
    if chk is None:
        raise FinanceError('Nothing to adjust: the voucher already follows the rule (or was changed meanwhile).')
    if len(chk['payment_ids']) != 1:
        raise FinanceError('This student has more than one voucher credit for the term; correct it in the payment history.')
    p = _payment(chk['payment_id'])
    text_reason = 'CR-3b back subjects not covered: ' + reason
    if chk['rule_amount'] <= 0:
        reverse_payment(actor, chk['payment_id'], text_reason)
    else:
        _revise_credit(actor, chk['payment_id'], p, chk['rule_amount'], text_reason)
    _audit('voucher_adjust_irregular', actor, applicant_id=p['student_id'], payment_id=chk['payment_id'],
           details={'term_id': term.id, 'previous_amount': chk['current'], 'new_amount': chk['rule_amount'],
                    'difference': chk['difference'], 'back_units': chk['coverage']['back_units'],
                    'back_subjects': chk['coverage']['back_codes'], 'reason': reason})
    return chk['rule_amount']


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
                                       verified_role=actor.role, verified_at=now_ph(), notes=(notes or '').strip()[:255] or None))
    _audit('verify_payment', actor, applicant_id=p['student_id'], payment_id=payment_id,
           details={'amount': p['amount_paid'], 'receipt_number': p['receipt_number'], 'notes': notes})


def _payment_term(assessment_id):
    """The academic term of the term account a charge belongs to, or None."""
    if not assessment_id:
        return None
    r = _q("""
        SELECT at.year_name, at.semester
        FROM enrollment_assessment_items ei
        JOIN enrollment_assessments ee ON ee.id = ei.enrollment_assessment_id
        JOIN academic_terms at ON at.id = ee.academic_term_id
        WHERE ei.assessment_id = :a
        LIMIT 1
    """, a=assessment_id).mappings().first()
    return dict(r) if r else None


def _credit_context(p):
    """What a Discount / Voucher credit was created from, so it can be released when the
    credit is reversed and recreated when it is revised."""
    from website.models import OrganizationDiscount
    method = p.get('payment_method') or ''
    remark = p.get('remark') or ''
    ctx = {'method': method, 'amount': money(p['amount_paid']), 'assessment_id': p['assessment_id'],
           'student_id': p['student_id'], 'remark': remark, 'term': _payment_term(p['assessment_id']),
           'org_id': None, 'org_name': None, 'voucher_return': None}
    if method == 'Discount':
        name = remark.split('Org Discount:', 1)[1].strip() if 'Org Discount:' in remark else ''
        rule = OrganizationDiscount.query.filter_by(name=name).first() if name else None
        if rule is not None:
            ctx['org_id'], ctx['org_name'] = rule.id, rule.name
    elif method == 'Voucher':
        vr = None
        if ctx['term']:                     # 2026-12-C: the voucher return of the credit's own term first
            vr = _q("SELECT id, student_id, school_year, semester, amount FROM voucher_returns "
                    "WHERE student_id = :s AND school_year = :y AND semester = :m ORDER BY id DESC LIMIT 1",
                    s=p['student_id'], y=ctx['term']['year_name'], m=ctx['term']['semester']).mappings().first()
        if vr is None:
            vr = _q("SELECT id, student_id, school_year, semester, amount FROM voucher_returns "
                    "WHERE student_id = :s AND amount = :a ORDER BY id DESC LIMIT 1",
                    s=p['student_id'], a=money(p['amount_paid'])).mappings().first()
        ctx['voucher_return'] = dict(vr) if vr else None
    return ctx


def _release_credit(p, ctx):
    """A reversed credit no longer exists: drop the record that stops it being applied again."""
    from website.models import StudentDiscountApplied
    if ctx['method'] == 'Discount':
        q = StudentDiscountApplied.query.filter_by(student_id=p['student_id'])
        if ctx['org_id']:
            q = q.filter_by(org_discount_id=ctx['org_id'])
        row = q.order_by(StudentDiscountApplied.id.desc()).first()
        if row is not None:
            db.session.delete(row)
    elif ctx['method'] == 'Voucher' and ctx['voucher_return']:
        _q("DELETE FROM voucher_returns WHERE id = :i", i=ctx['voucher_return']['id'])


def _restore_credit(actor, p, ctx, amount):
    """A revised credit keeps its origin (the same organization / voucher return) at the new amount."""
    from website.models import StudentDiscountApplied
    if ctx['method'] == 'Discount' and ctx['org_id']:
        db.session.add(StudentDiscountApplied(student_id=p['student_id'], org_discount_id=ctx['org_id'],
                                              applied_by=actor.name))
    elif ctx['method'] == 'Voucher' and ctx['voucher_return']:
        vr = ctx['voucher_return']
        _q("INSERT INTO voucher_returns (student_id, school_year, semester, returned_by, amount) "
           "VALUES (:s, :y, :sem, :b, :a)",
           s=p['student_id'], y=vr['school_year'], sem=vr['semester'], b=actor.name, a=money(amount))


def reverse_payment(actor, payment_id, reason):
    reason = (reason or '').strip()
    if not reason:
        raise FinanceError('Give the reason for the reversal.')
    p = _payment(payment_id)
    if money(p['amount_paid']) <= 0 or _q("SELECT 1 FROM payment_reversals WHERE reversal_payment_id = :p", p=payment_id).fetchone():
        raise FinanceError('A reversal entry cannot be reversed.')
    if _q("SELECT 1 FROM payment_reversals WHERE payment_id = :p", p=payment_id).fetchone():
        raise FinanceError('This payment was already reversed.')
    credit = _credit_context(p) if p['payment_method'] in CREDIT_METHODS else None
    if p['payment_method'] == 'Waiver':
        from website.models import FinancialException
        exc = FinancialException.query.filter_by(credit_payment_id=payment_id).first()
        if exc is not None and exc.status == 'active':
            if actor.role != 'accounting':
                raise FinanceError('Only accounting personnel can cancel a waiver.')
            exc.status, exc.closed_by, exc.closed_at, exc.close_reason = \
                'cancelled', actor.name, now_ph(), reason[:500]
            _audit('financial_exception_cancelled', actor, applicant_id=p['student_id'],
                   details={'id': exc.id, 'reason': reason})
    verified = db.session.query(PaymentVerification).filter_by(payment_id=payment_id).first()
    if actor.role == 'cashier':
        recorded_today = p['created_at'] is not None and p['created_at'].date() == today_ph()
        if verified or (p['cashier_username'] or '') != actor.name or not recorded_today:
            raise FinanceError('A cashier can only reverse their own unverified payment on the day it was recorded. '
                               'Ask accounting to process this correction.')
    elif actor.role != 'accounting':
        raise FinanceError('Only cashier or accounting personnel can reverse payments.')
    amt = money(p['amount_paid'])
    res = _q("INSERT INTO payments (student_id, assessment_id, amount_paid, payment_date, payment_method, remark, receipt_number, cashier_username) "
             "VALUES (:s, :a, :amt, :d, 'Reversal', :r, NULL, :c)", s=p['student_id'], a=p['assessment_id'], amt=-amt,
             d=today_ph(), r=f"Reversal of #{payment_id}"[:100], c=actor.name)
    rid = res.lastrowid
    db.session.add(PaymentReversal(payment_id=payment_id, reversal_payment_id=rid, reason=reason[:255], reversed_by=actor.name,
                                   reversed_role=actor.role, reversed_at=now_ph()))
    if p['assessment_id']:
        resync_assessment(p['assessment_id'])
    dp = DownPayment.query.filter_by(payment_id=payment_id).first()
    if dp is not None and dp.status == 'held':
        dp.status = 'reversed'
    if dp is not None:
        # the down payment no longer counts: a new one may be taken for the term
        _q("DELETE FROM down_payment_guards WHERE payment_id = :p", p=payment_id)
    if credit is not None:
        _release_credit(p, credit)
    _audit('reverse_payment', actor, applicant_id=p['student_id'], payment_id=payment_id,
           details={'amount': amt, 'reversal_payment_id': rid, 'reason': reason, 'was_verified': bool(verified)})
    return rid


def _revise_credit(actor, payment_id, p, new_amt, reason):
    """Correct the amount of a Discount / Voucher credit.

    The original credit is reversed (both rows are kept) and a new credit of the corrected
    amount is recorded on the same term account; the organization / voucher return is kept
    so the credit cannot be applied twice."""
    ctx = _credit_context(p)
    rid = reverse_payment(actor, payment_id, 'Revision: ' + reason)
    db.session.flush()
    remaining = None
    if p['assessment_id']:
        _, remaining = group_balance(p['assessment_id'])
    if remaining is not None and new_amt > remaining:
        raise FinanceError('The revised credit of %s exceeds the remaining balance of %s on that term.'
                           % (peso(new_amt), peso(remaining)))
    if p['payment_method'] == 'Voucher' and p['assessment_id']:
        # 2026-12-C (CR-3): a voucher covers the tuition only - never more than what other credits left of it
        tuition_ids = [k for k in _group_members(p['assessment_id'])
                       if is_tuition(_q("SELECT description FROM assessments WHERE id = :a", a=k).scalar())]
        if tuition_ids:
            tuition = sum((money(_q("SELECT total_amount FROM assessments WHERE id = :a", a=k).scalar()) for k in tuition_ids),
                          Decimal('0.00'))
            room = voucher_amount(tuition, _q(_CREDIT_NET_ON, ids=tuition_ids).scalar())
            if new_amt > room:
                raise FinanceError('A voucher covers the tuition only: at most %s is left of the tuition.' % peso(room))
    res = _q("INSERT INTO payments (student_id, assessment_id, amount_paid, payment_date, payment_method, remark, cashier_username) "
             "VALUES (:s, :a, :amt, :d, :m, :r, :c)",
             s=p['student_id'], a=p['assessment_id'], amt=new_amt, d=today_ph(), m=p['payment_method'],
             r=('Revision of #%s' % payment_id)[:100], c=actor.name)
    new_id = res.lastrowid
    _restore_credit(actor, p, ctx, new_amt)
    if p['assessment_id']:
        resync_assessment(p['assessment_id'])
    db.session.add(PaymentRevision(original_payment_id=payment_id, reversal_payment_id=rid, new_payment_id=new_id,
                                   previous_amount=money(p['amount_paid']), revised_amount=new_amt,
                                   reason=reason[:255], revised_by=actor.name, revised_role=actor.role,
                                   revised_at=now_ph()))
    _audit('revise_payment', actor, applicant_id=p['student_id'], payment_id=payment_id,
           details={'previous_amount': money(p['amount_paid']), 'revised_amount': new_amt, 'reason': reason,
                    'reversal_payment_id': rid, 'new_payment_id': new_id, 'credit': p['payment_method']})
    return new_id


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
    new_amt = whole_money(new_amount, 'revised amount')
    old_amt = money(p['amount_paid'])
    if new_amt <= 0:
        raise FinanceError('The revised amount must be greater than zero. To cancel a payment, reverse it.')
    if new_amt == old_amt:
        raise FinanceError('The revised amount is the same as the recorded amount.')
    if p['payment_method'] == 'Waiver':
        raise FinanceError('A waiver is corrected by cancelling it in Financial Exceptions and recording a new one.')
    if p['payment_method'] in CREDIT_METHODS:
        return _revise_credit(actor, payment_id, p, new_amt, reason)
    if p['payment_method'] not in PAYMENT_METHODS:
        raise FinanceError('Only cash, GCash, bank transfer and check payments can be revised.')
    dp = DownPayment.query.filter_by(payment_id=payment_id).first()
    rid = reverse_payment(actor, payment_id, 'Revision: ' + reason)      # permission + state checks happen here
    db.session.flush()
    pdate = p['payment_date'].strftime('%Y-%m-%d') if hasattr(p['payment_date'], 'strftime') else str(p['payment_date'])
    if pdate > today_ph().strftime('%Y-%m-%d'):
        pdate = today_ph().strftime('%Y-%m-%d')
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
                                   revised_by=actor.name, revised_role=actor.role, revised_at=now_ph()))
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
    "p.amount_paid > 0 AND COALESCE(p.payment_method, '') NOT IN ('Discount', 'Voucher', 'Waiver', 'Reversal') "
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

DOWN_PAYMENT_REMARK = 'Enrollment Down Payment'
DOWN_PAYMENT_DEDUCTIBLE = 'Deductible from Tuition Fee.'
TUITION_NOT_SET = 'Tuition Fee Not Yet Set.'
DOWN_PAYMENT_STATUS = {'held': 'Advance Payment Recorded', 'applied': 'Applied to Tuition Fee', 'reversed': 'Reversed'}


def down_payment_description(year_name, semester):
    """'Enrollment Down Payment - 2026-2027 1st Semester' - from the enrollment's own term."""
    return ('%s - %s %s' % (DOWN_PAYMENT_REMARK, (year_name or '').strip(), (semester or '').strip())).strip()


def down_payment_print_label(year_name, semester):
    """2026-12-C (CR-6): the SHORT label printed on the pre-printed receipt, e.g.
    'Enrollment DP \u2013 AY 2026-27 1st Sem'. The full description (down_payment_description) stays
    in the database and on every screen. Pure."""
    y = (year_name or '').strip()
    m = re.fullmatch(r'(\d{4})-(\d{2})(\d{2})', y)
    year = '%s-%s' % (m.group(1), m.group(3)) if m else y
    sem = (semester or '').strip()
    sem = re.sub(r'(?i)\bsemester\b', 'Sem', sem)
    return ('Enrollment DP \u2013 AY %s %s' % (year, sem)).strip()


def receipt_print_label(row):
    """What the nature-of-collection box of a pre-printed receipt shows (short, fits the box)."""
    if row.get('dp_term_id') and row.get('dp_year'):
        return down_payment_print_label(row['dp_year'], row['dp_semester'])
    desc = payment_description(row)
    if row.get('category_method') != 'Voucher' and is_tuition(desc) and '(' in desc:
        return desc.split('(', 1)[0].strip()          # 'Tuition Fee (21 units x P300.00)' -> 'Tuition Fee'
    return desc


def payment_description(row):
    """One consistent description for a payment row of payment_rows() (pages, receipts, reports)."""
    if row.get('dp_term_id') and row.get('dp_year'):
        return down_payment_description(row['dp_year'], row['dp_semester'])
    if row.get('category_method') == 'Waiver':
        return 'Waiver - %s' % (row.get('charge_description') or 'charge')
    if row.get('category_method') == 'Voucher':
        # 2026-12-C (CR-3): the voucher covers the full Tuition Fee
        return (VOUCHER_LABEL if is_tuition(row.get('charge_description'))
                else 'Voucher - %s' % (row.get('charge_description') or row.get('remark') or 'credit'))
    return row.get('charge_description') or row.get('remark') or row.get('payment_method') or 'Payment'


def down_payment_note(student_user_id, applicant_id, term, status=None):
    """Supporting line: 'Deductible from Tuition Fee.' / 'Tuition Fee Not Yet Set.' /
    'Deducted from Tuition Fee.'"""
    if status == 'applied':
        return 'Deducted from Tuition Fee.'
    if term is None:
        return DOWN_PAYMENT_DEDUCTIBLE
    ceiling, _ = tuition_ceiling(student_user_id, applicant_id, term)
    return DOWN_PAYMENT_DEDUCTIBLE if ceiling is not None else TUITION_NOT_SET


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
    # 2026-12: when no Tuition Fee is set up yet the payment is still accepted and kept as an
    # unapplied advance payment ("Tuition Fee Not Yet Set") until a valid assessment exists.
    check_down_payment_amount(amt, *tuition_ceiling(app['student_user_id'], applicant_id, term))
    # 2026-12: when Accounting set a minimum on the Assessments page, the cashier collects at
    # least that amount, so paying the down payment always lets the Registrar enroll the student.
    req = required_down_payment(app['student_user_id'], term.id)
    if req is not None and req.get('source') == 'rule' and amt < req['amount']:
        raise FinanceError('The minimum enrollment down payment for %s %s is %s. Enter at least that amount.'
                           % (term.year_name, term.semester, peso(req['amount'])))
    note = (remark or '').strip()
    res = _q("INSERT INTO payments (student_id, assessment_id, amount_paid, payment_date, payment_method, remark, receipt_number, cashier_username) "
             "VALUES (:s, NULL, :amt, :d, :m, :r, :o, :c)", s=applicant_id, amt=amt, d=pdate, m=method,
             r=down_payment_description(term.year_name, term.semester)[:100], o=receipt_number, c=actor.name)
    pid = res.lastrowid
    db.session.get(PaymentSubmission, token).payment_id = pid
    db.session.add(DownPayment(payment_id=pid, student_user_id=app['student_user_id'], applicant_id=applicant_id,
                               academic_term_id=term.id, amount=amt, status='held', created_by=actor.name,
                               created_at=now_ph()))
    try:
        with db.session.begin_nested():
            # database-level safeguard: a concurrent second request fails on the primary key
            db.session.add(DownPaymentGuard(student_user_id=app['student_user_id'], academic_term_id=term.id,
                                            payment_id=pid, created_at=now_ph()))
            db.session.flush()
    except IntegrityError:
        raise FinanceError('An enrollment down payment is already recorded for this student and term.')
    db.session.flush()
    _audit('record_down_payment', actor, applicant_id=applicant_id, payment_id=pid,
           details={'term': '%s %s' % (term.year_name, term.semester), 'amount': amt, 'method': method,
                    'receipt_number': receipt_number, 'note': note or None,
                    'description': down_payment_description(term.year_name, term.semester)})
    apply_down_payments(actor, app['student_user_id'], term.id)       # at once if the tuition fee already exists
    return pid, False


def is_tuition(description):
    return 'tuition' in (description or '').lower()


# ---------------------------------------------------------------------------
# 2026-12-C (CR-1): Tuition = units on the Reg Form x rate per unit (Garciano / Non-Garciano)
# ---------------------------------------------------------------------------
# Accounting sets the rate on "Tuition per Unit" (tuition_unit_rates). The most specific ACTIVE
# rate for the student's residency wins; specificity = 4 x program + 2 x academic year +
# 1 x semester, so:
#   program + academic year + semester  >  program + year  >  program + semester  >  program only
#   >  academic year + semester  >  academic year  >  semester  >  global (all NULL).
# At most one active rate exists per combination (UNIQUE active_key), so there is never a tie.

RESIDENCY_LABELS = {'resident': 'Garciano', 'non_resident': 'Non-Garciano'}
TUITION_RATE_ROLES = ('accounting',)
TUITION_NOT_A_FEE = 'Tuition is computed from units. Set it in Tuition per Unit.'


def fmt_units(units):
    """21 -> '21', 10.5 -> '10.5' (pure)."""
    u = Decimal(str(units or 0))
    return str(u.quantize(Decimal('1'))) if u == u.to_integral_value() else str(u.normalize())


def unit_tuition_amount(units, rate):
    """units x rate, rounded to the centavo (pure, Decimal)."""
    return (Decimal(str(units or 0)) * money(rate)).quantize(CENT, rounding=ROUND_HALF_UP)


def unit_tuition_description(units, rate):
    """'Tuition Fee (21 units × ₱300.00)' - still a Tuition Fee for is_tuition() (pure)."""
    return '%s (%s units × %s)' % (TUITION_FEE_DESCRIPTION, fmt_units(units), peso(rate))


def rate_specificity(rate):
    """Pure. Higher wins; see the comment above."""
    def has(k):
        v = rate.get(k) if isinstance(rate, dict) else getattr(rate, k, None)
        return v not in (None, '')
    return 4 * has('program_id') + 2 * has('academic_year') + has('semester')


def pick_tuition_rate(rates):
    """The most specific of the matching active rates (pure), or None."""
    rates = list(rates)
    return max(rates, key=lambda r: (rate_specificity(r), r['id'] if isinstance(r, dict) else r.id)) if rates else None


def tuition_rate_for(academic_year, semester, program_id, residency):
    """The active rate (dict) that applies, or None."""
    cache = _request_cache('tuition_rates')
    ckey = (academic_year, semester, program_id, residency)
    if cache is not None and ckey in cache:
        return cache[ckey]
    rows = [dict(r) for r in _q(
        "SELECT id, academic_year, semester, program_id, residency, rate_per_unit FROM tuition_unit_rates "
        "WHERE is_active = 1 AND residency = :r AND (academic_year IS NULL OR academic_year = :y) "
        "AND (semester IS NULL OR semester = :s) AND (program_id IS NULL OR program_id = :p)",
        r=residency, y=academic_year, s=semester, p=program_id).mappings()]
    rate = pick_tuition_rate(rows)
    if cache is not None:
        cache[ckey] = rate
    return rate


def tuition_missing_message(year_name, semester, residency):
    return 'Tuition per unit not set for %s %s – %s' % (year_name or '', semester or '',
                                                            RESIDENCY_LABELS.get(residency, residency))


def unit_tuition_for_form(form):
    """The unit-based Tuition Fee of a registration form (finalized or draft).

    Returns {'ok', 'units', 'rate', 'rate_id', 'residency', 'amount', 'description', 'message'};
    'ok' is False when no rate is set (message says which term/residency) or the form has no
    units - a ₱0 tuition is never created."""
    residency = residency_of(form.applicant)
    units = Decimal(str(form.total_units or 0))
    out = {'ok': False, 'units': units, 'rate': None, 'rate_id': None, 'residency': residency,
           'amount': None, 'description': None, 'message': None}
    rate = tuition_rate_for(form.term.year_name, form.term.semester, form.program_id, residency)
    if rate is None:
        out['message'] = tuition_missing_message(form.term.year_name, form.term.semester, residency)
        return out
    out['rate'], out['rate_id'] = money(rate['rate_per_unit']), rate['id']
    if units <= 0:
        out['message'] = 'The registration form has no units yet, so no tuition is computed.'
        return out
    out.update(ok=True, amount=unit_tuition_amount(units, out['rate']),
               description=unit_tuition_description(units, out['rate']))
    return out


def estimated_unit_tuition(student_user_id, applicant, term):
    """Before the Reg Form exists: units of the regular curriculum load (the student's curriculum
    version, else the program's default for new students) for the student's year level and the
    term's semester x the matching rate per unit. None when no rate, curriculum or load is found."""
    from website.models import CurriculumSubject, CurriculumVersion, Program, StudentCurriculum
    from website.sections.year_rules import year_number
    from website.sections.progression import sem_code
    program = Program.query.filter_by(title=(applicant.program_choice or '').strip()).first()
    if program is None:
        return None
    rate = tuition_rate_for(term.year_name, term.semester, program.id, residency_of(applicant))
    year, sem = year_number(applicant.enrollment_year_level), sem_code(term.semester)
    if rate is None or not year or not sem:
        return None
    sc = StudentCurriculum.query.filter_by(student_user_id=student_user_id, ended_at=None) \
        .order_by(StudentCurriculum.id.desc()).first()
    version_id = sc.curriculum_version_id if sc else None
    if version_id is None:
        v = CurriculumVersion.query.filter_by(program_id=program.id, is_default_for_new=True).first()
        version_id = v.id if v else None
    if version_id is None:
        return None
    units = sum((Decimal(str(cs.units)) for cs in CurriculumSubject.query.filter_by(
        curriculum_version_id=version_id, year_level=int(year), semester=int(sem)).all()), Decimal('0'))
    return unit_tuition_amount(units, rate['rate_per_unit']) if units > 0 else None


def unit_tuition_item(ea):
    """The unit-based tuition item of a term assessment, or None."""
    return next((i for i in (ea.items if ea else []) if i.rate_per_unit is not None), None)


def _recompute_unit_tuition(ea, item, form, actor):
    """The Reg Form's units changed and the assessment is generated again: the tuition follows
    the new units at the rate STORED on the item (a later rate change never rewrites a finalized
    assessment). Audited with before/after. Never set below what is already paid/credited on it
    (that money would vanish) - then nothing changes and the report says why.
    Returns None (no change) or {'before', 'after', 'units_before', 'units_after', 'refused'}."""
    units = Decimal(str(form.total_units or 0))
    if item.units is not None and Decimal(str(item.units)) == units:
        return None
    rate = money(item.rate_per_unit)
    new_amt, new_desc = unit_tuition_amount(units, rate), unit_tuition_description(units, rate)
    row = _q("SELECT id, student_id, total_amount, description FROM assessments WHERE id = :a FOR UPDATE",
             a=item.assessment_id).mappings().first()
    before = money(row['total_amount'])
    paid = charge_allocation([item.assessment_id]).get(item.assessment_id, (None, Decimal('0.00')))[1]
    change = {'before': before, 'after': new_amt, 'units_before': item.units, 'units_after': units,
              'rate_per_unit': rate, 'paid': paid, 'refused': None}
    if units <= 0 or new_amt < paid:
        change['refused'] = ('%s is already paid/credited on the Tuition Fee; it cannot go down to %s (%s units). '
                             'Reverse or revise the payment first, then re-apply the fees.'
                             % (peso(paid), peso(new_amt), fmt_units(units)))
        _audit('unit_tuition_recompute_refused', actor, applicant_id=row['student_id'], ea_id=ea.id, details=change)
        return change
    _q("UPDATE assessments SET total_amount = :t, description = :d WHERE id = :a", t=new_amt, d=new_desc, a=item.assessment_id)
    item.amount, item.description, item.units = new_amt, new_desc, units
    db.session.flush()
    resync_assessment(item.assessment_id)
    _audit('unit_tuition_recompute', actor, applicant_id=row['student_id'], ea_id=ea.id,
           details=dict(change, description_before=row['description'], description_after=new_desc,
                        reason='Units on the registration form changed'))
    return change


def tuition_rates(include_inactive=True):
    sql = ("SELECT r.*, p.title AS program_title FROM tuition_unit_rates r LEFT JOIN programs p ON p.program_id = r.program_id")
    if not include_inactive:
        sql += " WHERE r.is_active = 1"
    sql += " ORDER BY r.is_active DESC, r.academic_year IS NULL, r.academic_year DESC, r.semester, p.title, r.residency, r.id"
    return [dict(r) for r in _q(sql).mappings()]


def _require_rate_role(actor):
    if actor.role not in TUITION_RATE_ROLES:
        raise FinanceError('Only Accounting can set the tuition per unit.')


def _rate_value(value):
    """> 0, whole pesos or 2 decimals."""
    text_value = ('%s' % (value if value is not None else '')).strip().replace(',', '').replace('₱', '')
    if not re.fullmatch(r'\d{1,9}(\.\d{1,2})?', text_value):
        raise FinanceError('Enter the rate per unit in pesos, for example 300 or 312.50 (at most 2 decimals).')
    amt = money(text_value)
    if amt <= 0:
        raise FinanceError('The rate per unit must be greater than zero.')
    return amt


def tuition_rate_input(data):
    """Validate the form of the Tuition per Unit page (dict). NULL = all."""
    from website.models import Program
    ay = ' '.join(str(data.get('academic_year') or '').split())
    ay = None if ay in ('', 'All') else ay
    if ay is not None and not re.fullmatch(r'\d{4}-\d{4}', ay):
        raise FinanceError('The academic year must look like 2026-2027 (or All).')
    sem = ' '.join(str(data.get('semester') or '').split())
    sem = None if sem in ('', 'All') else sem
    if sem is not None and sem not in FEE_SEMESTERS:
        raise FinanceError('Choose a valid semester.')
    prog = (data.get('program_id') or '').strip()
    prog = None if prog in ('', 'All') else prog
    if prog is not None and db.session.get(Program, prog) is None:
        raise FinanceError('Choose a valid program.')
    residency = (data.get('residency') or '').strip()
    if residency not in RESIDENCY_LABELS:
        raise FinanceError('Choose Garciano or Non-Garciano.')
    return {'academic_year': ay, 'semester': sem, 'program_id': prog, 'residency': residency,
            'rate_per_unit': _rate_value(data.get('rate_per_unit'))}


def _rate_target_label(r):
    return '%s / %s / %s / %s' % (r.get('academic_year') or 'All years', r.get('semester') or 'All semesters',
                                  r.get('program_id') or 'All programs', RESIDENCY_LABELS.get(r.get('residency'), r.get('residency')))


def _active_rate_same_target(v, exclude_id=None):
    sql = ("SELECT id FROM tuition_unit_rates WHERE is_active = 1 AND residency = :r AND academic_year <=> :y "
           "AND semester <=> :s AND program_id <=> :p")
    params = {'r': v['residency'], 'y': v['academic_year'], 's': v['semester'], 'p': v['program_id']}
    if exclude_id:
        sql += " AND id <> :x"
        params['x'] = exclude_id
    return _q(sql + " LIMIT 1", **params).scalar()


def create_tuition_rate(actor, data):
    _require_rate_role(actor)
    v = tuition_rate_input(data)
    dup = _active_rate_same_target(v)
    if dup:
        raise FinanceError('An active rate for %s already exists (#%s). Edit that rate instead.' % (_rate_target_label(v), dup))
    rate = TuitionUnitRate(academic_year=v['academic_year'], semester=v['semester'], program_id=v['program_id'],
                           residency=v['residency'], rate_per_unit=v['rate_per_unit'], is_active=True,
                           created_by=actor.name, created_at=now_ph())
    db.session.add(rate)
    try:
        with db.session.begin_nested():
            db.session.flush()
    except IntegrityError:
        raise FinanceError('An active rate for %s already exists. Edit that rate instead.' % _rate_target_label(v))
    _audit('tuition_rate_create', actor, details=dict(v, id=rate.id))
    return rate


def _tuition_rate(rate_id):
    r = TuitionUnitRate.query.filter_by(id=int(rate_id)).with_for_update().first()
    if r is None:
        raise FinanceError('Tuition rate not found.')
    return r


def _rate_snapshot(r):
    return {'academic_year': r.academic_year, 'semester': r.semester, 'program_id': r.program_id,
            'residency': r.residency, 'rate_per_unit': money(r.rate_per_unit), 'is_active': bool(r.is_active)}


def update_tuition_rate(actor, rate_id, data, reason):
    """Edit a rate (old value -> new value, who, when, reason). Assessments already generated keep
    the rate stored on their tuition charge; only assessments generated from now on use the new one."""
    _require_rate_role(actor)
    reason = (reason or '').strip()
    if len(reason) < 5:
        raise FinanceError('Give the reason for changing the rate (at least 5 characters).')
    r = _tuition_rate(rate_id)
    v = tuition_rate_input(data)
    before = _rate_snapshot(r)
    if all(before[k] == v[k] for k in v):
        raise FinanceError('Nothing changed.')
    if r.is_active and _active_rate_same_target(v, exclude_id=r.id):
        raise FinanceError('Another active rate already covers %s.' % _rate_target_label(v))
    r.academic_year, r.semester, r.program_id, r.residency, r.rate_per_unit = \
        v['academic_year'], v['semester'], v['program_id'], v['residency'], v['rate_per_unit']
    r.updated_by, r.updated_at = actor.name, now_ph()
    try:
        with db.session.begin_nested():
            db.session.flush()
    except IntegrityError:
        raise FinanceError('Another active rate already covers %s.' % _rate_target_label(v))
    _audit('tuition_rate_update', actor, details={'id': r.id, 'before': before, 'after': _rate_snapshot(r), 'reason': reason})
    return r


def set_tuition_rate_active(actor, rate_id, active, reason=None):
    _require_rate_role(actor)
    r = _tuition_rate(rate_id)
    reason = (reason or '').strip()
    if not active and len(reason) < 5:
        raise FinanceError('Give the reason for deactivating the rate (at least 5 characters).')
    if bool(r.is_active) == bool(active):
        raise FinanceError('The rate is already %s.' % ('active' if active else 'inactive'))
    if active and _active_rate_same_target(_rate_snapshot(r), exclude_id=r.id):
        raise FinanceError('Another active rate already covers %s.' % _rate_target_label(_rate_snapshot(r)))
    before = _rate_snapshot(r)
    r.is_active, r.updated_by, r.updated_at = bool(active), actor.name, now_ph()
    try:
        with db.session.begin_nested():
            db.session.flush()
    except IntegrityError:
        raise FinanceError('Another active rate already covers this target.')
    _audit('tuition_rate_activate' if active else 'tuition_rate_deactivate', actor,
           details={'id': r.id, 'before': before, 'after': _rate_snapshot(r), 'reason': reason or None})
    return r


def students_missing_tuition(term_id):
    """Officially enrolled students of the term whose assessment has no Tuition Fee yet (no rate
    was set when they were enrolled): [{'ea', 'form', 'name', 'unit'}]."""
    from website.checkin.service import is_checked_in
    out = []
    for ea in EnrollmentAssessment.query.filter_by(academic_term_id=term_id).all():
        if any(is_tuition(i.description) for i in ea.items):
            continue
        form = ea.registration_form
        if form is None or form.status != 'finalized' or not is_checked_in(ea.student_user_id, term_id):
            continue
        a = form.applicant
        out.append({'ea': ea, 'form': form, 'name': '%s, %s' % (a.last_name, a.first_name) if a else '#%s' % ea.applicant_id,
                    'unit': unit_tuition_for_form(form)})
    return out


def apply_missing_tuition(actor, term_id):
    """Add the unit tuition to every enrolled student of the term assessed without one (audited
    through generate_for_form; held down payments are applied to it). Returns (added, still missing)."""
    _require_rate_role(actor)
    added = missing = 0
    for row in students_missing_tuition(term_id):
        if not row['unit']['ok']:
            missing += 1
            continue
        _, rep = generate_for_form(row['form'], actor)
        added += 0 if rep.get('tuition_missing') else 1
    return added, missing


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
            alloc = charge_allocation([i.assessment_id for i in ea.items])
            total = sum((alloc[k][0] for k in ids if k in alloc), Decimal('0.00'))
            paid = sum((alloc[k][1] for k in ids if k in alloc), Decimal('0.00'))
            return max(total - paid, money(0)), 'assessment'
    form = RegistrationForm.query.filter_by(student_user_id=student_user_id, academic_term_id=term.id).first()
    if form is not None:
        # 2026-12-C (CR-1): the Reg Form's units x the rate per unit
        unit = unit_tuition_for_form(form)
        if unit['ok']:
            return unit['amount'], 'tuition per unit'
        rules = matching_fee_rules(form)
    else:
        from website.models import Applicant
        from website.sections.year_rules import year_number
        app = db.session.get(Applicant, applicant_id)
        if app is None:
            return None, None
        # 2026-12-C (CR-1): no Reg Form yet - the regular curriculum load of the student's year and
        # semester x the rate per unit is the most the down payment may be
        est = estimated_unit_tuition(student_user_id, app, term)
        if est is not None:
            return est, 'tuition per unit (regular load)'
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
        return amt              # Tuition Fee Not Yet Set: kept as an unapplied advance payment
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


def down_payment_checklist_state(student_user_id, term_id):
    """2026-12-C (CR-4): the 'Down Payment' line of the enrollment checklist - computed, never
    ticked by hand. Only a down payment of THIS academic term counts (an earlier term's never
    does); a reversed one does not count (the line un-checks). When Accounting set a minimum
    (required_down_payment) the payment must reach it. A deferral (financial exception) does not
    block the line but is shown as 'Deferred' with who/why - never as 'Paid'.
    Returns {'state': paid|partial|deferred|waiting, 'met', 'label', 'detail', 'amount', 'required',
             'receipt_number', 'payment_date', 'payment_id', 'deferral'}."""
    out = {'state': 'waiting', 'met': False, 'label': 'Waiting', 'detail': '', 'amount': None, 'required': None,
           'receipt_number': None, 'payment_date': None, 'payment_id': None, 'deferral': None}
    req = required_down_payment(student_user_id, term_id)
    out['required'] = money(req['amount']) if req else None
    if req is not None and req.get('source') == 'student_assistant':
        # 2026-12-D (F8): waived for a Student Assistant of the term (never shown as 'Paid')
        out.update(state='waived', met=True, label='Waived (SA)',
                   detail='Student Assistant this term: no down payment required.')
        return out
    dp = valid_down_payment(student_user_id, term_id)
    if dp is not None:
        row = _q("SELECT receipt_number, payment_date FROM payments WHERE id = :p", p=dp['payment_id']).mappings().first()
        out.update(amount=money(dp['amount']), payment_id=dp['payment_id'],
                   receipt_number=row['receipt_number'] if row else None, payment_date=row['payment_date'] if row else None)
    paid_enough = dp is not None and (out['required'] is None or out['amount'] >= out['required'])
    deferral = active_deferral(student_user_id, term_id)
    when = ''
    if dp is not None:
        from website.timeutil import fmt_date
        when = ' — O.R. %s, %s' % (out['receipt_number'] or 'none', fmt_date(out['payment_date']))
    if paid_enough:
        out.update(state='paid', met=True, label='Paid', detail='Paid %s%s' % (peso(out['amount']), when))
    elif deferral is not None:
        out.update(state='deferred', met=True, label='Deferred', deferral=deferral,
                   detail='Deferred (%s #%s) by %s: %s' % (deferral['label'].lower(), deferral['id'], deferral['by'],
                                                          deferral.get('reason') or ''))
    elif dp is not None:
        out.update(state='partial', label='Below minimum',
                   detail='%s paid of the %s minimum%s' % (peso(out['amount']), peso(out['required']), when))
    else:
        out['detail'] = ('Waiting for the down payment (minimum %s).' % peso(out['required']) if out['required']
                         else 'Waiting for the down payment.')
    return out


def valid_down_payments(student_user_id, term_id):
    """2026-12-E (CR-2): EVERY down payment of the term that still counts (not reversed / voided),
    oldest first, with its O.R. number and date. [{'payment_id', 'amount', 'receipt_number', 'payment_date'}]"""
    rows = _q("""SELECT d.payment_id, d.amount, p.receipt_number, p.payment_date
                 FROM down_payments d
                 JOIN payments p ON p.id = d.payment_id
                 LEFT JOIN payment_reversals r ON r.payment_id = d.payment_id
                 WHERE d.student_user_id = :s AND d.academic_term_id = :t AND d.status <> 'reversed' AND r.id IS NULL
                 ORDER BY d.id""", s=student_user_id, t=term_id).mappings()
    return [{'payment_id': r['payment_id'], 'amount': money(r['amount']), 'receipt_number': r['receipt_number'],
             'payment_date': r['payment_date']} for r in rows]


SA_NO_DOWN_PAYMENT = 'SA \u2013 no down payment required'


def regform_accounting_block(student_user_id, term_id):
    """2026-12-E (CR-2): what the "Assessed by: Accounting Dept." arm of the printed REG. FORM shows.

    Only for a student checked in (enrolled) for the term, and only when a valid down payment
    exists or the student is a Student Assistant of the term; otherwise None (the arm stays
    blank, as before). Read-only, computed on every print, so a reprint shows current figures.
    The balance is summary()['remaining'] - the very number the Statement of Account shows
    (total assessment - valid payments - credits, plus any previous balance, never negative).
    Returns {'down_payments': [...], 'sa': bool, 'sa_text', 'balance', 'previous_balance'} or None."""
    from website import feature_flags
    if not student_user_id or not term_id or not feature_flags.enabled('cr2_regform_accounting_block'):
        return None
    from website.checkin.service import is_checked_in
    if not is_checked_in(student_user_id, term_id):
        return None
    from website.finance.student_assistants import is_student_assistant
    sa = is_student_assistant(student_user_id, term_id)
    dps = valid_down_payments(student_user_id, term_id)
    if not dps and not sa:
        return None
    s = summary(student_user_id, term_id)
    return {'down_payments': dps, 'sa': sa, 'sa_text': SA_NO_DOWN_PAYMENT if sa else None,
            'balance': money(s['remaining']), 'previous_balance': money(s['previous_balance']),
            'assessment_generated': s['assessment_generated']}


def held_down_payments(student_user_id, term_id):
    """Down payments of the term still waiting for the tuition fee (reversed ones excluded)."""
    rows = DownPayment.query.filter_by(student_user_id=student_user_id, academic_term_id=term_id, status='held') \
        .order_by(DownPayment.id).all()
    return [d for d in rows if not _q("SELECT 1 FROM payment_reversals WHERE payment_id = :p", p=d.payment_id).fetchone()]


def _tuition_targets(ea):
    """Tuition Fee charges of the term assessment with what is still unpaid, largest first."""
    out = []
    for item in ea.items:
        if not is_tuition(item.description):
            continue
        row = _q("SELECT a.id, a.description, a.total_amount, COALESCE(SUM(p.amount_paid), 0) AS paid FROM assessments a "
                 "LEFT JOIN payments p ON p.assessment_id = a.id WHERE a.id = :a GROUP BY a.id, a.description, a.total_amount FOR UPDATE",
                 a=item.assessment_id).mappings().first()
        if row:
            # 2026-12: the term's other fees are part of the Tuition, so what the down payment can
            # still cover is the term account's balance (an excess flows to the other fees)
            out.append({'id': row['id'], 'description': row['description'],
                        'remaining': group_balance(row['id'])[1]})
    return sorted(out, key=lambda c: -c['remaining'])


def apply_down_payments(actor, student_user_id, term_id):
    """Allocate every held down payment of the term to the Tuition Fee, exactly once.

    2026-12 rules: the down payment goes to the Tuition Fee only. If the term assessment has
    no Tuition Fee (not configured yet) it stays an unapplied advance payment until a valid
    assessment exists (re-applying fees runs this again). If the Tuition Fee still owed is
    lower than the down payment, the payment is linked to the Tuition Fee and only the amount
    due is allocated; the excess is reported as unapplied credit (summary()). The payment row
    keeps its amount, receipt and verification; only the charge it belongs to is filled in.
    Returns [(amount allocated, charge description)]."""
    ea = EnrollmentAssessment.query.filter_by(student_user_id=student_user_id, academic_term_id=term_id).first()
    if ea is None:
        return []
    applied = []
    for dp in held_down_payments(student_user_id, term_id):
        amt = money(dp.amount)
        target = next((c for c in _tuition_targets(ea) if c['remaining'] > 0), None)
        if target is None:
            continue
        n = _q("UPDATE payments SET assessment_id = :a WHERE id = :p AND assessment_id IS NULL", a=target['id'], p=dp.payment_id).rowcount
        if not n:
            continue
        allocated = min(amt, target['remaining'])
        dp.status, dp.applied_assessment_id, dp.applied_by, dp.applied_at = 'applied', target['id'], actor.name, now_ph()
        resync_assessment(target['id'])
        _audit('apply_down_payment', actor, applicant_id=dp.applicant_id, payment_id=dp.payment_id,
               details={'amount': amt, 'allocated': allocated, 'unapplied_credit': amt - allocated,
                        'charge': target['description'], 'assessment_id': target['id']})
        applied.append((allocated, target['description']))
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


# 2026-12: Tuition is BUILT IN. It is always in the Assessment Description dropdown, even when
# Accounting has not created a fee description for it, because Padre Garcia and non-Padre Garcia
# students have different tuition amounts - Accounting sets one tuition rule per target group.
TUITION_FEE_DESCRIPTION = 'Tuition Fee'


def fee_description_options():
    """The Assessment Description choices: Accounting's active descriptions. 2026-12-C (CR-2):
    Tuition is no longer a fee rule (it is units x rate per unit, see Tuition per Unit), so it
    is not offered here at all."""
    return [{'name': fd.name, 'amount': money(fd.amount), 'built_in': False}
            for fd in fee_descriptions(include_hidden=True) if fd.is_active and not is_tuition(fd.name)]


def _fee_description_amount(value, label='fee amount'):
    """The saved amount of a fee description: whole pesos, empty means 0 (not set yet)."""
    if value in (None, ''):
        return Decimal('0.00')
    amt = whole_money(value, label)
    if amt < 0:
        raise FinanceError('The %s cannot be negative.' % label)
    if amt > Decimal('99999999.99'):
        raise FinanceError('The %s is too large.' % label)
    return amt


def add_fee_description(actor, name, amount=None):
    """Accounting adds a name (and its saved amount) to the dropdown. A hidden name with the
    same spelling is shown again. The amount only fills in the batch assessment form; it does
    not change any fee rule or charge by itself."""
    if actor.role != 'accounting':
        raise FinanceError('Only accounting can add fee descriptions.')
    name = ' '.join((name or '').split())
    if not name:
        raise FinanceError('Enter the fee description.')
    if len(name) > 150:
        raise FinanceError('The fee description is too long (150 characters at most).')
    if is_tuition(name):
        raise FinanceError(TUITION_NOT_A_FEE)
    amt = _fee_description_amount(amount)
    existing = FeeDescription.query.filter(db.func.lower(FeeDescription.name) == name.lower()).first()
    if existing is not None:
        if existing.is_active:
            raise FinanceError(f'"{existing.name}" is already in the list.')
        existing.is_active, existing.updated_by, existing.updated_at = True, actor.name, now_ph()
        if amount not in (None, ''):
            existing.amount = amt
        _audit('fee_description_show', actor, details={'name': existing.name, 'amount': money(existing.amount)})
        return existing, False
    fd = FeeDescription(name=name, amount=amt, is_active=True, created_by=actor.name, created_at=now_ph())
    db.session.add(fd)
    db.session.flush()
    _audit('fee_description_add', actor, details={'name': name, 'amount': amt})
    return fd, True


def set_fee_description_amount(actor, fee_description_id, amount):
    """Accounting changes a fee description's saved amount. Recorded in the audit log; fee
    rules and official charges keep their own amounts (change those on the fee rule)."""
    if actor.role != 'accounting':
        raise FinanceError('Only accounting can change fee descriptions.')
    fd = db.session.get(FeeDescription, int(fee_description_id))
    if fd is None:
        raise FinanceError('Fee description not found.')
    amt = _fee_description_amount(amount)
    before = money(fd.amount)
    if amt == before:
        raise FinanceError('The amount is unchanged.')
    fd.amount, fd.updated_by, fd.updated_at = amt, actor.name, now_ph()
    _audit('fee_description_amount', actor, details={'id': fd.id, 'name': fd.name, 'before': before, 'after': amt})
    return fd


def set_fee_description_active(actor, fee_description_id, active):
    if actor.role != 'accounting':
        raise FinanceError('Only accounting can change fee descriptions.')
    fd = db.session.get(FeeDescription, int(fee_description_id))
    if fd is None:
        raise FinanceError('Fee description not found.')
    fd.is_active, fd.updated_by, fd.updated_at = bool(active), actor.name, now_ph()
    _audit('fee_description_show' if active else 'fee_description_hide', actor, details={'name': fd.name})
    return fd


def delete_fee_description(actor, fee_description_id):
    """Remove a name from the dropdown. Fee rules and official charges keep their own
    description - only the dropdown entry is deleted."""
    if actor.role != 'accounting':
        raise FinanceError('Only accounting can delete fee descriptions.')
    fd = db.session.get(FeeDescription, int(fee_description_id))
    if fd is None:
        raise FinanceError('Fee description not found.')
    name = fd.name
    db.session.delete(fd)
    _audit('fee_description_delete', actor, details={'id': int(fee_description_id), 'name': name})
    return name


def check_fee_description(name, current=None):
    """The description chosen on the batch form must come from the list (or stay the
    rule's current one when editing). Returns the stored spelling. 2026-12-C (CR-2): a Tuition
    description is refused - tuition is computed from units (Tuition per Unit)."""
    name = ' '.join((name or '').split())
    if is_tuition(name):
        raise FinanceError(TUITION_NOT_A_FEE)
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
                  AND p.payment_method NOT IN ('Discount', 'Voucher', 'Waiver')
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
    amount = whole_money(data.get('amount') if data.get('amount') not in (None, '') else data.get('total_amount'),
                         'fee amount')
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
    # The built-in Tuition may be spelled differently on old rules ("tuition", "Tuition Fee"):
    # they are the same fee, so two tuition rules for the same target are always refused.
    if is_tuition(v['description']):
        desc_sql, params = "LOWER(TRIM(description)) LIKE '%tuition%'", {}
    else:
        desc_sql, params = "LOWER(TRIM(description)) = LOWER(:d)", {'d': v['description']}
    sql = ("SELECT id FROM batch_assessments_log WHERE COALESCE(is_active, 1) = 1 AND " + desc_sql +
           " AND COALESCE(NULLIF(target_year, ''), 'All') = :y AND COALESCE(NULLIF(semester, ''), 'All') = :s "
           "AND COALESCE(NULLIF(course, ''), 'All') = :c AND COALESCE(NULLIF(year_level, ''), 'All') = :l "
           "AND COALESCE(NULLIF(scope, ''), 'All') = :sc")
    params.update({'y': v['target_year'], 's': v['semester'], 'c': v['course'],
                   'l': v['year_level'], 'sc': v['scope']})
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
        if is_tuition(rule['description']):
            raise FinanceError(TUITION_NOT_A_FEE + ' A retired tuition fee rule cannot be reactivated.')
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


def delete_fee_rule(actor, rule_id):
    """Delete a fee rule for good. Only a rule that never produced an official charge may be
    deleted; a used rule is financial history, so it can only be deactivated."""
    _require_accounting(actor)
    rule = _fee_rule(rule_id)
    used = _q("SELECT COUNT(*) FROM assessments WHERE batch_id = :b", b=rule_id).scalar() or 0
    if used:
        raise FinanceError('This fee rule is already on %d official charge(s), so it cannot be deleted. '
                           'Deactivate it instead - existing charges are kept either way.' % used)
    _q("DELETE FROM batch_assessments_log WHERE id = :i", i=rule_id)
    _audit('fee_rule_delete', actor,
           details={'id': rule_id, 'description': rule['description'], 'amount': rule['amount'],
                    'target_year': rule.get('target_year'), 'semester': rule.get('semester'),
                    'course': rule.get('course'), 'year_level': rule.get('year_level'),
                    'scope': rule.get('scope')})
    return rule


def adjust_charge(actor, assessment_id, new_amount, reason, description=None):
    """Authorized adjustment of ONE charge (e.g. inside a finalized official assessment).
    The charge amount may not go below what was already paid/credited on it (that money
    would otherwise vanish; reverse the payment first). The assessment item and total are
    kept in step, and the before/after values are written to finance_audit_log."""
    _require_accounting(actor, 'adjust charges')
    reason = (reason or '').strip()
    if not reason:
        raise FinanceError('Give the reason for the adjustment.')
    new = whole_money(new_amount, 'charge amount')
    if new < 0:
        raise FinanceError('A charge cannot be negative.')
    row = _q("SELECT id, student_id, description, total_amount FROM assessments WHERE id = :a FOR UPDATE", a=assessment_id).mappings().first()
    if not row:
        raise FinanceError('Charge not found.')
    # 2026-12: what is allocated to THIS charge (money linked to it beyond its amount belongs
    # to the term's other fees, see allocate_group)
    paid = charge_allocation([assessment_id]).get(int(assessment_id), (None, Decimal('0.00')))[1]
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


# ---------------------------------------------------------------------------
# 2026-12 (master prompt phase 6): down payment requirements per term / program / student
# ---------------------------------------------------------------------------

DP_SCOPES = {'term': 'Every student of the term', 'program': 'Students of one program', 'student': 'One student'}


def _scope_key(scope, program_id=None, student_user_id=None):
    if scope == 'term':
        return 'term'
    if scope == 'program':
        return 'program:%s' % program_id
    return 'student:%s' % student_user_id


def student_program_id(student_user_id, term_id):
    """The program of the student's enrollment for the term (registration form, else application)."""
    form = RegistrationForm.query.filter_by(student_user_id=student_user_id, academic_term_id=term_id).first()
    if form is not None:
        return form.program_id
    return _q("SELECT p.program_id FROM applicants a JOIN programs p ON TRIM(p.title) = TRIM(a.program_choice) "
              "WHERE a.student_user_id = :s ORDER BY a.applicant_id DESC LIMIT 1", s=student_user_id).scalar()


# --- 2026-12: the minimum enrollment down payment set on the Assessments page -----------

DP_RULE_TARGETS = ('target_year', 'semester', 'course', 'year_level')


def _dp_all(value):
    """Normalise a rule target: blank / 'All' / 'None' means 'matches everything'."""
    v = (value or '').strip()
    return 'All' if not v or v.lower() in ('all', 'none', 'null') else v


def _dp_target_specificity(rule):
    return sum(1 for k in DP_RULE_TARGETS if _dp_all(getattr(rule, k)) != 'All')


def down_payment_rules(include_inactive=True):
    """Accounting's down payment rules, active first."""
    from website.models import DownPaymentRule as R
    q = R.query
    if not include_inactive:
        q = q.filter(R.is_active.is_(True))
    return q.order_by(R.is_active.desc(), R.id.desc()).all()


def save_down_payment_rule(actor, data):
    """Add a minimum down payment rule. One rule per exact target; change its amount instead."""
    from website.models import DownPaymentRule as R
    _require_accounting(actor, 'set the enrollment down payment')
    amount = whole_money(data.get('amount'), 'minimum down payment')
    if amount <= 0:
        raise FinanceError('The minimum down payment must be greater than zero.')
    vals = {'target_year': _dp_all(data.get('academic_year') or data.get('target_year')),
            'semester': _dp_all(data.get('semester')),
            'course': _dp_all(data.get('course')),
            'year_level': _dp_all(data.get('year_level'))}
    existing = R.query.filter_by(**vals).first()
    if existing is not None:
        raise FinanceError('A down payment rule for this exact target already exists (%s%s). '
                           'Change its amount in the list instead of adding a duplicate.'
                           % (peso(existing.amount), '' if existing.is_active else ', inactive'))
    row = R(amount=amount, is_active=True, created_by=actor.name, created_at=now_ph(), **vals)
    db.session.add(row)
    db.session.flush()
    _audit('down_payment_rule_create', actor, details={'id': row.id, 'amount': amount, 'target': vals})
    return row


def update_down_payment_rule_amount(actor, rule_id, amount):
    """Change the minimum down payment of an existing rule (audited)."""
    from website.models import DownPaymentRule as R
    _require_accounting(actor, 'change the enrollment down payment')
    row = db.session.get(R, int(rule_id))
    if row is None:
        raise FinanceError('Down payment rule not found.')
    new = whole_money(amount, 'minimum down payment')
    if new <= 0:
        raise FinanceError('The minimum down payment must be greater than zero.')
    before = money(row.amount)
    if new != before:
        row.amount, row.updated_by, row.updated_at = new, actor.name, now_ph()
        _audit('down_payment_rule_amount', actor, details={'id': row.id, 'before': before, 'after': new})
    db.session.flush()
    return row


def set_down_payment_rule_active(actor, rule_id, active):
    """Deactivate/activate a rule. Deactivated rules are kept for history."""
    from website.models import DownPaymentRule as R
    _require_accounting(actor, 'change the enrollment down payment')
    row = db.session.get(R, int(rule_id))
    if row is None:
        raise FinanceError('Down payment rule not found.')
    row.is_active, row.updated_by, row.updated_at = bool(active), actor.name, now_ph()
    _audit('down_payment_rule_activate' if active else 'down_payment_rule_deactivate', actor,
           details={'id': row.id, 'amount': money(row.amount)})
    db.session.flush()
    return row


def _student_dp_target(student_user_id, term):
    """(academic year, semester, program title, year label) of the student's enrollment."""
    form = RegistrationForm.query.filter_by(student_user_id=student_user_id, academic_term_id=term.id).first()
    if form is not None:
        return (term.year_name, term.semester, form.program.title if form.program else None,
                YEAR_LABELS.get(form.year_level))
    row = _q("""SELECT a.program_choice, a.enrollment_year_level, p.title
                FROM applicants a LEFT JOIN programs p ON TRIM(p.title) = TRIM(a.program_choice)
                WHERE a.student_user_id = :s ORDER BY a.applicant_id DESC LIMIT 1""",
             s=student_user_id).mappings().first()
    if not row:
        return (term.year_name, term.semester, None, None)
    return (term.year_name, term.semester, row['title'] or row['program_choice'], row['enrollment_year_level'])


def _dp_rule_matches(rule, year, semester, course, year_level):
    def ok(value, want):
        v = _dp_all(value)
        return v == 'All' or (want is not None and str(v).strip().lower() == str(want).strip().lower())
    return (ok(rule.target_year, year) and ok(rule.semester, semester) and
            ok(rule.course, course) and ok(rule.year_level, year_level))


def match_down_payment_rule(target, rules):
    """The most specific rule of `rules` for an (year, semester, course, year_level) target, or None.
    More target fields set wins; ties go to the newest rule. Pure, so list pages can match
    hundreds of students against one prefetched rule list instead of querying per student."""
    year, semester, course, year_level = target
    best, best_score = None, -1
    for r in rules:
        if not _dp_rule_matches(r, year, semester, course, year_level):
            continue
        score = _dp_target_specificity(r)
        if score >= best_score:
            best, best_score = r, score
    return best


def matching_down_payment_rule(student_user_id, term):
    """The most specific ACTIVE down payment rule for this enrollment, or None.
    More target fields set wins; ties go to the newest rule."""
    from website.models import DownPaymentRule as R
    target = _student_dp_target(student_user_id, term)
    return match_down_payment_rule(target, R.query.filter_by(is_active=True).order_by(R.id).all())


def required_down_payment(student_user_id, term_id):
    """The down payment required of this student for the term.

    Order: the minimum set on the Assessments page (most specific rule) > the older
    per-student / per-program / per-term requirement > the payment policy's minimum.
    Returns {'amount', 'source', 'requirement_id', 'rule_id'} or None when nothing is set."""
    term = db.session.get(AcademicTerm, term_id) if term_id else None
    # 2026-12-D (F8): a Student Assistant of the term owes no enrollment down payment
    from website.finance.student_assistants import is_student_assistant
    if term is not None and is_student_assistant(student_user_id, term.id):
        return {'amount': money(0), 'source': 'student_assistant', 'requirement_id': None, 'rule_id': None}
    if term is not None:
        rule = matching_down_payment_rule(student_user_id, term)
        if rule is not None:
            return {'amount': money(rule.amount), 'source': 'rule', 'requirement_id': None, 'rule_id': rule.id}
    from website.models import DownPaymentRequirement as R
    rows = {r.scope_key: r for r in R.query.filter_by(academic_term_id=term_id, is_active=True).all()}
    prog = student_program_id(student_user_id, term_id)
    for key, label in (('student:%s' % student_user_id, 'student'), ('program:%s' % prog, 'program'), ('term', 'term')):
        r = rows.get(key)
        if r is not None:
            return {'amount': money(r.amount), 'source': label, 'requirement_id': r.id, 'rule_id': None}
    pol = get_policy()
    if pol['min_down_payment'] is not None:
        return {'amount': pol['min_down_payment'], 'source': 'policy', 'requirement_id': None, 'rule_id': None}
    return None


def _covered_paid_count(term_id, scope, program_id=None, student_user_id=None):
    """How many students covered by a requirement already have a valid down payment for the term."""
    sql = ("SELECT COUNT(*) FROM down_payments d LEFT JOIN payment_reversals r ON r.payment_id = d.payment_id "
           "WHERE d.academic_term_id = :t AND d.status <> 'reversed' AND r.id IS NULL")
    params = {'t': term_id}
    if scope == 'student':
        sql += " AND d.student_user_id = :s"
        params['s'] = student_user_id
    elif scope == 'program':
        ids = [sid for (sid,) in _q("SELECT DISTINCT d.student_user_id FROM down_payments d WHERE d.academic_term_id = :t", t=term_id)
               if student_program_id(sid, term_id) == program_id]
        if not ids:
            return 0
        sql += " AND d.student_user_id IN :ids"
        params['ids'] = ids
    return int(_q(sql, **params).scalar() or 0)


def save_dp_requirement(actor, term_id, scope, amount, program_id=None, student_user_id=None, reason=None, notes=None):
    """Create or change the down payment required for a term / program / student.
    One row per target (unique). Changing it after a covered student paid needs a reason."""
    from website.models import DownPaymentRequirement as R, Program, StudentUser
    _require_accounting(actor, 'configure down payment requirements')
    term = db.session.get(AcademicTerm, int(term_id)) if term_id else None
    if term is None:
        raise FinanceError('Choose the academic year and semester.')
    if scope not in DP_SCOPES:
        raise FinanceError('Choose who the requirement applies to.')
    amt = whole_money(amount, 'required down payment')
    if amt <= 0:
        raise FinanceError('The required down payment must be greater than zero.')
    if scope == 'program':
        if not program_id or db.session.get(Program, program_id) is None:
            raise FinanceError('Choose the program.')
    else:
        program_id = None
    if scope == 'student':
        if not student_user_id or db.session.get(StudentUser, int(student_user_id)) is None:
            raise FinanceError('Choose the student.')
        student_user_id = int(student_user_id)
    else:
        student_user_id = None
    key = _scope_key(scope, program_id, student_user_id)
    row = R.query.filter_by(academic_term_id=term.id, scope_key=key).with_for_update().first()
    reason = (reason or '').strip()
    paid = _covered_paid_count(term.id, scope, program_id, student_user_id)
    if row is not None:
        before = {'amount': money(row.amount), 'is_active': bool(row.is_active)}
        if paid and money(row.amount) != amt and not reason:
            raise FinanceError('%d student(s) covered by this requirement already paid their down payment. '
                               'Give the reason for changing it (recorded in the audit log).' % paid)
        row.amount, row.is_active, row.updated_by, row.updated_at = amt, True, actor.name, now_ph()
        if notes is not None:
            row.notes = (notes or '').strip()[:255] or None
        _audit('dp_requirement_update', actor, details={'id': row.id, 'term_id': term.id, 'scope_key': key, 'before': before,
                                                        'after': {'amount': amt}, 'paid_students': paid, 'reason': reason or None})
    else:
        row = R(academic_term_id=term.id, scope=scope, scope_key=key, program_id=program_id, student_user_id=student_user_id,
                amount=amt, is_active=True, notes=(notes or '').strip()[:255] or None, created_by=actor.name,
                created_at=now_ph())
        db.session.add(row)
        db.session.flush()
        _audit('dp_requirement_create', actor, details={'id': row.id, 'term_id': term.id, 'scope_key': key, 'amount': amt})
    db.session.flush()
    return row


def set_dp_requirement_active(actor, requirement_id, active, reason=None):
    from website.models import DownPaymentRequirement as R
    _require_accounting(actor, 'configure down payment requirements')
    row = db.session.get(R, int(requirement_id))
    if row is None:
        raise FinanceError('Requirement not found.')
    reason = (reason or '').strip()
    paid = _covered_paid_count(row.academic_term_id, row.scope, row.program_id, row.student_user_id)
    if not active and paid and not reason:
        raise FinanceError('Students already paid under this requirement; give the reason for removing it.')
    row.is_active, row.updated_by, row.updated_at = bool(active), actor.name, now_ph()
    _audit('dp_requirement_activate' if active else 'dp_requirement_deactivate', actor,
           details={'id': row.id, 'scope_key': row.scope_key, 'amount': row.amount, 'reason': reason or None, 'paid_students': paid})
    return row


def down_payment_balance(student_user_id, applicant_id, term_id):
    """The enrollment down payment still to pay, for lists such as Student Records.

    Returns {'required', 'paid', 'still_to_pay', 'source'} or None when no down payment
    requirement applies to the student's enrollment. Lighter than down_payment_status()
    (no tuition note), so it is safe to call for every enrolling row of a list."""
    term = db.session.get(AcademicTerm, term_id) if term_id else None
    if term is None or not student_user_id:
        return None
    req = required_down_payment(student_user_id, term.id)
    if req is None:
        return None
    dp = valid_down_payment(student_user_id, term.id)
    paid = money(dp['amount']) if dp else money(0)
    return {'required': req['amount'], 'paid': paid, 'source': req['source'],
            'still_to_pay': max(req['amount'] - paid, money(0))}


def down_payment_status(student_user_id, applicant_id, term):
    """Everything the pages show about the term's enrollment down payment."""
    req = required_down_payment(student_user_id, term.id)
    dp = valid_down_payment(student_user_id, term.id)
    paid = money(dp['amount']) if dp else money(0)
    row = DownPayment.query.filter_by(payment_id=dp['payment_id']).first() if dp else None
    return {
        'description': down_payment_description(term.year_name, term.semester),
        'required': req['amount'] if req else None, 'required_source': req['source'] if req else None,
        'paid': paid, 'payment': dp,
        'status': DOWN_PAYMENT_STATUS.get(dp['status']) if dp else ('Not yet paid' if req else 'No down payment required'),
        'note': down_payment_note(student_user_id, applicant_id, term, dp['status'] if dp else None),
        'still_to_pay': max(req['amount'] - paid, money(0)) if req else None,
        'verified': bool(row and db.session.query(PaymentVerification).filter_by(payment_id=row.payment_id).first()),
    }


# ---------------------------------------------------------------------------
# 2026-12 perf: down-payment / policy facts for MANY students at once
# ---------------------------------------------------------------------------

def _dp_prefetch(term, student_user_ids, with_notes=False):
    """Every fact required_down_payment / valid_down_payment / check_policy read, for many
    students, with a fixed number of queries. Mirrors the per-student helpers exactly."""
    from website.models import (DownPaymentRule as Rule, DownPaymentRequirement as Req, Program,
                                FinancialException as F)
    from website.finance.student_assistants import sa_student_ids
    ids = [int(s) for s in set(student_user_ids or []) if s]
    out = {'term': term, 'sa_ids': set(), 'rules': [], 'reqs': {}, 'policy': get_policy(),
           'forms': {}, 'programs': {}, 'latest': {}, 'valid_dp': {}, 'verified': set(),
           'deferrals': {}, 'checkins': set(), 'clearance': {},
           'applicants': {}, 'addresses': {}, 'tuition_ea': set(),
           'student_versions': {}, 'default_versions': {}, 'curriculum_units': {}}
    if term is None or not ids:
        return out
    out['sa_ids'] = sa_student_ids(term.id)
    out['rules'] = Rule.query.filter_by(is_active=True).order_by(Rule.id).all()
    out['reqs'] = {r.scope_key: r for r in Req.query.filter_by(academic_term_id=term.id, is_active=True).all()}
    out['programs'] = {p.program_id: p for p in Program.query.all()}
    for form in RegistrationForm.query.filter(RegistrationForm.student_user_id.in_(ids),
                                              RegistrationForm.academic_term_id == term.id) \
            .order_by(RegistrationForm.id).all():
        out['forms'].setdefault(form.student_user_id, form)
    for r in _q("""SELECT a.applicant_id, a.student_user_id, a.program_choice, a.enrollment_year_level,
                          a.permanent_address_city_municipality, p.program_id, p.title
                   FROM applicants a LEFT JOIN programs p ON TRIM(p.title) = TRIM(a.program_choice)
                   WHERE a.student_user_id IN :ids AND a.applicant_id = (
                       SELECT MAX(a2.applicant_id) FROM applicants a2 WHERE a2.student_user_id = a.student_user_id)""",
                ids=ids).mappings():
        out['latest'][r['student_user_id']] = dict(r)
    if with_notes:
        # The "note" line under a down payment needs the tuition ceiling: does this student
        # have a Tuition Fee set up yet? Load the facts it reads once (2026-12 perf).
        from website.garciano import address_table_ready
        app_ids = {f.applicant_id for f in out['forms'].values() if f.applicant_id}
        app_ids |= {r['applicant_id'] for r in out['latest'].values() if r.get('applicant_id')}
        if app_ids:
            for r in _q("SELECT applicant_id, permanent_address_city_municipality FROM applicants "
                        "WHERE applicant_id IN :ids", ids=list(app_ids)).mappings():
                out['applicants'][r['applicant_id']] = dict(r)
            if address_table_ready():
                for r in _q("SELECT applicant_id, city_code, city_name, province_name FROM applicant_addresses "
                            "WHERE applicant_id IN :ids", ids=list(app_ids)).mappings():
                    out['addresses'][r['applicant_id']] = dict(r)
        for r in _q("""SELECT e.student_user_id, i.description
                       FROM enrollment_assessments e
                       JOIN enrollment_assessment_items i ON i.enrollment_assessment_id = e.id
                       WHERE e.academic_term_id = :t AND e.student_user_id IN :ids""",
                    t=term.id, ids=ids):
            if is_tuition(r[1]):
                out['tuition_ea'].add(r[0])
        # Students with no Reg Form yet: the note needs the estimated regular-load tuition
        # (student curriculum, else the program's default version, x the matching rate per
        # unit). Load those facts once here instead of letting tuition_ceiling query per row.
        no_form = [s for s in ids if s not in out['forms']]
        if no_form:
            for r in _q("SELECT student_user_id, curriculum_version_id FROM student_curricula "
                        "WHERE student_user_id IN :ids AND ended_at IS NULL ORDER BY id", ids=no_form):
                out['student_versions'][r[0]] = r[1]
            need_default = [s for s in no_form if s not in out['student_versions']]
            pids = {out['latest'].get(s, {}).get('program_id') for s in need_default} - {None}
            if pids:
                for r in _q("SELECT id, program_id FROM curriculum_versions "
                            "WHERE program_id IN :ids AND is_default_for_new = 1 ORDER BY id", ids=list(pids)):
                    out['default_versions'].setdefault(r[1], r[0])
            vids = set(out['student_versions'].values()) | set(out['default_versions'].values())
            if vids:
                for r in _q("SELECT curriculum_version_id, year_level, semester, SUM(units) FROM curriculum_subjects "
                            "WHERE curriculum_version_id IN :ids "
                            "GROUP BY curriculum_version_id, year_level, semester", ids=list(vids)):
                    out['curriculum_units'][(r[0], int(r[1]), int(r[2]))] = Decimal(str(r[3] or 0))
    for r in _q("""SELECT d.student_user_id, d.payment_id, d.amount, d.status, a.description AS applied_to
                   FROM down_payments d
                   LEFT JOIN payment_reversals rv ON rv.payment_id = d.payment_id
                   LEFT JOIN assessments a ON a.id = d.applied_assessment_id
                   WHERE d.academic_term_id = :t AND d.student_user_id IN :ids
                     AND d.status <> 'reversed' AND rv.id IS NULL
                   ORDER BY d.id""", t=term.id, ids=ids).mappings():
        out['valid_dp'].setdefault(r['student_user_id'], dict(r))
    pids = [r['payment_id'] for r in out['valid_dp'].values() if r.get('payment_id')]
    if pids:
        out['verified'] = {r[0] for r in _q("SELECT payment_id FROM payment_verifications WHERE payment_id IN :ids",
                                            ids=pids)}
    for e in F.query.filter(F.student_user_id.in_(ids), F.academic_term_id == term.id, F.status == 'active',
                            F.exception_type.in_(DEFERRAL_TYPES)).order_by(F.id).all():
        out['deferrals'].setdefault(e.student_user_id, {
            'id': e.id, 'type': e.exception_type, 'label': EXCEPTION_TYPES.get(e.exception_type, e.exception_type),
            'amount': money(e.amount), 'by': e.authorized_by, 'role': e.authorized_role, 'at': e.approved_at,
            'period_end': e.period_end, 'reason': e.reason})
    out['checkins'] = {r[0] for r in _q("SELECT DISTINCT student_user_id FROM enrollment_checkins "
                                        "WHERE academic_term_id = :t AND active = 1 AND student_user_id IN :ids",
                                        t=term.id, ids=ids)}
    for r in _q("SELECT student_user_id, is_approved_by_accounting FROM student_enrollment_records "
                "WHERE academic_term_id = :t AND student_user_id IN :ids", t=term.id, ids=ids):
        out['clearance'][r[0]] = bool(r[1])
    return out


def _dp_target_from(suid, term, ctx):
    form = ctx['forms'].get(suid)
    if form is not None:
        prog = ctx['programs'].get(form.program_id)
        return (term.year_name, term.semester, prog.title if prog else None, YEAR_LABELS.get(form.year_level))
    row = ctx['latest'].get(suid)
    if not row:
        return (term.year_name, term.semester, None, None)
    return (term.year_name, term.semester, row['title'] or row['program_choice'], row['enrollment_year_level'])


def _program_id_from(suid, term, ctx):
    form = ctx['forms'].get(suid)
    if form is not None:
        return form.program_id
    row = ctx['latest'].get(suid)
    return row['program_id'] if row else None


def _required_dp_from(suid, term, ctx):
    if suid in ctx['sa_ids']:
        return {'amount': money(0), 'source': 'student_assistant', 'requirement_id': None, 'rule_id': None}
    rule = match_down_payment_rule(_dp_target_from(suid, term, ctx), ctx['rules'])
    if rule is not None:
        return {'amount': money(rule.amount), 'source': 'rule', 'requirement_id': None, 'rule_id': rule.id}
    prog = _program_id_from(suid, term, ctx)
    for key, label in (('student:%s' % suid, 'student'), ('program:%s' % prog, 'program'), ('term', 'term')):
        r = ctx['reqs'].get(key)
        if r is not None:
            return {'amount': money(r.amount), 'source': label, 'requirement_id': r.id, 'rule_id': None}
    pol = ctx['policy']
    if pol['min_down_payment'] is not None:
        return {'amount': pol['min_down_payment'], 'source': 'policy', 'requirement_id': None, 'rule_id': None}
    return None


def _dp_applicant_residency(applicant_id, ctx):
    """residency_of(applicant) from the prefetched applicant/address rows."""
    from website.garciano import is_garciano
    return 'resident' if is_garciano(ctx['applicants'].get(applicant_id) or {},
                                     address=ctx['addresses'].get(applicant_id) or {}) else 'non_resident'


def _dp_residency(suid, form, ctx):
    """residency_of(form.applicant) from the prefetched applicant/address rows."""
    return _dp_applicant_residency(form.applicant_id, ctx)


def _estimated_unit_tuition_from(suid, term, ctx, row):
    """estimated_unit_tuition() for a student with no Reg Form, from prefetched facts."""
    from website.sections.year_rules import year_number
    from website.sections.progression import sem_code
    pid = row.get('program_id')
    if not pid:
        return None
    res = _dp_applicant_residency(row['applicant_id'], ctx)
    rate = tuition_rate_for(term.year_name, term.semester, pid, res)
    year, sem = year_number(row['enrollment_year_level']), sem_code(term.semester)
    if rate is None or not year or not sem:
        return None
    vid = ctx['student_versions'].get(suid) or ctx['default_versions'].get(pid)
    if vid is None:
        return None
    units = ctx['curriculum_units'].get((vid, int(year), int(sem)))
    if not units:
        return None
    return unit_tuition_amount(units, rate['rate_per_unit'])


def _dp_note_from(suid, applicant_id, term, ctx, status):
    """down_payment_note() from the prefetched facts (2026-12 perf).

    The note only says whether a Tuition Fee is set up: the term assessment's tuition item,
    else the registration form's units x rate, else Accounting's matching tuition fee rules.
    Anything else falls back to the exact per-student helper."""
    if status == 'applied':
        return 'Deducted from Tuition Fee.'
    if term is None:
        return DOWN_PAYMENT_DEDUCTIBLE
    if suid in ctx.get('tuition_ea', set()):
        return DOWN_PAYMENT_DEDUCTIBLE
    form = ctx['forms'].get(suid)
    if form is not None:
        res = _dp_residency(suid, form, ctx)
        units = Decimal(str(form.total_units or 0))
        rate = tuition_rate_for(term.year_name, term.semester, form.program_id, res)
        if rate is not None and units > 0:
            return DOWN_PAYMENT_DEDUCTIBLE
        prog = ctx['programs'].get(form.program_id)
        rules = fee_rules_for(term.semester, prog.title if prog else None, YEAR_LABELS.get(form.year_level),
                              res == 'resident', academic_year=term.year_name)
        tuition = sum((money(r['amount']) for r in rules if is_tuition(r['description'])), Decimal('0.00'))
        return DOWN_PAYMENT_DEDUCTIBLE if tuition > 0 else TUITION_NOT_SET
    row = ctx['latest'].get(suid)
    if row is not None and row.get('applicant_id') == applicant_id:
        if _estimated_unit_tuition_from(suid, term, ctx, row) is not None:
            return DOWN_PAYMENT_DEDUCTIBLE
        from website.sections.year_rules import year_number
        res = _dp_applicant_residency(applicant_id, ctx)
        rules = fee_rules_for(term.semester, row['program_choice'],
                              YEAR_LABELS.get(year_number(row['enrollment_year_level'])),
                              res == 'resident', academic_year=term.year_name)
        tuition = sum((money(r['amount']) for r in rules if is_tuition(r['description'])), Decimal('0.00'))
        return DOWN_PAYMENT_DEDUCTIBLE if tuition > 0 else TUITION_NOT_SET
    ceiling, _ = tuition_ceiling(suid, applicant_id, term)
    return DOWN_PAYMENT_DEDUCTIBLE if ceiling is not None else TUITION_NOT_SET


def _down_payment_status_from(suid, applicant_id, term, ctx, req=None, with_note=True, note=None):
    req = req if req is not None else _required_dp_from(suid, term, ctx)
    dp = ctx['valid_dp'].get(suid)
    paid = money(dp['amount']) if dp else money(0)
    return {
        'description': down_payment_description(term.year_name, term.semester),
        'required': req['amount'] if req else None, 'required_source': req['source'] if req else None,
        'paid': paid, 'payment': dp,
        'status': DOWN_PAYMENT_STATUS.get(dp['status']) if dp else ('Not yet paid' if req else 'No down payment required'),
        'note': note if note is not None else (down_payment_note(suid, applicant_id, term, dp['status'] if dp else None) if with_note else None),
        'still_to_pay': max(req['amount'] - paid, money(0)) if req else None,
        'verified': bool(dp and dp['payment_id'] in ctx['verified']),
    }


def _check_policy_from(s, suid, term_id, term, ctx, req=None, deferral=None):
    pol = ctx['policy']
    deferral = deferral if deferral is not None else ctx['deferrals'].get(suid)
    dp_rule = req if req is not None else _required_dp_from(suid, term, ctx)

    def deferred(why):
        if deferral is None:
            return False, why
        return True, '%s: %s #%s authorized by %s (not a payment).' % (why.rstrip('.'), deferral['label'], deferral['id'], deferral['by'])
    if dp_rule is not None and dp_rule.get('source') == 'student_assistant':
        return True, SA_POLICY_MESSAGE
    if dp_rule is not None and dp_rule.get('source') == 'rule':
        counted = s.get('enrollment_paid', s['payments']) + s['discounts']
        ok = counted >= dp_rule['amount']
        why = f'{peso(counted)} paid of the {peso(dp_rule["amount"])} down payment.'
        return (True, why) if ok else deferred(why)
    if pol['mode'] == 'clearance':
        ok = ctx['clearance'].get(suid, False)
        return ok, ('Accounting has cleared the student.' if ok else 'Waiting for accounting clearance.')
    counted = s['verified_payments'] if pol['require_verification'] else s.get('enrollment_paid', s['payments'])
    note = ' (verified payments only)' if pol['require_verification'] else ''
    if s['assessment'] is None and pol['mode'] == 'full':
        return deferred(ASSESSMENT_NOT_GENERATED + ': the official assessment is generated at enrollment, so the '
                        '"Full payment" policy cannot be met before it. Accounting should switch the enrollment '
                        'payment policy to "Minimum down payment".')
    if pol['mode'] == 'full':
        left = max(s['total_assessment'] + s['previous_balance'] - s['discounts'] - counted, money(0))
        return (True, f'Fully paid{note}.') if left <= 0 else deferred(f'{peso(left)} still to pay{note}.')
    if pol['mode'] == 'partial':
        return (True, f'Payment received{note}.') if counted > 0 else deferred(f'No payment yet{note}.')
    req2 = req if req is not None else _required_dp_from(suid, term, ctx)
    if req2 is None:
        return deferred('The required down payment is not configured for this term.')
    ok = counted + s['discounts'] >= req2['amount']
    why = f'{peso(counted + s["discounts"])} paid of the {peso(req2["amount"])} down payment{note}.'
    return (True, why) if ok else deferred(why)


def pending_down_payment_rows(term, q=''):
    """Students enrolling in the term whose required down payment is not (fully) received.

    2026-12 perf: the route called required_down_payment / valid_down_payment / down_payment_note
    per student (~27 queries per row). The facts are prefetched once here."""
    from website.models import Applicant
    apps = Applicant.query.filter(Applicant.application_status == 'Enrolling',
                                  Applicant.student_user_id.isnot(None)) \
        .order_by(Applicant.last_name, Applicant.first_name).all()
    ctx = _dp_prefetch(term, {a.student_user_id for a in apps}, with_notes=True)
    rows = []
    for a in apps:
        suid = a.student_user_id
        if suid in ctx['sa_ids'] or suid in ctx['checkins']:
            continue
        if q and q not in ' '.join(str(x or '') for x in (a.last_name, a.first_name, a.old_student_id, a.control_number)).lower():
            continue
        req = _required_dp_from(suid, term, ctx)
        raw = ctx['valid_dp'].get(suid)
        note = _dp_note_from(suid, a.applicant_id, term, ctx, raw['status'] if raw else None)
        dp = _down_payment_status_from(suid, a.applicant_id, term, ctx, req, with_note=False, note=note)
        if dp['payment'] is not None and (dp['still_to_pay'] in (None, 0)):
            continue
        rows.append({'a': a, 'dp': dp, 'deferral': ctx['deferrals'].get(suid)})
    return rows


# ---------------------------------------------------------------------------
# 2026-12 (master prompt phase 11): financial exceptions
# ---------------------------------------------------------------------------

EXCEPTION_TYPES = {'deferred_payment': 'Deferred payment', 'payment_arrangement': 'Payment arrangement',
                   'waiver': 'Authorized waiver', 'adjustment': 'Financial adjustment'}
DEFERRAL_TYPES = ('deferred_payment', 'payment_arrangement')
EXCEPTION_REASON_MIN = 10


def active_exceptions(student_user_id, term_id):
    from website.models import FinancialException as F
    if not student_user_id or not term_id:
        return []
    return [{'id': e.id, 'type': e.exception_type, 'label': EXCEPTION_TYPES.get(e.exception_type, e.exception_type),
             'amount': money(e.amount), 'by': e.authorized_by, 'role': e.authorized_role, 'at': e.approved_at,
             'period_end': e.period_end, 'reason': e.reason}
            for e in F.query.filter_by(student_user_id=student_user_id, academic_term_id=term_id, status='active')
                            .order_by(F.id).all()]


def active_deferral(student_user_id, term_id):
    return next((e for e in active_exceptions(student_user_id, term_id) if e['type'] in DEFERRAL_TYPES), None)


def _charge_owed(assessment_id):
    _q("SELECT total_amount FROM assessments WHERE id = :a FOR UPDATE", a=assessment_id)
    amount, paid = charge_allocation([assessment_id]).get(int(assessment_id), (Decimal('0.00'), Decimal('0.00')))
    return max(amount - paid, money(0))


def create_financial_exception(actor, applicant_id, term_id, exception_type, amount, reason, period_start=None,
                               period_end=None, assessment_id=None, user_id=None, override_id=None, via_override=False):
    """Record an authorized exception. Accounting may record every type; a Registrar only a
    deferred payment, and only as part of an enrollment override (override_id).
    A deferral is NOT a payment (the balance does not change); a waiver is a 'Waiver' credit
    (not a payment, not a collection); an adjustment changes the charge amount (audited)."""
    from website.models import FinancialException as F
    if exception_type not in EXCEPTION_TYPES:
        raise FinanceError('Choose the type of exception.')
    if actor.role == 'registrar':
        if exception_type != 'deferred_payment' or not via_override:
            raise FinanceError('A Registrar can only defer the enrollment payment, through the enrollment override.')
    elif actor.role != 'accounting':
        raise FinanceError('Only accounting personnel can approve financial exceptions.')
    reason = (reason or '').strip()
    if len(reason) < EXCEPTION_REASON_MIN:
        raise FinanceError('Give the reason for the exception (at least %d characters).' % EXCEPTION_REASON_MIN)
    app = _q("SELECT applicant_id, student_user_id FROM applicants WHERE applicant_id = :a FOR UPDATE", a=applicant_id).mappings().first()
    if not app or not app['student_user_id']:
        raise FinanceError('Student not found or not linked to a student account.')
    term = db.session.get(AcademicTerm, int(term_id)) if term_id else None
    if term is None:
        raise FinanceError('Choose the academic year and semester.')
    amt = whole_money(amount, 'exception amount')
    if amt < 0 or (amt == 0 and exception_type in ('waiver',)):
        raise FinanceError('Enter a valid amount.')

    def _date(v):
        if not v:
            return None
        if isinstance(v, date):
            return v
        try:
            return datetime.strptime(str(v), '%Y-%m-%d').date()
        except ValueError:
            raise FinanceError('Enter valid dates.')
    ps, pe = _date(period_start), _date(period_end)
    if ps and pe and pe < ps:
        raise FinanceError('The end of the period is before its start.')
    ea = EnrollmentAssessment.query.filter_by(student_user_id=app['student_user_id'], academic_term_id=term.id).first()
    if exception_type in DEFERRAL_TYPES and active_deferral(app['student_user_id'], term.id):
        raise FinanceError('An active deferred payment / payment arrangement already exists for this enrollment.')
    if exception_type in ('waiver', 'adjustment'):
        if not assessment_id:
            raise FinanceError('Choose the charge.')
        owner = _q("SELECT student_id FROM assessments WHERE id = :a", a=assessment_id).scalar()
        if owner not in _student_applicant_ids(app['student_user_id']):
            raise FinanceError('That charge does not belong to this student.')
    exc = F(exception_type=exception_type, student_user_id=app['student_user_id'], applicant_id=applicant_id,
            academic_term_id=term.id, enrollment_assessment_id=ea.id if ea else None,
            assessment_id=int(assessment_id) if assessment_id else None, amount=amt, reason=reason[:1000],
            period_start=ps, period_end=pe, status='active', authorized_by=actor.name, authorized_role=actor.role,
            authorized_user_id=user_id, approved_at=now_ph(), override_id=override_id)
    db.session.add(exc)
    db.session.flush()
    if exception_type == 'waiver':
        owed = _charge_owed(assessment_id)
        if amt > owed:
            raise FinanceError('The waiver (%s) is more than what is still owed on the charge (%s).' % (peso(amt), peso(owed)))
        res = _q("INSERT INTO payments (student_id, assessment_id, amount_paid, payment_date, payment_method, remark, cashier_username) "
                 "VALUES (:s, :a, :amt, :d, 'Waiver', :r, :c)", s=_q("SELECT student_id FROM assessments WHERE id = :a", a=assessment_id).scalar(),
                 a=assessment_id, amt=amt, d=today_ph(), r=('Waiver #%s' % exc.id)[:100], c=actor.name)
        exc.credit_payment_id = res.lastrowid
        resync_assessment(assessment_id)
    elif exception_type == 'adjustment':
        before, _ = adjust_charge(actor, assessment_id, amt, 'Financial exception #%s: %s' % (exc.id, reason))
        exc.status = 'fulfilled'
    _audit('financial_exception_create', actor, applicant_id=applicant_id, ea_id=exc.enrollment_assessment_id,
           details={'id': exc.id, 'type': exception_type, 'amount': amt, 'reason': reason, 'term_id': term.id,
                    'charge': assessment_id, 'period': [ps, pe], 'override_id': override_id})
    db.session.flush()
    return exc


def close_financial_exception(actor, exception_id, status, reason):
    """Cancel (or mark fulfilled) an exception. A cancelled waiver gets a contra entry, so the
    charge is owed again; nothing is deleted. Adjustments are corrected by a new adjustment."""
    from website.models import FinancialException as F
    _require_accounting(actor, 'close financial exceptions')
    exc = db.session.get(F, int(exception_id))
    if exc is None:
        raise FinanceError('Exception not found.')
    if exc.status != 'active':
        raise FinanceError('This exception is already %s.' % exc.status)
    if status not in ('cancelled', 'fulfilled'):
        raise FinanceError('Choose cancelled or fulfilled.')
    reason = (reason or '').strip()
    if not reason:
        raise FinanceError('Give the reason.')
    if exc.exception_type == 'waiver' and status == 'cancelled' and exc.credit_payment_id:
        p = _payment(exc.credit_payment_id)
        res = _q("INSERT INTO payments (student_id, assessment_id, amount_paid, payment_date, payment_method, remark, receipt_number, cashier_username) "
                 "VALUES (:s, :a, :amt, :d, 'Reversal', :r, NULL, :c)", s=p['student_id'], a=p['assessment_id'],
                 amt=-money(p['amount_paid']), d=today_ph(), r=('Reversal of waiver #%s' % exc.id)[:100], c=actor.name)
        db.session.add(PaymentReversal(payment_id=p['id'], reversal_payment_id=res.lastrowid, reason=('Waiver cancelled: ' + reason)[:255],
                                       reversed_by=actor.name, reversed_role=actor.role, reversed_at=now_ph()))
        resync_assessment(p['assessment_id'])
    exc.status, exc.closed_by, exc.closed_at, exc.close_reason = status, actor.name, now_ph(), reason[:500]
    _audit('financial_exception_' + status, actor, applicant_id=exc.applicant_id, details={'id': exc.id, 'reason': reason})
    return exc


def exception_rows(term_id=None, status=None, exception_type=None):
    from website.models import FinancialException as F, Applicant
    q = F.query
    if term_id:
        q = q.filter_by(academic_term_id=term_id)
    if status:
        q = q.filter_by(status=status)
    if exception_type:
        q = q.filter_by(exception_type=exception_type)
    return [{'e': e, 'label': EXCEPTION_TYPES.get(e.exception_type), 'applicant': db.session.get(Applicant, e.applicant_id),
             'term': db.session.get(AcademicTerm, e.academic_term_id)} for e in q.order_by(F.id.desc()).limit(1000).all()]


def find_student(identifier):
    """Applicant (latest application) by student number, control number or applicant id."""
    ident = (identifier or '').strip()
    if not ident:
        return None
    row = _q("SELECT a.applicant_id FROM applicants a WHERE a.old_student_id = :i OR a.control_number = :i "
             "OR CAST(a.applicant_id AS CHAR) = :i ORDER BY a.applicant_id DESC LIMIT 1", i=ident).scalar()
    if row is None:
        row = _q("SELECT a.applicant_id FROM control_numbers c JOIN applicants a ON a.student_user_id = c.student_user_id "
                 "WHERE c.number = :i ORDER BY a.applicant_id DESC LIMIT 1", i=ident).scalar()
    from website.models import Applicant
    return db.session.get(Applicant, row) if row else None


# ---------------------------------------------------------------------------
# 2026-12 (phases 15-17): collections, reconciliation, reports
# ---------------------------------------------------------------------------

def collection_rows(date_from=None, date_to=None, cashier=None, term_id=None):
    """VALID collections (money received, not reversed, not a credit) with category:
    'Down payment' / 'Tuition' / 'Other fees' and term."""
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
    if term_id:
        where.append("COALESCE(ee.academic_term_id, dp.academic_term_id) = :t")
        params['t'] = term_id
    sql = f"""SELECT p.id, p.payment_date, p.amount_paid, p.payment_method, p.receipt_number, p.cashier_username, p.remark,
                     p.student_id, a.first_name, a.last_name, COALESCE(NULLIF(a.old_student_id, ''), a.control_number) AS student_number,
                     ch.description AS charge_description, dp.id AS dp_id, dpt.year_name AS dp_year, dpt.semester AS dp_semester,
                     t.year_name AS term_year, t.semester AS term_semester, pv.status AS verification
              FROM payments p
              JOIN applicants a ON a.applicant_id = p.student_id
              LEFT JOIN assessments ch ON ch.id = p.assessment_id
              LEFT JOIN down_payments dp ON dp.payment_id = p.id
              LEFT JOIN academic_terms dpt ON dpt.id = dp.academic_term_id
              LEFT JOIN enrollment_assessment_items ei ON ei.assessment_id = p.assessment_id
              LEFT JOIN enrollment_assessments ee ON ee.id = ei.enrollment_assessment_id
              LEFT JOIN academic_terms t ON t.id = COALESCE(ee.academic_term_id, dp.academic_term_id)
              LEFT JOIN payment_verifications pv ON pv.payment_id = p.id
              WHERE {' AND '.join(where)} AND {VALID_COLLECTION_WHERE}
              ORDER BY p.payment_date, p.id"""
    out = []
    for r in _q(sql, **params).mappings():
        r = dict(r)
        r['amount_paid'] = money(r['amount_paid'])
        r['category'] = 'Down payment' if r['dp_id'] else ('Tuition' if is_tuition(r['charge_description']) else 'Other fees')
        r['description'] = (down_payment_description(r['dp_year'], r['dp_semester']) if r['dp_id']
                            else (r['charge_description'] or r['remark'] or 'Payment'))
        out.append(r)
    return out


def reversed_rows(date_from=None, date_to=None, cashier=None):
    where, params = ["1=1"], {}
    if date_from:
        where.append("DATE(r.reversed_at) >= :df")
        params['df'] = date_from
    if date_to:
        where.append("DATE(r.reversed_at) <= :dt")
        params['dt'] = date_to
    if cashier:
        where.append("p.cashier_username = :c")
        params['c'] = cashier
    return [dict(r) for r in _q(f"""SELECT p.id, p.payment_date, p.amount_paid, p.payment_method, p.receipt_number, p.cashier_username,
                                          a.first_name, a.last_name, r.reason, r.reversed_by, r.reversed_at
                                   FROM payment_reversals r JOIN payments p ON p.id = r.payment_id
                                   JOIN applicants a ON a.applicant_id = p.student_id
                                   WHERE {' AND '.join(where)} ORDER BY r.reversed_at""", **params).mappings()]


def group_totals(rows, key):
    out = {}
    for r in rows:
        out[r[key]] = out.get(r[key], money(0)) + r['amount_paid']
    return dict(sorted(out.items()))


def save_reconciliation(actor, collection_date, cashier_username, counted_cash, notes=None):
    """Record the cashier's counted cash for a day against the system's cash collections."""
    from website.models import CashReconciliation as C
    if actor.role not in ('cashier', 'accounting'):
        raise FinanceError('Only cashier or accounting personnel can reconcile collections.')
    if actor.role == 'cashier' and cashier_username != actor.name:
        raise FinanceError('A cashier can only reconcile their own collections.')
    try:
        day = datetime.strptime(str(collection_date), '%Y-%m-%d').date()
    except ValueError:
        raise FinanceError('Enter a valid date.')
    if day > today_ph():
        raise FinanceError('The date cannot be in the future.')
    # Counted cash must be able to match the ledger exactly, and a day's collections
    # can include a legacy centavo payment. Not a whole-peso-only field.
    counted = money(counted_cash)
    if counted < 0:
        raise FinanceError('The counted cash cannot be negative.')
    rows = collection_rows(day, day, cashier_username)
    expected_cash = sum((r['amount_paid'] for r in rows if r['payment_method'] == 'Cash'), money(0))
    expected_total = sum((r['amount_paid'] for r in rows), money(0))
    if C.query.filter_by(collection_date=day, cashier_username=cashier_username).first():
        raise FinanceError('This day is already reconciled for %s.' % cashier_username)
    rec = C(collection_date=day, cashier_username=cashier_username, expected_cash=expected_cash, counted_cash=counted,
            variance=counted - expected_cash, expected_total=expected_total, payment_count=len(rows),
            notes=(notes or '').strip()[:500] or None, recorded_by=actor.name, recorded_role=actor.role, recorded_at=now_ph())
    db.session.add(rec)
    db.session.flush()
    _audit('cash_reconciliation', actor, details={'id': rec.id, 'date': day, 'cashier': cashier_username, 'expected_cash': expected_cash,
                                                  'counted_cash': counted, 'variance': rec.variance})
    return rec


def term_balance_rows(term_id):
    """summary() of every student with an official assessment or an enrollment form in the term.

    2026-12 perf: summary() was run once per student (~14 queries each). The facts are now
    prefetched once and the summaries computed in memory (summary_bulk)."""
    from website.models import Applicant
    sids = {r[0]: r[1] for r in _q("SELECT student_user_id, applicant_id FROM enrollment_assessments WHERE academic_term_id = :t", t=term_id)}
    for r in _q("SELECT student_user_id, applicant_id FROM registration_forms WHERE academic_term_id = :t", t=term_id):
        sids.setdefault(r[0], r[1])
    if not sids:
        return []
    summaries = summary_bulk(list(sids), term_id)
    apps = {a.applicant_id: a for a in Applicant.query.filter(
        Applicant.applicant_id.in_(list(sids.values()))).all()}
    out = [{'applicant': apps.get(aid), 's': summaries.get(sid) or summary(sid, term_id)}
           for sid, aid in sids.items()]
    out = [r for r in out if r['applicant'] is not None]
    out.sort(key=lambda r: ((r['applicant'].last_name or '').lower(), (r['applicant'].first_name or '').lower()))
    return out


# ---------------------------------------------------------------------------
# 2026-12 (phase 16): receipts
# ---------------------------------------------------------------------------

def receipt_data(payment_id):
    """Everything a receipt prints for one payment, from the ledger (no new transaction).
    Returns None when the payment does not exist."""
    pay = _q("SELECT p.student_id FROM payments p WHERE p.id = :p", p=payment_id).mappings().first()
    if not pay:
        return None
    app = _q("SELECT applicant_id, student_user_id, first_name, last_name, middle_name, program_choice, enrollment_year_level, "
             "COALESCE(NULLIF(old_student_id, ''), control_number) AS student_number FROM applicants WHERE applicant_id = :a",
             a=pay['student_id']).mappings().first()
    row = next((r for r in payment_rows([pay['student_id']]) if r['id'] == payment_id), None)
    if row is None:
        return None
    year, sem = (row.get('dp_year'), row.get('dp_semester')) if row.get('dp_term_id') else (row.get('term_year'), row.get('term_semester'))
    note = None
    if row.get('dp_term_id'):
        term = db.session.get(AcademicTerm, row['dp_term_id'])
        note = down_payment_note(app['student_user_id'], app['applicant_id'], term, row.get('dp_status'))
        if row.get('dp_status') == 'applied' and row.get('charge_description'):
            note = 'Deducted from %s.' % row['charge_description']
    category = ('Enrollment Down Payment' if row.get('dp_term_id') else
                ('Tuition Fee' if is_tuition(row.get('charge_description')) else (row.get('charge_description') or 'Other')))
    status = ('Reversal entry' if row['is_reversal'] else 'Reversed' if row['is_reversed'] else
              'Credit (not a payment)' if row.get('category_method') in CREDIT_METHODS else
              'Verified' if row.get('verification') == 'verified' else 'Recorded (for verification)')
    prints = int(_q("SELECT COUNT(*) FROM finance_audit_log WHERE action = 'receipt_print' AND payment_id = :p", p=payment_id).scalar() or 0)
    return {'payment': row, 'student': dict(app), 'academic_year': year, 'semester': sem, 'description': row['description'],
            'print_label': receipt_print_label(row),
            'fee_category': category, 'note': note, 'status': status, 'amount': money(row['amount_paid']),
            'reference': 'PAY-%06d' % row['id'], 'print_count': prints, 'is_reprint': prints > 0,
            'student_user_id': app['student_user_id']}


def log_receipt_print(actor, payment_id, kind):
    """Every print/reprint is logged; it never creates a payment."""
    applicant = _q("SELECT student_id FROM payments WHERE id = :p", p=payment_id).scalar()
    _audit('receipt_print', actor, applicant_id=applicant, payment_id=payment_id, details={'kind': kind})


def attach_down_payment(s, student_user_id, term_id):
    """Add finance.down_payment_status() to a summary for the balance panel (in place)."""
    term = db.session.get(AcademicTerm, term_id) if term_id else None
    if s is not None and term is not None and student_user_id:
        aid = (_student_applicant_ids(student_user_id) or [None])[-1]
        s['down_payment'] = down_payment_status(student_user_id, aid, term)
    return s


def student_charges(student_user_id):
    """Every charge of the student with what is still owed and its term (for picking a charge)."""
    ids = _student_applicant_ids(student_user_id)
    if not ids:
        return []
    rows = [dict(r) for r in _q("SELECT a.id, a.description, a.total_amount, COALESCE(SUM(p.amount_paid), 0) AS paid "
                                "FROM assessments a LEFT JOIN payments p ON p.assessment_id = a.id WHERE a.student_id IN :ids "
                                "GROUP BY a.id, a.description, a.total_amount ORDER BY a.id", ids=ids).mappings()]
    labels = charge_term_labels([r['id'] for r in rows])
    alloc = charge_allocation([r['id'] for r in rows])
    return [{'id': r['id'], 'description': r['description'], 'amount': money(r['total_amount']),
             'owed': max(money(r['total_amount']) - alloc.get(r['id'], (0, money(r['paid'])))[1], money(0)),
             'term': labels.get(r['id'])} for r in rows]
