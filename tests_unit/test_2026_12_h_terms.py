"""CR-7: the date rules of the automatic term change (pure)."""
from datetime import date

import pytest

from website import terms as T


def t(i, year, sem, start=None, end=None, auto=None, active=0):
    return {'id': i, 'year_name': year, 'semester': sem, 'start_date': start, 'end_date': end, 'auto_opened_at': auto, 'is_active': active}


GOOD = [t(1, '2026-2027', '1st Semester', date(2026, 8, 10), date(2026, 12, 18)),
        t(2, '2026-2027', '2nd Semester', date(2027, 1, 11), date(2027, 5, 28)),
        t(3, '2027-2028', '1st Semester', date(2027, 8, 9), date(2027, 12, 17))]
NOW = (2026, 1)


def test_order():
    keys = [T.order_key(x['year_name'], x['semester']) for x in GOOD]
    assert keys == sorted(keys) and T.order_key('2026-2027', 'Summer') > keys[1]
    assert T.order_key('2026-2027', '1') == keys[0] and T.order_key('', '1st') is None and T.order_key('x', '2') is None


def test_good_dates_have_no_problem():
    assert T.schedule_problems(GOOD, NOW) == []
    assert T.next_scheduled(GOOD, NOW)['id'] == 2


@pytest.mark.parametrize('change,word', [
    (lambda x: x[1].update(start_date=date(2026, 12, 1)), 'overlap'),
    (lambda x: x[1].update(start_date=date(2026, 12, 18)), 'overlap'),
    (lambda x: x[1].update(start_date=date(2026, 7, 1), end_date=date(2026, 8, 1)), 'wrong order'),
    (lambda x: x[1].update(end_date=date(2027, 1, 11)), 'ends on or before'),
    (lambda x: x[1].update(end_date=None), 'no end date'),
    (lambda x: x[1].update(start_date=None), 'no dates but a later'),
    (lambda x: (x.pop(), x.pop()), 'no next term'),
])
def test_bad_dates_are_named(change, word):
    rows = [dict(r) for r in GOOD]
    change(rows)
    assert any(word in p for p in T.schedule_problems(rows, NOW)), T.schedule_problems(rows, NOW)


def test_past_terms_do_not_matter():
    old = [t(9, '2020-2021', '1st Semester', date(2030, 1, 1), date(2020, 1, 1))]
    assert T.schedule_problems(old + GOOD, NOW) == []
    assert T.schedule_problems(GOOD, None)


def test_due():
    ids = lambda today, rows=GOOD, now=NOW: [x['id'] for x in T.due_terms(rows, now, today)]
    assert ids(date(2027, 1, 10)) == []
    assert ids(date(2027, 1, 11)) == [2]
    assert ids(date(2027, 9, 1)) == [2, 3]                                   # long downtime
    assert ids(date(2027, 1, 11), now=(2026, 2)) == []                       # already opened by hand
    assert ids(date(2027, 1, 11), now=(2027, 1)) == []                       # never backwards
    handled = [dict(GOOD[0]), dict(GOOD[1], auto_opened_at='2027-01-11'), dict(GOOD[2])]
    assert ids(date(2027, 2, 1), handled) == []                              # closed by an admin afterwards: not reopened
