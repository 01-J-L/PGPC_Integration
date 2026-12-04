"""Performance baseline: time key pages with Flask's test client (no browser, no server).

READ-ONLY BY DESIGN
  * Refuses to run unless DB_NAME ends with _test, _clone or _perf, so it can never
    point at the production database. Make the clone first, e.g.:
        py scripts/clone_db.py pgpc_perf_clone
        set DB_NAME=pgpc_perf_clone          (Windows cmd)
        $env:DB_NAME="pgpc_perf_clone"       (PowerShell)
        export DB_NAME=pgpc_perf_clone       (Linux)
  * Creates no accounts and does not log in: it borrows existing users by putting
    their id/role into the test session (the same keys the real login stores).
  * Never prints anything from .env. E-mail sending is switched off for this process.
  * Note: some pages already write on their own when opened (for example the admin
    list runs the "missed exam" status update). That only happens in the CLONE.

WHAT IT RECORDS per page
  status, response time (median / min / max over N runs), response size,
  SQL statements executed, new DB connections opened, and bytes of binary
  (BLOB) data pulled from MySQL. The HTML of the last run is saved so later
  phases can compare output before/after.

USAGE
    py scripts/perf_baseline.py --label before
    py scripts/perf_baseline.py --label after --runs 7
    py scripts/perf_baseline.py --label before --student-email someone@example.com
Output goes to perf_reports/<label>/ (report.md, results.json, html/).
"""

import argparse
import json
import os
import statistics
import sys
import threading
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
os.chdir(ROOT)

# --- 1. Safety switches BEFORE the app or .env is loaded (existing env vars win over .env)
os.environ['MAIL_SERVER'] = '127.0.0.1'
os.environ['MAIL_PORT'] = '2525'
os.environ['MAIL_USE_TLS'] = 'False'
os.environ['MAIL_USE_SSL'] = 'False'
os.environ['AHA_SEND_ACCOUNT_ID'] = ''
os.environ['AHA_SEND_API_KEY'] = ''
os.environ['FLASK_PREFERRED_URL_SCHEME'] = 'http'

from dotenv import load_dotenv  # noqa: E402

load_dotenv(os.path.join(ROOT, '.env'))  # does NOT override DB_NAME you set in the shell

DB_NAME = os.environ.get('DB_NAME', '')
if not DB_NAME.endswith(('_test', '_clone', '_perf')):
    sys.exit("Refusing to run: DB_NAME must end with _test, _clone or _perf (a cloned database). "
             "Clone first with scripts/clone_db.py and set DB_NAME in this shell.")

# --- 2. Count SQL statements, connections and BLOB bytes (wraps the driver, not the app)
import mysql.connector  # noqa: E402
import mysql.connector.cursor as _cur_py  # noqa: E402

try:
    import mysql.connector.cursor_cext as _cur_c  # noqa: E402
except Exception:  # C extension not installed
    _cur_c = None

_tls = threading.local()
STATS = {'queries': 0, 'connects': 0, 'blob_bytes': 0, 'rows': 0}


def _blob_size(row):
    vals = row.values() if isinstance(row, dict) else (row or ())
    n = 0
    for v in vals:
        if isinstance(v, (bytes, bytearray)):
            n += len(v)
    return n


def _wrap_execute(fn):
    def wrapper(self, *a, **kw):
        depth = getattr(_tls, 'exec_depth', 0)
        if depth == 0:
            STATS['queries'] += 1
        _tls.exec_depth = depth + 1
        try:
            return fn(self, *a, **kw)
        finally:
            _tls.exec_depth = depth
    return wrapper


def _wrap_fetch(fn, many):
    def wrapper(self, *a, **kw):
        depth = getattr(_tls, 'fetch_depth', 0)
        _tls.fetch_depth = depth + 1
        try:
            result = fn(self, *a, **kw)
        finally:
            _tls.fetch_depth = depth
        if depth == 0 and result:
            rows = result if many else [result]
            STATS['rows'] += len(rows)
            STATS['blob_bytes'] += sum(_blob_size(r) for r in rows)
        return result
    return wrapper


