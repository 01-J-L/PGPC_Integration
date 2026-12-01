"""2026-12 enrollment flow: pure rules of features A, C and D (no database)."""
import pytest

from website import enrollment_status as es
from website.sections import placement as pl


# --- D: Enrolling -> Eligible for Enrollment (returned enrollment) -----------

@pytest.mark.parametrize('existing', [True, False])
def test_enrolling_can_return_to_eligible_for_new_and_existing_students(existing):
    assert es.check_transition('Enrolling', es.ELIGIBLE, existing) is None


def test_new_student_still_cannot_jump_to_eligible_from_admission_statuses():
    for cur in ('Pending', 'In Review', 'Approved', 'Scheduled', 'Passed'):
        assert es.check_transition(cur, es.ELIGIBLE, False), cur


# --- A: editable admission form -------------------------------------------

@pytest.mark.parametrize('status', ['Pending', 'In Review', 'Approved', 'Scheduled', 'Passed', es.ELIGIBLE])
def test_student_may_edit_until_enrolling(status):
    assert es.can_student_edit_application(status)


@pytest.mark.parametrize('status', ['Enrolling', 'Enrolled', 'Rejected', 'Failed', 'Dropped', 'Not Enrolled', '', None, 'Nonsense'])
def test_student_may_not_edit_from_enrolling_or_closed(status):
    assert not es.can_student_edit_application(status)


def test_program_locked_after_evaluation():
    assert not es.is_program_locked('Pending') and not es.is_program_locked('In Review')
    for st in ('Approved', 'Scheduled', 'Passed', es.ELIGIBLE):
        assert es.is_program_locked(st)
    assert es.is_evaluated('Passed') and not es.is_evaluated('In Review')


# --- C: force to enrolling -------------------------------------------------

def test_capacity_label_and_batch_capacity():
    assert pl.capacity_label('2A', 37, 40) == '2A — 37/40'
    assert pl.batch_capacity_error(3, 37, 40) is None
    assert pl.batch_capacity_error(4, 37, 40) == 'The section needs 4 seat(s), has 3.'
    assert pl.batch_capacity_error(1, 45, 40) == 'The section needs 1 seat(s), has 0.'


def test_mixed_programs():
    assert pl.mixed_programs_error(['BSCS', 'BSCS ']) is None
    msg = pl.mixed_programs_error(['BSCS', 'BSBA', None])
    assert 'BSBA' in msg and 'BSCS' in msg and '(no program)' in msg


def test_parse_ids():
    assert pl.parse_ids('3,1,3') == [1, 3]
    assert pl.parse_ids([5, '2']) == [2, 5]
    for bad in ('', [], 'a,b', [0], None):
        with pytest.raises(pl.PlacementError):
            pl.parse_ids(bad)
