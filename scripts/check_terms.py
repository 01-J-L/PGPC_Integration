"""Does every copy of the academic term agree? (2026-12-I, 3.4)

    python scripts/check_terms.py            # list every difference; changes nothing
    python scripts/check_terms.py --repair   # copy the active term to the faculty side again (website/terms.py); moves no student

Compared: academic_terms.is_active, system_settings (school_year, current_semester, term dates, school_year_history) and
grading_settings. Exit code: 0 = everything agrees (or was repaired), 1 = there are differences, 2 = error.
"""
import argparse
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from dotenv import load_dotenv  # noqa: E402

load_dotenv(os.path.join(ROOT, '.env'))


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--repair', action='store_true')
    args = ap.parse_args(argv)
    import mysql.connector
    from website import terms
    from website.timeutil import DB_TIME_ZONE
    conn = mysql.connector.connect(
        host=os.environ.get('DB_HOST', 'localhost'), port=int(os.environ.get('DB_PORT', '3306')),
        user=os.environ.get('DB_USER', 'root'), password=os.environ.get('DB_PASSWORD', ''),
        database=os.environ.get('DB_NAME'), time_zone=DB_TIME_ZONE)
    cur = conn.cursor(dictionary=True, buffered=True)
    try:
        found = terms.inconsistencies(cur)
        for line in found:
            print('- ' + line)
        if found and args.repair:
            t = terms.realign(cur, 'scripts/check_terms.py', 'system')
            found = terms.inconsistencies(cur)
            conn.commit()
            print('Repaired: the faculty side uses %s.' % terms.term_label(t))
            for line in found:
                print('- still: ' + line)
    except Exception as e:
        conn.rollback()
        print('%s: %s. Nothing was changed.' % (type(e).__name__, e))
        return 2
    finally:
        cur.close()
        conn.close()
    print('%d difference(s).' % len(found) if found else 'Every copy of the term agrees.')
    return 1 if found else 0


if __name__ == '__main__':
    sys.exit(main())
