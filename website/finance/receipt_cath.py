"""2026-12-E (CR-4): the official receipt in the exact format of PGPC_RECEIPT_WRITER.xlsm, sheet `cath`.

The receipt is printed on the pre-printed official receipt form, so only the variable data is
printed, each field in the cell (merge) the workbook uses, with the workbook's font, size,
alignment and leading spaces. Geometry is copied from the workbook (see tools in the report):

* print area A1:G35, portrait, margins L 0.28 in / R 0.12 in / T 0.75 in / B 0.75 in;
* column widths are stored in Excel "characters" of the default font (Calibri 11, maximum digit
  width 7 px at 96 dpi), so a column is width x 7 px = width x 5.25 pt wide;
* rows without an explicit height use the sheet default (16.5 pt): rows 8, 17, 25 and 31.

Display only: the ledger is never changed. The nature of collection prints MISC FEE for a
Garciano student and TUITION FEE for a non-Garciano student when the payment is for the term
account (Tuition Fee incl. the other assessment fees, or the enrollment down payment).
"""

from decimal import Decimal, ROUND_DOWN

# --- geometry (points) ------------------------------------------------------------------------
MDW_PX = 7                                    # Calibri 11 maximum digit width at 96 dpi
COLUMN_WIDTHS_CHARS = {'A': 1.140625, 'B': 8.5703125, 'C': 10.5703125, 'D': 8.28515625,
                       'E': 7.42578125, 'F': 1.0, 'G': 9.7109375}
DEFAULT_ROW_PT = 16.5
ROW_HEIGHTS_PT = {1: 2.25, 2: 8.25, 3: 17.25, 4: 12.75, 5: 12.75, 6: 12.75, 7: 15.75, 9: 13.5, 10: 9.0,
                  11: 6.75, 12: 15.75, 13: 15.75, 14: 10.5, 15: 23.25, 16: 17.25, 18: 17.25, 19: 17.25,
                  20: 17.25, 21: 17.25, 22: 17.25, 23: 15.0, 24: 15.0, 26: 21.0, 27: 16.5, 28: 15.75,
                  29: 9.75, 30: 15.0, 32: 14.25, 33: 15.0, 34: 14.25, 35: 15.0}
MARGINS_IN = {'left': 0.2755905511811024, 'right': 0.11811023622047245,
              'top': 0.7480314960629921, 'bottom': 0.7480314960629921}
COLUMNS = 'ABCDEFG'
CELL_PAD_PT = 1.5                              # Excel's text inset inside a cell (2 px)


def col_width_pt(col):
    return round(COLUMN_WIDTHS_CHARS[col] * MDW_PX) * 0.75     # whole pixels, as Excel draws them


def row_height_pt(row):
    return ROW_HEIGHTS_PT.get(row, DEFAULT_ROW_PT)


def col_left_pt(col):
    return sum(col_width_pt(c) for c in COLUMNS[:COLUMNS.index(col)])


def row_top_pt(row):
    return sum(row_height_pt(r) for r in range(1, row))


GRID_WIDTH_PT = sum(col_width_pt(c) for c in COLUMNS)
GRID_HEIGHT_PT = sum(row_height_pt(r) for r in range(1, 36))
PAGE_WIDTH_IN = round(MARGINS_IN['left'] + GRID_WIDTH_PT / 72 + MARGINS_IN['right'], 3)
PAGE_HEIGHT_IN = round(MARGINS_IN['top'] + GRID_HEIGHT_PT / 72 + MARGINS_IN['bottom'], 3)

# 2026-12-H (CR-9): the paper (the printer's form) is a setting; the text positions above never depend on it.
PAPER_LIMITS_MM = {'receipt_paper_width_mm': (60, 300), 'receipt_paper_height_mm': (100, 420)}
PT_MM = 25.4 / 72
TEXT_RIGHT_MM = round(MARGINS_IN['left'] * 25.4 + GRID_WIDTH_PT * PT_MM, 1)            # where the last column ends
TEXT_BOTTOM_MM = round(MARGINS_IN['top'] * 25.4 + GRID_HEIGHT_PT * PT_MM, 1)
RULER_MM = 100


