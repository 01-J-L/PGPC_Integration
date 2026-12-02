"""Add clearly-labelled sample student accounts + applications for UI testing.

The rows are spread across four admission statuses so the admin list pages have
something to show:

    Eligible for Enrollment  12  (enough for a second page at 10 rows/page)
    Pending                   1
    Enrolling                 1
    Enrolled                  1

All accounts use the password ``Student123!`` and a unique e-mail address in the
``sample.*@example.com`` range.  Re-running the script skips accounts that
already exist; pass ``--reset`` to remove the sample cohort first.

Usage:
    py scripts/add_sample_students.py
    py scripts/add_sample_students.py --reset
"""

import argparse
import os
import sys

from dotenv import load_dotenv
from werkzeug.security import generate_password_hash

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

load_dotenv(os.path.join(ROOT, '.env'))

from website import auth  # noqa: E402

PASSWORD = 'Student123!'

# status, e-mail slug, name label, count
GROUPS = [
    ('Eligible for Enrollment', 'eligible', 'Eligible', 12),
    ('Pending', 'pending', 'Pending', 1),
    ('Enrolling', 'enrolling', 'Enrolling', 1),
    ('Enrolled', 'enrolled', 'Enrolled', 1),
]

APPLICANT_SQL = """
    INSERT INTO applicants (
        student_user_id, program_choice, last_name, first_name, middle_name,
        date_of_birth, sex, civil_status, religion, citizenship,
        mobile_number, email_address,
        permanent_address_city_municipality, permanent_address_province,
        permanent_address_postal_code, date_of_application, academic_year,
        average_family_income, guardian_name, guardian_occupation,
        guardian_contact_number, senior_high_school_track_strand,
        senior_high_school_year_from, senior_high_school_year_to,
        agreements, final_submission_date, application_status,
        exam_status, enrollment_year_level, enrollment_semester,
        enrollment_student_type, control_number, old_student_id
    ) VALUES (
        %s, %s, %s, %s, 'Sample',
        '2005-01-01', 'Male', 'Single', 'Roman Catholic', 'Filipino',
        %s, %s,
        'Padre Garcia', 'Batangas',
        '4224', CURDATE(), %s,
        'below_10000', 'Parent Guardian', 'Self-employed',
        '09170000000', 'STEM',
        '2022', '2024',
        'yes', CURDATE(), %s,
        %s, '1st Year', %s,
        'New', %s, NULL
    )
"""

# Tables that point directly at applicants or student_users.
APPLICANT_TABLES = [
    ('application_messages', 'applicant_id'),
    ('assessments', 'student_id'),
    ('control_numbers', 'applicant_id'),
    ('down_payments', 'applicant_id'),
    ('enrollment_assessments', 'applicant_id'),
    ('enrollment_checkins', 'applicant_id'),
    ('grades', 'student_id'),
    ('payments', 'student_id'),
    ('registration_forms', 'applicant_id'),
    ('student_discounts_applied', 'student_id'),
    ('voucher_returns', 'student_id'),
]
STUDENT_USER_TABLES = [
    ('control_numbers', 'student_user_id'),
    ('down_payments', 'student_user_id'),
    ('enrollment_assessments', 'student_user_id'),
    ('enrollment_checkins', 'student_user_id'),
    ('enrollment_checklist_items', 'student_user_id'),
    ('grade_holds', 'student_user_id'),
    ('registration_forms', 'student_user_id'),
    ('student_assessments', 'student_user_id'),
    ('student_curricula', 'student_user_id'),
    ('student_enrollment_records', 'student_user_id'),
    ('student_grades', 'student_user_id'),
    ('student_payments', 'student_user_id'),
]


def _placeholders(values):
    return ', '.join(['%s'] * len(values))


def _delete_in(cursor, table, column, ids):
    if ids:
        cursor.execute(
            f"DELETE FROM `{table}` WHERE `{column}` IN ({_placeholders(ids)})",
            tuple(ids))


