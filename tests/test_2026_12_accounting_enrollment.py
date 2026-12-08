"""2026-12: accounting / enrollment fixes.

Root cause of the negative "Remaining Balance": finance.summary() subtracted the held
enrollment down payment from a term that had no official assessment yet (0 - DP), and
netted earlier-term credits into "Previous Balance". These tests pin the corrected rules:

* the remaining balance is never negative; an excess is an unapplied credit;
* before the official assessment, the single down payment is shown apart, not deducted;
* only ONE payment (the down payment) is accepted for the enrolling term before enrollment;
* the official assessment is generated at enrollment (check-in) and the down payment is
  deducted from it exactly once;
* after enrollment, several payments per fee category are accepted, reversible, printable;
* previous balances, payments and down payments stay with their own academic term;
* the Registrar override enrolls with incomplete approvals, audited, Registrar-only;
* Accounting manages fee rules (academic year, deactivation, duplicates, audited adjustments).
"""

import datetime
import json
import re
from decimal import Decimal

import pytest

from conftest import login_as, login_student, make_student, _uniq
from test_phase3_regform import world, student_in, create, flashes, grade, _term        # noqa: F401  (fixtures)
from test_phase4_finance import fees, run, A, reset_policy, summ, enroll_and_assess, charge_ids  # noqa: F401
from test_down_payments import pay_down, dp_row, finalize, charge
from test_phase5_checkin import approve, check_in_json

CASH = ('Cash One', 'cashier')
ACCT = ('Acct One', 'accounting')
ACCT2 = ('Acct Two', 'accounting')
REG = ('Reg One', 'registrar')
TODAY = datetime.date.today().isoformat()


def fin():
    from website.finance import service
    return service


def cis():
    from website.checkin import service
    return service


def tok():
    return fin().new_submission_token()


def summary(app, s, term_id):
    return run(app, lambda: fin().summary(s['student_user_id'], term_id))


def pay(app, s, assessment_id, amount, who=CASH, receipt=None, day=TODAY, token=None):
    return run(app, lambda: fin().record_payment(A(*who), s['applicant_id'], assessment_id, amount, day, 'Cash',
                                                 None, receipt, token or tok()))


def down(app, s, term_id, amount, who=CASH, receipt=None):
    return run(app, lambda: fin().record_down_payment(A(*who), s['applicant_id'], term_id, amount, '2026-06-01', 'Cash',
                                                      None, receipt, tok()))


def no_negative_money(page):
    """No peso amount on the page is negative."""
    return not re.search(r'-\s*₱|₱\s*-\d|&minus;\s*₱-', page)


def ready_for_checkin(app, client, dbx, world, s, clearance=True):
    finalize(client, dbx, s, world)
    approve(app, s, world, 'documents')
    if clearance:                      # only while the policy is "Accounting clearance"
        approve(app, s, world, 'payment', who=ACCT)


# ---------------------------------------------------------------------------
# Phase 2: the negative balance
# ---------------------------------------------------------------------------

def test_split_balance_is_never_negative():
    sb = fin().split_balance
    assert sb(Decimal('1000')) == (Decimal('1000.00'), Decimal('0.00'))
    assert sb(Decimal('-1000')) == (Decimal('0.00'), Decimal('1000.00'))     # assessment 1,000, paid 2,000
    assert sb(0) == (Decimal('0.00'), Decimal('0.00'))


def test_root_cause_down_payment_before_assessment_is_not_a_negative_balance(app, client, dbx, world, fees):
    s = student_in(dbx, world, section='1A')
    down(app, s, world['t1'], '2000')
    sm = summary(app, s, world['t1'])
    assert sm['assessment'] is None and sm['payment_status'] == fin().ASSESSMENT_NOT_GENERATED
    assert sm['remaining'] == 0 and sm['payments'] == 0                            # was -2,000.00
    assert sm['held_down_payments'] == Decimal('2000.00') and sm['enrollment_paid'] == Decimal('2000.00')
    # a provisional charge recorded for this enrollment (legacy fee step) is not netted with the DP
    dbx.x("INSERT INTO assessments (student_id, description, total_amount, amount_paid, balance, status, created_at) "
          "VALUES (%s,'Registration',500,0,500,'unpaid',NOW())", (s['applicant_id'],))
    sm = summary(app, s, world['t1'])
    assert sm['provisional_charges'] == Decimal('500.00') and sm['remaining'] == Decimal('500.00')   # was -1,500.00
    # an old payment that was never linked to a charge is a credit, not a negative previous balance
    dbx.x("INSERT INTO payments (student_id, assessment_id, amount_paid, payment_date, payment_method) "
          "VALUES (%s,NULL,1000,'2025-01-01','Cash')", (s['applicant_id'],))
    sm = summary(app, s, world['t1'])
    assert sm['previous_balance'] == 0 and sm['unapplied_credit'] == Decimal('1000.00')            # was -1,000.00
    assert sm['remaining'] == Decimal('500.00')                                                     # was -2,500.00
    for role in ('cashier', 'accounting'):
        login_as(client, role)
        page = client.get('/cashier/payment/%d' % s['applicant_id']).get_data(as_text=True)
        assert no_negative_money(page), role
        assert 'Assessment Not Yet Generated' in page and 'id="held-down-payment-row"' in page
        assert 'id="unapplied-credit-row"' in page
    login_as(client, 'registrar')
    page = client.get('/admin/enrollment-review/%d?term_id=%d' % (s['applicant_id'], world['t1'])).get_data(as_text=True)
    assert no_negative_money(page) and 'Charges recorded for this enrollment' in page


