"""Round 2 (2026-11) rules, DB-free: messages, bulk capacity, passwords, the student
enrollment-payment view, SOA ids, section filter, announcements, grade status,
subject identity, sidebar counters (run on SQLite), migration 0013 planning."""
import datetime as dt
import sqlite3
from decimal import Decimal as D

import pytest

from website import messaging as M
from website.sections import capacity as C
from website.passwords import password_error, RULE_TEXT
from website.finance import student_view as SV
from website.finance.statement import display_ids
from website.checkin import filters as F
from website import announcements as ANN
from website.grades import visibility as V
from website.grades import subject_identity as SI


NOW = dt.datetime(2026, 11, 30, 10, 0, 0)
STUDENT = {'kind': 'student', 'id': 3, 'role': 'student', 'name': 'ana@x', 'is_admin': False}
OTHER_STUDENT = {'kind': 'student', 'id': 4, 'role': 'student', 'name': 'ben@x', 'is_admin': False}
REGISTRAR = {'kind': 'staff', 'id': 11, 'role': 'registrar', 'name': 'Reg One', 'is_admin': False}
REGISTRAR2 = {'kind': 'staff', 'id': 12, 'role': 'registrar', 'name': 'Reg Two', 'is_admin': False}
ADMIN = {'kind': 'staff', 'id': 1, 'role': 'admin', 'name': 'Admin', 'is_admin': True}


def msg(**kw):
    base = {'id': 1, 'sender_type': 'student', 'sender_user_id': 3, 'sender_name': 'Ana Cruz', 'admin_role': 'registrar',
            'message_text': 'hello', 'created_at': NOW - dt.timedelta(minutes=5), 'deleted_at': None}
    base.update(kw)
    return base


# ---------------------------------------------------------------- 3.1 / 3.2 messages
def test_owner_can_edit_within_15_minutes():
    assert M.edit_decision(msg(), STUDENT, NOW, 3) == (True, None)
    assert M.edit_decision(msg(created_at=NOW - dt.timedelta(minutes=15)), STUDENT, NOW, 3)[0]


def test_edit_refused_after_15_minutes_even_for_admin():
    old = msg(created_at=NOW - dt.timedelta(minutes=15, seconds=1))
    assert M.edit_decision(old, STUDENT, NOW, 3) == (False, "Messages can only be edited within 15 minutes after sending.")
    assert not M.edit_decision(old, ADMIN, NOW, 3)[0]


def test_only_owner_or_admin():
    assert not M.edit_decision(msg(), OTHER_STUDENT, NOW, 3)[0]
    assert not M.edit_decision(msg(), REGISTRAR, NOW, 3)[0]           # office cannot edit the student's text
    assert M.edit_decision(msg(), ADMIN, NOW, 3)[0]
    office = msg(sender_type='admin', sender_user_id=11, sender_name='Reg One')
    assert M.edit_decision(office, REGISTRAR, NOW, 3)[0]
    assert not M.edit_decision(office, REGISTRAR2, NOW, 3)[0]
    assert not M.edit_decision(office, STUDENT, NOW, 3)[0]
    assert M.delete_decision(office, REGISTRAR, 3)[0] and not M.delete_decision(office, REGISTRAR2, 3)[0]
    assert M.delete_decision(office, ADMIN, 3)[0]


def test_legacy_rows_without_sender_id():
    legacy_student = msg(sender_user_id=None)
    assert M.is_owner(legacy_student, STUDENT, applicant_student_user_id=3)
    assert not M.is_owner(legacy_student, OTHER_STUDENT, applicant_student_user_id=3)
    legacy_office = msg(sender_type='admin', sender_user_id=None, sender_name='Reg One')
    assert M.is_owner(legacy_office, REGISTRAR) and not M.is_owner(legacy_office, REGISTRAR2)


