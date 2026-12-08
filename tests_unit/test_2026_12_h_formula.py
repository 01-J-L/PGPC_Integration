"""CR-8: the grading formula as data. Version 1 must equal the old hardcoded formula exactly."""
import random

import pytest
from werkzeug.datastructures import MultiDict

from website.grading import formula as F


def old_recalculate(parts):
    """The code that was in faculty/main/routes.py before this round (kept here as the reference)."""
    (pq, pr, pa, pe), (mq, mr, ma, me), (fq, fr, fa, fe) = parts['prelim'], parts['midterm'], parts['finals']
    prelim = round((pq * 0.20) + (pr * 0.20) + (pa * 0.10) + (pe * 0.50))
    mid = round((mq * 0.20) + (mr * 0.10) + (ma * 0.20) + (me * 0.50))
    fin = round((fq * 0.20) + (fr * 0.20) + (fa * 0.10) + (fe * 0.50))
    standing = round((prelim * 0.50) + (mid * 0.50))
    final = round((standing * 0.60) + (fin * 0.40))
    for start, pt in ((96, 1.0), (92, 1.25), (88, 1.5), (84, 1.75), (80, 2.0), (75, 2.25), (70, 2.5), (65, 2.75), (60, 3.0)):
        if final >= start:
            break
    else:
        pt = 5.0
    return {'prelim_grade': prelim, 'midterm_grade': mid, 'final_term_grade': fin, 'midterm_standing': standing,
            'final_grade': final, 'final_grade_point': pt}


def test_the_example_of_the_request():
    r = F.compute(F.V1, {k: (80, 90, 85, 78) for k in ('prelim', 'midterm', 'finals')})
    assert r == {'prelim_grade': 82, 'midterm_grade': 81, 'final_term_grade': 82, 'midterm_standing': 82, 'final_grade': 82,
                 'final_grade_point': 2.00}


def test_version_1_equals_the_old_code_on_many_records():
    rnd = random.Random(7)
    for _ in range(50000):
        parts = {k: tuple(rnd.randint(0, 60) / rnd.choice((10, 25, 30, 50, 60)) * 100 if rnd.random() < .7 else rnd.randint(0, 100)
                          for _ in range(4)) for k in ('prelim', 'midterm', 'finals')}
        assert F.compute(F.V1, parts) == old_recalculate(parts)
    stored = F.normalized(F.V1)                    # what migration 0036 stores (floats) gives the same results
    for _ in range(5000):
        parts = {k: tuple(rnd.uniform(0, 100) for _ in range(4)) for k in ('prelim', 'midterm', 'finals')}
        assert F.compute(stored, parts) == old_recalculate(parts)


@pytest.mark.parametrize('limit,at,below', [(96, 1.0, 1.25), (92, 1.25, 1.5), (88, 1.5, 1.75), (84, 1.75, 2.0), (80, 2.0, 2.25),
                                            (75, 2.25, 2.5), (70, 2.5, 2.75), (65, 2.75, 3.0), (60, 3.0, 5.0)])
def test_every_boundary(limit, at, below):
    assert F.grade_point(F.V1, limit) == at
    assert F.grade_point(F.V1, limit - 1) == below


def test_ends_of_the_scale():
    assert [F.grade_point(F.V1, s) for s in (100, 0, None)] == [1.0, 5.0, 5.0]


def test_python_rounding_is_kept():
    f = dict(F.V1, components={k: {'quiz': 0, 'recitation': 0, 'activity': 0, 'exam': 100} for k in ('prelim', 'midterm', 'finals')})
    assert F.period_grade(f, 'prelim', 0, 0, 0, 80.5) == 80 and F.period_grade(f, 'prelim', 0, 0, 0, 81.5) == 82


