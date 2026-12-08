"""End-to-end QA of the 2026-12 enrollment flow update (features A-H), through the REAL routes.

    T1  2026-2027 1st Semester  Nina (new freshman, strand "Others: Home Economics") applies, edits,
                                is evaluated, edits again (program locked), submits enrollment.
                                Omar (new transferee, no grades) is forced to Enrolling by the admin,
                                returned by the registrar, re-submits. Checklist with an Accounting line:
                                Accounting sees and approves both, cashier takes the down payment,
                                registrar finalizes and checks them in. Clearance page at each stage.
    T2  2026-2027 2nd Semester  rollover; locked: Quinn 2A -> 2A; choose: Rhea picks only 2A/2B/2C.
    T3  2027-2028 1st Semester  rollover; locked: Quinn 2A -> 3A, Paolo 1A -> 2A, Rhea (2B, no 3B) is
                                flagged "Needs section"; choose: Sam picks 3C (3A full).
                                Shuffle / rank by grade / undo of the 2nd-year students; T3 closed.

Each numbered step asserts the database AND what the page shows. Named test_zz_* so it runs late:
opening a term moves every Enrolled student of the shared test database. Everything it changes
globally (active term, payment policy, progression mode, its checklist line) is restored.
"""

import datetime
import io
import re
import secrets

import pytest
from werkzeug.security import generate_password_hash

from conftest import DB, login_as, login_student, make_student, _uniq, _app

TODAY = datetime.date.today().isoformat()
PDF = b'%PDF-1.4\n1 0 obj<<>>endobj\ntrailer<<>>\n%%EOF'
PASSWORD = 'Student-Flow-2026!'
S = {}
ELIGIBLE = 'Eligible for Enrollment'

CURRICULUM = [('A 101', 3, 1, 1), ('A 102', 3, 1, 1), ('A 103', 3, 1, 2), ('A 104', 3, 1, 2),
              ('B 201', 3, 2, 1), ('B 202', 3, 2, 1)]


# ----------------------------------------------------------------------------- helpers
def flashes(client):
    with client.session_transaction() as s:
        return ' '.join(m for _, m in s.get('_flashes', []))


def as_role(client, role, name=None):
    login_as(client, role, name=name or ('%s Flow' % role.title()))


def run(fn):
    with _app.app_context():
        from website import db
        try:
            out = fn()
            db.session.commit()
            return out
        finally:
            db.session.remove()


def app_row(st):
    return S['db'].one("SELECT * FROM applicants WHERE applicant_id=%s", (st['applicant_id'],))


def student_login(client, st):
    with client.session_transaction() as s:
        s.clear()
    r = client.post('/student-login', data={'email': st['email'], 'password': PASSWORD})
    assert r.status_code == 302
    with client.session_transaction() as s:
        assert s.get('student_id') == st['student_user_id'], 'student login failed'


def account(email_prefix):
    email = _uniq(email_prefix) + '@example.com'
    suid = S['db'].x("INSERT INTO student_users (email, password, is_verified, student_type) VALUES (%s,%s,1,'new')",
                     (email, generate_password_hash(PASSWORD)))
    return {'email': email, 'student_user_id': suid}


def continuing(last, section, year, sem, ay='2026-2027', status='Enrolled'):
    st = make_student(S['db'], {'title': S['title']}, status=status, student_type='existing')
    S['db'].x("UPDATE applicants SET last_name=%s, first_name='Flow', enrollment_year_level=%s, enrollment_semester=%s, "
              "academic_year=%s, section_id=%s, enrollment_student_type='Existing' WHERE applicant_id=%s",
              (last, year, sem, ay, S['sec'][section] if section else None, st['applicant_id']))
    st['last'] = last
    return st


def open_term(client, key):
    as_role(client, 'registrar', 'Reg Flow')
    client.post('/admin/academic-term/toggle/%d' % S['terms'][key], data={'action': 'open'})
    return flashes(client)


def set_mode(client, mode):
    as_role(client, 'admin', 'Admin Flow')
    client.post('/admin/academic-term/progression-mode', data={'mode': mode})
    assert S['db'].one("SELECT setting_value FROM system_settings WHERE setting_key='section_progression_mode'")['setting_value'] == mode


