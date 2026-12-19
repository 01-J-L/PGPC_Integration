"""Round 4 (2026-11-30) security regressions: one test per confirmed finding.

R4-01 faculty accounts awaiting the dean's approval could sign in
R4-02 a sign-in kept the previous visitor's identity (student <-> staff on a shared PC)
R4-03 unlimited password guesses on every login page
R4-04 unlimited guesses of the 6-digit e-mail OTP
R4-05 forgot-password / resend-OTP told whether an address is registered
R4-06 flashed messages (with the typed e-mail) rendered unescaped on the reset pages
R4-07 faculty password-reset links could be used again
R4-08 no security headers
R4-09 CSRF still works over https with the new Referrer-Policy
"""
import re

import pytest
from werkzeug.security import generate_password_hash

from conftest import login_as, login_student, make_student, _uniq
from test_phase3_regform import flashes                                          # noqa: F401


@pytest.fixture(autouse=True)
def clean_throttle(dbx):
    def wipe():
        try:
            dbx.x("DELETE FROM auth_throttle")
        except Exception:          # table absent on pre-round-4 code (tests then fail, as they should)
            pass
    wipe()
    yield
    wipe()


def _staff(dbx, role='registrar', password='StaffPass123!', status='active', system='admission'):
    name = _uniq('u')
    uid = dbx.x("INSERT INTO users (username, email, password_hash, role, status, full_name, `system`, can_edit) "
                "VALUES (%s, %s, %s, %s, %s, %s, %s, 1)",
                (name, name + '@example.com', generate_password_hash(password), role, status, 'Staff ' + name, system))
    return {'id': uid, 'username': name, 'email': name + '@example.com', 'password': password}


def _session(client):
    with client.session_transaction() as s:
        return dict(s)


# ---------------------------------------------------------------------------
# R4-01
# ---------------------------------------------------------------------------

def test_r4_01_pending_faculty_cannot_sign_in(client, dbx):
    f = _staff(dbx, role='faculty', status='pending', system='faculty')
    r = client.post('/teachers-load/login', data={'email': f['email'], 'password': f['password']})
    assert r.status_code == 302 and 'awaiting approval' in flashes(client)
    assert '_user_id' not in _session(client)
    assert client.get('/faculty/dashboard').status_code == 302          # still anonymous


def test_r4_01_an_unapproved_account_is_signed_out_on_its_next_request(client, dbx):
    f = _staff(dbx, role='faculty', status='active', system='faculty')
    client.post('/teachers-load/login', data={'email': f['email'], 'password': f['password']})
    assert client.get('/faculty/dashboard').status_code == 200
    dbx.x("UPDATE users SET status='pending' WHERE id=%s", (f['id'],))   # e.g. approval withdrawn
    assert client.get('/faculty/dashboard').status_code == 302


def test_r4_01_approved_faculty_still_signs_in(client, dbx):
    f = _staff(dbx, role='faculty', status='active', system='faculty')
    r = client.post('/teachers-load/login', data={'email': f['email'], 'password': f['password']})
    assert r.status_code == 302 and r.location.endswith('/faculty/dashboard')


# ---------------------------------------------------------------------------
# R4-02
# ---------------------------------------------------------------------------

def test_r4_02_student_login_drops_a_staff_role_left_in_the_browser(client, dbx, program):
    st = make_student(dbx, program)
    login_as(client, 'registrar', name='Left Signed In')                  # registrar did not log out
    client.post('/student-login', data={'email': st['email'], 'password': 'Student123!'})
    s = _session(client)
    assert s.get('student_id') == st['student_user_id']
    assert 'user_role' not in s and 'user_id' not in s and 'can_edit_student' not in s
    assert client.get('/admin/dashboard').status_code == 302              # no registrar access


def test_r4_02_staff_login_drops_a_student_identity(client, dbx, program):
    st = make_student(dbx, program)
    staff = _staff(dbx)
    login_student(client, st['student_user_id'])
    client.post('/admin_login', data={'username': staff['username'], 'password': staff['password']})
    s = _session(client)
    assert s.get('user_role') == 'registrar' and 'student_id' not in s


def test_r4_02_faculty_login_drops_an_admission_session(client, dbx):
    f = _staff(dbx, role='faculty', status='active', system='faculty')
    login_as(client, 'cashier')
    client.post('/teachers-load/login', data={'email': f['email'], 'password': f['password']})
    s = _session(client)
    # security review 2026-12-18 (L-2): the stored id is "<id>:<password fingerprint>"
    assert 'user_role' not in s and str(s.get('_user_id')).split(':')[0] == str(f['id'])


# ---------------------------------------------------------------------------
# R4-03
# ---------------------------------------------------------------------------

