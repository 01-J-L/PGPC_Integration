"""2026-12 master prompt (phases 5-19): down payment description and allocation, down
payment requirements, financial exceptions, Registrar payment deferral, cashier pages,
collections / reconciliation, receipts, financial reports, term changes.

Builds on tests/test_2026_12_accounting_enrollment.py (negative balance, assessment at
enrollment, override, fee management)."""

import datetime
import json
import re
from decimal import Decimal

import pytest

from conftest import login_as, login_student, make_student, _uniq
from test_phase3_regform import world, student_in, create, flashes, grade, full, lines   # noqa: F401  (fixtures)
from test_phase4_finance import run, A, reset_policy, enroll_and_assess                # noqa: F401
from test_down_payments import finalize, charge
from test_phase5_checkin import approve, check_in_json

CASH = ('Cash One', 'cashier')
CASH2 = ('Cash Two', 'cashier')
ACCT = ('Acct One', 'accounting')
ACCT2 = ('Acct Two', 'accounting')
REG = ('Reg One', 'registrar')
TODAY = datetime.date.today().isoformat()
DESC_T1 = 'Enrollment Down Payment - 2026-2027 1st Semester'
DESC_T2 = 'Enrollment Down Payment - 2026-2027 2nd Semester'


def fin():
    from website.finance import service
    return service


def tok():
    return fin().new_submission_token()


def summary(app, s, term_id):
    return run(app, lambda: fin().summary(s['student_user_id'], term_id))


def pay(app, s, assessment_id, amount, who=CASH, receipt=None, day=TODAY):
    return run(app, lambda: fin().record_payment(A(*who), s['applicant_id'], assessment_id, amount, day, 'Cash',
                                                 None, receipt or _uniq('OR'), tok()))[0]


def down(app, s, term_id, amount, who=CASH, receipt=None, method='Cash'):
    return run(app, lambda: fin().record_down_payment(A(*who), s['applicant_id'], term_id, amount, TODAY, method,
                                                      None, receipt or _uniq('DP'), tok()))[0]


def rule(dbx, world, desc, amount, sem='1st Semester'):
    return dbx.x("INSERT INTO batch_assessments_log (description, amount, semester, course, year_level, scope) "
                 "VALUES (%s, %s, %s, %s, '1st Year', 'all')", (desc, amount, sem, world['title']))


def no_negative_money(page):
    return not re.search(r'-\s*₱|₱\s*-\d|&minus;\s*₱-', page)


@pytest.fixture(autouse=True)
def clean_requirements(dbx):
    """Requirements are per term and the test term is shared: start and end each test without any."""
    dbx.x("DELETE FROM down_payment_requirements")
    yield
    dbx.x("DELETE FROM down_payment_requirements")


@pytest.fixture()
def phase7_fees(dbx, world):
    """The assessment of the master prompt, phase 7 (made-up amounts)."""
    return {d: rule(dbx, world, d, a) for d, a in (('Tuition Fee', 10000), ('Laboratory Fee', 1500), ('Library Fee', 500),
                                                    ('Registration Fee', 500), ('Miscellaneous Fee', 1000))}


# ---------------------------------------------------------------------------
# Phase 5: down payment description, advance payment, allocation
# ---------------------------------------------------------------------------

def test_down_payment_description_is_the_same_everywhere(app, client, dbx, world, phase7_fees):
    s = student_in(dbx, world, section='1A')
    pid = down(app, s, world['t1'], '2000', receipt='OR-DP-1')
    assert dbx.one("SELECT remark FROM payments WHERE id=%s", (pid,))['remark'] == DESC_T1
    row = next(r for r in run(app, lambda: fin().payment_rows([s['applicant_id']])) if r['id'] == pid)
    assert row['description'] == DESC_T1 and row['dp_status_label'] == 'Advance Payment Recorded'
    pages = {}
    login_as(client, 'cashier', name='Cash One')
    pages['cashier'] = client.get('/cashier/payment/%d' % s['applicant_id']).get_data(as_text=True)
    pages['pending'] = client.get('/accounting/enrollment-finance/pending-down-payments').get_data(as_text=True)
    pages['collections'] = client.get('/accounting/enrollment-finance/collections?date=%s' % TODAY).get_data(as_text=True)
    pages['receipt'] = client.get('/accounting/enrollment-finance/receipts/%d' % pid).get_data(as_text=True)
    pages['preprinted'] = client.get('/cashier/print-receipt/%d' % pid).get_data(as_text=True)
    login_as(client, 'accounting', name='Acct One')
    pages['accounting'] = client.get('/accounting/enrollment-finance/?term_id=%d' % world['t1']).get_data(as_text=True)
    login_student(client, s['student_user_id'])
    pages['student'] = client.get('/my-statement').get_data(as_text=True)
    pages['student_receipt'] = client.get('/my-receipts/%d' % pid).get_data(as_text=True)
    for where, page in pages.items():
        if where == 'pending':
            continue            # paid in full against no configured requirement -> not pending
        assert DESC_T1 in page, where
        assert no_negative_money(page), where
    assert 'Deductible from Tuition Fee.' in pages['receipt'] and 'Deductible from Tuition Fee.' in pages['student']
    assert 'Advance Payment Recorded' in pages['cashier'] and 'Official Tuition Balance' in pages['cashier']
    # after enrollment the same description stays, now "deducted"
    finalize(client, dbx, s, world)
    enroll_and_assess(dbx, s, world['t1'])
    login_as(client, 'cashier', name='Cash One')
    page = client.get('/accounting/enrollment-finance/receipts/%d' % pid).get_data(as_text=True)
    assert DESC_T1 in page and 'Deducted from Tuition Fee.' in page
    assert 'Tuition Fee' in page                                               # fee category


