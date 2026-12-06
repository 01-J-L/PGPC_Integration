"""What a STUDENT may see of their account, by enrollment stage (2026-11 round 2, item 6).

While ENROLLING (not yet checked in for the term) the student sees only the enrollment
payment: what is required, what was paid, the verification status and what remains of
the requirement. The tuition assessment and its balance are not put into the view model
at all, so no template can show them by accident (backend data handling, not frontend
hiding).

Once ENROLLED (checked in for the term) the student gets the full Statement of Account
(2026-12: Tuition / Other Charges breakdown, shown above the Payments table):

    Tuition                          P15,000.00
    Other Charges                     P2,000.00   (every non-tuition assessment fee, itemized)
    Total Assessment                 P17,000.00   (= Tuition + Other Charges)
    Total Payments                   (P3,000.00)  (incl. the Enrollment Down Payment)
    Less: Discounts                  (P    0.00)
    Remaining Balance                P14,000.00

With no open term, an enrolled student sees the whole account (history_view), built from
the same ledger as Accounting's Statement of Account (finance.statement).

All figures come from finance.service.summary(), the same function Accounting's pages
use, so the student and Accounting always see the same balance. The enrollment payment
(the term's down payment, website.finance.service.valid_down_payment) is already one of
the payments in summary()['payments']: it is shown as its own line and subtracted from
"Other Payments", never counted twice. A reversed down payment no longer counts.
"""
from decimal import Decimal

from website.finance import service

STAGE_ENROLLING = 'enrolling'
STAGE_ENROLLED = 'enrolled'

ENROLLING_KEYS = ('stage', 'term_label', 'required', 'required_label', 'amount_paid', 'verification_status',
                  'remaining', 'met', 'message', 'payments', 'down_payment', 'previous_balance', 'previous_by_term',
                  'unapplied_credit')
ENROLLED_KEYS = ('stage', 'term_label', 'total_assessment', 'previous_balance', 'enrollment_payment',
                 'other_payments', 'discounts', 'remaining', 'payment_status', 'verification_status', 'lines',
                 'payments', 'assessment_generated', 'unapplied_credit', 'down_payment', 'previous_by_term',
                 'allocated_payments', 'waivers',
                 # 2026-12 tuition / other charges breakdown (summary block above the Payments table)
                 'tuition', 'other_charges', 'other_items', 'total_payments', 'payment_lines',
                 'provisional_charges', 'verified_payments', 'unverified_payments',
                 # 2026-12-C (CR-3): the voucher (full Tuition Fee) on its own line
                 'vouchers', 'other_discounts')
# 2026-12: no active term - the student's whole ledger, from the statement module
HISTORY_KEYS = ('stage', 'tuition', 'other_charges', 'other_items', 'total_assessment', 'total_payments',
                'discounts', 'adjustments', 'remaining', 'unapplied_credit', 'payment_status', 'payments', 'charges')

ZERO = Decimal('0.00')


def _verification(s, has_payment):
    if not has_payment:
        return 'No payment yet'
    return s['verification_status'] or 'For Verification'


def enrolling_view(s, req, payments, term_label='', down_payment=None):
    """Pure: build the enrolling view from summary `s`, enrollment_requirement `req`."""
    required = req.get('required')
    # 2026-12: the held down payment is not part of s['payments'] before the assessment
    # exists (it is not deducted from anything yet), but it IS what the student paid.
    amount_paid = service.money(s.get('enrollment_paid', s['payments']))
    if required is None:
        label = {'partial': 'Any payment toward your fees', 'clearance': 'Clearance by Accounting',
                 'full': 'Full assessment (prepared after your registration form is finalized)'}.get(req.get('mode'), '—')
    else:
        label = service.peso(required)
    view = {
        'stage': STAGE_ENROLLING,
        'term_label': term_label,
        'required': required,
        'required_label': label,
        'amount_paid': amount_paid,
        'verification_status': _verification(s, amount_paid > 0),
        'remaining': req.get('still_to_pay'),
        'met': bool(req.get('ok')),
        'message': req.get('message'),
        'payments': [_public_payment(p) for p in payments],
        # 2026-12: the down payment (advance payment) and what is owed from earlier terms
        'down_payment': down_payment,
        'previous_balance': service.money(s.get('previous_balance')),
        'previous_by_term': s.get('previous_by_term') or [],
        'unapplied_credit': service.money(s.get('unapplied_credit')),
    }
    return {k: view[k] for k in ENROLLING_KEYS}


