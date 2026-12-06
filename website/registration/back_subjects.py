"""2026-12-E (CR-3b): the ONE definition of a "back subject" on a registration form.

A line is a BACK subject when it was added as one (source = 'back_subject') OR its curriculum
year/semester comes before the form's own year/semester. A later year/semester is ADVANCED; an
advanced subject counts as a normal subject (decision of 2026-12-06: the voucher covers it).

Used by the voucher (finance.service.voucher_quote), the Statement of Account / regform tuition
split, and the irregular masterlist (admin_tools/irregular.py), so they can never disagree.
"""

from decimal import Decimal

from website.curriculum.service import term_order

BACK, ADVANCED, NORMAL = 'back', 'advanced', ''


def line_kind(source, line_year, line_semester, form_year, form_semester):
    """Pure. 'back' | 'advanced' | '' for one line of a form."""
    order, mine = term_order(line_year, line_semester), term_order(form_year, form_semester)
    if source == 'back_subject' or order < mine:
        return BACK
    return ADVANCED if order > mine else NORMAL


def _get(obj, key):
    return obj.get(key) if isinstance(obj, dict) else getattr(obj, key, None)


def split_units(lines, form_year, form_semester):
    """Pure. lines: objects/dicts with source, year_level, semester, units, subject_code.
    Returns {'normal_units', 'back_units', 'back_codes'} (advanced subjects are normal)."""
    normal, back, codes = Decimal('0'), Decimal('0'), []
    for ln in lines:
        units = Decimal(str(_get(ln, 'units') or 0))
        if line_kind(_get(ln, 'source'), _get(ln, 'year_level'), _get(ln, 'semester'), form_year, form_semester) == BACK:
            back += units
            codes.append(_get(ln, 'subject_code'))
        else:
            normal += units
    return {'normal_units': normal, 'back_units': back, 'back_codes': codes}


def split_form(form):
    return split_units(list(form.lines), form.year_level, form.semester)
