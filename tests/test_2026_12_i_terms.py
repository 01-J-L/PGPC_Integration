"""Round 2026-12-I, 3.4: the faculty portal follows the active term of Enrollment, in all three semesters."""
import json
import re
import subprocess
import sys

import pytest

from conftest import ROOT, _raw_conn, DB_NAME, login_as, make_student
from h_helpers import faculty_login, flashes, make_load, make_program, make_section, make_subject, make_user, set_setting, uniq, use_term
from i_helpers import FOLLOWS, count_queries, flag
from test_2026_12_h_cr7_terms import everywhere, status

Y1, Y2 = '2060-2061', '2061-2062'
STEPS = [(Y1, '1st Semester'), (Y1, '2nd Semester'), (Y1, 'Summer'), (Y2, '1st Semester')]


@pytest.fixture()
def w(app, dbx):
    """Four terms in two school years, one teacher, one section."""
    old, keep = dbx.one("SELECT id FROM academic_terms WHERE is_active=1"), dbx.q("SELECT * FROM system_settings")
    dbx.x("UPDATE applicants SET application_status='Dropped' WHERE application_status='Enrolled'")
    x = {'terms': [use_term(dbx, *s) for s in STEPS], 'program': make_program(dbx, uniq('ROLL'))}
    x['admin'] = make_user(dbx, 'admin', system='admission')
    x['teacher'] = make_user(dbx, 'faculty', program_id=x['program']['id'])
    x['section'] = make_section(dbx, x['program'], '1A', sy=Y1, semester=1)
    x['code'] = uniq('TC')
    x['subject'] = make_subject(dbx, x['program'], x['code'])
    x['student'] = make_student(dbx, x['program'], status='Enrolled', student_type='old')
    dbx.x("UPDATE applicants SET section_id=%s, academic_year=%s, last_name='Rollover' WHERE applicant_id=%s",
          (x['section'], Y1, x['student']['applicant_id']))
    x['reg'] = app.test_client()
    login_as(x['reg'], 'admin', name='Admin One')
    opened(x, 0)
    dbx.x("UPDATE applicants SET application_status='Enrolled', original_enrollment_status=NULL WHERE applicant_id=%s", (x['student']['applicant_id'],))
    yield x
    dbx.x("DELETE FROM academic_term_dates")
    if old:
        dbx.x("UPDATE academic_terms SET is_active=(id=%s)", (old['id'],))
    dbx.x("DELETE FROM system_settings")
    for r in keep:
        set_setting(dbx, r['setting_key'], r['setting_value'])
    dbx.x("DELETE FROM grading_formulas WHERE version_no > 1")


def opened(w, i, action='open'):
    w['reg'].post('/admin/academic-term/toggle/%d' % w['terms'][i]['id'], data={'action': action})
    return flashes(w['reg'])


def page(c, url):
    r = c.get(url)
    assert r.status_code == 200, (url, r.status_code)
    return r.get_data(as_text=True)


def settings(app, dbx):
    return {r['setting_key']: r['setting_value'] for r in dbx.q("SELECT * FROM system_settings")}


def problems():
    from website import terms
    conn = _raw_conn(DB_NAME)
    try:
        return terms.inconsistencies(conn.cursor(dictionary=True, buffered=True))
    finally:
        conn.close()


