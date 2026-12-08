"""CR-3: Equalize (A-Z alternating) and Shuffle: preview, apply, registration forms follow, exact undo."""
import re
import threading

import pytest

from conftest import login_as
from h_helpers import flashes, footprint, make_load, make_user, set_setting
from test_2026_12_h_cr4_undo import enrolled_with_partial_payment
from test_phase3_regform import create, schedule, student_in, world          # noqa: F401
from test_phase4_finance import fees                                          # noqa: F401

URL = '/admin/section-tools/arrange'


def put(dbx, s, last, first='S', status=None):
    dbx.x("UPDATE applicants SET last_name=%s, first_name=%s, middle_name='' WHERE applicant_id=%s", (last, first, s['applicant_id']))
    if status:
        dbx.x("UPDATE applicants SET application_status=%s WHERE applicant_id=%s", (status, s['applicant_id']))
    return s


def preview(client, w, method='equalize', tick=False):
    q = {'program_id': w['pid'], 'year': 1, 'method': method, 'target': 'even', 'preview': '1'}
    if tick:
        q['include_finalized'] = '1'
    html = client.get(URL, query_string=q).get_data(as_text=True)
    hidden = dict(re.findall(r'<input type="hidden" name="(\w+)" value="([^"]*)">', html[html.find('arrange-preview'):]))
    hidden.pop('csrf_token', None)
    return html, hidden


def run(client, w, method='equalize', tick=False):
    html, hidden = preview(client, w, method, tick)
    client.post(URL + '/apply', data=hidden)
    return html, flashes(client), w_batch(w)


def w_batch(w):
    return w['dbx'].one("SELECT * FROM section_assignment_batches WHERE program_id=%s ORDER BY id DESC LIMIT 1", (w['pid'],))


def sec(dbx, s):
    return dbx.one("SELECT section_id FROM applicants WHERE applicant_id=%s", (s['applicant_id'],))['section_id']


@pytest.fixture()
def w(dbx, world):
    """A 101 and A 102 have classes in 1A and 1B (different hours), PE 1 only in 1A."""
    schedule(dbx, world, 'A 101', '1A', 'Monday', '08:00', '09:00')
    schedule(dbx, world, 'A 101', '1B', 'Monday', '10:00', '11:00')
    schedule(dbx, world, 'A 102', '1A', 'Tuesday', '08:00', '09:00')
    schedule(dbx, world, 'A 102', '1B', 'Tuesday', '10:00', '11:00')
    schedule(dbx, world, 'PE 1', '1A', 'Friday', '08:00', '09:00')
    return dict(world, dbx=dbx, A=world['sections']['1A'], B=world['sections']['1B'])


def agree(dbx, w):
    """Masterlist, cached counter and registration forms say the same."""
    for s in (w['A'], w['B']):
        n = dbx.one("SELECT COUNT(*) n FROM applicants WHERE section_id=%s AND application_status IN ('Enrolling','Enrolled')", (s,))['n']
        assert dbx.one("SELECT current_students n FROM sections WHERE id=%s", (s,))['n'] == n
    assert not dbx.q("SELECT f.id FROM registration_forms f JOIN applicants a ON a.applicant_id=f.applicant_id "
                     "WHERE f.program_id=%s AND f.section_id <> a.section_id", (w['pid'],))


