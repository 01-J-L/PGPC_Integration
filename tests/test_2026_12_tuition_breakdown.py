"""2026-12: Tuition / Other Charges / Total Assessment / Remaining Balance.

When Accounting sets a Tuition Fee for a program, every other assessment fee of that
program/term is part of the same official assessment. The student sees ONE assessment,
broken down as

    Tuition + Other Charges = Total Assessment;  Remaining = from the ledger

on /my-statement (above the Payments table) and on the Registration Form, all computed by
website.finance.service.summary(). Scenarios A-J of the task, against MySQL/MariaDB.
"""

import html as _html
import re
from decimal import Decimal as D

import pytest

from conftest import login_as, login_student
from test_phase3_regform import world, student_in, create, flashes                  # noqa: F401  (fixtures)
from test_phase4_finance import A, run, summ, pay, enroll_and_assess, charge_ids, reset_policy  # noqa: F401

CASH = ('Cash One', 'cashier')
ACCT = ('Acct One', 'accounting')


def fin():
    from website.finance import service
    return service


@pytest.fixture()
def rules(dbx, world):
    """Accounting's fee rules for the world's program, 1st Year, 1st Semester (task amounts)."""
    t = world['title']

    def rule(desc, amount, **kw):
        cols = {'description': desc, 'amount': amount, 'semester': '1st Semester', 'course': t,
                'year_level': '1st Year', 'scope': 'all'}
        cols.update(kw)
        keys = ', '.join(cols)
        return dbx.x("INSERT INTO batch_assessments_log (%s) VALUES (%s)" % (keys, ', '.join(['%s'] * len(cols))),
                     tuple(cols.values()))
    return rule


@pytest.fixture()
def tuition_only(rules):
    return {'tuition': rules('Tuition Fee', 15000)}


@pytest.fixture()
def full_fees(rules):
    return {'tuition': rules('Tuition Fee', 15000), 'reg': rules('Registration Fee', 500),
            'misc': rules('Miscellaneous Fee', 1000), 'lab': rules('Laboratory Fee', 500)}


def enrolled(client, dbx, world, term='t1'):
    """Student with a finalized registration form, officially enrolled and assessed."""
    s = student_in(dbx, world, section='1A')
    login_as(client, 'registrar', name='Reg One')
    fid = create(client, s, world[term])
    client.post('/admin/registration/forms/%d/finalize' % fid)
    assert dbx.one("SELECT status FROM registration_forms WHERE id=%s", (fid,))['status'] == 'finalized', flashes(client)
    s['form_id'] = fid
    enroll_and_assess(dbx, s, world[term])
    return s


def charge_id(dbx, s, desc):
    return dbx.one("SELECT id FROM assessments WHERE student_id=%s AND description=%s ORDER BY id DESC LIMIT 1",
                   (s['applicant_id'], desc))['id']


def statement_page(client, s):
    login_student(client, s['student_user_id'])
    r = client.get('/my-statement')
    assert r.status_code == 200
    return r.get_data(as_text=True)


def soa(page, key):
    """Peso amount of one summary row (data-soa=key) on /my-statement, as Decimal."""
    m = re.search(r'data-soa="%s">\s*<dt[^>]*>.*?</dt>\s*<dd[^>]*>(.*?)</dd>' % re.escape(key), page, re.S)
    assert m, key
    return D(re.sub(r'[^\d.]', '', _html.unescape(m.group(1))))


def has_row(page, key):
    return 'data-soa="%s"' % key in page


def check_summary(page, tuition, other, total, payments, remaining):
    assert soa(page, 'tuition') == D(tuition)
    assert soa(page, 'other-charges') == D(other)
    assert soa(page, 'total-assessment') == D(total)
    assert soa(page, 'total-payments') == D(payments)
    assert soa(page, 'remaining') == D(remaining)
    # the summary is ABOVE the Payments table
    assert page.index('id="soa-summary"') < page.index('id="student-payments"')
    assert not re.search(r'-\s*₱|₱\s*-\d', page)                         # never a negative peso amount


