"""CR-6 and CR-8 through the real pages: class records per term, submission window, formula versions."""
import datetime
import io
import json
import threading

import pytest

from conftest import make_student
from h_helpers import (faculty_login, flashes, make_load, make_program, make_section, make_subject, make_user, set_setting,
                       uniq, use_term)

T1, T2 = ('2050-2051', '1st Semester'), ('2051-2052', '1st Semester')
DEADLINE = datetime.datetime(2050, 12, 18, 17, 0)
M = datetime.timedelta(minutes=1)


@pytest.fixture()
def g(app, dbx, monkeypatch):
    """One teacher, one class of three students, feature ON, and a clock the test controls."""
    from website.grading import windows
    w = {'t1': use_term(dbx, *T1), 'now': DEADLINE - datetime.timedelta(days=3)}
    monkeypatch.setattr(windows, 'now', lambda: w['now'])
    set_setting(dbx, 'h6_grade_submission', '1')
    w['program'] = make_program(dbx, uniq('GP'))
    w['section'] = make_section(dbx, w['program'], '1A')
    w['code'] = uniq('GC')
    w['subject'] = make_subject(dbx, w['program'], w['code'])
    w['teacher'] = make_user(dbx, 'faculty', program_id=w['program']['id'])
    w['admin'] = make_user(dbx, 'admin', system='admission')
    w['label'] = w['program']['code'] + ' 1A'
    make_load(dbx, w['teacher'], w['code'], w['label'], sy=T1[0], semester=1)
    w['students'] = [make_student(dbx, w['program'], status='Enrolled') for _ in range(3)]
    for i, s in enumerate(w['students']):
        dbx.x("UPDATE applicants SET section_id=%s, last_name=%s, old_student_id=%s WHERE applicant_id=%s",
              (w['section'], 'Ñame%d' % i, uniq('GID'), s['applicant_id']))
    w['tc'], w['ac'] = faculty_login(app, w['teacher']), faculty_login(app, w['admin'])
    w['tc'].get('/faculty/grades/grade_management')
    w['class'] = dbx.one("SELECT id FROM faculty_assignments WHERE faculty_id=%s", (w['teacher']['id'],))['id']
    yield w
    dbx.x("DELETE FROM class_submissions")
    dbx.x("DELETE FROM grades WHERE faculty_id=%s", (w['teacher']['id'],))
    dbx.x("DELETE FROM grading_formulas WHERE version_no > 1")
    dbx.x("DELETE FROM system_settings WHERE setting_key='h6_grade_submission'")


PARTS = {'q1': 80, 'recit': 90, 'act1': 85, 'exam': 78}
FULL = {'q1': 'q1', 'recit': 'r', 'act1': 'act1', 'exam': 'e'}


def form(w, scores=PARTS, only=None, action='draft'):
    d = {'assignment_id': w['class'], 'action': action, 'student_id': [s['applicant_id'] for s in w['students']]}
    for t in 'pmf':
        for k, mx in FULL.items():
            d['%s_max_%s' % (t, mx)] = 100
            for s in w['students'] if only is None else only:
                if k in scores:
                    d['%s_%s_%d' % (t, k, s['applicant_id'])] = scores[k]
    return d


def save(w, **kw):
    r = w['tc'].post('/faculty/grades/grade_management', data=form(w, **kw))
    return r, flashes(w['tc'])


def rows(dbx, w, teacher=None):
    return dbx.q("SELECT g.*, gt.academic_term_id, gt.section_id FROM grades g LEFT JOIN grade_terms gt ON gt.grade_id=g.id "
                 "WHERE g.faculty_id=%s ORDER BY g.id", ((teacher or w['teacher'])['id'],))


def submit(w, client=None):
    c = client or w['tc']
    c.post('/faculty/grades/submit/%d' % w['class'])
    return flashes(c)


def state(dbx, w):
    r = dbx.one("SELECT status FROM class_submissions WHERE faculty_assignment_id=%s", (w['class'],))
    return r['status'] if r else None


def window(w, open_=None, deadline=None, reason='school calendar'):
    out = ''
    if deadline is not None:
        w['ac'].post('/faculty/grade-submission/deadline', data={'deadline': deadline.strftime('%Y-%m-%dT%H:%M'), 'reason': reason})
        out += flashes(w['ac'])
    if open_ is not None:
        w['ac'].post('/faculty/grade-submission/switch', data={'open': '1' if open_ else '0', 'reason': reason})
        out += flashes(w['ac'])
    return out


