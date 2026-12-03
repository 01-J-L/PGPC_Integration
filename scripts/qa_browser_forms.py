"""QA (round 2026-12-D): browser checks of the student-form behaviour - no database needed.

F5 floating labels, F6 live password match, F7 search-as-you-type, F9 PSGC dropdowns (incl. NCR and an old
typed address), F1 Form Settings on the page; at 360, 768 and 1366 px in Chromium.

    pip install playwright && python -m playwright install chromium     # once (test machine only)
    python scripts/qa_browser_forms.py

It renders the real templates with sample data (no MySQL), serves them with the real static files on
http://localhost:5099 and drives Chromium. Exit code 0 = every check passed. Not used by the app.
"""
import json
import os
import sys
import tempfile
import threading
import time
import datetime as dt

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TMP = tempfile.mkdtemp(prefix='pgpc_qa_')
os.environ['DB_PORT'] = '1'                     # never touch a real database
os.environ.setdefault('DB_NAME', 'pgpc_qa_nodb')

# ---- render the pages ------------------------------------------------------------
sys.path.insert(0, ROOT)
os.environ.setdefault('DB_PORT', '1'); os.environ.setdefault('FLASK_SECRET_KEY', 'x')
from website import create_app
from website import schema_guard, form_settings
schema_guard.table_exists = lambda n: False
form_settings.form_editable = lambda k: True
app = create_app()
app.config.update(TESTING=True, SERVER_NAME='localhost')
from flask import render_template, session
OUT = os.path.join(TMP, 'pages')
os.makedirs(OUT, exist_ok=True)
APP = {'applicant_id': 7, 'student_user_id': 3, 'first_name': 'Ana', 'last_name': 'Cruz', 'middle_name': '',
       'program_choice': 'BS Computer Science', 'application_status': 'Passed', 'date_of_birth': dt.date(2005, 1, 2),
       'place_of_birth': 'Lipa', 'sex': 'Female', 'civil_status': 'Single', 'religion': 'RC', 'citizenship': 'Filipino',
       'mobile_number': '09170000000', 'email_address': 'a@b.co', 'permanent_address_street_barangay': 'Purok 2, Castillo',
       'permanent_address_city_municipality': 'Padre Garcia', 'permanent_address_province': 'Batangas',
       'permanent_address_postal_code': '4224', 'guardian_name': 'M', 'guardian_occupation': 'x', 'guardian_company_address': 'y',
       'guardian_contact_number': '09170000001', 'senior_high_school': 'S', 'senior_high_school_address': 'A',
       'senior_high_school_track_strand': 'STEM', 'senior_high_school_year_from': '2021', 'senior_high_school_year_to': '2023',
       'enrollment_year_level': '1st Year', 'enrollment_semester': '1st Semester', 'academic_year': '2026-2027'}
pages = {}
with app.test_request_context('/'):
    session.update(student_id=3)
    g = {'global_content': {'enable_account_creation': 'true', 'admission_open_new': 'true', 'admission_open_old': 'true'}, 'current_year': 2026}
    def r(name, tpl, **kw):
        try:
            html = render_template(tpl, **g, **kw)
        except Exception as e:
            print('FAIL', tpl, repr(e)); return
        html = html.replace('https://cdn.tailwindcss.com/3.4.1', '/nocdn.js')
        open(os.path.join(OUT, name), 'w').write(html); print('ok', name, len(html))
    from website import psgc
    r('new_student.html', 'new_student.html', programs=[{'title': 'BS Computer Science'}], student_type='new',
      today_date_for_form='2026-12-03', active_term={'year_name': '2026-2027', 'semester': '1st Semester'})
    r('edit_application.html', 'edit_application.html', application=APP, programs=[{'title': 'BS Computer Science'}],
      program_locked=False, form_locked=False, psgc_pre=psgc.preselect(APP), student_logged_in=True)
    r('create_account.html', 'create_account.html')
    r('change_password.html', 'change_password.html', application=APP)
    r('reset_password_form.html', 'reset_password_form.html', token='t')
    # F1 variant: religion hidden, place_of_birth optional, photo required, family section (non-core) hidden
    from website import form_settings as fs
    def fake_rows(form_key):
        if form_key == 'admission':
            return {'religion': {'is_visible': 0, 'is_required': 1, 'is_editable': 1},
                    'place_of_birth': {'is_visible': 1, 'is_required': 0, 'is_editable': 1},
                    'section:family': {'is_visible': 0, 'is_required': 0, 'is_editable': 1}}
        if form_key == 'uploads':
            return {'photo': {'is_visible': 1, 'is_required': 1, 'is_editable': 1},
                    'birth_certificate_file_input': {'is_visible': 0, 'is_required': 1, 'is_editable': 1}}
        return {}
    fs._rows = fake_rows
    r('new_student_fs.html', 'new_student.html', programs=[{'title': 'BS Computer Science'}], student_type='new',
      today_date_for_form='2026-12-03', active_term={'year_name': '2026-2027', 'semester': '1st Semester'})

