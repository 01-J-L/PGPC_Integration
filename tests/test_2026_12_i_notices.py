"""Round 2026-12-I, 3.6: one notice per teacher and per save, with an ON / OFF switch."""
import threading

import pytest

from h_helpers import faculty_login, flashes, make_program, make_section, make_user, uniq, use_term
from i_helpers import count_queries, flag

KEY = 'notify_faculty_on_assignment'


@pytest.fixture()
def w(app, dbx, monkeypatch):
    """One section, three subjects, three teachers; e-mails are collected instead of sent."""
    from website.faculty import load_notices
    from website.faculty.main import routes
    use_term(dbx, '2026-2027', '1st Semester')
    x = {'mail': [], 'old_mail': [], 'program': make_program(dbx, uniq('NP'))}
    x['section'] = make_section(dbx, x['program'], '1A')
    x['codes'] = [uniq('NC') for _ in range(3)]
    for c in x['codes']:
        dbx.x("INSERT INTO courses (program_id, course_code, course_description, units, year, semester) VALUES (%s,%s,%s,3,1,1)",
              (x['program']['id'], c, 'Title of ' + c))
    x['room'] = uniq('NR')
    dbx.x("INSERT INTO room (room_name) VALUES (%s)", (x['room'],))
    x['t1'], x['t2'], x['gone'] = make_user(dbx, 'faculty'), make_user(dbx, 'faculty'), make_user(dbx, 'faculty')
    x['admin'] = make_user(dbx, 'admin', system='admission')
    x['c'] = faculty_login(app, x['admin'])
    x['grid'] = '/faculty/section-grid/prog%s/sec1A/sem1' % x['program']['id']
    x['publish'] = '/faculty/section-grid/publish/%s/sec1A/sem1' % x['program']['id']
    x['publish'] = '/faculty/section-grid/publish/%s/sec1A/sem1' % x['program']['id']
    monkeypatch.setattr(load_notices, '_start', lambda app, mails: x['mail'].extend(mails))
    monkeypatch.setattr(routes, 'send_message', lambda m: x['old_mail'].append(m.recipients[0]) or True)
    yield x
    dbx.x("DELETE FROM system_settings WHERE setting_key=%s", (KEY,))


def switch(w, on, client=None):
    c = client or w['c']
    c.post('/faculty/system-settings/notify-assignment', data={'notify': '1' if on else '0'})
    return flashes(c)


def add(w, i, teacher, day='Monday', start='08:00', end='10:00'):
    w['c'].post(w['grid'], data={'add_schedule_submit': '1', 'course': w['codes'][i], 'faculty': str(teacher['id']), 'room': w['room'],
                                 'day': day, 'time_start': start, 'time_end': end})
    return flashes(w['c'])


def edit(w, dbx, i, teacher, day='Monday', start='08:00', end='10:00'):
    lid = load(dbx, w, i)['id']
    w['c'].post(w['grid'], data={'update_schedule_submit': '1', 'schedule_id': lid, 'course': w['codes'][i], 'faculty': str(teacher['id']),
                                 'room': w['room'], 'day': day, 'time_start': start, 'time_end': end})
    return flashes(w['c'])


def load(dbx, w, i):
    return dbx.one("SELECT * FROM teaching_loads WHERE course_code=%s", (w['codes'][i],))


def publish(w, client=None):
    c = client or w['c']
    r = c.post(w['publish'])
    assert r.status_code == 302, r.status_code
    return flashes(c)


def notes(dbx, user):
    return [r['message'] for r in dbx.q("SELECT message FROM notifications WHERE user_id=%s ORDER BY id", (user['id'],))]


def test_publish_gives_one_notice_per_teacher_and_never_twice(app, dbx, w):
    assert 'ON' in switch(w, True)
    for i, d in enumerate(('Monday', 'Tuesday')):
        assert 'DRAFT' in add(w, i, w['t1'], d)
    add(w, 2, w['t2'], 'Friday')
    assert notes(dbx, w['t1']) == []                                        # a draft is nobody's class yet
    publish(w)
    mine = notes(dbx, w['t1'])
    assert len(mine) == 1 and 'assigned 2 loads' in mine[0]
    label = w['program']['code'] + ' 1A'
    for part in (label, w['codes'][0], 'Title of ' + w['codes'][1], 'Monday 8:00 AM-10:00 AM', w['room'], '1st Semester 2026-2027'):
        assert part in mine[0]
    assert len(notes(dbx, w['t2'])) == 1 and 'assigned 1 load:' in notes(dbx, w['t2'])[0]
    assert sorted(m[0] for m in w['mail']) == sorted([w['t1']['email'], w['t2']['email']]) and w['old_mail'] == []
    assert 'No changes' in publish(w)                                       # again
    assert len(notes(dbx, w['t1'])) == 1 and len(w['mail']) == 2
    c = faculty_login(app, w['t1'])                                         # what the teacher sees
    assert 'assigned 2 loads' in c.get('/faculty/notifications').get_data(as_text=True)


