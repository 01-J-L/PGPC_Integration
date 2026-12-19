"""2026-12-E change requests - the pure rules and the new pages, without MySQL.

CR-1 unit limit precedence + validation, CR-3b back subjects + voucher coverage, CR-3a waiver
plan, CR-4 receipt geometry / SpellNumber / labels, feature flags, migrations, and template
rendering of every new page. The MySQL scenarios are in tests/test_2026_12_e_change_requests.py.
"""
import datetime as dt
from decimal import Decimal as D
from types import SimpleNamespace as NS

import pytest
from flask import render_template, session


@pytest.fixture()
def flags_on(monkeypatch):
    """Every flag at its default (ON) - the unit tests have no database to read flags from."""
    from website import feature_flags
    state = {k: True for k in feature_flags.FLAGS}
    monkeypatch.setattr(feature_flags, 'enabled', lambda k: state[k])
    return state


# =============================================================================== feature flags
def test_flags_default_on_when_the_database_cannot_be_read(app):
    from website import feature_flags as ff
    with app.app_context():
        off = {'h1_student_edit_extended', 'h6_grade_submission', 'h7_automatic_term',      # 2026-12-H, decision D9
               'student_self_section_change'}                                           # security review 2026-12-18 (H-4)
        assert {k for k in ff.FLAGS if not ff.enabled(k)} == off
        assert ff.enabled_many(*ff.FLAGS) == {k: k not in off for k in ff.FLAGS}
        assert ff.setting('receipt_officer_name') == 'NICKY JANE A. SOLIS'
        assert ff.setting('receipt_treasurer_name') == 'RONNIE J. BOLAÑOS'
        assert ff.setting('receipt_treasurer_title') == 'MUNICIPAL TREASURER'
        assert ff.setting('regform_max_units_upper_bound') == '60'
    with pytest.raises(KeyError):
        ff.save('not_a_flag', '1')


# =============================================================================== CR-1
def test_cr1_precedence_program_then_term_then_default(flags_on):
    from website.registration.service import configured_max_units
    prog, term = NS(max_units=40), NS(max_units=30)
    assert configured_max_units(prog, term) == (D('40'), 'program')
    assert configured_max_units(NS(max_units=None), term) == (D('30'), 'term')        # blank program -> term
    assert configured_max_units(NS(max_units=0), NS(max_units=None)) == (D('26'), 'default')
    assert configured_max_units(None, None) == (D('26'), 'default')
    flags_on['cr1_program_max_units'] = False                                          # switched off -> old rule
    assert configured_max_units(prog, term) == (D('30'), 'term')


@pytest.mark.parametrize('raw, expected', [('26', D('26.0')), ('27.5', D('27.5')), (' 40 ', D('40.0')), (60, D('60.0'))])
def test_cr1_valid_limits(raw, expected):
    from website.registration.service import validate_max_units
    assert validate_max_units(raw, D('60')) == expected


@pytest.mark.parametrize('raw, message', [('', 'Enter the maximum'), ('abc', 'not a number'), ('0', 'greater than 0'),
                                          ('-3', 'greater than 0'), ('61', 'more than 60'), ('26.3', 'half units'),
                                          ('NaN', 'greater than 0'), ('1e3', 'more than 60')])
def test_cr1_invalid_limits(raw, message):
    from website.registration.service import RegformError, validate_max_units
    with pytest.raises(RegformError) as e:
        validate_max_units(raw, D('60'))
    assert message in ' '.join(e.value.messages)


def test_cr1_limit_never_below_the_units_on_the_form():
    from website.registration.service import RegformError, validate_max_units
    with pytest.raises(RegformError) as e:
        validate_max_units('20', D('60'), at_least=D('21'), at_least_label='the units already on this form')
    assert 'below 21' in e.value.messages[0] and 'already on this form' in e.value.messages[0]
    assert validate_max_units('21', D('60'), at_least=D('21')) == D('21.0')


def test_cr1_program_and_term_limits_are_whole_units(app):
    from website.auth import _unit_limit_from_form
    with app.app_context():
        assert _unit_limit_from_form('40') == (40, None)
        assert _unit_limit_from_form('', allow_blank=True) == (None, None)
        assert _unit_limit_from_form('26.5')[1] == 'Use whole units (for example 26 or 40).'
        assert 'not a number' in _unit_limit_from_form('x')[1]
        assert 'more than 60' in _unit_limit_from_form('99')[1]
        assert _unit_limit_from_form('')[1] == 'Enter the maximum number of units.'


