"""2026-12: the school's own grading sheets, cell for cell.

GRADING_SHEET_LECTURE_ONLY.xlsx (a Lecture class) and GRADING_SHEET_TEMPLATE_WITH_LAB.xlsx (a class of a subject with
Laboratory) are kept in website/grading/sheet_files without names, signatures or scores. Under a formula version with
'layout': 'sheet' (website/grading/formula.py, SHEET) a class's screen has the columns of its sheet, and its Excel export
IS that file: the names, perfect scores and scores are written in, the report tabs (PRELIM_ROG, MIDTERM STANDING, FINAL) get
the teacher, subject, section and term, and every calculated cell gets the sheet's own formula, written as the file writes it
(`=ROUND((G9*20%)+(O9*10%)+(H9*20%)+(Q9*50%),0)`) with the percentages of the version.

What the files do, and so the server too:
  * Quiz, Activity, Lab Exercises and Practical: Equiv = total / perfect * 60 + 40 (the version's transmutation).
  * Recitation is added as typed (H9*20%), not as a share of its perfect score.
  * Exam: Equiv = score / perfect * 60 + 40; the Lecture sheet's perfect exam score is the "points 100" cell (Q6, AH6, BB6).
  * With Laboratory: Finals exam Equiv = score / perfect * 100 (BM9); lab grade = 70% lab exercises + 20% practical + 10%
    activity; period grade = 60% lecture + 40% lab.
  * ROUND (an exact .5 goes up), and the LOOKUP scale of the sheet.
Three slips of the Lecture file are not copied: from row 10 down its Midterm GRADE POINT (AJ) looks up the Prelim grade (R)
(row 9 looks up the Midterm grade AI, every row does here); BG46 ranks row 37; and its RANK and count-of-5.00 ranges end at
row 67 although the students go to row 74 (rows 68-74 got #N/A). Here every row ranks itself among all the student rows.
"""

import json
import os
from copy import copy

from website.grading import formula as F

LECTURE, LAB = 'lecture', 'lab'
FILES = {LECTURE: 'GRADING_SHEET_LECTURE_ONLY.xlsx', LAB: 'GRADING_SHEET_TEMPLATE_WITH_LAB.xlsx'}
DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'sheet_files')
SHEET_NAME = 'GRADING SHEET'
FORMAT = 'school-1'
FIRST, ROW_MAX, ROW_LABEL = 9, 8, 7
LAST_ROW = {LECTURE: 74, LAB: 70}                 # the last student row of the file
RANK_END = {LECTURE: 74, LAB: 70}                 # the end of the RANK and COUNTIF ranges: every student row
ROG = ('PRELIM_ROG', 'MIDTERM STANDING', 'FINAL')
INSTRUCTOR = {LECTURE: 'B49', LAB: 'B48'}          # PRELIM_ROG; the other two tabs show it with a formula
PERIOD_NAME = {'p': 'prelim', 'm': 'midterm', 'f': 'finals'}


class Col:
    __slots__ = ('key', 'letter', 'index', 'kind', 'period', 'label', 'title', 'group', 'field', 'perfect', 'extra')

    def __init__(self, key, kind, period, label, title=None, group=None, field=None, extra=False):
        self.key, self.kind, self.period, self.label, self.title, self.group, self.field = key, kind, period, label, title, group, field
        self.extra = extra
        self.letter = self.index = self.perfect = None


def _activities(kind, t):
    if kind == LAB:
        return [('%s_act%d' % (t, i), 'ACTIVITY' if t == 'f' else 'SEATWORK') for i in (1, 2, 3)]
    if t == 'f':
        return [('f_act1', 'BOOK REVIEW')] + [('f_act%d' % i, 'ACTIVITY') for i in range(2, 7)]
    return [('%s_act%d' % (t, i), 'ACTIVITY') for i in range(1, 6)]


# ---------------------------------------------------------------------------
# added columns (+ Quiz / + Act of the screen): the file has none of them; a class that uses one gets it in its
# screen and in its Excel file, right after the last column of its group (Q4-Q5 after Q3, ACT4-ACT5 of the Lab sheet
# after its 3rd activity). They are kept in the existing `grades` columns, so no migration is needed. The Lecture
# sheet already uses every activity column there is (ACT1-5, Finals ACT1-6): it gets added quizzes only.
# ---------------------------------------------------------------------------

def extra_defs(kind):
    """[(field, period, group, label)] of every column a class of this sheet may add, in the order they are added."""
    out = []
    for t in ('p', 'm', 'f'):
        out += [('%s_q%d' % (t, i), t, 'quiz', 'Q%d' % i) for i in (4, 5)]
        if kind == LAB:
            out += [('%s_act%d' % (t, i), t, 'activity', 'ACTIVITY' if t == 'f' else 'SEATWORK') for i in (4, 5)]
    return out


def all_extras(kind):
    return frozenset(f for f, _, _, _ in extra_defs(kind))


def normalize_extras(kind, fields):
    """The valid added columns of `fields`; Q5 brings Q4 (ACT5 brings ACT4): columns are added one after the other."""
    fields = set(fields or ()) & all_extras(kind)
    for f in list(fields):
        if f.endswith('5'):
            fields.add(f[:-1] + '4')
    return frozenset(fields)


# ---------------------------------------------------------------------------
# the screen: every term starts with 3 quizzes and 3 activities; + / - shows or hides the others one by one.
# "Optional" columns = the added ones above (inserted into the Excel file when used) + the Lecture sheet's own 4th and
# later activities (ACT4-ACT5, Finals ACT4-ACT6: columns of the file itself, so its Excel file does not change). An
# optional column is shown when the class uses it (a perfect score above 0 or a score); a hidden one has perfect score 0
# and no scores, so it changes no total.
# ---------------------------------------------------------------------------

