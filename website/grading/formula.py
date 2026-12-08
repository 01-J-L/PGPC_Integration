"""2026-12-H (CR-8): the grading formula, as data.

`compute()` and `grade_point()` are the only places that turn scores into grades; the teacher screen,
the Excel import, the printed reports, the records screens and the dashboards all use them.

A formula is a plain dict of numbers (never code). Versions are rows of `grading_formulas`; version 1
(`V1`) is the formula that used to be written in the program, with Python's rounding, so no stored
grade changes. A version applies from its term onward: the version of a term is the latest saved one
whose starting term is not after it. A submitted class keeps the version it was submitted with.

2026-12-I (3.5b): a teacher can have an OWN formula from a term onward (`grading_formula_overrides`). Order: own formula in
force for the term -> general version of the term -> version 1. `for_term(term, faculty_id)` is the only place that decides,
so every caller that knows the class passes the teacher.
"""

import json
import math
from decimal import Decimal, InvalidOperation

PERIODS = (('prelim', 'Prelim', 'p'), ('midterm', 'Midterm', 'm'), ('finals', 'Finals', 'f'))
PARTS = (('quiz', 'Quiz'), ('recitation', 'Recitation'), ('activity', 'Activity'), ('exam', 'Exam'))
PASSING = 3.0

V1 = {
    'components': {'prelim': {'quiz': 20, 'recitation': 20, 'activity': 10, 'exam': 50},
                   'midterm': {'quiz': 20, 'recitation': 10, 'activity': 20, 'exam': 50},
                   'finals': {'quiz': 20, 'recitation': 20, 'activity': 10, 'exam': 50}},
    'standing': {'prelim': 50, 'midterm': 50},
    'final': {'standing': 60, 'finals': 40},
    'scale': [[96, 1.00], [92, 1.25], [88, 1.50], [84, 1.75], [80, 2.00], [75, 2.25], [70, 2.50], [65, 2.75], [60, 3.00], [0, 5.00]],
}


# The school's grading sheet (GRADING_SHEET_LECTURE_revised.xlsx): a quiz, activity or exam score is transmuted on a base of 40,
# score / perfect * 60 + 40; the recitation is a rating of its own. Excel's ROUND: an exact half goes up.
PGPC40 = {
    'components': {k: {'quiz': 20, 'recitation': 20, 'activity': 10, 'exam': 50} for k in ('prelim', 'midterm', 'finals')},
    'standing': {'prelim': 50, 'midterm': 50},
    'final': {'standing': 60, 'finals': 40},
    'scale': [[98, 1.00], [95, 1.25], [92, 1.50], [89, 1.75], [86, 2.00], [83, 2.25], [80, 2.50], [77, 2.75], [75, 3.00], [0, 5.00]],
    'base': {'quiz': 40, 'recitation': 0, 'activity': 40, 'exam': 40},
    'rounding': 'half_up',
}
ROUNDINGS = (('half_up', 'up, as in Excel (74.5 = 75)'), ('half_even', 'to the even number, as in version 1 (74.5 = 74)'))


class FormulaError(Exception):
    def __init__(self, messages):
        self.messages = list(messages)
        super().__init__(' '.join(self.messages))


# ---------------------------------------------------------------------------
# pure calculation
# ---------------------------------------------------------------------------

def equivalent(raw, perfect):
    """Score as a percentage of the perfect score; None when there is no perfect score (the part does not exist)."""
    if not perfect or perfect <= 0:
        return None
    return (raw or 0) / perfect * 100


def base_of(formula, part):
    """What a score of 0 is worth in this part. A formula from before 2026-12-J has no base: 0."""
    return (formula.get('base') or {}).get(part, 0)


def transmute(formula, part, pct):
    """A percentage on the base of the formula: base 40 -> pct * 60% + 40. A part without a perfect score stays 0."""
    if pct is None:
        return 0
    b = base_of(formula, part)
    return pct * ((100 - b) / 100) + b if b else pct


