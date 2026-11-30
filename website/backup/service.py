"""Backup and restore (2026-11 audit, Phase 7).

OPTION 1 - SQL only:   one .sql file, structure + data (indexes, foreign keys, rows).
OPTION 2 - Complete:   ZIP = manifest.json + database.sql + files/<path under website/static>
                       (uploaded images, receipt template/logo, downloads ...). Student
                       documents and photos are stored IN the database (BLOB columns), so
                       they are inside database.sql in both options.

Restore (administrator only, typed confirmation, password re-entry in the route):
  1. validate the upload: SQL allow-list, required tables; for a ZIP also safe member
     names (no absolute paths / '..' / links), size limits and SHA-256 checksums;
  2. take an automatic COMPLETE backup of the current system into instance/backups;
  3. restore the database statement by statement (no shell, no mysql client);
  4. restore the files by swapping directories (the old ones are kept until success);
  5. on any failure: put the files back and re-load the automatic backup (rollback).
Every step is reported back for the result page and written to the audit log.
"""

import hashlib
import io
import json
import os
import shutil
import subprocess
import tempfile
import zipfile
from datetime import datetime

from website.backup import sqltools

FORMAT = 'pgpc-backup'
VERSION = 1
MANAGED_DIRS = ('images/uploads', 'uploads')          # relative to website/static
MAX_ZIP_BYTES = 4 * 1024 ** 3                         # uncompressed total
MAX_MEMBERS = 100000
MAX_RATIO = 200                                        # zip-bomb guard


class BackupError(Exception):
    pass


def _sha256_file(path):
    h = hashlib.sha256()
    with open(path, 'rb') as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b''):
            h.update(chunk)
    return h.hexdigest()


def _sha256_bytes(data):
    return hashlib.sha256(data).hexdigest()


def db_settings():
    return {'host': os.getenv('DB_HOST') or 'localhost', 'port': str(os.getenv('DB_PORT') or '3306'),
            'user': os.getenv('DB_USER') or 'root', 'password': os.getenv('DB_PASSWORD') or '',
            'database': os.getenv('DB_NAME') or ''}


def _connect(settings=None):
    import mysql.connector
    s = settings or db_settings()
    return mysql.connector.connect(host=s['host'], port=int(s['port']), user=s['user'], password=s['password'],
                                   database=s['database'], charset='utf8mb4', use_unicode=True, autocommit=False)


def find_mysqldump():
    env = os.getenv('MYSQLDUMP_PATH')
    if env and os.path.isfile(env):
        return env
    for name in ('mysqldump', 'mariadb-dump'):
        p = shutil.which(name)
        if p:
            return p
    for p in (r"C:\Program Files\MySQL\MySQL Server 8.0\bin\mysqldump.exe", r"C:\xampp\mysql\bin\mysqldump.exe"):
        if os.path.isfile(p):
            return p
    return None


# ---------------------------------------------------------------------------
# creating backups
# ---------------------------------------------------------------------------

def dump_sql(out_path, log=None):
    """Write the database to out_path. mysqldump when installed (argument list, password
    in the environment, never a shell), else the built-in Python dump."""
    s = db_settings()
    if not s['database']:
        raise BackupError('DB_NAME is not configured.')
    exe = find_mysqldump()
    if exe and os.getenv('BACKUP_USE_PYTHON_DUMP') != '1':
        env = dict(os.environ, MYSQL_PWD=s['password'])
        cmd = [exe, '-h', s['host'], '-P', s['port'], '-u', s['user'], '--single-transaction', '--routines',
               '--triggers', '--hex-blob', '--default-character-set=utf8mb4', '--add-drop-table',
               '--skip-comments', '--result-file=' + out_path, s['database']]
        proc = subprocess.run(cmd, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=3600)
        if proc.returncode == 0 and os.path.getsize(out_path) > 0:
            if log:
                log('database dumped with mysqldump')
            return 'mysqldump'
        if log:
            log('mysqldump failed (%s); using the built-in dump' % proc.stderr.decode('utf-8', 'replace')[:200])
    conn = _connect(s)
    try:
        with open(out_path, 'w', encoding='utf-8', newline='\n') as fh:
            sqltools.python_dump(conn, fh, s['database'], log=None)
    finally:
        conn.close()
    if log:
        log('database dumped (built-in)')
    return 'python'


def managed_files(static_root):
    """[(relative path under static, absolute path)] of every application-managed upload."""
    out = []
    for rel_dir in MANAGED_DIRS:
        base = os.path.join(static_root, rel_dir)
        if not os.path.isdir(base):
            continue
        for root, dirs, files in os.walk(base, followlinks=False):
            dirs[:] = [d for d in dirs if not os.path.islink(os.path.join(root, d))]
            for name in files:
                full = os.path.join(root, name)
                if os.path.islink(full) or name.lower() == 'desktop.ini':
                    continue
                rel = os.path.relpath(full, static_root).replace(os.sep, '/')
                out.append((rel, full))
    return sorted(out)


