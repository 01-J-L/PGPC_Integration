"""2026-12-C: per-unit tuition, voucher = full tuition, Down Payment checklist line, payment date,
print fixes (CR-1 .. CR-10), against MySQL/MariaDB.

Rates are created per test PROGRAM (program_id = the world's program), so they never reach the
students of other tests; conftest removes every rate after each test anyway.
"""

import re
from datetime import date, datetime, timedelta
from decimal import Decimal as D

import pytest

from conftest import login_as, login_student, make_student, _uniq
from test_phase3_regform import world, student_in, create, flashes                  # noqa: F401  (fixtures)
from test_phase4_finance import A, run, enroll_and_assess                            # noqa: F401

ACCT = ('Acct One', 'accounting')
CASH = ('Cash One', 'cashier')
RATES = '/accounting/enrollment-finance/tuition-per-unit'


def fin():
    from website.finance import service
    return service


def new_token():
    return fin().new_submission_token()


@pytest.fixture()
def misc(dbx, world):
    """Accounting's other assessment fee for the world (P3,200 miscellaneous)."""
    rid = dbx.x("INSERT INTO batch_assessments_log (description, amount, semester, course, year_level, scope) "
                "VALUES ('Miscellaneous Fee', 3200, '1st Semester', %s, '1st Year', 'all')", (world['title'],))
    yield rid
    dbx.x("UPDATE batch_assessments_log SET is_active = 0 WHERE id=%s", (rid,))


def set_rate(app, world, residency, value, program=True, **kw):
    data = {'residency': residency, 'rate_per_unit': str(value), 'program_id': world['pid'] if program else 'All'}
    data.update(kw)
    return run(app, lambda: fin().create_tuition_rate(A(*ACCT), data).id)


def finalized_form(client, dbx, world, units=None, garciano=True, classification=None):
    s = student_in(dbx, world, section='1A')
    if not garciano:
        dbx.x("UPDATE applicants SET permanent_address_city_municipality='Lipa City' WHERE applicant_id=%s",
              (s['applicant_id'],))
    login_as(client, 'registrar', name='Reg One')
    fid = create(client, s, world['t1'])
    client.post('/admin/registration/forms/%d/finalize' % fid)
    assert dbx.one("SELECT status FROM registration_forms WHERE id=%s", (fid,))['status'] == 'finalized', flashes(client)
    if units is not None:       # the Reg Form's total units (the regular load of this test curriculum is 8)
        dbx.x("UPDATE registration_forms SET total_units=%s WHERE id=%s", (units, fid))
    if classification:
        dbx.x("UPDATE registration_forms SET classification=%s WHERE id=%s", (classification, fid))
    s['form_id'] = fid
    return s


def assessed(client, dbx, world, units=21, garciano=True, dp=None):
    s = finalized_form(client, dbx, world, units, garciano)
    if dp is not None:
        s['dp_payment'] = down_payment(s, world, dp)
    enroll_and_assess(dbx, s, world['t1'])
    return s


def down_payment(s, world, amount, when=None):
    from conftest import _app
    pid, _ = run(_app, lambda: fin().record_down_payment(A(*CASH), s['applicant_id'], world['t1'], str(amount),
                                                          (when or fin().today_ph()).strftime('%Y-%m-%d'), 'Cash',
                                                          receipt_number='OR-' + _uniq('dp'), token=new_token()))
    return pid


def summ(app, s, world, term='t1'):
    return run(app, lambda: fin().summary(s['student_user_id'], world[term]))


def tuition_item(dbx, s):
    return dbx.one("SELECT i.*, a.total_amount, a.description AS charge FROM enrollment_assessment_items i "
                   "JOIN enrollment_assessments e ON e.id = i.enrollment_assessment_id "
                   "JOIN assessments a ON a.id = i.assessment_id "
                   "WHERE e.applicant_id=%s AND a.description LIKE 'Tuition%%' ORDER BY i.id DESC LIMIT 1",
                   (s['applicant_id'],))


def no_negative_peso(page):
    return not re.search(r'-\s*₱\s*\d|₱\s*-\d', page)