BASE_COUNT = 3


def optional_defs(kind):
    """[(field, period, group, label)] of every column the screen may show or hide, in the order + shows them."""
    added = extra_defs(kind)
    out = []
    for t in ('p', 'm', 'f'):
        out += [d for d in added if d[1] == t and d[2] == 'quiz']
        own = _activities(kind, t)[BASE_COUNT:]                   # Lecture: ACT4-ACT5 (Finals ACT4-ACT6)
        out += [(f, t, 'activity', label) for f, label in own]
        out += [d for d in added if d[1] == t and d[2] == 'activity']
    return out


def used_optional(kind, cls, recs):
    """The optional columns to show: used ones, and every one before a used one of the same term and group."""
    defs = optional_defs(kind)
    used = {f for f, _, _, _ in defs
            if _max(cls, f) or any(_score(g, f, _extras_of(g)) for g in (recs or {}).values() if g is not None)}
    out = set()
    for t in ('p', 'm', 'f'):
        for group in ('quiz', 'activity'):
            seq = [f for f, p, g, _ in defs if p == t and g == group]
            last = max([i for i, f in enumerate(seq) if f in used], default=-1)
            out.update(seq[:last + 1])
    return frozenset(out)


def _extras_of(grade):
    from website.grading import labs
    return labs.scores_of(grade)


def _plan(kind, extras=frozenset()):
    cols = []
    add = lambda *a, **k: cols.append(Col(*a, **k)) or cols[-1]
    more = lambda t, group: [(f, label) for f, p, g, label in extra_defs(kind) if p == t and g == group and f in extras]
    quiz_eq = {LECTURE: {'p': 'AVE_ QUIZZES', 'm': 'A_QUIZZES', 'f': 'A_QUIZZES'}, LAB: {'p': 'Equiv', 'm': 'Equiv', 'f': 'Equiv'}}[kind]
    titles = {LECTURE: {'p': 'PG', 'm': 'MG', 'f': 'FG'}, LAB: {'p': 'PRELIM GRADE', 'm': 'Midterm Grade', 'f': 'FINAL GRADE'}}[kind]
    for t in ('p', 'm', 'f'):
        for i in (1, 2, 3):
            add('%s_q%d' % (t, i), 'score', t, 'Q%d' % i, group='quiz', field='%s_q%d' % (t, i))
        for field, label in more(t, 'quiz'):
            add(field, 'score', t, label, group='quiz', field=field, extra=True)
        add(t + '_quiz_total', 'calc', t, 'TOTAL', group='quiz')
        add(t + '_quiz_eq', 'calc', t, quiz_eq[t], group='quiz')
        add(t + '_recit', 'score', t, 'RECITATION', group='recitation', field=t + '_recit')
        for field, label in _activities(kind, t):
            add(field, 'score', t, label, group='activity', field=field)
        for field, label in more(t, 'activity'):
            add(field, 'score', t, label, group='activity', field=field, extra=True)
        add(t + '_act_total', 'calc', t, 'TOTAL ACTIVITIES/ASS', group='activity')
        add(t + '_act_eq', 'calc', t, 'Equiv' if kind == LAB else 'AVE S_T', group='activity')
        add(t + '_exam', 'score', t, 'SCORE', group='exam', field=t + '_exam')
        add(t + '_exam_eq', 'calc', t, 'Equiv', group='exam')
        if kind == LAB:
            for i in (1, 2, 3):
                add('%s_lab%d' % (t, i), 'score', t, 'LABORATORY EXERCISES', group='lab', field='%s_lab%d' % (t, i))
            add(t + '_lab_total', 'calc', t, 'TOTAL', group='lab')
            add(t + '_lab_eq', 'calc', t, 'Equiv', group='lab')
            add(t + '_prac', 'score', t, 'PRACTICAL EXAM', group='lab', field=t + '_prac')
            add(t + '_prac_eq', 'calc', t, 'Equiv', group='lab')
            add(t + '_lab_grade', 'calc', t, None, 'LAB GRADE', 'result')
            add(t + '_lec_grade', 'calc', t, None, 'LECTURE GRADE', 'result')
        add(t + '_grade', 'calc', t, None, titles[t], 'result')
        add(t + '_point', 'calc', t, None, 'GRADE POINT', 'result')
        if t == 'm':
            add('standing', 'calc', t, None, 'MIDTERM STANDING' if kind == LAB else 'M_STANDING', 'result')
            add('standing_point', 'calc', t, None, 'GRADE POINT' if kind == LAB else 'GRADING POINT', 'result')
    add('overall', 'calc', None, None, 'OVERALL GRADE' if kind == LAB else 'OVERALL', 'result')
    add('final_point', 'calc', None, None, 'FINAL COURSE GRADE', 'result')
    add('rank', 'calc', None, None, 'RANK', 'result')
    from openpyxl.utils import get_column_letter
    for i, c in enumerate(cols, 3):
        c.index, c.letter = i, get_column_letter(i)
    by = {c.key: c for c in cols}
    for c in cols:
        if c.kind == 'score':
            # the Lecture sheet divides the exam by its "points 100" cell (row 6 of the Equiv column)
            c.perfect = (by[c.period + '_exam_eq'].letter + '6') if (kind == LECTURE and c.group == 'exam') else '%s%d' % (c.letter, ROW_MAX)
    return cols


LAYOUTS = {k: _plan(k) for k in (LECTURE, LAB)}               # the columns of the file itself
BY_KEY = {k: {c.key: c for c in v} for k, v in LAYOUTS.items()}
_PLANS = {}


