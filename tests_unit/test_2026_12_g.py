"""2026-12-G second QA pass on round E, without MySQL (a scripted fake connection stands in).

BUG-G01: the term Open/Close route trusted the button on the page. A stale tab could 'close' a term
         that was no longer active (reverting every student the open term had moved) or 'open' the
         active term again. Now the term rows are locked and the CURRENT state decides.
BUG-G02: the active term could be deleted, and deleting a term that still has records showed a raw
         database error. Both now give a clear refusal and nothing is deleted.
BUG-G03: two accounts (two e-mails) could both be verified for the same Old Student ID. Verification
         now re-checks under a named lock.
"""
import datetime as dt

import mysql.connector
import pytest


class FakeCursor:
    def __init__(self, conn):
        self.conn, self._rows, self.rowcount = conn, [], 0

    def execute(self, sql, params=None):
        sql_n = ' '.join(sql.split())
        self.conn.log.append((sql_n, params))
        for needle, result in self.conn.script:
            if needle in sql_n:
                if isinstance(result, Exception):
                    raise result
                self._rows = list(result() if callable(result) else result)
                self.rowcount = len(self._rows)
                return
        self._rows, self.rowcount = [], 0

    def fetchone(self):
        return self._rows.pop(0) if self._rows else None

    def fetchall(self):
        rows, self._rows = self._rows, []
        return rows

    def close(self):
        pass


class FakeConn:
    def __init__(self, script):
        self.script, self.log, self.commits, self.rollbacks = script, [], 0, 0

    def cursor(self, **kw):
        return FakeCursor(self)

    def commit(self):
        self.commits += 1

    def rollback(self):
        self.rollbacks += 1

    def close(self):
        pass

    def is_connected(self):
        return True

    def ran(self, needle):
        return [s for s, _ in self.log if needle in s]


def _client(app, role='admin'):
    c = app.test_client()
    with c.session_transaction() as s:
        s['user_role'], s['user_name'], s['user_id'] = role, 'Admin One', 1
    return c


def _use(monkeypatch, conn):
    from website import auth
    monkeypatch.setattr(auth, 'get_db_connection', lambda *a, **k: conn)


# --------------------------------------------------------------------------- BUG-G01 (pure)

def test_g01_refusals_follow_the_current_state():
    from website.auth import term_toggle_refusal as r
    state = {1: False, 2: True}
    assert r('open', 1, state) is None
    assert r('close', 2, state) is None
    assert 'already the active term' in r('open', 2, state)
    assert 'not the active term' in r('close', 1, state)
    assert 'no longer exists' in r('open', 9, state)
    assert 'Unknown action' in r('drop', 1, state)


# --------------------------------------------------------------------------- BUG-G01 (route)

def test_g01_stale_close_changes_nothing(app, monkeypatch):
    conn = FakeConn([('FROM academic_terms ORDER BY id FOR UPDATE',
                      [{'id': 1, 'is_active': 0}, {'id': 2, 'is_active': 1}])])
    _use(monkeypatch, conn)
    r = _client(app).post('/admin/academic-term/toggle/1', data={'action': 'close'})
    assert r.status_code in (302, 303)
    assert not conn.ran('UPDATE applicants') and not conn.ran('UPDATE academic_terms')
    assert conn.commits == 0 and conn.rollbacks == 1


def test_g01_reopening_the_active_term_changes_nothing(app, monkeypatch):
    conn = FakeConn([('FROM academic_terms ORDER BY id FOR UPDATE', [{'id': 2, 'is_active': 1}])])
    _use(monkeypatch, conn)
    _client(app).post('/admin/academic-term/toggle/2', data={'action': 'open'})
    assert not conn.ran('UPDATE applicants') and not conn.ran('UPDATE academic_terms') and conn.commits == 0


def test_g01_valid_open_still_works_and_locks_first(app, monkeypatch):
    conn = FakeConn([('FROM academic_terms ORDER BY id FOR UPDATE',
                      [{'id': 1, 'is_active': 1}, {'id': 2, 'is_active': 0}])])
    _use(monkeypatch, conn)
    _client(app, role='registrar').post('/admin/academic-term/toggle/2', data={'action': 'open'})
    sqls = [s for s, _ in conn.log]
    assert 'FOR UPDATE' in sqls[0]                       # the lock comes before any change
    assert conn.ran("SET application_status = 'Eligible for Enrollment'")
    assert conn.ran('UPDATE academic_terms SET is_active = TRUE WHERE id = %s') and conn.commits == 1


