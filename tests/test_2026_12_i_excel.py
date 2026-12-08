"""Round 2026-12-I, 3.2 and 3.3: the Excel class record = the screen = the server; manipulation is detected."""
import io
import itertools
import json
import os
import random
import re
import shutil
import subprocess
import threading
import zipfile

import pytest
from openpyxl import Workbook, load_workbook

from conftest import make_student
from h_helpers import faculty_login, flashes, make_load, make_section, make_subject, set_setting, uniq, use_term
from i_helpers import count_queries, finalized_form, flag
from test_2026_12_h_cr6_cr8_grading import T2, formula_post, g, rows, save, submit, window          # noqa: F401
from website.grading import formula as F, sheet as S

BASE = '/faculty/grades/grade_management'
SOFFICE = shutil.which('soffice') or shutil.which('libreoffice')
needs_office = pytest.mark.skipif(SOFFICE is None, reason='LibreOffice is not installed')


def download(w, kind='export', client=None, cls=None):
    r = (client or w['tc']).get('%s/%s/%d' % (BASE, kind, cls or w['class']))
    assert r.status_code == 200 and r.mimetype == 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'
    return r.data


def book(data):
    wb = load_workbook(io.BytesIO(data))
    return wb, wb['Grades']


def packed(wb):
    out = io.BytesIO()
    wb.save(out)
    return out.getvalue()


def upload(w, data, name='x.xlsx', client=None, cls=None):
    c = client or w['tc']
    r = c.post('%s/import/%d' % (BASE, cls or w['class']), data={'file': (io.BytesIO(data), name)}, content_type='multipart/form-data')
    assert r.status_code == 302
    return flashes(c)


def recalculated(data, tmp_path, name='book'):
    """Open and save the file in LibreOffice: a real program calculates every formula."""
    src = tmp_path / (name + '.xlsx')
    src.write_bytes(data)
    out = tmp_path / 'out'
    out.mkdir(exist_ok=True)
    subprocess.run([SOFFICE, '-env:UserInstallation=file://%s' % (tmp_path / 'profile'), '--headless', '--convert-to', 'xlsx', '--outdir', str(out), str(src)],
                   check=True, capture_output=True, timeout=180)
    return (out / (name + '.xlsx')).read_bytes()


def at(key, row):
    return '%s%d' % (S.BY_KEY[key].letter, row)


def screen(w):
    return w['tc'].get('%s?assignment_id=%d' % (BASE, w['class'])).get_data(as_text=True)


# --------------------------------------------------------------------------- 3.2 same design

def test_headings_are_the_headings_of_the_screen(dbx, g):
    html = screen(g)
    thead = html[html.index('<thead>'):html.index('<tbody>')]
    text = lambda x: re.sub(r'\s+', ' ', re.sub(r'<[^>]+>', '', re.sub(r'<br>', ' ', x))).strip()
    rows_ = re.findall(r'<tr.*?</tr>', thead, re.S)
    on_screen = [[text(c) for c in re.findall(r'<th.*?</th>', r, re.S) if 'hidden-col' not in c] for r in rows_[:4]]
    _, ws = book(download(g, 'template'))
    excel = lambda row: [str(c.value) for c in ws[row] if c.value is not None and not ws.column_dimensions[c.column_letter].hidden]
    squeeze = lambda xs: [x.replace(' ', '') for x in xs]
    assert squeeze(excel(S.ROW_GROUP)[1:]) == squeeze(on_screen[0])              # column A is the Student ID, needed for the import
    assert excel(S.ROW_PART) == on_screen[1] and excel(S.ROW_PCT) == on_screen[2]
    assert excel(S.ROW_LABEL) == on_screen[3]
    # the same cells in the same order, and the same perfect scores
    names = [n.replace('p_max_e', 'p_exam').replace('m_max_e', 'm_exam').replace('f_max_e', 'f_exam').replace('_max_r', '_recit').replace('_max_', '_')
             for n in re.findall(r'name="(\w_max_\w+)"', thead)]
    assert names == [c.key for c in S.SCORES]
    values = re.findall(r'name="\w_max_\w+" value="(\d+)"', thead)
    assert [int(v) for v in values] == [ws.cell(row=S.ROW_MAX, column=c.index).value for c in S.SCORES]
    # colours of the three periods
    assert [ws[at(t + '_q1', S.ROW_GROUP)].fill.fgColor.rgb[-6:] for t in 'pmf'] == ['FCA5A5', '93C5FD', 'FDBA74']
    assert ws['A1'].value == 'GRADE MANAGEMENT SHEET' and g['code'] in ws['A2'].value and '1st Semester 2050-2051' in ws['A3'].value


