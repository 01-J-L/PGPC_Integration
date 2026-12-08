"""Automatic term change (2026-12-H, CR-7). Run by a timer, never by a page request.

    python scripts/advance_term.py            # open the term whose start date has come, if any
    python scripts/advance_term.py --dry-run  # say what it would do, change nothing

Does nothing unless an administrator turned "Automatic term change" ON (Academic Term page). Safe to run
many times a day, on several servers, and after downtime: every run locks the term rows and a term is
opened by date at most once. Setup: deploy/pgpc-advance-term.service and .timer (or the cron line in them).

Exit code: 0 = nothing to do or term opened, 1 = refused (invalid dates) or an error.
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
    ap.add_argument('--dry-run', action='store_true')
    args = ap.parse_args(argv)
    import mysql.connector
    from website import terms
    from website.timeutil import DB_TIME_ZONE, now_ph
    conn = mysql.connector.connect(
        host=os.environ.get('DB_HOST', 'localhost'), port=int(os.environ.get('DB_PORT', '3306')),
        user=os.environ.get('DB_USER', 'root'), password=os.environ.get('DB_PASSWORD', ''),
        database=os.environ.get('DB_NAME'), time_zone=DB_TIME_ZONE)
    cur = conn.cursor(dictionary=True, buffered=True)
    try:
        status, message = terms.advance(cur)
        if args.dry_run:
            conn.rollback()
        else:
            conn.commit()
    except Exception as e:
        conn.rollback()
        status, message = 'error', '%s: %s. Nothing was changed.' % (type(e).__name__, e)
    finally:
        cur.close()
        conn.close()
    print('%s [%s%s] %s' % (now_ph().strftime('%Y-%m-%d %H:%M'), status, ', dry run' if args.dry_run else '', message))
    return 1 if status in ('refused', 'error') else 0


if __name__ == '__main__':
    sys.exit(main())