def test_deleted_message_cannot_be_edited_or_deleted_again():
    gone = msg(deleted_at=NOW)
    assert not M.edit_decision(gone, STUDENT, NOW, 3)[0]
    assert not M.delete_decision(gone, STUDENT, 3)[0]


def test_message_text_validation():
    assert M.clean_text('  hi  ') == ('hi', None)
    assert M.clean_text('   ')[1] and M.clean_text(None)[1]
    assert M.clean_text('x' * 5001)[1]


class FakeCursor:
    """Enough of a dictionary cursor for messaging.edit_message / delete_message."""
    def __init__(self, row, columns=3):
        self.row, self.columns, self.sql = row, columns, []
        self._next = None

    def execute(self, sql, params=None):
        self.sql.append((sql, params))
        if 'information_schema' in sql:
            self._next = {'n': self.columns}
        elif 'FOR UPDATE' in sql:
            self._next = dict(self.row, db_now=NOW, applicant_student_user_id=3, applicant_id=7) if self.row else None
        else:
            self._next = None

    def fetchone(self):
        return self._next

    def close(self):
        pass


class FakeConn:
    def __init__(self, cur):
        self.cur, self.commits, self.rollbacks = cur, 0, 0

    def cursor(self, dictionary=False):
        return self.cur

    def commit(self):
        self.commits += 1

    def rollback(self):
        self.rollbacks += 1


@pytest.fixture(autouse=True)
def _reset_column_caches():
    M._columns_ok = None
    ANN._columns_ok = None
    yield
    M._columns_ok = None
    ANN._columns_ok = None


def test_edit_writes_history_then_updates():
    cur = FakeCursor(msg())
    ok, text, status = M.edit_message(FakeConn(cur), 1, 'hello again', STUDENT)
    assert (ok, status) == (True, 200)
    statements = [s for s, _ in cur.sql]
    audit = next(i for i, s in enumerate(statements) if 'enrollment_audit_log' in s)
    update = next(i for i, s in enumerate(statements) if s.startswith('UPDATE application_messages SET message_text'))
    assert audit < update
    details = cur.sql[audit][1][3]
    assert '"before": "hello"' in details and '"after": "hello again"' in details


def test_edit_late_is_refused_without_update():
    cur = FakeCursor(msg(created_at=NOW - dt.timedelta(minutes=30)))
    conn = FakeConn(cur)
    ok, _, status = M.edit_message(conn, 1, 'changed', STUDENT)
    assert (ok, status) == (False, 403) and conn.rollbacks
    assert not any(s.startswith('UPDATE') for s, _ in cur.sql)


def test_delete_is_soft_and_audited():
    cur = FakeCursor(msg())
    ok, _, status = M.delete_message(FakeConn(cur), 1, STUDENT)
    assert ok and status == 200
    statements = ' '.join(s for s, _ in cur.sql)
    assert 'SET deleted_at = NOW()' in statements
    assert any(p and p[0] == 'message_delete' for _, p in cur.sql)
    assert 'DELETE FROM' not in statements


def test_other_students_thread_is_not_found():
    cur = FakeCursor(msg())
    ok, _, status = M.delete_message(FakeConn(cur), 1, OTHER_STUDENT)
    assert (ok, status) == (False, 404)


def test_before_migration_edit_is_unavailable_and_filter_is_empty():
    cur = FakeCursor(msg(), columns=0)
    assert M.edit_message(FakeConn(cur), 1, 'x', STUDENT)[2] == 503
    M._columns_ok = None
    assert M.live_filter(FakeCursor(None, columns=0)) == ''
    M._columns_ok = None
    assert M.live_filter(FakeCursor(None, columns=3), 'm') == ' AND m.deleted_at IS NULL'


# ---------------------------------------------------------------- 4.1 bulk capacity
@pytest.mark.parametrize('raw', ['0', '-5', '2.5', 'abc', '', None, '501', True])
def test_capacity_must_be_positive_whole_number(raw):
    with pytest.raises(C.CapacityError):
        C.parse_capacity(raw)


