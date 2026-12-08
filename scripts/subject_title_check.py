"""Read-only (2026-12-H, CR-2): subjects with the SAME TITLE but DIFFERENT CODES across programs.

    python scripts/subject_title_check.py

Classes are matched by subject code only (spaces and case ignored), never by title. If two programs use different
codes for what is really one subject, a back subject in the other program is not found. This lists the candidates;
the Registrar decides. Nothing is changed.
"""
import os
import re
import sys
from collections import defaultdict

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from dotenv import load_dotenv  # noqa: E402

load_dotenv(os.path.join(ROOT, '.env'))


def title_key(title):
    return re.sub(r'[^A-Z0-9]+', ' ', (title or '').upper()).strip()


def groups(rows):
    """rows: (program code, subject code, title, units) -> {title key: {code key: [(program, code, title, units)]}} with 2+ codes."""
    from website.curriculum.service import normalize_code
    out = defaultdict(lambda: defaultdict(set))
    for program, code, title, units in rows:
        if title_key(title) and code:
            out[title_key(title)][normalize_code(code)].add((program or '-', code, (title or '').strip(), str(units)))
    return {t: {k: sorted(v) for k, v in c.items()} for t, c in out.items() if len(c) > 1}


def main():
    import mysql.connector
    conn = mysql.connector.connect(host=os.environ.get('DB_HOST', 'localhost'), port=int(os.environ.get('DB_PORT', '3306')),
                                   user=os.environ.get('DB_USER', 'root'), password=os.environ.get('DB_PASSWORD', ''),
                                   database=os.environ.get('DB_NAME'))
    cur = conn.cursor()
    cur.execute("SET SESSION TRANSACTION READ ONLY")
    cur.execute("SELECT DISTINCT p.program_code, cs.subject_code, cs.description, cs.units FROM curriculum_subjects cs "
                "JOIN curriculum_versions v ON v.id = cs.curriculum_version_id JOIN programs p ON p.program_id = v.program_id "
                "WHERE v.status IN ('active', 'archived')")
    found = groups(cur.fetchall())
    conn.close()
    print('%d title(s) with more than one code:' % len(found))
    for title in sorted(found):
        print('\n' + title)
        for items in found[title].values():
            for program, code, _, units in items:
                print('    %-10s %-14s %s units' % (program, code, units))


if __name__ == '__main__':
    main()