# --------------------------------------------------------------------------- drafts and the calculation

def test_request_example_through_the_page(dbx, g):
    r, msg = save(g)
    assert 'Draft saved' in msg
    for x in rows(dbx, g):
        assert [x[k] for k in ('prelim_grade', 'midterm_grade', 'final_term_grade', 'midterm_standing', 'final_grade', 'final_grade_point')] \
            == [82, 81, 82, 82, 82, 2.0]
        assert (x['academic_term_id'], x['section_id']) == (g['t1']['id'], g['section'])
    page = g['tc'].get('/faculty/grades/grade_management?assignment_id=%d' % g['class']).get_data(as_text=True)
    assert 'PRELIM (20% Q, 20% R, 10% A, 50% E)' in page and 'MIDTERM (20% Q, 10% R, 20% A, 50% E)' in page
    assert 'value="80"></td>' in page


@pytest.mark.parametrize('bad', ['-1', '100.5', 'abc', 'nan'])
def test_invalid_scores_save_nothing(dbx, g, bad):
    save(g)
    before = rows(dbx, g)
    r, msg = save(g, scores=dict(PARTS, q1=bad))
    assert 'No grades were saved' in msg and rows(dbx, g) == before


def test_blank_and_zero_perfect_score(dbx, g):
    save(g, scores={'exam': 78}, only=g['students'][:1])
    first, second = rows(dbx, g)[0], rows(dbx, g)[1]
    assert first['p_q1'] is None and first['prelim_grade'] == 39 and second['final_grade_point'] == 5.0
    d = form(g)
    d['p_max_q1'] = 0
    g['tc'].post('/faculty/grades/grade_management', data=d)
    assert rows(dbx, g)[0]['prelim_grade'] == round(0 + 18 + 8.5 + 39)
    d['p_max_q1'] = 'ten'
    g['tc'].post('/faculty/grades/grade_management', data=d)
    assert 'whole number' in flashes(g['tc'])


def test_teacher_cannot_write_into_other_classes_or_students(app, dbx, g):
    other = make_user(dbx, 'faculty')
    c = faculty_login(app, other)
    c.post('/faculty/grades/grade_management', data=form(g))
    assert 'not in your schedule' in flashes(c) and not rows(dbx, g) and not rows(dbx, g, other)
    stranger = make_student(dbx, g['program'], status='Enrolled')
    g['students'].append(stranger)
    save(g)
    assert len(rows(dbx, g)) == 3


# --------------------------------------------------------------------------- terms

def test_next_year_starts_empty_and_the_old_scores_stay(app, dbx, g):
    save(g)
    old = rows(dbx, g)
    t2 = use_term(dbx, *T2)
    make_load(dbx, g['teacher'], g['code'], g['label'], sy=T2[0], semester=1)
    page = g['tc'].get('/faculty/grades/grade_management?assignment_id=%d' % g['class']).get_data(as_text=True)
    assert 'value="80"></td>' not in page and 'Ñame0' in page                        # same class, no old scores
    save(g, scores=dict(PARTS, exam=100))
    now = rows(dbx, g)
    assert now[:3] == old and len(now) == 6 and {r['academic_term_id'] for r in now[3:]} == {t2['id']}
    # the old term is still there, read only
    past = '/faculty/grades/grade_management?term_id=%d&assignment_id=%d' % (g['t1']['id'], g['class'])
    page = g['tc'].get(past).get_data(as_text=True)
    assert 'value="78"' in page and '(read only)' in page and '<fieldset disabled' in page and 'SAVE DRAFT' not in page
    r = g['tc'].post(past, data=form(g, scores={'exam': 1}))                      # a forged POST to the old term
    assert rows(dbx, g)[:3] == old
    ex = g['tc'].get('/faculty/grades/grade_management/export/%d?term_id=%d' % (g['class'], g['t1']['id']))
    from openpyxl import load_workbook
    assert load_workbook(io.BytesIO(ex.data)).active.cell(row=10, column=3).value == 80      # 2026-12-I: Q1 of the first student in the new layout