def build_complete_backup(zip_path, static_root, log=None):
    """ZIP with manifest.json, database.sql and files/..., with SHA-256 of every entry."""
    tmp = tempfile.mkdtemp(prefix='pgpc_bk_')
    try:
        sql_path = os.path.join(tmp, 'database.sql')
        method = dump_sql(sql_path, log)
        files = managed_files(static_root)
        manifest = {'format': FORMAT, 'version': VERSION, 'created_at': datetime.now().isoformat(timespec='seconds'),
                    'database': db_settings()['database'], 'dump_method': method,
                    'sql': {'path': 'database.sql', 'sha256': _sha256_file(sql_path), 'size': os.path.getsize(sql_path)},
                    'managed_dirs': list(MANAGED_DIRS), 'files': []}
        with zipfile.ZipFile(zip_path, 'w', compression=zipfile.ZIP_DEFLATED, allowZip64=True) as z:
            z.write(sql_path, 'database.sql')
            for rel, full in files:
                z.write(full, 'files/' + rel)
                manifest['files'].append({'path': rel, 'sha256': _sha256_file(full), 'size': os.path.getsize(full)})
            z.writestr('manifest.json', json.dumps(manifest, indent=2))
        if log:
            log('complete backup written: %d file(s)' % len(files))
        return manifest
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


# ---------------------------------------------------------------------------
# validating uploads
# ---------------------------------------------------------------------------

def safe_member_name(name):
    """The member's relative path if it is safe to extract, else None."""
    if not name or '\x00' in name:
        return None
    n = name.replace('\\', '/')
    if n.startswith('/') or (len(n) > 1 and n[1] == ':') or n.startswith('//'):
        return None
    parts = [p for p in n.split('/') if p not in ('', '.')]
    if not parts or any(p == '..' for p in parts):
        return None
    return '/'.join(parts)


def _is_link(info):
    return ((info.external_attr >> 16) & 0o170000) == 0o120000


def inspect_zip(path):
    """Validate a complete-backup ZIP. Returns (manifest, sql_bytes). Raises BackupError."""
    if not zipfile.is_zipfile(path):
        raise BackupError('The file is not a valid ZIP archive.')
    with zipfile.ZipFile(path) as z:
        infos = z.infolist()
        if len(infos) > MAX_MEMBERS:
            raise BackupError('The archive has too many entries.')
        total = 0
        names = {}
        for info in infos:
            if info.is_dir():
                continue
            safe = safe_member_name(info.filename)
            if safe is None or _is_link(info):
                raise BackupError('Unsafe path in the archive: %r' % info.filename)
            if safe not in ('manifest.json', 'database.sql') and not safe.startswith('files/'):
                raise BackupError('Unexpected entry in the archive: %s' % safe)
            if safe.startswith('files/'):
                inner = safe[len('files/'):]
                if not any(inner == d or inner.startswith(d + '/') for d in MANAGED_DIRS):
                    raise BackupError('File outside the managed upload folders: %s' % inner)
            total += info.file_size
            if total > MAX_ZIP_BYTES:
                raise BackupError('The archive is too large once extracted.')
            if info.compress_size and info.file_size / max(info.compress_size, 1) > MAX_RATIO and info.file_size > 50 * 1024 ** 2:
                raise BackupError('Suspicious compression ratio in %s.' % safe)
            names[safe] = info
        if 'manifest.json' not in names or 'database.sql' not in names:
            raise BackupError('This is not a complete PGPC backup (manifest.json or database.sql missing).')
        try:
            manifest = json.loads(z.read(names['manifest.json']).decode('utf-8'))
        except (ValueError, UnicodeDecodeError):
            raise BackupError('The backup manifest is damaged.')
        if manifest.get('format') != FORMAT or int(manifest.get('version') or 0) > VERSION:
            raise BackupError('Unknown backup format or version.')
        try:
            sql = z.read(names['database.sql'])
        except zipfile.BadZipFile:
            raise BackupError('database.sql is corrupted in the archive.')
        if _sha256_bytes(sql) != (manifest.get('sql') or {}).get('sha256'):
            raise BackupError('database.sql does not match its checksum: the backup is incomplete or corrupted.')
        listed = {f['path']: f for f in manifest.get('files', [])}
        present = {n[len('files/'):] for n in names if n.startswith('files/')}
        if set(listed) != present:
            raise BackupError('The files in the archive do not match the manifest (missing or extra files).')
        for rel, meta in listed.items():
            try:
                data = z.read(names['files/' + rel])
            except zipfile.BadZipFile:
                raise BackupError('%s is corrupted in the archive.' % rel)
            if _sha256_bytes(data) != meta.get('sha256'):
                raise BackupError('%s does not match its checksum.' % rel)
    return manifest, sql


def decode_sql(raw):
    try:
        return raw.decode('utf-8')
    except UnicodeDecodeError:
        raise BackupError('The SQL backup is not valid UTF-8 text.')


# ---------------------------------------------------------------------------
# restoring
# ---------------------------------------------------------------------------

def backups_dir(instance_path):
    d = os.path.join(instance_path, 'backups')
    os.makedirs(d, exist_ok=True)
    return d