def rounded(formula, value):
    """A whole grade. 'half_up' = Excel's ROUND (the 9th decimal only removes the noise of binary numbers)."""
    return math.floor(round(value, 9) + 0.5) if formula.get('rounding') == 'half_up' else round(value)


def grade_point(formula, score):
    """The scale row of a (rounded) score."""
    score = score or 0
    for start, point in formula['scale']:
        if score >= start:
            return point
    return formula['scale'][-1][1]


def period_grade(formula, period, quiz, recitation, activity, exam):
    """Percentages (0..100, None = no perfect score) of the four parts -> rounded period grade."""
    w = formula['components'][period]
    quiz, recitation, activity, exam = (transmute(formula, k, v) for k, v in (
        ('quiz', quiz), ('recitation', recitation), ('activity', activity), ('exam', exam)))
    return rounded(formula, (quiz * (w['quiz'] / 100)) + (recitation * (w['recitation'] / 100))
                 + (activity * (w['activity'] / 100)) + (exam * (w['exam'] / 100)))


def compute(formula, parts):
    """parts: {'prelim': (quiz, recitation, activity, exam), 'midterm': ..., 'finals': ...} as percentages."""
    p, m, f = (period_grade(formula, k, *parts[k]) for k in ('prelim', 'midterm', 'finals'))
    standing = rounded(formula, (p * (formula['standing']['prelim'] / 100)) + (m * (formula['standing']['midterm'] / 100)))
    final = rounded(formula, (standing * (formula['final']['standing'] / 100)) + (f * (formula['final']['finals'] / 100)))
    return {'prelim_grade': p, 'midterm_grade': m, 'final_term_grade': f, 'midterm_standing': standing,
            'final_grade': final, 'final_grade_point': grade_point(formula, final)}


def parts_of(cls, grade):
    """The percentages of one class-record row (cls has the perfect scores)."""
    out = {}
    for key, _, t in PERIODS:
        out[key] = (equivalent(getattr(grade, t + '_quiz_total'), getattr(cls, t + '_total_max_q')),
                    equivalent(getattr(grade, t + '_recit'), getattr(cls, t + '_max_r')),
                    equivalent(getattr(grade, t + '_act_total'), getattr(cls, t + '_total_max_a')),
                    equivalent(getattr(grade, t + '_exam'), getattr(cls, t + '_max_exam')))
    return out


def apply(formula, cls, grade):
    """Recompute the stored results of one row. Returns True when a value changed."""
    changed = False
    for k, v in compute(formula, parts_of(cls, grade)).items():
        if getattr(grade, k) != v:
            setattr(grade, k, v)
            changed = True
    return changed


def base_text(formula):
    """'Quiz, Activity, Exam: score / perfect x 60 + 40' for the screens; '' when nothing is transmuted."""
    groups = {}
    for part, label in PARTS:
        if base_of(formula, part):
            groups.setdefault(base_of(formula, part), []).append(label)
    return '; '.join('%s: score / perfect x %g + %g' % (', '.join(v), 100 - b, b) for b, v in groups.items())


def percent_label(value):
    return ('%g' % value) + '%'


def scale_rows(formula):
    """[{from, to, point}] for display: '96 - 100 = 1.00'."""
    out, upper = [], 100
    for start, point in formula['scale']:
        out.append({'from': start, 'to': upper, 'point': point})
        upper = start - 1
    return out


# ---------------------------------------------------------------------------
# checking what an administrator typed
# ---------------------------------------------------------------------------

def _number(raw, label, errors, low=0, high=100, places=2):
    try:
        d = Decimal(str(raw).strip())
        if not d.is_finite():
            raise InvalidOperation
    except (InvalidOperation, ValueError):
        errors.append('%s: "%s" is not a number.' % (label, str(raw)[:20]))
        return None
    if d < low or d > high:
        errors.append('%s must be between %s and %s.' % (label, low, high))
        return None
    if d != round(d, places):
        errors.append('%s: use at most %d decimal places.' % (label, places) if places else '%s must be a whole number.' % label)
        return None
    return d