def re_enroll(client, st, section_id=None):
    login_student(client, st['student_user_id'])
    form = client.get('/enrollment-form/%d' % st['applicant_id']).get_data(as_text=True)
    data = {'program_choice': S['title']}
    if section_id is not None:
        data['section_id'] = section_id
    client.post('/submit-re-enrollment/%d' % st['applicant_id'], data=data)
    return form, flashes(client)


def mark_enrolled(*sts):
    """Stands in for the check-in of a term whose own check-in is covered in T1."""
    for st in sts:
        S['db'].x("UPDATE applicants SET application_status='Enrolled' WHERE applicant_id=%s", (st['applicant_id'],))


def clearance(client, st):
    login_student(client, st['student_user_id'])
    return client.get('/student/clearance').get_data(as_text=True)


def line_state(html, code):
    m = re.search(r'id="cl-%s" data-state="([a-z_]+)"' % re.escape(code), html)
    return m.group(1) if m else None


def staff_met(st, term_key):
    def f():
        from website.checkin import service
        from website.models import Applicant
        cl = service.checklist(service.db.session.get(Applicant, st['applicant_id']), S['terms'][term_key], None)
        return {i['req'].code: i['met'] for i in cl['items']}
    return run(f)


def sec_of(st):
    return app_row(st)['section_id']


# ----------------------------------------------------------------------------- setup
@pytest.fixture(scope='module', autouse=True)
def world():
    db = DB()
    S['db'] = db
    prev_active = db.one("SELECT id FROM academic_terms WHERE is_active=1")
    code = _uniq('FL').upper()
    pid = code.lower()
    title = 'Flow Program ' + code
    db.x("INSERT INTO programs (program_id, title, program_code, program_name) VALUES (%s,%s,%s,%s)", (pid, title, code, title))
    other = code.lower() + 'x'
    db.x("INSERT INTO programs (program_id, title, program_code, program_name) VALUES (%s,%s,%s,%s)",
         (other, 'Other ' + title, other.upper(), 'Other ' + title))
    sec = {}
    for name, cap in (('1A', 10), ('1B', 1), ('2A', 10), ('2B', 10), ('2C', 10), ('3A', 10), ('3C', 10)):
        yl = {'1': '1st Year', '2': '2nd Year', '3': '3rd Year'}[name[0]]
        sec[name] = db.x("INSERT INTO sections (program_id, year_level, section_name, section_letter, max_students, is_active, "
                         "semester, school_year) VALUES (%s,%s,%s,%s,%s,1,1,'2026-2027')", (pid, yl, name, name[1], cap))
    sec['other_1A'] = db.x("INSERT INTO sections (program_id, year_level, section_name, section_letter, max_students, is_active) "
                           "VALUES (%s,'1st Year','1A','A',10,1)", (other,))
    legacy = {}
    for c, u, y, s in CURRICULUM:
        legacy[c] = db.x("INSERT INTO subjects (subject_code, subject_title, program_id, units, semester, year_level) "
                         "VALUES (%s,%s,%s,%s,%s,%s)", (code + c.replace(' ', ''), 'Legacy ' + c, pid, u, s, y))
    with _app.app_context():
        from website import db as sdb
        from website.curriculum import service
        from website.curriculum.service import Actor
        a = Actor('Reg Flow', 'registrar')
        v = service.create_version(pid, 'Plan ' + code, '2025-2026', a, max_year_level=3)
        for c, u, y, s in CURRICULUM:
            service.add_subject(v.id, a, code + ' ' + c, 'Subject ' + c, str(u), y, s)
        service.activate_version(v.id, a, confirm_incomplete=True, note='flow fixture')
        service.set_default_version(v.id, a)
        vid = v.id
        sdb.session.commit()
        sdb.session.remove()

    def term(year, semname):
        row = db.one("SELECT id FROM academic_terms WHERE year_name=%s AND semester=%s", (year, semname))
        return row['id'] if row else db.x("INSERT INTO academic_terms (year_name, semester, is_active, max_units) "
                                          "VALUES (%s,%s,0,26)", (year, semname))
    terms = {'T1': term('2026-2027', '1st Semester'), 'T2': term('2026-2027', '2nd Semester'),
             'T3': term('2027-2028', '1st Semester')}
    db.x("UPDATE academic_terms SET is_active = (id = %s)", (terms['T1'],))
    # only this module's students are moved by "open term"
    db.x("UPDATE applicants SET application_status='Dropped' WHERE application_status IN ('Enrolled', %s)", (ELIGIBLE,))
    S.update(code=code, pid=pid, other=other, title=title, other_title='Other ' + title, sec=sec, legacy=legacy, terms=terms,
             version=vid)
    yield
    if S.get('custom_line'):
        db.x("UPDATE enrollment_checklist_requirements SET is_active=0 WHERE id=%s", (S['custom_line'],))
    db.x("DELETE FROM system_settings WHERE setting_key IN ('enrollment_payment_policy','enrollment_approval_min_payment',"
         "'enrollment_require_payment_verification','section_progression_mode')")
    if prev_active:
        db.x("UPDATE academic_terms SET is_active = (id = %s)", (prev_active['id'],))
    db.close()


