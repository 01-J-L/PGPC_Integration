"""Round 2026-12-D admin tools against MySQL/MariaDB - one test (or more) per acceptance criterion.

F1 Form Settings  F2 Irregular masterlist  F3 Edit student / Student ID  F4 Section transfer
F8 Student Assistants  F9 PSGC address + single Garciano rule  F10 Delete student
F11 Reopen after check-in  F12 Garciano filter on statements.
(F5 floating labels, F6 password match and F7 auto-search are browser behaviour: see
docs/REPORT_2026-12_D_ADMIN_TOOLS_QA.md, section 6.5, and tests_unit/test_2026_12_d.py.)
"""
import io
import json
import re
from decimal import Decimal as D

import pytest

from conftest import DB, login_as, login_student, make_student, _uniq
from h_helpers import said
from test_phase3_regform import world, student_in, create, flashes, full, line_id          # noqa: F401  (fixtures)
from test_phase4_finance import A, run, enroll_and_assess
from test_phase9_acceptance import application_form, new_account, student_login
from test_2026_12_enrollment_flow_ab import edit_data

REG = ('Reg One', 'registrar')
ACCT = ('Acct One', 'accounting')
CASH = ('Cash One', 'cashier')
TOOLS = '/admin/tools'
SA_URL = '/accounting/enrollment-finance/student-assistants'


def svc():
    from website.finance import service
    return service


def new_id(dbx):
    """A Student ID nobody holds (P + 9 digits)."""
    while True:
        cand = 'P2099%05d' % (int(_uniq('')[-5:] or 0) % 100000)
        if not dbx.one("SELECT 1 x FROM applicants WHERE old_student_id=%s OR control_number=%s UNION ALL "
                       "SELECT 1 FROM student_users WHERE old_student_id=%s", (cand, cand, cand)):
            return cand


def with_id(dbx, s, sid):
    dbx.x("UPDATE applicants SET old_student_id=%s, control_number=%s WHERE applicant_id=%s", (sid, sid, s['applicant_id']))
    dbx.x("UPDATE student_users SET old_student_id=%s WHERE id=%s", (sid, s['student_user_id']))
    s['sid'] = sid
    return s


def finalized(client, dbx, world, section='1A'):
    s = student_in(dbx, world, section=section)
    with_id(dbx, s, new_id(dbx))
    login_as(client, 'registrar', name='Reg One')
    fid = create(client, s, world['t1'])
    client.post('/admin/registration/forms/%d/finalize' % fid)
    assert dbx.one("SELECT status FROM registration_forms WHERE id=%s", (fid,))['status'] == 'finalized', flashes(client)
    s['form_id'] = fid
    return s


@pytest.fixture()
def clean_settings(dbx):
    yield
    dbx.x("DELETE FROM form_field_settings WHERE updated_by <> 'migration 0024'")
    dbx.x("UPDATE form_field_settings SET is_visible=1, is_editable=1")
    from website.form_settings import seed_rows
    for f, k, v, r, e, o in seed_rows():              # the rows a test saved under its own name are put back as the migration made them
        dbx.x("INSERT IGNORE INTO form_field_settings (form_key, field_key, is_visible, is_required, is_editable, sort_order, updated_by) "
              "VALUES (%s,%s,%s,%s,%s,%s,'migration 0024')", (f, k, v, r, e, o))
        dbx.x("UPDATE form_field_settings SET is_required=%s WHERE form_key=%s AND field_key=%s", (r, f, k))
    dbx.x("UPDATE system_settings SET setting_value='1' WHERE setting_key IN ('admission_form_editable','enrollment_form_editable')")
    dbx.x("DELETE FROM system_settings WHERE setting_key IN ('enrollment_payment_policy','enrollment_approval_min_payment',"
          "'enrollment_require_payment_verification')")


# =============================================================================== migrations / start-up
def test_migrations_0024_0028_applied_and_seeded(dbx):
    ids = {r['id'] for r in dbx.q("SELECT id FROM schema_migrations")}
    assert {'0024_form_field_settings', '0025_student_assistants', '0026_address_psgc', '0027_deleted_student_archive',
            '0028_regform_post_checkin_flag'} <= ids
    n = dbx.one("SELECT COUNT(*) n FROM form_field_settings WHERE updated_by='migration 0024'")['n']
    from website.form_settings import seed_rows
    assert n == len(seed_rows())
    assert dbx.one("SELECT setting_value v FROM system_settings WHERE setting_key='admission_form_editable'")['v'] == '1'


def test_migrations_rerun_is_a_noop(dbx):
    from conftest import _raw_conn, DB_NAME
    from website.schema_migrations import MIGRATIONS, _ensure_ledger
    before = {r['t']: r['n'] for r in dbx.q("SELECT 'ffs' t, COUNT(*) n FROM form_field_settings UNION ALL "
                                            "SELECT 'ss', COUNT(*) FROM system_settings")}
    conn = _raw_conn(DB_NAME)
    cur = conn.cursor()
    for m in [m for m in MIGRATIONS if m['id'] >= '0024']:
        for sql in m['build'](cur):
            cur.execute(sql)                         # CREATE ... IF NOT EXISTS / INSERT IGNORE: nothing changes
    cur.execute("DELETE FROM grading_formulas WHERE created_by = 'migration 0041'")     # conftest removed it: 0041 brought it back
    conn.commit()
    conn.close()
    after = {r['t']: r['n'] for r in dbx.q("SELECT 'ffs' t, COUNT(*) n FROM form_field_settings UNION ALL "
                                           "SELECT 'ss', COUNT(*) FROM system_settings")}
    assert before == after