def test_edit_reassign_and_delete(dbx, w):
    switch(w, True)
    add(w, 0, w['t1'])
    publish(w)
    n = lambda u: len(notes(dbx, u))
    edit(w, dbx, 0, w['t1'])                                                # saved again without a change
    assert n(w['t1']) == 1
    edit(w, dbx, 0, w['t1'], start='13:00', end='15:00')
    assert n(w['t1']) == 2 and 'changed' in notes(dbx, w['t1'])[-1] and '1:00 PM-3:00 PM' in notes(dbx, w['t1'])[-1]
    edit(w, dbx, 0, w['t2'], start='13:00', end='15:00')
    assert n(w['t1']) == 3 and 'removed' in notes(dbx, w['t1'])[-1]
    assert n(w['t2']) == 1 and 'assigned 1 load' in notes(dbx, w['t2'])[-1]
    w['c'].post('/faculty/section-schedule/delete/%d' % load(dbx, w, 0)['id'])
    assert load(dbx, w, 0) is None and n(w['t2']) == 2 and 'removed' in notes(dbx, w['t2'])[-1]
    # a draft that is edited and deleted tells nobody
    add(w, 1, w['t1'])
    edit(w, dbx, 1, w['t2'])
    w['c'].post('/faculty/delete-schedule/%d/sem/1' % load(dbx, w, 1)['id'])
    assert load(dbx, w, 1) is None and n(w['t1']) == 3 and n(w['t2']) == 2
    assert w['old_mail'] == []


def test_teacher_grid(dbx, w):
    """A saved class can be edited from one teacher's grid: the change goes through the section page and back."""
    switch(w, True)
    add(w, 0, w['t1'])
    publish(w)
    before = len(notes(dbx, w['t1']))
    back = '/faculty/schedule-grid/%d/sem/1' % w['t1']['id']
    html = w['c'].get(back).get_data(as_text=True)
    assert 'Edit Class' in html and 'openClassEditor' in html and 'View only' not in html
    r = w['c'].post(w['grid'], data={'update_schedule_submit': '1', 'schedule_id': load(dbx, w, 0)['id'],
                                     'course': w['codes'][0], 'faculty': str(w['t1']['id']), 'room': w['room'],
                                     'day': 'Tuesday', 'time_start': '13:00', 'time_end': '15:00', 'back': back})
    assert r.status_code == 302 and r.headers['Location'].endswith(back)
    assert load(dbx, w, 0)['day'] == 'Tuesday' and load(dbx, w, 0)['is_published']
    assert len(notes(dbx, w['t1'])) == before + 1 and 'changed' in notes(dbx, w['t1'])[-1]
    # an outside address is never followed
    r = w['c'].post(w['grid'], data={'update_schedule_submit': '1', 'schedule_id': load(dbx, w, 0)['id'],
                                     'course': w['codes'][0], 'faculty': str(w['t1']['id']), 'room': w['room'],
                                     'day': 'Tuesday', 'time_start': '13:00', 'time_end': '15:00', 'back': '//evil.example'})
    assert 'evil' not in r.headers['Location']


def test_off_means_nothing_and_unset_is_as_before(dbx, w):
    add(w, 0, w['t1'])                                                      # nobody has chosen yet
    publish(w)
    assert notes(dbx, w['t1']) == [] and w['mail'] == [] and w['old_mail'] == [w['t1']['email']]
    assert 'OFF' in switch(w, False)
    add(w, 1, w['t1'], 'Tuesday')
    assert 'switched off' in publish(w)
    w['c'].post('/faculty/delete-schedule/%d/sem/1' % load(dbx, w, 1)['id'])
    assert notes(dbx, w['t1']) == [] and w['mail'] == [] and len(w['old_mail']) == 1
    switch(w, True)
    with flag(dbx, 'i6_assignment_notifications', '0'):                     # the feature flag brings the old behaviour back
        add(w, 2, w['t2'], 'Friday')
        publish(w)
        assert notes(dbx, w['t2']) == [] and w['old_mail'][-1] == w['t2']['email']
        assert 'notify-assignment' not in w['c'].get('/faculty/system-settings').get_data(as_text=True)


