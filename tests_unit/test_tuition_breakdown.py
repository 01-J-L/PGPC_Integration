"""2026-12: Tuition / Other Charges / Total Assessment breakdown, DB-free.

Pure rules (finance.service.assessment_breakdown, official_form.fee_breakdown,
student_view.enrolled_view / history_view) and the rendered pages, for scenarios A-E, G, H
and J of the task. The MySQL integration version is tests/test_2026_12_tuition_breakdown.py.
"""
import datetime as dt
import html as _html
import re
from decimal import Decimal as D
from types import SimpleNamespace as NS

import pytest
from flask import g, render_template, session

from website.finance import service as FIN
from website.finance import student_view as SV
from website.registration import official_form as OF

TASK_FEES = [('Tuition Fee', 15000), ('Registration Fee', 500), ('Miscellaneous Fee', 1000), ('Laboratory Fee', 500)]


@pytest.fixture()
def ctx(app):
    with app.test_request_context('/'):
        g._sidebar_counts = {}
        yield app


def summary(fees, payments='0', remaining=None, **kw):
    """A finance.service.summary()-shaped dict built the way summary() builds it."""
    bd = FIN.assessment_breakdown(fees)
    paid = D(payments)
    s = {'assessment': object(), 'total_assessment': bd['total'], 'tuition': bd['tuition'],
         'other_charges': bd['other_charges'], 'tuition_items': bd['tuition_items'], 'other_items': bd['other_items'],
         'previous_balance': D('0'), 'discounts': D('0'), 'waivers': D('0'), 'payments': paid,
         'verified_payments': paid, 'remaining': D(remaining) if remaining is not None else max(bd['total'] - paid, D('0')),
         'payment_status': 'Partially Paid', 'verification_status': None, 'provisional_charges': D('0'),
         'assessment_generated': True, 'unapplied_credit': D('0'), 'allocated_payments': paid, 'previous_by_term': []}
    s.update(kw)
    return s


# ------------------------------------------------------------------ pure breakdown
def test_breakdown_tuition_only():                                                       # A
    bd = FIN.assessment_breakdown([('Tuition Fee', 15000)])
    assert (bd['tuition'], bd['other_charges'], bd['total']) == (D('15000.00'), D('0.00'), D('15000.00'))
    assert bd['other_items'] == []


def test_breakdown_tuition_with_additional_charges():                                    # B
    bd = FIN.assessment_breakdown(TASK_FEES)
    assert bd['tuition'] == D('15000.00') and bd['other_charges'] == D('2000.00') and bd['total'] == D('17000.00')
    assert [d for d, _ in bd['other_items']] == ['Registration Fee', 'Miscellaneous Fee', 'Laboratory Fee']
    assert all(isinstance(a, D) for _, a in bd['other_items'])


def test_breakdown_is_decimal_exact_and_never_adds_a_charge_twice():
    fees = [('Tuition Fee', '0.10'), ('Misc', '0.20'), ('Lab', '0.10'), ('Tuition (lab units)', '0.05')]
    bd = FIN.assessment_breakdown(fees)
    assert bd['tuition'] == D('0.15') and bd['other_charges'] == D('0.30') and bd['total'] == D('0.45')
    assert len(bd['tuition_items']) + len(bd['other_items']) == len(fees)
    assert FIN.assessment_breakdown([]) == {'tuition': D('0.00'), 'tuition_items': [], 'other_charges': D('0.00'),
                                            'other_items': [], 'total': D('0.00')}


def test_regform_breakdown_matches_the_finance_breakdown():                              # G
    rf = OF.fee_breakdown(TASK_FEES)
    bd = FIN.assessment_breakdown(TASK_FEES)
    assert rf['tuition'] == bd['tuition'] and rf['other_charges'] == bd['other_charges'] and rf['total'] == bd['total']
    assert rf['tuition_rows'] == [('Tuition Fee', D('15000.00'))]
    assert [a for _, a in rf['other_rows']] == sorted(a for _, a in rf['other_rows'])      # the sheet's order


# ------------------------------------------------------------------ view model
def test_enrolled_view_scenarios_A_to_D():
    for fees, paid, tuition, other, total, remaining in (
            ([('Tuition Fee', 15000)], '5000', '15000', '0', '15000', '10000'),            # A
            (TASK_FEES, '5000', '15000', '2000', '17000', '12000'),                        # B
            (TASK_FEES, '17000', '15000', '2000', '17000', '0'),                           # C
            (TASK_FEES, '10000', '15000', '2000', '17000', '7000')):                       # D (5,000 + 3,000 + 2,000)
        v = SV.enrolled_view(summary(fees, paid), None, [])
        assert (v['tuition'], v['other_charges'], v['total_assessment']) == (D(tuition), D(other), D(total))
        assert v['tuition'] + v['other_charges'] == v['total_assessment']
        assert v['total_payments'] == D(paid) and v['remaining'] == D(remaining)
        assert set(v) == set(SV.ENROLLED_KEYS)


