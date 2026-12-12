"""2026-12: Lecture and Laboratory grading sheets.

The administrator marks a curriculum subject "With Laboratory"; its classes then use the LAB sheet (lab exercises, practical
exam, lab grade, lecture grade) under a formula version that has the Laboratory part. The formula of the school's two sheets
is filled in by one button of the formula editor; only the administrator saves formulas and sheet types. With it, the class
record shows the columns of GRADING_SHEET_LECTURE_ONLY.xlsx / GRADING_SHEET_TEMPLATE_WITH_LAB.xlsx and Excel gives that file."""
import io
import re

import pytest
from openpyxl import load_workbook

from conftest import login_as
from h_helpers import faculty_login, flashes, make_load, make_subject, uniq
from i_helpers import curriculum_subject
from test_2026_12_h_cr6_cr8_grading import DEADLINE, T1, form, g, rows, submit, window          # noqa: F401
from website.grading import formula as F, school_sheet as X, sheet as S

BASE = '/faculty/grades/grade_management'
LAB = {'lab1': 90, 'lab2': 80, 'lab3': 70, 'prac': 88}


def sheet_formula(term_id, **over):
    d = {k: v for k, v in F.form_fields(F.SHEET).items()}
    d.update(term_id=term_id, reason='grading sheets of the school', confirm='1',
             scale_from=[a for a, _ in F.SHEET['scale']], scale_point=[b for _, b in F.SHEET['scale']])
    d.update(over)
    return d


def set_type(client, cs_id, kind):
    r = client.post('/admin/curriculum/subjects/%d/grading-type' % cs_id, data={'grading_type': kind})
    assert r.status_code == 302
    return flashes(client).split(' | ')


def lab_form(w, lab=LAB, **kw):
    d = form(w, **kw)
    for t in 'pmf':
        for k in ('lab1', 'lab2', 'lab3', 'prac'):
            d['%s_max_%s' % (t, k)] = 100
            for s in w['students']:
                if k in lab:
                    d['%s_%s_%d' % (t, k, s['applicant_id'])] = lab[k]
    return d


def page(w, cls=None):
    return w['tc'].get('%s?assignment_id=%d' % (BASE, cls or w['class'])).get_data(as_text=True)


@pytest.fixture()
def lab(app, dbx, g):
    """g's class, its subject in the curriculum marked With Laboratory, and the grading-sheet formula from the term."""
    g['cv'], g['cs'] = curriculum_subject(dbx, g['program'], g['code'])
    g['adm'] = app.test_client()
    login_as(g['adm'], 'admin', name='Admin Lab')
    g['ac'].post('/faculty/grading-formula/save', data=sheet_formula(g['t1']['id']))
    assert 'Version 2 is saved' in flashes(g['ac'])
    assert any('With Laboratory' in m or 'Laboratory sheet' in m for m in set_type(g['adm'], g['cs'], 'lab'))
    yield g
    dbx.x("DELETE FROM subject_grading_types WHERE curriculum_subject_id=%s", (g['cs'],))
    dbx.x("DELETE FROM submission_grading_types")
    dbx.x("DELETE FROM grade_lab_scores")
    dbx.x("DELETE FROM grade_extra_scores")
    dbx.x("DELETE FROM grade_windows")                   # a test here opens the window; the next file expects it closed


def expected(lab_parts=(80, 88)):
    # quiz 80, recitation 90, activity 85, exam 78 of 100; lab exercises 240 of 300 = 80 %, practical 88
    return F.compute(F.SHEET, {k: (80, 90, 85, 78) + lab_parts for k in ('prelim', 'midterm', 'finals')}, lab=True)


# --------------------------------------------------------------------------- who sets what

