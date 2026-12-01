"""2026-12: organization discounts apply to the whole term account, and the cashier's
Unpaid Assessments list shows ONE item per term (Tuition Fee incl. other assessment fees).

* A discount larger than the term's balance clears it and is capped there - the excess is
  NOT recorded and never appears as an unapplied credit / negative balance.
* The other assessment fees are part of the Tuition Fee, so they are not listed as separate
  unpaid assessments (the balance summary still itemizes them).
"""

from decimal import Decimal as D

from conftest import login_as, _uniq
from test_phase3_regform import world, student_in, create, flashes                  # noqa: F401  (fixtures)
from test_phase4_finance import summ, reset_policy                                  # noqa: F401
from test_2026_12_tuition_breakdown import rules, full_fees, enrolled, charge_id   # noqa: F401  (fixtures)

ACCT = ('Acct One', 'accounting')
CASH = ('Cash One', 'cashier')


def student_in_org(app, client, dbx, world, discount):
    s = enrolled(client, dbx, world)
    name = _uniq('Org').upper()
    org_id = dbx.x("INSERT INTO organization_discounts (name, discount_amount) VALUES (%s, %s)",
                   (name, discount))
    dbx.x("UPDATE applicants SET organization=%s WHERE applicant_id=%s", (name, s['applicant_id']))
    return s, name, org_id


def apply_discount(client, s):
    login_as(client, 'accounting', name=ACCT[0])
    return client.post('/student/discount/apply/%d' % s['applicant_id'],
                       follow_redirects=True).get_data(as_text=True)


def unpaid_section(page):
    return page.split('Unpaid Assessments', 1)[1].split('Enrollment balance', 1)[0]


def test_discount_larger_than_the_term_clears_it_without_excess(app, client, dbx, world, full_fees):
    """₱20,000 discount on a ₱17,000 account: the balance is cleared, only ₱17,000 is
    credited, and there is no leftover unapplied credit."""
    s, name, org_id = student_in_org(app, client, dbx, world, 20000)
    page = apply_discount(client, s)
    assert 'Discount of ₱17,000.00 applied successfully' in page
    assert 'exceeded the balance by ₱3,000.00' in page

    sm = summ(app, s, world)
    assert sm['discounts'] == D('17000.00') and sm['remaining'] == D('0.00')
    assert sm['unapplied_credit'] == D('0.00') and sm['payment_status'] == 'Fully Paid'

    payments = dbx.q("SELECT amount_paid, payment_method FROM payments WHERE student_id=%s",
                     (s['applicant_id'],))
    assert len(payments) == 1
    assert payments[0]['payment_method'] == 'Discount' and D(str(payments[0]['amount_paid'])) == D('17000.00')
    assert dbx.one("SELECT COUNT(*) n FROM student_discounts_applied WHERE student_id=%s AND org_discount_id=%s",
                   (s['applicant_id'], org_id))['n'] == 1
    # every charge of the term is settled - no fee is left behind as a separate debt
    assert dbx.one("SELECT COUNT(*) n FROM assessments WHERE student_id=%s AND status<>'paid' AND balance>0",
                   (s['applicant_id'],))['n'] == 0

    page = client.get('/cashier/payment/%d' % s['applicant_id']).get_data(as_text=True)
    assert 'No unpaid assessments found.' in unpaid_section(page)


def test_discount_that_fits_the_term_is_applied_in_full(app, client, dbx, world, full_fees):
    s, name, org_id = student_in_org(app, client, dbx, world, 12000)
    apply_discount(client, s)
    sm = summ(app, s, world)
    assert sm['discounts'] == D('12000.00') and sm['remaining'] == D('5000.00')
    assert sm['unapplied_credit'] == D('0.00') and sm['payment_status'] == 'Partially Paid'


def test_a_second_application_is_refused(app, client, dbx, world, full_fees):
    s, name, org_id = student_in_org(app, client, dbx, world, 5000)
    apply_discount(client, s)
    page = apply_discount(client, s)
    assert 'Discount already applied to this student.' in page
    assert dbx.one("SELECT COUNT(*) n FROM payments WHERE student_id=%s", (s['applicant_id'],))['n'] == 1
    assert dbx.one("SELECT COUNT(*) n FROM student_discounts_applied WHERE student_id=%s",
                   (s['applicant_id'],))['n'] == 1


def test_unpaid_assessments_shows_one_tuition_item_not_each_fee(client, dbx, world, full_fees):
    s = enrolled(client, dbx, world)
    login_as(client, 'cashier', name=CASH[0])
    page = client.get('/cashier/payment/%d' % s['applicant_id']).get_data(as_text=True)
    section = unpaid_section(page)
    assert 'Tuition Fee' in section and 'incl. other assessment fees' in section
    for fee in ('Registration Fee', 'Miscellaneous Fee', 'Laboratory Fee'):
        assert fee not in section, fee
    assert 'Total Fee: ₱17,000.00' in section and 'Balance: ₱17,000.00' in section
    assert 'Includes other assessment fees of ₱2,000.00' in section

    # the itemized breakdown is still available in the balance summary
    assert 'Other Charges' in page and 'Total Assessment' in page
    assert 'data-fee="tuition"' in page and 'data-fee="other-charges"' in page