def test_excess_payment_is_an_unapplied_credit_everywhere(app, client, dbx, world, fees):
    s = student_in(dbx, world, section='1A')
    finalize(client, dbx, s, world)
    enroll_and_assess(dbx, s, world['t1'])
    tuition, misc = charge_ids(dbx, s)
    pay(app, s, tuition, '3000.50')
    # a discount larger than what is left (Discount Management does not cap it)
    dbx.x("INSERT INTO payments (student_id, assessment_id, amount_paid, payment_date, payment_method, cashier_username) "
          "VALUES (%s,%s,2000,CURDATE(),'Discount','acct')", (s['applicant_id'], misc))
    sm = summary(app, s, world['t1'])
    assert sm['remaining'] == 0 and sm['unapplied_credit'] == Decimal('799.75') and sm['payment_status'] == 'Fully Paid'
    from website.finance import statement
    t = run(app, lambda: statement.student_statement([s['applicant_id']]))
    assert t['remaining'] == 0 and t['unapplied_credit'] == Decimal('799.75') and t['status'] == 'Credit Balance'
    login_as(client, 'accounting')
    r = client.get('/admin/student/statement/%d' % s['applicant_id'])
    assert r.status_code == 200
    page = r.get_data(as_text=True)
    assert 'id="soa-unapplied-credit"' in page and '799.75' in page
    page2 = client.get('/accounting/enrollment-finance/statements').get_data(as_text=True)
    for p in (page, page2, client.get('/cashier/payment/%d' % s['applicant_id']).get_data(as_text=True)):
        assert no_negative_money(p)
    assert '799.75' in page2
    # the student's own statement
    dbx.x("UPDATE applicants SET application_status='Enrolled' WHERE applicant_id=%s", (s['applicant_id'],))
    login_student(client, s['student_user_id'])
    r = client.get('/my-statement')
    assert r.status_code == 200
    page = r.get_data(as_text=True)
    assert no_negative_money(page) and 'id="soa-unapplied-credit"' in page
    view = run(app, lambda: __import__('website.finance.student_view', fromlist=['x']).for_student(
        s['student_user_id'], __import__('website.models', fromlist=['x']).AcademicTerm.query.get(world['t1'])))
    assert view['stage'] == 'enrolled' and view['remaining'] == 0 and view['unapplied_credit'] == Decimal('799.75')


# ---------------------------------------------------------------------------
# Phase 3: new student - one down payment, assessment at enrollment, deducted once
# ---------------------------------------------------------------------------

def test_new_student_flow_one_down_payment_assessment_at_enrollment(app, client, dbx, world, fees):
    s = student_in(dbx, world, section='1A')
    run(app, lambda: fin().save_policy(A(*ACCT), 'minimum', '2000', False))
    pay_down(client, s, '2000')
    # second attempt: the option is gone from the form; a crafted POST is refused by the server
    page = client.get('/cashier/payment/%d' % s['applicant_id']).get_data(as_text=True)
    assert 'value="down"' not in page
    t = re.search(r'name="submission_token" value="([0-9a-f]{32})"', page).group(1)
    client.post('/cashier/payment/%d' % s['applicant_id'], data={'assessment_id': 'down', 'amount': '500', 'payment_date': '2026-06-01',
                                                                  'payment_method': 'Cash', 'submission_token': t,
                                                                  'receipt_number': _uniq('DPDUP')[:30]})
    assert 'already recorded' in flashes(client)
    assert dbx.one("SELECT COUNT(*) n FROM payments WHERE student_id=%s", (s['applicant_id'],))['n'] == 1
    with pytest.raises(fin().FinanceError, match='already recorded'):
        down(app, s, world['t1'], '500')
    page = client.get('/cashier/payment/%d' % s['applicant_id']).get_data(as_text=True)
    assert 'value="down"' not in page and no_negative_money(page)
    # student sees the down payment status, not a tuition balance
    login_student(client, s['student_user_id'])
    page = client.get('/my-statement').get_data(as_text=True)
    assert 'id="enrollment-payment-summary"' in page and '2,000.00' in page and no_negative_money(page)
    assert 'Tuition test' not in page                                 # no tuition balance before enrollment
    # registrar: finalize -> still no official assessment (the payment line is met by the down payment)
    ready_for_checkin(app, client, dbx, world, s, clearance=False)
    assert summary(app, s, world['t1'])['assessment'] is None
    assert dbx.one("SELECT COUNT(*) n FROM assessments WHERE student_id=%s", (s['applicant_id'],))['n'] == 0
    r = check_in_json(client, s, world)
    body = r.get_json()
    assert body['success'], body
    assert body['message'].count('Down payment of ₱2,000.00 deducted from Tuition test') == 1
    sm = summary(app, s, world['t1'])
    assert sm['total_assessment'] == Decimal('4200.75') and sm['payments'] == Decimal('2000.00')
    assert sm['remaining'] == Decimal('2200.75') and sm['held_down_payments'] == 0
    assert charge(dbx, s, 'Tuition test')['balance'] == Decimal('1000.50')
    # undo and redo the check-in: nothing is assessed or deducted twice
    run(app, lambda: cis().undo_check_in(A(*REG), s['applicant_id'], world['t1'], 'clicked by mistake'))
    dbx.x("UPDATE applicants SET application_status='Enrolling' WHERE applicant_id=%s", (s['applicant_id'],))
    r = check_in_json(client, s, world)
    assert r.get_json()['success'], r.get_json()
    assert dbx.one("SELECT COUNT(*) n FROM assessments WHERE student_id=%s", (s['applicant_id'],))['n'] == 2
    assert dbx.one("SELECT COUNT(*) n FROM enrollment_assessments WHERE student_user_id=%s", (s['student_user_id'],))['n'] == 1
    assert dbx.one("SELECT COUNT(*) n FROM finance_audit_log WHERE action='apply_down_payment' AND applicant_id=%s",
                   (s['applicant_id'],))['n'] == 1
    assert summary(app, s, world['t1'])['remaining'] == Decimal('2200.75')


