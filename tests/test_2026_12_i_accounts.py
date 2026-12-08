"""Round 2026-12-I, 3.1: Registered Accounts - Edit."""
import json
import threading

import pytest
from werkzeug.security import generate_password_hash

from conftest import DB, login_as, login_student, make_student
from h_helpers import flashes, uniq

LIST = '/admin/registered-accounts'


def account(dbx, kind='new', sid=None, verified=1):
    email = uniq('acc') + '@example.com'
    i = dbx.x("INSERT INTO student_users (email, password, is_verified, student_type, old_student_id) VALUES (%s,%s,%s,%s,%s)",
              (email, generate_password_hash('Student123!'), verified, kind, sid))
    return {'id': i, 'email': email}


def row(dbx, i):
    return dbx.one("SELECT * FROM student_users WHERE id=%s", (i,))


def save(client, i, **form):
    data = dict({'email': 'x@example.com', 'student_type': 'new', 'is_verified': '1', 'old_student_id': ''}, **form)
    r = client.post('%s/%d/edit' % (LIST, i), data=data)
    return r, flashes(client)


@pytest.fixture()
def staff(client):
    login_as(client, 'registrar')
    return client


def test_edit_every_field_is_saved_and_audited_without_secrets(dbx, staff):
    a = account(dbx, verified=0)
    dbx.x("UPDATE student_users SET otp_code='123456', otp_expiry=NOW(), reset_token='SECRETTOKEN' WHERE id=%s", (a['id'],))
    dbx.x("INSERT INTO form_drafts (student_user_id, form_key, data) VALUES (%s,'admission','{}')", (a['id'],))
    before = row(dbx, a['id'])
    new = uniq('fixed') + '@gmail.com'
    page = staff.get(LIST + '?q=' + a['email']).get_data(as_text=True)
    assert 'data-edit-account="%d"' % a['id'] in page
    r, msg = save(staff, a['id'], email='  %s ' % new, student_type='old', old_student_id=' p209900001 ', is_verified='1', q='abc')
    assert r.status_code == 302 and r.headers['Location'].endswith('?q=abc')
    assert 'Account saved' in msg
    now = row(dbx, a['id'])
    assert (now['email'], now['student_type'], now['old_student_id'], now['is_verified']) == (new, 'old', 'P209900001', 1)
    assert now['password'] == before['password']
    assert now['otp_code'] is None and now['reset_token'] is None              # they were sent to the old address
    assert dbx.one("SELECT COUNT(*) n FROM form_drafts WHERE student_user_id=%s", (a['id'],))['n'] == 1
    log = dbx.one("SELECT * FROM enrollment_audit_log WHERE action='account_edit' AND student_user_id=%s", (a['id'],))
    d = {c['field']: (c['before'], c['after']) for c in json.loads(log['details'])['changes']}
    assert d['email'] == (a['email'], new) and d['is_verified'] == (False, True) and log['performed_role'] == 'registrar'
    assert 'SECRETTOKEN' not in log['details'] and 'pbkdf2' not in log['details'] and 'scrypt' not in log['details']


@pytest.mark.parametrize('form,said', [
    ({'email': 'nonsense'}, 'valid e-mail'), ({'email': ''}, 'valid e-mail'), ({'email': 'a' * 260 + '@x.com'}, 'valid e-mail'),
    ({'student_type': 'boss'}, 'student type'), ({'is_verified': '7'}, 'account status'),
    ({'student_type': 'old', 'old_student_id': ''}, 'Student ID must'), ({'student_type': 'old', 'old_student_id': '2024-1'}, 'Student ID must'),
])
def test_wrong_input_changes_nothing(dbx, staff, form, said):
    a = account(dbx)
    before = row(dbx, a['id'])
    _, msg = save(staff, a['id'], **form)
    assert said in msg and row(dbx, a['id']) == before


def test_email_and_id_must_be_unique_on_both_tables(dbx, staff, program):
    other, a = account(dbx, 'old', 'P209900050'), account(dbx)
    s = make_student(dbx, program)
    dbx.x("UPDATE applicants SET old_student_id='P209900051' WHERE applicant_id=%s", (s['applicant_id'],))
    assert 'already used' in save(staff, a['id'], email=other['email'].upper())[1]
    assert 'already used' in save(staff, a['id'], email=a['email'], student_type='old', old_student_id='P209900050')[1]
    assert 'already used' in save(staff, a['id'], email=a['email'], student_type='old', old_student_id='P209900051')[1]
    assert row(dbx, a['id'])['student_type'] == 'new'


def test_untouched_values_are_kept_and_old_to_new_removes_the_id(dbx, staff):
    a = account(dbx, 'new', 'P209900060')                      # a new student whose application was removed
    assert 'No change' in save(staff, a['id'], email=a['email'])[1]
    assert row(dbx, a['id'])['old_student_id'] == 'P209900060'
    b = account(dbx, 'old', 'P209900061')
    save(staff, b['id'], email=b['email'])
    assert (row(dbx, b['id'])['student_type'], row(dbx, b['id'])['old_student_id']) == ('new', None)