@pytest.fixture()
def client():
    return _app.test_client()


# ============================================================================ 1-2 (A, B)
def test_01_nina_applies_with_others_strand_edits_and_program_is_locked_after_evaluation(client):
    nina = account('nina')
    student_login(client, nina)
    form = {'program_choice': S['title'], 'last_name': 'Santos', 'first_name': 'Nina', 'middle_name': '',
            'date_of_birth': '2007-02-02', 'place_of_birth': 'Padre Garcia', 'sex': 'Female', 'civil_status': 'Single',
            'religion': 'None', 'citizenship': 'Filipino', 'mobile_number': '09171110000', 'email_address': nina['email'],
            'permanent_address_street_barangay': 'Poblacion', 'permanent_address_city_municipality': 'Padre Garcia',
            'permanent_address_province': 'Batangas', 'permanent_address_postal_code': '4224',
            'cultural_minority_group': 'None', 'physical_disability': 'No', 'date_of_application': TODAY,
            'academic_year': '2026-2027', 'average_family_income': 'below_10000', 'guardian_name': 'Rosa Santos',
            'guardian_occupation': 'Vendor', 'guardian_company_address': 'Padre Garcia', 'guardian_contact_number': '09181110000',
            'senior_high_school': 'PGNHS', 'senior_high_school_address': 'Padre Garcia',
            'senior_high_school_track_strand': 'OTHERS', 'senior_high_school_track_strand_other': 'Home Economics',
            'senior_high_school_year_from': '2023', 'senior_high_school_year_to': '2025', 'agreements': 'Yes',
            'final_submission_date': TODAY, 'student_type': 'new'}
    form.update({k: (io.BytesIO(PDF), k + '.pdf', 'application/pdf')
                 for k in ('shs_diploma_file_input', 'shs_card_file_input', 'birth_certificate_file_input')})
    client.post('/submit_application', data=form, content_type='multipart/form-data')
    a = S['db'].one("SELECT * FROM applicants WHERE student_user_id=%s", (nina['student_user_id'],))
    assert a and a['application_status'] == 'Pending' and a['senior_high_school_track_strand'] == 'Home Economics', flashes(client)
    nina['applicant_id'] = a['applicant_id']
    S['nina'] = nina
    # edits while Pending
    edit = {k: v for k, v in form.items() if not k.endswith('_input') and k not in ('student_type', 'agreements')}
    edit['mobile_number'] = '09172220000'
    client.post('/edit-application/%d' % nina['applicant_id'], data=edit)
    assert app_row(nina)['mobile_number'] == '09172220000', flashes(client)
    page = client.get('/application-status').get_data(as_text=True)
    assert 'id="editApplicationBtn"' in page
    # admin evaluates: Approved -> Scheduled -> Passed
    as_role(client, 'admin', 'Admin Flow')
    for status in ('Approved', 'Scheduled', 'Passed'):
        r = client.post('/admin/application/%d/status' % nina['applicant_id'], data={'status': status})
        assert r.get_json()['success'], (status, r.get_json())
    # edits again while Passed: allowed, the program change is ignored
    student_login(client, nina)
    html = client.get('/edit-application/%d' % nina['applicant_id']).get_data(as_text=True)
    assert 'id="program_choice_locked"' in html and 'value="OTHERS" selected' in html and 'value="Home Economics"' in html
    edit.update(program_choice=S['other_title'], mobile_number='09173330000')
    client.post('/edit-application/%d' % nina['applicant_id'], data=edit)
    row = app_row(nina)
    assert row['mobile_number'] == '09173330000' and row['program_choice'] == S['title']
    assert 'program was not changed' in flashes(client)
    as_role(client, 'admin')
    assert 'Edited by student after evaluation on' in client.get('/admin/application/view/%d' % nina['applicant_id']).get_data(as_text=True)