def test_perfect_scores_belong_to_the_term(dbx, g):
    save(g)
    use_term(dbx, *T2)
    make_load(dbx, g['teacher'], g['code'], g['label'], sy=T2[0], semester=1)
    d = form(g, scores={'exam': 40})
    for t in 'pmf':
        d['%s_max_e' % t] = 50
    g['tc'].post('/faculty/grades/grade_management', data=d)
    maxes = {r['academic_term_id']: json.loads(r['max_scores'])['p_max_exam'] for r in
             dbx.q("SELECT * FROM class_term_settings WHERE faculty_assignment_id=%s", (g['class'],))}
    assert sorted(maxes.values()) == [50, 100]
    page = g['tc'].get('/faculty/grades/grade_management?term_id=%d&assignment_id=%d' % (g['t1']['id'], g['class'])).get_data(as_text=True)
    assert 'name="p_max_e" value="100"' in page


# --------------------------------------------------------------------------- the window

def test_window_every_case(app, dbx, g):
    save(g)
    link = '/faculty/grades/submit/%d' % g['class']
    page = lambda: g['tc'].get('/faculty/grades/grade_management?assignment_id=%d' % g['class']).get_data(as_text=True)
    # OFF
    assert 'is closed' in submit(g) and 'data-window="closed"' in page()
    # ON without a deadline
    window(g, open_=True)
    assert 'no deadline' in submit(g)
    window(g, deadline=DEADLINE)
    assert 'data-window="open"' in page() and '3 days 0 h left' in page()
    # one minute after
    g['now'] = DEADLINE + M
    assert 'The deadline was' in submit(g) and state(dbx, g) == 'draft' or state(dbx, g) is None
    # extended for one teacher only
    other = make_user(dbx, 'faculty')
    until = DEADLINE + datetime.timedelta(hours=2)
    ext = lambda uid: g['ac'].post('/faculty/grade-submission/extend', data={'user_id': uid, 'until': until.strftime('%Y-%m-%dT%H:%M'), 'reason': 'was sick'})
    ext(other['id'])
    assert 'may submit until' in flashes(g['ac']) and 'The deadline was' in submit(g)
    # extended for all
    window(g, deadline=DEADLINE + 5 * M)
    assert 'was submitted' in submit(g) and state(dbx, g) == 'submitted'
    log = [r['action'] for r in dbx.q("SELECT action FROM enrollment_audit_log WHERE academic_term_id=%s AND action LIKE 'grade%%' ORDER BY id", (g['t1']['id'],))]
    assert log[-5:] == ['grade_window_switch', 'grade_window_deadline', 'grade_window_extension', 'grade_window_deadline', 'grades_submit']


def test_one_minute_before_and_own_extension(dbx, g):
    save(g)
    window(g, True, DEADLINE)
    g['now'] = DEADLINE - M
    assert 'was submitted' in submit(g)
    row = dbx.one("SELECT on_extension FROM class_submissions WHERE faculty_assignment_id=%s", (g['class'],))
    assert row['on_extension'] == 0
    # returned after the deadline: the class can be edited, but submitted only with an extension
    g['now'] = DEADLINE + M
    g['ac'].post('/faculty/grade-submission/return/%d' % g['class'], data={'reason': 'wrong exam scores'})
    assert state(dbx, g) == 'returned'
    page = g['tc'].get('/faculty/grades/grade_management?assignment_id=%d' % g['class']).get_data(as_text=True)
    assert 'wrong exam scores' in page
    assert 'Draft saved' in save(g, scores=dict(PARTS, exam=90))[1]
    assert 'The deadline was' in submit(g)
    g['ac'].post('/faculty/grade-submission/extend', data={'user_id': g['teacher']['id'], 'until': (DEADLINE + 60 * M).strftime('%Y-%m-%dT%H:%M'),
                                                           'reason': 'returned class'})
    assert 'was submitted' in submit(g)
    row = dbx.one("SELECT * FROM class_submissions WHERE faculty_assignment_id=%s", (g['class'],))
    assert (row['status'], row['submit_count'], row['on_extension']) == ('submitted', 2, 1)


def test_locked_class_refuses_edit_and_import(dbx, g):
    save(g)
    template = g['tc'].get('/faculty/grades/grade_management/export/%d' % g['class']).data
    window(g, True, DEADLINE)
    submit(g)
    before = rows(dbx, g)
    assert 'is locked' in save(g, scores=dict(PARTS, exam=1))[1]
    g['tc'].post('/faculty/grades/grade_management/import/%d' % g['class'], data={'file': (io.BytesIO(template), 'x.xlsx')},
                 content_type='multipart/form-data')
    assert 'is locked' in flashes(g['tc']) and rows(dbx, g) == before
    assert 'already submitted' in submit(g)
    # the lock stays when the feature is switched off, and the administrator can still return the class
    set_setting(dbx, 'h6_grade_submission', '0')
    assert 'is locked' in save(g)[1]
    g['ac'].post('/faculty/grade-submission/return/%d' % g['class'], data={'reason': 'feature is off'})
    assert 'Grades updated successfully' in save(g)[1]