# ---- serve them ------------------------------------------------------------------
from flask import Flask, send_from_directory, request
srv = Flask(__name__, static_folder=os.path.join(ROOT, 'website', 'static'), static_url_path='/static')
@srv.route('/nocdn.js')
def nocdn(): return 'window.tailwind = {config: {}};', 200, {'Content-Type': 'application/javascript'}
@srv.route('/p/<name>')
def page(name): return send_from_directory(os.path.join(TMP, 'pages'), name)
CALLS = []
@srv.route('/search')
def search():
    CALLS.append(request.query_string.decode())
    q = request.args.get('q', ''); st = request.args.get('status', '')
    rows = [n for n in ['Cruz, Ana', 'Dela Cruz, Juan', 'Santos, Maria'] if q.lower() in n.lower()]
    time.sleep(0.15)
    return ('<html><body><form method="GET" data-auto-search><input type="search" name="q" value="%s">'
            '<select name="status"><option value="">All</option><option value="x"%s>X</option></select><button>Go</button></form>'
            '<div data-auto-search-results><ul id="res">%s</ul><p id="calls">%d</p></div>'
            '<script src="/static/js/auto_search.js"></script></body></html>'
            % (q, ' selected' if st == 'x' else '', ''.join('<li>%s</li>' % r for r in rows), len(CALLS)))
@srv.route('/calls')
def calls(): return '\n'.join(CALLS)

threading.Thread(target=lambda: srv.run(port=5099, use_reloader=False), daemon=True).start()
time.sleep(1.5)

# ---- browser checks --------------------------------------------------------------
from playwright.sync_api import sync_playwright  # noqa: E402
B = 'http://localhost:5099'
results = []
def check(cid, desc, ok, detail=''):
    results.append((cid, desc, 'PASS' if ok else 'FAIL', detail)); print(('PASS' if ok else 'FAIL'), cid, desc, detail)

