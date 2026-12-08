"""2026-11 audit: MySQL integration tests for the reported problems.

Run against the throw-away *_test database like the rest of tests/:
    DB_NAME=pgpc_test python -m pytest tests/test_audit_2026.py -q
Each test names the item of the audit report it guards.
"""

import datetime
import io
import re
from decimal import Decimal

import pytest

from conftest import login_as, login_student, make_student, _uniq
from test_phase3_regform import world, student_in, create, flashes, grade, full, lines       # noqa: F401  (fixtures)
from test_phase4_finance import fees, run, A, reset_policy, summ, finalized, enroll_and_assess                  # noqa: F401  (fixtures)
from test_down_payments import pay_down, dp_row, finalize

CASH = ('Cash One', 'cashier')
CASH2 = ('Cash Two', 'cashier')
ACCT = ('Acct One', 'accounting')
REG = ('Reg One', 'registrar')
PDF = b'%PDF-1.4\n1 0 obj<<>>endobj\ntrailer<<>>\n%%EOF'


def fin():
    from website.finance import service
    return service


def token():
    return fin().new_submission_token()


# ---------------------------------------------------------------------------
# 2.1 one enrollment down payment per student and term
# ---------------------------------------------------------------------------

def test_2_1_second_down_payment_is_refused_and_the_option_disappears(app, client, dbx, world, fees):
    s = student_in(dbx, world, section='1A')
    pay_down(client, s, '1000')
    assert dbx.one("SELECT COUNT(*) n FROM down_payments WHERE student_user_id=%s", (s['student_user_id'],))['n'] == 1
    assert dbx.one("SELECT COUNT(*) n FROM down_payment_guards WHERE student_user_id=%s", (s['student_user_id'],))['n'] == 1
    # a different (fresh) form token: still refused
    with pytest.raises(fin().FinanceError, match='already recorded'):
        run(app, lambda: fin().record_down_payment(A(*CASH), s['applicant_id'], world['t1'], '1000', '2026-06-01', 'Cash',
                                                   token=token()))
    page = client.get('/cashier/payment/%d' % s['applicant_id']).get_data(as_text=True)
    assert 'value="down"' not in page and 'already recorded' in page
    # 2026-12: finalizing does not apply it (no assessment yet); enrollment does, once.
    finalize(client, dbx, s, world)
    assert dp_row(dbx, s)['status'] == 'held'
    enroll_and_assess(dbx, s, world['t1'])
    assert dp_row(dbx, s)['status'] == 'applied'
    with pytest.raises(fin().FinanceError, match='already enrolled'):
        run(app, lambda: fin().record_down_payment(A(*CASH), s['applicant_id'], world['t1'], '1000', '2026-06-01', 'Cash',
                                                   token=token()))
    assert dbx.one("SELECT COUNT(*) n FROM down_payments WHERE student_user_id=%s", (s['student_user_id'],))['n'] == 1


def test_2_1_a_reversed_down_payment_can_be_replaced(app, client, dbx, world, fees):
    s = student_in(dbx, world, section='1A')
    pay_down(client, s, '1000')
    pid = dp_row(dbx, s)['payment_id']
    run(app, lambda: fin().reverse_payment(A(*CASH), pid, 'wrong amount'))
    assert not dbx.one("SELECT 1 x FROM down_payment_guards WHERE payment_id=%s", (pid,))
    new_pid, dup = run(app, lambda: fin().record_down_payment(A(*CASH), s['applicant_id'], world['t1'], '900', '2026-06-01',
                                                              'Cash', token=token()))
    assert not dup and new_pid != pid


