"""Section 6.1: the complete student journey, through the real pages, for six kinds of student.

account (OTP) -> admission form with uploads -> review -> exam -> Passed -> enrollment form -> section -> registration form -> down
payment -> receipt -> clearance -> check-in -> Enrolled -> edit with the switch ON -> OFF -> drop -> undo -> next semester -> next
school year. Set up directly in the database: program, curriculum and its assignment to the student, sections, class schedule and
the grades of the years before the student existed in the system."""
import io
import re
from decimal import Decimal as D

import pytest

from conftest import _uniq, login_as
from h_helpers import flashes, footprint, make_load, make_program, make_section, make_user, set_setting, uniq, use_term
from test_phase3_regform import world                                                      # noqa: F401
from test_phase9_acceptance import PASSWORD, application_form, student_login

KEEP_TUITION_RATES = False
KINDS = ['garciano', 'non_garciano', 'continuing', 'irregular', 'transferee', 'assistant']
RATE = {'resident': D('300'), 'non_resident': D('500')}
MISC = D('1200')


def said(client, needle):
    msg = flashes(client)
    assert needle in msg, msg
    return msg


class Journey:
    def __init__(self, app, client, dbx, world, kind):
        self.app, self.c, self.db, self.w, self.kind = app, client, dbx, world, kind
        self.old = kind in ('continuing', 'irregular')
        self.n = 0

    def row(self):
        return self.db.one("SELECT * FROM applicants WHERE applicant_id=%s", (self.aid,))

    # -- account and admission ----------------------------------------------------------------
    def account(self):
        email = uniq('journey') + '@example.com'
        with self.c.session_transaction() as s:
            s.clear()
        data = {'email': email, 'password': PASSWORD, 'confirm_password': PASSWORD, 'student_type': 'old' if self.old else 'new'}
        if self.old:
            self.number = data['old_student_id'] = 'P2098%05d' % (self.db.one("SELECT COALESCE(MAX(id),0) n FROM student_users")['n'] + 1)
        self.c.post('/create-student-account', data=data)
        u = self.db.one("SELECT id, otp_code, is_verified FROM student_users WHERE email=%s", (email,))
        assert u and not u['is_verified'], flashes(self.c)
        self.c.post('/verify-otp', data={'otp_code': '000000' if u['otp_code'] != '000000' else '111111', 'email_for_verification': email})
        assert not self.db.one("SELECT is_verified v FROM student_users WHERE id=%s", (u['id'],))['v']
        self.c.post('/verify-otp', data={'otp_code': u['otp_code'], 'email_for_verification': email})
        assert self.db.one("SELECT is_verified v FROM student_users WHERE id=%s", (u['id'],))['v'] == 1
        self.acct, self.uid = {'email': email, 'student_user_id': u['id']}, u['id']

    def apply(self):
        student_login(self.c, self.acct)
        data = application_form(self.w, 'Ñañez' + uniq('j'))
        if self.kind == 'non_garciano':
            data.update(permanent_address_city_municipality='Rosario', permanent_address_province='Batangas')
        if self.kind == 'transferee':
            data.update(tertiary_school='Other College', tertiary_school_address='Lipa', tertiary_course='BSIT', tertiary_year_from='2024', tertiary_year_to='2025')
        if self.old:
            data.update(student_type='old', old_student_id=self.number)
        self.c.post('/submit_application', data=data, content_type='multipart/form-data')
        a = self.db.one("SELECT * FROM applicants WHERE student_user_id=%s", (self.uid,))
        assert a, flashes(self.c)
        self.aid = a['applicant_id']
        assert a['application_status'] == ('Eligible for Enrollment' if self.old else 'Pending') and a['shs_card_filename']
        flashes(self.c)
        self.c.post('/student/documents', data={'doc_key': 'enrollment_good_moral', 'file': (io.BytesIO(b'%PDF-1.4 x'), 'gm.pdf')}, content_type='multipart/form-data')
        assert self.row()['enrollment_good_moral_filename'] == 'gm.pdf'

    def review_and_exam(self):
        if self.old:
            return
        login_as(self.c, 'registrar', name='Reg One')
        for st in ('In Review', 'Approved', 'Scheduled', 'Passed'):
            r = self.c.post('/admin/application/%d/status' % self.aid, data={'status': st, 'exam_date': '2026-06-05', 'exam_time': '08:00', 'testing_room': 'R1'})
            assert r.get_json()['success'], (st, r.get_json())
        assert self.row()['application_status'] == 'Passed'

    # -- enrollment of one term ---------------------------------------------------------------
    def enrollment_form(self, term):
        student_login(self.c, self.acct)
        yl = '2nd Year' if self.old else '1st Year'
        sec = self.w['sections']['2A' if self.old else '1A']
        assert self.c.get('/enrollment-form/%d' % self.aid).status_code == 200
        self.c.post('/submit-enrollment/%d' % self.aid, data={'year_level': yl, 'semester': term['semester'], 'program_choice': self.w['title'],
                                                              'section_id': sec, 'gender': 'Female', 'age': '20', 'mobile_number': '09171234567', 'religion': 'RC'})
        a = self.row()
        assert (a['application_status'], a['enrollment_year_level'], a['section_id']) == ('Enrolling', yl, sec), flashes(self.c)
        assert a['old_student_id'].startswith('P')
        self.number = a['old_student_id']

    def re_enroll(self, term, year, section):
        student_login(self.c, self.acct)
        assert self.c.get('/enrollment-form/%d' % self.aid).status_code == 200
        self.c.post('/submit-re-enrollment/%d' % self.aid, data={'program_choice': self.w['title']})
        a = self.row()
        assert (a['application_status'], a['enrollment_year_level'], a['enrollment_semester'], a['academic_year']) == \
            ('Enrolling', year, term['semester'], term['year_name']), (a['enrollment_year_level'], flashes(self.c))
        assert a['section_id'] == section and a['old_student_id'] == self.number

    def registration_form(self, term):
        login_as(self.c, 'registrar', name='Reg One')
        r = self.c.post('/admin/registration/student/%d/create' % self.aid, data={'term_id': term['id']})
        fid = int(re.search(r'/forms/(\d+)', r.location or '').group(1))
        flashes(self.c)
        if self.kind == 'irregular' and not getattr(self, 'placed', False):
            f = self.db.one("SELECT classification FROM registration_forms WHERE id=%s", (fid,))
            assert f['classification'] == 'Irregular'
            self.c.post('/admin/registration/forms/%d/add' % fid, data={'curriculum_subject_id': self.w['cs']['A 101'], 'section_id': self.w['other_section'], 'acknowledge': '1'})
            ln = self.db.one("SELECT * FROM registration_form_subjects WHERE registration_form_id=%s AND code_key=%s", (fid, self.w['code'] + 'A101'))
            assert ln and ln['section_id'] == self.w['other_section'] and ln['source'] == 'back_subject', flashes(self.c)
            self.placed = True
        self.c.post('/admin/registration/forms/%d/finalize' % fid)
        assert self.db.one("SELECT status FROM registration_forms WHERE id=%s", (fid,))['status'] == 'finalized', flashes(self.c)
        self.fid = fid

    def pay_and_check_in(self, term):
        term_id = term['id']
        units = self.db.one("SELECT total_units u FROM registration_forms WHERE id=%s", (self.fid,))['u']
        self.down = min(D('1000'), RATE['non_resident' if self.kind == 'non_garciano' else 'resident'] * units).quantize(D('1'))    # never more than the tuition
        if self.kind == 'assistant':
            login_as(self.c, 'accounting', name='Acct One')
            self.c.post('/accounting/enrollment-finance/student-assistants', data={'student_id': self.number, 'term_id': term_id, 'remarks': 'Library'})
            assert self.db.one("SELECT 1 x FROM student_assistants WHERE student_user_id=%s AND academic_term_id=%s AND is_active=1", (self.uid, term_id)), flashes(self.c)
        else:
            login_as(self.c, 'registrar', name='Reg One')
            self.c.post('/admin/enrollment-checkin/%d/items/documents/approve' % self.aid, data={'term_id': term_id})
            r = self.c.post('/admin/enrollment/%d/action' % self.aid, json={'action': 'approve', 'term_id': term_id})
            assert r.status_code == 400, 'check-in before the down payment must be refused'
            if self.down < 1000:
                # known rule (see the report): the cashier may not take more than the tuition, and the policy asks for 1,000.
                # Accounting lowers the requirement of this student, as for any exception.
                login_as(self.c, 'accounting', name='Acct One')
                self.c.post('/accounting/enrollment-finance/down-payment-requirements?term_id=%d' % term_id,
                            data={'scope': 'student', 'student': self.number, 'amount': str(self.down), 'reason': 'Small load: tuition below the minimum'})
                flashes(self.c)
            login_as(self.c, 'cashier', name='Cash One')
            page = self.c.get('/cashier/payment/%d' % self.aid).get_data(as_text=True)
            tok = re.search(r'name="submission_token" value="([0-9a-f]{32})"', page).group(1)
            self.orno = _uniq('OR')[:30]
            self.c.post('/cashier/payment/%d' % self.aid, data={'assessment_id': 'down', 'amount': str(self.down), 'payment_date': '2026-06-10', 'payment_method': 'Cash',
                                                                'submission_token': tok, 'receipt_number': self.orno})
            pay = self.db.one("SELECT id FROM payments WHERE receipt_number=%s", (self.orno,))
            assert pay, flashes(self.c)
            receipt = self.c.get('/cashier/print-receipt/%d' % pay['id']).get_data(as_text=True)
            assert 'ÑAÑEZ' in receipt and '{:,.2f}'.format(self.down) in receipt and ('One Thousand  Pesos Only' if self.down == 1000 else 'Nine Hundred') in receipt
            assert ('TUITION FEE' if self.kind == 'non_garciano' else 'MISC FEE') in receipt
            login_as(self.c, 'accounting', name='Acct One')
            self.c.post('/accounting/enrollment-finance/payments/%d/verify' % pay['id'])
        login_as(self.c, 'registrar', name='Reg One')
        self.c.post('/admin/enrollment-checkin/%d/items/documents/approve' % self.aid, data={'term_id': term_id})
        student_login(self.c, self.acct)
        assert self.c.get('/student/clearance').status_code == 200
        login_as(self.c, 'registrar', name='Reg One')
        r = self.c.post('/admin/enrollment/%d/action' % self.aid, json={'action': 'approve', 'term_id': term_id})
        assert r.get_json()['success'], r.get_json()
        assert self.row()['application_status'] == 'Enrolled' and self.row()['old_student_id'] == self.number
        self.check_money(term)

    def check_money(self, term):
        units = self.db.one("SELECT total_units u FROM registration_forms WHERE id=%s", (self.fid,))['u']
        res = 'non_resident' if self.kind == 'non_garciano' else 'resident'
        ea = self.db.one("SELECT * FROM enrollment_assessments WHERE registration_form_id=%s", (self.fid,))
        assert ea['residency'] == res and ea['total_assessment'] == RATE[res] * units + MISC, (self.kind, ea['total_assessment'], units)
        from website.finance import service
        with self.app.app_context():
            sm = service.summary(self.uid, term['id'])
        if self.kind == 'assistant':
            assert self.db.one("SELECT COUNT(*) n FROM sa_fee_waivers WHERE student_user_id=%s", (self.uid,))['n'] >= 1         # misc waived
        else:
            assert sm['payments'] == self.down
        student_login(self.c, self.acct)
        assert self.c.get('/my-registration/%d' % self.fid).status_code == 200 and self.c.get('/my-statement').status_code in (200, 302)

    def grades(self, term):
        """The registrar encodes a passing grade for every subject of the form."""
        login_as(self.c, 'registrar', name='Reg One')
        rows = self.db.q("SELECT code_key FROM registration_form_subjects WHERE registration_form_id=%s", (self.fid,))
        legacy = {(self.w['code'] + k.replace(' ', '')): v for k, v in self.w['legacy'].items()}
        r = self.c.post('/admin/grades/%d/save' % self.uid, json={'grades': [
            {'subject_id': legacy[x['code_key']], 'grade': 1.75, 'percentage': 90, 'remarks': 'Passed', 'academic_year': term['year_name'], 'semester': term['semester']} for x in rows]})
        assert r.get_json()['success'], r.get_json()

    # -- CR-1 and CR-4 in the middle of the journey --------------------------------------------
    def edit_switch_and_undo(self, term):
        before = footprint(self.db, self)
        for on in (True, False):
            set_setting(self.db, 'enrollment_form_editable', '1' if on else '0')
            student_login(self.c, self.acct)
            self.c.post('/enrollment-form/%d/update' % self.aid, data={'facebook_account': 'fb-%s' % on})
            flashes(self.c)
            assert self.row()['inventory_facebook_account'] == 'fb-True'
            assert ('editEnrollmentBtn' in self.c.get('/application-status').get_data(as_text=True)) is on
        assert footprint(self.db, self) == before
        login_as(self.c, 'registrar', name='Reg One')
        r = self.c.post('/admin/enrollment/%d/action' % self.aid, json={'action': 'drop', 'term_id': term['id'], 'reason': 'clicked by mistake'})
        assert r.get_json()['success'] and self.row()['application_status'] == 'Dropped'
        self.c.post('/admin/tools/undo-status', data={'ids': str(self.aid), 'reason': 'wrong student'})
        assert footprint(self.db, self) == before, flashes(self.c)

    def __getitem__(self, k):                                  # footprint() reads it like a student dict
        return {'applicant_id': self.aid, 'student_user_id': self.uid}[k]


