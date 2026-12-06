"""2026-12-F follow-ups to round E, without MySQL.

BUG-F01: revising a cash payment saved the corrected payment WITHOUT an O.R. number - the Revise
dialog never asked for one and the route never passed it to finance.revise_payment (which already
accepted it and checks it through _payment_input: duplicate check + receipt_number_guards).
"""
import datetime as dt
from decimal import Decimal as D

from flask import render_template


def _row(pid, method, amount='1000.00'):
    return {'id': pid, 'payment_date': dt.date(2026, 12, 6), 'receipt_number': '0012345', 'description': 'Tuition Fee',
            'payment_method': method, 'category_method': method, 'amount_paid': D(amount),
            'cashier_username': 'Cashier One', 'is_reversed': False, 'is_reversal': False}


def _table(app, rows):
    with app.test_request_context('/'):
        return render_template('finance/_payments_table.html', payment_history=rows, user_role='accounting',
                               user_name='Accounting One', student={'applicant_id': 77}, submission_token='a' * 32)


def _revise_form(html, pid):
    start = html.index('/revise/%d"' % pid)
    return html[start:html.index('</form>', start)]


def test_bug_f01_revise_dialog_asks_for_the_new_or_on_cash_only(app):
    html = _table(app, [_row(1, 'Cash'), _row(2, 'Voucher')])
    cash, voucher = _revise_form(html, 1), _revise_form(html, 2)
    assert 'name="receipt_number"' in cash and 'O.R. no. of the corrected payment' in cash
    # a voucher/discount credit never has an O.R.: no prompt (the hidden field stays blank)
    assert 'O.R. no. of the corrected payment' not in voucher


def test_bug_f01_route_passes_the_receipt_number_to_the_service(app, monkeypatch):
    from website.finance import service as finance
    from website import db
    seen = {}
    monkeypatch.setattr(finance, '_payment', lambda pid, lock=True: {'student_id': 77, 'amount_paid': D('1000.00')})

    def fake_revise(actor, payment_id, amount, reason, token=None, receipt_number=None):
        seen.update(payment_id=payment_id, amount=amount, reason=reason, receipt_number=receipt_number, role=actor.role)
        return 99
    monkeypatch.setattr(finance, 'revise_payment', fake_revise)
    monkeypatch.setattr(db.session, 'commit', lambda: None)
    c = app.test_client()
    with c.session_transaction() as s:
        s['user_role'], s['user_name'] = 'cashier', 'Cashier One'
    r = c.post('/cashier/payment/77/revise/5', data={'amount': '900', 'reason': 'typo in amount',
                                                     'receipt_number': ' 0012399 '})
    assert r.status_code in (302, 303)
    assert seen == {'payment_id': 5, 'amount': '900', 'reason': 'typo in amount', 'receipt_number': ' 0012399 ',
                    'role': 'cashier'}   # trimming + duplicate/guard checks happen in _payment_input


def test_bug_f01_route_still_works_without_a_receipt_number(app, monkeypatch):
    from website.finance import service as finance
    from website import db
    seen = {}
    monkeypatch.setattr(finance, '_payment', lambda pid, lock=True: {'student_id': 77, 'amount_paid': D('1000.00')})
    monkeypatch.setattr(finance, 'revise_payment',
                        lambda actor, pid, amount, reason, token=None, receipt_number=None: seen.setdefault('rn', receipt_number) or 99)
    monkeypatch.setattr(db.session, 'commit', lambda: None)
    c = app.test_client()
    with c.session_transaction() as s:
        s['user_role'], s['user_name'] = 'accounting', 'Accounting One'
    c.post('/cashier/payment/77/revise/5', data={'amount': '900', 'reason': 'voucher correction'})
    assert seen['rn'] is None