def test_2_1_refinalize_does_not_charge_or_apply_twice(app, client, dbx, world, fees):
    s = student_in(dbx, world, section='1A')
    pay_down(client, s, '1000')
    fid = finalize(client, dbx, s, world)
    login_as(client, 'registrar', name='Reg One')
    client.post('/admin/registration/forms/%d/reopen' % fid, data={'reason': 'fix'})
    client.post('/admin/registration/forms/%d/finalize' % fid)
    client.post('/admin/registration/forms/%d/finalize' % fid)          # double click
    assert dbx.one("SELECT COUNT(*) n FROM assessments WHERE student_id=%s", (s['applicant_id'],))['n'] == 0
    sm = summ(app, s, world)                                            # 2026-12: held, never negative
    assert sm['payments'] == 0 and sm['held_down_payments'] == Decimal('1000.00') and sm['remaining'] == 0
    enroll_and_assess(dbx, s, world['t1'])
    login_as(client, 'accounting', name='Acct One')
    client.post('/accounting/enrollment-finance/forms/%d/regenerate' % fid)             # re-apply fees: idempotent
    run(app, lambda: fin().regenerate(fid, A(*ACCT)))
    assert dbx.one("SELECT COUNT(*) n FROM assessments WHERE student_id=%s", (s['applicant_id'],))['n'] == 2
    assert dbx.one("SELECT COUNT(*) n FROM finance_audit_log WHERE action='apply_down_payment' AND applicant_id=%s",
                   (s['applicant_id'],))['n'] == 1
    sm = summ(app, s, world)
    assert sm['payments'] == Decimal('1000.00') and sm['remaining'] == Decimal('3200.75')


# ---------------------------------------------------------------------------
# 2.2 revisions and collections
# ---------------------------------------------------------------------------

def test_2_2_revision_keeps_the_original_and_collections_never_go_negative(app, client, dbx, world, fees):
    s = finalized(client, dbx, world)
    charge = dbx.one("SELECT id FROM assessments WHERE student_id=%s AND description='Tuition test'", (s['applicant_id'],))['id']
    yesterday = (datetime.date.today() - datetime.timedelta(days=1)).isoformat()
    pid, _ = run(app, lambda: fin().record_payment(A(*CASH), s['applicant_id'], charge, '1000', yesterday, 'Cash',
                                                   None, _uniq('OR')[:30], token()))
    before = run(app, lambda: fin().collection_totals(datetime.date.today(), datetime.date.today()))
    new_id = run(app, lambda: fin().revise_payment(A(*ACCT), pid, '800', 'typo in amount'))
    rev = dbx.one("SELECT * FROM payment_revisions WHERE original_payment_id=%s", (pid,))
    assert rev['new_payment_id'] == new_id and rev['previous_amount'] == Decimal('1000.00') and rev['revised_amount'] == Decimal('800.00')
    assert rev['reason'] == 'typo in amount' and rev['revised_by'] == 'Acct One' and rev['revised_at']
    assert dbx.one("SELECT amount_paid FROM payments WHERE id=%s", (pid,))['amount_paid'] == Decimal('1000.00')   # kept
    # the corrected payment keeps the original payment date; nothing negative in any period
    for d in (yesterday, datetime.date.today().isoformat()):
        t = run(app, lambda: fin().collection_totals(d, d))
        assert t['total'] >= 0
    y = run(app, lambda: fin().collection_totals(yesterday, yesterday))
    assert y['total'] - before['total'] == Decimal('800.00') or y['total'] >= Decimal('800.00')
    assert summ(app, s, world)['payments'] == Decimal('800.00')
    assert dbx.one("SELECT amount_paid FROM assessments WHERE id=%s", (charge,))['amount_paid'] == Decimal('800.00')
    with pytest.raises(fin().FinanceError, match='already revised'):
        run(app, lambda: fin().revise_payment(A(*ACCT), pid, '700', 'again'))
    with pytest.raises(fin().FinanceError, match='same as'):
        run(app, lambda: fin().revise_payment(A(*ACCT), new_id, '800', 'same'))
    with pytest.raises(fin().FinanceError, match='reason'):
        run(app, lambda: fin().revise_payment(A(*ACCT), new_id, '700', ''))


def test_2_2_cashier_dashboard_and_report_exclude_reversals(app, client, dbx, world, fees):
    s = finalized(client, dbx, world)
    charge = dbx.one("SELECT id FROM assessments WHERE student_id=%s AND description='Misc test'", (s['applicant_id'],))['id']
    today = datetime.date.today().isoformat()
    pid, _ = run(app, lambda: fin().record_payment(A(*CASH), s['applicant_id'], charge, '300', today, 'Cash', None, None, token()))
    run(app, lambda: fin().reverse_payment(A(*CASH), pid, 'test'))
    login_as(client, 'cashier', name='Cash One')
    html = client.get('/cashier/generate-report?filter_type=daily').get_data(as_text=True)
    # a negative 300 in any money format (the old check also matched CSS classes like gray-300)
    assert not re.search(r'(?<![\w-])-\s*(?:₱|PHP|P)?\s*300(?:\.00)?\b', re.sub(r'<[^>]+>', ' ', html)), 'reversal counted'
    assert '(300.00)' not in html
    assert client.get('/cashier/dashboard').status_code == 200


