"""2026-12 enrollment flow: C (Force to Enrolling needs year + section) and D (a returned
enrollment goes back to 'Eligible for Enrollment')."""

import json

from conftest import login_as, login_student, make_student, _uniq
from test_phase3_regform import world, student_in, create, flashes        # noqa: F401  (fixtures)
from test_phase4_finance import run, A, reset_policy                       # noqa: F401
from test_down_payments import finalize
from test_phase5_checkin import approve

ELIGIBLE = 'Eligible for Enrollment'


def eligible(dbx, world, year='1st Year', semester='2nd Semester', ay='2025-2026', section=None):
    s = student_in(dbx, world, year_level=year, section=section)
    dbx.x("UPDATE applicants SET application_status=%s, enrollment_semester=%s, academic_year=%s, "
          "enrollment_student_type='Existing' WHERE applicant_id=%s", (ELIGIBLE, semester, ay, s['applicant_id']))
    return s


def app_row(dbx, s):
    return dbx.one("SELECT application_status, enrollment_year_level, section_id, enrollment_semester, academic_year, "
                   "admin_notes, program_choice FROM applicants WHERE applicant_id=%s", (s['applicant_id'],))


def force(client, ids, year=None, section=None):
    if len(ids) == 1:
        data = {'status': 'Enrolling'}
        if year:
            data['year_level'] = year
        if section:
            data['section_id'] = section
        return client.post('/admin/application/%d/status' % ids[0], data=data)
    return client.post('/admin/applications/bulk-update-status',
                       json={'ids': ids, 'action': 'Enrolling', 'type': 'status', 'year_level': year, 'section_id': section})


def other_program(dbx):
    pid = _uniq('op')
    title = 'Other Program ' + pid.upper()
    dbx.x("INSERT INTO programs (program_id, title, program_code, program_name) VALUES (%s,%s,%s,%s)",
          (pid, title, pid.upper(), title))
    sec = dbx.x("INSERT INTO sections (program_id, year_level, section_name, section_letter, max_students, is_active) "
                "VALUES (%s,'2nd Year','2A','A',40,1)", (pid,))
    return {'pid': pid, 'title': title, 'section': sec}


# ---------------------------------------------------------------------------
# C
# ---------------------------------------------------------------------------

def test_force_to_enrolling_requires_year_and_section(client, dbx, world):
    s = eligible(dbx, world)
    login_as(client, 'registrar', name='Reg One')
    for kwargs in ({}, {'year': '2nd Year'}, {'section': world['sections']['2A']}, {'year': 'x', 'section': 1}):
        r = force(client, [s['applicant_id']], **kwargs)
        assert r.status_code == 400 and not r.get_json()['success'], kwargs
        assert app_row(dbx, s)['application_status'] == ELIGIBLE


def test_force_to_enrolling_with_year_and_section_sets_term_and_capacity(client, dbx, world):
    s = eligible(dbx, world)            # 1st Year, 2nd Semester 2025-2026 -> 2nd Year
    login_as(client, 'registrar', name='Reg One')
    ctx = client.get('/admin/section-tools/placement/context?ids=%d' % s['applicant_id']).get_json()
    assert ctx['success'] and ctx['expected_year'] == '2nd Year' and ctx['program_id'] == world['pid']
    secs = client.get('/admin/section-tools/placement/sections', query_string={
        'program_id': world['pid'], 'year': '2nd Year', 'need': 1}).get_json()['sections']
    assert [x['name'] for x in secs] == ['2A'] and secs[0]['label'] == '2A — 0/40'
    r = force(client, [s['applicant_id']], '2nd Year', world['sections']['2A'])
    assert r.get_json()['success'], r.get_json()
    row = app_row(dbx, s)
    assert (row['application_status'], row['enrollment_year_level'], row['section_id']) == ('Enrolling', '2nd Year', world['sections']['2A'])
    assert (row['enrollment_semester'], row['academic_year']) == ('1st Semester', '2026-2027')        # the active term
    assert dbx.one("SELECT current_students FROM sections WHERE id=%s", (world['sections']['2A'],))['current_students'] == 1
    audit = dbx.one("SELECT performed_by, details FROM enrollment_audit_log WHERE action='force_enrolling' AND applicant_id=%s",
                    (s['applicant_id'],))
    assert audit['performed_by'] == 'Reg One' and json.loads(audit['details'])['section_id'][1] == world['sections']['2A']
    # double click: same request again changes nothing more
    assert force(client, [s['applicant_id']], '2nd Year', world['sections']['2A']).get_json()['success']
    assert dbx.one("SELECT current_students FROM sections WHERE id=%s", (world['sections']['2A'],))['current_students'] == 1
    assert dbx.one("SELECT COUNT(*) n FROM applicants WHERE section_id=%s AND application_status='Enrolling'",
                   (world['sections']['2A'],))['n'] == 1