def layout(kind, extras=()):
    """The columns of the sheet with these added columns (see extra_defs); () = the file as it is."""
    extras = normalize_extras(kind, extras)
    if not extras:
        return LAYOUTS[kind]
    if (kind, extras) not in _PLANS:
        _PLANS[(kind, extras)] = _plan(kind, extras)
    return _PLANS[(kind, extras)]


def by_key(kind, extras=()):
    return {c.key: c for c in layout(kind, extras)}


def full_layout(kind):
    """Every column a class may have: the screen, the save and the calculation (an unused added column has perfect
    score 0 and no scores, so it changes no total)."""
    return layout(kind, all_extras(kind))


def score_cols(kind, extras=()):
    return [c for c in layout(kind, extras) if c.kind == 'score']


def score_fields(kind):
    """Every score field of the sheet, added columns included."""
    return [c.field for c in full_layout(kind) if c.kind == 'score']


def used_extras(kind, cls, recs):
    """The added columns this class uses: a perfect score above 0 or a score in any row."""
    used = set()
    for f in all_extras(kind):
        if _max(cls, f):
            used.add(f)
            continue
        if any((getattr(g, f, None) or 0) for g in (recs or {}).values()):
            used.add(f)
    return normalize_extras(kind, used)


def kind_of(lab):
    return LAB if lab else LECTURE


# ---------------------------------------------------------------------------
# the numbers (server): the same as the cells
# ---------------------------------------------------------------------------

def _max(cls, field):
    from website.grading import classes as C, labs
    if field in labs.ALL_MAX_OF:
        return labs.max_of(cls, labs.ALL_MAX_OF[field]) or 0
    return cls.maxes.get(C.MAX_OF[field]) or 0


def _score(grade, field, extra):
    if field in extra_fields():
        return extra.get(field) or 0
    return getattr(grade, field, None) or 0


def extra_fields():
    from website.grading import labs
    return set(labs.ALL_MAX_OF)


def _sum(grade, cls, fields, extra):
    return sum(_score(grade, f, extra) for f in fields), sum(_max(cls, f) for f in fields)


def parts(cls, grade, lab):
    """{'prelim': (quiz %, recitation as typed, activity %, exam %[, lab exercises %, practical %]), ...} of one row."""
    from website.grading import labs
    kind = kind_of(lab)
    extra = labs.scores_of(grade) if grade is not None else {}
    out = {}
    for t in ('p', 'm', 'f'):
        groups = {}
        for c in score_cols(kind, all_extras(kind)):
            if c.period == t:
                groups.setdefault(c.group, []).append(c.field)
        q = F.equivalent(*_sum(grade, cls, groups['quiz'], extra))
        a = F.equivalent(*_sum(grade, cls, groups['activity'], extra))
        e = F.equivalent(*_sum(grade, cls, groups['exam'], extra))
        part = (q, _score(grade, t + '_recit', extra), a, e)
        if lab:
            part += (F.equivalent(*_sum(grade, cls, ['%s_lab%d' % (t, i) for i in (1, 2, 3)], extra)),
                     F.equivalent(*_sum(grade, cls, [t + '_prac'], extra)))
        out[PERIOD_NAME[t]] = part
    return out


def row_values(definition, cls, grade, lab):
    """{column key: value} of every calculated column of a row, as the file calculates it (unrounded Equiv values)."""
    from website.grading import labs
    kind = kind_of(lab)
    extra = labs.scores_of(grade) if grade is not None else {}
    p = parts(cls, grade, lab)
    out = {}
    for t in ('p', 'm', 'f'):
        period = PERIOD_NAME[t]
        groups = {}
        for c in score_cols(kind, all_extras(kind)):
            if c.period == t:
                groups.setdefault(c.group, []).append(c.field)
        out[t + '_quiz_total'] = _sum(grade, cls, groups['quiz'], extra)[0]
        out[t + '_act_total'] = _sum(grade, cls, groups['activity'], extra)[0]
        q, _, a, e = p[period][:4]
        out[t + '_quiz_eq'] = F.transmuted(definition, 'quiz', q, period, lab)
        out[t + '_act_eq'] = F.transmuted(definition, 'activity', a, period, lab)
        out[t + '_exam_eq'] = F.transmuted(definition, 'exam', e, period, lab)
        detail = F.period_detail(definition, period, p[period], lab)
        if lab:
            out[t + '_lab_total'] = _sum(grade, cls, ['%s_lab%d' % (t, i) for i in (1, 2, 3)], extra)[0]
            out[t + '_lab_eq'] = F.transmuted(definition, 'labex', p[period][4], period, True)
            out[t + '_prac_eq'] = F.transmuted(definition, 'practical', p[period][5], period, True)
            out[t + '_lab_grade'], out[t + '_lec_grade'] = detail['lab'], detail['lecture']
        out[t + '_grade'] = detail['grade']
        out[t + '_point'] = F.grade_point(definition, detail['grade'])
    r = F.compute(definition, p, lab)
    out['standing'], out['standing_point'] = r['midterm_standing'], F.grade_point(definition, r['midterm_standing'])
    out['overall'], out['final_point'] = r['final_grade'], r['final_grade_point']
    return out


# ---------------------------------------------------------------------------
# the formulas (file)
# ---------------------------------------------------------------------------

def _n(v):
    return '%g' % v


def _pct(v):
    return '%g%%' % v


def _lookup(definition, ref):
    scale = sorted(definition['scale'], key=lambda r: r[0])
    return 'LOOKUP(%s,{%s},{%s})' % (ref, ','.join(_n(a) for a, _ in scale), ','.join(_n(b) for _, b in scale))


