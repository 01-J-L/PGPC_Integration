"""2026-12 (Feature G): Accounting saw no students on Checklist Approvals.

Confirmed causes (see docs/REPORT_2026-12_ENROLLMENT_FLOW_UPDATE.md):

* the built-in payment line assigned to Accounting is not approvable unless the payment
  policy is 'Accounting clearance'. Under any other policy approvals_for() dropped it
  silently, so Accounting got "Nothing is waiting for your approval" with students enrolling;
* a staff account whose users.role is not lower-case ('Accounting') was refused by every
  role check, and approver_roles were compared case-sensitively;
* students who have not yet submitted the enrollment form ('Eligible for Enrollment') were
  never listed, so Accounting could not pre-clear them;
* an empty page never said why.
"""

import pytest
from werkzeug.security import generate_password_hash

from conftest import login_as, _uniq
from test_phase3_regform import world, student_in, create, flashes        # noqa: F401  (fixtures)
from test_phase4_finance import run, A, reset_policy                       # noqa: F401
from test_down_payments import finalize
from test_phase5_checkin import approve

APPROVALS = '/admin/enrollment-checkin/approvals'


def set_policy(dbx, mode):
    dbx.x("INSERT INTO system_settings (setting_key, setting_value) VALUES ('enrollment_payment_policy', %s) "
          "ON DUPLICATE KEY UPDATE setting_value = VALUES(setting_value)", (mode,))
    if mode == 'minimum':
        dbx.x("INSERT INTO system_settings (setting_key, setting_value) VALUES ('enrollment_approval_min_payment', '1000') "
              "ON DUPLICATE KEY UPDATE setting_value = '1000'")


@pytest.fixture()
def custom_line(client, dbx):
    """A manual line approved by Accounting, created through the admin settings page."""
    label = 'Library clearance ' + _uniq('L')
    login_as(client, 'admin', name='Admin One')
    client.post('/admin/enrollment-checkin/requirements', data={
        'label': label, 'applies_to': 'all', 'approver_roles': ['accounting'], 'is_required': '1',
        'is_active': '1', 'sort_order': '60'})
    row = dbx.one("SELECT * FROM enrollment_checklist_requirements WHERE label=%s", (label,))
    assert row and row['approver_roles'] == 'accounting', flashes(client)
    yield row
    dbx.x("DELETE FROM enrollment_checklist_items WHERE requirement_id=%s", (row['id'],))
    dbx.x("DELETE FROM enrollment_checklist_requirements WHERE id=%s", (row['id'],))


def page(client, world, **extra):
    q = {'program': world['title']}
    q.update(extra)
    return client.get(APPROVALS, query_string=q).get_data(as_text=True)


def test_manual_accounting_line_lists_enrolling_student_and_unblocks_checkin(app, client, dbx, world, custom_line):
    set_policy(dbx, 'clearance')
    s = student_in(dbx, world, section='1A')
    login_as(client, 'accounting', name='Acct One')
    html = page(client, world)
    assert 'id="appr-%d-%s"' % (s['applicant_id'], custom_line['code']) in html
    client.post('/admin/enrollment-checkin/%d/items/%s/approve' % (s['applicant_id'], custom_line['code']),
                data={'term_id': world['t1']})
    row = dbx.one("SELECT status, approved_role FROM enrollment_checklist_items WHERE student_user_id=%s AND requirement_id=%s",
                  (s['student_user_id'], custom_line['id']))
    assert row['status'] == 'approved' and row['approved_role'] == 'accounting'
    # the rest of the checklist, then the registrar sees "Ready for check-in"
    finalize(client, dbx, s, world)
    approve(app, s, world, 'documents')
    approve(app, s, world, 'payment', who=('Acct One', 'accounting'))
    login_as(client, 'registrar', name='Reg One')
    q = client.get('/admin/enrollment-checkin/', query_string={'program': world['title'], 'state': 'ready'}).get_data(as_text=True)
    assert 'Dela Cruz' in q


def test_payment_line_under_clearance_is_approvable_by_accounting(client, dbx, world):
    set_policy(dbx, 'clearance')
    s = student_in(dbx, world, section='1A')
    login_as(client, 'accounting', name='Acct One')
    html = page(client, world)
    assert 'id="appr-%d-payment"' % s['applicant_id'] in html and 'Give clearance' in html
    client.post('/admin/enrollment-checkin/%d/items/payment/approve' % s['applicant_id'], data={'term_id': world['t1']})
    assert dbx.one("SELECT status FROM enrollment_checklist_items i JOIN enrollment_checklist_requirements r "
                   "ON r.id=i.requirement_id WHERE r.code='payment' AND i.student_user_id=%s",
                   (s['student_user_id'],))['status'] == 'approved'


