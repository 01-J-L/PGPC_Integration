"""Security review 2026-12-18: one regression test per fixed finding (MySQL suite).

H-2  staff-edited status messages and slider titles could carry <script> (rendered |safe)
H-3  Downloads: any file type, and every file public under /static/uploads/downloads/
H-4  hidden POST /student/change-section let a student move themselves between sections
M-1  /download/status-file/<name> needed no sign-in and served any upload-folder file
M-2  /api/get-sections and /api/get-program-subjects needed no sign-in;
     /check-student-id had no rate limit (student-number enumeration)
L-2  a faculty session / 14-day remember-me cookie survived a password change
L-7  new passwords could be only digits or a very common password
"""
import io
import os

import pytest
from werkzeug.security import generate_password_hash

from conftest import login_as, login_student, make_student, _uniq
from test_phase3_regform import flashes                                          # noqa: F401

XSS = '<script>alert("pgpc-xss-probe")</script>'


@pytest.fixture(autouse=True)
def clean_throttle(dbx):
    dbx.x("DELETE FROM auth_throttle")
    yield
    dbx.x("DELETE FROM auth_throttle")


def _clear_caches():
    from website import perf_cache
    perf_cache.clear()


# ---------------------------------------------------------------------------
# H-2
# ---------------------------------------------------------------------------

def test_h2_status_message_html_is_sanitized_on_the_student_page(client, dbx, program):
    st = make_student(dbx, program, status='Pending')
    old = dbx.one("SELECT content_value FROM page_content WHERE content_key='status_msg_pending'")
    dbx.x("INSERT INTO page_content (content_key, content_value) VALUES ('status_msg_pending', %s) "
          "ON DUPLICATE KEY UPDATE content_value = VALUES(content_value)",
          ('Please wait, <b>Juan</b>.' + XSS + '<img src=x onerror=alert(2)>',))
    _clear_caches()
    try:
        login_student(client, st['student_user_id'])
        page = client.get('/application-status').get_data(as_text=True)
        assert '<b>Juan</b>' in page                      # formatting is kept
        assert 'pgpc-xss-probe' not in page and 'onerror=alert' not in page and 'src=x' not in page
    finally:
        if old:
            dbx.x("UPDATE page_content SET content_value=%s WHERE content_key='status_msg_pending'", (old['content_value'],))
        else:
            dbx.x("DELETE FROM page_content WHERE content_key='status_msg_pending'")
        _clear_caches()


def test_h2_slider_title_and_highlight_are_escaped_on_the_home_page(client, dbx):
    sid = dbx.x("INSERT INTO hero_slides (title_text, highlight_text, is_active, sort_order) VALUES (%s, %s, 1, -999)",
                ('Welcome ' + XSS + ' to PGPC', 'PGPC'))
    _clear_caches()
    try:
        page = client.get('/').get_data(as_text=True)
        assert '<span class="highlight">PGPC</span>' in page
        assert XSS not in page and '&lt;script&gt;alert(' in page
    finally:
        dbx.x("DELETE FROM hero_slides WHERE id=%s", (sid,))
        _clear_caches()


# ---------------------------------------------------------------------------
# H-3
# ---------------------------------------------------------------------------

@pytest.fixture()
def download_file(app, dbx, program):
    folder = os.path.join(app.static_folder, 'uploads', 'downloads')
    os.makedirs(folder, exist_ok=True)
    name = '%s_secreview_%s.pdf' % (1700000000, _uniq('f'))
    with open(os.path.join(folder, name), 'wb') as fh:
        fh.write(b'%PDF-1.4\n% security review test\n')
    fid = dbx.x("INSERT INTO student_downloads (category, title, filename, target_program, target_year_level, target_section) "
                "VALUES ('Forms', 'Sec review file', %s, %s, '1st Year', 'All')", (name, program['title']))
    yield {'id': fid, 'name': name}
    dbx.x("DELETE FROM student_downloads WHERE id=%s", (fid,))
    try:
        os.remove(os.path.join(folder, name))
    except OSError:
        pass


def test_h3_direct_static_url_of_a_download_is_refused(client, download_file):
    assert client.get('/static/uploads/downloads/' + download_file['name']).status_code == 404


def test_h3_anonymous_visitor_cannot_fetch_a_download(client, download_file):
    r = client.get('/student/downloads/file/%d' % download_file['id'])
    assert r.status_code == 302 and 'login' in r.location