def page_css(settings):
    """(width, height) for @page and the paper, as CSS lengths."""
    from website import feature_flags
    if not feature_flags.enabled('h9_receipt_paper'):
        return '%sin' % PAGE_WIDTH_IN, '%sin' % PAGE_HEIGHT_IN
    return '%gmm' % settings['receipt_paper_width_mm'], '%gmm' % settings['receipt_paper_height_mm']


def rulers(width_mm, height_mm):
    """The 100 mm rulers of the calibration print: [{'dir', 'x', 'y', 'from', 'to'}] in mm from the paper's corner.
    A paper narrower than 100 mm gets the horizontal ruler in two halves, 0-50 and 50-100, one under the other."""
    x = 2.5
    if width_mm >= RULER_MM + 2 * x:
        out = [{'dir': 'h', 'x': x, 'y': 5.0, 'from': 0, 'to': 100}]
    else:
        out = [{'dir': 'h', 'x': x + 5, 'y': 4.0, 'from': 0, 'to': 50}, {'dir': 'h', 'x': x + 5, 'y': 11.0, 'from': 50, 'to': 100}]
    out.append({'dir': 'v', 'x': 1.5, 'y': min(19.0, max(0.0, height_mm - RULER_MM)), 'from': 0, 'to': 100})
    return out


def settings_warnings(settings):
    """What the cashier should know about the saved paper size."""
    w, h = settings['receipt_paper_width_mm'], settings['receipt_paper_height_mm']
    out = []
    if w + 0.05 < TEXT_RIGHT_MM + settings['receipt_offset_x_mm']:
        out.append('The text ends %.1f mm from the left edge, but the paper is %g mm wide: the right side would be cut off.'
                   % (TEXT_RIGHT_MM + settings['receipt_offset_x_mm'], w))
    if h + 0.05 < TEXT_BOTTOM_MM + settings['receipt_offset_y_mm']:
        out.append('The text ends %.1f mm from the top edge, but the paper is %g mm high: the bottom would be cut off.'
                   % (TEXT_BOTTOM_MM + settings['receipt_offset_y_mm'], h))
    return out


def _split(ref):
    col = ''.join(ch for ch in ref if ch.isalpha())
    return col, int(ref[len(col):])


def box(ref_range):
    """'B11:F13' -> {'left', 'top', 'width', 'height'} in points, relative to cell A1."""
    a, _, b = ref_range.partition(':')
    b = b or a
    (c1, r1), (c2, r2) = _split(a), _split(b)
    left, top = col_left_pt(c1), row_top_pt(r1)
    return {'left': round(left, 3), 'top': round(top, 3),
            'width': round(col_left_pt(c2) + col_width_pt(c2) - left, 3),
            'height': round(row_top_pt(r2) + row_height_pt(r2) - top, 3)}


# --- fields: cell, font, alignment, leading spaces (exactly as in the workbook) ----------------
# halign: left | center | right ; valign: top | center | bottom (Excel's default is bottom)
FIELDS = (
    # key, range, size pt, bold, halign, valign, wrap, prefix (leading spaces in the workbook)
    ('place', 'B3:E3', 10, True, 'center', 'bottom', False, ' ' * 15),
    ('date', 'B8:C8', 10, True, 'left', 'center', False, ''),
    ('payor', 'B11:F13', 11, True, 'left', 'center', False, ''),
    ('nature', 'B16:E16', 11, True, 'left', 'bottom', False, ''),
    ('amount', 'F16:G16', 10, False, 'right', 'bottom', False, ''),
    ('total', 'F24:G24', 10, False, 'right', 'bottom', False, ''),
    ('words', 'B27:G28', 10, False, 'left', 'top', True, ''),
    ('method', 'B30', 8, True, 'left', 'top', False, ''),
    ('issued_label', 'D32', 7, True, 'left', 'bottom', False, ' ' * 21),
    ('officer', 'D33:G33', 7, True, 'center', 'bottom', False, ' ' * 23),
    ('treasurer', 'D34:G34', 9, False, 'center', 'bottom', False, ' ' * 16),
    ('treasurer_title', 'D35:G35', 8, True, 'left', 'top', False, ' ' * 18),
)