def test_g01_other_roles_cannot_toggle(app, monkeypatch):
    conn = FakeConn([])
    _use(monkeypatch, conn)
    for role in ('cashier', 'accounting', 'osa', 'guidance', 'secretary'):
        r = _client(app, role=role).post('/admin/academic-term/toggle/2', data={'action': 'open'})
        assert r.status_code in (302, 303, 403)
    assert conn.log == []


# --------------------------------------------------------------------------- BUG-G02

def test_g02_active_term_cannot_be_deleted(app, monkeypatch):
    conn = FakeConn([('FROM academic_terms WHERE id = %s FOR UPDATE',
                      [{'year_name': '2026-2027', 'semester': '1st Semester', 'is_active': 1}])])
    _use(monkeypatch, conn)
    _client(app).post('/admin/academic-term/delete/2')
    assert not conn.ran('DELETE FROM academic_terms') and conn.commits == 0


def test_g02_term_with_records_gives_a_clear_message(app, monkeypatch):
    fk = mysql.connector.Error(msg='Cannot delete or update a parent row', errno=1451)
    conn = FakeConn([('FROM academic_terms WHERE id = %s FOR UPDATE',
                      [{'year_name': '2025-2026', 'semester': '2nd Semester', 'is_active': 0}]),
                     ('COUNT(*) as count FROM applicants', [{'count': 0}]),
                     ('DELETE FROM academic_terms', fk)])
    _use(monkeypatch, conn)
    c = _client(app)
    c.post('/admin/academic-term/delete/3')
    assert conn.commits == 0 and conn.rollbacks >= 1
    with c.session_transaction() as s:
        msgs = ' '.join(m for _, m in s.get('_flashes', []))
    assert 'still belong to it' in msgs and 'parent row' not in msgs


def test_g02_pure():
    from website.auth import term_delete_refusal as r
    assert r(None) and r({'is_active': 1})
    assert r({'is_active': 0}) is None


# --------------------------------------------------------------------------- BUG-G03

def _otp_conn(other_verified):
    user = {'id': 10, 'otp_code': '123456', 'otp_expiry': dt.datetime.now() + dt.timedelta(minutes=5),
            'is_verified': 0, 'old_student_id': 'P202600123'}
    return FakeConn([('FROM student_users WHERE email = %s', [user]),
                     ('GET_LOCK', [{'got': 1}]),
                     ('WHERE old_student_id = %s AND is_verified = TRUE', [{'id': 7}] if other_verified else []),
                     ('RELEASE_LOCK', [{'r': 1}])])


def _verify(app, monkeypatch, conn):
    _use(monkeypatch, conn)
    c = app.test_client()
    with c.session_transaction() as s:
        s['pending_verification_email'] = 'b@example.com'
    return c.post('/verify-otp', data={'otp_code': '123456'})


def test_g03_second_account_for_the_same_old_id_is_not_verified(app, monkeypatch):
    conn = _otp_conn(other_verified=True)
    _verify(app, monkeypatch, conn)
    assert not conn.ran('SET is_verified = TRUE') and conn.commits == 0
    assert conn.ran('RELEASE_LOCK')                     # the named lock is always released


def test_g03_first_account_is_verified_under_the_lock(app, monkeypatch):
    conn = _otp_conn(other_verified=False)
    r = _verify(app, monkeypatch, conn)
    assert r.status_code in (302, 303)
    order = [s for s, _ in conn.log]
    i_lock = next(i for i, s in enumerate(order) if 'GET_LOCK' in s)
    i_upd = next(i for i, s in enumerate(order) if 'SET is_verified = TRUE' in s)
    i_rel = next(i for i, s in enumerate(order) if 'RELEASE_LOCK' in s)
    assert i_lock < i_upd < i_rel and conn.commits == 1


def test_g03_lock_name_is_short_and_case_insensitive():
    from website.auth import _old_sid_lock_name as n
    assert n('p202600123 ') == n('P202600123') and len(n('x' * 300)) <= 64


# --------------------------------------------------------------------------- BUG-G04 / G05 (stale snapshot)
# Under MySQL REPEATABLE READ a plain SELECT after a row lock still reads the snapshot from the
# transaction's first read. Every re-check that decides whether money may be credited again must be a
# LOCKING read. These tests drive the service with a scripted _q and check what it decides and asks.

