"""Round 2026-12-I, 3.7: regular students first, then IRREGULAR, on every class list."""
import io

import pytest
from openpyxl import load_workbook

from conftest import make_student
from h_helpers import flashes, make_program, make_section, uniq, use_term
from i_helpers import cells_in_order, count_queries, finalized_form, flag
from test_2026_12_h_cr6_cr8_grading import T2, g, save            # noqa: F401  (fixture)

LABEL = 'IRREGULAR'


def named(dbx, w, last, section, program=None):
    s = make_student(dbx, program or w['program'], status='Enrolled')
    dbx.x("UPDATE applicants SET section_id=%s, last_name=%s, first_name='X', old_student_id=%s WHERE applicant_id=%s",
          (section, last, uniq('IID'), s['applicant_id']))
    s['name'] = '%s, X' % last
    return s


def sheet(w, kind='export'):
    r = w['tc'].get('/faculty/grades/grade_management/%s/%d' % (kind, w['class']))
    ws = load_workbook(io.BytesIO(r.data)).worksheets[0]
    return [str(c.value) for c in ws['B'] if c.value]


def screen(w):
    return w['tc'].get('/faculty/grades/grade_management?assignment_id=%d' % w['class']).get_data(as_text=True)


def lists(w):
    """The same names in the same order in every place that shows the class."""
    return {'screen': screen(w), 'record': w['ac'].get('/faculty/grade-submission/class/%d' % w['class']).get_data(as_text=True),
            'print': w['tc'].get('/faculty/grades/print_report/%d/finals' % w['class']).get_data(as_text=True),
            'summary': w['tc'].get('/faculty/grades/submit/%d' % w['class']).get_data(as_text=True)}


def roster(app, dbx, w, current=True, term=None):
    with app.app_context():
        from website import db
        from website.grading import classes as C
        from website.models import AcademicTerm, FacultyAssignment
        t = db.session.get(AcademicTerm, (term or w['t1'])['id'])
        c = C.wrap([db.session.get(FacultyAssignment, w['class'])], t)
        r = C.rosters(c, t, current=current)[c[0].key]
        return [(s.last_name, s.applicant_id in r.irregular_ids) for s in r]


def test_regular_only_shows_no_label(dbx, g):
    for where, html in lists(g).items():
        assert LABEL not in html.upper() or where == 'screen' and 'data-irregular-label' not in html, where
    assert LABEL not in sheet(g)


def test_every_kind_of_irregular_everywhere(app, dbx, g):
    other_section = make_section(dbx, g['program'], '1B')
    other_prog = make_program(dbx, uniq('OPR'))
    other_prog_section = make_section(dbx, other_prog, '2C')
    a = named(dbx, g, 'Aaa Otherprogram', other_prog_section, other_prog)          # first by name, still after the regular ones
    finalized_form(dbx, a, g['t1'], other_prog, other_prog_section, [(g['code'], g['section'])])
    b = named(dbx, g, 'Bbb Othersection', other_section)
    finalized_form(dbx, b, g['t1'], g['program'], other_section, [(g['code'], g['section'])])
    c = named(dbx, g, 'Ccc Classified', g['section'])
    finalized_form(dbx, c, g['t1'], g['program'], g['section'], [(g['code'], g['section'])], kind='Irregular')
    d = named(dbx, g, 'Ddd Byhand', other_section)
    g['ac'].post('/faculty/grading-admin/class/%d/add_student' % g['class'],
                 data={'student_number': dbx.one("SELECT old_student_id i FROM applicants WHERE applicant_id=%s", (d['applicant_id'],))['i']})
    assert 'successfully added' in flashes(g['ac'])
    e = named(dbx, g, 'Zzz Regularform', g['section'])
    finalized_form(dbx, e, g['t1'], g['program'], g['section'], [(g['code'], g['section'])])
    want = [('Ñame0', False), ('Ñame1', False), ('Ñame2', False), ('Zzz Regularform', False),
            ('Aaa Otherprogram', True), ('Bbb Othersection', True), ('Ccc Classified', True), ('Ddd Byhand', True)]
    got = roster(app, dbx, g)
    assert sorted(got) == sorted(want) and [x for _, x in got] == [x for _, x in want]
    assert [n for n, i in got if i] == [n for n, i in want if i]
    order = [n for n, _ in got[:4]] + ['>%s<' % LABEL] + [n for n, _ in got[4:]]
    g['tc'].post('/faculty/grades/grade_management', data={'assignment_id': g['class'], 'p_max_e': 100})
    for where, html in lists(g).items():
        assert cells_in_order(html, order) == order, where
        assert html.count('data-irregular-label') == (2 if where == 'summary' else 1), where
    for kind in ('export', 'template'):
        col = [x.split(',')[0] for x in sheet(g, kind)]
        assert [x for x in col if x in [n for n, _ in got] + [LABEL]] == [n for n, _ in got[:4]] + [LABEL] + [n for n, _ in got[4:]], kind
    with flag(dbx, 'i7_roster_regular_first', '0'):
        assert 'data-irregular-label' not in screen(g) and LABEL not in sheet(g)
        assert [n for n, _ in roster(app, dbx, g)][:3] == ['Aaa Otherprogram', 'Bbb Othersection', 'Ccc Classified']


