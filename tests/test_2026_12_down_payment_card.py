"""2026-12: the enrollment down payment moved onto the Assessments page.

Accounting sets the minimum down payment in a separate card on /cashier/batch-assessment
(academic year / semester / program / year level, like a fee rule). It is required only for
students who are still enrolling; once the Cashier records it, the Registrar can enroll the
student. In Record Payment an enrolling student sees only the Down Payment.

The legacy "Enrollment Assessments" and "Down Payment Requirements" pages are gone from the
menu (their data is kept)."""

import html as _html
import re

import pytest

from conftest import login_as
from test_phase3_regform import world, student_in, create, flashes      # noqa: F401  (fixtures)
from test_phase4_finance import run, A                                  # noqa: F401

ACCT = ('Acct One', 'accounting')
CASH = ('Cash One', 'cashier')


def fin():
    from website.finance import service
    return service


@pytest.fixture(autouse=True)
def clean_rules(dbx):
    """Rules live in a shared test database: start and end each test without any."""
    dbx.x("DELETE FROM down_payment_rules")
    dbx.x("DELETE FROM system_settings WHERE setting_key IN ('enrollment_payment_policy','enrollment_approval_min_payment',"
          "'enrollment_require_payment_verification')")
    yield
    dbx.x("DELETE FROM down_payment_rules")
    dbx.x("DELETE FROM system_settings WHERE setting_key IN ('enrollment_payment_policy','enrollment_approval_min_payment',"
          "'enrollment_require_payment_verification')")


def add_rule(client, amount, course='All', year='2026-2027', semester='1st Semester', level='1st Year'):
    login_as(client, 'accounting', name=ACCT[0])
    resp = client.post('/cashier/batch-assessment/down-payment', data={
        'amount': str(amount), 'course': course, 'academic_year': year,
        'semester': semester, 'year_level': level}, follow_redirects=True)
    assert resp.status_code == 200
    return resp.get_data(as_text=True)


def select_options(page):
    sel = re.search(r'<select id="assessment_id".*?</select>', page, re.S).group(0)
    return [(_html.unescape(v), _html.unescape(re.sub(r'\s+', ' ', body)).strip())
            for v, body in re.findall(r'<option value="([^"]*)"[^>]*>(.*?)</option>', sel, re.S)]


def test_accounting_sets_a_minimum_on_the_assessments_page(client, dbx, world):
    page = add_rule(client, 1500, course=world['title'])
    assert 'Enrollment Down Payment' in page
    assert '₱1,500.00' in page and world['title'] in page
    row = dbx.one("SELECT amount, course, year_level, is_active FROM down_payment_rules")
    assert row['amount'] == 1500 and row['course'] == world['title'] and row['year_level'] == '1st Year'
    assert row['is_active'] in (1, True)


def test_rule_resolves_for_the_student_as_the_enrollment_requirement(app, dbx, world):
    s = student_in(dbx, world)
    dbx.x("INSERT INTO down_payment_rules (target_year, semester, course, year_level, amount, is_active, created_by) "
          "VALUES ('2026-2027', '1st Semester', %s, '1st Year', 1500, 1, 'test')", (world['title'],))
    req = run(app, lambda: fin().required_down_payment(s['student_user_id'], world['t1']))
    assert req['amount'] == 1500 and req['source'] == 'rule'
    ok, why = run(app, lambda: fin().check_policy(s['student_user_id'], world['t1']))
    assert ok is False and '1,500.00 down payment' in why


def test_most_specific_rule_wins(app, dbx, world):
    s = student_in(dbx, world)
    dbx.x("INSERT INTO down_payment_rules (target_year, semester, course, year_level, amount, is_active, created_by) "
          "VALUES ('2026-2027', '1st Semester', 'All', 'All', 1000, 1, 'test')")
    dbx.x("INSERT INTO down_payment_rules (target_year, semester, course, year_level, amount, is_active, created_by) "
          "VALUES ('2026-2027', '1st Semester', %s, '1st Year', 2500, 1, 'test')", (world['title'],))
    req = run(app, lambda: fin().required_down_payment(s['student_user_id'], world['t1']))
    assert req['amount'] == 2500


def test_enrolling_student_sees_only_the_down_payment(client, dbx, world):
    s = student_in(dbx, world)
    login_as(client, 'accounting', name=ACCT[0])
    client.post('/cashier/batch-assessment/down-payment', data={
        'amount': '1500', 'course': world['title'], 'academic_year': '2026-2027',
        'semester': '1st Semester', 'year_level': '1st Year'})
    # a provisional Tuition Fee charge already on the ledger must stay hidden before enrollment
    dbx.x("INSERT INTO assessments (student_id, description, total_amount, amount_paid, balance, status) "
          "VALUES (%s, 'Tuition Fee', 9000, 0, 9000, 'unpaid')", (s['applicant_id'],))
    login_as(client, 'cashier', name=CASH[0])
    page = client.get('/cashier/payment/%d' % s['applicant_id']).get_data(as_text=True)
    opts = select_options(page)
    assert [v for v, _ in opts if v and v != 'down'] == []          # no fee may be paid yet
    down = [body for v, body in opts if v == 'down']
    assert len(down) == 1
    assert down[0].startswith('Enrollment down payment') and 'minimum ₱1,500.00' in down[0]
    assert 'data-required="1500' in page
    assert 'only the single enrollment down payment is accepted' in page or 'takes payments once the student is officially enrolled' in page


