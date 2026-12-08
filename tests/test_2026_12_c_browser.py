"""2026-12-C browser walk-through (headless Chrome, real login forms, CSRF ON).

Covers the parts a Flask test client cannot see: the Tuition per Unit form and the voucher
button through the CSRF shim, the printed receipt box geometry (CR-6), the admission edit
buttons at phone widths (CR-10), sideways scrolling, and print previews (receipt, Reg Form,
masterlist) saved as PDF/PNG.

Offline machines: the pages load Tailwind / Bootstrap / Remix Icon from CDNs. Set
    PGPC_TAILWIND_CSS=/path/tailwind.built.css   (npx tailwindcss@3.4 over website/templates)
    PGPC_BOOTSTRAP_CSS=/path/bootstrap.min.css   (bootstrap@5.3.0)
    PGPC_REMIXICON_DIR=/path/remixicon/fonts     (optional, icons only)
    PGPC_SCREENSHOT_DIR=/some/dir                (optional: PNG/PDF evidence)
Without them the layout checks still run on the unstyled page (the CR-6/CR-10 rules are
plain CSS inside the templates). Skipped when Playwright or Chrome is missing.
"""

import json
import os
import shutil
import threading
from decimal import Decimal as D

import pytest

from conftest import make_student, _uniq
from test_phase3_regform import world, student_in, create                            # noqa: F401
from test_phase4_finance import A, run, enroll_and_assess                            # noqa: F401

playwright = pytest.importorskip('playwright.sync_api')
CHROME = os.environ.get('CHROME_PATH') or os.environ.get('PGPC_CHROME') or shutil.which('google-chrome') or shutil.which('chromium')
if not CHROME:
    pytest.skip('Chrome not available', allow_module_level=True)

PASSWORD = 'E2e-Passw0rd!'
SHOTS = os.environ.get('PGPC_SCREENSHOT_DIR')
WIDTHS = (360, 390, 430, 768, 1280)


def fin():
    from website.finance import service
    return service


@pytest.fixture(scope='module')
def server(app):
    from werkzeug.serving import make_server
    app.config['WTF_CSRF_ENABLED'] = True
    srv = make_server('127.0.0.1', 0, app, threaded=True)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    yield 'http://127.0.0.1:%d' % srv.server_port
    srv.shutdown()
    app.config['WTF_CSRF_ENABLED'] = False


@pytest.fixture(scope='module')
def browser():
    with playwright.sync_playwright() as p:
        b = p.chromium.launch(executable_path=CHROME, args=['--no-sandbox'])
        yield b
        b.close()


def _offline_assets(route):
    url = route.request.url
    tw, bs, ri = os.environ.get('PGPC_TAILWIND_CSS'), os.environ.get('PGPC_BOOTSTRAP_CSS'), os.environ.get('PGPC_REMIXICON_DIR')
    if 'cdn.tailwindcss.com' in url:
        css = open(tw, encoding='utf-8').read() if tw else ''
        js = ("window.tailwind = {config: {}};(function(){var s=document.createElement('style');s.textContent=%s;"
              "(document.head||document.documentElement).appendChild(s);})();" % json.dumps(css))
        return route.fulfill(status=200, content_type='application/javascript', body=js)
    if bs and 'bootstrap' in url and url.endswith('.css'):
        return route.fulfill(status=200, content_type='text/css', body=open(bs, encoding='utf-8').read())
    if ri and 'remixicon' in url:
        name = url.split('?')[0].rsplit('/', 1)[-1]
        path = os.path.join(ri, name)
        if os.path.exists(path):
            ctype = 'text/css' if name.endswith('.css') else 'font/woff2' if name.endswith('woff2') else 'application/octet-stream'
            return route.fulfill(status=200, content_type=ctype, body=open(path, 'rb').read())
    return route.abort()


def _page(browser, width=1280, height=900):
    ctx = browser.new_context(viewport={'width': width, 'height': height})
    ctx.route(lambda u: not u.startswith('http://127.0.0.1'), _offline_assets)
    page = ctx.new_page()
    page.on('dialog', lambda d: d.accept())
    return page


def _shot(page, name, full=True):
    if SHOTS:
        os.makedirs(SHOTS, exist_ok=True)
        page.screenshot(path=os.path.join(SHOTS, name + '.png'), full_page=full)


