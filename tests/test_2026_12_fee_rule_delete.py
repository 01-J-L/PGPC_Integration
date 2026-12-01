"""2026-12: Fee Rules can be deleted, not only deactivated.

A rule that was never applied is removed for good (audited). A rule already used on an
official charge is financial history, so it can only be deactivated.
"""

import pytest

from conftest import login_as, make_student, _uniq
from test_phase3_regform import flashes                                          # noqa: F401

PAGE = '/cashier/batch-assessment'
DELETE = PAGE + '/delete/%d'


@pytest.fixture()
def rule(dbx):
    rid = dbx.x(
        "INSERT INTO batch_assessments_log (description, amount, target_year, semester, course, "
        "year_level, scope, student_count, created_at, is_active) "
        "VALUES (%s, 1200, '2026-2027', '2nd Semester', 'All', 'All', 'All', 0, NOW(), 1)",
        ('Delete Test ' + _uniq('r')[-5:],))
    yield rid
    dbx.x("DELETE FROM assessments WHERE batch_id=%s", (rid,))
    dbx.x("DELETE FROM batch_assessments_log WHERE id=%s", (rid,))


def test_accounting_deletes_an_unused_fee_rule(client, dbx, rule):
    login_as(client, 'accounting', name='Acct One')
    client.post(DELETE % rule, data={'action': 'delete'})
    assert 'was deleted' in flashes(client)
    assert dbx.one("SELECT id FROM batch_assessments_log WHERE id=%s", (rule,)) is None
    assert dbx.one("SELECT COUNT(*) n FROM finance_audit_log WHERE action='fee_rule_delete' "
                   "AND details LIKE %s", (f'%"id": {rule}%',))['n'] == 1


def test_inactive_rule_can_still_be_deleted(client, dbx, rule):
    dbx.x("UPDATE batch_assessments_log SET is_active=0 WHERE id=%s", (rule,))
    login_as(client, 'accounting', name='Acct One')
    client.post(DELETE % rule, data={'action': 'delete'})
    assert 'was deleted' in flashes(client)
    assert dbx.one("SELECT id FROM batch_assessments_log WHERE id=%s", (rule,)) is None


def test_a_rule_already_on_a_charge_cannot_be_deleted(client, dbx, rule):
    s = make_student(dbx, {'title': 'Delete Test Program'})
    dbx.x("INSERT INTO assessments (student_id, description, total_amount, amount_paid, balance, "
          "status, created_at, batch_id) VALUES (%s, 'Delete Test Fee', 1200, 0, 1200, 'unpaid', NOW(), %s)",
          (s['applicant_id'], rule))
    login_as(client, 'accounting', name='Acct One')
    client.post(DELETE % rule, data={'action': 'delete'})
    assert 'cannot be deleted' in flashes(client)
    assert 'Deactivate it instead' in flashes(client)
    assert dbx.one("SELECT id FROM batch_assessments_log WHERE id=%s", (rule,)) is not None


def test_cashier_cannot_delete_a_fee_rule(client, dbx, rule):
    login_as(client, 'cashier')
    client.post(DELETE % rule, data={'action': 'delete'})
    assert 'Only accounting' in flashes(client)
    assert dbx.one("SELECT id FROM batch_assessments_log WHERE id=%s", (rule,)) is not None


def test_deactivate_still_works_with_the_new_action_field(client, dbx, rule):
    login_as(client, 'accounting', name='Acct One')
    client.post(DELETE % rule, data={'action': 'deactivate', 'reason': 'test cleanup'})
    assert 'deactivated' in flashes(client)
    assert dbx.one("SELECT is_active FROM batch_assessments_log WHERE id=%s", (rule,))['is_active'] == 0
