"""CR-5: faculty portal accounts, roles and scope, through the real routes with real sign-ins."""
import pytest

from h_helpers import (PASSWORD, faculty_login, flashes, make_load, make_program, make_section, make_subject,
                             make_user, uniq, use_term)


@pytest.fixture()
def world(dbx, app):
    term = use_term(dbx)
    bscs, bpa, crim = (make_program(dbx, c) for c in ('BSCS', 'BPA', 'BSCRIM'))
    w = {'term': term, 'bscs': bscs, 'bpa': bpa, 'crim': crim,
         'dean': make_user(dbx, 'dean', 'CCBA'), 'chair': make_user(dbx, 'program_chair', program_id=bscs['id']),
         'teacher': make_user(dbx, 'faculty', program_id=bscs['id']), 'cashier': make_user(dbx, 'cashier', system='admission')}
    w['admin'] = make_user(dbx, 'admin', system='admission')
    return w


def test_one_admin_account_signs_in_to_both_portals(app, dbx, world):
    a = world['admin']
    before = dbx.one("SELECT password_hash, `system` FROM users WHERE id=%s", (a['id'],))
    c = faculty_login(app, a)
    assert '/faculty/' in c.login_location and c.get('/faculty/users').status_code == 200
    e = app.test_client()
    r = e.post('/admin_login', data={'username': a['username'], 'password': PASSWORD})
    assert r.status_code == 302 and 'dashboard' in r.headers['Location']
    assert dbx.one("SELECT password_hash, `system` FROM users WHERE id=%s", (a['id'],)) == before
    dbx.x("INSERT INTO system_settings VALUES ('h5_admin_both_portals','0') ON DUPLICATE KEY UPDATE setting_value='0'")
    try:
        assert faculty_login(app, a).login_location.endswith('/teachers-load/admin')
    finally:
        dbx.x("DELETE FROM system_settings WHERE setting_key='h5_admin_both_portals'")


def test_other_enrollment_staff_stay_out(app, world):
    c = faculty_login(app, world['cashier'])
    assert 'login' in c.login_location and 'Admission system' in flashes(c)


def test_first_deployment_admin_only_when_missing(app, dbx):
    rows = dbx.q("SELECT id, username FROM users WHERE username='admin'")
    if rows:
        dbx.x("UPDATE users SET username='admin_parked' WHERE username='admin'")
    try:
        u = {'username': 'admin', 'role': 'admin'}        # the first admin is created on the admin sign-in page
        assert faculty_login(app, u, 'wrong-one').login_location.endswith('/teachers-load/admin')
        assert dbx.one("SELECT COUNT(*) n FROM users WHERE username='admin'")['n'] == 0
        import os
        faculty_login(app, u, os.environ['ADMIN_INITIAL_PASSWORD'])
        row = dbx.one("SELECT * FROM users WHERE username='admin'")
        assert row['role'] == 'admin' and row['system'] == 'admission'
        assert os.environ['ADMIN_INITIAL_PASSWORD'] not in row['password_hash']
    finally:
        dbx.x("DELETE FROM users WHERE username='admin'")
        if rows:
            dbx.x("UPDATE users SET username='admin' WHERE username='admin_parked'")


ACCOUNT_POSTS = ['/faculty/users', '/faculty/approve/{t}', '/faculty/user/delete/{t}', '/faculty/user/{t}/role',
                 '/faculty/user/{t}/deactivate', '/faculty/user/{t}/reactivate', '/faculty/grading-admin/faculty/delete/{t}']