def open_term(c, db, year, sem):
    login_as(c, 'admin', name='Admin One')
    if not db.one("SELECT 1 x FROM academic_terms WHERE year_name=%s AND semester=%s", (year, sem)):
        c.post('/admin/academic-term/add', data={'year_name': year, 'semester': sem, 'max_units': '26'})
    t = db.one("SELECT * FROM academic_terms WHERE year_name=%s AND semester=%s", (year, sem))
    flashes(c)
    c.post('/admin/academic-term/toggle/%d' % t['id'], data={'action': 'open'})
    assert db.one("SELECT is_active a FROM academic_terms WHERE id=%s", (t['id'],))['a'] == 1, flashes(c)
    # both portals work in the same term
    assert {r['setting_key']: r['setting_value'] for r in db.q("SELECT * FROM system_settings WHERE setting_key IN ('school_year','current_semester')")} == \
        {'school_year': year, 'current_semester': sem[0]}
    return t


@pytest.fixture()
def school(app, client, dbx, world):
    """Rates, fees and a down-payment rule set by Accounting; a class of A 101 in another program; only this test's students are active."""
    dbx.x("UPDATE applicants SET application_status='Rejected' WHERE application_status IN ('Enrolled','Enrolling','Eligible for Enrollment')")
    t1 = use_term(dbx, '2026-2027', '1st Semester')
    login_as(client, 'accounting', name='Acct One')
    client.post('/accounting/enrollment-finance/policy', data={'mode': 'minimum', 'min_down_payment': '1000', 'require_verification': '1'})
    client.post('/accounting/enrollment-finance/fee-descriptions', data={'name': 'Miscellaneous Fee'})
    flashes(client)
    for ay in ('2026-2027', '2027-2028'):
        for res, rate in RATE.items():
            client.post('/accounting/enrollment-finance/tuition-per-unit/add', data={'residency': res, 'rate_per_unit': str(rate), 'academic_year': ay, 'semester': 'All',
                                                                                     'program_id': world['pid']})
            said(client, 'saved')
        for sem in ('1st Semester', '2nd Semester'):
            for yl in ('1st Year', '2nd Year'):
                client.post('/cashier/batch-assessment', data={'description': 'Miscellaneous Fee', 'amount': str(MISC), 'academic_year': ay, 'semester': sem,
                                                               'course': world['title'], 'year_level': yl, 'scope': 'All'})
                said(client, 'created')
    other = make_program(dbx, uniq('JP'))
    w = dict(world, t1_row=t1, other_section=make_section(dbx, other, '1B'))
    make_load(dbx, make_user(dbx, 'faculty'), world['code'] + 'A101', other['code'] + ' 1B', day='Saturday')
    set_setting(dbx, 'h1_student_edit_extended', '1')
    yield w
    set_setting(dbx, 'h1_student_edit_extended', '0')
    set_setting(dbx, 'enrollment_form_editable', '1')
    dbx.x("DELETE FROM system_settings WHERE setting_key IN ('enrollment_payment_policy','enrollment_approval_min_payment','enrollment_require_payment_verification')")
    dbx.x("UPDATE academic_terms SET is_active=0")
    use_term(dbx, '2026-2027', '1st Semester')


