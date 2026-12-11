"""2026-12-E change requests against MySQL/MariaDB (DB_NAME must end with _test).

CR-1 unit limit, CR-2 regform Accounting block, CR-3a SA misc-fee waiver, CR-3b irregular voucher,
CR-4 receipt print, delete fix (archive instead of delete), BUG-E01 O.R. race, BUG-E02 duplicate
application. The pure rules are covered without a database in tests_unit/test_2026_12_e.py.

Every assessment generated in a test run is "after the deployment": migration 0030 sets
cr3_effective_from when the test database is rebuilt. "Existing data" is simulated by moving an
assessment's generated_at into the past.
"""
import json
import threading
from decimal import Decimal as D

import pytest

from conftest import login_as, login_student, _uniq
from h_helpers import said
from test_phase3_regform import world, student_in, create, flashes                  # noqa: F401  (fixtures)
from test_phase4_finance import A, run, enroll_and_assess
from test_2026_12_unit_tuition_voucher import (misc, set_rate, finalized_form, down_payment, summ,  # noqa: F401
                                               new_token, fin)

CASH = ('Cash One', 'cashier')
ACCT = ('Acct One', 'accounting')
REG = ('Reg One', 'registrar')
SA_URL = '/accounting/enrollment-finance/student-assistants'
EXISTING = '/accounting/enrollment-finance/existing-data'
TOOLS = '/admin/tools'


def term_obj(world):
    from website.models import AcademicTerm
    from website import db
    return db.session.get(AcademicTerm, world['t1'])


def sid(dbx, s):
    """Give the student a Student ID (the SA page and the delete tool find students by it)."""
    s['sid'] = 'P2099%05d' % (int(_uniq('')[-5:] or 0) % 100000)
    dbx.x("UPDATE applicants SET old_student_id=%s WHERE applicant_id=%s", (s['sid'], s['applicant_id']))
    return s


@pytest.fixture()
def setting(dbx):
    keys = []

    def put(key, value):
        keys.append(key)
        dbx.x("INSERT INTO system_settings (setting_key, setting_value) VALUES (%s,%s) "
              "ON DUPLICATE KEY UPDATE setting_value=VALUES(setting_value)", (key, value))
    yield put
    for k in keys:
        dbx.x("DELETE FROM system_settings WHERE setting_key=%s", (k,))


# =============================================================================== CR-1
def test_cr1_program_max_is_used_and_never_rewrites_existing_forms(client, dbx, world):
    dbx.x("UPDATE programs SET max_units=12 WHERE program_id=%s", (world['pid'],))
    s = student_in(dbx, world, section='1A')
    login_as(client, 'registrar', name='Reg One')
    fid = create(client, s, world['t1'])
    assert float(dbx.one("SELECT max_units FROM registration_forms WHERE id=%s", (fid,))['max_units']) == 12.0
    log = json.loads(dbx.one("SELECT details FROM registration_form_changes WHERE registration_form_id=%s AND action='create'",
                             (fid,))['details'])
    assert log['max_units_source'] == 'program'
    dbx.x("UPDATE programs SET max_units=30 WHERE program_id=%s", (world['pid'],))
    assert float(dbx.one("SELECT max_units FROM registration_forms WHERE id=%s", (fid,))['max_units']) == 12.0
    other = create(client, student_in(dbx, world, section='1A'), world['t1'])
    assert float(dbx.one("SELECT max_units FROM registration_forms WHERE id=%s", (other,))['max_units']) == 30.0
    dbx.x("UPDATE programs SET max_units=NULL WHERE program_id=%s", (world['pid'],))
    # never below the regular load (8 units in this curriculum)
    dbx.x("UPDATE programs SET max_units=5 WHERE program_id=%s", (world['pid'],))
    low = create(client, student_in(dbx, world, section='1A'), world['t1'])
    assert float(dbx.one("SELECT max_units FROM registration_forms WHERE id=%s", (low,))['max_units']) == 8.0
    dbx.x("UPDATE programs SET max_units=NULL WHERE program_id=%s", (world['pid'],))