def test_year_rollover_through_all_semesters(app, dbx, w):
    """1st -> 2nd -> Summer -> 1st of the next year, by hand, with one class and scores in every term."""
    tc, ac, sid = faculty_login(app, w['teacher']), faculty_login(app, w['admin']), w['student']['applicant_id']
    seen = []
    for i, (year, sem) in enumerate(STEPS):
        if i:
            dbx.x("UPDATE applicants SET application_status='Enrolled', original_enrollment_status=NULL WHERE applicant_id=%s", (sid,))
            assert 'opened' in opened(w, i)
            assert status(dbx, w['student'])['application_status'] == 'Eligible for Enrollment'
            assert 'already the active term' in opened(w, i)                     # a stale tab
        assert set(everywhere(app, dbx).values()) == {(year, sem)} and problems() == []
        number = sem[0] if sem != 'Summer' else '3'
        html = page(ac, '/faculty/system-settings')
        assert re.search(r'%s\s*<span[^>]*>&middot; %s</span>' % (year, sem), html) and 'id="term-readonly"' in html
        assert sem + ' ' + year in page(tc, '/faculty/grades/grade_management')
        # the section of last term can be scheduled in this one
        hub = page(ac, '/faculty/section-schedule-hub')
        assert 'prog%s/sec1A/sem%s' % (w['program']['id'], number) in hub
        assert '1A' in json.dumps(ac.get('/faculty/api/get-sections/%s/sem/%s' % (w['program']['id'], number)).get_json())
        assert page(ac, '/faculty/section-grid/prog%s/sec1A/sem%s' % (w['program']['id'], number)).count(sem) >= 1
        # no class yet in the new term; then one, with no old score in it
        make_load(dbx, w['teacher'], w['code'], w['program']['code'] + ' 1A', sy=year, semester=int(number), day='Monday')
        html = page(tc, '/faculty/grades/grade_management')
        aid = dbx.one("SELECT id FROM faculty_assignments WHERE faculty_id=%s", (w['teacher']['id'],))['id']
        html = page(tc, '/faculty/grades/grade_management?assignment_id=%d' % aid)
        assert 'name="p_exam_%d" value=""' % sid in html
        tc.post('/faculty/grades/grade_management', data={'assignment_id': aid, 'student_id': sid, 'p_max_e': 100, 'p_exam_%d' % sid: 50 + i})
        seen.append(50 + i)
        for url in ('my-schedule', 'my-analytics', 'dashboard', 'grades/dashboard', 'grades/manage_classes'):
            page(tc, '/faculty/' + url)
        assert 'x-show="activeTab === %s"' % number in page(tc, '/faculty/my-schedule')
        for url in ('analytics', 'school-year-analytics', 'dashboard', 'room-schedule', 'scheduling', 'schedule-for/%d' % w['teacher']['id'],
                    'schedule-grid/%d/sem/%s' % (w['teacher']['id'], number), 'schedule/print/%d' % w['teacher']['id'], 'scheduling/print-all',
                    'grade-submission', 'grading-formula', 'absence-reports', 'grading-admin/dashboard',
                    'grading-admin/student/%d/grades?semester=%s' % (sid, number)):
            r = ac.get('/faculty/' + url, follow_redirects=True)
            assert r.status_code == 200, url
        assert sem in page(ac, '/faculty/analytics')
    got = [r['p_exam'] for r in dbx.q("SELECT g.p_exam FROM grades g JOIN grade_terms t ON t.grade_id=g.id WHERE g.student_id=%s "
                                      "ORDER BY t.academic_term_id", (sid,))]
    assert sorted(got) == seen                                                  # nothing overwritten
    # earlier terms: readable, not writable
    for i, t in enumerate(w['terms'][:-1]):
        html = page(tc, '/faculty/grades/grade_management?term_id=%d&assignment_id=%d' % (t['id'], aid))
        assert 'value="%d"' % (50 + i) in html and '<fieldset disabled' in html and '(read only)' in html
        assert t['semester'] in page(tc, '/faculty/grades/print_report/%d/prelim?term_id=%d' % (aid, t['id']))


def test_closed_enrollment_keeps_the_last_term(app, dbx, w):
    opened(w, 1)
    tc = faculty_login(app, w['teacher'])
    assert 'closed' in opened(w, 1, 'close').lower()
    assert dbx.one("SELECT COUNT(*) n FROM academic_terms WHERE is_active=1")['n'] == 0
    assert '2nd Semester ' + Y1 in page(tc, '/faculty/grades/grade_management')
    html = page(faculty_login(app, w['admin']), '/faculty/system-settings')
    assert 'Enrollment closed' in html and 'continue in the last term' in html and problems() == []


def test_disagreement_never_gives_a_half_state(app, dbx, w):
    """The copy was changed behind the program's back: the active term wins completely, and the administrator is told."""
    set_setting(dbx, 'school_year', Y2)
    set_setting(dbx, 'current_semester', '2')
    set_setting(dbx, 'semester_end_date', '2000-01-01')                 # would lock scheduling
    dbx.x("UPDATE grading_settings SET active_school_year=%s, active_semester='Summer'", (Y2,))
    set_setting(dbx, 'school_year_history', '["1999-2000"]')
    tc, ac = faculty_login(app, w['teacher']), faculty_login(app, w['admin'])
    assert '1st Semester ' + Y1 in page(tc, '/faculty/grades/grade_management')
    with app.test_request_context():
        from website.faculty.main.routes import academic_term_status, grading_active_term
        assert grading_active_term() == (Y1, 1) and academic_term_status() == (False, None)
    found = problems()
    assert len(found) == 3 and 'faculty settings' in found[0] and 'grading_settings' in found[1] and 'history' in found[2]
    for html in (page(ac, '/faculty/system-settings'), page(w['reg'], '/admin/manage-academic-term')):
        assert 'id="term-inconsistent"' in html and 'grading_settings says Summer' in html
    assert 'term-inconsistent' not in page(tc, '/faculty/system-settings')       # only for the administrator
    run = lambda *a: subprocess.run([sys.executable, 'scripts/check_terms.py', *a], cwd=ROOT, capture_output=True, text=True)
    r = run()
    assert r.returncode == 1 and '3 difference(s)' in r.stdout, r.stdout + r.stderr
    assert status(dbx, w['student'])['application_status'] == 'Enrolled'
    assert run('--repair').returncode == 0 and run().returncode == 0 and problems() == []
    assert status(dbx, w['student'])['application_status'] == 'Enrolled'         # repair moves nobody