def test_app_pages_work_before_and_after_migrations_0024_0028(dbx):
    """A server where `migrate.py apply` has not run 0024-0028 yet (the new tables are missing): the app
    starts and the pages work with today's behaviour; after the migrations they work too."""
    import os
    from conftest import BASELINE_SQL, load_sql_file, _raw_conn, DB_NAME
    from website import schema_migrations as sm
    pre = DB_NAME[:-5] + '_pre_test'
    load_sql_file(BASELINE_SQL, pre)
    conn = _raw_conn(pre)
    saved = sm.MIGRATIONS
    try:
        sm.MIGRATIONS = [m for m in saved if m['id'] < '0024']
        sm.apply_all(conn, log=lambda *_: None)
    finally:
        sm.MIGRATIONS = saved
    cur = conn.cursor()
    for t in ('form_field_settings', 'student_assistants', 'applicant_addresses', 'deleted_student_archive',
              'regform_post_checkin_changes'):
        cur.execute("DROP TABLE IF EXISTS `%s`" % t)       # what create_all would have added: remove it again
    conn.commit()
    old = os.environ['DB_NAME']
    os.environ['DB_NAME'] = pre
    try:
        from website import create_app, schema_guard
        schema_guard.forget()
        app2 = create_app()
        app2.config.update(TESTING=True, WTF_CSRF_ENABLED=False)
        with app2.app_context():
            from website import db
            from sqlalchemy import text
            for t in ('form_field_settings', 'student_assistants', 'applicant_addresses', 'deleted_student_archive',
                      'regform_post_checkin_changes'):
                db.session.execute(text("DROP TABLE IF EXISTS `%s`" % t))
            db.session.commit()
        schema_guard.forget()
        c = app2.test_client()
        for role, urls in (('admin', [TOOLS + '/form-settings', TOOLS + '/irregular-masterlist',
                                      '/accounting/enrollment-finance/statements?residency=garciano', SA_URL]),
                           ('accounting', [SA_URL, '/accounting/enrollment-finance/pending-down-payments'])):
            login_as(c, role)
            for u in urls:
                assert c.get(u).status_code == 200, (u, 'before')
        with app2.app_context():
            from website import form_settings
            assert form_settings.effective('admission')['religion']['required'] is True      # defaults = today
        sm.apply_all(conn, log=lambda *_: None)
        schema_guard.forget()
        for u in (TOOLS + '/form-settings', TOOLS + '/irregular-masterlist', SA_URL):
            login_as(c, 'admin')
            assert c.get(u).status_code == 200, (u, 'after')
    finally:
        os.environ['DB_NAME'] = old
        schema_guard.forget()
        cur.execute("DROP DATABASE IF EXISTS `%s`" % pre)
        conn.close()


# =============================================================================== F3 edit student + ID
def test_f3_edit_name_and_id_everywhere(client, dbx, world):
    s = finalized(client, dbx, world)
    sid = new_id(dbx)
    login_as(client, 'registrar', name='Reg One')
    r = client.post(TOOLS + '/student/%d/edit' % s['applicant_id'],
                    data={'last_name': 'Reyes-Ñuñez', 'first_name': "Ma. Jos'e", 'old_student_id': sid.lower(),
                          'reason': 'ID typo corrected per Registrar record'})
    assert r.status_code == 302, flashes(client)
    a = dbx.one("SELECT last_name, first_name, old_student_id, control_number FROM applicants WHERE applicant_id=%s", (s['applicant_id'],))
    assert (a['last_name'], a['first_name'], a['old_student_id'], a['control_number']) == ('Reyes-Ñuñez', "Ma. Jos'e", sid, sid)
    assert dbx.one("SELECT old_student_id FROM student_users WHERE id=%s", (s['student_user_id'],))['old_student_id'] == sid
    acts = {r['action']: json.loads(r['details']) for r in dbx.q(
        "SELECT action, details FROM enrollment_audit_log WHERE applicant_id=%s AND action IN ('student_id_change','student_info_edit')",
        (s['applicant_id'],))}
    assert acts['student_id_change']['before'] == s['sid'] and acts['student_id_change']['after'] == sid
    assert any(c['field'] == 'last_name' and c['after'] == 'Reyes-Ñuñez' for c in acts['student_info_edit']['changes'])
    # section masterlist, regform screen + print, SOA list, cashier records all read live
    login_as(client, 'registrar')
    ml = client.get('/admin/sections/%d/masterlist' % world['sections']['1A']).get_data(as_text=True)
    if 'REYES' not in ml:              # masterlist lists Enrolling / Enrolled only
        dbx.x("UPDATE applicants SET application_status='Enrolling' WHERE applicant_id=%s", (s['applicant_id'],))
        ml = client.get('/admin/sections/%d/masterlist' % world['sections']['1A']).get_data(as_text=True)
    assert 'REYES-ÑUÑEZ' in ml and sid in ml
    assert sid in client.get('/admin/registration/forms/%d' % s['form_id']).get_data(as_text=True)
    pr = client.get('/admin/registration/forms/%d/print' % s['form_id']).get_data(as_text=True)
    assert 'REYES-ÑUÑEZ' in pr.upper() and sid in pr
    login_as(client, 'accounting')
    soa = client.get('/accounting/enrollment-finance/statements?q=' + sid).get_data(as_text=True)
    assert 'Reyes-Ñuñez' in soa and '&lt;' not in soa.split('Reyes')[0][-5:]
    # the student logs in with the same e-mail / password as before
    su = dbx.one("SELECT email FROM student_users WHERE id=%s", (s['student_user_id'],))
    assert su['email'] == s['email']


