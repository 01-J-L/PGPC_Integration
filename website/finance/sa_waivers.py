"""2026-12-E (CR-3a): a Student Assistant does not pay the miscellaneous fees of the term.

"Miscellaneous fee" = every NON-tuition charge of the term assessment (decision of 2026-12-06:
the same split the receipt uses - what a Garciano pays beyond tuition prints as MISC FEE). The
tuition stays payable; the down payment was already waived (student_assistants.py).

How (never edits or deletes a charge):
* each misc charge gets a 'Waiver' credit (payments row, remark SA_WAIVER_REMARK) of what is not
  yet covered by other credits on it, recorded in sa_fee_waivers and finance_audit_log;
* untagging the SA reverses those credits with contra entries (payment_reversals), audited.

Forward only (master prompt rule 2.4): the waiver is applied automatically only to assessments
generated AFTER the deployment (system_settings cr3_effective_from, set by migration 0030) - when
the assessment is generated/regenerated for an SA, or when a student whose assessment is that
recent is tagged. Older assessments are listed by preview() and applied by Accounting one student
(or a selected batch) at a time with apply_for_students().
"""

from datetime import datetime
from decimal import Decimal

from sqlalchemy import text

from website import db

SA_WAIVER_REMARK = 'SA - Misc Fee waived'
APPLY_ROLES = ('accounting',)
ZERO = Decimal('0.00')


class SaWaiverError(Exception):
    def __init__(self, *messages):
        self.messages = [m for m in messages if m]
        super().__init__('; '.join(self.messages))


def _svc():
    from website.finance import service
    return service


def ready():
    from website.schema_guard import table_exists
    return table_exists('sa_fee_waivers')


def enabled():
    from website import feature_flags
    return feature_flags.enabled('cr3a_sa_misc_waiver') and ready()


def effective_from():
    """The deployment time of the CR-3 rules (None before migration 0030: nothing automatic)."""
    from website import feature_flags  # noqa: F401
    try:
        value = db.session.execute(text("SELECT setting_value FROM system_settings WHERE setting_key = 'cr3_effective_from'")).scalar()
        return datetime.strptime(str(value)[:19], '%Y-%m-%d %H:%M:%S') if value else None
    except Exception:
        return None


def is_after_deployment(ea):
    eff = effective_from()
    return eff is not None and ea is not None and ea.generated_at is not None and ea.generated_at >= eff


def misc_charge_rows(ea):
    """[(assessment_id, description, amount)] of the non-tuition charges of a term assessment."""
    svc = _svc()
    ids = [i.assessment_id for i in ea.items if not svc.is_tuition(i.description)]
    if not ids:
        return []
    rows = svc._q("SELECT id, description, total_amount FROM assessments WHERE id IN :ids ORDER BY id", ids=ids)
    return [(r[0], r[1], svc.money(r[2])) for r in rows]


def plan_lines(charges, credits_on, waived_on):
    """Pure. charges: [(id, description, amount)], credits_on / waived_on: {id: Decimal}.
    What still has to be waived on each misc charge = amount - every credit already on it (an
    active SA waiver included), never below 0 - so a waiver never exceeds the charge it waives
    and applying twice adds nothing. [{'assessment_id', 'description', 'amount', 'credits', 'already_waived', 'waive'}]"""
    out = []
    for cid, desc, amount in charges:
        credits = credits_on.get(cid, ZERO)
        out.append({'assessment_id': cid, 'description': desc, 'amount': amount, 'credits': credits,
                    'already_waived': waived_on.get(cid, ZERO), 'waive': max(amount - credits, ZERO)})
    return out


def _active_waivers(student_user_id, term_id):
    from website.models import SaFeeWaiver
    return SaFeeWaiver.query.filter_by(student_user_id=student_user_id, academic_term_id=term_id, status='active') \
        .order_by(SaFeeWaiver.id).all()


def plan(student_user_id, term_id):
    """Read-only: the misc charges of the student's term assessment and what would be waived."""
    svc = _svc()
    from website.models import EnrollmentAssessment
    ea = EnrollmentAssessment.query.filter_by(student_user_id=student_user_id, academic_term_id=term_id).first()
    if ea is None:
        return None, []
    charges = misc_charge_rows(ea)
    ids = [c[0] for c in charges]
    credits_on = {}
    if ids:
        for r in svc._q("SELECT p.assessment_id, COALESCE(SUM(p.amount_paid), 0) FROM payments p "
                        "LEFT JOIN payment_reversals rv ON rv.reversal_payment_id = p.id "
                        "LEFT JOIN payments o ON o.id = rv.payment_id "
                        "WHERE p.assessment_id IN :ids AND COALESCE(o.payment_method, p.payment_method) IN ('Discount', 'Voucher', 'Waiver') "
                        "GROUP BY p.assessment_id", ids=ids):
            credits_on[r[0]] = svc.money(r[1])
    waived_on = {}
    for w in (_active_waivers(student_user_id, term_id) if ready() else []):
        waived_on[w.assessment_id] = waived_on.get(w.assessment_id, ZERO) + svc.money(w.amount)
    return ea, plan_lines(charges, credits_on, waived_on)


