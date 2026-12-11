"""Round 2026-12-I in a real browser (real sign-in, CSRF on): the changed screens at phone and desktop width, light and dark.
Set the PGPC_* variables of test_2026_12_c_browser.py for the styled checks on an offline machine; PGPC_ALPINE_JS = alpine's cdn.min.js."""
import io
import os

import pytest
from openpyxl import load_workbook
from werkzeug.security import generate_password_hash

from conftest import make_student
from h_helpers import make_load, make_program, make_section, make_subject, make_user, set_setting, uniq, use_term
from i_helpers import finalized_form
from test_2026_12_c_browser import _shot, _staff, browser, server                        # noqa: F401
from test_2026_12_h_browser import DESKTOP, PHONE, look, pages                            # noqa: F401


def alpine(page):
    """The faculty menu needs Alpine. Offline without it, the menu's backdrop would cover the page on a phone."""
    path = os.environ.get('PGPC_ALPINE_JS')
    page.add_init_script("""document.addEventListener('DOMContentLoaded', () => { if (!window.Alpine) document.querySelectorAll('[x-show="isSidebarOpen"]')
        .forEach(e => e.style.display = 'none'); });""" if not path else '')
    if path:
        page.context.route('**/alpinejs**', lambda r: r.fulfill(status=200, content_type='application/javascript', body=open(path, encoding='utf-8').read()))


def dark(page, name):
    """The same screen in dark mode; text must stay readable on its own background."""
    page.evaluate("document.documentElement.classList.add('dark')")
    page.wait_for_timeout(250)
    look(page, name + '_dark')
    page.evaluate("document.documentElement.classList.remove('dark')")


@pytest.fixture()
def w(dbx):
    use_term(dbx, '2026-2027', '1st Semester')
    x = {'program': make_program(dbx, uniq('BP')), 'admin': make_user(dbx, 'admin', system='admission')}
    x['section'], x['code'] = make_section(dbx, x['program'], '1A'), uniq('BC')
    make_subject(dbx, x['program'], x['code'])
    x['teacher'] = make_user(dbx, 'faculty', program_id=x['program']['id'], name=uniq('Teacher Browser '))
    make_load(dbx, x['teacher'], x['code'], x['program']['code'] + ' 1A', sy='2026-2027')
    x['students'] = []
    for i, last in enumerate(('Alba', 'Bautista', 'Cruz')):
        s = make_student(dbx, x['program'], status='Enrolled')
        dbx.x("UPDATE applicants SET section_id=%s, last_name=%s, old_student_id=%s WHERE applicant_id=%s", (x['section'], last, uniq('BID'), s['applicant_id']))
        x['students'].append(s)
    away = make_section(dbx, x['program'], '1B')
    s = make_student(dbx, x['program'], status='Enrolled')
    dbx.x("UPDATE applicants SET section_id=%s, last_name='Abad', old_student_id=%s WHERE applicant_id=%s", (away, uniq('BID'), s['applicant_id']))
    finalized_form(dbx, s, use_term(dbx), x['program'], away, [(x['code'], x['section'])])
    x['guest'] = s
    yield x
    dbx.x("DELETE FROM grading_formula_overrides")
    dbx.x("DELETE FROM system_settings WHERE setting_key IN ('notify_faculty_on_assignment', 'grade_import_policy')")


@pytest.mark.parametrize('width', [PHONE, DESKTOP])
def test_registered_account_edit(server, pages, dbx, width):
    email = uniq('browser') + '@example.com'
    i = dbx.x("INSERT INTO student_users (email, password, is_verified) VALUES (%s,%s,0)", (email, generate_password_hash('x')))
    _staff(dbx, 'i_reg', 'registrar')
    page = pages(width, staff='i_reg')
    page.goto(server + '/admin/registered-accounts?q=' + email)
    look(page, 'i_accounts')
    page.click('[data-edit-account="%d"]' % i)
    assert page.input_value('#editAccountForm [name=email]') == email and page.locator('#editAccountForm [name=old_student_id]').is_disabled()
    page.select_option('#editAccountForm [name=student_type]', 'old')
    page.fill('#editAccountForm [name=old_student_id]', 'P2088%05d' % i)
    page.select_option('#editAccountForm [name=is_verified]', '1')
    look(page, 'i_accounts_edit')
    with page.expect_navigation():
        page.click('#editAccountForm button[type=submit]')
    assert 'q=' + email in page.url.replace('%40', '@') and 'Account saved' in page.content()
    r = dbx.one("SELECT * FROM student_users WHERE id=%s", (i,))
    assert (r['student_type'], r['old_student_id'], r['is_verified']) == ('old', 'P2088%05d' % i, 1)
    page.click('[data-edit-account="%d"]' % i)
    page.keyboard.press('Escape')
    assert not page.locator('#editAccount').is_visible()


