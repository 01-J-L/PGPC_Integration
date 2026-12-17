"""Round 3 (2026-11-30) QA findings, DB-free.

* the official REG. FORM (layout data, fee order and totals, rendered page);
* why a student with a complete checklist could not be enrolled (check-in preflight,
  regform year level, wrong-year home section, continuing students treated as new);
* the enrollment down payment may not exceed the Tuition Fee;
* re-enrollment level decisions (no double progression, no empty year level).
"""
import datetime as dt
from decimal import Decimal as D
from types import SimpleNamespace as NS

import pytest
from flask import render_template, g

from website.registration import official_form as OF
from website.finance import service as FIN
from website.checkin import service as CS
from website.sections.year_rules import check_section_for_student


# ------------------------------------------------------------------ official REG. FORM
# The BSCS 1st year 2nd sem "Resident" sheet supplied by the Registrar
SHEET_FEES = [('Athletic Fee', 100), ('Gender and Development', 100), ('Cultural Fee', 100), ('Student Government Fee', 100),
              ('Student Activities Fee', 200), ('Guidance Fee', 200), ('Internet Fee', 300), ('Library Fee', 300),
              ('Laboratory Fee', 300), ('Insurance', 300), ('Medical Fee', 400), ('Maintenance & Energy Fee', 500),
              ('Registration Fee', 500), ('Developmental Fee', 500), ('Tuition Fee', 7800)]


def test_fee_rows_follow_the_sheet_order_and_total():
    shuffled = [SHEET_FEES[-1]] + list(reversed(SHEET_FEES[:-1]))        # tuition first, rest reversed
    rows, total = OF.fee_rows(shuffled)
    assert rows[-1][0] == 'Tuition Fee' and total == D('11700.00')      # = the sheet's Total Assessment Fees
    amounts = [a for _, a in rows[:-1]]
    assert amounts == sorted(amounts)
    rows, _ = OF.fee_rows(SHEET_FEES)
    assert [d for d, _ in rows] == [d for d, _ in SHEET_FEES]           # the sheet's own order is kept


def test_level_course_and_residency_texts():
    assert OF.level_text(1, 2) == 'First Year-2nd sem' and OF.level_text(3, 1) == 'Third Year-1st sem'
    assert OF.course_name(NS(program_name='Bachelor of Science in Computer Science', title='BSCS')) == \
        'BACHELOR OF SCIENCE IN COMPUTER SCIENCE'
    assert OF.course_name(NS(program_name=None, title='BS Criminology')) == 'BS CRIMINOLOGY'
    assert OF.residency_label('resident') == 'RESIDENT' and OF.residency_label('non_resident') == 'NON-RESIDENT'
    assert OF.HEADER_LINES[1] == 'PADRE GARCIA POLYTECHNIC COLLEGE (PGPC)' and OF.COPIES == ("Student's Copy", "Registrar's Copy")


def _form(status='finalized', control='PGPC-26-0001'):
    lines = [NS(subject_code='GE105', description='Purposive Communication', units=D('3')),
             NS(subject_code='PATHFIT 2', description='PHYSICAL ACTIVITIES TOWARD HEALTH AND FITNESS 2', units=D('2'))]
    return NS(id=12, status=status, lines=lines, total_units=D('5'), finalized_at=dt.datetime(2026, 11, 30),
              created_at=dt.datetime(2026, 11, 29), term=NS(year_name='2026-2027'),
              program=NS(program_name='Bachelor of Science in Computer Science', title='BSCS'), section=NS(name='1A'),
              year_level=1, semester=2, control_number=control, classification='Regular', finalized_by='Reg One')


@pytest.fixture()
def ctx(app):
    with app.test_request_context('/'):
        g._sidebar_counts = {}
        yield app


def _print(form, provisional=False, permit=True, down_payment=None):
    fees, total = OF.fee_rows(SHEET_FEES)
    a = NS(last_name='Dela Cruz', first_name='Juan', middle_name='Santos', old_student_id='P202600123', control_number='P202600123')
    return render_template('registration/print.html', f=form, a=a, years={}, semesters={}, section_label=str,
                           printed_at=dt.datetime(2026, 11, 30, 9), official=OF, fees=fees, fee_total=total,
                           fees_provisional=provisional, copies=OF.COPIES, residency='RESIDENT', with_permit=permit,
                           down_payment=down_payment)


