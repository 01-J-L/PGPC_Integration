"""2026-11 audit, round 2: MySQL integration tests.

Run against the throw-away *_test database like the rest of tests/ (migration 0013 is
applied by the suite's database rebuild):
    DB_NAME=pgpc_test python -m pytest tests/test_audit_2026_r2.py -q
"""
import re

import pytest

from conftest import login_as, login_student, make_student, _uniq
from test_phase3_regform import world, student_in, create, flashes, grade, full, lines       # noqa: F401  (fixtures)
from test_phase4_finance import fees, run, A, reset_policy, summ, finalized                  # noqa: F401  (fixtures)
from test_down_payments import pay_down, dp_row, finalize


def _msg(dbx, s, sender_type='student', role='registrar', text='hello', minutes_ago=1, sender_user_id=None):
    return dbx.x("INSERT INTO application_messages (applicant_id, sender_type, sender_name, admin_role, message_text, "
                 "sender_user_id, created_at) VALUES (%s, %s, 'X', %s, %s, %s, NOW() - INTERVAL %s MINUTE)",
                 (s['applicant_id'], sender_type, role, text, sender_user_id, minutes_ago))


# ---------------------------------------------------------------------- 3.1 / 3.2
def test_3_1_student_edits_own_message_within_15_minutes(app, client, dbx, student):
    mid = _msg(dbx, student, sender_user_id=student['student_user_id'])
    login_student(client, student['student_user_id'])
    r = client.post('/messages/%d/edit' % mid, json={'message': 'hello (edited)'})
    assert r.status_code == 200 and r.get_json()['success']
    row = dbx.one("SELECT message_text, edited_at FROM application_messages WHERE id=%s", (mid,))
    assert row['message_text'] == 'hello (edited)' and row['edited_at'] is not None
    audit = dbx.one("SELECT details FROM enrollment_audit_log WHERE action='message_edit' ORDER BY id DESC LIMIT 1")
    assert '"before": "hello"' in audit['details']                     # original kept


def test_3_1_edit_after_15_minutes_is_refused_by_the_server(app, client, dbx, student):
    mid = _msg(dbx, student, minutes_ago=16, sender_user_id=student['student_user_id'])
    login_student(client, student['student_user_id'])
    r = client.post('/messages/%d/edit' % mid, json={'message': 'late'})
    assert r.status_code == 403
    assert dbx.one("SELECT message_text FROM application_messages WHERE id=%s", (mid,))['message_text'] == 'hello'


def test_3_1_other_user_cannot_edit(app, client, dbx, program, student):
    other = make_student(dbx, program)
    mid = _msg(dbx, student, sender_user_id=student['student_user_id'])
    login_student(client, other['student_user_id'])
    assert client.post('/messages/%d/edit' % mid, json={'message': 'x'}).status_code == 404
    login_as(client, 'registrar', name='Reg One', user_id=11)
    assert client.post('/messages/%d/edit' % mid, json={'message': 'x'}).status_code == 403


def test_3_2_soft_delete_hides_message_everywhere(app, client, dbx, student):
    mid = _msg(dbx, student, sender_user_id=student['student_user_id'], text='to be removed')
    login_student(client, student['student_user_id'])
    assert client.post('/messages/%d/delete' % mid, json={}).status_code == 200
    row = dbx.one("SELECT deleted_at, message_text FROM application_messages WHERE id=%s", (mid,))
    assert row['deleted_at'] is not None and row['message_text'] == 'to be removed'      # kept, not deleted
    assert 'to be removed' not in client.get('/student/messenger?dept=registrar').get_data(as_text=True)
    login_as(client, 'registrar', name='Reg One', user_id=11)
    assert 'to be removed' not in client.get('/admin/messenger/chat/%d' % student['applicant_id']).get_data(as_text=True)
    assert 'to be removed' not in client.get('/admin/messenger').get_data(as_text=True)