def test_02_nina_submits_enrollment_then_cannot_edit_and_others_cannot_open_her_form(client):
    nina = S['nina']
    student_login(client, nina)
    client.post('/submit-enrollment/%d' % nina['applicant_id'],
                data={'year_level': '1st Year', 'semester': '1st Semester', 'program_choice': S['title']})
    assert app_row(nina)['application_status'] == 'Enrolling', flashes(client)
    r = client.get('/edit-application/%d' % nina['applicant_id'])
    assert r.status_code == 302 and 'cannot be edited' in flashes(client)
    assert 'id="editApplicationBtn"' not in client.get('/application-status').get_data(as_text=True)
    intruder = make_student(S['db'], {'title': S['title']}, status='Pending')
    login_student(client, intruder['student_user_id'])
    r = client.get('/edit-application/%d' % nina['applicant_id'])
    assert r.status_code == 302 and 'permission' in flashes(client)


# ============================================================================ 3-4 (C, D)
def test_03_force_to_enrolling_needs_year_and_section_and_checks_program_and_capacity(client):
    db = S['db']
    omar = make_student(db, {'title': S['title']}, status='Passed')
    db.x("UPDATE applicants SET last_name='Reyes', first_name='Omar', enrollment_year_level=NULL WHERE applicant_id=%s",
         (omar['applicant_id'],))
    S['omar'] = omar
    as_role(client, 'admin', 'Admin Flow')
    r = client.post('/admin/application/%d/status' % omar['applicant_id'], data={'status': 'Enrolling'})
    assert r.status_code == 400 and app_row(omar)['application_status'] == 'Passed'
    ctx = client.get('/admin/section-tools/placement/context?ids=%d' % omar['applicant_id']).get_json()
    assert ctx['success'] and ctx['expected_year'] == '1st Year'
    secs = client.get('/admin/section-tools/placement/sections', query_string={'program_id': S['pid'], 'year': '1st Year', 'need': 1}).get_json()['sections']
    assert [x['label'] for x in secs] == ['1A — 1/10', '1B — 0/1']          # Nina (Enrolling) holds a 1A seat
    r = client.post('/admin/application/%d/status' % omar['applicant_id'],
                    data={'status': 'Enrolling', 'year_level': '1st Year', 'section_id': S['sec']['1A']})
    assert r.get_json()['success'], r.get_json()
    row = app_row(omar)
    assert (row['application_status'], row['section_id'], row['enrollment_semester'], row['academic_year']) == \
        ('Enrolling', S['sec']['1A'], '1st Semester', '2026-2027')
    assert db.one("SELECT current_students FROM sections WHERE id=%s", (S['sec']['1A'],))['current_students'] == 2
    # bulk: mixed programs refused
    x = make_student(db, {'title': S['title']}, status='Passed')
    y = make_student(db, {'title': S['other_title']}, status='Passed')
    r = client.post('/admin/applications/bulk-update-status', json={'ids': [x['applicant_id'], y['applicant_id']], 'action': 'Enrolling',
                                                                  'type': 'status', 'year_level': '1st Year', 'section_id': S['sec']['1A']})
    assert r.status_code == 400 and 'same program' in r.get_json()['message']
    # bulk over capacity (1B has 1 seat) refused, nothing changed
    z = make_student(db, {'title': S['title']}, status='Passed')
    r = client.post('/admin/applications/bulk-update-status', json={'ids': [x['applicant_id'], z['applicant_id']], 'action': 'Enrolling',
                                                                  'type': 'status', 'year_level': '1st Year', 'section_id': S['sec']['1B']})
    assert r.status_code == 400 and 'needs 2 seat(s), has 1' in r.get_json()['message']
    assert app_row(x)['application_status'] == 'Passed' and app_row(z)['application_status'] == 'Passed'
    db.x("UPDATE applicants SET application_status='Dropped' WHERE applicant_id IN (%s,%s,%s)",
         (x['applicant_id'], y['applicant_id'], z['applicant_id']))