from decimal import Decimal as D  # noqa: E402


class _Res:
    def __init__(self, rows):
        self._rows, self.lastrowid = rows, 900

    def fetchone(self):
        return self._rows[0] if self._rows else None

    def fetchall(self):
        return self._rows

    def scalar(self):
        return self._rows[0][0] if self._rows else None

    def mappings(self):
        return self

    def first(self):
        return self._rows[0] if self._rows else None


def _scripted_q(script, log):
    def q(sql, **params):
        flat = ' '.join(sql.split())
        log.append(flat)
        for needle, rows in script:
            if needle in flat:
                return _Res(rows(flat) if callable(rows) else rows)
        return _Res([])
    return q


def test_g04_voucher_returned_can_lock():
    from website.finance import service
    import inspect
    src = inspect.getsource(service.voucher_returned)
    assert 'FOR UPDATE' in src and 'locking' in src


def test_g04_apply_voucher_rechecks_with_locking_reads(app, monkeypatch):
    from website.finance import service
    from website.curriculum.service import Actor
    seen, log = {}, []

    class T:
        id, year_name, semester = 5, '2026-2027', '1st Semester'
    monkeypatch.setattr(service.db.session, 'get', lambda model, key: T())
    monkeypatch.setattr(service, '_q', _scripted_q([], log))

    def fake_quote(applicant_id, term, locking=False):
        seen['locking'] = locking
        return {'ok': False, 'message': 'Voucher already returned for 2026-2027 1st Semester.'}
    monkeypatch.setattr(service, 'voucher_quote', fake_quote)
    with app.app_context():
        with pytest.raises(service.FinanceError):
            service.apply_voucher(Actor('Cashier Two', 'cashier'), 77, 5)
    assert 'FOR UPDATE' in log[0] and seen['locking'] is True        # lock first, then the latest rows


def test_g05_second_org_discount_is_refused_under_the_lock(app, monkeypatch):
    from website.finance import service
    from website.curriculum.service import Actor
    log = []
    monkeypatch.setattr(service, '_q', _scripted_q([('FROM student_discounts_applied', [(12,)])], log))
    with app.app_context():
        with pytest.raises(service.FinanceError) as e:
            service.apply_organization_discount(Actor('Cashier One', 'cashier'), 77, 3, '500', 'Band')
    assert 'already applied' in str(e.value)
    assert 'FROM applicants WHERE applicant_id = :a FOR UPDATE' in log[0]
    assert 'student_discounts_applied' in log[1] and log[1].endswith('FOR UPDATE')
    assert not any('INSERT INTO payments' in s for s in log)


def test_g04_sa_waiver_uses_the_locked_credits_not_the_plan(app, monkeypatch):
    """plan() (plain reads) says ₱500 is still to waive, but another request already committed that
    waiver: the locking re-read sees it, so nothing is waived twice."""
    from website.finance import sa_waivers, service
    from website.curriculum.service import Actor
    import website.finance.student_assistants as sa_mod
    log = []
    monkeypatch.setattr(sa_waivers, 'enabled', lambda: True)
    monkeypatch.setattr(sa_mod, 'is_student_assistant', lambda s, t: True)
    line = {'assessment_id': 41, 'description': 'Misc Fee', 'amount': D('500.00'), 'credits': D('0.00'),
            'already_waived': D('0.00'), 'waive': D('500.00')}
    monkeypatch.setattr(sa_waivers, 'plan', lambda s, t: (None, [dict(line)]))
    script = [('SELECT MAX(applicant_id)', [(77,)]),
              ('FROM student_assistants', [(3,)]),
              ('SELECT student_id, total_amount FROM assessments', [{'student_id': 77, 'total_amount': D('500.00')}]),
              ("IN ('Discount', 'Voucher', 'Waiver') FOR UPDATE", [(D('500.00'),)])]
    monkeypatch.setattr(service, '_q', _scripted_q(script, log))
    monkeypatch.setattr(sa_waivers.db.session, 'execute', lambda stmt, params=None: _Res([(3,)]))
    monkeypatch.setattr(sa_waivers.db.session, 'flush', lambda: None)
    with app.app_context():
        assert sa_waivers.apply(Actor('Accounting One', 'accounting'), 9, 5) == D('0.00')
    assert not any('INSERT INTO payments' in s for s in log)