def _patch_module(mod):
    if mod is None:
        return
    for obj in list(vars(mod).values()):
        if not isinstance(obj, type):
            continue
        for name in ('execute', 'executemany'):
            if name in obj.__dict__:
                setattr(obj, name, _wrap_execute(obj.__dict__[name]))
        for name, many in (('fetchone', False), ('fetchall', True), ('fetchmany', True)):
            if name in obj.__dict__:
                setattr(obj, name, _wrap_fetch(obj.__dict__[name], many))


_patch_module(_cur_py)
_patch_module(_cur_c)

_real_connect = mysql.connector.connect


def _counting_connect(*a, **kw):
    STATS['connects'] += 1
    return _real_connect(*a, **kw)


mysql.connector.connect = _counting_connect

# --- 3. App
from website import create_app  # noqa: E402

app = create_app()
app.config.update(TESTING=True, WTF_CSRF_ENABLED=False, MAIL_SUPPRESS_SEND=True)


def _read_one(sql, params=()):
    """Read-only lookup through a plain connection (SELECT only)."""
    conn = _real_connect(host=os.environ.get('DB_HOST', 'localhost'),
                         port=int(os.environ.get('DB_PORT', '3306')),
                         user=os.environ.get('DB_USER', 'root'),
                         password=os.environ.get('DB_PASSWORD', ''),
                         database=DB_NAME)
    try:
        cur = conn.cursor(dictionary=True)
        cur.execute(sql, params)
        row = cur.fetchone()
        cur.fetchall() if cur.with_rows else None
        cur.close()
        return row
    finally:
        conn.close()


def pick_staff(role):
    return _read_one("SELECT id, full_name, role, can_edit FROM users "
                     "WHERE LOWER(TRIM(role)) = %s AND status = 'active' "
                     "AND (`system` = 'admission' OR `system` IS NULL) ORDER BY id LIMIT 1", (role,))


def pick_student(email=None):
    if email:
        return _read_one("SELECT su.id, su.email, a.applicant_id, a.application_status "
                         "FROM student_users su LEFT JOIN applicants a ON a.student_user_id = su.id "
                         "WHERE su.email = %s ORDER BY a.applicant_id DESC LIMIT 1", (email,))
    # Prefer an enrolled student (the heaviest dashboard), else any applicant.
    for where in ("a.application_status = 'Enrolled'", "1=1"):
        row = _read_one("SELECT su.id, su.email, a.applicant_id, a.application_status "
                        "FROM student_users su JOIN applicants a ON a.student_user_id = su.id "
                        "WHERE " + where + " ORDER BY a.applicant_id DESC LIMIT 1")
        if row:
            return row
    return None


def staff_session(user):
    def setup(sess):
        role = (user['role'] or '').strip().lower()
        sess['user_id'] = user['id']
        sess['user_name'] = user['full_name']
        sess['user_role'] = role
        sess['can_edit_student'] = True if role == 'admin' else bool(user.get('can_edit', 1))
    return setup


def student_session(stu):
    def setup(sess):
        sess['student_id'] = stu['id']
        sess['student_email'] = stu['email']
    return setup


def build_plan(args):
    plan = [('public', None, ['/', '/about', '/contact'])]
    missing = []

    stu = pick_student(args.student_email)
    if stu:
        pages = ['/application-status', '/my-statement', '/my-payment-history', '/my-grades',
                 '/my-registration', '/student/clearance']
        if stu.get('applicant_id'):
            pages.append('/enrollment-form/%d' % stu['applicant_id'])
        plan.append(('student (%s)' % (stu.get('application_status') or 'no application'),
                     student_session(stu), pages))
    else:
        missing.append('student')

    admin = pick_staff('admin') or pick_staff('registrar')
    if admin:
        plan.append(('admin/registrar', staff_session(admin), [
            '/admin/dashboard', '/admin/applications/all', '/admin/applications/pending',
            '/admin/applications/enrolling', '/admin/applications/enrolled',
            '/admin/enrollment-checkin/', '/admin/enrollment-checkin/approvals',
            '/api/live-data-version']))
    else:
        missing.append('admin/registrar')

    cashier = pick_staff('cashier')
    if cashier:
        plan.append(('cashier', staff_session(cashier), [
            '/cashier/dashboard', '/cashier/student-records', '/api/live-data-version']))
    else:
        missing.append('cashier')

    acct = pick_staff('accounting')
    if acct:
        plan.append(('accounting', staff_session(acct), [
            '/accounting/dashboard', '/accounting/enrollment-finance/',
            '/accounting/enrollment-finance/pending-down-payments']))
    else:
        missing.append('accounting')
    return plan, missing


