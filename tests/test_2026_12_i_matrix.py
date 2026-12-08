"""Round 2026-12-I: every faculty page x every role, and the new pages of the enrollment side x every office."""
import pytest

from conftest import login_as, login_student, make_student
from h_helpers import faculty_login, make_user
from test_2026_12_h_cr6_cr8_grading import g, rows, save          # noqa: F401
from website.faculty import permissions as P

# a GET that changes something, sends a file from the disk, or signs out
SKIP_GET = {'grading_logout', 'reset_time_slots', 'accept_substitution_request', 'download_template'}
WATCHED = ('grades', 'grade_terms', 'class_term_settings', 'class_submissions', 'grading_formulas', 'grading_formula_overrides', 'grade_edit_audit',
           'applicants', 'student_users', 'teaching_loads', 'sections', 'subjects', 'programs', 'academic_terms', 'system_settings', 'users', 'room',
           'grade_windows', 'grade_extensions', 'faculty_assignments', 'courses', 'notifications')


def routes(app, method, values):
    from flask import url_for
    from werkzeug.routing import IntegerConverter
    out = []
    for rule in app.url_map.iter_rules():
        bp, _, name = rule.endpoint.partition('.')
        if bp != 'faculty_main' or method not in rule.methods or name in P.PUBLIC_ENDPOINTS:
            continue
        args = {a: values.get(a, 999999 if isinstance(c, IntegerConverter) else 'x') for a, c in rule._converters.items()}
        with app.test_request_context():
            out.append((name, url_for(rule.endpoint, **args)))
    return sorted(set(out))


def checksums(dbx):
    return {r['Table']: r['Checksum'] for r in dbx.q('CHECKSUM TABLE ' + ', '.join(WATCHED))}


@pytest.fixture()
def w(dbx, g):
    save(g)
    load = dbx.one("SELECT id FROM teaching_loads WHERE user_id=%s", (g['teacher']['id'],))['id']
    g['values'] = {'assignment_id': g['class'], 'student_id': g['students'][0]['applicant_id'], 'grade_id': rows(dbx, g)[0]['id'], 'report_type': 'prelim',
                   'program_id': g['program']['id'], 'section_name': '1A', 'semester': 1, 'section_id': g['section'], 'subject_id': g['subject'],
                   'faculty_id': g['teacher']['id'], 'user_id': g['teacher']['id'], 'teaching_load_id': load, 'schedule_id': load, 'year': 1}
    return g


@pytest.mark.parametrize('role', [P.TEACHER, P.CHAIR, P.DEAN, P.ADMIN, P.SUPER])
def test_every_faculty_page_for_every_role(app, dbx, w, role):
    user = w['teacher'] if role == P.TEACHER else w['admin'] if role == P.ADMIN else make_user(
        dbx, role, department='CCBA', program_id=w['program']['id'], system='admission' if role == P.SUPER else 'faculty')
    c = faculty_login(app, user)
    seen = {'allowed': 0, 'refused': 0}
    for name, url in routes(app, 'GET', w['values']):
        if name in SKIP_GET:
            continue
        r = c.get(url)
        allowed = role in P.CAN[P.ENDPOINTS[name]]
        assert r.status_code < 500, (role, name, url, r.status_code)
        if not allowed:
            assert r.status_code in (302, 403) and (r.status_code == 403 or r.headers['Location'].endswith('/faculty/dashboard')), (role, name, r.status_code)
        seen['allowed' if allowed else 'refused'] += 1
    assert seen['allowed'] > 15 and (seen['refused'] > 0 or role == P.SUPER), seen


@pytest.mark.parametrize('role', [P.TEACHER, P.CHAIR, P.DEAN, P.ADMIN, None, 'student', 'registrar', 'cashier', 'accounting', 'guidance', 'osa'])
def test_a_refused_post_changes_nothing(app, dbx, w, role):
    if role in P.CAN['portal']:
        user = w['teacher'] if role == P.TEACHER else w['admin'] if role == P.ADMIN else make_user(dbx, role, department='CCBA', program_id=w['program']['id'])
        c = faculty_login(app, user)
    else:
        c = app.test_client()
        if role == 'student':
            login_student(c, w['students'][0]['student_user_id'])
        elif role:
            login_as(c, role)
    before, n = checksums(dbx), 0
    for name, url in routes(app, 'POST', w['values']):
        if role in P.CAN[P.ENDPOINTS[name]]:
            continue
        r = c.post(url, data={'reason': 'matrix test', 'confirm': '1', 'policy': 'warn', 'notify': '1', 'p_exam': '100', 'open': '1'})
        assert r.status_code in (302, 401, 403), (role, name, r.status_code)
        n += 1
    assert checksums(dbx) == before and n >= 5


@pytest.mark.parametrize('role,ok', [('admin', True), ('registrar', True), ('cashier', False), ('accounting', False), ('guidance', False), ('osa', False),
                                     ('president', False), ('dean', False), (None, False)])
def test_new_enrollment_pages(app, dbx, program, role, ok):
    c = app.test_client()
    if role:
        login_as(c, role)
    i = dbx.x("INSERT INTO student_users (email, password) VALUES (%s,'x')", ('matrix%s@example.com' % role,))
    assert (c.get('/admin/registered-accounts').status_code == 200) is ok
    c.post('/admin/registered-accounts/%d/edit' % i, data={'email': 'moved%s@example.com' % role, 'student_type': 'new', 'is_verified': '1'})
    assert (dbx.one("SELECT email FROM student_users WHERE id=%s", (i,))['email'].startswith('moved')) is ok
    if role:                                        # the repair of the term copies: administrator only
        before = dbx.q("SELECT * FROM system_settings ORDER BY setting_key")
        c.post('/admin/academic-term/align-faculty')
        assert role == 'admin' or dbx.q("SELECT * FROM system_settings ORDER BY setting_key") == before


def test_the_new_posts_need_a_csrf_token(app, dbx, w, csrf_app):
    c = w['ac']
    before = checksums(dbx)
    for url in ('/faculty/system-settings/notify-assignment', '/faculty/system-settings/import-policy', '/faculty/grading-formula/save',
                '/faculty/grading-admin/grade/%d/edit' % w['values']['grade_id']):
        r = c.post(url, data={'notify': '1', 'policy': 'warn', 'reason': 'no token', 'confirm': '1'})
        assert r.status_code == 302
    with c.session_transaction() as s:
        assert 'security token' in str(s.get('_flashes'))
    assert checksums(dbx) == before


def test_search_boxes_with_sql(app, client, dbx):
    login_as(client, 'admin')
    n = dbx.one("SELECT COUNT(*) n FROM student_users")['n']
    for q in ("' OR '1'='1", "%'; DROP TABLE student_users; -- ", '\\', '"><script>x</script>'):
        r = client.get('/admin/registered-accounts', query_string={'q': q})
        assert r.status_code == 200 and '<script>x</script>' not in r.get_data(as_text=True)
    assert dbx.one("SELECT COUNT(*) n FROM student_users")['n'] == n