def test_equalize_button_previews_then_59_become_30_and_29(client, dbx, w):
    names = ['Abad', 'Abella', 'Acosta', 'Aguilar'] + ['M%03d' % i for i in range(55)]
    studs = [put(dbx, student_in(dbx, w, section='1A' if i < 40 else '1B'), n) for i, n in enumerate(names)]
    gone = [put(dbx, student_in(dbx, w, section='1A'), 'Gone', status=st) for st in ('Dropped', 'Not Enrolled', 'Rejected')]
    arch = put(dbx, student_in(dbx, w, section='1B'), 'Archie')
    dbx.x("INSERT INTO archived_students (student_user_id, reason) VALUES (%s,'test')", (arch['student_user_id'],))
    dbx.x("UPDATE sections SET max_students=45 WHERE id=%s", (w['A'],))
    login_as(client, 'registrar', name='Reg One')
    before = {s['applicant_id']: sec(dbx, s) for s in studs + gone + [arch]}
    r = client.post('/admin/manage-sections', data={'action': 'distribute_year_level', 'program_title': w['title'], 'year_level': '1st Year'})
    assert r.status_code == 302 and 'method=equalize' in r.location and 'preview=1' in r.location
    html = client.get(r.location).get_data(as_text=True)
    assert {s['applicant_id']: sec(dbx, s) for s in studs + gone + [arch]} == before and not w_batch(w)      # nothing saved
    assert 'Archie, S &mdash; archived' in html and 'Gone' not in html
    assert re.search(r'id="arrange-moving">\d+ of 59 students will move<', html)
    dbx.x("DELETE FROM archived_students WHERE student_user_id=%s", (arch['student_user_id'],))
    dbx.x("UPDATE applicants SET application_status='Rejected' WHERE applicant_id=%s", (arch['applicant_id'],))

    _, msg, b = run(client, w)
    assert b and b['method'] == 'equalize', msg
    got = [sec(dbx, s) for s in studs]
    assert got == [(w['A'], w['B'])[i % 2] for i in range(59)] and got.count(w['A']) == 30
    assert all(sec(dbx, s) == before[s['applicant_id']] for s in gone)
    agree(dbx, w)
    # again: nobody moves
    html, _ = preview(client, w)
    assert '0 of 59 students will move' in html
    # and back
    client.post(URL + '/undo/%d' % b['id'])
    assert {s['applicant_id']: sec(dbx, s) for s in studs} == {s['applicant_id']: before[s['applicant_id']] for s in studs}, flashes(client)
    agree(dbx, w)


def test_shuffle_has_a_fresh_seed_side_by_side_lists_and_shuffle_again(client, dbx, w):
    for i in range(12):
        student_in(dbx, w, section='1A' if i % 2 else '1B')
    login_as(client, 'registrar')
    html, h1 = preview(client, w, 'shuffle')
    html2, h2 = preview(client, w, 'shuffle')
    assert h1['seed'] != h2['seed']
    assert 'id="shuffle-again"' in html and 'seed=' not in re.search(r'id="shuffle-again" href="([^"]+)"', html).group(1)
    assert '6 of 12 students will move' in html and html.count('aria-label="New list of') == 2
    assert 'from 1A' in html and 'from 1B' in html and '>stays<' in html
    assert 'id="shuffle-again"' not in preview(client, w)[0]


def test_enrolled_with_payment_moves_only_with_the_tick_and_undo_is_exact(app, client, dbx, w, fees):
    s = enrolled_with_partial_payment(app, client, dbx, w)
    home = sec(dbx, s)
    put(dbx, s, 'Zed')
    other = put(dbx, student_in(dbx, w, section='1A'), 'Abad')
    for x in (s, other):
        dbx.x("UPDATE applicants SET section_id=%s WHERE applicant_id=%s", (home, x['applicant_id']))
    dbx.x("UPDATE applicants SET is_section_permanent=NULL WHERE applicant_id=%s", (other['applicant_id'],))
    login_as(client, 'registrar', name='Reg One')
    html, _ = preview(client, w)
    assert 'Zed, S &mdash; checked in' in html and 'id="arrange-tick-hint"' in html
    before, other_before = footprint(dbx, s), footprint(dbx, other)
    _, msg, b = run(client, w, tick=True)
    assert sec(dbx, other) == w['A'] and sec(dbx, s) == w['B'], msg
    form = dbx.one("SELECT * FROM registration_forms WHERE student_user_id=%s", (s['student_user_id'],))
    assert form['section_id'] == w['B'] and form['status'] == 'finalized'
    ln = {r['code_key'][len(w['code']):]: r for r in dbx.q("SELECT * FROM registration_form_subjects WHERE registration_form_id=%s", (form['id'],))}
    assert ln['A101']['section_id'] == w['B'] and ln['A101']['schedule_text'].startswith('MON 10:00a')
    assert ln['PE1']['section_id'] == w['A'] and 'stayed in the old one' in msg                  # no PE class in 1B
    agree(dbx, w)
    mid = footprint(dbx, s)
    for k in ('payments', 'charges', 'assessment', 'checkins', 'numbers', 'clearance', 'records'):
        assert mid[k] == before[k], k
    assert 'Section:</div><div class="val c">1B</div>' in client.get('/admin/registration/forms/%d/print' % form['id']).get_data(as_text=True)
    client.post(URL + '/undo/%d' % b['id'])
    for f in (before, other_before):
        for x in f['forms']:
            x.pop('updated_at')
    after = [footprint(dbx, s), footprint(dbx, other)]
    for f in after:
        for x in f['forms']:
            x.pop('updated_at')
    assert after == [before, other_before], flashes(client)
    agree(dbx, w)