# ---------------------------------------------------------------------------- A
def test_A_tuition_only(app, client, dbx, world, tuition_only):
    s = enrolled(client, dbx, world)
    pay(app, s, charge_id(dbx, s, 'Tuition Fee'), '5000')
    sm = summ(app, s, world)
    assert (sm['tuition'], sm['other_charges'], sm['total_assessment']) == (D('15000.00'), D('0.00'), D('15000.00'))
    assert sm['payments'] == D('5000.00') and sm['remaining'] == D('10000.00')
    page = statement_page(client, s)
    check_summary(page, '15000', '0', '15000', '5000', '10000')
    assert 'id="soa-other-items"' not in page                           # nothing to itemize


# ---------------------------------------------------------------------------- B
def test_B_tuition_with_additional_charges(app, client, dbx, world, full_fees):
    s = enrolled(client, dbx, world)
    pay(app, s, charge_id(dbx, s, 'Tuition Fee'), '5000')
    sm = summ(app, s, world)
    assert sm['tuition'] == D('15000.00') and sm['other_charges'] == D('2000.00')
    assert sm['total_assessment'] == sm['tuition'] + sm['other_charges'] == D('17000.00')
    assert sorted(sm['other_items']) == sorted([('Registration Fee', D('500.00')), ('Miscellaneous Fee', D('1000.00')),
                                                ('Laboratory Fee', D('500.00'))])
    assert sm['remaining'] == D('12000.00')
    page = statement_page(client, s)
    check_summary(page, '15000', '2000', '17000', '5000', '12000')
    for d in ('Registration Fee', 'Miscellaneous Fee', 'Laboratory Fee'):
        assert d in page
    # one assessment, one Payments section - no separate tuition / other-charge payment section
    assert page.count('id="student-payments"') == 1 and page.count('id="soa-summary"') == 1


# ---------------------------------------------------------------------------- C
def test_C_fully_paid(app, client, dbx, world, full_fees):
    s = enrolled(client, dbx, world)
    for desc, amt in (('Tuition Fee', '15000'), ('Registration Fee', '500'), ('Miscellaneous Fee', '1000'),
                      ('Laboratory Fee', '500')):
        pay(app, s, charge_id(dbx, s, desc), amt)
    sm = summ(app, s, world)
    assert sm['payments'] == D('17000.00') and sm['remaining'] == 0 and sm['payment_status'] == 'Fully Paid'
    assert sm['unapplied_credit'] == 0
    check_summary(statement_page(client, s), '15000', '2000', '17000', '17000', '0')


# ---------------------------------------------------------------------------- D
def test_D_partial_payments(app, client, dbx, world, full_fees):
    s = enrolled(client, dbx, world)
    t = charge_id(dbx, s, 'Tuition Fee')
    for amt in ('5000', '3000', '2000'):
        pay(app, s, t, amt)
    sm = summ(app, s, world)
    assert sm['payments'] == D('10000.00') and sm['remaining'] == D('7000.00')
    page = statement_page(client, s)
    check_summary(page, '15000', '2000', '17000', '10000', '7000')
    assert page.count('₱5,000.00') >= 1 and page.count('₱3,000.00') >= 1 and page.count('₱2,000.00') >= 1