def test_04_registrar_returns_omar_he_sees_the_reason_and_submits_again(client):
    omar = S['omar']
    as_role(client, 'registrar', 'Reg Flow')
    r = client.post('/admin/enrollment/%d/action' % omar['applicant_id'],
                    json={'action': 'reject', 'term_id': S['terms']['T1'], 'reason': 'Transcript of Records is missing'})
    assert r.get_json()['success'], r.get_json()
    row = app_row(omar)
    assert row['application_status'] == ELIGIBLE and row['section_id'] == S['sec']['1A']
    assert S['db'].one("SELECT current_students FROM sections WHERE id=%s", (S['sec']['1A'],))['current_students'] == 1   # seat released
    login_student(client, omar['student_user_id'])
    page = client.get('/application-status').get_data(as_text=True)
    assert 'Your enrollment was returned: Transcript of Records is missing' in page
    client.post('/submit-enrollment/%d' % omar['applicant_id'],
                data={'year_level': '1st Year', 'semester': '1st Semester', 'program_choice': S['title']})
    assert app_row(omar)['application_status'] == 'Enrolling', flashes(client)


# ============================================================================ 5-6 (G, H)
def test_05_checklist_with_accounting_lines_accounting_sees_and_approves_then_checkin(client):
    db = S['db']
    nina, omar = S['nina'], S['omar']
    as_role(client, 'accounting', 'Acct Flow')
    client.post('/accounting/enrollment-finance/policy', data={'mode': 'clearance', 'require_verification': '1'})
    as_role(client, 'admin', 'Admin Flow')
    label = 'Library clearance ' + S['code']
    client.post('/admin/enrollment-checkin/requirements', data={'label': label, 'applies_to': 'all',
                'approver_roles': ['accounting'], 'is_required': '1', 'is_active': '1', 'sort_order': '60'})
    line = db.one("SELECT id, code FROM enrollment_checklist_requirements WHERE label=%s", (label,))
    assert line, flashes(client)
    S['custom_line'], S['custom_code'] = line['id'], line['code']
    # Accounting sees both enrolling students with its two lines
    as_role(client, 'accounting', 'Acct Flow')
    html = client.get('/admin/enrollment-checkin/approvals', query_string={'program': S['title']}).get_data(as_text=True)
    for st in (nina, omar):
        for code in ('payment', line['code']):
            assert 'id="appr-%d-%s"' % (st['applicant_id'], code) in html, (st, code)
    for st in (nina, omar):
        for code in ('payment', line['code']):
            client.post('/admin/enrollment-checkin/%d/items/%s/approve' % (st['applicant_id'], code), data={'term_id': S['terms']['T1']})
    after = client.get('/admin/enrollment-checkin/approvals', query_string={'program': S['title']}).get_data(as_text=True)
    assert 'id="approvals-empty"' in after and 'id="appr-' not in after, re.sub(r'\s+', ' ', re.sub(r'<[^>]+>', ' ', after))[-1500:]
    # cashier: the enrollment down payment
    as_role(client, 'cashier', 'Cash Flow')
    for st, receipt in ((nina, 'FLOW-DP-1'), (omar, 'FLOW-DP-2')):
        client.post('/cashier/payment/%d' % st['applicant_id'], data={
            'assessment_id': 'down', 'amount': '1000', 'payment_date': TODAY, 'payment_method': 'Cash',
            'receipt_number': receipt + S['code'], 'submission_token': secrets.token_hex(16)})
        assert db.one("SELECT id FROM payments WHERE receipt_number=%s", (receipt + S['code'],)), flashes(client)
    # registrar: documents, registration form, check-in
    as_role(client, 'registrar', 'Reg Flow')
    for st in (nina, omar):
        db.x("INSERT INTO student_curricula (student_user_id, curriculum_version_id, assigned_by, assigned_at) "
             "SELECT %s, %s, 'Reg Flow', NOW() FROM DUAL "
             "WHERE NOT EXISTS (SELECT 1 FROM student_curricula WHERE student_user_id=%s AND ended_at IS NULL)",
             (st['student_user_id'], S['version'], st['student_user_id']))
        client.post('/admin/enrollment-checkin/%d/items/documents/approve' % st['applicant_id'], data={'term_id': S['terms']['T1']})
        r = client.post('/admin/registration/student/%d/create' % st['applicant_id'], data={'term_id': S['terms']['T1']})
        fid = int(re.search(r'/forms/(\d+)', r.location).group(1))
        client.post('/admin/registration/forms/%d/block-section' % fid, data={'section_id': S['sec']['1A']})
        client.post('/admin/registration/forms/%d/finalize' % fid)
        assert db.one("SELECT status FROM registration_forms WHERE id=%s", (fid,))['status'] == 'finalized', flashes(client)
        st['form_id'] = fid
    q = client.get('/admin/enrollment-checkin/', query_string={'program': S['title'], 'state': 'ready'}).get_data(as_text=True)
    assert 'Santos' in q and 'Reyes' in q, 'both students must be "Ready for check-in"'
    S['ready_html'] = q


