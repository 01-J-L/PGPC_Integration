"""CR-9: the receipt prints on the paper size from the settings; calibration print; long values stay in their box."""
import os
import re
import shutil

import pytest

from conftest import login_as
from h_helpers import flashes, set_setting

playwright = pytest.importorskip('playwright.sync_api')
pdfplumber = pytest.importorskip('pdfplumber')
CHROME = os.environ.get('CHROME_PATH') or os.environ.get('PGPC_CHROME') or shutil.which('google-chrome') or shutil.which('chromium')
MM = 25.4 / 72
KEYS = {'w': 'receipt_paper_width_mm', 'h': 'receipt_paper_height_mm', 'x': 'receipt_offset_x_mm', 'y': 'receipt_offset_y_mm'}
DEFAULT = {'w': '96.5', 'h': '218.7', 'x': '0', 'y': '0'}


@pytest.fixture(scope='module')
def browser():
    with playwright.sync_playwright() as p:
        b = p.chromium.launch(**({'executable_path': CHROME} if CHROME else {}), args=['--no-sandbox'])
        yield b
        b.close()


@pytest.fixture()
def paper(dbx):
    def set_(**kw):
        for k, v in kw.items():
            set_setting(dbx, KEYS[k], v)
    set_(**DEFAULT)
    yield set_
    set_(**DEFAULT)


def pdf(browser, html, path):
    page = browser.new_page()
    page.set_content(html)
    page.wait_for_timeout(50)
    page.pdf(path=str(path), prefer_css_page_size=True, print_background=True)
    page.close()
    return pdfplumber.open(str(path))


def get(client, url):
    r = client.get(url)
    assert r.status_code == 200, url
    return r.get_data(as_text=True)


def text_positions(doc):
    return {w['text']: (round(w['x0'] * MM, 1), round(w['top'] * MM, 1)) for w in doc.pages[0].extract_words()}


@pytest.mark.parametrize('w,h', [('96.5', '218.7'), ('101.6', '203.2'), ('114.3', '215.9'), ('210', '297')])
def test_pdf_has_the_paper_size_one_page_and_text_that_never_moves(client, browser, paper, tmp_path, w, h):
    login_as(client, 'cashier')
    reference = text_positions(pdf(browser, get(client, '/cashier/print-receipt/test'), tmp_path / 'a.pdf'))
    paper(w=w, h=h)
    for url in ('/cashier/print-receipt/test', '/cashier/print-receipt/calibration'):
        html = get(client, url)
        assert '@page { size: %smm %smm; margin: 0; }' % (w, h) in html
        doc = pdf(browser, html, tmp_path / 'b.pdf')
        assert len(doc.pages) == 1
        assert abs(doc.pages[0].width * MM - float(w)) < 0.3 and abs(doc.pages[0].height * MM - float(h)) < 0.3
    moved = text_positions(pdf(browser, get(client, '/cashier/print-receipt/test'), tmp_path / 'c.pdf'))
    assert moved == reference and 'LEYESA' in moved


def test_offset_moves_the_text_and_not_the_rulers(client, browser, paper, tmp_path):
    login_as(client, 'cashier')
    html = get(client, '/cashier/print-receipt/test')
    a = text_positions(pdf(browser, html, tmp_path / 'a.pdf'))
    rulers = re.findall(r'data-ruler="(\w)"[^>]*style="([^"]+)"', get(client, '/cashier/print-receipt/calibration'))
    paper(x='3', y='-2.5')
    b = text_positions(pdf(browser, get(client, '/cashier/print-receipt/test'), tmp_path / 'b.pdf'))
    assert abs(b['LEYESA'][0] - a['LEYESA'][0] - 3) < 0.15 and abs(b['LEYESA'][1] - a['LEYESA'][1] + 2.5) < 0.15
    assert re.findall(r'data-ruler="(\w)"[^>]*style="([^"]+)"', get(client, '/cashier/print-receipt/calibration')) == rulers


@pytest.mark.parametrize('w', ['96.5', '110'])
def test_rulers_measure_100_mm_in_the_pdf(client, browser, paper, tmp_path, w):
    """A paper narrower than 105 mm cannot hold a 100 mm line: the horizontal ruler is then two 50 mm lines (0-50, 50-100)."""
    paper(w=w)
    login_as(client, 'accounting')
    html = get(client, '/cashier/print-receipt/calibration')
    page = pdf(browser, html, tmp_path / 'c.pdf').pages[0]
    segs = [(l['x0'] * MM, l['top'] * MM, l['x1'] * MM, l['bottom'] * MM) for l in page.lines + page.curves]
    hor = [s[2] - s[0] for s in segs if s[2] - s[0] > 40 and abs(s[3] - s[1]) < 0.3]
    ver = [s[3] - s[1] for s in segs if s[3] - s[1] > 90 and abs(s[2] - s[0]) < 0.3]
    assert len(ver) == 1 and abs(ver[0] - 100) < 0.2, segs[:5]
    assert len(hor) == (2 if w == '96.5' else 1) and abs(sum(hor) - 100) < 0.3, hor
    text = page.extract_text()
    assert '100' in text
    from website.finance import receipt_cath as rc
    frames = [(round(r['width']), round(r['height'])) for r in page.rects]                       # a box around every field
    for f in rc.layout():
        assert 'data-field="%s"' % f['key'] in html and any(abs(a - f['width']) <= 2 and abs(b - f['height']) <= 2 for a, b in frames), f['key']