def test_r4_03_student_login_locks_after_five_failures(client, dbx, program):
    st = make_student(dbx, program)
    for i in range(5):
        if i >= 3:
            # the 3rd failure starts a one-minute cooldown; let it pass so the
            # five-failure hard lock can still be exercised here
            dbx.x("UPDATE auth_throttle SET locked_until = NOW() - INTERVAL 1 SECOND "
                  "WHERE throttle_key LIKE 'login-cool-student:%%'")
        assert client.post('/student-login', data={'email': st['email'], 'password': 'wrong-password'}).status_code == 302
    r = client.post('/student-login', data={'email': st['email'], 'password': 'Student123!'})   # even the right one
    assert r.status_code == 429 and 'Too many attempts' in r.get_data(as_text=True)
    assert 'student_id' not in _session(client)
    # the counter stores a hash, never the address
    keys = [r['throttle_key'] for r in dbx.q("SELECT throttle_key FROM auth_throttle")]
    assert keys and not any(st['email'].split('@')[0] in k for k in keys)


def test_r4_03_student_login_has_a_one_minute_cooldown(client, dbx, program):
    st = make_student(dbx, program)
    for _ in range(3):
        assert client.post('/student-login', data={'email': st['email'], 'password': 'wrong-password'}).status_code == 302
    r = client.post('/student-login', data={'email': st['email'], 'password': 'Student123!'})
    body = r.get_data(as_text=True)
    assert r.status_code == 429 and 'Too many attempts' in body and 'minute' in body
    assert 'student_id' not in _session(client)


def test_r4_03_student_login_works_again_after_the_cooldown(client, dbx, program):
    st = make_student(dbx, program)
    for _ in range(3):
        client.post('/student-login', data={'email': st['email'], 'password': 'wrong-password'})
    dbx.x("UPDATE auth_throttle SET locked_until = NOW() - INTERVAL 1 SECOND "
          "WHERE throttle_key LIKE 'login-cool-student:%%'")
    r = client.post('/student-login', data={'email': st['email'], 'password': 'Student123!'})
    assert r.status_code == 302 and _session(client).get('student_id') == st['student_user_id']


def test_r4_03_a_successful_login_resets_the_counter(client, dbx, program):
    st = make_student(dbx, program)
    for _ in range(4):
        client.post('/student-login', data={'email': st['email'], 'password': 'wrong-password'})
    dbx.x("UPDATE auth_throttle SET locked_until = NOW() - INTERVAL 1 SECOND "
          "WHERE throttle_key LIKE 'login-cool-student:%%'")
    client.post('/student-login', data={'email': st['email'], 'password': 'Student123!'})
    assert _session(client).get('student_id') == st['student_user_id']
    assert dbx.one("SELECT COUNT(*) n FROM auth_throttle WHERE throttle_key LIKE 'login-student:%%'")['n'] == 0
    assert dbx.one("SELECT COUNT(*) n FROM auth_throttle WHERE throttle_key LIKE 'login-cool-student:%%'")['n'] == 0


@pytest.mark.parametrize('kind', ['staff', 'superadmin', 'faculty'])
def test_r4_03_staff_logins_lock_too(client, dbx, kind):
    if kind == 'staff':
        u = _staff(dbx); url, field, ident = '/admin_login', 'username', None
    elif kind == 'superadmin':
        u = _staff(dbx, role='superadmin'); url, field, ident = '/superadminlogin', 'username', None
    else:
        u = _staff(dbx, role='faculty', system='faculty'); url, field, ident = '/teachers-load/login', 'email', 'email'
    login = u[ident] if ident else u['username']
    for _ in range(5):
        client.post(url, data={field: login, 'password': 'wrong-password'})
    r = client.post(url, data={field: login, 'password': u['password']})
    assert r.status_code == 429
    s = _session(client)
    assert 'user_id' not in s and '_user_id' not in s


def test_r4_03_unknown_accounts_are_counted_like_real_ones(client):
    for _ in range(5):
        client.post('/admin_login', data={'username': 'no-such-user', 'password': 'x'})
    assert client.post('/admin_login', data={'username': 'no-such-user', 'password': 'x'}).status_code == 429


# ---------------------------------------------------------------------------
# R4-04
# ---------------------------------------------------------------------------

def _unverified(dbx, code='123456'):
    email = _uniq('otp') + '@example.com'
    suid = dbx.x("INSERT INTO student_users (email, password, is_verified, otp_code, otp_expiry, student_type) "
                 "VALUES (%s, %s, 0, %s, NOW() + INTERVAL 10 MINUTE, 'new')", (email, generate_password_hash('Student123!'), code))
    return email, suid


