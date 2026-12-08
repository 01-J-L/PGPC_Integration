"""2026-12-I (3.4): the academic term of the faculty portal IS the active term of Enrollment.

`academic_terms.is_active` decides. `system_settings` (school_year, current_semester and the dates) is the copy that
website/terms.py writes in the same transaction as every term change; it is used

* while NO term is active: enrollment is closed, classes and grading go on in the last term, and
* for the dates, as long as the copy is about the active term.

When the copy is about another term (an old backup, a hand-made change), nothing of it is used, so the year of one term
never appears with the semester or the end date of another. terms.inconsistencies() lists such a difference for the
administrator, and "Use this term on the faculty side" (terms.sync_faculty) repairs it.

Feature flag i3_faculty_term_follows_enrollment OFF = the copy alone decides, as before.
"""

from types import SimpleNamespace

from flask import g, has_request_context

from website import db
from website.faculty.models import SystemSetting

FLAG = 'i3_faculty_term_follows_enrollment'
DATES = ('school_year_start', 'school_year_end', 'semester_start_date', 'semester_end_date')
KEYS = ('school_year', 'current_semester') + DATES


def _read():
    from website.feature_flags import FLAGS
    from website.models import AcademicTerm
    from website.terms import order_key, semester_number
    rows = dict(db.session.query(SystemSetting.key, SystemSetting.value).filter(SystemSetting.key.in_(KEYS + (FLAG,))).all())
    out = {k: (rows.get(k) or '').strip() or None for k in KEYS}
    number = semester_number(out['current_semester'])
    out['current_semester'] = str(number) if number else None            # '2', never a text a page cannot read
    out['term'] = None
    follow = rows.get(FLAG)
    out['follows'] = (FLAGS[FLAG][0] if follow is None else str(follow).strip()) == '1'
    if not out['follows']:
        return out
    active = AcademicTerm.query.filter_by(is_active=True).order_by(AcademicTerm.id).first()
    if active is None or order_key(active.year_name, active.semester) is None:
        return out
    if order_key(out['school_year'], out['current_semester']) != order_key(active.year_name, active.semester):
        out.update({k: None for k in DATES})
        out.update(_own_dates(active.id))
    out.update(term=active, school_year=active.year_name.strip(), current_semester=str(semester_number(active.semester)))
    return out


def _own_dates(term_id):
    from website.schema_guard import table_exists
    if not table_exists('academic_term_dates'):
        return {}
    row = db.session.execute(db.text("SELECT start_date, end_date FROM academic_term_dates WHERE academic_term_id = :t"), {'t': term_id}).first()
    return {'semester_start_date': str(row[0]), 'semester_end_date': str(row[1])} if row and row[0] and row[1] else {}


def current():
    """{setting key: text or None, 'term': AcademicTerm or None (nothing active), 'follows': bool}. Read once per request."""
    if not has_request_context():
        return _read()
    if '_faculty_term' not in g:
        g._faculty_term = _read()
    return g._faculty_term


def forget():
    if has_request_context():
        g.pop('_faculty_term', None)


def setting(key):
    """Stands in for `SystemSetting.query.filter_by(key=key).first()` of the term keys: an object with `.value`, or None."""
    value = current()[key]
    return SimpleNamespace(key=key, value=value) if value is not None else None