# =============================================================================== CR-1
def test_cr1_tuition_is_units_times_rate_plus_other_fees(app, client, dbx, world, misc):
    set_rate(app, world, 'resident', 300)
    set_rate(app, world, 'non_resident', 400)
    g = assessed(client, dbx, world, units=21)
    sm = summ(app, g, world)
    assert sm['tuition'] == D('6300.00') and sm['other_charges'] == D('3200.00') and sm['total_assessment'] == D('9500.00')
    item = tuition_item(dbx, g)
    assert item['charge'] == 'Tuition Fee (21 units × ₱300.00)'
    assert (D(str(item['units'])), item['rate_per_unit'], item['residency']) == (D('21'), D('300.00'), 'resident')
    assert item['batch_id'] is None and item['tuition_rate_id'] is not None
    # the same load, Non-Garciano: P400 per unit
    ng = assessed(client, dbx, world, units=21, garciano=False)
    assert summ(app, ng, world)['tuition'] == D('8400.00')
    assert tuition_item(dbx, ng)['residency'] == 'non_resident'


def test_cr1_irregular_student_pays_for_their_own_units(app, client, dbx, world, misc):
    set_rate(app, world, 'resident', 300)
    s = finalized_form(client, dbx, world, units=12, classification='Irregular')
    enroll_and_assess(dbx, s, world['t1'])
    sm = summ(app, s, world)
    assert sm['tuition'] == D('3600.00') and sm['total_assessment'] == D('6800.00')


def test_cr1_rate_change_never_alters_a_generated_assessment(app, client, dbx, world, misc):
    rid = set_rate(app, world, 'resident', 300)
    old = assessed(client, dbx, world, units=21)
    run(app, lambda: fin().update_tuition_rate(A(*ACCT), rid, {'residency': 'resident', 'rate_per_unit': '350',
                                                               'program_id': world['pid']}, 'Board resolution 7'))
    # regenerating the old assessment keeps ITS rate
    run(app, lambda: fin().regenerate(old['form_id'], A(*ACCT)))
    assert summ(app, old, world)['tuition'] == D('6300.00')
    new = assessed(client, dbx, world, units=21)
    assert summ(app, new, world)['tuition'] == D('7350.00')
    log = dbx.one("SELECT details, performed_by FROM finance_audit_log WHERE action='tuition_rate_update' ORDER BY id DESC LIMIT 1")
    assert 'Board resolution 7' in log['details'] and '"300.00"' in log['details'] and '"350.00"' in log['details']
    assert log['performed_by'] == 'Acct One'


def test_cr1_most_specific_active_rate_wins(app, client, dbx, world):
    set_rate(app, world, 'resident', 250, program=False, academic_year='2026-2027', semester='1st Semester')  # term only
    prog = set_rate(app, world, 'resident', 320, academic_year='2026-2027', semester='1st Semester')        # program + term
    s = assessed(client, dbx, world, units=10)
    assert summ(app, s, world)['tuition'] == D('3200.00')
    run(app, lambda: fin().set_tuition_rate_active(A(*ACCT), prog, False, 'Replaced by term rate'))
    s2 = assessed(client, dbx, world, units=10)
    assert summ(app, s2, world)['tuition'] == D('2500.00')
    # pure ranking: program+year+sem > program+year > program > year+sem > year > sem > global
    pick = fin().pick_tuition_rate
    rows = [{'id': 1}, {'id': 2, 'semester': 'x'}, {'id': 3, 'academic_year': 'y'}, {'id': 4, 'program_id': 'p'},
            {'id': 5, 'program_id': 'p', 'academic_year': 'y', 'semester': 'x'}]
    assert pick(rows)['id'] == 5 and pick(rows[:4])['id'] == 4 and pick(rows[:3])['id'] == 3 and pick([]) is None