def _round(definition, x):
    if definition.get('rounding') == 'half_up':
        return 'ROUND(%s,0)' % x
    from website.grading.sheet import half_even
    return half_even(x)


def _equiv(definition, part, period, lab, ref, perfect):
    """'(F9/$F$8)*60+40' for a transmuted part, '(BL9/BL$8)*100' for a plain one."""
    t = definition.get('transmute') or {}
    plain = lab and part in ((definition.get('lab') or {}).get('plain') or {}).get(period, ())
    if part in (t.get('parts') or ()) and not plain:
        base = t.get('base') or 0
        return '(%s/%s)*%s+%s' % (ref, perfect, _n(100 - base), _n(base))
    return '(%s/%s)*100' % (ref, perfect)


def _weighted(terms):
    return '+'.join(('((%s*%s))' if double else '(%s*%s)') % (ref, _pct(w)) for ref, w, double in terms)


def formulas(definition, kind, r, rank_end, extras=()):
    """{column key: formula} of student row r, in the words of the file (with the class's added columns)."""
    cols = layout(kind, extras)
    by = {c.key: c for c in cols}
    at = lambda key: '%s%d' % (by[key].letter, r)
    absolute = lambda key: '$%s$%d' % (by[key].letter, ROW_MAX)
    lab = kind == LAB
    out = {}
    for t in ('p', 'm', 'f'):
        period = PERIOD_NAME[t]
        w = definition['components'][period]
        first = lambda g: [c for c in cols if c.period == t and c.group == g and c.kind == 'score']
        qs, acts = first('quiz'), first('activity')
        out[t + '_quiz_total'] = 'SUM(%s%d:%s%d)' % (qs[0].letter, r, qs[-1].letter, r)
        out[t + '_quiz_eq'] = _equiv(definition, 'quiz', period, lab, at(t + '_quiz_total'), absolute(t + '_quiz_total'))
        out[t + '_act_total'] = 'SUM(%s%d:%s%d)' % (acts[0].letter, r, acts[-1].letter, r)
        out[t + '_act_eq'] = _equiv(definition, 'activity', period, lab, at(t + '_act_total'), absolute(t + '_act_total'))
        exam_perfect = ('%s$6' % by[t + '_exam_eq'].letter) if kind == LECTURE else ('%s$%d' % (by[t + '_exam'].letter, ROW_MAX))
        out[t + '_exam_eq'] = _equiv(definition, 'exam', period, lab, at(t + '_exam'), exam_perfect)
        quiz, recit, act, exam = (at(t + '_quiz_eq'), w['quiz']), (at(t + '_recit'), w['recitation']), (at(t + '_act_eq'), w['activity']), (at(t + '_exam_eq'), w['exam'])
        if kind == LECTURE:
            order = [quiz + (False,), act + (False,), recit + (t == 'f',), exam + (False,)]
            out[t + '_grade'] = _round(definition, _weighted(order))
        else:
            lw, mix = definition['lab']['components'][period], definition['lab']['mix']
            labs = [c for c in cols if c.period == t and c.group == 'lab' and c.kind == 'score']
            out[t + '_lab_total'] = 'SUM(%s%d:%s%d)' % (labs[0].letter, r, labs[2].letter, r)
            out[t + '_lab_eq'] = _equiv(definition, 'labex', period, True, at(t + '_lab_total'), absolute(t + '_lab_total'))
            out[t + '_prac_eq'] = _equiv(definition, 'practical', period, True, at(t + '_prac'), absolute(t + '_prac'))
            out[t + '_lab_grade'] = _round(definition, _weighted([(at(t + '_lab_eq'), lw['labex'], False),
                                                                  (at(t + '_prac_eq'), lw['practical'], False),
                                                                  (at(t + '_act_eq'), lw['activity'], False)]))
            lec = [quiz, act, recit, exam] if t == 'p' else [quiz, recit, act, exam]
            out[t + '_lec_grade'] = _round(definition, _weighted([x + (False,) for x in lec]))
            mixed = [(at(t + '_lec_grade'), mix['lecture'], False), (at(t + '_lab_grade'), mix['lab'], False)]
            out[t + '_grade'] = _round(definition, _weighted(mixed if t == 'p' else mixed[::-1]))
        out[t + '_point'] = _lookup(definition, at(t + '_grade'))
    s, f = definition['standing'], definition['final']
    out['standing'] = _round(definition, _weighted([(at('p_grade'), s['prelim'], False), (at('m_grade'), s['midterm'], False)]))
    out['standing_point'] = _lookup(definition, at('standing'))
    out['overall'] = _round(definition, _weighted([(at('standing'), f['standing'], False), (at('f_grade'), f['finals'], False)]))
    out['final_point'] = _lookup(definition, at('overall'))
    c = by['overall'].letter
    out['rank'] = 'RANK(%s,$%s$%d:$%s$%d)' % (at('overall'), c, FIRST, c, rank_end)
    return {k: '=' + v for k, v in out.items()}


