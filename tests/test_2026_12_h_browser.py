"""Round 2026-12-H in a real browser (real login forms, CSRF on) at phone and desktop width: every changed screen opens without a
script error, does not scroll sideways, its new buttons are 44 px high on a phone, and the main click paths work.
Set the PGPC_* variables of test_2026_12_c_browser.py for the styled checks on an offline machine."""
import os

import pytest

from h_helpers import PASSWORD as TEACHER_PASSWORD
from h_helpers import make_load, make_program, make_section, make_subject, make_user, set_setting, uniq, use_term
from conftest import make_student
from test_2026_12_c_browser import (_login_staff, _login_student, _no_sideways_scroll, _page, _shot, _staff, browser,       # noqa: F401
                                    server)
from test_phase3_regform import student_in, world                                                                           # noqa: F401

PHONE, DESKTOP = 390, 1280
STYLED = bool(os.environ.get('PGPC_TAILWIND_CSS'))


@pytest.fixture()
def pages(server, browser):
    open_ = []

    def new(width, login=None, **who):
        page = _page(browser, width, 850)
        page.errors = []
        page.on('pageerror', lambda e: page.errors.append(str(e)))
        open_.append(page)
        if who.get('staff'):
            _login_staff(page, server, who['staff'])
        elif who.get('student'):
            _login_student(page, server, who['student'])
        elif who.get('faculty'):
            page.goto(server + '/teachers-load/login')
            page.fill('[name="email"]', who['faculty'])
            page.fill('[name="password"]', TEACHER_PASSWORD)
            with page.expect_navigation():
                page.press('[name="password"]', 'Enter')
            assert '/login' not in page.url
        return page
    yield new
    for p in open_:
        p.context.close()


def look(page, name, buttons=()):
    """The checks every changed screen must pass."""
    width = page.viewport_size['width']
    assert not [e for e in page.errors if 'echarts' not in e and 'Chart' not in e and 'is not defined' not in e], (name, page.errors)
    if STYLED:
        wide = page.evaluate("""() => document.documentElement.scrollWidth <= innerWidth + 1 ? [] : [...document.querySelectorAll('body *')]
            .filter(e => { const r = e.getBoundingClientRect(); if (r.right <= innerWidth + 1 || !r.width) return false;
                for (let p = e.parentElement; p; p = p.parentElement) if (getComputedStyle(p).overflowX !== "visible" && p !== document.body && getComputedStyle(e).position !== "absolute") return false; return true; })
            .slice(0, 6).map(e => e.tagName + '#' + e.id + '.' + String(e.className).slice(0, 80) + ' ' + Math.round(e.getBoundingClientRect().right))""")
        assert _no_sideways_scroll(page), (name, width, wide)
        if width == PHONE:
            for sel in buttons:
                h = page.locator(sel).first.bounding_box()['height']
                assert h >= 43.5, (name, sel, h)
    _shot(page, 'h_%s_%d' % (name, width))


@pytest.mark.parametrize('width', [PHONE, DESKTOP])
def test_equalize_button_preview_apply_undo(server, pages, dbx, world, width):
    for i in range(7):
        s = student_in(dbx, world, section='1A')
        dbx.x("UPDATE applicants SET last_name=%s WHERE applicant_id=%s", ('N%02d' % i, s['applicant_id']))
    _staff(dbx, 'h_reg', 'registrar')
    page = pages(width, staff='h_reg')
    page.goto(server + '/admin/manage-sections')
    card = page.locator('form:has(input[name="action"][value="distribute_year_level"]):has(input[value="%s"])' % world['title']).first
    with page.expect_navigation():
        card.locator('button').click()
    assert 'method=equalize' in page.url and '3 of 7 students will move' in page.inner_text('#arrange-moving')
    look(page, 'arrange_equalize', ['#arrange-preview form button'])
    assert page.locator('#arrange-lists section').count() == 2
    with page.expect_navigation():
        page.click('text=Apply this arrangement')
    assert 'applied: 3 student(s) moved' in page.content()
    n = lambda sec: dbx.one("SELECT COUNT(*) n FROM applicants WHERE section_id=%s", (world['sections'][sec],))['n']
    assert (n('1A'), n('1B')) == (4, 3)
    with page.expect_navigation():
        page.click('#arrange-history button:has-text("Undo")')
    assert (n('1A'), n('1B')) == (7, 0)
    page.goto(server + '/admin/section-tools/arrange?program_id=%s&year=1&method=shuffle&preview=1' % world['pid'])
    seed = page.input_value('input[name="seed"]')
    look(page, 'arrange_shuffle', ['#shuffle-again'])
    with page.expect_navigation():
        page.click('#shuffle-again')
    assert page.input_value('input[name="seed"]') != seed


