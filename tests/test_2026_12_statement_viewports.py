"""2026-12 (scenario I): /my-statement at real phone, tablet and desktop widths.

Renders the student's statement (real data from MySQL, real route) in headless Chromium
at 320, 375, 390, 430, 768, 1024 and 1280 px and checks, in the browser:
  * no horizontal page scrolling;
  * in every summary row the amount neither overlaps nor is clipped by its label;
  * phones get payment cards (table hidden), wider screens the table; every payment's
    date, O.R. number, method, status and amount are visible;
  * the receipt links / buttons are at least 44 px tall on phones.

Skipped when Playwright or a Chromium/Chrome browser is not available.
  PGPC_CHROME=/path/to/chrome           use that browser instead of Playwright's own
  PGPC_TAILWIND_CSS=/path/to/built.css  inline a pre-built Tailwind CSS instead of the CDN
                                        (offline machines; same Tailwind 3.4.16 classes)
  PGPC_BOOTSTRAP_CSS=/path/to/bootstrap.min.css   with PGPC_TAILWIND_CSS: base.html's Bootstrap 5.3
  PGPC_SCREENSHOT_DIR=/some/dir         save a screenshot per width
"""
import os
import re

import pytest

from conftest import login_as, login_student, _uniq
from test_2026_12_tuition_breakdown import rules, full_fees, enrolled, charge_id, fin, CASH  # noqa: F401 (fixtures)
from test_phase3_regform import world, student_in, create  # noqa: F401
from test_phase4_finance import A, run, pay, reset_policy, enroll_and_assess  # noqa: F401

sync_api = pytest.importorskip('playwright.sync_api')

WIDTHS = (320, 375, 390, 430, 768, 1024, 1280)

CHECK_JS = r"""
() => {
  const vw = window.innerWidth, out = {problems: [], vw};
  const doc = document.documentElement;
  if (doc.scrollWidth > vw + 1) out.problems.push('page scrolls sideways: ' + doc.scrollWidth + ' > ' + vw);
  const main = document.querySelector('main');
  if (main && main.scrollWidth > main.clientWidth + 1) out.problems.push('main overflows: ' + main.scrollWidth + ' > ' + main.clientWidth);
  const visible = el => { const r = el.getBoundingClientRect(); const s = getComputedStyle(el);
                          return r.width > 0 && r.height > 0 && s.display !== 'none' && s.visibility !== 'hidden'; };
  const rows = [...document.querySelectorAll('.soa-row')];
  out.rows = rows.length;
  for (const row of rows) {
    const dt = row.querySelector('dt'), dd = row.querySelector('dd');
    const a = dt.getBoundingClientRect(), b = dd.getBoundingClientRect(), r = row.getBoundingClientRect();
    const overlapX = a.right > b.left + 0.5 && a.left < b.right - 0.5, overlapY = a.bottom > b.top + 0.5 && a.top < b.bottom - 0.5;
    if (overlapX && overlapY) out.problems.push('label overlaps amount: ' + dt.textContent.trim());
    if (dd.scrollWidth > dd.clientWidth + 1 || b.right > r.right + 0.5 || b.left < r.left - 0.5)
      out.problems.push('amount clipped: ' + dd.textContent.trim());
    if (b.right > vw) out.problems.push('amount off screen: ' + dd.textContent.trim());
    if (!row.matches('[data-soa="previous-term"], [data-soa="payment-line"]')) {     // main labels: whole words only
      const node = dt.firstChild, text = node ? node.textContent : '';
      let i = 0;
      for (const word of text.split(' ')) {
        const k = text.indexOf(word, i); i = k + word.length;
        if (!word.trim()) continue;
        const range = document.createRange(); range.setStart(node, k); range.setEnd(node, k + word.length);
        const tops = new Set([...range.getClientRects()].map(r => Math.round(r.top)));
        if (tops.size > 1) out.problems.push('label word split across lines: ' + word);
      }
    }
  }
  for (const h of document.querySelectorAll('.soa-hero-amount')) {
    const lh = parseFloat(getComputedStyle(h).lineHeight) || 40;
    if (h.getBoundingClientRect().height > lh * 1.5 || h.scrollWidth > h.clientWidth + 1 || h.getBoundingClientRect().right > vw)
      out.problems.push('remaining balance amount wraps or is clipped: ' + h.textContent.trim());
  }
  const cards = document.querySelector('#payments-cards'), table = document.querySelector('#payments-table-wrap');
  out.cards = visible(cards); out.table = visible(table);
  if (out.cards) {
    for (const li of cards.querySelectorAll('li')) {
      const r = li.getBoundingClientRect();
      if (r.right > vw + 0.5) out.problems.push('payment card off screen');
      for (const el of li.querySelectorAll('dd, p, a')) {
        const e = el.getBoundingClientRect();
        if (e.width && (e.right > r.right + 0.5 || el.scrollWidth > el.clientWidth + 1)) out.problems.push('card text clipped: ' + el.textContent.trim().slice(0, 40));
      }
      const desc = li.querySelector('p'), amt = li.querySelector('p.shrink-0');
      if (desc && amt && desc !== amt) {
        const a = desc.getBoundingClientRect(), b = amt.getBoundingClientRect();
        if (a.right > b.left + 0.5 && a.top < b.bottom && a.bottom > b.top) out.problems.push('card description overlaps amount');
      }
      for (const link of li.querySelectorAll('a')) if (link.getBoundingClientRect().height < 43.5) out.problems.push('receipt link < 44px');
    }
  }
  if (out.table) {
    for (const td of table.querySelectorAll('td.tabular-nums')) if (td.scrollWidth > td.clientWidth + 1) out.problems.push('table amount clipped');
  }
  out.text = document.body.innerText;
  return out;
}
"""