# --- 2026-12: Receipt / Reverse / Revise on Discount and Voucher credits -----------------

def credit_payment_id(dbx, s, method='Discount'):
    return dbx.one("SELECT id FROM payments WHERE student_id=%s AND payment_method=%s "
                   "AND amount_paid > 0 ORDER BY id DESC LIMIT 1", (s['applicant_id'], method))['id']


def payments_page(client, s):
    login_as(client, 'accounting', name=ACCT[0])
    return client.get('/cashier/payment/%d' % s['applicant_id']).get_data(as_text=True)


def test_credit_rows_offer_receipt_reverse_and_revise(app, client, dbx, world, full_fees):
    """An enrolled student's Discount / Voucher rows get the same three actions as a payment."""
    s, name, org_id = student_in_org(app, client, dbx, world, 5000)
    apply_discount(client, s)
    pid = credit_payment_id(dbx, s)
    page = payments_page(client, s)
    assert 'href="/accounting/enrollment-finance/receipts/%d"' % pid in page
    assert '>Reverse</button>' in page and '>Revise</button>' in page
    assert 'Credit (not a payment)' in page or 'Credit' in page


def test_reversing_a_discount_restores_the_balance_and_allows_reapplying(app, client, dbx, world, full_fees):
    s, name, org_id = student_in_org(app, client, dbx, world, 9200)
    apply_discount(client, s)
    pid = credit_payment_id(dbx, s)
    login_as(client, 'accounting', name=ACCT[0])
    page = client.post('/cashier/payment/%d/undo' % s['applicant_id'],
                       data={'payment_id': pid, 'reason': 'applied by mistake'},
                       follow_redirects=True).get_data(as_text=True)
    assert 'was reversed' in page

    sm = summ(app, s, world)
    assert sm['discounts'] == D('0.00') and sm['remaining'] == D('17000.00')
    assert dbx.one("SELECT COUNT(*) n FROM student_discounts_applied WHERE student_id=%s",
                   (s['applicant_id'],))['n'] == 0

    page = apply_discount(client, s)
    assert 'applied successfully' in page
    assert summ(app, s, world)['discounts'] == D('9200.00')


def test_revising_a_discount_changes_the_credit_amount(app, client, dbx, world, full_fees):
    s, name, org_id = student_in_org(app, client, dbx, world, 9200)
    apply_discount(client, s)
    pid = credit_payment_id(dbx, s)
    login_as(client, 'accounting', name=ACCT[0])
    page = client.post('/cashier/payment/%d/revise/%d' % (s['applicant_id'], pid),
                       data={'amount': '5000', 'reason': 'wrong organization amount'},
                       follow_redirects=True).get_data(as_text=True)
    assert 'revised from' in page

    sm = summ(app, s, world)
    assert sm['discounts'] == D('5000.00') and sm['remaining'] == D('12000.00')
    # the organization credit still counts as applied (cannot be applied twice)
    assert dbx.one("SELECT COUNT(*) n FROM student_discounts_applied WHERE student_id=%s",
                   (s['applicant_id'],))['n'] == 1


def test_reversing_a_voucher_releases_the_voucher_return(app, client, dbx, world, full_fees):
    s = enrolled(client, dbx, world)
    charge = charge_id(dbx, s, 'Tuition Fee')
    pid = dbx.x("INSERT INTO payments (student_id, assessment_id, amount_paid, payment_date, payment_method, remark) "
                "VALUES (%s, %s, 4000, CURDATE(), 'Voucher', 'Garciano Voucher')",
                (s['applicant_id'], charge))
    dbx.x("INSERT INTO voucher_returns (student_id, school_year, semester, returned_by, amount) "
          "VALUES (%s, NULL, NULL, 'acct', 4000)", (s['applicant_id'],))
    assert summ(app, s, world)['remaining'] == D('13000.00')

    login_as(client, 'accounting', name=ACCT[0])
    client.post('/cashier/payment/%d/undo' % s['applicant_id'],
                data={'payment_id': pid, 'reason': 'voucher returned in error'}, follow_redirects=True)
    assert summ(app, s, world)['remaining'] == D('17000.00')
    assert dbx.one("SELECT COUNT(*) n FROM voucher_returns WHERE student_id=%s",
                   (s['applicant_id'],))['n'] == 0


def test_the_menu_no_longer_lists_collections_or_exceptions(client, dbx, world):
    login_as(client, 'accounting', name=ACCT[0])
    page = client.get('/cashier/student-records').get_data(as_text=True)
    assert 'Daily Collections' not in page
    assert 'Financial Exceptions' not in page
    assert '/accounting/enrollment-finance/collections' not in page
    assert '/accounting/enrollment-finance/exceptions' not in page
    # the URLs themselves still work (only the menu entries were removed)
    assert client.get('/accounting/enrollment-finance/collections').status_code == 200
    assert client.get('/accounting/enrollment-finance/exceptions').status_code == 200