def test_tuition_not_set_keeps_the_down_payment_as_advance_until_a_valid_assessment(app, client, dbx, world):
    misc = rule(dbx, world, 'Misc only', 800)                                  # no Tuition Fee rule yet
    s = student_in(dbx, world, section='1A')
    pid = down(app, s, world['t1'], '1500')
    dps = run(app, lambda: fin().down_payment_status(s['student_user_id'], s['applicant_id'],
                                                     __import__('website.models', fromlist=['x']).AcademicTerm.query.get(world['t1'])))
    assert dps['note'] == 'Tuition Fee Not Yet Set.' and dps['status'] == 'Advance Payment Recorded'
    login_as(client, 'cashier')
    page = client.get('/cashier/payment/%d' % s['applicant_id']).get_data(as_text=True)
    assert 'id="tuition-not-set-row"' in page and 'Tuition Fee Not Yet Set.' in page
    # enrolled with an assessment that has no Tuition Fee: the advance stays unapplied, never lost
    finalize(client, dbx, s, world)
    enroll_and_assess(dbx, s, world['t1'])
    sm = summary(app, s, world['t1'])
    assert sm['total_assessment'] == Decimal('800.00') and sm['remaining'] == Decimal('800.00')
    assert sm['unapplied_credit'] == Decimal('1500.00') and sm['held_down_payments'] == 0
    assert dbx.one("SELECT status FROM down_payments WHERE payment_id=%s", (pid,))['status'] == 'held'
    # Accounting sets up the Tuition Fee and re-applies the fees: allocated exactly once
    dbx.x("INSERT IGNORE INTO fee_descriptions (name, is_active, created_by) VALUES ('Tuition Fee', 1, 't')")
    rid, applied = run(app, lambda: fin().create_fee_rule(A(*ACCT), {'description': 'Tuition Fee', 'total_amount': '5000',
                                                                      'academic_year': 'All', 'semester': '1st Semester',
                                                                      'course': world['title'], 'year_level': '1st Year', 'scope': ''}))
    assert applied == 1
    fid = dbx.one("SELECT id FROM registration_forms WHERE applicant_id=%s", (s['applicant_id'],))['id']
    run(app, lambda: fin().regenerate(fid, A(*ACCT)))                          # idempotent second run
    sm = summary(app, s, world['t1'])
    assert sm['total_assessment'] == Decimal('5800.00') and sm['allocated_payments'] == Decimal('1500.00')
    assert sm['remaining'] == Decimal('4300.00') and sm['unapplied_credit'] == 0
    assert dbx.one("SELECT COUNT(*) n FROM finance_audit_log WHERE action='apply_down_payment' AND payment_id=%s", (pid,))['n'] == 1


def test_assessment_lower_than_the_down_payment_keeps_the_excess_as_credit(app, client, dbx, world):
    tuition = rule(dbx, world, 'Tuition Fee', 3000)
    rule(dbx, world, 'Misc Fee', 1200)
    s = student_in(dbx, world, section='1A')
    down(app, s, world['t1'], '3000')
    dbx.x("UPDATE batch_assessments_log SET amount=2000 WHERE id=%s", (tuition,))   # tuition lowered before enrollment
    finalize(client, dbx, s, world)
    enroll_and_assess(dbx, s, world['t1'])
    sm = summary(app, s, world['t1'])
    assert sm['total_assessment'] == Decimal('3200.00')
    assert sm['allocated_payments'] == Decimal('2000.00')                         # only the amount due on the tuition
    assert sm['unapplied_credit'] == Decimal('1000.00')                           # the excess is kept, not lost
    assert sm['remaining'] == Decimal('1200.00')                                  # the misc fee is still owed (not silently paid)
    log = json.loads(dbx.one("SELECT details FROM finance_audit_log WHERE action='apply_down_payment' AND applicant_id=%s",
                             (s['applicant_id'],))['details'])
    assert log['allocated'] == '2000.00' and log['unapplied_credit'] == '1000.00'


