"""The formula of the school's two grading sheets, proven against the sheets themselves.

tests/fixtures/references/grading/GRADING_SHEET_LECTURE_ONLY.xlsx and GRADING_SHEET_TEMPLATE_WITH_LAB.xlsx are the files the
school uses (names and signatures of the report pages taken out). A small evaluator below reads the formulas of row 9 of their GRADING SHEET page
(SUM, ROUND, LOOKUP, + - * /, %) and calculates them like Excel; formula.compute() with formula.SHEET must give the same Prelim,
Midterm, Midterm standing, Finals, Overall grade and grade point for thousands of score rows, exact halves included.

Recitation is added as typed (H9*20%), and the Lab Finals exam is score / perfect * 100 (BM9): as the files are. The system's
own export (school_sheet.formulas) must write the very same formulas.
"""
import random
import re
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path

import openpyxl
import pytest

from website.grading import formula as F

HERE = Path(__file__).resolve().parent.parent / 'tests' / 'fixtures' / 'references' / 'grading'


# ---------------------------------------------------------------------------
# a tiny Excel evaluator: enough for the grading sheets
# ---------------------------------------------------------------------------

TOKEN = re.compile(r'\s*(?:(\d+\.\d*|\.\d+|\d+)|(\$?[A-Z]{1,3}\$?\d+(?::\$?[A-Z]{1,3}\$?\d+)?)|([A-Z]+)\(|(.))')


def _col(letters):
    n = 0
    for ch in letters:
        n = n * 26 + ord(ch) - 64
    return n


def _addr(ref):
    m = re.match(r'\$?([A-Z]{1,3})\$?(\d+)$', ref)
    return _col(m.group(1)), int(m.group(2))


def excel_round(x, places=0):
    """ROUND(): half away from zero on the 15 significant digits Excel works with."""
    q = Decimal(1).scaleb(-int(places))
    d = Decimal(format(x, '.15g'))
    return float(d.quantize(q, rounding=ROUND_HALF_UP)) if d >= 0 else -float((-d).quantize(q, rounding=ROUND_HALF_UP))


class Sheet:
    def __init__(self, ws, overrides=None):
        self.ws, self.values, self.overrides, self.cache = ws, {}, overrides or {}, {}

    def cell(self, col, row):
        if (col, row) in self.values:
            return self.values[(col, row)]
        if (col, row) in self.cache:
            return self.cache[(col, row)]
        raw = self.overrides.get((col, row), self.ws.cell(row=row, column=col).value)
        if isinstance(raw, str) and raw.startswith('='):
            v = Parser(self, raw[1:]).run()
        elif isinstance(raw, (int, float)):
            v = float(raw)
        else:
            v = 0.0                                         # an empty cell counts as 0
        self.cache[(col, row)] = v
        return v

    def get(self, ref):
        return self.cell(*_addr(ref))


class Parser:
    def __init__(self, sheet, text):
        self.sheet, self.toks, self.i = sheet, [], 0
        for m in TOKEN.finditer(text):
            num, ref, fn, op = m.groups()
            if num:
                self.toks.append(('num', float(num)))
            elif ref:
                self.toks.append(('ref', ref))
            elif fn:
                self.toks.append(('fn', fn))
            elif op and op.strip():
                self.toks.append(('op', op))

    def peek(self):
        return self.toks[self.i] if self.i < len(self.toks) else (None, None)

    def take(self, value=None):
        t = self.toks[self.i]
        if value is not None:
            assert t[1] == value, (t, value)
        self.i += 1
        return t

    def run(self):
        v = self.expr()
        assert self.i == len(self.toks), self.toks[self.i:]
        return v

    def expr(self):
        v = self.term()
        while self.peek()[1] in ('+', '-'):
            v = v + self.term() if self.take()[1] == '+' else v - self.term()
        return v

    def term(self):
        v = self.unary()
        while self.peek()[1] in ('*', '/'):
            if self.take()[1] == '*':
                v = v * self.unary()
            else:
                d = self.unary()
                if d == 0:
                    raise ZeroDivisionError('#DIV/0!')
                v = v / d
        return v

    def unary(self):
        if self.peek()[1] == '-':
            self.take()
            return -self.unary()
        v = self.atom()
        while self.peek()[1] == '%':
            self.take()
            v = v / 100
        return v

    def atom(self):
        kind, val = self.take()
        if kind == 'num':
            return val
        if kind == 'ref':
            return self.sheet.get(val)
        if kind == 'op' and val == '(':
            v = self.expr()
            self.take(')')
            return v
        if kind == 'fn':
            return self.call(val)
        raise AssertionError((kind, val))

    def array(self):
        self.take('{')
        out = [self.expr()]
        while self.peek()[1] == ',':
            self.take()
            out.append(self.expr())
        self.take('}')
        return out

    def call(self, name):
        if name == 'SUM':
            kind, ref = self.take()
            a, b = ref.split(':')
            (c1, r1), (c2, r2) = _addr(a), _addr(b)
            self.take(')')
            return sum(self.sheet.cell(c, r) for c in range(c1, c2 + 1) for r in range(r1, r2 + 1))
        if name == 'ROUND':
            x = self.expr()
            self.take(',')
            n = self.expr()
            self.take(')')
            return excel_round(x, n)
        if name == 'LOOKUP':
            x = self.expr()
            self.take(',')
            keys = self.array()
            self.take(',')
            vals = self.array()
            self.take(')')
            hit = [v for k, v in zip(keys, vals) if k <= x]
            return hit[-1]
        raise AssertionError('unsupported function ' + name)