def test_down_payment_is_one_per_term_even_under_concurrent_requests(app, dbx, world, fees):
    s = student_in(dbx, world, section='1A')
    pid, _ = down(app, s, world['t1'], '1000')
    # simulate the race the guard exists for: the per-term row is already taken
    with pytest.raises(fin().FinanceError):
        down(app, s, world['t1'], '1000')
    assert dbx.one("SELECT COUNT(*) n FROM down_payment_guards WHERE student_user_id=%s", (s['student_user_id'],))['n'] == 1
    assert dbx.one("SELECT payment_id FROM down_payment_guards WHERE student_user_id=%s", (s['student_user_id'],))['payment_id'] == pid


def test_before_enrollment_this_terms_charges_take_no_payment_but_old_balances_do(app, client, dbx, world, fees):
    s = student_in(dbx, world, section='1A')
    old = dbx.x("INSERT INTO assessments (student_id, description, total_amount, amount_paid, balance, status, created_at) "
                "VALUES (%s,'Old tuition',1000,0,1000,'unpaid','2025-06-01')", (s['applicant_id'],))
    new = dbx.x("INSERT INTO assessments (student_id, description, total_amount, amount_paid, balance, status, created_at) "
                "VALUES (%s,'Provisional fee',800,0,800,'unpaid',NOW())", (s['applicant_id'],))
    with pytest.raises(fin().FinanceError, match='not yet enrolled'):
        pay(app, s, new, '100')
    pid, _ = pay(app, s, old, '400')                                 # previous balance: payable any time
    sm = summary(app, s, world['t1'])
    assert sm['previous_balance'] == Decimal('600.00') and sm['provisional_charges'] == Decimal('800.00')
    login_as(client, 'cashier')
    page = client.get('/cashier/payment/%d' % s['applicant_id']).get_data(as_text=True)
    assert 'value="%d"' % old in page and 'value="%d"' % new not in page and 'id="locked-pre-enrollment"' in page


# ---------------------------------------------------------------------------
# Phase 5: several payments after enrollment
# ---------------------------------------------------------------------------

def test_multiple_payments_after_enrollment_by_fee_category(app, client, dbx, world, fees):
    s = student_in(dbx, world, section='1A')
    down(app, s, world['t1'], '2000')
    finalize(client, dbx, s, world)
    enroll_and_assess(dbx, s, world['t1'])
    tuition = charge(dbx, s, 'Tuition test')['id']
    misc = charge(dbx, s, 'Misc test')['id']
    p1, _ = pay(app, s, tuition, '500', receipt='OR-T1', day='2026-06-10')
    p2, _ = pay(app, s, misc, '200.25', receipt='OR-M1', day='2026-06-11')
    p3, _ = pay(app, s, tuition, '300', receipt='OR-T2', day='2026-06-12')
    t = tok()
    assert pay(app, s, misc, '100', token=t)[0] == pay(app, s, misc, '100', token=t)[0]      # double submit -> once
    with pytest.raises(fin().FinanceError, match='exceeds the remaining balance'):
        pay(app, s, misc, '5000')
    assert charge(dbx, s, 'Tuition test')['balance'] == Decimal('200.50')                     # 3000.50 - 2000 - 500 - 300
    assert charge(dbx, s, 'Misc test')['balance'] == Decimal('900.00')
    sm = summary(app, s, world['t1'])
    assert sm['payments'] == Decimal('3100.25') and sm['remaining'] == Decimal('1100.50')
    # every transaction carries its fee category, term, O.R., method, date, recorder, status
    rows = {p['id']: p for p in run(app, lambda: fin().payment_rows([s['applicant_id']]))}
    for pid, cat in ((p1, 'Tuition test'), (p2, 'Misc test'), (p3, 'Tuition test')):
        r = rows[pid]
        assert r['charge_description'] == cat and r['term_year'] == '2026-2027' and r['term_semester'] == '1st Semester'
        assert r['receipt_number'] and r['payment_method'] == 'Cash' and r['cashier_username'] == 'Cash One'
        assert r['payment_date'] is not None and r['verification'] is None
    login_as(client, 'accounting', name='Acct One')
    page = client.get('/cashier/payment/%d' % s['applicant_id']).get_data(as_text=True)
    assert 'Fee category / Term' in page and 'OR-T2' in page and '2026-2027 1st Semester' in page
    # correction by reversal: the history keeps both rows and the balance comes back
    run(app, lambda: fin().reverse_payment(A(*ACCT), p3, 'wrong amount'))
    assert charge(dbx, s, 'Tuition test')['balance'] == Decimal('500.50')
    assert dbx.one("SELECT COUNT(*) n FROM payments WHERE student_id=%s", (s['applicant_id'],))['n'] == 6
    # receipts
    for pid in (p1, p2):
        r = client.get('/cashier/print-receipt/%d?layout=movable' % pid)
        assert r.status_code == 200
    assert 'OR-T1' in client.get('/cashier/print-receipt/%d?layout=movable' % p1).get_data(as_text=True)
    # full payment of the rest
    pay(app, s, tuition, '500.50')
    pay(app, s, misc, '900')
    sm = summary(app, s, world['t1'])
    assert sm['remaining'] == 0 and sm['unapplied_credit'] == 0 and sm['payment_status'] == 'Fully Paid'


