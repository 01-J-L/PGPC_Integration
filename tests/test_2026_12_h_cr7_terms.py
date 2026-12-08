"""CR-7: one term service for both screens and the timer."""
import datetime
import json
import os
import subprocess
import sys
import threading

import pytest

from conftest import ROOT, login_as, login_student, make_student
from h_helpers import faculty_login, flashes, footprint, make_user, set_setting, use_term
from i_helpers import FOLLOWS

Y = ('2040-2041', '2041-2042')


@pytest.fixture()
def T(dbx):
    """Three far-away terms; the first is active on both sides. Cleans up after itself."""
    old = dbx.one("SELECT id FROM academic_terms WHERE is_active=1")
    keep = dbx.q("SELECT * FROM system_settings")
    ids = {'t2': use_term(dbx, Y[0], '2nd Semester')['id'], 't3': use_term(dbx, Y[1], '1st Semester')['id']}
    ids['t1'] = use_term(dbx, Y[0], '1st Semester')['id']
    dbx.x("DELETE FROM academic_term_dates")
    dbx.x("UPDATE applicants SET application_status='Dropped' WHERE application_status='Enrolled'")
    yield ids
    dbx.x("DELETE FROM academic_term_dates")
    if old:
        dbx.x("UPDATE academic_terms SET is_active=(id=%s)", (old['id'],))
    dbx.x("DELETE FROM system_settings")
    for r in keep:
        set_setting(dbx, r['setting_key'], r['setting_value'] if r['setting_value'] is not None else '')


def enrolled(dbx, program):
    s = make_student(dbx, program, status='Enrolled', student_type='old')
    dbx.x("UPDATE applicants SET academic_year=%s WHERE applicant_id=%s", (Y[0], s['applicant_id']))
    return s


def status(dbx, s):
    return dbx.one("SELECT application_status, original_enrollment_status, original_academic_term FROM applicants WHERE applicant_id=%s",
                   (s['applicant_id'],))


def everywhere(app, dbx):
    """The term every part of the system uses right now."""
    with app.app_context():
        from website.auth import _get_active_term
        from website.admin_tools.common import active_term
        from website.faculty.main.routes import grading_active_term
        from website.terms import SEMESTER_LABELS
        a, b, (gy, gs) = _get_active_term(), active_term(), grading_active_term()
        g = dbx.one("SELECT active_school_year, active_semester FROM grading_settings ORDER BY id LIMIT 1")
        return {'enrollment': (a['year_name'], a['semester']), 'registration': (b.year_name, b.semester),
                'faculty': (gy, SEMESTER_LABELS[gs]), 'grading': (g['active_school_year'], g['active_semester'])}


def dates(client, tid, start, end):
    login_as(client, 'admin', name='Admin One')
    client.post('/admin/academic-term/%d/dates' % tid, data={'start_date': start, 'end_date': end})
    return flashes(client)


def all_dates(client, T):
    dates(client, T['t1'], '2040-08-10', '2040-12-18')
    dates(client, T['t2'], '2041-01-11', '2041-05-28')
    dates(client, T['t3'], '2041-08-09', '2041-12-17')


def automatic(client, on=True):
    login_as(client, 'admin', name='Admin One')
    client.post('/admin/academic-term/mode', data={'mode': 'automatic' if on else 'manual'})
    return flashes(client)


def run_at(app, day):
    import mysql.connector
    from conftest import _raw_conn, DB_NAME
    from website import terms
    conn = _raw_conn(DB_NAME)
    cur = conn.cursor(dictionary=True, buffered=True)
    try:
        out = terms.advance(cur, today=day)
        conn.commit()
        return out
    finally:
        conn.close()