def test_payment_line_under_minimum_policy_is_shown_read_only_not_an_empty_page(client, dbx, world):
    """Root cause #1: fails on the original code (the line was dropped, the table was empty)."""
    set_policy(dbx, 'minimum')
    s = student_in(dbx, world, section='1A')
    login_as(client, 'accounting', name='Acct One')
    html = page(client, world)
    assert 'id="appr-%d-payment"' % s['applicant_id'] in html
    assert 'Auto' in html and 'waiting for down payment' in html.lower()
    assert 'Give clearance' not in html
    # the server still refuses a hand approval
    client.post('/admin/enrollment-checkin/%d/items/payment/approve' % s['applicant_id'], data={'term_id': world['t1']})
    assert 'Accounting clearance' in flashes(client)
    assert not dbx.one("SELECT 1 x FROM enrollment_checklist_items i JOIN enrollment_checklist_requirements r "
                       "ON r.id=i.requirement_id WHERE r.code='payment' AND i.student_user_id=%s", (s['student_user_id'],))


def test_settings_page_warns_when_accounting_cannot_approve_the_payment_line(client, dbx):
    set_policy(dbx, 'minimum')
    login_as(client, 'admin', name='Admin One')
    html = client.get('/admin/enrollment-checkin/requirements').get_data(as_text=True)
    assert 'met automatically from payments under the current policy' in html
    assert "Accounting can only approve it when the policy is" in html


def test_capitalised_staff_role_logs_in_and_sees_its_lines(client, dbx, world, custom_line):
    """Root cause #2: users.role 'Accounting ' (typed by hand / older data) was refused by every
    role check. The login now normalises it; approver_roles are compared case-insensitively."""
    uname = _uniq('acctcap')
    dbx.x("INSERT INTO users (username, email, password_hash, role, status, full_name, `system`, can_edit) "
          "VALUES (%s, %s, %s, 'Accounting ', 'active', 'Cap Acct', 'admission', 1)",
          (uname, uname + '@example.com', generate_password_hash('Passw0rd-Acct!')))
    try:
        dbx.x("UPDATE enrollment_checklist_requirements SET approver_roles='Accounting' WHERE id=%s", (custom_line['id'],))
        s = student_in(dbx, world, section='1A')
        with client.session_transaction() as sess:
            sess.clear()
        client.post('/admin_login', data={'username': uname, 'password': 'Passw0rd-Acct!'})
        with client.session_transaction() as sess:
            assert sess.get('user_role') == 'accounting'
        html = page(client, world)
        assert 'id="appr-%d-%s"' % (s['applicant_id'], custom_line['code']) in html
    finally:
        dbx.x("DELETE FROM users WHERE username=%s", (uname,))


def test_accounting_can_preclear_eligible_students_and_the_approval_is_kept(client, dbx, world, custom_line):
    """Root cause #3 (decision): students not yet Enrolling are listed with 'Include not-yet-submitted'."""
    set_policy(dbx, 'clearance')
    s = student_in(dbx, world, section='1A')
    dbx.x("UPDATE applicants SET application_status='Eligible for Enrollment' WHERE applicant_id=%s", (s['applicant_id'],))
    login_as(client, 'accounting', name='Acct One')
    rowid = 'id="appr-%d-%s"' % (s['applicant_id'], custom_line['code'])
    assert rowid not in page(client, world)                      # default: only submitted students
    html = page(client, world, include_eligible='1')
    assert rowid in html
    client.post('/admin/enrollment-checkin/%d/items/%s/approve' % (s['applicant_id'], custom_line['code']),
                data={'term_id': world['t1']})
    dbx.x("UPDATE applicants SET application_status='Enrolling' WHERE applicant_id=%s", (s['applicant_id'],))
    html = page(client, world, approval_status='approved')
    assert rowid in html and 'Approved by Acct One' in html


def test_empty_state_explains_applies_to(client, dbx, world, custom_line):
    dbx.x("UPDATE enrollment_checklist_requirements SET applies_to='existing' WHERE id=%s", (custom_line['id'],))
    dbx.x("UPDATE enrollment_checklist_requirements SET approver_roles='registrar,admin' WHERE code='payment'")
    # 2026-12-C (CR-4): leave Accounting without its automatic Down Payment line for this scenario
    dbx.x("UPDATE enrollment_checklist_requirements SET is_active=0 WHERE code='down_payment'")
    try:
        student_in(dbx, world, section='1A')                     # a NEW student: the line does not apply
        login_as(client, 'accounting', name='Acct One')
        html = page(client, world)
        assert 'Existing students only' in html
        assert 'Nothing is waiting for your approval' not in html or 'applies to' in html
    finally:
        dbx.x("UPDATE enrollment_checklist_requirements SET approver_roles='accounting,admin' WHERE code='payment'")
        dbx.x("UPDATE enrollment_checklist_requirements SET is_active=1 WHERE code='down_payment'")


def test_empty_state_when_no_line_is_assigned(client, dbx):
    login_as(client, 'osa', name='Osa One')
    html = client.get(APPROVALS).get_data(as_text=True)
    assert 'No checklist line is assigned to' in html
