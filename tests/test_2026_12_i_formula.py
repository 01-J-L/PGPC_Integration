"""Round 2026-12-I, 3.5b: an own grading formula for one teacher."""
import datetime
import io
import re
import threading

import pytest
from openpyxl import load_workbook

from conftest import make_student
from h_helpers import faculty_login, flashes, make_load, make_section, make_subject, make_user, uniq, use_term
from i_helpers import count_queries, flag
from test_2026_12_h_cr6_cr8_grading import T1, T2, form, formula_post, g, rows, save, submit, window          # noqa: F401
from test_2026_12_i_excel import at, book, download, upload
from website.grading import formula as F, sheet as S

URL = '/faculty/grading-formula'
OWN = dict(prelim_quiz=40, prelim_exam=30)                       # prelim: 40 / 20 / 10 / 30
P1, P_OWN = round(16 + 18 + 8.5 + 39), round(32 + 18 + 8.5 + 23.4)
PARTS2 = {'q1': 100, 'recit': 90, 'act1': 85, 'exam': 50}
Q1, Q_OWN = round(20 + 18 + 8.5 + 25), round(40 + 18 + 8.5 + 15)


@pytest.fixture()
def w(app, dbx, g):
    """The class of `g` plus the same kind of class of a second teacher."""
    g['t_b'] = make_user(dbx, 'faculty', program_id=g['program']['id'])
    g['code_b'], g['section_b'] = uniq('GC'), make_section(dbx, g['program'], '1B')
    make_subject(dbx, g['program'], g['code_b'])
    make_load(dbx, g['t_b'], g['code_b'], g['program']['code'] + ' 1B', sy=T1[0], semester=1)
    g['student_b'] = make_student(dbx, g['program'], status='Enrolled')
    dbx.x("UPDATE applicants SET section_id=%s WHERE applicant_id=%s", (g['section_b'], g['student_b']['applicant_id']))
    b = dict(g, teacher=g['t_b'], students=[g['student_b']], tc=faculty_login(app, g['t_b']))
    b['tc'].get('/faculty/grades/grade_management')
    b['class'] = dbx.one("SELECT id FROM faculty_assignments WHERE faculty_id=%s", (g['t_b']['id'],))['id']
    g['b'] = b
    save(g, scores=PARTS2)
    save(b, scores=PARTS2)
    yield g
    dbx.x("DELETE FROM submission_formula_overrides")
    dbx.x("DELETE FROM class_submissions")
    dbx.x("DELETE FROM grading_formula_overrides")
    dbx.x("DELETE FROM grades WHERE faculty_id=%s", (g['t_b']['id'],))
    dbx.x("DELETE FROM grade_windows")


def own(w, teacher=None, term=None, client=None, **over):
    c = client or w['ac']
    c.post(URL + '/save', data=formula_post(faculty_id=(teacher or w['teacher'])['id'], term_id=(term or w['t1'])['id'], **dict(OWN, **over)))
    return flashes(c)


def remove(w, reason='no longer needed', term=None):
    w['ac'].post(URL + '/save', data={'faculty_id': w['teacher']['id'], 'remove': '1', 'confirm': '1', 'reason': reason, 'term_id': (term or w['t1'])['id']})
    return flashes(w['ac'])


def prelim(dbx, w):
    return [r['prelim_grade'] for r in rows(dbx, w)]


def test_only_that_teachers_drafts_change(dbx, w):
    assert prelim(dbx, w) == [Q1] * 3 and Q1 != Q_OWN
    d = w['ac'].post(URL + '/preview?impact=1', data=formula_post(faculty_id=w['teacher']['id'], term_id=w['t1']['id'], **OWN)).get_json()
    assert (d['classes'], d['students'], d['applies_now']) == (1, 3, True)
    d = w['ac'].post(URL + '/preview?impact=1', data=formula_post(term_id=w['t1']['id'], **OWN)).get_json()
    assert d['classes'] >= 2 and d['students'] >= 4
    msg = own(w)
    assert 'own formula of' in msg and '3 draft record(s)' in msg
    assert prelim(dbx, w) == [Q_OWN] * 3 and prelim(dbx, w['b']) == [Q1]
    # both teachers save again: each with the own rule
    save(w, scores=PARTS2)
    save(w['b'], scores=PARTS2)
    assert prelim(dbx, w) == [Q_OWN] * 3 and prelim(dbx, w['b']) == [Q1]
    log = dbx.one("SELECT details FROM enrollment_audit_log WHERE action='grading_formula_teacher' ORDER BY id DESC LIMIT 1")['details']
    assert 'board resolution' in log


