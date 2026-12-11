"""Faculty sign-in pages: teachers at /teachers-load/login; the administrator, deans and program
chairs at /teachers-load/admin. Each page refuses the other's accounts. The admin sidebar shows a
red count on Pending Approvals."""
import re

import pytest

from h_helpers import PASSWORD, flashes, make_program, make_user

TEACHER_PAGE, STAFF_PAGE = '/teachers-load/login', '/teachers-load/admin'


@pytest.fixture()
def people(dbx):
    program = make_program(dbx)
    return {
        'teacher': make_user(dbx, 'faculty', program_id=program['id']),
        'chair': make_user(dbx, 'program_chair', program_id=program['id']),
        'dean': make_user(dbx, 'dean', department='CCBA'),
        'admin': make_user(dbx, 'admin'),
    }


def sign_in(app, page, user):
    c = app.test_client()
    r = c.post(page, data={'email': user['username'], 'password': PASSWORD})
    return c, r


def signed_in(c):
    with c.session_transaction() as s:
        return '_user_id' in s


def test_staff_page_renders(client):
    html = client.get(STAFF_PAGE).get_data(as_text=True)
    assert 'Admin Sign In' in html and 'name="password"' in html
    assert TEACHER_PAGE not in html
    teacher = client.get(TEACHER_PAGE).get_data(as_text=True)
    assert STAFF_PAGE not in teacher and 'Admin Username' not in teacher


@pytest.mark.parametrize('who', ['chair', 'dean', 'admin'])
def test_staff_sign_in_only_on_the_admin_page(app, people, who):
    c, r = sign_in(app, TEACHER_PAGE, people[who])
    assert r.status_code == 302 and r.headers['Location'].endswith(STAFF_PAGE)
    assert not signed_in(c) and '/teachers-load/admin' in flashes(c)

    c, r = sign_in(app, STAFF_PAGE, people[who])
    assert r.status_code == 302 and '/faculty/' in r.headers['Location']
    assert signed_in(c)
    assert c.get('/teachers-load/logout').headers['Location'].endswith(STAFF_PAGE)


def test_teacher_signs_in_only_on_the_teacher_page(app, people):
    c, r = sign_in(app, STAFF_PAGE, people['teacher'])
    assert r.status_code == 302 and r.headers['Location'].endswith(TEACHER_PAGE)
    assert not signed_in(c)

    c, r = sign_in(app, TEACHER_PAGE, people['teacher'])
    assert r.status_code == 302 and '/faculty/dashboard' in r.headers['Location']
    assert c.get('/teachers-load/logout').headers['Location'].endswith(TEACHER_PAGE)


def badge(html):
    m = re.search(r'aria-label="(\d+) pending"', html)
    return int(m.group(1)) if m else 0


def test_pending_approvals_badge_counts_waiting_accounts(app, dbx, people):
    c, _ = sign_in(app, STAFF_PAGE, people['admin'])
    before = badge(c.get('/faculty/approvals').get_data(as_text=True))
    make_user(dbx, 'faculty', status='pending')
    make_user(dbx, 'faculty', status='pending')
    html = c.get('/faculty/approvals').get_data(as_text=True)
    assert badge(html) == before + 2
    assert 'bg-red-500' in html


def test_old_admin_load_addresses_redirect_to_teachers_load(app):
    c = app.test_client()
    assert c.get('/teachers-load/login').status_code == 200
    assert c.get('/teachers-load/admin').status_code == 200
    r = c.get('/admin-load/admin')
    assert r.status_code == 308 and r.headers['Location'].endswith('/teachers-load/admin')
    r = c.post('/admin-load/reset_password/abc?x=1')
    assert r.status_code == 308 and r.headers['Location'].endswith('/teachers-load/reset_password/abc?x=1')
    assert c.get('/teachers-load').headers['Location'].endswith('/teachers-load/login')