@pytest.mark.parametrize('screen', ['enrollment', 'faculty'])
def test_manual_change_is_the_same_from_both_screens(app, client, dbx, program, T, screen):
    s, enrolling = enrolled(dbx, program), make_student(dbx, program, status='Enrolling')
    money = {k: v for k, v in footprint(dbx, s).items() if k != 'applicant'}
    admin = make_user(dbx, 'admin', system='admission')
    set_setting(dbx, FOLLOWS, '0' if screen == 'faculty' else '1')     # 2026-12-I: the faculty form exists only with the flag OFF
    for key, want in (('t2', (Y[0], '2nd Semester')), ('t3', (Y[1], '1st Semester'))):          # both transitions
        dbx.x("UPDATE applicants SET application_status='Enrolled', original_enrollment_status=NULL WHERE applicant_id=%s", (s['applicant_id'],))
        if screen == 'enrollment':
            login_as(client, 'registrar', name='Reg One')
            page = client.get('/admin/academic-term/%d/open' % T[key]).get_data(as_text=True)
            assert '<strong>1</strong> Enrolled student(s) move' in page and 'still Enrolling' in page
            client.post('/admin/academic-term/toggle/%d' % T[key], data={'action': 'open'})
        else:
            c = faculty_login(app, admin)
            start, end = ('2041-01-11', '2041-05-28') if key == 't2' else ('2041-08-09', '2041-12-17')
            form = {'select_year': '', 'new_year': want[0], 'current_semester': want[1][0], 'active_start_date': '2040-08-01',
                    'active_end_date': '2042-06-30', 'sem_start_date': start, 'sem_end_date': end}
            r = c.post('/faculty/system-settings', data=form)
            html = r.get_data(as_text=True)
            assert r.status_code == 200 and '<strong>1</strong> Enrolled student(s) move' in html        # shown first, nothing moved
            assert status(dbx, s)['application_status'] == 'Enrolled'
            r = c.post('/faculty/system-settings', data=dict(form, confirm_change=str(T[key])))
            assert r.status_code == 302, r.get_data(as_text=True)[:500]
        assert set(everywhere(app, dbx).values()) == {want}, everywhere(app, dbx)
        st = status(dbx, s)
        assert st['application_status'] == 'Eligible for Enrollment' and st['original_enrollment_status'] == 'Enrolled'
        assert status(dbx, enrolling)['application_status'] == 'Enrolling'
        assert {k: v for k, v in footprint(dbx, s).items() if k != 'applicant'} == money
        row = dbx.one("SELECT performed_by, details FROM enrollment_audit_log WHERE action='term_open' ORDER BY id DESC LIMIT 1")
        assert json.loads(row['details'])['trigger'] == screen


def test_opening_clears_the_old_end_date_so_scheduling_is_not_locked(app, client, dbx, T):
    set_setting(dbx, 'semester_end_date', '2000-01-01')
    set_setting(dbx, 'school_year_end', '2000-01-01')
    login_as(client, 'admin')
    client.post('/admin/academic-term/toggle/%d' % T['t2'], data={'action': 'open'})
    with app.app_context():
        from website.faculty.main.routes import academic_term_status
        assert academic_term_status() == (False, None)


def test_saving_dates_of_the_current_term_moves_nobody(app, dbx, program, T):
    set_setting(dbx, FOLLOWS, '0')
    s = enrolled(dbx, program)
    c = faculty_login(app, make_user(dbx, 'admin', system='admission'))
    r = c.post('/faculty/system-settings', data={'select_year': '', 'new_year': Y[0], 'current_semester': '1', 'active_start_date': '2040-08-01',
                                                 'active_end_date': '2041-06-30', 'sem_start_date': '2040-08-10', 'sem_end_date': '2040-12-18'})
    assert r.status_code == 302 and status(dbx, s)['application_status'] == 'Enrolled'
    assert str(dbx.one("SELECT end_date FROM academic_term_dates WHERE academic_term_id=%s", (T['t1'],))['end_date']) == '2040-12-18'


def test_manual_mode_never_changes_by_date(app, client, dbx, T):
    all_dates(client, T)
    assert run_at(app, datetime.date(2041, 9, 1))[0] == 'off'
    assert everywhere(app, dbx)['enrollment'] == (Y[0], '1st Semester')