def test_only_the_administrator_marks_a_subject_with_laboratory(app, dbx, g):
    _, cs = curriculum_subject(dbx, g['program'], g['code'])
    reg = app.test_client()
    login_as(reg, 'registrar')
    assert any('Only an administrator' in m for m in set_type(reg, cs, 'lab'))
    assert dbx.one("SELECT COUNT(*) n FROM subject_grading_types WHERE curriculum_subject_id=%s", (cs,))['n'] == 0
    html = reg.get('/admin/curriculum/versions/%d' % dbx.one("SELECT curriculum_version_id v FROM curriculum_subjects WHERE id=%s", (cs,))['v']).get_data(as_text=True)
    assert 'name="grading_type"' not in html
    adm = app.test_client()
    login_as(adm, 'admin')
    set_type(adm, cs, 'lab')
    assert dbx.one("SELECT grading_type t FROM subject_grading_types WHERE curriculum_subject_id=%s", (cs,))['t'] == 'lab'
    log = dbx.one("SELECT details FROM curriculum_audit_log WHERE entity_id=%s AND action='grading_type' ORDER BY id DESC LIMIT 1", (cs,))
    assert '"after": "lab"' in log['details']
    dbx.x("DELETE FROM subject_grading_types WHERE curriculum_subject_id=%s", (cs,))


def test_only_the_administrator_saves_the_formula(app, dbx, g):
    r = g['tc'].post('/faculty/grading-formula/save', data=sheet_formula(g['t1']['id']))
    assert r.status_code in (302, 403)
    assert dbx.one("SELECT COUNT(*) n FROM grading_formulas WHERE version_no > 1")['n'] == 0
    html = g['tc'].get('/faculty/grading-formula').get_data(as_text=True)
    assert 'loadSheet' not in html and 'View only' in html
    html = g['ac'].get('/faculty/grading-formula').get_data(as_text=True)
    assert 'Fill in the grading-sheet formula' in html and 'name="lab_on"' in html


def test_the_sheet_formula_saves_and_reads_back(app, dbx, g):
    g['ac'].post('/faculty/grading-formula/save', data=sheet_formula(g['t1']['id']))
    assert 'Version 2 is saved' in flashes(g['ac'])
    import json
    saved = json.loads(dbx.one("SELECT definition FROM grading_formulas WHERE version_no=2")['definition'])
    assert F.same(saved, F.SHEET)
    ex = g['ac'].post('/faculty/grading-formula/preview', data=sheet_formula(g['t1']['id'], ex_quiz=80, ex_recitation=90, ex_activity=85,
                                                                           ex_exam=78, ex_labex=80, ex_practical=88)).get_json()
    assert ex['ok'] and ex['lab_example'] == expected() and ex['example'] == F.compute(F.SHEET, {k: (80, 90, 85, 78) for k in ('prelim', 'midterm', 'finals')})


# --------------------------------------------------------------------------- the screen

def test_lab_class_screen_saves_lab_scores_and_grades_like_the_sheet(dbx, lab):
    html = page(lab)
    assert 'data-school-sheet="lab"' in html and 'LAB GRADE' in html and 'LECTURE GRADE' in html
    assert 'LABORATORY EXERCISES' in html and 'PRACTICAL EXAM' in html and 'SEATWORK' in html
    assert 'name="p_q4_' not in html and 'name="p_act4_' not in html          # the sheet has Q1-Q3 and three seatworks
    sid = lab['students'][0]['applicant_id']
    assert 'name="p_lab1_%d"' % sid in html and 'name="f_max_prac"' in html
    r = lab['tc'].post(BASE, data=lab_form(lab))
    assert r.status_code == 302
    want = expected()
    for row in rows(dbx, lab):
        assert (row['prelim_grade'], row['midterm_grade'], row['final_grade']) == (want['prelim_grade'], want['midterm_grade'], want['final_grade'])
    stored = dbx.one("SELECT l.* FROM grade_lab_scores l JOIN grades gr ON gr.id=l.grade_id WHERE gr.student_id=%s AND gr.faculty_id=%s",
                     (sid, lab['teacher']['id']))
    assert (stored['p_lab1'], stored['m_lab2'], stored['f_prac']) == (90, 80, 88)
    html = page(lab)
    assert 'value="90"' in html
    detail = F.period_detail(F.SHEET, 'prelim', (80, 90, 85, 78, 80, 88), lab=True)
    assert re.search(r'data-cell="p_lab_grade">%d<' % detail['lab'], html) and re.search(r'data-cell="p_lec_grade">%d<' % detail['lecture'], html)
    # the Finals exam of a class with Laboratory is score / perfect * 100 (BM9 of the file): 78, not 78 * .6 + 40
    assert 'data-cell="f_exam_eq">78<' in html and 'data-cell="p_exam_eq">86.8<' in html