def test_template_and_export_differ_only_in_the_scores(dbx, g):
    save(g)
    (_, a), (_, b) = book(download(g, 'template')), book(download(g, 'export'))
    for row in b.iter_rows():
        for c in row:
            col = S.LAYOUT[c.column - 1] if c.column <= len(S.LAYOUT) else None
            if col is not None and col.kind == 'score' and c.row >= S.FIRST:
                assert a[c.coordinate].value is None
            else:
                assert a[c.coordinate].value == c.value
    assert b[at('p_q1', S.FIRST)].value == 80


def test_locked_cells_hidden_sheet_and_file_name(dbx, g):
    r = g['tc'].get('%s/template/%d' % (BASE, g['class']))
    assert 'Template_Grades_%s_1A.xlsx' % g['code'] in r.headers['Content-Disposition']
    wb, ws = book(r.data)
    assert wb[S.META].sheet_state == 'veryHidden' and ws.protection.sheet
    assert not ws[at('p_q1', S.FIRST)].protection.locked and not ws[at('p_q5', S.ROW_MAX)].protection.locked
    assert ws[at('prelim_grade', S.FIRST)].protection.locked and ws.row_dimensions[S.ROW_NAMES].hidden


# --------------------------------------------------------------------------- 3.2 same numbers

def _formula(rng):
    """A random valid formula."""
    cut = lambda n: [b - a for a, b in itertools.pairwise([0] + sorted(rng.sample(range(5, 100, 5), n - 1)) + [100])]
    comp = {p: dict(zip(('quiz', 'recitation', 'activity', 'exam'), cut(4))) for p, _, _ in F.PERIODS}
    a, b = rng.choice([50, 33.33, 40, 62.5]), rng.choice([60, 50, 37.5, 66.67])
    return {'components': comp, 'standing': {'prelim': a, 'midterm': round(100 - a, 2)}, 'final': {'standing': b, 'finals': round(100 - b, 2)},
            'scale': [[90, 1.0], [80, 1.75], [75, 2.5], [60, 3.0], [0, 5.0]]}


class _Row(dict):
    """A class record row or class without a database."""
    def __getattr__(self, name):
        m = re.fullmatch(r'(\w)_(quiz|act)_total', name)
        if m:
            a, b, c, d, e = (self.get('%s_%s%d' % (m[1], 'q' if m[2] == 'quiz' else 'act', i)) or 0 for i in range(1, 6))
            return a + b + c + d + e                         # as the Grade model; sum() adds decimals with a correction
        m = re.fullmatch(r'(\w)_total_max_([qa])', name)
        if m:
            return sum(self['%s_max_%s%d' % (m[1], 'q' if m[2] == 'q' else 'act', i)] or 0 for i in range(1, 6))
        return self.get(name)


def _grid(rng, n, maxes):
    """Scores: blanks, zeros, perfect, decimals, and many rows whose unrounded period grade is exactly a half."""
    out = [_Row({f: None for f in S.C.SCORE_FIELDS}), _Row({f: 0 for f in S.C.SCORE_FIELDS}), _Row({f: maxes[m] for f, m in S.C.MAX_OF.items()})]
    for k in range(n):
        row = _Row()
        for f, m in S.C.MAX_OF.items():
            if k % 3 == 0:                                   # only whole tenths of the perfect score: exact halves are common
                row[f] = maxes[m] * rng.randrange(0, 11) / 10
            else:
                row[f] = None if rng.random() < .1 else round(rng.uniform(0, maxes[m]), rng.choice([0, 0, 1, 2]))
        out.append(row)
    return out