# ---------------------------------------------------------------------------
# Phase 7 / 9: the worked examples of the master prompt
# ---------------------------------------------------------------------------

def test_phase7_example_multiple_payments_by_fee_category(app, client, dbx, world, phase7_fees):
    s = student_in(dbx, world, section='1A')
    down(app, s, world['t1'], '2000')
    finalize(client, dbx, s, world)
    enroll_and_assess(dbx, s, world['t1'])
    assert summary(app, s, world['t1'])['total_assessment'] == Decimal('13500.00')
    ids = {d: charge(dbx, s, d)['id'] for d in phase7_fees}
    pay(app, s, ids['Tuition Fee'], '3000', day='2026-07-01')
    pay(app, s, ids['Laboratory Fee'], '500', day='2026-07-02')
    pay(app, s, ids['Miscellaneous Fee'], '500', day='2026-07-03')
    pay(app, s, ids['Tuition Fee'], '2000', day='2026-07-04')
    sm = summary(app, s, world['t1'])
    assert sm['payments'] == Decimal('8000.00') and sm['allocated_payments'] == Decimal('8000.00')
    assert sm['remaining'] == Decimal('5500.00') and sm['unapplied_credit'] == 0
    assert charge(dbx, s, 'Tuition Fee')['balance'] == Decimal('3000.00')
    assert charge(dbx, s, 'Laboratory Fee')['balance'] == Decimal('1000.00')
    # every transaction carries the required fields
    for r in run(app, lambda: fin().payment_rows([s['applicant_id']])):
        assert r['receipt_number'] and r['payment_date'] and r['payment_method'] and r['cashier_username']
        assert r['description'] and r['term_year'] == '2026-2027' and r['term_semester'] == '1st Semester'


def test_phase9_example_balance_with_previous_balance_and_discount(app, client, dbx, world):
    rule(dbx, world, 'Tuition Fee', 15000)
    s = student_in(dbx, world, section='1A')
    dbx.x("INSERT INTO assessments (student_id, description, total_amount, amount_paid, balance, status, created_at) "
          "VALUES (%s,'Old tuition',1000,0,1000,'unpaid','2025-06-01')", (s['applicant_id'],))
    down(app, s, world['t1'], '2000')
    finalize(client, dbx, s, world)
    enroll_and_assess(dbx, s, world['t1'])
    tuition = charge(dbx, s, 'Tuition Fee')['id']
    dbx.x("INSERT INTO payments (student_id, assessment_id, amount_paid, payment_date, payment_method, cashier_username) "
          "VALUES (%s,%s,500,CURDATE(),'Discount','acct')", (s['applicant_id'], tuition))
    pay(app, s, tuition, '3000')
    sm = summary(app, s, world['t1'])
    assert (sm['total_assessment'], sm['previous_balance'], sm['discounts'], sm['allocated_payments']) == \
        (Decimal('15000.00'), Decimal('1000.00'), Decimal('500.00'), Decimal('5000.00'))
    assert sm['remaining'] == Decimal('10500.00')
    assert sm['previous_by_term'] == [('Earlier charges (no term recorded)', Decimal('1000.00'))]


# ---------------------------------------------------------------------------
# Phase 6: down payment requirements
# ---------------------------------------------------------------------------

