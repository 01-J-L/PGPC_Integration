"""2026-12: Tuition on the Assessments page (4f), as changed by 2026-12-C (CR-1/CR-2): tuition is
units x rate per unit and no longer a fee rule.

Originally: Tuition is BUILT IN on the Assessments page.

Accounting does not have to create a "Tuition" fee description: it is always in the
Assessment Description dropdown, and its amount is set per rule (Padre Garcia vs
Non-Padre Garcia, per program/term). Fee descriptions can also be deleted, not only
hidden.
"""

import re
from decimal import Decimal

import pytest

from conftest import login_as, _uniq
from test_phase3_regform import world, student_in, create, flashes               # noqa: F401
from test_phase4_finance import enroll_and_assess, summ                          # noqa: F401

PAGE = '/cashier/batch-assessment'
ADD = '/accounting/enrollment-finance/fee-descriptions'


def dropdown_options(page):
    sel = re.search(r'<select id="description".*?</select>', page, re.S).group(0)
    return re.findall(r'<option value="([^"]*)"', sel)


def add_fd(client, name, amount='0'):
    client.post(ADD, data={'name': name, 'amount': amount})
    return flashes(client)


def rule_form(description, amount='9000', scope='garciano', year='2026-2027',
              semester='2nd Semester', course='', level=''):
    return {'description': description, 'total_amount': amount, 'academic_year': year,
            'semester': semester, 'scope': scope, 'course': course, 'year_level': level}


@pytest.fixture()
def made(dbx):
    rules = []
    yield rules
    for rid in rules:
        dbx.x("DELETE FROM batch_assessments_log WHERE id=%s", (rid,))
    dbx.x("DELETE FROM fee_descriptions WHERE name LIKE %s", ('Builtin Test%',))


def test_tuition_is_not_a_fee_rule_any_more(client, dbx, made):
    """2026-12-C (CR-2) supersedes the 'built-in Tuition' of 4f: tuition is units x rate per unit
    (Tuition per Unit), so it is not offered in the dropdown and a tuition fee rule is refused."""
    login_as(client, 'accounting', name='Acct One')
    page = client.get(PAGE).get_data(as_text=True)
    assert not [o for o in dropdown_options(page) if 'tuition' in o.lower()]
    assert 'id="tuition-not-a-fee"' in page and '/accounting/enrollment-finance/tuition-per-unit' in page
    from website.finance import service as finance
    with pytest.raises(finance.FinanceError, match='Tuition is computed from units'):
        finance.check_fee_description('Tuition Fee')
    client.post(PAGE, data=rule_form('Tuition Fee', scope='garciano', year='2099-2100'))
    assert 'Tuition is computed from units. Set it in Tuition per Unit.' in flashes(client)
    assert dbx.one("SELECT id FROM batch_assessments_log WHERE description='Tuition Fee' "
                   "AND target_year='2099-2100'") is None


def test_garciano_and_non_garciano_have_their_own_rate_per_unit(client, dbx, made):
    """2026-12-C (CR-1): the Garciano / Non-Garciano difference is now a rate per unit each."""
    login_as(client, 'accounting', name='Acct One')
    for res, rate in (('resident', '300'), ('non_resident', '400')):
        client.post('/accounting/enrollment-finance/tuition-per-unit/add',
                    data={'residency': res, 'rate_per_unit': rate, 'academic_year': '2098-2099', 'semester': 'All',
                          'program_id': 'All'})
    rows = dbx.q("SELECT residency, rate_per_unit FROM tuition_unit_rates WHERE academic_year='2098-2099' "
                 "AND is_active=1 ORDER BY residency")
    assert [(r['residency'], str(r['rate_per_unit'])) for r in rows] == [('resident', '300.00'), ('non_resident', '400.00')]
    # a second active rate for the same target is refused
    client.post('/accounting/enrollment-finance/tuition-per-unit/add',
                data={'residency': 'resident', 'rate_per_unit': '350', 'academic_year': '2098-2099'})
    assert 'already exists' in flashes(client)


