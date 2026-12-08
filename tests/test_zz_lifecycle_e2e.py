"""End-to-end enrollment + accounting + cashier lifecycle across three terms (2026-12 QA).

Drives the REAL routes (student portal, cashier, accounting, registrar check-in, term
management) in the order the school uses them:

    T1  2026-2027 1st Semester   new student Ana (freshman) + existing student Ben (2nd Year,
                                 carries a ₱1,000 unpaid balance from 2025-2026)
    T2  2026-2027 2nd Semester   registrar opens the term -> both re-enroll; new transferee Carla
    T3  2027-2028 1st Semester   new academic year, Accounting raises the fees -> both re-enroll
                                 and advance a year level; new freshman Dan

At every term: Accounting fee rules -> down payment at the cashier -> Accounting verifies ->
registration form finalized -> documents approved -> check-in (official assessment) ->
cashier collects against ONE combined item -> RegForm / Statement / Accounting agree.
After each rollover the earlier terms' assessments, payments and receipts must be unchanged.

The file is named test_zz_* so it runs last: opening a term moves every Enrolled student of
the shared test database to 'Eligible for Enrollment'. The active term is restored afterwards.
"""

import datetime
import html as _html
import re
from decimal import Decimal as D

import pytest

from conftest import DB, login_as, login_student, make_student as _make_student, _uniq, _app

TODAY = datetime.date.today().isoformat()
CASH = 'Cash Lifecycle'
ACCT = 'Acct Lifecycle'
ACCT2 = 'Acct Verifier'

CURRICULUM = [  # code, units, year, sem
    ('A 101', 3, 1, 1), ('A 102', 3, 1, 1),
    ('A 103', 3, 1, 2), ('A 104', 3, 1, 2),
    ('B 201', 3, 2, 1), ('B 202', 3, 2, 1),
    ('B 203', 3, 2, 2), ('B 204', 3, 2, 2),
    ('C 301', 3, 3, 1), ('C 302', 3, 3, 1),
]

# 2026-12-C (CR-1/CR-2): Tuition = units on the Reg Form x Accounting's rate per unit (Tuition per
# Unit), no longer a fee rule. Every term of this curriculum is 6 units (2 subjects x 3), so the
# tuition is 6 x the academic year's rate: 2026-2027 P1,250/unit = P7,500; 2027-2028 P1,400 = P8,400
# (the 2027-2028 rate goes up). The other fees stay fee rules.
RATES = {'2026-2027': 1250, '2027-2028': 1400}
UNITS = 6
# Accounting's fee rules: (academic year, semester, year level) -> [(description, amount)]
FEES = {
    ('2026-2027', '1st Semester', '1st Year'): [('Tuition Fee', 7500), ('Registration Fee', 500),
                                                ('Miscellaneous Fee', 1000), ('Laboratory Fee', 500)],
    ('2026-2027', '1st Semester', '2nd Year'): [('Tuition Fee', 7500), ('Registration Fee', 500),
                                                ('Miscellaneous Fee', 1200)],
    ('2026-2027', '2nd Semester', '1st Year'): [('Tuition Fee', 7500), ('Miscellaneous Fee', 1000),
                                                ('Laboratory Fee', 500)],
    ('2026-2027', '2nd Semester', '2nd Year'): [('Tuition Fee', 7500), ('Miscellaneous Fee', 1200)],
    # new academic year: fees go up
    ('2027-2028', '1st Semester', '1st Year'): [('Tuition Fee', 8400), ('Registration Fee', 600),
                                                ('Miscellaneous Fee', 1100)],
    ('2027-2028', '1st Semester', '2nd Year'): [('Tuition Fee', 8400), ('Registration Fee', 600),
                                                ('Miscellaneous Fee', 1100), ('Laboratory Fee', 700)],
    ('2027-2028', '1st Semester', '3rd Year'): [('Tuition Fee', 8400), ('Miscellaneous Fee', 1100)],
}
assert all(dict(v)['Tuition Fee'] == UNITS * RATES[k[0]] for k, v in FEES.items())


def add_rates(client, ay):
    """Accounting sets the tuition per unit of an academic year (both residencies, all programs)."""
    for res in ('resident', 'non_resident'):
        client.post('/accounting/enrollment-finance/tuition-per-unit/add', data={
            'residency': res, 'rate_per_unit': str(RATES[ay]), 'academic_year': ay, 'semester': 'All',
            'program_id': S['pid']})
        assert 'saved' in flashes(client), (ay, res)


def total(key):
    return D(sum(a for _, a in FEES[key]))


def tuition(key):
    return D(dict(FEES[key])['Tuition Fee'])


S = {}          # state shared by the ordered steps of this module
KEEP_TUITION_RATES = True       # the rates of test_01 / test_13 serve every later step (removed at the end)


def make_student(db, program, **kwargs):
    """Every student of this module gets the module curriculum explicitly (2026-12: the
    program default is no longer assigned automatically)."""
    st = _make_student(db, program, **kwargs)
    if S.get('version'):
        db.x("INSERT INTO student_curricula (student_user_id, curriculum_version_id, assigned_by, assigned_at) "
             "SELECT %s, %s, 'test fixture', NOW() FROM DUAL "
             "WHERE NOT EXISTS (SELECT 1 FROM student_curricula WHERE student_user_id=%s AND ended_at IS NULL)",
             (st['student_user_id'], S['version'], st['student_user_id']))
    return st


# ----------------------------------------------------------------------------- helpers
def flashes(client):
    with client.session_transaction() as s:
        return ' '.join(m for _, m in s.get('_flashes', []))


def as_role(client, role, name):
    login_as(client, role, name=name)


def token():
    import secrets
    return secrets.token_hex(16)


def run(fn):
    with _app.app_context():
        from website import db
        try:
            out = fn()
            db.session.commit()
            return out
        finally:
            db.session.remove()


def summary(st, term_key):
    from website.finance import service
    return run(lambda: service.summary(st['student_user_id'], S['terms'][term_key]))


def peso_values(text):
    return [D(v.replace(',', '')) for v in re.findall(r'₱\s*([\d,]+\.\d\d)', _html.unescape(text))]


def cashier_options(client, st):
    as_role(client, 'cashier', CASH)
    page = client.get('/cashier/payment/%d' % st['applicant_id']).get_data(as_text=True)
    m = re.search(r'<select id="assessment_id".*?</select>', page, re.S)
    if not m:
        return page, []
    opts = [(int(v), _html.unescape(re.sub(r'\s+', ' ', re.sub(r'<[^>]+>', '', o))).strip())
            for v, o in re.findall(r'<option value="(\d+)"[^>]*>(.*?)</option>', m.group(0), re.S)]
    return page, opts