def fixed_cells(definition, kind, last, rank_end, extras=()):
    """{cell: formula} outside the student rows: the perfect-score totals of row 8, the Lecture exam's row 8 (= its points cell)
    and the count of 5.00 grades in row 4."""
    plan = layout(kind, extras)
    by = {c.key: c for c in plan}
    out = {}
    for t in ('p', 'm', 'f'):
        for group, total in (('quiz', '_quiz_total'), ('activity', '_act_total'), ('lab', '_lab_total')):
            cols = [c for c in plan if c.period == t and c.group == group and c.kind == 'score' and c.field[2:5] != 'pra']
            if cols:
                out['%s%d' % (by[t + total].letter, ROW_MAX)] = '=SUM(%s%d:%s%d)' % (cols[0].letter, ROW_MAX, cols[-1].letter, ROW_MAX)
        if kind == LECTURE:
            out['%s%d' % (by[t + '_exam'].letter, ROW_MAX)] = '=%s6' % by[t + '_exam_eq'].letter
    for key in ('p_point', 'standing_point', 'final_point'):
        L = by[key].letter
        out['%s4' % L] = '=COUNTIF(%s%d:%s%d,5)' % (L, FIRST, L, rank_end)
    return out


# ---------------------------------------------------------------------------
# writing
# ---------------------------------------------------------------------------

def _signer():
    from website.grading.sheet import _signer as s
    return s()


def _semester_word(semester):
    s = (semester or '').lower()
    return 'First' if s.startswith('1') else 'Second' if s.startswith('2') else 'Summer' if 'summer' in s else (semester or '')


def _col_shift(index_from, count=1):
    """A function shifting column letters at or right of `index_from` by `count`, for the refs of a formula string."""
    import re
    from openpyxl.utils import column_index_from_string, get_column_letter

    def letter(m):
        dollar, col = m.group(1), m.group(2)
        i = column_index_from_string(col)
        return dollar + (get_column_letter(i + count) if i >= index_from else col)
    ref = re.compile(r'(\$?)([A-Z]{1,3})(?=\$?\d)')
    return lambda text: ref.sub(letter, text)


def insert_extra_columns(wb, kind, extras):
    """Insert the class's added columns into the template's GRADING SHEET where its layout has them.

    openpyxl moves only the cells, so the rest is moved here: merged cells (a heading over the group grows), conditional
    formats, column widths, the freeze pane and the report tabs' references to the GRADING SHEET. The new column takes the
    look of the column on its left and its row-7 heading. The GRADING SHEET formulas are written afterwards from the
    layout, so they need no moving."""
    import re
    from openpyxl.formatting.formatting import ConditionalFormattingList
    from openpyxl.utils import column_index_from_string, get_column_letter
    from openpyxl.worksheet.cell_range import CellRange
    from openpyxl.worksheet.dimensions import DimensionHolder
    new_cols = [c for c in layout(kind, extras) if c.extra]
    if not new_cols:
        return
    ws = wb[SHEET_NAME]
    merged = [CellRange(str(r)) for r in ws.merged_cells.ranges]
    for r in merged:
        ws.unmerge_cells(str(r))
    cf = [(str(c.sqref), list(c.rules)) for c in ws.conditional_formatting]
    widths = {}                                         # {column index: (width or None, hidden)}; the file keeps ranges
    for d in list(ws.column_dimensions.values()):
        lo, hi = d.min or column_index_from_string(d.index), d.max or column_index_from_string(d.index)
        for i in range(lo, hi + 1):
            widths[i] = (d.width if d.customWidth else None, bool(d.hidden))
    others = [w for w in wb.worksheets if w.title != SHEET_NAME]
    sheet_ref = re.compile(r"('?GRADING SHEET'?!)([^,)+\-*/&=<>^ ]+)", re.I)
    for c in new_cols:                                   # left to right: each index is already its final place
        idx = c.index
        shift = _col_shift(idx)
        ws.insert_cols(idx)
        top = max(ws.max_row, LAST_ROW[kind])
        for r in range(1, top + 1):
            src = ws.cell(row=r, column=idx - 1)
            if src.has_style:
                ws.cell(row=r, column=idx)._style = copy(src._style)
        ws.cell(row=ROW_LABEL, column=idx, value=c.label)
        for r in merged:
            if r.min_col >= idx:
                r.shift(col_shift=1)
            elif r.min_col < idx <= r.max_col:
                r.expand(right=1)
        cf = [(' '.join(str(_shift_range(CellRange(x), idx)) for x in sq.split()), rules) for sq, rules in cf]
        widths = {(i + 1 if i >= idx else i): w for i, w in widths.items()}
        widths[idx] = widths.get(idx - 1, (None, False))
        if ws.freeze_panes:
            ws.freeze_panes = shift(ws.freeze_panes)
        for other in others:
            for row in other.iter_rows():
                for cell in row:
                    if isinstance(cell.value, str) and cell.value.startswith('=') and 'GRADING' in cell.value.upper():
                        cell.value = sheet_ref.sub(lambda m: m.group(1) + shift(m.group(2)), cell.value)
    for r in merged:
        ws.merge_cells(str(r))
    ws.conditional_formatting = ConditionalFormattingList()
    for sq, rules in cf:
        for rule in rules:
            ws.conditional_formatting.add(sq, rule)
    ws.column_dimensions = DimensionHolder(worksheet=ws, default_factory=ws._add_column)
    for i, (width, hidden) in sorted(widths.items()):
        if width is None and not hidden:
            continue
        d = ws.column_dimensions[get_column_letter(i)]
        d.min = d.max = i
        if width is not None:
            d.width = width
        d.hidden = hidden


def _shift_range(r, idx):
    if r.min_col >= idx:
        r.shift(col_shift=1)
    elif r.min_col < idx <= r.max_col:
        r.expand(right=1)
    return r


def plan_rows(students):
    """[[row, student id]]: one row a student, in the order of the class list (no IRREGULAR heading: the report tabs
    number every row as a student)."""
    return [[FIRST + i, s.applicant_id] for i, s in enumerate(students)]


