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

2026-12 (Lecture / Laboratory sheets): a definition may also carry, all optional so older versions calculate as before:
  * 'transmute': {'base': 40, 'parts': [...]} - those parts count as percentage * (100 - base) / 100 + base, the
    "(score / perfect) * 60 + 40" of the school's grading sheets. Recitation is not in the list there (used as typed).
  * 'rounding': 'half_up' - Excel's ROUND (an exact .5 goes up). Absent: Python's round(), as version 1 always did.
  * 'lab': {'components': {period: {'labex', 'practical', 'activity'}}, 'mix': {'lecture', 'lab'}} - a class of a subject
    with Laboratory gets a lab grade per period (rounded) and the period grade is lecture * mix + lab * mix (rounded),
    exactly as GRADING_SHEET_TEMPLATE_LAB.xlsx. The activity of the lab grade is the same activity score as the lecture's.
    'lab': {..., 'plain': {'finals': ['exam']}} - in a class with Laboratory those parts are not transmuted
    (GRADING_SHEET_TEMPLATE_WITH_LAB.xlsx: Finals exam Equiv = score / perfect * 100).
  * 'layout': 'sheet' - the school's own grading sheets (GRADING_SHEET_LECTURE_ONLY.xlsx / GRADING_SHEET_TEMPLATE_WITH_LAB.xlsx):
    the columns of the screen and of the Excel file are the sheet's (website/grading/school_sheet.py), and Recitation counts as
    typed (the sheet adds the score itself, not score / perfect).
"""

import json
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

PERIODS = (('prelim', 'Prelim', 'p'), ('midterm', 'Midterm', 'm'), ('finals', 'Finals', 'f'))
PARTS = (('quiz', 'Quiz'), ('recitation', 'Recitation'), ('activity', 'Activity'), ('exam', 'Exam'))
LAB_PARTS = (('labex', 'Laboratory exercises'), ('practical', 'Practical exam'), ('activity', 'Activity'))
LAB_MIX = (('lecture', 'Lecture grade'), ('lab', 'Lab grade'))
TRANSMUTABLE = ('quiz', 'recitation', 'activity', 'exam', 'labex', 'practical')
LECTURE, LAB = 'lecture', 'lab'
PASSING = 3.0

V1 = {
    'components': {'prelim': {'quiz': 20, 'recitation': 20, 'activity': 10, 'exam': 50},
                   'midterm': {'quiz': 20, 'recitation': 10, 'activity': 20, 'exam': 50},
                   'finals': {'quiz': 20, 'recitation': 20, 'activity': 10, 'exam': 50}},
    'standing': {'prelim': 50, 'midterm': 50},
    'final': {'standing': 60, 'finals': 40},
    'scale': [[96, 1.00], [92, 1.25], [88, 1.50], [84, 1.75], [80, 2.00], [75, 2.25], [70, 2.50], [65, 2.75], [60, 3.00], [0, 5.00]],
}


# The formula of the school's two grading sheets (GRADING_SHEET_LECTURE_ONLY.xlsx, GRADING_SHEET_TEMPLATE_WITH_LAB.xlsx): the
# administrator loads it in Grading Formula and saves it from a term onward. As the files are (decision of 2026-12-12, second):
# in a class with Laboratory the Finals exam is score / perfect * 100 (cell BM9), not transmuted.
SHEET = {
    'components': {k: {'quiz': 20, 'recitation': 20, 'activity': 10, 'exam': 50} for k in ('prelim', 'midterm', 'finals')},
    'standing': {'prelim': 50, 'midterm': 50},
    'final': {'standing': 60, 'finals': 40},
    'scale': [[98, 1.00], [95, 1.25], [92, 1.50], [89, 1.75], [86, 2.00], [83, 2.25], [80, 2.50], [77, 2.75], [75, 3.00], [0, 5.00]],
    'transmute': {'base': 40, 'parts': ['quiz', 'activity', 'exam', 'labex', 'practical']},
    'rounding': 'half_up',
    'lab': {'components': {k: {'labex': 70, 'practical': 20, 'activity': 10} for k in ('prelim', 'midterm', 'finals')},
            'mix': {'lecture': 60, 'lab': 40}, 'plain': {'finals': ['exam']}},
    'layout': 'sheet',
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


def rounder(formula):
    """round() of this version: Python's for the older versions, Excel's ROUND(x, 0) for 'half_up'."""
    if formula.get('rounding') != 'half_up':
        return round

    def half_up(x):
        # 12 places first: 74.49999999999999 (a float of 74.5) must go up as in Excel, which works with 15 digits
        return int(Decimal(repr(round(x, 12))).quantize(Decimal('1'), rounding=ROUND_HALF_UP))
    return half_up


def transmuted(formula, part, pct, period=None, lab=False):
    """A part's percentage as the grading sheet counts it: pct * (100 - base) / 100 + base for the listed parts (except, in a
    class with Laboratory, the parts the Laboratory part keeps plain)."""
    t = formula.get('transmute') or {}
    if part not in (t.get('parts') or ()):
        return pct
    if lab and part in ((formula.get('lab') or {}).get('plain') or {}).get(period, ()):
        return pct
    base = t.get('base') or 0
    return pct * (100 - base) / 100 + base


def has_lab(formula):
    return bool((formula.get('lab') or {}).get('components'))


def is_sheet(formula):
    """The version uses the school's own grading sheets (columns, recitation as typed)."""
    return formula.get('layout') == 'sheet'