def credits_on_locked(assessment_id):
    """Credits (discount / voucher / waiver, net of reversals) on ONE charge, read with a locking read
    so the latest committed rows are seen (2026-12-G, BUG-G04)."""
    svc = _svc()
    rows = svc._q("SELECT p.amount_paid FROM payments p "
                  "LEFT JOIN payment_reversals rv ON rv.reversal_payment_id = p.id "
                  "LEFT JOIN payments o ON o.id = rv.payment_id "
                  "WHERE p.assessment_id = :a AND COALESCE(o.payment_method, p.payment_method) IN ('Discount', 'Voucher', 'Waiver') "
                  "FOR UPDATE", a=assessment_id).fetchall()
    return sum((svc.money(r[0]) for r in rows), ZERO)


def apply(actor, student_user_id, term_id, source='auto'):
    """Record the SA Waiver credits still missing for the student's term. Locks the student (one
    run at a time, so a double click never waives twice). Returns the total waived now."""
    svc = _svc()
    from website.models import SaFeeWaiver
    from website.finance.student_assistants import is_student_assistant
    from website.timeutil import now_ph, today_ph
    if not enabled():
        return ZERO
    app = svc._q("SELECT MAX(applicant_id) FROM applicants WHERE student_user_id = :s", s=student_user_id).scalar()
    if app is None:
        return ZERO
    svc._q("SELECT applicant_id FROM applicants WHERE applicant_id = :a FOR UPDATE", a=app)
    if not is_student_assistant(student_user_id, term_id):
        raise SaWaiverError('This student is not a Student Assistant for that term.')
    sa_id = db.session.execute(text("SELECT id FROM student_assistants WHERE student_user_id = :s AND academic_term_id = :t "
                                    "AND is_active = 1"), {'s': student_user_id, 't': term_id}).scalar()
    ea, lines = plan(student_user_id, term_id)
    total = ZERO
    for ln in lines:
        if ln['waive'] <= 0:
            continue
        # 2026-12-G (BUG-G04): re-read the charge and its credits with LOCKING reads. plan() used plain
        # SELECTs, which under REPEATABLE READ still show the snapshot from before a concurrent apply
        # (second Accounting tab, tag + apply at once) was committed - that would waive the fee twice.
        charge = svc._q("SELECT student_id, total_amount FROM assessments WHERE id = :a FOR UPDATE",
                        a=ln['assessment_id']).mappings().first()
        if charge is None:
            continue
        owner = charge['student_id']
        ln['amount'], ln['credits'] = svc.money(charge['total_amount']), credits_on_locked(ln['assessment_id'])
        ln['waive'] = max(ln['amount'] - ln['credits'], ZERO)
        if ln['waive'] <= 0:
            continue
        res = svc._q("INSERT INTO payments (student_id, assessment_id, amount_paid, payment_date, payment_method, remark, cashier_username) "
                     "VALUES (:s, :a, :amt, :d, 'Waiver', :r, :c)", s=owner, a=ln['assessment_id'], amt=ln['waive'],
                     d=today_ph(), r=SA_WAIVER_REMARK, c=actor.name)
        db.session.add(SaFeeWaiver(student_user_id=student_user_id, academic_term_id=term_id, student_assistant_id=sa_id,
                                   assessment_id=ln['assessment_id'], payment_id=res.lastrowid, amount=ln['waive'],
                                   status='active', source=source, created_by=actor.name, created_at=now_ph()))
        svc.resync_assessment(ln['assessment_id'])
        total += ln['waive']
        svc._audit('sa_misc_waiver', actor, applicant_id=owner, payment_id=res.lastrowid, ea_id=ea.id if ea else None,
                   details={'term_id': term_id, 'charge_id': ln['assessment_id'], 'charge': ln['description'],
                            'charge_amount': ln['amount'], 'credits_before': ln['credits'], 'waived': ln['waive'],
                            'source': source, 'rule': 'CR-3a: Student Assistant - miscellaneous fee not charged'})
    db.session.flush()
    return total


