"""CR-1: Edit Admission Form / Edit Enrollment Form / Upload Files. Button, GET and POST always agree."""
import io
import json

import pytest

from conftest import login_as, login_student
from h_helpers import flashes, footprint, set_setting
from test_2026_12_h_cr4_undo import enrolled_with_partial_payment
from test_phase3_regform import student_in, world                                # noqa: F401
from test_phase4_finance import fees                                              # noqa: F401

KEYS = {'admission': 'admission_form_editable', 'enrollment': 'enrollment_form_editable', 'upload': 'enrolled_documents_upload'}
ELIGIBLE = 'Eligible for Enrollment'
STATUSES = ['Pending', 'Passed', ELIGIBLE, 'Enrolling', 'Enrolled']
CLOSED = ['Rejected', 'Failed', 'Dropped', 'Not Enrolled']
PDF = b'%PDF-1.4 test file'


@pytest.fixture()
def switches(dbx):
    def set_(**kw):
        for k, v in kw.items():
            set_setting(dbx, KEYS[k], '1' if v else '0')
    set_setting(dbx, 'h1_student_edit_extended', '1')
    set_(admission=1, enrollment=1, upload=1)
    yield set_
    set_setting(dbx, 'h1_student_edit_extended', '0')
    set_(admission=1, enrollment=1, upload=1)


def student(dbx, world, status):
    s = student_in(dbx, world, section='1A')
    dbx.x("UPDATE applicants SET application_status=%s, inventory_religion='Old', inventory_facebook_account='old.fb', "
          "enrollment_good_moral_filename='gm.pdf', enrollment_good_moral_file=%s, enrollment_good_moral_mimetype='application/pdf' "
          "WHERE applicant_id=%s", (status, PDF, s['applicant_id']))
    return s


def row(dbx, s):
    return dbx.one("SELECT * FROM applicants WHERE applicant_id=%s", (s['applicant_id'],))


def links(client):
    """The edit links of the student sidebar (a page that exists at every status)."""
    html = client.get('/student/clearance').get_data(as_text=True)
    assert 'data-student-sidebar' in html
    return 'id="ssb-edit-admission"' in html, 'id="ssb-edit-enrollment"' in html


def up(name='file.pdf'):
    return (io.BytesIO(b'%PDF-1.4 new file'), name)


@pytest.mark.parametrize('status', STATUSES + CLOSED)
@pytest.mark.parametrize('on', [True, False])
def test_admission_switch(client, dbx, world, switches, status, on):
    switches(admission=on)
    s = student(dbx, world, status)
    allowed = on and status in STATUSES
    login_student(client, s['student_user_id'])
    assert links(client)[0] is allowed
    url = '/edit-application/%d' % s['applicant_id']
    page = client.get('/application-status')
    if page.status_code == 200:                                   # 'Passed' is sent on to the enrollment form
        assert ('id="editApplicationBtn"' in page.get_data(as_text=True)) is allowed
    r = client.get(url)
    assert (r.status_code == 200) is allowed
    if not allowed:
        assert r.location.endswith('/application-status') and flashes(client)
    before = row(dbx, s)
    client.post(url, data={'religion': 'Changed', 'program_choice': 'Other program', 'enrollment_year_level': '4th Year', 'section_id': '1',
                           'old_student_id': 'HACK', 'senior_high_school_track_strand': 'ABM'})
    after = row(dbx, s)
    assert (after['religion'] == 'Changed') is allowed, flashes(client)
    if not allowed:
        assert after == before
    locked = ['application_status', 'enrollment_year_level', 'enrollment_semester', 'section_id', 'old_student_id', 'control_number']
    if status != 'Pending':
        locked.append('program_choice')
    assert [after[k] for k in locked] == [before[k] for k in locked]