def test_f3_duplicate_id_and_missing_reason_are_refused(client, dbx, world):
    a = with_id(dbx, student_in(dbx, world), new_id(dbx))
    b = with_id(dbx, student_in(dbx, world), new_id(dbx))
    login_as(client, 'admin')
    r = client.post(TOOLS + '/student/%d/edit' % b['applicant_id'], data={'old_student_id': a['sid'], 'reason': 'merge records'})
    assert 'already used by another student' in said(client, r)
    assert dbx.one("SELECT old_student_id FROM applicants WHERE applicant_id=%s", (b['applicant_id'],))['old_student_id'] == b['sid']
    r = client.post(TOOLS + '/student/%d/edit' % b['applicant_id'], data={'old_student_id': new_id(dbx), 'reason': ''})
    assert 'reason' in said(client, r).lower()
    r = client.post(TOOLS + '/student/%d/edit' % b['applicant_id'], data={'old_student_id': 'X123', 'reason': 'wrong format'})
    assert 'P followed by 9 digits' in said(client, r)
    # a hand-typed ID is never generated again for a new student
    from website.auth import _generate_student_id
    from conftest import _raw_conn, DB_NAME
    seq = int(a['sid'][5:]) - 1
    dbx.x("INSERT INTO system_settings (setting_key, setting_value) VALUES ('current_enrollment_year','2099') "
          "ON DUPLICATE KEY UPDATE setting_value='2099'")
    dbx.x("INSERT INTO system_settings (setting_key, setting_value) VALUES ('last_sequence_number', %s) "
          "ON DUPLICATE KEY UPDATE setting_value=%s", (str(seq), str(seq)))
    conn = _raw_conn(DB_NAME)
    cur = conn.cursor(dictionary=True)
    try:
        assert _generate_student_id(cur) != a['sid']
    finally:
        conn.rollback()
        conn.close()