def test_cr1_registrar_override_validated_logged_and_role_checked(client, dbx, world):
    s = student_in(dbx, world, section='1A')
    login_as(client, 'registrar', name='Reg One')
    fid = create(client, s, world['t1'])
    url = '/admin/registration/forms/%d/max-units' % fid
    client.post(url, data={'max_units': '7', 'reason': 'test'})                       # below the 8 units on the form
    assert 'cannot be below 8' in flashes(client)
    client.post(url, data={'max_units': '27.5', 'reason': ''})
    assert 'reason' in flashes(client)
    client.post(url, data={'max_units': '61', 'reason': 'overload'})
    assert 'more than 60' in flashes(client)
    client.post(url, data={'max_units': '27.5', 'reason': 'Graduating, dean approved'})
    assert float(dbx.one("SELECT max_units FROM registration_forms WHERE id=%s", (fid,))['max_units']) == 27.5
    row = dbx.one("SELECT details, performed_by, performed_role FROM registration_form_changes "
                  "WHERE registration_form_id=%s AND action='max_units'", (fid,))
    d = json.loads(row['details'])
    assert (D(d['before']), D(d['after']), d['reason']) == (D('26'), D('27.5'), 'Graduating, dean approved')
    assert row['performed_by'] == 'Reg One' and row['performed_role'] == 'registrar'
    for role in ('cashier', 'accounting'):
        login_as(client, role)
        client.post(url, data={'max_units': '40', 'reason': 'not allowed'})
        assert float(dbx.one("SELECT max_units FROM registration_forms WHERE id=%s", (fid,))['max_units']) == 27.5
    login_student(client, s['student_user_id'])
    client.post(url, data={'max_units': '40', 'reason': 'not allowed'})
    assert float(dbx.one("SELECT max_units FROM registration_forms WHERE id=%s", (fid,))['max_units']) == 27.5


def test_cr1_finalized_form_needs_reopen_and_override_survives_curriculum_rules(client, dbx, world):
    s = student_in(dbx, world, section='1A')
    login_as(client, 'registrar', name='Reg One')
    fid = create(client, s, world['t1'])
    client.post('/admin/registration/forms/%d/finalize' % fid)
    client.post('/admin/registration/forms/%d/max-units' % fid, data={'max_units': '30', 'reason': 'after finalize'})
    assert 'Reopen' in flashes(client)
    client.post('/admin/registration/forms/%d/reopen' % fid, data={'reason': 'unit limit'})
    client.post('/admin/registration/forms/%d/max-units' % fid, data={'max_units': '20', 'reason': 'probation load'})
    assert float(dbx.one("SELECT max_units FROM registration_forms WHERE id=%s", (fid,))['max_units']) == 20.0


def test_cr1_program_screen_validates_max_units(client, dbx, world):
    login_as(client, 'admin')
    url = '/admin/program/form/%s' % world['pid']
    base = {'program_id': world['pid'], 'title': world['title'], 'description': 'x'}
    client.post(url, data=dict(base, max_units='abc'))
    assert 'not a number' in flashes(client)
    assert dbx.one("SELECT max_units FROM programs WHERE program_id=%s", (world['pid'],))['max_units'] is None
    client.post(url, data=dict(base, max_units='26.5'))
    assert 'whole units' in flashes(client)
    client.post(url, data=dict(base, max_units='40'))
    assert dbx.one("SELECT max_units FROM programs WHERE program_id=%s", (world['pid'],))['max_units'] == 40
    assert dbx.one("SELECT 1 x FROM finance_audit_log WHERE action='program_max_units' AND details LIKE %s",
                   ('%' + world['pid'] + '%',))
    client.post(url, data=dict(base, max_units=''))                                    # blank: the term's limit applies
    assert dbx.one("SELECT max_units FROM programs WHERE program_id=%s", (world['pid'],))['max_units'] is None


# =============================================================================== CR-2
def _print_page(client, s):
    login_as(client, 'registrar', name='Reg One')
    return client.get('/admin/registration/forms/%d/print' % s['form_id']).get_data(as_text=True)