# ---------------------------------------------------------------------------
# the two sheets: where the scores go, what the results are
# ---------------------------------------------------------------------------

ROW = 9
LECTURE = {
    'file': 'GRADING_SHEET_LECTURE_ONLY.xlsx',
    'periods': {   # quizzes, recitation, activities, exam, (lab exercises, practical)
        'prelim': (('C', 'D', 'E'), 'H', ('I', 'J', 'K', 'L', 'M'), 'P', (), None),
        'midterm': (('T', 'U', 'V'), 'Y', ('Z', 'AA', 'AB', 'AC', 'AD'), 'AG', (), None),
        'finals': (('AM', 'AN', 'AO'), 'AR', ('AS', 'AT', 'AU', 'AV', 'AW', 'AX'), 'BA', (), None),
    },
    'exam_max': {'prelim': 'Q6', 'midterm': 'AH6', 'finals': 'BB6'},
    'results': {'prelim_grade': 'R', 'midterm_grade': 'AI', 'midterm_standing': 'AK', 'final_term_grade': 'BC',
                'final_grade': 'BE', 'final_grade_point': 'BF'},
    'lab': False,
}
LAB = {
    'file': 'GRADING_SHEET_TEMPLATE_WITH_LAB.xlsx',
    'periods': {
        'prelim': (('C', 'D', 'E'), 'H', ('I', 'J', 'K'), 'N', ('P', 'Q', 'R'), 'U'),
        'midterm': (('AA', 'AB', 'AC'), 'AF', ('AG', 'AH', 'AI'), 'AL', ('AN', 'AO', 'AP'), 'AS'),
        'finals': (('BA', 'BB', 'BC'), 'BF', ('BG', 'BH', 'BI'), 'BL', ('BN', 'BO', 'BP'), 'BS'),
    },
    'exam_max': {'prelim': 'N8', 'midterm': 'AL8', 'finals': 'BL8'},
    'results': {'prelim_grade': 'Y', 'midterm_grade': 'AW', 'midterm_standing': 'AY', 'final_term_grade': 'BW',
                'final_grade': 'BY', 'final_grade_point': 'BZ'},
    'lab': True,
}


@pytest.fixture(scope='module')
def books():
    return {spec['file']: openpyxl.load_workbook(HERE / spec['file'])['GRADING SHEET'] for spec in (LECTURE, LAB)}


def _sum_max(sheet, cols):
    return sum(sheet.get('%s8' % c) for c in cols)


def _fill_and_compare(ws, spec, scores):
    """scores: {cell letters: value} of row 9. Returns (excel results, server results)."""
    overrides = {(_col(c), r): v for (c, r), v in spec.get('overrides', {}).items()}
    sheet = Sheet(ws, overrides)
    for c, v in scores.items():
        sheet.values[(_col(c), ROW)] = float(v)
    parts = {}
    for period, (quiz, recit, acts, exam, labs, prac) in spec['periods'].items():
        part = (F.equivalent(sum(scores.get(c, 0) for c in quiz), _sum_max(sheet, quiz)),
                scores.get(recit, 0),                               # as typed
                F.equivalent(sum(scores.get(c, 0) for c in acts), _sum_max(sheet, acts)),
                F.equivalent(scores.get(exam, 0), sheet.get(spec['exam_max'][period])))
        if spec['lab']:
            part += (F.equivalent(sum(scores.get(c, 0) for c in labs), _sum_max(sheet, labs)),
                     F.equivalent(scores.get(prac, 0), sheet.get('%s8' % prac)))
        parts[period] = part
    excel = {k: sheet.get('%s%d' % (c, ROW)) for k, c in spec['results'].items()}
    server = F.compute(F.SHEET, parts, lab=spec['lab'])
    return excel, server


def _random_scores(ws, spec, rnd):
    sheet = Sheet(ws)
    out = {}
    for quiz, recit, acts, exam, labs, prac in spec['periods'].values():
        for c in list(quiz) + list(acts) + list(labs) + [recit, exam] + ([prac] if prac else []):
            perfect = sheet.get('%s8' % c) or 0
            if c in quiz or c in acts or c in labs:
                # only the first column of a group may have a perfect score: the group's total is the limit
                group = next(g for g in (quiz, acts, labs) if c in g)
                perfect = _sum_max(sheet, group) if c == group[0] else 0
            if c == recit:
                perfect = 100
            if c == exam:
                perfect = sheet.get(spec['exam_max'][next(p for p, v in spec['periods'].items() if v[3] == c)])
            out[c] = rnd.randint(0, int(perfect)) if perfect else 0
    return out