# ---------------------------------------------------------------------------
# Phase 4 / 8: existing students and academic term changes
# ---------------------------------------------------------------------------

@pytest.fixture()
def fees2(dbx, world):
    t = world['title']
    a = dbx.x("INSERT INTO batch_assessments_log (description, amount, semester, course, year_level, scope) "
              "VALUES ('Tuition 2nd', 2500, '2nd Semester', %s, '1st Year', 'all')", (t,))
    b = dbx.x("INSERT INTO batch_assessments_log (description, amount, semester, course, year_level, scope) "
              "VALUES ('Lab 2nd', 700, '2nd Semester', %s, '1st Year', 'all')", (t,))
    return {'tuition': a, 'lab': b}


def _activate(dbx, term_id):
    dbx.x("UPDATE academic_terms SET is_active = (id = %s)", (term_id,))


def test_first_to_second_semester_keeps_each_terms_money(app, client, dbx, world, fees, fees2):
    s = student_in(dbx, world, section='1A')
    down(app, s, world['t1'], '1000')
    finalize(client, dbx, s, world)
    enroll_and_assess(dbx, s, world['t1'])
    pay(app, s, charge(dbx, s, 'Misc test')['id'], '200.25')
    t1_before = summary(app, s, world['t1'])
    assert t1_before['remaining'] == Decimal('3000.50')
    # 2nd semester: the student re-enrolls (existing student)
    _activate(dbx, world['t2'])
    grade(dbx, world, s, 'A 101', 'Passed', ay='2026-2027', sem='1st Semester', g=1.5)
    grade(dbx, world, s, 'PE 1', 'Passed', ay='2026-2027', sem='1st Semester', g=1.5)
    dbx.x("UPDATE applicants SET application_status='Enrolling', enrollment_semester='2nd Semester' WHERE applicant_id=%s",
          (s['applicant_id'],))
    sm = summary(app, s, world['t2'])
    assert sm['assessment'] is None and sm['previous_balance'] == Decimal('3000.50')       # 1st sem balance carried, apart
    assert sm['total_assessment'] == 0 and sm['payments'] == 0 and sm['remaining'] == Decimal('3000.50')
    # the 1st semester down payment is not this term's down payment
    assert run(app, lambda: fin().valid_down_payment(s['student_user_id'], world['t2'])) is None
    down(app, s, world['t2'], '800')
    with pytest.raises(fin().FinanceError, match='already recorded'):
        down(app, s, world['t2'], '100')
    sm = summary(app, s, world['t2'])
    assert sm['held_down_payments'] == Decimal('800.00') and sm['remaining'] == Decimal('3000.50')
    # the previous balance stays payable during re-enrollment
    pay(app, s, charge(dbx, s, 'Tuition test')['id'], '1000.50')
    login_as(client, 'registrar', name='Reg One')
    fid = create(client, s, world['t2'])
    client.post('/admin/registration/forms/%d/finalize' % fid)
    assert dbx.one("SELECT status FROM registration_forms WHERE id=%s", (fid,))['status'] == 'finalized', flashes(client)
    enroll_and_assess(dbx, s, world['t2'])
    sm2 = summary(app, s, world['t2'])
    assert sm2['total_assessment'] == Decimal('3200.00')                     # only the 2nd semester rules
    assert sm2['previous_balance'] == Decimal('2000.00')                     # 1st semester tuition still owed
    assert sm2['payments'] == Decimal('800.00')                              # its own down payment, applied once
    assert charge(dbx, s, 'Tuition 2nd')['amount_paid'] == Decimal('800.00')
    assert sm2['remaining'] == Decimal('4400.00')
    # the 1st semester is unchanged by the 2nd semester's enrollment
    t1_after = summary(app, s, world['t1'])
    assert t1_after['total_assessment'] == Decimal('4200.75') and t1_after['remaining'] == Decimal('2000.00')
    assert dbx.one("SELECT COUNT(*) n FROM enrollment_assessments WHERE student_user_id=%s", (s['student_user_id'],))['n'] == 2
    dps = dbx.q("SELECT academic_term_id, status FROM down_payments WHERE student_user_id=%s ORDER BY id", (s['student_user_id'],))
    assert [(d['academic_term_id'], d['status']) for d in dps] == [(world['t1'], 'applied'), (world['t2'], 'applied')]