def _sample_rows():
    rows = []
    for status, slug, label, count in GROUPS:
        for number in range(1, count + 1):
            rows.append({
                'status': status,
                'slug': slug,
                'email': f'sample.{slug}{number:02d}@example.com',
                'control_number': f'SMP-{slug.upper()}-{number:03d}',
                'first_name': f'{label} {number:02d}',
                'last_name': 'Sample',
                'exam_status': 'Not Taken' if status == 'Pending' else 'Passed',
            })
    return rows


def _remove_samples(cursor):
    rows = _sample_rows()
    emails = tuple(r['email'] for r in rows)
    cursor.execute(
        f"SELECT id FROM student_users WHERE email IN ({_placeholders(emails)})",
        emails)
    student_user_ids = [r['id'] for r in cursor.fetchall()]

    applicant_ids = []
    if student_user_ids:
        cursor.execute(
            f"SELECT applicant_id FROM applicants WHERE student_user_id IN ({_placeholders(student_user_ids)})",
            tuple(student_user_ids))
        applicant_ids = [r['applicant_id'] for r in cursor.fetchall()]

    # Dependent rows first (same order as scripts/add_test_students.py).
    cursor.execute("SET FOREIGN_KEY_CHECKS = 0")
    try:
        for table, column in APPLICANT_TABLES:
            _delete_in(cursor, table, column, applicant_ids)
        for table, column in STUDENT_USER_TABLES:
            _delete_in(cursor, table, column, student_user_ids)
        _delete_in(cursor, 'applicants', 'applicant_id', applicant_ids)
        _delete_in(cursor, 'student_users', 'id', student_user_ids)
    finally:
        cursor.execute("SET FOREIGN_KEY_CHECKS = 1")

    return len(student_user_ids)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--reset', action='store_true',
                        help='remove the sample cohort before inserting it again')
    args = parser.parse_args()

    conn = auth.get_db_connection()
    if not conn:
        raise SystemExit('Could not connect to the database.')

    cursor = conn.cursor(dictionary=True)
    try:
        term = auth._get_active_term()
        if not term:
            raise SystemExit('No active academic term. Activate one first.')

        cursor.execute("SELECT title FROM programs ORDER BY title LIMIT 1")
        program = cursor.fetchone()
        if not program:
            raise SystemExit('No program found in the database.')
        program_title = program['title']

        if args.reset:
            removed = _remove_samples(cursor)
            conn.commit()
            print(f'Removed {removed} sample student account(s).')

        created_accounts = 0
        created_applications = 0
        for row in _sample_rows():
            cursor.execute("SELECT id FROM student_users WHERE email = %s", (row['email'],))
            existing = cursor.fetchone()
            if existing:
                print(f"[skip] {row['email']} already exists")
                continue

            cursor.execute(
                "INSERT INTO student_users (email, password, is_verified, student_type, old_student_id) "
                "VALUES (%s, %s, 1, 'new', NULL)",
                (row['email'], generate_password_hash(PASSWORD, method='pbkdf2:sha256')))
            student_user_id = cursor.lastrowid
            created_accounts += 1

            cursor.execute(APPLICANT_SQL, (
                student_user_id, program_title,
                row['last_name'], row['first_name'],
                '0917000' + str(student_user_id).zfill(4)[-4:],
                row['email'],
                term['year_name'],
                row['status'], row['exam_status'], term['semester'],
                row['control_number'],
            ))
            created_applications += 1

        conn.commit()
        print(f'Created {created_accounts} student account(s) and {created_applications} application(s).')
        print(f'Password for all sample accounts: {PASSWORD}')
        print('Sample logins:')
        for row in _sample_rows()[:3] + _sample_rows()[-2:]:
            print(f"  {row['email']}  ({row['status']})")
    except Exception:
        conn.rollback()
        raise
    finally:
        cursor.close()
        conn.close()


if __name__ == '__main__':
    main()