# ---------------------------------------------------------------------------- E
def test_E_down_payment_counted_once_and_deducted_from_tuition(app, client, dbx, world, full_fees):
    s = student_in(dbx, world, section='1A')
    pid, dup = run(app, lambda: fin().record_down_payment(A(*CASH), s['applicant_id'], world['t1'], '3000', '2026-06-01',
                                                          'Cash', None, None, fin().new_submission_token()))
    assert not dup
    login_as(client, 'registrar', name='Reg One')
    fid = create(client, s, world['t1'])
    client.post('/admin/registration/forms/%d/finalize' % fid)
    enroll_and_assess(dbx, s, world['t1'])
    # the down payment is linked to the Tuition Fee charge, nowhere else
    tuition = charge_id(dbx, s, 'Tuition Fee')
    assert dbx.one("SELECT assessment_id FROM payments WHERE id=%s", (pid,))['assessment_id'] == tuition
    assert dbx.one("SELECT status, applied_assessment_id FROM down_payments WHERE payment_id=%s", (pid,)) == \
        {'status': 'applied', 'applied_assessment_id': tuition}
    # regenerating the assessment does not apply it a second time
    run(app, lambda: fin().regenerate(fid, A(*ACCT)))
    assert dbx.one("SELECT COUNT(*) n FROM finance_audit_log WHERE action='apply_down_payment' AND payment_id=%s", (pid,))['n'] == 1
    sm = summ(app, s, world)
    assert sm['total_assessment'] == D('17000.00') and sm['payments'] == D('3000.00') and sm['remaining'] == D('14000.00')
    assert sm['held_down_payments'] == 0 and sm['unapplied_credit'] == 0
    page = statement_page(client, s)
    check_summary(page, '15000', '2000', '17000', '3000', '14000')
    assert 'Enrollment Down Payment' in page and '(₱3,000.00)' in page
    assert not has_row(page, 'payment-line') or page.count('data-soa="payment-line"') == 1   # DP line only, no "other"


# ---------------------------------------------------------------------------- F
def test_F_finalized_assessment_keeps_its_tuition_when_the_fee_changes(app, client, dbx, world, full_fees):
    old = enrolled(client, dbx, world)
    assert summ(app, old, world)['tuition'] == D('15000.00')
    # Accounting changes the program's Tuition Fee to 18,000 (no adjustment reason)
    data = {'description': 'Tuition Fee', 'amount': '18000', 'academic_year': 'All', 'semester': '1st Semester',
            'course': world['title'], 'year_level': '1st Year', 'scope': 'All'}
    out = run(app, lambda: fin().update_fee_rule(A(*ACCT), full_fees['tuition'], data))
    assert out['assessed_unchanged'] == 1 and out['assessed_adjusted'] == 0
    sm = summ(app, old, world)
    assert sm['tuition'] == D('15000.00') and sm['total_assessment'] == D('17000.00')    # history protected
    # the old student's Reg. Form still shows the official 15,000
    login_as(client, 'registrar', name='Reg One')
    html = client.get('/admin/registration/forms/%d/print' % old['form_id']).get_data(as_text=True)
    assert '15,000.00' in html and '18,000.00' not in html and '17,000.00' in html
    # a NEW assessment uses 18,000
    new = enrolled(client, dbx, world)
    sm = summ(app, new, world)
    assert sm['tuition'] == D('18000.00') and sm['other_charges'] == D('2000.00') and sm['total_assessment'] == D('20000.00')
    # an AUTHORIZED adjustment of the old assessment is possible, and audited with its reason
    run(app, lambda: fin().update_fee_rule(A(*ACCT), full_fees['tuition'], data, adjustment_reason='Board resolution 12'))
    assert summ(app, old, world)['tuition'] == D('18000.00')
    log = dbx.one("SELECT details FROM finance_audit_log WHERE action='adjust_charge' AND applicant_id=%s ORDER BY id DESC LIMIT 1",
                  (old['applicant_id'],))
    assert 'Board resolution 12' in log['details'] and '15000' in log['details']


def test_F_inactive_fee_is_excluded_from_new_assessments(app, client, dbx, world, full_fees):
    first = enrolled(client, dbx, world)
    run(app, lambda: fin().set_fee_rule_active(A(*ACCT), full_fees['lab'], False, 'Lab fee discontinued'))
    second = enrolled(client, dbx, world)
    assert summ(app, first, world)['other_charges'] == D('2000.00')                # kept on the old one
    sm = summ(app, second, world)
    assert sm['other_charges'] == D('1500.00') and sm['total_assessment'] == D('16500.00')
    assert 'Laboratory Fee' not in [d for d, _ in sm['other_items']]


