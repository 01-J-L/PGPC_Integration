"""Replace the student accounts with existing/old-student seed data.

Every current student-side row is removed (accounts, applications, enrollment,
registration, grades and the student accounting transactions), then ``--count``
(1,000 by default) existing/old students are inserted for each of the five
enrollment statuses an existing student can hold:

    Eligible for Enrollment, Enrolling, Enrolled, Dropped, Not Enrolled

Admission statuses (Pending, In Review, Approved, Scheduled, Rejected, Passed,
Failed) and the entrance-exam fields are deliberately left empty: existing/old
students do not go through the new-student admission workflow. Staff accounts
(``users``), the CMS, academic terms, programs, sections, curricula and fee rules
are kept.

Usage (from the project root):

    python scripts/seed_existing_students.py                 # dry run / preview
    python scripts/seed_existing_students.py --execute       # back up, wipe, seed
    python scripts/seed_existing_students.py --execute --count 10 --no-backup

All accounts share the password ``Student123!``.  Re-running replaces the
previous seed cohort.
"""

import argparse
import os
import shutil
import subprocess
import sys
from datetime import date, datetime, timedelta

from dotenv import load_dotenv
from werkzeug.security import generate_password_hash

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

load_dotenv(os.path.join(ROOT, '.env'))

from website import auth  # noqa: E402

PASSWORD = 'Student123!'

# (application status, e-mail slug). Enrollment statuses only: an existing/old
# student never enters the new-student admission workflow.
STATUSES = [
    ('Eligible for Enrollment', 'eligible'),
    ('Enrolling', 'enrolling'),
    ('Enrolled', 'enrolled'),
    ('Dropped', 'dropped'),
    ('Not Enrolled', 'notenrolled'),
]

# Every seeded student gets a per-term student_enrollment_records row.
ENROLLMENT_RECORD_STATUSES = {
    'Eligible for Enrollment', 'Enrolling', 'Enrolled', 'Dropped', 'Not Enrolled',
}

# Tables emptied before the seed is inserted. Same scope as
# scripts/reset_students_and_accounting.sql, plus applicant_addresses and
# student_assistants (both have foreign keys to the student tables).
STUDENT_TABLES = [
    # student accounts and applications
    'student_users', 'applicants', 'applicant_addresses',
    'application_messages', 'document_history', 'form_drafts',
    # registration / enrollment
    'registration_forms', 'registration_form_subjects', 'registration_form_changes',
    'enrollment_assessments', 'enrollment_assessment_items', 'enrollment_checklist_items',
    'enrollment_checkins', 'enrollment_audit_log', 'enrollment_overrides',
    'enrollment_returns', 'student_enrollment_records', 'student_curricula',
    'student_assessments', 'student_payments',
    'section_assignment_batches', 'section_assignment_batch_items',
    # grades
    'grades', 'student_grades', 'grade_holds',
    # control numbers
    'control_numbers', 'control_number_sequences',
    # student accounting transactions
    'assessments', 'payments', 'payment_verifications', 'payment_reversals',
    'payment_submissions', 'payment_revisions', 'finance_audit_log',
    'down_payments', 'down_payment_guards', 'financial_exceptions',
    'student_discounts_applied', 'voucher_returns', 'journal_entries',
    'journal_lines', 'cash_reconciliations', 'student_assistants',
]

FIRST_NAMES = [
    'Ana', 'Jose', 'Maria', 'Juan', 'Liza', 'Mark', 'Grace', 'Paolo', 'Nina', 'Carlo',
    'Bea', 'Rico', 'Sofia', 'Miguel', 'Ella', 'Daniel', 'Joy', 'Rafael', 'Clara', 'Noel',
]
LAST_NAMES = [
    'Santos', 'Reyes', 'Cruz', 'Garcia', 'Mendoza', 'Bautista', 'Navarro', 'Castillo',
    'Villanueva', 'Lopez', 'Perez', 'Ramos', 'Aquino', 'Domingo', 'Salazar', 'Torres',
    'Flores', 'Gonzales', 'Rivera', 'Del Rosario',
]
YEAR_LEVELS = ['1st Year', '2nd Year', '3rd Year', '4th Year']

STUDENT_USER_SQL = """
    INSERT INTO student_users (email, password, is_verified, student_type, old_student_id)
    VALUES (%s, %s, 1, 'old', %s)
"""