# ---------------------------------------------------------------------------
# 2.3 / 2.6 payments before the assessment
# ---------------------------------------------------------------------------

def test_2_3_payment_on_a_charge_made_before_the_assessment_counts_for_the_term(app, client, dbx, world, fees):
    """2026-12: a provisional charge (legacy fee step) takes no separate payment before
    enrollment - only the single down payment - and nothing is ever shown negative.
    At enrollment the charge is adopted (not charged twice) and the down payment applied once."""
    s = student_in(dbx, world, section='1A')
    run(app, lambda: fin().save_policy(A(*ACCT), 'minimum', '1500', False))
    aid = dbx.x("INSERT INTO assessments (student_id, description, total_amount, amount_paid, balance, status, created_at, batch_id) "
                "VALUES (%s,'Tuition test',3000.50,0,3000.50,'unpaid',NOW(),%s)", (s['applicant_id'], fees['tuition']))
    with pytest.raises(fin().FinanceError, match='only the single enrollment down payment'):
        run(app, lambda: fin().record_payment(A(*CASH), s['applicant_id'], aid, '1500', datetime.date.today().isoformat(), 'Cash',
                                              None, None, token()))
    run(app, lambda: fin().record_down_payment(A(*CASH), s['applicant_id'], world['t1'], '1500', '2026-06-01', 'Cash', token=token()))
    sm = summ(app, s, world)
    assert sm['assessment'] is None and sm['payment_status'] == 'Assessment Not Yet Generated'
    assert sm['provisional_charges'] == Decimal('3000.50') and sm['previous_balance'] == 0
    assert sm['payments'] == 0 and sm['held_down_payments'] == Decimal('1500.00')
    assert sm['remaining'] == Decimal('3000.50') and sm['remaining'] >= 0
    req = run(app, lambda: fin().enrollment_requirement(s['student_user_id'], world['t1']))
    assert req['ok'], req
    login_as(client, 'cashier')
    page = client.get('/cashier/payment/%d' % s['applicant_id']).get_data(as_text=True)
    assert 'id="locked-pre-enrollment"' in page and 'value="%d"' % aid not in page
    # enrollment: tuition adopted, misc added, down payment applied once
    login_as(client, 'registrar', name='Reg One')
    fid = create(client, s, world['t1'])
    client.post('/admin/registration/forms/%d/finalize' % fid)
    enroll_and_assess(dbx, s, world['t1'])
    assert dbx.one("SELECT COUNT(*) n FROM assessments WHERE student_id=%s", (s['applicant_id'],))['n'] == 2
    sm = summ(app, s, world)
    assert sm['total_assessment'] == Decimal('4200.75') and sm['payments'] == Decimal('1500.00')
    assert sm['remaining'] == Decimal('2700.75') and sm['held_down_payments'] == 0


def test_2_6_enrollment_form_submission_creates_no_charges(app, client, dbx, world, fees):
    s = make_student(dbx, {'title': world['title']}, status='Passed')
    login_student(client, s['student_user_id'])
    client.post('/submit-enrollment/%d' % s['applicant_id'],
                data={'year_level': '1st Year', 'semester': '1st Semester', 'program_choice': world['title']})
    assert dbx.one("SELECT application_status FROM applicants WHERE applicant_id=%s", (s['applicant_id'],))['application_status'] == 'Enrolling'
    assert dbx.one("SELECT COUNT(*) n FROM assessments WHERE student_id=%s", (s['applicant_id'],))['n'] == 0
    login_as(client, 'cashier')
    assert 'Assessment Not Yet Generated' in client.get('/cashier/payment/%d' % s['applicant_id']).get_data(as_text=True)


# ---------------------------------------------------------------------------
# 2.5 receipt images
# ---------------------------------------------------------------------------

PNG = b'\x89PNG\r\n\x1a\n' + b'\x00' * 64


