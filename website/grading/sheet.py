"""2026-12-I (3.2, 3.3): the class record as an Excel file that looks and calculates like the screen.

`LAYOUT` is the column plan of grade_management.html: for Prelim, Midterm and Finals the class standing (Quiz 1-5,
Recitation, Activity 1-5), the exam and the results. `write()` draws it; the Template and the Export are the same file, with
or without scores. Every computed cell is a real Excel formula built from the formula VERSION of the class (weights and scale
are data, website/grading/formula.py), so the file shows the result the server will store.

Rounding. Python's round() sends an exact .5 to the even number (74.5 -> 74, 75.5 -> 76); Excel's ROUND() does not. The sheet
does not use ROUND(): `half_even()` writes the same rule with INT and MOD, and works on the same unrounded value (five hidden
columns at the right), added in the same order as formula.period_grade(). tests/test_2026_12_i_excel.py recalculates the file
with LibreOffice and compares it with the server over a grid that includes every exact half.

Integrity. A hidden sheet holds what the file was made for (class, term, formula, perfect scores, row plan), signed with the
server's key. `inspect()` builds the protected cells again from that plan and compares them one by one. Locked cells only
deter; the comparison is the check. Nothing calculated in the file is ever used: only raw scores (and perfect scores the
teacher changed) are imported and the server computes the results.

Row 8 (hidden) holds the column names of the older template, so the importer finds its columns by name in every template ever
downloaded, and an older version of the program can read this file too.

2026-12 (Lecture / Laboratory sheets). A class of a subject with Laboratory, under a version with the Laboratory part, gets the
LAB layout: after each period's exam, Lab Exercises 1-3, their total and Equiv, the Practical Exam and its Equiv, the LAB GRADE and
the LECTURE GRADE (GRADING_SHEET_TEMPLATE_LAB.xlsx). A version that transmutes writes "pct * 60 / 100 + 40" for those parts, and a
'half_up' version rounds with Excel's ROUND(), which is what the school's sheets do. The plan in the hidden sheet says which layout
the file has; a Lecture file is refused for a Lab class and the other way round.
"""

import hashlib
import json
import zipfile

from website.grading import classes as C, formula as F

META = '_PGPC_META'
FORMAT = 2
FLAG, CHECK_FLAG = 'i2_sheet_like_screen', 'i2_template_integrity'
POLICY_KEY = 'grade_import_policy'                    # 'block' (default) or 'warn'
ROW_GROUP, ROW_PART, ROW_PCT, ROW_LABEL, ROW_NAMES, ROW_MAX, FIRST = 4, 5, 6, 7, 8, 9, 10
MAX_FILE, MAX_UNPACKED, MAX_ROWS = 5 * 1024 * 1024, 25 * 1024 * 1024, 2000

OK, TAMPERED, STALE, OLDER = 'ok', 'tampered', 'stale', 'older'
PERFECT = 'PERFECT:'

_ACTS = {'p': ('SW/ACT1', 'ACT2', 'ACT3', 'ACT4', 'ACT5'), 'm': ('BOOK REVIEW', 'ACTIVITY', 'ACTIVITY', 'ACT 4', 'ACT 5')}
_ACTS['f'] = _ACTS['m']
_TEXT = {'p': ('AVE_Q', 'RECIT', 'TOT_ACT', 'EXAM'), 'm': ('AVE_QUIZZES', 'RECITATION', 'TOT_ACT/ASS', 'EXAM SCORE')}
_TEXT['f'] = _TEXT['m']
# key, label on the screen, colour of the column, constant of the PERFECT row
_RESULTS = {'p': (('prelim_grade', 'PG', 'blue'), ('prelim_point', 'GRADE POINT', 'blue')),
            'm': (('midterm_grade', 'MG', 'green'), ('midterm_point', 'GRADE POINT', 'green'),
                  ('midterm_standing', 'M_STANDING', 'blue'), ('standing_point', 'GRADING POINT', 'green')),
            'f': (('final_term_grade', 'FG', 'blue'), ('finals_point', 'GRADE POINT', 'blue'),
                  ('final_grade', 'OVER ALL', 'blue'), ('final_grade_point', 'FINAL GRADE', 'green'))}


class Col:
    def __init__(self, key, label, kind, period=None, style=None):
        self.key, self.label, self.kind, self.period, self.style = key, label, kind, period, style      # kind: text | score | calc | hidden
        self.index = self.letter = None


