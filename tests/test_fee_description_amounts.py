"""2026-12: Fee descriptions carry an editable amount.

The amount is the saved figure of the fee (e.g., the Tuition Fee of a program). It is shown
in the dropdown and pre-fills the Amount field of Add New Assessment, but it never rewrites
a fee rule or an official charge by itself: each rule keeps its own amount.
"""

import re
from decimal import Decimal

import pytest

from conftest import login_as, _uniq
from test_phase3_regform import flashes                                          # noqa: F401

PAGE = '/cashier/batch-assessment'
ADD = '/accounting/enrollment-finance/fee-descriptions'


@pytest.fixture()
def fee(dbx):
    name = 'Amount Fee ' + _uniq('x')[-6:]
    yield name
    dbx.x("DELETE FROM fee_descriptions WHERE name=%s", (name,))


def add(client, name, amount=None):
    data = {'name': name}
    if amount is not None:
        data['amount'] = amount
    client.post(ADD, data=data)
    return flashes(client)


def dropdown(page, name):
    sel = re.search(r'<select id="description".*?</select>', page, re.S).group(0)
    return re.search(r'<option value="%s"([^>]*)>' % re.escape(name), sel)


def test_accounting_adds_a_fee_with_its_amount(client, dbx, fee):
    login_as(client, 'accounting', name='Acct One')
    assert 'added to' in add(client, fee, '1250')
    row = dbx.one("SELECT amount, created_by FROM fee_descriptions WHERE name=%s", (fee,))
    assert row['amount'] == Decimal('1250.00') and row['created_by'] == 'Acct One'
    # the dropdown shows and carries the amount, so Add New Assessment can pre-fill it
    opt = dropdown(client.get(PAGE).get_data(as_text=True), fee)
    assert opt is not None and 'data-amount="1250.00"' in opt.group(1)
    # the fee description is listed with an editable amount
    assert 'value="1250"' in client.get(PAGE).get_data(as_text=True)
    log = dbx.one("SELECT details FROM finance_audit_log WHERE action='fee_description_add' AND details LIKE %s "
                  "ORDER BY id DESC LIMIT 1", ('%' + fee + '%',))
    assert '1250' in log['details']


def test_accounting_edits_the_saved_amount_and_it_is_audited(client, dbx, fee):
    login_as(client, 'accounting', name='Acct One')
    add(client, fee, '2000')
    fid = dbx.one("SELECT id FROM fee_descriptions WHERE name=%s", (fee,))['id']
    client.post(ADD + '/%d/amount' % fid, data={'amount': '2300'})
    assert 'is now' in flashes(client)
    assert dbx.one("SELECT amount FROM fee_descriptions WHERE id=%s", (fid,))['amount'] == Decimal('2300.00')
    assert 'data-amount="2300.00"' in dropdown(client.get(PAGE).get_data(as_text=True), fee).group(1)
    log = dbx.one("SELECT details FROM finance_audit_log WHERE action='fee_description_amount' AND details LIKE %s "
                  "ORDER BY id DESC LIMIT 1", ('%' + fee + '%',))
    assert '2000' in log['details'] and '2300' in log['details']


def test_amount_can_be_left_empty_or_zero_but_not_negative_or_fractional(client, dbx, fee):
    login_as(client, 'accounting', name='Acct One')
    add(client, fee)                                             # legacy call: no amount
    assert dbx.one("SELECT amount FROM fee_descriptions WHERE name=%s", (fee,))['amount'] == Decimal('0.00')
    fid = dbx.one("SELECT id FROM fee_descriptions WHERE name=%s", (fee,))['id']
    client.post(ADD + '/%d/amount' % fid, data={'amount': '500'})
    assert 'is now' in flashes(client)
    client.post(ADD + '/%d/amount' % fid, data={'amount': '-1'})
    assert 'cannot be negative' in flashes(client)
    client.post(ADD + '/%d/amount' % fid, data={'amount': '12.50'})
    assert 'whole number of pesos' in flashes(client)
    client.post(ADD + '/%d/amount' % fid, data={'amount': '0'})        # zero = "not set yet"
    assert 'is now' in flashes(client)
    assert dbx.one("SELECT amount FROM fee_descriptions WHERE id=%s", (fid,))['amount'] == Decimal('0.00')


def test_cashier_cannot_change_a_fee_amount(client, dbx, fee):
    login_as(client, 'accounting', name='Acct One')
    add(client, fee, '900')
    fid = dbx.one("SELECT id FROM fee_descriptions WHERE name=%s", (fee,))['id']
    login_as(client, 'cashier')
    client.post(ADD + '/%d/amount' % fid, data={'amount': '1'})
    assert 'Only accounting' in flashes(client)
    assert dbx.one("SELECT amount FROM fee_descriptions WHERE id=%s", (fid,))['amount'] == Decimal('900.00')


def test_migration_seed_uses_the_most_recent_rule_amount(dbx):
    from website.schema_migrations import FEE_DESCRIPTION_AMOUNT_SEED_SQL
    name = 'Seeded Amount ' + _uniq('s')[-6:]
    dbx.x("INSERT INTO fee_descriptions (name, amount, is_active, created_by) VALUES (%s, 0, 1, 'test')", (name,))
    dbx.x("INSERT INTO batch_assessments_log (description, amount, semester, course, year_level, scope, created_at) "
          "VALUES (%s, 800, '', 'None', '', '', '2025-01-01')", (name,))
    dbx.x("INSERT INTO batch_assessments_log (description, amount, semester, course, year_level, scope, created_at) "
          "VALUES (%s, 900, '', 'None', '', '', '2026-01-01')", (name,))
    try:
        dbx.x(FEE_DESCRIPTION_AMOUNT_SEED_SQL)
        assert dbx.one("SELECT amount FROM fee_descriptions WHERE name=%s", (name,))['amount'] == Decimal('900.00')
    finally:
        dbx.x("DELETE FROM batch_assessments_log WHERE description=%s", (name,))
        dbx.x("DELETE FROM fee_descriptions WHERE name=%s", (name,))
