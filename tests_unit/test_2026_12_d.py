"""2026-12-D admin tools: DB-free unit tests (rules, helpers, migrations, templates, route guards).

The MySQL scenarios (edit ID, transfer, reopen after check-in, SA, delete, filters, forms) are in
tests/test_2026_12_d_admin_tools.py.
"""
import io
import json
import os
import re
import datetime as dt
from decimal import Decimal as D
from types import SimpleNamespace as NS

import pytest
from flask import render_template, session

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


# ---------------------------------------------------------------------------
# migrations 0024-0028
# ---------------------------------------------------------------------------

def test_new_migrations_are_listed_in_order_and_additive():
    from website.schema_migrations import MIGRATIONS
    ids = [m['id'] for m in MIGRATIONS]
    # 2026-12-E: later rounds append migrations (0030), so look the five up instead of taking the last five
    i = ids.index('0024_form_field_settings')
    assert ids[i:i + 5] == ['0024_form_field_settings', '0025_student_assistants', '0026_address_psgc',
                            '0027_deleted_student_archive', '0028_regform_post_checkin_flag']
    assert len(ids) == len(set(ids)) and ids == sorted(ids)
    for m in MIGRATIONS[i:]:
        assert m['description'] and m['rollback_guard'] and m['rollback'], m['id']
        assert 'build' in m and not m.get('steps')          # new tables only: no ALTER of an existing table


def test_new_tables_are_not_columns_on_existing_tables(app):
    """P1-03: nothing new is mapped on applicants / registration_forms (an un-migrated server keeps working)."""
    from website.models import Applicant, RegistrationForm
    cols = {c.name for c in Applicant.__table__.columns}
    assert not cols & {'region_code', 'barangay_code', 'is_student_assistant', 'deleted_at'}
    assert not {c.name for c in RegistrationForm.__table__.columns} & {'changed_after_checkin', 'post_checkin_flag'}


class _Cur:
    """Fake cursor: no table exists yet, programs.program_id is utf8mb4."""
    def __init__(self):
        self.sql = []

    def execute(self, sql, params=None):
        self.sql.append((sql, params))
        self._last = sql

    def fetchone(self):
        return None if 'TABLES' in self._last else ('utf8mb4', 'utf8mb4_unicode_ci')


def test_0024_seeds_todays_behaviour_for_every_switch(app):
    from website.schema_migrations import MIGRATIONS
    from website import form_settings as fs
    m = next(x for x in MIGRATIONS if x['id'] == '0024_form_field_settings')
    with app.app_context():
        out = m['build'](_Cur())
    assert out[0].startswith('CREATE TABLE IF NOT EXISTS form_field_settings')
    seed = next(s for s in out if s.startswith('INSERT IGNORE INTO form_field_settings'))
    for f in fs.fields('admission') + fs.fields('enrollment') + fs.fields('uploads'):
        assert "'%s', 1, %d, 1" % (f.key, 1 if f.required else 0) in seed, f.key
    assert sum(1 for s in out if 'INSERT IGNORE INTO system_settings' in s) == 2
    assert not any(re.search(r'\b(DROP|DELETE|UPDATE|ALTER)\b', s) for s in out)


@pytest.mark.parametrize('mid,table', [('0025_student_assistants', 'student_assistants'),
                                       ('0026_address_psgc', 'applicant_addresses'),
                                       ('0027_deleted_student_archive', 'deleted_student_archive'),
                                       ('0028_regform_post_checkin_flag', 'regform_post_checkin_changes')])
def test_table_migrations_only_create(app, mid, table):
    from website.schema_migrations import MIGRATIONS
    m = next(x for x in MIGRATIONS if x['id'] == mid)
    with app.app_context():
        out = m['build'](_Cur())
    assert out and out[0].startswith('CREATE TABLE IF NOT EXISTS ' + table)
    assert all(s.startswith(('CREATE TABLE IF NOT EXISTS', 'CREATE INDEX')) for s in out)


