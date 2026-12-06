"""Enrolled students can upload documents on My Documents, controlled by the
'Document Uploads' switch on Student Form Settings."""
import io

import pytest
from werkzeug.datastructures import MultiDict

from conftest import login_as, login_student, make_student

TOOLS = '/admin/tools'
PDF = b'%PDF-1.4\n1 0 obj<<>>endobj\ntrailer<<>>\n%%EOF'
SETTING = 'enrolled_documents_upload'


@pytest.fixture(autouse=True)
def clean_switch(dbx):
    def wipe():
        dbx.x("DELETE FROM system_settings WHERE setting_key=%s", (SETTING,))
        dbx.x("DELETE FROM enrollment_audit_log WHERE action='form_settings' AND details LIKE %s",
              ('%enrolled_uploads%',))
    wipe()
    yield
    wipe()


def _upload(client, key='enrollment_good_moral'):
    return client.post('/student/documents',
                       data={'doc_key': key, 'file': (io.BytesIO(PDF), 'gm.pdf')},
                       content_type='multipart/form-data')


def _filename(dbx, s):
    row = dbx.one("SELECT enrollment_good_moral_filename AS f FROM applicants WHERE applicant_id=%s",
                  (s['applicant_id'],))
    return row['f']


def _set_switch(client, on):
    # The browser posts the hidden "0" first and the checkbox "1" second.
    data = MultiDict([('tab', 'documents'), ('documents_upload', '0')])
    if on:
        data.add('documents_upload', '1')
    return client.post(TOOLS + '/form-settings', data=data)


def test_form_settings_has_a_document_uploads_tab(client, dbx):
    login_as(client, 'admin')
    r = client.get(TOOLS + '/form-settings?tab=documents')
    assert r.status_code == 200
    html = r.get_data(as_text=True)
    assert 'Document Uploads' in html
    assert 'Enrolled students may upload documents' in html
    assert 'name="documents_upload"' in html


def test_enrolled_student_can_upload_by_default(client, dbx, program):
    s = make_student(dbx, program, status='Enrolled')
    login_student(client, s['student_user_id'])

    page = client.get('/student/documents').get_data(as_text=True)
    assert 'documents can only be changed' not in page
    assert 'name="doc_key"' in page

    assert _upload(client).status_code == 302
    assert _filename(dbx, s) == 'gm.pdf'


def test_turning_the_switch_off_blocks_an_enrolled_student_and_turning_it_on_restores_it(
        client, dbx, program):
    s = make_student(dbx, program, status='Enrolled')

    login_as(client, 'admin')
    assert _set_switch(client, False).status_code == 302
    assert dbx.one("SELECT setting_value v FROM system_settings WHERE setting_key=%s",
                   (SETTING,))['v'] == '0'
    assert dbx.one("SELECT performed_by FROM enrollment_audit_log WHERE action='form_settings' "
                   "AND details LIKE %s ORDER BY id DESC LIMIT 1", ('%enrolled_uploads%',))['performed_by'] == 'Test User'

    login_student(client, s['student_user_id'])
    page = client.get('/student/documents').get_data(as_text=True)
    assert 'documents can only be changed' in page
    assert 'name="doc_key"' not in page
    assert _upload(client).status_code == 302
    assert _filename(dbx, s) is None

    login_as(client, 'admin')
    assert _set_switch(client, True).status_code == 302
    login_student(client, s['student_user_id'])
    assert 'name="doc_key"' in client.get('/student/documents').get_data(as_text=True)
    assert _upload(client).status_code == 302
    assert _filename(dbx, s) == 'gm.pdf'


def test_the_off_switch_does_not_block_the_earlier_statuses(client, dbx, program):
    dbx.x("INSERT INTO system_settings (setting_key, setting_value) VALUES (%s, '0')", (SETTING,))
    s = make_student(dbx, program, status='Enrolling')
    login_student(client, s['student_user_id'])
    assert 'name="doc_key"' in client.get('/student/documents').get_data(as_text=True)
    assert _upload(client).status_code == 302
    assert _filename(dbx, s) == 'gm.pdf'


def test_other_closed_statuses_stay_closed_even_with_the_switch_on(client, dbx, program):
    s = make_student(dbx, program, status='Not Enrolled')
    login_student(client, s['student_user_id'])
    page = client.get('/student/documents').get_data(as_text=True)
    assert 'documents can only be changed' in page and 'name="doc_key"' not in page
    assert _upload(client).status_code == 302
    assert _filename(dbx, s) is None


def test_the_registrar_can_use_the_document_uploads_tab(client, dbx):
    login_as(client, 'registrar')
    assert client.get(TOOLS + '/form-settings?tab=documents').status_code == 200
    assert _set_switch(client, False).status_code == 302
    assert dbx.one("SELECT setting_value v FROM system_settings WHERE setting_key=%s",
                   (SETTING,))['v'] == '0'
