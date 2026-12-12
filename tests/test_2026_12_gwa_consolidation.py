"""2026-12: GWA consolidation of a term (website/grading/gwa.py), like the colleges' BSMA_CONSOLIDATION_GWA.xlsx.

The administrator and the registrar (admission side) see every program; the administrator, the dean and the program chair
(faculty side) see their programs; a teacher does not open it. Only submitted classes count unless draft grades are asked
for. GWA = sum(grade x units) / sum(units) when every subject has a grade; STATUS = rank (1 = best); DRP = dropped."""
import io

import pytest
from openpyxl import load_workbook

from conftest import login_as
from h_helpers import faculty_login, make_load, make_program, make_section, make_subject, make_user, uniq
from test_2026_12_h_cr6_cr8_grading import T1, form, g                     # noqa: F401

BASE = '/faculty/grades/grade_management'
FAC, ADM = '/faculty/grades/gwa', '/admin/tools/gwa'


def _class(dbx, w, code, units, scores):
    """A second class of the same teacher and section, scores {student index: (quiz, recit, act, exam)}."""
    make_subject(dbx, w['program'], code, units=units)
    make_load(dbx, w['teacher'], code, w['label'], day='Tuesday', sy=T1[0], semester=1)
    w['tc'].get(BASE)
    cls = dbx.one("SELECT fa.id FROM faculty_assignments fa JOIN subjects s ON s.id=fa.subject_id WHERE fa.faculty_id=%s AND s.subject_code=%s",
                  (w['teacher']['id'], code))['id']
    return cls


def _save(w, cls, scores):
    d = form(dict(w, **{'class': cls}))
    for i, s in enumerate(w['students']):
        sc = scores[i]
        for t in 'pmf':
            for k, v in zip(('q1', 'recit', 'act1', 'exam'), sc):
                d['%s_%s_%d' % (t, k, s['applicant_id'])] = v
    r = w['tc'].post(BASE, data=d)
    assert r.status_code == 302


def _submit_all(dbx, w):
    for (aid,) in [(r['id'],) for r in dbx.q("SELECT id FROM faculty_assignments WHERE faculty_id=%s", (w['teacher']['id'],))]:
        dbx.x("INSERT INTO class_submissions (academic_term_id, faculty_assignment_id, status, submit_count, submitted_at) "
              "VALUES (%s,%s,'submitted',1,NOW()) ON DUPLICATE KEY UPDATE status='submitted'", (w['t1']['id'], aid))


@pytest.fixture()
def gw(app, dbx, g):
    """g's class (3 units) and a second one (2 units), graded differently a student."""
    g['cls2'] = _class(dbx, g, uniq('GW'), 2, None)
    _save(g, g['class'], [(100, 100, 100, 100), (80, 90, 85, 78), (60, 70, 65, 55)])
    _save(g, g['cls2'], [(100, 100, 100, 100), (70, 80, 75, 70), (60, 70, 65, 55)])
    g['points'] = {r['student_id']: r for r in dbx.q("SELECT student_id, subject_id, final_grade_point FROM grades WHERE faculty_id=%s",
                                                     (g['teacher']['id'],))}
    yield g
    dbx.x("DELETE FROM class_submissions")


def _gp(dbx, w, i):
    rows = dbx.q("SELECT g.final_grade_point gp, s.units FROM grades g JOIN subjects s ON s.id=g.subject_id "
                 "WHERE g.faculty_id=%s AND g.student_id=%s", (w['teacher']['id'], w['students'][i]['applicant_id']))
    return sum(r['gp'] * float(r['units']) for r in rows) / sum(float(r['units']) for r in rows)


def test_drafts_are_left_out_until_asked_for(dbx, gw):
    html = gw['ac'].get(FAC).get_data(as_text=True)
    # nothing submitted yet: the students are listed, without grades, GWA or rank
    assert 'GWA Consolidation' in html and 'data-gwa-sheet="%s_1ST YEAR"' % gw['program']['code'] in html
    assert '%.2f' % _gp(dbx, gw, 0) not in html and 'data-rank>1<' not in html
    html = gw['ac'].get(FAC + '?drafts=1').get_data(as_text=True)
    assert 'data-gwa-sheet="%s_1ST YEAR"' % gw['program']['code'] in html
    assert '%.2f' % _gp(dbx, gw, 0) in html


