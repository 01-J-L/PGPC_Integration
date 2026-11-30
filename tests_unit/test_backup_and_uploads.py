"""Backup validation, ZIP safety (Phase 7), upload sniffing (5 / security), drafts (6.1), branding (2.5)."""
import datetime
import decimal
import io
import json
import zipfile

import pytest

from website.backup import sqltools, service as bk
from website import documents, form_drafts as fd, branding

GOOD = """-- dump
/*!40101 SET @OLD_CHARACTER_SET_CLIENT=@@CHARACTER_SET_CLIENT */;
SET NAMES utf8mb4;
DROP TABLE IF EXISTS `applicants`;
CREATE TABLE `applicants` (`applicant_id` int NOT NULL, `note` text, PRIMARY KEY (`applicant_id`)) ENGINE=InnoDB;
/*!40000 ALTER TABLE `applicants` DISABLE KEYS */;
INSERT INTO `applicants` VALUES (1,'it''s; fine -- not a comment'),(2,'semi;colon\\'s');
CREATE TABLE payments (id int);
CREATE TABLE `assessments` (id int);
CREATE TABLE IF NOT EXISTS student_users (id int);
DELIMITER ;;
/*!50003 CREATE*/ /*!50017 DEFINER=`root`@`localhost`*/ /*!50003 TRIGGER t1 BEFORE INSERT ON payments FOR EACH ROW BEGIN SET NEW.id = NEW.id; END */;;
DELIMITER ;
SET FOREIGN_KEY_CHECKS = 1;
"""


def test_splitter_respects_quotes_comments_and_delimiters():
    stmts = list(sqltools.split_statements(GOOD))
    ins = [s for s in stmts if s.startswith('INSERT')]
    assert len(ins) == 1 and "it''s; fine -- not a comment" in ins[0] and "semi;colon\\'s" in ins[0]
    trig = [s for s in stmts if 'TRIGGER' in s]
    assert len(trig) == 1 and 'BEGIN SET NEW.id = NEW.id; END' in trig[0]
    assert not any(s.startswith('-- dump') for s in stmts)


def test_valid_backup_passes():
    r = sqltools.validate_script(GOOD)
    assert r['ok'], r['errors']
    assert {'applicants', 'payments', 'assessments', 'student_users'} <= set(r['tables'])


@pytest.mark.parametrize('bad', [
    "DROP DATABASE pgpc_db;", "CREATE USER x IDENTIFIED BY 'y';", "GRANT ALL ON *.* TO x;",
    "SELECT * FROM applicants INTO OUTFILE '/tmp/x';", "LOAD DATA INFILE '/etc/passwd' INTO TABLE t;",
    "SET GLOBAL general_log = 1;", "USE mysql;", "INSERT INTO t SELECT * FROM mysql.user;",
    "\\! rm -rf /", "source /etc/passwd;", "SHUTDOWN;"])
def test_dangerous_statements_are_refused(bad):
    r = sqltools.validate_script(GOOD + bad + "\n")
    assert not r['ok']


def test_incomplete_backup_is_refused():
    r = sqltools.validate_script("CREATE TABLE applicants (id int);\n")
    assert not r['ok'] and any('incomplete' in e for e in r['errors'])
    assert not sqltools.validate_script("hello world")['ok']


def test_sql_literals_roundtrip_shapes():
    assert sqltools.sql_literal(None) == 'NULL'
    assert sqltools.sql_literal(b'\x00\xff') == "X'00ff'"
    assert sqltools.sql_literal("O'Neil\\") == "'O\\'Neil\\\\'"
    assert sqltools.sql_literal(decimal.Decimal('1.50')) == '1.50'
    assert sqltools.sql_literal(datetime.date(2026, 1, 2)) == "'2026-01-02'"
    assert sqltools.sql_literal(datetime.timedelta(hours=8, minutes=30)) == "'08:30:00'"