def test_hand_placed_subjects_stay_and_a_clash_leaves_the_student_out(client, dbx, w):
    teacher = make_user(dbx, 'faculty')
    ok, clash = put(dbx, student_in(dbx, w, section='1A'), 'Bok'), put(dbx, student_in(dbx, w, section='1A'), 'Clash')
    first = put(dbx, student_in(dbx, w, section='1A'), 'Abad')
    login_as(client, 'registrar')
    # PE 1 placed by hand in another section: for `clash` at the hour of 1B's A 101
    for s, name, day in ((ok, '1X', 'Saturday'), (clash, '1Y', 'Monday')):
        sid = dbx.x("INSERT INTO sections (program_id, year_level, section_name, section_letter, max_students, is_active) "
                    "VALUES (%s,'2nd Year',%s,%s,40,1)", (w['pid'], name, name[1]))
        make_load(dbx, teacher, w['code'] + 'PE1', '%s %s' % (w['code'], name), day=day, start='10:00', end='11:00')
        s['hand'], s['fid'] = sid, create(client, s, w['t1'])
        dbx.x("UPDATE registration_form_subjects SET section_id=%s WHERE registration_form_id=%s AND code_key=%s", (sid, s['fid'], w['code'] + 'PE1'))
    html, msg, b = run(client, w)
    assert 'Clash, S &mdash; a subject placed by hand overlaps the schedule of 1B' in html
    assert sec(dbx, clash) == w['A'] and sec(dbx, ok) == w['B'] and sec(dbx, first) == w['A'], msg
    ln = {r['code_key'][len(w['code']):]: r['section_id'] for r in dbx.q("SELECT * FROM registration_form_subjects WHERE registration_form_id=%s", (ok['fid'],))}
    assert ln == {'A101': w['B'], 'A102': w['B'], 'PE1': ok['hand']}


def score(dbx, w, s, teacher, value):
    gid = dbx.x("INSERT INTO grades (student_id, subject_id, faculty_id, p_q1) VALUES (%s,%s,%s,%s)", (s['applicant_id'], w['legacy']['A 101'], teacher['id'], value))
    dbx.x("INSERT INTO grade_terms (grade_id, academic_term_id, student_id, subject_id, faculty_id, section_id, linked_by) VALUES (%s,%s,%s,%s,%s,%s,'t')",
          (gid, w['t1'], s['applicant_id'], w['legacy']['A 101'], teacher['id'], w['A']))


def test_students_with_class_scores_are_left_out_and_block_the_undo(client, dbx, w):
    teacher = make_user(dbx, 'faculty')
    a, b_, c = [put(dbx, student_in(dbx, w, section='1A'), n) for n in ('Abad', 'Bato', 'Cruz')]
    score(dbx, w, b_, teacher, 0)                        # a zero is a score
    login_as(client, 'registrar')
    html, msg, b = run(client, w)
    assert 'Bato, S &mdash; already has class scores this term' in html
    assert [sec(dbx, s) for s in (a, b_, c)] == [w['A'], w['A'], w['B']], msg
    score(dbx, w, c, teacher, 10)
    client.post(URL + '/undo/%d' % b['id'])
    assert 'has class scores since' in flashes(client) and sec(dbx, c) == w['B']


