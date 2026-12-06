"""2026-12 enrollment flow: A (the admission form stays editable until 'Enrolling', program
locked after the evaluation) and B (the "Others" SHS strand)."""

import json
import os

import pytest

from conftest import login_as, login_student, make_student, _uniq, ROOT
from test_phase3_regform import world, flashes                              # noqa: F401  (fixtures)
from test_phase9_acceptance import application_form, new_account, student_login

EDITABLE = ['Pending', 'In Review', 'Approved', 'Scheduled', 'Passed', 'Eligible for Enrollment']
LOCKED = ['Enrolling', 'Enrolled', 'Rejected', 'Failed', 'Dropped', 'Not Enrolled']


def edit_data(s, world, **over):
    d = {'program_choice': world['title'], 'last_name': 'Dela Cruz', 'first_name': 'Juan', 'middle_name': '',
         'date_of_birth': '2006-01-01', 'place_of_birth': 'Padre Garcia', 'sex': 'Male', 'civil_status': 'Single',
         'religion': 'None', 'citizenship': 'Filipino', 'mobile_number': '09170000000', 'email_address': s['email'],
         'permanent_address_street_barangay': 'Poblacion', 'permanent_address_city_municipality': 'Padre Garcia',
         'permanent_address_province': 'Batangas', 'permanent_address_postal_code': '4224',
         'guardian_name': 'Maria', 'guardian_occupation': 'None', 'guardian_contact_number': '09170000001',
         'senior_high_school': 'PGNHS', 'senior_high_school_address': 'Padre Garcia',
         'senior_high_school_track_strand': 'STEM', 'senior_high_school_year_from': '2022',
         'senior_high_school_year_to': '2024'}
    d.update(over)
    return d


def row(dbx, s):
    return dbx.one("SELECT application_status, program_choice, mobile_number, senior_high_school_track_strand "
                   "FROM applicants WHERE applicant_id=%s", (s['applicant_id'],))


def other_program(dbx):
    pid = _uniq('ab')
    title = 'AB Program ' + pid.upper()
    dbx.x("INSERT INTO programs (program_id, title, program_code, program_name) VALUES (%s,%s,%s,%s)", (pid, title, pid.upper(), title))
    return title


# ---------------------------------------------------------------------------
# A
# ---------------------------------------------------------------------------

@pytest.mark.parametrize('status', EDITABLE)
def test_student_can_edit_until_enrolling(client, dbx, world, status):
    s = make_student(dbx, {'title': world['title']}, status=status)
    login_student(client, s['student_user_id'])
    assert client.get('/edit-application/%d' % s['applicant_id']).status_code == 200
    client.post('/edit-application/%d' % s['applicant_id'], data=edit_data(s, world, mobile_number='09998887777'))
    assert row(dbx, s)['mobile_number'] == '09998887777', flashes(client)
    page = client.get('/application-status').get_data(as_text=True)
    if 'id="enrollment-returned"' not in page and status not in ('Passed',):          # Passed redirects to the enrollment form
        assert 'id="editApplicationBtn"' in page


@pytest.mark.parametrize('status', LOCKED)
def test_student_cannot_edit_from_enrolling_or_closed(client, dbx, world, status):
    s = make_student(dbx, {'title': world['title']}, status=status)
    login_student(client, s['student_user_id'])
    r = client.get('/edit-application/%d' % s['applicant_id'])
    assert r.status_code == 302 and 'cannot be edited' in flashes(client)
    client.post('/edit-application/%d' % s['applicant_id'], data=edit_data(s, world, mobile_number='09998887777'))
    assert row(dbx, s)['mobile_number'] == '09170000000'
    page = client.get('/application-status').get_data(as_text=True)
    assert 'id="editApplicationBtn"' not in page


def test_program_is_locked_after_evaluation_and_change_is_ignored(client, dbx, world):
    other = other_program(dbx)
    s = make_student(dbx, {'title': world['title']}, status='Scheduled')
    login_student(client, s['student_user_id'])
    html = client.get('/edit-application/%d' % s['applicant_id']).get_data(as_text=True)
    assert 'id="program_choice_locked"' in html and 'name="program_choice"' not in html
    client.post('/edit-application/%d' % s['applicant_id'], data=edit_data(s, world, program_choice=other, mobile_number='09111111111'))
    r = row(dbx, s)
    assert r['program_choice'] == world['title'] and r['mobile_number'] == '09111111111'
    assert 'program was not changed' in flashes(client)
    audit = dbx.one("SELECT details, performed_role FROM enrollment_audit_log WHERE action='student_edit_application' "
                    "AND applicant_id=%s ORDER BY id DESC LIMIT 1", (s['applicant_id'],))
    d = json.loads(audit['details'])
    assert audit['performed_role'] == 'student' and 'mobile_number' in d['fields'] and d['program_change_ignored']
    assert 'program_choice' not in d['fields'] and 'email_address' not in d['fields']        # unchanged fields are not listed
    assert d['after_evaluation'] is True
    # the admin view shows the notice
    login_as(client, 'admin', name='Admin One')
    page = client.get('/admin/application/view/%d' % s['applicant_id']).get_data(as_text=True)
    assert 'Edited by student after evaluation on' in page and 'mobile number' in page