@needs_office
def test_excel_gives_exactly_the_server_result(app, tmp_path):
    """About 2,800 rows over version 1, the 40-based default and random formulas, calculated by LibreOffice and by the server."""
    rng = random.Random(20261208)
    sheets, wb = [], Workbook()
    wb.remove(wb.active)
    for k, definition in enumerate([F.V1, F.PGPC40] + [_formula(rng) for _ in range(6)] + [F.PGPC40] + [dict(
            _formula(rng), base={'quiz': rng.choice([0, 50, 37.5]), 'recitation': rng.choice([0, 40]), 'activity': 50, 'exam': 0}, rounding=r) for r in ('half_up', 'half_even')]):
        maxes = {m: rng.choice([0, 10, 20, 25, 50, 100]) if k % 2 else {'q': 10, 'a': 50}.get(m[6], 100) for m in S.C.MAX_FIELDS}
        data = _grid(rng, 250, maxes)
        ws = wb.create_sheet('S%d' % k)
        last = S.FIRST + len(data) - 1
        for c in S.SCORES:
            ws.cell(row=S.ROW_MAX, column=c.index, value=maxes[S.C.MAX_OF[c.key]])
        for key, v in S.perfect_row().items():
            ws[at(key, S.ROW_MAX)] = v
        for i, row in enumerate(data):
            r = S.FIRST + i
            for c in S.SCORES:
                ws.cell(row=r, column=c.index, value=row[c.key])
            for key, f in S.formulas(definition, r, S.FIRST, last).items():
                ws[at(key, r)] = f
        sheets.append((definition, _Row(maxes), data))
    out = load_workbook(io.BytesIO(recalculated(packed(wb), tmp_path)), data_only=True)
    halves = compared = 0
    for k, (definition, cls, data) in enumerate(sheets):
        ws = out['S%d' % k]
        for i, row in enumerate(data):
            parts = F.parts_of(cls, row)
            want = F.compute(definition, parts)
            r = S.FIRST + i
            got = {key: ws[at(key, r)].value for key in want}
            assert got == want, (k, i, got, want, dict(row))
            for period, t in (('prelim', 'p'), ('midterm', 'm'), ('finals', 'f')):
                eq = [F.rounded(definition, F.transmute(definition, k, v)) for (k, _), v in zip(F.PARTS, parts[period])]
                assert ws[at(t + '_quiz_pct', r)].value == eq[0]
                assert ws[at(t + '_act_pct', r)].value == eq[2]
                assert ws[at(t + '_exam_pct', r)].value == eq[3]
            for key, point in (('prelim_grade', 'prelim_point'), ('midterm_grade', 'midterm_point'), ('midterm_standing', 'standing_point'), ('final_term_grade', 'finals_point')):
                assert ws[at(point, r)].value == F.grade_point(definition, want[key])
            halves += sum(1 for key in ('prelim_grade', 'midterm_grade', 'midterm_standing', 'final_term_grade', 'final_grade')
                          if ws[at('x_' + key, r)].value % 1 == .5)
            compared += 1
            values = S.row_values(definition, cls, row)                        # what the file shows before it is calculated
            assert all(values[key] == pytest.approx(ws[at(key, r)].value, abs=1e-9) for key in values)
    assert compared == 11 * 253 and halves > 100, halves          # the .5 cases are really in there


@needs_office
def test_plain_round_would_be_wrong(tmp_path):
    """Why the sheet does not use ROUND(): 74.5 is 74 for the server and 75 for ROUND()."""
    wb = Workbook()
    wb.active['A1'], wb.active['B1'], wb.active['C1'] = 74.5, '=ROUND(A1,0)', '=' + S.half_even('A1')
    ws = load_workbook(io.BytesIO(recalculated(packed(wb), tmp_path)), data_only=True).active
    assert (round(74.5), ws['B1'].value, ws['C1'].value) == (74, 75, 74)