# =============================================================================== CR-3b back subjects
def test_cr3b_one_definition_of_back_and_advanced():
    from website.registration.back_subjects import line_kind
    assert line_kind('curriculum', 1, 1, 2, 1) == 'back'                # earlier year
    assert line_kind('curriculum', 2, 1, 2, 2) == 'back'                # earlier semester, same year
    assert line_kind('back_subject', 2, 2, 2, 2) == 'back'              # flagged when added
    assert line_kind('added', 3, 1, 2, 2) == 'advanced'
    assert line_kind('curriculum', 2, 2, 2, 2) == ''


def test_cr3b_split_units_advanced_counts_as_normal():
    from website.registration.back_subjects import split_units
    lines = [{'source': 'curriculum', 'year_level': 2, 'semester': 1, 'units': 3, 'subject_code': 'B201'} for _ in range(6)]
    lines.append({'source': 'back_subject', 'year_level': 1, 'semester': 2, 'units': 3, 'subject_code': 'A103'})
    lines.append({'source': 'added', 'year_level': 3, 'semester': 1, 'units': D('1.5'), 'subject_code': 'C301'})
    sp = split_units(lines, 2, 1)
    assert sp == {'normal_units': D('19.5'), 'back_units': D('3'), 'back_codes': ['A103']}


def _form(lines, year=2, sem=1):
    return NS(year_level=year, semester=sem, lines=[NS(**ln) for ln in lines])


def test_cr3b_voucher_covers_normal_subjects_only(flags_on):
    from website.finance.service import voucher_amount_for, voucher_coverage
    # the master prompt's example: 6 normal subjects (18 units) + 1 back subject (3 units), rate X = 300
    lines = [dict(source='curriculum', year_level=2, semester=1, units=3, subject_code='N%d' % i) for i in range(6)]
    lines.append(dict(source='back_subject', year_level=1, semester=2, units=3, subject_code='BK1'))
    items = [NS(rate_per_unit=D('300'), description='Tuition Fee (21 units x P300.00)')]
    cov = voucher_coverage(_form(lines), items, D('6300'))
    assert cov['rule'] == 'normal_subjects_only' and cov['covered_tuition'] == D('5400.00')
    assert cov['back_tuition'] == D('900.00') and cov['back_units'] == D('3') and cov['back_codes'] == ['BK1']
    assert voucher_amount_for(D('6300'), D('0'), cov['covered_tuition']) == D('5400.00')
    # a discount already on the tuition: never more than what is left of the tuition
    assert voucher_amount_for(D('6300'), D('1200'), cov['covered_tuition']) == D('5100.00')


def test_cr3b_regular_and_switched_off_get_the_full_tuition(flags_on):
    from website.finance.service import voucher_coverage
    lines = [dict(source='curriculum', year_level=1, semester=1, units=3, subject_code='N1')]
    items = [NS(rate_per_unit=D('300'), description='Tuition Fee')]
    assert voucher_coverage(_form(lines, 1, 1), items, D('900'))['covered_tuition'] == D('900.00')
    assert voucher_coverage(None, items, D('900'))['rule'] == 'full_tuition'          # no regform
    back = lines + [dict(source='back_subject', year_level=1, semester=1, units=3, subject_code='B')]
    flags_on['cr3b_irregular_voucher'] = False
    assert voucher_coverage(_form(back, 1, 1), items, D('1800'))['covered_tuition'] == D('1800.00')


def test_cr3b_only_back_subjects_means_no_voucher(flags_on):
    from website.finance.service import voucher_amount_for, voucher_coverage
    lines = [dict(source='back_subject', year_level=1, semester=1, units=3, subject_code='B%d' % i) for i in range(2)]
    cov = voucher_coverage(_form(lines), [NS(rate_per_unit=D('300'), description='Tuition Fee')], D('1800'))
    assert cov['covered_tuition'] == D('0.00') and voucher_amount_for(D('1800'), D('0'), cov['covered_tuition']) == D('0.00')


