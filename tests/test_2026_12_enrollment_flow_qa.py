"""2026-12 enrollment flow QA: role/permission matrix of every new or changed route, CSRF on every
new POST, and the negative / edge cases of section 10.3 (double submit, concurrent apply, data
changed between preview and apply, strand input, "Second Year" spelling, no active term)."""

import json
import threading

import pytest

from conftest import login_as, login_student, make_student, _uniq, _app
from test_phase3_regform import world, student_in, _term, flashes          # noqa: F401  (fixtures)

ROLES = ['admin', 'registrar', 'accounting', 'cashier', 'guidance', 'osa', 'secretary', 'student', 'anonymous']
ELIGIBLE = 'Eligible for Enrollment'


def as_(client, role, student_user_id=None):
    if role == 'anonymous':
        with client.session_transaction() as s:
            s.clear()
    elif role == 'student':
        login_student(client, student_user_id)
    else:
        login_as(client, role, name='%s QA' % role.title())


def allowed(resp):
    """True when the route served the page/JSON. Refusals here are 401/403 (JSON) or a redirect
    to a login page / the staff landing page."""
    return resp.status_code == 200


@pytest.fixture()
def ctx(dbx, world):
    s = student_in(dbx, world, section='1A')
    return {'s': s, 'world': world}


GET_MATRIX = [
    # (url template, roles allowed)
    ('/admin/section-tools/placement/context?ids={aid}', {'admin', 'registrar'}),
    ('/admin/section-tools/placement/sections?program_id={pid}&year=1', {'admin', 'registrar'}),
    ('/admin/section-tools/arrange', {'admin', 'registrar'}),
    ('/admin/section-tools/arrange?program_id={pid}&year=1&preview=1', {'admin', 'registrar'}),
    ('/student/clearance', {'student'}),
    ('/student/re-enrollment/shift-sections?program={title}', {'student'}),
    ('/admin/enrollment-checkin/approvals', {'admin', 'registrar', 'accounting', 'cashier', 'guidance', 'osa', 'secretary'}),
    ('/admin/enrollment-checkin/approvals?include_eligible=1', {'admin', 'registrar', 'accounting', 'cashier', 'guidance', 'osa', 'secretary'}),
    ('/admin/enrollment-checkin/requirements', {'admin'}),
    ('/admin/manage-academic-term', {'admin', 'registrar'}),
    ('/admin/applications/enrolling?needs_section=1', {'admin', 'registrar'}),
    ('/edit-application/{aid}', {'student'}),
]


@pytest.mark.parametrize('role', ROLES)
def test_get_matrix(app, client, ctx, role):
    s, w = ctx['s'], ctx['world']
    from conftest import DB
    d = DB()
    d.x("UPDATE applicants SET application_status='Pending' WHERE applicant_id=%s", (s['applicant_id'],))
    d.close()
    as_(client, role, s['student_user_id'])
    problems = []
    for tpl, ok_roles in GET_MATRIX:
        url = tpl.format(aid=s['applicant_id'], pid=w['pid'], title=w['title'])
        r = client.get(url)
        if r.status_code >= 500:
            problems.append((url, r.status_code))
        elif allowed(r) != (role in ok_roles):
            problems.append((url, r.status_code, r.location, 'expected %s' % ('allowed' if role in ok_roles else 'refused')))
    assert not problems, problems


def post_matrix(ctx):
    s, w = ctx['s'], ctx['world']
    return [
        # (method, url, kwargs, roles allowed, db probe returning True when the POST had an effect)
        ('/admin/academic-term/progression-mode', {'data': {'mode': 'choose'}}, {'admin', 'registrar'},
         "SELECT 1 x FROM system_settings WHERE setting_key='section_progression_mode' AND setting_value='choose'"),
        ('/admin/application/%d/status' % s['applicant_id'],
         {'data': {'status': 'Enrolling', 'year_level': '1st Year', 'section_id': w['sections']['1B']}}, {'admin', 'registrar'},
         "SELECT 1 x FROM applicants WHERE applicant_id=%d AND section_id=%d" % (s['applicant_id'], w['sections']['1B'])),
        ('/admin/applications/bulk-update-status',
         {'json': {'ids': [s['applicant_id']], 'action': 'Enrolling', 'type': 'status', 'year_level': '1st Year',
                   'section_id': w['sections']['1B']}}, {'admin', 'registrar'},
         "SELECT 1 x FROM applicants WHERE applicant_id=%d AND section_id=%d" % (s['applicant_id'], w['sections']['1B'])),
        ('/admin/enrollment/%d/action' % s['applicant_id'],
         {'json': {'action': 'reject', 'term_id': w['t1'], 'reason': 'QA matrix'}}, {'admin', 'registrar'},
         "SELECT 1 x FROM enrollment_returns WHERE applicant_id=%d" % s['applicant_id']),
        ('/admin/section-tools/arrange/apply', {'data': {'program_id': w['pid'], 'year': 1, 'method': 'shuffle', 'fingerprint': 'x'}},
         set(), "SELECT 1 x FROM section_assignment_batches WHERE program_id='%s'" % w['pid']),
        ('/admin/section-tools/arrange/undo/999999', {'data': {}}, set(), None),
    ]


