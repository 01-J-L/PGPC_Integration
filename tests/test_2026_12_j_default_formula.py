"""Round 2026-12-J: the 40-based grading sheet of the school is the default; the export shows what the screen shows; the printed class record."""
import io
import re
import zipfile

import pytest
from openpyxl import load_workbook

from conftest import DB_NAME, _raw_conn
from h_helpers import flashes, make_load, use_term
from test_2026_12_h_cr6_cr8_grading import T2, formula_post, g, rows, save, submit, window          # noqa: F401
from test_2026_12_i_excel import BASE, at, book, download, packed, upload
from website.grading import default_formula as D, formula as F, sheet as S
from website.schema_migrations import MIGRATIONS

PARTS = {'q1': 80, 'recit': 90, 'act1': 85, 'exam': 78}
NEW = round(88 * .2 + 90 * .2 + 91 * .1 + 86.8 * .5 + 1e-9)                      # 80 -> 88, 85 -> 91, 78 -> 86.8; recitation as typed


def migrate():
    conn = _raw_conn(DB_NAME)
    cur = conn.cursor()
    n = [cur.execute(sql) or cur.rowcount for sql in D.build(cur)]
    conn.commit()
    conn.close()
    return n


def undo(dbx):
    for sql in D.ROLLBACK:
        dbx.x(sql)
    dbx.x("DELETE FROM formula_default_changes")


@pytest.fixture()
def d(dbx, g):
    """The class of `g` with saved draft scores (version 1), then the default formula arrives."""
    save(g)
    g['before'] = rows(dbx, g)
    migrate()
    yield g
    dbx.x("DELETE FROM class_submissions")
    dbx.x("DELETE FROM grade_windows")
    undo(dbx)


def screen(w, query=''):
    return w['tc'].get('%s?assignment_id=%d%s' % (BASE, w['class'], query)).get_data(as_text=True)


@pytest.mark.parametrize('score,want', [(0, 40), (50, 70), (100, 100), (75, 85)])
def test_the_rule_of_the_sheet(score, want):
    assert F.transmute(F.PGPC40, 'quiz', score) == F.transmute(F.PGPC40, 'activity', score) == F.transmute(F.PGPC40, 'exam', score) == want
    assert F.transmute(F.PGPC40, 'recitation', score) == score


def test_scale_and_rounding_of_the_sheet():
    want = {98: 1, 97: 1.25, 95: 1.25, 94: 1.5, 92: 1.5, 91: 1.75, 89: 1.75, 88: 2, 86: 2, 85: 2.25, 83: 2.25, 82: 2.5, 80: 2.5, 79: 2.75, 77: 2.75, 76: 3, 75: 3, 74: 5, 0: 5}
    assert {k: F.grade_point(F.PGPC40, k) for k in want} == want
    assert [F.rounded(F.PGPC40, x) for x in (74.5, 75.5, 74.49, 74.49999999999999)] == [75, 76, 74, 75] and F.rounded(F.V1, 74.5) == 74
    empty = F.compute(F.PGPC40, {k: (0, 0, 0, 0) for k in ('prelim', 'midterm', 'finals')})
    assert (empty['prelim_grade'], empty['final_grade'], empty['final_grade_point']) == (32, 32, 5)          # as the empty sheet shows


def test_it_is_the_default_and_drafts_follow(dbx, d):
    v = dbx.one("SELECT * FROM grading_formulas ORDER BY id DESC LIMIT 1")
    assert v['created_by'] == D.NAME and v['effective_term_id'] == d['t1']['id']
    now = rows(dbx, d)
    assert [r['prelim_grade'] for r in d['before']] == [82] * 3 and [r['prelim_grade'] for r in now] == [NEW] * 3
    assert [r[k] for r in now for k in D.SCORES] == [r[k] for r in d['before'] for k in D.SCORES]              # raw scores are not touched
    assert migrate() == []                                                                                    # running it again does nothing
    html = screen(d)
    assert 'Quiz, Activity, Exam: score / perfect x 60 + 40' in html
    row = html[html.index('name="student_id" value="%d"' % now[0]['student_id']):]
    cells = [re.sub(r'<[^>]+>|\s', '', x) for x in re.findall(r'<td.*?</td>', row[:row.index('</tr>')], re.S)]
    by = dict(zip([c.key for c in S.LAYOUT if c.kind != 'hidden' and c.key != 'id'], cells))
    assert (by['p_quiz_pct'], by['p_act_pct'], by['p_exam_pct'], by['prelim_grade'], by['prelim_point']) == ('88', '91', '87', str(NEW), '2.00')
    save(d, scores=PARTS)
    assert [r['prelim_grade'] for r in rows(dbx, d)] == [NEW] * 3                                             # saving gives the same