@pytest.mark.parametrize('status', STATUSES + CLOSED)
@pytest.mark.parametrize('on', [True, False])
def test_enrollment_switch(client, dbx, world, switches, status, on):
    switches(enrollment=on)
    s = student(dbx, world, status)
    allowed = on and status in ('Enrolling', 'Enrolled')
    login_student(client, s['student_user_id'])
    assert links(client)[1] is allowed
    page = client.get('/application-status')
    if page.status_code == 200:
        assert ('id="editEnrollmentBtn"' in page.get_data(as_text=True)) is allowed
    r = client.get('/enrollment-form/%d' % s['applicant_id'])
    first_time = status in ('Passed', ELIGIBLE)                      # the FIRST submission is not an edit and has no switch
    assert (r.status_code == 200) is (allowed or first_time)
    if r.status_code == 200:
        html = r.get_data(as_text=True)
        assert ('/enrollment-form/%d/update' % s['applicant_id'] in html) is allowed
        assert ('name="year_level"' in html) is (not allowed)
    before = row(dbx, s)
    data = {'religion': 'New', 'facebook_account': 'new.fb', 'program_choice': 'Other', 'year_level': '4th Year', 'semester': 'X', 'section_id': '1'}
    client.post('/enrollment-form/%d/update' % s['applicant_id'], data=data)
    after = row(dbx, s)
    assert (after['inventory_religion'] == 'New') is allowed, flashes(client)
    if not allowed:
        assert after == before
    else:
        diff = {k for k in after if after[k] != before[k]}
        assert diff - {'last_updated_at'} == {'inventory_religion', 'inventory_facebook_account'}
        # an old tab that still posts the normal enrollment form ends on the same update-only path
        client.post('/submit-enrollment/%d' % s['applicant_id'], data=dict(data, religion='Tab'))
        again = row(dbx, s)
        assert again['inventory_religion'] == 'Tab' and {k for k in again if again[k] != before[k]} - {'last_updated_at'} == diff - {'last_updated_at'}


@pytest.mark.parametrize('status', ['Enrolling', 'Enrolled'])
def test_old_tabs_are_refused_when_the_switch_is_off(client, dbx, world, switches, status):
    switches(enrollment=0)
    s = student(dbx, world, status)
    login_student(client, s['student_user_id'])
    before = row(dbx, s)
    for url in ('/submit-enrollment/%d', '/submit-re-enrollment/%d'):
        client.post(url % s['applicant_id'], data={'religion': 'X', 'year_level': '3rd Year', 'program_choice': world['title']})
        assert row(dbx, s) == before and ('turned off' in (m := flashes(client)) or 'already submitted' in m)


@pytest.mark.parametrize('status', STATUSES + CLOSED)
@pytest.mark.parametrize('on', [True, False])
def test_upload_switch(client, dbx, world, switches, status, on):
    switches(upload=on)
    s = student(dbx, world, status)
    allowed = on and status in STATUSES
    login_student(client, s['student_user_id'])
    html = client.get('/student/documents').get_data(as_text=True)
    assert ('type="file"' in html) is allowed and 'On file: gm.pdf' in html              # files stay visible
    client.post('/student/documents', data={'doc_key': 'enrollment_good_moral', 'file': up('new.pdf')}, content_type='multipart/form-data')
    assert (row(dbx, s)['enrollment_good_moral_filename'] == 'new.pdf') is allowed
    kept = dbx.q("SELECT filename FROM document_history WHERE applicant_id=%s", (s['applicant_id'],))
    assert [k['filename'] for k in kept] == (['gm.pdf'] if allowed else [])
    png = (io.BytesIO(b'\x89PNG\r\n\x1a\n' + b'0' * 50), 'me.png')
    r = client.post('/edit-application/%d/update-photo' % s['applicant_id'], data={'photo': png}, content_type='multipart/form-data')
    assert (r.status_code == 200) is allowed, r.get_json()
    if status in CLOSED:
        return
    # the edit page: without the switch there is no file field, and a file posted anyway refuses the whole form
    page = client.get('/edit-application/%d' % s['applicant_id']).get_data(as_text=True)
    assert ('name="shs_card_file_input"' in page) is allowed and ('id="photoInput"' in page) is allowed
    client.post('/edit-application/%d' % s['applicant_id'], data={'religion': 'WithFile', 'senior_high_school_track_strand': 'ABM', 'shs_card_file_input': up('card.pdf')},
                content_type='multipart/form-data')
    a = row(dbx, s)
    assert (a['shs_card_filename'] == 'card.pdf') is allowed and (a['religion'] == 'WithFile') is allowed
    if status in ('Enrolling', 'Enrolled'):
        page = client.get('/enrollment-form/%d' % s['applicant_id']).get_data(as_text=True)
        assert ('type="file"' in page) is allowed
        client.post('/enrollment-form/%d/update' % s['applicant_id'], data={'religion': 'Inv', 'enrollment_cbs_file_input': up('cbs.pdf')}, content_type='multipart/form-data')
        a = row(dbx, s)
        assert (a['enrollment_cbs_filename'] == 'cbs.pdf') is allowed and (a['inventory_religion'] == 'Inv') is allowed