def test_down_payment_requirements_resolution_permissions_and_audit(app, client, dbx, world, phase7_fees):
    s = student_in(dbx, world, section='1A')
    other = student_in(dbx, world, section='1A')
    E = fin().FinanceError
    t1 = world['t1']
    with pytest.raises(E, match='Only accounting'):
        run(app, lambda: fin().save_dp_requirement(A(*CASH), t1, 'term', '2000'))
    with pytest.raises(E, match='greater than zero'):
        run(app, lambda: fin().save_dp_requirement(A(*ACCT), t1, 'term', '0'))
    run(app, lambda: fin().save_dp_requirement(A(*ACCT), t1, 'term', '2000'))
    run(app, lambda: fin().save_dp_requirement(A(*ACCT), t1, 'program', '2500', program_id=world['pid']))
    run(app, lambda: fin().save_dp_requirement(A(*ACCT), t1, 'student', '1500', student_user_id=s['student_user_id']))
    req = lambda st: run(app, lambda: fin().required_down_payment(st['student_user_id'], t1))   # noqa: E731
    assert req(s)['amount'] == Decimal('1500.00') and req(s)['source'] == 'student'
    assert req(other)['amount'] == Decimal('2500.00') and req(other)['source'] == 'program'
    # saving the same target again edits it (one row per target, never a duplicate)
    run(app, lambda: fin().save_dp_requirement(A(*ACCT), t1, 'term', '1800', reason='board set 1,800 for the term'))
    assert dbx.one("SELECT COUNT(*) n FROM down_payment_requirements WHERE academic_term_id=%s AND scope_key='term'", (t1,))['n'] == 1
    # policy minimum uses the student's own requirement
    run(app, lambda: fin().save_policy(A(*ACCT), 'minimum', '999', False))
    assert run(app, lambda: fin().check_policy(s['student_user_id'], t1))[0] is False
    down(app, s, t1, '1500')
    ok, why = run(app, lambda: fin().check_policy(s['student_user_id'], t1))
    assert ok and '1,500.00' in why
    # after a covered student paid, a change needs a reason and is audited
    with pytest.raises(E, match='already paid'):
        run(app, lambda: fin().save_dp_requirement(A(*ACCT), t1, 'student', '2000', student_user_id=s['student_user_id']))
    run(app, lambda: fin().save_dp_requirement(A(*ACCT), t1, 'student', '2000', student_user_id=s['student_user_id'],
                                               reason='scholarship decision changed'))
    log = json.loads(dbx.q("SELECT details FROM finance_audit_log WHERE action='dp_requirement_update' ORDER BY id DESC LIMIT 1")[0]['details'])
    assert log['reason'] == 'scholarship decision changed' and log['before']['amount'] == '1500.00' and log['paid_students'] == 1
    # the page
    login_as(client, 'accounting', name='Acct One')
    page = client.get('/accounting/enrollment-finance/down-payment-requirements?term_id=%d' % t1).get_data(as_text=True)
    assert 'id="dp-requirement-form"' in page and '₱2,500.00' in page
    client.post('/accounting/enrollment-finance/down-payment-requirements', data={
        'term_id': t1, 'scope': 'student', 'student': dbx.one("SELECT control_number FROM applicants WHERE applicant_id=%s",
                                                              (other['applicant_id'],))['control_number'], 'amount': '1,200.00'})
    assert req(other)['amount'] == Decimal('1200.00')
    login_as(client, 'cashier')
    page = client.get('/accounting/enrollment-finance/down-payment-requirements?term_id=%d' % t1).get_data(as_text=True)
    assert 'id="dp-requirement-form"' not in page                              # read-only for the cashier
    client.post('/accounting/enrollment-finance/down-payment-requirements', data={'term_id': t1, 'scope': 'term', 'amount': '1'})
    assert req(other)['amount'] == Decimal('1200.00')


def test_pending_down_payments_and_financial_profile(app, client, dbx, world, phase7_fees):
    t1 = world['t1']
    run(app, lambda: fin().save_dp_requirement(A(*ACCT), t1, 'term', '2000'))
    s = student_in(dbx, world, section='1A')
    login_as(client, 'cashier', name='Cash One')
    page = client.get('/accounting/enrollment-finance/pending-down-payments?term_id=%d' % t1).get_data(as_text=True)
    assert '/cashier/payment/%d"' % s['applicant_id'] in page and '₱2,000.00' in page
    page = client.get('/cashier/payment/%d' % s['applicant_id']).get_data(as_text=True)
    profile = page[page.index('id="financial-profile"'):page.index('<!-- Assessments List -->')]
    for label in ('Student ID', 'Student name', 'Program', 'Year level', 'Academic year', 'Semester', 'Enrollment status',
                  'Previous balance', 'Current assessment', 'Required down payment', 'Down payment paid', 'Total payments',
                  'Unapplied credit', 'Remaining balance'):
        assert label in profile, label
    assert 'Not Yet Generated' in profile and '2026-2027' in profile
    down(app, s, t1, '2000')
    page = client.get('/accounting/enrollment-finance/pending-down-payments?term_id=%d' % t1).get_data(as_text=True)
    assert '/cashier/payment/%d"' % s['applicant_id'] not in page


# ---------------------------------------------------------------------------
# Phase 11: financial exceptions
# ---------------------------------------------------------------------------