def test_06_clearance_page_follows_the_staff_checklist(client):
    nina = S['nina']
    code = S['custom_code']
    html = clearance(client, nina)
    assert line_state(html, code) == 'approved' and line_state(html, 'documents') == 'approved'
    assert 'Ready for enrollment' in html
    # Accounting revokes -> Returned with the reason, never the staff name
    as_role(client, 'accounting', 'Acct Flow')
    client.post('/admin/enrollment-checkin/%d/items/%s/revoke' % (nina['applicant_id'], code),
                data={'term_id': S['terms']['T1'], 'reason': 'Overdue library book'})
    html = clearance(client, nina)
    assert line_state(html, code) == 'revoked' and 'Reason: Overdue library book' in html and 'Acct Flow' not in html
    assert staff_met(nina, 'T1')[code] is False
    as_role(client, 'accounting', 'Acct Flow')
    client.post('/admin/enrollment-checkin/%d/items/%s/approve' % (nina['applicant_id'], code), data={'term_id': S['terms']['T1']})
    assert line_state(clearance(client, nina), code) == 'approved' and staff_met(nina, 'T1')[code] is True


def test_07_check_in_gives_permanent_id_and_control_number(client):
    for st in (S['nina'], S['omar']):
        as_role(client, 'registrar', 'Reg Flow')
        client.post('/admin/enrollment-checkin/%d/check-in' % st['applicant_id'], data={'term_id': S['terms']['T1']})
        msg = flashes(client)
        row = app_row(st)
        assert row['application_status'] == 'Enrolled', msg
        assert (row['old_student_id'] or '').startswith('P'), row['old_student_id']
        cn = S['db'].one("SELECT number FROM control_numbers WHERE student_user_id=%s AND academic_term_id=%s",
                         (st['student_user_id'], S['terms']['T1']))
        assert cn and cn['number'].startswith('PGPC-'), msg
        assert line_state(clearance(client, st), 'documents') == 'approved' and 'id="clearance-state">Enrolled' in clearance(client, st)


# ============================================================================ 7-8 (E)
def test_08_rollover_same_school_year_locked_and_choose(client):
    db = S['db']
    S['quinn'] = continuing('Quinn', '2A', '2nd Year', '1st Semester')
    S['rhea'] = continuing('Rhea', '2B', '2nd Year', '1st Semester')
    S['sam'] = continuing('Sam', '2C', '2nd Year', '1st Semester')
    S['paolo'] = continuing('Paolo', '1A', '1st Year', '1st Semester')
    S['zed'] = continuing('Zed', '2A', '2nd Year', '1st Semester')
    msg = open_term(client, 'T2')
    assert 'moved' in msg
    for k in ('quinn', 'rhea', 'sam', 'paolo', 'zed', 'nina', 'omar'):
        assert app_row(S[k])['application_status'] == ELIGIBLE, k
    set_mode(client, 'locked')
    form, msg = re_enroll(client, S['quinn'])
    assert 'id="section_locked"' in form
    r = app_row(S['quinn'])
    assert (r['application_status'], r['enrollment_year_level'], r['section_id']) == ('Enrolling', '2nd Year', S['sec']['2A']), msg
    for k in ('paolo', 'nina', 'omar'):
        re_enroll(client, S[k])
        r = app_row(S[k])
        assert (r['application_status'], r['enrollment_year_level'], r['section_id']) == ('Enrolling', '1st Year', S['sec']['1A']), k
    set_mode(client, 'choose')
    form, _ = re_enroll(client, S['rhea'], section_id=S['sec']['3A'])          # tampered: another year
    for n in ('2A', '2B', '2C'):
        assert 'value="%d"' % S['sec'][n] in form
    assert 'value="%d"' % S['sec']['3A'] not in form
    assert app_row(S['rhea'])['application_status'] == ELIGIBLE
    re_enroll(client, S['rhea'], section_id=S['sec']['other_1A'])                # tampered: another program
    assert app_row(S['rhea'])['application_status'] == ELIGIBLE
    re_enroll(client, S['rhea'], section_id=S['sec']['2B'])
    assert (app_row(S['rhea'])['application_status'], sec_of(S['rhea'])) == ('Enrolling', S['sec']['2B'])
    db.x("UPDATE applicants SET application_status='Enrolled', enrollment_semester='2nd Semester', academic_year='2026-2027' "
         "WHERE applicant_id IN (%s, %s)", (S['sam']['applicant_id'], S['zed']['applicant_id']))
    mark_enrolled(S['quinn'], S['rhea'], S['paolo'], S['nina'], S['omar'])
    # grades of the 2nd semester (used by "rank by grade" next year); Omar has none
    for k, g in (('nina', 1.25), ('paolo', 1.75)):
        db.x("INSERT INTO student_grades (student_user_id, subject_id, grade, remarks, academic_year, semester) "
             "VALUES (%s,%s,%s,'PASSED','2026-2027','2nd Semester')", (S[k]['student_user_id'], S['legacy']['A 103'], g))