@pytest.mark.parametrize('width', [PHONE, DESKTOP])
def test_grade_sheet_columns_label_excel(server, pages, dbx, w, width):
    t = pages(width, faculty=w['teacher']['username'])
    alpine(t)
    t.goto(server + '/faculty/grades/grade_management')
    cid = dbx.one("SELECT id FROM faculty_assignments WHERE faculty_id=%s", (w['teacher']['id'],))['id']
    url = server + '/faculty/grades/grade_management?assignment_id=%d' % cid
    t.goto(url)
    order = [x.strip() for x in t.locator('tbody .sticky-col, tbody [data-irregular-label] span').all_inner_texts()]
    assert order == ['Alba, Juan', 'Bautista, Juan', 'Cruz, Juan', 'IRREGULAR', 'Abad, Juan']
    assert not t.locator('th.col-q4').first.is_visible()
    t.click('text=+ Quiz')
    t.fill('[name=p_max_q4]', '20')
    t.fill('[name=p_q4_%d]' % w['guest']['applicant_id'], '18')
    t.fill('[name=p_exam_%d]' % w['students'][0]['applicant_id'], '77')
    with t.expect_navigation():
        t.locator('button[name=action][value=draft]').click()
    t.goto(url)
    assert t.locator('th.col-q4').first.is_visible() and not t.locator('th.col-q5').first.is_visible()      # a used column is shown again
    assert t.input_value('[name=p_q4_%d]' % w['guest']['applicant_id']) == '18'
    look(t, 'i_grade_sheet')
    dark(t, 'i_grade_sheet')
    with t.expect_download() as d:
        t.evaluate("location.href = document.querySelector('a[href*=\"/export/\"]').href")
    path = d.value.path()
    wb = load_workbook(io.BytesIO(open(path, 'rb').read()))
    ws = wb['Grades']
    assert [ws.cell(row=r, column=2).value for r in range(9, 15)] == ['PERFECT:'] + order
    # change a calculated cell and send the file back through the real dialog
    ws['T10'] = 99
    out = io.BytesIO()
    wb.save(out)
    t.goto(url)
    t.evaluate('openImportModal()')
    t.set_input_files('#importGradesFile', {'name': 'changed.xlsx', 'mimeType': 'application/octet-stream', 'buffer': out.getvalue()})
    with t.expect_navigation():
        t.click('#importGradesForm button[type=submit]')
    assert 'was manipulated' in t.content() and 'T10 (PG)' in t.content()
    look(t, 'i_manipulated')


@pytest.mark.parametrize('width', [PHONE, DESKTOP])
def test_settings_term_panel_and_switches(server, pages, dbx, w, width):
    a = pages(width, faculty=w['admin']['username'])
    alpine(a)
    a.goto(server + '/faculty/system-settings')
    assert a.locator('#term-readonly').is_visible() and a.locator('[name=new_year]').count() == 0
    look(a, 'i_settings', ['#notify-assignment button', '#import-policy button'])
    dark(a, 'i_settings')
    with a.expect_navigation():
        a.click('#notify-assignment button:has-text("Turn ON")')
    assert a.get_attribute('#notify-assignment', 'data-mode') == 'on'
    with a.expect_navigation():
        a.click('#notify-assignment button:has-text("Turn OFF")')
    assert a.get_attribute('#notify-assignment', 'data-mode') == 'off'
    with a.expect_navigation():
        a.click('#import-policy button')
    assert 'warn and import the scores' in a.inner_text('#import-policy')


