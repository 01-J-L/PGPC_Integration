"""Garciano voucher NUMBER: OSA assigns it, Accounting verifies it (2026-12, migration 0048).

Flow
----
1. OSA (role ``osa``) enters the number printed on a student's voucher for a term
   (``assign``). OSA handles the number only: nothing here reads or returns a peso amount.
2. When the student presents the printed voucher, Accounting or the cashier types the number
   from the paper (``verify``). It is compared with the number OSA assigned to THAT student:
   on a match the record is marked verified (who + when); on a mismatch nothing is changed.
3. Every assignment, change, verification and mismatch is written to finance_audit_log.

The numbers live in ``voucher_numbers`` (keyed like ``voucher_returns``: student, school year,
semester) and not on ``voucher_returns`` itself, because a voucher_returns row means the voucher
was RETURNED (the "Voucher Passed" badge, apply_voucher's one-per-term check) while the number is
assigned before that. Until migration 0048 runs, ``ready()`` is False and the callers show
"not set up yet" instead of failing.
"""

import re

from sqlalchemy import text

from website import db
from website.timeutil import now_ph
from website.finance.service import FinanceError, _audit

ASSIGN_ROLES = ('osa',)
VERIFY_ROLES = ('cashier', 'accounting')
TABLE = 'voucher_numbers'
MAX_LEN = 60
_VALID = re.compile(r'^[A-Z0-9][A-Z0-9 ./#_-]*$')
NOT_READY = ('Voucher numbers are not set up yet on this server (database migration 0048_voucher_numbers '
             'has not been applied).')

_COLUMNS = ('id, student_id, school_year, semester, voucher_number, assigned_by, assigned_role, assigned_at, '
            'verified_by, verified_role, verified_at')


def ready():
    from website.schema_guard import table_exists
    return table_exists(TABLE)


def normalize(number):
    """'  pg-2026 0012 ' -> 'PG-2026 0012' (trimmed, single spaces, upper case)."""
    return re.sub(r'\s+', ' ', (number or '').strip()).upper()


def _row(applicant_id, school_year, semester, locking=False):
    r = db.session.execute(text("SELECT " + _COLUMNS + " FROM voucher_numbers WHERE student_id = :s AND school_year = :y "
                                "AND semester = :m" + (" FOR UPDATE" if locking else "")),
                           {'s': applicant_id, 'y': school_year, 'm': semester}).mappings().first()
    return dict(r) if r else None


def get(applicant_id, school_year, semester):
    """The number record of one student and term, or None (also when the table is missing)."""
    if not (applicant_id and school_year and semester) or not ready():
        return None
    return _row(applicant_id, school_year, semester)


def for_term_bulk(applicant_ids, school_year, semester):
    """{applicant_id: record} for many students of one term, one query. {} when not ready."""
    ids = [i for i in (applicant_ids or []) if i]
    if not ids or not school_year or not semester or not ready():
        return {}
    from sqlalchemy import bindparam
    stmt = text("SELECT " + _COLUMNS + " FROM voucher_numbers WHERE school_year = :y AND semester = :m "
                "AND student_id IN :ids").bindparams(bindparam('ids', expanding=True))
    return {r['student_id']: dict(r) for r in db.session.execute(stmt, {'y': school_year, 'm': semester, 'ids': ids}).mappings()}


def find_by_number(number, school_year, semester):
    """Which student a number was assigned to this term (Accounting's look-up), or None."""
    n = normalize(number)
    if not n or not school_year or not semester or not ready():
        return None
    r = db.session.execute(text("SELECT " + _COLUMNS + " FROM voucher_numbers WHERE school_year = :y AND semester = :m "
                                "AND voucher_number = :n"), {'y': school_year, 'm': semester, 'n': n}).mappings().first()
    return dict(r) if r else None


def _applicant(applicant_id, locking=False):
    r = db.session.execute(text("SELECT applicant_id, first_name, last_name, application_status, "
                                "permanent_address_city_municipality FROM applicants WHERE applicant_id = :a"
                                + (" FOR UPDATE" if locking else "")), {'a': applicant_id}).mappings().first()
    return dict(r) if r else None


def _returned(applicant_id, school_year, semester):
    return db.session.execute(text("SELECT id FROM voucher_returns WHERE student_id = :s AND school_year = :y "
                                   "AND semester = :m LIMIT 1"),
                              {'s': applicant_id, 'y': school_year, 'm': semester}).first() is not None