@pytest.mark.parametrize('role', ['dean', 'chair', 'teacher'])
def test_only_admin_manages_users(app, dbx, world, role):
    target = make_user(dbx, 'faculty')
    row = lambda: dbx.one("SELECT role, status, full_name, email FROM users WHERE id=%s", (target['id'],))
    n = lambda: dbx.one("SELECT COUNT(*) n FROM users")['n']
    before, count = row(), n()
    c = faculty_login(app, world[role])
    for url in ['/faculty/users', '/faculty/approvals']:
        assert c.get(url).status_code == 302, url
    for url in ACCOUNT_POSTS:
        r = c.post(url.format(t=target['id']), data={'role': 'dean', 'department': 'CCBA', 'reason': 'because I say so',
                                                     'full_name': 'X', 'email': uniq('x') + '@example.com', 'password': 'Xx123456!'})
        assert r.status_code == 302 and r.headers['Location'].endswith('/faculty/dashboard') or r.headers['Location'].endswith('/faculty/'), url
    assert (row(), n()) == (before, count)


def test_list_shows_only_faculty_accounts(app, dbx, world):
    html = faculty_login(app, world['admin']).get('/faculty/users').get_data(as_text=True)
    for k in ('dean', 'chair', 'teacher'):
        assert world[k]['email'] in html
    assert world['cashier']['email'] not in html and world['admin']['email'] not in html
    assert 'Program Chair' in html


def test_enrollment_staff_cannot_be_reached_by_id(app, dbx, world):
    c = faculty_login(app, world['admin'])
    for key in ('cashier', 'admin'):
        uid = world[key]['id']
        before = dbx.one("SELECT * FROM users WHERE id=%s", (uid,))
        for url in ACCOUNT_POSTS[1:]:
            assert c.post(url.format(t=uid), data={'role': 'dean', 'department': 'CCBA', 'reason': 'typed the id'}).status_code == 404, url
        assert dbx.one("SELECT * FROM users WHERE id=%s", (uid,)) == before
    assert c.get('/faculty/profile/%d' % world['cashier']['id']).status_code == 404


def test_profile_of_others_cannot_be_edited(app, dbx, world):
    """Any signed-in teacher could change the administrator's e-mail and then reset the password."""
    data = {'full_name': 'Hacked', 'email': 'hacked@example.com', 'contact_number': '09170000000', 'expertise_type': 'GENED'}
    for who in ('teacher', 'chair', 'dean'):
        c = faculty_login(app, world[who])
        for target in (world['admin'], make_user(dbx, 'faculty')):
            before = dbx.one("SELECT full_name, email FROM users WHERE id=%s", (target['id'],))
            assert c.post('/faculty/profile/%d' % target['id'], data=data).status_code in (302, 404)
            assert dbx.one("SELECT full_name, email FROM users WHERE id=%s", (target['id'],)) == before
    c = faculty_login(app, world['teacher'])
    ok = dict(data, full_name='My New Name', email=world['teacher']['email'])
    c.post('/faculty/profile/%d' % world['teacher']['id'], data=ok)
    assert dbx.one("SELECT full_name FROM users WHERE id=%s", (world['teacher']['id'],))['full_name'] == 'My New Name'


def test_chair_cannot_widen_the_own_scope(app, dbx, world):
    c = faculty_login(app, world['chair'])
    c.post('/faculty/profile/%d' % world['chair']['id'], data={
        'full_name': 'Chair', 'email': world['chair']['email'], 'contact_number': '09170000000', 'expertise_type': 'PROFED',
        'major_program': world['crim']['id']})
    assert dbx.one("SELECT program_id FROM users WHERE id=%s", (world['chair']['id'],))['program_id'] == world['bscs']['id']