def _plan(lab=False):
    cols = [Col('id', 'STUDENT ID', 'text'), Col('name', 'STUDENT NAME', 'text')]
    for _, _, t in F.PERIODS:
        ave, recit, tot, exam = _TEXT[t]
        cols += [Col('%s_q%d' % (t, i), 'Q%d' % i, 'score', t) for i in range(1, 6)]
        cols += [Col(t + '_quiz_total', 'TOT', 'calc', t), Col(t + '_quiz_pct', ave, 'calc', t), Col(t + '_recit', recit, 'score', t)]
        cols += [Col('%s_act%d' % (t, i), _ACTS[t][i - 1], 'score', t) for i in range(1, 6)]
        cols += [Col(t + '_act_total', tot, 'calc', t), Col(t + '_act_pct', 'AVE', 'calc', t), Col(t + '_exam', exam, 'score', t),
                 Col(t + '_exam_pct', 'Equiv', 'calc', t)]
        if lab:
            cols += [Col('%s_lab%d' % (t, i), 'LAB EX %d' % i, 'score', t) for i in (1, 2, 3)]
            cols += [Col(t + '_lab_total', 'TOTAL', 'calc', t), Col(t + '_lab_pct', 'Equiv', 'calc', t), Col(t + '_prac', 'PRACTICAL EXAM', 'score', t),
                     Col(t + '_prac_pct', 'Equiv', 'calc', t), Col(t + '_lab_grade', 'LAB GRADE', 'calc', t, 'lab'),
                     Col(t + '_lec_grade', 'LECTURE GRADE', 'calc', t, 'lab')]
        cols += [Col(k, label, 'calc', None, colour) for k, label, colour in _RESULTS[t]]
    cols.append(Col('rank', 'RANK', 'calc'))
    cols += [Col('x_' + k, 'exact ' + k, 'hidden') for k in ('prelim_grade', 'midterm_grade', 'midterm_standing', 'final_term_grade', 'final_grade')]
    from openpyxl.utils import get_column_letter
    for i, c in enumerate(cols, 1):
        c.index, c.letter = i, get_column_letter(i)
    return cols


LAYOUT = _plan()
BY_KEY = {c.key: c for c in LAYOUT}
COMPUTED = [c for c in LAYOUT if c.kind in ('calc', 'hidden')]
SCORES = [c for c in LAYOUT if c.kind == 'score']
LAB_LAYOUT = _plan(lab=True)
LAB_BY_KEY = {c.key: c for c in LAB_LAYOUT}
LAB_SCORES = [c for c in LAB_LAYOUT if c.kind == 'score']


def layout(lab=False):
    """(columns, {key: column}, score columns) of the Lecture or the Laboratory sheet."""
    return (LAB_LAYOUT, LAB_BY_KEY, LAB_SCORES) if lab else (LAYOUT, BY_KEY, SCORES)


def is_lab_sheet(cls, definition):
    return bool(F.has_lab(definition) and getattr(cls, 'is_lab', False))


def max_field(key):
    """The perfect-score field of a score column (p_q1 -> p_max_q1, p_lab1 -> p_max_lab1)."""
    from website.grading import labs
    return labs.LAB_MAX_OF.get(key) or C.MAX_OF[key]


def machine_label(col):
    """Row 8: 'PRELIM QUIZ 1' ... as in the older template; 'CALC ...' for a computed column."""
    if col.kind == 'text':
        return col.label
    if col.kind == 'score':
        t, rest = col.key.split('_', 1)
        name = ({'recit': 'RECITATION', 'exam': 'EXAM', 'prac': 'PRACTICAL EXAM'}.get(rest)
                or ('LAB EXERCISE ' + rest[3:] if rest.startswith('lab') else 'QUIZ ' + rest[1:] if rest[0] == 'q' else 'ACTIVITY ' + rest[3:]))
        return '%s %s' % ({'p': 'PRELIM', 'm': 'MIDTERM', 'f': 'FINALS'}[t], name)
    return 'CALC ' + col.key.upper()


# ---------------------------------------------------------------------------
# formulas
# ---------------------------------------------------------------------------

def _num(v):
    return '%g' % v


