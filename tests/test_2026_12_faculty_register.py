"""Faculty self-registration (/teachers-load/register): only the expertise type is asked under
Professional & Educational Details, the expertise names are the readable ones, and the
password fields have a show/hide toggle. The OTP e-mail is replaced by a stub: nothing is sent."""
import pytest

from h_helpers import flashes, make_program, uniq

URL = '/teachers-load/register'


@pytest.fixture()
def sent(monkeypatch):
    calls = []
    monkeypatch.setattr('website.faculty.auth.routes.send_otp_email', lambda user: calls.append(user.email))
    return calls


def form(**extra):
    email = uniq('reg') + '@example.com'
    data = {'full_name': 'Reg Teacher', 'email': email, 'contact_number': '09123456789',
            'password': 'Teacher123!', 'password2': 'Teacher123!', 'expertise_type': 'GENED'}
    data.update(extra)
    return data


def test_page_shows_only_expertise_type_and_password_toggles(client):
    html = client.get(URL).get_data(as_text=True)
    for gone in ('baccalaureate_degree', 'baccalaureate_year_grad', 'highest_edu_attainment',
                 'highest_edu_year_grad', 'industry_experience', 'is_licensed'):
        assert 'name="%s"' % gone not in html
    assert 'name="expertise_type"' in html
    assert 'Professional Subject Teacher' in html and 'GenEd Subject Teacher' in html
    assert '>PROFED<' not in html and '>GENED<' not in html
    assert html.count('ri-eye-line') == 2


def test_gened_registration_creates_unverified_account(client, dbx, sent):
    data = form()
    r = client.post(URL, data=data)
    assert r.status_code == 302 and '/verify-otp' in r.headers['Location']
    row = dbx.one("SELECT status, expertise_type, program_id, baccalaureate_degree FROM users WHERE email=%s", (data['email'],))
    assert row['status'] == 'unverified' and row['expertise_type'] == 'GENED' and row['program_id'] is None
    assert row['baccalaureate_degree'] is None
    assert sent == [data['email']]


def test_professional_teacher_needs_a_program(client, dbx, sent):
    data = form(expertise_type='PROFED')
    r = client.post(URL, data=data)
    assert r.status_code == 200
    assert 'Professional Subject Teacher' in r.get_data(as_text=True)
    assert dbx.one("SELECT id FROM users WHERE email=%s", (data['email'],)) is None
    assert sent == []

    program = make_program(dbx)
    data = form(expertise_type='PROFED', major_program=program['id'])
    r = client.post(URL, data=data)
    assert r.status_code == 302, flashes(client)
    row = dbx.one("SELECT expertise_type, program_id FROM users WHERE email=%s", (data['email'],))
    assert row['expertise_type'] == 'PROFED' and row['program_id'] == program['id']
    assert sent == [data['email']]