def test_deferred_payment_is_not_a_payment_but_satisfies_the_requirement(app, client, dbx, world, phase7_fees):
    t1 = world['t1']
    s = student_in(dbx, world, section='1A')
    run(app, lambda: fin().save_policy(A(*ACCT), 'minimum', '2000', True))
    E = fin().FinanceError
    for who in (CASH, REG):
        with pytest.raises(E):
            run(app, lambda: fin().create_financial_exception(A(*who), s['applicant_id'], t1, 'deferred_payment', '2000',
                                                              'family emergency, pays next month'))
    with pytest.raises(E, match='reason'):
        run(app, lambda: fin().create_financial_exception(A(*ACCT), s['applicant_id'], t1, 'deferred_payment', '2000', 'short'))
    exc = run(app, lambda: fin().create_financial_exception(A(*ACCT), s['applicant_id'], t1, 'deferred_payment', '2000',
                                                            'family emergency, pays next month', '2026-06-01', '2026-07-31').id)
    with pytest.raises(E, match='already exists'):
        run(app, lambda: fin().create_financial_exception(A(*ACCT), s['applicant_id'], t1, 'payment_arrangement', '2000',
                                                          'second deferral attempt here'))
    ok, why = run(app, lambda: fin().check_policy(s['student_user_id'], t1))
    assert ok and 'Deferred payment #%d' % exc in why and 'not a payment' in why
    sm = summary(app, s, t1)
    assert sm['payments'] == 0 and sm['enrollment_paid'] == 0 and sm['exceptions'][0]['type'] == 'deferred_payment'
    assert dbx.one("SELECT COUNT(*) n FROM payments WHERE student_id=%s", (s['applicant_id'],))['n'] == 0
    # cancelled -> the requirement applies again
    run(app, lambda: fin().close_financial_exception(A(*ACCT), exc, 'cancelled', 'arrangement withdrawn'))
    assert run(app, lambda: fin().check_policy(s['student_user_id'], t1))[0] is False
    assert dbx.one("SELECT status, closed_by FROM financial_exceptions WHERE id=%s", (exc,)) == {'status': 'cancelled', 'closed_by': 'Acct One'}


def test_waiver_reduces_the_balance_but_is_not_a_collection(app, client, dbx, world, phase7_fees):
    t1 = world['t1']
    s = student_in(dbx, world, section='1A')
    finalize(client, dbx, s, world)
    enroll_and_assess(dbx, s, world['t1'])
    lib = charge(dbx, s, 'Library Fee')['id']
    before = fin().collection_totals
    coll0 = run(app, lambda: before(datetime.date.today(), datetime.date.today()))['total']
    with pytest.raises(fin().FinanceError, match='more than what is still owed'):
        run(app, lambda: fin().create_financial_exception(A(*ACCT), s['applicant_id'], t1, 'waiver', '600',
                                                          'library fee waived for scholars', assessment_id=lib))
    exc = run(app, lambda: fin().create_financial_exception(A(*ACCT), s['applicant_id'], t1, 'waiver', '500',
                                                            'library fee waived for scholars', assessment_id=lib).id)
    sm = summary(app, s, t1)
    assert sm['waivers'] == Decimal('500.00') and sm['payments'] == 0 and sm['remaining'] == Decimal('13000.00')
    assert run(app, lambda: before(datetime.date.today(), datetime.date.today()))['total'] == coll0
    login_as(client, 'accounting', name='Acct One')
    rep = client.get('/accounting/enrollment-finance/reports?period=daily&term_id=%d' % t1).get_data(as_text=True)
    assert 'library fee waived for scholars' in rep
    page = client.get('/cashier/payment/%d' % s['applicant_id']).get_data(as_text=True)
    assert 'Waived' in page and 'Waiver - Library Fee' in page
    # cancel: contra entry, nothing deleted, owed again
    run(app, lambda: fin().close_financial_exception(A(*ACCT), exc, 'cancelled', 'scholarship not confirmed'))
    assert summary(app, s, t1)['remaining'] == Decimal('13500.00')
    assert dbx.one("SELECT COUNT(*) n FROM payments WHERE student_id=%s", (s['applicant_id'],))['n'] == 2


def test_adjustment_exception_and_exceptions_page(app, client, dbx, world, phase7_fees):
    t1 = world['t1']
    s = student_in(dbx, world, section='1A')
    finalize(client, dbx, s, world)
    enroll_and_assess(dbx, s, world['t1'])
    reg = charge(dbx, s, 'Registration Fee')['id']
    login_as(client, 'accounting', name='Acct One')
    sid = dbx.one("SELECT control_number FROM applicants WHERE applicant_id=%s", (s['applicant_id'],))['control_number']
    page = client.get('/accounting/enrollment-finance/exceptions?term_id=%d&student=%s' % (t1, sid)).get_data(as_text=True)
    assert 'id="exception-form"' in page and 'Registration Fee' in page
    client.post('/accounting/enrollment-finance/exceptions', data={'term_id': t1, 'student': sid, 'exception_type': 'adjustment',
                                                                   'assessment_id': reg, 'amount': '300',
                                                                   'reason': 'board resolution 12: registration fee 300'})
    assert 'recorded' in flashes(client)
    assert charge(dbx, s, 'Registration Fee')['balance'] == Decimal('300.00')
    e = dbx.one("SELECT * FROM financial_exceptions WHERE applicant_id=%s", (s['applicant_id'],))
    assert e['exception_type'] == 'adjustment' and e['status'] == 'fulfilled' and e['authorized_by'] == 'Acct One'
    assert dbx.one("SELECT COUNT(*) n FROM finance_audit_log WHERE action='adjust_charge' AND applicant_id=%s", (s['applicant_id'],))['n'] == 1
    login_as(client, 'cashier')
    client.post('/accounting/enrollment-finance/exceptions', data={'term_id': t1, 'student': sid, 'exception_type': 'waiver',
                                                                   'assessment_id': reg, 'amount': '100', 'reason': 'cashier tries a waiver'})
    assert 'Only accounting' in flashes(client)
    assert dbx.one("SELECT COUNT(*) n FROM financial_exceptions WHERE applicant_id=%s", (s['applicant_id'],))['n'] == 1


