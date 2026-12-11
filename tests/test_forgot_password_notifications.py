"""The forgot-password e-mail has its own admin switch, independent of the bulk
student-mail switch, and its send cooldown is kept on the server so a back
navigation or a brand-new browser session cannot send another e-mail early."""
import pytest
from werkzeug.security import generate_password_hash

from conftest import login_as, make_student, _uniq
from test_phase3_regform import flashes

MANAGED_KEYS = (
    'email_trigger_student',
    'email_trigger_admin',
    'email_trigger_notes',
    'email_trigger_announcements',
    'email_trigger_forgot_password',
    'issuance_of_receipt',
)


def _set(dbx, key, value):
    dbx.x("INSERT INTO system_settings (setting_key, setting_value) VALUES (%s, %s) "
          "ON DUPLICATE KEY UPDATE setting_value = %s", (key, value, value))


def _get(dbx, key):
    row = dbx.one("SELECT setting_value FROM system_settings WHERE setting_key=%s", (key,))
    return row['setting_value'] if row else None


def _unverified(dbx):
    email = _uniq('otp') + '@example.com'
    suid = dbx.x("INSERT INTO student_users (email, password, is_verified, otp_code, otp_expiry, student_type) "
                 "VALUES (%s, %s, 0, '123456', NOW() + INTERVAL 10 MINUTE, 'new')",
                 (email, generate_password_hash('Student123!')))
    return email, suid


@pytest.fixture(autouse=True)
def clean_state(dbx):
    """Throttle rows and any edits to the notification switches are undone, so the
    module cannot leak settings into the rest of the suite."""
    settings = [r for r in dbx.q("SELECT setting_key, setting_value FROM system_settings")
                if r['setting_key'] in MANAGED_KEYS]
    content = dbx.q("SELECT content_key, content_value FROM page_content")

    def wipe():
        dbx.x("DELETE FROM auth_throttle")
        placeholders = ','.join(['%s'] * len(MANAGED_KEYS))
        dbx.x("DELETE FROM system_settings WHERE setting_key IN (%s)" % placeholders, MANAGED_KEYS)
        for row in settings:
            dbx.x("INSERT INTO system_settings (setting_key, setting_value) VALUES (%s, %s)",
                  (row['setting_key'], row['setting_value']))
        dbx.x("DELETE FROM page_content")
        for row in content:
            dbx.x("INSERT INTO page_content (content_key, content_value) VALUES (%s, %s)",
                  (row['content_key'], row['content_value']))

    wipe()
    yield
    wipe()


def test_manage_content_shows_a_separate_forgot_password_switch(client, dbx):
    login_as(client, 'admin')
    html = client.get('/admin/manage-contact-content').get_data(as_text=True)
    assert 'name="email_trigger_forgot_password"' in html
    assert 'Forgot Password Emails' in html


def test_the_switch_is_saved_without_turning_off_the_bulk_student_mail(client, dbx):
    login_as(client, 'admin')
    data = {r['content_key']: (r['content_value'] or '')
            for r in dbx.q("SELECT content_key, content_value FROM page_content")}
    data.update({
        'email_trigger_student': 'true',
        'email_trigger_admin': 'true',
        'email_trigger_notes': 'true',
        'email_trigger_announcements': 'true',
        'issuance_of_receipt': 'true',
        # email_trigger_forgot_password omitted: the checkbox was unticked
    })
    assert client.post('/admin/manage-contact-content', data=data).status_code == 302
    assert _get(dbx, 'email_trigger_student') == 'true'
    assert _get(dbx, 'email_trigger_forgot_password') == 'false'

    data['email_trigger_forgot_password'] = 'true'
    assert client.post('/admin/manage-contact-content', data=data).status_code == 302
    assert _get(dbx, 'email_trigger_student') == 'true'
    assert _get(dbx, 'email_trigger_forgot_password') == 'true'


def test_reset_link_is_sent_when_the_bulk_student_switch_is_off(client, dbx, program, monkeypatch):
    import website.auth as auth_mod
    sent = []
    monkeypatch.setattr(auth_mod, 'send_password_reset_email',
                        lambda email, token: (sent.append((email, token)) or (True, 'http://reset')))
    _set(dbx, 'email_trigger_student', 'false')
    _set(dbx, 'email_trigger_forgot_password', 'true')
    st = make_student(dbx, program)

    assert client.post('/forgot-password', data={'email': st['email']}).status_code == 302
    assert sent and sent[0][0] == st['email']
    assert dbx.one("SELECT reset_token FROM student_users WHERE id=%s",
                   (st['student_user_id'],))['reset_token']


def test_switching_forgot_password_off_blocks_the_link_even_with_student_mail_on(
        client, dbx, program, monkeypatch):
    import website.auth as auth_mod
    sent = []
    monkeypatch.setattr(auth_mod, 'send_password_reset_email',
                        lambda email, token: (sent.append((email, token)) or (True, 'http://reset')))
    _set(dbx, 'email_trigger_student', 'true')
    _set(dbx, 'email_trigger_forgot_password', 'false')
    st = make_student(dbx, program)

    assert client.post('/forgot-password', data={'email': st['email']}).status_code == 302
    assert not sent
    assert dbx.one("SELECT reset_token FROM student_users WHERE id=%s",
                   (st['student_user_id'],))['reset_token'] is None
    assert 'currently unavailable' in flashes(client)


def test_forgot_password_cooldown_is_server_side(app, dbx, program, monkeypatch):
    import website.auth as auth_mod
    monkeypatch.setattr(auth_mod, 'send_password_reset_email', lambda *a, **k: (True, 'http://reset'))
    _set(dbx, 'email_trigger_forgot_password', 'true')
    st = make_student(dbx, program)

    first = app.test_client()
    assert first.post('/forgot-password', data={'email': st['email']}).status_code == 302

    # A different cookie jar stands in for the back button / a new tab: the
    # cooldown must still be there because it lives in the database.
    second = app.test_client()
    r = second.post('/forgot-password', data={'email': st['email']})
    body = r.get_data(as_text=True)
    assert r.status_code == 429
    assert 'Please wait' in body and ('second' in body or 'minute' in body)
    assert dbx.one("SELECT COUNT(*) AS n FROM auth_throttle "
                   "WHERE throttle_key LIKE 'send-cool-reset-student:%%'")['n'] >= 1


def test_resend_otp_cooldown_is_server_side(app, dbx, monkeypatch):
    import website.auth as auth_mod
    monkeypatch.setattr(auth_mod, 'send_otp_email', lambda *a, **k: True)
    email, _suid = _unverified(dbx)

    first = app.test_client()
    assert first.post('/resend-otp', data={'email': email}).status_code == 302

    second = app.test_client()
    r = second.post('/resend-otp', data={'email': email})
    assert r.status_code == 429
    assert 'Please wait' in r.get_data(as_text=True)
    assert dbx.one("SELECT COUNT(*) AS n FROM auth_throttle "
                   "WHERE throttle_key LIKE 'send-cool-otp-student:%%'")['n'] >= 1


def test_the_switch_also_covers_the_faculty_reset_page(client, dbx):
    _set(dbx, 'email_trigger_forgot_password', 'false')
    r = client.post('/teachers-load/reset_password_request', data={'email': 'staff@example.com'})
    assert r.status_code == 200
    assert 'currently unavailable' in r.get_data(as_text=True)
    assert dbx.one("SELECT COUNT(*) AS n FROM auth_throttle "
                   "WHERE throttle_key LIKE 'send-cool-reset-faculty:%%'")['n'] == 0