def half_even(x):
    """Python's round() of a value >= 0, in Excel.

    A spreadsheet treats two numbers that differ only in the last digits as equal, but 54.50000000000001 (54.5 / 100 * 100 in
    binary) is above the half for the server. Twice the fraction is 1 at an exact half; the 64th power moves everything else
    far enough from 1 to be seen."""
    return 'INT(%s)+IF((2*(%s-INT(%s)))^64>1,1,IF((2*(%s-INT(%s)))^64<1,0,MOD(INT(%s),2)))' % ((x,) * 6)


def _scale(definition, ref):
    out = _num(definition['scale'][-1][1])
    for start, point in reversed(definition['scale'][:-1]):
        out = 'IF(%s>=%s,%s,%s)' % (ref, _num(start), _num(point), out)
    return out


def _rounding(definition):
    """The ROUND of a version, in Excel: ROUND() for 'half_up' (the grading sheets), else Python's half-even."""
    if definition.get('rounding') == 'half_up':
        return lambda x: 'ROUND(%s,0)' % x
    return half_even


def _transmuted(definition, part, pct):
    t = definition.get('transmute') or {}
    if part not in (t.get('parts') or ()):
        return pct
    base = t.get('base') or 0
    return '(%s*%s/100+%s)' % (pct, _num(100 - base), _num(base))


def formulas(definition, row, first, last, lab=False):
    """{column key: formula} of one student row. Only + - * / ^ IF INT MOD N RANK ROUND: the same in Excel, LibreOffice and
    Google Sheets."""
    by_key = layout(lab)[1]
    at = lambda key: by_key[key].letter + str(row)
    top = lambda key: '%s$%d' % (by_key[key].letter, ROW_MAX)
    rnd = _rounding(definition)
    out = {}

    def pct(raw, perfect):
        return 'IF(%s>0,N(%s)/%s*100,0)' % (top(perfect), at(raw), top(perfect))
    for period, _, t in F.PERIODS:
        for kind, n in (('quiz', 'q'), ('act', 'act')):
            out['%s_%s_total' % (t, kind)] = '+'.join('N(%s)' % at('%s_%s%d' % (t, n, i)) for i in range(1, 6))
        parts = {'quiz': pct(t + '_quiz_total', t + '_quiz_total'), 'recitation': pct(t + '_recit', t + '_recit'),
                 'activity': pct(t + '_act_total', t + '_act_total'), 'exam': pct(t + '_exam', t + '_exam')}
        parts = {k: _transmuted(definition, k, v) for k, v in parts.items()}
        for part, key in (('quiz', 'quiz'), ('activity', 'act'), ('exam', 'exam')):
            out['%s_%s_pct' % (t, key)] = half_even(parts[part])
        w = definition['components'][period]
        grade = {'p': 'prelim_grade', 'm': 'midterm_grade', 'f': 'final_term_grade'}[t]
        lecture = '+'.join('(%s*(%s/100))' % (parts[k], _num(w[k])) for k in ('quiz', 'recitation', 'activity', 'exam'))
        if lab:
            out[t + '_lab_total'] = '+'.join('N(%s)' % at('%s_lab%d' % (t, i)) for i in (1, 2, 3))
            labex = _transmuted(definition, 'labex', pct(t + '_lab_total', t + '_lab_total'))
            prac = _transmuted(definition, 'practical', pct(t + '_prac', t + '_prac'))
            out[t + '_lab_pct'], out[t + '_prac_pct'] = half_even(labex), half_even(prac)
            lw, mix = definition['lab']['components'][period], definition['lab']['mix']
            out[t + '_lab_grade'] = rnd('(%s*(%s/100))+(%s*(%s/100))+(%s*(%s/100))' % (
                labex, _num(lw['labex']), prac, _num(lw['practical']), parts['activity'], _num(lw['activity'])))
            out[t + '_lec_grade'] = rnd(lecture)
            out['x_' + grade] = '(%s*(%s/100))+(%s*(%s/100))' % (at(t + '_lec_grade'), _num(mix['lecture']), at(t + '_lab_grade'), _num(mix['lab']))
        else:
            out['x_' + grade] = lecture
    s, f = definition['standing'], definition['final']
    out['x_midterm_standing'] = '(%s*(%s/100))+(%s*(%s/100))' % (at('prelim_grade'), _num(s['prelim']), at('midterm_grade'), _num(s['midterm']))
    out['x_final_grade'] = '(%s*(%s/100))+(%s*(%s/100))' % (at('midterm_standing'), _num(f['standing']), at('final_term_grade'), _num(f['finals']))
    for key, point in (('prelim_grade', 'prelim_point'), ('midterm_grade', 'midterm_point'), ('midterm_standing', 'standing_point'),
                       ('final_term_grade', 'finals_point'), ('final_grade', 'final_grade_point')):
        out[key] = rnd(at('x_' + key))
        out[point] = _scale(definition, at(key))
    c = by_key['final_grade'].letter
    out['rank'] = 'IF(%s>0,RANK(%s,%s$%d:%s$%d),"")' % (at('final_grade'), at('final_grade'), c, first, c, last)
    return {k: '=' + v for k, v in out.items()}