# ---------------------------------------------------------------------------
# Phase 10: Registrar override with a payment deferral
# ---------------------------------------------------------------------------

def test_registrar_override_defers_the_unpaid_down_payment_as_a_separate_exception(app, client, dbx, world, phase7_fees):
    t1 = world['t1']
    s = student_in(dbx, world, section='1A')
    run(app, lambda: fin().save_dp_requirement(A(*ACCT), t1, 'term', '2000'))
    run(app, lambda: fin().save_policy(A(*ACCT), 'minimum', '2000', False))
    finalize(client, dbx, s, world)
    login_as(client, 'registrar', name='Reg One', user_id=9)
    page = client.get('/admin/enrollment-review/%d?term_id=%d' % (s['applicant_id'], t1)).get_data(as_text=True)
    assert 'id="override-defer-option"' in page and 'id="override-payment-status"' in page and DESC_T1 in page
    data = {'term_id': t1, 'reason': 'Scholar awaiting LGU release; President approved', 'confirm': 'yes'}
    client.post('/admin/enrollment-checkin/%d/override' % s['applicant_id'], data=data)          # without deferral
    assert 'cannot be overridden' in flashes(client)
    client.post('/admin/enrollment-checkin/%d/override' % s['applicant_id'], data=dict(data, defer_payment='yes'))
    assert 'REGISTRAR OVERRIDE' in flashes(client)
    ov = dbx.one("SELECT * FROM enrollment_overrides WHERE student_user_id=%s", (s['student_user_id'],))
    items = {i['code']: i for i in json.loads(ov['incomplete_items'])}
    assert items['payment']['status'] == 'payment deferred' and items['documents']['status'] == 'pending'
    exc = dbx.one("SELECT * FROM financial_exceptions WHERE student_user_id=%s", (s['student_user_id'],))
    assert exc['exception_type'] == 'deferred_payment' and exc['override_id'] == ov['id'] and exc['authorized_role'] == 'registrar'
    assert exc['authorized_user_id'] == 9 and exc['amount'] == Decimal('2000.00') and exc['status'] == 'active'
    # not marked paid, nothing approved, the assessment is the full one
    assert dbx.one("SELECT COUNT(*) n FROM payments WHERE student_id=%s", (s['applicant_id'],))['n'] == 0
    assert not dbx.one("SELECT 1 x FROM enrollment_checklist_items WHERE student_user_id=%s AND status='approved'", (s['student_user_id'],))
    sm = summary(app, s, t1)
    assert sm['total_assessment'] == Decimal('13500.00') and sm['remaining'] == Decimal('13500.00') and sm['payments'] == 0
    assert dbx.one("SELECT application_status FROM applicants WHERE applicant_id=%s", (s['applicant_id'],))['application_status'] == 'Enrolled'
    assert dbx.one("SELECT COUNT(*) n FROM finance_audit_log WHERE action='financial_exception_create' AND applicant_id=%s",
                   (s['applicant_id'],))['n'] == 1


def test_enrollment_without_down_payment_is_refused_without_an_exception(app, client, dbx, world, phase7_fees):
    s = student_in(dbx, world, section='1A')
    run(app, lambda: fin().save_dp_requirement(A(*ACCT), world['t1'], 'term', '2000'))
    run(app, lambda: fin().save_policy(A(*ACCT), 'minimum', '2000', False))
    finalize(client, dbx, s, world)
    approve(app, s, world, 'documents')
    r = check_in_json(client, s, world)
    assert r.status_code == 400 and 'Accounting' in r.get_json()['message']
    down(app, s, world['t1'], '2000')
    r = check_in_json(client, s, world)
    assert r.get_json()['success']
    r = check_in_json(client, s, world)                                        # duplicate enrollment
    assert r.status_code == 400 and 'already checked in' in r.get_json()['message']


# ---------------------------------------------------------------------------
# Phase 15 / 16 / 17: collections, reconciliation, receipts, reports
# ---------------------------------------------------------------------------