def test_submitted_classes_count_and_the_rank_follows_the_gwa(dbx, gw):
    _submit_all(dbx, gw)
    html = gw['ac'].get(FAC).get_data(as_text=True)
    gwas = [_gp(dbx, gw, i) for i in range(3)]
    for v in gwas:
        assert '%.2f' % v in html
    ranks = [1 + sum(1 for x in gwas if x < v) for v in gwas]
    import re
    got = [int(x) for x in re.findall(r'data-rank>(\d+)<', html)]
    by_name = sorted(zip(gw['students'], ranks), key=lambda p: dbx.one("SELECT last_name n FROM applicants WHERE applicant_id=%s",
                                                                      (p[0]['applicant_id'],))['n'].upper())
    assert got == [r for _, r in by_name]


def test_a_dropped_student_shows_drp_and_no_rank(dbx, gw):
    _submit_all(dbx, gw)
    dbx.x("UPDATE applicants SET application_status='Dropped' WHERE applicant_id=%s", (gw['students'][0]['applicant_id'],))
    html = gw['ac'].get(FAC).get_data(as_text=True)
    assert html.count('>DRP<') == 2
    import re
    assert sorted(int(x) for x in re.findall(r'data-rank>(\d+)<', html)) == [1, 2]


def test_a_student_of_another_section_goes_to_the_irregular_sheet(dbx, gw):
    _submit_all(dbx, gw)
    other = make_section(dbx, gw['program'], '1Z')
    dbx.x("UPDATE applicants SET section_id=%s WHERE applicant_id=%s", (other, gw['students'][2]['applicant_id']))
    html = gw['ac'].get(FAC).get_data(as_text=True)
    assert 'data-gwa-sheet="%s IRREG"' % gw['program']['code'] in html and 'data-gwa-sheet="%s_1ST YEAR"' % gw['program']['code'] in html


def test_the_export_is_laid_out_like_the_college_file(dbx, gw):
    _submit_all(dbx, gw)
    dbx.x("UPDATE applicants SET application_status='Dropped' WHERE applicant_id=%s", (gw['students'][2]['applicant_id'],))
    r = gw['ac'].get(FAC + '/export')
    assert r.status_code == 200 and r.headers['Content-Disposition'].endswith('.xlsx')
    wb = load_workbook(io.BytesIO(r.data))
    ws = wb['%s_1ST YEAR' % gw['program']['code']]
    from website.grading.gwa import college_of
    assert college_of('BSMA') == 'COLLEGE OF COMPUTING, BUSINESS, AND ADMINISTRATION' and college_of('BSCRIM') == 'COLLEGE OF CRIMINOLOGY'
    assert 'A1:G1' in [str(m) for m in ws.merged_cells.ranges] and ws['A2'].value == gw['program']['title'] and ws['A3'].value == '1ST SEMESTER A.Y %s' % T1[0]
    heads = [c.value for c in ws[4]]
    assert heads[:3] == ['No.', 'Name', 'Section'] and heads[-2:] == ['GWA', 'STATUS'] and len(heads) == 7
    assert ws['C5'].value == 'units' and sorted([ws['D5'].value, ws['E5'].value]) == [2, 3]
    assert ws['F6'].value.startswith('=SUMPRODUCT(D6:E6,D$5:E$5)/SUM(D$5:E$5)')
    assert ws.freeze_panes == 'D6' and ws.conditional_formatting
    dropped = next(r for r in range(6, 9) if ws.cell(row=r, column=4).value == 'DRP')
    assert ws.cell(row=dropped, column=6).value is None and ws.cell(row=dropped, column=7).value is None
    assert sorted(ws.cell(row=r, column=7).value for r in range(6, 9) if r != dropped) == [1, 2]


