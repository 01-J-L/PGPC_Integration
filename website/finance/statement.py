"""Statement of Account (2026-11 audit, Phase 8).

Built only from the ledger the rest of Accounting uses (assessments = charges,
payments = money received, credits and reversal contra entries), so the totals
here always match the payment and assessment screens:

    Net       = Previous balance + Charges - Discounts - Payments + Adjustments
    Remaining = max(Net, 0); Unapplied credit = max(-Net, 0)   (2026-12: never negative)

* Previous balance: every charge and payment dated BEFORE `date_from`.
* Charges: assessments created in the period.
* Discounts: Discount / Voucher credits in the period.
* Payments: VALID money received in the period (positive, not reversed, not a
  reversal entry, not a credit). Verified and unverified are reported apart.
* Adjustments: a reversed payment and its reversal entry. When both fall in the
  period they cancel out (0); a reversal of an older payment shows here.

Nothing is computed from the cached assessments.balance column.
"""

import csv
import io
from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import bindparam, text

from website import db
from website.finance.service import CREDIT_METHODS, money, payment_rows

ZERO = Decimal('0.00')
PAYMENT_STATUSES = ('Paid', 'Partially Paid', 'Unpaid', 'No Charges', 'Credit Balance')
CLASSIFICATION_CHOICES = (('', 'All'), ('regular', 'Regular'), ('irregular', 'Irregular'))


def _d(value):
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    try:
        return datetime.strptime(str(value)[:10], '%Y-%m-%d').date()
    except ValueError:
        return None


def parse_date(value):
    """'YYYY-MM-DD' -> date, or None for empty/invalid input."""
    return _d(value) if value else None


def classify_payment(p):
    """'payment' | 'credit' | 'reversed' | 'reversal' for a finance.payment_rows() row."""
    if p.get('is_reversal'):
        return 'reversal'
    if p.get('is_reversed'):
        return 'reversed'
    if p.get('category_method') in CREDIT_METHODS or p.get('payment_method') in CREDIT_METHODS:
        return 'credit'
    return 'payment'


def build_entries(charges, payments):
    """Chronological ledger lines. Each line: date, kind, reference, description,
    debit (charge), credit (payment/credit), effect (signed effect on the balance),
    verified (bool or None), valid (counts in collections)."""
    out = []
    for c in charges:
        amt = money(c['total_amount'])
        out.append({'date': _d(c['created_at']), 'kind': 'charge', 'reference': 'Charge #%s' % c['id'],
                    'description': c['description'], 'debit': amt, 'credit': ZERO, 'effect': amt,
                    'verified': None, 'valid': True, 'sort': (0, c['id'])})
    for p in payments:
        amt = money(p['amount_paid'])
        kind = classify_payment(p)
        ref = ('O.R. %s' % p['receipt_number']) if p.get('receipt_number') else 'Payment #%s' % p['id']
        desc = p.get('remark') or p.get('payment_method') or 'Payment'
        if kind == 'reversal':
            desc = 'Reversal entry' + (' - %s' % p['remark'] if p.get('remark') else '')
        line = {'date': _d(p['payment_date']), 'kind': kind, 'reference': ref, 'description': desc,
                'debit': ZERO, 'credit': amt, 'effect': -amt, 'method': p.get('payment_method'),
                'verified': (p.get('verification') == 'verified') if kind == 'payment' else None,
                'valid': kind == 'payment' and amt > 0, 'cashier': p.get('cashier_username'),
                'payment_id': p['id'], 'sort': (1, p['id'])}
        if amt < 0:          # a contra entry adds back to the balance
            line['debit'], line['credit'] = -amt, ZERO
        out.append(line)
    out.sort(key=lambda e: (e['date'] or date.min, e['sort']))
    return out


def summarize(entries, date_from=None, date_to=None):
    """Totals of one student's ledger lines for the period (dates inclusive)."""
    t = {'previous_balance': ZERO, 'charges': ZERO, 'discounts': ZERO, 'payments': ZERO,
         'verified_payments': ZERO, 'unverified_payments': ZERO, 'adjustments': ZERO, 'remaining': ZERO,
         'unapplied_credit': ZERO, 'lines': [], 'payment_count': 0}
    for e in entries:
        d = e['date']
        if date_from and d and d < date_from:
            t['previous_balance'] += e['effect']
            continue
        if date_to and d and d > date_to:
            continue
        t['lines'].append(e)
        if e['kind'] == 'charge':
            t['charges'] += e['debit']
        elif e['kind'] == 'credit':
            t['discounts'] += -e['effect']
        elif e['kind'] == 'payment':
            if e['credit'] > 0:
                t['payments'] += e['credit']
                t['payment_count'] += 1
                t['verified_payments' if e['verified'] else 'unverified_payments'] += e['credit']
            else:
                t['adjustments'] += e['effect']
        else:                                   # reversed original / reversal entry
            t['adjustments'] += e['effect']
    # 2026-12 fix: the remaining balance is never negative; an excess is an unapplied credit
    t['net'] = (t['previous_balance'] + t['charges'] - t['discounts'] - t['payments'] + t['adjustments'])
    t['remaining'] = t['net'] if t['net'] > 0 else ZERO
    t['unapplied_credit'] = -t['net'] if t['net'] < 0 else ZERO
    t['status'] = payment_status(t)
    return t