def soa(page, key):
    m = re.search(r'data-soa="%s">\s*<dt[^>]*>.*?</dt>\s*<dd[^>]*>(.*?)</dd>' % re.escape(key), page, re.S)
    return D(re.sub(r'[^\d.]', '', _html.unescape(m.group(1)))) if m else None


def cashier_pay(client, st, assessment_id, amount, receipt, method='Cash', tok=None):
    as_role(client, 'cashier', CASH)
    tok = tok or token()
    r = client.post('/cashier/payment/%d' % st['applicant_id'], data={
        'assessment_id': assessment_id, 'amount': str(amount), 'payment_date': TODAY,
        'payment_method': method, 'receipt_number': receipt, 'submission_token': tok})
    msg = flashes(client)
    row = S['db'].one("SELECT id FROM payments WHERE receipt_number=%s", (receipt,)) if receipt else None
    return (row['id'] if row else None), msg, tok


def verify(client, payment_id):
    as_role(client, 'accounting', ACCT2)
    client.post('/accounting/enrollment-finance/payments/%d/verify' % payment_id, data={'notes': 'ok'})
    return flashes(client)


def charge(st, desc, term_key):
    """Charge id of `desc` in the student's official assessment of the term. 'Tuition Fee' finds the
    unit tuition ('Tuition Fee (6 units x P1,250.00)')."""
    op, val = ('LIKE', 'Tuition Fee (%%') if desc == 'Tuition Fee' else ('=', desc)
    return S['db'].one("""SELECT a.id FROM assessments a
                          JOIN enrollment_assessment_items i ON i.assessment_id = a.id
                          JOIN enrollment_assessments e ON e.id = i.enrollment_assessment_id
                          WHERE e.student_user_id=%%s AND e.academic_term_id=%%s AND a.description %s %%s""" % op,
                       (st['student_user_id'], S['terms'][term_key], val))['id']


def ledger_snapshot(st):
    """Every assessment row, item, payment and receipt of the student (for 'unchanged' checks)."""
    db = S['db']
    aids = [r['applicant_id'] for r in db.q("SELECT applicant_id FROM applicants WHERE student_user_id=%s", (st['student_user_id'],))]
    ph = ','.join(['%s'] * len(aids))
    return {
        'charges': db.q("SELECT id, description, total_amount FROM assessments WHERE student_id IN (%s) ORDER BY id" % ph, aids),
        'payments': db.q("SELECT id, assessment_id, amount_paid, receipt_number, payment_method, payment_date "
                         "FROM payments WHERE student_id IN (%s) ORDER BY id" % ph, aids),
        'eas': db.q("SELECT id, academic_term_id, total_assessment FROM enrollment_assessments WHERE student_user_id=%s ORDER BY id",
                    (st['student_user_id'],)),
        'items': db.q("SELECT i.id, i.description, i.amount FROM enrollment_assessment_items i JOIN enrollment_assessments e "
                      "ON e.id=i.enrollment_assessment_id WHERE e.student_user_id=%s ORDER BY i.id", (st['student_user_id'],)),
    }


def enroll_new(client, st, year_level, semester):
    """Student portal: a 'Passed' / new applicant submits the enrollment form."""
    login_student(client, st['student_user_id'])
    r = client.get('/enrollment-form/%d' % st['applicant_id'])
    assert r.status_code == 200, r.status_code
    client.post('/submit-enrollment/%d' % st['applicant_id'], data={
        'year_level': year_level, 'semester': semester, 'program_choice': S['title']})
    return flashes(client)


def re_enroll(client, st):
    login_student(client, st['student_user_id'])
    page = client.get('/application-status').get_data(as_text=True)
    client.post('/submit-re-enrollment/%d' % st['applicant_id'], data={'program_choice': S['title']})
    return page, flashes(client)


def full_enrollment(client, st, term_key, dp_amount, dp_receipt):
    """Down payment -> verification -> registration form -> documents -> check-in."""
    tid = S['terms'][term_key]
    db = S['db']
    # 1. cashier: the single enrollment down payment
    pid, msg, _ = cashier_pay(client, st, 'down', dp_amount, dp_receipt)
    assert pid, 'down payment not recorded: ' + msg
    # 2. accounting verifies it (another staff member than the cashier)
    msg = verify(client, pid)
    assert 'verified' in msg, msg
    # 3. registrar: registration form for the term, finalized
    as_role(client, 'registrar', 'Reg Lifecycle')
    r = client.post('/admin/registration/student/%d/create' % st['applicant_id'], data={'term_id': tid})
    m = re.search(r'/forms/(\d+)', r.location or '')
    assert m, ('regform not created', r.status_code, r.location, flashes(client))
    fid = int(m.group(1))
    client.post('/admin/registration/forms/%d/finalize' % fid)
    f = db.one("SELECT status, year_level, semester FROM registration_forms WHERE id=%s", (fid,))
    assert f['status'] == 'finalized', (f, flashes(client))
    # 4. documents reviewed
    client.post('/admin/enrollment-checkin/%d/items/documents/approve' % st['applicant_id'], data={'term_id': tid})
    # 5. check-in
    client.post('/admin/enrollment-checkin/%d/check-in' % st['applicant_id'], data={'term_id': tid})
    msg = flashes(client)
    ci = db.one("SELECT id FROM enrollment_checkins WHERE student_user_id=%s AND academic_term_id=%s AND active=1",
                (st['student_user_id'], tid))
    assert ci, 'check-in failed: ' + msg
    st.setdefault('forms', {})[term_key] = fid
    st.setdefault('dp', {})[term_key] = pid
    return fid, msg


def post_grades(st, ay, sem, codes):
    """Faculty posts passing grades for the term (needed for the next term's regular load)."""
    for c in codes:
        S['db'].x("INSERT INTO student_grades (student_user_id, subject_id, grade, remarks, academic_year, semester) "
                  "VALUES (%s,%s,'1.75','Passed',%s,%s)", (st['student_user_id'], S['legacy'][c], ay, sem))


