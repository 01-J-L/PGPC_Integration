"""Round 2026-12-J in a real browser: export and print what is on the screen, and the 40-based default on the formula page."""
import io
import os
import random

import pytest
from openpyxl import load_workbook

from conftest import DB_NAME, _raw_conn, make_student
from test_2026_12_c_browser import SHOTS, browser, server                               # noqa: F401
from test_2026_12_h_browser import DESKTOP, PHONE, look, pages                            # noqa: F401
from test_2026_12_i_browser import alpine, w                                              # noqa: F401
from test_2026_12_j_default_formula import migrate, undo
from website.grading import sheet as S


@pytest.fixture()
def c(dbx, w, pages, server):
    """A class of 45 with the default formula, opened by the teacher."""
    migrate()
    rng = random.Random(1)
    for i in range(41):
        s = make_student(dbx, w['program'], status='Enrolled')
        dbx.x("UPDATE applicants SET section_id=%s, last_name=%s, first_name='Maria Cristina' WHERE applicant_id=%s",
              (w['section'], rng.choice(['Dimaculangan', 'Macatangay', 'Reyes', 'Villanueva']) + ' %02d' % i, s['applicant_id']))
        w['students'].append(s)

    def open_(width):
        t = pages(width, faculty=w['teacher']['username'])
        alpine(t)
        t.context.add_init_script('window.print = () => { window.printed = true; }')
        t.goto(server + '/faculty/grades/grade_management')
        w['url'] = server + '/faculty/grades/grade_management?assignment_id=%d' % dbx.one(
            "SELECT id FROM faculty_assignments WHERE faculty_id=%s", (w['teacher']['id'],))['id']
        t.goto(w['url'])
        return t
    w['open'], w['rng'] = open_, rng
    yield w
    undo(dbx)


@pytest.mark.parametrize('width', [PHONE, DESKTOP])
def test_unsaved_scores_are_saved_and_exported_with_the_columns_of_the_screen(dbx, c, width):
    t, sid = c['open'](width), c['students'][0]['applicant_id']
    t.click('text=+ Quiz')
    t.fill('[name=p_max_q4]', '20')
    t.fill('[name=p_q4_%d]' % sid, '10')
    t.fill('[name=p_exam_%d]' % sid, '50')
    with t.expect_download() as d:                                  # the question "save first?" is answered with OK
        t.evaluate("document.querySelector('[data-after=export]').click()")
    ws = load_workbook(io.BytesIO(open(d.value.path(), 'rb').read()), data_only=True)['Grades']
    hidden = lambda k: ws.column_dimensions[S.BY_KEY[k].letter].hidden
    assert not hidden('p_q4') and hidden('p_q5') and hidden('p_act4')
    assert (ws['F10'].value, ws[S.BY_KEY['p_exam_pct'].letter + '10'].value) == (10, 70)
    assert dbx.one("SELECT p_exam FROM grades WHERE student_id=%s", (sid,))['p_exam'] == 50
    t.wait_for_timeout(300)
    assert 'after=' not in t.url
    look(t, 'j_grade_sheet')


def test_print_class_record(dbx, c):
    t = c['open'](DESKTOP)
    t.evaluate("""() => { let n = 7; document.querySelectorAll('tbody input[type=number]').forEach(i => { if (i.offsetParent === null) return;
        const m = i.name.match(/^(\\w)_(\\w+?)_\\d+$/), top = document.querySelector('[name=' + m[1] + '_max_' + (m[2] === 'recit' ? 'r' : m[2] === 'exam' ? 'e' : m[2]) + ']').value;
        n = (n * 37 + 11) % 101; i.value = +top ? Math.round(top * (55 + n % 46) / 100) : ''; }); }""")
    with t.expect_navigation():
        t.locator('button[name=action][value=draft]').click()
    with t.expect_popup() as p:
        t.evaluate("document.querySelector('[data-after=print]').click()")
    page = p.value
    page.wait_for_load_state()
    assert 'print_class_record' in page.url and page.evaluate('window.printed') is True
    assert page.locator('aside, input').count() == 0 and page.locator('tbody tr').count() == 46          # 45 students and IRREGULAR
    import subprocess
    for size, w_, h_ in (('A4', '297mm', '210mm'), ('Long', '13in', '8.5in')):
        page.emulate_media(media='print')
        out = page.pdf(width=w_, height=h_, print_background=True, path=os.path.join(SHOTS, 'j_class_record_%s.pdf' % size) if SHOTS else None)
        assert out[:4] == b'%PDF'
        page.set_viewport_size({'width': 1060 if size == 'A4' else 1200, 'height': 800})
        assert page.evaluate("document.querySelector('table').scrollWidth <= document.body.clientWidth + 1"), size      # nothing is cut off at the right


def test_default_button_on_the_formula_page(server, pages, dbx, c):
    a = pages(DESKTOP, faculty=c['admin']['username'])
    alpine(a)
    a.goto(server + '/faculty/grading-formula')
    assert a.input_value('[name=base_quiz]') == '40' and a.input_value('[name=rounding]') == 'half_up'
    a.fill('[name=base_quiz]', '50')
    a.fill('[name=prelim_quiz]', '30')
    a.locator('#scale [data-del]').first.click()
    a.click('#presetBtn')
    a.wait_for_function("!document.getElementById('saveBtn').disabled")
    assert a.input_value('[name=base_quiz]') == '40' and a.input_value('[name=prelim_quiz]') == '20' and a.locator('#scale tbody tr').count() == 10
    a.wait_for_function("document.getElementById('example').textContent.startsWith('Prelim 88')")
    look(a, 'j_formula')
