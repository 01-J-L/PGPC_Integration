"""Read-only duplicate audit (2026-12-E, master prompt rules 2.7 and 4.5). Every query is a SELECT.

Run on the CLONE before adding any UNIQUE index. It lists existing duplicates with their IDs and
NEVER merges or deletes anything - the user decides.

    python scripts/audit_duplicates.py            # summary + up to 50 groups per check
    python scripts/audit_duplicates.py --json     # everything, machine-readable

Checks
  U1  same person: same last name + first name + birthdate with more than one student account
  U2  same e-mail on more than one student account (case / spaces ignored)
  U3  same person: same last + first name + e-mail on more than one application
  U4  student number (old_student_id) held by more than one student account / application
  U5  control number used by more than one applicant / registration form / control_numbers row
  U6  O.R. number used by more than one payment
  U7  more than one registration form, check-in, assessment, voucher return, down payment
      or active SA tag for the same student and term
  U8  more than one ACTIVE academic term
A check whose table/column does not exist on this server is reported as 'skipped'.
"""

import argparse
import json
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from dotenv import load_dotenv  # noqa: E402

load_dotenv(os.path.join(ROOT, '.env'))

CHECKS = [
    ('U1', 'same person (name + birthdate) with several student accounts',
     "SELECT LOWER(TRIM(a.last_name)) ln, LOWER(TRIM(a.first_name)) fn, a.date_of_birth bd, "
     "COUNT(DISTINCT a.student_user_id) n, GROUP_CONCAT(DISTINCT a.student_user_id ORDER BY a.student_user_id) accounts, "
     "GROUP_CONCAT(DISTINCT a.applicant_id ORDER BY a.applicant_id) applicants FROM applicants a "
     "WHERE a.date_of_birth IS NOT NULL GROUP BY ln, fn, bd HAVING n > 1"),
    ('U2', 'same e-mail on several student accounts',
     "SELECT LOWER(TRIM(email)) e, COUNT(*) n, GROUP_CONCAT(id ORDER BY id) ids FROM student_users GROUP BY e HAVING n > 1"),
    ('U3', 'same name + e-mail on several applications',
     "SELECT LOWER(TRIM(a.last_name)) ln, LOWER(TRIM(a.first_name)) fn, LOWER(TRIM(su.email)) e, COUNT(*) n, "
     "GROUP_CONCAT(a.applicant_id ORDER BY a.applicant_id) applicants, GROUP_CONCAT(DISTINCT a.application_status) statuses "
     "FROM applicants a JOIN student_users su ON su.id = a.student_user_id GROUP BY ln, fn, e HAVING n > 1"),
    ('U4a', 'student number on several student accounts',
     "SELECT old_student_id v, COUNT(*) n, GROUP_CONCAT(id ORDER BY id) ids FROM student_users "
     "WHERE old_student_id IS NOT NULL AND TRIM(old_student_id) <> '' GROUP BY v HAVING n > 1"),
    ('U4b', 'student number on applications of different accounts',
     "SELECT old_student_id v, COUNT(DISTINCT student_user_id) n, GROUP_CONCAT(DISTINCT student_user_id) accounts "
     "FROM applicants WHERE old_student_id IS NOT NULL AND TRIM(old_student_id) <> '' GROUP BY v HAVING n > 1"),
    ('U5a', 'control number on applications of different accounts',
     "SELECT control_number v, COUNT(DISTINCT student_user_id) n, GROUP_CONCAT(DISTINCT applicant_id) applicants "
     "FROM applicants WHERE control_number IS NOT NULL AND TRIM(control_number) <> '' GROUP BY v HAVING n > 1"),
    ('U5b', 'control number on several registration forms',
     "SELECT control_number v, COUNT(*) n, GROUP_CONCAT(id ORDER BY id) ids FROM registration_forms "
     "WHERE control_number IS NOT NULL AND TRIM(control_number) <> '' GROUP BY v HAVING n > 1"),
    ('U5c', 'control number issued twice (control_numbers)',
     "SELECT number v, COUNT(*) n, GROUP_CONCAT(id ORDER BY id) ids FROM control_numbers GROUP BY v HAVING n > 1"),
    ('U6', 'O.R. number on several payments',
     "SELECT TRIM(receipt_number) v, COUNT(*) n, GROUP_CONCAT(id ORDER BY id) payment_ids, "
     "GROUP_CONCAT(DISTINCT cashier_username) cashiers FROM payments "
     "WHERE receipt_number IS NOT NULL AND TRIM(receipt_number) <> '' GROUP BY v HAVING n > 1"),
    ('U7a', 'several registration forms for one student and term',
     "SELECT student_user_id, academic_term_id, COUNT(*) n, GROUP_CONCAT(id) ids FROM registration_forms "
     "GROUP BY student_user_id, academic_term_id HAVING n > 1"),
    ('U7b', 'several ACTIVE check-ins for one student and term (undone ones have active = NULL)',
     "SELECT student_user_id, academic_term_id, COUNT(*) n, GROUP_CONCAT(id) ids FROM enrollment_checkins "
     "WHERE active = 1 GROUP BY student_user_id, academic_term_id HAVING n > 1"),
    ('U7c', 'several term assessments for one student and term',
     "SELECT student_user_id, academic_term_id, COUNT(*) n, GROUP_CONCAT(id) ids FROM enrollment_assessments "
     "GROUP BY student_user_id, academic_term_id HAVING n > 1"),
    ('U7d', 'several voucher returns for one student and term',
     "SELECT student_id, school_year, semester, COUNT(*) n, GROUP_CONCAT(id) ids FROM voucher_returns "
     "GROUP BY student_id, school_year, semester HAVING n > 1"),
    ('U7e', 'several valid down payments for one student and term',
     "SELECT d.student_user_id, d.academic_term_id, COUNT(*) n, GROUP_CONCAT(d.payment_id) payment_ids FROM down_payments d "
     "WHERE d.status <> 'reversed' AND NOT EXISTS (SELECT 1 FROM payment_reversals r WHERE r.payment_id = d.payment_id) "
     "GROUP BY d.student_user_id, d.academic_term_id HAVING n > 1"),
    ('U7f', 'several active Student Assistant tags for one student and term',
     "SELECT student_user_id, academic_term_id, COUNT(*) n FROM student_assistants WHERE is_active = 1 "
     "GROUP BY student_user_id, academic_term_id HAVING n > 1"),
    ('U8', 'more than one active academic term',
     "SELECT COUNT(*) n, GROUP_CONCAT(id) ids FROM academic_terms WHERE is_active = 1 HAVING n > 1"),
]


