"""full.sql (new installations only) builds the same database as the migrations do."""
import os
import re

from conftest import DB_NAME, ROOT, _raw_conn, load_sql_file


def _schema(database):
    conn = _raw_conn(database)
    cur = conn.cursor()
    cur.execute('SHOW TABLES')
    out = {}
    for (t,) in cur.fetchall():
        cur.execute('SELECT COLUMN_NAME, COLUMN_TYPE, IS_NULLABLE FROM information_schema.COLUMNS WHERE TABLE_SCHEMA=%s AND TABLE_NAME=%s', (database, t))
        out[t] = {r[0]: (re.sub(r'\(\d+\)', '', r[1]) if 'int' in str(r[1]) else r[1], r[2]) for r in cur.fetchall()}
    conn.close()
    return out


def test_full_sql_needs_no_migration_and_has_every_table():
    from website import db
    from website.schema_migrations import pending
    name = re.sub(r'_test$', '_fullsql_test', DB_NAME)
    load_sql_file(os.path.join(ROOT, 'full.sql'), name)
    conn = _raw_conn(name)
    try:
        assert pending(conn) == []
        fresh = _schema(name)
        assert set(db.metadata.tables) <= set(fresh)
        # the tables of this round are identical to what migrations 0033-0040 made in the test database
        migrated = _schema(DB_NAME)
        for t in ('status_snapshots', 'academic_term_dates', 'grade_terms', 'class_term_settings', 'grading_formulas', 'grade_windows',
                  'grade_extensions', 'class_submissions', 'section_assignment_snapshots', 'grade_edit_audit', 'grading_formula_overrides',
                  'submission_formula_overrides', 'faculty_duties', 'dean_programs',
                  'subject_grading_types', 'grade_lab_scores', 'submission_grading_types', 'grade_extra_scores'):
            assert fresh[t] == migrated[t], t
    finally:
        cur = conn.cursor()
        cur.execute('DROP DATABASE `%s`' % name)
        conn.close()