def test_2_5_receipt_template_and_logo_upload_replace_remove(app, client, dbx):
    login_as(client, 'accounting', name='Acct One')
    client.post('/admin/upload-receipt-bg', data={'kind': 'background', 'image': (io.BytesIO(PNG), 'tpl.png')},
                content_type='multipart/form-data')
    first = dbx.one("SELECT setting_value FROM system_settings WHERE setting_key='receipt_background_file'")
    assert first and first['setting_value'].startswith('receipt_bg_')
    client.post('/admin/upload-receipt-bg', data={'kind': 'logo', 'image': (io.BytesIO(PNG), 'logo.png')},
                content_type='multipart/form-data')
    assert dbx.one("SELECT setting_value FROM system_settings WHERE setting_key='print_logo_file'")
    page = client.get('/cashier/receipt-layout-tool').get_data(as_text=True)
    assert first['setting_value'] in page and 'PADRE GARCIA POLYTECHNIC COLLEGE' in page
    # not an image -> refused, setting unchanged
    client.post('/admin/upload-receipt-bg', data={'kind': 'background', 'image': (io.BytesIO(b'<script>'), 'x.png')},
                content_type='multipart/form-data')
    assert dbx.one("SELECT setting_value FROM system_settings WHERE setting_key='receipt_background_file'") == first
    client.post('/admin/receipt-image/remove', data={'kind': 'background'})
    client.post('/admin/receipt-image/remove', data={'kind': 'logo'})
    assert not dbx.one("SELECT 1 x FROM system_settings WHERE setting_key IN ('receipt_background_file','print_logo_file')")


def test_2_5_layout_is_saved_even_when_the_table_was_empty(client, dbx):
    dbx.x("DELETE FROM receipt_layout_settings")
    login_as(client, 'cashier')
    r = client.post('/admin/save-receipt-layout', json={'layout': [{'id': 'dragDate', 'top': '10%', 'left': '20%', 'fontSize': '13px'}]})
    assert r.get_json()['success']
    assert dbx.one("SELECT top_pos FROM receipt_layout_settings WHERE field_id='dragDate'")['top_pos'] == '10%'
    r = client.post('/admin/save-receipt-layout', json={'layout': [{'id': 'dragDate', 'top': 'expression(x)', 'left': '1%', 'fontSize': '1px'}]})
    assert r.status_code == 400


# ---------------------------------------------------------------------------
# 2.7 Release All
# ---------------------------------------------------------------------------

def test_2_7_release_all_lifts_program_withholds_of_that_term_only(app, client, dbx, world):
    from test_phase7_grade_visibility import add_grade, my_grades, AY, SEM, OLD_AY, OLD_SEM
    # no curriculum assignment: this test is about release scoping and checks the legacy
    # subject code, which a curriculum would officially rename.
    s = student_in(dbx, world, section='1A', curriculum=False)
    code = add_grade(dbx, s, world)
    old = add_grade(dbx, s, world, ay=OLD_AY, sem=OLD_SEM, code='A 102')
    login_as(client, 'registrar', name='Reg One')
    client.post('/admin/grade-release/release', data={'academic_year': AY, 'semester': SEM, 'program_id': world['pid'],
                                                      'action': 'withhold', 'reason': 'pending review'})
    assert code not in my_grades(client, s)
    login_as(client, 'registrar', name='Reg One')
    client.post('/admin/grade-release/release', data={'academic_year': AY, 'semester': SEM, 'action': 'release_all'})
    page = my_grades(client, s)
    assert code in page and old not in page                         # the other term is untouched
    log = dbx.one("SELECT details FROM enrollment_audit_log WHERE action='grade_release_all' ORDER BY id DESC LIMIT 1")
    assert AY in log['details'] and world['pid'] in log['details']
    dbx.x("DELETE FROM grade_releases WHERE academic_year IN (%s, %s)", (AY, OLD_AY))


# ---------------------------------------------------------------------------
# 3.1 / 3.2 classification and finalize
# ---------------------------------------------------------------------------

def test_3_1_existing_student_with_no_encoded_grades_is_regular(client, dbx, world):
    s = student_in(dbx, world, year_level='2nd Year', section='2A')
    dbx.x("UPDATE applicants SET enrollment_student_type='Existing' WHERE applicant_id=%s", (s['applicant_id'],))
    login_as(client, 'registrar')
    fid = create(client, s, world['t1'])
    f = dbx.one("SELECT classification, classification_reason FROM registration_forms WHERE id=%s", (fid,))
    assert f['classification'] == 'Regular' and 'no record' in f['classification_reason']


