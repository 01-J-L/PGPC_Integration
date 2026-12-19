"""The administrator moves between the enrollment admin (/admin) and the Teachers Load admin
(/teachers-load/admin) with one button, without signing in again; both stay signed in."""
from h_helpers import PASSWORD, make_user

TO_FACULTY, TO_ADMISSION = '/teachers-load/switch-to-teachers-load', '/teachers-load/switch-to-admission'


def _faculty_signed_in(c):
    with c.session_transaction() as s:
        # security review 2026-12-18 (L-2): Flask-Login now stores "<id>:<password fingerprint>"
        uid = s.get('_user_id')
        return str(uid).split(':')[0] if uid else uid


def test_round_trip_from_admission(app, dbx):
    admin = make_user(dbx, 'admin', system='admission')
    c = app.test_client()
    c.post('/admin_login', data={'username': admin['username'], 'password': PASSWORD})
    assert 'switchToTeachersLoad' in c.get('/admin/dashboard').get_data(as_text=True)

    r = c.get(TO_FACULTY)
    assert r.status_code == 302 and '/faculty/' in r.headers['Location']
    assert str(_faculty_signed_in(c)) == str(admin['id'])
    assert 'switchToAdmission' in c.get(r.headers['Location']).get_data(as_text=True)

    r = c.get(TO_ADMISSION)
    assert r.status_code == 302 and r.headers['Location'].endswith('/admin/dashboard')
    assert c.get('/admin/dashboard').status_code == 200
    assert str(_faculty_signed_in(c)) == str(admin['id'])      # still signed in on both sides


def test_round_trip_from_teachers_load(app, dbx):
    admin = make_user(dbx, 'admin', system='admission')
    c = app.test_client()
    c.post('/teachers-load/admin', data={'email': admin['username'], 'password': PASSWORD})
    r = c.get(TO_ADMISSION)
    assert r.headers['Location'].endswith('/admin/dashboard')
    assert c.get('/admin/dashboard').status_code == 200


def test_others_cannot_switch(app, dbx):
    registrar = make_user(dbx, 'registrar', system='admission')
    c = app.test_client()
    c.post('/admin_login', data={'username': registrar['username'], 'password': PASSWORD})
    assert 'switchToTeachersLoad' not in c.get('/admin/dashboard').get_data(as_text=True)
    c.get(TO_FACULTY)
    assert not _faculty_signed_in(c)

    dean = make_user(dbx, 'dean', department='CCBA')
    d = app.test_client()
    d.post('/teachers-load/admin', data={'email': dean['username'], 'password': PASSWORD})
    d.get(TO_ADMISSION)
    with d.session_transaction() as s:
        assert not s.get('user_role')
    # nobody signed in at all
    assert not _faculty_signed_in(app.test_client())