def measure(client, url, runs):
    times, last = [], None
    snap = {}
    client.get(url)  # warm-up (template compile, first connection); not counted
    for _ in range(runs):
        before = dict(STATS)
        t0 = time.perf_counter()
        resp = client.get(url)
        dt = (time.perf_counter() - t0) * 1000
        times.append(dt)
        snap = {k: STATS[k] - before[k] for k in STATS}
        last = resp
    return {
        'url': url,
        'status': last.status_code,
        'redirect': last.headers.get('Location', '') if 300 <= last.status_code < 400 else '',
        'ms_median': round(statistics.median(times), 1),
        'ms_min': round(min(times), 1),
        'ms_max': round(max(times), 1),
        'bytes': len(last.data),
        'queries': snap['queries'],
        'connects': snap['connects'],
        'rows': snap['rows'],
        'blob_bytes': snap['blob_bytes'],
    }, last.data


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--label', default='before')
    ap.add_argument('--runs', type=int, default=5)
    ap.add_argument('--student-email', default=None, help='measure this student instead of the auto-picked one')
    args = ap.parse_args()

    out_dir = os.path.join(ROOT, 'perf_reports', args.label)
    os.makedirs(os.path.join(out_dir, 'html'), exist_ok=True)
    # The saved pages contain real student names from the clone: keep them out of git.
    with open(os.path.join(ROOT, 'perf_reports', '.gitignore'), 'w', encoding='utf-8') as fh:
        fh.write('*\n')

    plan, missing = build_plan(args)
    results = []
    for group, setup, urls in plan:
        with app.test_client() as client:
            if setup:
                with client.session_transaction() as sess:
                    setup(sess)
            for url in urls:
                try:
                    r, body = measure(client, url, args.runs)
                except Exception as e:  # keep going; report the page as an error
                    r, body = {'url': url, 'status': 'ERROR: %s' % type(e).__name__}, b''
                r['group'] = group
                results.append(r)
                safe = (group.split(' ')[0] + url).replace('/', '_').strip('_') or 'home'
                with open(os.path.join(out_dir, 'html', safe + '.html'), 'wb') as fh:
                    fh.write(body)
                print('%-18s %-48s %s' % (group[:18], url, r.get('ms_median', r['status'])))

    with open(os.path.join(out_dir, 'results.json'), 'w', encoding='utf-8') as fh:
        json.dump({'label': args.label, 'runs': args.runs, 'db_name_suffix_ok': True,
                   'missing_roles': missing, 'results': results}, fh, indent=2)

    lines = ['# Performance report: %s' % args.label, '',
             'Runs per page: %d (median shown; 1 warm-up run not counted). Database: a clone.' % args.runs, '']
    if missing:
        lines += ['Roles with no active account in the clone (skipped): %s' % ', '.join(missing), '']
    lines += ['| Group | Page | Status | Median ms | Min | Max | Size KB | SQL queries | New DB conns | Rows read | BLOB MB read |',
              '|---|---|---|---|---|---|---|---|---|---|---|']
    for r in results:
        if 'ms_median' not in r:
            lines.append('| %s | %s | %s | | | | | | | | |' % (r['group'], r['url'], r['status']))
            continue
        st = '%s%s' % (r['status'], (' → ' + r['redirect']) if r['redirect'] else '')
        lines.append('| %s | %s | %s | %.0f | %.0f | %.0f | %.1f | %d | %d | %d | %.2f |' % (
            r['group'], r['url'], st, r['ms_median'], r['ms_min'], r['ms_max'], r['bytes'] / 1024,
            r['queries'], r['connects'], r['rows'], r['blob_bytes'] / 1048576))
    with open(os.path.join(out_dir, 'report.md'), 'w', encoding='utf-8') as fh:
        fh.write('\n'.join(lines) + '\n')
    print('\nSaved: %s' % os.path.relpath(out_dir, ROOT))


if __name__ == '__main__':
    main()
