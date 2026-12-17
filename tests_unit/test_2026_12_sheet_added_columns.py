"""Added columns of the school grading sheets (+ Quiz / + Act of the screen, per term).

A class that adds Q4-Q5 (both sheets) or ACT4-ACT5 (the Lab sheet) gets them in its screen and in its Excel file, inside
their group. The file is the school's template with the columns inserted (insert_extra_columns); proven here with the small
Excel evaluator of test_2026_12_lab_lecture_sheets: the file's own grades = the server's (row_values) for random scores, and
the report tabs still read the grade columns.
"""
import importlib.util
import random
import re
from pathlib import Path
from types import SimpleNamespace as NS

import openpyxl
import pytest

from website.grading import classes as C, formula as F, labs, school_sheet as X

_spec = importlib.util.spec_from_file_location('sheet_eval', Path(__file__).with_name('test_2026_12_lab_lecture_sheets.py'))
EV = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(EV)

ROW = 9
CASES = {
    X.LECTURE: frozenset({'p_q4', 'p_q5', 'f_q4'}),
    X.LAB: frozenset({'p_q4', 'm_act4', 'm_act5', 'f_q4', 'f_q5', 'f_act4'}),
}
REPORT_TABS = {'PRELIM_ROG': 'p_grade', 'MIDTERM STANDING': 'standing', 'FINAL': 'overall'}


def _book(kind, extras):
    wb = openpyxl.load_workbook(Path(X.DIR) / X.FILES[kind])
    X.insert_extra_columns(wb, kind, extras)
    ws = wb[X.SHEET_NAME]
    for key, f in X.formulas(F.SHEET, kind, ROW, X.RANK_END[kind], extras).items():
        ws['%s%d' % (X.by_key(kind, extras)[key].letter, ROW)] = f
    for cell, f in X.fixed_cells(F.SHEET, kind, X.LAST_ROW[kind], X.RANK_END[kind], extras).items():
        ws[cell] = f
    return wb


def _report_columns(wb):
    out = {}
    for tab in REPORT_TABS:
        cols = set()
        for row in wb[tab].iter_rows():
            for c in row:
                if isinstance(c.value, str) and c.value.startswith('='):
                    cols.update(re.findall(r"'?GRADING SHEET'?!\$?([A-Z]+)\$?\d+", c.value, re.I))
        out[tab] = cols
    return out


def test_layouts_put_added_columns_inside_their_group():
    for kind, extras in CASES.items():
        cols = X.layout(kind, extras)
        assert [c.key for c in cols if c.extra] == [c.key for c in cols if c.key in extras]
        for t in 'pmf':
            quiz = [c.key for c in cols if c.period == t and c.group == 'quiz']
            assert quiz[-2:] == [t + '_quiz_total', t + '_quiz_eq']           # totals stay after the scores
        assert X.layout(kind, ()) is X.LAYOUTS[kind]                          # no added column: the file as it is
    assert X.normalize_extras(X.LAB, {'p_q5', 'p_act5'}) == {'p_q4', 'p_q5', 'p_act4', 'p_act5'}
    assert X.normalize_extras(X.LECTURE, {'p_act6', 'm_q4'}) == {'m_q4'}      # the Lecture sheet adds quizzes only


@pytest.mark.parametrize('kind', [X.LECTURE, X.LAB])
def test_the_report_tabs_still_read_the_grade_columns(kind):
    base = _report_columns(openpyxl.load_workbook(Path(X.DIR) / X.FILES[kind]))
    wb = _book(kind, CASES[kind])
    by = X.by_key(kind, CASES[kind])
    got = _report_columns(wb)
    for tab, key in REPORT_TABS.items():
        assert base[tab] - {'B'} == {X.BY_KEY[kind][key].letter}
        assert got[tab] - {'B'} == {by[key].letter}, tab
    ws = wb[X.SHEET_NAME]
    for key in CASES[kind]:
        assert ws['%s%d' % (by[key].letter, X.ROW_LABEL)].value == by[key].label
    # every column keeps its width; an added one takes the width of the column on its left
    template = openpyxl.load_workbook(Path(X.DIR) / X.FILES[kind])[X.SHEET_NAME]

    def width(sheet, i):
        return next((round(d.width, 2) if d.customWidth else None for d in sheet.column_dimensions.values()
                     if d.min and d.min <= i <= d.max), None)
    assert all(width(template, c.index) == width(ws, by[c.key].index) for c in X.LAYOUTS[kind])
    assert all(width(ws, by[k].index) == width(ws, by[k].index - 1) for k in CASES[kind])
    # a heading merged over a group grows with it: the cell over Q1 still reaches the group's TOTAL
    for t in 'pmf':
        q1, total = by[t + '_q1'].index, by[t + '_quiz_total'].index
        over = [r for r in ws.merged_cells.ranges if r.min_col <= q1 <= r.max_col and r.max_row < ROW]
        assert all(r.max_col >= total - 1 for r in over if r.max_col > q1)


def _cls_and_grade(kind, extras, rnd):
    cols = X.score_cols(kind, extras)
    maxes, lab_maxes, values, extra = {}, {}, {}, {}
    for c in cols:
        perfect = 100 if c.group == 'recitation' else rnd.choice((0, 10, 20, 25, 50, 100))
        if c.group == 'exam':
            perfect = rnd.choice((50, 100))
        score = rnd.randint(0, perfect) if perfect else 0
        if c.field in labs.ALL_MAX_OF:
            lab_maxes[labs.ALL_MAX_OF[c.field]] = perfect
            extra[c.field] = score
        else:
            maxes[C.MAX_OF[c.field]] = perfect
            values[c.field] = score
    cls = NS(maxes=maxes, lab_maxes=lab_maxes)
    grade = NS(**{f: values.get(f) for f in C.SCORE_FIELDS})
    grade.__dict__['_lab_scores'] = extra
    return cls, grade, cols


@pytest.mark.parametrize('kind', [X.LECTURE, X.LAB])
def test_the_file_with_added_columns_calculates_like_the_system(kind):
    extras = CASES[kind]
    wb = _book(kind, extras)
    ws = wb[X.SHEET_NAME]
    by = X.by_key(kind, extras)
    rnd = random.Random(20261217)
    lab = kind == X.LAB
    for _ in range(400):
        cls, grade, cols = _cls_and_grade(kind, extras, rnd)
        sheet = EV.Sheet(ws)
        for c in cols:
            perfect = X._max(cls, c.field)
            sheet.values[EV._addr(c.perfect)] = float(perfect)
            score = labs.scores_of(grade).get(c.field) if c.field in labs.ALL_MAX_OF else getattr(grade, c.field)
            sheet.values[(c.index, ROW)] = float(score or 0)
        server = X.row_values(F.SHEET, cls, grade, lab)
        for key in ('p_grade', 'm_grade', 'standing', 'f_grade', 'overall', 'final_point'):
            try:
                excel = sheet.get('%s%d' % (by[key].letter, ROW))
            except ZeroDivisionError:
                excel = None                       # a part without a perfect score: #DIV/0! in the file
            if excel is not None:
                assert float(server[key]) == excel, (key, server[key], excel)


def test_screen_renders_every_added_column_but_shows_only_the_used_ones():
    kind = X.LAB
    cols = X.full_layout(kind)
    assert {c.key for c in cols if c.extra} == X.all_extras(kind)
    header = X.screen_header(F.SHEET, kind, X.all_extras(kind))
    keys = [k for row in header[3:] for *_, ks in row for k in ks]
    assert keys == [c.key for c in cols if c.period is not None and c.group != 'result']