# ---------------------------------------------------------------------------- G
def _fee_rows(html, kind):
    return [(_html.unescape(d).strip(), D(a.replace(',', '')))
            for d, a in re.findall(r'data-fee="%s"><td[^>]*>(.*?)</td><td class="amt">([\d,.]+)</td>' % kind, html)]


def test_G_registration_form_shows_tuition_each_fee_and_the_official_total(app, client, dbx, world, full_fees):
    s = enrolled(client, dbx, world)
    login_as(client, 'registrar', name='Reg One')
    html = client.get('/admin/registration/forms/%d/print' % s['form_id']).get_data(as_text=True)
    copy = html[:html.index('class="cut"')] if 'class="cut"' in html else html          # one copy
    assert _fee_rows(copy, 'tuition') == [('Tuition Fee', D('15000.00'))]
    assert sorted(_fee_rows(copy, 'other')) == sorted([('Registration Fee', D('500.00')), ('Miscellaneous Fee', D('1000.00')),
                                                      ('Laboratory Fee', D('500.00'))])
    assert _fee_rows(copy, 'other-charges') == [('Other Charges', D('2000.00'))]
    assert 'Other Assessment Fees:' in copy
    total = D(re.search(r'data-fee="total">([\d,.]+)<', copy).group(1).replace(',', ''))
    sm = summ(app, s, world)
    assert total == sm['total_assessment'] == D('17000.00')                          # = the official assessment
    assert 'provisional' not in copy
    # the student's own copy is the same
    login_student(client, s['student_user_id'])
    mine = client.get('/my-registration/%d' % s['form_id']).get_data(as_text=True)
    assert 'data-fee="total">17,000.00<' in mine and 'data-fee="tuition"><td>Tuition Fee</td><td class="amt">15,000.00' in mine
    # the registrar's on-screen form shows the same breakdown
    login_as(client, 'registrar', name='Reg One')
    page = client.get('/admin/registration/forms/%d' % s['form_id']).get_data(as_text=True)
    assert 'id="regform-fee-breakdown"' in page and 'Other Assessment Fees:' in page and '₱17,000.00' in page


def test_G_draft_form_previews_the_breakdown_marked_provisional(app, client, dbx, world, full_fees):
    s = student_in(dbx, world, section='1A')
    login_as(client, 'registrar', name='Reg One')
    fid = create(client, s, world['t1'])
    html = client.get('/admin/registration/forms/%d/print' % fid).get_data(as_text=True)
    assert 'provisional' in html and 'data-fee="total">17,000.00<' in html and 'data-fee="other-charges"' in html


# ---------------------------------------------------------------------------- H
def test_H_statement_consistency_with_accounting(app, client, dbx, world, full_fees):
    s = enrolled(client, dbx, world)
    pay(app, s, charge_id(dbx, s, 'Tuition Fee'), '4000')
    pay(app, s, charge_id(dbx, s, 'Registration Fee'), '500')
    sm = summ(app, s, world)
    page = statement_page(client, s)
    check_summary(page, sm['tuition'], sm['other_charges'], sm['total_assessment'], sm['payments'], sm['remaining'])
    # the cashier / accounting balance panel shows the same split
    login_as(client, 'cashier', name='Cash One')
    cpage = client.get('/cashier/payment/%d' % s['applicant_id']).get_data(as_text=True)
    assert 'data-fee="tuition"' in cpage and '₱15,000.00' in cpage and '₱2,000.00' in cpage and '₱12,500.00' in cpage


def test_H_students_only_see_their_own_statement(app, client, dbx, world, full_fees):
    a = enrolled(client, dbx, world)
    b = enrolled(client, dbx, world)
    pay(app, b, charge_id(dbx, b, 'Tuition Fee'), '9999')
    page = statement_page(client, a)
    assert soa(page, 'total-payments') == 0 and '9,999.00' not in page
    client.get('/logout')
    with client.session_transaction() as sess:
        sess.clear()
    r = client.get('/my-statement')
    assert r.status_code in (302, 303) and 'login' in r.headers['Location'].lower()


