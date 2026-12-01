"""2026-12 enrollment flow, F: Sections -> Arrange Students (shuffle, rank by grade, undo)."""

import re
from collections import Counter

import pytest

from conftest import login_as, make_student, _uniq
from test_phase3_regform import _term, flashes

URL = '/admin/section-tools/arrange'


@pytest.fixture()
def term(dbx):
    before = dbx.one("SELECT id FROM academic_terms WHERE is_active=1")
    tid = _term(dbx, '2026-2027', '1st Semester', active=True)
    yield tid
    if before:
        dbx.x("UPDATE academic_terms SET is_active = (id = %s)", (before['id'],))


@pytest.fixture()
def P(dbx, term):
    pid = _uniq('ar')
    title = 'Arrange ' + pid.upper()
    dbx.x("INSERT INTO programs (program_id, title, program_code, program_name) VALUES (%s,%s,%s,%s)", (pid, title, pid.upper(), title))
    secs = {n: dbx.x("INSERT INTO sections (program_id, year_level, section_name, section_letter, max_students, is_active) "
                     "VALUES (%s,'2nd Year',%s,%s,10,1)", (pid, n, n[1])) for n in ('2A', '2B', '2C')}
    subj = dbx.x("INSERT INTO subjects (subject_code, subject_title, program_id, units, semester, year_level) "
                 "VALUES (%s,'Arr subject',%s,3,2,1)", ('ARR' + pid, pid))
    return {'pid': pid, 'title': title, 's': secs, 'subj': subj, 'term': term}


def enrolling(dbx, P, last, section='2A', gwa=None):
    s = make_student(dbx, {'title': P['title']}, status='Enrolling', student_type='existing')
    dbx.x("UPDATE applicants SET last_name=%s, first_name='S', enrollment_year_level='2nd Year', enrollment_semester='1st Semester', "
          "academic_year='2026-2027', section_id=%s WHERE applicant_id=%s", (last, P['s'][section] if section else None, s['applicant_id']))
    if gwa is not None:
        dbx.x("INSERT INTO student_grades (student_user_id, subject_id, grade, remarks, academic_year, semester) "
              "VALUES (%s,%s,%s,'PASSED','2025-2026','2nd Semester')", (s['student_user_id'], P['subj'], gwa))
    s['last'] = last
    return s


def sec_of(dbx, s):
    return dbx.one("SELECT section_id FROM applicants WHERE applicant_id=%s", (s['applicant_id'],))['section_id']


def preview(client, P, method='shuffle', target='even', **extra):
    q = {'program_id': P['pid'], 'year': 2, 'method': method, 'target': target, 'preview': '1'}
    q.update(extra)
    html = client.get(URL, query_string=q).get_data(as_text=True)
    m = re.search(r'name="fingerprint" value="([0-9a-f]+)"', html)
    seed = re.search(r'name="seed" value="(\d+)"', html)
    return html, (m.group(1) if m else None), (seed.group(1) if seed else None)


def apply(client, P, fp, seed, method='shuffle', target='even', **extra):
    data = {'program_id': P['pid'], 'year': 2, 'method': method, 'target': target, 'seed': seed, 'fingerprint': fp}
    data.update(extra)
    return client.post(URL + '/apply', data=data)


def last_batch(dbx, P):
    return dbx.one("SELECT * FROM section_assignment_batches WHERE program_id=%s ORDER BY id DESC LIMIT 1", (P['pid'],))