def test_capacity_parse_ok():
    assert C.parse_capacity(' 45 ') == 45 and C.parse_capacity(1) == 1
    assert C.parse_ids(['3', 2, 3]) == [2, 3]
    with pytest.raises(C.CapacityError):
        C.parse_ids([])


ROWS = [{'id': 1, 'label': 'BSCS 1A', 'max_students': 40, 'assigned': 30},
        {'id': 2, 'label': 'BSCS 1B', 'max_students': 40, 'assigned': 48},
        {'id': 3, 'label': 'BSCS 1C', 'max_students': 45, 'assigned': 0}]


def test_plan_blocks_on_sections_above_new_capacity():
    p = C.plan(ROWS, 45)
    assert p['blocked'] and p['conflicts'] == 1 and p['changes'] == 0
    assert [i['action'] for i in p['items']] == ['update', 'conflict', 'unchanged']
    assert p['items'][0]['old'] == 40 and p['items'][0]['new'] == 45


def test_plan_resolutions():
    skip = C.plan(ROWS, 45, 'skip')
    assert not skip['blocked'] and skip['changes'] == 1 and skip['items'][1]['new'] == 40
    fit = C.plan(ROWS, 45, 'raise_to_fit')
    assert fit['changes'] == 2 and fit['items'][1]['new'] == 48       # never below the 48 students held
    with pytest.raises(C.CapacityError):
        C.plan(ROWS, 45, 'force')


class CapCursor:
    def __init__(self, rows):
        self.rows, self.sql, self.rowcount = rows, [], 1

    def execute(self, sql, params=None):
        self.sql.append((sql, params))

    def fetchall(self):
        return [dict(r, section_name=r['label'].split()[1], program_code='BSCS', school_year='2026-2027', semester=1)
                for r in self.rows]

    def close(self):
        pass


def test_apply_updates_in_one_transaction_and_audits():
    cur = CapCursor([{k: v for k, v in r.items()} for r in ROWS])
    conn = FakeConn(cur)
    res = C.apply(conn, [1, 2, 3], 45, 'skip', 'Reg One', 'registrar')
    assert res['updated'] == 1 and conn.commits == 1
    updates = [p for s, p in cur.sql if s.startswith('UPDATE sections')]
    assert updates == [(45, 1, 40)]
    audit = [p for s, p in cur.sql if 'section_capacity_bulk' in s][0]
    assert '"old": 40' in audit[0] and '"new": 45' in audit[0] and audit[1] == 'Reg One'
    assert 'FOR UPDATE' in cur.sql[0][0]


def test_apply_without_resolution_changes_nothing():
    cur = CapCursor([dict(r) for r in ROWS])
    conn = FakeConn(cur)
    res = C.apply(conn, [1, 2, 3], 45, None, 'Reg One', 'registrar')
    assert res['blocked'] and res['updated'] == 0 and conn.commits == 0
    assert not any(s.startswith('UPDATE') for s, _ in cur.sql)


# ---------------------------------------------------------------- 7.1 passwords
def test_password_rule():
    assert RULE_TEXT == 'Password must contain at least 8 characters.'
    assert password_error('1234567') == RULE_TEXT and password_error(None) == RULE_TEXT
    assert password_error('Kxv81234') is None
    # security review 2026-12-18 (L-7): digit-only passwords are refused
    assert password_error('12345678') is not None
    assert password_error(' ' * 8)


# ---------------------------------------------------------------- 6 enrollment payment
def summary(**kw):
    s = {'assessment': None, 'total_assessment': D('0'), 'previous_balance': D('0'), 'discounts': D('0'),
         'payments': D('0'), 'remaining': D('0'), 'payment_status': 'Assessment Not Yet Generated',
         'verification_status': None, 'provisional_charges': D('0'), 'assessment_generated': False}
    s.update(kw)
    return s