def test_every_place_uses_the_own_formula(app, dbx, w):
    """Scale and weights: the teacher's screen, Excel, import, print, class record, student records, admin edit."""
    scale = dict(scale_from=[90, 60, 0], scale_point=[1.5, 2.5, 4.5])
    assert 'saved' in own(w, **scale)
    html = w['tc'].get('/faculty/grades/grade_management?assignment_id=%d' % w['class']).get_data(as_text=True)
    assert 'PRELIM (40% Q, 20% R, 10% A, 30% E)' in html and re.search(r'<td class="col-blue">%d</td>\s*<td class="col-blue">2.50</td>' % Q_OWN, html)
    _, ws = book(download(w))
    assert ws[at('p_q1', S.ROW_PCT)].value == '40%' and '>=90,1.5,IF' in ws[at('prelim_point', S.FIRST)].value and 'of this teacher' in ws['A3'].value
    assert 'imported grades for 3' in upload(w, download(w))
    assert prelim(dbx, w) == [Q_OWN] * 3
    assert '2.50' in w['tc'].get('/faculty/grades/print_report/%d/prelim' % w['class']).get_data(as_text=True)
    assert 'formula version 1' in w['ac'].get('/faculty/grade-submission/class/%d' % w['class']).get_data(as_text=True)
    sid = w['students'][0]['applicant_id']
    html = w['ac'].get('/faculty/grading-admin/student/%d/grades' % sid).get_data(as_text=True)
    row = html[html.index(w['code']):]
    assert '>2.50<' in row[:row.index('</tr>')]
    gid = rows(dbx, w)[0]['id']
    assert 'of this teacher' in w['ac'].get('/faculty/grading-admin/grade/%d/edit' % gid).get_data(as_text=True)
    # the other teacher: nothing of it
    html = w['b']['tc'].get('/faculty/grades/grade_management?assignment_id=%d' % w['b']['class']).get_data(as_text=True)
    assert 'PRELIM (20% Q' in html and '2.50</td>' in html      # 72 -> 2.50 on the general scale


def test_a_file_downloaded_before_the_own_formula_is_out_of_date(dbx, w):
    data = download(w)
    own(w)
    msg = upload(w, data)
    assert 'out of date' in msg and 'of this teacher' in msg and 'manipulated' not in msg


def test_general_change_skips_teachers_with_an_own_formula(dbx, w):
    own(w)
    w['ac'].post(URL + '/save', data=formula_post(prelim_recitation=30, prelim_exam=40, term_id=w['t1']['id']))
    assert 'Version 2' in flashes(w['ac'])
    assert prelim(dbx, w) == [Q_OWN] * 3
    assert prelim(dbx, w['b']) == [round(20 + 27 + 8.5 + 20)]
    d = w['ac'].post(URL + '/preview?impact=1', data=formula_post(term_id=w['t1']['id'])).get_json()
    assert d['classes'] >= 1
    assert 'general formula again' in remove(w) and prelim(dbx, w) == [round(20 + 27 + 8.5 + 20)] * 3            # falls back to version 2, not 1


def test_submitted_class_keeps_the_version_it_was_submitted_with(dbx, w):
    window(w, True, datetime.datetime(2050, 12, 18, 17, 0))
    own(w)
    assert 'was submitted' in submit(w)
    before = rows(dbx, w)
    link = dbx.one("SELECT * FROM submission_formula_overrides")
    sub = dbx.one("SELECT * FROM class_submissions WHERE faculty_assignment_id=%s", (w['class'],))
    assert link['class_submission_id'] == sub['id'] and sub['formula_id'] == 1
    assert '0 draft record(s)' in remove(w)                                                 # removing it does not touch the submitted class
    assert rows(dbx, w) == before
    html = w['tc'].get('/faculty/grades/grade_management?assignment_id=%d' % w['class']).get_data(as_text=True)
    assert 'PRELIM (40% Q' in html                                                          # still shown with the formula it was graded with
    assert book(download(w))[1][at('p_q1', S.ROW_PCT)].value == '40%'
    # returned and submitted again: now with the general formula
    w['ac'].post('/faculty/grade-submission/return/%d' % w['class'], data={'reason': 'please correct'})
    flashes(w['ac'])
    assert 'was submitted' in submit(w)
    assert prelim(dbx, w) == [Q1] * 3 and dbx.q("SELECT * FROM submission_formula_overrides") == []


