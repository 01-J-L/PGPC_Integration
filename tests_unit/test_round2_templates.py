"""Round 2 pages rendered with sample data (no database)."""
import datetime as dt
from decimal import Decimal as D
from types import SimpleNamespace as NS

import pytest
from flask import render_template, session, g

from website.finance import student_view as SV


@pytest.fixture()
def ctx(app):
    with app.test_request_context('/'):
        g._sidebar_counts = {}
        yield app


STUDENT = {'applicant_id': 7, 'student_user_id': 3, 'first_name': 'Ana', 'last_name': 'Cruz', 'program_choice': 'BSCS',
           'old_student_id': 'P202601434', 'control_number': 'P202601434', 'last_updated_at': None,
           'application_status': 'Enrolling', 'display_id': 'P202601434'}


def _statement(account):
    session.update(student_id=3, student_email='ana@x')
    return render_template('student_statement.html', student=STUDENT, application=STUDENT, assessments=[], payments=[],
                           total_balance=0.0, account=account, now=dt.datetime(2026, 11, 30), student_logged_in=True)


def test_student_statement_while_enrolling_shows_only_enrollment_payment(ctx):
    s = {'payments': D('3000'), 'verification_status': 'For Verification', 'total_assessment': D('20000'),
         'remaining': D('17000')}
    req = {'mode': 'minimum', 'ok': True, 'required': D('3000'), 'still_to_pay': D('0'), 'message': 'Down payment complete.'}
    pay = {'payment_date': dt.date(2026, 11, 2), 'receipt_number': 'OR-55', 'payment_method': 'Cash', 'amount_paid': D('3000'),
           'verification': None, 'is_reversed': False, 'is_reversal': False, 'remark': 'Enrollment down payment'}
    html = _statement(SV.enrolling_view(s, req, [pay], '2026-2027 1st Semester'))
    for text in ('Required Enrollment Payment', 'Amount Paid', 'Verification Status', 'Remaining Enrollment Payment',
                 '₱3,000.00', 'OR-55', 'For Verification'):
        assert text in html, text
    for hidden in ('₱20,000.00', '₱17,000.00', 'Total Outstanding Balance', 'Assessment Details'):
        assert hidden not in html, hidden
    # 2026-12 (master prompt phase 9): before the assessment the page says so, with no amount
    assert 'Total Assessment: <strong>Assessment Not Yet Generated</strong>' in html


def test_student_statement_after_enrolled_shows_full_soa(ctx):
    s = {'total_assessment': D('20000'), 'previous_balance': D('0'), 'discounts': D('0'), 'payments': D('3000'),
         'remaining': D('17000'), 'payment_status': 'Partially Paid', 'verification_status': 'Payment Verified',
         'provisional_charges': D('0'), 'assessment_generated': True}
    html = _statement(SV.enrolled_view(s, {'amount': D('3000')}, [], '2026-2027 1st Semester'))
    assert 'Total Assessment' in html and '₱20,000.00' in html
    assert 'Less: Enrollment Down Payment' in html and '(₱3,000.00)' in html
    assert 'Remaining Balance' in html and '₱17,000.00' in html


def test_chat_window_edit_delete_and_edited_badge(ctx):
    session.update(user_role='registrar', user_name='Reg One', user_id=11)
    msgs = [{'id': 5, 'sender_type': 'admin', 'sender_name': 'Reg One', 'message_text': 'Bring your Form 138',
             'created_at': dt.datetime(2026, 11, 30, 9), 'edited_at': dt.datetime(2026, 11, 30, 9, 5),
             'can_edit': True, 'can_delete': True},
            {'id': 6, 'sender_type': 'student', 'sender_name': 'Ana', 'message_text': 'ok',
             'created_at': dt.datetime(2026, 11, 30, 9, 1), 'edited_at': None, 'can_edit': False, 'can_delete': False}]
    html = render_template('admin_chat_window.html', messages=msgs, student={'first_name': 'Ana', 'last_name': 'Cruz'},
                           applicant_id=7)
    assert html.count('data-msg-edit="5"') == 1 and 'data-msg-delete="5"' in html and 'Edited' in html
    assert 'data-msg-edit="6"' not in html and 'message_actions.js' in html