def enrolled_view(s, down_payment, payments, term_label='', dp_status=None):
    """Pure: build the full statement from summary `s` and the valid down payment (or None)."""
    paid = service.money(s['payments'])
    dp = service.money(down_payment['amount']) if down_payment else ZERO
    dp = min(dp, paid) if paid > 0 else ZERO          # never show more than was actually paid
    other = paid - dp
    lines = [('Total Assessment', service.money(s['total_assessment']), False)]
    if s['previous_balance']:
        lines.append(('Previous Balance', service.money(s['previous_balance']), False))
    if s.get('provisional_charges'):
        # 2026-12: no longer labelled "Other Charges" - that name now means the term's
        # non-tuition assessment fees. These are charges made before the official assessment.
        lines.append(('Charges Before Official Assessment', service.money(s['provisional_charges']), False))
    dp_label = 'Less: %s' % (dp_status['description'] if dp_status else 'Enrollment Down Payment')
    lines.append((dp_label, dp, True))
    # what Total Payments is made of - only worth listing when it includes the down payment
    payment_lines = [{'label': dp_label, 'amount': dp}] if dp else []
    if other:
        lines.append(('Less: Other Payments', other, True))
        if dp:
            payment_lines.append({'label': 'Less: Other Payments', 'amount': other})
    vouchers = service.money(s.get('vouchers'))
    if vouchers:
        lines.append(('Less: ' + service.VOUCHER_LABEL, vouchers, True))      # 2026-12-C (CR-3)
    if service.money(s['discounts']) - vouchers:
        lines.append(('Less: Discounts', service.money(s['discounts']) - vouchers, True))
    if s.get('waivers'):
        lines.append(('Less: Waived (not a payment)', service.money(s['waivers']), True))
    view = {
        'stage': STAGE_ENROLLED,
        'term_label': term_label,
        'total_assessment': service.money(s['total_assessment']),
        'previous_balance': service.money(s['previous_balance']),
        'enrollment_payment': dp,
        'other_payments': other,
        'discounts': service.money(s['discounts']),
        'vouchers': service.money(s.get('vouchers')),
        'other_discounts': service.money(s['discounts']) - service.money(s.get('vouchers')),
        'remaining': service.money(s['remaining']),
        'payment_status': s['payment_status'],
        'verification_status': s['verification_status'],
        'lines': [{'label': l, 'amount': a, 'deduction': d} for l, a, d in lines],
        'payments': [_public_payment(p) for p in payments],
        'assessment_generated': bool(s.get('assessment_generated')),
        'unapplied_credit': service.money(s.get('unapplied_credit')),
        'down_payment': dp_status,
        'previous_by_term': s.get('previous_by_term') or [],
        'allocated_payments': service.money(s.get('allocated_payments')),
        'waivers': service.money(s.get('waivers')),
        # 2026-12: Tuition + Other Charges = Total Assessment (same charges, from summary())
        'tuition': service.money(s.get('tuition')),
        'other_charges': service.money(s.get('other_charges')),
        'other_items': [{'description': d, 'amount': service.money(a)} for d, a in (s.get('other_items') or [])],
        'total_payments': paid,
        'payment_lines': payment_lines,
        'provisional_charges': service.money(s.get('provisional_charges')),
        'verified_payments': service.money(s.get('verified_payments')),
        'unverified_payments': max(paid - service.money(s.get('verified_payments')), ZERO),
    }
    return {k: view[k] for k in ENROLLED_KEYS}