def test_lab_score_above_the_perfect_score_saves_nothing(dbx, lab):
    lab['tc'].post(BASE, data=lab_form(lab, lab=dict(LAB, prac=120)))
    msgs = flashes(lab['tc'])
    assert 'Practical' in msgs and 'exceeds' in msgs, msgs
    assert dbx.one("SELECT COUNT(*) n FROM grade_lab_scores")['n'] == 0


def test_lecture_class_is_unchanged(dbx, lab):
    code2 = uniq('GC')
    make_subject(dbx, lab['program'], code2)
    make_load(dbx, lab['teacher'], code2, lab['label'], day='Tuesday', sy=T1[0], semester=1)
    lab['tc'].get(BASE)
    other = dbx.one("SELECT MAX(id) id FROM faculty_assignments WHERE faculty_id=%s", (lab['teacher']['id'],))['id']
    html = page(lab, other)
    assert 'data-school-sheet="lecture"' in html and 'LABORATORY' not in html and 'name="p_max_lab1"' not in html
    assert 'PRELIM (20% Q, 20% R, 10% A, 50% E)' in html and 'BOOK REVIEW' in html and 'name="f_max_act6"' in html


# --------------------------------------------------------------------------- Excel

def _fill(ws, kind, scores, students=3, perfect=100):
    """Rows 9.. of the GRADING SHEET tab: one quiz, one activity, as the screen tests (the other columns' perfect score 0)."""
    by = X.BY_KEY[kind]
    for c in X.score_cols(kind):
        first = c.key.endswith(('_q1', '_act1', '_recit', '_exam', '_lab1', '_lab2', '_lab3', '_prac'))
        ws[c.perfect] = perfect if first else 0
    for r in range(X.FIRST, X.FIRST + students):
        for t in 'pmf':
            for k, v in scores.items():
                if '%s_%s' % (t, k) in by:
                    ws.cell(row=r, column=by['%s_%s' % (t, k)].index, value=v)


def _upload(w, wb):
    out = io.BytesIO()
    wb.save(out)
    r = w['tc'].post('%s/import/%d' % (BASE, w['class']), data={'file': (io.BytesIO(out.getvalue()), 'x.xlsx')}, content_type='multipart/form-data')
    assert r.status_code == 302
    return flashes(w['tc'])


