"""F9 (2026-12-D): prove that no existing student changes Garciano / Non-Garciano group.

Before this round the rule was ``'padre garcia' in permanent_address_city_municipality.lower()``
(5 places). It is now ONE helper (website/garciano.py) that reads the PSGC address
(applicant_addresses) when there is one and falls back to the same text test. This script compares,
for EVERY applicant, the old text rule with the new helper (Python) and with the new SQL condition
used by the Statement of Account filter. Read-only.

    python scripts/check_garciano_parity.py            # uses DB_* from .env (run it on the production COPY)
    python scripts/check_garciano_parity.py --details  # list the students that would flip

Exit code 0 = no student flips; 1 = at least one flips (listed).
"""

import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from dotenv import load_dotenv  # noqa: E402

load_dotenv(os.path.join(ROOT, '.env'))


def main(argv=None):
    argv = argv if argv is not None else sys.argv[1:]
    from website import create_app, db
    from sqlalchemy import text
    from website.garciano import is_garciano, text_rule, garciano_sql, address_row
    app = create_app()
    with app.app_context():
        rows = db.session.execute(text(
            "SELECT a.applicant_id, a.last_name, a.first_name, a.permanent_address_city_municipality, "
            + garciano_sql('a') + " AS sql_rule FROM applicants a ORDER BY a.applicant_id")).mappings().all()
        flips = []
        for r in rows:
            old = text_rule(r['permanent_address_city_municipality'])
            new_py = is_garciano(dict(r), address=address_row(r['applicant_id']))
            new_sql = bool(r['sql_rule'])
            if not (old == new_py == new_sql):
                flips.append((r['applicant_id'], r['last_name'], r['first_name'], r['permanent_address_city_municipality'],
                              old, new_py, new_sql))
        garciano = sum(1 for r in rows if text_rule(r['permanent_address_city_municipality']))
        print('Applicants checked: %d (Garciano by the old rule: %d, Non-Garciano: %d)'
              % (len(rows), garciano, len(rows) - garciano))
        if flips:
            print('RESULT: FAILED - %d applicant(s) would change group' % len(flips))
            if '--details' in argv:
                for f in flips:
                    print('  #%s %s, %s | city=%r | old=%s helper=%s sql=%s' % f)
            return 1
        print('RESULT: PASSED - no applicant changes Garciano / Non-Garciano group')
        return 0


if __name__ == '__main__':
    sys.exit(main())