def test_not_for_the_actor_or_an_inactive_account(app, dbx, w):
    switch(w, True)
    dean = make_user(dbx, 'program_chair', program_id=w['program']['id'])
    w['c'] = faculty_login(app, dean)
    add(w, 0, dean)
    add(w, 1, w['gone'], 'Tuesday')
    dbx.x("UPDATE users SET status='inactive' WHERE id=%s", (w['gone']['id'],))
    publish(w)
    assert load(dbx, w, 1)['is_published'] == 1
    assert notes(dbx, dean) == [] and notes(dbx, w['gone']) == [] and w['mail'] == []


def test_two_publish_clicks_at_once(app, dbx, w):
    switch(w, True)
    for i, d in enumerate(('Monday', 'Tuesday', 'Friday')):
        add(w, i, w['t1'], d)
    cs = [faculty_login(app, w['admin']) for _ in range(3)]
    ts = [threading.Thread(target=publish, args=(w, c)) for c in cs]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert len(notes(dbx, w['t1'])) == 1


def test_many_classes_cost_one_insert(dbx, w):
    switch(w, True)
    ids = [make_user(dbx, 'faculty') for _ in range(12)]
    n = []
    for size in (3, 12):
        for k in range(size):
            lid = dbx.x("INSERT INTO teaching_loads (user_id, course_code, course_description, section, day, time_start, time_end, room, school_year, "
                        "is_published) VALUES (%s,%s,'T',%s,'Monday','08:00','09:00','R','2026-2027',0)",
                        (ids[k]['id'], w['codes'][0], w['program']['code'] + ' 1A'))
            dbx.x("INSERT INTO teaching_load_terms (teaching_load_id, semester) VALUES (%s,1)", (lid,))
        with count_queries() as q:
            publish(w)
        n.append(q[0])
    assert n[1] - n[0] <= 9 + 1                                             # only the UPDATE of each class grows, not the notices
    assert len(notes(dbx, ids[11])) == 1


def test_mail_failure_never_reaches_the_schedule(app, dbx, w, monkeypatch):
    from website.faculty import load_notices
    from website import mailer
    monkeypatch.setattr(mailer, 'send_email', lambda *a, **k: 1 / 0)
    load_notices.send_all(app, [('a@example.com', 'A <b>', 'x'), ('b@example.com', None, 'y')])          # swallowed


@pytest.mark.parametrize('role', ['dean', 'program_chair', 'faculty'])
def test_only_the_administrator_switches(app, dbx, w, role):
    c = faculty_login(app, make_user(dbx, role, department='CCBA', program_id=w['program']['id']))
    assert 'permission' in switch(w, True, c)
    assert dbx.one("SELECT * FROM system_settings WHERE setting_key=%s", (KEY,)) is None
    html = c.get('/faculty/system-settings').get_data(as_text=True)
    assert 'Turn ON' not in html


def test_switch_is_audited(dbx, w):
    switch(w, True)
    assert 'ON' in switch(w, True)
    n = dbx.q("SELECT details FROM enrollment_audit_log WHERE action='notify_assignment' ORDER BY id DESC LIMIT 1")
    assert '"after": "1"' in n[0]['details']


def test_text():
    import datetime as dt
    from website.faculty.load_notices import compare, message
    a = {'user_id': 1, 'published': True, 'code': 'CS1', 'title': 'Intro', 'section': 'BSCS 1A', 'day': 'Monday', 'start': dt.time(8),
         'end': dt.time(9), 'room': 'R1', 'year': '2026-2027', 'semester': 3}
    assert compare(a, dict(a)) == [] and compare(None, dict(a, published=False)) == []
    assert [k for _, k, _ in compare(a, dict(a, user_id=2))] == ['removed', 'assigned']
    assert compare(a, dict(a, published=False))[0][1] == 'removed'
    t = message([('assigned', a)] * 20 + [('removed', a)])
    assert t.startswith('You were assigned 20 loads: BSCS 1A - CS1 Intro (Monday 8:00 AM-9:00 AM, R1)') and 'and 5 more' in t
    assert '1 class was removed from your schedule' in t and t.endswith('Term: Summer 2026-2027.')