def test_rollback_restores_every_result(dbx, d):
    conn = _raw_conn(DB_NAME)
    cur = conn.cursor()
    cur.execute(D.GUARD)
    assert cur.fetchone()[0] == 0
    conn.close()
    undo(dbx)
    assert rows(dbx, d) == d['before']
    m = next(m for m in MIGRATIONS if m['id'].startswith('0041'))
    assert m['rollback'][:2] == D.ROLLBACK


def test_submitted_earlier_and_own_formula_classes_are_not_changed(dbx, g):
    import datetime
    window(g, True, datetime.datetime(2050, 12, 18, 17, 0))
    save(g)
    submit(g)
    before = rows(dbx, g)
    try:
        migrate()
        assert rows(dbx, g) == before and 'formula version 1' in screen(g).lower()
        undo(dbx)
        dbx.x("DELETE FROM class_submissions")
        g['ac'].post('/faculty/grading-formula/save', data=formula_post(prelim_quiz=40, prelim_exam=30, faculty_id=g['teacher']['id'], term_id=g['t1']['id']))
        flashes(g['ac'])
        before = rows(dbx, g)
        migrate()
        assert rows(dbx, g) == before
        undo(dbx)
        dbx.x("DELETE FROM grading_formula_overrides")
        use_term(dbx, *T2)
        migrate()                                                                  # the term moved on: last term keeps its results
        assert rows(dbx, g) == before
    finally:
        dbx.x("DELETE FROM class_submissions")
        dbx.x("DELETE FROM grading_formula_overrides")
        dbx.x("DELETE FROM grade_windows")
        undo(dbx)


def test_admin_changes_base_and_rounding(dbx, d):
    html = d['ac'].get('/faculty/grading-formula').get_data(as_text=True)
    assert re.search(r'name="base_quiz" value="40"', html) and re.search(r'name="base_recitation" value="0"', html) and 'id="presetBtn"' in html
    post = dict(formula_post(prelim_quiz=20, prelim_exam=50, term_id=d['t1']['id']), base_quiz='50', base_activity='50', base_exam='50', base_recitation='0', rounding='half_up',
                midterm_recitation=20, midterm_activity=10, scale_from=[a for a, _ in F.PGPC40['scale']], scale_point=[b for _, b in F.PGPC40['scale']])
    e = d['ac'].post('/faculty/grading-formula/preview', data=dict(post, ex_quiz=80, ex_recitation=90, ex_activity=85, ex_exam=78)).get_json()
    assert e['example']['prelim_grade'] == round(90 * .2 + 18 + 92.5 * .1 + 89 * .5)
    for bad in ({'base_quiz': '-1'}, {'base_quiz': '95'}, {'base_exam': 'x'}, {'rounding': 'down'}):
        assert d['ac'].post('/faculty/grading-formula/preview', data=dict(post, **bad)).get_json()['ok'] is False
    d['ac'].post('/faculty/grading-formula/save', data=post)
    assert 'is saved. 3 draft' in flashes(d['ac'])
    assert 'x 50 + 50' in screen(d) and [r['prelim_grade'] for r in rows(dbx, d)] == [e['example']['prelim_grade']] * 3
    f = book(download(d))[1][at('x_prelim_grade', S.FIRST)].value
    assert '*(50/100)+50' in f
    dbx.x("DELETE FROM grading_formulas WHERE created_by NOT LIKE 'migration%%'")