def test_cr1_no_rate_means_no_zero_tuition_and_the_down_payment_waits(app, client, dbx, world, misc):
    s = finalized_form(client, dbx, world, units=21, garciano=False)
    login_as(client, 'registrar', name='Reg One')
    page = client.get('/admin/registration/forms/%d' % s['form_id']).get_data(as_text=True)
    assert 'Tuition per unit not set for 2026-2027 1st Semester – Non-Garciano' in page and 'id="tuition-missing"' in page
    pid = down_payment(s, world, 1500)
    enroll_and_assess(dbx, s, world['t1'])
    assert tuition_item(dbx, s) is None                                   # never a P0 tuition
    sm = summ(app, s, world)
    assert sm['tuition'] == 0 and sm['total_assessment'] == D('3200.00')
    assert dbx.one("SELECT status FROM down_payments WHERE payment_id=%s", (pid,))['status'] == 'held'
    login_as(client, 'accounting', name='Acct One')
    page = client.get(RATES).get_data(as_text=True)
    assert 'id="tuition-missing"' in page and 'Non-Garciano' in page
    # Accounting sets the rate and applies it: tuition added once, the down payment applied once
    set_rate(app, world, 'non_resident', 400)
    client.post(RATES + '/apply-missing')
    assert 'Tuition added to' in flashes(client)
    assert summ(app, s, world)['tuition'] == D('8400.00')
    assert dbx.one("SELECT status FROM down_payments WHERE payment_id=%s", (pid,))['status'] == 'applied'
    run(app, lambda: fin().regenerate(s['form_id'], A(*ACCT)))
    sm = summ(app, s, world)
    assert sm['total_assessment'] == D('11600.00') and sm['remaining'] == D('10100.00')
    assert dbx.one("SELECT COUNT(*) n FROM finance_audit_log WHERE action='apply_down_payment' AND payment_id=%s", (pid,))['n'] == 1


def test_cr1_units_change_recomputes_at_the_stored_rate_and_never_below_paid(app, client, dbx, world, misc):
    rid = set_rate(app, world, 'resident', 300)
    s = assessed(client, dbx, world, units=21)
    run(app, lambda: fin().update_tuition_rate(A(*ACCT), rid, {'residency': 'resident', 'rate_per_unit': '500',
                                                               'program_id': world['pid']}, 'new rate for later'))
    dbx.x("UPDATE registration_forms SET total_units=18 WHERE id=%s", (s['form_id'],))
    _, rep = run(app, lambda: fin().regenerate(s['form_id'], A(*ACCT)))
    assert rep['tuition_change']['after'] == D('5400.00') and rep['tuition_change']['refused'] is None
    item = tuition_item(dbx, s)
    assert item['total_amount'] == D('5400.00') and item['charge'] == 'Tuition Fee (18 units × ₱300.00)'
    a = dbx.one("SELECT details FROM finance_audit_log WHERE action='unit_tuition_recompute' AND applicant_id=%s",
                (s['applicant_id'],))
    assert '6300' in a['details'] and '5400' in a['details']
    # money on the tuition beyond the new amount: refused, nothing changes silently
    tid = item['assessment_id']
    run(app, lambda: fin().record_payment(A(*CASH), s['applicant_id'], tid, '5000', __import__("website.timeutil", fromlist=["x"]).today_input(), 'Cash',
                                          token=new_token()))
    dbx.x("UPDATE registration_forms SET total_units=3 WHERE id=%s", (s['form_id'],))
    _, rep = run(app, lambda: fin().regenerate(s['form_id'], A(*ACCT)))
    assert rep['tuition_change']['refused'] and tuition_item(dbx, s)['total_amount'] == D('5400.00')


def test_cr1_down_payment_ceiling_is_the_computed_tuition(app, client, dbx, world):
    set_rate(app, world, 'resident', 300)
    s = finalized_form(client, dbx, world, units=10)
    with pytest.raises(fin().FinanceError, match='exceeds the Tuition Fee'):
        down_payment(s, world, 3001)
    assert down_payment(s, world, 3000)