def test_new_academic_year_with_outstanding_balance_and_unused_old_down_payment(app, client, dbx, world, fees, fees2):
    s = student_in(dbx, world, section='1A')
    t3 = _term(dbx, '2027-2028', '1st Semester')
    # previous year: assessed and partly paid
    finalize(client, dbx, s, world)
    enroll_and_assess(dbx, s, world['t1'])
    pay(app, s, charge(dbx, s, 'Tuition test')['id'], '3000.50')
    # a 2nd-semester down payment that was taken and never used (the student did not enroll)
    _activate(dbx, world['t2'])
    dbx.x("UPDATE applicants SET application_status='Enrolling' WHERE applicant_id=%s", (s['applicant_id'],))
    down(app, s, world['t2'], '600')
    dbx.x("UPDATE applicants SET application_status='Dropped' WHERE applicant_id=%s", (s['applicant_id'],))
    # new academic year
    _activate(dbx, t3)
    dbx.x("UPDATE applicants SET application_status='Enrolling', academic_year='2027-2028' WHERE applicant_id=%s",
          (s['applicant_id'],))
    sm = summary(app, s, t3)
    assert sm['previous_balance'] == Decimal('1200.25')                      # misc of 2026-2027 1st sem
    assert sm['held_down_payments'] == 0 and sm['payments'] == 0            # the old DP is NOT carried into this term
    assert sm['unapplied_credit'] == Decimal('600.00')                       # ...but it is not lost from view either
    assert sm['remaining'] == Decimal('1200.25')
    assert run(app, lambda: fin().valid_down_payment(s['student_user_id'], t3)) is None
    pid, _ = down(app, s, t3, '500')                                         # its own, single down payment
    assert dbx.one("SELECT academic_term_id FROM down_payments WHERE payment_id=%s", (pid,))['academic_term_id'] == t3
    # the old term still shows its own held down payment
    assert summary(app, s, world['t2'])['held_down_payments'] == Decimal('600.00')


def test_fee_rule_of_another_academic_year_is_not_assessed(app, client, dbx, world, fees):
    dbx.x("INSERT INTO batch_assessments_log (description, amount, target_year, semester, course, year_level, scope) "
          "VALUES ('Next year fee', 999, '2027-2028', '1st Semester', %s, '1st Year', 'all')", (world['title'],))
    dbx.x("INSERT INTO batch_assessments_log (description, amount, target_year, semester, course, year_level, scope) "
          "VALUES ('This year fee', 100, '2026-2027', '1st Semester', %s, '1st Year', 'all')", (world['title'],))
    s = student_in(dbx, world, section='1A')
    finalize(client, dbx, s, world)
    enroll_and_assess(dbx, s, world['t1'])
    descs = {r['description'] for r in dbx.q("SELECT description FROM assessments WHERE student_id=%s", (s['applicant_id'],))}
    assert descs == {'Tuition test', 'Misc test', 'This year fee'}


# ---------------------------------------------------------------------------
# Phase 7: Registrar enrollment override
# ---------------------------------------------------------------------------

def override_post(client, s, world, role='registrar', reason='Documents arrive next week; approved by the VPAA',
                  confirm='yes', user_id=7):
    login_as(client, role, name='Reg One' if role == 'registrar' else role.title(), user_id=user_id)
    data = {'term_id': world['t1'], 'reason': reason}
    if confirm:
        data['confirm'] = confirm
    return client.post('/admin/enrollment-checkin/%d/override' % s['applicant_id'], data=data)


def test_override_enrolls_with_incomplete_approvals_and_keeps_them_incomplete(app, client, dbx, world, fees):
    s = student_in(dbx, world, section='1A')
    finalize(client, dbx, s, world)                    # documents + accounting clearance NOT approved
    login_as(client, 'registrar', name='Reg One')
    page = client.get('/admin/enrollment-review/%d?term_id=%d' % (s['applicant_id'], world['t1'])).get_data(as_text=True)
    assert 'id="override-panel"' in page and 'id="override-form"' in page and 'Enrollment documents reviewed' in page
    override_post(client, s, world)
    assert 'REGISTRAR OVERRIDE' in flashes(client)
    a = dbx.one("SELECT application_status FROM applicants WHERE applicant_id=%s", (s['applicant_id'],))
    assert a['application_status'] == 'Enrolled'
    ci = dbx.one("SELECT * FROM enrollment_checkins WHERE student_user_id=%s AND active=1", (s['student_user_id'],))
    ov = dbx.one("SELECT * FROM enrollment_overrides WHERE checkin_id=%s", (ci['id'],))
    assert ov['registrar_name'] == 'Reg One' and ov['registrar_role'] == 'registrar' and ov['registrar_user_id'] == 7
    assert ov['reason'].startswith('Documents arrive') and ov['created_at'] is not None
    labels = {i['code'] for i in json.loads(ov['incomplete_items'])}
    assert {'documents', 'payment'} <= labels
    # original approval statuses are untouched: nothing was marked approved
    assert not dbx.one("SELECT 1 x FROM enrollment_checklist_items i JOIN enrollment_checklist_requirements r ON r.id=i.requirement_id "
                       "WHERE i.student_user_id=%s AND i.status='approved'", (s['student_user_id'],))
    assert not dbx.one("SELECT is_approved_by_accounting x FROM student_enrollment_records WHERE student_user_id=%s AND academic_term_id=%s "
                       "AND is_approved_by_accounting=1", (s['student_user_id'], world['t1']))
    snap = {x['code']: x for x in json.loads(ci['checklist_snapshot'])}
    assert snap['_override']['reason'].startswith('Documents') and not snap['documents']['met']
    audit = dbx.one("SELECT details, performed_by, performed_role FROM enrollment_audit_log WHERE action='check_in_override' "
                    "AND applicant_id=%s", (s['applicant_id'],))
    assert audit and audit['performed_by'] == 'Reg One' and audit['performed_role'] == 'registrar'
    # the official assessment is generated as for any enrollment
    assert summary(app, s, world['t1'])['total_assessment'] == Decimal('4200.75')
    # shown on the review page and in the queue
    page = client.get('/admin/enrollment-review/%d?term_id=%d' % (s['applicant_id'], world['t1'])).get_data(as_text=True)
    assert 'id="override-record"' in page and 'Documents arrive next week' in page
    assert 'Registrar override' in client.get('/admin/enrollment-checkin/?checklist_status=checked_in').get_data(as_text=True)