def test_cr3b_legacy_flat_tuition_cannot_be_split(flags_on):
    from website.finance.service import voucher_coverage
    lines = [dict(source='back_subject', year_level=1, semester=1, units=3, subject_code='B')]
    cov = voucher_coverage(_form(lines), [NS(rate_per_unit=None, description='Tuition Fee')], D('5000'))
    assert cov['rule'] == 'full_tuition_legacy_rate' and cov['covered_tuition'] == D('5000.00')


# =============================================================================== CR-3a SA waiver plan
def test_cr3a_waiver_never_exceeds_the_charge_and_is_idempotent():
    from website.finance.sa_waivers import plan_lines
    charges = [(11, 'Miscellaneous Fee', D('3200.00')), (12, 'Laboratory Fee', D('800.00'))]
    first = plan_lines(charges, {}, {})
    assert [ln['waive'] for ln in first] == [D('3200.00'), D('800.00')]
    # after the waivers exist (they are Waiver credits on the charges) nothing is left to waive
    again = plan_lines(charges, {11: D('3200.00'), 12: D('800.00')}, {11: D('3200.00'), 12: D('800.00')})
    assert [ln['waive'] for ln in again] == [D('0.00'), D('0.00')]
    # an organization discount already on a fee: only the rest is waived; an over-credited fee -> 0
    partial = plan_lines(charges, {11: D('1000.00'), 12: D('900.00')}, {})
    assert [ln['waive'] for ln in partial] == [D('2200.00'), D('0.00')]


# =============================================================================== CR-4 receipt
@pytest.mark.parametrize('amount, words', [
    (1000, 'One Thousand  Pesos Only '),                       # the macro's double space, kept
    (D('1000.50'), 'One Thousand  & 50/100 Pesos Only'),
    (D('1234.56'), 'One Thousand Two Hundred Thirty Four & 56/100 Pesos Only'),
    (D('0.05'), 'No Pesos & 5/100 Pesos Only'),                # the macro drops the leading 0
    (1, 'One Peso Pesos Only '),
    (21, 'Twenty One Pesos Only '),
    (115, 'One Hundred Fifteen Pesos Only '),
    (D('2050.10'), 'Two Thousand Fifty  & 10/100 Pesos Only'),
    (1000000, 'One Million  Pesos Only '),
    (D('999999.99'), 'Nine Hundred Ninety Nine Thousand Nine Hundred Ninety Nine & 99/100 Pesos Only'),
])
def test_cr4_spell_number_is_the_workbook_macro(amount, words):
    from website.finance.receipt_cath import spell_number
    assert spell_number(amount) == words


def test_cr4_geometry_matches_the_cath_sheet():
    from website.finance import receipt_cath as rc
    assert [rc.col_width_pt(c) for c in 'ABCDEFG'] == [6.0, 45.0, 55.5, 43.5, 39.0, 5.25, 51.0]
    assert abs(rc.GRID_WIDTH_PT / 72 - 3.406) < 0.001                  # "~3.4 in wide"
    assert rc.GRID_HEIGHT_PT == 512.25                                 # rows 8/17/25/31 use the 16.5 pt default
    assert [rc.row_height_pt(r) for r in (1, 8, 15, 26, 29)] == [2.25, 16.5, 23.25, 21.0, 9.75]
    assert rc.box('B11:F13') == {'left': 6.0, 'top': 120.75, 'width': 188.25, 'height': 38.25}
    assert rc.box('F16:G16') == {'left': 189.0, 'top': 192.75, 'width': 56.25, 'height': 17.25}
    assert (rc.PAGE_WIDTH_IN, rc.PAGE_HEIGHT_IN) == (3.8, 8.611)
    keys = [f['key'] for f in rc.layout()]
    assert keys == ['place', 'date', 'payor', 'nature', 'amount', 'total', 'words', 'method', 'issued_label', 'officer',
                    'treasurer', 'treasurer_title']
    f = {x['key']: x for x in rc.layout()}
    assert (f['payor']['size'], f['payor']['bold']) == (11, True) and (f['amount']['size'], f['amount']['bold']) == (10, False)
    assert f['issued_label']['italic'] and (f['method']['size'], f['officer']['size'], f['treasurer']['size']) == (8, 7, 9)