# ---------------------------------------------------------------------------
# F1 form settings rules
# ---------------------------------------------------------------------------

@pytest.fixture()
def no_rows(monkeypatch):
    from website import form_settings as fs
    monkeypatch.setattr(fs, '_rows', lambda form_key: {})
    return fs


def test_defaults_equal_the_old_forms(app, no_rows):
    fs = no_rows
    eff = fs.effective('admission')
    assert eff['religion'] == {**eff['religion'], 'visible': True, 'required': True, 'editable': True}
    assert eff['middle_name']['required'] is False and eff['father']['required'] is False
    up = fs.effective('uploads')
    assert up['photo']['required'] is False and up['shs_diploma_file_input']['required'] is True
    assert all(not v['required'] for k, v in up.items() if k.startswith('enrollment_'))


def test_hidden_field_is_never_required_and_gets_safe_default(app, monkeypatch):
    from website import form_settings as fs
    monkeypatch.setattr(fs, '_rows', lambda k: {'religion': {'is_visible': 0, 'is_required': 1, 'is_editable': 1},
                                                'place_of_birth': {'is_visible': 0, 'is_required': 1, 'is_editable': 1},
                                                'section:family': {'is_visible': 0, 'is_required': 0, 'is_editable': 1},
                                                'last_name': {'is_visible': 0, 'is_required': 1, 'is_editable': 1}})
    by = fs.by_input_name('admission')
    assert by['religion']['visible'] is False and by['religion']['required'] is False
    assert fs.admission_value(by, 'religion', 'posted by hand') == 'N/A'          # NOT NULL column
    assert fs.admission_value(by, 'place_of_birth', 'x') is None                   # nullable column
    assert fs.admission_value(by, 'guardian_name', 'x') == 'N/A'                   # hidden by its section
    assert fs.admission_value(by, 'guardian_contact_number', 'x') == ''
    assert by['last_name']['visible'] is True and by['last_name']['required'] is True   # core: cannot be hidden
    assert fs.accepts_edit(by, 'religion') is False and fs.accepts_edit(by, 'citizenship') is True


def test_upload_rules_keep_existing_students_optional(app, monkeypatch):
    from website import form_settings as fs
    monkeypatch.setattr(fs, '_rows', lambda k: {'photo': {'is_visible': 1, 'is_required': 1, 'is_editable': 1},
                                                'shs_card_file_input': {'is_visible': 0, 'is_required': 1, 'is_editable': 1}}
                        if k == 'uploads' else {})
    assert fs.upload_required('photo', True, False) is True
    assert fs.upload_required('shs_card_file_input', True, True) is False              # hidden
    assert fs.upload_required('shs_diploma_file_input', True, True) is True            # default, new student
    assert fs.upload_required('shs_diploma_file_input', False, False) is False         # existing student


def test_client_payload_groups_and_keep_flag(app, no_rows):
    fs = no_rows
    data = json.loads(fs.client_payload('admission', ('uploads',)))
    assert data['father_name']['g'] == data['father_contact_number']['g'] == 'admission:father'
    assert data['addr_region']['g'] == 'admission:permanent_address' and data['addr_region']['r'] is True
    assert data['shs_diploma_file_input']['keep'] is True and data['photo']['keep'] is False
    only = json.loads(fs.client_payload('uploads', only=['photo']))
    assert list(only) == ['photo']


# ---------------------------------------------------------------------------
# F9 PSGC + single Garciano rule
# ---------------------------------------------------------------------------