def perfect_row(lab=False):
    """{column key: text, number or formula} of the PERFECT row, without the perfect scores themselves."""
    by_key = layout(lab)[1]
    out = {'name': PERFECT, 'rank': 1}
    for _, _, t in F.PERIODS:
        for kind, n in (('quiz', 'q'), ('act', 'act')):
            out['%s_%s_total' % (t, kind)] = '=' + '+'.join('N(%s%d)' % (by_key['%s_%s%d' % (t, n, i)].letter, ROW_MAX) for i in range(1, 6))
        out.update({t + '_quiz_pct': 100, t + '_act_pct': 100, t + '_exam_pct': 100})
        if lab:
            out[t + '_lab_total'] = '=' + '+'.join('N(%s%d)' % (by_key['%s_lab%d' % (t, i)].letter, ROW_MAX) for i in (1, 2, 3))
            out.update({t + '_lab_pct': 100, t + '_prac_pct': 100, t + '_lab_grade': 100, t + '_lec_grade': 100})
        for k, label, _ in _RESULTS[t]:
            out[k] = 5 if k.endswith('point') else 100
    return out


def headers(definition, lab=False):
    """[(row, first column key, last column key, text, style)]: the four heading rows of the screen."""
    pct = lambda period, part: F.percent_label(definition['components'][period][part])
    out = []
    for period, label, t in F.PERIODS:
        w = [pct(period, p) for p, _ in F.PARTS]
        out += [(ROW_GROUP, t + '_q1', t + ('_lec_grade' if lab else '_exam_pct'), '%s (%s Q, %s R, %s A, %s E)' % ((label.upper(),) + tuple(w)), period),
                (ROW_PART, t + '_q1', t + '_act_pct', 'CLASS STANDING', None),
                (ROW_PART, t + '_exam', t + '_exam_pct', {'p': 'PRELIM EXAM', 'm': 'MIDTERM EXAM', 'f': 'FINAL EXAM'}[t], None),
                (ROW_PCT, t + '_q1', t + '_quiz_pct', w[0], 'orange'), (ROW_PCT, t + '_recit', t + '_recit', w[1], 'orange'),
                (ROW_PCT, t + '_act1', t + '_act_pct', w[2], 'orange'), (ROW_PCT, t + '_exam', t + '_exam_pct', 'points 100', None)]
        if lab:
            lw, mix = definition['lab']['components'][period], definition['lab']['mix']
            out += [(ROW_PART, t + '_lab1', t + '_lec_grade', 'LABORATORY', 'lab'),
                    (ROW_PCT, t + '_lab1', t + '_lab_pct', F.percent_label(lw['labex']), 'lab'),
                    (ROW_PCT, t + '_prac', t + '_prac_pct', F.percent_label(lw['practical']), 'lab'),
                    (ROW_PCT, t + '_lab_grade', t + '_lec_grade', 'LAB %s · LEC %s' % (F.percent_label(mix['lab']), F.percent_label(mix['lecture'])), 'lab')]
    return out


def ranks(recs, students):
    """{student id: rank} by the final grade; a student without a grade has none. Equal grades share a rank (as RANK does)."""
    score = {s.applicant_id: (recs[s.applicant_id].final_grade or 0) for s in students if s.applicant_id in recs}
    values = sorted((v for v in score.values() if v > 0), reverse=True)
    return {k: values.index(v) + 1 for k, v in score.items() if v > 0}