def apply_if_automatic(actor, student_user_id, term_id):
    """Hook for new data: waive automatically when the student is an SA and the term assessment was
    generated after the deployment. Never raises (a hook never breaks the action it follows)."""
    try:
        if not enabled():
            return ZERO
        from website.finance.student_assistants import is_student_assistant
        from website.models import EnrollmentAssessment
        if not is_student_assistant(student_user_id, term_id):
            return ZERO
        ea = EnrollmentAssessment.query.filter_by(student_user_id=student_user_id, academic_term_id=term_id).first()
        if not is_after_deployment(ea):
            return ZERO
        return apply(actor, student_user_id, term_id, source='auto')
    except SaWaiverError:
        return ZERO


def reverse_all(actor, student_user_id, term_id, reason):
    """Untagging: reverse every active SA waiver of the student's term with a contra entry (the
    waiver row stays), audited. Returns the total reversed."""
    svc = _svc()
    from website.models import PaymentReversal
    from website.timeutil import now_ph, today_ph
    if not ready():
        return ZERO
    total = ZERO
    for w in _active_waivers(student_user_id, term_id):
        if svc._q("SELECT 1 FROM payment_reversals WHERE payment_id = :p", p=w.payment_id).fetchone():
            w.status = 'reversed'          # already reversed by hand in the payment history
            continue
        p = svc._q("SELECT student_id, assessment_id, amount_paid FROM payments WHERE id = :p FOR UPDATE",
                   p=w.payment_id).mappings().first()
        if not p:
            continue
        amt = svc.money(p['amount_paid'])
        res = svc._q("INSERT INTO payments (student_id, assessment_id, amount_paid, payment_date, payment_method, remark, receipt_number, cashier_username) "
                     "VALUES (:s, :a, :amt, :d, 'Reversal', :r, NULL, :c)", s=p['student_id'], a=p['assessment_id'], amt=-amt,
                     d=today_ph(), r=('Reversal of #%s' % w.payment_id)[:100], c=actor.name)
        db.session.add(PaymentReversal(payment_id=w.payment_id, reversal_payment_id=res.lastrowid,
                                       reason=('SA untagged: ' + (reason or ''))[:255], reversed_by=actor.name,
                                       reversed_role=actor.role, reversed_at=now_ph()))
        w.status, w.reversal_payment_id, w.reversed_by, w.reversed_at = 'reversed', res.lastrowid, actor.name, now_ph()
        w.reverse_reason = (reason or '')[:255]
        svc.resync_assessment(p['assessment_id'])
        total += amt
        svc._audit('sa_misc_waiver_reversed', actor, applicant_id=p['student_id'], payment_id=w.payment_id,
                   details={'term_id': term_id, 'charge_id': p['assessment_id'], 'amount': amt,
                            'reversal_payment_id': res.lastrowid, 'reason': reason,
                            'note': 'Student Assistant tag removed: the miscellaneous fee is owed again.'})
    db.session.flush()
    return total


def preview(term_id):
    """Read-only report (Accounting): every active SA of the term whose miscellaneous fees are not
    (fully) waived yet, with the current balance, the balance after the waiver and the difference."""
    svc = _svc()
    from website.finance.student_assistants import rows as sa_rows
    out = []
    if not term_id:
        return out
    for r in sa_rows(term_id, include_inactive=False):
        ea, lines = plan(r['student_user_id'], term_id)
        waive = sum((ln['waive'] for ln in lines), ZERO)
        if ea is None or waive <= 0:
            continue
        s = svc.summary(r['student_user_id'], term_id)
        current, previous = svc.money(s['remaining']), svc.money(s['previous_balance'])
        term_due = max(current - previous, ZERO)
        new_balance = previous + max(term_due - waive, ZERO)
        out.append({'student_user_id': r['student_user_id'], 'applicant_id': r['applicant_id'],
                    'name': '%s, %s' % (r.get('last_name') or '', r.get('first_name') or ''),
                    'student_number': r.get('old_student_id') or r.get('control_number') or '',
                    'lines': [ln for ln in lines if ln['waive'] > 0], 'waive': waive,
                    'current_balance': current, 'new_balance': new_balance, 'difference': current - new_balance,
                    'unapplied_after': max(waive - term_due, ZERO),
                    'generated_at': ea.generated_at, 'after_deployment': is_after_deployment(ea)})
    out.sort(key=lambda x: x['name'].lower())
    return out


def apply_for_students(actor, term_id, student_user_ids):
    """Accounting-triggered apply for existing data (one student or a selected batch)."""
    if (actor.role or '').strip().lower() not in APPLY_ROLES:
        raise SaWaiverError('Only Accounting can apply the Student Assistant waiver to existing assessments.')
    if not enabled():
        raise SaWaiverError('The Student Assistant miscellaneous-fee waiver is switched off or migration 0030 has not run.')
    done = {}
    for suid in student_user_ids:
        done[int(suid)] = apply(actor, int(suid), int(term_id), source='accounting_apply')
    return done