@needs_office
def test_parity_screen_database_excel_print_and_admin_views(app, dbx, g, tmp_path):
    """One class with a half, a decimal, a blank and a perfect student: the same result in all five places."""
    ids = [s['applicant_id'] for s in g['students']]
    d = {'assignment_id': g['class'], 'student_id': ids, 'action': 'draft'}
    score = {ids[0]: (9, 70, 35, 79), ids[1]: (7.5, 88.25, 41, 63), ids[2]: (10, 100, 50, 100)}
    for t in 'pmf':
        d.update({t + '_max_q1': 10, t + '_max_r': 100, t + '_max_act1': 50, t + '_max_e': 100})
        for i, (q, r, a, e) in score.items():
            d.update({'%s_q1_%d' % (t, i): q, '%s_recit_%d' % (t, i): r, '%s_act1_%d' % (t, i): a, '%s_exam_%d' % (t, i): e})
    g['tc'].post(BASE, data=d)
    assert 'Draft saved' in flashes(g['tc'])
    stored = {r['student_id']: r for r in rows(dbx, g)}
    ws = load_workbook(io.BytesIO(recalculated(download(g), tmp_path)), data_only=True)['Grades']
    html = screen(g)
    record = g['ac'].get('/faculty/grade-submission/class/%d' % g['class']).get_data(as_text=True)
    prints = {k: g['tc'].get('/faculty/grades/print_report/%d/%s' % (g['class'], k)).get_data(as_text=True) for k in ('prelim', 'midterm', 'finals')}
    tds = lambda h, start: [re.sub(r'<[^>]+>|\s', '', x) for x in re.findall(r'<td.*?</td>', h[start:h.index('</tr>', start)], re.S)]
    keys = ('prelim_grade', 'midterm_grade', 'midterm_standing', 'final_term_grade', 'final_grade')
    ordered = sorted(ids, key=lambda i: -stored[i]['final_grade'])
    for n, i in enumerate(ids):
        want = [int(stored[i][k]) for k in keys]
        r = S.FIRST + n
        assert [ws[at(k, r)].value for k in keys] == want and ws[at('final_grade_point', r)].value == stored[i]['final_grade_point']
        line = tds(html, html.index('name="student_id" value="%d"' % i))
        calc = [c.key for c in S.LAYOUT if c.kind != 'hidden' and c.key != 'id']
        on_screen = dict(zip(calc, line))
        assert [int(on_screen[k]) for k in keys] == want
        for k in ('prelim_point', 'midterm_point', 'standing_point', 'finals_point', 'final_grade_point'):
            assert float(on_screen[k]) == ws[at(k, r)].value, k
        for k in [c.key for c in S.COMPUTED if c.key.endswith('_pct')] + ['rank']:
            assert int(on_screen[k]) == ws[at(k, r)].value, k
        assert int(on_screen['rank']) == ordered.index(i) + 1
        assert [int(x) for x in tds(record, record.index('Ñame%d' % n) - 30)[1:6]] == want
        for k, key in (('prelim', 'prelim_grade'), ('midterm', 'midterm_grade'), ('finals', 'final_term_grade')):
            line = tds(prints[k], prints[k].index('Ñame%d' % n) - 60)
            assert str(int(stored[i][key])) in line
    assert want == [100] * 5


# --------------------------------------------------------------------------- importing

def test_round_trip_changes_nothing_and_fills_in_scores(dbx, g):
    save(g)
    before = rows(dbx, g)
    assert 'imported grades for 3' in upload(g, download(g))
    assert rows(dbx, g) == before
    wb, ws = book(download(g, 'template'))
    ws[at('f_exam', S.FIRST + 1)] = 99
    assert 'imported grades for 1' in upload(g, packed(wb))
    assert rows(dbx, g)[1]['f_exam'] == 99 and rows(dbx, g)[0] == before[0]