def test_psgc_bundle_and_resolve():
    from website import psgc
    idx = psgc.index()
    assert len(idx['regions']) == 17 and idx['edition']
    ncr = next(r for r in idx['regions'] if r['c'] == '13')
    assert [p['n'] for p in ncr['p']] == ['Metro Manila']
    pg = next(c for c in psgc.province_file('0410')['c'] if c['n'] == 'Padre Garcia')
    castillo = next(b for b in pg['b'] if b[1] == 'Castillo')
    a = psgc.resolve('04', '0410', pg['c'], castillo[0])
    assert (a['city_name'], a['province_name'], a['barangay_name']) == ('Padre Garcia', 'Batangas', 'Castillo')
    cols = psgc.legacy_columns(a, '  Purok 2 ')
    assert cols == {'permanent_address_street_barangay': 'Purok 2, Castillo',
                    'permanent_address_city_municipality': 'Padre Garcia', 'permanent_address_province': 'Batangas'}
    for bad in (('99', '0410', pg['c'], castillo[0]), ('04', '0421', pg['c'], castillo[0]),
                ('04', '0410', '999999', castillo[0]), ('04', '0410', pg['c'], '000000000')):
        with pytest.raises(psgc.AddressError):
            psgc.resolve(*bad)


def test_psgc_ncr_and_capital_names():
    from website import psgc
    qc = next(c for c in psgc.province_file('1300')['c'] if c['n'] == 'Quezon City')
    a = psgc.resolve('13', '1300', qc['c'], qc['b'][0][0])
    assert psgc.legacy_columns(a)['permanent_address_province'] == 'Metro Manila'
    assert psgc.city_text('Batangas City (Capital)') == 'Batangas City'
    manila = next(c for c in psgc.province_file('1300')['c'] if c['n'] == 'City of Manila')
    assert len(manila['b']) > 800                                       # districts merged


def test_psgc_match_old_typed_addresses():
    from website import psgc
    m = psgc.match_text('Padre Garcia', 'Batangas', 'Purok 2, Castillo')
    assert m['city'] == '041020' and m['barangay'] and m['street'] == 'Purok 2'
    assert psgc.match_text('Lipa', 'Batangas')['city'] == psgc.match_text('Lipa City', 'Batangas')['city']
    assert psgc.match_text('Padre Garsia', 'Batangas')['city'] is None              # misspelled
    assert psgc.match_text('San Jose', None)['city'] is None                        # ambiguous without province
    assert psgc.match_text('San Jose', 'Batangas')['city']


def test_address_from_post_refuses_misspelled_city():
    from website import psgc
    with pytest.raises(psgc.AddressError):
        psgc.address_from_post({'permanent_address_city_municipality': 'Padre Garsia', 'permanent_address_province': 'Batangas'})
    with pytest.raises(psgc.AddressError):
        psgc.address_from_post({}, required=True)
    assert psgc.address_from_post({'permanent_address_city_municipality': 'Padre Garcia',
                                   'permanent_address_province': 'Batangas'}) == (None, None, '')
    pg = next(c for c in psgc.province_file('0410')['c'] if c['n'] == 'Padre Garcia')
    cols, addr, street = psgc.address_from_post({'addr_region': '04', 'addr_province': '0410', 'addr_city': pg['c'],
                                                 'addr_barangay': pg['b'][0][0], 'addr_street': 'Blk 1'})
    assert cols['permanent_address_city_municipality'] == 'Padre Garcia' and street == 'Blk 1' and addr['city_code'] == pg['c']


def test_garciano_rules_agree():
    from website import garciano as g
    for city in ('Padre Garcia', 'PADRE GARCIA', 'Brgy. Castillo, Padre Garcia', 'padre garcia, batangas'):
        assert g.text_rule(city) and g.is_garciano({'permanent_address_city_municipality': city}, address={})
    for city in ('Lipa City', 'Rosario', '', None, 'Padre Burgos'):
        assert not g.is_garciano({'permanent_address_city_municipality': city}, address={})
    # the PSGC address decides when present
    assert g.is_garciano({'permanent_address_city_municipality': 'typo'}, address={'city_code': '041020'})
    assert not g.is_garciano({'permanent_address_city_municipality': 'Padre Garcia'},
                             address={'city_code': '045629', 'city_name': 'Padre Burgos', 'province_name': 'Quezon'})
    assert g.psgc_rule(city_name='Padre Garcia', province_name='Batangas')
    assert not g.psgc_rule(city_name='Padre Garcia', province_name='Quezon')