def check_term_figures(client, st, term_key, fee_key, payments, remaining, previous=D('0')):
    """RegForm == Statement == Accounting summary == Cashier for one student and term."""
    sm = summary(st, term_key)
    exp_total = total(fee_key)
    assert sm['total_assessment'] == exp_total, (term_key, sm['total_assessment'], exp_total)
    assert sm['tuition'] == tuition(fee_key)
    assert sm['other_charges'] == exp_total - tuition(fee_key)
    assert sm['payments'] == D(payments), (term_key, sm['payments'], payments)
    assert sm['previous_balance'] == D(previous), (term_key, sm['previous_balance'], previous)
    assert sm['remaining'] == D(remaining), (term_key, sm['remaining'], remaining)
    # each fee exactly once on the official assessment
    descs = [d for d, _ in sm['tuition_items'] + sm['other_items']]
    assert sm['tuition_items'][0][0] == 'Tuition Fee (%d units \u00d7 \u20b1%s)' % (UNITS, format(RATES[fee_key[0]], ',.2f'))
    descs = ['Tuition Fee' if d.startswith('Tuition Fee (') else d for d in descs]
    assert sorted(descs) == sorted(d for d, _ in FEES[fee_key]), descs
    # RegForm (registrar print) shows every fee and the same total
    as_role(client, 'registrar', 'Reg Lifecycle')
    html = client.get('/admin/registration/forms/%d/print' % st['forms'][term_key]).get_data(as_text=True)
    for d, a in FEES[fee_key]:
        assert d in html, (term_key, d)
    m = re.search(r'data-fee="total">([\d,]+\.\d\d)<', html)
    assert m and D(m.group(1).replace(',', '')) == exp_total, (term_key, m and m.group(1))
    return sm


# ----------------------------------------------------------------------------- setup
@pytest.fixture(scope='module', autouse=True)
def world():
    db = DB()
    S['db'] = db
    prev_active = db.one("SELECT id FROM academic_terms WHERE is_active=1")
    code = _uniq('LC').upper()
    pid = code.lower()
    title = 'Lifecycle Program ' + code
    db.x("INSERT INTO programs (program_id, title, program_code, program_name) VALUES (%s,%s,%s,%s)", (pid, title, code, title))
    sections = {}
    for yl, name in (('1st Year', '1A'), ('2nd Year', '2A'), ('3rd Year', '3A')):
        sections[name] = db.x("INSERT INTO sections (program_id, year_level, section_name, section_letter, max_students, "
                              "is_active, semester, school_year) VALUES (%s,%s,%s,'A',40,1,1,'2026-2027')", (pid, yl, name))
    legacy = {}
    for c, u, y, s in CURRICULUM:
        legacy[c] = db.x("INSERT INTO subjects (subject_code, subject_title, program_id, units, semester, year_level) "
                         "VALUES (%s,%s,%s,%s,%s,%s)", (code + c.replace(' ', ''), 'Legacy ' + c, pid, u, s, y))
    with _app.app_context():
        from website import db as sdb
        from website.curriculum import service
        from website.curriculum.service import Actor
        a = Actor('Reg Lifecycle', 'registrar')
        v = service.create_version(pid, 'Plan ' + code, '2025-2026', a, max_year_level=3)
        for c, u, y, s in CURRICULUM:
            service.add_subject(v.id, a, code + ' ' + c, 'Subject ' + c, str(u), y, s)
        service.activate_version(v.id, a, confirm_incomplete=True, note='lifecycle fixture')
        service.set_default_version(v.id, a)
        vid = v.id
        sdb.session.commit()
        sdb.session.remove()

    def term(year, sem):
        row = db.one("SELECT id FROM academic_terms WHERE year_name=%s AND semester=%s", (year, sem))
        return row['id'] if row else db.x("INSERT INTO academic_terms (year_name, semester, is_active, max_units) "
                                          "VALUES (%s,%s,0,26)", (year, sem))
    terms = {'T1': term('2026-2027', '1st Semester'), 'T2': term('2026-2027', '2nd Semester')}
    db.x("UPDATE academic_terms SET is_active = (id = %s)", (terms['T1'],))
    # Only this program's students may be moved by "open term" in this module
    db.x("UPDATE applicants SET application_status='Dropped' WHERE application_status='Enrolled'")
    S.update(code=code, pid=pid, title=title, sections=sections, legacy=legacy, terms=terms, version=vid)
    yield
    db.x("DELETE FROM system_settings WHERE setting_key IN ('enrollment_payment_policy','enrollment_approval_min_payment',"
         "'enrollment_require_payment_verification')")
    if prev_active:
        db.x("UPDATE academic_terms SET is_active = (id = %s)", (prev_active['id'],))
    db.x("DELETE FROM tuition_unit_rates WHERE program_id=%s", (S['pid'],))
    db.close()


@pytest.fixture()
def client():
    return _app.test_client()


# ============================================================================ T1
def test_01_accounting_sets_up_fees_and_down_payment_policy(client):
    as_role(client, 'accounting', ACCT)
    for name in ('Tuition Fee', 'Registration Fee', 'Miscellaneous Fee', 'Laboratory Fee'):
        client.post('/accounting/enrollment-finance/fee-descriptions', data={'name': name})
        flashes(client)
    for (ay, sem, yl), rows in FEES.items():
        if ay != '2026-2027' or sem != '1st Semester':
            continue
        for desc, amount in rows:
            client.post('/cashier/batch-assessment', data={
                'description': desc, 'amount': amount, 'academic_year': ay, 'semester': sem,
                'course': S['title'], 'year_level': yl, 'scope': 'All'})
            msg = flashes(client)
            if desc == 'Tuition Fee':                        # 2026-12-C (CR-2): refused, set per unit instead
                assert 'Tuition is computed from units' in msg, msg
                continue
            assert 'created' in msg, (desc, yl)
    add_rates(client, '2026-2027')
    n = S['db'].one("SELECT COUNT(*) n FROM batch_assessments_log WHERE course=%s AND is_active=1", (S['title'],))['n']
    assert n == 5
    # a cashier cannot change fees
    as_role(client, 'cashier', CASH)
    client.post('/cashier/batch-assessment', data={'description': 'Tuition Fee', 'amount': 1, 'academic_year': '2026-2027',
                                                   'semester': '1st Semester', 'course': S['title'], 'year_level': '3rd Year', 'scope': 'All'})
    assert S['db'].one("SELECT COUNT(*) n FROM batch_assessments_log WHERE course=%s", (S['title'],))['n'] == 5
    client.post('/accounting/enrollment-finance/tuition-per-unit/add', data={'residency': 'resident', 'rate_per_unit': '1',
                                                                            'academic_year': '2026-2027', 'program_id': S['pid']})
    assert 'Only accounting' in flashes(client)
    # policy: verified minimum down payment of ₱3,000 for the term
    as_role(client, 'accounting', ACCT)
    client.post('/accounting/enrollment-finance/policy', data={'mode': 'minimum', 'min_down_payment': '3000',
                                                               'require_verification': '1'})
    client.post('/accounting/enrollment-finance/down-payment-requirements?term_id=%d' % S['terms']['T1'],
                data={'scope': 'term', 'amount': '3000', 'reason': 'Standard enrollment down payment'})
    assert 'saved' in flashes(client).lower()