ITALIC = {'issued_label'}                      # D32 is bold italic in the workbook


def layout():
    """Every field with its box (points) for the template."""
    out = []
    for key, rng, size, bold, halign, valign, wrap, prefix in FIELDS:
        b = box(rng)
        out.append(dict(b, key=key, range=rng, size=size, bold=bold, italic=key in ITALIC, halign=halign,
                        valign=valign, wrap=wrap, prefix=prefix))
    return out


# --- amount in words: an exact port of SpellNumber (Module3 of the workbook) -------------------
_ONES = {1: 'One', 2: 'Two', 3: 'Three', 4: 'Four', 5: 'Five', 6: 'Six', 7: 'Seven', 8: 'Eight', 9: 'Nine'}
_TEENS = {10: 'Ten', 11: 'Eleven', 12: 'Twelve', 13: 'Thirteen', 14: 'Fourteen', 15: 'Fifteen',
          16: 'Sixteen', 17: 'Seventeen', 18: 'Eighteen', 19: 'Nineteen'}
_TENS = {2: 'Twenty ', 3: 'Thirty ', 4: 'Forty ', 5: 'Fifty ', 6: 'Sixty ', 7: 'Seventy ', 8: 'Eighty ',
         9: 'Ninety '}
_POSITION = {2: ' Thousand ', 3: ' Million ', 4: ' Billion ', 5: ' Trillion '}


def _get_digit(d):
    return _ONES.get(int(d or 0), '')


def _get_tens(t):
    if int(t[0]) == 1:
        return _TEENS.get(int(t), '')
    return _TENS.get(int(t[0]), '') + _get_digit(t[-1])


def _get_hundreds(n):
    if int(n or 0) == 0:
        return ''
    n = ('000' + n)[-3:]
    r = ''
    if n[0] != '0':
        r = _get_digit(n[0]) + ' Hundred '
    if n[1] != '0':
        r += _get_tens(n[1:])
    else:
        r += _get_digit(n[2])
    return r


def _get_tens2(t):
    # GetTens2 / GetDigit2: the centavos as digits; a leading 0 is dropped ("05" -> "5")
    if int(t[0]) == 1:
        return t
    return ('' if t[0] == '0' else t[0]) + t[1]


def _vba_str(amount):
    """VBA Str() of a Double: no trailing zeros, no exponent for receipt-sized amounts."""
    d = Decimal(str(amount)).quantize(Decimal('0.01'))
    text = format(d.normalize(), 'f')
    return text


def spell_number(amount):
    """Exactly what =SpellNumber(F24) shows in the workbook, including its double space before
    'Pesos Only' for whole amounts ('One Thousand  Pesos Only '), 'One Peso Pesos Only ' for 1,
    and '& 5/100 Pesos Only' for 5 centavos (the macro drops the leading zero)."""
    number = _vba_str(amount)
    cents = ''
    if '.' in number:
        whole, frac = number.split('.', 1)
        cents = _get_tens2((frac + '00')[:2])
        number = whole.strip()
    pesos, cnt = '', 1
    while number != '':
        t = _get_hundreds(number[-3:])
        if t != '':
            pesos = t + _POSITION.get(cnt, '') + pesos
        number = number[:-3] if len(number) > 3 else ''
        cnt += 1
    if pesos == '':
        pesos = 'No Pesos'
    elif pesos == 'One':
        pesos = 'One Peso'
    if cents == '':
        cents = ' Pesos Only '
    elif cents == 'One':                       # unreachable in the macro too (GetTens2 returns digits)
        cents = ' and One Cent'
    else:
        cents = ' & ' + cents + '/100 Pesos Only'
    return pesos + cents


# --- field values --------------------------------------------------------------------------------
MISC_FEE = 'MISC FEE'
TUITION_FEE = 'TUITION FEE'