def test_shuffle_preview_apply_undo(client, dbx, P):
    studs = [enrolling(dbx, P, 'Shuf%02d' % i, '2A') for i in range(7)]
    checked = enrolling(dbx, P, 'Checked', '2A')
    dbx.x("INSERT INTO enrollment_checkins (student_user_id, applicant_id, academic_term_id, active, checklist_snapshot, "
          "checked_in_by, checked_in_role) VALUES (%s,%s,%s,1,'[]','Reg','registrar')",
          (checked['student_user_id'], checked['applicant_id'], P['term']))
    login_as(client, 'registrar', name='Reg One')
    html = client.get(URL, query_string={'program_id': P['pid'], 'year': 2}).get_data(as_text=True)
    assert '7 student(s) to arrange' in html and 'Checked, S &mdash; checked in' in html
    html, fp, seed = preview(client, P)
    assert fp and seed and 'id="arrange-preview"' in html
    assert all(sec_of(dbx, s) == P['s']['2A'] for s in studs)                  # preview saves nothing
    assert not last_batch(dbx, P)
    apply(client, P, fp, seed)
    b = last_batch(dbx, P)
    assert b and b['method'] == 'shuffle' and str(b['seed']) == seed and b['created_by'] == 'Reg One', flashes(client)
    counts = Counter(sec_of(dbx, s) for s in studs)
    assert sorted(counts.values()) == [2, 2, 3] and set(counts) == set(P['s'].values())
    assert sec_of(dbx, checked) == P['s']['2A']                               # never moved
    cs = {r['id']: r['current_students'] for r in dbx.q("SELECT id, current_students FROM sections WHERE program_id=%s", (P['pid'],))}
    assert cs[P['s']['2A']] == counts[P['s']['2A']] + 1                       # + the checked-in student
    # double click on apply: the same fingerprint is refused, nothing more happens
    apply(client, P, fp, seed)
    assert 'changed since your preview' in flashes(client)
    assert dbx.one("SELECT COUNT(*) n FROM section_assignment_batches WHERE program_id=%s", (P['pid'],))['n'] == 1
    # undo restores exactly
    client.post(URL + '/undo/%d' % b['id'])
    assert all(sec_of(dbx, s) == P['s']['2A'] for s in studs), flashes(client)
    b = last_batch(dbx, P)
    assert b['undone_by'] == 'Reg One' and b['undone_at'] is not None
    # a second undo: nothing to undo
    client.post(URL + '/undo/%d' % b['id'])
    assert 'already undone' in flashes(client)
    assert dbx.one("SELECT COUNT(*) n FROM enrollment_audit_log WHERE action IN ('section_arrange_apply','section_arrange_undo') "
                   "AND details LIKE %s", ('%%"batch_id": %d%%' % b['id'],))['n'] == 2


def test_shuffle_seed_is_deterministic(client, dbx, P):
    [enrolling(dbx, P, 'Det%02d' % i, '2A') for i in range(9)]
    login_as(client, 'registrar')
    a, _, _ = preview(client, P, seed='777')
    b, _, _ = preview(client, P, seed='777')
    rows = lambda h: re.findall(r'id="pv-(\d+)".*?<strong[^>]*>([^<]+)</strong>', h, re.S)
    assert rows(a) == rows(b) and len(rows(a)) == 9


def test_rank_by_grade_best_in_a_no_grade_last_then_undo(client, dbx, P):
    best = enrolling(dbx, P, 'Best', '2C', gwa=1.00)
    mid = enrolling(dbx, P, 'Mid', '2C', gwa=1.75)
    tie1 = enrolling(dbx, P, 'Abad', '2B', gwa=2.00)
    tie2 = enrolling(dbx, P, 'Zulu', '2B', gwa=2.00)
    low = enrolling(dbx, P, 'Low', '2A', gwa=2.50)
    omar = enrolling(dbx, P, 'Omar', '2A')                                    # transferee, no grades
    login_as(client, 'registrar')
    html, fp, seed = preview(client, P, method='grade_desc')
    assert 'grading scale: PH 1.00 = best' in html and 'No grade' in html
    order = re.findall(r'id="pv-(\d+)"', html)
    assert [int(x) for x in order] == [s['applicant_id'] for s in (best, mid, tie1, tie2, low, omar)]
    apply(client, P, fp, seed, method='grade_desc')
    assert [sec_of(dbx, s) for s in (best, mid, tie1, tie2, low, omar)] == \
        [P['s']['2A'], P['s']['2A'], P['s']['2B'], P['s']['2B'], P['s']['2C'], P['s']['2C']], flashes(client)
    b = last_batch(dbx, P)
    client.post(URL + '/undo/%d' % b['id'])
    assert [sec_of(dbx, s) for s in (best, mid, tie1, tie2, low, omar)] == \
        [P['s']['2C'], P['s']['2C'], P['s']['2B'], P['s']['2B'], P['s']['2A'], P['s']['2A']]