def test_garciano_sql_fallback_and_filter(monkeypatch):
    from website import garciano as g
    monkeypatch.setattr(g, 'address_table_ready', lambda: False)
    assert g.garciano_sql('a') == "(LOWER(COALESCE(a.permanent_address_city_municipality, '')) LIKE '%padre garcia%')"
    assert g.garciano_filter_sql('', 'a') == ''
    assert g.garciano_filter_sql('non_garciano', 'x').startswith(' AND NOT (')
    monkeypatch.setattr(g, 'address_table_ready', lambda: True)
    sql = g.garciano_sql('a')
    assert 'applicant_addresses' in sql and "'041020'" in sql and 'ELSE LOWER(COALESCE(a.permanent_address_city_municipality' in sql
    assert '%s' not in sql                       # safe in a mysql-connector statement with parameters


def test_every_garciano_decision_uses_the_helper():
    src = ''
    for p in ('website/auth.py', 'website/finance/service.py', 'website/finance/statement.py'):
        src += open(os.path.join(ROOT, p), encoding='utf-8').read()
    code = '\n'.join(l for l in src.splitlines() if not l.strip().startswith('#') and 'MAIL_SENDER' not in l
                     and 'message' not in l and 'Brgy. Castillo' not in l and 'POLYTECHNIC' not in l.upper()
                     and 'out[' not in l)
    assert "'padre garcia' in" not in code.lower()
    assert "LIKE '%Padre Garcia%'" not in code


# ---------------------------------------------------------------------------
# F3 / F10 / F2 pure parts
# ---------------------------------------------------------------------------

def test_student_id_format_and_cleaning():
    from website.admin_tools import student_edit as se
    from website.admin_tools.common import AdminToolError
    assert se.valid_student_id('P202600001') and se.valid_student_id(' p202600001 ')
    for bad in ('P20260001', 'A00001', 'P2026000011', '', None, 'P2026-0001'):
        assert not se.valid_student_id(bad)
    assert se._clean('date_of_birth', '2006-01-02') == dt.date(2006, 1, 2)
    for bad in ('', '2006-13-40', '2999-01-01'):
        with pytest.raises(AdminToolError):
            se._clean('date_of_birth', bad)
    assert se._clean('religion', '   ') == ''              # NOT NULL column: empty string, never NULL
    assert se._clean('middle_name', '  ') is None
    assert se._clean('last_name', 'Dela\x00 Cruz ') == 'Dela Cruz'
    with pytest.raises(AdminToolError):
        se._clean('last_name', 'x' * 101)


def test_delete_plan_follows_the_sql_script_order():
    from website.admin_tools.delete_student import PLAN
    sql = open(os.path.join(ROOT, 'scripts', 'delete_one_student.sql'), encoding='utf-8').read()
    script = [m for m in re.findall(r'DELETE FROM (\w+)', sql)]
    plan = [t for t, _ in PLAN]
    assert [t for t in plan if t in script] == script                 # same tables, same order
    new = [t for t in plan if t not in script]
    # tables made after that (manual, older) script: a new one must be added to the PLAN and named here
    assert set(new) == {'sa_fee_waivers', 'archived_students',                                                     # 2026-12-E
                        'status_snapshots', 'section_assignment_snapshots',                                        # 2026-12-H
                        'grade_edit_audit'}                                                                        # 2026-12-I
    assert plan.index('applicant_addresses') < plan.index('applicants')
    assert plan.index('student_assistants') < plan.index('student_users')
    assert plan.index('regform_post_checkin_changes') < plan.index('registration_forms')


def test_delete_confirmation_rule():
    from website.admin_tools.delete_student import _confirmation_ok
    st = {'old_student_id': 'P202600001', 'control_number': 'A00001', 'first_name': 'Ana', 'last_name': 'Cruz'}
    for ok in ('P202600001', 'p202600001', 'A00001', 'Ana Cruz', ' cruz,  ana '):
        assert _confirmation_ok(st, ok), ok
    for bad in ('', 'Ana', 'P202600002', 'Cruz Ana'):
        assert not _confirmation_ok(st, bad), bad