def write(cls, students, recs, version, include_scores, teacher_name=''):
    """The class's sheet as a workbook (openpyxl), filled in and signed."""
    from openpyxl import load_workbook
    from openpyxl.styles import Protection
    from openpyxl.worksheet.datavalidation import DataValidation
    from website.grading import labs
    from website.grading.sheet import META, _clean, cells_hash, definition_hash
    definition = version.definition
    lab = bool(F.has_lab(definition) and cls.is_lab)
    kind = kind_of(lab)
    labs.load(recs.values())
    extras = used_extras(kind, cls, recs)
    wb = load_workbook(os.path.join(DIR, FILES[kind]))
    insert_extra_columns(wb, kind, extras)
    ws = wb[SHEET_NAME]
    rows = plan_rows(students)
    last_student = rows[-1][0] if rows else FIRST - 1
    last = max(LAST_ROW[kind], last_student)
    rank_end = max(RANK_END[kind], last_student)
    cols, by = layout(kind, extras), by_key(kind, extras)

    subject = cls.subject
    section = '%s %s' % (cls.section.program.program_code if cls.section.program else '', cls.section.name)
    ws['A4'] = _clean('COURSE CODE/DESCRIPTION: %s - %s' % (subject.subject_code, subject.subject_title))
    ws['A6'] = _clean('COURSE/SECTION : %s' % section.strip())

    # rows below the file's last row (a class bigger than the file): the look of the last row
    for r in range(LAST_ROW[kind] + 1, last + 1):
        for c in range(1, by['rank'].index + 1):
            src = ws.cell(row=LAST_ROW[kind], column=c)
            ws.cell(row=r, column=c)._style = copy(src._style)
        ws.cell(row=r, column=1, value=r - FIRST + 1)
        ws.row_dimensions[r].height = ws.row_dimensions[LAST_ROW[kind]].height

    expected = {}
    for r in range(FIRST, last + 1):
        for key, f in formulas(definition, kind, r, rank_end, extras).items():
            expected['%s%d' % (by[key].letter, r)] = f
    expected.update(fixed_cells(definition, kind, last, rank_end, extras))
    for cell, f in expected.items():
        ws[cell] = f

    unlocked = Protection(locked=False)
    perfect_cells = []
    for c in score_cols(kind, extras):
        ws[c.perfect] = int(_max(cls, c.field))
        ws[c.perfect].protection = unlocked
        perfect_cells.append(c.perfect)
    people = {s.applicant_id: s for s in students}
    planned = dict((r, who) for r, who in rows)
    for r in range(FIRST, last + 1):
        who = planned.get(r)
        s, g = people.get(who), recs.get(who)
        name_cell = ws.cell(row=r, column=2, value=_clean(s.name) if s is not None else None)
        name_cell.data_type = 's'
        extra = labs.scores_of(g) if g is not None else {}
        for c in score_cols(kind, extras):
            value = None
            if include_scores and g is not None:
                value = extra.get(c.field) if c.field in extra_fields() else getattr(g, c.field, None)
            cell = ws.cell(row=r, column=c.index, value=value)
            cell.protection = unlocked
    for c in score_cols(kind, extras):
        dv = DataValidation(type='decimal', operator='between', formula1='0', formula2='$%s$%s' % tuple(_split(c.perfect)),
                            allow_blank=True)
        dv.errorTitle, dv.error = 'Score', 'Enter a number from 0 to the perfect score.'
        ws.add_data_validation(dv)
        dv.add('%s%d:%s%d' % (c.letter, FIRST, c.letter, last))

    # the report tabs: the class, the term and the teacher (the Program Chair and Dean lines are left to be written in)
    rog = wb['PRELIM_ROG']
    term = cls.term
    rog['C7'] = _clean((teacher_name or '').upper())
    rog['L7'] = _semester_word(getattr(term, 'semester', ''))
    rog['P7'] = getattr(term, 'year_name', '') or ''
    rog['D8'] = _clean('%s - %s' % (subject.subject_code, subject.subject_title))
    rog['P8'] = float(subject.units) if getattr(subject, 'units', None) is not None else None
    rog['D9'] = _clean(section.strip())
    rog[INSTRUCTOR[kind]] = _clean(teacher_name or '')

    p = ws.protection
    p.sheet, p.formatColumns, p.formatRows, p.formatCells = True, False, False, False
    meta = {'format': FORMAT, 'kind': kind, 'faculty': cls.key[0], 'subject': cls.key[1], 'section': cls.key[2],
            'term': getattr(term, 'id', None), 'class': cls.label,
            'term_label': '%s %s' % (term.semester, term.year_name) if term is not None else '',
            'formula': version.label, 'definition': F.normalized(definition), 'definition_hash': definition_hash(definition),
            'cells_hash': cells_hash(expected), 'maxes': {c.field: int(_max(cls, c.field)) for c in score_cols(kind, extras)},
            'plan': {'rows': rows, 'last': last, 'rank_end': rank_end}}
    if extras:              # a file without added columns keeps the meta of before (older files stay valid)
        meta['extras'] = sorted(extras)
    m = wb.create_sheet(META)
    m.sheet_state = 'veryHidden'
    raw = _signer().sign(json.dumps(meta, sort_keys=True).encode()).decode()
    for i in range(0, len(raw), 30000):
        m.cell(row=i // 30000 + 1, column=1, value=raw[i:i + 30000])
    m.protection.sheet = True
    wb.active = wb.worksheets.index(ws)
    wb.calculation.fullCalcOnLoad = True
    return wb


def _split(cell):
    from openpyxl.utils.cell import coordinate_from_string
    letter, row = coordinate_from_string(cell)
    return letter, row


# ---------------------------------------------------------------------------
# reading back
# ---------------------------------------------------------------------------

def is_school_file(wb):
    return SHEET_NAME in wb.sheetnames


def read_meta(wb):
    """The signed plan; None = no hidden sheet; False = changed or of another format."""
    from itsdangerous import BadSignature
    from website.grading.sheet import META
    if META not in wb.sheetnames:
        return None
    raw = ''.join(str(r[0]) for r in wb[META].iter_rows(min_row=1, max_row=50, max_col=1, values_only=True) if r and r[0] is not None)
    try:
        meta = json.loads(_signer().unsign(raw.encode()).decode())
        return meta if meta.get('format') == FORMAT else False
    except (BadSignature, ValueError, AttributeError):
        return False


def file_kind(ws):
    """'lecture' / 'lab' from the headings of a GRADING SHEET tab (a file without the hidden sheet)."""
    for kind in (LAB, LECTURE):
        labels = [ws['%s%d' % (c.letter, ROW_LABEL)].value for c in score_cols(kind)]
        if all(str(v or '').strip().upper() == c.label for v, c in zip(labels, score_cols(kind))):
            return kind
    return None


def inspect(ws, wb, cls, version):
    """As sheet.inspect: {'status', 'message', 'cells', 'meta', 'block', 'kind'}."""
    from website.grading import sheet as S
    meta = read_meta(wb)
    lab = bool(F.has_lab(version.definition) and cls.is_lab)
    want = kind_of(lab)

    def out(status, message='', cells=(), block=False, kind=None):
        return {'status': status, 'message': message, 'cells': list(cells), 'meta': meta or None, 'block': block, 'kind': kind or want}
    if meta is None:
        kind = file_kind(ws)
        if kind is None:
            return out(S.TAMPERED, 'This is not the school grading sheet of the system (the column headings were changed).', block=True)
        if kind != want:
            return out(S.STALE, _wrong_kind(kind, want), block=True, kind=kind)
        return out(S.OLDER, kind=kind)
    if meta is False:
        return out(S.TAMPERED, 'The hidden control sheet of the file was changed.')
    if (meta['faculty'], meta['subject'], meta['section']) != cls.key:
        return out(S.STALE, 'This file was downloaded for another class: %s.' % meta['class'], block=True)
    if meta['term'] != getattr(cls.term, 'id', None):
        return out(S.STALE, 'This file was downloaded for another term: %s.' % meta['term_label'], block=True)
    if meta['kind'] != want:
        return out(S.STALE, _wrong_kind(meta['kind'], want), block=True, kind=meta['kind'])
    extras = meta.get('extras') or ()
    by = by_key(meta['kind'], extras)
    expected = {}
    for r in range(FIRST, meta['plan']['last'] + 1):
        for key, f in formulas(meta['definition'], meta['kind'], r, meta['plan']['rank_end'], extras).items():
            expected['%s%d' % (by[key].letter, r)] = f
    expected.update(fixed_cells(meta['definition'], meta['kind'], meta['plan']['last'], meta['plan']['rank_end'], extras))
    if meta['cells_hash'] != S.cells_hash(expected):
        return out(S.STALE, 'This file was made by an earlier version of the system.')
    changed = [cell for cell, f in expected.items() if S._plain(ws[cell].value) != S._plain(f)]
    if changed:
        return out(S.TAMPERED, '%d formula cell%s changed: %s%s.' % (
            len(changed), ' was' if len(changed) == 1 else 's were', ', '.join(changed[:10]),
            ' and %d more' % (len(changed) - 10) if len(changed) > 10 else ''), changed)
    if meta['definition_hash'] != S.definition_hash(version.definition):
        return out(S.STALE, 'This file was made with %s. The grading formula in force now is %s.' % (meta['formula'], version.label))
    return out(S.OK)


def _wrong_kind(have, want):
    name = {LECTURE: 'Lecture only', LAB: 'with Laboratory'}
    return ('This file is the %s grading sheet, but this class uses the %s sheet. Nothing was imported. Download a fresh '
            'template.' % (name[have], name[want]))


def read(ws_values, kind, meta):
    """(perfect scores {field: raw}, [(row, name, {field: raw})]) of a filled-in sheet (cached values)."""
    cols = score_cols(kind, (meta or {}).get('extras') or ())
    perfect = {c.field: ws_values[c.perfect].value for c in cols}
    last = (meta or {}).get('plan', {}).get('last') or max(LAST_ROW[kind], ws_values.max_row)
    rows = []
    for r in range(FIRST, last + 1):
        name = ws_values.cell(row=r, column=2).value
        scores = {c.field: ws_values.cell(row=r, column=c.index).value for c in cols}
        if (name is None or not str(name).strip()) and all(v in (None, '') for v in scores.values()):
            continue
        rows.append((r, '' if name is None else str(name).strip(), scores))
    return perfect, rows


# ---------------------------------------------------------------------------
# the screen: the same columns as the file
# ---------------------------------------------------------------------------

PERIOD_CSS = {'p': 'bg-prelim-head', 'm': 'bg-mid-head', 'f': 'bg-fin-head'}
PERIOD_TITLE = {'p': 'PRELIM', 'm': 'MIDTERM', 'f': 'FINALS'}


def screen_header(definition, kind, extras=()):
    """Four heading rows [(text, colspan, rowspan, css, keys)] over the columns of the layout (the name column apart);
    `keys` = the columns a heading is over, so the screen can resize it when an added column is shown or hidden."""
    cols = layout(kind, extras)
    rows = [[], [], [], []]
    lab = kind == LAB
    for t in ('p', 'm', 'f'):
        period = PERIOD_NAME[t]
        w = definition['components'][period]
        pc = [c for c in cols if c.period == t]
        rows[0].append(('%s (%s Q, %s R, %s A, %s E)' % (PERIOD_TITLE[t], F.percent_label(w['quiz']), F.percent_label(w['recitation']),
                                                         F.percent_label(w['activity']), F.percent_label(w['exam'])), len(pc), 1, PERIOD_CSS[t],
                        [c.key for c in pc]))
        bucket = lambda c: 'result' if c.group == 'result' else 'lab' if c.group == 'lab' else 'exam' if c.group == 'exam' else 'standing'
        i = 0
        while i < len(pc):
            b = bucket(pc[i])
            if b == 'result':
                rows[1].append((pc[i].title, 1, 3, 'col-lab' if pc[i].key.endswith(('lab_grade', 'lec_grade')) else 'col-blue',
                                [pc[i].key]))
                i += 1
                continue
            j = i
            while j < len(pc) and bucket(pc[j]) == b:
                j += 1
            text = {'standing': 'LECTURE CLASSES' if lab else 'CLASS STANDING', 'exam': '%s EXAM' % PERIOD_TITLE[t],
                    'lab': 'LABORATORY CLASSES'}[b]
            rows[1].append((text, j - i, 1, 'bg-lab-head' if b == 'lab' else '', [c.key for c in pc[i:j]]))
            for keys, label in _percent_groups(definition, period, pc[i:j], lab):
                rows[2].append((label, len(keys), 1, 'bg-lab-sub' if b == 'lab' else 'bg-orange-sub', keys))
            rows[3] += [(c.label, 1, 1, 'bg-lab-sub' if b == 'lab' else '', [c.key]) for c in pc[i:j]]
            i = j
    for c in cols:
        if c.period is None:
            rows[0].append((c.title, 1, 4, 'col-green' if c.key == 'final_point' else 'col-blue', [c.key]))
    return rows


def _percent_groups(definition, period, cols, lab):
    """[(column keys, label)] of the percentage row over a run of columns."""
    w = definition['components'][period]
    lw = (definition.get('lab') or {}).get('components', {}).get(period, {})
    out, i = [], 0
    while i < len(cols):
        g = cols[i].group
        j = i
        while j < len(cols) and cols[j].group == g and not (g == 'lab' and cols[j].key.endswith('_prac') and j > i):
            j += 1
        if g == 'lab':
            label = F.percent_label(lw.get('practical' if cols[i].key.endswith('_prac') else 'labex', 0))
        else:
            label = {'quiz': F.percent_label(w['quiz']), 'recitation': F.percent_label(w['recitation']),
                     'activity': F.percent_label(w['activity']), 'exam': F.percent_label(w['exam'])}[g]
        out.append(([c.key for c in cols[i:j]], label))
        i = j
    return out


def perfect_name(field):
    """The form name of a perfect-score input (the names of the older screen: p_max_q1, p_max_r, p_max_e, p_max_lab1 ...)."""
    from website.grading import classes as C, labs
    if field in labs.ALL_MAX_OF:
        return labs.ALL_MAX_OF[field]
    m = C.MAX_OF[field]
    return m[:-4] + 'e' if m.endswith('_exam') else m


def shown(value):
    """A calculated value as the file shows it: whole numbers without decimals, others with up to two."""
    if value is None:
        return ''
    if abs(value - round(value)) < 1e-9:
        return '%d' % round(value)
    return ('%.2f' % value).rstrip('0').rstrip('.')


def screen(definition, cls, students, recs):
    """What the class-record screen needs to show the school sheet: header rows, perfect-score row, and per student the
    calculated cells as the file calculates them."""
    from website.grading import labs
    lab = bool(F.has_lab(definition) and cls.is_lab)
    kind = kind_of(lab)
    labs.load(recs.values())
    extras = all_extras(kind)                    # every column; the added ones the class does not use start hidden
    cols = layout(kind, extras)
    perfect = []
    for c in cols:
        if c.kind == 'score':
            perfect.append(('input', perfect_name(c.field), int(_max(cls, c.field))))
        elif c.key.endswith(('_quiz_total', '_act_total', '_lab_total')):
            group = {'_quiz_total': 'quiz', '_act_total': 'activity', '_lab_total': 'lab'}[c.key[1:]]
            perfect.append(('total', None, int(sum(_max(cls, x.field) for x in cols if x.period == c.period and x.group == group
                                                   and x.kind == 'score' and not x.key.endswith('_prac')))))
        elif c.key.endswith('_point'):
            perfect.append(('fixed', None, '1.00'))
        elif c.key == 'rank':
            perfect.append(('fixed', None, '1'))
        else:
            perfect.append(('fixed', None, '100'))
    rows = {}
    for s in students:
        g = recs.get(s.applicant_id)
        if g is None:
            rows[s.applicant_id] = {}
            continue
        values = row_values(definition, cls, g, lab)
        out = {}
        for c in cols:
            if c.kind == 'score':
                v = labs.scores_of(g).get(c.field) if c.field in extra_fields() else getattr(g, c.field, None)
                out[c.key] = '' if v is None else '%g' % v
            elif c.key in values:
                v = values[c.key]
                out[c.key] = '%.2f' % v if c.key.endswith('_point') else shown(v)
        rows[s.applicant_id] = out
    return {'kind': kind, 'lab': lab, 'cols': cols, 'header': screen_header(definition, kind, extras), 'perfect': perfect, 'rows': rows,
            'used': used_optional(kind, cls, recs),
            'extra_defs': optional_defs(kind),           # every column + / - shows or hides (see optional_defs)
            'title': 'Lecture only' if kind == LECTURE else 'with Laboratory'}