def test_extra_quiz_and_activity_are_always_allowed(dbx, g):
    """Quiz 4-5 and Activity 4-5 are columns of the sheet: a perfect score and scores there are not a manipulation."""
    save(g)
    wb, ws = book(download(g))
    for key, top in (('p_q4', 20), ('p_q5', 30), ('m_act4', 40), ('f_act5', 50)):
        ws[at(key, S.ROW_MAX)] = top
        for r in range(S.FIRST, S.FIRST + 3):
            ws[at(key, r)] = top / 2
    msg = upload(g, packed(wb))
    assert 'imported grades for 3' in msg and 'perfect scores were updated' in msg and 'manipulated' not in msg
    got = rows(dbx, g)[0]
    assert (got['p_q4'], got['p_q5'], got['m_act4'], got['f_act5']) == (10, 15, 20, 25)
    assert got['prelim_grade'] == round((80 + 25) / 150 * 100 * .2 + 18 + 8.5 + 39)
    html = screen(g)
    assert 'name="p_max_q4" value="20"' in html


def test_old_perfect_scores_of_a_file_do_not_come_back(dbx, g):
    save(g)
    old = download(g)
    d = {'assignment_id': g['class'], 'student_id': [], 'p_max_q1': 200}
    g['tc'].post(BASE, data=dict(d, **{'%s_max_%s' % (t, k): 100 for t in 'pmf' for k in ('r', 'act1', 'e')}, m_max_q1=100, f_max_q1=100))
    flashes(g['tc'])
    assert 'imported' in upload(g, old)
    s = json.loads(dbx.one("SELECT max_scores m FROM class_term_settings WHERE faculty_assignment_id=%s", (g['class'],))['m'])
    assert s['p_max_q1'] == 200


@pytest.mark.parametrize('value', [-1, 'abc', 10.5, 5000])
def test_bad_perfect_score_imports_nothing(dbx, g, value):
    save(g)
    before = rows(dbx, g)
    wb, ws = book(download(g))
    ws[at('p_q1', S.ROW_MAX)], ws[at('p_q1', S.FIRST)] = value, 1
    assert 'whole number' in upload(g, packed(wb)) and rows(dbx, g) == before


def test_perfect_score_below_a_saved_score_imports_nothing(dbx, g):
    save(g)
    before = rows(dbx, g)
    wb, ws = book(download(g, 'template'))
    ws[at('p_q1', S.ROW_MAX)] = 50
    assert 'exceeds max 50' in upload(g, packed(wb)) and rows(dbx, g) == before


def test_bad_scores_unknown_students_and_label_row(app, dbx, g):
    away = make_section(dbx, g['program'], '1B')
    s = make_student(dbx, g['program'], status='Enrolled')
    dbx.x("UPDATE applicants SET section_id=%s, last_name='Guest', old_student_id=%s WHERE applicant_id=%s", (away, uniq('GID'), s['applicant_id']))
    finalized_form(dbx, s, g['t1'], g['program'], away, [(g['code'], g['section'])])
    wb, ws = book(download(g, 'template'))
    assert [ws.cell(row=r, column=2).value for r in (S.ROW_MAX, S.FIRST + 3, S.FIRST + 4)] == ['PERFECT:', 'IRREGULAR', 'Guest, Juan']
    ws[at('p_exam', S.FIRST)], ws[at('p_exam', S.FIRST + 1)], ws[at('p_exam', S.FIRST + 4)] = 'x', -5, 88
    ws.cell(row=S.FIRST + 7, column=2, value='=1+1')
    msg = upload(g, packed(wb))
    assert 'not a valid number' in msg and 'negative' in msg and 'imported grades for 1' in msg
    assert 'IRREGULAR' not in msg and 'PERFECT' not in msg
    assert dbx.one("SELECT p_exam FROM grades WHERE student_id=%s", (s['applicant_id'],))['p_exam'] == 88