def test_irregular_xlsx_matches_rows():
    from openpyxl import load_workbook
    from website.admin_tools.irregular import to_xlsx
    rows = [{'student_number': 'P202600001', 'full_name': 'Cruz, Ana', 'program_code': 'BSCS', 'program_title': 'BSCS',
             'year_label': '2nd Year', 'home_section': 'BSCS 2A', 'units': D('18'), 'status': 'finalized',
             'classification_reason': 'Back subject(s)', 'subjects': [
                 {'code': 'CS 101', 'kind': 'back', 'section': 'BSCS 1A'}, {'code': 'CS 201', 'kind': '', 'section': 'BSCS 2A'},
                 {'code': 'CS 301', 'kind': 'advanced', 'section': 'BSCS 3A'}]}]
    wb = load_workbook(io.BytesIO(to_xlsx(rows, '2026-2027 1st Semester', 'All')))
    ws = wb.active
    assert ws['B6'].value == 'P202600001' and ws['C6'].value == 'Cruz, Ana' and ws['G6'].value == 18
    assert ws['H6'].value == 'CS 101 [BACK] (BSCS 1A)\nCS 201 (BSCS 2A)\nCS 301 [ADVANCED] (BSCS 3A)'
    assert 'Irregular Students Masterlist - 2026-2027 1st Semester' in ws['A2'].value


def test_student_id_generator_skips_numbers_in_use():
    """F3: an ID typed by hand must never be handed out again by _generate_student_id."""
    from website.auth import _generate_student_id

    class Cur:
        def __init__(self):
            self.q = None
            self.taken = {'P202600501', 'P202600502'}
            self.last = '500'

        def execute(self, sql, params=None):
            self.q, self.p = sql, params
            if sql.startswith('UPDATE system_settings SET setting_value'):
                self.last = params[0]

        def fetchone(self):
            if 'current_enrollment_year' in self.q:
                return {'setting_value': '2026'}
            if 'last_sequence_number' in self.q:
                return {'setting_value': self.last}
            return None

        def fetchall(self):
            return [(1,)] if self.p and self.p[0] in self.taken else []

    c = Cur()
    assert _generate_student_id(c) == 'P202600503' and c.last == '503'


# ---------------------------------------------------------------------------
# templates (sample data) and route guards
# ---------------------------------------------------------------------------

@pytest.fixture()
def admin_ctx(app, monkeypatch):
    from website import schema_guard
    monkeypatch.setattr(schema_guard, 'table_exists', lambda n: False)
    with app.test_request_context('/'):
        session.update(user_role='admin', user_name='Admin One', user_id=1)
        yield app


def test_form_settings_page_renders(admin_ctx, no_rows):
    fs = no_rows
    secs = []
    eff = fs.effective('admission')
    for sec, label in fs.SECTIONS['admission']:
        secs.append({'key': sec, 'label': label, 'visible': True, 'locked': False,
                     'fields': [(f, eff[f.key], True) for f in fs.fields('admission') if f.section == sec]})
    html = render_template('admin_tools/form_settings.html', tab='admission', scope={'forms': fs.FORM_KEYS, 'upload_sections': None},
                           sections=secs, fs=fs, form_editable=True, admission_open_new=True, admission_open_old=False,
                           stats={}, active_page='form_settings')
    assert 'name="v__religion"' in html and 'name="r__religion"' in html and 'name="e__religion"' in html
    assert 'ALWAYS SHOWN' in html and 'name="form_editable"' in html and 'admission_open_old' in html
    assert 'saved as &#34;N/A&#34;' in html or 'saved as "N/A"' in html