def expected(definition, plan):
    """{cell: formula or constant} of every protected cell of a file with this row plan."""
    lab = bool(plan.get('lab'))
    cols, by_key, _ = layout(lab)
    out = {}
    rows = [r for r, _ in plan['rows']]
    for r, who in plan['rows']:
        if who:
            for key, f in formulas(definition, r, FIRST, plan['last'], lab).items():
                out['%s%d' % (by_key[key].letter, r)] = f
    if rows:
        for key, v in perfect_row(lab).items():
            out['%s%d' % (by_key[key].letter, ROW_MAX)] = v
    for row, a, _, text, _ in headers(definition, lab):
        out['%s%d' % (by_key[a].letter, row)] = text
    for c in cols:
        out['%s%d' % (c.letter, ROW_NAMES)] = machine_label(c)
        if c.kind != 'hidden':
            out['%s%d' % (c.letter, ROW_GROUP if c.kind == 'text' or c.period is None else ROW_LABEL)] = c.label
    return out


# ---------------------------------------------------------------------------
# writing
# ---------------------------------------------------------------------------

def definition_hash(definition):
    return hashlib.sha256(json.dumps(F.normalized(definition), sort_keys=True).encode()).hexdigest()


def cells_hash(cells):
    return hashlib.sha256(json.dumps(cells, sort_keys=True).encode()).hexdigest()


def _signer():
    from flask import current_app
    from itsdangerous import Signer
    return Signer(current_app.config['SECRET_KEY'], salt='grade-sheet')


def meta_of(cls, version, plan, cells):
    fid, sid, sec = cls.key
    return {'format': FORMAT, 'faculty': fid, 'subject': sid, 'section': sec, 'term': getattr(cls.term, 'id', None),
            'class': cls.label, 'term_label': '%s %s' % (cls.term.semester, cls.term.year_name) if cls.term is not None else '',
            'formula': version.label, 'definition': F.normalized(version.definition), 'definition_hash': definition_hash(version.definition),
            'cells_hash': cells_hash(cells), 'maxes': dict({f: int(cls.maxes.get(f) or 0) for f in C.MAX_FIELDS}, **(
                dict(getattr(cls, 'lab_maxes', {})) if plan.get('lab') else {})), 'plan': plan}


_COLOURS = {'prelim': ('FCA5A5', '7F1D1D'), 'midterm': ('93C5FD', '1E3A8A'), 'finals': ('FDBA74', '7C2D12'), 'orange': ('FFEDD5', '7C2D12'),
            'blue': ('DBEAFE', '000000'), 'green': ('DCFCE7', '000000'), 'calc': ('F3F4F6', '374151'), 'max': ('FEF2F2', 'DC2626'),
            'max_calc': ('E5E7EB', 'DC2626'), 'label': ('FEF3C7', '78350F'), 'lab': ('EDE9FE', '3B0764')}