def test_3_2_irregular_to_regular_keeps_sections_and_can_finalize(client, dbx, world):
    s = student_in(dbx, world, section='1A')
    login_as(client, 'registrar')
    fid = create(client, s, world['t1'])
    client.post('/admin/registration/forms/%d/classification' % fid, data={'classification': 'Irregular', 'reason': 'check'})
    client.post('/admin/registration/forms/%d/classification' % fid, data={'classification': 'Regular', 'reason': 'evaluated'})
    msg = flashes(client)
    assert 'ready to finalize' in msg or 'Before finalizing' in msg
    assert dbx.one("SELECT COUNT(*) n FROM registration_form_subjects WHERE registration_form_id=%s AND section_id IS NULL",
                   (fid,))['n'] == 0
    page = client.get('/admin/registration/forms/%d' % fid).get_data(as_text=True)
    assert re.search(r'<button class="[^"]*"\s*><i class="ri-checkbox-circle-line mr-2"></i>Finalize', page)   # not disabled
    client.post('/admin/registration/forms/%d/finalize' % fid)
    assert dbx.one("SELECT status FROM registration_forms WHERE id=%s", (fid,))['status'] == 'finalized'


# ---------------------------------------------------------------------------
# 3.4 checklist delete / archive
# ---------------------------------------------------------------------------

def test_3_4_unused_item_is_deleted_used_item_is_archived(app, client, dbx, world, fees):
    from test_phase5_checkin import approve
    login_as(client, 'admin', name='Adm')
    l1, l2 = 'Unused ' + _uniq('x'), 'Used ' + _uniq('y')
    for l in (l1, l2):
        client.post('/admin/enrollment-checkin/requirements', data={'label': l, 'approver_roles': ['registrar'], 'applies_to': 'all',
                                                                    'is_active': '1', 'sort_order': '90'})
    r1 = dbx.one("SELECT * FROM enrollment_checklist_requirements WHERE label=%s", (l1,))
    r2 = dbx.one("SELECT * FROM enrollment_checklist_requirements WHERE label=%s", (l2,))
    s = finalized(client, dbx, world, enroll=False)
    approve(app, s, world, r2['code'])
    login_as(client, 'admin', name='Adm')
    client.post('/admin/enrollment-checkin/requirements/%d/delete' % r1['id'])
    assert not dbx.one("SELECT id FROM enrollment_checklist_requirements WHERE id=%s", (r1['id'],))
    client.post('/admin/enrollment-checkin/requirements/%d/delete' % r2['id'])
    assert 'Archive it instead' in flashes(client)
    client.post('/admin/enrollment-checkin/requirements/%d/archive' % r2['id'])
    row = dbx.one("SELECT is_active FROM enrollment_checklist_requirements WHERE id=%s", (r2['id'],))
    assert row['is_active'] == 0
    assert dbx.one("SELECT COUNT(*) n FROM enrollment_checklist_items WHERE requirement_id=%s", (r2['id'],))['n'] == 1   # history kept
    actions = {r['action'] for r in dbx.q("SELECT action FROM enrollment_audit_log WHERE action LIKE 'requirement%%'")}
    assert {'requirement_delete', 'requirement_archive'} <= actions
    login_as(client, 'registrar')
    client.post('/admin/enrollment-checkin/requirements/%d/restore' % r2['id'])
    assert dbx.one("SELECT is_active FROM enrollment_checklist_requirements WHERE id=%s", (r2['id'],))['is_active'] == 0


# ---------------------------------------------------------------------------
# 3.3 / 3.5 / 2.4 filters
# ---------------------------------------------------------------------------

def test_filters_on_checkin_and_approvals(app, client, dbx, world, fees):
    s1 = finalized(client, dbx, world, enroll=False)
    other = student_in(dbx, world, year_level='2nd Year', section='2A')
    login_as(client, 'registrar')
    create(client, other, world['t1'])
    ids = lambda page: set(int(x) for x in re.findall(r'/admin/enrollment-review/(\d+)\?', page))       # noqa: E731
    page = client.get('/admin/enrollment-checkin/?program=%s&year_level=1st+Year' % world['title'].replace(' ', '+')).get_data(as_text=True)
    assert s1['applicant_id'] in ids(page) and other['applicant_id'] not in ids(page)
    page = client.get('/admin/enrollment-checkin/?student_type=existing&program=%s' % world['title'].replace(' ', '+')).get_data(as_text=True)
    assert s1['applicant_id'] not in ids(page)
    page = client.get('/admin/enrollment-checkin/approvals?year_level=2nd+Year&program=%s' % world['title'].replace(' ', '+')).get_data(as_text=True)
    assert ('appr-%d-documents' % other['applicant_id']) in page and ('appr-%d-documents' % s1['applicant_id']) not in page