def test_cr1_rate_validation_permissions_and_audit(app, client, dbx, world):
    login_as(client, 'accounting', name='Acct One')
    for bad in ('0', '-5', '12.345', 'abc', ''):
        client.post(RATES + '/add', data={'residency': 'resident', 'rate_per_unit': bad, 'program_id': world['pid']})
        assert 'rate per unit' in flashes(client).lower()
    client.post(RATES + '/add', data={'residency': 'resident', 'rate_per_unit': '312.50', 'program_id': world['pid']})
    row = dbx.one("SELECT * FROM tuition_unit_rates WHERE program_id=%s", (world['pid'],))
    assert row['rate_per_unit'] == D('312.50') and row['created_by'] == 'Acct One'
    client.post(RATES + '/add', data={'residency': 'resident', 'rate_per_unit': '400', 'program_id': world['pid']})
    assert 'already exists' in flashes(client)
    # edit needs a reason
    client.post(RATES + '/%d/edit' % row['id'], data={'residency': 'resident', 'rate_per_unit': '330',
                                                      'program_id': world['pid'], 'reason': ''})
    assert 'reason' in flashes(client).lower()
    assert dbx.one("SELECT rate_per_unit FROM tuition_unit_rates WHERE id=%s", (row['id'],))['rate_per_unit'] == D('312.50')
    # cashier: read-only page, every write refused
    login_as(client, 'cashier', name='Cash One')
    page = client.get(RATES).get_data(as_text=True)
    assert 'id="tuition-read-only"' in page and 'id="tuition-rate-form"' not in page
    for url in (RATES + '/add', RATES + '/%d/edit' % row['id'], RATES + '/%d/deactivate' % row['id'], RATES + '/apply-missing'):
        client.post(url, data={'residency': 'resident', 'rate_per_unit': '1', 'reason': 'cashier try'})
        assert 'Only accounting or an administrator' in flashes(client)
    assert dbx.one("SELECT rate_per_unit, is_active FROM tuition_unit_rates WHERE id=%s", (row['id'],)) == \
        {'rate_per_unit': D('312.50'), 'is_active': 1}
    # registrar / student: no access at all
    login_as(client, 'registrar')
    assert client.get(RATES).status_code == 302
    assert dbx.one("SELECT COUNT(*) n FROM finance_audit_log WHERE action='tuition_rate_create'")['n'] >= 1


# =============================================================================== CR-2
def test_cr2_tuition_fee_rule_is_refused_everywhere(app, client, dbx, world):
    login_as(client, 'accounting', name='Acct One')
    client.post('/cashier/batch-assessment', data={'description': 'Tuition Fee', 'total_amount': '9000',
                                                   'academic_year': 'All', 'semester': '', 'scope': 'garciano'})
    assert 'Tuition is computed from units. Set it in Tuition per Unit.' in flashes(client)
    assert dbx.one("SELECT COUNT(*) n FROM batch_assessments_log WHERE description='Tuition Fee' AND is_active=1 "
                   "AND amount=9000")['n'] == 0
    # a retired tuition rule cannot be edited or reactivated
    rid = dbx.x("INSERT INTO batch_assessments_log (description, amount, semester, course, year_level, scope, is_active) "
                "VALUES ('Tuition Fee', 15000, '1st Semester', %s, '1st Year', 'all', 0)", (world['title'],))
    with pytest.raises(fin().FinanceError, match='Tuition is computed from units'):
        run(app, lambda: fin().set_fee_rule_active(A(*ACCT), rid, True))


def test_cr2_migration_deactivates_tuition_rules_and_keeps_history(app, client, dbx, world, misc):
    """Migration 0022 on data: an active flat tuition rule that already produced a paid charge."""
    rid = dbx.x("INSERT INTO batch_assessments_log (description, amount, semester, course, year_level, scope) "
                "VALUES ('Tuition Fee', 15000, '1st Semester', %s, '1st Year', 'all')", (world['title'],))
    old = assessed(client, dbx, world, units=None)                   # assessed by the flat rule (legacy)
    charge = tuition_item(dbx, old)
    assert charge['charge'] == 'Tuition Fee' and charge['total_amount'] == D('15000.00')
    run(app, lambda: fin().record_payment(A(*CASH), old['applicant_id'], charge['assessment_id'], '2000',
                                          __import__("website.timeutil", fromlist=["x"]).today_input(), 'Cash', receipt_number='OR-' + _uniq('m'), token=new_token()))
    from conftest import _raw_conn
    from website.schema_migrations import _deactivate_tuition_fee_rules
    conn = _raw_conn(__import__('conftest').DB_NAME)
    cur = conn.cursor()
    stmts = _deactivate_tuition_fee_rules(cur)
    assert stmts and any(str(rid) in s for s in stmts)
    for s in stmts:
        cur.execute(s)
    conn.commit()
    assert _deactivate_tuition_fee_rules(cur) == []                      # safe to run twice
    cur.close()
    conn.close()
    r = dbx.one("SELECT is_active, deactivated_by FROM batch_assessments_log WHERE id=%s", (rid,))
    assert r == {'is_active': 0, 'deactivated_by': 'migration 0022'}
    assert dbx.one("SELECT COUNT(*) n FROM finance_audit_log WHERE action='fee_rule_deactivate' AND details LIKE %s",
                   ('%%"id": %d,%%' % rid,))['n'] == 1
    # history untouched: charge, payment, statement
    assert tuition_item(dbx, old)['total_amount'] == D('15000.00')
    sm = summ(app, old, world)
    assert sm['tuition'] == D('15000.00') and sm['remaining'] == D('16200.00')
    login_student(client, old['student_user_id'])
    page = client.get('/my-statement').get_data(as_text=True)
    assert '15,000.00' in page and no_negative_peso(page)