def test_force_refuses_wrong_year_other_program_and_inactive_sections(client, dbx, world):
    s = eligible(dbx, world)
    login_as(client, 'admin', name='Admin One')
    r = force(client, [s['applicant_id']], '2nd Year', world['sections']['1A'])          # 1st-year section
    assert r.status_code == 400 and '2nd Year' in r.get_json()['message']
    o = other_program(dbx)
    r = force(client, [s['applicant_id']], '2nd Year', o['section'])                     # another program
    assert r.status_code == 400 and 'another program' in r.get_json()['message']
    dbx.x("UPDATE sections SET is_active=0 WHERE id=%s", (world['sections']['2A'],))
    try:
        r = force(client, [s['applicant_id']], '2nd Year', world['sections']['2A'])
        assert r.status_code == 400 and 'not active' in r.get_json()['message']
        secs = client.get('/admin/section-tools/placement/sections', query_string={
            'program_id': world['pid'], 'year': '2nd Year'}).get_json()['sections']
        assert secs == []
    finally:
        dbx.x("UPDATE sections SET is_active=1 WHERE id=%s", (world['sections']['2A'],))
    assert app_row(dbx, s)['application_status'] == ELIGIBLE


def test_bulk_force_mixed_programs_is_refused(client, dbx, world):
    a = eligible(dbx, world)
    o = other_program(dbx)
    b = make_student(dbx, {'title': o['title']}, status=ELIGIBLE)
    login_as(client, 'registrar', name='Reg One')
    ctx = client.get('/admin/section-tools/placement/context?ids=%d,%d' % (a['applicant_id'], b['applicant_id'])).get_json()
    assert not ctx['success'] and o['title'] in ctx['message'] and world['title'] in ctx['message']
    r = force(client, [a['applicant_id'], b['applicant_id']], '2nd Year', world['sections']['2A'])
    assert r.status_code == 400 and 'same program' in r.get_json()['message']
    assert app_row(dbx, a)['application_status'] == ELIGIBLE and app_row(dbx, b)['application_status'] == ELIGIBLE


def test_bulk_force_over_capacity_changes_nothing(client, dbx, world):
    studs = [eligible(dbx, world) for _ in range(3)]
    dbx.x("UPDATE sections SET max_students=2 WHERE id=%s", (world['sections']['2A'],))
    login_as(client, 'registrar', name='Reg One')
    r = force(client, [s['applicant_id'] for s in studs], '2nd Year', world['sections']['2A'])
    assert r.status_code == 400 and 'needs 3 seat(s), has 2' in r.get_json()['message']
    assert all(app_row(dbx, s)['application_status'] == ELIGIBLE for s in studs)
    r = force(client, [s['applicant_id'] for s in studs[:2]], '2nd Year', world['sections']['2A'])
    assert r.get_json()['success'], r.get_json()
    assert dbx.one("SELECT current_students FROM sections WHERE id=%s", (world['sections']['2A'],))['current_students'] == 2


def test_force_refused_for_checked_in_student_and_for_other_roles(client, dbx, world):
    s = eligible(dbx, world)
    login_as(client, 'cashier')
    assert force(client, [s['applicant_id']], '2nd Year', world['sections']['2A']).status_code == 401
    assert client.get('/admin/section-tools/placement/context?ids=%d' % s['applicant_id']).status_code == 401
    dbx.x("INSERT INTO enrollment_checkins (student_user_id, applicant_id, academic_term_id, active, checklist_snapshot, "
          "checked_in_by, checked_in_role) VALUES (%s,%s,%s,1,'[]','Reg','registrar')",
          (s['student_user_id'], s['applicant_id'], world['t1']))
    login_as(client, 'registrar')
    r = force(client, [s['applicant_id']], '2nd Year', world['sections']['2A'])
    assert r.status_code == 400 and 'undo the check-in first' in r.get_json()['message']


# ---------------------------------------------------------------------------
# D
# ---------------------------------------------------------------------------

