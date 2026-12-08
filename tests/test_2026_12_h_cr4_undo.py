"""CR-4: undo an accidental Dropped / Not Enrolled, through the real routes."""
import threading

import pytest

from conftest import login_as
from h_helpers import flashes, footprint, use_term
from test_phase3_regform import world, student_in                       # noqa: F401
from test_phase4_finance import fees                                    # noqa: F401
from test_phase5_checkin import check_in_json, ready_student

WHY = 'clicked by mistake'


def enrolled_with_partial_payment(app, client, dbx, world):
    s = ready_student(app, client, dbx, world)
    assert check_in_json(client, s, world).get_json()['success']
    ch = dbx.one("SELECT id FROM assessments WHERE student_id=%s ORDER BY id LIMIT 1", (s['applicant_id'],))
    dbx.x("INSERT INTO payments (student_id, assessment_id, amount_paid, payment_date, payment_method, receipt_number, cashier_username) "
          "VALUES (%s,%s,500,NOW(),'Cash',%s,'Cash One')", (s['applicant_id'], ch['id'], 'OR-H4-%d' % s['applicant_id']))
    return s


def balance(client, s):
    login_as(client, 'admin')
    import re
    html = client.get('/admin/student/statement/%d' % s['applicant_id']).get_data(as_text=True)
    return re.findall(r'₱[\d,]+\.\d\d', html)


def drop_via(client, path, s, term_id, status='Dropped', reason=WHY):
    login_as(client, 'registrar', name='Reg One')
    if path == 'review':
        return client.post('/admin/enrollment/%d/action' % s['applicant_id'], json={'action': 'drop', 'term_id': term_id, 'reason': reason})
    if path == 'single':
        return client.post('/admin/application/%d/status' % s['applicant_id'], data={'status': status, 'reason': reason})
    return client.post('/admin/applications/bulk-update-status', json={'ids': [s['applicant_id']], 'action': status, 'reason': reason})


def undo(client, ids, reason='restore please', role='registrar', **extra):
    login_as(client, role, name='Reg Two')
    r = client.post('/admin/tools/undo-status', data=dict({'ids': ','.join(str(i) for i in ids), 'reason': reason}, **extra))
    assert r.status_code == 302
    return flashes(client)


@pytest.mark.parametrize('path,status', [('review', 'Dropped'), ('single', 'Dropped'), ('bulk', 'Dropped'),
                                         ('single', 'Not Enrolled'), ('bulk', 'Not Enrolled')])
def test_enrolled_student_comes_back_identical(app, client, dbx, world, fees, path, status):
    s = enrolled_with_partial_payment(app, client, dbx, world)
    before, bal = footprint(dbx, s), balance(client, s)
    assert before['applicant']['application_status'] == 'Enrolled' and before['payments'] and bal
    r = drop_via(client, path, s, world['t1'], status)
    assert r.get_json()['success'], r.get_json()
    assert dbx.one("SELECT application_status FROM applicants WHERE applicant_id=%s", (s['applicant_id'],))['application_status'] == status
    page = client.get('/admin/tools/undo-status?ids=%d' % s['applicant_id']).get_data(as_text=True)
    assert '<strong>Enrolled</strong>' in page and WHY in page
    assert 'Enrolled' in undo(client, [s['applicant_id']])
    assert footprint(dbx, s) == before and balance(client, s) == bal
    log = dbx.q("SELECT action, performed_by, details FROM enrollment_audit_log WHERE applicant_id=%s AND action IN ('status_close','status_undo') ORDER BY id",
                (s['applicant_id'],))
    assert [(x['action'], x['performed_by']) for x in log] == [('status_close', 'Reg One'), ('status_undo', 'Reg Two')]
    assert WHY in log[0]['details'] and 'restore please' in log[1]['details']


