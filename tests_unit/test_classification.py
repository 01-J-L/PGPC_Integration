"""Regular / Irregular classification of existing students (3.1) and prerequisite states (3.2)."""
from decimal import Decimal
from types import SimpleNamespace as NS

from website.registration.service import Context, evaluate_subject

CURR = [('A101', 1, 1, []), ('A102', 1, 1, []), ('A103', 1, 2, ['A101']), ('A104', 1, 2, []),
        ('B201', 2, 1, ['A103']), ('B202', 2, 1, [])]


def ctx(history, year=2, sem=1):
    subs = {}
    for code, y, s, _ in CURR:
        subs[code] = NS(code_key=code, subject_code=code, year_level=y, semester=s, units=Decimal(3), prerequisites=[], sort_order=0)
    for code, y, s, pre in CURR:
        subs[code].prerequisites = [NS(kind='subject', prerequisite=subs[p]) for p in pre]
    c = object.__new__(Context)
    c.subjects = list(subs.values())
    c.by_key = {k: v for k, v in subs.items()}
    c.year_level, c.semester = year, sem
    c.regular_subjects = [v for v in subs.values() if (v.year_level, v.semester) == (year, sem)]
    c.history = {k: {'code': k, 'units': Decimal(3), 'terms': ['2025-2026 1st'], 'status': st, 'grade': None}
                 for k, st in history.items()}
    c.passed_units = Decimal(0)
    return c, subs


def test_existing_student_without_encoded_grades_is_regular_with_a_note():
    c, _ = ctx({})
    cls, reason = c.suggested_classification()
    assert cls == 'Regular' and 'no record' in reason


def test_grades_not_posted_yet_do_not_make_irregular():
    c, _ = ctx({'A101': 'in_progress', 'A102': 'in_progress', 'A103': 'in_progress', 'A104': 'in_progress'})
    cls, reason = c.suggested_classification()
    assert cls == 'Regular' and 'no grade posted yet' in reason


def test_all_passed_is_regular():
    c, _ = ctx({k: 'passed' for k in ('A101', 'A102', 'A103', 'A104')})
    assert c.suggested_classification() == ('Regular', 'Has passed every earlier curriculum subject.')


def test_failed_subject_is_irregular():
    c, _ = ctx({'A101': 'failed', 'A102': 'passed', 'A103': 'passed', 'A104': 'passed'})
    cls, reason = c.suggested_classification()
    assert cls == 'Irregular' and 'A101' in reason


def test_subject_missing_from_a_term_that_has_grades_is_a_back_subject():
    c, _ = ctx({'A101': 'passed', 'A103': 'passed', 'A104': 'passed'})          # A102 never taken
    cls, reason = c.suggested_classification()
    assert cls == 'Irregular' and 'A102' in reason


def test_prerequisite_states():
    c, s = ctx({'A101': 'passed', 'A102': 'passed'})                          # 1st-year 2nd sem: no record at all
    ev = evaluate_subject(c, s['B201'])
    assert not ev['errors'] and any('no record' in a for a in ev['acks'])
    c, s = ctx({'A101': 'passed', 'A102': 'passed', 'A104': 'passed'})        # that term has grades, A103 missing
    assert any('not passed (not taken)' in e for e in evaluate_subject(c, s['B201'])['errors'])
    c, s = ctx({'A103': 'in_progress'})
    ev = evaluate_subject(c, s['B201'])
    assert not ev['errors'] and any('in progress' in a for a in ev['acks'])
    c, s = ctx({'A103': 'failed'})
    assert any('not passed (failed)' in e for e in evaluate_subject(c, s['B201'])['errors'])
