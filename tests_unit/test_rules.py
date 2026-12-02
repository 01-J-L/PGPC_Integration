"""Status transitions (3.6), strict year-level sections (4.2), filters (2.4/3.3/3.5)."""
import pytest

from website import enrollment_status as es
from website.sections import year_rules as yr
from website.checkin import filters as F


# --- 3.6 -------------------------------------------------------------------

def test_existing_student_never_starts_as_passed():
    assert es.initial_status_for_application(True, False) == 'Eligible for Enrollment'
    assert es.initial_status_for_application(True, True) == 'Enrolling'
    assert es.initial_status_for_application(False) == 'Pending'


@pytest.mark.parametrize('new', ['Passed', 'Failed', 'Scheduled', 'Approved'])
def test_existing_student_cannot_be_put_on_admission_statuses(new):
    assert es.check_transition('Eligible for Enrollment', new, is_existing=True)


def test_allowed_transitions():
    assert es.check_transition('Enrolling', 'Eligible for Enrollment', True) is None
    assert es.check_transition('Approved', 'Passed', False) is None
    assert es.check_transition('Pending', 'Eligible for Enrollment', False)          # new student
    assert es.check_transition('Enrolled', 'Eligible for Enrollment', False) is None # continuing
    assert es.check_transition('Pending', 'Nonsense', False) == 'Invalid status.'


def test_is_existing_student():
    assert es.is_existing_student('Existing')
    assert not es.is_existing_student('New', 'old')            # the application's own type wins
    assert es.is_existing_student(None, 'old')
    assert es.is_existing_student(None, None, None, 'Enrolled')
    assert not es.is_existing_student(None, 'new')


# --- 4.2 -------------------------------------------------------------------

def sec(name, year, program='bscs', active=True):
    return {'section_name': name, 'year_level': year, 'program_id': program, 'is_active': active, 'program_code': 'BSCS'}


def test_third_year_only_in_third_year_sections():
    for name, year in (('1A', '1st Year'), ('2A', '2nd Year'), ('4A', '4th Year')):
        err = yr.check_section_for_student(sec(name, year), '3rd Year', 'bscs')
        assert err and '3rd Year' in err, name
    assert yr.check_section_for_student(sec('3A', '3rd Year'), '3rd Year', 'bscs') is None
    assert yr.check_section_for_student(sec('3B', 'Third Year'), '3rd Year', 'bscs') is None


def test_mislabeled_and_foreign_sections_are_refused():
    assert 'disagree' in yr.check_section_for_student(sec('1A', '3rd Year'), '3rd Year', 'bscs')
    assert 'another program' in yr.check_section_for_student(sec('3A', '3rd Year', program='bsba'), '3rd Year', 'bscs')
    assert 'not active' in yr.check_section_for_student(sec('3A', '3rd Year', active=False), '3rd Year', 'bscs')
    assert 'year level is not set' in yr.check_section_for_student(sec('3A', '3rd Year'), None, 'bscs')
    assert yr.check_section_for_student(None, '1st Year') == 'The selected section does not exist.'


def test_year_number_and_filtering():
    assert [yr.year_number(v) for v in ('1st Year', 'Second Year', '3', 4, 'Grade X')] == [1, 2, 3, 4, None]
    rows = [sec('1A', '1st Year'), sec('3A', '3rd Year'), sec('1B', '3rd Year'), sec('3B', '3rd Year')]
    assert [r['section_name'] for r in yr.same_year_sections(rows, '3rd Year')] == ['3A', '3B']


class _Cur:
    def __init__(self, row):
        self.row = row

    def execute(self, sql, params=None):
        self.sql = sql

    def fetchone(self):
        return self.row


def test_assert_section_allowed_uses_the_backend_rule():
    with pytest.raises(yr.SectionRuleError):
        yr.assert_section_allowed(_Cur(sec('1A', '1st Year')), 5, '3rd Year', program_id='bscs')
    assert yr.assert_section_allowed(_Cur(sec('3A', '3rd Year')), 5, '3rd Year', program_id='bscs')['section_name'] == '3A'
    with pytest.raises(yr.SectionRuleError):
        yr.assert_section_allowed(_Cur(None), 'x', '3rd Year')


# --- filters ----------------------------------------------------------------

def row(**kw):
    a = {'program_choice': 'BS Computer Science', 'enrollment_year_level': '3rd Year', 'academic_year': '2026-2027',
         'enrollment_semester': '1st Semester', 'application_status': 'Enrolling', 'last_name': 'Dela Cruz',
         'first_name': 'Juan', 'old_student_id': 'P2026001', 'control_number': 'A0001'}
    a.update(kw)
    return {'applicant': a, 'cl': {'kind': kw.get('kind', 'existing'), 'control_number': 'PGPC-26-0001'}, 'state': kw.get('state', 'pending')}


def test_filters_combine_with_and():
    r = row()
    assert F.row_matches(r, {})
    assert F.row_matches(r, {'program': 'bs computer science', 'year_level': 'Third Year', 'semester': '1st Sem',
                             'academic_year': '2026-2027', 'enrollment_status': 'Enrolling', 'student_type': 'existing',
                             'checklist_status': 'pending', 'q': 'pgpc-26'})
    assert not F.row_matches(r, {'program': 'BS Computer Science', 'year_level': '2nd Year'})
    assert not F.row_matches(r, {'student_type': 'new'})
    assert not F.row_matches(r, {'checklist_status': 'ready'})
    assert F.row_matches(r, {'q': 'cruz, juan'}) and not F.row_matches(r, {'q': 'santos'})


def test_read_filters_keeps_old_query_parameters():
    f = F.read_filters({'state': 'ready', 'show': 'all', 'q': ' x '})
    assert f['checklist_status'] == 'ready' and f['approval_status'] == '' and f['q'] == 'x'
    assert F.read_filters({'show': 'pending'})['approval_status'] == 'pending'


def test_items_and_pagination():
    items = [{'met': True}, {'met': False}, {'met': False}]
    assert len(F.filter_items(items, 'pending')) == 2 and len(F.filter_items(items, 'approved')) == 1
    assert len(F.filter_items(items, '')) == 3
    p = F.paginate(list(range(130)), 2, 100)
    assert p['rows'] == list(range(100, 130)) and p['pages'] == 2 and p['first'] == 101 and p['last'] == 130
    assert F.paginate([], 5, 'x')['page'] == 1
    assert F.paginate(list(range(10)), 99, 25)['page'] == 1
    # Admin lists page 10 rows at a time by default.
    assert F.paginate(list(range(30)), 1, None)['per_page'] == 10