def test_h3_targeted_student_gets_the_file_other_program_does_not(client, dbx, program, download_file):
    mine = make_student(dbx, program, status='Enrolled')
    login_student(client, mine['student_user_id'])
    r = client.get('/student/downloads/file/%d' % download_file['id'])
    assert r.status_code == 200 and r.data.startswith(b'%PDF-')
    assert 'attachment' in r.headers.get('Content-Disposition', '')
    r = client.get('/student/downloads/file/%d?view=1' % download_file['id'])
    assert r.status_code == 200 and r.mimetype == 'application/pdf' and 'inline' in r.headers['Content-Disposition']

    pid = _uniq('op')
    dbx.x("INSERT INTO programs (program_id, title, program_code, program_name, total_units, max_units) "
          "VALUES (%s, %s, %s, %s, 0, 26)", (pid, 'Other Program ' + pid, pid.upper(), 'Other ' + pid))
    other = make_student(dbx, {'title': 'Other Program ' + pid}, status='Enrolled')
    login_student(client, other['student_user_id'])
    assert client.get('/student/downloads/file/%d' % download_file['id']).status_code == 404


def test_h3_resources_page_links_to_the_checked_route(client, dbx, program, download_file):
    st = make_student(dbx, program, status='Enrolled')
    login_student(client, st['student_user_id'])
    page = client.get('/student/resources').get_data(as_text=True)
    assert '/student/downloads/file/%d' % download_file['id'] in page
    assert 'uploads/downloads/' + download_file['name'] not in page


def test_h3_staff_upload_refuses_html_and_accepts_pdf(client, dbx):
    login_as(client, 'registrar')
    r = client.post('/admin/manage-downloads', data={'title': 'Evil', 'category': 'Forms',
                                              'file': (io.BytesIO(b'<html><script>alert(1)</script>'), 'evil.html')},
                    content_type='multipart/form-data')
    assert r.status_code in (200, 302)
    assert not dbx.one("SELECT id FROM student_downloads WHERE title='Evil'")
    r = client.post('/admin/manage-downloads', data={'title': 'Evil2', 'category': 'Forms',
                                              'file': (io.BytesIO(b'<html><script>alert(1)</script>'), 'renamed.pdf')},
                    content_type='multipart/form-data')
    assert not dbx.one("SELECT id FROM student_downloads WHERE title='Evil2'")
    r = client.post('/admin/manage-downloads', data={'title': 'Good PDF', 'category': 'Forms',
                                              'file': (io.BytesIO(b'%PDF-1.4\nok'), 'good.pdf')},
                    content_type='multipart/form-data')
    row = dbx.one("SELECT id, filename FROM student_downloads WHERE title='Good PDF'")
    assert row
    from website import create_app  # noqa: F401  (app already created; just locate the folder)
    path = os.path.join(client.application.static_folder, 'uploads', 'downloads', row['filename'])
    dbx.x("DELETE FROM student_downloads WHERE id=%s", (row['id'],))
    if os.path.exists(path):
        os.remove(path)


# ---------------------------------------------------------------------------
# H-4
# ---------------------------------------------------------------------------

def test_h4_student_cannot_move_themselves_to_another_section(client, dbx, program):
    st = make_student(dbx, program, status='Enrolled')
    other = dbx.x("INSERT INTO sections (program_id, year_level, section_name, section_letter, max_students, is_active, semester, school_year) "
                  "VALUES (%s, '1st Year', '1Z', 'Z', 40, 1, 1, '2026-2027')", (program['id'],))
    dbx.x("UPDATE applicants SET section_id=%s WHERE applicant_id=%s", (program['section_id'], st['applicant_id']))
    login_student(client, st['student_user_id'])
    r = client.post('/student/change-section', data={'new_section_id': other})
    assert r.status_code == 302
    assert dbx.one("SELECT section_id FROM applicants WHERE applicant_id=%s", (st['applicant_id'],))['section_id'] == program['section_id']


# ---------------------------------------------------------------------------
# M-1 / M-2
# ---------------------------------------------------------------------------

def test_m1_status_file_needs_sign_in_and_a_registered_name(client, app, dbx):
    folder = app.config['UPLOAD_FOLDER']
    name = 'status_doc_secreview_%s.pdf' % _uniq('s')
    with open(os.path.join(folder, name), 'wb') as fh:
        fh.write(b'%PDF-1.4\n')
    try:
        assert client.get('/download/status-file/' + name).status_code == 302          # anonymous
        login_as(client, 'registrar')
        assert client.get('/download/status-file/' + name).status_code == 404          # not a status file
        fid = dbx.x("INSERT INTO status_uploads (status_key, file_filename, display_name, file_type) "
                    "VALUES ('Pending', %s, 'Guide', 'pdf')", (name,))
        assert client.get('/download/status-file/' + name).status_code == 200
        dbx.x("DELETE FROM status_uploads WHERE id=%s", (fid,))
    finally:
        os.remove(os.path.join(folder, name))