def test_cr2_reg_form_preview_shows_the_computed_tuition_line(app, client, dbx, world, misc):
    set_rate(app, world, 'resident', 300)
    s = student_in(dbx, world, section='1A')
    login_as(client, 'registrar', name='Reg One')
    fid = create(client, s, world['t1'])                               # draft, 8 units
    html = client.get('/admin/registration/forms/%d/print' % fid).get_data(as_text=True)
    assert 'Tuition Fee (8 units × ₱300.00)' in html and '2,400.00' in html and '5,600.00' in html


# =============================================================================== CR-3
def test_cr3_voucher_covers_the_full_tuition(app, client, dbx, world, misc):
    set_rate(app, world, 'resident', 300)
    s = assessed(client, dbx, world, units=21)
    login_as(client, 'cashier', name='Cash One')
    page = client.get('/return-voucher?school_year=2026-2027&semester=1st+Semester').get_data(as_text=True)
    assert 'globalVoucherInput' not in page and 'data-voucher-amount="6300.00"' in page and '21 units' in page
    tok = re.search(r'name="submission_token" value="([0-9a-f]{32})"', page).group(1)
    data = {'school_year': '2026-2027', 'semester': '1st Semester', 'submission_token': tok, 'amount': '1'}
    client.post('/submit-voucher/%d' % s['applicant_id'], data=data)               # a typed amount is ignored
    assert '6,300.00 credited to the Tuition Fee' in flashes(client)
    client.post('/submit-voucher/%d' % s['applicant_id'], data=data)               # double submit (same token)
    v = dbx.q("SELECT * FROM payments WHERE student_id=%s AND payment_method='Voucher'", (s['applicant_id'],))
    assert len(v) == 1 and v[0]['amount_paid'] == D('6300.00')
    assert v[0]['assessment_id'] == tuition_item(dbx, s)['assessment_id']           # on the Tuition Fee only
    assert dbx.one("SELECT COUNT(*) n FROM voucher_returns WHERE student_id=%s", (s['applicant_id'],))['n'] == 1
    sm = summ(app, s, world)
    assert sm['remaining'] == D('3200.00') and sm['vouchers'] == D('6300.00') and sm['unapplied_credit'] == 0
    # a second voucher for the same term (new form) is refused
    client.post('/submit-voucher/%d' % s['applicant_id'], data=dict(data, submission_token=new_token()))
    assert 'already returned' in flashes(client)
    # statement: own voucher line, remaining = the other fees
    login_student(client, s['student_user_id'])
    page = client.get('/my-statement').get_data(as_text=True)
    assert 'data-soa="voucher"' in page and 'Voucher – Tuition Fee (full)' in page and no_negative_peso(page)


def test_cr3_voucher_after_down_payment_moves_the_dp_to_other_fees(app, client, dbx, world, misc):
    set_rate(app, world, 'resident', 300)
    s = assessed(client, dbx, world, units=21, dp=1000)
    assert summ(app, s, world)['remaining'] == D('8500.00')
    q = run(app, lambda: fin().voucher_quote(s['applicant_id'], __import__('website.models', fromlist=['x']).AcademicTerm.query.get(world['t1'])))
    assert q['ok'] and q['amount'] == D('6300.00')                     # full tuition: the DP is cash, not a credit
    run(app, lambda: fin().apply_voucher(A(*CASH), s['applicant_id'], world['t1']))
    sm = summ(app, s, world)
    assert sm['remaining'] == D('2200.00') and sm['unapplied_credit'] == 0 and sm['allocated_payments'] == D('1000.00')
    # no negative amounts anywhere the student or staff look
    login_student(client, s['student_user_id'])
    assert no_negative_peso(client.get('/my-statement').get_data(as_text=True))
    login_as(client, 'cashier', name='Cash One')
    assert no_negative_peso(client.get('/cashier/payment/%d' % s['applicant_id']).get_data(as_text=True))