def test_irregular_masterlist_pages_render(admin_ctx):
    row = {'form_id': 3, 'applicant_id': 7, 'student_number': 'P202600001', 'full_name': 'Cruz, Ana <b>', 'program_code': 'BSCS',
           'program_title': 'BSCS', 'year_label': '2nd Year', 'home_section': 'BSCS 2A', 'units': D('18'), 'status': 'draft',
           'classification_reason': 'Back subject', 'subjects': [{'code': 'CS 101', 'kind': 'back', 'section': 'BSCS 1A'}]}
    opts = {'terms': [{'id': 1, 'year_name': '2026-2027', 'semester': '1st Semester', 'is_active': 1}], 'programs': [],
            'sections': [], 'years': {1: '1st Year'}, 'statuses': (('', 'All'),)}
    f = {k: '' for k in ('program', 'year_level', 'section_id', 'status', 'q')}
    for tpl in ('admin_tools/irregular_masterlist.html', 'admin_tools/irregular_masterlist_print.html'):
        html = render_template(tpl, rows=[row], f=f, term_id=1, term_label='2026-2027 1st Semester', opts=opts,
                               filters_label='All', stats={}, active_page='irregular_masterlist', read_only=False)
        assert 'P202600001' in html and 'BACK' in html and 'Cruz, Ana &lt;b&gt;' in html and '<b>' not in html.split('Cruz, Ana')[1][:10]


def test_staff_tool_pages_render(admin_ctx):
    from website.admin_tools import student_edit as se
    a = {c: '' for c in se.COLUMNS}
    a.update(applicant_id=7, student_user_id=3, old_student_id='P202600001', control_number='P202600001', last_name='Cruz',
             first_name='Ana', application_status='Enrolled', program_choice='BSCS', enrollment_year_level='1st Year',
             section_id=1, date_of_birth=dt.date(2006, 1, 2), permanent_address_city_municipality='Padre Garcia')
    pre = {'region': '04', 'province': '0410', 'city': '041020', 'barangay': None, 'street': '', 'matched': False,
           'old': {'street_barangay': 'Purok 2', 'city': 'Padre Garcia', 'province': 'Batangas'}}
    html = render_template('admin_tools/edit_student.html', a=a, se=se, history=[], pre=pre, psgc_edition='x', stats={},
                           active_page='enrolled', is_sa=True, is_admin=True)
    assert 'name="old_student_id"' in html and 'value="2006-01-02"' in html and 'data-psgc' in html and 'sa-badge' in html
    assert 'Delete student' in html and 'could not be matched' in html
    ctx = {'a': dict(a, is_section_permanent=1), 'term': NS(year_name='2026-2027', semester='1st Semester'), 'form': None,
           'current': None, 'current_label': 'BSCS 1A', 'options': [{'id': 2, 'label': 'BSCS 1B (3/40)', 'left': 37}],
           'all_sections': [{'id': 5, 'program_code': 'BSIT', 'section_name': '1A', 'year_level': '1st Year'}],
           'program_id': 'bscs', 'year': '1st Year'}
    html = render_template('admin_tools/transfer_section.html', c=ctx, stats={}, active_page='enrolled', next_url='')
    assert 'BSCS 1B (3/40)' in html and 'name="move_lines"' in html and '(permanent)' in html
    info = {'student': {'applicant_id': 7, 'first_name': 'Ana', 'last_name': 'Cruz', 'middle_name': None,
                        'old_student_id': 'P202600001', 'control_number': 'A1'},
            'counts': {'payments': 2, 'applicants': 1}, 'labels': {'payments': 'Payments / receipts'},
            'payments': {'count': 2, 'total': D('1500'), 'receipts': 2}, 'control_numbers': ['PGPC-26-0001'],
            'receipt_numbers': ['OR-1'], 'has_money': True, 'confirm_tokens': ['P202600001', 'A1']}
    html = render_template('admin_tools/delete_student.html', info=info, stats={}, active_page='all_applications')
    assert 'data-money-warning' in html and 'name="confirm_money"' in html and 'PGPC-26-0001' in html and '₱1,500.00' in html