APPLICANT_SQL = """
    INSERT INTO applicants (
        student_user_id, program_choice, last_name, first_name, middle_name,
        date_of_birth, sex, civil_status, religion, citizenship,
        mobile_number, email_address,
        permanent_address_city_municipality, permanent_address_province,
        permanent_address_postal_code,
        date_of_application, academic_year, average_family_income,
        guardian_name, guardian_occupation, guardian_contact_number,
        senior_high_school_track_strand, senior_high_school_year_from,
        senior_high_school_year_to,
        agreements, final_submission_date, submitted_at,
        application_status, exam_status,
        enrollment_year_level, enrollment_semester, enrollment_student_type,
        control_number, old_student_id, original_enrollment_status,
        original_academic_term, decision_date, admin_notes
    ) VALUES (
        %s, %s, %s, %s, 'Seed',
        %s, %s, 'Single', 'Roman Catholic', 'Filipino',
        %s, %s,
        'Padre Garcia', 'Batangas',
        '4224',
        %s, %s, 'below_10000',
        'Parent Guardian', 'Self-employed', %s,
        'STEM', '2022',
        '2024',
        'yes', %s, %s,
        %s, NULL,
        %s, %s, 'Existing',
        %s, %s, 'Enrolled',
        %s, %s, %s
    )
"""

ENROLLMENT_RECORD_SQL = """
    INSERT INTO student_enrollment_records (
        student_user_id, academic_term_id, year_level, enrollment_semester,
        enrollment_status
    ) VALUES (%s, %s, %s, %s, %s)
"""


def _chunks(rows, size=1000):
    for start in range(0, len(rows), size):
        yield rows[start:start + size]


def _existing_tables(cursor):
    cursor.execute(
        "SELECT table_name AS table_name FROM information_schema.tables "
        "WHERE table_schema = DATABASE() AND table_type = 'BASE TABLE'")
    return {row['table_name'] for row in cursor.fetchall()}


def _next_student_number(cursor):
    """First P-number after every ID already present, so nothing is reused."""
    highest = 202600000
    for table in ('applicants', 'student_users'):
        cursor.execute(
            "SELECT MAX(CAST(SUBSTRING(old_student_id, 2) AS UNSIGNED)) AS n "
            "FROM `%s` WHERE old_student_id REGEXP '^P[0-9]{9}$'" % table)
        row = cursor.fetchone()
        if row and row['n']:
            highest = max(highest, int(row['n']))
    return highest + 1


def _backup_database():
    """Dump the database before the destructive step; abort if that is not possible."""
    dump = shutil.which('mysqldump')
    if not dump:
        candidate = r'C:\Program Files\MySQL\MySQL Server 8.0\bin\mysqldump.exe'
        dump = candidate if os.path.exists(candidate) else None
    if not dump:
        raise SystemExit('mysqldump was not found. Re-run with --no-backup to skip the backup.')

    backup_dir = os.path.join(ROOT, 'scripts', 'backups')
    os.makedirs(backup_dir, exist_ok=True)
    stamp = datetime.now().strftime('%Y%m%d_%H%M%S')
    path = os.path.join(backup_dir, 'expired_before_student_seed_%s.sql' % stamp)

    env = dict(os.environ, MYSQL_PWD=os.getenv('DB_PASSWORD') or '')
    command = [
        dump,
        '--single-transaction', '--routines', '--events',
        '--default-character-set=utf8mb4',
        '--host=%s' % (os.getenv('DB_HOST') or 'localhost'),
        '--port=%s' % (os.getenv('DB_PORT') or '3306'),
        '--user=%s' % (os.getenv('DB_USER') or 'root'),
        os.getenv('DB_NAME') or 'expired',
    ]
    with open(path, 'wb') as handle:
        result = subprocess.run(command, stdout=handle, stderr=subprocess.PIPE, env=env)
    if result.returncode != 0:
        os.remove(path)
        raise SystemExit('Database backup failed: %s' % result.stderr.decode('utf-8', 'replace'))
    return path


def _wipe_students(cursor):
    tables = _existing_tables(cursor)
    cursor.execute('SET FOREIGN_KEY_CHECKS = 0')
    try:
        for table in STUDENT_TABLES:
            if table in tables:
                cursor.execute('TRUNCATE TABLE `%s`' % table)
        # down_payment_requirements also holds term/program rules: only remove the
        # per-student rows, exactly like scripts/reset_students_and_accounting.sql.
        if 'down_payment_requirements' in tables:
            cursor.execute(
                "DELETE FROM down_payment_requirements "
                "WHERE scope = 'student' OR student_user_id IS NOT NULL")
    finally:
        cursor.execute('SET FOREIGN_KEY_CHECKS = 1')