def test_enrolled_student_edits_everything_and_nothing_official_changes(app, client, dbx, world, fees, switches):
    s = enrolled_with_partial_payment(app, client, dbx, world)
    before = footprint(dbx, s)
    login_student(client, s['student_user_id'])
    html = client.get('/edit-application/%d' % s['applicant_id']).get_data(as_text=True)
    assert 'id="city-locked"' in html and 'Contact the Registrar' in html
    a = row(dbx, s)
    base = {'religion': 'Aglipayan', 'mobile_number': '09995550000', 'last_name': a['last_name'], 'senior_high_school_track_strand': 'ABM',
            'permanent_address_street_barangay': 'New street', 'permanent_address_city_municipality': a['permanent_address_city_municipality'],
            'permanent_address_province': a['permanent_address_province']}
    # another city: refused, nothing saved
    from website import psgc
    c = next(c for c in psgc.province_file('0410')['c'] if c['n'] != a['permanent_address_city_municipality'])
    client.post('/edit-application/%d' % s['applicant_id'], data=dict(base, permanent_address_city_municipality=c['n'], permanent_address_province='Batangas'))
    msg = flashes(client)
    assert 'Contact the Registrar' in msg and row(dbx, s) == a, msg
    codes = {'addr_region': '04', 'addr_province': '0410', 'addr_city': c['c'], 'addr_barangay': c['b'][0][0], 'addr_street': 'x'}
    client.post('/edit-application/%d' % s['applicant_id'], data=dict(base, **codes))
    assert 'Contact the Registrar' in flashes(client) and row(dbx, s) == a
    # same city: saved
    client.post('/edit-application/%d' % s['applicant_id'], data=base)
    flashes(client)
    client.post('/enrollment-form/%d/update' % s['applicant_id'], data={'facebook_account': 'me.fb', 'father_age': '-3', 'number_of_children': '4'})
    flashes(client)
    b = row(dbx, s)
    assert (b['religion'], b['mobile_number'], b['permanent_address_street_barangay'], b['inventory_facebook_account'], b['inventory_father_age'],
            b['inventory_number_of_children']) == ('Aglipayan', '09995550000', 'New street', 'me.fb', '0', '4')
    assert b['permanent_address_city_municipality'] == a['permanent_address_city_municipality']
    assert footprint(dbx, s) == before
    log = dbx.q("SELECT action, details, performed_role FROM enrollment_audit_log WHERE applicant_id=%s AND action LIKE 'student_edit%%' ORDER BY id", (s['applicant_id'],))
    assert [x['action'] for x in log] == ['student_edit_application', 'student_edit_enrollment'] and log[0]['performed_role'] == 'student'
    assert json.loads(log[0]['details'])['changes']['religion'] == [a['religion'], 'Aglipayan']
    assert json.loads(log[1]['details'])['changes']['inventory_facebook_account'] == ['', 'me.fb']
    login_as(client, 'registrar')
    for url in ('/admin/application/view/%d', '/admin/enrollment-review/%d'):
        html = client.get(url % s['applicant_id']).get_data(as_text=True)
        assert 'Edited by student on' in html and 'me.fb' in html, url