def test_lab_export_is_the_school_lab_sheet_and_imports(dbx, lab):
    data = lab['tc'].get('%s/template/%d' % (BASE, lab['class'])).data
    wb = load_workbook(io.BytesIO(data))
    assert wb.sheetnames[:5] == ['GRADING SHEET', 'PRELIM_ROG', 'MIDTERM STANDING', 'FINAL', 'TRANSMUTATION']
    ws = wb['GRADING SHEET']
    # the formulas of GRADING_SHEET_TEMPLATE_WITH_LAB.xlsx, word for word
    assert ws['W9'].value == '=ROUND((T9*70%)+(V9*20%)+(M9*10%),0)'
    assert ws['X9'].value == '=ROUND((G9*20%)+(M9*10%)+(H9*20%)+(O9*50%),0)'
    assert ws['Y9'].value == '=ROUND((X9*60%)+(W9*40%),0)'
    assert ws['BM9'].value == '=(BL9/BL$8)*100' and ws['BY9'].value == '=ROUND((AY9*60%)+(BW9*40%),0)'
    assert ws['CA9'].value == '=RANK(BY9,$BY$9:$BY$70)'
    names = [ws.cell(row=r, column=2).value for r in range(9, 12)]
    assert all(n and 'Ñame' in n for n in names) and ws.cell(row=12, column=2).value is None
    rog = wb['PRELIM_ROG']
    assert rog['C7'].value and rog['D9'].value.endswith('1A') and rog['D8'].value.startswith(lab['code'])
    assert rog['B55'].value is None and rog['L55'].value is None                  # Program Chair and Dean: written in by hand
    _fill(ws, X.LAB, dict({'q1': 80, 'recit': 90, 'act1': 85, 'exam': 78}, **LAB))
    msgs = _upload(lab, wb)
    assert 'Successfully imported grades for 3' in msgs and 'perfect scores were updated' in msgs, msgs
    want = expected()
    assert {(x['prelim_grade'], x['midterm_grade'], x['final_grade']) for x in rows(dbx, lab)} == \
        {(want['prelim_grade'], want['midterm_grade'], want['final_grade'])}
    stored = dbx.one("SELECT COUNT(*) n FROM grade_lab_scores WHERE f_prac=88")['n']
    assert stored == 3
    # the export now has the scores, and Excel calculates the same grade as the system
    ws2 = load_workbook(io.BytesIO(lab['tc'].get('%s/export/%d' % (BASE, lab['class'])).data))['GRADING SHEET']
    assert ws2['N8'].value == 100 and ws2['U9'].value == 88 and ws2['BL9'].value == 78


def test_lecture_export_is_the_school_lecture_sheet(dbx, lab):
    set_type(lab['adm'], lab['cs'], 'lecture')
    wb = load_workbook(io.BytesIO(lab['tc'].get('%s/template/%d' % (BASE, lab['class'])).data))
    ws = wb['GRADING SHEET']
    assert ws['G9'].value == '=(F9/$F$8)*60+40' and ws['Q9'].value == '=(P9/Q$6)*60+40'
    assert ws['R9'].value == '=ROUND((G9*20%)+(O9*10%)+(H9*20%)+(Q9*50%),0)'
    assert ws['BC9'].value == '=ROUND((AQ9*20%)+(AZ9*10%)+((AR9*20%))+(BB9*50%),0)'
    assert ws['AJ10'].value.startswith('=LOOKUP(AI10,')                     # the file's slip (R10) is not copied
    assert ws['P8'].value == '=Q6' and ws['AS7'].value.strip().upper() == 'BOOK REVIEW'
    # recitation is counted as typed: 45 of a perfect 50 counts 45, not 90
    _fill(ws, X.LECTURE, {'q1': 80, 'recit': 45, 'act1': 85, 'exam': 78})
    for t in ('Q6', 'AH6', 'BB6'):
        ws[t] = 100
    for key in ('p_recit', 'm_recit', 'f_recit'):
        ws[X.BY_KEY[X.LECTURE][key].perfect] = 50
    msgs = _upload(lab, wb)
    assert 'Successfully imported grades for 3' in msgs, msgs
    want = F.compute(F.SHEET, {k: (80, 45, 85, 78) for k in ('prelim', 'midterm', 'finals')})
    assert {x['final_grade'] for x in rows(dbx, lab)} == {want['final_grade']}
    assert {x['prelim_grade'] for x in rows(dbx, lab)} == {F.rounder(F.SHEET)(88 * .2 + 91 * .1 + 45 * .2 + 86.8 * .5)}


def test_book_review_is_the_sixth_finals_activity(dbx, lab):
    set_type(lab['adm'], lab['cs'], 'lecture')
    sid = lab['students'][0]['applicant_id']
    d = form(lab)
    d.update({'f_max_act6': 10, 'f_act6_%d' % sid: 5})
    lab['tc'].post(BASE, data=d)
    assert dbx.one("SELECT f_act6 FROM grade_extra_scores e JOIN grades gr ON gr.id=e.grade_id WHERE gr.student_id=%s", (sid,))['f_act6'] == 5
    assert 'name="f_act6_%d" value="5"' % sid in page(lab)
    d['f_act6_%d' % sid] = 11
    lab['tc'].post(BASE, data=d)
    assert 'exceeds' in flashes(lab['tc'])