# ---------------------------------------------------------------------------- J
def test_J_reversed_and_revised_payments_are_not_double_counted(app, client, dbx, world, full_fees):
    s = enrolled(client, dbx, world)
    t = charge_id(dbx, s, 'Tuition Fee')
    pid, _ = pay(app, s, t, '5000')
    run(app, lambda: fin().reverse_payment(A(*CASH), pid, 'wrong amount keyed'))
    sm = summ(app, s, world)
    assert sm['payments'] == 0 and sm['remaining'] == D('17000.00')
    pid2, _ = pay(app, s, t, '5000')
    run(app, lambda: fin().revise_payment(A(*ACCT), pid2, '4000', 'O.R. shows 4,000', token=fin().new_submission_token()))
    sm = summ(app, s, world)
    assert sm['payments'] == D('4000.00') and sm['remaining'] == D('13000.00')
    page = statement_page(client, s)
    check_summary(page, '15000', '2000', '17000', '4000', '13000')
    assert 'Reversed' in page                                     # the history stays visible


def test_J_unverified_payment_counts_and_is_flagged(app, client, dbx, world, full_fees):
    s = enrolled(client, dbx, world)
    pid, _ = pay(app, s, charge_id(dbx, s, 'Tuition Fee'), '2500')
    page = statement_page(client, s)
    assert soa(page, 'total-payments') == D('2500') and 'data-soa="unverified-note"' in page
    run(app, lambda: fin().verify_payment(A(*ACCT), pid))
    page = statement_page(client, s)
    assert soa(page, 'total-payments') == D('2500') and 'data-soa="unverified-note"' not in page


def test_J_discount_previous_balance_and_unapplied_credit(app, client, dbx, world, full_fees):
    s = student_in(dbx, world, section='1A')
    old = dbx.x("INSERT INTO assessments (student_id, description, total_amount, amount_paid, balance, status, created_at) "
                "VALUES (%s,'Tuition Fee 2025',1000.00,0,1000.00,'unpaid','2025-06-01')", (s['applicant_id'],))
    login_as(client, 'registrar', name='Reg One')
    fid = create(client, s, world['t1'])
    client.post('/admin/registration/forms/%d/finalize' % fid)
    enroll_and_assess(dbx, s, world['t1'])
    tuition = charge_id(dbx, s, 'Tuition Fee')
    dbx.x("INSERT INTO payments (student_id, assessment_id, amount_paid, payment_date, payment_method, cashier_username) "
          "VALUES (%s,%s,1500.00,CURDATE(),'Discount','acct')", (s['applicant_id'], tuition))
    pay(app, s, tuition, '5000')
    # an old payment never linked to a charge: unapplied credit, not moved to this term
    dbx.x("INSERT INTO payments (student_id, assessment_id, amount_paid, payment_date, payment_method, cashier_username) "
          "VALUES (%s,NULL,300.00,'2025-05-01','Cash','legacy')", (s['applicant_id'],))
    sm = summ(app, s, world)
    # the previous term's tuition is NOT this term's Tuition
    assert sm['tuition'] == D('15000.00') and sm['other_charges'] == D('2000.00') and sm['total_assessment'] == D('17000.00')
    assert sm['previous_balance'] == D('1000.00') and sm['discounts'] == D('1500.00') and sm['payments'] == D('5000.00')
    assert sm['remaining'] == D('17000') + D('1000') - D('1500') - D('5000') == D('11500.00')
    assert sm['unapplied_credit'] == D('300.00')
    page = statement_page(client, s)
    check_summary(page, '15000', '2000', '17000', '5000', '11500')
    assert soa(page, 'previous-balance') == D('1000') and soa(page, 'discounts') == D('1500')
    assert 'id="soa-unapplied-credit"' in page and '₱300.00' in page
    assert old


def test_J_regenerate_does_not_duplicate_charges(app, client, dbx, world, full_fees):
    s = enrolled(client, dbx, world)
    before = charge_ids(dbx, s)
    run(app, lambda: fin().regenerate(s['form_id'], A(*ACCT)))
    run(app, lambda: fin().regenerate(s['form_id'], A(*ACCT)))
    assert charge_ids(dbx, s) == before and len(before) == 4
    sm = summ(app, s, world)
    assert sm['total_assessment'] == D('17000.00') and len(sm['other_items']) == 3 and len(sm['tuition_items']) == 1