class FakeCursor:
    def __init__(self):
        self.description = None
        self._rows = []

    def execute(self, sql, params=None):
        s = sql.strip()
        if s.startswith('SHOW FULL TABLES'):
            self._rows = [('applicants', 'BASE TABLE'), ('v_x', 'VIEW')]
        elif s.startswith('SHOW CREATE TABLE'):
            self._rows = [('applicants', 'CREATE TABLE `applicants` (`id` int, `f` blob)')]
        elif s.startswith('SHOW CREATE VIEW'):
            self._rows = [('v_x', 'CREATE ALGORITHM=UNDEFINED DEFINER=`root`@`%` SQL SECURITY DEFINER VIEW `v_x` AS select 1')]
        elif s.startswith('SELECT * FROM'):
            self.description = [('id',), ('f',)]
            self._rows = [(1, b'\x01'), (2, None)]
        else:
            self._rows = []

    def fetchall(self):
        r, self._rows = self._rows, []
        return r

    def fetchone(self):
        return self._rows.pop(0) if self._rows else None

    def fetchmany(self, n):
        r, self._rows = self._rows[:n], self._rows[n:]
        return r

    def close(self):
        pass


class FakeConn:
    def cursor(self):
        return FakeCursor()


def test_python_dump_output_is_accepted_by_the_validator():
    buf = io.StringIO()
    info = sqltools.python_dump(FakeConn(), buf, 'pgpc_db')
    text = buf.getvalue()
    assert info == {'tables': 1, 'views': 1}
    assert "INSERT INTO `applicants` (`id`, `f`) VALUES\n(1, X'01'),\n(2, NULL);" in text
    assert 'DEFINER=' not in text
    r = sqltools.validate_script(text, required_tables=('applicants',))
    assert r['ok'], r['errors']


def _zip(tmp_path, members, manifest=None):
    p = tmp_path / 'b.zip'
    with zipfile.ZipFile(p, 'w') as z:
        for name, data in members.items():
            z.writestr(name, data)
        if manifest is not None:
            z.writestr('manifest.json', json.dumps(manifest))
    return str(p)


def _manifest(sql, files):
    import hashlib
    return {'format': 'pgpc-backup', 'version': 1, 'sql': {'path': 'database.sql', 'sha256': hashlib.sha256(sql).hexdigest()},
            'files': [{'path': k, 'sha256': hashlib.sha256(v).hexdigest(), 'size': len(v)} for k, v in files.items()]}


def test_good_zip_is_accepted(tmp_path):
    sql = GOOD.encode()
    files = {'images/uploads/receipt_bg_x.png': b'\x89PNG\r\n\x1a\nxx'}
    p = _zip(tmp_path, {'database.sql': sql, **{'files/' + k: v for k, v in files.items()}}, _manifest(sql, files))
    manifest, raw = bk.inspect_zip(p)
    assert raw == sql and len(manifest['files']) == 1


@pytest.mark.parametrize('evil', ['../../etc/passwd', '/abs/x', 'files/../../x', 'C:/win.ini', 'files/static/../../../x',
                                  'other/thing.txt', 'files/templates/base.html'])
def test_zip_with_unsafe_paths_is_refused(tmp_path, evil):
    sql = GOOD.encode()
    p = _zip(tmp_path, {'database.sql': sql, evil: b'x'}, _manifest(sql, {}))
    with pytest.raises(bk.BackupError):
        bk.inspect_zip(p)


def test_zip_checksum_mismatch_and_missing_manifest(tmp_path):
    sql = GOOD.encode()
    m = _manifest(sql, {})
    m['sql']['sha256'] = '0' * 64
    with pytest.raises(bk.BackupError, match='checksum'):
        bk.inspect_zip(_zip(tmp_path, {'database.sql': sql}, m))
    with pytest.raises(bk.BackupError, match='manifest'):
        bk.inspect_zip(_zip(tmp_path, {'database.sql': sql}))
    (tmp_path / 'n.zip').write_bytes(b'not a zip')
    with pytest.raises(bk.BackupError, match='ZIP'):
        bk.inspect_zip(str(tmp_path / 'n.zip'))


def test_safe_member_name():
    assert bk.safe_member_name('files/images/uploads/a.png') == 'files/images/uploads/a.png'
    assert bk.safe_member_name('files\\images\\a.png') == 'files/images/a.png'
    for bad in ('', '../x', '/x', 'a/../../b', 'C:\\x', 'x\x00y'):
        assert bk.safe_member_name(bad) is None