def test_override_needs_a_reason_and_a_confirmation(app, client, dbx, world, fees):
    s = student_in(dbx, world, section='1A')
    finalize(client, dbx, s, world)
    override_post(client, s, world, reason='')
    assert 'reason' in flashes(client)
    override_post(client, s, world, reason='too short')
    assert 'at least' in flashes(client)
    override_post(client, s, world, confirm=None)
    assert 'Confirm the override' in flashes(client)
    assert not dbx.one("SELECT id FROM enrollment_checkins WHERE student_user_id=%s", (s['student_user_id'],))
    assert dbx.one("SELECT COUNT(*) n FROM enrollment_overrides WHERE student_user_id=%s", (s['student_user_id'],))['n'] == 0


@pytest.mark.parametrize('role', ['admin', 'accounting', 'cashier', 'dean'])
def test_override_is_registrar_only(app, client, dbx, world, fees, role):
    s = student_in(dbx, world, section='1A')
    finalize(client, dbx, s, world)
    override_post(client, s, world, role=role)
    assert not dbx.one("SELECT id FROM enrollment_checkins WHERE student_user_id=%s", (s['student_user_id'],))
    # the service refuses too (a crafted call)
    if role == 'admin':
        with pytest.raises(cis().CheckinError, match='Only a Registrar'):
            run(app, lambda: cis().check_in(A('Admin', 'admin'), s['applicant_id'], world['t1'],
                                            override={'reason': 'x' * 20, 'confirmed': True}))
    if role == 'admin':
        page = client.get('/admin/enrollment-review/%d?term_id=%d' % (s['applicant_id'], world['t1'])).get_data(as_text=True)
        assert 'id="override-form"' not in page and 'id="override-registrar-only"' in page


def test_override_by_a_student_session_is_refused(client, dbx, world, fees):
    s = student_in(dbx, world, section='1A')
    login_student(client, s['student_user_id'])
    r = client.post('/admin/enrollment-checkin/%d/override' % s['applicant_id'],
                    data={'term_id': world['t1'], 'reason': 'x' * 20, 'confirm': 'yes'})
    assert r.status_code == 302
    assert not dbx.one("SELECT id FROM enrollment_checkins WHERE student_user_id=%s", (s['student_user_id'],))


def test_override_cannot_bypass_the_registration_form_or_payment_rules(app, client, dbx, world, fees):
    s = student_in(dbx, world, section='1A')                 # no registration form at all
    override_post(client, s, world)
    msg = flashes(client)
    assert 'cannot be overridden' in msg and 'Registration form finalized' in msg, msg
    assert not dbx.one("SELECT id FROM enrollment_checkins WHERE student_user_id=%s", (s['student_user_id'],))
    # with a minimum down payment policy the payment line is a financial requirement, not an approval
    s2 = student_in(dbx, world, section='1A')
    finalize(client, dbx, s2, world)
    run(app, lambda: fin().save_policy(A(*ACCT), 'minimum', '1500', False))
    override_post(client, s2, world)
    msg = flashes(client)
    assert 'cannot be overridden' in msg, msg
    assert not dbx.one("SELECT id FROM enrollment_checkins WHERE student_user_id=%s", (s2['student_user_id'],))
    # once paid, only the approval lines are left and the override works
    down(app, s2, world['t1'], '1500')
    override_post(client, s2, world)
    assert dbx.one("SELECT id FROM enrollment_checkins WHERE student_user_id=%s AND active=1", (s2['student_user_id'],))
    # a second override (duplicate enrollment) is refused
    override_post(client, s2, world)
    assert 'already checked in' in flashes(client)
    assert dbx.one("SELECT COUNT(*) n FROM enrollment_checkins WHERE student_user_id=%s", (s2['student_user_id'],))['n'] == 1


def test_normal_check_in_with_complete_approvals_records_no_override(app, client, dbx, world, fees):
    s = student_in(dbx, world, section='1A')
    ready_for_checkin(app, client, dbx, world, s)
    login_as(client, 'registrar')
    page = client.get('/admin/enrollment-review/%d?term_id=%d' % (s['applicant_id'], world['t1'])).get_data(as_text=True)
    assert 'id="override-panel"' not in page
    override_post(client, s, world)                          # override is not for complete checklists
    assert 'use the normal check-in' in flashes(client)
    assert check_in_json(client, s, world).get_json()['success']
    assert dbx.one("SELECT COUNT(*) n FROM enrollment_overrides WHERE student_user_id=%s", (s['student_user_id'],))['n'] == 0


# ---------------------------------------------------------------------------
# Phase 6: Accounting fee management
# ---------------------------------------------------------------------------