def test_paying_less_than_the_minimum_is_refused(app, dbx, world):
    s = student_in(dbx, world)
    dbx.x("INSERT INTO down_payment_rules (target_year, semester, course, year_level, amount, is_active, created_by) "
          "VALUES ('2026-2027', '1st Semester', %s, '1st Year', 1500, 1, 'test')", (world['title'],))
    with pytest.raises(fin().FinanceError, match=r'minimum enrollment down payment .*1,500\.00'):
        run(app, lambda: fin().record_down_payment(A(*CASH), s['applicant_id'], world['t1'], '1000',
                                                   '2026-06-01', 'Cash', None, None, fin().new_submission_token()))
    assert dbx.one("SELECT COUNT(*) n FROM payments WHERE student_id=%s", (s['applicant_id'],))['n'] == 0


def test_paying_the_minimum_lets_the_registrar_enroll(app, dbx, world):
    s = student_in(dbx, world)
    dbx.x("INSERT INTO down_payment_rules (target_year, semester, course, year_level, amount, is_active, created_by) "
          "VALUES ('2026-2027', '1st Semester', %s, '1st Year', 1500, 1, 'test')", (world['title'],))
    run(app, lambda: fin().record_down_payment(A(*CASH), s['applicant_id'], world['t1'], '1500',
                                               '2026-06-01', 'Cash', None, None, fin().new_submission_token()))
    ok, why = run(app, lambda: fin().check_policy(s['student_user_id'], world['t1']))
    assert ok is True and '1500.00 paid' in why.replace(',', '')
    req = run(app, lambda: fin().enrollment_requirement(s['student_user_id'], world['t1']))
    assert req['ok'] is True and req['required'] == 1500 and req['still_to_pay'] in (None, 0)


def test_minimum_can_be_changed_inline_and_the_rule_deactivated(app, client, dbx, world):
    s = student_in(dbx, world)
    add_rule(client, 1500, course=world['title'])
    rid = dbx.one("SELECT id FROM down_payment_rules")['id']
    page = client.post('/cashier/batch-assessment/down-payment/%d/amount' % rid, data={'amount': '2500'},
                       follow_redirects=True).get_data(as_text=True)
    assert '₱2,500.00' in page
    assert run(app, lambda: fin().required_down_payment(s['student_user_id'], world['t1']))['amount'] == 2500
    client.post('/cashier/batch-assessment/down-payment/%d/deactivate' % rid)
    assert dbx.one("SELECT is_active FROM down_payment_rules WHERE id=%s", (rid,))['is_active'] in (0, False)
    req = run(app, lambda: fin().required_down_payment(s['student_user_id'], world['t1']))
    assert req is None or req['source'] != 'rule'


def test_duplicate_target_is_refused_and_points_at_the_existing_rule(client, dbx, world):
    add_rule(client, 1500, course=world['title'])
    page = add_rule(client, 1800, course=world['title'])
    assert 'already exists' in page
    assert dbx.one("SELECT COUNT(*) n FROM down_payment_rules")['n'] == 1


def test_legacy_pages_are_gone_from_the_menu(client, world):
    login_as(client, 'accounting', name=ACCT[0])
    page = client.get('/cashier/batch-assessment').get_data(as_text=True)
    assert 'sb-label">Enrollment Assessments' not in page
    assert 'sb-label">Down Payment Requirements' not in page
    assert 'sb-label">Assessments' in page
    # 2026-12: Daily Collections and Financial Exceptions are also off the menu;
    # the URLs keep working for bookmarks/reports.
    assert 'sb-label">Daily Collections' not in page
    assert 'sb-label">Financial Exceptions' not in page
    assert client.get('/accounting/enrollment-finance/collections').status_code == 200
    assert client.get('/accounting/enrollment-finance/exceptions').status_code == 200


def record_row(page, s):
    """The Student Records row of this student (its displayed old_student_id)."""
    student_id = 'A00001%d' % s['student_user_id']
    rows = re.findall(r'<tr class="hover:bg-gray-50 transition-colors record-row".*?</tr>', page, re.S)
    match = [r for r in rows if student_id in r]
    assert match, 'row for %s not found' % student_id
    return match[0]


def test_student_records_show_the_down_payment_as_the_enrolling_balance(app, client, dbx, world):
    """An enrolling student has no official assessment yet: the Balance column must show the
    down payment Accounting set, not a misleading ₱0.00 "Paid"."""
    s = student_in(dbx, world)
    add_rule(client, 1500, course=world['title'])
    login_as(client, 'cashier', name=CASH[0])
    page = client.get('/cashier/student-records').get_data(as_text=True)
    row = record_row(page, s)
    assert 'Enrollment down payment due' in row
    assert '1,500.00' in row and 'min. ₱1,500.00' in row

    # once the minimum is paid the student's balance reads ₱0.00 and the note says paid
    run(app, lambda: fin().record_down_payment(A(*CASH), s['applicant_id'], world['t1'], '1500',
                                               '2026-06-01', 'Cash', None, None, fin().new_submission_token()))
    page = client.get('/cashier/student-records').get_data(as_text=True)
    row = record_row(page, s)
    assert 'Enrollment down payment paid' in row
    assert '₱0.00' in row


def test_student_records_leave_other_students_unchanged(client, dbx, world):
    """A student who is not enrolling keeps the normal assessment balance."""
    s = student_in(dbx, world)
    dbx.x("UPDATE applicants SET application_status='Enrolled' WHERE applicant_id=%s", (s['applicant_id'],))
    dbx.x("INSERT INTO assessments (student_id, description, total_amount, amount_paid, balance, status) "
          "VALUES (%s, 'Tuition Fee', 5000, 0, 5000, 'unpaid')", (s['applicant_id'],))
    add_rule(client, 1500, course=world['title'])
    login_as(client, 'cashier', name=CASH[0])
    row = record_row(client.get('/cashier/student-records').get_data(as_text=True), s)
    assert '₱5,000.00' in row
    assert 'Enrollment down payment' not in row
