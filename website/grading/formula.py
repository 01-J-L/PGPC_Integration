"""2026-12-H (CR-8): the grading formula, as data.

`compute()` and `grade_point()` are the only places that turn scores into grades; the teacher screen,
the Excel import, the printed reports, the records screens and the dashboards all use them.

A formula is a plain dict of numbers (never code). Versions are rows of `grading_formulas`; version 1
(`V1`) is the formula that used to be written in the program, with Python's rounding, so no stored
grade changes. A version applies from its term onward: the version of a term is the latest saved one
whose starting term is not after it. A submitted class keeps the version it was submitted with.
"""

import json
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


class FormulaError(Exception):
    def __init__(self, messages):
        self.messages = list(messages)
        super().__init__(' '.join(self.messages))


# ---------------------------------------------------------------------------
# pure calculation
# ---------------------------------------------------------------------------

def equivalent(raw, perfect):
    """Score as a percentage of the perfect score; 0 when there is no perfect score."""
    if not perfect or perfect <= 0:
        return 0
    return (raw or 0) / perfect * 100


def grade_point(formula, score):
    """The scale row of a (rounded) score."""
    score = score or 0
    for start, point in formula['scale']:
        if score >= start:
            return point
    return formula['scale'][-1][1]


def period_grade(formula, period, quiz, recitation, activity, exam):
    """Percentages (0..100) of the four parts -> rounded period grade."""
    w = formula['components'][period]
    return round((quiz * (w['quiz'] / 100)) + (recitation * (w['recitation'] / 100))
                 + (activity * (w['activity'] / 100)) + (exam * (w['exam'] / 100)))


def compute(formula, parts):
    """parts: {'prelim': (quiz, recitation, activity, exam), 'midterm': ..., 'finals': ...} as percentages."""
    p, m, f = (period_grade(formula, k, *parts[k]) for k in ('prelim', 'midterm', 'finals'))
    standing = round((p * (formula['standing']['prelim'] / 100)) + (m * (formula['standing']['midterm'] / 100)))
    final = round((standing * (formula['final']['standing'] / 100)) + (f * (formula['final']['finals'] / 100)))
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
    return {'components': {p: {k: float(v) for k, v in w.items()} for p, w in f['components'].items()},
            'standing': {k: float(v) for k, v in f['standing'].items()}, 'final': {k: float(v) for k, v in f['final'].items()},
            'scale': [[int(a), float(b)] for a, b in f['scale']]}


# ---------------------------------------------------------------------------
# versions
# ---------------------------------------------------------------------------

class Version:
    """A stored version, or version 1 from the program when the table does not exist yet."""

    def __init__(self, id, number, definition, effective_term_id=None, term=None, row=None):
        self.id, self.number, self.definition, self.effective_term_id, self.term, self.row = \
            id, number, definition, effective_term_id, term, row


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


def for_term(term):
    """The version a draft class of this term uses (term: anything with year_name and semester, or None)."""
    from website.terms import order_key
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