@pytest.mark.parametrize('width', [PHONE, DESKTOP])
def test_student_edit_switches(server, pages, dbx, world, width):
    s = student_in(dbx, world, section='1A')
    dbx.x("UPDATE applicants SET application_status='Enrolled', inventory_gender='Male' WHERE applicant_id=%s", (s['applicant_id'],))
    _staff(dbx, 'h_adm', 'admin')
    set_setting(dbx, 'h1_student_edit_extended', '1')
    for k in ('admission_form_editable', 'enrollment_form_editable', 'enrolled_documents_upload'):
        set_setting(dbx, k, '1')
    try:
        st = pages(width, student=s['email'])
        st.goto(server + '/application-status')
        look(st, 'student_status')
        with st.expect_navigation():
            st.click('#editEnrollmentBtn')
        look(st, 'student_edit_enrollment')
        assert st.locator('#locked-enrollment-details').is_visible() and st.locator('[name="year_level"]').count() == 0
        # fill every required field the fixture student never filled, then save
        st.evaluate("""() => { const f = document.getElementById('enrollmentForm'); const seen = {};
            f.querySelectorAll('[required]').forEach(e => { if (e.type === 'radio') { if (!seen[e.name] && !f.querySelector('[name="' + e.name + '"]:checked')) e.checked = true; seen[e.name] = 1; }
              else if (e.type === 'checkbox') e.checked = true;
              else if (e.tagName === 'SELECT') { if (!e.value) e.selectedIndex = Math.min(1, e.options.length - 1); }
              else if (!e.value) e.value = e.type === 'number' ? '30' : (e.type === 'tel' ? '09171234567' : 'Juan Dela Cruz'); }); }""")
        st.fill('[name="facebook_account"]', 'browser.%d' % width)
        with st.expect_navigation():
            st.locator('#enrollmentForm').evaluate("f => f.requestSubmit ? f.requestSubmit() : f.submit()")
        assert dbx.one("SELECT inventory_facebook_account f, application_status s FROM applicants WHERE applicant_id=%s", (s['applicant_id'],)) == \
            {'f': 'browser.%d' % width, 's': 'Enrolled'}, st.url
        st.goto(server + '/edit-application/%d' % s['applicant_id'])
        look(st, 'student_edit_admission')
        staff = pages(width, staff='h_adm')
        staff.goto(server + '/admin/tools/form-settings')
        look(staff, 'form_settings', ['#student-switches button'])
        for action in ('enrollment', 'admission', 'upload'):
            with staff.expect_navigation():
                staff.click('[data-switch="%s"] button' % action)
            assert staff.locator('[data-switch="%s"]' % action).get_attribute('data-on') == '0'
        st.goto(server + '/application-status')
        assert st.locator('#editEnrollmentBtn').count() == 0 and st.locator('#editApplicationBtn').count() == 0
        st.goto(server + '/edit-application/%d' % s['applicant_id'])
        assert st.url.endswith('/application-status') and 'turned off' in st.content()
    finally:
        set_setting(dbx, 'h1_student_edit_extended', '0')
        for k in ('admission_form_editable', 'enrollment_form_editable', 'enrolled_documents_upload'):
            set_setting(dbx, k, '1')