def test_09_rollover_next_school_year_locked_needs_section_and_choose(client):
    db = S['db']
    open_term(client, 'T3')
    set_mode(client, 'locked')
    re_enroll(client, S['quinn'])
    assert (app_row(S['quinn'])['enrollment_year_level'], sec_of(S['quinn'])) == ('3rd Year', S['sec']['3A'])
    for k in ('paolo', 'nina', 'omar'):
        re_enroll(client, S[k])
        assert (app_row(S[k])['enrollment_year_level'], sec_of(S[k])) == ('2nd Year', S['sec']['2A']), k
    form, msg = re_enroll(client, S['rhea'])                                     # 2B -> 3B does not exist
    assert 'id="section_not_available"' in form and 'not available yet' in msg
    r = app_row(S['rhea'])
    assert (r['application_status'], r['enrollment_year_level'], r['section_id']) == ('Enrolling', '3rd Year', None)
    as_role(client, 'registrar')
    page = client.get('/admin/applications/enrolling?needs_section=1').get_data(as_text=True)
    assert 'data-applicant-id="%d"' % S['rhea']['applicant_id'] in page and 'Needs section' in page
    set_mode(client, 'choose')
    db.x("UPDATE sections SET max_students=1 WHERE id=%s", (S['sec']['3A'],))         # Quinn holds the only seat
    form, _ = re_enroll(client, S['sam'], section_id=S['sec']['3A'])
    assert 'value="%d"' % S['sec']['3C'] in form and 'value="%d"' % S['sec']['3A'] not in form
    assert app_row(S['sam'])['application_status'] == ELIGIBLE
    re_enroll(client, S['sam'], section_id=S['sec']['3C'])
    assert (app_row(S['sam'])['enrollment_year_level'], sec_of(S['sam'])) == ('3rd Year', S['sec']['3C'])


# ============================================================================ 9-11 (F)
def _arrange(client, method, **extra):
    q = {'program_id': S['pid'], 'year': 2, 'method': method, 'target': 'even', 'preview': '1'}
    q.update(extra)
    html = client.get('/admin/section-tools/arrange', query_string=q).get_data(as_text=True)
    fp = re.search(r'name="fingerprint" value="([0-9a-f]+)"', html).group(1)
    seed = re.search(r'name="seed" value="(\d+)"', html).group(1)
    client.post('/admin/section-tools/arrange/apply', data={'program_id': S['pid'], 'year': 2, 'method': method, 'target': 'even',
                                                            'seed': seed, 'fingerprint': fp})
    return html, flashes(client)


def _batch():
    return S['db'].one("SELECT * FROM section_assignment_batches WHERE program_id=%s ORDER BY id DESC LIMIT 1", (S['pid'],))