def test_class_submitted_before_the_own_formula_is_not_touched(dbx, w):
    window(w, True, datetime.datetime(2050, 12, 18, 17, 0))
    submit(w)
    before = rows(dbx, w)
    assert '0 draft record(s)' in own(w)
    assert rows(dbx, w) == before
    html = w['tc'].get('/faculty/grades/grade_management?assignment_id=%d' % w['class']).get_data(as_text=True)
    assert 'PRELIM (20% Q' in html


def test_it_starts_in_the_chosen_term(app, dbx, w):
    t2 = use_term(dbx, *T2)
    use_term(dbx, *T1)
    assert 'saved' in own(w, term=t2) and prelim(dbx, w) == [Q1] * 3
    assert 'starts later' in w['ac'].get(URL).get_data(as_text=True)
    assert 'already the formula' in own(w, term=t2)
    with app.app_context():
        from website import db
        from website.models import AcademicTerm
        a, b = db.session.get(AcademicTerm, w['t1']['id']), db.session.get(AcademicTerm, t2['id'])
        fid = w['teacher']['id']
        assert F.for_term(a, fid).override_id is None and F.for_term(b, fid).override_id and F.for_term(b).id == 1
        assert F.for_term(b, w['t_b']['id']).id == 1 and F.for_term(None, fid).id == 1
    use_term(dbx, *T2)
    assert 'past term' in own(w, term=w['t1'], prelim_quiz=30, prelim_exam=40)
    # the records of the earlier term are still shown with the earlier formula
    html = w['tc'].get('/faculty/grades/grade_management?term_id=%d&assignment_id=%d' % (w['t1']['id'], w['class'])).get_data(as_text=True)
    assert 'PRELIM (20% Q' in html


def test_refusals(dbx, w):
    for over, said in (({'prelim_quiz': 50}, 'total exactly 100'), ({'reason': ''}, 'reason'), ({'confirm': ''}, 'Tick'),
                       ({'scale_from': [90, 50], 'scale_point': [1, 3]}, 'gap'), ({'prelim_quiz': 20, 'prelim_exam': 50}, 'already the formula')):
        assert said in own(w, **over), over
    assert 'Choose a teacher' in own(w, teacher={'id': 99999999}) and 'Choose a teacher' in own(w, teacher=w['admin'])
    assert 'has no own formula' in remove(w)
    assert dbx.q("SELECT * FROM grading_formula_overrides") == [] and prelim(dbx, w) == [Q1] * 3