def test_r4_04_otp_is_void_after_five_wrong_codes(client, dbx):
    email, suid = _unverified(dbx)
    for guess in ('000001', '000002', '000003', '000004'):
        client.post('/verify-otp', data={'email_for_verification': email, 'otp_code': guess})
    assert dbx.one("SELECT otp_code FROM student_users WHERE id=%s", (suid,))['otp_code'] == '123456'
    r = client.post('/verify-otp', data={'email_for_verification': email, 'otp_code': '000005'})
    assert 'no longer valid' in r.get_data(as_text=True)
    assert dbx.one("SELECT otp_code, is_verified FROM student_users WHERE id=%s", (suid,)) == {'otp_code': None, 'is_verified': 0}
    client.post('/verify-otp', data={'email_for_verification': email, 'otp_code': '123456'})          # too late
    assert dbx.one("SELECT is_verified FROM student_users WHERE id=%s", (suid,))['is_verified'] == 0


def test_r4_04_right_code_within_the_limit_verifies(client, dbx):
    email, suid = _unverified(dbx)
    client.post('/verify-otp', data={'email_for_verification': email, 'otp_code': '999999'})
    client.post('/verify-otp', data={'email_for_verification': email, 'otp_code': '123456'})
    assert dbx.one("SELECT is_verified FROM student_users WHERE id=%s", (suid,))['is_verified'] == 1


def test_r4_04_faculty_otp_is_void_after_five_wrong_codes(app, client, dbx):
    f = _staff(dbx, role='faculty', status='unverified', system='faculty')
    dbx.x("UPDATE users SET otp='654321', otp_expiration=UTC_TIMESTAMP() + INTERVAL 10 MINUTE WHERE id=%s", (f['id'],))
    for guess in ('000001', '000002', '000003', '000004', '000005'):
        client.post('/teachers-load/verify-otp?email=' + f['email'], data={'otp': guess})
    assert dbx.one("SELECT otp, status FROM users WHERE id=%s", (f['id'],)) == {'otp': None, 'status': 'unverified'}


def test_r4_04_faculty_otp_uses_a_cryptographic_generator(app):
    from website.models import User
    with app.app_context():
        codes = {User().generate_otp() for _ in range(50)}
    assert all(len(c) == 6 and c.isdigit() for c in codes) and len(codes) > 40


# ---------------------------------------------------------------------------
# R4-05
# ---------------------------------------------------------------------------

def test_r4_05_forgot_password_gives_one_answer(client, dbx, program):
    st = make_student(dbx, program)
    client.post('/forgot-password', data={'email': st['email']})
    known = flashes(client)
    client.get('/forgot-password')                                           # consume the flash
    client.post('/forgot-password', data={'email': 'nobody-%s@example.com' % _uniq('x')})
    unknown = flashes(client)
    assert known == unknown and 'If that email address is registered' in known
    assert dbx.one("SELECT reset_token FROM student_users WHERE id=%s", (st['student_user_id'],))['reset_token']


def test_r4_05_resend_otp_gives_one_answer(client, dbx, monkeypatch):
    import website.auth as auth_mod
    monkeypatch.setattr(auth_mod, 'send_otp_email', lambda *a, **k: True)     # SMTP works, as in production
    email, _ = _unverified(dbx)
    client.post('/resend-otp', data={'email': email})
    a = flashes(client)
    client.get('/verify-otp')
    client.post('/resend-otp', data={'email': 'nobody-%s@example.com' % _uniq('x')})
    b = flashes(client)
    assert 'If an unverified account uses this address' in a and 'If an unverified account uses this address' in b
    assert 'No account found' not in a + b


def test_r4_05_reset_requests_have_a_one_minute_cooldown(client, dbx, program):
    st = make_student(dbx, program)
    assert client.post('/forgot-password', data={'email': st['email']}).status_code == 302
    r = client.post('/forgot-password', data={'email': st['email']})
    body = r.get_data(as_text=True)
    assert r.status_code == 429 and 'Please wait' in body and ('second' in body or 'minute' in body)


def test_r4_05_faculty_reset_requests_have_a_one_minute_cooldown(client, dbx):
    f = _staff(dbx, role='faculty', system='faculty')
    assert client.post('/teachers-load/reset_password_request',
                       data={'email': f['email']}).status_code == 302
    r = client.post('/teachers-load/reset_password_request', data={'email': f['email']})
    body = r.get_data(as_text=True)
    assert r.status_code == 429 and 'Please wait' in body and ('second' in body or 'minute' in body)


def test_r4_05_reset_mails_are_capped_per_address(client, dbx, program):
    st = make_student(dbx, program)
    for _ in range(5):
        # let the one-minute cooldown pass; the hourly cap is what this test covers
        dbx.x("UPDATE auth_throttle SET locked_until = NOW() - INTERVAL 1 SECOND "
              "WHERE throttle_key LIKE 'send-cool-reset-student:%%'")
        assert client.post('/forgot-password', data={'email': st['email']}).status_code == 302
    dbx.x("UPDATE auth_throttle SET locked_until = NOW() - INTERVAL 1 SECOND "
          "WHERE throttle_key LIKE 'send-cool-reset-student:%%'")
    assert client.post('/forgot-password', data={'email': st['email']}).status_code == 429