def write(wb, cls, students, recs, version, include_scores):
    """Draw the class record on wb.active and add the signed hidden sheet."""
    from copy import copy
    from openpyxl.styles import Alignment, Border, Font, PatternFill, Protection, Side
    from openpyxl.worksheet.cell_range import CellRange
    from openpyxl.worksheet.datavalidation import DataValidation
    ws = wb.active
    ws.title = 'Grades'
    side = Side(style='thin', color='9CA3AF')
    border = Border(left=side, right=side, top=side, bottom=side)
    cache = {}

    def styled(cell, colour=None, bold=False, open_=False, left=False, vertical=False, fmt='General'):
        """openpyxl styles are slow to build: each look is made once and then copied by reference."""
        look = (colour, bold, open_, left, vertical, fmt)
        if look not in cache:
            bg, fg = _COLOURS.get(colour, (None, '000000'))
            cell.font = Font(name='Calibri', bold=bold, size=10, color=fg)
            if bg:
                cell.fill = PatternFill('solid', fgColor=bg)
            cell.alignment = Alignment(horizontal='left' if left else 'center', vertical='center', wrap_text=not left and not vertical,
                                       text_rotation=90 if vertical else 0)
            cell.border, cell.protection, cell.number_format = border, Protection(locked=not open_), fmt
            cache[look] = cell._style
        else:
            cell._style = copy(cache[look])
        return cell

    def merge(r1, c1, r2, c2):
        # not ws.merge_cells(): it compares the borders of every cell again, half of the time of an export. They are styled already.
        ws.merged_cells.add(CellRange(min_row=r1, min_col=c1, max_row=r2, max_col=c2))

    ws['A1'] = 'GRADE MANAGEMENT SHEET'
    ws['A1'].font = Font(bold=True, size=14)
    ws['A2'] = _clean('Subject: %s - %s' % (cls.subject.subject_code, cls.subject.subject_title))
    ws['A3'] = _clean('Section: %s %s' % (cls.section.program.program_code if cls.section.program else '', cls.section.name) + (
        '   Term: %s %s' % (cls.term.semester, cls.term.year_name) if cls.term is not None else '') + '   Grading ' + version.label)

    lab = is_lab_sheet(cls, version.definition)
    cols, by_key, score_cols = layout(lab)
    if lab:
        from website.grading import labs
        labs.load(recs.values())
        ws['A3'] = ws['A3'].value + '   Sheet: with Laboratory'
    rows, r = [], FIRST
    for s in students:
        if students.label_before(s):
            rows.append([r, 0])
            r += 1
        rows.append([r, s.applicant_id])
        r += 1
    plan = {'rows': rows, 'last': max(r - 1, FIRST)}
    if lab:
        plan['lab'] = True                                    # absent in a Lecture file: older files read the same
    cells = expected(version.definition, plan)

    for row, a, b, text, style in headers(version.definition, lab):
        for i in range(by_key[a].index, by_key[b].index + 1):
            styled(ws.cell(row=row, column=i), style, True)
        ws.cell(row=row, column=by_key[a].index, value=text)
        if a != b:
            merge(row, by_key[a].index, row, by_key[b].index)
    for c in cols:
        ws.cell(row=ROW_NAMES, column=c.index, value=machine_label(c))
        if c.kind == 'hidden':
            ws.column_dimensions[c.letter].hidden = True
            continue
        if c.period is None:                                  # name, results and rank: one tall heading, as on the screen
            for row in range(ROW_GROUP, ROW_LABEL + 1):
                styled(ws.cell(row=row, column=c.index), c.style, True)
            ws.cell(row=ROW_GROUP, column=c.index, value=c.label)
            merge(ROW_GROUP, c.index, ROW_LABEL, c.index)
        else:
            styled(ws.cell(row=ROW_LABEL, column=c.index, value=c.label), None, True, vertical=len(c.label) > 3)
        ws.column_dimensions[c.letter].width = 16 if c.key == 'id' else 34 if c.key == 'name' else 9 if c.style else 6.5
    maxes = perfect_row(lab)
    perfect_of = lambda key: (cls.lab_maxes.get(max_field(key)) if key in labs_mod().LAB_MAX_OF else cls.maxes.get(C.MAX_OF[key])) or 0
    for c in cols:
        if c.kind == 'hidden':
            continue
        value = perfect_of(c.key) if c.kind == 'score' else maxes.get(c.key, '')
        styled(ws.cell(row=ROW_MAX, column=c.index, value=value), 'max' if c.kind != 'calc' else 'max_calc', True, open_=c.kind == 'score',
               fmt='0.0' if c.key.endswith('point') else 'General')
    people = {s.applicant_id: s for s in students}
    for r, who in rows:
        if not who:
            for c in LAYOUT:
                if c.kind != 'hidden':
                    styled(ws.cell(row=r, column=c.index), 'label', True, left=True)
            ws.cell(row=r, column=2, value=C.Roster.LABEL)
            continue
        s, g = people[who], recs.get(who)
        for c in cols:
            if c.kind == 'score':
                if c.key in labs_mod().LAB_MAX_OF:
                    value = labs_mod().scores_of(g).get(c.key) if include_scores and g is not None else None
                else:
                    value = getattr(g, c.key, None) if include_scores and g is not None else None
                styled(ws.cell(row=r, column=c.index, value=value), open_=True)
            elif c.kind == 'text':
                cell = styled(ws.cell(row=r, column=c.index, value=_clean(s.old_student_id if c.key == 'id' else s.name)), bold=c.key == 'name', left=True)
                cell.data_type = 's'                          # a name that starts with "=" is a text, never a formula
            elif c.kind == 'calc':
                styled(ws.cell(row=r, column=c.index, value=cells['%s%d' % (c.letter, r)]), c.style or 'calc', bool(c.style),
                       fmt='0.00' if c.key.endswith('point') else 'General')
            else:
                ws.cell(row=r, column=c.index, value=cells['%s%d' % (c.letter, r)])
    for c in score_cols:                                      # as the number boxes of the screen: 0 to the perfect score
        dv = DataValidation(type='decimal', operator='between', formula1='0', formula2='%s$%d' % (c.letter, ROW_MAX), allow_blank=True)
        dv.errorTitle, dv.error = 'Score', 'Enter a number from 0 to the perfect score (the red row).'
        ws.add_data_validation(dv)
        dv.add('%s%d:%s%d' % (c.letter, FIRST, c.letter, plan['last']))
    ws.row_dimensions[ROW_LABEL].height = 90
    ws.row_dimensions[ROW_NAMES].hidden = True
    ws.freeze_panes = ws.cell(row=FIRST, column=3)
    p = ws.protection
    p.sheet, p.formatColumns, p.formatRows, p.formatCells = True, False, False, False       # False = allowed while protected
    m = wb.create_sheet(META)
    m.sheet_state = 'veryHidden'
    raw = _signer().sign(json.dumps(meta_of(cls, version, plan, cells), sort_keys=True).encode()).decode()
    for i in range(0, len(raw), 30000):                       # one cell holds at most 32,767 characters
        m.cell(row=i // 30000 + 1, column=1, value=raw[i:i + 30000])
    m.protection.sheet = True
    wb.calculation.fullCalcOnLoad = True


def labs_mod():
    from website.grading import labs
    return labs


def _clean(text):
    from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE
    return ILLEGAL_CHARACTERS_RE.sub('', str(text or ''))


# ---------------------------------------------------------------------------
# reading
# ---------------------------------------------------------------------------

class SheetError(Exception):
    pass


def open_upload(stream):
    """(sheet with formulas, sheet with values, workbook with formulas). Refuses a file that is too big before it is unpacked."""
    from openpyxl import load_workbook
    stream.seek(0, 2)
    if stream.tell() > MAX_FILE:
        raise SheetError('The file is larger than 5 MB. Please use the downloaded template file.')
    stream.seek(0)
    try:
        with zipfile.ZipFile(stream) as z:
            if len(z.infolist()) > 500 or sum(i.file_size for i in z.infolist()) > MAX_UNPACKED:
                raise SheetError('The file is too large to open. Please use the downloaded template file.')
        books = []
        for values in (False, True):
            stream.seek(0)
            books.append(load_workbook(stream, data_only=values))
        pick = lambda wb: wb['Grades'] if 'Grades' in wb.sheetnames else wb.active
        return pick(books[0]), pick(books[1]), books[0]
    except SheetError:
        raise
    except Exception:
        raise SheetError('The uploaded file could not be opened as an Excel workbook.')


def read_meta(wb):
    """The signed plan of the file; None = no hidden sheet; False = it is there but was changed."""
    from itsdangerous import BadSignature
    if META not in wb.sheetnames:
        return None
    raw = ''.join(str(r[0]) for r in wb[META].iter_rows(min_row=1, max_row=50, max_col=1, values_only=True) if r and r[0] is not None)
    try:
        meta = json.loads(_signer().unsign(raw.encode()).decode())
        return meta if meta.get('format') == FORMAT else False
    except (BadSignature, ValueError, AttributeError):
        return False


def _plain(value):
    """Formula text as every program writes it: no spaces, no case, no future-function prefix; numbers as numbers."""
    if value is None:
        return ''
    if isinstance(value, bool):
        return str(value)
    if isinstance(value, (int, float)):
        return _num(value)
    text = getattr(value, 'text', value)                      # an array formula object
    if not isinstance(text, str):
        return repr(value)
    if text.startswith('='):
        return text.replace(' ', '').replace('_XLFN.', '').replace('_xlfn.', '').replace('$', '').upper()
    return ' '.join(text.split())


def _where(cell, lab=False):
    """'AB12 (PG of row 12)' for the message."""
    from openpyxl.utils.cell import coordinate_from_string
    letter, row = coordinate_from_string(cell)
    col = next((c for c in layout(lab)[0] if c.letter == letter), None)
    what = col.label if col is not None else ''
    if row < ROW_NAMES:
        return '%s (heading or percentage)' % cell
    if row == ROW_NAMES:
        return '%s (column name)' % cell
    if row == ROW_MAX:
        return '%s (perfect score row, %s)' % (cell, what)
    return '%s (%s)' % (cell, what if col is None or col.kind != 'hidden' else 'calculation of ' + col.key[2:].replace('_', ' '))


def inspect(ws, wb, cls, version):
    """{'status', 'message', 'cells', 'meta', 'block'}: was this file made here, for this class, with today's formula, and unchanged?

    OLDER    a template from before this release: only score columns, nothing to check
    STALE    another class or term (always refused), or a formula that is not the one in force any more
    TAMPERED the hidden sheet, a heading, a percentage or a calculated cell was changed, typed over or deleted
    Scores and perfect scores are the teacher's: Quiz 4-5 and Activity 4-5 are columns of the sheet and may always be used."""
    meta = read_meta(wb)
    out = lambda status, message='', cells=(), block=False: {'status': status, 'message': message, 'cells': list(cells), 'meta': meta or None, 'block': block}
    if meta is None:
        labels = {str(c.value or '').strip().upper() for r in range(1, 16) for c in ws[r]}
        if any(x.startswith('CALC ') for x in labels) or 'CLASS STANDING' in labels:
            return out(TAMPERED, 'The hidden control sheet of the template was deleted.')
        return out(OLDER)
    if meta is False:
        return out(TAMPERED, 'The hidden control sheet of the template was changed.')
    if (meta['faculty'], meta['subject'], meta['section']) != cls.key:
        return out(STALE, 'This file was downloaded for another class: %s.' % meta['class'], block=True)
    if meta['term'] != getattr(cls.term, 'id', None):
        return out(STALE, 'This file was downloaded for another term: %s.' % meta['term_label'], block=True)
    lab = bool(meta['plan'].get('lab'))
    if lab != is_lab_sheet(cls, version.definition):
        return out(STALE, 'This file is the %s sheet, but this class now uses the %s sheet. Download a fresh template.' % (
            'Laboratory' if lab else 'Lecture', 'Lecture' if lab else 'Laboratory'), block=True)
    cells = expected(meta['definition'], meta['plan'])
    if meta['cells_hash'] != cells_hash(cells):
        return out(STALE, 'This file was made by an earlier version of the system.')
    changed = [cell for cell, want in cells.items() if _plain(ws[cell].value) != _plain(want)]
    if changed:
        from openpyxl.utils.cell import coordinate_from_string, column_index_from_string
        key = lambda c: (coordinate_from_string(c)[1], column_index_from_string(coordinate_from_string(c)[0]))
        changed.sort(key=key)
        return out(TAMPERED, '%d protected cell%s changed: %s%s.' % (
            len(changed), ' was' if len(changed) == 1 else 's were', ', '.join(_where(c, lab) for c in changed[:10]),
            ' and %d more' % (len(changed) - 10) if len(changed) > 10 else ''), changed)
    if meta['definition_hash'] != definition_hash(version.definition):
        return out(STALE, 'This file was made with %s. The grading formula in force now is %s.' % (meta['formula'], version.label))
    return out(OK)


def changed_maxes(ws_values, meta, cls):
    """The perfect scores of the class after the import, or None when the teacher did not change any in the file.
    Compared with the values the file was downloaded with, so an old file never brings old perfect scores back."""
    lab = bool(meta and meta['plan'].get('lab'))
    new, touched = dict(cls.maxes, **(dict(cls.lab_maxes) if lab else {})), False
    if not meta:
        return None
    bad = []
    for c in layout(lab)[2]:
        field = max_field(c.key)
        raw = ws_values.cell(row=ROW_MAX, column=c.index).value
        try:
            v = float(raw) if raw not in (None, '') else 0
            if v != int(v) or not 0 <= v <= 1000:
                raise ValueError
        except (TypeError, ValueError, OverflowError):
            label = labs_mod().field_label(c.key) if c.key in labs_mod().LAB_MAX_OF else C.field_label(c.key)
            bad.append('%s perfect score: "%s" is not a whole number from 0 to 1000.' % (label, str(raw)[:20]))
            continue
        if int(v) != meta['maxes'].get(field, labs_mod().DEFAULT_MAX if c.key in labs_mod().LAB_MAX_OF else 0):
            new[field], touched = int(v), True
    if bad:
        raise C.ClassError(' '.join(bad[:5]))
    return new if touched else None


def policy():
    from website.faculty.models import SystemSetting
    from website import db
    row = db.session.get(SystemSetting, POLICY_KEY)
    return 'warn' if row is not None and (row.value or '').strip() == 'warn' else 'block'


def save_policy(actor, value):
    """The administrator's choice. The caller commits."""
    from website import db
    from website.admin_tools.common import audit
    from website.faculty.models import SystemSetting
    before = policy()
    if value not in ('block', 'warn') or value == before:
        return False
    row = db.session.get(SystemSetting, POLICY_KEY)
    if row is None:
        db.session.add(SystemSetting(key=POLICY_KEY, value=value))
    else:
        row.value = value
    audit('grade_import_policy', actor, {'before': before, 'after': value})
    return True
