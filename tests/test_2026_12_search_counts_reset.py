"""Search on User Management / Scheduling, grading dashboard counts, password reset from the View page."""
import pytest

from conftest import make_student
from h_helpers import PASSWORD, faculty_login, flashes, make_program, make_user, use_term


@pytest.fixture()
def world(dbx, app):
    use_term(dbx)
    bscs, crim = make_program(dbx, 'BSCS'), make_program(dbx, 'BSCRIM')
    return {'bscs': bscs, 'crim': crim,
            'admin': make_user(dbx, 'admin', system='admission'),
            'dean': make_user(dbx, 'dean', 'CCBA'),
            'chair': make_user(dbx, 'program_chair', program_id=bscs['id']),
            'teacher': make_user(dbx, 'faculty', program_id=bscs['id'], name='Zyxwv Searchable'),
            'other': make_user(dbx, 'faculty', program_id=bscs['id'], name='Plain Person'),
            'crim_teacher': make_user(dbx, 'faculty', program_id=crim['id'])}


def test_user_management_search(app, world):
    c = faculty_login(app, world['admin'])
    page = c.get('/faculty/users?q=zyxwv').get_data(as_text=True)
    assert 'Zyxwv Searchable' in page and 'Plain Person' not in page
    assert 'Plain Person' in c.get('/faculty/users').get_data(as_text=True)
    assert 'Zyxwv Searchable' in c.get('/faculty/users?q=' + world['teacher']['email']).get_data(as_text=True)
    assert 'No users found' in c.get('/faculty/users?q=%25_nobody_').get_data(as_text=True)


def test_scheduling_search(app, world):
    c = faculty_login(app, world['admin'])
    page = c.get('/faculty/scheduling?q=ZYXWV').get_data(as_text=True)
    assert 'Zyxwv Searchable' in page and 'Plain Person' not in page
    assert 'No faculty members match' in c.get('/faculty/scheduling?q=no-such-teacher').get_data(as_text=True)


def test_grading_dashboard_counts_enrolled_students_and_active_faculty(app, dbx, world):
    c = faculty_login(app, world['admin'])
    before = c.get('/faculty/grading-admin/dashboard')
    assert before.status_code == 200
    students_before = dbx.one("SELECT COUNT(*) n FROM applicants WHERE application_status='Enrolled'")['n']
    make_student(dbx, world['bscs'], status='Enrolled')
    make_student(dbx, world['bscs'], status='Dropped')          # not counted
    make_user(dbx, 'faculty', program_id=world['bscs']['id'], status='inactive')   # not counted
    page = c.get('/faculty/grading-admin/dashboard').get_data(as_text=True)
    assert str(students_before + 1) in page
    active = dbx.one("SELECT COUNT(*) n FROM users u LEFT JOIN programs p ON u.program_id = p.program_id "
                     "WHERE u.role='faculty' AND u.status='active' AND (p.program_code IS NOT NULL "
                     "OR u.expertise_type IN ('GENED','Minor'))")['n']
    assert str(active) in page
    assert faculty_login(app, world['dean']).get('/faculty/grading-admin/dashboard').status_code == 200


def _reset(client, target, password='NewPass123', confirm=None, reason='Forgot the password'):
    return client.post('/faculty/user/%d/reset-password' % target['id'],
                       data={'password': password, 'confirm_password': confirm or password, 'reason': reason})


def test_admin_resets_a_teacher_password(app, world):
    c = faculty_login(app, world['admin'])
    assert 'Reset Password' in c.get('/faculty/profile/%d' % world['teacher']['id']).get_data(as_text=True)
    assert _reset(c, world['teacher']).status_code == 302
    assert 'was reset' in flashes(c)
    faculty_login(app, world['teacher'], 'NewPass123')


def test_dean_resets_only_own_program_teachers(app, world):
    c = faculty_login(app, world['dean'])
    assert 'Reset Password' in c.get('/faculty/profile/%d' % world['teacher']['id']).get_data(as_text=True)
    _reset(c, world['teacher'])
    assert 'was reset' in flashes(c)
    assert 'Reset Password' not in c.get('/faculty/profile/%d' % world['crim_teacher']['id']).get_data(as_text=True)
    _reset(c, world['crim_teacher'])
    assert 'cannot reset' in flashes(c)
    faculty_login(app, world['crim_teacher'], PASSWORD)          # unchanged


def test_reset_refused_for_chair_and_bad_input(app, world):
    chair = faculty_login(app, world['chair'])
    assert 'Reset Password' not in chair.get('/faculty/profile/%d' % world['teacher']['id']).get_data(as_text=True)
    _reset(chair, world['teacher'])
    flashes(chair)
    faculty_login(app, world['teacher'], PASSWORD)
    admin = faculty_login(app, world['admin'])
    _reset(admin, world['teacher'], confirm='Different123')
    assert 'do not match' in flashes(admin)
    _reset(admin, world['teacher'], password='short')
    assert '8 characters' in flashes(admin)
    _reset(admin, world['teacher'], reason='')
    assert 'reason' in flashes(admin)
    faculty_login(app, world['teacher'], PASSWORD)