def reject(client, s, world, reason='Your Form 138 is unreadable'):
    return client.post('/admin/enrollment/%d/action' % s['applicant_id'],
                       json={'action': 'reject', 'term_id': world['t1'], 'reason': reason})


def test_reject_returns_student_to_eligible_and_keeps_history(app, client, dbx, world):
    s = student_in(dbx, world, section='1A')                     # Enrolling, 1A
    dbx.x("UPDATE sections SET current_students=1 WHERE id=%s", (world['sections']['1A'],))
    fid = finalize(client, dbx, s, world)
    approve(app, s, world, 'documents')
    login_as(client, 'registrar', name='Reg One')
    before = dbx.one("SELECT enrolling FROM (SELECT COALESCE(SUM(application_status='Enrolling'),0) enrolling FROM applicants) t")['enrolling']
    assert reject(client, s, world, '').status_code == 400               # a reason is required
    r = reject(client, s, world)
    assert r.get_json()['success'], r.get_json()
    row = app_row(dbx, s)
    assert row['application_status'] == ELIGIBLE
    assert (row['program_choice'], row['enrollment_year_level'], row['section_id']) == (world['title'], '1st Year', world['sections']['1A'])
    assert 'Enrollment returned by Reg One: Your Form 138 is unreadable' in row['admin_notes']
    assert dbx.one("SELECT current_students FROM sections WHERE id=%s", (world['sections']['1A'],))['current_students'] == 0
    assert dbx.one("SELECT status FROM registration_forms WHERE id=%s", (fid,))['status'] == 'draft'
    ret = dbx.one("SELECT reason, regform_reopened, returned_by FROM enrollment_returns WHERE applicant_id=%s", (s['applicant_id'],))
    assert ret == {'reason': 'Your Form 138 is unreadable', 'regform_reopened': 1, 'returned_by': 'Reg One'}
    # the approvals given for the term stay as history
    assert dbx.one("SELECT i.status FROM enrollment_checklist_items i JOIN enrollment_checklist_requirements r ON r.id=i.requirement_id "
                   "WHERE r.code='documents' AND i.student_user_id=%s", (s['student_user_id'],))['status'] == 'approved'
    assert dbx.one("SELECT COUNT(*) n FROM enrollment_audit_log WHERE action='return_enrollment' AND applicant_id=%s",
                   (s['applicant_id'],))['n'] == 1
    after = dbx.one("SELECT COALESCE(SUM(application_status='Enrolling'),0) n FROM applicants")['n']
    assert after == before - 1
    # the Enrolling list and the check-in queue no longer show the student
    q = client.get('/admin/enrollment-checkin/', query_string={'program': world['title']}).get_data(as_text=True)
    assert 'Dela Cruz' not in q
    # a second reject is refused (not Enrolling any more)
    assert reject(client, s, world).status_code == 400
    # the student sees the reason
    login_student(client, s['student_user_id'])
    page = client.get('/application-status').get_data(as_text=True)
    assert 'Your enrollment was returned: Your Form 138 is unreadable' in page and 'Please review and submit again.' in page


def test_returned_new_student_can_submit_again(client, dbx, world):
    s = make_student(dbx, {'title': world['title']}, status='Enrolling')
    login_as(client, 'registrar', name='Reg One')
    assert reject(client, s, world, 'Missing PSA birth certificate').get_json()['success']
    assert app_row(dbx, s)['application_status'] == ELIGIBLE
    login_student(client, s['student_user_id'])
    client.post('/submit-enrollment/%d' % s['applicant_id'],
                data={'year_level': '1st Year', 'semester': '1st Semester', 'program_choice': world['title']})
    assert app_row(dbx, s)['application_status'] == 'Enrolling', flashes(client)
    page = client.get('/application-status').get_data(as_text=True)
    assert 'Your enrollment was returned' not in page


def test_reject_is_refused_for_a_checked_in_student(client, dbx, world):
    s = student_in(dbx, world, section='1A')
    dbx.x("INSERT INTO enrollment_checkins (student_user_id, applicant_id, academic_term_id, active, checklist_snapshot, "
          "checked_in_by, checked_in_role) VALUES (%s,%s,%s,1,'[]','Reg','registrar')",
          (s['student_user_id'], s['applicant_id'], world['t1']))
    login_as(client, 'registrar')
    r = reject(client, s, world)
    assert r.status_code == 400 and 'Undo the check-in first' in r.get_json()['message']
    assert app_row(dbx, s)['application_status'] == 'Enrolling'
