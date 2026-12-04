"""Performance phase 1: the admin applicant lists no longer read uploaded files.

DB-free checks that the new list query gives every caller exactly the values the old
"SELECT a.* + decode loop" gave: None for no file, '' for an empty file and
'Decode Error' for an uploaded image/PDF. The MySQL comparison is in
tests/test_perf_phase1_list_columns.py.
"""

import os
import zlib

import pytest

from website import auth


def _old_value(raw):
    """What _get_all_applications_and_stats produced for a file column before phase 1."""
    if isinstance(raw, bytes):
        try:
            return raw.decode('utf-8')
        except UnicodeDecodeError:
            return 'Decode Error'
    return raw


# Realistic starts of the file types the upload form accepts, plus random content.
_REAL_FILES = {
    'jpeg': b'\xff\xd8\xff\xe0\x00\x10JFIF\x00\x01\x01' + os.urandom(4000),
    'png': b'\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR' + os.urandom(4000),
    'webp': b'RIFF\x24\x10\x00\x00WEBPVP8 ' + os.urandom(4000),
    'pdf': b'%PDF-1.7\n%\xe2\xe3\xcf\xd3\n1 0 obj\n<< /Length 50 /Filter /FlateDecode >>\nstream\n'
           + zlib.compress(os.urandom(2000)) + b'\nendstream\n',
}


@pytest.mark.parametrize('kind', sorted(_REAL_FILES))
def test_uploaded_file_gives_same_value_as_before(kind):
    raw = _REAL_FILES[kind]
    row = {'photo': len(raw)}
    auth._restore_file_placeholders(row, ('photo',))
    assert row['photo'] == _old_value(raw) == 'Decode Error'


def test_no_file_and_empty_file_give_same_value_as_before():
    row = {'photo': None, 'pwd_id_file': 0}
    auth._restore_file_placeholders(row, ('photo', 'pwd_id_file'))
    assert row['photo'] is None and _old_value(None) is None
    assert row['pwd_id_file'] == '' == _old_value(b'')


def test_truthiness_matches_for_templates():
    # {% if app.photo %} behaves the same: a file is truthy, none/empty is falsy.
    for raw in list(_REAL_FILES.values()) + [b'', None]:
        size = None if raw is None else len(raw)
        row = auth._restore_file_placeholders({'f': size}, ('f',))
        assert bool(row['f']) == bool(_old_value(raw))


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


def test_select_keeps_every_column_in_order_and_sizes_only_the_files():
    cols = [('applicant_id', 'int'), ('student_user_id', 'int'), ('photo', 'mediumblob'),
            ('last_name', 'varchar'), ('pwd_id_file', 'mediumblob'),
            ('some_new_column', 'varchar'), ('notes_blob', 'blob')]   # unknown blob: untouched
    cur = _FakeCursor([{'col_name': n, 'col_type': t} for n, t in cols])
    sql, size_cols = auth._applicant_list_select(cur)
    assert sql == ('a.`applicant_id`, a.`student_user_id`, OCTET_LENGTH(a.`photo`) AS `photo`, '
                   'a.`last_name`, OCTET_LENGTH(a.`pwd_id_file`) AS `pwd_id_file`, '
                   'a.`some_new_column`, a.`notes_blob`')
    assert size_cols == ('photo', 'pwd_id_file')


def test_byte_strings_from_information_schema_are_handled():
    cur = _FakeCursor([{'col_name': b'photo', 'col_type': b'MEDIUMBLOB'}])
    sql, size_cols = auth._applicant_list_select(cur)
    assert sql == 'OCTET_LENGTH(a.`photo`) AS `photo`' and size_cols == ('photo',)


def test_column_list_is_cached_per_process():
    cur = _FakeCursor([{'col_name': 'applicant_id', 'col_type': 'int'}])
    first = auth._applicant_list_select(cur)
    second = auth._applicant_list_select(cur)
    assert first == second and len(cur.sql) == 1


def test_lookup_failure_falls_back_to_original_query_and_is_retried():
    sql, size_cols = auth._applicant_list_select(_FakeCursor(fail=True))
    assert sql is None and size_cols == ()            # caller then uses "a.*" as before
    assert auth._applicant_list_cols_cache['value'] is None


def test_empty_lookup_falls_back_to_original_query():
    assert auth._applicant_list_select(_FakeCursor([])) == (None, ())