@pytest.mark.parametrize('kind', KINDS)
def test_complete_journey(app, client, dbx, school, kind):
    j = Journey(app, client, dbx, school, kind)
    j.account()
    j.apply()
    j.review_and_exam()
    dbx.x("INSERT INTO student_curricula (student_user_id, curriculum_version_id, assigned_by, assigned_at) VALUES (%s,%s,'Reg One',NOW())", (j.uid, school['version']))
    if j.old:                                                  # the first year, finished before the student used this system
        for code in ('A 101', 'A 102', 'PE 1', 'A 103', 'A 104', 'PE 2'):
            failed = kind == 'irregular' and code == 'A 101'
            if kind == 'irregular' and code == 'A 103':
                continue                                       # needs A 101
            dbx.x("INSERT INTO student_grades (student_user_id, subject_id, grade, remarks, academic_year, semester) VALUES (%s,%s,%s,%s,'2025-2026',%s)",
                  (j.uid, school['legacy'][code], 5 if failed else 2, 'Failed' if failed else 'Passed', '2nd Semester' if code in ('A 103', 'A 104', 'PE 2') else '1st Semester'))
    t1 = school['t1_row']
    j.enrollment_form(t1)
    j.registration_form(t1)
    j.pay_and_check_in(t1)
    j.edit_switch_and_undo(t1)
    t1_money = [footprint(dbx, j)[k] for k in ('payments', 'charges')]
    j.grades(t1)

    t2 = open_term(client, dbx, '2026-2027', '2nd Semester')
    assert j.row()['application_status'] == 'Eligible for Enrollment'
    year, sec = ('2nd Year', '2A') if j.old else ('1st Year', '1A')
    j.re_enroll(t2, year, school['sections'][sec])
    j.registration_form(t2)
    j.pay_and_check_in(t2)
    j.grades(t2)
    now = footprint(dbx, j)
    assert now['payments'][:len(t1_money[0])] == t1_money[0] and now['charges'][:len(t1_money[1])] == t1_money[1]       # the first term's money never changes
    if j.old:
        return                                                 # the test curriculum ends with the 2nd year
    t3 = open_term(client, dbx, '2027-2028', '1st Semester')
    j.re_enroll(t3, '2nd Year', school['sections']['2A'])
    j.registration_form(t3)
    j.pay_and_check_in(t3)
    assert [r['year_level'] for r in footprint(dbx, j)['records']] == ['1st Year', '1st Year', '2nd Year']
