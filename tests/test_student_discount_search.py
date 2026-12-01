"""2026-12: on /student/discount, staff search for the student by NAME (or ID).

The Add Student form used to accept only the student number. It now has a type-ahead
backed by /student/discount/search; the assignment itself also accepts a typed name when
it is unambiguous, and refuses an ambiguous one instead of guessing.
"""

import pytest

from conftest import login_as, _uniq
from test_phase3_regform import world, student_in, flashes                    # noqa: F401  (fixtures)


def enrolled_named(dbx, world, first, last):
    """An officially enrolled applicant with a recognisable name."""
    s = student_in(dbx, world)
    dbx.x("UPDATE applicants SET application_status='Enrolled', first_name=%s, last_name=%s "
          "WHERE applicant_id=%s", (first, last, s['applicant_id']))
    return s


def org(dbx):
    name = _uniq('Org').upper()
    dbx.x("INSERT INTO organization_discounts (name, discount_amount) VALUES (%s, 500)", (name,))
    return name


def assign(client, org_name, **fields):
    data = {'action': 'add_student_to_org', 'org_name': org_name}
    data.update(fields)
    return client.post('/student/discount', data=data, follow_redirects=True).get_data(as_text=True)


def test_typeahead_finds_an_enrolled_student_by_name_and_id(client, dbx, world):
    s = enrolled_named(dbx, world, 'Maria', 'Villanueva')
    login_as(client, 'cashier', name='Cash One')

    data = client.get('/student/discount/search?q=villan').get_json()
    hit = [x for x in data['students'] if x['id'] == s['applicant_id']]
    assert hit and hit[0]['name'] == 'Villanueva, Maria'

    student_id = 'A00001%d' % s['student_user_id']
    data = client.get('/student/discount/search?q=%s' % student_id).get_json()
    assert any(x['id'] == s['applicant_id'] for x in data['students'])


def test_search_lists_only_enrolled_students(client, dbx, world):
    s = student_in(dbx, world)                      # still Enrolling
    dbx.x("UPDATE applicants SET first_name='Wendy', last_name='Wagayway' WHERE applicant_id=%s",
          (s['applicant_id'],))
    login_as(client, 'accounting', name='Acct One')
    data = client.get('/student/discount/search?q=wagayway').get_json()
    assert all(x['id'] != s['applicant_id'] for x in data['students'])


def test_assign_the_student_picked_from_the_search_results(client, dbx, world):
    s = enrolled_named(dbx, world, 'Juanito', 'Magbanua')
    name = org(dbx)
    login_as(client, 'accounting', name='Acct One')
    page = assign(client, name, applicant_id=str(s['applicant_id']),
                  student_identifier='Magbanua, Juanito (A00001%d)' % s['student_user_id'])
    assert 'Added Juanito Magbanua' in page
    assert dbx.one("SELECT organization FROM applicants WHERE applicant_id=%s",
                   (s['applicant_id'],))['organization'] == name


def test_typing_a_full_name_assigns_when_it_is_unambiguous(client, dbx, world):
    s = enrolled_named(dbx, world, 'Zzyzx', 'Quux')
    name = org(dbx)
    login_as(client, 'cashier', name='Cash One')
    page = assign(client, name, student_identifier='Quux, Zzyzx')
    assert 'Added Zzyzx Quux' in page
    assert dbx.one("SELECT organization FROM applicants WHERE applicant_id=%s",
                   (s['applicant_id'],))['organization'] == name


def test_an_ambiguous_name_is_refused_not_guessed(client, dbx, world):
    a = enrolled_named(dbx, world, 'Ambrosia', 'Soliman')
    b = enrolled_named(dbx, world, 'Ambrose', 'Solivagant')
    name = org(dbx)
    login_as(client, 'accounting', name='Acct One')
    page = assign(client, name, student_identifier='Sol')
    assert 'Several enrolled students match' in page
    for applicant in (a, b):
        assert dbx.one("SELECT organization FROM applicants WHERE applicant_id=%s",
                       (applicant['applicant_id'],))['organization'] is None


def test_search_requires_an_accounting_or_cashier_session(client):
    assert client.get('/student/discount/search?q=juan').status_code == 403


def test_the_add_student_form_is_a_name_search(client, dbx, world):
    login_as(client, 'accounting', name='Acct One')
    page = client.get('/student/discount').get_data(as_text=True)
    assert 'Type a name or student ID' in page
    assert 'id="studentSearch"' in page and 'id="studentApplicantId"' in page
    assert '/student/discount/search' in page
