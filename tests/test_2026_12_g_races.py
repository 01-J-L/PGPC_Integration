"""2026-12-G races against MySQL/MariaDB (DB_NAME must end with _test). NOT runnable without a server.

Each thread first does a plain read - that fixes its REPEATABLE READ snapshot exactly as a real
request does (the route loads the term / student before the service takes its row lock) - then
both start the money action together. Before the fix the second thread passed its re-check on the
stale snapshot and credited twice.
"""
import threading
from decimal import Decimal as D

from sqlalchemy import text

from test_phase3_regform import world, student_in, create, flashes                  # noqa: F401  (fixtures)
from test_phase4_finance import A, enroll_and_assess
from test_2026_12_unit_tuition_voucher import misc, set_rate, finalized_form, new_token, fin  # noqa: F401


def _race(app, actions):
    gate, results = threading.Barrier(len(actions)), []

    def go(fn):
        with app.app_context():
            from website import db
            try:
                db.session.execute(text("SELECT COUNT(*) FROM payments")).scalar()     # snapshot BEFORE the race
                gate.wait()
                fn()
                db.session.commit()
                results.append('ok')
            except Exception as e:                       # FinanceError, IntegrityError...
                db.session.rollback()
                results.append(type(e).__name__ + ': ' + str(e)[:80])
            finally:
                db.session.remove()
    threads = [threading.Thread(target=go, args=(fn,)) for fn in actions]
    for t in threads:
        t.start()
    for t in threads:
        t.join(30)
    return results


def test_g04_two_cashiers_return_the_same_voucher(app, client, dbx, world, misc):
    set_rate(app, world, 'resident', 300)
    s = finalized_form(client, dbx, world)
    enroll_and_assess(dbx, s, world['t1'])
    t1, t2 = new_token(), new_token()                                    # two tabs / two cashiers
    res = _race(app, [lambda: fin().apply_voucher(A('Cash One', 'cashier'), s['applicant_id'], world['t1'], token=t1),
                      lambda: fin().apply_voucher(A('Cash Two', 'cashier'), s['applicant_id'], world['t1'], token=t2)])
    assert res.count('ok') == 1, res
    assert dbx.one("SELECT COUNT(*) n FROM voucher_returns WHERE student_id=%s", (s['applicant_id'],))['n'] == 1
    assert dbx.one("SELECT COUNT(*) n FROM payments WHERE student_id=%s AND payment_method='Voucher'",
                   (s['applicant_id'],))['n'] == 1


def test_g05_org_discount_double_click(app, client, dbx, world, misc):
    set_rate(app, world, 'resident', 300)
    s = finalized_form(client, dbx, world)
    enroll_and_assess(dbx, s, world['t1'])
    dbx.x("INSERT INTO organization_discounts (name, discount_amount) VALUES (%s, 500)", ('G05 Band ' + str(s['applicant_id']),))
    org = dbx.one("SELECT id, name FROM organization_discounts WHERE name=%s", ('G05 Band ' + str(s['applicant_id']),))
    act = lambda who: fin().apply_organization_discount(A(who, 'cashier'), s['applicant_id'], org['id'], '500', org['name'])  # noqa: E731
    res = _race(app, [lambda: act('Cash One'), lambda: act('Cash Two')])
    assert res.count('ok') == 1, res
    assert dbx.one("SELECT COUNT(*) n FROM payments WHERE student_id=%s AND payment_method='Discount'",
                   (s['applicant_id'],))['n'] == 1