def _money_text(v):
    return '{:,.2f}'.format(v)


def test_cr2_block_shows_ors_dp_and_the_soa_balance(app, client, dbx, world, misc):
    set_rate(app, world, 'resident', 300)
    s = finalized_form(client, dbx, world)
    down_payment(s, world, 1000)
    assert 'regform-accounting-block' not in _print_page(client, s)                     # not enrolled yet: blank
    enroll_and_assess(dbx, s, world['t1'])
    html = _print_page(client, s)
    sm = summ(app, s, world)
    assert 'regform-accounting-block' in html and '1,000.00' in html
    assert ('Balance</span> %s' % _money_text(sm['remaining'])) in html


def test_cr2_reversed_dp_is_left_out_and_multiple_ors_are_listed(app, client, dbx, world, misc):
    set_rate(app, world, 'resident', 300)
    s = finalized_form(client, dbx, world)
    p1 = down_payment(s, world, 700)
    run(app, lambda: fin().reverse_payment(A(*ACCT), p1, 'wrong amount'))
    down_payment(s, world, 1000)
    enroll_and_assess(dbx, s, world['t1'])
    ors = [r['receipt_number'] for r in dbx.q("SELECT p.receipt_number FROM payments p JOIN down_payments d ON d.payment_id = p.id "
                                              "WHERE d.student_user_id=%s ORDER BY p.id", (s['student_user_id'],))]
    html = _print_page(client, s)
    assert ors[0] not in html and ors[1] in html
    blocks = run(app, lambda: fin().regform_accounting_block(s['student_user_id'], world['t1']))
    assert [d['receipt_number'] for d in blocks['down_payments']] == [ors[1]]
    assert blocks['balance'] == summ(app, s, world)['remaining']


def test_cr2_sa_and_garciano_voucher_balances_match_the_soa(app, client, dbx, world, misc):
    set_rate(app, world, 'resident', 300)
    sa = sid(dbx, finalized_form(client, dbx, world))
    login_as(client, 'accounting', name='Acct One')
    client.post(SA_URL, data={'student_id': sa['sid'], 'term_id': world['t1']})
    enroll_and_assess(dbx, sa, world['t1'])
    html = _print_page(client, sa)
    assert 'SA – no down payment required' in html
    assert ('Balance</span> %s' % _money_text(summ(app, sa, world)['remaining'])) in html
    g = finalized_form(client, dbx, world)
    down_payment(g, world, 500)
    enroll_and_assess(dbx, g, world['t1'])
    run(app, lambda: fin().apply_voucher(A(*CASH), g['applicant_id'], world['t1']))
    assert ('Balance</span> %s' % _money_text(summ(app, g, world)['remaining'])) in _print_page(client, g)


# =============================================================================== CR-3a
def test_cr3a_sa_misc_fees_waived_automatically_and_untag_reverses(app, client, dbx, world, misc):
    set_rate(app, world, 'resident', 300)
    s = sid(dbx, finalized_form(client, dbx, world))                                    # 8 units -> tuition 2,400
    login_as(client, 'accounting', name='Acct One')
    client.post(SA_URL, data={'student_id': s['sid'], 'term_id': world['t1']})
    enroll_and_assess(dbx, s, world['t1'])
    sm = summ(app, s, world)
    assert sm['tuition'] == D('2400.00') and sm['other_charges'] == D('3200.00')     # charges stay visible
    assert sm['waivers'] == D('3200.00') and sm['remaining'] == D('2400.00')          # only tuition is owed
    w = dbx.q("SELECT * FROM sa_fee_waivers WHERE student_user_id=%s", (s['student_user_id'],))
    assert len(w) == 1 and w[0]['status'] == 'active' and w[0]['source'] == 'auto'
    p = dbx.one("SELECT payment_method, remark FROM payments WHERE id=%s", (w[0]['payment_id'],))
    assert p == {'payment_method': 'Waiver', 'remark': 'SA - Misc Fee waived'}
    assert dbx.one("SELECT 1 x FROM finance_audit_log WHERE action='sa_misc_waiver' AND payment_id=%s", (w[0]['payment_id'],))
    assert not dbx.one("SELECT 1 x FROM payments p WHERE p.id=%s AND p.payment_method NOT IN ('Waiver')", (w[0]['payment_id'],))
    row = dbx.one("SELECT id FROM student_assistants WHERE student_user_id=%s", (s['student_user_id'],))
    client.post(SA_URL, data={'action': 'untag', 'sa_id': row['id'], 'reason': 'Contract ended'})
    assert summ(app, s, world)['remaining'] == D('5600.00')
    assert dbx.one("SELECT status FROM sa_fee_waivers WHERE id=%s", (w[0]['id'],))['status'] == 'reversed'
    assert dbx.one("SELECT 1 x FROM payment_reversals WHERE payment_id=%s", (w[0]['payment_id'],))
    assert dbx.one("SELECT 1 x FROM payments WHERE id=%s", (w[0]['payment_id'],))          # original row kept