def test_automatic_is_refused_until_the_dates_are_right(app, client, dbx, T):
    assert 'no next term' in automatic(client)
    dates(client, T['t1'], '2040-08-10', '2040-12-18')
    dates(client, T['t2'], '2040-12-01', '2041-05-28')
    assert 'overlap' in automatic(client)
    dates(client, T['t2'], '2041-01-11', '2041-05-28')
    assert 'Automatic term change is ON' in automatic(client)
    page = client.get('/admin/manage-academic-term').get_data(as_text=True)
    assert 'Next change' in page and 'January 11, 2041' in page
    # while it is ON, a date that would break it is refused
    assert 'would break it' in dates(client, T['t2'], '2040-11-01', '2041-05-28')
    assert str(dbx.one("SELECT start_date FROM academic_term_dates WHERE academic_term_id=%s", (T['t2'],))['start_date']) == '2041-01-11'
    # only the administrator switches it; the flags page cannot bypass the check
    login_as(client, 'registrar')
    client.post('/admin/academic-term/mode', data={'mode': 'manual'})
    login_as(client, 'admin')
    client.post('/admin/tools/feature-flags', data={'flag': 'h7_automatic_term', 'value': '0'})
    assert dbx.one("SELECT setting_value v FROM system_settings WHERE setting_key='h7_automatic_term'")['v'] == '1'


def test_automatic_both_transitions_once_each(app, client, dbx, program, T):
    all_dates(client, T)
    automatic(client)
    s = enrolled(dbx, program)
    money = {k: v for k, v in footprint(dbx, s).items() if k != 'applicant'}
    assert run_at(app, datetime.date(2041, 1, 10))[0] == 'nothing'
    assert run_at(app, datetime.date(2041, 1, 11))[0] == 'opened'
    assert set(everywhere(app, dbx).values()) == {(Y[0], '2nd Semester')}
    assert status(dbx, s)['application_status'] == 'Eligible for Enrollment'
    dbx.x("UPDATE applicants SET application_status='Enrolled' WHERE applicant_id=%s", (s['applicant_id'],))      # re-enrolled
    for _ in range(3):
        assert run_at(app, datetime.date(2041, 1, 11))[0] == 'nothing'
    assert status(dbx, s)['application_status'] == 'Enrolled'
    assert run_at(app, datetime.date(2041, 8, 9))[0] == 'opened'
    assert set(everywhere(app, dbx).values()) == {(Y[1], '1st Semester')}
    assert dbx.one("SELECT setting_value v FROM system_settings WHERE setting_key='semester_end_date'")['v'] == '2041-12-17'
    assert {k: v for k, v in footprint(dbx, s).items() if k != 'applicant'} == money
    row = dbx.one("SELECT performed_by, performed_role FROM enrollment_audit_log WHERE action='term_open' ORDER BY id DESC LIMIT 1")
    assert row == {'performed_by': 'Automatic term change', 'performed_role': 'system'}


def test_missed_date_goes_straight_to_the_right_term(app, client, dbx, T):
    all_dates(client, T)
    automatic(client)
    assert run_at(app, datetime.date(2041, 10, 1))[0] == 'opened'
    assert set(everywhere(app, dbx).values()) == {(Y[1], '1st Semester')}
    assert run_at(app, datetime.date(2041, 10, 2))[0] == 'nothing'


def test_a_term_closed_by_hand_is_not_reopened(app, client, dbx, T):
    all_dates(client, T)
    automatic(client)
    run_at(app, datetime.date(2041, 1, 11))
    login_as(client, 'admin')
    client.post('/admin/academic-term/toggle/%d' % T['t2'], data={'action': 'close'})
    assert run_at(app, datetime.date(2041, 1, 12))[0] == 'nothing'
    assert dbx.one("SELECT COUNT(*) n FROM academic_terms WHERE is_active=1")['n'] == 0


