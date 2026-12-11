"""The programs a dean holds are chosen in User Management; the dean's scope and dashboard follow them."""
from h_helpers import faculty_login, flashes, make_program, make_user, uniq


def held(dbx, uid):
    return sorted(r['program_id'] for r in dbx.q("SELECT program_id FROM dean_programs WHERE user_id=%s", (uid,)))


def test_admin_sets_the_programs_a_dean_holds_and_the_scope_follows(app, dbx):
    a, b, other = make_program(dbx), make_program(dbx), make_program(dbx)
    admin = faculty_login(app, make_user(dbx, 'admin'))
    dean = make_user(dbx, 'faculty', program_id=a['id'])

    admin.post('/faculty/user/%d/role' % dean['id'], data={'role': 'dean', 'reason': 'promoted'})
    assert 'Choose the programs the dean holds.' in flashes(admin)                  # a dean needs programs
    admin.post('/faculty/user/%d/role' % dean['id'], data={'role': 'dean', 'reason': 'promoted',
                                                            'dean_programs': [a['id'], b['id']]})
    assert held(dbx, dean['id']) == sorted([a['id'], b['id']])
    row = dbx.one("SELECT role, department FROM users WHERE id=%s", (dean['id'],))
    assert row == {'role': 'dean', 'department': None}

    with app.test_request_context():
        from website.faculty import permissions
        from website.models import User
        from website import db
        u = db.session.get(User, dean['id'])
        assert permissions.program_scope(u) == {a['code'], b['code']}
        assert permissions.label_in_scope('%s 1A' % b['code'], u)
        assert not permissions.label_in_scope('%s 1A' % other['code'], u)

    page = admin.get('/faculty/users').get_data(as_text=True)
    assert '%s, %s' % tuple(sorted([a['code'], b['code']])) in page

    # the dashboard: the programs combined by default, each one alone on request
    d = faculty_login(app, dict(dean, role='dean'))
    html = d.get('/faculty/dashboard').get_data(as_text=True)
    combined = 'My programs (%s)' % ' + '.join(sorted([a['code'], b['code']]))
    assert combined in html
    assert ("selectedValue = '%s'" % a['code']) in html and ("selectedValue = '%s'" % other['code']) not in html
    assert d.get('/faculty/dashboard?department=%s' % b['code']).status_code == 200

    # changing the role away clears the programs held
    admin.post('/faculty/user/%d/role' % dean['id'], data={'role': 'faculty', 'program_id': a['id'], 'reason': 'back to teaching'})
    assert 'was changed' in flashes(admin), flashes(admin)
    assert held(dbx, dean['id']) == []


def test_new_dean_with_programs_and_the_user_filter(app, dbx):
    a, b = make_program(dbx), make_program(dbx)
    admin = faculty_login(app, make_user(dbx, 'admin'))
    email = uniq('dean') + '@example.com'
    admin.post('/faculty/users', data={'full_name': 'New Dean', 'email': email, 'password': 'Passw0rd!x',
                                       'username': uniq('dn'), 'role': 'dean', 'dean_programs': [b['id']]})
    uid = dbx.one("SELECT id FROM users WHERE email=%s", (email,))['id']
    assert held(dbx, uid) == [b['id']]
    assert email in admin.get('/faculty/users?department=%s&role=dean' % b['code']).get_data(as_text=True)
    assert email not in admin.get('/faculty/users?department=%s&role=dean' % a['code']).get_data(as_text=True)


def test_a_dean_without_programs_keeps_the_department(app, dbx):
    with app.test_request_context():
        from website.faculty import permissions
        from website.models import User
        from website import db
        dean = make_user(dbx, 'dean', department='COC')
        assert permissions.program_scope(db.session.get(User, dean['id'])) == {'BSCRIM'}