def test_own_dates_of_the_active_term_are_used_when_the_copy_is_about_another(app, dbx, w):
    dbx.x("INSERT INTO academic_term_dates (academic_term_id, start_date, end_date, updated_by, updated_at) VALUES (%s,'2000-01-01','2000-05-01','t',NOW())",
          (w['terms'][0]['id'],))
    set_setting(dbx, 'school_year', Y2)
    with app.test_request_context():
        from website.faculty.main.routes import academic_term_status
        assert academic_term_status()[0] is True


def test_faculty_cannot_change_the_term_any_more(app, dbx, w):
    c = faculty_login(app, w['admin'])
    html = page(c, '/faculty/system-settings')
    assert 'submit_switch' not in html and 'name="new_year"' not in html
    before = (dbx.q("SELECT * FROM academic_terms ORDER BY id"), settings(app, dbx), dbx.q("SELECT * FROM academic_term_dates"))
    form = {'select_year': '', 'new_year': Y2, 'current_semester': '2', 'active_start_date': '2061-08-01', 'active_end_date': '2062-06-30',
            'sem_start_date': '2062-01-11', 'sem_end_date': '2062-05-28', 'confirm_change': str(w['terms'][3]['id'])}
    r = c.post('/faculty/system-settings', data=form)
    assert r.status_code == 302 and 'set in Enrollment' in flashes(c)
    assert before == (dbx.q("SELECT * FROM academic_terms ORDER BY id"), settings(app, dbx), dbx.q("SELECT * FROM academic_term_dates"))
    with flag(dbx, FOLLOWS, '0'):                                        # the old screen, now also with Summer
        assert 'submit_switch' in page(c, '/faculty/system-settings')
        f = dict(form, new_year=Y1, current_semester='3', sem_start_date='2061-06-01', sem_end_date='2061-07-28', active_start_date='2060-08-01',
                 active_end_date='2061-07-30', confirm_change=str(w['terms'][2]['id']))
        c.post('/faculty/system-settings', data=f)
        assert 'Summer' in flashes(c)
        assert set(everywhere(app, dbx).values()) == {(Y1, 'Summer')}


def test_flag_off_reads_the_copy(app, dbx, w):
    set_setting(dbx, 'current_semester', '2')
    tc = faculty_login(app, w['teacher'])
    with flag(dbx, FOLLOWS, '0'):
        assert '2nd Semester ' + Y1 in page(tc, '/faculty/grades/grade_management')
    assert '1st Semester ' + Y1 in page(tc, '/faculty/grades/grade_management')


def test_a_draft_of_last_year_is_not_published_with_this_years(app, dbx, w):
    label = w['program']['code'] + ' 1A'
    old = make_load(dbx, w['teacher'], w['code'], label, sy='2059-2060', semester=1, published=0)
    new = make_load(dbx, w['teacher'], w['code'], label, sy=Y1, semester=1, published=0, day='Tuesday')
    c = faculty_login(app, w['admin'])
    c.post('/faculty/section-grid/publish/%s/sec1A/sem1' % w['program']['id'])
    state = {r['id']: r['is_published'] for r in dbx.q("SELECT id, is_published FROM teaching_loads WHERE id IN (%s,%s)", (old, new))}
    assert state == {old: 0, new: 1}


def test_queries_do_not_grow(app, dbx, w):
    tc = faculty_login(app, w['teacher'])
    for url in ('/faculty/grades/grade_management', '/faculty/dashboard'):
        page(tc, url)
        with flag(dbx, FOLLOWS, '0'):
            with count_queries() as off:
                page(tc, url)
        with count_queries() as on:
            page(tc, url)
        assert on[0] <= off[0] + 1, url


def test_half_filled_settings_do_not_break_the_pages(app, dbx, w):
    """current_semester missing or unreadable, nothing active."""
    opened(w, 0, 'close')
    c = faculty_login(app, w['admin'])
    for value in ('', 'x', '3'):
        set_setting(dbx, 'current_semester', value)
        for url in ('dashboard', 'analytics', 'room-schedule', 'system-settings', 'grade-submission', 'schedule/print/%d' % w['teacher']['id']):
            page(c, '/faculty/' + url)


