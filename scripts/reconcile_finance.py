"""Read-only finance reconciliation (2026-12-E, master prompt section 4.4). Every query is a SELECT.

Run against the CLONE (pgpc_qa) before and after a test (e.g. deleting a student), save both
outputs and diff them:

    python scripts/reconcile_finance.py                       # every term, every date
    python scripts/reconcile_finance.py --term-id 7 --from 2026-11-01 --to 2026-12-31
    python scripts/reconcile_finance.py --json > before.json   # machine-readable, for diffing

Checks
  R1  collections by day and by cashier = sum of valid payments (VALID_COLLECTION_WHERE), and the
      day total = the sum of its cashiers (same definition as Cashier > Collections)
  R2  per student and term: summary()['remaining'] (the SOA balance) = total assessment - valid
      payments - credits (+ previous balance), recomputed independently from the ledger rows
  R3  vouchers <= the tuition they cover; waivers <= the charge they waive; no negative balance
      unless an unapplied credit / refund explains it
  R4  O.R. numbers: duplicates (must be none) and gaps in numeric runs, with the reason when known
      (reversed payment, deleted student in deleted_student_archive)
Exit code 1 when a check fails (useful in a deploy smoke test).
"""

import argparse
import json
import os
import re
import sys
from collections import defaultdict
from decimal import Decimal

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from dotenv import load_dotenv  # noqa: E402

load_dotenv(os.path.join(ROOT, '.env'))

ZERO = Decimal('0.00')
CREDITS = ('Discount', 'Voucher', 'Waiver')


def _d(v):
    return Decimal(str(v or 0)).quantize(Decimal('0.01'))


def collections(q, date_from, date_to):
    from website.finance.service import VALID_COLLECTION_WHERE
    where, params = ["1=1"], {}
    if date_from:
        where.append("DATE(p.payment_date) >= :df"); params['df'] = date_from
    if date_to:
        where.append("DATE(p.payment_date) <= :dt"); params['dt'] = date_to
    rows = q(f"SELECT DATE(p.payment_date) d, COALESCE(p.cashier_username, '') c, COUNT(*) n, SUM(p.amount_paid) t "
             f"FROM payments p WHERE {' AND '.join(where)} AND {VALID_COLLECTION_WHERE} GROUP BY d, c ORDER BY d, c", **params)
    by_day, by_cashier, out = defaultdict(lambda: ZERO), defaultdict(lambda: ZERO), []
    for r in rows:
        by_day[str(r[0])] += _d(r[3]); by_cashier[r[1]] += _d(r[3])
        out.append({'date': str(r[0]), 'cashier': r[1], 'count': int(r[2]), 'total': _d(r[3])})
    totals = {str(k): v for k, v in by_day.items()}
    # the same totals through the application's own function, day by day (must match)
    from website.finance.service import collection_totals
    mismatches = []
    for day, total in totals.items():
        app_total = collection_totals(day, day)['total']
        if app_total != total:
            mismatches.append({'date': day, 'sql': total, 'collection_totals': app_total})
    return {'rows': out, 'by_day': totals, 'by_cashier': dict(by_cashier),
            'grand_total': sum(totals.values(), ZERO), 'mismatches': mismatches}


def balances(q, term_id):
    from website.finance import service
    terms = [term_id] if term_id else [r[0] for r in q("SELECT id FROM academic_terms ORDER BY id")]
    problems, checked = [], 0
    for t in terms:
        suids = [r[0] for r in q("SELECT DISTINCT student_user_id FROM enrollment_assessments WHERE academic_term_id = :t", t=t)]
        for suid in suids:
            s = service.summary(suid, t)
            checked += 1
            ea = s['assessment']
            ids = [i.assessment_id for i in ea.items] if ea else []
            if not ids:
                continue
            charges = {r[0]: _d(r[1]) for r in q("SELECT id, total_amount FROM assessments WHERE id IN :ids", ids=ids)}
            pays = q("SELECT p.assessment_id, COALESCE(o.payment_method, p.payment_method) m, SUM(p.amount_paid) FROM payments p "
                     "LEFT JOIN payment_reversals rv ON rv.reversal_payment_id = p.id LEFT JOIN payments o ON o.id = rv.payment_id "
                     "WHERE p.assessment_id IN :ids GROUP BY p.assessment_id, m", ids=ids)
            credits = sum((_d(r[2]) for r in pays if r[1] in CREDITS), ZERO)
            money = sum((_d(r[2]) for r in pays if r[1] not in CREDITS), ZERO)
            total = sum(charges.values(), ZERO)
            independent = max(total - credits - money, ZERO) + _d(s['previous_balance'])
            # an excess (overpayment) is an unapplied credit, never a negative balance
            if _d(s['remaining']) != independent and not (_d(s['unapplied_credit']) > 0):
                problems.append({'student_user_id': suid, 'term_id': t, 'soa_remaining': _d(s['remaining']),
                                 'ledger': independent, 'total_assessment': total, 'credits': credits, 'payments': money})
            if _d(s['remaining']) < 0:
                problems.append({'student_user_id': suid, 'term_id': t, 'negative_balance': _d(s['remaining'])})
    return {'checked': checked, 'problems': problems}