def _build_records(cursor, count):
    cursor.execute("SELECT title FROM programs ORDER BY title")
    programs = [row['title'] for row in cursor.fetchall()]
    if not programs:
        raise SystemExit('No program found in the database.')

    start = _next_student_number(cursor)
    records = []
    number = start
    for status_index, (status, slug) in enumerate(STATUSES):
        for position in range(1, count + 1):
            index = len(records)
            old_student_id = 'P%09d' % number
            records.append({
                'email': 'old.%s.%04d@example.com' % (slug, position),
                'old_student_id': old_student_id,
                'status': status,
                'slug': slug,
                'first_name': FIRST_NAMES[index % len(FIRST_NAMES)],
                'last_name': LAST_NAMES[(index * 7) % len(LAST_NAMES)],
                'sex': 'Female' if index % 2 else 'Male',
                'program': programs[index % len(programs)],
                'year_level': YEAR_LEVELS[(status_index + index) % len(YEAR_LEVELS)],
                'mobile': '09%09d' % (700000000 + index),
                'birth_date': date(2000, 1, 1) + timedelta(days=index % 2500),
                'submitted_at': datetime.now() - timedelta(seconds=index),
            })
            number += 1
    return records


def _insert_records(cursor, records, term):
    password = generate_password_hash(PASSWORD, method='pbkdf2:sha256')

    student_rows = [(r['email'], password, r['old_student_id']) for r in records]
    for batch in _chunks(student_rows):
        cursor.executemany(STUDENT_USER_SQL, batch)

    cursor.execute("SELECT id, email FROM student_users")
    ids = {row['email']: row['id'] for row in cursor.fetchall()}

    today = date.today()
    term_label = '%s %s' % (term['year_name'], term['semester'])
    applicant_rows = []
    for r in records:
        decided = datetime.now() if r['status'] == 'Eligible for Enrollment' else None
        note = None
        applicant_rows.append((
            ids[r['email']], r['program'], r['last_name'], r['first_name'],
            r['birth_date'], r['sex'],
            r['mobile'], r['email'],
            today, term['year_name'],
            r['mobile'],
            today, r['submitted_at'],
            r['status'],
            r['year_level'], term['semester'],
            r['old_student_id'], r['old_student_id'],
            term_label, decided, note,
        ))
    for batch in _chunks(applicant_rows):
        cursor.executemany(APPLICANT_SQL, batch)

    enrollment_rows = [
        (ids[r['email']], term['id'], r['year_level'], term['semester'], r['status'])
        for r in records if r['status'] in ENROLLMENT_RECORD_STATUSES
    ]
    for batch in _chunks(enrollment_rows):
        cursor.executemany(ENROLLMENT_RECORD_SQL, batch)

    # Sections are not assigned to the seed cohort (status data only), so clear the
    # cached head counts left over from the students that were removed.
    cursor.execute(
        "UPDATE sections s SET current_students = ("
        "  SELECT COUNT(*) FROM applicants a WHERE a.section_id = s.id "
        "  AND a.application_status IN ('Enrolling', 'Enrolled'))")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--count', type=int, default=1000,
                        help='students per status (default: 1000)')
    parser.add_argument('--execute', action='store_true',
                        help='actually wipe the current students and insert the seed data')
    parser.add_argument('--no-backup', action='store_true',
                        help='skip the mysqldump backup before the wipe')
    args = parser.parse_args()

    if args.count < 1:
        raise SystemExit('--count must be at least 1.')

    conn = auth.get_db_connection()
    if not conn:
        raise SystemExit('Could not connect to the database.')

    cursor = conn.cursor(dictionary=True)
    try:
        term = auth._get_active_term()
        if not term:
            raise SystemExit('No active academic term. Activate one first.')

        print('Existing-student statuses to seed:')
        for status, slug in STATUSES:
            print('  %-24s %5d  (old.%s.NNNN@example.com)' % (status, args.count, slug))
        print('Total: %d students' % (args.count * len(STATUSES)))

        if not args.execute:
            print('\nDry run only. Re-run with --execute to wipe the current students and insert.')
            return

        if not args.no_backup:
            path = _backup_database()
            print('\nBackup written to %s' % path)

        _wipe_students(cursor)
        conn.commit()

        records = _build_records(cursor, args.count)
        _insert_records(cursor, records, term)
        conn.commit()

        cursor.execute(
            "SELECT application_status, COUNT(*) AS n FROM applicants "
            "WHERE enrollment_student_type = 'Existing' "
            "GROUP BY application_status ORDER BY application_status")
        counts = cursor.fetchall()
        cursor.execute("SELECT COUNT(*) AS n FROM student_users")
        accounts = cursor.fetchone()['n']

        print('\nInserted %d student account(s):' % accounts)
        for row in counts:
            print('  %-24s %5d' % (row['application_status'], row['n']))
        print('\nPassword for all seed accounts: %s' % PASSWORD)
    except Exception:
        conn.rollback()
        raise
    finally:
        cursor.close()
        conn.close()


if __name__ == '__main__':
    main()