def test_a_reason_is_required_for_drop_and_undo(client, dbx, world, program):
    s = student_in(dbx, world, section='1A')
    for path in ('review', 'single', 'bulk'):
        r = drop_via(client, path, s, world['t1'], reason=' ')
        assert r.status_code == 400 and 'reason' in r.get_json()['message']
    before = footprint(dbx, s)
    drop_via(client, 'single', s, world['t1'])
    assert 'reason' in undo(client, [s['applicant_id']], reason='')
    assert footprint(dbx, s) != before


def test_double_drop_double_undo_and_changed_again(client, dbx, world):
    s = student_in(dbx, world, section='1A')
    before = footprint(dbx, s)
    assert drop_via(client, 'review', s, world['t1']).get_json()['success']
    assert drop_via(client, 'review', s, world['t1']).status_code == 409
    assert drop_via(client, 'bulk', s, world['t1']).status_code == 409
    assert dbx.one("SELECT COUNT(*) n FROM status_snapshots WHERE applicant_id=%s", (s['applicant_id'],))['n'] == 1
    undo(client, [s['applicant_id']])
    assert footprint(dbx, s) == before
    assert 'Already restored' in undo(client, [s['applicant_id']])
    assert footprint(dbx, s) == before
    # dropped, then moved on by somebody else: the undo is refused
    drop_via(client, 'single', s, world['t1'])
    dbx.x("UPDATE applicants SET application_status='Eligible for Enrollment' WHERE applicant_id=%s", (s['applicant_id'],))
    after = footprint(dbx, s)
    assert 'nothing to undo' in undo(client, [s['applicant_id']])
    assert footprint(dbx, s) == after


def test_bulk_batch(client, dbx, world):
    group = [student_in(dbx, world, section='1A') for _ in range(3)]
    before = [footprint(dbx, s) for s in group]
    login_as(client, 'registrar')
    r = client.post('/admin/applications/bulk-update-status', json={'ids': [s['applicant_id'] for s in group], 'action': 'Not Enrolled', 'reason': WHY})
    assert r.get_json()['success']
    batches = dbx.q("SELECT DISTINCT batch_id FROM status_snapshots WHERE applicant_id IN (%s,%s,%s)", tuple(s['applicant_id'] for s in group))
    assert len(batches) == 1
    assert 'Undo all' in client.get('/admin/tools/undo-status').get_data(as_text=True)
    page = client.get('/admin/tools/undo-status?batch=' + batches[0]['batch_id']).get_data(as_text=True)
    assert page.count('data-plan=') == 3
    client.post('/admin/tools/undo-status', data={'batch': batches[0]['batch_id'], 'reason': 'all of them'})
    assert [footprint(dbx, s) for s in group] == before


def test_full_section_restores_without_a_section(client, dbx, world):
    s, _classmate = student_in(dbx, world, section='1A'), student_in(dbx, world, section='1A')
    sec = dbx.one("SELECT section_id FROM applicants WHERE applicant_id=%s", (s['applicant_id'],))['section_id']
    cap = dbx.one("SELECT max_students FROM sections WHERE id=%s", (sec,))['max_students']
    drop_via(client, 'single', s, world['t1'])
    taken = dbx.one("SELECT COUNT(*) n FROM applicants WHERE section_id=%s AND application_status IN ('Enrolling','Enrolled')", (sec,))['n']
    dbx.x("UPDATE sections SET max_students=%s WHERE id=%s", (taken, sec))
    try:
        msg = undo(client, [s['applicant_id']])
        assert 'WITHOUT a section' in msg and 'full' in msg
        row = dbx.one("SELECT application_status, section_id FROM applicants WHERE applicant_id=%s", (s['applicant_id'],))
        assert row == {'application_status': 'Enrolling', 'section_id': None}
    finally:
        dbx.x("UPDATE sections SET max_students=%s WHERE id=%s", (cap, sec))