def test_cr3a_existing_assessment_preview_then_accounting_apply_once(app, client, dbx, world, misc):
    set_rate(app, world, 'resident', 300)
    s = sid(dbx, finalized_form(client, dbx, world))
    enroll_and_assess(dbx, s, world['t1'])
    dbx.x("UPDATE enrollment_assessments SET generated_at='2020-01-01 00:00:00' WHERE student_user_id=%s",
          (s['student_user_id'],))                                                     # assessed before the deployment
    login_as(client, 'accounting', name='Acct One')
    client.post(SA_URL, data={'student_id': s['sid'], 'term_id': world['t1']})
    assert summ(app, s, world)['waivers'] == 0                                          # forward-only: nothing automatic
    page = client.get(EXISTING + '?term_id=%d' % world['t1']).get_data(as_text=True)
    assert 'data-sa-row="%d"' % s['student_user_id'] in page and '₱3,200.00' in page
    login_as(client, 'cashier')
    client.post(EXISTING + '/sa-apply', data={'term_id': world['t1'], 'student_user_id': s['student_user_id']})
    assert summ(app, s, world)['waivers'] == 0                                          # cashier refused
    login_as(client, 'accounting', name='Acct One')
    for _ in range(2):                                                                  # double click: once
        client.post(EXISTING + '/sa-apply', data={'term_id': world['t1'], 'student_user_id': s['student_user_id']})
    assert summ(app, s, world)['waivers'] == D('3200.00')
    assert dbx.one("SELECT COUNT(*) n FROM sa_fee_waivers WHERE student_user_id=%s", (s['student_user_id'],))['n'] == 1
    assert dbx.one("SELECT source FROM sa_fee_waivers WHERE student_user_id=%s", (s['student_user_id'],))['source'] == 'accounting_apply'


# =============================================================================== CR-3b
def _irregular(client, dbx, world, back_codes=('A 101',)):
    s = finalized_form(client, dbx, world, classification='Irregular')                 # A 101 (3) + A 102 (3) + PE 1 (2)
    for c in back_codes:
        dbx.x("UPDATE registration_form_subjects SET source='back_subject' WHERE registration_form_id=%s AND subject_code=%s",
              (s['form_id'], world['code'] + ' ' + c))
    return s


def test_cr3b_irregular_voucher_covers_normal_subjects_only(app, client, dbx, world, misc):
    set_rate(app, world, 'resident', 300)
    s = _irregular(client, dbx, world)
    enroll_and_assess(dbx, s, world['t1'])
    q = run(app, lambda: fin().voucher_quote(s['applicant_id'], term_obj(world)))
    assert q['ok'] and q['amount'] == D('1500.00') and q['coverage']['back_tuition'] == D('900.00')
    tok = new_token()
    for _ in range(2):                                                                  # double click on Return
        run(app, lambda: fin().apply_voucher(A(*CASH), s['applicant_id'], world['t1'], token=tok))
    assert dbx.one("SELECT COUNT(*) n FROM voucher_returns WHERE student_id=%s", (s['applicant_id'],))['n'] == 1
    sm = summ(app, s, world)
    assert sm['vouchers'] == D('1500.00') and sm['remaining'] == D('900.00') + D('3200.00')
    login_student(client, s['student_user_id'])
    page = client.get('/my-statement').get_data(as_text=True)
    if 'soa-summary' in page:
        assert 'data-soa="tuition-back"' in page and '₱900.00' in page