def test_daily_collections_and_reconciliation(app, client, dbx, world, phase7_fees):
    t1 = world['t1']
    s = student_in(dbx, world, section='1A')
    d1 = down(app, s, t1, '2000', who=CASH)
    finalize(client, dbx, s, world)
    enroll_and_assess(dbx, s, world['t1'])
    p1 = pay(app, s, charge(dbx, s, 'Tuition Fee')['id'], '1000', who=CASH)
    p2 = pay(app, s, charge(dbx, s, 'Library Fee')['id'], '500', who=CASH2)
    p3 = pay(app, s, charge(dbx, s, 'Laboratory Fee')['id'], '700', who=CASH)
    run(app, lambda: fin().reverse_payment(A(*ACCT), p3, 'keyed on the wrong student'))
    rows = run(app, lambda: fin().collection_rows(datetime.date.today(), datetime.date.today(), 'Cash One'))
    mine = [r for r in rows if r['student_id'] == s['applicant_id']]
    assert {r['id']: r['category'] for r in mine} == {d1: 'Down payment', p1: 'Tuition'}
    assert next(r for r in mine if r['id'] == d1)['description'] == DESC_T1
    login_as(client, 'cashier', name='Cash One')
    page = client.get('/accounting/enrollment-finance/collections').get_data(as_text=True)
    assert DESC_T1 in page and 'id="reversed-today"' in page and 'keyed on the wrong student' in page
    expected = sum((r['amount_paid'] for r in rows if r['payment_method'] == 'Cash'), Decimal('0'))
    client.post('/accounting/enrollment-finance/collections', data={'date': TODAY, 'counted_cash': str(expected - 50), 'notes': 'short'})
    rec = dbx.one("SELECT * FROM cash_reconciliations WHERE cashier_username='Cash One' AND collection_date=CURDATE()")
    assert rec['expected_cash'] == expected and rec['variance'] == Decimal('-50.00') and rec['recorded_by'] == 'Cash One'
    client.post('/accounting/enrollment-finance/collections', data={'date': TODAY, 'counted_cash': '1'})
    assert 'already reconciled' in flashes(client)
    with pytest.raises(fin().FinanceError, match='own collections'):
        run(app, lambda: fin().save_reconciliation(A(*CASH), TODAY, 'Cash Two', '500'))
    # Cash Two's page shows only their own day
    login_as(client, 'cashier', name='Cash Two')
    page = client.get('/accounting/enrollment-finance/collections?cashier=Cash+One').get_data(as_text=True)
    assert DESC_T1 not in page and 'Library Fee' in page


def test_receipt_fields_reprint_and_student_access(app, client, dbx, world, phase7_fees):
    s = student_in(dbx, world, section='1A')
    other = student_in(dbx, world, section='1A')
    pid = down(app, s, world['t1'], '2000', receipt='OR-77001', method='GCash')
    before = dbx.one("SELECT COUNT(*) n FROM payments")['n']
    login_as(client, 'cashier', name='Cash One')
    page = client.get('/accounting/enrollment-finance/receipts/%d' % pid).get_data(as_text=True)
    for text in ('PADRE GARCIA POLYTECHNIC COLLEGE', 'OR-77001', 'PAY-%06d' % pid, 'DELA CRUZ, JUAN', '2026-2027', '1st Semester',
                 DESC_T1, 'Enrollment Down Payment', 'GCash', '₱2,000.00', 'Cash One', 'Deductible from Tuition Fee.'):
        assert text in page, text
    assert 'id="reprint-mark"' not in page
    page = client.get('/accounting/enrollment-finance/receipts/%d' % pid).get_data(as_text=True)
    assert 'id="reprint-mark"' in page                                         # second print is a reprint
    assert dbx.one("SELECT COUNT(*) n FROM payments")['n'] == before            # no new transaction
    assert dbx.one("SELECT COUNT(*) n FROM finance_audit_log WHERE action='receipt_print' AND payment_id=%s", (pid,))['n'] == 2
    login_student(client, s['student_user_id'])
    assert 'OR-77001' in client.get('/my-receipts/%d' % pid).get_data(as_text=True)
    login_student(client, other['student_user_id'])
    r = client.get('/my-receipts/%d' % pid)
    assert r.status_code == 302 and 'OR-77001' not in r.get_data(as_text=True)
    with client.session_transaction() as sess:
        sess.clear()
    assert client.get('/accounting/enrollment-finance/receipts/%d' % pid).status_code == 302