def nature_of_collection(fee_category, is_garciano, print_label=None):
    """Display-only label. A payment on the term account (Tuition Fee incl. the other assessment
    fees, or the enrollment down payment): MISC FEE for a Garciano student, TUITION FEE otherwise.
    Any other charge prints its own (short) description."""
    if fee_category in ('Tuition Fee', 'Enrollment Down Payment'):
        return MISC_FEE if is_garciano else TUITION_FEE
    return (print_label or fee_category or '').upper()[:40]


def payor_name(last_name, first_name, middle_name=None):
    """'LEYESA ALTHEA JADE' (surname, given names) plus the middle initial when there is one."""
    parts = [(last_name or '').strip(), (first_name or '').strip()]
    mi = (middle_name or '').strip()
    if mi and mi.upper() not in ('N/A', 'NA', '-', 'NONE'):
        parts.append(mi[0] + '.')
    return ' '.join(p for p in parts if p).upper()


def amount_text(amount):
    return '{:,.2f}'.format(Decimal(str(amount)).quantize(Decimal('0.01'), rounding=ROUND_DOWN))


def receipt_date_text(value, fmt_key):
    from website.feature_flags import RECEIPT_DATE_FORMATS
    if value in (None, ''):
        return ''
    if isinstance(value, str):
        from datetime import datetime
        value = datetime.strptime(value[:10], '%Y-%m-%d').date()
    fmt = RECEIPT_DATE_FORMATS.get(fmt_key, RECEIPT_DATE_FORMATS['mm/dd/yy'])[1]
    return value.strftime(fmt)


def method_text(method):
    m = (method or 'Cash').strip().upper()
    return m or 'CASH'


def values(rd, is_garciano, settings):
    """The variable data of one receipt from finance.service.receipt_data() (original data)."""
    p, st = rd['payment'], rd['student']
    amount = Decimal(str(rd['amount']))
    return {
        'place': settings['receipt_place'],
        'date': receipt_date_text(p.get('payment_date'), settings['receipt_date_format']),
        'payor': payor_name(st.get('last_name'), st.get('first_name'), st.get('middle_name')),
        'nature': nature_of_collection(rd.get('fee_category'), is_garciano, rd.get('print_label')),
        'amount': amount_text(amount),
        'total': amount_text(amount),
        'words': spell_number(amount),
        'method': method_text(p.get('payment_method')),
        'issued_label': 'ISSUED BY:',
        'officer': settings['receipt_officer_name'],
        'treasurer': settings['receipt_treasurer_name'],
        'treasurer_title': settings['receipt_treasurer_title'],
    }


def sample_values(settings):
    """The 'test print' data: the workbook's own sample."""
    from datetime import date
    return {
        'place': settings['receipt_place'],
        'date': receipt_date_text(date(2025, 8, 5), settings['receipt_date_format']),
        'payor': 'LEYESA ALTHEA JADE', 'nature': MISC_FEE, 'amount': amount_text(1000), 'total': amount_text(1000),
        'words': spell_number(1000), 'method': 'CASH', 'issued_label': 'ISSUED BY:',
        'officer': settings['receipt_officer_name'], 'treasurer': settings['receipt_treasurer_name'],
        'treasurer_title': settings['receipt_treasurer_title'],
    }


def load_settings():
    from website import feature_flags
    keys = ('receipt_place', 'receipt_officer_name', 'receipt_treasurer_name', 'receipt_treasurer_title',
            'receipt_date_format', 'receipt_offset_x_mm', 'receipt_offset_y_mm') + tuple(PAPER_LIMITS_MM)
    out = {k: feature_flags.setting(k) for k in keys}
    for k in ('receipt_offset_x_mm', 'receipt_offset_y_mm'):
        try:
            out[k] = max(min(float(out[k]), 20.0), -20.0)
        except (TypeError, ValueError):
            out[k] = 0.0
    for k, (low, high) in PAPER_LIMITS_MM.items():
        try:
            out[k] = float(out[k])
            if not low <= out[k] <= high:
                raise ValueError
        except (TypeError, ValueError):
            out[k] = float(feature_flags.SETTINGS[k])
    return out