LONG = {'payor': 'DELOS SANTOS-PEÑARANDA MARIA CONCEPCION JOSEFINA GUADALUPE IÑ.', 'amount': '1,234,567.89', 'total': '1,234,567.89',
        'words': 'Seven Hundred Seventy Seven Thousand Seven Hundred Seventy Seven & 77/100 Pesos Only', 'nature': 'CERTIFICATE OF TRANSFER AND GOOD MORAL C'}


def boxes(browser, html):
    page = browser.new_page()
    page.set_content(html)
    page.wait_for_timeout(80)
    page.emulate_media(media='print')
    out = page.evaluate("""() => Object.fromEntries([...document.querySelectorAll('.f')].map(b => {
        const s = b.querySelector(':scope > span').getBoundingClientRect(), r = b.getBoundingClientRect();
        return [b.dataset.field, {box: [r.left, r.top, r.width, r.height].map(x => Math.round(x * 100) / 100), size: parseFloat(b.style.fontSize),
                inside: s.left >= r.left - 0.6 && s.right <= r.right + 0.6 && s.top >= r.top - 0.6 && s.bottom <= r.bottom + 0.6, text: b.textContent.trim()}];
    }))""")
    page.close()
    return out


def test_long_values_shrink_inside_their_box_and_move_nothing(app, client, browser, paper):
    from website.finance import receipt_cath as rc
    with app.test_request_context('/'):
        from website.auth import _render_cath_receipt
        st = rc.load_settings()
        sample = rc.sample_values(st)
        normal, long_ = [boxes(browser, _render_cath_receipt(v, st, test_print=False)) for v in (sample, dict(sample, **LONG))]
    sizes = {key: size for key, _, size, *_ in rc.FIELDS}
    assert {k: v['size'] for k, v in normal.items()} == sizes                 # what fits keeps the workbook's size
    for k in normal:
        assert long_[k]['box'] == normal[k]['box'], k                          # no other field moves
        if k in LONG:
            assert long_[k]['inside'] and long_[k]['size'] >= 5 and LONG[k].split()[-1] in long_[k]['text'], (k, long_[k])
        else:
            assert long_[k]['size'] == normal[k]['size']
    assert long_['payor']['size'] >= 8
    # two lines of words at full size
    assert long_['words']['size'] == 10


def test_missing_century_gothic_is_reported(client, browser, paper):
    login_as(client, 'cashier')
    page = browser.new_page()
    page.set_content(get(client, '/cashier/print-receipt/calibration'))
    ok = page.evaluate("document.documentElement.dataset.centuryGothic")
    assert page.locator('#font-warning').is_visible() is (ok == 'no')
    page.emulate_media(media='print')
    assert not page.locator('#font-warning').is_visible() and not page.locator('#printer-steps').is_visible()
    page.close()


def test_settings_are_checked_and_audited(client, dbx, paper):
    login_as(client, 'cashier', name='Cash One')
    html = get(client, '/cashier/receipt-settings')
    assert 'value="96.5"' in html and 'value="218.7"' in html and 'id="calibration-link"' in html and 'Margins None' in html
    base = {'receipt_offset_x_mm': '0', 'receipt_offset_y_mm': '0', 'receipt_date_format': 'mm/dd/yy'}
    for bad in ('0', 'abc', '5000', ''):
        client.post('/cashier/receipt-settings', data=dict(base, receipt_paper_width_mm=bad, receipt_paper_height_mm='215.9'))
        assert 'paper width must be' in flashes(client)
    v = lambda: {r['setting_key']: r['setting_value'] for r in dbx.q("SELECT * FROM system_settings WHERE setting_key LIKE 'receipt_paper%%'")}
    assert v() == {'receipt_paper_width_mm': '96.5', 'receipt_paper_height_mm': '218.7'}
    client.post('/cashier/receipt-settings', data=dict(base, receipt_paper_width_mm='101.6', receipt_paper_height_mm='215.9'))
    assert 'saved' in flashes(client) and v() == {'receipt_paper_width_mm': '101.6', 'receipt_paper_height_mm': '215.9'}
    paper(w='80')
    assert 'data-paper-warning' in get(client, '/cashier/receipt-settings')
    for role in ('registrar', 'osa'):
        login_as(client, role)
        assert client.get('/cashier/print-receipt/calibration').status_code == 302
        client.post('/cashier/receipt-settings', data=dict(base, receipt_paper_width_mm='200', receipt_paper_height_mm='200'))
        assert v()['receipt_paper_width_mm'] == '80'


def test_flag_off_prints_the_old_fixed_page(client, dbx, paper):
    paper(w='120', h='150')
    set_setting(dbx, 'h9_receipt_paper', '0')
    try:
        login_as(client, 'cashier')
        assert '@page { size: 3.8in 8.611in; margin: 0; }' in get(client, '/cashier/print-receipt/test')
        assert 'receipt_paper_width_mm' not in get(client, '/cashier/receipt-settings')
        assert client.get('/cashier/print-receipt/calibration').location.endswith('/print-receipt/test')
    finally:
        set_setting(dbx, 'h9_receipt_paper', '1')
