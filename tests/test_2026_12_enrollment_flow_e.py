"""2026-12 enrollment flow, E: section progression at re-enrollment (locked / choose) wired
through the student's re-enrollment form and submit route."""

import pytest

from conftest import login_as, login_student, make_student, _uniq
from test_phase3_regform import _term, flashes

ELIGIBLE = 'Eligible for Enrollment'


@pytest.fixture()
def prog(dbx):
    """A program with 2A, 2B, 2C, 3A, 3C (no 3B) and the active term restored afterwards."""
    before = dbx.one("SELECT id FROM academic_terms WHERE is_active=1")
    pid = _uniq('pe')
    title = 'Progression ' + pid.upper()
    dbx.x("INSERT INTO programs (program_id, title, program_code, program_name) VALUES (%s,%s,%s,%s)", (pid, title, pid.upper(), title))
    secs = {}
    for name in ('1A', '2A', '2B', '2C', '3A', '3C'):
        yl = {'1': '1st Year', '2': '2nd Year', '3': '3rd Year'}[name[0]]
        secs[name] = dbx.x("INSERT INTO sections (program_id, year_level, section_name, section_letter, max_students, is_active) "
                           "VALUES (%s,%s,%s,%s,40,1)", (pid, yl, name, name[1]))
    other = _uniq('po')
    dbx.x("INSERT INTO programs (program_id, title, program_code, program_name) VALUES (%s,%s,%s,%s)",
          (other, 'Other ' + other, other.upper(), 'Other ' + other))
    secs['other_2A'] = dbx.x("INSERT INTO sections (program_id, year_level, section_name, section_letter, max_students, is_active) "
                             "VALUES (%s,'2nd Year','2A','A',40,1)", (other,))
    yield {'pid': pid, 'title': title, 'sections': secs}
    dbx.x("DELETE FROM system_settings WHERE setting_key='section_progression_mode'")
    if before:
        dbx.x("UPDATE academic_terms SET is_active = (id = %s)", (before['id'],))


def set_mode(dbx, mode):
    dbx.x("INSERT INTO system_settings (setting_key, setting_value) VALUES ('section_progression_mode', %s) "
          "ON DUPLICATE KEY UPDATE setting_value = VALUES(setting_value)", (mode,))


def continuing(dbx, prog, section, year='2nd Year', sem='1st Semester', ay='2026-2027'):
    """An existing student enrolled last term (moved to Eligible by the term opening)."""
    s = make_student(dbx, {'title': prog['title']}, status=ELIGIBLE, student_type='existing')
    dbx.x("UPDATE applicants SET enrollment_year_level=%s, enrollment_semester=%s, academic_year=%s, section_id=%s, "
          "original_enrollment_status='Enrolled', enrollment_student_type='Existing' WHERE applicant_id=%s",
          (year, sem, ay, prog['sections'][section] if section else None, s['applicant_id']))
    return s


def submit(client, s, prog, section_id=None, program=None):
    data = {'program_choice': program or prog['title']}
    if section_id is not None:
        data['section_id'] = section_id
    return client.post('/submit-re-enrollment/%d' % s['applicant_id'], data=data)


def row(dbx, s):
    return dbx.one("SELECT application_status, enrollment_year_level, section_id, enrollment_semester FROM applicants "
                   "WHERE applicant_id=%s", (s['applicant_id'],))


def form(client, s):
    return client.get('/enrollment-form/%d' % s['applicant_id']).get_data(as_text=True)


# --- same school year: 1st -> 2nd semester ------------------------------------

def test_locked_same_school_year_keeps_the_section(client, dbx, prog):
    _term(dbx, '2026-2027', '2nd Semester', active=True)
    set_mode(dbx, 'locked')
    quinn = continuing(dbx, prog, '2A')
    login_student(client, quinn['student_user_id'])
    html = form(client, quinn)
    assert 'id="section_locked"' in html and 'value="2A"' in html
    submit(client, quinn, prog)
    r = row(dbx, quinn)
    assert (r['application_status'], r['enrollment_year_level'], r['section_id']) == ('Enrolling', '2nd Year', prog['sections']['2A'])
    assert dbx.one("SELECT current_students FROM sections WHERE id=%s", (prog['sections']['2A'],))['current_students'] == 1