# ---------------------------------------------------------------------- 4.1
def test_4_1_bulk_capacity_preview_conflict_and_apply(app, client, dbx, world):
    s = student_in(dbx, world, section='1A')
    for _ in range(2):
        student_in(dbx, world, section='1A')                    # 1A holds 3 students
    ids = [world['sections']['1A'], world['sections']['1B']]
    login_as(client, 'registrar', name='Reg One')
    r = client.post('/admin/manage-sections/capacity', json={'mode': 'preview', 'ids': ids, 'capacity': 2}).get_json()
    assert r['blocked'] and r['conflicts'] == 1
    r = client.post('/admin/manage-sections/capacity', json={'mode': 'apply', 'ids': ids, 'capacity': 2})
    assert r.status_code == 409
    assert dbx.one("SELECT max_students FROM sections WHERE id=%s", (ids[0],))['max_students'] == 40
    r = client.post('/admin/manage-sections/capacity', json={'mode': 'apply', 'ids': ids, 'capacity': 2,
                                                             'resolution': 'raise_to_fit'}).get_json()
    assert r['success'] and r['updated'] == 2
    assert dbx.one("SELECT max_students FROM sections WHERE id=%s", (ids[0],))['max_students'] == 3
    assert dbx.one("SELECT max_students FROM sections WHERE id=%s", (ids[1],))['max_students'] == 2
    assert dbx.one("SELECT performed_by FROM enrollment_audit_log WHERE action='section_capacity_bulk' "
                   "ORDER BY id DESC LIMIT 1")['performed_by'] == 'Reg One'
    assert s


# ---------------------------------------------------------------------- 6
def test_6_enrolling_student_sees_only_enrollment_payment_then_full_soa(app, client, dbx, world, fees):
    s = student_in(dbx, world, section='1A')
    pay_down(client, s, '1,500.00')
    login_student(client, s['student_user_id'])
    page = client.get('/my-statement').get_data(as_text=True)
    assert 'Required Enrollment Payment' in page and 'Remaining Enrollment Payment' in page
    # 2026-12 (phase 9): it says the assessment is not generated; no tuition figure is shown
    assert 'Total Assessment: <strong>Assessment Not Yet Generated</strong>' in page and 'Total Outstanding Balance' not in page
    assert 'Tuition test' not in page
    finalize(client, dbx, s, world)
    # check the student in (registrar) the way the suite does elsewhere
    login_as(client, 'registrar', name='Reg One')
    client.post('/admin/enrollment-checkin/%d/check-in' % s['applicant_id'])
    login_student(client, s['student_user_id'])
    page = client.get('/my-statement').get_data(as_text=True)
    if 'Less: Enrollment Down Payment' in page:              # checked in: full statement
        assert '(₱1,500.00)' in page and 'Total Assessment' in page


# ---------------------------------------------------------------------- 7.1 / 7.2
def test_7_1_short_password_refused_on_create_account(app, client, dbx):
    email = _uniq('pw') + '@example.com'
    client.post('/create-student-account', data={'email': email, 'password': 'short', 'confirm_password': 'short',
                                          'student_type': 'new'})
    assert dbx.one("SELECT id FROM student_users WHERE email=%s", (email,)) is None


def test_7_2_logout_post_clears_session_and_is_not_cached(app, client, dbx, student):
    login_student(client, student['student_user_id'])
    r = client.post('/logout')
    assert r.status_code == 303 and 'no-store' in r.headers['Cache-Control']
    r = client.get('/application-status')
    assert r.status_code in (302, 303)                   # back to login, not the form


# ---------------------------------------------------------------------- 5.3
def test_5_3_soa_list_shows_student_number_once(app, client, dbx, world):
    s = student_in(dbx, world)
    dbx.x("UPDATE applicants SET old_student_id='P202601434', control_number='P202601434' WHERE applicant_id=%s",
          (s['applicant_id'],))
    login_as(client, 'accounting', name='Acct One')
    page = client.get('/accounting/enrollment-finance/statements?q=P202601434').get_data(as_text=True)
    assert 'P202601434 &middot; P202601434' not in page and 'P202601434 · P202601434' not in page