def test_cr3b_only_back_subjects_no_voucher_and_non_garciano_none(app, client, dbx, world, misc):
    set_rate(app, world, 'resident', 300)
    set_rate(app, world, 'non_resident', 400)
    s = _irregular(client, dbx, world, back_codes=('A 101', 'A 102', 'PE 1'))
    enroll_and_assess(dbx, s, world['t1'])
    q = run(app, lambda: fin().voucher_quote(s['applicant_id'], term_obj(world)))
    assert not q['ok'] and q['amount'] == 0 and 'back subject' in q['message']
    ng = finalized_form(client, dbx, world, garciano=False)
    enroll_and_assess(dbx, ng, world['t1'])
    q = run(app, lambda: fin().voucher_quote(ng['applicant_id'], term_obj(world)))
    assert not q['ok'] and 'Garciano' in q['message']


def test_cr3b_back_subject_added_after_the_voucher_stays_payable(app, client, dbx, world, misc):
    set_rate(app, world, 'resident', 300)
    s = finalized_form(client, dbx, world)
    enroll_and_assess(dbx, s, world['t1'])
    run(app, lambda: fin().apply_voucher(A(*CASH), s['applicant_id'], world['t1']))   # regular: full 2,400
    assert summ(app, s, world)['remaining'] == D('3200.00')
    # a back subject (3 units) joins the form afterwards and the term is re-assessed
    dbx.x("INSERT INTO registration_form_subjects (registration_form_id, curriculum_subject_id, subject_code, code_key, description, "
          "units, year_level, semester, source, added_by) SELECT registration_form_id, curriculum_subject_id, CONCAT(subject_code, 'X'), "
          "CONCAT(code_key, 'X'), description, 3, 1, 1, 'back_subject', 'test' FROM registration_form_subjects "
          "WHERE registration_form_id=%s LIMIT 1", (s['form_id'],))
    dbx.x("UPDATE registration_forms SET total_units=11 WHERE id=%s", (s['form_id'],))
    run(app, lambda: fin().regenerate(s['form_id'], A(*ACCT)))
    sm = summ(app, s, world)
    assert sm['tuition'] == D('3300.00') and sm['vouchers'] == D('2400.00') and sm['remaining'] == D('900.00') + D('3200.00')


def test_cr3b_returned_voucher_preview_and_accounting_adjustment(app, client, dbx, world, misc, setting):
    set_rate(app, world, 'resident', 300)
    s = _irregular(client, dbx, world)
    enroll_and_assess(dbx, s, world['t1'])
    setting('cr3b_irregular_voucher', '0')                                              # returned before the rule
    pid, amt, _ = run(app, lambda: fin().apply_voucher(A(*CASH), s['applicant_id'], world['t1']))
    assert amt == D('2400.00')
    setting('cr3b_irregular_voucher', '1')
    login_as(client, 'accounting', name='Acct One')
    page = client.get(EXISTING + '?term_id=%d' % world['t1']).get_data(as_text=True)
    assert 'data-voucher-row="%d"' % s['student_user_id'] in page and '₱900.00' in page
    assert dbx.one("SELECT amount_paid FROM payments WHERE id=%s", (pid,))['amount_paid'] == D('2400.00')   # unchanged
    client.post(EXISTING + '/voucher-adjust', data={'term_id': world['t1'], 'student_user_id': s['student_user_id'],
                                                    'reason': 'back subject not covered', 'token': new_token()})
    assert dbx.one("SELECT 1 x FROM payment_reversals WHERE payment_id=%s", (pid,))
    assert summ(app, s, world)['vouchers'] == D('1500.00')
    assert dbx.one("SELECT amount_paid FROM payments WHERE id=%s", (pid,))['amount_paid'] == D('2400.00')   # never edited