def test_two_students_with_one_name_and_no_id(dbx, g):
    for s in g['students'][:2]:
        dbx.x("UPDATE applicants SET last_name='Same', old_student_id=NULL WHERE applicant_id=%s", (s['applicant_id'],))
    wb, ws = book(download(g, 'template'))
    ws[at('p_exam', S.FIRST)], ws[at('p_exam', S.FIRST + 1)] = 61, 62
    assert 'imported grades for 2' in upload(g, packed(wb))
    got = {r['student_id']: r['p_exam'] for r in rows(dbx, g)}
    assert [got[s['applicant_id']] for s in g['students'][:2]] == [61, 62]


def test_template_from_before_this_release_still_works(dbx, g):
    with flag(dbx, 'i2_sheet_like_screen', '0'):
        data = download(g, 'template')
    wb = load_workbook(io.BytesIO(data))
    assert wb.sheetnames == ['Grades'] and wb.active['C5'].value == 'PRELIM QUIZ 1'
    wb.active['C6'] = 7
    assert 'imported grades for 1' in upload(g, packed(wb))


# --------------------------------------------------------------------------- 3.3 manipulation

def _formula_to_number(ws):
    ws[at('prelim_grade', S.FIRST)] = 99


def _points_elsewhere(ws):
    ws[at('x_final_grade', S.FIRST)] = '=100'


def _deleted(ws):
    ws[at('final_grade_point', S.FIRST + 1)] = None


def _weight_in_formula(ws):
    c = ws[at('x_prelim_grade', S.FIRST)]
    c.value = c.value.replace('(50/100)', '(90/100)')


def _weight_heading(ws):
    ws[at('p_q1', S.ROW_PCT)] = '90%'


def _scale(ws):
    c = ws[at('final_grade_point', S.FIRST)]
    c.value = c.value.replace('>=96', '>=50')


def _perfect_label(ws):
    ws[at('p_quiz_total', S.ROW_MAX)] = 1


def _column_names(ws):
    ws[at('p_q1', S.ROW_NAMES)], ws[at('p_exam', S.ROW_NAMES)] = 'PRELIM EXAM', 'PRELIM QUIZ 1'


@pytest.mark.parametrize('change', [_formula_to_number, _points_elsewhere, _deleted, _weight_in_formula, _weight_heading, _scale, _perfect_label,
                                    _column_names], ids=lambda f: f.__name__.strip('_'))
def test_manipulated_file_is_refused_named_and_recorded(dbx, g, change):
    save(g)
    before = rows(dbx, g)
    wb, ws = book(download(g))
    ws[at('p_exam', S.FIRST)] = 100
    change(ws)
    msg = upload(g, packed(wb))
    assert 'was manipulated' in msg and 'Nothing was imported' in msg and re.search(r'changed: [A-Z]+\d+ \(', msg), msg
    assert rows(dbx, g) == before
    log = dbx.one("SELECT * FROM enrollment_audit_log WHERE action='grade_import_check' ORDER BY id DESC LIMIT 1")
    d = json.loads(log['details'])
    assert d['result'] == 'tampered' and d['blocked'] is True and d['cells'] >= 1 and d['assignment_id'] == g['class']
    assert log['performed_role'] == 'faculty'


def test_first_ten_cells_and_the_count(dbx, g):
    wb, ws = book(download(g))
    for r in range(S.FIRST, S.FIRST + 3):
        for c in S.COMPUTED:
            ws.cell(row=r, column=c.index).value = 100
    msg = upload(g, packed(wb))
    assert '%d protected cells' % (3 * len(S.COMPUTED)) in msg and 'and %d more' % (3 * len(S.COMPUTED) - 10) in msg


def test_hidden_sheet_changed_or_deleted(dbx, g):
    wb, ws = book(download(g))
    wb[S.META]['A1'] = wb[S.META]['A1'].value.replace('"format": 2', '"format": 2 ')
    assert 'control sheet of the template was changed' in upload(g, packed(wb))
    wb, ws = book(download(g))
    del wb[S.META]
    assert 'control sheet of the template was deleted' in upload(g, packed(wb))


