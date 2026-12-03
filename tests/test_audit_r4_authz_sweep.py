"""Round 4: authorization sweep over EVERY route of EVERY blueprint.

The Phase 9 sweep (test_phase9_permissions.py) covers only the five newer blueprints, and
test_route_crawl.py only checks for server errors. This one covers auth.py (179 routes),
views.py and the faculty system too:

* every GET as an anonymous visitor and as a student: a 200 is only allowed for the public
  and student pages listed below - never for a staff page;
* every POST as an anonymous visitor, a student and an unrelated office (OSA): no table may
  change except the few listed below (what that caller is allowed to do).

Adding a route that answers 200 / writes for the wrong caller fails this test until the
route checks the caller, or is consciously added to the allow-lists.
"""
import os

import pytest

# It shares test_route_crawl's module-scoped seed, which cannot be built twice in one session.
# Run it on its own:  set PGPC_AUTHZ_SWEEP=1  then  pytest tests/test_audit_r4_authz_sweep.py
pytestmark = pytest.mark.skipif(not os.environ.get('PGPC_AUTHZ_SWEEP'), reason='run separately (PGPC_AUTHZ_SWEEP=1)')
from werkzeug.routing import IntegerConverter

from test_route_crawl import seeded, _as, SKIP_ENDPOINTS                         # noqa: F401  (fixture)
from conftest import DB

PUBLIC_GET = {
    'views.home', 'views.about', 'views.contact_page', 'views.existing_or_not', 'views.robots_txt',
    'views.sitemap_xml', 'views.view_program_page', 'views.announcement_detail',
    'auth.admin', 'auth.superadmin_login', 'auth.student_login_page', 'auth.create_student_account_page',
    'auth.forgot_password_request_page', 'auth.api_get_sections', 'auth.api_get_program_subjects',
    'auth.reset_password_page', 'auth.verify_otp_page', 'auth.download_status_file',
    'faculty_auth.login', 'faculty_auth.register', 'faculty_auth.reset_password_request',
}
STUDENT_GET = PUBLIC_GET | {
    'views.application_status_page', 'views.new_student', 'views.enrollment_form_page', 'views.student_resources',
    'views.view_student_statement', 'auth.change_password_page', 'auth.get_applicant_photo', 'auth.get_applicant_document',
    'auth.student_documents', 'auth.student_messenger', 'auth.student_print_grade_card', 'auth.student_view_payment_history',
    'views.my_receipt',            # 2026-12: the seeded student's OWN receipt (other students: test_2026_12_master)
    'auth.view_student_grades', 'auth.edit_application_page', 'auth.student_form_draft',
    'student_registration.my_form', 'student_registration.my_forms',
    # 2026-12-C: student pages added by the 2026-12 enrollment flow (E, H) but never listed here, so the
    # sweep already failed on main. Both read the student from the session only (query ids ignored).
    'student_clearance.clearance', 'auth.student_shift_sections',
}
# POSTs that may legitimately change a table for that caller
ALLOWED_WRITES = {
    'student': {('auth.student_messenger', 'application_messages'), ('auth.student_form_draft', 'form_drafts'),
                ('auth.student_form_draft_discard', 'form_drafts'),
                # the seeded student submitting their OWN enrollment (IDOR on other students: test_audit_r4_security)
                ('auth.submit_enrollment', 'applicants'), ('auth.submit_enrollment', 'student_users'),
                ('auth.submit_enrollment', 'system_settings'), ('auth.submit_re_enrollment', 'applicants')},
    'osa': {('auth.admin_chat_view', 'application_messages')},    # OSA has its own private message thread
}
IGNORED_TABLES = {'auth_throttle', 'enrollment_audit_log'}        # failed-login counters, audit trail