def test_add_edit_role_deactivate_delete(app, dbx, world):
    c = faculty_login(app, world['admin'])
    email = uniq('new') + '@example.com'
    c.post('/faculty/users', data={'full_name': 'New Chair', 'email': email, 'password': PASSWORD, 'role': 'program_chair',
                                   'program': world['bpa']['id']})
    u = dbx.one("SELECT * FROM users WHERE email=%s", (email,))
    assert (u['role'], u['program_id'], u['status'], u['system']) == ('program_chair', world['bpa']['id'], 'active', 'faculty')
    # a dean needs a department
    c.post('/faculty/user/%d/role' % u['id'], data={'role': 'dean', 'reason': 'promoted'})
    assert dbx.one("SELECT role FROM users WHERE id=%s", (u['id'],))['role'] == 'program_chair'
    c.post('/faculty/user/%d/role' % u['id'], data={'role': 'dean', 'department': 'COC', 'reason': 'promoted'})
    assert dbx.one("SELECT role, department FROM users WHERE id=%s", (u['id'],)) == {'role': 'dean', 'department': 'COC'}
    for bad in ('admin', 'superadmin', 'registrar'):
        c.post('/faculty/user/%d/role' % u['id'], data={'role': bad, 'reason': 'escalate'})
        assert dbx.one("SELECT role FROM users WHERE id=%s", (u['id'],))['role'] == 'dean'
    assert dbx.one("SELECT COUNT(*) n FROM enrollment_audit_log WHERE action='faculty_role_change' AND details LIKE %s",
                   ('%' + email + '%',))['n'] == 1
    # no history: a real delete is possible
    c.post('/faculty/user/delete/%d' % u['id'])
    assert dbx.one("SELECT 1 x FROM users WHERE id=%s", (u['id'],)) is None


def test_deactivated_teacher_is_signed_out_and_the_grades_stay(app, dbx, world, program):
    from conftest import make_student
    t = make_user(dbx, 'faculty')
    st = make_student(dbx, program)
    gid = dbx.x("INSERT INTO grades (student_id, subject_id, faculty_id, final_grade, final_grade_point) VALUES (%s,%s,%s,90,1.5)",
                (st['applicant_id'], program['subjects'][0], t['id']))
    tc = faculty_login(app, t)
    assert tc.get('/faculty/dashboard').status_code == 200
    c = faculty_login(app, world['admin'])
    c.post('/faculty/user/delete/%d' % t['id'])
    assert 'Deactivate it instead' in flashes(c)
    assert dbx.one("SELECT 1 x FROM users WHERE id=%s", (t['id'],))
    c.post('/faculty/user/%d/deactivate' % t['id'], data={'reason': ''})
    assert dbx.one("SELECT status FROM users WHERE id=%s", (t['id'],))['status'] == 'active'      # a reason is required
    c.post('/faculty/user/%d/deactivate' % t['id'], data={'reason': 'resigned'})
    assert tc.get('/faculty/dashboard').status_code == 302                                         # open session ends
    again = faculty_login(app, t)
    assert 'login' in again.login_location and 'deactivated' in flashes(again)
    assert dbx.one("SELECT final_grade FROM grades WHERE id=%s", (gid,))['final_grade'] == 90
    c.post('/faculty/user/%d/reactivate' % t['id'])
    assert 'login' not in faculty_login(app, t).login_location


def test_schedule_scope_dean_and_chair(app, dbx, world):
    t = world['teacher']
    for p in ('bscs', 'bpa', 'crim'):
        if not dbx.one("SELECT 1 x FROM sections WHERE program_id=%s AND section_name='1Z'", (world[p]['id'],)):
            make_section(dbx, world[p], '1Z')
    url = lambda p: '/faculty/section-grid/prog%s/sec1Z/sem1' % world[p]['id']
    expect = {'admin': ('bscs', 'bpa', 'crim'), 'dean': ('bscs', 'bpa'), 'chair': ('bscs',), 'teacher': ()}
    for who, allowed in expect.items():
        c = faculty_login(app, world[who])
        for p in ('bscs', 'bpa', 'crim'):
            assert (c.get(url(p)).status_code == 200) == (p in allowed), (who, p)
            lid = make_load(dbx, t, 'ZZ100', '%s 1Z' % world[p]['code'], day='Saturday')
            for path in ('/faculty/section-schedule/delete/%d' % lid, '/faculty/delete-schedule/%d/sem/1' % lid):
                c.post(path)
                gone = dbx.one("SELECT 1 x FROM teaching_loads WHERE id=%s", (lid,)) is None
                assert gone == (p in allowed), (who, p, path)
                if gone:
                    lid = make_load(dbx, t, 'ZZ100', '%s 1Z' % world[p]['code'], day='Saturday')
                    break
            dbx.x("DELETE FROM teaching_loads WHERE id=%s", (lid,))