def test_last_seat_goes_to_one_student_of_a_batch(client, dbx, world):
    a, b = student_in(dbx, world, section='1A'), student_in(dbx, world, section='1A')
    sec = dbx.one("SELECT section_id FROM applicants WHERE applicant_id=%s", (a['applicant_id'],))['section_id']
    cap = dbx.one("SELECT max_students FROM sections WHERE id=%s", (sec,))['max_students']
    for s in (a, b):
        drop_via(client, 'single', s, world['t1'])
    taken = dbx.one("SELECT COUNT(*) n FROM applicants WHERE section_id=%s AND application_status IN ('Enrolling','Enrolled')", (sec,))['n']
    dbx.x("UPDATE sections SET max_students=%s WHERE id=%s", (taken + 1, sec))
    try:
        undo(client, [a['applicant_id'], b['applicant_id']])
        got = [r['section_id'] for r in dbx.q("SELECT section_id FROM applicants WHERE applicant_id IN (%s,%s)", (a['applicant_id'], b['applicant_id']))]
        assert sorted(got, key=str) == sorted([sec, None], key=str)
    finally:
        dbx.x("UPDATE sections SET max_students=%s WHERE id=%s", (cap, sec))


def test_changed_term_offers_eligible_only(app, client, dbx, world, fees):
    s = enrolled_with_partial_payment(app, client, dbx, world)
    money = {k: v for k, v in footprint(dbx, s).items() if k not in ('applicant', 'records')}
    drop_via(client, 'review', s, world['t1'])
    use_term(dbx, '2031-2032', '1st Semester')
    try:
        page = client.get('/admin/tools/undo-status?ids=%d' % s['applicant_id']).get_data(as_text=True)
        assert 'term changed' in page and 'Eligible for Enrollment' in page and '<strong>Enrolled</strong>' not in page
        # even when the status is forged in the POST
        assert 'was not changed' in undo(client, [s['applicant_id']], **{'status_%d' % s['applicant_id']: 'Enrolled'})
        assert dbx.one("SELECT application_status FROM applicants WHERE applicant_id=%s", (s['applicant_id'],))['application_status'] == 'Dropped'
        undo(client, [s['applicant_id']])
        row = dbx.one("SELECT application_status, original_enrollment_status FROM applicants WHERE applicant_id=%s", (s['applicant_id'],))
        assert row == {'application_status': 'Eligible for Enrollment', 'original_enrollment_status': 'Enrolled'}
        assert {k: v for k, v in footprint(dbx, s).items() if k not in ('applicant', 'records')} == money
    finally:
        dbx.x("UPDATE academic_terms SET is_active=(id=%s)", (world['t1'],))


def test_dropped_before_this_release(client, dbx, world, app, fees):
    s = student_in(dbx, world, section='1A')
    dbx.x("UPDATE applicants SET application_status='Dropped' WHERE applicant_id=%s", (s['applicant_id'],))
    page = client.get('/admin/tools/undo-status?ids=%d' % s['applicant_id'])
    login_as(client, 'registrar')
    page = client.get('/admin/tools/undo-status?ids=%d' % s['applicant_id']).get_data(as_text=True)
    assert 'No saved state' in page and 'value="Enrolled"' not in page and 'value="Eligible for Enrollment"' in page
    assert 'was not changed' in undo(client, [s['applicant_id']], **{'status_%d' % s['applicant_id']: 'Enrolled'})
    undo(client, [s['applicant_id']], **{'status_%d' % s['applicant_id']: 'Eligible for Enrollment'})
    assert dbx.one("SELECT application_status FROM applicants WHERE applicant_id=%s", (s['applicant_id'],))['application_status'] == 'Eligible for Enrollment'
    e = enrolled_with_partial_payment(app, client, dbx, world)
    before = footprint(dbx, e)
    dbx.x("UPDATE applicants SET application_status='Dropped' WHERE applicant_id=%s", (e['applicant_id'],))
    undo(client, [e['applicant_id']], **{'status_%d' % e['applicant_id']: 'Enrolled'})
    assert footprint(dbx, e) == before


