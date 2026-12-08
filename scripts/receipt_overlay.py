"""CR-4 acceptance helper (read-only, no database): compare the HTML receipt with the Excel receipt.

    1. In Excel: open PGPC_RECEIPT_WRITER.xlsm, sheet cath, type the same sample data the
       "Test print" button uses (LEYESA ALTHEA JADE, MISC FEE, 1000, NICKY JANE A. SOLIS) and
       File > Export > PDF (Print area, 100% scale, no "fit to page")      -> excel.pdf
    2. In Chrome: Cashier > Receipt settings > Test print > Print > Save as PDF,
       Margins: None, Scale: Default (100%)                                  -> html.pdf
    3. python scripts/receipt_overlay.py excel.pdf html.pdf overlay.png

Prints, for every field, how far the HTML text is from the Excel text (mm, x and baseline of the first
word, measured from the page's top-left corner) and writes an overlay picture (Excel red, HTML
blue). Acceptance: every field within +-1 mm. Needs pdfplumber, and pdf2image + poppler for the
picture (requirements-dev.txt).
"""
import sys

FIELDS = [('Place', 'PADRE'), ('Date', None), ('Payor', 'LEYESA'), ('Nature', 'MISC'), ('Amount', '1,000.00'),
          ('Words', 'One'), ('Payment type', 'CASH'), ('Issued by', 'ISSUED'), ('Officer', 'NICKY'),
          ('Treasurer', 'RONNIE'), ('Title', 'MUNICIPAL')]
MM = 25.4 / 72


def _words(path):
    import pdfplumber
    page = pdfplumber.open(path).pages[0]
    out = {}
    for w in page.extract_words(return_chars=True):
        # 2026-12-H: the BASELINE of the first letter. The top of a word depends on the font's own box in the PDF, and Excel
        # and Chrome describe the same font differently.
        w['base'] = float(page.height) - w['chars'][0]['matrix'][5]
        out.setdefault(w['text'], []).append(w)
    return out


def _date_word(words):
    for text, ws in words.items():
        if len(text) >= 8 and text[2:3] == '/' and text[5:6] == '/':
            return ws[0]
    return None


def compare(excel_pdf, html_pdf):
    a, b = _words(excel_pdf), _words(html_pdf)
    rows, worst = [], 0.0
    for label, key in FIELDS:
        wa = _date_word(a) if key is None else (a.get(key) or [None])[0]
        wb = _date_word(b) if key is None else (b.get(key) or [None])[0]
        if wa is None or wb is None:
            rows.append((label, None, None, 'missing in ' + ('Excel' if wa is None else 'HTML')))
            continue
        dx, dy = (wb['x0'] - wa['x0']) * MM, (wb['base'] - wa['base']) * MM
        worst = max(worst, abs(dx), abs(dy))
        rows.append((label, dx, dy, 'OK' if abs(dx) <= 1 and abs(dy) <= 1 else 'OUT OF TOLERANCE'))
    return rows, worst


def overlay(excel_pdf, html_pdf, png, dpi=150):
    from pdf2image import convert_from_path
    from PIL import Image, ImageChops, ImageOps
    ea = convert_from_path(excel_pdf, dpi=dpi, first_page=1, last_page=1)[0].convert('L')
    hb = convert_from_path(html_pdf, dpi=dpi, first_page=1, last_page=1)[0].convert('L')
    w, h = max(ea.width, hb.width), max(ea.height, hb.height)
    canvas_a, canvas_b = Image.new('L', (w, h), 255), Image.new('L', (w, h), 255)
    canvas_a.paste(ea, (0, 0)); canvas_b.paste(hb, (0, 0))
    crop = (0, 0, min(w, int(4.2 * dpi)), min(h, int(9.0 * dpi)))
    red = ImageOps.colorize(canvas_a, black=(220, 0, 0), white=(255, 255, 255))
    blue = ImageOps.colorize(canvas_b, black=(0, 60, 220), white=(255, 255, 255))
    ImageChops.multiply(red, blue).crop(crop).save(png)


if __name__ == '__main__':
    if len(sys.argv) < 3:
        print(__doc__)
        sys.exit(2)
    rows, worst = compare(sys.argv[1], sys.argv[2])
    print('%-14s %9s %9s  %s' % ('field', 'dx (mm)', 'dy (mm)', 'result'))
    for label, dx, dy, res in rows:
        print('%-14s %9s %9s  %s' % (label, '' if dx is None else '%+.2f' % dx, '' if dy is None else '%+.2f' % dy, res))
    print('largest difference: %.2f mm' % worst)
    if len(sys.argv) > 3:
        overlay(sys.argv[1], sys.argv[2], sys.argv[3])
        print('overlay written to', sys.argv[3])