def test_a_lecture_file_is_refused_in_a_lab_class(app, dbx, lab):
    set_type(lab['adm'], lab['cs'], 'lecture')
    data = lab['tc'].get('%s/template/%d' % (BASE, lab['class'])).data
    assert 'LABORATORY EXERCISES' not in str([c.value for c in load_workbook(io.BytesIO(data))['GRADING SHEET'][7]])
    set_type(lab['adm'], lab['cs'], 'lab')
    r = lab['tc'].post('%s/import/%d' % (BASE, lab['class']), data={'file': (io.BytesIO(data), 'x.xlsx')}, content_type='multipart/form-data')
    assert r.status_code == 302
    assert 'Lecture only grading sheet' in flashes(lab['tc'])


def test_a_changed_formula_cell_is_refused(dbx, lab):
    wb = load_workbook(io.BytesIO(lab['tc'].get('%s/template/%d' % (BASE, lab['class'])).data))
    ws = wb['GRADING SHEET']
    _fill(ws, X.LAB, dict({'q1': 80, 'recit': 90, 'act1': 85, 'exam': 78}, **LAB))
    ws['Y9'] = '=ROUND((X9*50%)+(W9*50%),0)'
    msgs = _upload(lab, wb)
    assert 'manipulated' in msgs and 'Y9' in msgs and 'Nothing was imported' in msgs, msgs
    assert rows(dbx, lab) == [] or all(x['final_grade'] in (None, 0) for x in rows(dbx, lab))


# --------------------------------------------------------------------------- submitted classes keep their sheet

def test_submitted_class_keeps_its_sheet_and_grades(dbx, lab):
    lab['tc'].post(BASE, data=lab_form(lab))
    window(lab, True, DEADLINE)
    submit(lab)
    before = rows(dbx, lab)
    assert dbx.one("SELECT grading_type t FROM submission_grading_types")['t'] == 'lab'
    msgs = set_type(lab['adm'], lab['cs'], 'lecture')
    assert any('0 draft' in m for m in msgs), msgs
    assert rows(dbx, lab) == before
    assert 'data-school-sheet="lab"' in page(lab)


def test_changing_the_sheet_recalculates_draft_classes(dbx, lab):
    lab['tc'].post(BASE, data=lab_form(lab, lab=dict(LAB, prac=20)))   # with 88 the lab and lecture grades mix to the same 88
    lab_grades = rows(dbx, lab)
    msgs = set_type(lab['adm'], lab['cs'], 'lecture')
    assert any('3 draft' in m for m in msgs), msgs
    lecture = F.compute(F.SHEET, {k: (80, 90, 85, 78) for k in ('prelim', 'midterm', 'finals')})
    assert {x['final_grade'] for x in rows(dbx, lab)} == {lecture['final_grade']} != {x['final_grade'] for x in lab_grades}
    assert 'data-school-sheet="lecture"' in page(lab)


def test_older_layout_keeps_the_lab_columns(dbx, lab):
    from i_helpers import flag
    # a version with the Laboratory part but not the school sheets' layout: the system's own class record, as before
    lab['ac'].post('/faculty/grading-formula/save', data=sheet_formula(lab['t1']['id'], layout_sheet='', reason='own layout'))
    assert 'is saved' in flashes(lab['ac'])
    lab['tc'].post(BASE, data=lab_form(lab))
    with flag(dbx, 'i2_sheet_like_screen', '0'):
        data = lab['tc'].get('%s/export/%d' % (BASE, lab['class'])).data
        ws = load_workbook(io.BytesIO(data))['Grades']
        head = [c.value for c in ws[5]]
        assert 'PRELIM LAB EXERCISE 1' in head and 'FINALS PRACTICAL EXAM' in head
        assert ws.cell(row=6, column=head.index('PRELIM PRACTICAL EXAM') + 1).value == 88
        r = lab['tc'].post('%s/import/%d' % (BASE, lab['class']), data={'file': (io.BytesIO(data), 'x.xlsx')}, content_type='multipart/form-data')
        assert r.status_code == 302 and 'Successfully imported grades for 3' in flashes(lab['tc'])


