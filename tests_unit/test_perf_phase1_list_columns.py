"""Performance phase 1: the admin applicant lists no longer read uploaded files, and the
dashboard sends only the 5 fields its charts use (both approved by the owner).

DB-free checks. The MySQL comparison is in tests/test_perf_phase1_list_columns.py.
"""

import json
import re

import pytest

from website import auth


class _FakeCursor:
    def __init__(self, rows=None, fail=False):
        self.rows, self.fail, self.sql = rows or [], fail, []

    def execute(self, sql, params=()):
        self.sql.append(sql)
        if self.fail:
            raise RuntimeError('information_schema not readable')

    def fetchall(self):
        return self.rows


@pytest.fixture(autouse=True)
def _fresh_cache():
    auth._applicant_list_cols_cache.update(at=0.0, value=None)
    yield
    auth._applicant_list_cols_cache.update(at=0.0, value=None)


def test_select_keeps_every_other_column_in_order_and_leaves_files_out():
    cols = [('applicant_id', 'int'), ('student_user_id', 'int'), ('photo', 'mediumblob'),
            ('last_name', 'varchar'), ('pwd_id_file', 'mediumblob'),
            ('some_new_column', 'varchar'), ('notes_blob', 'blob')]   # unknown blob: kept
    cur = _FakeCursor([{'col_name': n, 'col_type': t} for n, t in cols])
    sql, file_cols = auth._applicant_list_select(cur)
    assert sql == ('a.`applicant_id`, a.`student_user_id`, a.`last_name`, '
                   'a.`some_new_column`, a.`notes_blob`')
    assert file_cols == ('photo', 'pwd_id_file')
    assert 'photo' not in sql and 'pwd_id_file' not in sql


def test_all_14_file_columns_are_known():
    assert len(auth._LIST_FILE_COLUMNS) == 14


def test_byte_strings_from_information_schema_are_handled():
    cur = _FakeCursor([{'col_name': b'applicant_id', 'col_type': b'INT'},
                       {'col_name': b'photo', 'col_type': b'MEDIUMBLOB'}])
    sql, file_cols = auth._applicant_list_select(cur)
    assert sql == 'a.`applicant_id`' and file_cols == ('photo',)


def test_column_list_is_cached_per_process():
    cur = _FakeCursor([{'col_name': 'applicant_id', 'col_type': 'int'}])
    first = auth._applicant_list_select(cur)
    second = auth._applicant_list_select(cur)
    assert first == second and len(cur.sql) == 1


def test_lookup_failure_falls_back_to_original_query_and_is_retried():
    sql, file_cols = auth._applicant_list_select(_FakeCursor(fail=True))
    assert sql is None and file_cols == ()            # caller then uses "a.*" as before
    assert auth._applicant_list_cols_cache['value'] is None


def test_empty_lookup_falls_back_to_original_query():
    assert auth._applicant_list_select(_FakeCursor([])) == (None, ())


# --- list templates never read a file column ---------------------------------------------

LIST_TEMPLATES = ['admin_dashboard2', 'admin_all_applications', 'admin_pending', 'admin_approved',
                  'admin_scheduled', 'admin_not_taken', 'admin_rejected', 'admin_passed',
                  'admin_eligible', 'admin_enrolling', 'admin_enrolled', 'admin_dropped',
                  'admin_failed', 'admin_not_enrolled', 'admin_base']


@pytest.mark.parametrize('name', LIST_TEMPLATES)
def test_list_templates_do_not_use_file_columns(name):
    src = open('website/templates/%s.html' % name, encoding='utf-8').read()
    for col in auth._LIST_FILE_COLUMNS:
        assert not re.search(r'\b%s\b' % col, src), (name, col)


# --- dashboard chart data ---------------------------------------------------------------

def test_dashboard_rows_keep_only_chart_fields_with_same_values():
    import datetime
    full = [{'applicant_id': 7, 'last_name': 'Cruz', 'permanent_address_city_municipality': 'X',
             'average_family_income': 'below 10000', 'photo': 'Decode Error',
             'application_status': 'Passed', 'submitted_at': datetime.datetime(2026, 5, 1, 9, 0),
             'date_of_application': datetime.date(2026, 5, 1), 'decision_date': None,
             'last_updated_at': datetime.datetime(2026, 6, 1, 10, 0)}]
    slim = auth._dashboard_chart_rows(full)
    assert slim == [{k: full[0][k] for k in auth._DASHBOARD_CHART_FIELDS}]
    assert 'last_name' not in slim[0] and 'photo' not in slim[0]


def test_dashboard_rows_skip_missing_fields_and_keep_empty_list():
    assert auth._dashboard_chart_rows([{'application_status': 'Pending'}]) == [{'application_status': 'Pending'}]
    assert auth._dashboard_chart_rows([]) == []


def test_dashboard_script_reads_only_the_chart_fields():
    src = open('website/templates/admin_dashboard2.html', encoding='utf-8').read()
    used = set(re.findall(r'\bapp\.([a-z_]+)', src))
    used |= set(re.findall(r'applicationsDataForCharts\[0\]\.([a-z_]+)', src))
    assert used <= set(auth._DASHBOARD_CHART_FIELDS), used - set(auth._DASHBOARD_CHART_FIELDS)


def test_dashboard_chart_json_is_unchanged_for_the_chart_fields(app):
    import datetime
    row = {'applicant_id': 1, 'last_name': 'Cruz', 'application_status': 'Approved',
           'submitted_at': datetime.datetime(2026, 5, 1, 9, 0), 'date_of_application': None,
           'decision_date': datetime.date(2026, 5, 3), 'last_updated_at': None}
    with app.app_context():
        # the exact expression used in admin_dashboard2.html (rendered without page context)
        tpl = app.jinja_env.from_string('{{ applications | tojson | safe if applications else "[]" }}')
        old = json.loads(tpl.render(applications=[row]))
        new = json.loads(tpl.render(applications=auth._dashboard_chart_rows([row])))
    assert new == [{k: old[0][k] for k in auth._DASHBOARD_CHART_FIELDS}]