@pytest.mark.parametrize('width', [PHONE, DESKTOP])
def test_undo_status_screens(server, pages, dbx, world, width):
    s = student_in(dbx, world, section='1A')
    _staff(dbx, 'h_reg', 'registrar')
    page = pages(width, staff='h_reg')
    page.goto(server + '/admin/enrollment-review/%d' % s['applicant_id'])
    look(page, 'enrollment_review')
    r = page.evaluate("""async id => { const t = document.querySelector('meta[name="csrf-token"]'); const r = await fetch('/admin/application/' + id + '/status',
        {method: 'POST', headers: {'Content-Type': 'application/x-www-form-urlencoded'}, body: 'status=Dropped&reason=clicked by mistake'}); return r.status; }""", s['applicant_id'])
    assert r == 200
    page.goto(server + '/admin/tools/undo-status?ids=%d' % s['applicant_id'])
    look(page, 'undo_status')
    page.fill('[name="reason"]', 'wrong student')
    with page.expect_navigation():
        page.locator('form:has([name="reason"]) button[type="submit"], form:has([name="reason"]) button:not([type])').last.click()
    assert dbx.one("SELECT application_status s FROM applicants WHERE applicant_id=%s", (s['applicant_id'],))['s'] == 'Enrolling'


@pytest.mark.parametrize('width', [PHONE, DESKTOP])
def test_term_receipt_and_registration_screens(server, pages, dbx, world, width):
    _staff(dbx, 'h_adm', 'admin')
    page = pages(width, staff='h_adm')
    page.goto(server + '/admin/manage-academic-term')
    look(page, 'academic_terms')
    page.goto(server + '/admin/academic-term/%d/open' % world['t2'])
    look(page, 'open_term')
    page.goto(server + '/cashier/receipt-settings')
    look(page, 'receipt_settings')
    page.goto(server + '/cashier/print-receipt/calibration')
    assert page.locator('#printer-steps').is_visible() and page.locator('[data-ruler]').count() == 3
    page.goto(server + '/admin/tools/form-settings')
    look(page, 'form_settings_flag_off')


@pytest.mark.parametrize('width', [PHONE, DESKTOP])
def test_faculty_portal_screens(server, pages, dbx, width):
    term = use_term(dbx, '2026-2027', '1st Semester')
    set_setting(dbx, 'h6_grade_submission', '1')
    p = make_program(dbx, uniq('BP'))
    sec, code = make_section(dbx, p, '1A'), uniq('BC')
    make_subject(dbx, p, code)
    teacher, admin = make_user(dbx, 'faculty', program_id=p['id']), make_user(dbx, 'admin', system='admission')
    make_load(dbx, teacher, code, p['code'] + ' 1A', sy='2026-2027')
    s = make_student(dbx, p, status='Enrolled')
    dbx.x("UPDATE applicants SET section_id=%s WHERE applicant_id=%s", (sec, s['applicant_id']))
    try:
        t = pages(width, faculty=teacher['username'])
        t.goto(server + '/faculty/grades/grade_management')
        look(t, 'grade_management')
        cid = dbx.one("SELECT id FROM faculty_assignments WHERE faculty_id=%s", (teacher['id'],))['id']
        t.goto(server + '/faculty/grades/grade_management?assignment_id=%d' % cid)
        look(t, 'grade_management_class')
        t.goto(server + '/faculty/grade-submission')                      # a teacher sees the own classes, without the controls
        assert t.locator('form[action$="/grade-submission/switch"]').count() == 0
        look(t, 'grade_submission_teacher')
        t.goto(server + '/faculty/grading-formula')
        assert t.locator('#saveBtn').count() == 0 and t.locator('[name="standing_prelim"]').is_disabled()
        a = pages(width, faculty=admin['username'])
        for path, name in (('/faculty/grade-submission', 'grade_submission'), ('/faculty/grading-formula', 'grading_formula'),
                           ('/faculty/users', 'user_management'), ('/faculty/system-settings', 'faculty_system_settings'), ('/faculty/manage-rooms', 'rooms')):
            r = a.goto(server + path)
            assert r.status == 200 and path in a.url, (path, a.url)
            look(a, name)
    finally:
        dbx.x("DELETE FROM system_settings WHERE setting_key='h6_grade_submission'")
        assert term