# 2026-12-C (CR-2): tuition is no longer a fee rule, so the generic fee-rule checks use another fee
RULE = {'description': 'Laboratory Fee', 'total_amount': '1500.00', 'academic_year': '2026-2027', 'semester': '1st Semester',
        'course': '', 'year_level': '1st Year', 'scope': ''}


@pytest.fixture()
def fee_names(dbx):
    for n in ('Tuition Fee', 'Laboratory Fee', 'Library Fee'):
        dbx.x("INSERT IGNORE INTO fee_descriptions (name, is_active, created_by) VALUES (%s, 1, 'test')", (n,))


def test_fee_rule_validation_duplicates_and_roles(app, client, dbx, world, fee_names):
    title = world['title']
    rule = dict(RULE, course=title)
    E = fin().FinanceError
    with pytest.raises(E, match='Only accounting'):
        run(app, lambda: fin().create_fee_rule(A(*CASH), rule))
    for bad, msg in (({'total_amount': '0'}, 'greater than zero'), ({'total_amount': '-5'}, 'greater than zero'),
                     ({'total_amount': 'abc'}, 'not a valid amount'), ({'academic_year': '2026'}, 'academic year'),
                     ({'semester': '3rd Semester'}, 'semester'), ({'scope': 'mars'}, 'scope'),
                     ({'description': 'Typed by hand'}, 'from the list')):
        with pytest.raises(E, match=msg):
            run(app, lambda: fin().create_fee_rule(A(*ACCT), dict(rule, **bad)))
    rid, _ = run(app, lambda: fin().create_fee_rule(A(*ACCT), rule))
    with pytest.raises(E, match='already set up'):
        run(app, lambda: fin().create_fee_rule(A(*ACCT), rule))
    with pytest.raises(E, match='already set up'):                  # same fee, spelled differently / "All" blank
        run(app, lambda: fin().create_fee_rule(A(*ACCT), dict(rule, description='laboratory fee', scope='All')))
    with pytest.raises(E, match='Tuition is computed from units'):          # CR-2
        run(app, lambda: fin().create_fee_rule(A(*ACCT), dict(rule, description='Tuition Fee')))
    rid2, _ = run(app, lambda: fin().create_fee_rule(A(*ACCT), dict(rule, academic_year='2027-2028')))   # another year: ok
    assert rid2 != rid
    row = dbx.one("SELECT * FROM batch_assessments_log WHERE id=%s", (rid,))
    assert row['amount'] == Decimal('1500.00') and row['target_year'] == '2026-2027' and row['is_active'] == 1
    assert dbx.one("SELECT COUNT(*) n FROM finance_audit_log WHERE action='fee_rule_create'")['n'] >= 2


def test_deactivated_fee_is_not_assessed_and_existing_charges_are_kept(app, client, dbx, world, fees, fee_names):
    s = student_in(dbx, world, section='1A')
    finalize(client, dbx, s, world)
    enroll_and_assess(dbx, s, world['t1'])
    with pytest.raises(fin().FinanceError, match='reason'):
        run(app, lambda: fin().set_fee_rule_active(A(*ACCT), fees['misc'], False, ''))
    login_as(client, 'accounting', name='Acct One')
    client.post('/cashier/batch-assessment/delete/%d' % fees['misc'], data={'action': 'deactivate', 'reason': 'merged into tuition'})
    assert dbx.one("SELECT is_active, deactivated_by FROM batch_assessments_log WHERE id=%s", (fees['misc'],)) == \
        {'is_active': 0, 'deactivated_by': 'Acct One'}
    assert charge(dbx, s, 'Misc test') is not None                              # history kept, never deleted
    s2 = student_in(dbx, world, section='1A')
    finalize(client, dbx, s2, world)
    enroll_and_assess(dbx, s2, world['t1'])
    assert charge(dbx, s2, 'Misc test') is None and charge(dbx, s2, 'Tuition test') is not None
    login_as(client, 'accounting', name='Acct One')
    page = client.get('/cashier/batch-assessment').get_data(as_text=True)
    assert 'Inactive' in page and 'Reactivate' in page
    client.post('/cashier/batch-assessment/delete/%d' % fees['misc'], data={'action': 'activate'})
    assert dbx.one("SELECT is_active FROM batch_assessments_log WHERE id=%s", (fees['misc'],))['is_active'] == 1