def _urls(app, values, method):
    out = []
    for rule in app.url_map.iter_rules():
        if method not in rule.methods or rule.endpoint in SKIP_ENDPOINTS or rule.endpoint.endswith('logout'):
            continue
        args = {n: values.get(n, 1 if isinstance(c, IntegerConverter) else 'x') for n, c in rule._converters.items()}
        with app.test_request_context():
            from flask import url_for
            out.append((rule.endpoint, url_for(rule.endpoint, **args)))
    return sorted(set(out))


def _checksums(d):
    tabs = [r['t'] for r in d.q("SELECT TABLE_NAME t FROM information_schema.TABLES "
                                "WHERE TABLE_SCHEMA = DATABASE() AND TABLE_TYPE = 'BASE TABLE'")]
    return {r['Table'].split('.')[-1]: r['Checksum'] for r in d.q("CHECKSUM TABLE " + ', '.join('`%s`' % t for t in tabs))}


def _login(client, who, seeded):
    if who == 'student':
        _as(client, student=seeded['student_user_id'])
    elif who == 'osa':
        _as(client, role='osa')
    else:
        _as(client)


@pytest.mark.parametrize('who,allowed', [('anonymous', PUBLIC_GET), ('student', STUDENT_GET)])
def test_get_pages_refuse_callers_without_the_role(app, seeded, who, allowed):
    client = app.test_client()
    leaks = []
    urls = _urls(app, seeded['values'], 'GET')
    assert len(urls) > 190, len(urls)                     # the sweep really covers the whole app
    for endpoint, url in urls:
        _login(client, who, seeded)
        if client.get(url).status_code == 200 and endpoint not in allowed:
            leaks.append((endpoint, url))
    assert not leaks, leaks


@pytest.mark.parametrize('who', ['anonymous', 'student', 'osa'])
def test_post_routes_change_nothing_for_callers_without_the_role(app, seeded, who):
    v = seeded['values']
    payload = {k: str(val) for k, val in v.items()}
    payload.update({'status': 'Enrolled', 'new_status': 'Enrolled', 'action': 'approve', 'message': 'probe',
                    'title': 'probe', 'content': 'probe', 'amount': '1', 'reason': 'probe', 'value': '1',
                    'enabled': '1', 'username': 'probe', 'password': 'probeprobe1', 'role': 'admin',
                    'applicant_ids': str(v['applicant_id'])})
    d = DB()
    client = app.test_client()
    bad = []
    urls = _urls(app, v, 'POST')
    assert len(urls) > 150, len(urls)
    try:
        for endpoint, url in urls:
            _login(client, who, seeded)
            before = _checksums(d)
            resp = client.post(url, data=payload)
            assert resp.status_code < 500, (endpoint, resp.status_code)
            after = _checksums(d)
            for table in sorted(t for t in before if before[t] != after.get(t)):
                if table not in IGNORED_TABLES and (endpoint, table) not in ALLOWED_WRITES.get(who, set()):
                    bad.append((endpoint, table))
    finally:
        d.x("DELETE FROM auth_throttle")
        d.close()
    assert not bad, bad


# 2026-12-D: the new admin tools are part of the sweep above (every rule of the url_map is called);
# this guards against someone adding them to SKIP_ENDPOINTS or the allow-lists by mistake.
NEW_2026_12_D = {'admin_tools.form_settings', 'admin_tools.irregular_masterlist', 'admin_tools.edit_student',
                 'admin_tools.transfer_section', 'admin_tools.delete_student', 'finance.student_assistants'}


def test_2026_12_d_routes_are_swept(app, seeded):
    swept = {e for e, _ in _urls(app, seeded['values'], 'GET')} | {e for e, _ in _urls(app, seeded['values'], 'POST')}
    assert NEW_2026_12_D <= swept, NEW_2026_12_D - swept
    assert not NEW_2026_12_D & (PUBLIC_GET | STUDENT_GET)
    assert not any(e in NEW_2026_12_D for allowed in ALLOWED_WRITES.values() for e, _ in allowed)
