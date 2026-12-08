"""Performance phase 1 (MySQL): the admin lists leave the 14 uploaded-file columns out of
their query, and every list page renders exactly the same HTML as with the original
"SELECT a.*". The dashboard embeds only the 5 fields its charts use.

Runs against the throwaway *_test database like the rest of tests/.
"""

import json
import os
import re

import pytest

from website import auth
from conftest import make_student, login_as

LIST_PAGES = [
    '/admin/dashboard',
    '/admin/applications/all',
    '/admin/applications/pending',
    '/admin/applications/approved',
    '/admin/applications/scheduled',
    '/admin/applications/not-taken',
    '/admin/applications/rejected',
    '/admin/applications/passed',
    '/admin/applications/eligible',
    '/admin/applications/enrolling',
    '/admin/applications/enrolled',
    '/admin/applications/dropped',
    '/admin/applications/failed',
    '/admin/applications/not-enrolled',
]

# Flask-WTF CSRF tokens are signed with a timestamp ("value.timestamp.signature"), so they
# differ on every render. They are masked; nothing else may differ.
_CSRF = re.compile(rb'[A-Za-z0-9_\-]{20,}\.[A-Za-z0-9_\-]{4,}\.[A-Za-z0-9_\-]{20,}')


def _normalise(html):
    return _CSRF.sub(b'CSRF', html)


@pytest.fixture()
def students_with_files(dbx, program):
    jpeg = b'\xff\xd8\xff\xe0\x00\x10JFIF\x00' + os.urandom(300000)
    pdf = b'%PDF-1.7\n%\xe2\xe3\xcf\xd3\n' + os.urandom(200000)
    a = make_student(dbx, program, status='Enrolled', control='PF')
    b = make_student(dbx, program, status='Pending', control='PG')
    c = make_student(dbx, program, status='Enrolling', control='PH')
    dbx.x("UPDATE applicants SET photo=%s, enrollment_psa_birth_file=%s, pwd_id_file=%s WHERE applicant_id=%s",
          (jpeg, pdf, b'', a['applicant_id']))
    dbx.x("UPDATE applicants SET shs_card_file=%s WHERE applicant_id=%s", (pdf, b['applicant_id']))
    return a, b, c   # c has no files at all


@pytest.fixture()
def fresh_column_cache():
    auth._applicant_list_cols_cache.update(at=0.0, value=None)
    yield
    auth._applicant_list_cols_cache.update(at=0.0, value=None)


def test_all_14_file_columns_are_left_out(app, fresh_column_cache):
    with app.app_context():
        conn = auth.get_db_connection()
        cur = conn.cursor(dictionary=True)
        try:
            sql, file_cols = auth._applicant_list_select(cur)
        finally:
            cur.close(); conn.close()
    assert set(file_cols) == set(auth._LIST_FILE_COLUMNS)
    for col in file_cols:
        assert '`%s`' % col not in sql
    assert 'a.`applicant_id`' in sql and 'a.`last_name`' in sql


def test_list_rows_equal_original_rows_without_file_columns(app, students_with_files, fresh_column_cache, monkeypatch):
    with app.test_request_context('/'):
        new_rows, new_stats = auth._get_all_applications_and_stats()
        monkeypatch.setattr(auth, '_applicant_list_select', lambda cursor: (None, ()))
        old_rows, old_stats = auth._get_all_applications_and_stats()
    assert new_stats == old_stats
    assert len(new_rows) == len(old_rows) > 0
    for new, old in zip(new_rows, old_rows):
        expected = {k: v for k, v in old.items() if k not in auth._LIST_FILE_COLUMNS}
        assert list(new.keys()) == list(expected.keys())   # same columns, same order
        assert new == expected                             # same values
    by_id = {r['applicant_id']: r for r in new_rows}
    assert 'photo' not in by_id[students_with_files[0]['applicant_id']]


@pytest.mark.parametrize('url', LIST_PAGES)
def test_list_page_html_is_identical(app, client, students_with_files, fresh_column_cache, monkeypatch, url):
    login_as(client, 'admin')
    from website import sidebar_counts
    sidebar_counts.invalidate()                       # the badge numbers are cached for a few seconds; they must not expire in between
    client.get(url)                                   # warm-up: one-time "missed exam" flash, if any
    new = client.get(url)
    monkeypatch.setattr(auth, '_applicant_list_select', lambda cursor: (None, ()))
    old = client.get(url)
    assert new.status_code == old.status_code == 200
    assert _normalise(new.data) == _normalise(old.data)


def test_dashboard_embeds_only_chart_fields(app, client, students_with_files):
    login_as(client, 'admin')
    html = client.get('/admin/dashboard').get_data(as_text=True)
    m = re.search(r'const applicationsDataForCharts = (.*?);\s*\n', html)
    assert m, 'chart data not found'
    rows = json.loads(m.group(1))
    assert rows, 'expected applications in the chart data'
    for row in rows:
        assert set(row) <= set(auth._DASHBOARD_CHART_FIELDS)
    assert 'Dela Cruz' not in m.group(1)               # no personal data in the page source