def test_cr3b_sa_plus_garciano_irregular(app, client, dbx, world, misc):
    set_rate(app, world, 'resident', 300)
    s = sid(dbx, _irregular(client, dbx, world))
    login_as(client, 'accounting', name='Acct One')
    client.post(SA_URL, data={'student_id': s['sid'], 'term_id': world['t1']})
    enroll_and_assess(dbx, s, world['t1'])
    run(app, lambda: fin().apply_voucher(A(*CASH), s['applicant_id'], world['t1']))
    sm = summ(app, s, world)
    assert sm['waivers'] == D('3200.00') and sm['vouchers'] == D('1500.00') and sm['remaining'] == D('900.00')


# =============================================================================== CR-4
def test_cr4_receipt_prints_in_cath_format_with_label_rule(app, client, dbx, world, misc):
    set_rate(app, world, 'resident', 300)
    set_rate(app, world, 'non_resident', 400)
    g = finalized_form(client, dbx, world)
    ng = finalized_form(client, dbx, world, garciano=False)
    pg, png = down_payment(g, world, 1000), down_payment(ng, world, 1000)
    login_as(client, 'cashier', name='Cash One')
    html = client.get('/cashier/print-receipt/%d' % pg).get_data(as_text=True)
    assert 'data-field="nature"' in html and 'MISC FEE' in html and 'One Thousand  Pesos Only' in html
    assert 'NICKY JANE A. SOLIS' in html and '@page { size: 96.5mm 218.7mm; margin: 0; }' in html     # = 3.8 x 8.611 in (2026-12-H CR-9)
    assert 'TUITION FEE' in client.get('/cashier/print-receipt/%d' % png).get_data(as_text=True)
    assert dbx.one("SELECT payment_method FROM payments WHERE id=%s", (pg,))['payment_method'] == 'Cash'   # ledger unchanged
    # reprint: same original data
    assert client.get('/cashier/print-receipt/%d' % pg).get_data(as_text=True).count('MISC FEE') == html.count('MISC FEE')
    assert client.get('/cashier/print-receipt/test').status_code == 200
    login_as(client, 'registrar')
    assert client.get('/cashier/print-receipt/%d' % pg).status_code in (302, 303)


def test_cr4_settings_roles(client, dbx, setting):
    login_as(client, 'cashier', name='Cash One')
    client.post('/cashier/receipt-settings', data={'receipt_offset_x_mm': '1.5', 'receipt_treasurer_name': 'HACKED'})
    from website import feature_flags  # noqa: F401
    assert dbx.one("SELECT setting_value v FROM system_settings WHERE setting_key='receipt_offset_x_mm'")['v'] == '1.5'
    assert not dbx.one("SELECT 1 x FROM system_settings WHERE setting_key='receipt_treasurer_name'")
    setting('receipt_offset_x_mm', '0')
    login_as(client, 'student')
    assert client.post('/cashier/receipt-settings', data={'receipt_offset_x_mm': '9'}).status_code in (302, 303)


# =============================================================================== delete fix
def test_delete_blocked_with_payments_archive_keeps_totals(app, client, dbx, world, misc):
    set_rate(app, world, 'resident', 300)
    s = sid(dbx, finalized_form(client, dbx, world))
    enroll_and_assess(dbx, s, world['t1'])
    t = dbx.one("SELECT id FROM assessments WHERE student_id=%s AND description LIKE 'Tuition%%'", (s['applicant_id'],))
    run(app, lambda: fin().record_payment(A(*CASH), s['applicant_id'], t['id'], '500', fin().today_ph().strftime('%Y-%m-%d'),
                                          'Cash', receipt_number='OR-' + _uniq('arc'), token=new_token()))
    before = run(app, lambda: fin().collection_totals())
    login_as(client, 'admin', name='Admin One')
    r = client.post(TOOLS + '/student/%d/delete' % s['applicant_id'],
                data={'confirm_text': s['sid'], 'reason': 'Duplicate account', 'confirm_money': '1'})
    assert 'cannot be deleted' in said(client, r)
    assert dbx.one("SELECT 1 x FROM payments WHERE student_id=%s", (s['applicant_id'],))
    r = client.post(TOOLS + '/student/%d/delete' % s['applicant_id'],
                data={'action': 'archive', 'confirm_text': s['sid'], 'reason': 'Duplicate account, payments kept'})
    assert dbx.one("SELECT 1 x FROM archived_students WHERE student_user_id=%s AND restored_at IS NULL", (s['student_user_id'],))
    assert run(app, lambda: fin().collection_totals()) == before
    assert dbx.one("SELECT 1 x FROM applicants WHERE applicant_id=%s", (s['applicant_id'],))
    assert s['sid'] not in client.get('/admin/applications/all').get_data(as_text=True)
    arch = dbx.one("SELECT id FROM archived_students WHERE student_user_id=%s", (s['student_user_id'],))
    client.post(TOOLS + '/archived-students', data={'archive_id': arch['id'], 'reason': 'archived by mistake'})
    assert dbx.one("SELECT restored_at FROM archived_students WHERE id=%s", (arch['id'],))['restored_at'] is not None