def test_cr4_labels_payor_method_and_dates():
    from website.finance import receipt_cath as rc
    assert rc.nature_of_collection('Tuition Fee', True) == 'MISC FEE'
    assert rc.nature_of_collection('Tuition Fee', False) == 'TUITION FEE'
    assert rc.nature_of_collection('Enrollment Down Payment', True) == 'MISC FEE'
    assert rc.nature_of_collection('Enrollment Down Payment', False) == 'TUITION FEE'
    assert rc.nature_of_collection('ID Fee', True, 'ID Fee') == 'ID FEE'               # a stand-alone charge: its own name
    assert rc.payor_name('Leyesa', 'Althea Jade') == 'LEYESA ALTHEA JADE'
    assert rc.payor_name('Dela Cruz', 'Ma. Niña', 'Santos') == 'DELA CRUZ MA. NIÑA S.'
    assert rc.payor_name("O'Neil", 'Ana', 'N/A') == "O'NEIL ANA"
    assert rc.method_text('GCash') == 'GCASH' and rc.method_text(None) == 'CASH'
    assert rc.amount_text(D('1000')) == '1,000.00' and rc.amount_text(D('12345.678')) == '12,345.67'
    day = dt.date(2025, 8, 5)
    assert rc.receipt_date_text(day, 'mm/dd/yy') == '08/05/25'
    assert rc.receipt_date_text(day, 'mm/dd/yyyy') == '08/05/2025'
    assert rc.receipt_date_text(day, 'month dd, yyyy') == 'August 05, 2025'
    assert rc.receipt_date_text('2025-08-05', 'unknown') == '08/05/25'


def test_cr4_values_use_the_original_payment_data():
    from website.finance import receipt_cath as rc
    rd = {'payment': {'payment_date': dt.date(2026, 12, 1), 'payment_method': 'Cash', 'cashier_username': 'Cash One'},
          'student': {'last_name': 'Leyesa', 'first_name': 'Althea Jade', 'middle_name': None},
          'amount': D('1000.00'), 'fee_category': 'Tuition Fee', 'print_label': 'Tuition Fee'}
    st = {'receipt_place': 'PADRE GARCIA', 'receipt_date_format': 'mm/dd/yy',
          'receipt_officer_name': 'NICKY JANE A. SOLIS', 'receipt_treasurer_name': 'RONNIE J. BOLAÑOS',
          'receipt_treasurer_title': 'MUNICIPAL TREASURER'}
    v = rc.values(rd, True, st)
    assert v['nature'] == 'MISC FEE' and v['officer'] == 'NICKY JANE A. SOLIS' and v['date'] == '12/01/26'
    assert v['amount'] == v['total'] == '1,000.00' and v['words'] == 'One Thousand  Pesos Only ' and v['method'] == 'CASH'
    assert rc.values(rd, False, st)['nature'] == 'TUITION FEE'


@pytest.fixture()
def cashier_ctx(app):
    with app.test_request_context('/'):
        session.update(user_role='cashier', user_name='Nicky Jane A. Solis', user_id=5)
        yield app


def test_cr4_receipt_page_prints_only_variable_data_in_points(cashier_ctx):
    from website.auth import _render_cath_receipt
    from website.finance import receipt_cath as rc
    st = rc.load_settings()
    html = _render_cath_receipt(rc.sample_values(st), st, test_print=True)
    assert '@page { size: 96.5mm 218.7mm; margin: 0; }' in html      # 3.8 x 8.611 in; a setting since 2026-12-H (CR-9)
    assert "font-family: 'Century Gothic'" in html
    assert 'data-field="payor"' in html and 'LEYESA ALTHEA JADE' in html and 'MISC FEE' in html
    assert 'One Thousand  Pesos Only' in html and 'NICKY JANE A. SOLIS' in html
    assert 'RONNIE J. BOLAÑOS' in html and 'MUNICIPAL TREASURER' in html
    assert 'left:6.0pt;top:120.75pt;width:188.25pt;height:38.25pt' in html
    assert '<img' not in html and 'border:' not in html.split('<body>')[1].split('class="paper"')[1].split('<script>')[0]   # no logos / borders
    assert 'translate(0.0mm, 0.0mm)' in html