def test_notice_seven_days_before(app, client, dbx, program, T):
    enrolled(dbx, program)
    all_dates(client, T)
    assert 'ON' in automatic(client)
    with app.app_context():
        from website import db, terms
        cur = db.session.connection().connection.cursor(dictionary=True, buffered=True)
        assert terms.overview(cur, datetime.date(2041, 1, 3))['notice'] is None
        n = terms.overview(cur, datetime.date(2041, 1, 4))['notice']
        assert n['moves'] == 1
        db.session.rollback()


def test_two_admins_and_two_timers_at_once(app, client, dbx, program, T):
    all_dates(client, T)
    automatic(client)
    s = enrolled(dbx, program)
    gate, out = threading.Barrier(4), []

    def timer():
        gate.wait()
        out.append(run_at(app, datetime.date(2041, 1, 11))[0])

    def admin():
        c = app.test_client()
        login_as(c, 'admin')
        gate.wait()
        c.post('/admin/academic-term/toggle/%d' % T['t2'], data={'action': 'open'})
        out.append('opened' if 'Term opened' in flashes(c) else 'refused')
    before = dbx.one("SELECT COUNT(*) n FROM enrollment_audit_log WHERE action='term_open'")['n']
    ts = [threading.Thread(target=f) for f in (timer, timer, admin, admin)]
    [t.start() for t in ts]; [t.join() for t in ts]
    assert out.count('opened') == 1, out
    assert dbx.one("SELECT COUNT(*) n FROM enrollment_audit_log WHERE action='term_open'")['n'] == before + 1
    assert status(dbx, s)['application_status'] == 'Eligible for Enrollment'


def test_close_still_reverts(client, dbx, program, T):
    s = enrolled(dbx, program)
    login_as(client, 'admin')
    client.post('/admin/academic-term/toggle/%d' % T['t2'], data={'action': 'open'})
    client.post('/admin/academic-term/toggle/%d' % T['t2'], data={'action': 'close'})
    assert status(dbx, s) == {'application_status': 'Enrolled', 'original_enrollment_status': None, 'original_academic_term': None}


def test_old_disagreement_is_shown_and_aligned(app, client, dbx, program, T):
    s = enrolled(dbx, program)
    set_setting(dbx, 'current_semester', '2')
    login_as(client, 'admin')
    assert 'the faculty settings (school_year, current_semester) say 2nd Semester' in client.get('/admin/manage-academic-term').get_data(as_text=True)
    client.post('/admin/academic-term/align-faculty')
    assert set(everywhere(app, dbx).values()) == {(Y[0], '1st Semester')} and status(dbx, s)['application_status'] == 'Enrolled'


def test_the_script_itself(dbx, client, T):
    env = dict(os.environ)
    run = lambda *a: subprocess.run([sys.executable, 'scripts/advance_term.py', *a], cwd=ROOT, env=env, capture_output=True, text=True)
    r = run()
    assert r.returncode == 0 and '[off]' in r.stdout, r.stdout + r.stderr
    today = datetime.date.today()
    # a term that should have started yesterday, in the past of no other term
    dbx.x("UPDATE academic_terms SET is_active=(id=%s)", (T['t1'],))
    for tid, a, b in ((T['t1'], today - datetime.timedelta(120), today - datetime.timedelta(10)),
                      (T['t2'], today - datetime.timedelta(1), today + datetime.timedelta(90))):
        dates(client, tid, a.isoformat(), b.isoformat())
    assert 'ON' in automatic(client)
    assert '[opened, dry run]' in run('--dry-run').stdout
    assert dbx.one("SELECT is_active FROM academic_terms WHERE id=%s", (T['t1'],))['is_active'] == 1
    assert '[opened]' in run().stdout and '[nothing]' in run().stdout
    assert dbx.one("SELECT is_active FROM academic_terms WHERE id=%s", (T['t2'],))['is_active'] == 1