def test_two_admins_save_at_once(app, dbx, w):
    cs, out = [faculty_login(app, w['admin']) for _ in range(4)], []
    gate = threading.Barrier(4)

    def go(i):
        gate.wait()
        out.append(own(w, client=cs[i], prelim_quiz=30 + i, prelim_exam=40 - i))
    ts = [threading.Thread(target=go, args=(i,)) for i in range(4)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    v = [r['version_no'] for r in dbx.q("SELECT version_no FROM grading_formula_overrides ORDER BY id")]
    assert v == list(range(1, len(v) + 1)) and sum('is saved' in m for m in out) == len(v) >= 1
    assert len(set(prelim(dbx, w))) == 1


def test_pages_history_and_remove_button(app, dbx, w):
    html = w['ac'].get(URL).get_data(as_text=True)
    assert 'No teacher has an own formula' in html and 'removeOwn' not in html
    own(w)
    own(w, prelim_quiz=30, prelim_exam=40)
    html = w['ac'].get(URL).get_data(as_text=True)
    assert 'faculty_id=%d' % w['teacher']['id'] in html and 'version 2 is used now' in html and 'value="20"' in html
    html = w['ac'].get(URL + '?faculty_id=%d' % w['teacher']['id']).get_data(as_text=True)
    assert 'own formula, set by the Administrator' in html and 'id="removeOwn"' in html and 'name="prelim_quiz" aria-label="Prelim Quiz percent" value="30"' in html
    remove(w)
    html = w['ac'].get(URL + '?faculty_id=%d' % w['teacher']['id']).get_data(as_text=True)
    assert 'the general formula is used' in html and 'Version 3: back to the general formula' in html and 'Version 1 ' in html


@pytest.mark.parametrize('role', ['dean', 'program_chair', 'faculty'])
def test_others_view_their_own_effective_formula_only(app, dbx, w, role):
    u = make_user(dbx, role, department='CCBA', program_id=w['program']['id'])
    c = faculty_login(app, u)
    assert 'the general formula is used' in c.get(URL).get_data(as_text=True)
    assert 'saved' in own(w, teacher=u)
    html = c.get(URL).get_data(as_text=True)
    assert 'Your classes: own formula, set by the Administrator' in html and 'value="40"' in html and 'Save the new version' not in html
    own(w)
    assert 'value="20"' in c.get(URL + '?general=1').get_data(as_text=True)
    html = c.get(URL + '?faculty_id=%d' % w['teacher']['id']).get_data(as_text=True)
    assert w['teacher']['username'].title() not in html                                     # not the formula of somebody else
    assert 'permission' in own(w, client=c, prelim_quiz=10, prelim_exam=60)
    assert dbx.one("SELECT COUNT(*) n FROM grading_formula_overrides")['n'] == 2


def test_flag_off_and_database_not_migrated(app, dbx, w):
    own(w)
    page = '/faculty/grades/grade_management?assignment_id=%d' % w['class']
    from website import schema_guard
    with flag(dbx, 'i5_faculty_formula_override', '0'):
        assert 'PRELIM (20% Q' in w['tc'].get(page).get_data(as_text=True) and 'id="who"' not in w['ac'].get(URL).get_data(as_text=True)
        assert 'switched off' in own(w, prelim_quiz=30, prelim_exam=40)
    schema_guard._cache['migration:' + F.OVERRIDES] = (False, 9e18)
    try:
        assert 'PRELIM (20% Q' in w['tc'].get(page).get_data(as_text=True)
        for url in (URL, '/faculty/grade-submission', '/faculty/grade-submission/class/%d' % w['class']):
            assert w['ac'].get(url).status_code == 200
        assert 'switched off' in own(w, prelim_quiz=30, prelim_exam=40)
    finally:
        schema_guard.forget('migration:' + F.OVERRIDES)
    assert 'PRELIM (40% Q' in w['tc'].get(page).get_data(as_text=True)


def test_queries_with_and_without_own_formulas(dbx, w):
    page = '/faculty/grades/grade_management?assignment_id=%d' % w['class']
    w['tc'].get(page)
    with count_queries() as none:
        w['tc'].get(page)
    own(w)
    with count_queries() as some:
        w['tc'].get(page)
    assert some[0] <= none[0] + 2


def test_every_caller_passes_the_teacher():
    """A caller that knows the class but not its teacher would grade with the wrong formula. Every call is listed here."""
    import glob
    import os
    root = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'website')
    general = []
    for f in glob.glob(root + '/**/*.py', recursive=True):
        for line in open(f, encoding='utf-8'):
            for call in re.findall(r'\b(?:F|gf)\.for_term\(([^()]*(?:\([^()]*\))?[^()]*)\)', line):
                if ',' not in call:
                    general.append((os.path.basename(f), call.strip()))
    assert sorted(general) == sorted([
        ('windows.py', 'cls.term'),                # submit(): class_submissions.formula_id points to the general table
        ('windows.py', 'effective_term'), ('windows.py', 'effective_term'),      # save_formula(); save_override(): what "general" means in the audit
        ('windows.py', 'current'),                 # save_formula(): is the new general version in force now?
        ('routes.py', 'None')])                    # a record without a term: the newest general scale, as before