def test_automatic_rollover_through_all_semesters(app, dbx, w):
    """The timer opens 2nd -> Summer -> 1st of the next year by date, once each; both sides follow, also after downtime."""
    import datetime as dt
    from test_2026_12_h_cr7_terms import run_at
    for t, (a, b) in zip(w['terms'], (('2060-08-10', '2060-12-18'), ('2061-01-11', '2061-05-28'), ('2061-06-06', '2061-07-22'), ('2061-08-09', '2061-12-17'))):
        w['reg'].post('/admin/academic-term/%d/dates' % t['id'], data={'start_date': a, 'end_date': b})
    w['reg'].post('/admin/academic-term/mode', data={'mode': 'automatic'})
    assert 'ON' in flashes(w['reg'])
    enrolled = lambda: dbx.x("UPDATE applicants SET application_status='Enrolled', original_enrollment_status=NULL WHERE applicant_id=%s",
                             (w['student']['applicant_id'],))
    for day, want in (('2061-01-10', STEPS[0]), ('2061-01-11', STEPS[1]), ('2061-06-06', STEPS[2])):
        enrolled()
        run_at(app, dt.date.fromisoformat(day))
        assert set(everywhere(app, dbx).values()) == {want} and problems() == []
        assert status(dbx, w['student'])['application_status'] == ('Enrolled' if want == STEPS[0] else 'Eligible for Enrollment')
        assert run_at(app, dt.date.fromisoformat(day))[0] == 'nothing'
    assert dbx.one("SELECT setting_value v FROM system_settings WHERE setting_key='semester_end_date'")['v'] == '2061-07-22'
    assert run_at(app, dt.date(2061, 9, 30))[0] == 'opened'                       # the server was off on the first day
    assert set(everywhere(app, dbx).values()) == {STEPS[3]} and problems() == []


def test_formula_versions_apply_from_the_right_term(app, dbx, w):
    from test_2026_12_h_cr6_cr8_grading import formula_post
    ac, tc = faculty_login(app, w['admin']), faculty_login(app, w['teacher'])
    label = w['program']['code'] + ' 1A'
    for (year, sem), n in zip(STEPS, (1, 2, 3, 1)):
        make_load(dbx, w['teacher'], w['code'], label, sy=year, semester=n)
    ac.post('/faculty/grading-formula/save', data=formula_post(prelim_quiz=30, prelim_exam=40, term_id=w['terms'][2]['id']))     # general: from Summer
    assert 'Version 2' in flashes(ac)
    ac.post('/faculty/grading-formula/save', data=formula_post(prelim_quiz=50, prelim_exam=20, term_id=w['terms'][3]['id'], faculty_id=w['teacher']['id']))
    assert 'own formula' in flashes(ac)
    page(tc, '/faculty/grades/grade_management')
    aid = dbx.one("SELECT id FROM faculty_assignments WHERE faculty_id=%s", (w['teacher']['id'],))['id']
    for i, pct in enumerate(('20%', '20%', '30%', '50%')):
        if i:
            opened(w, i)
        assert 'PRELIM (%s Q' % pct in page(tc, '/faculty/grades/grade_management?assignment_id=%d' % aid), STEPS[i]
    dbx.x("DELETE FROM grading_formula_overrides")


def test_term_change_while_a_teacher_saves(app, dbx, w):
    """The scores land completely in one term, never half in each."""
    import threading
    tc, sid = faculty_login(app, w['teacher']), w['student']['applicant_id']
    label = w['program']['code'] + ' 1A'
    for (year, sem), n in zip(STEPS[:2], (1, 2)):
        make_load(dbx, w['teacher'], w['code'], label, sy=year, semester=n)
    page(tc, '/faculty/grades/grade_management')
    aid = dbx.one("SELECT id FROM faculty_assignments WHERE faculty_id=%s", (w['teacher']['id'],))['id']
    for i in range(1, 9):
        gate = threading.Barrier(2)

        def teacher():
            gate.wait()
            tc.post('/faculty/grades/grade_management', data=dict({'assignment_id': aid, 'student_id': sid}, **{
                k: v for t in 'pmf' for k, v in ((t + '_max_e', 100), ('%s_exam_%d' % (t, sid), 50 + i))}))

        def admin():
            gate.wait()
            opened(w, i % 2)
        ts = [threading.Thread(target=f) for f in (teacher, admin)]
        [t.start() for t in ts]
        [t.join() for t in ts]
        got = dbx.q("SELECT g.p_exam, g.m_exam, g.f_exam, t.academic_term_id FROM grades g JOIN grade_terms t ON t.grade_id=g.id WHERE g.student_id=%s", (sid,))
        assert len({r['academic_term_id'] for r in got}) == len(got) <= 2
        assert all(r['p_exam'] == r['m_exam'] == r['f_exam'] for r in got) and 50 + i in [r['p_exam'] for r in got]
        assert dbx.one("SELECT COUNT(*) n FROM academic_terms WHERE is_active=1")['n'] == 1 and problems() == []