def test_warn_policy_imports_scores_but_never_a_calculated_value(app, dbx, g):
    save(g)
    assert 'Saved' in (g['ac'].post('/faculty/system-settings/import-policy', data={'policy': 'warn'}) and flashes(g['ac']))
    try:
        wb, ws = book(download(g))
        ws[at('p_exam', S.FIRST)], ws[at('final_grade', S.FIRST)], ws[at('final_grade_point', S.FIRST)] = 0, 100, 1
        msg = upload(g, packed(wb))
        assert 'was manipulated' in msg and 'imported grades for 3' in msg
        got = rows(dbx, g)[0]
        assert got['p_exam'] == 0 and got['prelim_grade'] == round(16 + 18 + 8.5) and got['final_grade_point'] != 1
        for c in (g['tc'],):
            c.post('/faculty/system-settings/import-policy', data={'policy': 'block'})
            assert 'permission' in flashes(c)
    finally:
        dbx.x("DELETE FROM system_settings WHERE setting_key=%s", (S.POLICY_KEY,))


def test_check_switched_off(dbx, g):
    wb, ws = book(download(g))
    ws[at('p_exam', S.FIRST)] = 70
    _scale(ws)
    with flag(dbx, 'i2_template_integrity', '0'):
        msg = upload(g, packed(wb))
        assert 'manipulated' not in msg and 'imported grades for 1' in msg


def test_wrong_class_wrong_term_and_old_formula_are_out_of_date_not_manipulated(app, dbx, g):
    save(g)
    data = download(g)
    code2 = uniq('GC')
    make_subject(dbx, g['program'], code2)
    make_load(dbx, g['teacher'], code2, g['label'], sy='2050-2051', semester=1, day='Friday')
    g['tc'].get(BASE)
    other = dbx.one("SELECT id FROM faculty_assignments WHERE faculty_id=%s AND id<>%s", (g['teacher']['id'], g['class']))['id']
    dbx.x("REPLACE INTO system_settings VALUES (%s,'warn')", (S.POLICY_KEY,))             # refused even when the policy only warns
    try:
        msg = upload(g, data, cls=other)
        assert 'out of date' in msg and 'another class' in msg and g['code'] in msg and 'manipulated' not in msg and 'Nothing was imported' in msg
    finally:
        dbx.x("DELETE FROM system_settings WHERE setting_key=%s", (S.POLICY_KEY,))
    # a new formula
    g['ac'].post('/faculty/grading-formula/save', data=formula_post(prelim_quiz=30, prelim_exam=40, term_id=g['t1']['id']))
    assert 'Version 2' in flashes(g['ac'])
    msg = upload(g, data)
    assert 'out of date' in msg and 'formula version 1' in msg and 'formula version 2' in msg and 'Nothing was imported' in msg
    _, ws = book(download(g, 'template'))
    assert ws[at('p_q1', S.ROW_PCT)].value == '30%' and 'PRELIM (30% Q' in ws[at('p_q1', S.ROW_GROUP)].value
    # next year
    use_term(dbx, *T2)
    make_load(dbx, g['teacher'], g['code'], g['label'], sy=T2[0], semester=1)
    assert 'another term: 1st Semester 2050-2051' in upload(g, data)
    logs = dbx.q("SELECT details FROM enrollment_audit_log WHERE action='grade_import_check' ORDER BY id DESC LIMIT 3")
    assert {json.loads(x['details'])['result'] for x in logs} == {'stale'}


@needs_office
def test_saved_by_another_program_is_not_a_manipulation(dbx, g, tmp_path):
    """Filled in and saved with LibreOffice: formulas are written again by another program, nothing is flagged."""
    save(g)
    wb, ws = book(download(g))
    ws[at('p_exam', S.FIRST)] = 91
    msg = upload(g, recalculated(packed(wb), tmp_path))
    assert 'imported grades for 3' in msg and 'manipulated' not in msg and 'out of date' not in msg, msg
    assert rows(dbx, g)[0]['p_exam'] == 91