# ---------------------------------------------------------------------------
# R4-06
# ---------------------------------------------------------------------------

def test_r4_06_reset_page_messages_are_escaped(client):
    with client.session_transaction() as s:
        s['_flashes'] = [('danger', '<img src=x onerror=alert(1)>')]
    html = client.get('/forgot-password').get_data(as_text=True)
    assert '<img src=x onerror=alert(1)>' not in html and '&lt;img src=x onerror=alert(1)&gt;' in html


def test_r4_06_grading_chart_data_cannot_close_the_script_tag(app):
    import json
    from jinja2 import Environment
    src = open(app.root_path + '/templates/grading/faculty/dashboard.html', encoding='utf-8').read()
    expr = re.search(r'const labels = (\{\{.*?\}\});', src).group(1)
    out = Environment().from_string(expr).render(program_labels=json.dumps(['</script><script>alert(1)</script>']))
    assert '</script' not in out and json.loads(out) == ['</script><script>alert(1)</script>']


# ---------------------------------------------------------------------------
# R4-07
# ---------------------------------------------------------------------------

def test_r4_07_faculty_reset_link_works_once(app, client, dbx):
    f = _staff(dbx, role='faculty', status='active', system='faculty')
    from website.models import User
    with app.app_context():
        token = User.query.get(f['id']).get_reset_password_token()
    r = client.post('/teachers-load/reset_password/' + token, data={'password': 'NewPass123!', 'password2': 'NewPass123!'})
    assert 'reset successfully' in flashes(client)
    client.post('/teachers-load/reset_password/' + token, data={'password': 'Attacker1!', 'password2': 'Attacker1!'})
    assert 'invalid or expired' in flashes(client)
    from werkzeug.security import check_password_hash
    assert check_password_hash(dbx.one("SELECT password_hash h FROM users WHERE id=%s", (f['id'],))['h'], 'NewPass123!')


# ---------------------------------------------------------------------------
# R4-08 / R4-09
# ---------------------------------------------------------------------------

def test_r4_08_security_headers(client):
    h = client.get('/').headers
    assert h['X-Content-Type-Options'] == 'nosniff'
    assert h['X-Frame-Options'] == 'SAMEORIGIN'
    assert h['Referrer-Policy'] == 'strict-origin-when-cross-origin'
    assert "frame-ancestors 'self'" in h['Content-Security-Policy'] and "object-src 'none'" in h['Content-Security-Policy']
    assert 'camera=()' in h['Permissions-Policy']
    assert 'Strict-Transport-Security' not in h                      # plain http in tests


def test_r4_08_hsts_once_cookies_are_secure(app):
    app.config['SESSION_COOKIE_SECURE'] = True
    try:
        from website.security import init_app  # noqa: F401  (header reads request.is_secure too)
        r = app.test_client().get('/', base_url='https://localhost')
        assert r.headers['Strict-Transport-Security'].startswith('max-age=31536000')
    finally:
        app.config['SESSION_COOKIE_SECURE'] = False


def test_r4_09_csrf_over_https_with_same_origin_referer(csrf_app, dbx, program):
    st = make_student(dbx, program)
    c = csrf_app.test_client()
    html = c.get('/student-login', base_url='https://localhost').get_data(as_text=True)
    token = re.search(r'name="csrf-token" content="([^"]+)"', html).group(1)
    data = {'email': st['email'], 'password': 'Student123!', 'csrf_token': token}
    # what a browser sends under Referrer-Policy: strict-origin-when-cross-origin (same origin = full URL)
    ok = c.post('/student-login', data=data, base_url='https://localhost', headers={'Referer': 'https://localhost/student-login'})
    assert ok.status_code == 302 and _session(c).get('student_id') == st['student_user_id']
    c2 = csrf_app.test_client()
    html = c2.get('/student-login', base_url='https://localhost').get_data(as_text=True)
    token = re.search(r'name="csrf-token" content="([^"]+)"', html).group(1)
    bad = c2.post('/student-login', data={**data, 'csrf_token': token}, base_url='https://localhost',
                  headers={'Referer': 'https://evil.example/'})
    assert 'student_id' not in _session(c2) and bad.status_code in (302, 400)


def test_r4_session_cookie_age_is_capped(app):
    assert app.permanent_session_lifetime.total_seconds() <= 24 * 3600
    assert app.config['REMEMBER_COOKIE_HTTPONLY'] is True