def test_02_new_student_enrolls_in_t1(client):
    db = S['db']
    ana = make_student(db, {'title': S['title']}, status='Passed', student_type='new')
    db.x("UPDATE applicants SET permanent_address_city_municipality='Padre Garcia' WHERE applicant_id=%s", (ana['applicant_id'],))
    S['ana'] = ana
    msg = enroll_new(client, ana, '1st Year', '1st Semester')
    a = db.one("SELECT application_status, enrollment_year_level, enrollment_semester, section_id, old_student_id "
               "FROM applicants WHERE applicant_id=%s", (ana['applicant_id'],))
    assert a['application_status'] == 'Enrolling', msg
    assert a['section_id'] == S['sections']['1A']
    # no assessment before enrollment
    assert summary(ana, 'T1')['assessment'] is None
    # cannot be checked in without the down payment
    as_role(client, 'registrar', 'Reg Lifecycle')
    client.post('/admin/enrollment-checkin/%d/check-in' % ana['applicant_id'], data={'term_id': S['terms']['T1']})
    assert 'Not ready' in flashes(client)
    # a down payment above the Tuition Fee is refused
    _, msg, _ = cashier_pay(client, ana, 'down', '7500.01', 'OR-LC-ANA-X')
    assert 'exceed' in msg.lower() or 'tuition' in msg.lower(), msg
    fid, msg = full_enrollment(client, ana, 'T1', 3000, 'OR-LC-ANA-DP1')
    a = db.one("SELECT application_status, old_student_id FROM applicants WHERE applicant_id=%s", (ana['applicant_id'],))
    assert a['application_status'] == 'Enrolled'
    assert (a['old_student_id'] or '').startswith('P'), a        # permanent student ID issued
    k = ('2026-2027', '1st Semester', '1st Year')
    check_term_figures(client, ana, 'T1', k, payments=3000, remaining=total(k) - 3000)
    # down payment went to the Tuition Fee, recorded once
    dp = db.one("SELECT assessment_id FROM payments WHERE receipt_number='OR-LC-ANA-DP1'")
    assert dp['assessment_id'] == charge(ana, 'Tuition Fee', 'T1')
    assert db.one("SELECT COUNT(*) n FROM payments WHERE student_id=%s", (ana['applicant_id'],))['n'] == 1


def test_03_existing_student_with_old_balance_enrolls_in_t1(client):
    db = S['db']
    ben = make_student(db, {'title': S['title']}, status='Eligible for Enrollment', student_type='old')
    db.x("""UPDATE applicants SET enrollment_year_level='1st Year', enrollment_semester='2nd Semester',
            academic_year='2025-2026', section_id=%s, old_student_id=%s, enrollment_student_type='Existing',
            permanent_address_city_municipality='Lipa'
            WHERE applicant_id=%s""", (S['sections']['1A'], 'P2025%05d' % ben['applicant_id'], ben['applicant_id']))
    # an unpaid legacy charge from last school year (previous balance)
    db.x("INSERT INTO assessments (student_id, description, total_amount, amount_paid, balance, status, created_at) "
         "VALUES (%s, 'Tuition Fee 2025-2026 2nd Sem', 1000, 0, 1000, 'unpaid', '2026-03-01')", (ben['applicant_id'],))
    post_grades(ben, '2025-2026', '1st Semester', ['A 101', 'A 102'])
    post_grades(ben, '2025-2026', '2nd Semester', ['A 103', 'A 104'])
    S['ben'] = ben
    page, msg = re_enroll(client, ben)
    a = db.one("SELECT application_status, enrollment_year_level, enrollment_semester, academic_year, section_id "
               "FROM applicants WHERE applicant_id=%s", (ben['applicant_id'],))
    assert a['application_status'] == 'Enrolling', msg
    assert (a['enrollment_year_level'], a['enrollment_semester'], a['academic_year']) == ('2nd Year', '1st Semester', '2026-2027'), a
    assert a['section_id'] == S['sections']['2A'], a              # 1A -> 2A
    full_enrollment(client, ben, 'T1', 3000, 'OR-LC-BEN-DP1')
    k = ('2026-2027', '1st Semester', '2nd Year')
    sm = check_term_figures(client, ben, 'T1', k, payments=3000, remaining=total(k) - 3000 + 1000, previous=1000)
    # cashier: one combined item for T1 + the legacy charge
    page, opts = cashier_options(client, ben)
    t1 = [o for o in opts if 'incl. other assessment fees' in o[1]]
    assert len(t1) == 1, opts
    assert t1[0][0] == charge(ben, 'Tuition Fee', 'T1')
    assert ('₱%s' % format(total(k) - 3000, ',.2f')) in t1[0][1], t1