def test_g04_sa_waiver_waives_only_what_is_left(app, monkeypatch):
    from website.finance import sa_waivers, service
    from website.curriculum.service import Actor
    import website.finance.student_assistants as sa_mod
    log, added = [], []
    monkeypatch.setattr(sa_waivers, 'enabled', lambda: True)
    monkeypatch.setattr(sa_mod, 'is_student_assistant', lambda s, t: True)
    monkeypatch.setattr(sa_waivers, 'plan', lambda s, t: (None, [{'assessment_id': 41, 'description': 'Misc Fee',
                                                                   'amount': D('500.00'), 'credits': D('0.00'),
                                                                   'already_waived': D('0.00'), 'waive': D('500.00')}]))
    script = [('SELECT MAX(applicant_id)', [(77,)]),
              ('SELECT student_id, total_amount FROM assessments', [{'student_id': 77, 'total_amount': D('500.00')}]),
              ("IN ('Discount', 'Voucher', 'Waiver') FOR UPDATE", [(D('200.00'),)])]   # a ₱200 discount meanwhile
    monkeypatch.setattr(service, '_q', _scripted_q(script, log))
    monkeypatch.setattr(service, 'resync_assessment', lambda a: None)
    monkeypatch.setattr(service, '_audit', lambda *a, **k: None)
    monkeypatch.setattr(sa_waivers.db.session, 'execute', lambda stmt, params=None: _Res([(3,)]))
    monkeypatch.setattr(sa_waivers.db.session, 'add', lambda obj: added.append(obj))
    monkeypatch.setattr(sa_waivers.db.session, 'flush', lambda: None)
    with app.app_context():
        assert sa_waivers.apply(Actor('Accounting One', 'accounting'), 9, 5) == D('300.00')
    assert added and added[0].amount == D('300.00')


# --------------------------------------------------------------------------- BUG-G06

def _delete_env(monkeypatch, payments_now):
    from website.admin_tools import delete_student as ds
    log = []
    info = {'student': {'student_user_id': 9, 'first_name': 'Ana', 'last_name': 'Cruz', 'middle_name': '',
                        'old_student_id': 'P2026001', 'control_number': None},
            'ids': {'a': [77], 's': [9]}, 'delete_blocked': False, 'has_money': False,
            'money_received': {'count': 0, 'total': 0}, 'receipt_numbers': [], 'control_numbers': []}
    monkeypatch.setattr(ds, 'preview', lambda a: info)
    monkeypatch.setattr(ds, '_existing_tables', lambda: {'payments', 'applicants'})
    monkeypatch.setattr(ds, 'feature_flags_enabled', lambda f: True)

    def ex(sql, params):
        log.append(' '.join(sql.split()))
        if 'SELECT payment_method, amount_paid FROM payments' in sql:
            return _Res(payments_now)
        return _Res([])
    monkeypatch.setattr(ds, '_exec', ex)
    return ds, log


def test_g06_payment_recorded_after_the_preview_blocks_the_delete(app, monkeypatch):
    from website.curriculum.service import Actor
    ds, log = _delete_env(monkeypatch, [('Cash', D('1500.00'))])
    with app.app_context():
        with pytest.raises(ds.AdminToolError) as e:
            ds.delete(Actor('Admin One', 'admin'), 77, 'P2026001', 'duplicate record created by mistake')
    assert 'just recorded' in str(e.value)
    assert not any(s.startswith('DELETE') for s in log)
    i_lock = next(i for i, s in enumerate(log) if 'FROM applicants' in s and 'FOR UPDATE' in s)
    i_pay = next(i for i, s in enumerate(log) if 'FROM payments' in s and s.endswith('FOR UPDATE'))
    assert i_lock < i_pay


def test_g06_credits_only_do_not_block(app, monkeypatch):
    from website.admin_tools import delete_student as ds
    assert ds._money_received_locked([]) is False
    ds_, log = _delete_env(monkeypatch, [('Voucher', D('9000.00')), ('Reversal', D('-100.00'))])
    assert ds_._money_received_locked([77]) is False


def test_g06_archive_copy_uses_locking_reads():
    import inspect
    from website.admin_tools import delete_student as ds
    src = inspect.getsource(ds.delete)
    assert 'SELECT * FROM `%s` WHERE %s FOR UPDATE' in src