def test_city_is_not_locked_without_an_assessment(client, dbx, world, switches):
    s = student(dbx, world, 'Enrolling')
    login_student(client, s['student_user_id'])
    assert 'id="city-locked"' not in client.get('/edit-application/%d' % s['applicant_id']).get_data(as_text=True)


def test_another_student_cannot_edit(client, dbx, world, switches):
    a, b = student(dbx, world, 'Enrolled'), student(dbx, world, 'Enrolled')
    login_student(client, b['student_user_id'])
    before = row(dbx, a)
    for url, data in (('/enrollment-form/%d/update', {'religion': 'X'}), ('/edit-application/%d', {'religion': 'X'})):
        client.post(url % a['applicant_id'], data=data)
    assert row(dbx, a) == before


def test_settings_page_shows_three_switches_and_who_changed_them(client, dbx, switches):
    login_as(client, 'admin', name='Admin One')
    html = client.get('/admin/tools/form-settings').get_data(as_text=True)
    assert all('data-switch="%s" data-on="1"' % a in html for a in KEYS) and 'form_editable' not in html
    client.post('/admin/tools/form-settings/switch', data={'switch': 'upload', 'value': '0'})
    assert 'Upload Files is OFF' in flashes(client)
    html = client.get('/admin/tools/form-settings').get_data(as_text=True)
    assert 'data-switch="upload" data-on="0"' in html and 'Last changed by Admin One (admin) on' in html
    # saving a tab of field settings never touches the switches
    client.post('/admin/tools/form-settings', data={'tab': 'admission'})
    assert 'data-switch="admission" data-on="1"' in client.get('/admin/tools/form-settings').get_data(as_text=True)
    # registrar: enrollment and uploads, not admission; other roles nothing
    login_as(client, 'registrar', name='Reg One')
    client.post('/admin/tools/form-settings/switch', data={'switch': 'admission', 'value': '0'})
    assert 'administrator' in flashes(client)
    client.post('/admin/tools/form-settings/switch', data={'switch': 'enrollment', 'value': '0'})
    assert 'Edit Enrollment Form is OFF' in flashes(client)
    login_as(client, 'cashier')
    client.post('/admin/tools/form-settings/switch', data={'switch': 'enrollment', 'value': '1'})
    v = {r['setting_key']: r['setting_value'] for r in dbx.q("SELECT * FROM system_settings WHERE setting_key IN ('%s')" % "','".join(KEYS.values()))}
    assert (v[KEYS['admission']], v[KEYS['enrollment']], v[KEYS['upload']]) == ('1', '0', '0')


def test_flag_off_is_todays_behaviour(client, dbx, world, switches):
    set_setting(dbx, 'h1_student_edit_extended', '0')
    s = student(dbx, world, 'Enrolled')
    login_student(client, s['student_user_id'])
    before = row(dbx, s)
    assert links(client) == (False, False)
    assert client.get('/edit-application/%d' % s['applicant_id']).status_code == 302
    assert client.get('/enrollment-form/%d' % s['applicant_id']).status_code == 302
    client.post('/enrollment-form/%d/update' % s['applicant_id'], data={'religion': 'X'})
    assert row(dbx, s) == before
    s2 = student(dbx, world, 'Pending')
    switches(admission=0)
    login_student(client, s2['student_user_id'])
    html = client.get('/edit-application/%d' % s2['applicant_id']).get_data(as_text=True)
    assert 'data-form-locked' in html                                                 # read-only page, as before


def test_feature_flags_page_is_in_the_admin_menu(client):
    login_as(client, 'admin')
    html = client.get('/admin/tools/form-settings').get_data(as_text=True)
    assert 'id="featureFlagsMenu"' in html and 'id="switches-off-hint"' in html
    page = client.get('/admin/tools/feature-flags').get_data(as_text=True)
    assert 'h1_student_edit_extended' in page
    login_as(client, 'registrar')
    assert 'id="featureFlagsMenu"' not in client.get('/admin/tools/form-settings').get_data(as_text=True)
    assert client.get('/admin/tools/feature-flags').status_code == 302