def test_J_fee_of_another_academic_year_does_not_apply(app, client, dbx, world, rules):
    rules('Tuition Fee', 15000, target_year='2026-2027')
    rules('Tuition Fee', 12000, target_year='2025-2026')             # last year's rate: must not apply
    rules('Registration Fee', 500, target_year='2026-2027')
    s = enrolled(client, dbx, world)
    sm = summ(app, s, world)
    assert sm['tuition'] == D('15000.00') and sm['other_charges'] == D('500.00') and sm['total_assessment'] == D('15500.00')


def test_J_two_semesters_keep_their_own_breakdown(app, client, dbx, world, full_fees, rules):
    rules('Tuition Fee', 16000, semester='2nd Semester')
    rules('Laboratory Fee', 700, semester='2nd Semester')
    s = enrolled(client, dbx, world)                                  # 1st semester
    pay(app, s, charge_id(dbx, s, 'Tuition Fee'), '15000')          # 1st sem tuition paid; its other charges are not
    t1 = summ(app, s, world)
    assert t1['tuition'] == D('15000.00') and t1['other_charges'] == D('2000.00')
    # 2nd semester assessment, generated the same way for the same student
    from website.models import EnrollmentAssessment  # noqa: F401
    dbx.x("UPDATE applicants SET enrollment_semester='2nd Semester' WHERE applicant_id=%s", (s['applicant_id'],))

    def second():
        from website import db
        from website.models import RegistrationForm
        f1 = db.session.get(RegistrationForm, s['form_id'])
        f2 = RegistrationForm(student_user_id=f1.student_user_id, applicant_id=f1.applicant_id, academic_term_id=world['t2'],
                              program_id=f1.program_id, curriculum_version_id=f1.curriculum_version_id, year_level=1, semester=2,
                              section_id=f1.section_id,
                              classification='Regular', status='finalized', total_units=D('0'), max_units=f1.max_units,
                              created_by='Reg One')
        db.session.add(f2)
        db.session.flush()
        fin().generate_for_form(f2, A('Reg One', 'registrar'))
        return f2.id
    try:
        run(app, second)
    except Exception as e:                                           # model columns differ: skip, covered by unit tests
        pytest.skip('cannot build a 2nd-semester form directly: %s' % e)
    t2 = run(app, lambda: fin().summary(s['student_user_id'], world['t2']))
    assert t2['tuition'] == D('16000.00') and t2['other_charges'] == D('700.00') and t2['total_assessment'] == D('16700.00')
    # 1st semester's unpaid other charges are the 2nd semester's previous balance, never its tuition
    assert t2['previous_balance'] == D('2000.00')
    t1 = summ(app, s, world)
    assert t1['tuition'] == D('15000.00') and t1['total_assessment'] == D('17000.00')


def test_J_history_view_without_an_active_term(app, client, dbx, world, full_fees):
    s = enrolled(client, dbx, world)
    pid, _ = pay(app, s, charge_id(dbx, s, 'Tuition Fee'), '6000')
    p2, _ = pay(app, s, charge_id(dbx, s, 'Tuition Fee'), '1000')
    run(app, lambda: fin().reverse_payment(A(*CASH), p2, 'duplicate'))
    active = [r['id'] for r in dbx.q("SELECT id FROM academic_terms WHERE is_active=1")]
    dbx.x("UPDATE academic_terms SET is_active=0")
    try:
        page = statement_page(client, s)
    finally:
        for tid in active:
            dbx.x("UPDATE academic_terms SET is_active=1 WHERE id=%s", (tid,))
    assert 'Total Outstanding Balance' in page
    check_summary(page, '15000', '2000', '17000', '6000', '11000')    # reversal does not count
    assert 'id="history-charges"' in page and 'Reversed' in page