def _chrome():
    path = os.environ.get('PGPC_CHROME')
    if path:
        return path if os.path.exists(path) else None
    return ''          # Playwright's own browser


@pytest.fixture(scope='module')
def browser():
    exe = _chrome()
    if exe is None:
        pytest.skip('PGPC_CHROME does not exist')
    p = sync_api.sync_playwright().start()
    try:
        b = p.chromium.launch(executable_path=exe or None, args=['--no-sandbox'])
    except Exception as e:                                   # no browser installed
        # 2026-12-C: stop Playwright before skipping - a started-but-never-stopped instance leaves
        # its asyncio loop running and every later sync Playwright test errors out
        p.stop()
        pytest.skip('no Chromium for Playwright: %s' % e)
    yield b
    b.close()
    p.stop()


def _offline(route):
    """Offline machines: base.html's Bootstrap CSS (it styles dl/dt/dd too, so it matters for
    the layout) from PGPC_BOOTSTRAP_CSS; icon and web fonts are skipped (no layout effect)."""
    url = route.request.url
    local = os.environ.get('PGPC_BOOTSTRAP_CSS')
    if local and 'bootstrap' in url and url.endswith('.css'):
        return route.fulfill(status=200, content_type='text/css', body=open(local, encoding='utf-8').read())
    return route.abort()


def _page_html(client, s):
    login_student(client, s['student_user_id'])
    html = client.get('/my-statement').get_data(as_text=True)
    css = os.environ.get('PGPC_TAILWIND_CSS')
    if css:
        style = '<style>%s</style>' % open(css, encoding='utf-8').read()
        html = re.sub(r'<script src="https://cdn\.tailwindcss\.com[^"]*"></script>', lambda _m: style, html)
    return html


def test_I_statement_is_readable_at_every_width(app, client, dbx, world, rules, browser):
    # long fee names and many payments: the hard case for a phone
    rules('Tuition Fee', 15000)
    rules('Registration Fee', 500)
    rules('Maintenance & Energy and Information Technology Development Fee', 1000)
    rules('Laboratory Fee', 500)
    s = enrolled(client, dbx, world)
    t = charge_id(dbx, s, 'Tuition Fee')
    tag = _uniq('V')[-6:].upper()
    pids = [pay(app, s, t, amt, receipt='OR-%s-%d' % (tag, i), method=m)[0]
            for i, (amt, m) in enumerate((('5000', 'Bank Transfer'), ('3000', 'GCash'), ('2000', 'Cash'), ('1250.75', 'Check')))]
    run(app, lambda: fin().reverse_payment(A(*CASH), pids[-1], 'cheque bounced'))
    html = _page_html(client, s)
    _check_all_widths(browser, html, 'my-statement', (
        'TUITION', 'OTHER CHARGES', 'TOTAL ASSESSMENT', 'TOTAL PAYMENTS', 'REMAINING BALANCE',
        '₱15,000.00', '₱2,000.00', '₱17,000.00', '₱10,000.00', '₱7,000.00',
        'OR-%s-0' % tag, 'OR-%s-3' % tag, 'Bank Transfer', 'GCash', 'Reversed'))


def test_I_six_figure_amounts_still_fit_a_320px_phone(app, client, dbx, world, rules, browser):
    rules('Tuition Fee', '148765.43')
    rules('Miscellaneous Fee', '12500.00')
    s = student_in(dbx, world, section='1A')
    run(app, lambda: fin().record_down_payment(A(*CASH), s['applicant_id'], world['t1'], '3000', '2026-06-01', 'Cash',
                                               None, _uniq('ORDP')[:30], fin().new_submission_token()))
    login_as(client, 'registrar', name='Reg One')
    fid = create(client, s, world['t1'])
    client.post('/admin/registration/forms/%d/finalize' % fid)
    enroll_and_assess(dbx, s, world['t1'])          # the down payment goes onto the Tuition Fee, once
    _check_all_widths(browser, _page_html(client, s), 'my-statement-large', (
        '₱148,765.43', '₱12,500.00', '₱161,265.43', '₱3,000.00', '₱158,265.43', 'Enrollment Down Payment'))


def _check_all_widths(browser, html, tag, needed_texts):
    shots = os.environ.get('PGPC_SCREENSHOT_DIR')
    if shots:
        os.makedirs(shots, exist_ok=True)
        with open(os.path.join(shots, '%s.html' % tag), 'w', encoding='utf-8') as fh:
            fh.write(html)
    for w in WIDTHS:
        page = browser.new_page(viewport={'width': w, 'height': 900})
        if os.environ.get('PGPC_TAILWIND_CSS'):
            page.route(re.compile(r'^https?://'), _offline)
        page.set_content(html, wait_until='domcontentloaded')
        page.wait_for_timeout(400)
        r = page.evaluate(CHECK_JS)
        if shots:                                         # unroll the h-screen scroller for a full-length shot
            page.evaluate("() => { document.querySelectorAll('.h-screen, main').forEach(e => { e.style.height = 'auto'; "
                          "e.style.overflow = 'visible'; }); }")
            page.screenshot(path=os.path.join(shots, '%s-%dpx.png' % (tag, w)), full_page=True)
        page.close()
        assert r['rows'] >= 5, (w, r)
        assert not r['problems'], (w, r['problems'])
        assert r['cards'] == (w < 640) and r['table'] == (w >= 640), (w, r['cards'], r['table'])
        for needed in needed_texts:
            assert needed.lower() in r['text'].lower(), (w, needed)