def _staff(dbx, username, role):
    from werkzeug.security import generate_password_hash
    dbx.x("DELETE FROM users WHERE username=%s", (username,))
    dbx.x("INSERT INTO users (username, email, password_hash, role, status, full_name, `system`, can_edit) "
          "VALUES (%s, %s, %s, %s, 'active', %s, 'admission', 1)",
          (username, username + '@example.com', generate_password_hash(PASSWORD), role, username.title()))


def _login_staff(page, server, username):
    page.goto(server + '/admin')
    page.fill('input[name="username"]', username)
    page.fill('input[name="password"]', PASSWORD)
    with page.expect_navigation():
        page.click('form[action$="/admin_login"] [type="submit"]')
    assert '/admin_login' not in page.url and '/admin?' not in page.url


def _login_student(page, server, email):
    page.add_init_script("Math.random = function () { return 0; };")      # pins the captcha to AAAAA
    page.goto(server + '/student-login')
    page.fill('#student-login-form input[name="email"]', email)
    page.fill('#student-login-form input[name="password"]', 'Student123!')
    page.fill('#captchaInput', 'AAAAA')
    with page.expect_navigation():
        page.click('#student-login-form [type="submit"]')
    assert '/student-login' not in page.url


def _no_sideways_scroll(page):
    return page.evaluate("() => document.documentElement.scrollWidth <= window.innerWidth + 1")


def _assessed(client_unused, dbx, world, units, app):
    """A Garciano student of the world, enrolled and assessed for t1 with `units` units. Built through
    the services (CSRF is ON for the whole app while the live server runs)."""
    from website.registration import service as regs
    s = student_in(dbx, world, section='1A')

    def build():
        form, _, _ = regs.create_form(s['applicant_id'], world['t1'], A('Reg One', 'registrar'))
        regs.finalize(form.id, A('Reg One', 'registrar'))
        return form.id
    fid = run(app, build)
    dbx.x("UPDATE registration_forms SET total_units=%s WHERE id=%s", (units, fid))
    s['form_id'] = fid
    enroll_and_assess(dbx, s, world['t1'])
    return s


# ----------------------------------------------------------------------------- CR-1 + CR-3
def test_rate_form_and_voucher_button_work_with_csrf(server, browser, app, dbx, world):
    dbx.x("INSERT INTO batch_assessments_log (description, amount, semester, course, year_level, scope) "
          "VALUES ('Miscellaneous Fee', 3200, '1st Semester', %s, '1st Year', 'all')", (world['title'],))
    _staff(dbx, 'c_acct', 'accounting')
    _staff(dbx, 'c_cash', 'cashier')
    page = _page(browser)
    _login_staff(page, server, 'c_acct')
    page.goto(server + '/accounting/enrollment-finance/tuition-per-unit')
    page.select_option('#residency', 'resident')
    page.fill('#rate_per_unit', '300')
    page.select_option('#program_id', world['pid'])
    with page.expect_navigation():
        page.click('#tuition-rate-form button:has-text("Save rate")')
    assert 'security token is missing' not in page.content()
    rate = dbx.one("SELECT rate_per_unit, created_by FROM tuition_unit_rates WHERE program_id=%s AND is_active=1", (world['pid'],))
    assert rate and rate['rate_per_unit'] == D('300.00')
    _shot(page, 'cr1_tuition_per_unit')
    s = _assessed(None, dbx, world, 21, app)
    last = _uniq('Voucher')                           # a name of its own: the list shows 10 rows per page
    dbx.x("UPDATE applicants SET last_name=%s WHERE applicant_id=%s", (last, s['applicant_id']))
    page.context.close()

    page = _page(browser)
    _login_staff(page, server, 'c_cash')
    page.goto(server + '/return-voucher?school_year=2026-2027&semester=1st+Semester&query=' + last)
    row = page.locator('form[action*="/submit-voucher/%d"]' % s['applicant_id'])
    assert page.locator('td[data-voucher-amount="6300.00"]').count() >= 1
    for w in (1280, 768, 390):            # the button is fully visible without scrolling the table sideways
        page.set_viewport_size({'width': w, 'height': 900})
        fits = page.evaluate("""() => { const t = document.querySelector('table'); return t.scrollWidth <= t.parentElement.clientWidth + 1; }""")
        assert fits or w < 640, w
        assert _no_sideways_scroll(page), w
    page.set_viewport_size({'width': 1280, 'height': 900})
    _shot(page, 'cr3_voucher_page')
    with page.expect_navigation():
        row.locator('button').click()                                  # confirm() is accepted
    assert 'security token is missing' not in page.content()
    v = dbx.one("SELECT amount_paid FROM payments WHERE student_id=%s AND payment_method='Voucher'", (s['applicant_id'],))
    assert v and v['amount_paid'] == D('6300.00')
    sm = run(app, lambda: fin().summary(s['student_user_id'], world['t1']))
    assert sm['remaining'] == D('3200.00')
    page.context.close()