def test_a_student_with_scores_who_moved_stays_as_irregular(app, dbx, g):
    save(g)
    s = g['students'][1]
    dbx.x("UPDATE applicants SET section_id=%s WHERE applicant_id=%s", (make_section(dbx, g['program'], '1D'), s['applicant_id']))
    assert roster(app, dbx, g) == [('Ñame0', False), ('Ñame2', False), ('Ñame1', True)]
    # the scores are saved to the right students although the order changed
    save(g, scores={'exam': 55}, only=[s])
    assert dbx.one("SELECT p_exam FROM grades WHERE student_id=%s AND faculty_id=%s", (s['applicant_id'], g['teacher']['id']))['p_exam'] == 55


def test_two_students_with_one_name_are_two_rows(app, dbx, g):
    x = make_section(dbx, g['program'], '1E')
    named(dbx, g, 'Same', g['section'])
    b = named(dbx, g, 'Same', x)
    finalized_form(dbx, b, g['t1'], g['program'], x, [(g['code'], g['section'])])
    assert roster(app, dbx, g)[3:] == [('Same', False), ('Same', True)] or ('Same', False) in roster(app, dbx, g)[:4]
    assert [n for n, i in roster(app, dbx, g) if i] == ['Same']


def test_only_irregular_students(app, dbx, g):
    for s in g['students']:
        finalized_form(dbx, s, g['t1'], g['program'], g['section'], [(g['code'], g['section'])], kind='Irregular')
    assert all(i for _, i in roster(app, dbx, g))
    assert screen(g).count('data-irregular-label') == 1


def test_earlier_term_uses_the_form_not_todays_section(app, dbx, g):
    save(g)
    away = make_section(dbx, g['program'], '2A', '2nd Year')
    s0, s1, s2 = g['students']
    finalized_form(dbx, s0, g['t1'], g['program'], g['section'], [(g['code'], g['section'])])
    finalized_form(dbx, s1, g['t1'], g['program'], away, [(g['code'], g['section'])])
    for s in g['students']:
        dbx.x("UPDATE applicants SET section_id=%s WHERE applicant_id=%s", (away, s['applicant_id']))
    use_term(dbx, *T2)
    assert roster(app, dbx, g, current=False) == [('Ñame0', False), ('Ñame2', False), ('Ñame1', True)]


def test_no_extra_query(app, dbx, g):
    url = '/faculty/grades/grade_management?assignment_id=%d' % g['class']
    g['tc'].get(url)
    with flag(dbx, 'i7_roster_regular_first', '0'):
        with count_queries() as off:
            g['tc'].get(url)
    with count_queries() as on:
        g['tc'].get(url)
    assert on[0] == off[0]


@pytest.mark.parametrize('section,home,form,current,want', [
    (1, 1, None, True, False), (1, 2, None, True, True), (1, None, None, True, True),
    (1, 1, ('Irregular', 1), True, True), (1, 1, ('Regular', 2), True, False), (1, None, ('Regular', 1), True, False),
    (1, None, ('Regular', None), True, False), (1, 2, ('Regular', 2), True, True),
    (1, 9, None, False, False), (1, 9, ('Regular', 1), False, False), (1, 1, ('Regular', 2), False, True), (1, 9, ('Regular', None), False, False),
])
def test_rule(section, home, form, current, want):
    from website.grading.classes import is_irregular
    assert is_irregular(section, home, form, current) is want