def test_summary_names_missing_and_failing(dbx, g):
    save(g, only=g['students'][:1])
    page = g['tc'].get('/faculty/grades/submit/%d' % g['class']).get_data(as_text=True)
    assert 'perfect score: 2 student(s)' in page.replace('\n', ' ') or '2 student(s)' in page
    assert 'no score at all' in page and 'Failing: 2' in page


def test_empty_class_record_cannot_be_submitted(dbx, g):
    window(g, True, DEADLINE)
    assert 'No score has been encoded' in submit(g) and state(dbx, g) is None


def test_two_tabs_submit_at_once(app, dbx, g):
    save(g)
    window(g, True, DEADLINE)
    clients = [faculty_login(app, g['teacher']) for _ in range(2)]
    gate, out = threading.Barrier(2), []

    def go(c):
        gate.wait()
        out.append(submit(g, c))
    ts = [threading.Thread(target=go, args=(c,)) for c in clients]
    [t.start() for t in ts]; [t.join() for t in ts]
    assert sum('was submitted' in m for m in out) == 1, out
    assert dbx.one("SELECT submit_count n FROM class_submissions WHERE faculty_assignment_id=%s", (g['class'],))['n'] == 1


def test_draft_and_submit_at_the_same_time_never_change_a_submitted_class(app, dbx, g):
    save(g)
    window(g, True, DEADLINE)
    a, b = faculty_login(app, g['teacher']), faculty_login(app, g['teacher'])
    gate = threading.Barrier(2)
    ts = [threading.Thread(target=lambda: (gate.wait(), submit(g, a))),
          threading.Thread(target=lambda: (gate.wait(), b.post('/faculty/grades/grade_management', data=form(g, scores=dict(PARTS, exam=100)))))]
    [t.start() for t in ts]; [t.join() for t in ts]
    assert state(dbx, g) == 'submitted'
    log = json.loads(dbx.one("SELECT details FROM enrollment_audit_log WHERE action='grades_submit' ORDER BY id DESC LIMIT 1")['details'])
    finals = {r['final_grade'] for r in rows(dbx, g)}
    assert len(finals) == 1 and log['students'] == 3


@pytest.mark.parametrize('role', ['dean', 'program_chair', 'faculty'])
def test_only_the_admin_manages_the_window(app, dbx, g, role):
    save(g)
    window(g, True, DEADLINE)
    submit(g)
    u = make_user(dbx, role, department='CCBA' if role == 'dean' else None, program_id=g['program']['id'] if role == 'program_chair' else None)
    c = faculty_login(app, u)
    before = (dbx.q("SELECT * FROM grade_windows"), dbx.q("SELECT * FROM grade_extensions"), dbx.q("SELECT * FROM class_submissions"))
    for url, d in (('switch', {'open': '0'}), ('deadline', {'deadline': '2060-01-01T00:00'}), ('extend', {'user_id': u['id'], 'until': '2060-01-01T00:00'}),
                   ('return/%d' % g['class'], {}), ('link-term', {'faculty_id': 1, 'subject_id': 1, 'term_id': 1})):
        assert c.post('/faculty/grade-submission/' + url, data=dict(d, reason='let me do it')).status_code == 302
    assert (dbx.q("SELECT * FROM grade_windows"), dbx.q("SELECT * FROM grade_extensions"), dbx.q("SELECT * FROM class_submissions")) == before
    page = c.get('/faculty/grade-submission').get_data(as_text=True)
    sees = role == 'program_chair'                                # own program; the CCBA dean and another teacher do not
    assert (g['code'] in page) == sees and 'Close submission' not in page
    assert (c.get('/faculty/grade-submission/class/%d' % g['class']).status_code == 200) == sees


