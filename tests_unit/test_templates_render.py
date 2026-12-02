"""Render the new / changed pages with sample data (no database)."""
import datetime as dt
from decimal import Decimal as D
from types import SimpleNamespace as NS

import pytest
from flask import render_template, session

from website.finance import statement as st


@pytest.fixture()
def ctx(app):
    with app.test_request_context('/'):
        session.update(user_role='accounting', user_name='Acct One', user_id=1)
        yield app


def T():
    e = st.build_entries(
        [{'id': 1, 'total_amount': D('5000'), 'created_at': dt.datetime(2026, 6, 1, 8), 'description': 'Tuition'}],
        [{'id': 9, 'amount_paid': D('1000'), 'payment_date': dt.date(2026, 6, 2), 'payment_method': 'Cash',
          'category_method': 'Cash', 'is_reversed': False, 'is_reversal': False, 'verification': 'verified',
          'receipt_number': 'OR-1', 'remark': None, 'cashier_username': 'c'}])
    return st.summarize(e)


STUDENT = {'applicant_id': 7, 'student_user_id': 3, 'first_name': 'Ana', 'last_name': 'Cruz', 'middle_name': None,
           'old_student_id': 'P2026001', 'control_number': 'A1', 'program_choice': 'BS Computer Science',
           'enrollment_year_level': '3rd Year', 'enrollment_semester': '1st Semester', 'academic_year': '2026-2027',
           'application_status': 'Enrolled', 'display_id': 'P2026001'}


def test_single_statement(ctx):
    html = render_template('admin_view_statement.html', student=STUDENT, t=T(), date_from=None, date_to=None,
                           total_balance=D('4000'), print_mode=False, today_date='June 2, 2026')
    assert 'PADRE GARCIA POLYTECHNIC COLLEGE' in html and '₱4,000.00' in html and 'Verified' in html and 'OR-1' in html


def test_statement_list_and_print(ctx):
    opts = {'school_years': ['2026-2027'], 'programs': ['BS Computer Science'], 'semesters': ['1st Semester'],
            'year_levels': ['1st Year'], 'statuses': st.PAYMENT_STATUSES}
    rows = [(STUDENT, T())]
    f = {k: '' for k in ('date_from', 'date_to', 'academic_year', 'semester', 'course', 'year_level', 'payment_status', 'q')}
    html = render_template('finance/statements.html', rows=rows, totals=st.grand_totals(rows), f=f, opts=opts,
                           base_template='accounting_base.html', active_page='statements')
    for label in ('Date From', 'Date To', 'Academic Year', 'Semester', 'Course / Program', 'Year Level', 'Payment Status', 'Export CSV'):
        assert label in html
    assert 'aria-current="page"' in html                       # active sidebar link
    html = render_template('finance/statements_print.html', rows=rows, totals=st.grand_totals(rows), f=f)
    assert 'PADRE GARCIA POLYTECHNIC COLLEGE' in html and 'PGPC-' not in html


def test_masterlist(ctx):
    section = {'id': 1, 'section_name': '3A', 'year_level': '3rd Year', 'program_id': 'bscs', 'program_code': 'BSCS',
               'program_title': 'BS Computer Science', 'max_students': 40, 'semester': 1, 'school_year': '2026-2027'}
    students = [{'old_student_id': 'P1', 'last_name': 'Cruz', 'first_name': 'Ana', 'middle_name': 'Lopez', 'sex': 'Female',
                 'enrollment_student_type': 'Existing', 'enrollment_control_number': 'PGPC-26-0001', 'application_status': 'Enrolled'}]
    html = render_template('section_masterlist_print.html', section=section, students=students, academic_year='2026-2027',
                           semester='1st Semester', statuses=['Enrolled'], printed_at=dt.datetime(2026, 6, 2, 9))
    assert 'PADRE GARCIA POLYTECHNIC COLLEGE' in html and 'BSCS 3A' in html and '3rd Year' in html
    assert 'CRUZ, Ana L.' in html and 'size: A4' in html


def test_receipt_print_and_designer(ctx):
    layout = {k: {'top_pos': '1%', 'left_pos': '1%', 'font_size': '12px'} for k in
              ('dragDate', 'dragName', 'dragDesc', 'dragAmount', 'dragTotal', 'dragWords', 'dragOfficer', 'dragOR')}
    payment = {'payment_date': dt.date(2026, 6, 2), 'last_name': 'Cruz', 'first_name': 'Ana', 'fee_description': 'Tuition',
               'remark': None, 'amount_paid': D('1500'), 'cashier_username': 'cashier1', 'student_id': 7,
               'receipt_number': 'OR-000777', 'student_number': 'P202601434'}
    rs = {'bg_file': None, 'print_background': False, 'show_header': True}
    html = render_template('print_receipt_movable.html', payment=payment, layout=layout, bg_file=None, receipt_settings=rs)
    # round 2 (5.2): no logo / institutional header, transaction data kept
    assert 'PADRE GARCIA POLYTECHNIC COLLEGE' not in html.split('<body>')[1] and 'College logo' not in html
    # 2026-12-C (CR-5): one date format on receipts, MM/DD/YYYY
    for kept in ('OR-000777', 'CRUZ, ANA', 'P202601434', '1,500.00', '06/02/2026', 'cashier1', 'Tuition'):
        assert kept in html, kept
    html = render_template('receipt_layout_tool.html', layout=layout, bg_file='receipt_bg_x.png', receipt_settings=rs, payment=None)
    assert 'Receipt template image' in html and 'Remove' in html and 'FileReader' in html
    assert 'id="dragOR"' in html and 'id="dragHeader"' not in html and 'show_header' not in html