def period_grade(formula, period, quiz, recitation, activity, exam, lab=False):
    """Percentages (0..100) of the four parts -> rounded period grade."""
    w = formula['components'][period]
    r = rounder(formula)
    q, rc, a, e = (transmuted(formula, k, v, period, lab)
                   for k, v in (('quiz', quiz), ('recitation', recitation), ('activity', activity), ('exam', exam)))
    return r((q * (w['quiz'] / 100)) + (rc * (w['recitation'] / 100))
             + (a * (w['activity'] / 100)) + (e * (w['exam'] / 100)))


def lab_grade(formula, period, labex, practical, activity):
    """The rounded lab grade of a period (LAB sheet: LAB GRADE)."""
    w = formula['lab']['components'][period]
    lx, pr, a = (transmuted(formula, k, v, period, True) for k, v in (('labex', labex), ('practical', practical), ('activity', activity)))
    return rounder(formula)((lx * (w['labex'] / 100)) + (pr * (w['practical'] / 100)) + (a * (w['activity'] / 100)))


def period_detail(formula, period, part, lab=False):
    """{'lecture', 'lab', 'grade'} of one period. part: (quiz, recitation, activity, exam[, labex, practical]) percentages.
    Without the Laboratory part (lecture subject, or a version without 'lab') the grade is the lecture grade."""
    lab = bool(lab and has_lab(formula))
    lecture = period_grade(formula, period, *part[:4], lab=lab)
    if not lab:
        return {'lecture': lecture, 'lab': None, 'grade': lecture}
    labex, practical = (part[4], part[5]) if len(part) >= 6 else (0, 0)
    lg = lab_grade(formula, period, labex, practical, part[2])
    mix = formula['lab']['mix']
    return {'lecture': lecture, 'lab': lg, 'grade': rounder(formula)((lecture * (mix['lecture'] / 100)) + (lg * (mix['lab'] / 100)))}


def compute(formula, parts, lab=False):
    """parts: {'prelim': (quiz, recitation, activity, exam[, labex, practical]), 'midterm': ..., 'finals': ...} as percentages.
    lab: the class is of a subject with Laboratory (used only when the version has the Laboratory part)."""
    r = rounder(formula)
    p, m, f = (period_detail(formula, k, parts[k], lab)['grade'] for k in ('prelim', 'midterm', 'finals'))
    standing = r((p * (formula['standing']['prelim'] / 100)) + (m * (formula['standing']['midterm'] / 100)))
    final = r((standing * (formula['final']['standing'] / 100)) + (f * (formula['final']['finals'] / 100)))
    return {'prelim_grade': p, 'midterm_grade': m, 'final_term_grade': f, 'midterm_standing': standing,
            'final_grade': final, 'final_grade_point': grade_point(formula, final)}


def parts_of(cls, grade, lab=None, formula=None):
    """The percentages of one class-record row (cls has the perfect scores). A lab class also gets (labex, practical).
    lab None: as the class is. A version with the school sheets' layout counts only the sheet's columns."""
    lab = is_lab(cls) if lab is None else lab
    if formula is not None and is_sheet(formula):
        from website.grading import school_sheet
        return school_sheet.parts(cls, grade, lab)
    scores = lab_scores(grade) if lab else None
    out = {}
    for key, _, t in PERIODS:
        part = (equivalent(getattr(grade, t + '_quiz_total'), getattr(cls, t + '_total_max_q')),
                equivalent(getattr(grade, t + '_recit'), getattr(cls, t + '_max_r')),
                equivalent(getattr(grade, t + '_act_total'), getattr(cls, t + '_total_max_a')),
                equivalent(getattr(grade, t + '_exam'), getattr(cls, t + '_max_exam')))
        if lab:
            part += (equivalent(sum(scores.get('%s_lab%d' % (t, i)) or 0 for i in (1, 2, 3)),
                                sum(lab_max(cls, '%s_max_lab%d' % (t, i)) for i in (1, 2, 3))),
                     equivalent(scores.get(t + '_prac'), lab_max(cls, t + '_max_prac')))
        out[key] = part
    return out


