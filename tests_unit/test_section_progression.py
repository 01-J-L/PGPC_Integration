"""2026-12 (E): section progression rule, every row of the table and the edge cases."""
import pytest

from website.sections import progression as P


def sec(i, name, year=None, active=True, cap=40, taken=0, letter=None):
    return {'id': i, 'section_name': name, 'section_letter': letter if letter is not None else name[-1],
            'year_level': year or {'1': '1st Year', '2': '2nd Year', '3': '3rd Year', '4': '4th Year'}[name[0]],
            'is_active': active, 'max_students': cap, 'taken': taken}


SECTIONS = [sec(1, '1A'), sec(2, '1B'), sec(21, '2A'), sec(22, '2B'), sec(23, '2C'),
            sec(31, '3A'), sec(32, '3B'), sec(33, '3C')]


# --- the table ---------------------------------------------------------------

def test_locked_same_school_year_stays_in_the_same_section():
    p = P.plan_section('2nd Year', 'A', '1', '2', 'locked', SECTIONS)
    assert (p['year'], p['mode'], p['section_id'], p['problem']) == (2, 'locked', 21, None)


def test_choose_same_school_year_offers_same_year_sections():
    p = P.plan_section('2nd Year', 'A', '1', '2', 'choose', SECTIONS)
    assert p['year'] == 2 and p['mode'] == 'choose' and p['section_id'] is None
    assert [o['name'] for o in p['options']] == ['2A', '2B', '2C']


def test_locked_next_school_year_moves_up_with_the_same_letter():
    p = P.plan_section('2nd Year', 'A', '2', '1', 'locked', SECTIONS)
    assert (p['year'], p['section_id'], p['target']) == (3, 31, '3A')
    p = P.plan_section('1st Year', 'A', '2', '1', 'locked', SECTIONS)        # Paolo 1A -> 2A
    assert (p['year'], p['section_id']) == (2, 21)


def test_choose_next_school_year_offers_next_year_sections():
    p = P.plan_section('2nd Year', 'B', '2', '1', 'choose', SECTIONS)
    assert p['year'] == 3 and [o['name'] for o in p['options']] == ['3A', '3B', '3C']


def test_year_is_compared_by_number_whatever_the_spelling():
    assert P.plan_section('Second Year', 'a', '1st Semester', '2nd Semester', 'locked', SECTIONS)['section_id'] == 21
    assert P.plan_section('2', 'A', 'Second Semester', 'First Semester', 'locked', SECTIONS)['section_id'] == 31
    named = [sec(77, '3A', year='Third Year')]
    assert P.plan_section('2nd Year', 'A', '2', '1', 'locked', named)['section_id'] == 77


# --- edge cases ---------------------------------------------------------------

def test_locked_missing_target_is_a_problem_never_a_silent_placement():
    secs = [s for s in SECTIONS if s['section_name'] != '3B']
    p = P.plan_section('2nd Year', 'B', '2', '1', 'locked', secs)
    assert p['section_id'] is None and p['problem'] == 'Target section 3B does not exist.' and p['options'] == []


def test_locked_inactive_or_full_target_is_a_problem():
    secs = [s if s['id'] != 31 else sec(31, '3A', active=False) for s in SECTIONS]
    assert P.plan_section('2nd Year', 'A', '2', '1', 'locked', secs)['problem'] == 'Target section 3A is not active.'
    secs = [s if s['id'] != 31 else sec(31, '3A', cap=40, taken=40) for s in SECTIONS]
    p = P.plan_section('2nd Year', 'A', '2', '1', 'locked', secs)
    assert p['problem'] == 'Target section 3A is full.' and p['section_id'] is None


def test_choose_lists_only_sections_with_seats_and_active():
    secs = [sec(31, '3A', taken=40), sec(32, '3B', active=False), sec(33, '3C', taken=39), sec(21, '2A')]
    p = P.plan_section('2nd Year', 'A', '2', '1', 'choose', secs)
    assert [(o['name'], o['left']) for o in p['options']] == [('3C', 1)]
    p = P.plan_section('2nd Year', 'A', '2', '1', 'choose', [sec(31, '3A', taken=40)])
    assert p['options'] == [] and p['problem'] == 'No 3rd Year section has seats left.'


def test_shifter_always_chooses_within_the_new_program():
    p = P.plan_for_year('1st Year', 'A', 'locked', SECTIONS, force_choose=True)
    assert p['mode'] == 'choose' and [o['name'] for o in p['options']] == ['1A', '1B']


def test_no_previous_section_chooses():
    p = P.plan_section('2nd Year', None, '1', '2', 'locked', SECTIONS)
    assert p['mode'] == 'choose' and [o['name'] for o in p['options']] == ['2A', '2B', '2C']


def test_unknown_mode_falls_back_to_choose_and_missing_year_is_a_problem():
    assert P.plan_section('2nd Year', 'A', '1', '2', 'weird', SECTIONS)['mode'] == 'choose'
    assert P.plan_section(None, 'A', '1', '2', 'locked', SECTIONS)['problem']


def test_fourth_year_does_not_go_to_a_fifth_year():
    assert P.next_year_number('4th Year', '2', '1') == 4           # graduating: kept, as _calculate_next_term
    assert P.next_year_number('3rd Year', '2nd Semester', '1st Semester') == 4
    assert P.next_year_number('1st Year', '1', '1') == 1            # same semester again: same year


def test_summer_terms_keep_the_year():
    assert P.sem_code('Summer') == '3' and P.sem_code('Midyear Term') == '3'
    assert P.next_year_number('2nd Year', '2', '3') == 2 and P.next_year_number('2nd Year', '3', '1') == 2


def test_section_whose_name_and_year_disagree_is_never_offered():
    bad = [sec(90, '1A', year='3rd Year'), sec(91, '3B')]
    p = P.plan_section('2nd Year', 'A', '2', '1', 'choose', bad)
    assert [o['id'] for o in p['options']] == [91]


def test_validate_choice():
    p = P.plan_section('2nd Year', 'A', '2', '1', 'choose', SECTIONS)
    assert P.validate_choice(p, 32) is None and P.validate_choice(p, '33') is None
    assert P.validate_choice(p, 21)            # 2A: wrong year
    assert P.validate_choice(p, 'x') and P.validate_choice(p, None)


@pytest.mark.parametrize('raw,code', [('1st Semester', '1'), ('2nd Semester', '2'), ('First', '1'), ('', None), ('Summer', '3')])
def test_sem_code(raw, code):
    assert P.sem_code(raw) == code