def test_editing_a_fee_never_silently_changes_a_finalized_assessment(app, client, dbx, world, fees, fee_names):
    dbx.x("INSERT IGNORE INTO fee_descriptions (name, is_active, created_by) VALUES ('Tuition test', 1, 'test'), ('Misc test', 1, 'test')")
    s = student_in(dbx, world, section='1A')
    finalize(client, dbx, s, world)
    enroll_and_assess(dbx, s, world['t1'])
    # 2026-12-C (CR-2): a tuition rule can no longer be edited at all; the same protection is
    # checked on another fee (Misc test, P1,200.25)
    edit_t = {'description': 'Tuition test', 'amount': '3200.00', 'semester': '1st Semester', 'course': world['title'],
              'year_level': '1st Year', 'scope': 'All', 'academic_year': 'All'}
    with pytest.raises(fin().FinanceError, match='Tuition is computed from units'):
        run(app, lambda: fin().update_fee_rule(A(*ACCT), fees['tuition'], edit_t))
    misc = charge(dbx, s, 'Misc test')['id']
    pay(app, s, misc, '1000')
    edit = {'description': 'Misc test', 'amount': '1500.00', 'semester': '1st Semester', 'course': world['title'],
            'year_level': '1st Year', 'scope': 'All', 'academic_year': 'All'}
    out = run(app, lambda: fin().update_fee_rule(A(*ACCT), fees['misc'], edit))
    assert out['assessed_unchanged'] == 1 and out['assessed_adjusted'] == 0
    assert charge(dbx, s, 'Misc test')['balance'] == Decimal('200.25')          # unchanged
    out = run(app, lambda: fin().update_fee_rule(A(*ACCT), fees['misc'], edit, 'Board approved the new rate'))
    assert out['assessed_adjusted'] == 1
    assert charge(dbx, s, 'Misc test')['balance'] == Decimal('500.00')
    sm = summary(app, s, world['t1'])
    assert sm['total_assessment'] == Decimal('4500.50')
    ea = dbx.one("SELECT total_assessment FROM enrollment_assessments WHERE student_user_id=%s", (s['student_user_id'],))
    assert ea['total_assessment'] == Decimal('4500.50')                         # assessment total kept in step
    log = dbx.one("SELECT details FROM finance_audit_log WHERE action='adjust_charge' AND applicant_id=%s", (s['applicant_id'],))
    d = json.loads(log['details'])
    assert d['amount_before'] == '1200.25' and d['amount_after'] == '1500.00' and 'Board approved' in d['reason']


def test_adjust_charge_rules_and_route(app, client, dbx, world, fees):
    s = student_in(dbx, world, section='1A')
    finalize(client, dbx, s, world)
    enroll_and_assess(dbx, s, world['t1'])
    misc = charge(dbx, s, 'Misc test')['id']
    pay(app, s, misc, '500')
    E = fin().FinanceError
    with pytest.raises(E, match='Only accounting'):
        run(app, lambda: fin().adjust_charge(A(*CASH), misc, '100', 'x'))
    with pytest.raises(E, match='reason'):
        run(app, lambda: fin().adjust_charge(A(*ACCT), misc, '100', ''))
    with pytest.raises(E, match='cannot be set below'):
        run(app, lambda: fin().adjust_charge(A(*ACCT), misc, '400', 'scholar'))
    login_as(client, 'cashier')
    client.post('/accounting/enrollment-finance/charges/%d/adjust' % misc, data={'amount': '600', 'reason': 'x'})
    assert charge(dbx, s, 'Misc test')['balance'] == Decimal('700.25')
    login_as(client, 'accounting', name='Acct One')
    assert 'Adjust charge' in client.get('/cashier/payment/%d' % s['applicant_id']).get_data(as_text=True)
    client.post('/accounting/enrollment-finance/charges/%d/adjust' % misc, data={'amount': '600', 'reason': 'partial scholarship'})
    assert charge(dbx, s, 'Misc test')['balance'] == Decimal('100.00')
    assert summary(app, s, world['t1'])['total_assessment'] == Decimal('3600.50')


def test_new_fee_rule_goes_onto_enrolled_students_term_assessment(app, client, dbx, world, fees, fee_names):
    s = student_in(dbx, world, section='1A')
    finalize(client, dbx, s, world)
    enroll_and_assess(dbx, s, world['t1'])
    waiting = student_in(dbx, world, section='1A')                    # enrolling, not yet enrolled
    finalize(client, dbx, waiting, world)
    rid, applied = run(app, lambda: fin().create_fee_rule(A(*ACCT), dict(RULE, description='Library Fee', course=world['title'],
                                                                             total_amount='250')))
    assert applied == 1
    lib = charge(dbx, s, 'Library Fee')
    assert lib and dbx.one("SELECT 1 x FROM enrollment_assessment_items WHERE assessment_id=%s", (lib['id'],))
    assert summary(app, s, world['t1'])['total_assessment'] == Decimal('4450.75')
    assert charge(dbx, waiting, 'Library Fee') is None                # charged when enrolled, not before
    enroll_and_assess(dbx, waiting, world['t1'])
    assert charge(dbx, waiting, 'Library Fee') is not None


def test_regenerate_only_after_enrollment(app, client, dbx, world, fees):
    s = student_in(dbx, world, section='1A')
    fid = finalize(client, dbx, s, world)
    with pytest.raises(fin().FinanceError, match='Assessment Not Yet Generated'):
        run(app, lambda: fin().regenerate(fid, A(*ACCT)))
    login_as(client, 'accounting', name='Acct One')
    page = client.get('/accounting/enrollment-finance/?term_id=%d' % world['t1']).get_data(as_text=True)
    regen = '/forms/%d/regenerate' % fid
    assert 'Not yet generated' in page and regen not in page                       # listed before enrollment
    assert '/cashier/payment/%d#payments' % s['applicant_id'] in page
    enroll_and_assess(dbx, s, world['t1'])
    assert regen in client.get('/accounting/enrollment-finance/?term_id=%d' % world['t1']).get_data(as_text=True)


def test_full_payment_policy_cannot_be_chosen_any_more(client):
    login_as(client, 'accounting')
    page = client.get('/accounting/enrollment-finance/').get_data(as_text=True)
    assert 'value="full"' not in page
    client.post('/accounting/enrollment-finance/policy', data={'mode': 'full', 'require_verification': '1'})
    assert 'Full payment' in flashes(client)