def test_pending_student_may_still_change_program_and_no_notice(client, dbx, world):
    other = other_program(dbx)
    s = make_student(dbx, {'title': world['title']}, status='Pending')
    login_student(client, s['student_user_id'])
    client.post('/edit-application/%d' % s['applicant_id'], data=edit_data(s, world, program_choice=other))
    assert row(dbx, s)['program_choice'] == other
    login_as(client, 'admin')
    assert 'Edited by student after evaluation' not in client.get('/admin/application/view/%d' % s['applicant_id']).get_data(as_text=True)


def test_student_b_cannot_edit_student_a(client, dbx, world):
    a = make_student(dbx, {'title': world['title']}, status='Pending')
    b = make_student(dbx, {'title': world['title']}, status='Pending')
    login_student(client, b['student_user_id'])
    r = client.get('/edit-application/%d' % a['applicant_id'])
    assert r.status_code == 302 and 'permission' in flashes(client)
    client.post('/edit-application/%d' % a['applicant_id'], data=edit_data(a, world, mobile_number='09000000000'))
    assert row(dbx, a)['mobile_number'] == '09170000000'


# ---------------------------------------------------------------------------
# B
# ---------------------------------------------------------------------------

def test_new_application_with_others_strand_stores_the_typed_strand(client, dbx, world):
    acct = new_account(dbx)
    student_login(client, acct)
    data = application_form(world, 'Nina' + _uniq('x')[-5:])
    data.update({'senior_high_school_track_strand': 'OTHERS', 'senior_high_school_track_strand_other': '  Home  Economics '})
    client.post('/submit_application', data=data, content_type='multipart/form-data')
    a = dbx.one("SELECT applicant_id, senior_high_school_track_strand FROM applicants WHERE student_user_id=%s", (acct['student_user_id'],))
    assert a and a['senior_high_school_track_strand'] == 'Home Economics', flashes(client)
    # shown as typed on the admin view, the printable form, and pre-selected as Others on the edit form
    login_as(client, 'admin')
    assert 'Home Economics' in client.get('/admin/application/view/%d' % a['applicant_id']).get_data(as_text=True)
    assert 'Home Economics' in client.get('/admin/application/%d/print' % a['applicant_id']).get_data(as_text=True)
    student_login(client, acct)
    html = client.get('/edit-application/%d' % a['applicant_id']).get_data(as_text=True)
    assert 'value="OTHERS" selected' in html and 'value="Home Economics"' in html


@pytest.mark.parametrize('other', ['', '   ', 'x' * 101, '<script>alert(1)</script>', '@@@'])
def test_new_application_with_bad_others_strand_is_refused(client, dbx, world, other):
    acct = new_account(dbx)
    student_login(client, acct)
    data = application_form(world, 'Bad' + _uniq('x')[-5:])
    data.update({'senior_high_school_track_strand': 'OTHERS', 'senior_high_school_track_strand_other': other})
    client.post('/submit_application', data=data, content_type='multipart/form-data')
    assert not dbx.one("SELECT applicant_id FROM applicants WHERE student_user_id=%s", (acct['student_user_id'],))
    assert 'strand' in flashes(client).lower()


def test_edit_form_switches_strand_and_validates(client, dbx, world):
    s = make_student(dbx, {'title': world['title']}, status='Pending')       # stored strand: STEM
    login_student(client, s['student_user_id'])
    html = client.get('/edit-application/%d' % s['applicant_id']).get_data(as_text=True)
    assert 'value="STEM" selected' in html
    client.post('/edit-application/%d' % s['applicant_id'], data=edit_data(
        s, world, senior_high_school_track_strand='OTHERS', senior_high_school_track_strand_other=''))
    assert row(dbx, s)['senior_high_school_track_strand'] == 'STEM' and 'strand' in flashes(client).lower()
    client.post('/edit-application/%d' % s['applicant_id'], data=edit_data(
        s, world, senior_high_school_track_strand='OTHERS', senior_high_school_track_strand_other='Maritime'))
    assert row(dbx, s)['senior_high_school_track_strand'] == 'Maritime'


def test_edit_form_is_not_blocked_by_the_conditional_strand_box(client, dbx, world):
    """Regression (2026-12): after the admission form was passed, "Update Application" did
    nothing. Form Settings forced the hidden "Type your strand" box to be required, so the
    browser refused to submit with an unfocusable field; the wizard's own submit handler was
    never attached (its selector looked for the route name, not the form id)."""
    s = make_student(dbx, {'title': world['title']}, status='Passed')       # stored strand: STEM
    login_student(client, s['student_user_id'])
    html = client.get('/edit-application/%d' % s['applicant_id']).get_data(as_text=True)
    assert '<form id="editApplicationForm"' in html and ' novalidate' in html
    assert 'id="edit-addr-region"' in html
    # the "Others" box is flagged as conditionally required, and the form script owns validation
    assert 'data-ff-conditional="strand-other"' in html
    assert "document.getElementById('editApplicationForm')" in html
    assert 'edit_application_page"]' not in html
    js = open(os.path.join(ROOT, 'website', 'static', 'js', 'form_settings.js'), encoding='utf-8').read()
    assert 'data-ff-conditional' in js


def test_admin_new_applicant_strand_others(client, dbx, world):
    login_as(client, 'admin')
    html = client.get('/admin/add-application').get_data(as_text=True)
    assert 'name="senior_high_school_track_strand_other"' in html and 'value="OTHERS"' in html