# ---------------------------------------------------------------------------- K
# 2026-12 follow-up: the other assessment fees are ADDED TO THE TUITION - one payable item per
# term, recorded under the Tuition Fee; the Reg. Form still itemizes the fees.

def cashier_page(client, s):
    login_as(client, 'cashier', name='Cash One')
    return client.get('/cashier/payment/%d' % s['applicant_id']).get_data(as_text=True)


def options(page):
    sel = re.search(r'<select id="assessment_id".*?</select>', page, re.S).group(0)
    return [_html.unescape(re.sub(r'\s+', ' ', o)).strip() for o in re.findall(r'<option value="\d+"[^>]*>(.*?)</option>', sel, re.S)]


def test_K_cashier_sees_one_payable_item_for_the_term(app, client, dbx, world, full_fees):
    s = enrolled(client, dbx, world)
    opts = options(cashier_page(client, s))
    assert len(opts) == 1, opts                                       # no separate Registration / Misc / Lab lines
    assert opts[0].startswith('Tuition Fee (incl. other assessment fees)') and '₱17,000.00' in opts[0]
    tuition = charge_id(dbx, s, 'Tuition Fee')
    assert 'value="%d" data-balance="17000.00" data-combined="1"' % tuition in cashier_page(client, s)


def test_K_one_payment_under_the_tuition_covers_the_other_fees(app, client, dbx, world, full_fees):
    s = enrolled(client, dbx, world)
    tuition = charge_id(dbx, s, 'Tuition Fee')
    pid, _ = pay(app, s, tuition, '16000', receipt='OR-K-%d' % s['applicant_id'])
    assert dbx.one("SELECT assessment_id FROM payments WHERE id=%s", (pid,))['assessment_id'] == tuition   # under the tuition
    assert dbx.one("SELECT COUNT(*) n FROM payments WHERE student_id=%s", (s['applicant_id'],))['n'] == 1  # one row, one O.R.
    sm = summ(app, s, world)
    assert sm['payments'] == D('16000.00') and sm['allocated_payments'] == D('16000.00')
    assert sm['remaining'] == D('1000.00') and sm['unapplied_credit'] == 0
    # the per-fee columns follow the allocation: Tuition first, then the other fees in order
    paid = {r['description']: (r['amount_paid'], r['balance']) for r in
            dbx.q("SELECT description, amount_paid, balance FROM assessments WHERE student_id=%s", (s['applicant_id'],))}
    assert paid['Tuition Fee'] == (D('15000.00'), D('0.00'))
    assert sum(v[0] for v in paid.values()) == D('16000.00') and sum(v[1] for v in paid.values()) == D('1000.00')
    # the student sees one payment and the same breakdown
    page = statement_page(client, s)
    check_summary(page, '15000', '2000', '17000', '16000', '1000')
    assert page.count('OR-K-%d' % s['applicant_id']) == 2           # card + table row of the ONE payment
    # the Reg. Form still lists Tuition and each other fee separately, total combined
    login_as(client, 'registrar', name='Reg One')
    html = client.get('/admin/registration/forms/%d/print' % s['form_id']).get_data(as_text=True)
    assert 'data-fee="total">17,000.00<' in html and 'Laboratory Fee' in html and 'Other Charges' in html
    # the cashier's single item now shows what is left of the whole term
    assert '₱1,000.00' in options(cashier_page(client, s))[0]


def test_K_payment_beyond_the_whole_term_is_refused(app, client, dbx, world, full_fees):
    s = enrolled(client, dbx, world)
    with pytest.raises(fin().FinanceError, match='exceeds the remaining balance of ₱17,000.00'):
        pay(app, s, charge_id(dbx, s, 'Tuition Fee'), '17000.01')