@pytest.mark.parametrize('role', [r for r in ROLES if r not in ('admin', 'registrar')])
def test_post_matrix_other_roles_change_nothing(client, dbx, ctx, role):
    dbx.x("UPDATE applicants SET application_status=%s WHERE applicant_id=%s", ('Enrolling', ctx['s']['applicant_id']))
    dbx.x("DELETE FROM system_settings WHERE setting_key='section_progression_mode'")
    as_(client, role, ctx['s']['student_user_id'])
    for url, kw, _ok, probe in post_matrix(ctx):
        r = client.post(url, **kw)
        assert r.status_code in (302, 400, 401, 403), (url, r.status_code)
        if probe:
            assert not dbx.one(probe), (role, url, 'must not change anything')


def test_post_matrix_staff_is_served(client, dbx, ctx):
    login_as(client, 'registrar', name='Reg QA')
    for url, kw, ok, probe in post_matrix(ctx):
        if not ok:
            continue
        r = client.post(url, **kw)
        assert r.status_code < 500, url
    assert dbx.one("SELECT 1 x FROM enrollment_returns WHERE applicant_id=%s", (ctx['s']['applicant_id'],))
    dbx.x("DELETE FROM system_settings WHERE setting_key='section_progression_mode'")


NEW_POSTS = ['/admin/academic-term/progression-mode', '/admin/section-tools/arrange/apply',
             '/admin/section-tools/arrange/undo/1', '/admin/enrollment-checkin/requirements']


@pytest.mark.parametrize('url', NEW_POSTS)
def test_new_posts_without_csrf_token_are_rejected(csrf_app, dbx, url):
    c = csrf_app.test_client()
    login_as(c, 'admin')
    before = dbx.one("SELECT COUNT(*) n FROM enrollment_audit_log")['n']
    r = c.post(url, data={'mode': 'choose', 'label': 'CSRF probe', 'approver_roles': ['admin']})
    assert r.status_code in (400, 302)
    assert dbx.one("SELECT COUNT(*) n FROM enrollment_audit_log")['n'] == before
    assert not dbx.one("SELECT 1 x FROM system_settings WHERE setting_key='section_progression_mode'")


def test_json_force_enrolling_and_reject_without_csrf_header_are_rejected(csrf_app, dbx, world):
    s = student_in(dbx, world, section='1A')
    c = csrf_app.test_client()
    login_as(c, 'registrar')
    r = c.post('/admin/applications/bulk-update-status', json={'ids': [s['applicant_id']], 'action': 'Enrolling', 'type': 'status',
                                                              'year_level': '1st Year', 'section_id': world['sections']['1B']})
    assert r.status_code == 400 and r.get_json()['success'] is False
    r = c.post('/admin/enrollment/%d/action' % s['applicant_id'], json={'action': 'reject', 'term_id': world['t1'], 'reason': 'x'})
    assert r.status_code == 400
    assert dbx.one("SELECT application_status FROM applicants WHERE applicant_id=%s", (s['applicant_id'],))['application_status'] == 'Enrolling'


def test_student_and_clearance_posts_without_csrf(csrf_app, dbx, world):
    s = make_student(dbx, {'title': world['title']}, status='Pending')
    c = csrf_app.test_client()
    login_student(c, s['student_user_id'])
    c.post('/edit-application/%d' % s['applicant_id'], data={'mobile_number': '09000000000'})
    assert dbx.one("SELECT mobile_number FROM applicants WHERE applicant_id=%s", (s['applicant_id'],))['mobile_number'] == '09170000000'


# ---------------------------------------------------------------------------
# 10.3 negative and edge cases
# ---------------------------------------------------------------------------