def test_10_shuffle_second_years_then_undo_restores_exactly(client):
    db = S['db']
    extra = []
    for i, g in enumerate((1.50, 2.00, 2.25)):
        st = continuing('Extra%d' % i, '2A', '2nd Year', '1st Semester', ay='2027-2028', status='Enrolling')
        db.x("INSERT INTO student_grades (student_user_id, subject_id, grade, remarks, academic_year, semester) "
             "VALUES (%s,%s,%s,'PASSED','2026-2027','2nd Semester')", (st['student_user_id'], S['legacy']['A 104'], g))
        extra.append(st)
    S['extra'] = extra
    S['second_years'] = [S['nina'], S['paolo'], S['omar']] + extra
    before = {st['applicant_id']: sec_of(st) for st in S['second_years']}
    assert set(before.values()) == {S['sec']['2A']}
    as_role(client, 'registrar', 'Reg Flow')
    html, msg = _arrange(client, 'shuffle')
    assert '6 student(s) to arrange' in html, html[:2000]
    counts = {}
    for st in S['second_years']:
        counts[sec_of(st)] = counts.get(sec_of(st), 0) + 1
    assert sorted(counts.values()) == [2, 2, 2] and set(counts) == {S['sec']['2A'], S['sec']['2B'], S['sec']['2C']}, msg
    b = _batch()
    client.post('/admin/section-tools/arrange/undo/%d' % b['id'])
    assert {st['applicant_id']: sec_of(st) for st in S['second_years']} == before, flashes(client)


def test_11_rank_by_grade_best_in_a_omar_last_and_flagged_then_undo(client):
    as_role(client, 'registrar', 'Reg Flow')
    html, msg = _arrange(client, 'grade_desc')
    assert 'No grade' in html
    order = [int(x) for x in re.findall(r'id="pv-(\d+)"', html)]
    assert order[0] == S['nina']['applicant_id'] and order[-1] == S['omar']['applicant_id']
    assert sec_of(S['nina']) == S['sec']['2A'] and sec_of(S['extra'][0]) == S['sec']['2A']          # 1.25, 1.50
    assert sec_of(S['paolo']) == S['sec']['2B'] and sec_of(S['omar']) == S['sec']['2C'], msg
    b = _batch()
    client.post('/admin/section-tools/arrange/undo/%d' % b['id'])
    assert all(sec_of(st) == S['sec']['2A'] for st in S['second_years'])
    S['undone_batch'] = b['id']


def test_12_second_undo_and_undo_after_manual_move_are_refused(client):
    as_role(client, 'registrar', 'Reg Flow')
    client.post('/admin/section-tools/arrange/undo/%d' % S['undone_batch'])
    assert 'already undone' in flashes(client)
    _arrange(client, 'shuffle')
    b = _batch()
    snapshot = {st['applicant_id']: sec_of(st) for st in S['second_years']}
    moved = S['paolo']
    other = next(v for v in (S['sec']['2A'], S['sec']['2B'], S['sec']['2C']) if v != snapshot[moved['applicant_id']])
    as_role(client, 'registrar')
    S['db'].x("UPDATE applicants SET section_id=%s WHERE applicant_id=%s", (other, moved['applicant_id']))   # manual move
    client.post('/admin/section-tools/arrange/undo/%d' % b['id'])
    assert 'Undo refused' in flashes(client)
    snapshot[moved['applicant_id']] = other
    assert {st['applicant_id']: sec_of(st) for st in S['second_years']} == snapshot
    assert _batch()['undone_at'] is None


# ============================================================================ 12
def test_13_closing_the_term_reverts_students_as_before(client):
    zed = S['zed']
    assert app_row(zed)['application_status'] == ELIGIBLE                    # never re-enrolled in T3
    as_role(client, 'registrar', 'Reg Flow')
    client.post('/admin/academic-term/toggle/%d' % S['terms']['T3'], data={'action': 'close'})
    assert app_row(zed)['application_status'] == 'Enrolled'
    assert app_row(S['quinn'])['application_status'] == 'Enrolling'          # submitted for T3: untouched
    # history is kept: T1 check-ins, the returned enrollment and every arrangement batch
    assert S['db'].one("SELECT COUNT(*) n FROM enrollment_returns WHERE applicant_id=%s", (S['omar']['applicant_id'],))['n'] == 1
    assert S['db'].one("SELECT COUNT(*) n FROM section_assignment_batches WHERE program_id=%s", (S['pid'],))['n'] == 3