def test_financial_reports(app, client, dbx, world, phase7_fees):
    t1 = world['t1']
    paid_in_full = student_in(dbx, world, section='1A')
    partial = student_in(dbx, world, section='1A')
    waiting = student_in(dbx, world, section='1A')
    for st in (paid_in_full, partial):
        down(app, st, t1, '2000')
        finalize(client, dbx, st, world)
        enroll_and_assess(dbx, st, world['t1'])
    for d, amt in (('Tuition Fee', '8000'), ('Laboratory Fee', '1500'), ('Library Fee', '500'), ('Registration Fee', '500'),
                   ('Miscellaneous Fee', '1000')):
        pay(app, paid_in_full, charge(dbx, paid_in_full, d)['id'], amt)
    finalize(client, dbx, waiting, world)
    login_as(client, 'accounting', name='Acct One')
    page = client.get('/accounting/enrollment-finance/reports?period=daily&term_id=%d' % t1).get_data(as_text=True)
    assert no_negative_money(page)
    for sec in ('report-collections', 'report-balances', 'report-deferred', 'report-waived', 'report-credits', 'report-reversed'):
        assert 'id="%s"' % sec in page, sec
    status = run(app, lambda: {r['applicant'].applicant_id: r['s']['payment_status'] for r in fin().term_balance_rows(t1)})
    assert status[paid_in_full['applicant_id']] == 'Fully Paid' and status[partial['applicant_id']] == 'Partially Paid'
    assert status[waiting['applicant_id']] == 'Assessment Not Yet Generated'
    m = re.search(r'data-category="Down payment">₱([\d,\.]+)<', page)
    assert m and Decimal(m.group(1).replace(',', '')) >= Decimal('4000.00')
    for period in ('weekly', 'monthly', 'term', 'year'):
        assert client.get('/accounting/enrollment-finance/reports?period=%s&term_id=%d' % (period, t1)).status_code == 200
    page = client.get('/accounting/enrollment-finance/reports?period=custom&date_from=2026-01-01&date_to=%s&term_id=%d' % (TODAY, t1))
    assert page.status_code == 200
    login_student(client, paid_in_full['student_user_id'])
    assert client.get('/accounting/enrollment-finance/reports').status_code == 302


# ---------------------------------------------------------------------------
# Phase 12 / 13: term change with a failed prerequisite (irregular) - money stays with its term
# ---------------------------------------------------------------------------

def test_second_semester_irregular_student_keeps_terms_separate(app, client, dbx, world):
    rule(dbx, world, 'Tuition Fee', 4000)
    rule(dbx, world, 'Tuition Fee', 3500, sem='2nd Semester')
    s = student_in(dbx, world, section='1A')
    d1 = down(app, s, world['t1'], '1000')
    finalize(client, dbx, s, world)
    enroll_and_assess(dbx, s, world['t1'])
    grade(dbx, world, s, 'A 101', 'Failed', g=5.0)
    grade(dbx, world, s, 'A 102', 'Passed', g=2.0)
    grade(dbx, world, s, 'PE 1', 'Passed', g=1.5)
    dbx.x("UPDATE academic_terms SET is_active = (id = %s)", (world['t2'],))
    dbx.x("UPDATE applicants SET application_status='Enrolling', enrollment_semester='2nd Semester' WHERE applicant_id=%s", (s['applicant_id'],))
    d2 = down(app, s, world['t2'], '1000')
    login_as(client, 'registrar', name='Reg One')
    fid = create(client, s, world['t2'])
    f = dbx.one("SELECT classification FROM registration_forms WHERE id=%s", (fid,))
    assert f['classification'] == 'Irregular' and full(world, 'A 103') not in lines(dbx, fid)    # prerequisite failed
    client.post('/admin/registration/forms/%d/finalize' % fid)
    assert dbx.one("SELECT status FROM registration_forms WHERE id=%s", (fid,))['status'] == 'finalized', flashes(client)
    enroll_and_assess(dbx, s, world['t2'])
    s1, s2 = summary(app, s, world['t1']), summary(app, s, world['t2'])
    assert s1['total_assessment'] == Decimal('4000.00') and s1['remaining'] == Decimal('3000.00')
    assert s2['total_assessment'] == Decimal('3500.00') and s2['previous_balance'] == Decimal('3000.00')
    assert s2['previous_by_term'] == [('2026-2027 1st Semester', Decimal('3000.00'))]
    assert s2['remaining'] == Decimal('5500.00')
    dps = {r['payment_id']: r for r in dbx.q("SELECT d.payment_id, d.academic_term_id, a.description FROM down_payments d "
                                               "JOIN assessments a ON a.id = d.applied_assessment_id WHERE d.student_user_id=%s",
                                               (s['student_user_id'],))}
    assert dps[d1]['academic_term_id'] == world['t1'] and dps[d2]['academic_term_id'] == world['t2']
    rows = {r['id']: r for r in run(app, lambda: fin().payment_rows([s['applicant_id']]))}
    assert rows[d1]['description'] == DESC_T1 and rows[d2]['description'] == DESC_T2