def _extract_files(zip_path, dest_static):
    """Extract files/... of the archive under dest_static (already validated)."""
    with zipfile.ZipFile(zip_path) as z:
        for info in z.infolist():
            safe = safe_member_name(info.filename)
            if not safe or not safe.startswith('files/') or info.is_dir():
                continue
            target = os.path.realpath(os.path.join(dest_static, safe[len('files/'):]))
            if not target.startswith(os.path.realpath(dest_static) + os.sep):
                raise BackupError('Unsafe path in the archive.')
            os.makedirs(os.path.dirname(target), exist_ok=True)
            with z.open(info) as src, open(target, 'wb') as out:
                shutil.copyfileobj(src, out)


def _swap_dirs(static_root, staged_root, stamp):
    """Move the current managed dirs aside and the staged ones in. Returns undo list."""
    moved = []
    for rel in MANAGED_DIRS:
        cur = os.path.join(static_root, rel)
        new = os.path.join(staged_root, rel)
        old = cur + '.pre_restore_' + stamp
        if os.path.isdir(cur):
            os.replace(cur, old)
            moved.append((cur, old))
        else:
            moved.append((cur, None))
        if os.path.isdir(new):
            os.makedirs(os.path.dirname(cur), exist_ok=True)
            shutil.move(new, cur)
        else:
            os.makedirs(cur, exist_ok=True)
    return moved


def _undo_swap(moved):
    for cur, old in moved:
        if os.path.isdir(cur):
            shutil.rmtree(cur, ignore_errors=True)
        if old and os.path.isdir(old):
            os.replace(old, cur)


def restore(upload_path, kind, static_root, instance_path, log):
    """kind: 'sql' or 'zip'. Returns {'ok', 'pre_restore_backup', 'statements'}; raises BackupError
    after rolling back when something fails."""
    stamp = datetime.now().strftime('%Y%m%d_%H%M%S')
    # 1. validate
    if kind == 'zip':
        manifest, raw = inspect_zip(upload_path)
        log('archive checked: %d file(s), checksums OK' % len(manifest.get('files', [])))
    else:
        manifest = None
        with open(upload_path, 'rb') as f:
            raw = f.read()
    text = decode_sql(raw)
    report = sqltools.validate_script(text)
    if not report['ok']:
        raise BackupError('The SQL backup was refused: ' + ' '.join(report['errors'][:5]))
    log('SQL checked: %d statements, %d tables' % (report['statements'], len(report['tables'])))

    # 2. automatic backup of the current system
    pre = os.path.join(backups_dir(instance_path), 'pre_restore_%s.zip' % stamp)
    build_complete_backup(pre, static_root, log=None)
    log('current system saved first: %s' % os.path.basename(pre))

    staged = None
    moved = []
    try:
        if kind == 'zip':
            staged = tempfile.mkdtemp(prefix='pgpc_restore_')
            _extract_files(upload_path, staged)
            log('files extracted to a staging folder')
        # 3. database
        conn = _connect()
        try:
            n = sqltools.execute_script(conn, text, log=log)
        finally:
            conn.close()
        log('database restored (%d statements)' % n)
        # 4. files
        if kind == 'zip':
            moved = _swap_dirs(static_root, staged, stamp)
            log('uploaded files restored')
            for _, old in moved:            # success: the previous copies are no longer needed
                if old:
                    shutil.rmtree(old, ignore_errors=True)
        return {'ok': True, 'pre_restore_backup': os.path.basename(pre), 'statements': n}
    except Exception as e:                  # 5. rollback
        log('RESTORE FAILED: %s - rolling back' % e)
        try:
            if moved:
                _undo_swap(moved)
                log('files put back')
            _, pre_sql = inspect_zip(pre)
            conn = _connect()
            try:
                sqltools.execute_script(conn, decode_sql(pre_sql))
            finally:
                conn.close()
            log('database rolled back to the automatic backup')
        except Exception as e2:
            log('ROLLBACK FAILED: %s. Restore %s manually (see docs/BACKUP_RESTORE.md).' % (e2, os.path.basename(pre)))
            raise BackupError('Restore failed and the automatic rollback also failed: %s. The automatic backup %s is '
                              'kept on the server.' % (e2, os.path.basename(pre)))
        raise BackupError('Restore failed: %s. Nothing was changed (the previous data and files were put back).' % e)
    finally:
        if staged:
            shutil.rmtree(staged, ignore_errors=True)


def audit_file(instance_path, action, actor, details):
    """Backup/restore events are ALSO appended to instance/backups/backup_audit.log: a
    restore replaces the database (and its audit tables), the file survives it."""
    try:
        line = json.dumps({'at': datetime.now().isoformat(timespec='seconds'), 'action': action,
                           'by': actor, 'details': details}, default=str, ensure_ascii=False)
        with open(os.path.join(backups_dir(instance_path), 'backup_audit.log'), 'a', encoding='utf-8') as f:
            f.write(line + '\n')
    except OSError:
        pass