def test_m2_section_and_subject_apis_need_sign_in(client, dbx, program, student):
    assert client.get('/api/get-sections?program=x&year=1st+Year').status_code == 401
    assert client.get('/api/get-program-subjects/%s/1st%%20Year/1st%%20Semester' % program['id']).status_code == 401
    login_student(client, student['student_user_id'])
    assert client.get('/api/get-sections?program=%s&year=1st+Year' % program['title']).status_code == 200
    login_as(client, 'registrar')
    assert client.get('/api/get-program-subjects/%s/1st%%20Year/1st%%20Semester' % program['id']).status_code == 200


def test_m2_student_number_lookup_is_rate_limited(client, monkeypatch):
    from website import security
    monkeypatch.setattr(security, 'ip_limit_applies', lambda addr=None: True)
    codes = [client.post('/check-student-id', json={'student_id': 'P2026%05d' % i}).status_code
             for i in range(security.LOOKUP_LIMIT + 2)]
    assert codes[0] == 200 and codes[-1] == 429


# ---------------------------------------------------------------------------
# L-2
# ---------------------------------------------------------------------------

def test_l2_faculty_session_ends_when_the_password_changes(client, dbx):
    name = _uniq('fac')
    uid = dbx.x("INSERT INTO users (username, email, password_hash, role, status, full_name, `system`, can_edit) "
                "VALUES (%s, %s, %s, 'faculty', 'active', %s, 'faculty', 1)",
                (name, name + '@example.com', generate_password_hash('Teacher123!'), 'Teacher ' + name))
    client.post('/teachers-load/login', data={'email': name + '@example.com', 'password': 'Teacher123!',
                                              'remember_me': 'y'})
    assert client.get('/faculty/dashboard').status_code == 200
    dbx.x("UPDATE users SET password_hash=%s WHERE id=%s", (generate_password_hash('Changed-Pass-2026'), uid))
    assert client.get('/faculty/dashboard').status_code == 302                     # signed out


def test_l2_session_ids_issued_before_the_change_still_work(client, dbx):
    name = _uniq('fac')
    uid = dbx.x("INSERT INTO users (username, email, password_hash, role, status, full_name, `system`, can_edit) "
                "VALUES (%s, %s, %s, 'faculty', 'active', %s, 'faculty', 1)",
                (name, name + '@example.com', generate_password_hash('Teacher123!'), 'Teacher ' + name))
    with client.session_transaction() as s:
        s['_user_id'] = str(uid)                     # the old format: a bare id
        s['_fresh'] = True
    assert client.get('/faculty/dashboard').status_code == 200


# ---------------------------------------------------------------------------
# L-7
# ---------------------------------------------------------------------------

def test_l7_new_student_password_cannot_be_digits_only(client, dbx, program):
    st = make_student(dbx, program)
    login_student(client, st['student_user_id'])
    client.post('/change-password', data={'current_password': 'Student123!', 'new_password': '12345678',
                                          'confirm_new_password': '12345678'})
    from werkzeug.security import check_password_hash
    row = dbx.one("SELECT password FROM student_users WHERE id=%s", (st['student_user_id'],))
    assert check_password_hash(row['password'], 'Student123!')                     # unchanged



def test_l2_remember_cookies_from_before_the_change_are_not_read(app, client, dbx):
    """The remember-me cookie was renamed, so an old cookie (bare id, no fingerprint) is ignored."""
    from website import security
    assert app.config['REMEMBER_COOKIE_NAME'] == security.REMEMBER_COOKIE_NAME != 'remember_token'
    name = _uniq('fac')
    dbx.x("INSERT INTO users (username, email, password_hash, role, status, full_name, `system`, can_edit) "
          "VALUES (%s, %s, %s, 'faculty', 'active', %s, 'faculty', 1)",
          (name, name + '@example.com', generate_password_hash('Teacher123!'), 'Teacher ' + name))
    r = client.post('/teachers-load/login', data={'email': name + '@example.com', 'password': 'Teacher123!',
                                                  'remember_me': 'y'})
    assert security.REMEMBER_COOKIE_NAME in (r.headers.get('Set-Cookie', '') + ' '.join(r.headers.getlist('Set-Cookie')))