def test_registrar_sidebar_has_separate_entries_and_no_soa(ctx):
    session.update(user_role='registrar', user_name='Reg One', user_id=11)
    g._sidebar_counts = {}
    html = render_template('admin_chat_window.html', messages=[], student={'first_name': 'A', 'last_name': 'B'}, applicant_id=7)
    for entry in ('Registration Forms', 'Enrollment Check-in', 'Control Numbers', 'Grade Release', 'Export Grade Sheet',
                  'Messages'):
        assert entry in html, entry
    assert 'Statement of Account' not in html


def test_accounting_sidebar_shared_and_active(ctx, app):
    with app.test_request_context('/finance/statements'):
        session.update(user_role='accounting', user_name='Acct', user_id=2)
        from flask import request
        request.url_rule = None
        html = render_template('_accounting_nav.html')
        assert 'Statement of Account' in html and 'Journal Entries' in html
    html = render_template('accounting_base.html')
    assert 'collapseSidebar' in html and "pgpc-acct-sidebar" in html and "_accounting_nav" not in html


def test_manage_sections_bulk_capacity_panel(ctx):
    session.update(user_role='registrar', user_name='Reg One', user_id=11)
    sec = {'id': 4, 'section_name': '1A', 'max_students': 40, 'current_students': 30, 'is_archived': None,
           'is_active': True, 'program_id': 'P1', 'school_year': '2026-2027', 'year_level': '1st Year', 'archive_reason': None}
    html = render_template('admin_manage_sections.html', programs=[{'program_id': 'P1', 'title': 'BSCS'}],
                           sections_by_program_year={'BSCS': {'1st Year': [sec]}}, school_years=['2026-2027'], content={},
                           stats={}, active_page='manage_sections')
    assert 'bc-box' in html and 'data-program="P1"' in html and 'Preview' in html and 'Confirm update' in html
    assert 'raise_to_fit' in html and 'skip' in html


def test_approvals_filter_has_section(ctx):
    html = render_template('checkin/_filters.html', fields=['program', 'section', 'q'],
                           f={'program': '', 'section': '10', 'q': ''},
                           opts={'programs': ['BSCS'], 'sections': [('10', 'BSCS 1A'), ('11', 'BSIT 1A')]})
    assert html.count('BSCS 1A') == 1 and 'value="10" selected' in html and 'No section yet' in html


def test_announcement_detail_and_card(ctx):
    a = {'id': 3, 'title': 'Enrollment opens', 'content': 'Line one\n<b>Line</b> two', 'created_at': dt.datetime(2026, 11, 1),
         'updated_at': dt.datetime(2026, 11, 1), 'image_filename': None, 'category': 'Enrollment', 'is_important': True,
         'excerpt': 'Line one Line two', 'truncated': False}
    html = render_template('announcement_detail.html', a=a, student_logged_in=False)
    assert 'Important' in html and 'Enrollment' in html and '<p>Line one</p>' in html and '<b>' not in html


def test_logout_form_posts_with_csrf(ctx):
    html = render_template('_logout_form.html')
    assert 'method="POST"' in html and 'name="csrf_token"' in html


def test_create_account_shows_password_rule(ctx):
    html = render_template('create_account.html', student_logged_in=False,
                           global_content={'admission_open_new': 'true', 'admission_open_old': 'true',
                                           'enable_account_creation': 'true'})
    assert 'Password must contain at least 8 characters.' in html and 'minlength="8"' in html


def test_registration_print_is_long_bond_paper(ctx):
    # round 3: the official REG. FORM is 8.5 x 13 in (see test_round3.py for the full layout)
    src = open('website/templates/registration/print.html', encoding='utf-8').read()
    assert '@page { size: 8.5in 13in; margin: 0; }' in src