def test_progress_list(app, dbx, g):
    code2 = uniq('GC')
    make_subject(dbx, g['program'], code2)
    make_load(dbx, g['teacher'], code2, g['label'], day='Tuesday', sy=T1[0], semester=1)
    page = lambda: g['ac'].get('/faculty/grade-submission').get_data(as_text=True)
    assert page().count('data-state="not started"') >= 2
    save(g)
    assert 'data-class="%d" data-state="draft"' % g['class'] in page() and '3 / 3' in page()
    window(g, True, DEADLINE)
    submit(g)
    assert 'data-class="%d" data-state="submitted"' % g['class'] in page()
    g['now'] = DEADLINE + M
    assert '>late<' in page()


def test_feature_off_is_todays_screen(dbx, g):
    set_setting(dbx, 'h6_grade_submission', '0')
    r, msg = save(g)
    assert 'Grades updated successfully' in msg
    page = g['tc'].get('/faculty/grades/grade_management?assignment_id=%d' % g['class']).get_data(as_text=True)
    assert 'SAVE &amp; CALCULATE' in page or 'SAVE & CALCULATE' in page
    assert 'SUBMIT GRADES' not in page
    assert 'not in use' in submit(g) and state(dbx, g) is None


def test_submitting_does_not_touch_the_registrar_grades(dbx, g):
    before = dbx.q("SELECT * FROM student_grades")
    save(g)
    window(g, True, DEADLINE)
    submit(g)
    assert dbx.q("SELECT * FROM student_grades") == before


# --------------------------------------------------------------------------- Excel

@pytest.mark.parametrize('layout', ['0', '1'])
def test_export_import_round_trip(dbx, g, layout):
    save(g)
    set_setting(dbx, 'i2_sheet_like_screen', layout)                            # 2026-12-I: the older layout (flag OFF) still works
    names, first = (5, 6) if layout == '0' else (8, 10)
    from openpyxl import load_workbook
    data = g['tc'].get('/faculty/grades/grade_management/export/%d' % g['class']).data
    wb = load_workbook(io.BytesIO(data))
    ws = wb.active
    col = [c.value for c in ws[names]].index('PRELIM EXAM') + 1
    ws.cell(row=first, column=col).value = 100
    ws.cell(row=first + 1, column=col).value = 101                                      # above the perfect score: that cell is refused
    ws.cell(row=first + 3, column=2).value = 'Somebody Else'
    out = io.BytesIO()
    wb.save(out)
    g['tc'].post('/faculty/grades/grade_management/import/%d' % g['class'], data={'file': (io.BytesIO(out.getvalue()), 'x.xlsx')},
                 content_type='multipart/form-data')
    msg = flashes(g['tc'])
    dbx.x("DELETE FROM system_settings WHERE setting_key='i2_sheet_like_screen'")
    assert 'imported grades for 3' in msg and 'exceeds max 100' in msg and 'not in this class list' in msg
    got = rows(dbx, g)
    assert got[0]['prelim_grade'] == round(16 + 18 + 8.5 + 50) and got[1]['prelim_grade'] == 82 and len(got) == 3


# --------------------------------------------------------------------------- formula

def formula_post(**over):
    from website.grading.formula import V1
    d = {'%s_%s' % (p, k): v for p, w in V1['components'].items() for k, v in w.items()}
    d.update(standing_prelim=50, standing_midterm=50, final_standing=60, final_finals=40, reason='board resolution', confirm='1',
             scale_from=[a for a, _ in V1['scale']], scale_point=[b for _, b in V1['scale']])
    d.update(over)
    return d


def test_formula_change_recalculates_drafts_only(app, dbx, g):
    save(g)
    window(g, True, DEADLINE)
    submit(g)
    locked = rows(dbx, g)
    # a second class of the same teacher stays a draft
    code2 = uniq('GC')
    make_subject(dbx, g['program'], code2)
    make_load(dbx, g['teacher'], code2, g['label'], day='Tuesday', sy=T1[0], semester=1)
    g['tc'].get('/faculty/grades/grade_management')
    first = g['class']
    g['class'] = dbx.one("SELECT MAX(id) id FROM faculty_assignments WHERE faculty_id=%s", (g['teacher']['id'],))['id']
    save(g)
    new = dict(term_id=g['t1']['id'], prelim_quiz=10, prelim_exam=60)
    r = g['ac'].post('/faculty/grading-formula/preview?impact=1', data=formula_post(**new)).get_json()
    assert r['ok'] and r['classes'] == 1 and r['students'] == 3
    g['ac'].post('/faculty/grading-formula/save', data=formula_post(**new))
    assert 'Version 2 is saved. 3 draft' in flashes(g['ac'])
    now = rows(dbx, g)
    assert now[:3] == locked                                                   # submitted: untouched
    assert {x['prelim_grade'] for x in now[3:]} == {round(8 + 18 + 8.5 + 46.8)}
    page = g['tc'].get('/faculty/grades/grade_management?assignment_id=%d' % g['class']).get_data(as_text=True)
    assert 'PRELIM (10% Q, 20% R, 10% A, 60% E)' in page
    page = g['tc'].get('/faculty/grades/grade_management?assignment_id=%d' % first).get_data(as_text=True)
    assert 'PRELIM (20% Q, 20% R, 10% A, 50% E)' in page                      # the version it was submitted with