def test_no_perfect_score_counts_as_zero():
    assert F.equivalent(10, 0) is F.equivalent(10, None) is None and F.equivalent(None, 50) == 0
    for f in (F.V1, F.PGPC40):                               # also with a base of 40: a part that does not exist gives nothing
        assert F.transmute(f, 'quiz', None) == 0
        assert F.compute(f, {k: (None,) * 4 for k in ('prelim', 'midterm', 'finals')})['final_grade'] == 0


def form(**over):
    d = MultiDict()
    for p, w in F.V1['components'].items():
        for k, v in w.items():
            d['%s_%s' % (p, k)] = str(v)
    d['standing_prelim'] = d['standing_midterm'] = '50'
    d['final_standing'], d['final_finals'] = '60', '40'
    scale = over.pop('scale', F.V1['scale'])
    d.setlist('scale_from', [str(a) for a, _ in scale])
    d.setlist('scale_point', [str(b) for _, b in scale])
    for k, v in over.items():
        d[k] = v
    return d


def test_parse_round_trip_and_decimals():
    assert F.same(F.parse(form()), F.V1)
    assert F.parse(form(prelim_quiz='12.5', prelim_exam='57.5'))['components']['prelim']['quiz'] == 12.5
    shuffled = list(reversed(F.V1['scale']))
    assert F.same(F.parse(form(scale=shuffled)), F.V1)


@pytest.mark.parametrize('over,word', [
    ({'prelim_quiz': '21'}, 'Prelim must total exactly 100%'), ({'final_finals': '39.99'}, 'Final grade must total'),
    ({'standing_prelim': '-1'}, 'between'), ({'midterm_exam': '__import__("os")'}, 'not a number'), ({'midterm_exam': 'nan'}, 'not a number'),
    ({'finals_quiz': ''}, 'not a number'), ({'finals_quiz': '33.333', }, 'decimal'),
    ({'scale': [[96, 1], [60, 3]]}, 'gap'), ({'scale': [[96, 1], [96, 2], [0, 5]]}, 'overlap'), ({'scale': [[0, 5]]}, 'at least two'),
    ({'scale': [[101, 1], [0, 5]]}, 'between'), ({'scale': [[90.5, 1], [0, 5]]}, 'whole number'), ({'scale': [[90, 3], [0, 2]]}, 'lower score'),
    ({'scale': [[90, 'A'], [0, 5]]}, 'not a number')])
def test_wrong_input_is_named(over, word):
    with pytest.raises(F.FormulaError) as e:
        F.parse(form(**over))
    assert word in str(e.value)


def test_score_parsing():
    from website.grading.classes import parse_score
    errs = []
    assert parse_score('', 10, 'x', errs) == (True, None) == parse_score(None, 10, 'x', errs)
    assert parse_score(' 7.5 ', 10, 'x', errs) == (False, 7.5) and parse_score('10', 10, 'x', errs) == (False, 10.0) and not errs
    for bad in ('abc', '-1', '10.01', 'nan', 'inf', '1,5'):
        errs = []
        parse_score(bad, 10, 'x', errs)
        assert len(errs) == 1, bad


def test_window_rule():
    from datetime import datetime as dt, timedelta
    from website.grading.windows import decide, time_left
    d = dt(2026, 12, 18, 17, 0)
    m = timedelta(minutes=1)
    assert not decide(False, d, None, d - m)['ok'] and 'closed' in decide(False, d, None, d)['reason']
    assert not decide(True, None, None, d)['ok'] and 'no deadline' in decide(True, None, d + m, d)['reason']
    assert decide(True, d, None, d - m)['ok'] and decide(True, d, None, d)['ok']
    assert not decide(True, d, None, d + m)['ok']
    ext = d + timedelta(days=2)
    assert decide(True, d, ext, d + m)['ok'] and decide(True, d, ext, d + m)['extended'] and not decide(True, d, ext, ext + m)['ok']
    assert decide(True, d, d - m, d)['ok']                     # an older extension never shortens a later deadline
    assert (time_left(ext, d), time_left(d, d - timedelta(minutes=90)), time_left(d, d + m)) == ('2 days 0 h', '1 h 30 min', 'past')