def test_enrolling_view_has_no_tuition_data():
    s = summary(payments=D('3000'), verification_status='For Verification', total_assessment=D('20000'),
                remaining=D('17000'))
    req = {'mode': 'minimum', 'ok': True, 'required': D('3000'), 'still_to_pay': D('0'), 'message': 'Down payment complete.'}
    v = SV.enrolling_view(s, req, [], '2026-2027 1st Semester')
    assert set(v) == set(SV.ENROLLING_KEYS)
    assert 'total_assessment' not in v and 'lines' not in v and v['remaining'] == D('0')
    assert D('17000') not in v.values() and D('20000') not in v.values()
    assert v['required_label'] == '₱3,000.00' and v['amount_paid'] == D('3000.00')
    assert v['verification_status'] == 'For Verification'


def test_enrolling_view_before_any_payment():
    req = {'mode': 'minimum', 'ok': False, 'required': D('3000'), 'still_to_pay': D('3000'), 'message': 'Pay at least…'}
    v = SV.enrolling_view(summary(), req, [])
    assert v['verification_status'] == 'No payment yet' and v['remaining'] == D('3000') and not v['met']


def test_enrolled_view_less_enrollment_payment_20000_minus_3000():
    # summary() already counts the applied down payment among the payments
    s = summary(total_assessment=D('20000'), payments=D('3000'), remaining=D('17000'), payment_status='Partially Paid',
                assessment_generated=True)
    v = SV.enrolled_view(s, {'amount': D('3000'), 'status': 'applied'}, [])
    lines = {l['label']: l['amount'] for l in v['lines']}
    assert lines['Total Assessment'] == D('20000') and lines['Less: Enrollment Down Payment'] == D('3000')
    assert 'Less: Other Payments' not in lines                       # no double counting
    assert v['remaining'] == D('17000')
    assert v['total_assessment'] - v['enrollment_payment'] - v['other_payments'] - v['discounts'] == v['remaining']


def test_enrolled_view_other_payments_and_reversed_down_payment():
    s = summary(total_assessment=D('20000'), payments=D('8000'), remaining=D('12000'))
    v = SV.enrolled_view(s, {'amount': D('3000')}, [])
    assert v['enrollment_payment'] == D('3000') and v['other_payments'] == D('5000')
    v = SV.enrolled_view(summary(total_assessment=D('20000'), payments=D('0'), remaining=D('20000')), None, [])
    assert v['enrollment_payment'] == D('0') and v['remaining'] == D('20000')


def test_student_payment_rows_are_trimmed():
    row = {'payment_date': dt.date(2026, 6, 1), 'receipt_number': 'OR-1', 'payment_method': 'Cash', 'amount_paid': D('3000'),
           'verification': 'verified', 'is_reversed': False, 'is_reversal': False, 'remark': 'Enrollment down payment',
           'cashier_username': 'secret-cashier', 'reversal_reason': 'x'}
    p = SV._public_payment(row)
    assert p['verification'] == 'Verified' and 'cashier_username' not in p and 'reversal_reason' not in p


# ---------------------------------------------------------------- 5.3 SOA id once
def test_soa_student_number_once():
    assert display_ids({'old_student_id': 'P202601434', 'control_number': 'P202601434'}) == ('P202601434', '')
    assert display_ids({'old_student_id': 'P202601434', 'control_number': 'pgpc-26-0001'}) == ('P202601434', 'pgpc-26-0001')
    assert display_ids({'old_student_id': None, 'control_number': 'PGPC-26-0001'}) == ('PGPC-26-0001', '')


# ---------------------------------------------------------------- 5.4 section filter
def A(i, prog, year, sec, sem='1st Semester', ay='2026-2027'):
    return {'applicant': {'applicant_id': i, 'program_choice': prog, 'enrollment_year_level': year, 'section_id': sec,
                          'enrollment_semester': sem, 'academic_year': ay, 'label': {10: 'BSCS 1A', 11: 'BSIT 1A',
                                                                                       12: 'BSCS 2A'}.get(sec)}}