def test_fill_to_capacity_variant(client, dbx, P):
    dbx.x("UPDATE sections SET max_students=3 WHERE id=%s", (P['s']['2A'],))
    studs = [enrolling(dbx, P, 'Fill%02d' % i, None, gwa=1 + i / 10) for i in range(5)]
    login_as(client, 'registrar')
    _, fp, seed = preview(client, P, method='grade_desc', target='fill')
    apply(client, P, fp, seed, method='grade_desc', target='fill')
    assert [sec_of(dbx, s) for s in studs] == [P['s']['2A']] * 3 + [P['s']['2B']] * 2, flashes(client)


def test_undo_refused_after_a_manual_move_and_only_latest(client, dbx, P):
    studs = [enrolling(dbx, P, 'Und%02d' % i, '2A') for i in range(4)]
    login_as(client, 'registrar')
    _, fp, seed = preview(client, P)
    apply(client, P, fp, seed)
    first = last_batch(dbx, P)
    _, fp, seed = preview(client, P)
    apply(client, P, fp, seed)
    second = last_batch(dbx, P)
    assert second['id'] != first['id']
    client.post(URL + '/undo/%d' % first['id'])                                 # not the latest
    assert 'Only the latest arrangement' in flashes(client)
    snapshot = [sec_of(dbx, s) for s in studs]
    moved = studs[0]
    other = next(v for v in P['s'].values() if v != sec_of(dbx, moved))
    dbx.x("UPDATE applicants SET section_id=%s WHERE applicant_id=%s", (other, moved['applicant_id']))
    client.post(URL + '/undo/%d' % second['id'])
    msg = flashes(client)
    assert 'Undo refused' in msg and 'moved to another section since' in msg and moved['last'] in msg
    assert [sec_of(dbx, s) for s in studs[1:]] == snapshot[1:]                 # nothing partially undone
    assert last_batch(dbx, P)['undone_at'] is None


def test_section_archived_between_preview_and_apply_is_refused(client, dbx, P):
    studs = [enrolling(dbx, P, 'Arc%02d' % i, '2A') for i in range(3)]
    login_as(client, 'registrar')
    _, fp, seed = preview(client, P)
    dbx.x("UPDATE sections SET is_active=0 WHERE id=%s", (P['s']['2C'],))
    apply(client, P, fp, seed)
    assert 'changed since your preview' in flashes(client)
    assert all(sec_of(dbx, s) == P['s']['2A'] for s in studs) and not last_batch(dbx, P)


def test_finalized_regform_students_are_left_out_by_default(client, dbx, P):
    s = enrolling(dbx, P, 'Final', '2A')
    cv = dbx.x("INSERT INTO curriculum_versions (program_id, name, effective_academic_year, status) VALUES (%s,'v1','2026-2027','active')",
               (P['pid'],))
    dbx.x("INSERT INTO registration_forms (student_user_id, applicant_id, academic_term_id, curriculum_version_id, program_id, "
          "year_level, semester, classification, status, section_id, max_units, total_units, created_by, finalized_at) "
          "VALUES (%s,%s,%s,%s,%s,2,1,'Regular','finalized',%s,26,0,'t',NOW())",
          (s['student_user_id'], s['applicant_id'], P['term'], cv, P['pid'], P['s']['2A']))
    login_as(client, 'registrar')
    html = client.get(URL, query_string={'program_id': P['pid'], 'year': 2}).get_data(as_text=True)
    assert 'Final, S &mdash; regform finalized' in html and '0 student(s) to arrange' in html
    html = client.get(URL, query_string={'program_id': P['pid'], 'year': 2, 'include_finalized': '1'}).get_data(as_text=True)
    assert '1 student(s) to arrange' in html


def test_arrange_is_admin_and_registrar_only(client, dbx, P):
    for role in ('cashier', 'accounting', 'guidance'):
        login_as(client, role)
        assert client.get(URL).status_code == 302
        assert client.post(URL + '/apply', data={'program_id': P['pid'], 'year': 2}).status_code == 302
    assert not last_batch(dbx, P)
    login_as(client, 'admin')
    page = client.get('/admin/manage-sections').get_data(as_text=True)
    assert 'id="arrangeStudentsLink"' in page
