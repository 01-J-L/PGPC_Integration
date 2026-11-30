"""Statement of Account arithmetic and collection rules (Phase 8 / 2.2)."""
import datetime as dt
from decimal import Decimal as D

from website.finance import statement as st


def P(id, amount, date='2026-06-01', method='Cash', verified=False, reversed_=False, reversal=False, receipt=None):
    return {'id': id, 'amount_paid': D(str(amount)), 'payment_date': dt.date.fromisoformat(date), 'payment_method': method,
            'category_method': method if not reversal else 'Cash', 'is_reversed': reversed_, 'is_reversal': reversal,
            'verification': 'verified' if verified else None, 'receipt_number': receipt, 'remark': None,
            'cashier_username': 'cash'}


def C(id, amount, date='2026-06-01', desc='Tuition'):
    return {'id': id, 'total_amount': D(str(amount)), 'created_at': dt.datetime.fromisoformat(date + 'T08:00:00'), 'description': desc}


def test_simple_balance_with_verified_and_unverified():
    e = st.build_entries([C(1, 5000), C(2, 1000, desc='Misc')], [P(10, 2000, verified=True), P(11, 500)])
    t = st.summarize(e)
    assert t['charges'] == D('6000.00') and t['payments'] == D('2500.00')
    assert t['verified_payments'] == D('2000.00') and t['unverified_payments'] == D('500.00')
    assert t['remaining'] == D('3500.00') and t['status'] == 'Partially Paid'


def test_revised_payment_is_counted_once_and_never_negative():
    # 1,000 recorded yesterday, revised today to 800: original reversed (contra -1,000 today), new 800 today
    pays = [P(10, 1000, '2026-06-01', reversed_=True), P(11, -1000, '2026-06-02', method='Reversal', reversal=True),
            P(12, 800, '2026-06-02')]
    e = st.build_entries([C(1, 3000)], pays)
    whole = st.summarize(e)
    assert whole['payments'] == D('800.00')                  # collection = the corrected amount, once
    assert whole['adjustments'] == D('0.00')                 # the reversed pair cancels out
    assert whole['remaining'] == D('2200.00')
    today = st.summarize(e, dt.date(2026, 6, 2), dt.date(2026, 6, 2))
    assert today['payments'] == D('800.00') and today['payments'] >= 0
    # the reversal of yesterday's payment shows as an adjustment, not as a negative collection
    assert today['adjustments'] == D('1000.00')
    assert today['previous_balance'] == D('2000.00')         # 3,000 - 1,000 paid before the period
    assert today['remaining'] == whole['remaining']


def test_discounts_and_credit_balance():
    e = st.build_entries([C(1, 1000)], [P(10, 200, method='Discount'), P(11, 900, verified=True)])
    t = st.summarize(e)
    assert t['discounts'] == D('200.00') and t['payments'] == D('900.00')
    # 2026-12: never a negative remaining balance; the excess is an unapplied credit
    assert t['remaining'] == D('0.00') and t['unapplied_credit'] == D('100.00') and t['status'] == 'Credit Balance'
    assert t['net'] == D('-100.00')


def test_statuses():
    assert st.summarize(st.build_entries([], []))['status'] == 'No Charges'
    assert st.summarize(st.build_entries([C(1, 10)], []))['status'] == 'Unpaid'
    assert st.summarize(st.build_entries([C(1, 10)], [P(2, 10)]))['status'] == 'Paid'


def test_period_filter_moves_older_lines_to_previous_balance():
    e = st.build_entries([C(1, 1000, '2026-01-10'), C(2, 500, '2026-06-10')], [P(10, 300, '2026-01-20')])
    t = st.summarize(e, dt.date(2026, 6, 1), None)
    assert t['previous_balance'] == D('700.00') and t['charges'] == D('500.00') and t['remaining'] == D('1200.00')
    assert [l['reference'] for l in t['lines']] == ['Charge #2']


def test_csv_export_has_full_institution_name_and_totals():
    e = st.build_entries([C(1, 1000)], [P(10, 400, verified=True)])
    rows = [({'old_student_id': 'P1', 'last_name': 'Cruz', 'first_name': 'Ana', 'program_choice': 'BSCS'}, st.summarize(e))]
    out = st.to_csv(rows)
    assert out.splitlines()[0].startswith('PADRE GARCIA POLYTECHNIC COLLEGE')
    assert 'TOTAL' in out and '600.00' in out


def test_valid_collection_sql_excludes_reversals_credits_and_reversed():
    from website.finance.service import VALID_COLLECTION_WHERE as W
    assert 'amount_paid > 0' in W and "'Reversal'" in W and "'Discount'" in W
    assert 'rv.payment_id = p.id' in W and 'rc.reversal_payment_id = p.id' in W