def test_submitted_class_exports_with_its_own_formula_and_refuses_import(dbx, g):
    window(g, True, __import__('datetime').datetime(2050, 12, 18, 17, 0))
    save(g)
    assert 'was submitted' in submit(g)
    g['ac'].post('/faculty/grading-formula/save', data=formula_post(prelim_quiz=30, prelim_exam=40, term_id=g['t1']['id']))
    flashes(g['ac'])
    data = download(g)
    assert book(data)[1][at('p_q1', S.ROW_PCT)].value == '20%'
    before = rows(dbx, g)
    upload(g, data)
    assert rows(dbx, g) == before
    dbx.x("DELETE FROM grade_windows")


def test_only_the_teacher_of_the_class(app, dbx, g):
    from h_helpers import make_user
    other = faculty_login(app, make_user(dbx, 'faculty'))
    for kind in ('export', 'template'):
        assert other.get('%s/%s/%d' % (BASE, kind, g['class'])).status_code == 302
    assert 'not in your schedule' in upload(g, download(g), client=other)


def test_dangerous_files(dbx, g):
    assert 'could not be opened' in upload(g, b'not a workbook')
    bomb = io.BytesIO()
    with zipfile.ZipFile(bomb, 'w', zipfile.ZIP_DEFLATED) as z:
        z.writestr('xl/worksheets/sheet1.xml', b'0' * (60 * 1024 * 1024))
    assert len(bomb.getvalue()) < 200000 and 'too large' in upload(g, bomb.getvalue())
    assert 'larger than 5 MB' in upload(g, os.urandom(6 * 1024 * 1024))
    assert 'Only .xlsx' in upload(g, b'x', 'x.exe')
    wb = Workbook()
    wb.active.append(['STUDENT ID', 'STUDENT NAME', 'PRELIM EXAM'])
    for i in range(3):
        wb.active.append(['"><script>alert(1)</script>%d' % i, '', 5])
    upload_msg = g['tc'].post('%s/import/%d' % (BASE, g['class']), data={'file': (io.BytesIO(packed(wb)), '<script>.xlsx')},
                              content_type='multipart/form-data', follow_redirects=True).get_data(as_text=True)
    assert '<script>alert(1)' not in upload_msg and 'not in this class list' in upload_msg


def test_a_name_like_a_formula_stays_a_text(dbx, g):
    dbx.x("UPDATE applicants SET last_name='=1+1', old_student_id='=cmd' WHERE applicant_id=%s", (g['students'][0]['applicant_id'],))
    _, ws = book(download(g))
    cells = [ws.cell(row=r, column=c) for r in range(S.FIRST, S.FIRST + 3) for c in (1, 2)]
    assert all(c.data_type in ('s', 'inlineStr') for c in cells) and any(str(c.value).startswith('=1+1') for c in cells)


def test_two_imports_at_once_never_mix(app, dbx, g):
    save(g)
    files = []
    for v in (11, 22):
        wb, ws = book(download(g))
        for r in range(S.FIRST, S.FIRST + 3):
            for k in ('p_exam', 'm_exam', 'f_exam'):
                ws[at(k, r)] = v
        files.append(packed(wb))
    cs = [faculty_login(app, g['teacher']) for _ in files]
    ts = [threading.Thread(target=upload, args=(g, f, 'x.xlsx', c)) for f, c in zip(files, cs)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    got = {(r['p_exam'], r['m_exam'], r['f_exam']) for r in rows(dbx, g)}
    assert got in ({(11, 11, 11)}, {(22, 22, 22)})


def test_query_count_of_the_export(dbx, g):
    with flag(dbx, 'i2_sheet_like_screen', '0'), count_queries() as old:
        download(g)
    with count_queries() as new:
        download(g)
    assert new[0] <= old[0] + 4                          # the state of the class and its formula; the same for 3 or 60 students