# ---------------------------------------------------------------------------
# 3.6 existing student status
# ---------------------------------------------------------------------------

def test_3_6_existing_student_is_never_set_to_passed(app, client, dbx, world):
    s = make_student(dbx, {'title': world['title']}, status='Eligible for Enrollment', student_type='old')
    login_as(client, 'registrar')
    r = client.post('/admin/application/%d/status' % s['applicant_id'], data={'status': 'Passed'})
    assert r.status_code == 400 and 'Eligible for Enrollment' in r.get_json()['message']
    r = client.post('/admin/applications/bulk-update-status', json={'ids': [s['applicant_id']], 'action': 'Passed', 'type': 'status'})
    assert r.status_code == 400
    assert dbx.one("SELECT application_status FROM applicants WHERE applicant_id=%s", (s['applicant_id'],))['application_status'] == 'Eligible for Enrollment'
    # opening the form and going back does not change the status
    login_student(client, s['student_user_id'])
    assert client.get('/enrollment-form/%d' % s['applicant_id']).status_code == 200
    client.get('/application-status')
    assert dbx.one("SELECT application_status FROM applicants WHERE applicant_id=%s", (s['applicant_id'],))['application_status'] == 'Eligible for Enrollment'


# ---------------------------------------------------------------------------
# 4.1 / 4.2 sections
# ---------------------------------------------------------------------------

def test_4_2_year_level_is_enforced_on_the_server(app, client, dbx, world):
    s = student_in(dbx, world, year_level='2nd Year', section='2A')
    login_as(client, 'registrar')
    r = client.post('/admin/application/%d/update-level-section' % s['applicant_id'],
                    data={'program_choice': world['title'], 'year_level': '2nd Year', 'section_id': world['sections']['1A']})
    assert r.status_code == 400 and '2nd Year' in r.get_json()['message']
    assert dbx.one("SELECT section_id FROM applicants WHERE applicant_id=%s", (s['applicant_id'],))['section_id'] == world['sections']['2A']
    r = client.post('/admin/application/%d/update-level-section' % s['applicant_id'],
                    data={'program_choice': world['title'], 'year_level': '1st Year', 'section_id': world['sections']['1B']})
    assert r.get_json()['success']


def test_4_1_masterlist_prints_course_section_and_full_name(client, dbx, world):
    s = student_in(dbx, world, section='1A')
    dbx.x("UPDATE applicants SET application_status='Enrolled' WHERE applicant_id=%s", (s['applicant_id'],))
    login_as(client, 'registrar')
    html = client.get('/admin/sections/%d/masterlist' % world['sections']['1A']).get_data(as_text=True)
    assert 'PADRE GARCIA POLYTECHNIC COLLEGE' in html and ('%s 1A' % world['code']) in html and 'DELA CRUZ' in html


# ---------------------------------------------------------------------------
# 5 documents / security
# ---------------------------------------------------------------------------

def test_5_documents_are_optional_for_existing_students_and_history_is_kept(client, dbx, world):
    s = make_student(dbx, {'title': world['title']}, status='Enrolling', student_type='old')
    login_student(client, s['student_user_id'])
    page = client.get('/student/documents').get_data(as_text=True)
    assert 'Optional' in page and 'Required</span>' not in page
    for n in (1, 2):
        client.post('/student/documents', data={'doc_key': 'enrollment_good_moral', 'file': (io.BytesIO(PDF + bytes([n])), 'gm.pdf')},
                    content_type='multipart/form-data')
    assert dbx.one("SELECT COUNT(*) n FROM document_history WHERE applicant_id=%s", (s['applicant_id'],))['n'] == 1
    client.post('/student/documents', data={'doc_key': 'enrollment_good_moral', 'file': (io.BytesIO(b'<html>x'), 'gm.pdf')},
                content_type='multipart/form-data')
    assert 'not a valid' in flashes(client)