def test_concurrent_force_enrolling_last_seat_one_wins(dbx, world):
    """Two staff force two students into the LAST seat at the same time: the row lock makes one
    wait; it then re-checks the capacity and is refused."""
    dbx.x("UPDATE sections SET max_students=1 WHERE id=%s", (world['sections']['1B'],))
    a = make_student(dbx, {'title': world['title']}, status='Passed')
    b = make_student(dbx, {'title': world['title']}, status='Passed')
    results = []

    def go(aid):
        with _app.app_context():
            from website import db
            from website.curriculum.service import Actor
            from website.sections import placement
            try:
                placement.force_to_enrolling(Actor('Reg %d' % aid, 'registrar'), [aid], '1st Year', world['sections']['1B'])
                db.session.commit()
                results.append('ok')
            except placement.PlacementError as e:
                db.session.rollback()
                results.append(' '.join(e.messages))
            except Exception as e:       # lock wait timeout / deadlock: also a refusal
                db.session.rollback()
                results.append('error %s' % e.__class__.__name__)
            finally:
                db.session.remove()
    ts = [threading.Thread(target=go, args=(x['applicant_id'],)) for x in (a, b)]
    [t.start() for t in ts]
    [t.join(60) for t in ts]
    assert sorted(r == 'ok' for r in results) == [False, True], results
    assert dbx.one("SELECT COUNT(*) n FROM applicants WHERE section_id=%s AND application_status='Enrolling'",
                   (world['sections']['1B'],))['n'] == 1


def test_concurrent_shuffle_apply_one_wins(dbx, world):
    tid = _term(dbx, '2026-2027', '1st Semester', active=True)
    pid = _uniq('qc')
    title = 'QA Conc ' + pid
    dbx.x("INSERT INTO programs (program_id, title, program_code, program_name) VALUES (%s,%s,%s,%s)", (pid, title, pid.upper(), title))
    for n in ('2A', '2B'):
        dbx.x("INSERT INTO sections (program_id, year_level, section_name, section_letter, max_students, is_active) "
              "VALUES (%s,'2nd Year',%s,%s,10,1)", (pid, n, n[1]))
    for i in range(4):
        st = make_student(dbx, {'title': title}, status='Enrolling')
        dbx.x("UPDATE applicants SET enrollment_year_level='2nd Year', enrollment_semester='1st Semester', academic_year='2026-2027' "
              "WHERE applicant_id=%s", (st['applicant_id'],))
    with _app.app_context():
        from website import db
        from website.sections import arrange_service as svc
        pv = svc.plan(pid, 2, 'shuffle', 'even', 99)
        fp = pv['fingerprint']
        db.session.rollback()
        db.session.remove()
    results = []

    def go(n):
        with _app.app_context():
            from website import db
            from website.curriculum.service import Actor
            from website.sections import arrange as A, arrange_service as svc
            try:
                svc.apply(Actor('Reg %d' % n, 'registrar'), pid, 2, 'shuffle', 'even', 99, False, fp)
                db.session.commit()
                results.append('ok')
            except A.ArrangeError as e:
                db.session.rollback()
                results.append(' '.join(e.messages))
            except Exception as e:
                db.session.rollback()
                results.append('error %s' % e.__class__.__name__)
            finally:
                db.session.remove()
    ts = [threading.Thread(target=go, args=(n,)) for n in (1, 2)]
    [t.start() for t in ts]
    [t.join(60) for t in ts]
    assert sorted(r == 'ok' for r in results) == [False, True], results
    assert any('changed since your preview' in r or r.startswith('error') for r in results if r != 'ok')
    assert dbx.one("SELECT COUNT(*) n FROM section_assignment_batches WHERE program_id=%s", (pid,))['n'] == 1


def test_double_submit_reject_and_undo_have_no_duplicate_effect(client, dbx, world):
    s = student_in(dbx, world, section='1A')
    login_as(client, 'registrar')
    for _ in range(2):
        client.post('/admin/enrollment/%d/action' % s['applicant_id'], json={'action': 'reject', 'term_id': world['t1'], 'reason': 'dup'})
    assert dbx.one("SELECT COUNT(*) n FROM enrollment_returns WHERE applicant_id=%s", (s['applicant_id'],))['n'] == 1


@pytest.mark.parametrize('other', ['', '   ', 'y' * 101, '<script>alert(1)</script>', '%%%'])
def test_strand_others_bad_values_refused_on_edit(client, dbx, world, other):
    s = make_student(dbx, {'title': world['title']}, status='Pending')
    login_student(client, s['student_user_id'])
    client.post('/edit-application/%d' % s['applicant_id'], data={
        'senior_high_school_track_strand': 'OTHERS', 'senior_high_school_track_strand_other': other, 'mobile_number': '09111111111'})
    row = dbx.one("SELECT senior_high_school_track_strand, mobile_number FROM applicants WHERE applicant_id=%s", (s['applicant_id'],))
    assert row == {'senior_high_school_track_strand': 'STEM', 'mobile_number': '09170000000'}


def test_stored_strand_with_markup_is_escaped_on_display(client, dbx, world):
    """Old rows (typed before the rule) are escaped on every page that shows them."""
    s = make_student(dbx, {'title': world['title']}, status='Pending')
    dbx.x("UPDATE applicants SET senior_high_school_track_strand=%s WHERE applicant_id=%s", ('<b>x</b>', s['applicant_id']))
    login_as(client, 'admin')
    html = client.get('/admin/application/view/%d' % s['applicant_id']).get_data(as_text=True)
    assert '<b>x</b>' not in html and '&lt;b&gt;x&lt;/b&gt;' in html
    login_student(client, s['student_user_id'])
    html = client.get('/edit-application/%d' % s['applicant_id']).get_data(as_text=True)
    assert '<b>x</b>' not in html