def test_regform_print_matches_the_official_layout(ctx):
    import html as _h
    html = _h.unescape(_print(_form()))
    assert '@page { size: 8.5in 13in; margin: 0; }' in html
    for text in OF.HEADER_LINES + (OF.TITLE, 'RESIDENT', "Student's Copy", "Registrar's Copy", 'Student No.:', 'Name:',
                                   'Course:', 'Year & Section:', 'Date:', 'A.Y:', 'Level:', 'First Year-2nd sem',
                                   'BACHELOR OF SCIENCE IN COMPUTER SCIENCE', 'Assessment Fees', 'Total Assessment', 'Other Assessment Fees:', 'Other Charges',
                                   'Assessed by:', 'Accounting Dept.', 'Verified by:', 'College Dean', 'Enrolled by:',
                                   'College Registrar', "Student's Signature", 'PAYMENT / TEST PERMIT',
                                   "PROCTOR'S INITIAL", 'INITIAL PAYMENT', 'PRELIM', 'MIDTERM', 'FINAL TERM'):
        assert text in html, text
    assert html.count(OF.TITLE) == 2                      # two copies on one sheet
    assert '11,700.00' in html and '7,800.00' in html and 'PGPC-26-0001' in html
    assert 'DELA CRUZ, JUAN SANTOS' in html and 'P202600123' in html
    assert 'Schedule' not in html                         # not a column of the official form
    assert 'DRAFT' not in html and 'provisional' not in html
    assert 'images/regform/pgpc_logo.png' in html and 'images/regform/padre_garcia_seal.png' in html


def test_regform_draft_and_without_permit(ctx):
    html = _print(_form(status='draft', control=None), provisional=True, permit=False)
    assert 'DRAFT' in html and 'provisional' in html and 'PAYMENT / TEST PERMIT' not in html


def test_regform_print_shows_accounting_or_and_down_payment(ctx):
    html = _print(_form(), down_payment={'payment_id': 7, 'amount': D('1000.00'), 'receipt_number': 'OR-12345'})
    assert 'O.R. No.' in html and 'OR-12345' in html
    assert 'Down Payment' in html and '1,000.00' in html
    # Nothing is printed in the signature area when no down payment was taken.
    plain = _print(_form())
    assert 'O.R. No.' not in plain and 'Down Payment' not in plain


# ------------------------------------------------------------------ check-in preflight
def _applicant(**kw):
    base = dict(applicant_id=7, student_user_id=3, application_status='Enrolling', enrollment_year_level='2nd Year',
                enrollment_student_type='New', section_id=None)
    base.update(kw)
    return NS(**base)


def test_preflight_lists_what_would_stop_the_check_in(app, monkeypatch):
    with app.app_context():
        monkeypatch.setattr(CS, '_home_section_error', lambda form: None)
        monkeypatch.setattr(CS, '_unscheduled_subjects', lambda form: [])
        term = NS(year_name='2026-2027')
        assert CS.checkin_blockers(_applicant(), term, NS(status='finalized', section_id=None)) == []
        out = CS.checkin_blockers(_applicant(application_status='Eligible for Enrollment'), term, None)
        assert any('only students who are Enrolling' in m for m in out)
        out = CS.checkin_blockers(_applicant(enrollment_year_level=None), term, None)
        assert out == ["The student's year level is not set"]
        out = CS.checkin_blockers(_applicant(), NS(year_name='SY 2026'), None)
        assert any('2026-2027' in m and 'control number' in m for m in out)
        monkeypatch.setattr(CS, '_home_section_error', lambda form: 'A 2nd Year student cannot be placed in BSCS 1A.')
        out = CS.checkin_blockers(_applicant(), term, NS(status='finalized', section_id=5))
        assert out and out[0].startswith('Home section on the registration form') and 'Reopen the form' in out[0]
        # a subject of the finalized form without a PUBLISHED class schedule stops the check-in
        monkeypatch.setattr(CS, '_home_section_error', lambda form: None)
        monkeypatch.setattr(CS, '_unscheduled_subjects', lambda form: ['CS 101', 'GE 105'])
        out = CS.checkin_blockers(_applicant(), term, NS(status='finalized', section_id=5))
        assert out == [m for m in out if 'No published class schedule yet for CS 101, GE 105' in m] and len(out) == 1


def test_regform_year_level_decides_not_the_stale_application():
    # the application still says 1st Year; the finalized form (and the section 2A) say 2nd Year
    sec_2a = {'section_name': '2A', 'year_level': '2nd Year', 'program_id': 'cs', 'is_active': True}
    assert check_section_for_student(sec_2a, '1st Year', 'cs')                 # what check-in used to compare
    assert check_section_for_student(sec_2a, 2, 'cs') is None                   # form.year_level (now used)
    sec_1a = {'section_name': '1A', 'year_level': '1st Year', 'program_id': 'cs', 'is_active': True}
    assert 'cannot be placed' in check_section_for_student(sec_1a, 2, 'cs')    # last term's section is refused