def test_dean_and_chair_can_be_chosen_as_teacher(app, dbx, world):
    if not dbx.one("SELECT 1 x FROM sections WHERE program_id=%s AND section_name='1Z'", (world['bscs']['id'],)):
        make_section(dbx, world['bscs'], '1Z')
    html = faculty_login(app, world['admin']).get('/faculty/section-grid/prog%s/sec1Z/sem1' % world['bscs']['id']).get_data(as_text=True)
    for k in ('dean', 'chair', 'teacher'):
        name = dbx.one("SELECT full_name FROM users WHERE id=%s", (world[k]['id'],))['full_name']
        assert name in html, k
    c = faculty_login(app, world['chair'])
    for url in ('/faculty/my-schedule', '/faculty/grades/grade_management', '/faculty/my-analytics'):
        assert c.get(url).status_code == 200, url


def test_grade_records_scope(app, dbx, world):
    from conftest import make_student
    mine, other = make_student(dbx, world['bscs']), make_student(dbx, world['crim'])
    for who, sees_other in (('admin', True), ('dean', False), ('chair', False)):
        c = faculty_login(app, world[who])
        assert c.get('/faculty/grading-admin/student/%d/grades' % mine['applicant_id']).status_code == 200
        for tail in ('', '/print'):
            assert (c.get('/faculty/grading-admin/student/%d/grades%s' % (other['applicant_id'], tail)).status_code == 200) == sees_other, who
    assert faculty_login(app, world['teacher']).get('/faculty/grading-admin/student/%d/grades' % mine['applicant_id']).status_code == 302


def test_admin_cannot_encode_and_only_admin_changes_the_term(app, dbx, world):
    assert faculty_login(app, world['admin']).get('/faculty/grades/grade_management').status_code == 302
    before = dbx.q("SELECT id, is_active FROM academic_terms ORDER BY id")
    data = {'select_year': '2026-2027', 'current_semester': '2', 'active_start_date': '2026-08-01', 'active_end_date': '2027-06-01',
            'sem_start_date': '2027-01-10', 'sem_end_date': '2027-05-30'}
    for who in ('dean', 'chair', 'teacher'):
        c = faculty_login(app, world[who])
        page = c.get('/faculty/system-settings')
        assert page.status_code == 200 and b'Save Academic Term' not in page.data
        assert c.post('/faculty/system-settings', data=data).status_code == 302
    assert dbx.q("SELECT id, is_active FROM academic_terms ORDER BY id") == before


def test_chair_sees_rooms_but_does_not_change_them(app, dbx, world):
    c = faculty_login(app, world['chair'])
    assert c.get('/faculty/manage-rooms').status_code == 200
    name = uniq('ROOM')
    c.post('/faculty/manage-rooms', data={'room_name': name})
    assert dbx.one("SELECT 1 x FROM room WHERE room_name=%s", (name,)) is None
    d = faculty_login(app, world['dean'])
    d.post('/faculty/manage-rooms', data={'room_name': name})
    assert dbx.one("SELECT 1 x FROM room WHERE room_name=%s", (name,))


@pytest.mark.parametrize('who', ['admin', 'dean', 'chair', 'teacher'])
def test_every_page_of_the_role_opens(app, dbx, world, who):
    """No page a role may open answers 500."""
    from website.faculty import permissions as P
    c = faculty_login(app, world[who])
    role = world[who]['role']
    bad = []
    for r in app.url_map.iter_rules():
        name = r.endpoint.split('.', 1)[-1]
        if not r.endpoint.startswith('faculty_main.') or r.arguments or 'GET' not in r.methods or name in (
                'grading_logout', 'reset_time_slots', 'download_template'):
            continue
        res = c.get(r.rule)
        allowed = role in P.CAN[P.ENDPOINTS[name]]
        if res.status_code >= 500 or (allowed and res.status_code not in (200, 302)) or (not allowed and res.status_code not in (302, 403)):
            bad.append((r.rule, res.status_code, allowed))
    assert not bad