def test_undo_is_refused_when_something_changed_since(client, dbx, w):
    a, b_ = put(dbx, student_in(dbx, w, section='1A'), 'Abad'), put(dbx, student_in(dbx, w, section='1A'), 'Bato')
    login_as(client, 'registrar')
    fid = create(client, b_, w['t1'])
    flashes(client)
    _, msg, b = run(client, w)
    assert sec(dbx, b_) == w['B'], msg
    row = dbx.one("SELECT id, section_id FROM registration_form_subjects WHERE registration_form_id=%s AND code_key=%s", (fid, w['code'] + 'A101'))
    dbx.x("UPDATE registration_form_subjects SET section_id=%s WHERE id=%s", (w['A'], row['id']))
    client.post(URL + '/undo/%d' % b['id'])
    assert 'registration form changed since' in flashes(client) and sec(dbx, b_) == w['B']
    dbx.x("UPDATE registration_form_subjects SET section_id=%s WHERE id=%s", (w['B'], row['id']))
    dbx.x("UPDATE applicants SET application_status='Dropped' WHERE applicant_id=%s", (b_['applicant_id'],))
    client.post(URL + '/undo/%d' % b['id'])
    assert 'is Dropped now' in flashes(client)
    dbx.x("UPDATE applicants SET application_status='Enrolling' WHERE applicant_id=%s", (b_['applicant_id'],))
    # the seat in 1A was given to somebody else
    student_in(dbx, w, section='1A')
    dbx.x("UPDATE sections SET max_students=2 WHERE id=%s", (w['A'],))
    client.post(URL + '/undo/%d' % b['id'])
    assert 'no room any more' in flashes(client) and sec(dbx, b_) == w['B']
    dbx.x("UPDATE sections SET max_students=40 WHERE id=%s", (w['A'],))
    client.post(URL + '/undo/%d' % b['id'])
    assert 'undone' in flashes(client) and sec(dbx, b_) == w['A']


def test_two_staff_apply_at_the_same_moment(app, client, dbx, w):
    studs = [student_in(dbx, w, section='1A') for _ in range(8)]
    login_as(client, 'registrar')
    _, hidden = preview(client, w)
    _, hidden2 = preview(client, w, 'shuffle')
    gate, out = threading.Barrier(3), []

    def go(data):
        c = app.test_client()
        login_as(c, 'registrar')
        gate.wait()
        c.post(URL + '/apply', data=data)
        out.append(flashes(c))
    ts = [threading.Thread(target=go, args=(d,)) for d in (hidden, hidden, hidden2)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert dbx.one("SELECT COUNT(*) n FROM section_assignment_batches WHERE program_id=%s", (w['pid'],))['n'] == 1, out
    assert sorted(1 for m in out if 'applied:' in m) == [1], out
    assert [sec(dbx, s) for s in studs].count(w['A']) == 4
    agree(dbx, w)


def test_flag_off_is_the_old_behaviour(client, dbx, w):
    studs = [put(dbx, student_in(dbx, w, section='1A'), 'N%d' % i) for i in range(4)]
    enrolled = put(dbx, student_in(dbx, w, section='1A'), 'Enr', status='Enrolled')
    login_as(client, 'registrar')
    set_setting(dbx, 'h3_equalize_shuffle', '0')
    try:
        html = client.get(URL, query_string={'program_id': w['pid'], 'year': 1}).get_data(as_text=True)
        assert 'Equalize' not in html and '4 student(s) to arrange' in html
        r = client.post('/admin/manage-sections', data={'action': 'distribute_year_level', 'program_title': w['title'], 'year_level': '1st Year'})
        assert 'arrange' not in r.location and 'distributed equally' in flashes(client)
        assert sec(dbx, enrolled) == w['A'] and [sec(dbx, s) for s in studs].count(w['A']) == 2
    finally:
        set_setting(dbx, 'h3_equalize_shuffle', '1')


def test_queries_do_not_grow_with_the_number_of_students(app, client, dbx, w):
    from sqlalchemy import event
    login_as(client, 'registrar')

    def count():
        n = [0]
        with app.app_context():
            from website import db
            eng = db.engine

        def hit(*a):
            n[0] += 1
        event.listen(eng, 'before_cursor_execute', hit)
        try:
            preview(client, w)
        finally:
            event.remove(eng, 'before_cursor_execute', hit)
        return n[0]
    for _ in range(3):
        create(client, student_in(dbx, w, section='1A'), w['t1'])
    small = count()
    for _ in range(12):
        create(client, student_in(dbx, w, section='1A'), w['t1'])
    assert count() <= small + 1