def test_who_sees_which_programs(app, dbx, gw):
    _submit_all(dbx, gw)
    sheet = 'data-gwa-sheet="%s_1ST YEAR"' % gw['program']['code']
    # program chair of the program, and of another one
    chair = make_user(dbx, 'program_chair', program_id=gw['program']['id'])
    assert sheet in faculty_login(app, chair).get(FAC).get_data(as_text=True)
    other = make_program(dbx, uniq('GQ'))
    chair2 = make_user(dbx, 'program_chair', program_id=other['id'])
    html = faculty_login(app, chair2).get(FAC).get_data(as_text=True)
    assert sheet not in html and 'data-gwa-empty' in html and gw['program']['code'] not in html
    assert sheet not in faculty_login(app, chair2).get(FAC + '?program=' + gw['program']['code']).get_data(as_text=True)
    # a dean holding the program
    dean = make_user(dbx, 'dean')
    dbx.x("INSERT INTO dean_programs (user_id, program_id) VALUES (%s,%s)", (dean['id'], gw['program']['id']))
    assert sheet in faculty_login(app, dean).get(FAC).get_data(as_text=True)
    # a teacher: refused
    r = gw['tc'].get(FAC)
    assert r.status_code == 302 and sheet not in gw['tc'].get(FAC, follow_redirects=True).get_data(as_text=True)
    assert gw['tc'].get(FAC + '/export').status_code == 302


def test_registrar_and_admission_admin_see_and_export_every_program(app, dbx, gw):
    _submit_all(dbx, gw)
    sheet = 'data-gwa-sheet="%s_1ST YEAR"' % gw['program']['code']
    for role in ('registrar', 'admin'):
        c = app.test_client()
        login_as(c, role)
        html = c.get(ADM).get_data(as_text=True)
        assert sheet in html and 'GWA Consolidation' in html, role
        r = c.get(ADM + '/export?term_id=%d' % gw['t1']['id'])
        assert r.status_code == 200 and '%s_1ST YEAR' % gw['program']['code'] in load_workbook(io.BytesIO(r.data)).sheetnames
    c = app.test_client()
    login_as(c, 'cashier')
    assert c.get(ADM).status_code == 302 and c.get(ADM + '/export').status_code == 302


def test_filters_by_year_section_and_irregular(dbx, gw):
    _submit_all(dbx, gw)
    code = gw['program']['code']
    other = make_section(dbx, gw['program'], '1Z')
    dbx.x("UPDATE applicants SET section_id=%s WHERE applicant_id=%s", (other, gw['students'][2]['applicant_id']))
    regular, irregular = 'data-gwa-sheet="%s_1ST YEAR"' % code, 'data-gwa-sheet="%s IRREG"' % code
    html = gw['ac'].get(FAC + '?kind=irregular').get_data(as_text=True)
    assert irregular in html and regular not in html and 'Irregular students' in html
    html = gw['ac'].get(FAC + '?kind=regular').get_data(as_text=True)
    assert regular in html and irregular not in html
    # the section and year choices come from the students shown; a section narrows the rows
    html = gw['ac'].get(FAC).get_data(as_text=True)
    assert 'value="1ST YEAR"' in html and '>%s 1A<' % code in html and '>%s 1Z<' % code in html
    home = dbx.one("SELECT section_id s FROM applicants WHERE applicant_id=%s", (gw['students'][0]['applicant_id'],))['s']
    html = gw['ac'].get(FAC + '?section=%d' % home).get_data(as_text=True)
    assert regular in html and irregular not in html and 'Section: %s 1A' % code in html
    html = gw['ac'].get(FAC + '?year=2ND%20YEAR').get_data(as_text=True)       # not offered: ignored, everything shows
    assert regular in html and irregular in html
    # the export follows the filters and says so
    wb = load_workbook(io.BytesIO(gw['ac'].get(FAC + '/export?kind=irregular').data))
    assert wb.sheetnames == ['%s IRREG' % code] and 'Irregular students' in wb.active['A3'].value


def test_the_page_prints_only_the_sheets(dbx, gw):
    html = gw['ac'].get(FAC + '?drafts=1').get_data(as_text=True)
    assert '@media print' in html and 'size: legal landscape' in html and 'break-after: page' in html
    assert 'gwa-print-head' in html and '.gwa-filters' in html and 'display: table-header-group' in html


def test_the_admin_portal_page_stays_light(app, dbx, gw):
    """The admin portal's Tailwind follows the computer's dark mode (no darkMode: 'class'), and the portal has no dark theme:
    the GWA tables must not use dark: classes, or a computer in dark mode shows them dark under black text."""
    c = app.test_client()
    login_as(c, 'registrar')
    html = c.get(ADM + '?drafts=1').get_data(as_text=True)
    start = html.index('aria-label="GWA filters"')
    assert ' dark:' not in html[start:html.index('</main>', start)]