def test_choose_same_school_year_only_same_year_sections_and_tampering_refused(client, dbx, prog):
    _term(dbx, '2026-2027', '2nd Semester', active=True)
    set_mode(dbx, 'choose')
    rhea = continuing(dbx, prog, '2A')
    login_student(client, rhea['student_user_id'])
    html = form(client, rhea)
    for name in ('2A', '2B', '2C'):
        assert 'value="%d"' % prog['sections'][name] in html
    assert 'value="%d"' % prog['sections']['3A'] not in html
    for bad in (prog['sections']['3A'], prog['sections']['other_2A'], '', 'abc'):
        submit(client, rhea, prog, section_id=bad)
        assert row(dbx, rhea)['application_status'] == ELIGIBLE, bad
        assert 'section' in flashes(client).lower()
    submit(client, rhea, prog, section_id=prog['sections']['2B'])
    r = row(dbx, rhea)
    assert (r['application_status'], r['section_id']) == ('Enrolling', prog['sections']['2B'])


def test_choose_refuses_a_full_section(client, dbx, prog):
    _term(dbx, '2026-2027', '2nd Semester', active=True)
    set_mode(dbx, 'choose')
    dbx.x("UPDATE sections SET max_students=0 WHERE id=%s", (prog['sections']['2C'],))
    s = continuing(dbx, prog, '2A')
    login_student(client, s['student_user_id'])
    assert 'value="%d"' % prog['sections']['2C'] not in form(client, s)
    submit(client, s, prog, section_id=prog['sections']['2C'])
    assert row(dbx, s)['application_status'] == ELIGIBLE


# --- next school year: 2nd sem -> 1st sem ---------------------------------------

def test_locked_next_school_year_moves_up_and_missing_target_is_flagged(client, dbx, prog):
    _term(dbx, '2027-2028', '1st Semester', active=True)
    set_mode(dbx, 'locked')
    quinn = continuing(dbx, prog, '2A', sem='2nd Semester')
    paolo = continuing(dbx, prog, '1A', year='1st Year', sem='2nd Semester')
    b = continuing(dbx, prog, '2B', sem='2nd Semester')          # 3B does not exist
    login_student(client, quinn['student_user_id'])
    submit(client, quinn, prog)
    assert (row(dbx, quinn)['enrollment_year_level'], row(dbx, quinn)['section_id']) == ('3rd Year', prog['sections']['3A'])
    login_student(client, paolo['student_user_id'])
    submit(client, paolo, prog)
    assert (row(dbx, paolo)['enrollment_year_level'], row(dbx, paolo)['section_id']) == ('2nd Year', prog['sections']['2A'])
    login_student(client, b['student_user_id'])
    assert 'id="section_not_available"' in form(client, b)
    submit(client, b, prog)
    r = row(dbx, b)
    assert (r['application_status'], r['enrollment_year_level'], r['section_id']) == ('Enrolling', '3rd Year', None)
    assert 'not available yet' in flashes(client)
    assert 'Your section is not available yet; the Registrar will assign you.' in client.get('/application-status').get_data(as_text=True)
    # never placed silently in 3A / 3C
    assert dbx.one("SELECT COUNT(*) n FROM applicants WHERE applicant_id=%s AND section_id IS NOT NULL", (b['applicant_id'],))['n'] == 0
    login_as(client, 'registrar')
    page = client.get('/admin/applications/enrolling?needs_section=1').get_data(as_text=True)
    assert 'Needs section' in page and 'data-applicant-id="%d"' % b['applicant_id'] in page
    assert 'data-applicant-id="%d"' % quinn['applicant_id'] not in page