def test_04_cashier_collects_t1_partial_full_reversal_revision(client):
    db = S['db']
    ana, ben = S['ana'], S['ben']
    k = ('2026-2027', '1st Semester', '1st Year')
    tuition_id = charge(ana, 'Tuition Fee', 'T1')
    page, opts = cashier_options(client, ana)
    assert len(opts) == 1 and opts[0][0] == tuition_id, opts         # ONE payable item
    # partial 2,000 cash
    p1, msg, tok = cashier_pay(client, ana, tuition_id, 2000, 'OR-LC-ANA-1')
    assert p1, msg
    # duplicate submission of the same form -> recorded once
    cashier_pay(client, ana, tuition_id, 2000, 'OR-LC-ANA-1b', tok=tok)
    assert db.one("SELECT COUNT(*) n FROM payments WHERE receipt_number IN ('OR-LC-ANA-1','OR-LC-ANA-1b')")['n'] == 1
    # duplicate O.R. number refused
    _, msg, _ = cashier_pay(client, ana, tuition_id, 100, 'OR-LC-ANA-1')
    assert 'already used' in msg, msg
    # revise 2,000 -> 2,500 (cashier, own payment, same day)
    as_role(client, 'cashier', CASH)
    client.post('/cashier/payment/%d/revise/%d' % (ana['applicant_id'], p1),
                data={'amount': '2500', 'reason': 'Amount keyed wrong', 'submission_token': token()})
    assert 'revised' in flashes(client)
    sm = summary(ana, 'T1')
    assert sm['payments'] == D('5500') and sm['remaining'] == total(k) - D('5500'), sm['payments']
    # GCash partial of 1,000, then the cashier reverses it (wrong student)
    p2, msg, _ = cashier_pay(client, ana, tuition_id, 1000, 'OR-LC-ANA-2', method='GCash')
    as_role(client, 'cashier', CASH)
    client.post('/cashier/payment/%d/undo' % ana['applicant_id'], data={'payment_id': p2, 'reason': 'Wrong student'})
    assert 'reversed' in flashes(client)
    assert summary(ana, 'T1')['payments'] == D('5500')
    # overpayment refused
    left = summary(ana, 'T1')['remaining']
    _, msg, _ = cashier_pay(client, ana, tuition_id, left + D('0.01'), 'OR-LC-ANA-OVER')
    assert 'exceeds the remaining balance' in msg, msg
    # full payment by bank transfer
    p3, msg, _ = cashier_pay(client, ana, tuition_id, left, 'OR-LC-ANA-3', method='Bank Transfer')
    assert p3, msg
    sm = check_term_figures(client, ana, 'T1', k, payments=total(k), remaining=0)
    assert sm['payment_status'] == 'Fully Paid'
    assert {r['status'] for r in db.q("SELECT a.status FROM assessments a JOIN enrollment_assessment_items i "
                                      "ON i.assessment_id=a.id WHERE a.student_id=%s", (ana['applicant_id'],))} == {'paid'}
    page, opts = cashier_options(client, ana)
    assert opts == [], opts                                            # nothing left to pay
    # receipt prints
    r = client.get('/cashier/print-receipt/%d?layout=movable' % p3)
    assert r.status_code == 200 and 'OR-LC-ANA-3' in r.get_data(as_text=True)
    # student statement agrees
    login_student(client, ana['student_user_id'])
    page = client.get('/my-statement').get_data(as_text=True)
    assert soa(page, 'total-assessment') == total(k) and soa(page, 'remaining') == 0, (soa(page, 'total-assessment'), soa(page, 'remaining'))
    assert not re.search(r'-\s*₱|₱\s*-\d', page)
    # Ben pays part of T1 only (leaves a balance to carry into T2), and nothing on the legacy charge
    kb = ('2026-2027', '1st Semester', '2nd Year')
    pb, msg, _ = cashier_pay(client, ben, charge(ben, 'Tuition Fee', 'T1'), 4000, 'OR-LC-BEN-1', method='Check')
    assert pb, msg
    check_term_figures(client, ben, 'T1', kb, payments=7000, remaining=total(kb) - 7000 + 1000, previous=1000)
    S['ben_t1_left'] = total(kb) - 7000
    # allocation: Tuition first, then the other fees in Accounting's order
    rows = {('Tuition Fee' if r['description'].startswith('Tuition Fee (') else r['description']): r['amount_paid'] for r in db.q(
        "SELECT a.description, a.amount_paid FROM assessments a JOIN enrollment_assessment_items i ON i.assessment_id=a.id "
        "JOIN enrollment_assessments e ON e.id=i.enrollment_assessment_id WHERE e.student_user_id=%s AND e.academic_term_id=%s",
        (ben['student_user_id'], S['terms']['T1']))}
    assert rows['Tuition Fee'] == D('7000.00') and sum(rows.values()) == D('7000.00'), rows


def test_05_accounting_views_and_reports_in_t1(client):
    as_role(client, 'accounting', ACCT)
    for url in ('/accounting/enrollment-finance/', '/cashier/dashboard', '/cashier/student-records',
                '/cashier/generate-report', '/cashier/student-history/%d' % S['ben']['applicant_id'],
                '/accounting/enrollment-finance/pending-down-payments'):
        r = client.get(url)
        assert r.status_code in (200, 302), (url, r.status_code)
        assert r.status_code == 200, (url, r.location)
    from website.finance import service
    rows = run(lambda: service.term_balance_rows(S['terms']['T1']))
    mine = {r['applicant_id'] if isinstance(r, dict) and 'applicant_id' in r else None: r for r in rows}
    S['t1_balance_rows'] = rows
    # Grades are posted at the end of the term
    post_grades(S['ana'], '2026-2027', '1st Semester', ['A 101', 'A 102'])
    post_grades(S['ben'], '2026-2027', '1st Semester', ['B 201', 'B 202'])
    S['snap_T1'] = {n: ledger_snapshot(S[n]) for n in ('ana', 'ben')}
    S['t1_summaries'] = {n: summary(S[n], 'T1') for n in ('ana', 'ben')}


# ============================================================================ T2 (new semester)
def test_06_registrar_opens_t2(client):
    db = S['db']
    as_role(client, 'accounting', ACCT)
    for (ay, sem, yl), rows in FEES.items():
        if (ay, sem) != ('2026-2027', '2nd Semester'):
            continue
        for desc, amount in rows:
            if desc == 'Tuition Fee':          # the 2026-2027 rate per unit covers every semester of the year
                continue
            client.post('/cashier/batch-assessment', data={'description': desc, 'amount': amount, 'academic_year': ay,
                                                           'semester': sem, 'course': S['title'], 'year_level': yl, 'scope': 'All'})
            assert 'created' in flashes(client), (desc, yl)
    client.post('/accounting/enrollment-finance/down-payment-requirements?term_id=%d' % S['terms']['T2'],
                data={'scope': 'term', 'amount': '3000', 'reason': 'Standard enrollment down payment'})
    as_role(client, 'admin', 'Admin Lifecycle')
    client.post('/admin/academic-term/toggle/%d' % S['terms']['T2'], data={'action': 'open'})
    msg = flashes(client)
    assert db.one("SELECT is_active FROM academic_terms WHERE id=%s", (S['terms']['T2'],))['is_active'] == 1, msg
    for n in ('ana', 'ben'):
        st = db.one("SELECT application_status FROM applicants WHERE applicant_id=%s", (S[n]['applicant_id'],))
        assert st['application_status'] == 'Eligible for Enrollment', (n, st)
    S['open_t2_flash'] = msg


def test_07_open_term_message_counts_the_students_moved():
    """The flash after opening a term should report how many students became eligible."""
    m = re.search(r'(\d+) student\(s\) moved', S['open_t2_flash'])
    assert m and int(m.group(1)) >= 2, S['open_t2_flash']


