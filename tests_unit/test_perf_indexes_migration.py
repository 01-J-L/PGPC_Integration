"""perf 2026-12-04: migration 0029 only creates indexes, never twice, never on missing columns."""

from website import schema_migrations as sm


class FakeCursor:
    def __init__(self, columns, indexes):
        self.columns = columns          # {table: {col, ...}}
        self.indexes = indexes          # {table: {name: [cols]}}
        self._rows = []

    def execute(self, sql, params=()):
        if 'information_schema.COLUMNS' in sql:
            table, col = params
            self._rows = [(1,)] if col in self.columns.get(table, set()) else []
        elif 'information_schema.STATISTICS' in sql:
            (table,) = params
            self._rows = [(n, c) for n, cols in self.indexes.get(table, {}).items() for c in cols]
        else:
            raise AssertionError('unexpected SQL: ' + sql)

    def fetchone(self):
        return self._rows[0] if self._rows else None

    def fetchall(self):
        return list(self._rows)


FULL = {'applicants': {'academic_year', 'submitted_at', 'application_status', 'permit_exam_date', 'old_student_id'},
        'assessments': {'student_id', 'balance', 'amount_paid'},
        'student_users': {'old_student_id'}}


def _mig():
    return next(m for m in sm.MIGRATIONS if m['id'] == '0029_perf_indexes')


def test_only_create_index_statements():
    cur = FakeCursor(FULL, {'applicants': {'PRIMARY': ['applicant_id'], 'ix_applicants_status': ['application_status']}})
    sql = _mig()['build'](cur)
    assert len(sql) == 5
    assert all(s.startswith('CREATE INDEX ') for s in sql)
    for word in ('DROP', 'DELETE', 'UPDATE', 'INSERT', 'ALTER', 'TRUNCATE'):
        assert not any(word in s.upper() for s in sql)


def test_existing_or_covering_indexes_are_skipped():
    cur = FakeCursor(FULL, {
        'applicants': {'ix_applicants_year_submitted': ['academic_year', 'submitted_at'],
                       'my_own': ['old_student_id', 'control_number']},
        'assessments': {'student_id': ['student_id']},          # FK index: shorter, so ours is still added
    })
    sql = _mig()['build'](cur)
    assert not any('ix_applicants_year_submitted' in s for s in sql)
    assert not any('ix_applicants_old_student_id' in s for s in sql)
    assert any('ix_assessments_student_totals' in s for s in sql)


def test_missing_columns_are_skipped():
    cur = FakeCursor({'applicants': {'academic_year', 'submitted_at'}}, {})
    sql = _mig()['build'](cur)
    assert sql == ['CREATE INDEX `ix_applicants_year_submitted` ON `applicants` (academic_year, submitted_at)']


def test_rollback_only_drops_these_indexes():
    m = _mig()
    assert all(s.startswith('DROP INDEX `ix_') for s in m['rollback'])
    assert m['rollback_guard'] == 'SELECT 0'
