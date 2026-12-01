"""2026-12 enrollment flow, H: the student's Clearance page and the single student sidebar."""

import pytest

from conftest import login_as, login_student, make_student
from test_phase3_regform import world, student_in, flashes                  # noqa: F401  (fixtures)
from test_phase4_finance import run, A, reset_policy                        # noqa: F401
from test_phase5_checkin import approve

URL = '/student/clearance'


def page(client, s, **qs):
    login_student(client, s['student_user_id'])
    return client.get(URL, query_string=qs).get_data(as_text=True)


def staff_items(app, s, world):
    from website.checkin import service
    from website.models import Applicant

    def f():
        cl = service.checklist(service.db.session.get(Applicant, s['applicant_id']), world['t1'], None)
        return {i['req'].code: i['met'] for i in cl['items']}
    return run(app, f)


def test_clearance_matches_staff_checklist_through_approve_revoke_reapprove(app, client, dbx, world):
    s = student_in(dbx, world, section='1A')
    html = page(client, s)
    assert 'id="cl-documents" data-state="pending"' in html and "Registrar&#39;s Office" in html
    assert 'Submit your documents in My Documents.' in html
    assert 'id="ssb-clearance" aria-current="page"' in html
    approve(app, s, world, 'documents', notes='internal: checked by Reg One at desk 3')
    html = page(client, s)
    assert 'id="cl-documents" data-state="approved"' in html and '✅ Approved' in html
    assert 'internal: checked' not in html and 'Reg One' not in html                 # no notes, no staff names
    assert staff_items(app, s, world)['documents'] is True
    run(app, lambda: __import__('website.checkin.service', fromlist=['x']).revoke_item(
        A('Reg One', 'registrar'), s['applicant_id'], world['t1'], 'documents', 'Form 138 is blurry'))
    html = page(client, s)
    assert 'id="cl-documents" data-state="revoked"' in html and 'Reason: Form 138 is blurry' in html and 'Reg One' not in html
    assert staff_items(app, s, world)['documents'] is False
    approve(app, s, world, 'documents')
    assert 'id="cl-documents" data-state="approved"' in page(client, s)


def test_summary_and_automatic_lines(app, client, dbx, world):
    s = student_in(dbx, world, section='1A')
    html = page(client, s)
    assert 'id="cl-regform" data-state="auto_pending"' in html and '⏳ Automatic' in html
    assert 'cleared</span>' in html and 'role="progressbar"' in html
    assert 'id="clearance-state">' in html


def test_tampered_ids_never_show_another_students_data(app, client, dbx, world):
    a = student_in(dbx, world, section='1A')
    b = student_in(dbx, world, section='1A')
    dbx.x("UPDATE applicants SET first_name='Bea', last_name='Other' WHERE applicant_id=%s", (b['applicant_id'],))
    approve(app, b, world, 'documents')
    html = page(client, a, applicant_id=b['applicant_id'], term_id=world['t2'], student_user_id=b['student_user_id'])
    assert 'Bea' not in html and 'Other' not in html
    assert 'id="cl-documents" data-state="pending"' in html                       # a's own (unapproved) line
    assert '2026-2027 1st Semester' in html


def test_renders_for_new_existing_and_not_enrolling_students(client, dbx, world):
    new = make_student(dbx, {'title': world['title']}, status='Enrolling', student_type='new')
    old = make_student(dbx, {'title': world['title']}, status='Eligible for Enrollment', student_type='existing')
    pend = make_student(dbx, {'title': world['title']}, status='Pending')
    assert 'id="clearance-lines"' in page(client, new)
    assert 'id="clearance-lines"' in page(client, old)
    html = page(client, pend)
    assert 'id="clearance-message"' in html and 'Pending' in html
    assert client.get(URL).status_code == 200


def test_no_active_term_degrades_gracefully(client, dbx, world):
    s = student_in(dbx, world, section='1A')
    before = dbx.one("SELECT id FROM academic_terms WHERE is_active=1")
    dbx.x("UPDATE academic_terms SET is_active=0")
    try:
        html = page(client, s)
        assert 'There is no active academic term' in html
    finally:
        dbx.x("UPDATE academic_terms SET is_active = (id = %s)", (before['id'],))


def test_anonymous_and_staff_are_sent_to_the_student_login(client):
    assert client.get(URL).status_code == 302
    login_as(client, 'registrar')
    r = client.get(URL)
    assert r.status_code == 302 and 'login' in r.location


def test_sidebar_badge_counts_pending_office_lines(app, client, dbx, world):
    s = student_in(dbx, world, section='1A')
    html = page(client, s)
    import re
    m = re.search(r'id="ssb-clearance".*?</a>', html, re.S)
    assert m and 'title="Approvals still pending">1<' in m.group(0)             # 'documents' (manual, required)
    approve(app, s, world, 'documents')
    m = re.search(r'id="ssb-clearance".*?</a>', page(client, s), re.S)
    assert 'Approvals still pending' not in m.group(0)


@pytest.mark.parametrize('url', ['/application-status', '/student/clearance', '/my-grades', '/my-statement', '/my-payment-history',
                                 '/student/messenger', '/change-password', '/student/resources'])
def test_every_student_page_has_the_sidebar_with_clearance(client, dbx, world, url):
    s = student_in(dbx, world, section='1A')
    login_student(client, s['student_user_id'])
    r = client.get(url)
    if r.status_code == 302:
        pytest.skip('%s redirects for this student (%s)' % (url, r.location))
    html = r.get_data(as_text=True)
    assert 'data-student-sidebar="1"' in html and 'id="ssb-clearance"' in html, url