def test_cr3_reverse_and_revise_voucher(app, client, dbx, world, misc):
    set_rate(app, world, 'resident', 300)
    s = assessed(client, dbx, world, units=21)
    pid, amt, _ = run(app, lambda: fin().apply_voucher(A(*ACCT), s['applicant_id'], world['t1']))
    # revise above the tuition: refused
    with pytest.raises(fin().FinanceError):
        run(app, lambda: fin().revise_payment(A(('Acct Two', 'accounting')[0], 'accounting'), pid, '7000', 'too much'))
    # release: tuition owed again, the voucher can be returned again
    run(app, lambda: fin().reverse_payment(A('Acct Two', 'accounting'), pid, 'Returned by mistake'))
    assert summ(app, s, world)['remaining'] == D('9500.00')
    assert dbx.one("SELECT COUNT(*) n FROM voucher_returns WHERE student_id=%s", (s['applicant_id'],))['n'] == 0
    pid2, amt2, _ = run(app, lambda: fin().apply_voucher(A(*ACCT), s['applicant_id'], world['t1']))
    assert amt2 == D('6300.00') and summ(app, s, world)['remaining'] == D('3200.00')


def test_cr3_voucher_eligibility(app, client, dbx, world, misc):
    set_rate(app, world, 'non_resident', 400)
    ng = assessed(client, dbx, world, units=10, garciano=False)
    with pytest.raises(fin().FinanceError, match='Garciano'):
        run(app, lambda: fin().apply_voucher(A(*CASH), ng['applicant_id'], world['t1']))
    pending = finalized_form(client, dbx, world, units=10)
    with pytest.raises(fin().FinanceError, match='Not assessed'):
        run(app, lambda: fin().apply_voucher(A(*CASH), pending['applicant_id'], world['t1']))
    with pytest.raises(fin().FinanceError, match='Only cashier or accounting'):
        run(app, lambda: fin().apply_voucher(A('Reg', 'registrar'), pending['applicant_id'], world['t1']))


def test_cr3_voucher_math_is_pure():
    from website.finance.service import voucher_amount, allocate_group
    assert voucher_amount(D('6300'), D('0')) == D('6300.00')
    assert voucher_amount(D('6300'), D('2000')) == D('4300.00')
    assert voucher_amount(D('6300'), D('7000')) == D('0.00')
    # tuition 6300 + misc 3200; credits: voucher 6300 on tuition; payments: DP 1000 on tuition
    credits, left = allocate_group([(1, D('6300')), (2, D('3200'))], {1: D('6300')})
    assert credits == {1: D('6300'), 2: D('0')} and left == 0
    paid, left = allocate_group([(1, D('0')), (2, D('3200'))], {1: D('1000')})
    assert paid == {1: D('0'), 2: D('1000')} and left == 0                       # 3200 - 1000 = 2200 still owed


# =============================================================================== CR-4
APPROVALS = '/admin/enrollment-checkin/approvals'


def _dp_line(app, s, world, term='t1'):
    from website.checkin import service as checkin
    from website.models import Applicant

    def go():
        cl = checkin.checklist(Applicant.query.get(s['applicant_id']), world[term], 'cashier')
        return next(i for i in cl['items'] if i['req'].code == 'down_payment')
    it = run(app, go)
    return it['met'], it['dp']