def test_other_fees_still_add_to_each_residency_tuition(app, client, dbx, world, made):
    """The reminder: a separate tuition per residency does not split the other fees.

    Both Garciano and non-Garciano students get their own tuition AND every other matching
    assessment fee, combined into the same one term assessment as before."""
    def rule(desc, amount, scope='all'):
        made.append(dbx.x(
            "INSERT INTO batch_assessments_log (description, amount, target_year, semester, course, year_level, scope) "
            "VALUES (%s,%s,'2026-2027','1st Semester',%s,'1st Year',%s)",
            (desc, amount, world['title'], scope)))
    rule('Tuition Fee', 9000, 'garciano')
    rule('Tuition Fee', 12000, 'non_garciano')
    rule('Registration Fee', 500)
    rule('Miscellaneous Fee', 1000)

    for resident, tuition in ((True, Decimal('9000.00')), (False, Decimal('12000.00'))):
        s = student_in(dbx, world, section='1A')
        if not resident:
            dbx.x("UPDATE applicants SET permanent_address_city_municipality='Lipa City' "
                  "WHERE applicant_id=%s", (s['applicant_id'],))
        login_as(client, 'registrar', name='Reg One')
        fid = create(client, s, world['t1'])
        client.post('/admin/registration/forms/%d/finalize' % fid)
        enroll_and_assess(dbx, s, world['t1'])

        charges = dbx.q("SELECT description, total_amount FROM assessments WHERE student_id=%s ORDER BY id",
                        (s['applicant_id'],))
        tuition_charges = [(r['description'], r['total_amount']) for r in charges
                           if 'tuition' in r['description'].lower()]
        assert tuition_charges == [('Tuition Fee', tuition)]
        assert {r['description']: r['total_amount'] for r in charges}['Registration Fee'] == Decimal('500.00')
        assert {r['description']: r['total_amount'] for r in charges}['Miscellaneous Fee'] == Decimal('1000.00')

        sm = summ(app, s, world)
        assert sm['tuition'] == tuition
        assert ('Registration Fee', Decimal('500.00')) in sm['other_items']
        assert ('Miscellaneous Fee', Decimal('1000.00')) in sm['other_items']
        assert sm['total_assessment'] == sm['tuition'] + sm['other_charges']


def test_adding_tuition_to_fee_descriptions_is_refused(client, dbx):
    login_as(client, 'accounting', name='Acct One')
    # a legacy "tuition" row may already be seeded from old assessments; adding is still refused
    before = dbx.one("SELECT COUNT(*) n FROM fee_descriptions WHERE LOWER(name) LIKE '%tuition%'")['n']
    assert 'Tuition is computed from units' in add_fd(client, 'Tuition Fee')
    after = dbx.one("SELECT COUNT(*) n FROM fee_descriptions WHERE LOWER(name) LIKE '%tuition%'")['n']
    assert after == before


def test_a_legacy_tuition_row_can_be_hidden(client, dbx, made):
    """2026-12-C (CR-2): a legacy tuition description is retired, so hiding it is allowed now."""
    name = 'Builtin Test Tuition ' + _uniq('t')[-5:]
    dbx.x("INSERT INTO fee_descriptions (name, amount, is_active, created_by) VALUES (%s, 0, 1, 'test')", (name,))
    fid = dbx.one("SELECT id FROM fee_descriptions WHERE name=%s", (name,))['id']
    login_as(client, 'accounting', name='Acct One')
    client.post(ADD + '/%d/hide' % fid)
    assert dbx.one("SELECT is_active FROM fee_descriptions WHERE id=%s", (fid,))['is_active'] == 0


def test_delete_removes_only_the_dropdown_name(client, dbx, made):
    name = 'Builtin Test Fee ' + _uniq('d')[-5:]
    login_as(client, 'accounting', name='Acct One')
    add_fd(client, name, '300')
    fid = dbx.one("SELECT id FROM fee_descriptions WHERE name=%s", (name,))['id']
    rid = dbx.x("INSERT INTO batch_assessments_log (description, amount, semester, course, year_level, scope) "
                "VALUES (%s, 300, '', '', '', '')", (name,))
    made.append(rid)

    client.post(ADD + '/%d/delete' % fid)
    assert 'was deleted' in flashes(client)
    assert dbx.one("SELECT id FROM fee_descriptions WHERE id=%s", (fid,)) is None
    assert dbx.one("SELECT description FROM batch_assessments_log WHERE id=%s", (rid,))['description'] == name
    assert dbx.one("SELECT COUNT(*) n FROM finance_audit_log WHERE action='fee_description_delete' "
                   "AND details LIKE %s", ('%' + name + '%',))['n'] == 1


def test_cashier_cannot_delete_a_fee_description(client, dbx, made):
    name = 'Builtin Test Cashier ' + _uniq('c')[-5:]
    dbx.x("INSERT INTO fee_descriptions (name, amount, is_active, created_by) VALUES (%s, 0, 1, 'test')", (name,))
    fid = dbx.one("SELECT id FROM fee_descriptions WHERE name=%s", (name,))['id']
    login_as(client, 'cashier')
    client.post(ADD + '/%d/delete' % fid)
    assert 'Only accounting' in flashes(client)
    assert dbx.one("SELECT id FROM fee_descriptions WHERE id=%s", (fid,)) is not None
