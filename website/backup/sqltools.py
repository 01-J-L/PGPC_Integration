"""SQL dump writing, splitting and validation for backup/restore (2026-11 audit, Phase 7).

Pure Python, no shell: restoring never pipes a file into the `mysql` client (whose
`\\!` and `source` commands would let an uploaded file run programs on the server).
Each statement is parsed, checked against an allow-list and executed through the
database driver.
"""

import datetime
import decimal
import re

HEADER = '-- PGPC Integrated Enrollment Management System - database backup'


# ---------------------------------------------------------------------------
# writing
# ---------------------------------------------------------------------------

def sql_literal(value):
    if value is None:
        return 'NULL'
    if isinstance(value, bool):
        return '1' if value else '0'
    if isinstance(value, (int, decimal.Decimal)):
        return str(value)
    if isinstance(value, float):
        return repr(value)
    if isinstance(value, (bytes, bytearray, memoryview)):
        b = bytes(value)
        return "X'%s'" % b.hex() if b else "''"
    if isinstance(value, datetime.datetime):
        return "'%s'" % value.strftime('%Y-%m-%d %H:%M:%S.%f').rstrip('0').rstrip('.')
    if isinstance(value, (datetime.date, datetime.time)):
        return "'%s'" % value.isoformat()
    if isinstance(value, datetime.timedelta):
        total = int(value.total_seconds())
        sign = '-' if total < 0 else ''
        total = abs(total)
        return "'%s%02d:%02d:%02d'" % (sign, total // 3600, (total % 3600) // 60, total % 60)
    if isinstance(value, set):
        value = ','.join(sorted(value))
    s = str(value)
    s = (s.replace('\\', '\\\\').replace("'", "\\'").replace('\0', '\\0').replace('\n', '\\n')
          .replace('\r', '\\r').replace('\x1a', '\\Z'))
    return "'%s'" % s


def quote_ident(name):
    return '`%s`' % str(name).replace('`', '``')


def python_dump(conn, fh, database_name='', batch_rows=200, log=None):
    """Write structure + data of every table (and views) to `fh` (text file).
    `conn`: a mysql-connector / DB-API connection on the database to back up."""
    cur = conn.cursor()
    fh.write(HEADER + '\n')
    fh.write('-- Database: %s\n-- Created: %s\n-- Method: built-in Python dump\n\n'
             % (database_name, datetime.datetime.now().isoformat(timespec='seconds')))
    fh.write('SET NAMES utf8mb4;\nSET FOREIGN_KEY_CHECKS = 0;\nSET UNIQUE_CHECKS = 0;\n'
             "SET SQL_MODE = 'NO_AUTO_VALUE_ON_ZERO';\nSET time_zone = '+00:00';\n\n")
    cur.execute("SET time_zone = '+00:00'")
    cur.execute("SHOW FULL TABLES")
    tables, views = [], []
    for row in cur.fetchall():
        (tables if str(row[1]).upper() == 'BASE TABLE' else views).append(row[0])
    for t in sorted(tables):
        cur.execute('SHOW CREATE TABLE %s' % quote_ident(t))
        ddl = cur.fetchone()[1]
        fh.write('-- Table %s\nDROP TABLE IF EXISTS %s;\n%s;\n' % (t, quote_ident(t), ddl))
        cur.execute('SELECT * FROM %s' % quote_ident(t))
        cols = ', '.join(quote_ident(d[0]) for d in cur.description)
        count = 0
        while True:
            rows = cur.fetchmany(batch_rows)
            if not rows:
                break
            values = ',\n'.join('(%s)' % ', '.join(sql_literal(v) for v in r) for r in rows)
            fh.write('INSERT INTO %s (%s) VALUES\n%s;\n' % (quote_ident(t), cols, values))
            count += len(rows)
        fh.write('\n')
        if log:
            log('dumped %s (%d rows)' % (t, count))
    for v in sorted(views):
        cur.execute('SHOW CREATE VIEW %s' % quote_ident(v))
        ddl = cur.fetchone()[1]
        ddl = re.sub(r'DEFINER=`[^`]*`@`[^`]*`\s*', '', ddl)
        fh.write('DROP VIEW IF EXISTS %s;\n%s;\n\n' % (quote_ident(v), ddl))
    fh.write('SET FOREIGN_KEY_CHECKS = 1;\nSET UNIQUE_CHECKS = 1;\n-- end of backup\n')
    cur.close()
    return {'tables': len(tables), 'views': len(views)}


# ---------------------------------------------------------------------------
# splitting
# ---------------------------------------------------------------------------

def split_statements(text):
    """Yield SQL statements of a mysqldump-style script, respecting quotes, backticks,
    comments (--, #, /* */) and DELIMITER changes. Versioned comments (/*!40101 ... */)
    are kept as part of the statement (the server executes them)."""
    delim = ';'
    buf = []
    i, n = 0, len(text)
    at_line_start = True
    while i < n:
        c = text[i]
        if at_line_start:
            # DELIMITER is a client command, only at the start of a line
            m = re.match(r'[ \t]*DELIMITER[ \t]+(\S+)[ \t]*(\r?\n|$)', text[i:i + 64], re.I)
            if m and not ''.join(buf).strip():
                delim = m.group(1)
                i += m.end()
                continue
        at_line_start = False
        if c in ('\'', '"', '`'):
            j = i + 1
            while j < n:
                if text[j] == '\\' and c != '`':
                    j += 2
                    continue
                if text[j] == c:
                    if j + 1 < n and text[j + 1] == c:     # doubled quote
                        j += 2
                        continue
                    break
                j += 1
            buf.append(text[i:j + 1])
            i = j + 1
            continue
        if c == '-' and text.startswith('--', i) and (i + 2 >= n or text[i + 2] in ' \t\r\n'):
            j = text.find('\n', i)
            i = n if j == -1 else j
            continue
        if c == '#':
            j = text.find('\n', i)
            i = n if j == -1 else j
            continue
        if c == '/' and text.startswith('/*', i):
            j = text.find('*/', i + 2)
            j = n if j == -1 else j + 2
            if text.startswith('/*!', i):
                buf.append(text[i:j])          # versioned: executed by the server
            else:
                buf.append(' ')
            i = j
            continue
        if text.startswith(delim, i):
            stmt = ''.join(buf).strip()
            if stmt:
                yield stmt
            buf = []
            i += len(delim)
            continue
        if c == '\n':
            at_line_start = True
        buf.append(c)
        i += 1
    tail = ''.join(buf).strip()
    if tail:
        yield tail


# ---------------------------------------------------------------------------
# validation
# ---------------------------------------------------------------------------

_VERSIONED = re.compile(r'/\*!\d*\s*|\*/')
_ALLOWED_HEADS = (
    r'SET\b', r'DROP\s+TABLE\b', r'CREATE\s+TABLE\b', r'INSERT\s+INTO\b', r'REPLACE\s+INTO\b', r'LOCK\s+TABLES?\b',
    r'UNLOCK\s+TABLES\b', r'ALTER\s+TABLE\b', r'CREATE\s+(UNIQUE\s+|FULLTEXT\s+)?INDEX\b', r'DROP\s+VIEW\b',
    r'CREATE\s+(OR\s+REPLACE\s+)?(ALGORITHM\s*=\s*\w+\s+)?(DEFINER\s*=\s*\S+\s+)?(SQL\s+SECURITY\s+\w+\s+)?VIEW\b',
    r'DROP\s+TRIGGER\b', r'CREATE\s+(DEFINER\s*=\s*\S+\s+)?TRIGGER\b', r'START\s+TRANSACTION\b', r'BEGIN\b',
    r'COMMIT\b', r'DROP\s+(PROCEDURE|FUNCTION)\b', r'CREATE\s+(DEFINER\s*=\s*\S+\s+)?(PROCEDURE|FUNCTION)\b',
)
_ALLOWED = re.compile(r'^(%s)' % '|'.join(_ALLOWED_HEADS), re.I)
_FORBIDDEN_ANYWHERE_IN_HEAD = re.compile(r'\b(INTO\s+(OUT|DUMP)FILE|LOAD_FILE|LOAD\s+DATA|GRANT|REVOKE|SHUTDOWN|'
                                         r'CREATE\s+USER|DROP\s+DATABASE|CREATE\s+DATABASE|INSTALL\s+PLUGIN)\b', re.I)
_GLOBAL_SET = re.compile(r'^SET\s+(GLOBAL|PERSIST|@@GLOBAL|@@PERSIST|PASSWORD)\b', re.I)


def statement_head(stmt, length=400):
    return _VERSIONED.sub(' ', stmt[:length]).strip()


def check_statement(stmt):
    """None when the statement may run during a restore, else the reason."""
    head = statement_head(stmt)
    if not head:
        return None
    if not _ALLOWED.match(head):
        return 'statement not allowed in a backup: %s' % head[:60]
    if _GLOBAL_SET.match(head):
        return 'global server setting not allowed: %s' % head[:60]
    if not re.match(r'^(INSERT|REPLACE)\b', head, re.I) and _FORBIDDEN_ANYWHERE_IN_HEAD.search(head):
        return 'forbidden operation in: %s' % head[:60]
    if re.match(r'^(INSERT|REPLACE)\b', head, re.I) and re.search(r'\bSELECT\b', head[:200], re.I) and \
            not re.search(r'\bVALUES\b', head, re.I):
        return 'INSERT ... SELECT is not allowed in a backup'
    return None


REQUIRED_TABLES = ('applicants', 'payments', 'assessments', 'student_users')


def validate_script(text, required_tables=REQUIRED_TABLES):
    """{'ok', 'errors', 'statements', 'tables', 'inserts'} for a whole SQL backup."""
    errors, tables, n, inserts = [], set(), 0, 0
    if not text.lstrip().startswith(('--', '/*', 'SET', 'DROP', 'CREATE')):
        errors.append('This does not look like an SQL backup file.')
    for stmt in split_statements(text):
        n += 1
        why = check_statement(stmt)
        if why:
            errors.append('Statement %d: %s' % (n, why))
            if len(errors) > 20:
                break
            continue
        head = statement_head(stmt)
        m = re.match(r'^CREATE\s+TABLE\s+(IF\s+NOT\s+EXISTS\s+)?`?([A-Za-z0-9_$]+)`?', head, re.I)
        if m:
            tables.add(m.group(2).lower())
        if re.match(r'^(INSERT|REPLACE)\b', head, re.I):
            inserts += 1
    missing = [t for t in required_tables if t not in tables]
    if n == 0:
        errors.append('The file contains no SQL statements.')
    elif missing:
        errors.append('The backup is incomplete: table(s) %s are missing.' % ', '.join(missing))
    return {'ok': not errors, 'errors': errors, 'statements': n, 'tables': sorted(tables), 'inserts': inserts}


def execute_script(conn, text, log=None, progress_every=500):
    """Run every statement (already validated) on `conn`. Raises on the first error."""
    cur = conn.cursor()
    done = 0
    try:
        for stmt in split_statements(text):
            if check_statement(stmt):
                raise ValueError('Refusing to run a statement that is not allowed.')
            cur.execute(stmt)
            if cur.with_rows if hasattr(cur, 'with_rows') else False:
                cur.fetchall()
            done += 1
            if log and done % progress_every == 0:
                log('%d statements restored' % done)
        conn.commit()
    finally:
        cur.close()
    return done