def test_cr4_down_payment_line_checks_itself_and_unchecks_on_reversal(app, client, dbx, world):
    set_rate(app, world, 'resident', 300)
    s = finalized_form(client, dbx, world, units=10)
    met, dp = _dp_line(app, s, world)
    assert not met and dp['state'] == 'waiting'
    # nobody ticks it by hand
    login_as(client, 'cashier', name='Cash One')
    client.post('/admin/enrollment-checkin/%d/items/down_payment/approve' % s['applicant_id'], data={'term_id': world['t1']})
    assert 'checked automatically' in flashes(client)
    pid = down_payment(s, world, 1000)
    rn = dbx.one("SELECT receipt_number, payment_date FROM payments WHERE id=%s", (pid,))
    met, dp = _dp_line(app, s, world)
    assert met and dp['state'] == 'paid' and dp['receipt_number'] == rn['receipt_number']
    shown = rn['payment_date'].strftime('%m/%d/%Y')
    assert rn['receipt_number'] in dp['detail'] and shown in dp['detail']
    # every office sees it on Checklist Approvals (read-only), the registrar on the review page.
    # OSA / Guidance / Secretary list a student through their own line: give them one for this test.
    line = dbx.x("INSERT INTO enrollment_checklist_requirements (code, label, kind, approver_roles, applies_to, is_required, "
                 "is_active, sort_order) VALUES (%s, 'Office clearance (test)', 'manual', 'osa,guidance,secretary', 'all', 0, 1, 90)",
                 ('cr4_' + _uniq('o'),))
    try:
        for role in ('cashier', 'accounting', 'osa', 'guidance', 'secretary', 'registrar'):
            login_as(client, role, name='Staff ' + role)
            page = client.get(APPROVALS + '?approval_status=').get_data(as_text=True)
            assert 'appr-%d-' % s['applicant_id'] in page, role
            assert 'Down Payment: Paid' in page and rn['receipt_number'] in page, role
    finally:
        dbx.x("DELETE FROM enrollment_checklist_requirements WHERE id=%s", (line,))
    login_as(client, 'registrar', name='Reg One')
    page = client.get('/admin/enrollment-review/%d' % s['applicant_id']).get_data(as_text=True)
    assert 'id="chk-down_payment"' in page and 'data-dp-state="paid"' in page and rn['receipt_number'] in page
    # the student's own page
    login_student(client, s['student_user_id'])
    page = client.get('/student/clearance').get_data(as_text=True)
    assert 'id="cl-down_payment"' in page and 'data-dp-state="paid"' in page and rn['receipt_number'] in page
    # reversal un-checks it
    run(app, lambda: fin().reverse_payment(A('Acct Two', 'accounting'), pid, 'Wrong student'))
    met, dp = _dp_line(app, s, world)
    assert not met and dp['state'] == 'waiting'


def test_cr4_minimum_and_deferral_are_not_paid(app, client, dbx, world):
    s = finalized_form(client, dbx, world, units=10)
    run(app, lambda: fin().save_dp_requirement(A(*ACCT), world['t1'], 'student', '3000',
                                               student_user_id=s['student_user_id']))
    down_payment(s, world, 2000)
    met, dp = _dp_line(app, s, world)
    assert not met and dp['state'] == 'partial' and '3,000.00' in dp['detail']
    run(app, lambda: fin().create_financial_exception(A(*ACCT), s['applicant_id'], world['t1'], 'deferred_payment',
                                                      '1000', 'Balance deferred until the 15th by agreement'))
    met, dp = _dp_line(app, s, world)
    assert met and dp['state'] == 'deferred' and dp['label'] == 'Deferred' and 'Paid' not in dp['detail']
    assert 'Acct One' in dp['detail'] and 'deferred until the 15th' in dp['detail']
    login_student(client, s['student_user_id'])
    page = client.get('/student/clearance').get_data(as_text=True)
    assert 'data-dp-state="deferred"' in page and 'Acct One' not in page          # no staff name to students


def test_cr4_a_previous_term_down_payment_never_counts(app, client, dbx, world):
    s = finalized_form(client, dbx, world, units=10)
    down_payment(s, world, 1000)
    assert _dp_line(app, s, world)[0]
    dbx.x("UPDATE academic_terms SET is_active = (id = %s)", (world['t2'],))
    try:
        met, dp = _dp_line(app, s, world, term='t2')
        assert not met and dp['state'] == 'waiting'
    finally:
        dbx.x("UPDATE academic_terms SET is_active = (id = %s)", (world['t1'],))