def test_formula_from_a_later_term(app, dbx, g):
    save(g)
    before = rows(dbx, g)
    t2 = use_term(dbx, *T2)
    use_term(dbx, *T1)
    scale = [[90, 1.0], [75, 3.0], [0, 5.0]]
    g['ac'].post('/faculty/grading-formula/save', data=formula_post(term_id=t2['id'], scale_from=[a for a, _ in scale], scale_point=[b for _, b in scale]))
    assert 'Version 2 is saved. 0 draft' in flashes(g['ac']) and rows(dbx, g) == before
    use_term(dbx, *T2)
    make_load(dbx, g['teacher'], g['code'], g['label'], sy=T2[0], semester=1)
    save(g)
    assert rows(dbx, g)[:3] == before and {x['final_grade_point'] for x in rows(dbx, g)[3:]} == {3.0}
    pr = g['tc'].get('/faculty/grades/print_report/%d/prelim?term_id=%d' % (g['class'], g['t1']['id'])).get_data(as_text=True)
    assert '2.00' in pr and '3.00' not in pr
    # not from a past term
    g['ac'].post('/faculty/grading-formula/save', data=formula_post(term_id=g['t1']['id'], prelim_quiz=10, prelim_exam=60))
    assert 'not from a past term' in flashes(g['ac'])


def test_formula_refusals(app, dbx, g):
    n = lambda: dbx.one("SELECT COUNT(*) n FROM grading_formulas")['n']
    before = n()
    url = '/faculty/grading-formula/save'
    for over, word in (({'prelim_quiz': 21}, 'exactly 100%'), ({'confirm': ''}, 'Tick the confirmation'), ({'reason': ''}, 'reason'),
                       ({}, 'Nothing changed'), ({'prelim_quiz': "20; DROP TABLE grades"}, 'not a number')):
        g['ac'].post(url, data=formula_post(term_id=g['t1']['id'], **over))
        assert word in flashes(g['ac']), word
    for role in ('dean', 'program_chair', 'faculty'):
        c = faculty_login(app, make_user(dbx, role, department='CCBA'))
        page = c.get('/faculty/grading-formula')
        assert page.status_code == 200 and b'Save the new version' not in page.data
        c.post(url, data=formula_post(term_id=g['t1']['id'], prelim_quiz=10, prelim_exam=60))
    set_setting(dbx, 'h8_grading_formula', '0')
    g['ac'].post(url, data=formula_post(term_id=g['t1']['id'], prelim_quiz=10, prelim_exam=60))
    dbx.x("DELETE FROM system_settings WHERE setting_key='h8_grading_formula'")
    assert n() == before


# --------------------------------------------------------------------------- rows from before the update