def test_enrolled_view_down_payment_is_one_of_the_payments_not_extra():                  # E
    v = SV.enrolled_view(summary(TASK_FEES, '3000'), {'amount': D('3000'), 'status': 'applied'}, [])
    assert v['total_payments'] == D('3000') and v['enrollment_payment'] == D('3000') and v['other_payments'] == 0
    assert [l['label'] for l in v['payment_lines']] == ['Less: Enrollment Down Payment']
    assert v['remaining'] == D('14000')
    v = SV.enrolled_view(summary(TASK_FEES, '5000'), {'amount': D('3000')}, [])
    assert sum(l['amount'] for l in v['payment_lines']) == v['total_payments'] == D('5000')


def test_provisional_charges_are_no_longer_called_other_charges():
    v = SV.enrolled_view(summary(TASK_FEES, provisional_charges=D('750')), None, [])
    labels = [l['label'] for l in v['lines']]
    assert 'Other Charges' not in labels and 'Charges Before Official Assessment' in labels


def test_reversal_entry_is_never_a_negative_amount():
    p = SV._public_payment({'id': 9, 'amount_paid': D('-5000'), 'is_reversal': True, 'payment_method': 'Reversal'})
    assert p['amount'] == D('-5000.00') and p['display_amount'] == D('5000.00') and p['negative']


def test_history_view_from_the_ledger():                                                 # J (no active term)
    charges = [{'id': 1, 'description': 'Tuition Fee', 'total_amount': D('15000'), 'created_at': dt.datetime(2026, 6, 1)},
               {'id': 2, 'description': 'Laboratory Fee', 'total_amount': D('500'), 'created_at': dt.datetime(2026, 6, 1)},
               {'id': 3, 'description': 'Registration Fee', 'total_amount': D('1500'), 'created_at': dt.datetime(2026, 6, 1)}]

    def p(i, amt, method='Cash', **kw):
        row = {'id': i, 'amount_paid': D(amt), 'payment_method': method, 'category_method': method,
               'payment_date': dt.date(2026, 6, 2), 'receipt_number': 'OR-%d' % i, 'verification': 'verified',
               'is_reversed': False, 'is_reversal': False, 'remark': None, 'assessment_id': 1}
        row.update(kw)
        return row
    rows = [p(1, '6000'), p(2, '1000', is_reversed=True), p(3, '-1000', 'Reversal', is_reversal=True),
            p(4, '500', 'Discount')]
    v = SV.history_view(charges, rows)
    assert (v['tuition'], v['other_charges'], v['total_assessment']) == (D('15000.00'), D('2000.00'), D('17000.00'))
    assert v['total_payments'] == D('6000.00') and v['discounts'] == D('500.00') and v['adjustments'] == 0
    assert v['remaining'] == D('10500.00') and v['unapplied_credit'] == 0
    assert [x['receipt_number'] for x in v['payments']] == ['OR-3', 'OR-2', 'OR-1']       # credits not listed
    # more paid than owed: no negative balance, an unapplied credit
    v = SV.history_view(charges[:1], [p(1, '15200')])
    assert v['remaining'] == 0 and v['unapplied_credit'] == D('200.00')


# ------------------------------------------------------------------ rendered pages
STUDENT = {'applicant_id': 7, 'student_user_id': 3, 'first_name': 'Ana', 'last_name': 'Cruz', 'program_choice': 'BSCS',
           'old_student_id': 'P202601434', 'control_number': 'P202601434', 'last_updated_at': None,
           'application_status': 'Enrolled', 'display_id': 'P202601434'}


def _statement(account):
    session.update(student_id=3, student_email='ana@x')
    return render_template('student_statement.html', student=STUDENT, application=STUDENT, assessments=[], payments=[],
                           total_balance=0.0, account=account, now=dt.datetime(2026, 12, 1), student_logged_in=True)


def _row(page, key):
    m = re.search(r'data-soa="%s">\s*<dt[^>]*>(.*?)</dt>\s*<dd[^>]*>(.*?)</dd>' % key, page, re.S)
    return _html.unescape(m.group(1)).strip(), _html.unescape(m.group(2)).strip()