def payment_status(t):
    owed = t['previous_balance'] + t['charges']
    credit = t.get('unapplied_credit', ZERO) > 0 or t['remaining'] < 0
    if owed <= 0 and t['payments'] == 0 and t['discounts'] == 0:
        return 'Credit Balance' if credit else 'No Charges'
    if credit:
        return 'Credit Balance'
    if t['remaining'] == 0:
        return 'Paid'
    if t['payments'] > 0 or t['discounts'] > 0:
        return 'Partially Paid'
    return 'Unpaid'


def _charges(applicant_ids):
    if not applicant_ids:
        return []
    stmt = text("SELECT id, student_id, description, total_amount, created_at FROM assessments WHERE student_id IN :aids "
                "ORDER BY created_at, id").bindparams(bindparam('aids', expanding=True))
    return [dict(r) for r in db.session.execute(stmt, {'aids': list(applicant_ids)}).mappings()]


def student_statement(applicant_ids, date_from=None, date_to=None):
    entries = build_entries(_charges(applicant_ids), payment_rows(list(applicant_ids)))
    return summarize(entries, date_from, date_to)


# ---------------------------------------------------------------------------
# list of statements (filters)
# ---------------------------------------------------------------------------

def search_students(filters):
    """Latest application of every student account (or stand-alone application) that
    matches the filters. filters: q, academic_year, semester, course, year_level, residency
    ('' | 'garciano' | 'non_garciano'), classification ('' | 'regular' | 'irregular')."""
    sql = """
        SELECT a.applicant_id, a.student_user_id, a.first_name, a.last_name, a.middle_name, a.old_student_id,
               a.control_number, a.program_choice, a.enrollment_year_level, a.enrollment_semester,
               a.academic_year, a.application_status
        FROM applicants a
        WHERE a.application_status IN ('Enrolled', 'Enrolling', 'Eligible for Enrollment', 'Dropped', 'Not Enrolled', 'Passed')
          AND (a.student_user_id IS NULL OR a.applicant_id = (
                SELECT MAX(a2.applicant_id) FROM applicants a2 WHERE a2.student_user_id = a.student_user_id))
    """
    params = {}
    for key, col in (('academic_year', 'a.academic_year'), ('semester', 'a.enrollment_semester'),
                     ('course', 'a.program_choice'), ('year_level', 'a.enrollment_year_level')):
        if filters.get(key):
            sql += f" AND TRIM({col}) = TRIM(:{key})"
            params[key] = filters[key]
    # 2026-12-D (F12): Garciano / Non-Garciano - the single rule of website/garciano.py
    from website.garciano import garciano_filter_sql
    sql += garciano_filter_sql(filters.get('residency') or '', 'a')
    # Regular / Irregular: the classification of the student's latest registration form that is
    # not cancelled (the same column the Irregular Students Masterlist reads). A student with no
    # registration form yet is neither, so they show only under "All".
    cls = {'regular': 'Regular', 'irregular': 'Irregular'}.get(filters.get('classification') or '')
    if cls:
        sql += """ AND (SELECT f.classification FROM registration_forms f
                        JOIN academic_terms t ON t.id = f.academic_term_id
                        WHERE f.status <> 'cancelled'
                          AND (f.applicant_id = a.applicant_id
                               OR (a.student_user_id IS NOT NULL AND f.student_user_id = a.student_user_id))
                        ORDER BY t.year_name DESC, t.semester DESC, f.id DESC LIMIT 1) = :classification"""
        params['classification'] = cls
    q = (filters.get('q') or '').strip()
    if q:
        sql += """ AND (a.old_student_id LIKE :q OR a.control_number LIKE :q OR CONCAT(a.last_name, ', ', a.first_name) LIKE :q
                   OR CONCAT(a.first_name, ' ', a.last_name) LIKE :q
                   OR EXISTS (SELECT 1 FROM control_numbers cn WHERE cn.student_user_id = a.student_user_id AND cn.number LIKE :q)
                   OR EXISTS (SELECT 1 FROM payments px JOIN applicants ax ON ax.applicant_id = px.student_id
                              WHERE px.receipt_number LIKE :q
                                AND (ax.applicant_id = a.applicant_id OR (a.student_user_id IS NOT NULL AND ax.student_user_id = a.student_user_id))))"""
        params['q'] = '%' + q.replace('%', r'\%').replace('_', r'\_') + '%'
    sql += " ORDER BY a.last_name, a.first_name LIMIT 2000"
    return [dict(r) for r in db.session.execute(text(sql), params).mappings()]