def test_check_in_withdrawn_after_the_drop(app, client, dbx, world, fees):
    s = enrolled_with_partial_payment(app, client, dbx, world)
    drop_via(client, 'single', s, world['t1'])
    dbx.x("UPDATE enrollment_checkins SET active=NULL, undone_at=NOW() WHERE student_user_id=%s", (s['student_user_id'],))
    assert 'check-in was withdrawn' in undo(client, [s['applicant_id']])
    assert dbx.one("SELECT application_status FROM applicants WHERE applicant_id=%s", (s['applicant_id'],))['application_status'] == 'Enrolling'


@pytest.mark.parametrize('role', ['cashier', 'accounting', 'osa', 'guidance', 'secretary', 'president'])
def test_only_registrar_and_admin(client, dbx, world, role):
    s = student_in(dbx, world, section='1A')
    drop_via(client, 'single', s, world['t1'])
    before = footprint(dbx, s)
    login_as(client, role)
    assert client.get('/admin/tools/undo-status?ids=%d' % s['applicant_id']).status_code == 302
    client.post('/admin/tools/undo-status', data={'ids': s['applicant_id'], 'reason': 'let me try'})
    assert footprint(dbx, s) == before


def test_two_staff_undo_at_once(app, dbx, client, world):
    s = student_in(dbx, world, section='1A')
    drop_via(client, 'single', s, world['t1'])
    results, gate = [], threading.Barrier(2)

    def go():
        c = app.test_client()
        login_as(c, 'registrar')
        gate.wait()
        c.post('/admin/tools/undo-status', data={'ids': s['applicant_id'], 'reason': 'at the same time'})
        results.append(flashes(c))
    ts = [threading.Thread(target=go) for _ in range(2)]
    [t.start() for t in ts]; [t.join() for t in ts]
    assert dbx.one("SELECT COUNT(*) n FROM enrollment_audit_log WHERE applicant_id=%s AND action='status_undo'", (s['applicant_id'],))['n'] == 1
    assert sum('again' in r for r in results) == 1, results


def test_flag_off_is_the_old_behaviour(client, dbx, world):
    dbx.x("INSERT INTO system_settings VALUES ('h4_undo_drop','0') ON DUPLICATE KEY UPDATE setting_value='0'")
    try:
        s = student_in(dbx, world, section='1A')
        assert drop_via(client, 'single', s, world['t1'], reason='').get_json()['success']
        assert client.get('/admin/tools/undo-status').status_code == 302
        assert 'undo-status' not in client.get('/admin/applications/dropped').get_data(as_text=True)
    finally:
        dbx.x("DELETE FROM system_settings WHERE setting_key='h4_undo_drop'")


def test_restored_mail_follows_the_switch(app, monkeypatch, client, dbx, world):
    from website import auth
    sent = []
    monkeypatch.setattr(auth, '_send_email', lambda subject, to, *a, **k: sent.append((subject, to)) or True)
    for value, n in (('false', 0), ('true', 1)):
        s = student_in(dbx, world, section='1A')
        dbx.x("INSERT INTO system_settings VALUES ('email_trigger_student',%s) ON DUPLICATE KEY UPDATE setting_value=VALUES(setting_value)", (value,))
        drop_via(client, 'single', s, world['t1'])
        sent.clear()
        undo(client, [s['applicant_id']])
        assert len([x for x in sent if 'restored' in x[0]]) == n


def test_exam_status_update_works(client, dbx, program):
    """Bug found on the way: the single exam-status update read the row twice and always answered 'App not found'."""
    from conftest import make_student
    s = make_student(dbx, program, status='Scheduled')
    login_as(client, 'registrar')
    r = client.post('/admin/application/%d/exam-status' % s['applicant_id'], data={'exam_status': 'Not Taken'})
    assert r.get_json()['success'], r.get_json()
    assert dbx.one("SELECT exam_status FROM applicants WHERE applicant_id=%s", (s['applicant_id'],))['exam_status'] == 'Not Taken'