def test_cr4_settings_page_renders(cashier_ctx):
    from website import feature_flags as ff
    from website.finance import receipt_cath as rc
    html = render_template('finance/receipt_cath_settings.html', settings=rc.load_settings(), date_formats=ff.RECEIPT_DATE_FORMATS,
                           can_edit_names=False, enabled=True, page_w=rc.PAGE_WIDTH_IN, page_h=rc.PAGE_HEIGHT_IN)
    assert 'Offset X (mm)' in html and 'Test print (sample data)' in html and 'name="receipt_treasurer_name"' not in html
    assert 'name="receipt_officer_name"' not in html and 'Officer (issued by)' in html


# =============================================================================== CR-3 / delete pages
@pytest.fixture()
def acct_ctx(app):
    with app.test_request_context('/'):
        session.update(user_role='accounting', user_name='Acct One', user_id=1)
        yield app


def test_cr3_existing_data_page(acct_ctx):
    term = NS(id=7, year_name='2026-2027', semester='1st Semester', is_active=True)
    sa = [{'student_user_id': 3, 'applicant_id': 9, 'name': 'Cruz, Ana', 'student_number': 'P1',
           'lines': [{'description': 'Miscellaneous Fee', 'waive': D('3200')}], 'waive': D('3200'),
           'current_balance': D('9500'), 'new_balance': D('6300'), 'difference': D('3200'), 'unapplied_after': D('0'),
           'generated_at': dt.datetime(2026, 12, 1), 'after_deployment': False}]
    vo = [{'student_user_id': 4, 'name': 'Reyes, Ben', 'student_number': 'P2', 'returned_on': dt.date(2026, 12, 2),
           'returned_by': 'Cash One', 'coverage': {'back_codes': ['A103'], 'back_units': D('3')}, 'current': D('6300'),
           'rule_amount': D('5400'), 'difference': D('900')}]
    html = render_template('finance/cr3_existing_data.html', term=term, terms=[term], term_id=7, sa_rows=sa, voucher_rows=vo,
                           can_apply=True, sa_ready=True, effective_from=dt.datetime(2026, 12, 7, 8),
                           flags={'cr3a_sa_misc_waiver': True, 'cr3b_irregular_voucher': True},
                           new_token=lambda: 'a' * 32, base_template='accounting_base.html', active_page='student_assistants')
    assert 'data-sa-row="3"' in html and '₱3,200.00' in html and 'data-voucher-row="4"' in html and '₱900.00' in html
    assert 'Nothing changes until Accounting presses Apply or Adjust' in html


def test_delete_page_offers_archive_when_money_was_received(app):
    with app.test_request_context('/'):
        session.update(user_role='admin', user_name='Admin One', user_id=1)
        info = {'student': {'applicant_id': 1, 'student_user_id': 2, 'first_name': 'Ana', 'last_name': 'Cruz', 'middle_name': None,
                            'old_student_id': 'P1', 'control_number': None},
                'counts': {'payments': 1}, 'labels': {}, 'payments': {'count': 1, 'total': D('500'), 'receipts': 1},
                'control_numbers': [], 'receipt_numbers': ['OR-1'], 'has_money': True, 'confirm_tokens': ['P1'],
                'money_received': {'count': 1, 'total': D('500')}, 'delete_blocked': True, 'archived': None}
        html = render_template('admin_tools/delete_student.html', info=info, stats={}, active_page='all_applications')
        assert 'id="delete-blocked"' in html and 'id="archive-form"' in html and 'Delete student</button>' not in html
        info['delete_blocked'] = False
        html = render_template('admin_tools/delete_student.html', info=info, stats={}, active_page='all_applications')
        assert 'id="archive-form"' not in html and 'Delete student</button>' in html


# =============================================================================== migrations
def test_new_migrations_are_new_tables_or_insert_ignore():
    from website.schema_migrations import MIGRATIONS
    new = {m['id']: m for m in MIGRATIONS if '0030' <= m['id'] < '0033'}
    assert list(new) == ['0030_sa_fee_waivers_and_cr_effective_date', '0031_archived_students', '0032_receipt_number_guards']
    for m in new.values():
        assert 'build' in m and not m.get('steps') and m['rollback'] and m['rollback_guard']
    from website.schema_migrations import model_table_ddl
    ddl = ' '.join(d for _, d, _ in model_table_ddl(['sa_fee_waivers', 'archived_students', 'receipt_number_guards']))
    assert 'ALTER' not in ddl and 'FOREIGN KEY' not in ddl and ddl.count('CREATE TABLE IF NOT EXISTS') == 3