def test_account_with_a_form_and_a_stale_page_are_refused(dbx, staff, program):
    s = make_student(dbx, program)
    _, msg = save(staff, s['student_user_id'], email='new1@example.com')
    assert 'submitted a form' in msg and row(dbx, s['student_user_id'])['email'] == s['email']
    assert 'no longer exists' in save(staff, 99999999)[1]
    a = account(dbx)
    assert 'changed since' in save(staff, a['id'], email='n2@example.com', seen='20000101000000')[1]
    assert row(dbx, a['id'])['email'] == a['email']


def test_roles_csrf_and_flag(dbx, client, csrf_app):
    a = account(dbx)
    url = '%s/%d/edit' % (LIST, a['id'])
    data = {'email': 'hacked@example.com', 'student_type': 'new', 'is_verified': '1'}
    login_as(client, 'admin')
    client.post(url, data=data)                                # no CSRF token
    assert row(dbx, a['id'])['email'] == a['email']
    csrf_app.config['WTF_CSRF_ENABLED'] = False
    for role in ('cashier', 'accounting', 'guidance', 'osa', 'president', 'dean'):
        login_as(client, role)
        for u in (url, url.replace('/edit', '/reset-link')):
            assert client.post(u, data=data).headers['Location'].endswith('/admin')
    login_student(client, a['id'])
    client.post(url, data=data)
    csrf_app.test_client().post(url, data=data)
    assert row(dbx, a['id'])['email'] == a['email']
    dbx.x("REPLACE INTO system_settings VALUES ('i1_registered_account_edit','0')")
    try:
        login_as(client, 'admin')
        assert 'data-edit-account' not in client.get(LIST).get_data(as_text=True)
        assert 'switched off' in save(client, a['id'])[1]
        assert row(dbx, a['id'])['email'] == a['email']
    finally:
        dbx.x("DELETE FROM system_settings WHERE setting_key='i1_registered_account_edit'")


def test_reset_link_goes_to_the_student_and_is_never_shown(dbx, staff, monkeypatch):
    from website import auth
    sent = []
    monkeypatch.setattr(auth, 'send_password_reset_email', lambda e, t: (sent.append((e, t)) or True, 'u'))
    a = account(dbx)
    r = staff.post('%s/%d/reset-link' % (LIST, a['id']))
    msg = flashes(staff)
    assert sent and sent[0][0] == a['email'] and sent[0][1] == row(dbx, a['id'])['reset_token']
    assert sent[0][1] not in msg and sent[0][1] not in r.get_data(as_text=True)
    log = dbx.one("SELECT details FROM enrollment_audit_log WHERE action='account_reset_link' AND student_user_id=%s", (a['id'],))
    assert sent[0][1] not in log['details']
    staff.post('%s/%d/reset-link' % (LIST, a['id']))           # again at once: the 60 s limit of the normal page
    assert len(sent) == 1 and 'wait' in flashes(staff).lower()
    assert staff.get('/reset-password/' + sent[0][1]).status_code == 200


def test_form_submitted_at_the_same_moment_wins(app, dbx, program):
    """The student's INSERT holds the account row; the staff save waits for it and is then refused."""
    a = account(dbx)
    d = DB()
    d.conn.autocommit = False
    d.x("INSERT INTO applicants (student_user_id, program_choice, last_name, first_name, date_of_birth, sex, civil_status, religion, "
        "citizenship, mobile_number, email_address, permanent_address_city_municipality, permanent_address_province, "
        "permanent_address_postal_code, date_of_application, academic_year, average_family_income, guardian_name, guardian_occupation, "
        "guardian_contact_number, senior_high_school_track_strand, senior_high_school_year_from, senior_high_school_year_to, agreements, "
        "final_submission_date) VALUES (%s,'x','R','A','2006-01-01','M','S','N','F','0','e','c','p','4',CURDATE(),'2026-2027','b','g','g','0',"
        "'S','1','2','yes',CURDATE())", (a['id'],))
    out = {}

    def go():
        c = app.test_client()
        login_as(c, 'admin')
        out['msg'] = save(c, a['id'], email='late@example.com')[1]
    t = threading.Thread(target=go)
    t.start()
    t.join(1.0)
    assert t.is_alive()                                        # waiting for the row
    d.conn.commit()
    t.join(20)
    d.close()
    assert 'submitted a form' in out['msg'] and row(dbx, a['id'])['email'] == a['email']


def test_two_staff_take_the_same_id(app, dbx):
    a, b, out = account(dbx), account(dbx), []

    def go(x):
        c = app.test_client()
        login_as(c, 'admin')
        out.append(save(c, x['id'], email=x['email'], student_type='old', old_student_id='P209900077')[1])
    ts = [threading.Thread(target=go, args=(x,)) for x in (a, b)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert dbx.one("SELECT COUNT(*) n FROM student_users WHERE old_student_id='P209900077'")['n'] == 1, out


def test_markup_in_an_email_is_escaped(dbx, staff):
    i = dbx.x("INSERT INTO student_users (email, password) VALUES (%s,'x')", ('"><script>alert(1)</script>@example.com',))
    assert '<script>alert(1)' not in staff.get(LIST).get_data(as_text=True)
    dbx.x("DELETE FROM student_users WHERE id=%s", (i,))