def test_08_both_students_re_enroll_for_t2(client):
    db = S['db']
    ana, ben = S['ana'], S['ben']
    page, msg = re_enroll(client, ana)
    a = db.one("SELECT application_status, enrollment_year_level, enrollment_semester, academic_year, section_id "
               "FROM applicants WHERE applicant_id=%s", (ana['applicant_id'],))
    assert (a['application_status'], a['enrollment_year_level'], a['enrollment_semester'], a['academic_year']) == \
        ('Enrolling', '1st Year', '2nd Semester', '2026-2027'), (a, msg)
    assert a['section_id'] == S['sections']['1A']
    # Ben still owes T1 + legacy: visible as previous balance before enrollment
    page, msg = re_enroll(client, ben)
    b = db.one("SELECT application_status, enrollment_year_level, enrollment_semester FROM applicants WHERE applicant_id=%s",
               (ben['applicant_id'],))
    assert (b['application_status'], b['enrollment_year_level'], b['enrollment_semester']) == ('Enrolling', '2nd Year', '2nd Semester'), (b, msg)
    sm = summary(ben, 'T2')
    assert sm['previous_balance'] == S['ben_t1_left'] + 1000, sm['previous_balance']
    full_enrollment(client, ana, 'T2', 3000, 'OR-LC-ANA-DP2')
    full_enrollment(client, ben, 'T2', 3000, 'OR-LC-BEN-DP2')
    ka = ('2026-2027', '2nd Semester', '1st Year')
    kb = ('2026-2027', '2nd Semester', '2nd Year')
    check_term_figures(client, ana, 'T2', ka, payments=3000, remaining=total(ka) - 3000)
    check_term_figures(client, ben, 'T2', kb, payments=3000, remaining=total(kb) - 3000 + S['ben_t1_left'] + 1000,
                       previous=S['ben_t1_left'] + 1000)
    # the T2 down payment was NOT applied to the old T1 balance and counted once
    assert db.one("SELECT assessment_id FROM payments WHERE receipt_number='OR-LC-BEN-DP2'")['assessment_id'] == \
        charge(ben, 'Tuition Fee', 'T2')


def test_09_new_transferee_enrolls_in_a_second_semester(client):
    db = S['db']
    carla = make_student(db, {'title': S['title']}, status='Passed', student_type='new')
    S['carla'] = carla
    enroll_new(client, carla, '1st Year', '2nd Semester')
    a = db.one("SELECT application_status, enrollment_semester FROM applicants WHERE applicant_id=%s", (carla['applicant_id'],))
    assert a == {'application_status': 'Enrolling', 'enrollment_semester': '2nd Semester'}, a
    # 2,000 is below the required 3,000: check-in must be refused
    pid, msg, _ = cashier_pay(client, carla, 'down', 2000, 'OR-LC-CAR-DP2')
    verify(client, pid)
    as_role(client, 'registrar', 'Reg Lifecycle')
    r = client.post('/admin/registration/student/%d/create' % carla['applicant_id'], data={'term_id': S['terms']['T2']})
    fid = int(re.search(r'/forms/(\d+)', r.location).group(1))
    client.post('/admin/registration/forms/%d/finalize' % fid)
    client.post('/admin/enrollment-checkin/%d/items/documents/approve' % carla['applicant_id'], data={'term_id': S['terms']['T2']})
    client.post('/admin/enrollment-checkin/%d/check-in' % carla['applicant_id'], data={'term_id': S['terms']['T2']})
    assert 'Not ready' in flashes(client)
    # a second down payment for the same term is refused; the rest is paid after enrollment
    _, msg, _ = cashier_pay(client, carla, 'down', 1000, 'OR-LC-CAR-DP2b')
    assert 'already recorded' in msg, msg
    # Accounting raises a per-student requirement exception? No: Accounting lowers Carla's requirement
    as_role(client, 'accounting', ACCT)
    client.post('/accounting/enrollment-finance/down-payment-requirements?term_id=%d' % S['terms']['T2'],
                data={'scope': 'student', 'student': db.one("SELECT old_student_id, control_number FROM applicants WHERE applicant_id=%s",
                                                            (carla['applicant_id'],))['control_number'],
                      'amount': '2000', 'reason': 'Transferee - approved by the Accounting head'})
    as_role(client, 'registrar', 'Reg Lifecycle')
    client.post('/admin/enrollment-checkin/%d/check-in' % carla['applicant_id'], data={'term_id': S['terms']['T2']})
    msg = flashes(client)
    assert db.one("SELECT 1 x FROM enrollment_checkins WHERE student_user_id=%s AND academic_term_id=%s AND active=1",
                  (carla['student_user_id'], S['terms']['T2'])), msg
    carla.setdefault('forms', {})['T2'] = fid
    k = ('2026-2027', '2nd Semester', '1st Year')
    check_term_figures(client, carla, 'T2', k, payments=2000, remaining=total(k) - 2000)


def test_10_ben_pays_old_balance_and_t2_in_separate_terms(client):
    db = S['db']
    ben = S['ben']
    page, opts = cashier_options(client, ben)
    combined = [o for o in opts if 'incl. other assessment fees' in o[1]]
    assert len(combined) == 2, opts                                   # one per term (T1 and T2)
    t1_id = charge(ben, 'Tuition Fee', 'T1')
    # settle T1 exactly
    p, msg, _ = cashier_pay(client, ben, t1_id, S['ben_t1_left'], 'OR-LC-BEN-2')
    assert p, msg
    # the legacy charge too
    legacy = db.one("SELECT id FROM assessments WHERE student_id=%s AND description LIKE 'Tuition Fee 2025-2026%%'", (ben['applicant_id'],))['id']
    p, msg, _ = cashier_pay(client, ben, legacy, 1000, 'OR-LC-BEN-3')
    assert p, msg
    kb = ('2026-2027', '2nd Semester', '2nd Year')
    check_term_figures(client, ben, 'T2', kb, payments=3000, remaining=total(kb) - 3000, previous=0)
    assert summary(ben, 'T1')['payment_status'] == 'Fully Paid'
    # T1 figures as Accounting sees them: unchanged except the new payments on T1
    assert summary(ben, 'T1')['total_assessment'] == S['t1_summaries']['ben']['total_assessment']


def test_11_t1_records_are_unchanged_after_the_semester_change():
    ana_now = ledger_snapshot(S['ana'])
    before = S['snap_T1']['ana']
    assert ana_now['charges'][:len(before['charges'])] == before['charges']
    assert ana_now['payments'][:len(before['payments'])] == before['payments']
    assert ana_now['items'][:len(before['items'])] == before['items']
    assert summary(S['ana'], 'T1')['remaining'] == 0
    assert summary(S['ana'], 'T1')['total_assessment'] == S['t1_summaries']['ana']['total_assessment']


def test_12_per_term_enrollment_records_are_correct():
    db = S['db']
    for n, exp in (('ana', {'T1': ('1st Year', '1st Semester'), 'T2': ('1st Year', '2nd Semester')}),
                   ('ben', {'T1': ('2nd Year', '1st Semester'), 'T2': ('2nd Year', '2nd Semester')})):
        for t, (yl, sem) in exp.items():
            r = db.one("SELECT year_level, enrollment_semester, enrollment_status FROM student_enrollment_records "
                       "WHERE student_user_id=%s AND academic_term_id=%s", (S[n]['student_user_id'], S['terms'][t]))
            assert r and (r['year_level'], r['enrollment_semester'], r['enrollment_status']) == (yl, sem, 'Enrolled'), (n, t, r)