def assign(actor, applicant_id, school_year, semester, number):
    """OSA saves (or edits) the voucher number of one Garciano student for one term.

    Returns 'assigned' | 'changed' | 'unchanged'. A change clears an earlier verification
    (Accounting must verify the new number). Refused once the voucher was returned for the term.
    Raises FinanceError. The caller commits."""
    if actor.role not in ASSIGN_ROLES:
        raise FinanceError('Only the Office of Student Affairs (OSA) can assign voucher numbers.')
    if not ready():
        raise FinanceError(NOT_READY)
    if not school_year or not semester:
        raise FinanceError('There is no active school year and semester to assign the voucher number to.')
    n = normalize(number)
    if not n:
        raise FinanceError('Enter the voucher number.')
    if len(n) > MAX_LEN or not _VALID.match(n):
        raise FinanceError('A voucher number may have up to %d letters, digits, spaces and . / # _ -' % MAX_LEN)
    # the applicant row lock serialises OSA edits and Accounting verifications of one student
    app = _applicant(applicant_id, locking=True)
    if app is None:
        raise FinanceError('Student not found.')
    if app['application_status'] != 'Enrolled':
        raise FinanceError('Voucher numbers are assigned to enrolled students only.')
    from website.garciano import is_garciano
    if not is_garciano(app):
        raise FinanceError('Only Garciano students (permanent address in Padre Garcia) receive the voucher.')
    other = find_by_number(n, school_year, semester)
    if other and other['student_id'] != applicant_id:
        raise FinanceError('Voucher number %s is already assigned to another student for %s %s.' % (n, school_year, semester))
    current = _row(applicant_id, school_year, semester, locking=True)
    if current and current['voucher_number'] == n:
        return 'unchanged'
    # 2026-12 QA (F-02): checked whether or not a number exists yet. A voucher returned
    # before OSA gave it a number must not get one afterwards (it could be counted again).
    if _returned(applicant_id, school_year, semester):
        if current:
            raise FinanceError('The voucher of %s %s was already returned to Accounting; its number can no longer be changed.'
                               % (school_year, semester))
        raise FinanceError('The voucher of %s %s was already returned to Accounting; a voucher number can no longer be given.'
                           % (school_year, semester))
    now = now_ph()
    term = {'school_year': school_year, 'semester': semester}
    if current is None:
        db.session.execute(text("INSERT INTO voucher_numbers (student_id, school_year, semester, voucher_number, assigned_by, "
                                "assigned_role, assigned_at) VALUES (:s, :y, :m, :n, :b, :r, :t)"),
                           {'s': applicant_id, 'y': school_year, 'm': semester, 'n': n, 'b': actor.name, 'r': actor.role, 't': now})
        _audit('voucher_no_assign', actor, applicant_id=applicant_id, details=dict(term, voucher_number=n))
        return 'assigned'
    db.session.execute(text("UPDATE voucher_numbers SET voucher_number = :n, assigned_by = :b, assigned_role = :r, assigned_at = :t, "
                            "verified_by = NULL, verified_role = NULL, verified_at = NULL WHERE id = :i"),
                       {'n': n, 'b': actor.name, 'r': actor.role, 't': now, 'i': current['id']})
    _audit('voucher_no_change', actor, applicant_id=applicant_id,
           details=dict(term, old_number=current['voucher_number'], voucher_number=n,
                        verification_cleared=bool(current['verified_at']),
                        old_verified_by=current['verified_by'], old_verified_at=current['verified_at']))
    return 'changed'


def verify(actor, applicant_id, school_year, semester, typed_number):
    """Accounting / cashier compare the number on the printed voucher with OSA's number.

    Returns (outcome, record): outcome 'verified' | 'already_verified' | 'mismatch' | 'not_assigned'.
    Only 'verified' changes the record; a mismatch is audited and nothing else is written.
    Raises FinanceError for a wrong role / missing input. The caller commits."""
    if actor.role not in VERIFY_ROLES:
        raise FinanceError('Only Accounting or the cashier can verify voucher numbers.')
    if not ready():
        raise FinanceError(NOT_READY)
    if not school_year or not semester:
        raise FinanceError('Choose the school year and semester of the voucher.')
    typed = normalize(typed_number)
    if not typed:
        raise FinanceError('Type the voucher number printed on the voucher.')
    if _applicant(applicant_id, locking=True) is None:
        raise FinanceError('Student not found.')
    term = {'school_year': school_year, 'semester': semester}
    current = _row(applicant_id, school_year, semester, locking=True)
    if current is None:
        _audit('voucher_no_mismatch', actor, applicant_id=applicant_id,
               details=dict(term, typed_number=typed, reason='no number assigned by OSA'))
        return 'not_assigned', None
    if current['voucher_number'] != typed:
        _audit('voucher_no_mismatch', actor, applicant_id=applicant_id, details=dict(term, typed_number=typed))
        return 'mismatch', current
    if current['verified_at']:
        return 'already_verified', current
    now = now_ph()
    db.session.execute(text("UPDATE voucher_numbers SET verified_by = :b, verified_role = :r, verified_at = :t WHERE id = :i"),
                       {'b': actor.name, 'r': actor.role, 't': now, 'i': current['id']})
    _audit('voucher_no_verify', actor, applicant_id=applicant_id, details=dict(term, voucher_number=typed))
    current.update(verified_by=actor.name, verified_role=actor.role, verified_at=now)
    return 'verified', current