def test_choose_next_school_year_offers_next_year_with_capacity(client, dbx, prog):
    _term(dbx, '2027-2028', '1st Semester', active=True)
    set_mode(dbx, 'choose')
    dbx.x("UPDATE sections SET max_students=1 WHERE id=%s", (prog['sections']['3A'],))
    first = continuing(dbx, prog, '2B', sem='2nd Semester')
    second = continuing(dbx, prog, '2C', sem='2nd Semester')
    login_student(client, first['student_user_id'])
    html = form(client, first)
    assert 'value="%d"' % prog['sections']['3A'] in html and 'value="%d"' % prog['sections']['3C'] in html
    submit(client, first, prog, section_id=prog['sections']['3A'])
    assert row(dbx, first)['section_id'] == prog['sections']['3A']
    login_student(client, second['student_user_id'])
    assert 'value="%d"' % prog['sections']['3A'] not in form(client, second)          # 3A is full now
    submit(client, second, prog, section_id=prog['sections']['3A'])
    assert row(dbx, second)['application_status'] == ELIGIBLE
    submit(client, second, prog, section_id=prog['sections']['3C'])
    assert row(dbx, second)['section_id'] == prog['sections']['3C']


def test_student_without_section_chooses_even_when_locked(client, dbx, prog):
    _term(dbx, '2026-2027', '2nd Semester', active=True)
    set_mode(dbx, 'locked')
    s = continuing(dbx, prog, None)
    login_student(client, s['student_user_id'])
    html = form(client, s)
    assert 'name="section_id" id="section_id"' in html
    submit(client, s, prog, section_id=prog['sections']['2C'])
    assert row(dbx, s)['section_id'] == prog['sections']['2C']


def test_second_year_spelled_out_still_progresses(client, dbx, prog):
    _term(dbx, '2027-2028', '1st Semester', active=True)
    set_mode(dbx, 'locked')
    s = continuing(dbx, prog, '2A', year='2nd Year', sem='2nd Semester')
    dbx.x("UPDATE sections SET year_level='Second Year' WHERE id=%s", (prog['sections']['2A'],))
    dbx.x("UPDATE sections SET year_level='Third Year' WHERE id=%s", (prog['sections']['3A'],))
    login_student(client, s['student_user_id'])
    submit(client, s, prog)
    assert row(dbx, s)['section_id'] == prog['sections']['3A']


def test_returned_student_resubmits_without_advancing_again(client, dbx, prog):
    term = _term(dbx, '2027-2028', '1st Semester', active=True)
    set_mode(dbx, 'locked')
    s = continuing(dbx, prog, '2A', sem='2nd Semester')
    login_student(client, s['student_user_id'])
    submit(client, s, prog)
    assert row(dbx, s)['enrollment_year_level'] == '3rd Year'
    login_as(client, 'registrar', name='Reg One')
    r = client.post('/admin/enrollment/%d/action' % s['applicant_id'], json={'action': 'reject', 'term_id': term, 'reason': 'Wrong documents'})
    assert r.get_json()['success'], r.get_json()
    login_student(client, s['student_user_id'])
    submit(client, s, prog)
    r = row(dbx, s)
    assert (r['application_status'], r['enrollment_year_level'], r['section_id']) == ('Enrolling', '3rd Year', prog['sections']['3A'])


# --- the admin setting ------------------------------------------------------------

def test_toggle_is_admin_or_registrar_only_and_audited(client, dbx, prog):
    login_as(client, 'cashier')
    client.post('/admin/academic-term/progression-mode', data={'mode': 'choose'})
    assert not dbx.one("SELECT 1 x FROM system_settings WHERE setting_key='section_progression_mode'")
    login_as(client, 'registrar', name='Reg One')
    client.post('/admin/academic-term/progression-mode', data={'mode': 'nonsense'})
    assert not dbx.one("SELECT 1 x FROM system_settings WHERE setting_key='section_progression_mode'")
    client.post('/admin/academic-term/progression-mode', data={'mode': 'choose'})
    assert dbx.one("SELECT setting_value FROM system_settings WHERE setting_key='section_progression_mode'")['setting_value'] == 'choose'
    a = dbx.one("SELECT details, performed_by FROM enrollment_audit_log WHERE action='section_progression_mode' ORDER BY id DESC LIMIT 1")
    assert a['performed_by'] == 'Reg One' and '"after": "choose"' in a['details']
    login_as(client, 'admin')
    page = client.get('/admin/manage-academic-term').get_data(as_text=True)
    assert 'Keep students in their section letter' in page and 'Let students choose their section' in page
    assert 'value="choose" class="mt-1" checked' in page