# ============================================================================ T3 (new academic year)
def test_13_admin_adds_and_opens_the_new_academic_year(client):
    db = S['db']
    post_grades(S['ana'], '2026-2027', '2nd Semester', ['A 103', 'A 104'])
    post_grades(S['ben'], '2026-2027', '2nd Semester', ['B 203', 'B 204'])
    S['snap_T2'] = {n: ledger_snapshot(S[n]) for n in ('ana', 'ben')}
    S['t2_summaries'] = {n: summary(S[n], 'T2') for n in ('ana', 'ben')}
    as_role(client, 'admin', 'Admin Lifecycle')
    client.post('/admin/academic-term/add', data={'year_name': '2027-2028', 'semester': '1st Semester', 'max_units': '26'})
    t3 = db.one("SELECT id FROM academic_terms WHERE year_name='2027-2028' AND semester='1st Semester'")
    assert t3, flashes(client)
    S['terms']['T3'] = t3['id']
    # Accounting raises the fees for the new academic year (new rules; the old ones stay)
    as_role(client, 'accounting', ACCT)
    for (ay, sem, yl), rows in FEES.items():
        if ay != '2027-2028':
            continue
        for desc, amount in rows:
            if desc == 'Tuition Fee':
                continue
            client.post('/cashier/batch-assessment', data={'description': desc, 'amount': amount, 'academic_year': ay,
                                                           'semester': sem, 'course': S['title'], 'year_level': yl, 'scope': 'All'})
            assert 'created' in flashes(client), (desc, yl, ay)
    add_rates(client, '2027-2028')
    # and raises the 2026-2027 rate per unit to P9,999 (with a reason): finalized T1 and T2 must not move
    rate = db.one("SELECT id FROM tuition_unit_rates WHERE academic_year='2026-2027' AND residency='resident' "
                  "AND program_id=%s AND is_active=1", (S['pid'],))
    client.post('/accounting/enrollment-finance/tuition-per-unit/%d/edit' % rate['id'], data={
        'residency': 'resident', 'rate_per_unit': '9999', 'academic_year': '2026-2027', 'semester': 'All',
        'program_id': S['pid'], 'reason': 'Lifecycle test: late rate change'})
    assert 'Rate updated' in flashes(client)
    client.post('/accounting/enrollment-finance/down-payment-requirements?term_id=%d' % S['terms']['T3'],
                data={'scope': 'term', 'amount': '3500', 'reason': 'Down payment 2027-2028'})
    as_role(client, 'admin', 'Admin Lifecycle')
    client.post('/admin/academic-term/toggle/%d' % S['terms']['T3'], data={'action': 'open'})
    flashes(client)
    assert db.one("SELECT is_active FROM academic_terms WHERE id=%s", (S['terms']['T3'],))['is_active'] == 1
    for n in ('ana', 'ben', 'carla'):
        st = db.one("SELECT application_status FROM applicants WHERE applicant_id=%s", (S[n]['applicant_id'],))
        assert st['application_status'] == 'Eligible for Enrollment', (n, st)


def test_14_continuing_students_advance_a_year_level(client):
    db = S['db']
    ana, ben = S['ana'], S['ben']
    re_enroll(client, ana)
    re_enroll(client, ben)
    a = db.one("SELECT enrollment_year_level, enrollment_semester, academic_year, section_id FROM applicants WHERE applicant_id=%s",
               (ana['applicant_id'],))
    b = db.one("SELECT enrollment_year_level, enrollment_semester, academic_year, section_id FROM applicants WHERE applicant_id=%s",
               (ben['applicant_id'],))
    assert (a['enrollment_year_level'], a['enrollment_semester'], a['academic_year'], a['section_id']) == \
        ('2nd Year', '1st Semester', '2027-2028', S['sections']['2A']), a
    assert (b['enrollment_year_level'], b['enrollment_semester'], b['academic_year'], b['section_id']) == \
        ('3rd Year', '1st Semester', '2027-2028', S['sections']['3A']), b
    full_enrollment(client, ana, 'T3', 3500, 'OR-LC-ANA-DP3')
    full_enrollment(client, ben, 'T3', 3500, 'OR-LC-BEN-DP3')
    ka = ('2027-2028', '1st Semester', '2nd Year')
    kb = ('2027-2028', '1st Semester', '3rd Year')
    # new academic year: new fee amounts; nothing from 2026-2027 rules leaks in
    ana_t2_left = total(('2026-2027', '2nd Semester', '1st Year')) - 3000     # only the T2 down payment was paid
    check_term_figures(client, ana, 'T3', ka, payments=3500, remaining=total(ka) - 3500 + ana_t2_left, previous=ana_t2_left)
    # cashier: one item per term with a balance (T2 and T3), never per fee
    page, opts = cashier_options(client, ana)
    assert sorted(o[0] for o in opts) == sorted([charge(ana, 'Tuition Fee', 'T2'), charge(ana, 'Tuition Fee', 'T3')]), opts
    check_term_figures(client, ben, 'T3', kb, payments=3500, remaining=total(kb) - 3500 + total(('2026-2027', '2nd Semester', '2nd Year')) - 3000,
                       previous=total(('2026-2027', '2nd Semester', '2nd Year')) - 3000)


def test_15_new_freshman_of_the_new_academic_year(client):
    db = S['db']
    dan = make_student(db, {'title': S['title']}, status='Passed', student_type='new')
    db.x("UPDATE applicants SET academic_year='2027-2028' WHERE applicant_id=%s", (dan['applicant_id'],))
    S['dan'] = dan
    enroll_new(client, dan, '1st Year', '1st Semester')
    full_enrollment(client, dan, 'T3', 3500, 'OR-LC-DAN-DP3')
    k = ('2027-2028', '1st Semester', '1st Year')
    check_term_figures(client, dan, 'T3', k, payments=3500, remaining=total(k) - 3500)
    tid = charge(dan, 'Tuition Fee', 'T3')
    # three partial payments with different methods to zero
    left = total(k) - 3500
    parts = [D('2000'), D('1500'), left - D('3500')]
    for i, (amt, meth) in enumerate(zip(parts, ('Cash', 'GCash', 'Check'))):
        p, msg, _ = cashier_pay(client, dan, tid, amt, 'OR-LC-DAN-%d' % i, method=meth)
        assert p, msg
    sm = check_term_figures(client, dan, 'T3', k, payments=total(k), remaining=0)
    assert sm['payment_status'] == 'Fully Paid'
    # new-student permanent ID uses the enrollment year of the new academic year
    sid = db.one("SELECT old_student_id FROM applicants WHERE applicant_id=%s", (dan['applicant_id'],))['old_student_id']
    assert sid and sid.startswith('P'), sid