def test_managed_files_and_swap(tmp_path):
    static = tmp_path / 'static'
    (static / 'images' / 'uploads').mkdir(parents=True)
    (static / 'images' / 'uploads' / 'a.png').write_bytes(b'old')
    (static / 'images' / 'uploads' / 'desktop.ini').write_bytes(b'x')
    (static / 'css').mkdir()
    (static / 'css' / 'site.css').write_text('x')
    assert [r for r, _ in bk.managed_files(str(static))] == ['images/uploads/a.png']
    staged = tmp_path / 'staged'
    (staged / 'images' / 'uploads').mkdir(parents=True)
    (staged / 'images' / 'uploads' / 'b.png').write_bytes(b'new')
    moved = bk._swap_dirs(str(static), str(staged), 'T')
    assert (static / 'images' / 'uploads' / 'b.png').exists() and not (static / 'images' / 'uploads' / 'a.png').exists()
    bk._undo_swap(moved)                                    # rollback puts the old files back
    assert (static / 'images' / 'uploads' / 'a.png').read_bytes() == b'old'


# --- uploads ----------------------------------------------------------------

def test_content_sniffing():
    assert documents.content_type(b'%PDF-1.4 x', 'a.pdf') == ('pdf', 'application/pdf')
    assert documents.content_type(b'\xff\xd8\xff\xe0x', 'a.JPG') == ('jpeg', 'image/jpeg')
    assert documents.content_type(b'<html><script>alert(1)</script>', 'a.png') == (None, None)
    assert documents.content_type(b'%PDF-1.4', 'a.png') == (None, None)        # extension contradicts content
    assert documents.serve_mimetype('text/html', b'<html>') == 'application/octet-stream'
    assert documents.serve_mimetype('text/html', b'\x89PNG\r\n\x1a\n') == 'image/png'


def test_documents_optional_for_existing_students():
    app_row = {'shs_diploma_filename': None, 'shs_card_filename': 'c.pdf', 'birth_certificate_filename': None}
    assert documents.missing_required(app_row, is_existing=True) == []
    assert len(documents.missing_required(app_row, is_existing=False)) == 2
    labels = {d['key']: d['required'] for d in documents.checklist(app_row, True)}
    assert not any(labels.values())


class _FS:
    def __init__(self, name, data):
        self.filename, self.stream = name, io.BytesIO(data)


def test_receipt_image_validation():
    ok, kind = branding.validate_image_upload(_FS('logo.png', b'\x89PNG\r\n\x1a\n' + b'0' * 100))
    assert ok is None and kind == 'png'
    assert branding.validate_image_upload(_FS('logo.gif', b'GIF89a'))[0]
    assert branding.validate_image_upload(_FS('logo.png', b'<svg onload=alert(1)>'))[0]
    assert branding.validate_image_upload(_FS('logo.jpg', b'\x89PNG\r\n\x1a\n'))[0]          # mismatch
    assert branding.validate_image_upload(_FS('big.jpg', b'\xff\xd8\xff' + b'0' * (3 * 1024 * 1024)))[0]
    assert branding.INSTITUTION_NAME == 'PADRE GARCIA POLYTECHNIC COLLEGE'


# --- drafts -----------------------------------------------------------------

def test_draft_cleaning_drops_secrets_and_files():
    data, encoded = fd.clean({'first_name': 'Ana', 'password': 'x', 'csrf_token': 't', 'submission_token': 't',
                              'shs_card_file_input': 'c:\\fake', 'photo': 'x', 'hobbies': ['a', 'b'], 'bad name!': 'x'})
    assert data == {'first_name': 'Ana', 'hobbies': ['a', 'b']}
    with pytest.raises(fd.DraftError):
        fd.clean({'x': 'y' * 4000, **{'f%d' % i: 'y' * 4000 for i in range(60)}})
    with pytest.raises(fd.DraftError):
        fd.clean(['not', 'a', 'dict'])


def test_draft_is_refused_once_the_form_was_submitted():
    assert fd.can_save('admission', []) is None
    assert fd.can_save('admission', [{'applicant_id': 1, 'application_status': 'Pending'}])
    assert fd.can_save('admission', [{'applicant_id': 1, 'application_status': 'Rejected'}]) is None
    apps = [{'applicant_id': 5, 'application_status': 'Enrolling'}, {'applicant_id': 6, 'application_status': 'Enrolled'}]
    assert fd.can_save('enrollment', apps, 5) is None
    assert fd.can_save('enrollment', apps, 6)                 # finalized: an old draft never overwrites it
    assert fd.can_save('enrollment', apps, 99) == 'Application not found.'
    assert fd.can_save('nope', apps, 5) == 'Unknown form.'