def test_f3_concurrent_edits_cannot_take_one_id(app, dbx, world):
    """Two staff save the same new ID for two students at the same moment: one wins, one is refused."""
    import threading
    a = with_id(dbx, student_in(dbx, world), new_id(dbx))
    b = with_id(dbx, student_in(dbx, world), new_id(dbx))
    target = new_id(dbx)
    out, barrier = [], threading.Barrier(2)

    def worker(s):
        with app.app_context():
            from website import db
            from website.admin_tools import student_edit as se
            from website.admin_tools.common import Actor, AdminToolError
            try:
                barrier.wait()
                se.edit_student(Actor('Reg', 'registrar'), s['applicant_id'], {'old_student_id': target}, 'race test')
                db.session.commit()
                out.append('ok')
            except AdminToolError:
                db.session.rollback()
                out.append('refused')
            finally:
                db.session.remove()
    ts = [threading.Thread(target=worker, args=(s,)) for s in (a, b)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert sorted(out) == ['ok', 'refused']
    assert dbx.one("SELECT COUNT(*) n FROM applicants WHERE old_student_id=%s", (target,))['n'] == 1


def test_f3_osa_guidance_cashier_cannot_edit(client, dbx, world):
    s = with_id(dbx, student_in(dbx, world), new_id(dbx))
    for role in ('osa', 'guidance', 'cashier', 'accounting'):
        login_as(client, role)
        r = client.post(TOOLS + '/student/%d/edit' % s['applicant_id'], data={'last_name': 'Hacked', 'reason': 'x' * 20})
        assert dbx.one("SELECT last_name FROM applicants WHERE applicant_id=%s", (s['applicant_id'],))['last_name'] == 'Dela Cruz'


# =============================================================================== F4 section transfer
def test_f4_transfer_on_a_finalized_form(client, dbx, world):
    s = finalized(client, dbx, world, section='1A')
    dbx.x("UPDATE applicants SET application_status='Enrolling' WHERE applicant_id=%s", (s['applicant_id'],))
    login_as(client, 'registrar', name='Reg One')
    r = client.post(TOOLS + '/student/%d/transfer-section' % s['applicant_id'],
                    data={'section_id': world['sections']['1B'], 'reason': 'Work schedule', 'move_lines': 'block'})
    assert r.status_code == 302, flashes(client)
    assert dbx.one("SELECT section_id FROM applicants WHERE applicant_id=%s", (s['applicant_id'],))['section_id'] == world['sections']['1B']
    f = dbx.one("SELECT section_id, status FROM registration_forms WHERE id=%s", (s['form_id'],))
    assert f == {'section_id': world['sections']['1B'], 'status': 'finalized'}
    assert {r['section_id'] for r in dbx.q("SELECT section_id FROM registration_form_subjects WHERE registration_form_id=%s",
                                            (s['form_id'],))} == {world['sections']['1B']}
    assert dbx.one("SELECT 1 x FROM registration_form_changes WHERE registration_form_id=%s AND action='section_transfer'", (s['form_id'],))
    au = json.loads(dbx.one("SELECT details FROM enrollment_audit_log WHERE applicant_id=%s AND action='section_transfer'",
                            (s['applicant_id'],))['details'])
    assert au['reason'] == 'Work schedule' and au['before']['section_id'] == world['sections']['1A']
    new_ml = client.get('/admin/sections/%d/masterlist' % world['sections']['1B']).get_data(as_text=True)
    old_ml = client.get('/admin/sections/%d/masterlist' % world['sections']['1A']).get_data(as_text=True)
    assert s['sid'] in new_ml and s['sid'] not in old_ml
    pr = client.get('/admin/registration/forms/%d/print' % s['form_id']).get_data(as_text=True)
    assert '1B' in pr


def test_f4_capacity_year_rule_and_archive(client, dbx, world):
    s = student_in(dbx, world, section='1A')
    dbx.x("UPDATE applicants SET application_status='Enrolling' WHERE applicant_id=%s", (s['applicant_id'],))
    other = student_in(dbx, world, section='1B')
    dbx.x("UPDATE applicants SET application_status='Enrolling' WHERE applicant_id=%s", (other['applicant_id'],))
    dbx.x("UPDATE sections SET max_students=1 WHERE id=%s", (world['sections']['1B'],))
    login_as(client, 'admin')
    r = client.post(TOOLS + '/student/%d/transfer-section' % s['applicant_id'], data={'section_id': world['sections']['1B'], 'reason': 'Test full'})
    assert 'is full' in said(client, r)
    r = client.post(TOOLS + '/student/%d/transfer-section' % s['applicant_id'], data={'section_id': world['sections']['2A'], 'reason': 'Wrong year'})
    assert 'override' in said(client, r)
    r = client.post(TOOLS + '/student/%d/transfer-section' % s['applicant_id'],
                data={'section_id': world['sections']['2A'], 'reason': 'Dean approved advanced placement', 'override': '1'})
    assert dbx.one("SELECT section_id FROM applicants WHERE applicant_id=%s", (s['applicant_id'],))['section_id'] == world['sections']['2A']
    dbx.x("INSERT INTO section_archives (section_id, is_archived, archived_by, archived_role, archived_at, reason) "
          "VALUES (%s,1,'t','registrar',NOW(),'t')",
          (world['sections']['1A'],))
    r = client.post(TOOLS + '/student/%d/transfer-section' % s['applicant_id'],
                data={'section_id': world['sections']['1A'], 'reason': 'Back to 1A', 'override': '1'})
    assert 'archived' in said(client, r)


# =============================================================================== F11 reopen after check-in
def _rate(app, world, residency, value):
    return run(app, lambda: svc().create_tuition_rate(A(*ACCT), {'residency': residency, 'rate_per_unit': str(value),
                                                                  'program_id': world['pid']}).id)


def test_f11_reopen_after_checkin_reassesses_and_keeps_payments(app, client, dbx, world):
    _rate(app, world, 'resident', 300)
    s = finalized(client, dbx, world)
    enroll_and_assess(dbx, s, world['t1'])
    tuition = dbx.one("SELECT a.id, a.total_amount FROM assessments a WHERE a.student_id=%s AND a.description LIKE 'Tuition%%'",
                      (s['applicant_id'],))
    assert tuition['total_amount'] == D('2400.00')                                   # 8 units x 300
    tok = run(app, lambda: svc().new_submission_token())
    pid, _ = run(app, lambda: svc().record_payment(A(*CASH), s['applicant_id'], tuition['id'], '1000',
                                                   svc().today_ph().strftime('%Y-%m-%d'), 'Cash',
                                                   receipt_number='OR-' + _uniq('f11'), token=tok))
    pays_before = dbx.q("SELECT id, amount_paid, receipt_number FROM payments WHERE student_id=%s ORDER BY id", (s['applicant_id'],))
    login_as(client, 'cashier')
    client.post('/admin/registration/forms/%d/reopen' % s['form_id'], data={'reason': 'cashier try'})
    assert dbx.one("SELECT status FROM registration_forms WHERE id=%s", (s['form_id'],))['status'] == 'finalized'
    login_as(client, 'registrar', name='Reg One')
    client.post('/admin/registration/forms/%d/reopen' % s['form_id'], data={'reason': 'Drop PE 1 (medical)'})
    assert dbx.one("SELECT status FROM registration_forms WHERE id=%s", (s['form_id'],))['status'] == 'draft', flashes(client)
    flag = dbx.one("SELECT * FROM regform_post_checkin_changes WHERE registration_form_id=%s", (s['form_id'],))
    assert flag and flag['resolved_at'] is None and flag['units_before'] == D('8.0')
    assert 'REGFORM changed after check-in' in client.get('/admin/registration/forms/%d' % s['form_id']).get_data(as_text=True)
    assert dbx.one("SELECT active FROM enrollment_checkins WHERE student_user_id=%s AND academic_term_id=%s",
                   (s['student_user_id'], world['t1']))['active'] == 1
    client.post('/admin/registration/forms/%d/classification' % s['form_id'],
                data={'classification': 'Irregular', 'reason': 'Drops PE 1'})
    client.post('/admin/registration/forms/%d/lines/%d/remove' % (s['form_id'], line_id(dbx, s['form_id'], full(world, 'PE 1'))))
    client.post('/admin/registration/forms/%d/finalize' % s['form_id'])
    f = dbx.one("SELECT status, total_units FROM registration_forms WHERE id=%s", (s['form_id'],))
    assert f['status'] == 'finalized' and f['total_units'] == D('6.0'), flashes(client)
    assert dbx.one("SELECT total_amount FROM assessments WHERE id=%s", (tuition['id'],))['total_amount'] == D('1800.00')
    flag = dbx.one("SELECT * FROM regform_post_checkin_changes WHERE registration_form_id=%s", (s['form_id'],))
    assert flag['resolved_at'] is not None and flag['units_after'] == D('6.0')
    adj = json.loads(dbx.one("SELECT details FROM finance_audit_log WHERE action='regform_reassessment' AND applicant_id=%s",
                             (s['applicant_id'],))['details'])
    assert D(adj['adjustment']) == D('-600.00')
    assert dbx.q("SELECT id, amount_paid, receipt_number FROM payments WHERE student_id=%s ORDER BY id", (s['applicant_id'],)) == pays_before
    sm = run(app, lambda: svc().summary(s['student_user_id'], world['t1']))
    assert sm['total_assessment'] == D('1800.00')
    acts = [r['action'] for r in dbx.q("SELECT action FROM registration_form_changes WHERE registration_form_id=%s ORDER BY id",
                                       (s['form_id'],))]
    assert 'reopen_after_checkin' in acts and acts[-1] == 'finalize'
    login_student(client, s['student_user_id'])
    client.post('/admin/registration/forms/%d/reopen' % s['form_id'], data={'reason': 'student'})
    assert dbx.one("SELECT status FROM registration_forms WHERE id=%s", (s['form_id'],))['status'] == 'finalized'


# =============================================================================== F8 Student Assistants
def test_f8_sa_enrolls_with_zero_down_payment_non_sa_blocked(app, client, dbx, world, clean_settings):
    dbx.x("INSERT INTO system_settings (setting_key, setting_value) VALUES ('enrollment_payment_policy','minimum') "
          "ON DUPLICATE KEY UPDATE setting_value='minimum'")
    dbx.x("INSERT INTO system_settings (setting_key, setting_value) VALUES ('enrollment_approval_min_payment','1000') "
          "ON DUPLICATE KEY UPDATE setting_value='1000'")
    sa = finalized(client, dbx, world)
    plain = finalized(client, dbx, world)
    for s in (sa, plain):
        dbx.x("UPDATE applicants SET application_status='Enrolling' WHERE applicant_id=%s", (s['applicant_id'],))
    login_as(client, 'cashier')
    client.post(SA_URL, data={'student_id': sa['sid'], 'term_id': world['t1']})
    assert not dbx.one("SELECT 1 x FROM student_assistants WHERE student_user_id=%s", (sa['student_user_id'],))
    login_as(client, 'accounting', name='Acct One')
    client.post(SA_URL, data={'student_id': sa['sid'], 'term_id': world['t1'], 'remarks': 'Library SA'})
    assert dbx.one("SELECT is_active FROM student_assistants WHERE student_user_id=%s AND academic_term_id=%s",
                   (sa['student_user_id'], world['t1']))['is_active'] == 1, flashes(client)
    assert dbx.one("SELECT 1 x FROM finance_audit_log WHERE action='student_assistant_tag' AND applicant_id=%s", (sa['applicant_id'],))

    def state(s):
        f = svc()
        return run(app, lambda: (f.check_policy(s['student_user_id'], world['t1'])[0],
                                 f.down_payment_checklist_state(s['student_user_id'], world['t1'])['state']))
    assert state(sa) == (True, 'waived') and state(plain) == (False, 'waiting')
    pend = client.get('/accounting/enrollment-finance/pending-down-payments?term_id=%d' % world['t1']).get_data(as_text=True)
    assert plain['sid'] in pend and sa['sid'] not in pend
    # badge on accounting, cashier, registrar and check-in screens and on the SOA
    for role, url in (('accounting', SA_URL), ('cashier', '/cashier/payment/%d' % sa['applicant_id']),
                      ('registrar', '/admin/registration/forms/%d' % sa['form_id']),
                      ('registrar', '/admin/enrollment-review/%d' % sa['applicant_id']),
                      ('accounting', '/admin/student/statement/%d' % sa['applicant_id'])):
        login_as(client, role)
        r = client.get(url)
        if r.status_code == 404:
            continue
        assert 'sa-badge' in r.get_data(as_text=True), (role, url)
    # check-in: the SA passes with no payment, the other student is still blocked
    from website.checkin import service as ck

    def checkin(s):
        def go():
            ck.approve_item(A(*REG), s['applicant_id'], world['t1'], 'documents')
            return ck.check_in(A(*REG), s['applicant_id'], world['t1'])
        return run(app, go)
    assert checkin(sa)['checkin'] is not None
    with pytest.raises(ck.CheckinError):
        checkin(plain)
    # tuition is still assessed for the SA; untagging restores the rule, payments untouched
    assert dbx.one("SELECT COUNT(*) n FROM enrollment_assessments WHERE student_user_id=%s", (sa['student_user_id'],))['n'] == 1
    row = dbx.one("SELECT id FROM student_assistants WHERE student_user_id=%s", (sa['student_user_id'],))
    login_as(client, 'accounting', name='Acct One')
    client.post(SA_URL, data={'action': 'untag', 'sa_id': row['id'], 'reason': 'Contract ended'})
    assert dbx.one("SELECT is_active FROM student_assistants WHERE id=%s", (row['id'],))['is_active'] == 0
    assert dbx.one("SELECT 1 x FROM finance_audit_log WHERE action='student_assistant_untag' AND applicant_id=%s", (sa['applicant_id'],))


# =============================================================================== F10 delete student
def _paid_student(app, client, dbx, world):
    _rate(app, world, 'resident', 300)
    s = finalized(client, dbx, world)
    enroll_and_assess(dbx, s, world['t1'])
    t = dbx.one("SELECT id FROM assessments WHERE student_id=%s AND description LIKE 'Tuition%%'", (s['applicant_id'],))
    tok = run(app, lambda: svc().new_submission_token())
    run(app, lambda: svc().record_payment(A(*CASH), s['applicant_id'], t['id'], '500', svc().today_ph().strftime('%Y-%m-%d'),
                                          'Cash', receipt_number='OR-' + _uniq('del'), token=tok))
    return s


@pytest.fixture()
def legacy_delete(dbx):
    """2026-12-E: a student with payments is now archived, not deleted (flag delete_block_with_payments, ON by
    default). These two tests keep covering the hard-delete mechanics behind the flag switched OFF."""
    dbx.x("INSERT INTO system_settings (setting_key, setting_value) VALUES ('delete_block_with_payments', '0') "
          "ON DUPLICATE KEY UPDATE setting_value = '0'")
    yield
    dbx.x("DELETE FROM system_settings WHERE setting_key = 'delete_block_with_payments'")


def test_f10_delete_with_payments_needs_second_confirmation_and_archives(app, client, dbx, world, legacy_delete):
    s = _paid_student(app, client, dbx, world)
    keep = finalized(client, dbx, world)
    seq = dbx.one("SELECT setting_value v FROM system_settings WHERE setting_key='last_sequence_number'")
    login_as(client, 'registrar')
    r = client.post(TOOLS + '/student/%d/delete' % s['applicant_id'], data={'confirm_text': s['sid'], 'reason': 'Duplicate account'})
    assert dbx.one("SELECT 1 x FROM applicants WHERE applicant_id=%s", (s['applicant_id'],))
    login_as(client, 'admin', name='Admin One')
    page = client.get(TOOLS + '/student/%d/delete' % s['applicant_id']).get_data(as_text=True)
    assert 'data-money-warning' in page and 'payments' in page
    r = client.post(TOOLS + '/student/%d/delete' % s['applicant_id'], data={'confirm_text': s['sid'], 'reason': 'Duplicate account'})
    assert 'second confirmation' in said(client, r) and dbx.one("SELECT 1 x FROM applicants WHERE applicant_id=%s", (s['applicant_id'],))
    r = client.post(TOOLS + '/student/%d/delete' % s['applicant_id'], data={'confirm_text': 'wrong', 'reason': 'Duplicate account',
                                                                       'confirm_money': '1'})
    assert 'exactly' in said(client, r)
    r = client.post(TOOLS + '/student/%d/delete' % s['applicant_id'], data={'confirm_text': s['sid'], 'reason': 'Duplicate account',
                                                                       'confirm_money': '1'})
    for t, col in (('applicants', 'student_user_id'), ('student_users', 'id'), ('registration_forms', 'student_user_id'),
                   ('enrollment_assessments', 'student_user_id'), ('enrollment_checkins', 'student_user_id')):
        assert not dbx.one("SELECT 1 x FROM %s WHERE %s=%%s" % (t, col), (s['student_user_id'],)), t
    assert not dbx.one("SELECT 1 x FROM payments WHERE student_id=%s", (s['applicant_id'],))
    arch = dbx.one("SELECT * FROM deleted_student_archive WHERE student_user_id=%s", (s['student_user_id'],))
    assert arch and arch['had_payments'] == 1 and arch['reason'] == 'Duplicate account' and arch['deleted_by'] == 'Admin One'
    payload = json.loads(arch['payload'])
    assert payload['applicants'][0]['applicant_id'] == s['applicant_id'] and payload['payments']
    assert dbx.one("SELECT 1 x FROM enrollment_audit_log WHERE action='student_deleted'")
    assert dbx.one("SELECT 1 x FROM applicants WHERE applicant_id=%s", (keep['applicant_id'],))          # others untouched
    assert dbx.one("SELECT setting_value v FROM system_settings WHERE setting_key='last_sequence_number'") == seq
    login_as(client, 'accounting')
    page = client.get('/accounting/enrollment-finance/statements?q=' + s['sid']).get_data(as_text=True)
    rows = re.sub(r'value="%s"|\?q=%s' % (s['sid'], s['sid']), '', page)       # the search box and its print / export links repeat it
    assert s['sid'] not in rows


def test_f10_forced_error_mid_delete_changes_nothing(app, client, dbx, world, legacy_delete):
    s = _paid_student(app, client, dbx, world)
    counts = {t: dbx.one("SELECT COUNT(*) n FROM %s" % t)['n'] for t in ('applicants', 'payments', 'assessments',
                                                                          'registration_forms', 'deleted_student_archive')}
    from website.admin_tools import delete_student as ds
    from website.admin_tools.common import Actor
    with pytest.raises(RuntimeError):
        run(app, lambda: ds.delete(Actor('Admin', 'admin'), s['applicant_id'], s['sid'], 'forced failure test',
                                   money_confirmed=True, fail_after='payments'))
    assert counts == {t: dbx.one("SELECT COUNT(*) n FROM %s" % t)['n'] for t in counts}


# =============================================================================== F12 Garciano filter
def test_f12_garciano_filter_totals_add_up(app, client, dbx, world):
    _rate(app, world, 'resident', 300)
    _rate(app, world, 'non_resident', 400)
    g = finalized(client, dbx, world)
    ng = finalized(client, dbx, world)
    dbx.x("UPDATE applicants SET permanent_address_city_municipality='Lipa City' WHERE applicant_id=%s", (ng['applicant_id'],))
    for s in (g, ng):
        enroll_and_assess(dbx, s, world['t1'])
    from website.finance import statement as st

    def rows(res):
        return run(app, lambda: st.statements({'course': world['title'], 'residency': res}))
    allr, gr, ngr = rows(''), rows('garciano'), rows('non_garciano')
    ids = lambda rs: {r[0]['applicant_id'] for r in rs}
    assert ids(gr) == {g['applicant_id']} and ids(ngr) == {ng['applicant_id']} and ids(allr) == ids(gr) | ids(ngr)
    tot = lambda rs: st.grand_totals(rs)['charges']
    assert tot(gr) + tot(ngr) == tot(allr) and tot(ngr) - tot(gr) == D('800.00')       # 8 units x (400 - 300)
    login_as(client, 'cashier')
    pr = client.get('/accounting/enrollment-finance/statements',
                    query_string={'print': '1', 'residency': 'garciano', 'course': world['title']})
    html = pr.get_data(as_text=True)
    assert g['sid'] in html and ng['sid'] not in html and 'Garciano' in html
    csv = client.get('/accounting/enrollment-finance/statements',
                     query_string={'export': 'csv', 'residency': 'non_garciano', 'course': world['title']})
    assert ng['sid'] in csv.get_data(as_text=True) and g['sid'] not in csv.get_data(as_text=True)


# =============================================================================== F2 irregular masterlist
def test_f2_irregular_masterlist(client, dbx, world):
    reg = finalized(client, dbx, world)
    irr = student_in(dbx, world, section='1A')
    with_id(dbx, irr, new_id(dbx))
    login_as(client, 'registrar', name='Reg One')
    fid = create(client, irr, world['t1'])
    client.post('/admin/registration/forms/%d/classification' % fid, data={'classification': 'Irregular', 'reason': 'Transferee'})
    page = client.get(TOOLS + '/irregular-masterlist?term_id=%d' % world['t1']).get_data(as_text=True)
    assert irr['sid'] in page and reg['sid'] not in page and 'Transferee' in page
    assert irr['sid'] not in client.get(TOOLS + '/irregular-masterlist?term_id=%d&status=finalized' % world['t1']).get_data(as_text=True)
    assert irr['sid'] not in client.get(TOOLS + '/irregular-masterlist?term_id=%d' % world['t2']).get_data(as_text=True)
    pr = client.get(TOOLS + '/irregular-masterlist?print=1&term_id=%d' % world['t1']).get_data(as_text=True)
    assert irr['sid'] in pr and 'PADRE GARCIA POLYTECHNIC COLLEGE' in pr
    from openpyxl import load_workbook
    x = client.get(TOOLS + '/irregular-masterlist?export=xlsx&term_id=%d' % world['t1'])
    ws = load_workbook(io.BytesIO(x.data)).active
    assert irr['sid'] in [c.value for c in ws['B']]
    # live data: a name edit shows at once
    r = client.post(TOOLS + '/student/%d/edit' % irr['applicant_id'], data={'last_name': 'Zamora'})
    assert 'Zamora' in client.get(TOOLS + '/irregular-masterlist?term_id=%d' % world['t1']).get_data(as_text=True)
    login_as(client, 'dean')
    assert client.get(TOOLS + '/irregular-masterlist?term_id=%d' % world['t1']).status_code == 200
    login_as(client, 'cashier')
    assert client.get(TOOLS + '/irregular-masterlist').status_code == 302


# =============================================================================== F1 form settings
def _settings_post(client, tab, overrides=None, editable='1'):
    from website import form_settings as fs
    data = {'tab': tab, 'form_editable': editable}
    for f in fs.fields(tab):
        data['v__' + f.key] = '1'
        data['r__' + f.key] = '1' if f.required else '0'
        data['e__' + f.key] = '1'
    for sec, _ in fs.SECTIONS[tab]:
        data['v__section:' + sec] = '1'
    data.update(overrides or {})
    return client.post(TOOLS + '/form-settings', data=data)


def test_f1_hidden_field_and_upload_then_back_on(client, dbx, world, clean_settings):
    login_as(client, 'admin', name='Admin One')
    _settings_post(client, 'admission', {'v__religion': '0'})
    _settings_post(client, 'uploads', {'v__shs_diploma_file_input': '0'})
    assert dbx.one("SELECT 1 x FROM enrollment_audit_log WHERE action='form_settings'")
    acct = new_account(dbx)
    student_login(client, acct)
    data = application_form(world, 'Hidden' + _uniq('x')[-5:])
    data.pop('religion'); data.pop('shs_diploma_file_input')
    client.post('/submit_application', data=data, content_type='multipart/form-data')
    a = dbx.one("SELECT religion, shs_diploma_file FROM applicants WHERE student_user_id=%s", (acct['student_user_id'],))
    assert a and a['religion'] == 'N/A' and a['shs_diploma_file'] is None, flashes(client)
    # a hand-posted value of a hidden field is ignored
    acct2 = new_account(dbx)
    student_login(client, acct2)
    data = application_form(world, 'Forged' + _uniq('x')[-5:])
    data['religion'] = 'Posted anyway'
    client.post('/submit_application', data=data, content_type='multipart/form-data')
    assert dbx.one("SELECT religion FROM applicants WHERE student_user_id=%s", (acct2['student_user_id'],))['religion'] == 'N/A'
    # back ON: required again
    login_as(client, 'admin')
    _settings_post(client, 'admission')
    acct3 = new_account(dbx)
    student_login(client, acct3)
    data = application_form(world, 'Again' + _uniq('x')[-5:])
    data.pop('religion')
    client.post('/submit_application', data=data, content_type='multipart/form-data')
    assert not dbx.one("SELECT 1 x FROM applicants WHERE student_user_id=%s", (acct3['student_user_id'],))
    assert 'Religion' in flashes(client)
    # existing applications still show their stored values on the staff screen
    login_as(client, 'admin')
    aid = dbx.one("SELECT applicant_id FROM applicants WHERE student_user_id=%s", (acct['student_user_id'],))['applicant_id']
    assert client.get('/admin/application/view/%d' % aid).status_code == 200


def test_f1_optional_field_and_editing_switch(client, dbx, world, clean_settings):
    login_as(client, 'admin')
    _settings_post(client, 'admission', {'r__place_of_birth': '0'})
    acct = new_account(dbx)
    student_login(client, acct)
    data = application_form(world, 'Opt' + _uniq('x')[-5:])
    data['place_of_birth'] = ''
    client.post('/submit_application', data=data, content_type='multipart/form-data')
    assert dbx.one("SELECT 1 x FROM applicants WHERE student_user_id=%s", (acct['student_user_id'],)), flashes(client)
    s = make_student(dbx, {'title': world['title']}, status='Pending')
    login_as(client, 'admin')
    _settings_post(client, 'admission', {'e__citizenship': '0'}, editable='0')
    login_student(client, s['student_user_id'])
    html = client.get('/edit-application/%d' % s['applicant_id']).get_data(as_text=True)
    assert 'data-form-locked' in html
    client.post('/edit-application/%d' % s['applicant_id'], data=edit_data(s, world, mobile_number='09990001111'))
    assert dbx.one("SELECT mobile_number FROM applicants WHERE applicant_id=%s", (s['applicant_id'],))['mobile_number'] == '09170000000'
    login_as(client, 'admin')
    _settings_post(client, 'admission', {'e__citizenship': '0'}, editable='1')
    login_student(client, s['student_user_id'])
    client.post('/edit-application/%d' % s['applicant_id'], data=edit_data(s, world, mobile_number='09990001111',
                                                                           citizenship='Martian'))
    row = dbx.one("SELECT mobile_number, citizenship FROM applicants WHERE applicant_id=%s", (s['applicant_id'],))
    assert row == {'mobile_number': '09990001111', 'citizenship': 'Filipino'}


def test_f1_registrar_only_enrollment_form(client, dbx, clean_settings):
    login_as(client, 'registrar')
    _settings_post(client, 'admission', {'v__religion': '0'})
    assert dbx.one("SELECT is_visible FROM form_field_settings WHERE form_key='admission' AND field_key='religion'")['is_visible'] == 1
    _settings_post(client, 'enrollment', {'v__facebook_account': '0'})
    assert dbx.one("SELECT is_visible FROM form_field_settings WHERE form_key='enrollment' AND field_key='facebook_account'")['is_visible'] == 0
    for role in ('cashier', 'osa', 'guidance'):
        login_as(client, role)
        assert client.get(TOOLS + '/form-settings').status_code == 302


# =============================================================================== F9 PSGC / Garciano
def test_f9_misspelled_city_refused_and_dropdown_saved(client, dbx, world):
    acct = new_account(dbx)
    student_login(client, acct)
    data = application_form(world, 'Typo' + _uniq('x')[-5:])
    data['permanent_address_city_municipality'] = 'Padre Garsia'
    client.post('/submit_application', data=data, content_type='multipart/form-data')
    assert not dbx.one("SELECT 1 x FROM applicants WHERE student_user_id=%s", (acct['student_user_id'],))
    assert 'Philippine Standard Geographic Code' in flashes(client)
    from website import psgc
    pg = next(c for c in psgc.province_file('0410')['c'] if c['n'] == 'Padre Garcia')
    castillo = next(b for b in pg['b'] if b[1] == 'Castillo')
    data = application_form(world, 'Psgc' + _uniq('x')[-5:])
    for k in ('permanent_address_street_barangay', 'permanent_address_city_municipality', 'permanent_address_province'):
        data.pop(k)
    data.update({'addr_region': '04', 'addr_province': '0410', 'addr_city': pg['c'], 'addr_barangay': castillo[0],
                 'addr_street': 'Purok 3'})
    client.post('/submit_application', data=data, content_type='multipart/form-data')
    a = dbx.one("SELECT applicant_id, permanent_address_street_barangay s, permanent_address_city_municipality c, "
                "permanent_address_province p FROM applicants WHERE student_user_id=%s", (acct['student_user_id'],))
    assert (a['s'], a['c'], a['p']) == ('Purok 3, Castillo', 'Padre Garcia', 'Batangas'), flashes(client)
    ad = dbx.one("SELECT * FROM applicant_addresses WHERE applicant_id=%s", (a['applicant_id'],))
    assert ad['city_code'] == pg['c'] and ad['barangay_name'] == 'Castillo'
    data['addr_barangay'] = '000000000'                            # a forged barangay
    data.update({k: v for k, v in application_form(world, 'x').items() if k.endswith('_file_input')})      # fresh files: the first POST closed them
    acct2 = new_account(dbx)
    student_login(client, acct2)
    client.post('/submit_application', data=data, content_type='multipart/form-data')
    assert not dbx.one("SELECT 1 x FROM applicants WHERE student_user_id=%s", (acct2['student_user_id'],))


def test_f9_no_existing_student_changes_group(app, dbx):
    from website.garciano import is_garciano, text_rule, garciano_sql, address_row
    from sqlalchemy import text

    def go():
        from website import db
        rows = db.session.execute(text("SELECT a.applicant_id, a.permanent_address_city_municipality, " + garciano_sql('a') +
                                       " AS q FROM applicants a")).mappings().all()
        return [(r['applicant_id'], text_rule(r['permanent_address_city_municipality']),
                 is_garciano(dict(r), address=address_row(r['applicant_id'])), bool(r['q'])) for r in rows]
    for aid, old, new, sql in run(app, go):
        assert old == new == sql, aid


# =============================================================================== authorization sweep (new routes)
@pytest.mark.parametrize('role', ['osa', 'guidance', 'cashier', 'student', 'anonymous'])
def test_new_post_routes_change_nothing_without_the_role(client, dbx, world, role):
    s = with_id(dbx, student_in(dbx, world, section='1A'), new_id(dbx))
    before = dbx.one("SELECT last_name, old_student_id, section_id FROM applicants WHERE applicant_id=%s", (s['applicant_id'],))
    if role == 'student':
        login_student(client, s['student_user_id'])
    elif role == 'anonymous':
        with client.session_transaction() as ss:
            ss.clear()
    else:
        login_as(client, role)
    for url, data in ((TOOLS + '/student/%d/edit' % s['applicant_id'], {'last_name': 'X', 'old_student_id': new_id(dbx), 'reason': 'xxxxxxxx'}),
                      (TOOLS + '/student/%d/transfer-section' % s['applicant_id'], {'section_id': world['sections']['1B'], 'reason': 'xxxxxxxx'}),
                      (TOOLS + '/student/%d/delete' % s['applicant_id'], {'confirm_text': s['sid'], 'reason': 'xxxxxxxxxxxx', 'confirm_money': '1'}),
                      (TOOLS + '/form-settings', {'tab': 'admission', 'v__religion': '0'}),
                      (SA_URL, {'student_id': s['sid']})):
        r = client.post(url, data=data)
        assert r.status_code in (302, 303), (role, url, r.status_code)
    assert dbx.one("SELECT last_name, old_student_id, section_id FROM applicants WHERE applicant_id=%s", (s['applicant_id'],)) == before
    assert not dbx.one("SELECT 1 x FROM student_assistants WHERE student_user_id=%s", (s['student_user_id'],))
    assert dbx.one("SELECT is_visible FROM form_field_settings WHERE form_key='admission' AND field_key='religion'")['is_visible'] == 1


def test_csrf_required_on_new_routes(csrf_app, dbx, world):
    s = with_id(dbx, student_in(dbx, world), new_id(dbx))
    c = csrf_app.test_client()
    login_as(c, 'admin')
    r = c.post(TOOLS + '/student/%d/edit' % s['applicant_id'], data={'last_name': 'NoToken'})
    assert r.status_code in (302, 400)
    assert dbx.one("SELECT last_name FROM applicants WHERE applicant_id=%s", (s['applicant_id'],))['last_name'] != 'NoToken'