def test_continuing_student_is_existing(app, monkeypatch):
    with app.app_context():
        monkeypatch.setattr(CS, '_checked_in_before', lambda suid, term_id=None: True)
        assert CS.student_kind(_applicant(enrollment_student_type='New'), 9) == 'existing'
        monkeypatch.setattr(CS, '_checked_in_before', lambda suid, term_id=None: False)
        assert CS.student_kind(_applicant(enrollment_student_type='New'), 9) == 'new'
        assert CS.student_kind(_applicant(enrollment_student_type='Existing'), 9) == 'existing'


# ------------------------------------------------------------------ down payment <= tuition
def test_down_payment_cannot_exceed_tuition():
    assert FIN.check_down_payment_amount('3000', D('7800'), 'fee rules') == D('3000.00')
    assert FIN.check_down_payment_amount('7800', D('7800'), 'fee rules') == D('7800.00')
    with pytest.raises(FIN.FinanceError) as e:
        FIN.check_down_payment_amount('7800.01', D('7800'), 'fee rules')
    assert 'exceeds the Tuition Fee of ₱7,800.00' in str(e.value)
    with pytest.raises(FIN.FinanceError) as e:
        FIN.check_down_payment_amount('5000', D('4000'), 'assessment')
    assert 'unpaid Tuition Fee' in str(e.value)
    # 2026-12 (master prompt phase 5, rule 6): no Tuition Fee set up yet -> the down payment
    # is accepted and kept as an unapplied advance payment ("Tuition Fee Not Yet Set")
    assert FIN.check_down_payment_amount('1000', None) == D('1000.00')
    with pytest.raises(FIN.FinanceError):
        FIN.check_down_payment_amount('0', D('7800'))


def test_fee_rules_for_picks_the_students_tuition(monkeypatch):
    rows = [{'id': 1, 'description': 'Tuition Fee', 'amount': 7800, 'semester': '2nd Semester', 'course': 'BSCS',
             'year_level': '1st Year', 'scope': 'garciano'},
            {'id': 2, 'description': 'Tuition Fee', 'amount': 10400, 'semester': '2nd Semester', 'course': 'BSCS',
             'year_level': '1st Year', 'scope': 'non_garciano'},
            {'id': 3, 'description': 'Tuition Fee', 'amount': 9000, 'semester': '2nd Semester', 'course': 'BSCS',
             'year_level': '2nd Year', 'scope': 'all'},
            {'id': 4, 'description': 'Athletic Fee', 'amount': 100, 'semester': None, 'course': 'All', 'year_level': None,
             'scope': 'all'}]
    monkeypatch.setattr(FIN, '_q', lambda sql, **p: NS(mappings=lambda: rows))
    resident = FIN.fee_rules_for('2nd Semester', 'BSCS', '1st Year', True)
    assert [r['id'] for r in resident] == [1, 4]
    non_resident = FIN.fee_rules_for('2nd Semester', 'BSCS', '1st Year', False)
    assert [r['id'] for r in non_resident] == [2, 4]
    assert sum(r['amount'] for r in resident if FIN.is_tuition(r['description'])) == 7800


# ------------------------------------------------------------------ re-enrollment level
def _app(**kw):
    base = {'application_status': 'Eligible for Enrollment', 'academic_year': '2025-2026', 'enrollment_semester': '2nd Semester',
            'enrollment_year_level': '1st Year', 'program_choice': 'BSCS'}
    base.update(kw)
    return base


TERM1 = {'year_name': '2026-2027', 'semester': '1st Semester'}
TERM2 = {'year_name': '2026-2027', 'semester': '2nd Semester'}


def test_re_enrollment_progresses_once(app):
    from website.auth import _re_enrollment_plan as plan
    assert plan(_app(), TERM1, 'BSCS') == ('BSCS', '2nd Year', 'progress')
    # the student submits again for the same term: no second progression
    saved = _app(application_status='Enrolling', academic_year='2026-2027', enrollment_semester='1st Semester',
                 enrollment_year_level='2nd Year')
    assert plan(saved, TERM1, 'BSCS') == ('BSCS', '2nd Year', 'keep')


def test_re_enrollment_never_saves_an_empty_level_or_program(app):
    from website.auth import _re_enrollment_plan as plan
    assert plan(_app(enrollment_semester=None), TERM2, 'BSCS') == ('BSCS', '1st Year', 'progress')
    # a disabled program field is not submitted: the student is NOT shifted to "no program"
    assert plan(_app(), TERM1, None) == ('BSCS', '2nd Year', 'progress')
    assert plan(_app(), TERM1, 'BSIT') == ('BSIT', '1st Year', 'shift')
    assert plan(_app(), TERM2, 'BSIT')[2] == 'progress'                          # no shifting in a 2nd semester