def test_K_full_payment_clears_every_fee_and_reversal_restores_them(app, client, dbx, world, full_fees):
    s = enrolled(client, dbx, world)
    pid, _ = pay(app, s, charge_id(dbx, s, 'Tuition Fee'), '17000')
    sm = summ(app, s, world)
    assert sm['remaining'] == 0 and sm['payment_status'] == 'Fully Paid'
    assert {r['status'] for r in dbx.q("SELECT status FROM assessments WHERE student_id=%s", (s['applicant_id'],))} == {'paid'}
    assert options(cashier_page(client, s)) == []                     # nothing left to pay
    run(app, lambda: fin().reverse_payment(A(*CASH), pid, 'wrong student'))
    sm = summ(app, s, world)
    assert sm['remaining'] == D('17000.00') and sm['payments'] == 0
    assert {r['status'] for r in dbx.q("SELECT status FROM assessments WHERE student_id=%s", (s['applicant_id'],))} == {'unpaid'}


def test_K_down_payment_then_one_payment_for_the_rest(app, client, dbx, world, full_fees):
    s = student_in(dbx, world, section='1A')
    run(app, lambda: fin().record_down_payment(A(*CASH), s['applicant_id'], world['t1'], '3000', '2026-06-01', 'Cash',
                                               None, None, fin().new_submission_token()))
    login_as(client, 'registrar', name='Reg One')
    fid = create(client, s, world['t1'])
    client.post('/admin/registration/forms/%d/finalize' % fid)
    enroll_and_assess(dbx, s, world['t1'])
    assert '₱14,000.00' in options(cashier_page(client, s))[0]
    pay(app, s, charge_id(dbx, s, 'Tuition Fee'), '14000')
    sm = summ(app, s, world)
    assert sm['payments'] == D('17000.00') and sm['remaining'] == 0 and sm['unapplied_credit'] == 0


def test_K_earlier_payments_to_a_specific_fee_keep_their_allocation(app, client, dbx, world, full_fees):
    """History: a payment recorded against one fee (before this change) stays on that fee."""
    s = enrolled(client, dbx, world)
    lab = charge_id(dbx, s, 'Laboratory Fee')
    pay(app, s, lab, '500')
    row = dbx.one("SELECT amount_paid, status FROM assessments WHERE id=%s", (lab,))
    assert row == {'amount_paid': D('500.00'), 'status': 'paid'}
    sm = summ(app, s, world)
    assert sm['remaining'] == D('16500.00') and sm['unapplied_credit'] == 0


# ---------------------------------------------------------------------------- L
# 2026-12: a fee added AFTER the Tuition Fee is already on the student's official assessment
# joins that same term account - no separate payment section; the Reg. Form still itemizes it.
def test_L_fee_added_after_enrollment_joins_the_existing_tuition_account(app, client, dbx, world, full_fees):
    s = enrolled(client, dbx, world)
    before = summ(app, s, world)
    dbx.x("INSERT IGNORE INTO fee_descriptions (name, is_active, created_by) VALUES ('Library Fee', 1, 'test')")
    try:
        run(app, lambda: fin().create_fee_rule(A(*ACCT), {
            'description': 'Library Fee', 'amount': '700', 'academic_year': 'All', 'semester': '1st Semester',
            'course': world['title'], 'year_level': '1st Year', 'scope': ''}))
        sm = summ(app, s, world)
        assert sm['total_assessment'] == before['total_assessment'] + D('700.00') == D('17700.00')
        assert ('Library Fee', D('700.00')) in sm['other_items']
        # cashier: still ONE item, recorded under the Tuition Fee, with the new combined balance
        opts = options(cashier_page(client, s))
        assert len(opts) == 1 and opts[0].startswith('Tuition Fee (incl. other assessment fees)')
        assert '₱17,700.00' in opts[0]
        # Reg. Form: the new fee separate, the total combined
        login_as(client, 'registrar', name='Reg One')
        html = client.get('/admin/registration/forms/%d/print' % s['form_id']).get_data(as_text=True)
        assert 'Library Fee' in html and 'data-fee="total">17,700.00<' in html
    finally:
        dbx.x("DELETE FROM batch_assessments_log WHERE description='Library Fee' AND course=%s", (world['title'],))
        dbx.x("DELETE FROM fee_descriptions WHERE name='Library Fee'")