def test_formula_page_warns_when_lab_subjects_have_no_lab_part(app, dbx, g):
    _, cs = curriculum_subject(dbx, g['program'], g['code'])
    adm = app.test_client()
    login_as(adm, 'admin')
    assert 'id="labWarning"' not in g['ac'].get('/faculty/grading-formula').get_data(as_text=True)
    set_type(adm, cs, 'lab')
    html = g['ac'].get('/faculty/grading-formula').get_data(as_text=True)
    assert 'id="labWarning"' in html and 'but this formula has no Laboratory part' in html
    g['ac'].post('/faculty/grading-formula/save', data=sheet_formula(g['t1']['id']))
    assert 'id="labWarning"' not in g['ac'].get('/faculty/grading-formula').get_data(as_text=True)
    dbx.x("DELETE FROM subject_grading_types WHERE curriculum_subject_id=%s", (cs,))


def _evaluator():
    import importlib.util
    from pathlib import Path
    path = Path(__file__).resolve().parent.parent / 'tests_unit' / 'test_2026_12_lab_lecture_sheets.py'
    spec = importlib.util.spec_from_file_location('lab_sheet_evaluator', path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod.Sheet


@pytest.mark.parametrize('kind', [X.LAB, X.LECTURE])
def test_the_downloaded_file_calculates_what_the_system_shows(dbx, lab, kind):
    """The export itself, evaluated like Excel, gives every student the grades the system stored."""
    if kind == X.LECTURE:
        set_type(lab['adm'], lab['cs'], 'lecture')
    sids = [s['applicant_id'] for s in lab['students']]
    d = lab_form(lab) if kind == X.LAB else form(lab)
    for i, sid in enumerate(sids):                       # different scores a student, an exact half among them
        for t in 'pmf':
            d['%s_q1_%d' % (t, sid)] = 61 + 7 * i
            d['%s_recit_%d' % (t, sid)] = 75 + i
            d['%s_exam_%d' % (t, sid)] = 50 + 11 * i
            if kind == X.LAB:
                d['%s_prac_%d' % (t, sid)] = 40 + 13 * i
    if kind == X.LECTURE:
        d.update({'f_max_act6': 10, 'f_act6_%d' % sids[0]: 7})
    lab['tc'].post(BASE, data=d)
    ws = load_workbook(io.BytesIO(lab['tc'].get('%s/export/%d' % (BASE, lab['class'])).data))['GRADING SHEET']
    sheet = _evaluator()(ws)
    by = X.BY_KEY[kind]
    stored = {x['student_id']: x for x in rows(dbx, lab)}
    names = {}
    for r in range(X.FIRST, X.FIRST + 3):
        names[r] = ws.cell(row=r, column=2).value
    seen = 0
    for r in range(X.FIRST, X.FIRST + 3):
        row = next(x for x in stored.values() if names[r].startswith(dbx.one(
            "SELECT last_name n FROM applicants WHERE applicant_id=%s", (x['student_id'],))['n']))
        got = {k: sheet.get('%s%d' % (by[key].letter, r)) for k, key in (
            ('prelim_grade', 'p_grade'), ('midterm_grade', 'm_grade'), ('midterm_standing', 'standing'),
            ('final_term_grade', 'f_grade'), ('final_grade', 'overall'), ('final_grade_point', 'final_point'))}
        assert got == {k: float(row[k]) for k in got}, (r, got)
        seen += 1
    assert seen == 3