def test_linking_of_existing_rows(app, dbx, g):
    """The rule of migration 0035, on rows as they were before it."""
    save(g)
    ids = [r['id'] for r in rows(dbx, g)]
    dbx.x("DELETE FROM grade_terms WHERE faculty_id=%s", (g['teacher']['id'],))
    from conftest import _raw_conn, DB_NAME
    from website.grading.linking import analyse
    conn = _raw_conn(DB_NAME)

    def mine():
        res = analyse(conn.cursor(buffered=True))
        conn.rollback()
        return [l for l in res['links'] if l[0] in ids], [u for u in res['uncertain'] if u[0] in ids]
    links, unsure = mine()
    assert [l[0] for l in links] == ids and {(l[1], l[5]) for l in links} == {(g['t1']['id'], g['section'])} and not unsure
    # the same subject in two school years: not certain, unless a registration form says which
    make_load(dbx, g['teacher'], g['code'], g['label'], sy='2049-2050', semester=1)
    dbx.x("INSERT IGNORE INTO academic_terms (year_name, semester, is_active, max_units) VALUES ('2049-2050','1st Semester',0,26)")
    links, unsure = mine()
    assert not links and len(unsure) == 3 and 'in 2 terms' in unsure[0][3]
    # nothing is shown as this term's score, nothing is changed, and the administrator can say which term it is
    before = [{k: v for k, v in r.items() if k not in ('academic_term_id', 'section_id')} for r in rows(dbx, g)]
    page = g['tc'].get('/faculty/grades/grade_management?assignment_id=%d' % g['class']).get_data(as_text=True)
    assert 'value="80"></td>' not in page and '3 older score row(s)' in page
    assert g['code'] in g['ac'].get('/faculty/grade-submission').get_data(as_text=True)
    g['ac'].post('/faculty/grade-submission/link-term', data={'faculty_id': g['teacher']['id'], 'subject_id': g['subject'], 'term_id': g['t1']['id']})
    assert '3 score row(s) now belong' in flashes(g['ac'])
    assert [{k: v for k, v in r.items() if k not in ('academic_term_id', 'section_id')} for r in rows(dbx, g)] == before
    assert 'value="80"></td>' in g['tc'].get('/faculty/grades/grade_management?assignment_id=%d' % g['class']).get_data(as_text=True)
    conn.close()


def test_before_the_migration_the_screen_works_as_before(app, dbx, g, monkeypatch):
    from website.grading import classes, windows
    monkeypatch.setattr(classes, 'tied', lambda: False)
    assert 'Grades updated successfully' in save(g)[1]
    assert len(rows(dbx, g)) == 3 and {r['academic_term_id'] for r in rows(dbx, g)} == {None}
    assert 'value="80"></td>' in g['tc'].get('/faculty/grades/grade_management?assignment_id=%d' % g['class']).get_data(as_text=True)
    assert g['ac'].get('/faculty/grade-submission').status_code == 200


def test_extend_several_teachers_at_once(dbx, g):
    window(g, True, DEADLINE)
    others = [make_user(dbx, 'faculty') for _ in range(2)]
    ids = [g['teacher']['id']] + [o['id'] for o in others]
    until = (DEADLINE + 90 * M).strftime('%Y-%m-%dT%H:%M')
    page = g['ac'].get('/faculty/grade-submission').get_data(as_text=True)
    assert 'Extend for teachers' in page and 'data-ext-all' in page
    g['ac'].post('/faculty/grade-submission/extend', data={'user_id': ids, 'until': until, 'reason': 'records were late'})
    assert '3 teachers may submit until' in flashes(g['ac'])
    got = {r['user_id'] for r in dbx.q("SELECT user_id FROM grade_extensions WHERE academic_term_id=%s", (g['t1']['id'],))}
    assert set(ids) <= got
    # all or none: a wrong id among them changes nothing
    later = (DEADLINE + 300 * M).strftime('%Y-%m-%dT%H:%M')
    g['ac'].post('/faculty/grade-submission/extend', data={'user_id': [others[0]['id'], 999999999], 'until': later, 'reason': 'records were late'})
    assert 'Choose the teacher' in flashes(g['ac'])
    row = dbx.one("SELECT until FROM grade_extensions WHERE academic_term_id=%s AND user_id=%s", (g['t1']['id'], others[0]['id']))
    assert row['until'] == DEADLINE + 90 * M
    # nobody chosen
    g['ac'].post('/faculty/grade-submission/extend', data={'until': later, 'reason': 'records were late'})
    assert 'at least one teacher' in flashes(g['ac'])


def test_deans_are_not_offered_extensions(dbx, g):
    window(g, True, DEADLINE)
    dean = make_user(dbx, 'dean', department='CCBA', name='Zz Dean Extension')
    chair = make_user(dbx, 'program_chair', name='Zz Chair Extension')
    page = g['ac'].get('/faculty/grade-submission').get_data(as_text=True)
    form = page.split('id="extendForm"', 1)[1].split('</form>', 1)[0]
    assert 'value="%d"' % chair['id'] in form and 'value="%d"' % dean['id'] not in form
    until = (DEADLINE + 90 * M).strftime('%Y-%m-%dT%H:%M')
    g['ac'].post('/faculty/grade-submission/extend', data={'user_id': [chair['id'], dean['id']], 'until': until, 'reason': 'records were late'})
    assert 'is a dean' in flashes(g['ac'])
    assert not dbx.q("SELECT 1 FROM grade_extensions WHERE user_id IN (%s, %s)", (chair['id'], dean['id']))