def test_16_new_freshman_application_records_the_academic_year_he_enrolled_in(client):
    """A freshman who applied during 2026-2027 but enrolls in 2027-2028 must be recorded in 2027-2028."""
    db = S['db']
    eve = make_student(db, {'title': S['title']}, status='Passed', student_type='new')   # applicant.academic_year = 2026-2027
    S['eve'] = eve
    enroll_new(client, eve, '1st Year', '1st Semester')
    a = db.one("SELECT academic_year FROM applicants WHERE applicant_id=%s", (eve['applicant_id'],))
    assert a['academic_year'] == '2027-2028', a


def test_17_history_is_preserved_across_the_academic_year():
    for n in ('ana', 'ben'):
        for snap_key, term in (('snap_T1', 'T1'), ('snap_T2', 'T2')):
            before = S[snap_key][n]
            now = ledger_snapshot(S[n])
            assert now['charges'][:len(before['charges'])] == before['charges'], (n, term)
            assert now['items'][:len(before['items'])] == before['items'], (n, term)
            assert now['payments'][:len(before['payments'])] == before['payments'], (n, term)
            assert now['eas'][:len(before['eas'])] == before['eas'], (n, term)
    # Ana's T1 still at the original ₱7,500 tuition though the 2026-2027 rate is now ₱9,999 per unit
    sm = summary(S['ana'], 'T1')
    assert sm['tuition'] == D('7500.00') and sm['remaining'] == 0
    assert summary(S['ana'], 'T2')['total_assessment'] == S['t2_summaries']['ana']['total_assessment']


def test_18_old_regforms_still_print_their_original_assessment(client):
    as_role(client, 'registrar', 'Reg Lifecycle')
    html = client.get('/admin/registration/forms/%d/print' % S['ana']['forms']['T1']).get_data(as_text=True)
    assert 'data-fee="total">9,500.00<' in html and '9,999' not in html
    # the student portal copy too
    login_student(client, S['ana']['student_user_id'])
    r = client.get('/my-registration/%d' % S['ana']['forms']['T1'])
    assert r.status_code == 200
    page = r.get_data(as_text=True)
    assert '9,500.00' in page and '9,999' not in page


def test_19_student_portal_in_t3(client):
    ben = S['ben']
    login_student(client, ben['student_user_id'])
    page = client.get('/my-statement').get_data(as_text=True)
    kb = ('2027-2028', '1st Semester', '3rd Year')
    prev = total(('2026-2027', '2nd Semester', '2nd Year')) - 3000
    assert soa(page, 'tuition') == tuition(kb)
    assert soa(page, 'total-assessment') == total(kb)
    assert soa(page, 'remaining') == total(kb) - 3500 + prev, soa(page, 'remaining')
    assert not re.search(r'-\s*₱|₱\s*-\d', page)
    # another student's receipt is not reachable
    other = S['db'].one("SELECT id FROM payments WHERE receipt_number='OR-LC-ANA-3'")['id']
    r = client.get('/my-receipts/%d' % other)
    assert r.status_code in (302, 403, 404)


def test_20_collections_are_not_double_counted():
    """Sum of valid collections for these students == money actually received."""
    db = S['db']
    from website.finance import service
    ids = [S[n]['applicant_id'] for n in ('ana', 'ben', 'carla', 'dan')]
    ph = ','.join(['%s'] * len(ids))
    rows = run(lambda: service.collection_rows())
    mine = [r for r in rows if (r.get('student_id') if isinstance(r, dict) else None) in ids]
    raw = db.one("SELECT COALESCE(SUM(p.amount_paid),0) s FROM payments p WHERE p.student_id IN (%s) AND p.amount_paid > 0 "
                 "AND p.id NOT IN (SELECT payment_id FROM payment_reversals) "
                 "AND p.id NOT IN (SELECT reversal_payment_id FROM payment_reversals)" % ph, ids)['s']
    expected = (D('9500') + D('3000') + D('4000') + S['ben_t1_left'] + D('1000') + D('3000')   # ana T1, ben T1 dp+pay+rest+legacy, ana T2 dp
                + D('3000') + D('2000') + D('3500') + D('3500') + total(('2027-2028', '1st Semester', '1st Year')))
    assert raw == expected, (raw, expected)
    if mine:
        got = sum((D(str(r.get('amount') or r.get('amount_paid'))) for r in mine), D('0'))
        assert got == expected, (got, expected)


def test_21_checkin_records_the_synced_year_level_and_academic_year(client):
    """Regression (2026-12 QA): the registrar changes the application's year level after the
    registration form was finalized. Check-in enrolls by the FORM and must write the form's
    year level - not the stale application value - to the per-term record; the application's
    academic year becomes the term's."""
    db = S['db']
    fay = make_student(db, {'title': S['title']}, status='Passed', student_type='new')
    enroll_new(client, fay, '1st Year', '1st Semester')
    pid, msg, _ = cashier_pay(client, fay, 'down', 3500, 'OR-LC-FAY-DP3')
    verify(client, pid)
    as_role(client, 'registrar', 'Reg Lifecycle')
    r = client.post('/admin/registration/student/%d/create' % fay['applicant_id'], data={'term_id': S['terms']['T3']})
    fid = int(re.search(r'/forms/(\d+)', r.location).group(1))
    client.post('/admin/registration/forms/%d/finalize' % fid)
    client.post('/admin/enrollment-checkin/%d/items/documents/approve' % fay['applicant_id'], data={'term_id': S['terms']['T3']})
    # stale application values (edited after the form was finalized)
    db.x("UPDATE applicants SET enrollment_year_level='2nd Year', academic_year='2025-2026' WHERE applicant_id=%s",
         (fay['applicant_id'],))
    client.post('/admin/enrollment-checkin/%d/check-in' % fay['applicant_id'], data={'term_id': S['terms']['T3']})
    msg = flashes(client)
    rec = db.one("SELECT year_level, enrollment_semester FROM student_enrollment_records WHERE student_user_id=%s AND academic_term_id=%s",
                 (fay['student_user_id'], S['terms']['T3']))
    assert rec == {'year_level': '1st Year', 'enrollment_semester': '1st Semester'}, (rec, msg)
    a = db.one("SELECT enrollment_year_level, academic_year FROM applicants WHERE applicant_id=%s", (fay['applicant_id'],))
    assert a == {'enrollment_year_level': '1st Year', 'academic_year': '2027-2028'}, a