# ----------------------------------------------------------------------------- CR-6
def test_down_payment_receipt_prints_without_overlap(server, browser, app, dbx, world):
    from conftest import login_as
    s = student_in(dbx, world, section='1A')
    pid, _ = run(app, lambda: fin().record_down_payment(A('c_cash', 'cashier'), s['applicant_id'], world['t1'], '1000',
                                                         fin().today_ph().strftime('%Y-%m-%d'), 'Cash',
                                                         receipt_number='OR-' + _uniq('p'), token=fin().new_submission_token()))
    _staff(dbx, 'c_cash2', 'cashier')
    page = _page(browser, 900, 1000)
    _login_staff(page, server, 'c_cash2')
    page.goto(server + '/cashier/print-receipt/%d?layout=movable' % pid)
    page.emulate_media(media='print')
    geo = page.evaluate("""() => {
        const r = id => document.getElementById(id).getBoundingClientRect();
        const desc = document.getElementById('rcpt-desc');
        const amount = [...document.querySelectorAll('.data-field')].find(e => /1,000\\.00/.test(e.textContent) && e !== desc);
        const a = amount.getBoundingClientRect(), d = r('rcpt-desc'), paper = document.querySelector('.receipt-paper').getBoundingClientRect();
        const overlap = !(d.right <= a.left || a.right <= d.left || d.bottom <= a.top || a.bottom <= d.top);
        return {overlap, descRight: d.right, amountLeft: a.left, paperRight: paper.right,
                clipped: desc.scrollWidth > desc.clientWidth + 1, text: desc.textContent.trim()};
    }""")
    assert geo['text'] == 'Enrollment DP – AY 2026-27 1st Sem'
    assert not geo['overlap'] and geo['descRight'] <= geo['paperRight'] and not geo['clipped'], geo
    if SHOTS:
        os.makedirs(SHOTS, exist_ok=True)
        page.pdf(path=os.path.join(SHOTS, 'cr6_dp_receipt_preprinted_4.5x8.5in.pdf'), width='4.5in', height='8.5in',
                 print_background=True)
        _shot(page, 'cr6_dp_receipt_preprinted', full=False)
    # the full receipt on A4 and Letter: every value stays in its cell
    page.emulate_media(media='screen')
    page.goto(server + '/accounting/enrollment-finance/receipts/%d' % pid)
    for fmt in ('A4', 'Letter'):
        page.emulate_media(media='print')
        wide = page.evaluate("() => [...document.querySelectorAll('#official-receipt td')].some(td => td.scrollWidth > td.clientWidth + 1)")
        assert not wide, fmt
        if SHOTS:
            page.pdf(path=os.path.join(SHOTS, 'cr6_dp_receipt_full_%s.pdf' % fmt), format=fmt, print_background=True)
    page.context.close()


# ----------------------------------------------------------------------------- CR-10
def test_edit_application_buttons_at_phone_widths(server, browser, dbx, world):
    s = make_student(dbx, {'title': world['title']}, status='Pending')
    for w in WIDTHS:
        page = _page(browser, w, 800)
        _login_student(page, server, s['email'])
        page.goto(server + '/edit-application/%d' % s['applicant_id'])
        for step, nxt in (('step1', '#nextToStep2'), ('step2', '#nextToStep3'), ('step3', None)):
            if step != 'step1':
                page.evaluate("""(s) => { ['step1','step2','step3'].forEach(id => document.getElementById(id).classList.add('hidden'));
                                         document.getElementById(s).classList.remove('hidden'); }""", step)
            boxes = page.evaluate("""(s) => [...document.querySelectorAll('#' + s + ' .appedit-actions > .appedit-btn')]
                .map(b => { const r = b.getBoundingClientRect(); return {l: r.left, r: r.right, t: r.top, b: r.bottom, h: r.height}; })""", step)
            assert boxes, (w, step)
            for b in boxes:
                assert b['h'] >= 44 - 0.5 and b['l'] >= -0.5 and b['r'] <= w + 0.5, (w, step, b)
            for i in range(len(boxes)):
                for j in range(i + 1, len(boxes)):
                    a, c = boxes[i], boxes[j]
                    assert a['r'] <= c['l'] + 0.5 or c['r'] <= a['l'] + 0.5 or a['b'] <= c['t'] + 0.5 or c['b'] <= a['t'] + 0.5, (w, step)
            assert _no_sideways_scroll(page), (w, step)
            if w in (360, 768) and step == 'step3':
                page.locator('#' + step + ' .appedit-actions').scroll_into_view_if_needed()
                _shot(page, 'cr10_edit_application_%s_%dpx' % (step, w), full=False)
        page.context.close()