def history_view(charges, payment_rows):
    """Pure: the student's whole account when no term is open (2026-12).

    `charges` are the student's assessments rows (statement._charges) and `payment_rows`
    finance.service.payment_rows() rows. Totals come from statement.summarize(), the ledger
    Accounting's Statement of Account uses - never from the cached assessments.balance
    column and never with floats. Reversed payments and their reversal entries cancel out;
    an excess is reported as unapplied credit, never a negative balance."""
    from website.finance import statement
    t = statement.summarize(statement.build_entries(charges, payment_rows))
    bd = service.assessment_breakdown([(c['description'], c['total_amount']) for c in charges])
    public = [p for p in payment_rows if p.get('category_method') not in service.CREDIT_METHODS
              and p.get('payment_method') not in service.CREDIT_METHODS]
    public.sort(key=lambda p: (str(p.get('payment_date') or ''), p.get('id') or 0), reverse=True)
    view = {
        'stage': 'history',
        'tuition': bd['tuition'],
        'other_charges': bd['other_charges'],
        'other_items': [{'description': d, 'amount': a} for d, a in bd['other_items']],
        'total_assessment': t['charges'],
        'total_payments': t['payments'],
        'discounts': t['discounts'],
        'adjustments': t['adjustments'],
        'remaining': t['remaining'],
        'unapplied_credit': t['unapplied_credit'],
        'payment_status': t['status'],
        'payments': [_public_payment(p) for p in public],
        'charges': [{'description': c['description'], 'amount': service.money(c['total_amount']),
                     'date': statement._d(c['created_at'])} for c in charges],
    }
    return {k: view[k] for k in HISTORY_KEYS}


def for_history(student_user_id):
    """history_view() for a student account (every application of the student)."""
    from website.finance import statement
    aids = service._student_applicant_ids(student_user_id)
    return history_view(statement._charges(aids), service.payment_rows(aids) if aids else [])


def _public_payment(p):
    """Only what the student needs of one payment row."""
    amount = service.money(p.get('amount_paid'))
    # 2026-12: a reversal (contra) entry is shown as "(P5,000.00)" with status Reversal, never as
    # a negative peso amount; `amount` keeps the sign for the logic, `display_amount` is for display.
    return {'id': p.get('id'), 'date': p.get('payment_date'), 'receipt_number': p.get('receipt_number'),
            'method': p.get('payment_method'), 'amount': amount, 'display_amount': abs(amount),
            'negative': amount < 0,
            'verification': 'Verified' if p.get('verification') == 'verified' else 'For Verification',
            'reversed': bool(p.get('is_reversed')), 'reversal': bool(p.get('is_reversal')),
            'description': p.get('description') or service.payment_description(p),
            'dp_status': p.get('dp_status_label')}


def _term_payments(student_user_id, term_id, s, enrolled):
    """Payment rows of this term only (enrolling: the enrollment payment(s) only)."""
    aids = service._student_applicant_ids(student_user_id)
    current = {i.assessment_id for i in s['assessment'].items} if s['assessment'] else set()
    out = []
    for p in service.payment_rows(aids):
        if p.get('category_method') in service.CREDIT_METHODS:
            continue
        this_term_dp = p.get('dp_term_id') == term_id          # held or already applied
        if enrolled and (p['assessment_id'] in current or this_term_dp):
            out.append(p)
        elif not enrolled and (this_term_dp or (p['assessment_id'] is not None and p['assessment_id'] in current)):
            out.append(p)
    out.sort(key=lambda p: (str(p.get('payment_date') or ''), p.get('id') or 0), reverse=True)
    return out


def for_student(student_user_id, term):
    """The student's view model for `term` (an AcademicTerm), chosen by stage."""
    from website.checkin.service import is_checked_in
    s = service.summary(student_user_id, term.id)
    label = '%s %s' % (term.year_name or '', term.semester or '')
    aid = (service._student_applicant_ids(student_user_id) or [None])[-1]
    dps = service.down_payment_status(student_user_id, aid, term)
    if is_checked_in(student_user_id, term.id):
        view = enrolled_view(s, service.valid_down_payment(student_user_id, term.id),
                             _term_payments(student_user_id, term.id, s, True), label.strip(), dps)
        try:        # 2026-12-E (CR-3b): tuition of regular vs back subjects (display only)
            view['tuition_split'] = service.tuition_split(student_user_id, term.id)
        except Exception as e:
            print('[WARN] tuition split unavailable: %s' % e)
        return view
    req = service.enrollment_requirement(student_user_id, term.id, s)
    return enrolling_view(s, req, _term_payments(student_user_id, term.id, s, False), label.strip(), dps)