ROWS_SEC = [A(1, 'BSCS', '1st Year', 10), A(2, 'BSCS', '1st Year', 10), A(3, 'BSCS', '1st Year', 10),
            A(4, 'BSIT', '1st Year', 11), A(5, 'BSCS', '2nd Year', 12), A(6, 'BSCS', '1st Year', None)]


def test_section_options_unique_and_scoped():
    label = lambda a: a['label']
    assert F.section_options(ROWS_SEC, {}, label) == [('10', 'BSCS 1A'), ('12', 'BSCS 2A'), ('11', 'BSIT 1A')]
    assert F.section_options(ROWS_SEC, {'program': 'BSCS', 'year_level': '1st Year'}, label) == [('10', 'BSCS 1A')]


def test_section_filter_matches_by_id():
    f = {'section': '10'}
    assert [r['applicant']['applicant_id'] for r in ROWS_SEC if F.row_matches(r, f)] == [1, 2, 3]
    assert [r['applicant']['applicant_id'] for r in ROWS_SEC if F.row_matches(r, {'section': 'none'})] == [6]
    assert 'section' in F.read_filters({'section': '10'})


# ---------------------------------------------------------------- 8.2 announcements
def test_announcement_validation_and_excerpt():
    data, errors = ANN.clean_form({'title': '  Enrollment   opens ', 'content': 'x', 'category': 'Enrollment',
                                   'is_important': '1', 'is_active': 'on'})
    assert not errors and data['title'] == 'Enrollment opens' and data['is_important'] and data['is_active']
    assert ANN.clean_form({'title': '', 'content': '', 'category': 'Hacked'})[1] == [
        'Enter a title.', 'Enter the announcement text.', 'Choose a category from the list.']
    text, cut = ANN.excerpt('<p>' + 'word ' * 100 + '</p>')
    assert cut and text.endswith('…') and len(text) <= ANN.EXCERPT_LEN + 1 and '<' not in text
    row = ANN.decorate({'title': 't', 'content': 'short', 'category': None, 'is_important': 0})
    assert row['category'] == 'Announcement' and row['is_important'] is False and not row['truncated']


# ---------------------------------------------------------------- 2.7 grade status
def test_final_status_hold_wins_over_release_all():
    assert V.final_status(True, ['hold']) == V.STATUS_HOLD
    assert V.final_status(True, []) == V.STATUS_RELEASED
    assert V.final_status(False, []) == V.STATUS_WITHHELD
    assert V.final_status(True, [], unpaid=True) == V.STATUS_WITHHELD


# ---------------------------------------------------------------- 2.6 subject identity
def test_dedupe_uses_curriculum_not_names(monkeypatch):
    # subjects 1 "PATHFit 1" and 2 "PATHFIT1" are one curriculum subject; 3 "PE" is not linked
    monkeypatch.setattr(SI, 'official_map', lambda v, ids: {
        1: {'code': 'PATHFit 1', 'title': 'Movement Competency Training', 'units': 2, 'curriculum_subject_id': 50, 'linked': True},
        2: {'code': 'PATHFit 1', 'title': 'Movement Competency Training', 'units': 2, 'curriculum_subject_id': 50, 'linked': False}})
    rows = [{'id': 7, 'subject_id': 2, 'subject_code': 'PATHFIT1', 'subject_title': 'PE 1', 'units': 3,
             'academic_year': '2026-2027', 'semester': '1st', 'updated_at': dt.datetime(2026, 7, 1)},
            {'id': 8, 'subject_id': 1, 'subject_code': 'PATHFit 1', 'subject_title': 'Physical Activities', 'units': 2,
             'academic_year': '2026-2027', 'semester': '1st', 'updated_at': dt.datetime(2026, 6, 1)},
            {'id': 9, 'subject_id': 3, 'subject_code': 'PE', 'subject_title': 'Physical Education', 'units': 2,
             'academic_year': '2026-2027', 'semester': '1st'}]
    kept, dupes = SI.dedupe_grade_rows(rows, 3, version_id=1)
    assert [r['id'] for r in kept] == [8, 9]                # linked row wins over the newer unlinked one
    assert [r['id'] for r in dupes] == [7]                  # kept in the database, reported
    assert kept[0]['subject_code'] == 'PATHFit 1' and kept[0]['subject_title'] == 'Movement Competency Training'
    assert kept[1]['subject_code'] == 'PE'                  # never merged by a similar name