# =============================================================================== CR-2 + CR-3b on the printed regform
def _regform_print(**extra):
    from flask import g
    from tests_unit.test_round3 import SHEET_FEES, _form
    from website.registration import official_form as OF
    g._sidebar_counts = {}
    fees, total = OF.fee_rows(SHEET_FEES)
    a = NS(last_name='Dela Cruz', first_name='Juan', middle_name='Santos', old_student_id='P202600123', control_number='P202600123')
    return render_template('registration/print.html', f=extra.pop('f', None) or _form(), a=a, years={}, semesters={}, section_label=str,
                           printed_at=dt.datetime(2026, 11, 30, 9), official=OF, fees=fees, fee_total=total,
                           fees_provisional=False, copies=OF.COPIES, residency='RESIDENT', with_permit=False, **extra)


def test_cr2_accounting_block_lists_every_or_and_the_soa_balance(app):
    with app.test_request_context('/'):
        block = {'down_payments': [{'receipt_number': '0012345', 'amount': D('1000'), 'payment_date': dt.date(2026, 12, 1)},
                                   {'receipt_number': '0012399', 'amount': D('500'), 'payment_date': dt.date(2026, 12, 3)}],
                 'sa': False, 'sa_text': None, 'balance': D('7800.00'), 'previous_balance': D('0'), 'assessment_generated': True}
        html = _regform_print(accounting_block=block, down_payment=None)
        assert html.count('data-acct="dp"') == 2 * 2                        # two ORs, on both copies
        assert '0012345' in html and '0012399' in html and '1,000.00' in html and '12/01/26' in html
        assert 'data-acct="balance"' in html and '7,800.00' in html
        sa = dict(block, down_payments=[], sa=True, sa_text='SA – no down payment required', balance=D('6300'))
        html = _regform_print(accounting_block=sa, down_payment=None)
        assert 'SA – no down payment required' in html and 'data-acct="dp"' not in html and '6,300.00' in html
        html = _regform_print(accounting_block=None, down_payment=None)       # not enrolled / no DP: blank, as before
        assert 'regform-accounting-block' not in html and 'O.R. No.' not in html


def test_compact_layout_for_many_subjects_keeps_the_or_and_amount_paid(app):
    """2026-12: a long subject list tightens the layout (d1..d5) but never drops the
    student's O.R. number, amount paid and balance from the Accounting signature area."""
    from tests_unit.test_round3 import _form
    block = {'down_payments': [{'receipt_number': '0012345', 'amount': D('1000'), 'payment_date': dt.date(2026, 12, 1)}],
             'sa': False, 'sa_text': None, 'balance': D('7800.00'), 'previous_balance': D('0'), 'assessment_generated': True}
    with app.test_request_context('/'):
        for n, level in ((6, None), (13, 'd2'), (20, 'd4'), (26, 'd5')):
            f = _form()
            f.lines = [NS(subject_code='CS%03d' % i, description='Subject %d' % i, units=D('3')) for i in range(n)]
            html = _regform_print(f=f, accounting_block=block, down_payment=None)
            if level:
                assert html.count('class="copy %s"' % level) == 2, n
            else:
                assert html.count('class="copy"') == 2, n
            assert html.count('id="regform-accounting-block"') == 2, n       # both copies
            assert html.count('data-acct="dp"') == 2 and '0012345' in html and '1,000.00' in html, n
            assert html.count('data-acct="balance"') == 2 and '7,800.00' in html, n


def test_cr3b_tuition_split_rows_on_the_printed_regform(app):
    with app.test_request_context('/'):
        split = {'regular_units': D('18'), 'regular_amount': D('5400.00'), 'back_units': D('3'), 'back_amount': D('900.00')}
        html = _regform_print(accounting_block=None, down_payment=None, tuition_split=split)
        assert 'data-fee="tuition-regular"' in html and 'data-fee="tuition-back"' in html
        assert '5,400.00' in html and '900.00' in html and '(18 u)' in html and '(3 u)' in html