@pytest.mark.parametrize('spec', [LECTURE, LAB], ids=['lecture', 'lab'])
def test_the_system_calculates_like_the_grading_sheet(books, spec):
    ws = books[spec['file']]
    rnd = random.Random(20261212)
    halves = 0
    for _ in range(3000):
        scores = _random_scores(ws, spec, rnd)
        excel, server = _fill_and_compare(ws, spec, scores)
        assert {k: float(v) for k, v in server.items()} == excel, scores
        # a row whose midterm standing came from an exact .5 (the case Python's round() would get wrong)
        if (server['prelim_grade'] + server['midterm_grade']) % 2 == 1:
            halves += 1
    assert halves > 500                                     # exact halves were really tested


@pytest.mark.parametrize('spec', [LECTURE, LAB], ids=['lecture', 'lab'])
def test_no_scores_yet_and_perfect_scores(books, spec):
    ws = books[spec['file']]
    for scores in ({}, {c: Sheet(ws).get('%s8' % c) or 0 for p in spec['periods'].values()
                        for c in list(p[0][:1]) + [p[1]] + list(p[2][:1]) + [p[3]] + list(p[4][:1]) + ([p[5]] if p[5] else [])}):
        excel, server = _fill_and_compare(ws, spec, scores)
        assert {k: float(v) for k, v in server.items()} == excel


def test_version_1_and_older_definitions_calculate_as_before():
    """Nothing new is used by a definition without the new parts: version 1 gives the same numbers as before."""
    parts = {k: (74.5, 81.25, 66.6, 90) for k in ('prelim', 'midterm', 'finals')}
    old = F.compute(F.V1, parts)
    assert old == F.compute(F.V1, parts, lab=True)          # a lab class under version 1 is graded as before
    w = F.V1['components']['prelim']
    assert old['prelim_grade'] == round(74.5 * w['quiz'] / 100 + 81.25 * w['recitation'] / 100 + 66.6 * w['activity'] / 100 + 90 * w['exam'] / 100)
    assert 'transmute' not in F.normalized(F.V1) and 'lab' not in F.normalized(F.V1)
    assert not F.same(F.V1, F.SHEET)
    changed = dict(F.SHEET, lab=dict(F.SHEET['lab'], mix={'lecture': 50, 'lab': 50}))
    assert not F.same(F.SHEET, changed)                    # a changed Laboratory part is a change


def test_half_up_like_excel():
    r = F.rounder(F.SHEET)
    assert [r(74.5), r(75.5), r(0.5), r(84.4)] == [75, 76, 1, 84]
    # a float that should be .5 but prints as .49999999999999: Excel (15 digits) rounds it up, so does the system
    assert r(84.49999999999999) == excel_round(84.49999999999999) == 85
    assert r(70 * 0.7 + 66.5 * 0.2 + 88 * 0.1) == excel_round(70 * 0.7 + 66.5 * 0.2 + 88 * 0.1)
    assert F.rounder(F.V1)(74.5) == 74                     # version 1 keeps Python's rounding


@pytest.mark.parametrize('kind', ['lecture', 'lab'])
def test_the_export_writes_the_formulas_of_the_file(books, kind):
    """Every calculated cell of the system's export is the file's own formula (but the Lecture file's Midterm GRADE POINT
    from row 10 down, which looks up the Prelim grade R instead of the Midterm grade AI: row 9 is right, every row is so here)."""
    from website.grading import school_sheet as X
    ws = books[LECTURE['file'] if kind == 'lecture' else LAB['file']]

    def file(cell):
        v = ws[cell].value
        if kind == 'lecture' and isinstance(v, str):
            # the Lecture file's slips, as corrected in the export
            v = v.replace('$BE$67', '$BE$74').replace('9:S67', '9:S74').replace('9:AL67', '9:AL74').replace('9:BF67', '9:BF74')
            v = {'BG46': v.replace('BE37', 'BE46')}.get(cell, v)
            if cell.startswith('AJ') and cell != 'AJ9':
                v = v.replace('LOOKUP(R', 'LOOKUP(AI')
        return v
    differ = []
    for r in range(X.FIRST, X.LAST_ROW[kind] + 1):
        for key, f in X.formulas(F.SHEET, kind, r, X.RANK_END[kind]).items():
            cell = '%s%d' % (X.BY_KEY[kind][key].letter, r)
            if file(cell) != f:
                differ.append(cell)
    assert differ == []
    if kind == 'lecture':
        assert ws['AJ10'].value.startswith('=LOOKUP(R10,') and 'BE37' in ws['BG46'].value      # the slips are in the file
    for cell, f in X.fixed_cells(F.SHEET, kind, X.LAST_ROW[kind], X.RANK_END[kind]).items():
        # the Lecture file types 100 in P8/AG8/BA8; the export shows the exam's "points" cell there
        assert file(cell) == f or (kind == 'lecture' and ws[cell].value == 100 and f.endswith('6')), cell
    for c in X.score_cols(kind):
        assert str(ws['%s7' % c.letter].value).strip().upper() == c.label
