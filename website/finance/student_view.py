"""What a STUDENT may see of their account, by enrollment stage (2026-11 round 2, item 6).

While ENROLLING (not yet checked in for the term) the student sees only the enrollment
payment: what is required, what was paid, the verification status and what remains of
the requirement. The tuition assessment and its balance are not put into the view model
at all, so no template can show them by accident (backend data handling, not frontend
hiding).

Once ENROLLED (checked in for the term) the student gets the full Statement of Account:

    Total Assessment                 P20,000.00
    Less: Enrollment Payment         (P3,000.00)
    Less: Other Payments             (P    0.00)
    Less: Discounts                  (P    0.00)
    Remaining Balance                P17,000.00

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
                 'allocated_payments', 'waivers')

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
        lines.append(('Other Charges', service.money(s['provisional_charges']), False))
    lines.append(('Less: %s' % (dp_status['description'] if dp_status else 'Enrollment Down Payment'), dp, True))
    if other:
        lines.append(('Less: Other Payments', other, True))
    if s['discounts']:
        lines.append(('Less: Discounts', service.money(s['discounts']), True))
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
    }
    return {k: view[k] for k in ENROLLED_KEYS}


def _public_payment(p):
    """Only what the student needs of one payment row."""
    return {'id': p.get('id'), 'date': p.get('payment_date'), 'receipt_number': p.get('receipt_number'),
            'method': p.get('payment_method'), 'amount': service.money(p.get('amount_paid')),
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
        return enrolled_view(s, service.valid_down_payment(student_user_id, term.id),
                             _term_payments(student_user_id, term.id, s, True), label.strip(), dps)
    req = service.enrollment_requirement(student_user_id, term.id, s)
    return enrolling_view(s, req, _term_payments(student_user_id, term.id, s, False), label.strip(), dps)