def test_export_holds_the_results_for_viewers_that_do_not_calculate(dbx, d):
    """Protected View, phones and mail previews show the stored value of a formula: it must be there."""
    ws = load_workbook(io.BytesIO(download(d)), data_only=True)['Grades']
    got = {k: ws[at(k, S.FIRST)].value for k in ('p_quiz_total', 'p_quiz_pct', 'p_act_total', 'p_act_pct', 'p_exam_pct', 'prelim_grade', 'prelim_point', 'final_grade', 'rank')}
    assert got == {'p_quiz_total': 80, 'p_quiz_pct': 88, 'p_act_total': 85, 'p_act_pct': 91, 'p_exam_pct': 87, 'prelim_grade': NEW, 'prelim_point': 2, 'final_grade': NEW, 'rank': 1}
    assert ws[at('p_quiz_total', S.ROW_MAX)].value == 100
    for kind in ('export', 'template'):
        xml = zipfile.ZipFile(io.BytesIO(download(d, kind))).read('xl/worksheets/sheet1.xml').decode()
        assert xml.count('<f>') > 90 and not re.search(r'</f><v ?/>|</f></c>', xml) and len(re.findall(r'</f><v></v>', xml)) == 0, kind
    assert 'imported grades for 3' in upload(d, download(d))


def visible(ws):
    return [c.key for c in S.SCORES if not ws.column_dimensions[c.letter].hidden]


def test_export_has_as_many_quizzes_as_the_screen(dbx, d):
    _, ws = book(download(d))
    assert visible(ws) == [c.key for c in S.SCORES if not re.search(r'_(q|act)[45]$', c.key)]                  # 3 on the screen, 3 in the file
    r = d['tc'].get('%s/export/%d?q=4&a=5' % (BASE, d['class']))                                               # + Quiz once, + Act twice
    wb, ws = book(r.data)
    assert [k for k in visible(ws) if k.startswith('p_')] == ['p_q1', 'p_q2', 'p_q3', 'p_q4', 'p_recit', 'p_act1', 'p_act2', 'p_act3', 'p_act4', 'p_act5', 'p_exam']
    ws[at('p_q4', S.ROW_MAX)], ws[at('p_q4', S.FIRST)] = 50, 45
    assert 'imported grades' in upload(d, packed(wb))
    assert [k for k in visible(book(download(d))[1]) if k.startswith('m_q')] == ['m_q1', 'm_q2', 'm_q3', 'm_q4']       # in use: always there
    assert 'var shown = [4, 3]' in screen(d)
    for bad in ('q=99&a=-1', 'q=x'):
        assert d['tc'].get('%s/export/%d?%s' % (BASE, d['class'], bad)).status_code == 200


def test_save_first_then_export(dbx, d):
    from test_2026_12_h_cr6_cr8_grading import form
    r = d['tc'].post(BASE, data=dict(form(d, scores={'exam': 60}), after='export', q='4', a='3'))
    assert r.status_code == 302 and 'after=export' in r.headers['Location'] and 'q=4' in r.headers['Location']
    assert rows(dbx, d)[0]['p_exam'] == 60
    assert 'after' not in d['tc'].post(BASE, data=dict(form(d), after='https://evil.example')).headers['Location']


def test_printed_class_record_is_a_page_of_its_own(app, dbx, d):
    url = '/faculty/grades/print_class_record/%d' % d['class']
    assert url in screen(d) and 'onclick="window.print(); return false;"' not in screen(d)
    html = d['tc'].get(url).get_data(as_text=True)
    assert '<aside' not in html and '<input' not in html and 'Main Menu' not in html and 'size: landscape' in html
    for text in ('PADRE GARCIA POLYTECHNIC COLLEGE', 'CLASS RECORD', 'PERFECT SCORE', 'Ñame0, Juan', 'PRELIM (20% Q', 'Program Chair', '1st Semester 2050-2051'):
        assert text in html, text
    head, body = html[html.index('<thead>'):html.index('</thead>')], html[html.index('<tbody>'):html.index('</tbody>')]
    spans = [sum(int(x) for x in re.findall(r'colspan="(\d+)"', tr)) + len(re.findall(r'rowspan="4"', tr)) for tr in re.findall(r'<tr.*?</tr>', head, re.S)[:1]]
    cells = [len(re.findall(r'<td', tr)) for tr in re.findall(r'<tr>.*?</tr>', body, re.S)]
    assert set(cells) == {spans[0]} and len(cells) == 3                            # headings and rows have the same width
    assert re.search(r'class="blue">%d</td>' % NEW, body) and 'Q4' not in head
    assert 'Q4' in d['tc'].get(url + '?q=4').get_data(as_text=True)
    from h_helpers import faculty_login, make_user
    assert faculty_login(app, make_user(dbx, 'faculty')).get(url).status_code == 302