def applicant_ids_for(student):
    if student.get('student_user_id'):
        return [r[0] for r in db.session.execute(text("SELECT applicant_id FROM applicants WHERE student_user_id = :s"),
                                                 {'s': student['student_user_id']})]
    return [student['applicant_id']]


def statements(filters):
    """[(student, totals)] for the list page, after the payment-status filter.

    2026-12 perf: the page used to run ~5 queries per student (applicant ids, charges,
    payments). The charges and payments of every listed student are loaded once here."""
    df, dt = parse_date(filters.get('date_from')), parse_date(filters.get('date_to'))
    want = filters.get('payment_status') or ''
    students = search_students(filters)
    if not students:
        return []
    suids = [st['student_user_id'] for st in students if st.get('student_user_id')]
    ids_by_suid = {}
    if suids:
        stmt = text("SELECT student_user_id, applicant_id FROM applicants WHERE student_user_id IN :s") \
            .bindparams(bindparam('s', expanding=True))
        for r in db.session.execute(stmt, {'s': suids}).mappings():
            ids_by_suid.setdefault(r['student_user_id'], []).append(r['applicant_id'])
    all_ids = set()
    for st in students:
        st['_applicant_ids'] = ids_by_suid.get(st.get('student_user_id')) or [st['applicant_id']]
        all_ids.update(st['_applicant_ids'])
    charges_by, payments_by = {}, {}
    for c in _charges(sorted(all_ids)):
        charges_by.setdefault(c['student_id'], []).append(c)
    for p in payment_rows(sorted(all_ids)):
        payments_by.setdefault(p['student_id'], []).append(p)
    rows = []
    for st in students:
        ids = st['_applicant_ids']
        t = summarize(build_entries([c for aid in ids for c in charges_by.get(aid, [])],
                                    [p for aid in ids for p in payments_by.get(aid, [])]), df, dt)
        if want and t['status'] != want:
            continue
        if (df or dt) and not t['lines'] and t['previous_balance'] == 0:
            continue                 # nothing in the period
        rows.append((st, t))
    return rows


def grand_totals(rows):
    keys = ('previous_balance', 'charges', 'discounts', 'payments', 'verified_payments', 'unverified_payments',
            'adjustments', 'remaining', 'unapplied_credit')
    return {k: sum((t[k] for _, t in rows), ZERO) for k in keys}


def display_ids(st):
    """(student number, control number or '') - the control number only when it
    is a different value, so one ID is never shown twice (round 2, 5.3)."""
    sid = (st.get('old_student_id') or '').strip()
    cno = (st.get('control_number') or '').strip()
    if not sid:
        return cno, ''
    return sid, (cno if cno and cno.upper() != sid.upper() else '')


def to_csv(rows):
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(['PADRE GARCIA POLYTECHNIC COLLEGE - Statement of Account'])
    w.writerow(['Student No.', 'Control No.', 'Name', 'Program', 'Year Level', 'Semester', 'Academic Year',
                'Previous Balance', 'Charges', 'Discounts', 'Payments (valid)', 'Verified', 'Unverified',
                'Adjustments', 'Remaining Balance', 'Unapplied Credit', 'Payment Status'])
    for st, t in rows:
        w.writerow(list(display_ids(st)) + [
                    '%s, %s' % (st.get('last_name') or '', st.get('first_name') or ''), st.get('program_choice') or '',
                    st.get('enrollment_year_level') or '', st.get('enrollment_semester') or '', st.get('academic_year') or '',
                    t['previous_balance'], t['charges'], t['discounts'], t['payments'], t['verified_payments'],
                    t['unverified_payments'], t['adjustments'], t['remaining'], t['unapplied_credit'], t['status']])  # noqa: E501
    g = grand_totals(rows)
    w.writerow(['', '', 'TOTAL', '', '', '', '', g['previous_balance'], g['charges'], g['discounts'], g['payments'],
                g['verified_payments'], g['unverified_payments'], g['adjustments'], g['remaining'], g['unapplied_credit'], ''])
    return buf.getvalue()
