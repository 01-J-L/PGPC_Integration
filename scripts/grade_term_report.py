"""Read-only (2026-12-H, CR-6): which existing class-record scores get a term from migration 0035, and which do not.

    python scripts/grade_term_report.py [--details]

Run it on the copy of production before the deployment. Rows listed as "not certain" stay as they are; right
after the deployment the administrator says which term they belong to on Faculty -> Grade Submission.
"""
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from dotenv import load_dotenv  # noqa: E402

load_dotenv(os.path.join(ROOT, '.env'))


def main():
    import mysql.connector
    from website.grading.linking import analyse, reasons
    conn = mysql.connector.connect(host=os.environ.get('DB_HOST', 'localhost'), port=int(os.environ.get('DB_PORT', '3306')),
                                   user=os.environ.get('DB_USER', 'root'), password=os.environ.get('DB_PASSWORD', ''),
                                   database=os.environ.get('DB_NAME'))
    cur = conn.cursor()
    cur.execute("SET SESSION TRANSACTION READ ONLY")
    cur.execute("START TRANSACTION READ ONLY")
    res = analyse(cur)
    print('Score rows: %d   term is certain: %d   not certain: %d'
          % (len(res['links']) + len(res['uncertain']), len(res['links']), len(res['uncertain'])))
    for why, n in reasons(res['uncertain']).most_common():
        print('  %5d  %s' % (n, why))
    if '--details' in sys.argv and res['uncertain']:
        cur.execute("SELECT id, full_name FROM users")
        users = dict(cur.fetchall())
        cur.execute("SELECT id, subject_code FROM subjects")
        subjects = dict(cur.fetchall())
        groups = {}
        for _, f, s, why in res['uncertain']:
            groups[(users.get(f), subjects.get(s), why)] = groups.get((users.get(f), subjects.get(s), why), 0) + 1
        for (t, s, why), n in sorted(groups.items(), key=str):
            print('    %s | %s | %d row(s) | %s' % (t, s, n, why))
    conn.rollback()
    conn.close()


if __name__ == '__main__':
    main()