@pytest.mark.parametrize('width', [PHONE, DESKTOP])
def test_formula_of_one_teacher(server, pages, dbx, w, width):
    a = pages(width, faculty=w['admin']['username'])
    alpine(a)
    a.goto(server + '/faculty/grading-formula')
    with a.expect_navigation():
        a.select_option('#who select[name=faculty_id]', str(w['teacher']['id']))
    assert 'the general formula is used' in a.inner_text('#formula-scope')
    a.fill('[name=prelim_quiz]', '40')
    a.wait_for_function("document.getElementById('saveBtn').disabled")                     # 120 %: cannot be saved
    a.fill('[name=prelim_exam]', '30')
    a.wait_for_function("!document.getElementById('saveBtn').disabled && document.getElementById('example').textContent.includes('Prelim')")
    a.click('#impactBtn')
    a.wait_for_function("document.getElementById('impact').textContent.includes('draft class')")
    a.locator('#formulaForm [name=reason]').fill('approved by the council')
    a.check('#formulaForm [name=confirm]')
    look(a, 'i_formula_teacher')
    with a.expect_navigation():
        a.click('#saveBtn')
    assert 'own formula, set by the Administrator' in a.inner_text('#formula-scope') and a.locator('#with-own').is_visible()
    look(a, 'i_formula_own', ['#removeOwn button'])
    dark(a, 'i_formula_own')
    a.fill('#removeOwn [name=reason]', 'no longer needed')
    with a.expect_navigation():
        a.click('#removeOwn button')
    assert 'the general formula is used' in a.inner_text('#formula-scope')


@pytest.mark.parametrize('width', [PHONE, DESKTOP])
def test_admin_corrects_a_grade(server, pages, dbx, w, width):
    t = pages(width, faculty=w['teacher']['username'])
    alpine(t)
    t.goto(server + '/faculty/grades/grade_management')
    cid = dbx.one("SELECT id FROM faculty_assignments WHERE faculty_id=%s", (w['teacher']['id'],))['id']
    t.goto(server + '/faculty/grades/grade_management?assignment_id=%d' % cid)
    t.fill('[name=p_exam_%d]' % w['students'][0]['applicant_id'], '77')
    with t.expect_navigation():
        t.locator('button[name=action][value=draft]').click()
    a = pages(width, faculty=w['admin']['username'])
    alpine(a)
    a.goto(server + '/faculty/grading-admin/student/%d/grades' % w['students'][0]['applicant_id'])
    look(a, 'i_student_records', ['#records a'])
    with a.expect_navigation():
        a.click('#records a:has-text("Edit")')
    assert not a.locator('#classTick').is_visible()
    a.fill('[name=p_exam]', '87')
    a.fill('[name=p_max_q1]', '15')
    assert a.locator('#classTick').is_visible()
    a.fill('[name=reason]', 'The teacher typed 77 instead of 87')
    a.check('[name=confirm_class]')
    look(a, 'i_edit_grade', ['#editGrade button'])
    dark(a, 'i_edit_grade')
    with a.expect_navigation():
        a.click('text=Save the correction')
    assert 'Prelim Exam: 77 → 87' in a.inner_text('#edit-history')
    look(a, 'i_edit_history')


@pytest.mark.parametrize('width', [PHONE, DESKTOP])
def test_my_schedule_has_three_semesters(server, pages, dbx, w, width):
    make_load(dbx, w['teacher'], w['code'], w['program']['code'] + ' 1A', sy='2026-2027', semester=3, day='Friday')
    t = pages(width)
    alpine(t)
    t.goto(server + '/teachers-load/login')
    t.fill('[name=email]', w['teacher']['username'])
    t.fill('[name=password]', 'Teacher123!')
    with t.expect_navigation():
        t.press('[name=password]', 'Enter')
    t.goto(server + '/faculty/my-schedule')
    if os.environ.get('PGPC_ALPINE_JS'):
        t.click('nav[aria-label=Tabs] button:has-text("Summer")')
        t.locator('text=Print Summer').wait_for()                       # Alpine changes the page a moment after the click
        t.locator('div[x-show="activeTab === 3"]').wait_for()
        t.locator('div[x-show="activeTab === 1"]').wait_for(state='hidden')
    look(t, 'i_my_schedule')
    for path, name in (('/faculty/my-analytics', 'i_my_analytics'), ('/faculty/notifications', 'i_notifications')):
        t.goto(server + path)
        look(t, name)