def test_delete_without_payments_still_works(client, dbx, world):
    s = sid(dbx, student_in(dbx, world))
    login_as(client, 'admin', name='Admin One')
    r = client.post(TOOLS + '/student/%d/delete' % s['applicant_id'], data={'confirm_text': s['sid'], 'reason': 'Test account removed'})
    assert not dbx.one("SELECT 1 x FROM applicants WHERE applicant_id=%s", (s['applicant_id'],))


# =============================================================================== BUG-E01: O.R. race
def test_bug_e01_same_or_by_two_cashiers_at_the_same_moment(app, client, dbx, world, misc):
    set_rate(app, world, 'resident', 300)
    a, b = finalized_form(client, dbx, world), finalized_form(client, dbx, world)
    for s in (a, b):
        enroll_and_assess(dbx, s, world['t1'])
    charge = {s['applicant_id']: dbx.one("SELECT id FROM assessments WHERE student_id=%s AND description LIKE 'Tuition%%'",
                                         (s['applicant_id'],))['id'] for s in (a, b)}
    receipt = 'OR-' + _uniq('race')
    gate, results = threading.Barrier(2), []

    def pay(s, who):
        tok = new_token()
        gate.wait()
        try:
            run(app, lambda: fin().record_payment(A(who, 'cashier'), s['applicant_id'], charge[s['applicant_id']], '100',
                                                  fin().today_ph().strftime('%Y-%m-%d'), 'Cash', receipt_number=receipt, token=tok))
            results.append('ok')
        except fin().FinanceError as e:
            results.append(str(e))
    threads = [threading.Thread(target=pay, args=(a, 'Cash One')), threading.Thread(target=pay, args=(b, 'Cash Two'))]
    for t in threads:
        t.start()
    for t in threads:
        t.join(30)
    assert results.count('ok') == 1, results
    assert dbx.one("SELECT COUNT(*) n FROM payments WHERE receipt_number=%s", (receipt,))['n'] == 1


def test_program_form_gives_the_program_a_code_for_the_faculty_system(client, dbx, world):
    login_as(client, 'admin')
    dbx.x("UPDATE programs SET program_code=NULL, program_name=NULL WHERE program_id=%s", (world['pid'],))
    client.post('/admin/program/form/%s' % world['pid'],
                data={'program_id': world['pid'], 'title': world['title'], 'description': 'x', 'max_units': ''})
    assert dbx.one("SELECT program_code c, program_name n FROM programs WHERE program_id=%s", (world['pid'],)) == {
        'c': world['pid'].upper(), 'n': world['title']}
    new = 'np' + world['pid'][-6:]
    try:
        client.post('/admin/program/form', data={'program_id': new.upper(), 'title': 'New Program', 'description': 'x',
                                                 'max_units': ''})
        assert dbx.one("SELECT program_code c, program_name n FROM programs WHERE program_id=%s", (new,)) == {
            'c': new.upper(), 'n': 'New Program'}
    finally:
        dbx.x("DELETE FROM programs WHERE program_id=%s", (new,))