def test_payments_table_shows_revision(ctx):
    rows = [{'id': 1, 'payment_date': dt.date(2026, 6, 1), 'receipt_number': 'OR1', 'payment_method': 'Cash', 'remark': None,
             'dp_status': None, 'is_reversal': False, 'is_reversed': True, 'amount_paid': D('1000'), 'cashier_username': 'c',
             'category_method': 'Cash', 'verification': None, 'reversal_reason': 'Revision: typo', 'reversed_by': 'c',
             'revised_to': D('800'), 'revised_by_payment': 3, 'revision_of': None},
            {'id': 3, 'payment_date': dt.date(2026, 6, 1), 'receipt_number': None, 'payment_method': 'Cash', 'remark': 'Revision of #1',
             'dp_status': None, 'is_reversal': False, 'is_reversed': False, 'amount_paid': D('800'), 'cashier_username': 'c',
             'category_method': 'Cash', 'verification': None, 'revised_to': None, 'revision_of': 1,
             'revision_previous_amount': D('1000'), 'revision_reason': 'typo', 'revision_user': 'c', 'revision_at': dt.datetime(2026, 6, 1)}]
    html = render_template('finance/_payments_table.html', payment_history=rows, user_role='accounting', user_name='a',
                           student={'applicant_id': 7}, submission_token='a' * 32)
    assert 'Revised' in html and 'Corrected to ₱800.00' in html and 'Revision of #1' in html and 'Revise' in html


def test_balance_table_without_assessment(ctx):
    s = {'assessment': None, 'total_assessment': D('0'), 'previous_balance': D('0'), 'discounts': D('0'),
         'payments': D('1500'), 'remaining': D('1500'), 'held_down_payments': D('0'), 'provisional_charges': D('3000'),
         'latest_payment': None}
    html = render_template('finance/_balance_table.html', term_summary=s)
    assert 'Assessment Not Yet Generated' in html and 'provisional' in html


def _req(id, label, kind='manual', active=True, code='x'):
    return NS(id=id, label=label, kind=kind, is_active=active, is_required=True, code=code, description='', applies_to='all',
              sort_order=10, roles=['registrar'], updated_by='Adm', approver_roles='registrar')


def test_checklist_settings_edit_delete_archive(ctx):
    a, b, c = _req(1, 'Custom unused', code='c1'), _req(2, 'Custom used', code='c2'), _req(3, 'Archived', active=False, code='c3')
    rows = {1: {'used': 0, 'can_delete': True}, 2: {'used': 4, 'can_delete': False}, 3: {'used': 1, 'can_delete': False}}
    html = render_template('checkin/requirements.html', reqs=[a, b, c], rows=rows, roles=('admin', 'registrar'),
                           kinds={'manual': 'Approved by an office'}, applies={'all': 'All students'})
    assert html.count('form="del-') == 1 and html.count('form="arc-') == 1 and html.count('form="res-') == 1
    assert 'form="del-1"' in html and 'form="arc-2"' in html and 'form="res-3"' in html
    assert 'Used by 4 student approval(s)' in html and 'Save changes' in html and 'cannot be undone' in html


def test_queue_and_approvals_filters(ctx):
    from website.checkin import filters as F
    opts = F.options([])
    f = F.read_filters({})
    page = F.paginate([], 1, 100)
    html = render_template('checkin/queue.html', rows=[], page=page, term=NS(id=1, year_name='2026-2027', semester='1st Semester'),
                           f=f, state='', q='', opts=opts, active_page='checkin_queue')
    for label in ('Course / Program', 'Year Level', 'Academic Year', 'Semester', 'Enrollment Status', 'Checklist Status', 'Search Student'):
        assert label in html
    html = render_template('checkin/approvals.html', rows=[], page=page, f=f, opts=opts, term=NS(id=1, year_name='2026', semester='1st'),
                           show='pending', q='', lines=[NS(label='Docs', is_required=True)], role='accounting',
                           base_template='accounting_base.html', active_page='checklist_approvals')
    for label in ('Approval Status', 'Student Type', 'Search Student', 'Course / Program'):
        assert label in html


def test_backup_page_and_result(ctx):
    html = render_template('admin_backup_restore.html', stats=None, active_page='backup_restore')
    assert 'Option 1' in html and 'Option 2' in html and 'RESTORE' in html and 'admin_password' in html
    html = render_template('admin_restore_result.html', ok=False, message='Restore failed: x', steps=['a', 'b'])
    assert 'Restore not completed' in html and '<li>b</li>' in html


def test_student_documents_page(ctx):
    from website import documents
    items = documents.checklist({'shs_card_filename': 'c.pdf'}, True)
    html = render_template('student_documents.html', application={'application_status': 'Enrolling'}, items=items,
                           existing=True, can_upload=True, student_logged_in=True)
    assert 'Optional' in html and 'Required</span>' not in html and 'Replace' in html


def test_homepage_programs_grid_css():
    import os
    src = open(os.path.join(os.path.dirname(__file__), '..', 'website', 'templates', 'index.html'), encoding='utf-8').read()
    # round 3: a carousel on every screen - 4 cards per view on desktops, 1 on phones
    assert 'calc((100% - 72px) / 4)' in src and 'flex: 0 0 85%' in src and 'class="programs-grid"' in src
    assert 'scroll-snap-type: x mandatory' in src and 'carousel-btn next' in src and 'program-dots' in src