def _plain(d):
    return int(d) if d == d.to_integral_value() else float(d)


def parse(form):
    """A posted form -> formula dict, or FormulaError naming everything that is wrong.
    Fields: prelim_quiz ..., standing_prelim, standing_midterm, final_standing, final_finals, scale_from[], scale_point[]."""
    errors = []

    def group(prefix, keys, title):
        vals = {k: _number(form.get('%s_%s' % (prefix, k), ''), '%s %s' % (title, label), errors) for k, label in keys}
        if None not in vals.values() and sum(vals.values()) != 100:
            errors.append('%s must total exactly 100%% (now %s%%).' % (title, sum(vals.values()).normalize().to_eng_string()))
        return {k: _plain(v) for k, v in vals.items() if v is not None}

    out = {'components': {key: group(key, PARTS, label) for key, label, _ in PERIODS},
           'standing': group('standing', (('prelim', 'Prelim'), ('midterm', 'Midterm')), 'Midterm standing'),
           'final': group('final', (('standing', 'Midterm standing'), ('finals', 'Finals')), 'Final grade')}
    # a form without these fields (an older page) means: no base, the rounding of version 1
    base = {k: _number(form.get('base_' + k) or 0, 'Base of %s' % label, errors, 0, 90) for k, label in PARTS}
    out['base'] = {k: _plain(v) for k, v in base.items() if v is not None}
    out['rounding'] = form.get('rounding') or 'half_even'
    if out['rounding'] not in dict(ROUNDINGS):
        errors.append('Choose how an exact half is rounded.')
    get = form.getlist if hasattr(form, 'getlist') else (lambda k: form.get(k) or [])
    rows = [(a, b) for a, b in zip(get('scale_from'), get('scale_point')) if str(a).strip() or str(b).strip()]
    scale = []
    for i, (a, b) in enumerate(rows, 1):
        start = _number(a, 'Scale row %d, score from' % i, errors, 0, 100, 0)
        point = _number(b, 'Scale row %d, grade' % i, errors, 1, 5, 2)
        if start is not None and point is not None:
            scale.append([int(start), float(point)])
    scale.sort(key=lambda r: -r[0])
    starts = [r[0] for r in scale]
    if len(scale) == len(rows):
        if len(scale) < 2:
            errors.append('The scale needs at least two rows.')
        else:
            if len(set(starts)) != len(starts):
                errors.append('The scale overlaps: the same "score from" is used twice.')
            if starts[-1] != 0:
                errors.append('The scale has a gap: the last row must start at 0 (now scores below %d have no grade).' % starts[-1])
            if any(b[1] <= a[1] for a, b in zip(scale, scale[1:])):
                errors.append('A lower score must get a higher (worse) grade number on every row of the scale.')
    out['scale'] = scale
    if errors:
        raise FormulaError(errors)
    return out


def same(a, b):
    return json.dumps(normalized(a), sort_keys=True) == json.dumps(normalized(b), sort_keys=True)


def normalized(f):
    out = {'components': {p: {k: float(v) for k, v in w.items()} for p, w in f['components'].items()},
            'standing': {k: float(v) for k, v in f['standing'].items()}, 'final': {k: float(v) for k, v in f['final'].items()},
            'scale': [[int(a), float(b)] for a, b in f['scale']]}
    if any((f.get('base') or {}).values()):                  # left out when not used: older versions keep their fingerprint
        out['base'] = {k: float(f['base'].get(k) or 0) for k, _ in PARTS}
    if f.get('rounding') == 'half_up':
        out['rounding'] = 'half_up'
    return out


# ---------------------------------------------------------------------------
# versions
# ---------------------------------------------------------------------------