with sync_playwright() as p:
    br = p.chromium.launch()
    for width in (360, 768, 1366):
        pg = br.new_page(viewport={'width': width, 'height': 900})
        errors = []
        pg.on('pageerror', lambda e: errors.append(str(e)))
        # ---------- F6 password match (create account) ----------
        pg.goto(B + '/p/create_account.html'); pg.wait_for_timeout(400)
        pg.fill('#password', 'Secret123'); pg.fill('#confirm-password', 'Secret12')
        m = pg.inner_text('.pw-match-msg')
        check('F6-1@%d' % width, 'mismatch shown while typing', 'do not match' in m, m)
        pg.type('#confirm-password', '3'); m = pg.inner_text('.pw-match-msg')
        check('F6-2@%d' % width, 'match shown after last keystroke', m.endswith('Passwords match'), m)
        pg.fill('#password', 'Secret1234'); m = pg.inner_text('.pw-match-msg')
        check('F6-3@%d' % width, 'editing FIRST password after confirm re-checks', 'do not match' in m, m)
        pg.fill('#confirm-password', 'Secret12'); pg.wait_for_timeout(600)      # the page animates borders
        bc = pg.eval_on_selector('#confirm-password', 'e => getComputedStyle(e).borderColor')
        check('F6-4@%d' % width, 'red border on mismatch', bc in ('rgb(185, 28, 28)',), bc)
        blocked = pg.evaluate("""() => { const f = document.getElementById('create-account-form');
            const ev = new Event('submit', {cancelable: true}); f.dispatchEvent(ev); return ev.defaultPrevented; }""")
        check('F6-5@%d' % width, 'submit blocked while different', blocked)
        # floating label on account page
        cls = pg.eval_on_selector('#password', 'e => e.parentElement.className')
        check('F5-1@%d' % width, 'password field wrapped in .fl-field', 'fl-field' in cls, cls)
        lab = pg.eval_on_selector('label[for="email-address"]', 'e => [e.className, getComputedStyle(e).position]')
        check('F5-2@%d' % width, 'sr-only label became visible floating label', 'fl-label' in lab[0] and 'sr-only' not in lab[0] and lab[1] == 'absolute', str(lab))
        # ---------- F6 on reset / change pages ----------
        for page_name, a, b in (('reset_password_form.html', '#password', '#confirm-password'),
                                ('change_password.html', 'input[name=new_password]', 'input[name=confirm_new_password]')):
            pg.goto(B + '/p/' + page_name); pg.wait_for_timeout(300)
            pg.fill(a, 'abcdefgh'); pg.fill(b, 'abcdefgX')
            check('F6-6 %s@%d' % (page_name, width), 'mismatch message', 'do not match' in pg.inner_text('.pw-match-msg'))
            rule = pg.inner_text('.pw-rule-msg') if pg.query_selector('.pw-rule-msg') else '(page rule)'
            check('F6-7 %s@%d' % (page_name, width), 'live length rule present', '8 characters' in rule or rule == '(page rule)', rule)
        # ---------- F9 PSGC cascade + F5 on admission ----------
        pg.goto(B + '/p/new_student.html'); pg.wait_for_timeout(800)
        n_reg = pg.eval_on_selector('#adm-addr-region', 'e => e.options.length')
        check('F9-1@%d' % width, 'regions loaded from bundled JSON', n_reg == 18, n_reg)
        pg.select_option('#adm-addr-region', '04'); pg.wait_for_timeout(300)
        pg.select_option('#adm-addr-province', '0410'); pg.wait_for_timeout(500)
        pg.select_option('#adm-addr-city', '041020'); pg.wait_for_timeout(200)
        nb = pg.eval_on_selector('#adm-addr-barangay', 'e => e.options.length - 1')
        check('F9-2@%d' % width, 'Padre Garcia barangays listed', nb == 18, nb)
        pg.select_option('#adm-addr-region', '13'); pg.wait_for_timeout(600)
        prov = pg.eval_on_selector('#adm-addr-province', 'e => e.options[e.selectedIndex].text')
        ncity = pg.eval_on_selector('#adm-addr-city', 'e => e.options.length - 1')
        check('F9-3@%d' % width, 'NCR: Metro Manila chosen automatically, cities listed', prov == 'Metro Manila' and ncity == 17, '%s %d' % (prov, ncity))
        act = pg.eval_on_selector('#adm-addr-region', 'e => e.closest(".fl-field") && e.closest(".fl-field").classList.contains("fl-active")')
        check('F5-3@%d' % width, 'select label raised (has a value)', bool(act))
        # type into a text field -> label raised and not overlapping
        sel = 'input[name="religion"]'
        pg.fill(sel, 'Roman Catholic'); pg.wait_for_timeout(350)       # label transition is .15 s
        geo = pg.evaluate("""(s) => { const i = document.querySelector(s); const l = i.parentElement.querySelector('.fl-label');
            if (!l) return null; const a = i.getBoundingClientRect(), b = l.getBoundingClientRect();
            return {labelTop: b.top, inputTop: a.top, labelBottom: b.bottom, textTop: a.top + 6}; }""", sel)
        ok = geo is not None and geo['labelTop'] < geo['inputTop'] + 2
        check('F5-4@%d' % width, 'typed field: label floated onto the border, not over the text', ok, json.dumps(geo))
        # value set by a script (autosave restore) -> raised
        pg.evaluate("""() => { const i = document.querySelector('input[name=citizenship]'); i.value = 'Filipino';
            i.dispatchEvent(new Event('input', {bubbles: true})); }""")
        raised = pg.eval_on_selector('input[name=citizenship]', 'e => e.closest(".fl-field").classList.contains("fl-active") || e.matches(":not(:placeholder-shown)")')
        check('F5-5@%d' % width, 'restored draft value raises the label', bool(raised))
        # every label linked to its control
        unlinked = pg.evaluate("""() => Array.from(document.querySelectorAll('#admissionForm .fl-label')).filter(l => !l.htmlFor || !document.getElementById(l.htmlFor)).length""")
        check('F5-6@%d' % width, 'every floating label has <label for> pointing to its control', unlinked == 0, unlinked)
        names = pg.evaluate("""() => Array.from(document.querySelectorAll('#admissionForm [name]')).map(e => e.name).filter(n => n).length""")
        check('F5-7@%d' % width, 'input names unchanged', names > 40, names)
        # ---------- F9 edit page: old typed address matched & preselected ----------
        pg.goto(B + '/p/edit_application.html'); pg.wait_for_timeout(1200)
        vals = pg.evaluate("""() => ['region','province','city','barangay'].map(k => document.querySelector('#edit-addr-' + k).value)""")
        check('F9-4@%d' % width, 'old "Purok 2, Castillo, Padre Garcia, Batangas" preselected', vals[:3] == ['04', '0410', '041020'] and vals[3] != '', str(vals))
        st = pg.eval_on_selector('#edit-addr-street', 'e => e.value')
        check('F9-5@%d' % width, 'street part kept', st == 'Purok 2', st)
        check('JS-%d' % width, 'no JavaScript errors', not errors, '; '.join(errors)[:300])
        pg.close()

    # ---------- F7 auto search ----------
    pg = br.new_page(); errs = []
    pg.on('pageerror', lambda e: errs.append(str(e)))
    pg.goto(B + '/search'); pg.wait_for_timeout(200)
    before = pg.inner_text('#calls')
    pg.type('input[name=q]', 'c', delay=50); pg.wait_for_timeout(500)
    check('F7-1', 'one character does not search', pg.inner_text('#calls') == before, before + ' -> ' + pg.inner_text('#calls'))
    pg.type('input[name=q]', 'ruz', delay=40); pg.wait_for_timeout(700)
    items = pg.eval_on_selector_all('#res li', 'els => els.map(e => e.textContent)')
    check('F7-2', 'typing filters without a click', items == ['Cruz, Ana', 'Dela Cruz, Juan'], str(items))
    check('F7-3', 'URL keeps the search (back/refresh)', 'q=cruz' in pg.url, pg.url)
    pg.select_option('select[name=status]', 'x'); pg.wait_for_timeout(500)
    check('F7-4', 'other filters kept with the search', 'q=cruz' in pg.url and 'status=x' in pg.url, pg.url)
    pg.fill('input[name=q]', ''); pg.wait_for_timeout(700)
    items = pg.eval_on_selector_all('#res li', 'els => els.map(e => e.textContent)')
    check('F7-5', 'clearing the box restores the full list', len(items) == 3, str(items))
    # rapid typing: earlier requests are aborted, only the last result is shown
    pg.fill('input[name=q]', ''); pg.wait_for_timeout(600)
    n0 = int(pg.inner_text('#calls'))
    pg.type('input[name=q]', 'santos', delay=20); pg.wait_for_timeout(900)
    n1 = int(pg.inner_text('#calls'))
    items = pg.eval_on_selector_all('#res li', 'els => els.map(e => e.textContent)')
    check('F7-7', 'debounce: one request for a burst of keystrokes', n1 - n0 == 1 and items == ['Santos, Maria'], '%d request(s) %s' % (n1 - n0, items))
    check('F7-6', 'no console errors', not errs, str(errs))

    # ---------- F1 Form Settings applied on the page (religion hidden, place of birth optional, ...) ----------
    pg = br.new_page()
    pg.goto(B + '/p/new_student_fs.html'); pg.wait_for_timeout(600)
    q = pg.evaluate
    check('F1-1', 'hidden field: hidden, disabled, not required',
          q("() => { const e=document.querySelector('[name=religion]'); return e.disabled && !e.required && !!e.closest('[hidden]'); }"))
    check('F1-2', 'other fields untouched', q("() => { const e=document.querySelector('[name=citizenship]'); return !e.disabled && e.required; }"))
    check('F1-3', 'optional field: not required, red * hidden',
          q("() => { const e=document.querySelector('[name=place_of_birth]'); const st=[...e.closest('div').parentElement.querySelectorAll('span')].filter(s=>s.textContent.trim()=='*'); return !e.required && st.every(s=>s.style.display=='none'); }"))
    check('F1-4', 'hidden section hides its fields', q("() => { const e=document.querySelector('[name=guardian_name]'); return e.disabled && !e.required; }"))
    check('F1-5', 'upload switched to required', q("() => document.querySelector('[name=photo]').required"))
    check('F1-6', 'hidden upload not required', q("() => { const e=document.querySelector('[name=birth_certificate_file_input]'); return e.disabled && !e.required; }"))
    check('F1-7', 'core field cannot be hidden', q("() => document.querySelector('[name=last_name]').required"))
    br.close()
fails = [r for r in results if r[2] == 'FAIL']
print('\nTOTAL %d, FAIL %d' % (len(results), len(fails)))
sys.exit(1 if fails else 0)