def test_security_documents_are_served_with_a_safe_type(client, dbx, student):
    dbx.x("UPDATE applicants SET shs_card_file=%s, shs_card_mimetype='text/html', shs_card_filename='x.html' WHERE applicant_id=%s",
          (b'<script>alert(1)</script>', student['applicant_id']))
    login_as(client, 'registrar')
    r = client.get('/applicant-document/%d/card' % student['applicant_id'])
    assert r.status_code == 200 and r.mimetype == 'application/octet-stream'
    assert r.headers['X-Content-Type-Options'] == 'nosniff' and 'attachment' in r.headers.get('Content-Disposition', '')


# ---------------------------------------------------------------------------
# 6.1 autosave
# ---------------------------------------------------------------------------

def test_6_1_draft_is_saved_restored_once_and_discarded_on_submit(client, dbx, world):
    s = make_student(dbx, {'title': world['title']}, status='Passed')
    login_student(client, s['student_user_id'])
    url = '/student/form-draft/enrollment'
    r = client.post(url, json={'applicant_id': s['applicant_id'], 'data': {'mobile_number': '0917', 'csrf_token': 'x'}})
    assert r.get_json()['success']
    client.post(url, json={'applicant_id': s['applicant_id'], 'data': {'mobile_number': '0918'}})
    assert dbx.one("SELECT COUNT(*) n FROM form_drafts WHERE student_user_id=%s", (s['student_user_id'],))['n'] == 1
    got = client.get(url + '?applicant_id=%d' % s['applicant_id']).get_json()
    assert got['data'] == {'mobile_number': '0918'}
    client.post('/submit-enrollment/%d' % s['applicant_id'],
                data={'year_level': '1st Year', 'semester': '1st Semester', 'program_choice': world['title']})
    assert dbx.one("SELECT COUNT(*) n FROM form_drafts WHERE student_user_id=%s", (s['student_user_id'],))['n'] == 0
    other = make_student(dbx, {'title': world['title']}, status='Enrolled')
    login_student(client, other['student_user_id'])
    r = client.post(url, json={'applicant_id': other['applicant_id'], 'data': {'x': 'y'}})
    assert r.status_code == 409                                   # finalized records are never overwritten
    with client.session_transaction() as sess:
        sess.clear()
    assert client.post(url, json={'data': {}}).status_code == 401


# ---------------------------------------------------------------------------
# 7 restore safety (refusal paths; a real restore is rehearsed manually, see docs)
# ---------------------------------------------------------------------------

def test_7_restore_requires_confirmation_and_password(client, dbx):
    login_as(client, 'admin', name='Adm')
    data = {'backup_file': (io.BytesIO(b'DROP DATABASE x;'), 'b.sql'), 'confirm_text': 'nope', 'acknowledge': '1', 'admin_password': 'x'}
    client.post('/admin/system/restore-data', data=data, content_type='multipart/form-data')
    assert 'Type RESTORE' in flashes(client)
    login_as(client, 'registrar')
    r = client.post('/admin/system/restore-data', data={'backup_file': (io.BytesIO(b'x'), 'b.sql')}, content_type='multipart/form-data')
    assert r.status_code == 302


# ---------------------------------------------------------------------------
# 8 statement of account
# ---------------------------------------------------------------------------

def test_8_statements_filters_print_and_export(app, client, dbx, world, fees):
    s = finalized(client, dbx, world)
    login_as(client, 'accounting', name='Acct One')
    page = client.get('/accounting/enrollment-finance/statements?course=%s' % world['title'].replace(' ', '+')).get_data(as_text=True)
    assert 'Dela Cruz' in page and '₱4,200.75' in page
    r = client.get('/accounting/enrollment-finance/statements?export=csv&course=%s' % world['title'].replace(' ', '+'))
    assert r.status_code == 200 and 'PADRE GARCIA POLYTECHNIC COLLEGE' in r.get_data(as_text=True)
    page = client.get('/admin/student/statement/%d' % s['applicant_id']).get_data(as_text=True)
    assert 'PADRE GARCIA POLYTECHNIC COLLEGE' in page and 'Remaining Balance' in page
    page = client.get('/accounting/enrollment-finance/statements?payment_status=Paid&course=%s' % world['title'].replace(' ', '+')).get_data(as_text=True)
    assert ('applicant_id=%d' % s['applicant_id']) not in page and ('/statement/%d' % s['applicant_id']) not in page