class Version:
    """A stored version, or version 1 from the program when the table does not exist yet."""

    def __init__(self, id, number, definition, effective_term_id=None, term=None, row=None, override_id=None, faculty_id=None):
        self.id, self.number, self.definition, self.effective_term_id, self.term, self.row = \
            id, number, definition, effective_term_id, term, row
        self.override_id, self.faculty_id = override_id, faculty_id           # a teacher's own formula: id is None

    @property
    def label(self):
        return 'formula version %d%s' % (self.number, ' of this teacher (set by the Administrator)' if self.override_id else '')


BUILT_IN = Version(None, 1, V1)


def versions():
    """Every version, newest first. One query; cached for the request."""
    from flask import g, has_app_context
    from website.schema_guard import table_exists
    if has_app_context() and '_grading_versions' in g:
        return g._grading_versions
    out = []
    if table_exists('grading_formulas'):
        from website import db
        from website.models import AcademicTerm, GradingFormula
        for row, term in (db.session.query(GradingFormula, AcademicTerm)
                          .outerjoin(AcademicTerm, AcademicTerm.id == GradingFormula.effective_term_id)
                          .order_by(GradingFormula.id.desc())):
            out.append(Version(row.id, row.version_no, json.loads(row.definition), row.effective_term_id, term, row))
    if not any(v.effective_term_id is None for v in out):
        out.append(BUILT_IN)
    if has_app_context():
        g._grading_versions = out
    return out


def forget_versions():
    from flask import g
    g.pop('_grading_versions', None)
    g.pop('_grading_overrides', None)


OVERRIDES = '0040_grading_formula_overrides'
OVERRIDE_FLAG = 'i5_faculty_formula_override'


def overrides():
    """{faculty_id: [Version, newest first]} of every own formula (definition None = it ended). One query; cached for the request.
    Empty before migration 0040."""
    from flask import g, has_app_context
    from website.schema_guard import migration_applied
    if has_app_context() and '_grading_overrides' in g:
        return g._grading_overrides
    out = {}
    if migration_applied(OVERRIDES):
        from website import db
        from website.models import AcademicTerm, GradingFormulaOverride
        for row, term in (db.session.query(GradingFormulaOverride, AcademicTerm)
                          .join(AcademicTerm, AcademicTerm.id == GradingFormulaOverride.effective_term_id)
                          .order_by(GradingFormulaOverride.id.desc())):
            out.setdefault(row.faculty_id, []).append(Version(None, row.version_no, json.loads(row.definition) if row.definition else None,
                                                              row.effective_term_id, term, row, row.id, row.faculty_id))
    if has_app_context():
        g._grading_overrides = out
    return out


def override_for(term, faculty_id):
    """The own formula of this teacher in force for the term, or None (none, ended, or the feature is switched off)."""
    from website import feature_flags
    from website.terms import order_key
    rows = overrides().get(faculty_id) if faculty_id else None
    key = order_key(term.year_name, term.semester) if rows and term is not None else None
    if not key or not feature_flags.enabled(OVERRIDE_FLAG):
        return None
    for v in rows:                                                    # newest saved first, as for the general versions
        start = order_key(v.term.year_name, v.term.semester)
        if start and start <= key:
            return v if v.definition is not None else None
    return None


def for_term(term, faculty_id=None):
    """The version a draft class of this term uses (term: anything with year_name and semester, or None). With faculty_id: the
    teacher's own formula first. Without: the general formula."""
    from website.terms import order_key
    own = override_for(term, faculty_id)
    if own is not None:
        return own
    key = order_key(term.year_name, term.semester) if term is not None else None
    for v in versions():                                              # newest saved first
        if v.effective_term_id is None:
            return v
        start = order_key(v.term.year_name, v.term.semester) if v.term is not None else None
        if key and start and start <= key:
            return v
    return BUILT_IN


def by_id(version_id):
    return next((v for v in versions() if v.id == version_id), None)


def override_by_id(override_id):
    return next((v for rows in overrides().values() for v in rows if v.override_id == override_id), None)