def test_statement_summary_layout_above_payments(ctx):                                   # H
    pay = {'id': 1, 'payment_date': dt.date(2026, 6, 2), 'receipt_number': 'OR-77', 'payment_method': 'GCash',
           'amount_paid': D('5000'), 'verification': 'verified', 'is_reversed': False, 'is_reversal': False}
    html = _statement(SV.enrolled_view(summary(TASK_FEES, '5000'), None, [pay], '2026-2027 1st Semester'))
    order = ['data-soa="tuition"', 'data-soa="other-charges"', 'data-soa="total-assessment"', 'data-soa="total-payments"',
             'data-soa="remaining"', 'id="student-payments"']
    pos = [html.index(k) for k in order]
    assert pos == sorted(pos)                                   # the task's order, summary above the Payments table
    assert _row(html, 'tuition') == ('Tuition', '₱15,000.00')
    assert _row(html, 'other-charges') == ('Other Charges', '₱2,000.00')
    assert _row(html, 'total-assessment') == ('Total Assessment', '₱17,000.00')
    assert _row(html, 'total-payments') == ('Total Payments', '(₱5,000.00)')
    assert _row(html, 'remaining') == ('Remaining Balance', '₱12,000.00')
    for d in ('Registration Fee', 'Miscellaneous Fee', 'Laboratory Fee', 'OR-77', 'GCash'):
        assert d in html
    # mobile: payment cards (< 640px) and the table (>= 640px) carry the same rows
    assert 'id="payments-cards"' in html and 'sm:hidden' in html and 'id="payments-table-wrap"' in html
    assert html.count('OR-77') == 2


def test_statement_reversal_and_credit_render_without_negative_amounts(ctx):
    rows = [{'id': 1, 'payment_date': dt.date(2026, 6, 2), 'receipt_number': 'OR-1', 'payment_method': 'Cash',
             'amount_paid': D('5000'), 'verification': 'verified', 'is_reversed': True, 'is_reversal': False},
            {'id': 2, 'payment_date': dt.date(2026, 6, 3), 'receipt_number': None, 'payment_method': 'Reversal',
             'amount_paid': D('-5000'), 'verification': None, 'is_reversed': False, 'is_reversal': True}]
    html = _statement(SV.enrolled_view(summary(TASK_FEES, '0', unapplied_credit=D('250')), None, rows))
    assert not re.search(r'-\s*₱|₱\s*-\d', html)
    assert '(₱5,000.00)' in html and 'Reversal' in html and 'id="soa-unapplied-credit"' in html


def test_regform_print_shows_tuition_each_fee_and_total(ctx):                           # G
    form = NS(id=12, status='finalized', lines=[], total_units=D('21'), finalized_at=dt.datetime(2026, 11, 30),
              created_at=dt.datetime(2026, 11, 29), term=NS(year_name='2026-2027'), program=NS(program_name='BSCS', title='BSCS'),
              section=NS(name='1A'), year_level=1, semester=1, control_number='PGPC-1', classification='Regular',
              finalized_by='Reg One')
    a = NS(last_name='Cruz', first_name='Ana', middle_name='', old_student_id='P1', control_number='P1')
    fees, total = OF.fee_rows(TASK_FEES)
    html = _html.unescape(render_template(
        'registration/print.html', f=form, a=a, years={}, semesters={}, section_label=str, printed_at=dt.datetime(2026, 12, 1),
        official=OF, fees=fees, fee_total=total, breakdown=OF.fee_breakdown(TASK_FEES), fees_provisional=False,
        copies=OF.COPIES[:1], residency='RESIDENT', with_permit=False))
    body = re.search(r'<table class="inner fee">(.*?)</table>', html, re.S).group(1)
    texts = [t for t in re.findall(r'<td[^>]*>([^<]+)</td>', body)]
    assert texts[:2] == ['Tuition Fee', '15,000.00'] and texts[2] == 'Other Assessment Fees:'
    for d, amt in (('Registration Fee', '500.00'), ('Miscellaneous Fee', '1,000.00'), ('Laboratory Fee', '500.00')):
        assert texts[texts.index(d) + 1] == amt
    assert texts[-2:] == ['Other Charges', '2,000.00']
    assert 'Total Assessment' in html and 'data-fee="total">17,000.00<' in html


# ------------------------------------------------------------------ one account per term
TERM = [(1, D('15000')), (2, D('500')), (3, D('1000')), (4, D('500'))]      # Tuition first, then the other fees


def test_payment_under_the_tuition_flows_to_the_other_fees_in_order():
    alloc, left = FIN.allocate_group(TERM, {1: D('16000')})
    assert alloc == {1: D('15000'), 2: D('500'), 3: D('500'), 4: D('0')} and left == 0
    alloc, left = FIN.allocate_group(TERM, {1: D('17500')})
    assert sum(alloc.values()) == D('17000') and left == D('500')          # beyond the whole term: credit


def test_payments_that_fit_their_own_fee_are_allocated_as_before():
    linked = {1: D('5000'), 4: D('500')}
    alloc, left = FIN.allocate_group(TERM, linked)
    assert alloc == {1: D('5000'), 2: D('0'), 3: D('0'), 4: D('500')} and left == 0


def test_a_single_charge_behaves_exactly_as_before():
    assert FIN.allocate_group([(9, D('1000'))], {9: D('400')}) == ({9: D('400')}, D('0'))
    assert FIN.allocate_group([(9, D('1000'))], {9: D('1200')}) == ({9: D('1000')}, D('200'))
    assert FIN.allocate_group([(9, D('1000'))], {9: D('-50')}) == ({9: D('0')}, D('-50'))   # net reversal: owed