# ----------------------------------------------------------------------------- responsive + print previews
def test_key_pages_do_not_scroll_sideways(server, browser, app, dbx, world):
    from website import timeutil
    s = _assessed(None, dbx, world, 12, app)
    new = make_student(dbx, {'title': world['title']}, status='Passed')
    _staff(dbx, 'c_cash3', 'cashier')
    _staff(dbx, 'c_acct3', 'accounting')
    results = {}
    for w in (360, 768, 1280):
        page = _page(browser, w, 900)
        _login_student(page, server, s['email'])
        for name, url in (('statement', '/my-statement'), ('clearance', '/student/clearance')):
            page.goto(server + url)
            results[(name, w)] = _no_sideways_scroll(page)
            if w == 360:
                _shot(page, 'resp_%s_%dpx' % (name, w))
        page.context.close()
        page = _page(browser, w, 900)
        _login_student(page, server, new['email'])
        page.goto(server + '/enrollment-form/%d' % new['applicant_id'])
        results[('enrollment_form', w)] = _no_sideways_scroll(page)
        page.context.close()
        page = _page(browser, w, 900)
        _login_staff(page, server, 'c_cash3')
        page.goto(server + '/cashier/payment/%d' % s['applicant_id'])
        results[('cashier_payment', w)] = _no_sideways_scroll(page)
        page.context.close()
        page = _page(browser, w, 900)
        _login_staff(page, server, 'c_acct3')
        page.goto(server + '/admin/enrollment-checkin/approvals?approval_status=')
        results[('approvals', w)] = _no_sideways_scroll(page)
        page.context.close()
    bad = [k for k, ok in results.items() if not ok]
    assert not bad, bad


def test_print_previews_reg_form_and_masterlist(server, browser, app, dbx, world):
    from conftest import login_as
    s = _assessed(None, dbx, world, 12, app)
    dbx.x("UPDATE registration_forms SET classification='Irregular' WHERE id=%s", (s['form_id'],))
    _staff(dbx, 'c_reg', 'registrar')
    page = _page(browser, 1100, 1400)
    _login_staff(page, server, 'c_reg')
    page.goto(server + '/admin/registration/forms/%d/print' % s['form_id'])
    page.emulate_media(media='print')
    stamp = page.evaluate("""() => { const e = document.getElementById('regform-irregular'); if (!e) return null;
        const r = e.getBoundingClientRect(), p = e.parentElement.getBoundingClientRect();
        return {inside: r.left >= p.left - 0.5 && r.right <= p.right + 0.5, text: e.textContent}; }""")
    assert stamp and stamp['text'] == 'IRREGULAR' and stamp['inside']
    if SHOTS:
        page.pdf(path=os.path.join(SHOTS, 'cr8_regform_irregular_8.5x13in.pdf'), width='8.5in', height='13in', print_background=True)
        _shot(page, 'cr8_regform_irregular', full=False)
    dbx.x("UPDATE applicants SET application_status='Enrolled' WHERE applicant_id=%s", (s['applicant_id'],))
    page.emulate_media(media='screen')
    page.goto(server + '/admin/sections/%d/masterlist' % world['sections']['1A'])
    page.emulate_media(media='print')
    fits = page.evaluate("() => { const t = document.querySelector('table'); return t.scrollWidth <= t.parentElement.clientWidth + 1; }")
    assert fits and 'Control No.' not in page.content()
    if SHOTS:
        page.pdf(path=os.path.join(SHOTS, 'cr9_masterlist_A4.pdf'), format='A4', print_background=True)
    page.context.close()