def is_lab(cls):
    return getattr(cls, 'grading_type', LECTURE) == LAB


def lab_scores(grade):
    """{field: value} of the row's laboratory scores (website/grading/labs.py keeps them); {} when there are none."""
    from website.grading import labs
    return labs.scores_of(grade)


def lab_max(cls, field):
    from website.grading import labs
    return labs.max_of(cls, field)


def apply(formula, cls, grade):
    """Recompute the stored results of one row. Returns True when a value changed."""
    changed = False
    lab = has_lab(formula) and is_lab(cls)                # no lookup of the sheet under a version without Laboratory
    for k, v in compute(formula, parts_of(cls, grade, lab, formula), lab).items():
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
    Fields: prelim_quiz ..., standing_prelim, standing_midterm, final_standing, final_finals, scale_from[], scale_point[];
    optional: transmute_on, transmute_base, transmute_<part>, rounding, lab_on, lab_prelim_labex ..., mix_lecture, mix_lab,
    lab_plain_<period> (exam not transmuted in a class with Laboratory), layout_sheet."""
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
    # 2026-12 (Lecture / Laboratory sheets); a form without these fields (older page, tests) saves a formula without them
    if form.get('transmute_on'):
        base = _number(form.get('transmute_base', ''), 'Transmutation base', errors, 0, 99, 2)
        parts = [k for k in TRANSMUTABLE if form.get('transmute_' + k)]
        if base is not None and parts:
            out['transmute'] = {'base': _plain(base), 'parts': parts}
        elif not parts:
            errors.append('Transmutation is on, but no part is ticked.')
    if form.get('rounding') == 'half_up':
        out['rounding'] = 'half_up'
    if form.get('lab_on'):
        out['lab'] = {'components': {key: group('lab_' + key, LAB_PARTS, '%s laboratory' % label) for key, label, _ in PERIODS},
                      'mix': group('mix', LAB_MIX, 'Period grade of a class with Laboratory')}
        plain = {key: ['exam'] for key, _, _ in PERIODS if form.get('lab_plain_' + key)}
        if plain:
            out['lab']['plain'] = plain
    if form.get('layout_sheet'):
        out['layout'] = 'sheet'
    if errors:
        raise FormulaError(errors)
    return out


def form_fields(formula):
    """{form field: value} that parse() reads back as `formula` (the scale apart): the editor's "Fill in" button."""
    out = {'%s_%s' % (p, k): v for p, w in formula['components'].items() for k, v in w.items()}
    out.update({'standing_' + k: v for k, v in formula['standing'].items()})
    out.update({'final_' + k: v for k, v in formula['final'].items()})
    t = formula.get('transmute') or {}
    if t.get('parts'):
        out.update({'transmute_on': '1', 'transmute_base': t.get('base') or 0}, **{'transmute_' + k: '1' for k in t['parts']})
    out['rounding'] = formula.get('rounding') or ''
    if has_lab(formula):
        out['lab_on'] = '1'
        out.update({'lab_%s_%s' % (p, k): v for p, w in formula['lab']['components'].items() for k, v in w.items()})
        out.update({'mix_' + k: v for k, v in formula['lab']['mix'].items()})
        out.update({'lab_plain_' + p: '1' for p, parts in (formula['lab'].get('plain') or {}).items() if 'exam' in parts})
    if is_sheet(formula):
        out['layout_sheet'] = '1'
    return out


def sheet_form():
    return {'fields': form_fields(SHEET), 'scale': SHEET['scale']}


def same(a, b):
    return json.dumps(normalized(a), sort_keys=True) == json.dumps(normalized(b), sort_keys=True)


def normalized(f):
    out = {'components': {p: {k: float(v) for k, v in w.items()} for p, w in f['components'].items()},
           'standing': {k: float(v) for k, v in f['standing'].items()}, 'final': {k: float(v) for k, v in f['final'].items()},
           'scale': [[int(a), float(b)] for a, b in f['scale']]}
    # the optional parts (Lecture / Laboratory sheets); absent in version 1 and the versions saved before them
    if f.get('transmute') and f['transmute'].get('parts'):
        out['transmute'] = {'base': float(f['transmute'].get('base') or 0), 'parts': sorted(f['transmute']['parts'])}
    if f.get('rounding') == 'half_up':
        out['rounding'] = 'half_up'
    if has_lab(f):
        out['lab'] = {'components': {p: {k: float(v) for k, v in w.items()} for p, w in f['lab']['components'].items()},
                      'mix': {k: float(v) for k, v in f['lab']['mix'].items()}}
        plain = {p: sorted(v) for p, v in (f['lab'].get('plain') or {}).items() if v}
        if plain:
            out['lab']['plain'] = plain
    if is_sheet(f):
        out['layout'] = 'sheet'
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