def test_statement_filters_offer_residency(admin_ctx):
    from website.finance import statement as st
    opts = {'school_years': [], 'programs': [], 'semesters': [], 'year_levels': [], 'statuses': st.PAYMENT_STATUSES,
            'residencies': (('', 'All'), ('garciano', 'Garciano'), ('non_garciano', 'Non-Garciano'))}
    f = {k: '' for k in ('date_from', 'date_to', 'academic_year', 'semester', 'course', 'year_level', 'payment_status', 'q')}
    f['residency'] = 'garciano'
    html = render_template('finance/statements.html', rows=[], totals=st.grand_totals([]), f=f, opts=opts,
                           base_template='admin_base.html', active_page='statements', sa_ids=set())
    assert 'name="residency"' in html and 'value="garciano" selected' in html and 'data-auto-search' in html
    html = render_template('finance/statements_print.html', rows=[], totals=st.grand_totals([]), f=f, sa_ids=set())
    assert 'Residency: <strong>Garciano</strong>' in html


NEW_ENDPOINTS = ['admin_tools.form_settings', 'admin_tools.irregular_masterlist', 'admin_tools.edit_student',
                 'admin_tools.transfer_section', 'admin_tools.delete_student', 'finance.student_assistants']


@pytest.mark.parametrize('role', [None, 'student', 'osa', 'guidance', 'cashier'])
def test_new_staff_routes_refuse_callers_without_the_role(app, role):
    """Server-side role checks run before any database access: GET and POST are refused."""
    from flask import url_for
    client = app.test_client()
    with client.session_transaction() as s:
        s.clear()
        if role == 'student':
            s['student_id'] = 3
        elif role:
            s.update(user_role=role, user_name='X', user_id=9)
    with app.test_request_context():
        urls = [url_for(e, applicant_id=7) if 'applicant_id' in str(app.url_map._rules_by_endpoint[e][0].arguments)
                else url_for(e) for e in NEW_ENDPOINTS]
    for url, ep in zip(urls, NEW_ENDPOINTS):
        if role == 'cashier' and ep == 'finance.student_assistants':
            continue                         # the cashier may LOOK at the SA list (needs the DB)
        methods = ('get', 'post') if 'POST' in app.url_map._rules_by_endpoint[ep][0].methods else ('get',)
        for method in methods:
            r = getattr(client, method)(url, data={'reason': 'x' * 20, 'confirm_text': 'x'})
            assert r.status_code in (302, 303), (role, url, method, r.status_code)


def test_new_routes_exist_and_are_post_protected_by_csrf(app):
    rules = {r.endpoint: r for r in app.url_map.iter_rules()}
    for ep in NEW_ENDPOINTS:
        assert ep in rules
        assert ('POST' in rules[ep].methods) == (ep != 'admin_tools.irregular_masterlist')     # the list is read-only
    from website import csrf
    for ep in NEW_ENDPOINTS:
        view = app.view_functions[ep]
        assert view not in csrf._exempt_views and '%s.%s' % (view.__module__, view.__name__) not in csrf._exempt_views


def test_static_assets_and_hooks_exist():
    for f in ('js/form_settings.js', 'js/floating_labels.js', 'css/floating_labels.css', 'js/password_match.js',
              'js/auto_search.js', 'js/psgc_address.js', 'psgc/index.json', 'psgc/README.md'):
        assert os.path.isfile(os.path.join(ROOT, 'website', 'static', f)), f
    t = lambda n: open(os.path.join(ROOT, 'website', 'templates', n), encoding='utf-8').read()
    for n in ('new_student.html', 'edit_application.html', 'enrollment_form.html', 'create_account.html',
              'reset_password_form.html', 'change_password.html', 're_enrollment_form.html'):
        assert 'data-float-labels' in t(n), n
    assert "_form_settings.html" in t('new_student.html') and "_form_settings.html" in t('enrollment_form.html')
    assert "_psgc_address.html" in t('new_student.html') and "_psgc_address.html" in t('edit_application.html')
    assert 'floating_labels.js' in t('base.html') and 'password_match.js' in t('base.html')
    for n in ('admin_base.html', 'accounting_base.html', 'cashier_base.html'):
        assert 'auto_search.js' in t(n), n
