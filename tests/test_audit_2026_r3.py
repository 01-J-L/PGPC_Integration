"""2026-11-30 round 3: MySQL integration tests for the enrollment QA findings.

    DB_NAME=pgpc_test python -m pytest tests/test_audit_2026_r3.py -q
"""
from decimal import Decimal

from conftest import login_as, login_student
from test_phase3_regform import world, student_in, create, flashes                 # noqa: F401  (fixtures)
from test_phase4_finance import fees, finalized, run, A, reset_policy             # noqa: F401  (fixtures)
from test_phase5_checkin import approve, ready_student, state, check_in_json, app_row, ACCT
from test_down_payments import pay_down, dp_row


def test_r3_stale_application_year_no_longer_blocks_a_ready_student(app, client, dbx, world, fees):
    """The checklist was complete, but the application's year level was changed after the
    form was made: the check-in compared the regform's home section with the stale level
    and refused. Now the finalized form decides and the application is synced."""
    s = ready_student(app, client, dbx, world)
    dbx.x("UPDATE applicants SET enrollment_year_level='2nd Year' WHERE applicant_id=%s", (s['applicant_id'],))
    assert state(app, s, world)['ready']
    body = check_in_json(client, s, world).get_json()
    assert body['success'], body
    row = dbx.one("SELECT application_status, enrollment_year_level FROM applicants WHERE applicant_id=%s", (s['applicant_id'],))
    assert row['application_status'] == 'Enrolled' and row['enrollment_year_level'] == '1st Year'


def test_r3_wrong_year_home_section_is_shown_before_the_click(app, client, dbx, world, fees):
    """A home section of another year is listed as a blocker (and refused at finalize),
    instead of a "Ready" checklist whose button then failed."""
    s = ready_student(app, client, dbx, world)
    dbx.x("UPDATE registration_forms SET section_id=%s WHERE applicant_id=%s", (world['sections']['2A'], s['applicant_id']))
    st = state(app, s, world)
    assert not st['ready'] and any(b.startswith('Home section on the registration form') for b in st['blockers'])
    login_as(client, 'registrar', name='Reg One')
    page = client.get('/admin/enrollment-review/%d?term_id=%d' % (s['applicant_id'], world['t1'])).get_data(as_text=True)
    assert 'checkin-disabled-reason' in page and 'Home section on the registration form' in page


def test_r3_continuing_student_does_not_get_last_terms_section(app, client, dbx, world, fees):
    s = student_in(dbx, world, year_level='2nd Year', section='1A')     # still carries last year's 1A
    login_as(client, 'registrar', name='Reg One')
    fid = create(client, s, world['t1'])
    assert dbx.one("SELECT section_id FROM registration_forms WHERE id=%s", (fid,))['section_id'] is None


def test_r3_down_payment_is_capped_at_the_tuition_fee(app, client, dbx, world, fees):
    s = student_in(dbx, world, section='1A')
    pay_down(client, s, '3000.51')                                       # Tuition test = 3,000.50
    assert dp_row(dbx, s) is None
    pay_down(client, s, '3000.50')
    assert dp_row(dbx, s)['amount'] == Decimal('3000.50')


def test_r3_regform_prints_the_official_format(app, client, dbx, world, fees):
    s = finalized(client, dbx, world)
    login_as(client, 'registrar', name='Reg One')
    fid = dbx.one("SELECT id FROM registration_forms WHERE applicant_id=%s", (s['applicant_id'],))['id']
    html = client.get('/admin/registration/forms/%d/print' % fid).get_data(as_text=True)
    for text in ('CERTIFICATE OF REGISTRATION', 'Student&#39;s Copy', 'Registrar&#39;s Copy', 'Assessment Fees',
                 'Total Assessment', 'Other Charges', 'PAYMENT / TEST PERMIT', 'size: 8.5in 13in'):
        assert text in html, text
    assert 'Tuition test' in html and '4,200.75' in html                 # the assessed fees and their total