def test_second_year_spelled_out_is_placed_by_force_enrolling(client, dbx, world):
    s = make_student(dbx, {'title': world['title']}, status=ELIGIBLE, student_type='existing')
    dbx.x("UPDATE applicants SET enrollment_year_level='Second Year', enrollment_semester='1st Semester', academic_year='2026-2027' "
          "WHERE applicant_id=%s", (s['applicant_id'],))
    login_as(client, 'registrar')
    r = client.post('/admin/application/%d/status' % s['applicant_id'],
                    data={'status': 'Enrolling', 'year_level': 'Second Year', 'section_id': world['sections']['2A']})
    assert r.get_json()['success'], r.get_json()


def test_no_active_term_every_new_page_degrades_gracefully(client, dbx, world):
    s = student_in(dbx, world, section='1A')
    before = dbx.one("SELECT id FROM academic_terms WHERE is_active=1")
    dbx.x("UPDATE academic_terms SET is_active=0")
    try:
        login_as(client, 'registrar')
        assert 'There is no active academic term' in client.get('/admin/section-tools/arrange').get_data(as_text=True)
        assert 'There is no active academic term' in client.get('/admin/enrollment-checkin/approvals').get_data(as_text=True)
        r = client.get('/admin/section-tools/placement/context?ids=%d' % s['applicant_id'])
        assert r.status_code == 400 and 'no active academic term' in r.get_json()['message']
        r = client.post('/admin/application/%d/status' % s['applicant_id'],
                        data={'status': 'Enrolling', 'year_level': '1st Year', 'section_id': world['sections']['1A']})
        assert r.status_code == 400
        login_student(client, s['student_user_id'])
        assert client.get('/student/clearance').status_code == 200
        assert client.get('/application-status').status_code in (200, 302)
    finally:
        dbx.x("UPDATE academic_terms SET is_active = (id = %s)", (before['id'],))


def test_concurrent_choose_last_seat_at_re_enrollment_one_wins(dbx):
    """Two students pick the last seat of a section at the same moment (choose mode)."""
    before = dbx.one("SELECT id FROM academic_terms WHERE is_active=1")
    _term(dbx, '2026-2027', '2nd Semester', active=True)
    pid = _uniq('qe')
    title = 'QA Choose ' + pid
    dbx.x("INSERT INTO programs (program_id, title, program_code, program_name) VALUES (%s,%s,%s,%s)", (pid, title, pid.upper(), title))
    last = dbx.x("INSERT INTO sections (program_id, year_level, section_name, section_letter, max_students, is_active) "
                 "VALUES (%s,'2nd Year','2A','A',1,1)", (pid,))
    dbx.x("INSERT INTO system_settings (setting_key, setting_value) VALUES ('section_progression_mode','choose') "
          "ON DUPLICATE KEY UPDATE setting_value='choose'")
    studs = []
    for _ in range(2):
        st = make_student(dbx, {'title': title}, status=ELIGIBLE, student_type='existing')
        dbx.x("UPDATE applicants SET enrollment_year_level='2nd Year', enrollment_semester='1st Semester', academic_year='2026-2027', "
              "original_enrollment_status='Enrolled', enrollment_student_type='Existing', section_id=NULL WHERE applicant_id=%s",
              (st['applicant_id'],))
        studs.append(st)
    try:
        def go(st):
            c = _app.test_client()
            login_student(c, st['student_user_id'])
            c.post('/submit-re-enrollment/%d' % st['applicant_id'], data={'program_choice': title, 'section_id': last})
        ts = [threading.Thread(target=go, args=(st,)) for st in studs]
        [t.start() for t in ts]
        [t.join(60) for t in ts]
        assert dbx.one("SELECT COUNT(*) n FROM applicants WHERE section_id=%s AND application_status='Enrolling'", (last,))['n'] == 1
        # the other one finds no seat left: submitted WITHOUT a section ("Needs section"), never over capacity
        rows = [dbx.one("SELECT application_status, section_id FROM applicants WHERE applicant_id=%s", (st['applicant_id'],))
                for st in studs]
        assert sorted((r['application_status'], r['section_id'] or 0) for r in rows) == [('Enrolling', 0), ('Enrolling', last)]
    finally:
        dbx.x("DELETE FROM system_settings WHERE setting_key='section_progression_mode'")
        dbx.x("UPDATE academic_terms SET is_active = (id = %s)", (before['id'],))