def caps(q):
    out = []
    for r in q("SELECT p.id, p.assessment_id, p.payment_method, p.amount_paid, a.total_amount, a.description FROM payments p "
               "JOIN assessments a ON a.id = p.assessment_id WHERE p.payment_method IN ('Voucher', 'Waiver') AND p.amount_paid > 0 "
               "AND NOT EXISTS (SELECT 1 FROM payment_reversals r WHERE r.payment_id = p.id)"):
        if _d(r[3]) > _d(r[4]):
            out.append({'payment_id': r[0], 'charge_id': r[1], 'method': r[2], 'credit': _d(r[3]), 'charge': _d(r[4]),
                        'description': r[5]})
    # vouchers above the TUITION of their term account (sum over the tuition charges)
    for r in q("SELECT ee.id, SUM(CASE WHEN p.payment_method = 'Voucher' THEN p.amount_paid ELSE 0 END) v "
               "FROM payments p JOIN enrollment_assessment_items ei ON ei.assessment_id = p.assessment_id "
               "JOIN enrollment_assessments ee ON ee.id = ei.enrollment_assessment_id "
               "WHERE p.payment_method = 'Voucher' AND NOT EXISTS (SELECT 1 FROM payment_reversals r WHERE r.payment_id = p.id) "
               "GROUP BY ee.id"):
        tuition = _d(q("SELECT COALESCE(SUM(a.total_amount), 0) FROM enrollment_assessment_items ei JOIN assessments a "
                       "ON a.id = ei.assessment_id WHERE ei.enrollment_assessment_id = :e AND LOWER(a.description) LIKE '%%tuition%%'",
                       e=r[0]).scalar())
        if _d(r[1]) > tuition:
            out.append({'enrollment_assessment_id': r[0], 'vouchers': _d(r[1]), 'tuition': tuition})
    return out


def receipts(q):
    rows = q("SELECT receipt_number, COUNT(*) n, GROUP_CONCAT(id ORDER BY id) ids FROM payments "
             "WHERE receipt_number IS NOT NULL AND TRIM(receipt_number) <> '' GROUP BY receipt_number HAVING n > 1")
    dups = [{'receipt_number': r[0], 'count': int(r[1]), 'payment_ids': r[2]} for r in rows]
    nums = sorted({int(r[0]) for r in q("SELECT receipt_number FROM payments WHERE receipt_number REGEXP '^[0-9]{1,12}$'")})
    reversed_ors = {int(r[0]) for r in q("SELECT p.receipt_number FROM payments p JOIN payment_reversals r ON r.payment_id = p.id "
                                         "WHERE p.receipt_number REGEXP '^[0-9]{1,12}$'")}
    archived = set()
    try:
        for (payload,) in q("SELECT payload FROM deleted_student_archive"):
            for p in (json.loads(payload or '{}').get('payments') or []):
                rn = str(p.get('receipt_number') or '')
                if re.fullmatch(r'[0-9]{1,12}', rn):
                    archived.add(int(rn))
    except Exception:
        pass
    gaps = []
    for a, b in zip(nums, nums[1:]):
        if 1 < b - a <= 50:                    # inside one booklet run; larger jumps are new booklets
            missing = list(range(a + 1, b))
            gaps.append({'from': a, 'to': b, 'missing': missing,
                         'explained_by_deleted_student': [m for m in missing if m in archived]})
    return {'duplicates': dups, 'gaps': gaps, 'reversed_receipts': len(reversed_ors), 'numeric_receipts': len(nums)}


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--term-id', type=int)
    ap.add_argument('--from', dest='date_from')
    ap.add_argument('--to', dest='date_to')
    ap.add_argument('--json', action='store_true')
    a = ap.parse_args(argv)
    from website import create_app, db
    from sqlalchemy import text
    app = create_app()
    with app.app_context():
        def q(sql, **params):
            from sqlalchemy import bindparam
            stmt = text(sql)
            for k, v in params.items():
                if isinstance(v, (list, tuple, set)):
                    stmt = stmt.bindparams(bindparam(k, expanding=True))
            return db.session.execute(stmt, params)
        db.session.execute(text("SET SESSION TRANSACTION READ ONLY"))
        result = {'database': os.getenv('DB_NAME'), 'collections': collections(q, a.date_from, a.date_to),
                  'balances': balances(q, a.term_id), 'caps': caps(q), 'receipts': receipts(q)}
        db.session.rollback()
    failed = bool(result['collections']['mismatches'] or result['balances']['problems'] or result['caps']
                  or result['receipts']['duplicates'])
    if a.json:
        print(json.dumps(result, default=str, indent=1))
    else:
        c = result['collections']
        print('Database:', result['database'])
        print('R1 collections: %d day(s), grand total %s, %d mismatch(es) vs collection_totals()'
              % (len(c['by_day']), c['grand_total'], len(c['mismatches'])))
        for cashier, total in sorted(c['by_cashier'].items()):
            print('     %-40s %14s' % (cashier or '(no cashier)', total))
        b = result['balances']
        print('R2 balances: %d student-term(s) checked, %d problem(s)' % (b['checked'], len(b['problems'])))
        for p in b['problems'][:30]:
            print('    ', p)
        print('R3 caps: %d voucher/waiver above its charge' % len(result['caps']))
        for p in result['caps'][:30]:
            print('    ', p)
        r = result['receipts']
        print('R4 O.R. numbers: %d duplicate(s), %d gap run(s) (%d numeric receipts, %d reversed)'
              % (len(r['duplicates']), len(r['gaps']), r['numeric_receipts'], r['reversed_receipts']))
        for d in r['duplicates'][:30]:
            print('     DUP', d)
        for g in r['gaps'][:30]:
            print('     GAP', g)
        print('RESULT:', 'FAIL' if failed else 'OK')
    return 1 if failed else 0


if __name__ == '__main__':
    sys.exit(main())