def run(conn, limit=50):
    out = []
    cur = conn.cursor(dictionary=True)
    cur.execute("SET SESSION TRANSACTION READ ONLY")
    for cid, label, sql in CHECKS:
        try:
            cur.execute(sql)
            rows = cur.fetchall()
            out.append({'id': cid, 'check': label, 'groups': len(rows), 'rows': rows if limit is None else rows[:limit]})
        except Exception as e:                       # missing table/column on this server
            out.append({'id': cid, 'check': label, 'skipped': str(e)[:200]})
    cur.close()
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--json', action='store_true')
    a = ap.parse_args(argv)
    import mysql.connector
    conn = mysql.connector.connect(host=os.getenv('DB_HOST', 'localhost'), port=int(os.getenv('DB_PORT', '3306')),
                                   user=os.getenv('DB_USER', 'root'), password=os.getenv('DB_PASSWORD', ''),
                                   database=os.getenv('DB_NAME'))
    try:
        res = run(conn, limit=None if a.json else 50)
    finally:
        conn.rollback()
        conn.close()
    if a.json:
        print(json.dumps(res, default=str, indent=1))
    else:
        print('Database:', os.getenv('DB_NAME'), '(read-only; nothing is merged or deleted)')
        for r in res:
            if 'skipped' in r:
                print('%-4s %-62s skipped (%s)' % (r['id'], r['check'], r['skipped']))
                continue
            print('%-4s %-62s %d group(s)' % (r['id'], r['check'], r['groups']))
            for row in r['rows']:
                print('       ', {k: v for k, v in row.items()})
    return 0


if __name__ == '__main__':
    sys.exit(main())