# ---------------------------------------------------------------- 2.1 pagination
def test_page_window():
    w = F.page_window(230, 3, 100)
    assert (w['page'], w['pages'], w['offset'], w['first'], w['last']) == (3, 3, 200, 201, 230)
    assert F.page_window(0, 5, 25)['offset'] == 0


# ---------------------------------------------------------------- 2.2 counters (SQLite)
def test_sidebar_counter_sql_counts_zero_and_rules():
    from website.sidebar_counts import APPLICATION_COUNTS_SQL, ZERO
    db = sqlite3.connect(':memory:')
    db.execute("CREATE TABLE applicants (application_status TEXT, permit_exam_date TEXT, permit_exam_time TEXT, "
               "permit_testing_room TEXT, exam_status TEXT)")
    row = db.execute(APPLICATION_COUNTS_SQL).fetchone()
    assert row[0] == 0 and all(v == 0 for v in row[1:])            # empty table: zeros, never NULL
    db.executemany("INSERT INTO applicants VALUES (?, ?, ?, ?, ?)", [
        ('Pending', None, None, None, None),
        ('Approved', None, None, None, None),                       # approved, not scheduled
        ('Approved', '2026-12-01', '08:00', 'R1', None),            # approved with permit = scheduled
        ('Scheduled', '2026-12-01', '08:00', 'R1', 'Not Taken'),    # did not take the exam
        ('Enrolling', None, None, None, None), ('Enrolled', None, None, None, None)])
    cur = db.execute(APPLICATION_COUNTS_SQL)
    got = dict(zip([d[0] for d in cur.description], cur.fetchone()))
    assert got['total_applications'] == 6 and got['pending'] == 1 and got['approved'] == 1
    assert got['scheduled'] == 1 and got['not_taken'] == 1 and got['enrolling'] == 1 and got['enrolled'] == 1
    assert set(got) <= set(ZERO)


# ---------------------------------------------------------------- 10 migration 0013
class SchemaCursor:
    def __init__(self, existing_cols=(), existing_idx=()):
        self.cols, self.idx, self._n = set(existing_cols), set(existing_idx), None

    def execute(self, sql, params=None):
        if 'COLUMNS' in sql:
            self._n = (1,) if tuple(params) in self.cols else None
        elif 'STATISTICS' in sql:
            self._n = (1,) if tuple(params) in self.idx else None

    def fetchone(self):
        return self._n


def test_migration_0013_is_additive_and_idempotent():
    from website.schema_migrations import MIGRATIONS, _round2_build, _ROUND2_INDEXES
    m = next(x for x in MIGRATIONS if x['id'].startswith('0013'))
    sql = _round2_build(SchemaCursor())
    assert all(s.startswith(('ALTER TABLE', 'CREATE INDEX')) for s in sql)
    assert not any('DROP' in s or 'DELETE' in s or 'UPDATE' in s for s in sql)
    assert any('`deleted_at` DATETIME NULL' in s for s in sql) and any('is_important' in s for s in sql)
    done_cols = {('application_messages', c) for c in ('sender_user_id', 'edited_at', 'deleted_at', 'deleted_by')} | \
                {('announcements', 'category'), ('announcements', 'is_important')}
    done_idx = {(t, n) for t, n, _ in _ROUND2_INDEXES}
    assert _round2_build(SchemaCursor(done_cols, done_idx)) == []
    assert 'rollback_guard' in m
