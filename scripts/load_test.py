"""Load test: page speed under many concurrent users (real HTTP, cloned database).

SAFETY
  * Refuses to run unless DB_NAME ends with _test, _clone or _perf, and never
    prints the database password.
  * Sets a known password on a few existing accounts in the clone so virtual users can
    log in. Nothing here should ever point at the production database.
  * E-mail is switched off for this process; Hostinger Mail API tokens are cleared.

WHY A SEPARATE SERVER
  * The app runs in a child process (Waitress, the Windows WSGI server) and the load
    generator runs here, so measuring does not compete with the app for the GIL.
  * This is one app process with N threads. Production runs gunicorn with several
    worker processes, so absolute numbers on a laptop are a lower bound; the shape
    (how latency grows with users) is what to watch.

USAGE
    py scripts/clone_db.py pgpc_perf_clone --drop
    $env:DB_NAME = "pgpc_perf_clone"          (PowerShell)
    py scripts/load_test.py --label baseline --levels 1,5,10,25,50 --duration 10
    py scripts/load_test.py --label prodlike --processes 4 --levels 10,25,50,75,100
    py scripts/load_test.py --label quick --levels 5,20 --duration 5

--processes N starts N app processes (like N gunicorn workers) on ports port..port+N-1
and spreads the virtual users over them.

Output: perf_reports/load_<label>/report.md, results.json, server.log
"""

import argparse
import json
import os
import platform
import random
import re
import statistics
import subprocess
import sys
import threading
import time
from http.client import HTTPConnection, HTTPException
from urllib.parse import urlencode

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
os.chdir(ROOT)

# --- safety switches BEFORE the app or .env is loaded (shell values win over .env) ---
os.environ['MAIL_SERVER'] = '127.0.0.1'
os.environ['MAIL_PORT'] = '2525'
os.environ['MAIL_USE_TLS'] = 'False'
os.environ['MAIL_USE_SSL'] = 'False'
os.environ['HOSTINGER_MAIL_API_TOKEN'] = ''
os.environ['FLASK_PREFERRED_URL_SCHEME'] = 'http'
os.environ['FLASK_DEBUG'] = 'False'

from dotenv import load_dotenv  # noqa: E402

load_dotenv(os.path.join(ROOT, '.env'))

DB_NAME = os.environ.get('DB_NAME', '')
if not DB_NAME.endswith(('_test', '_clone', '_perf')):
    sys.exit('Refusing to run: DB_NAME must end with _test, _clone or _perf '
             '(a cloned database). Clone first: py scripts/clone_db.py pgpc_perf_clone --drop')

PASSWORD = 'Pgpc-LoadTest-2026!'

# mix of visitors: anonymous parents/students, staff dashboards, cashier, accounting, student
ROLE_WEIGHTS = [('anon', 40), ('admin', 25), ('cashier', 15), ('accounting', 10), ('student', 10)]

PUBLIC_PAGES = ['/', '/about', '/contact', '/admin', '/student-login']
ADMIN_PAGES = ['/admin/dashboard', '/admin/applications/all', '/admin/applications/pending',
               '/admin/applications/enrolling', '/admin/applications/enrolled',
               '/admin/enrollment-checkin/', '/admin/enrollment-checkin/approvals',
               '/api/live-data-version']
CASHIER_PAGES = ['/cashier/dashboard', '/cashier/student-records', '/api/live-data-version']
ACCOUNTING_PAGES = ['/accounting/dashboard', '/accounting/enrollment-finance/',
                    '/accounting/enrollment-finance/pending-down-payments']
STUDENT_PAGES = ['/application-status', '/my-statement', '/my-payment-history', '/my-grades',
                 '/my-registration', '/student/clearance']


# ---------------------------------------------------------------------------
# database helpers
# ---------------------------------------------------------------------------

def db_connect(database=None):
    import mysql.connector
    return mysql.connector.connect(
        host=os.environ.get('DB_HOST', 'localhost'),
        port=int(os.environ.get('DB_PORT', '3306')),
        user=os.environ.get('DB_USER', 'root'),
        password=os.environ.get('DB_PASSWORD', ''),
        database=database or DB_NAME,
        autocommit=True,
    )


def seed_accounts():
    """Put a known password on a few existing accounts in the clone. Returns a dict
    with usernames/e-mails (kept in memory, never printed)."""
    from werkzeug.security import generate_password_hash

    # Low iteration count only for the throwaway clone: login time is not part of the
    # measurement, and this keeps the setup of 50+ virtual users quick.
    password_hash = generate_password_hash(PASSWORD, method='pbkdf2:sha256:1000')

    conn = db_connect()
    cur = conn.cursor(dictionary=True)

    def first(sql, params=()):
        cur.execute(sql, params)
        return cur.fetchone()

    staff_base = ("SELECT id, username, role FROM users "
                  "WHERE status = 'active' AND (`system` = 'admission' OR `system` IS NULL) "
                  "AND LOWER(TRIM(role)) = %s ORDER BY id LIMIT 1")
    admin = first(staff_base, ('admin',)) or first(staff_base, ('registrar',))
    cashier = first(staff_base, ('cashier',))
    accounting = first(staff_base, ('accounting',))
    missing = [name for name, row in (('admin/registrar', admin), ('cashier', cashier),
                                      ('accounting', accounting)) if not row]

    student = first(
        "SELECT su.id, su.email, a.applicant_id, a.application_status "
        "FROM student_users su JOIN applicants a ON a.student_user_id = su.id "
        "WHERE su.is_verified = 1 "
        "ORDER BY (a.application_status = 'Enrolled') DESC, a.applicant_id DESC LIMIT 1")
    if student is None:
        student = first(
            "SELECT su.id, su.email, NULL AS applicant_id, NULL AS application_status "
            "FROM student_users su WHERE su.is_verified = 1 ORDER BY su.id DESC LIMIT 1")
    if not student:
        missing.append('student')
    if missing:
        cur.close()
        conn.close()
        sys.exit('Clone is missing active accounts for: %s' % ', '.join(missing))

    for row in (admin, cashier, accounting):
        cur.execute('UPDATE users SET password_hash = %s WHERE id = %s', (password_hash, row['id']))
    cur.execute('UPDATE student_users SET password = %s, is_verified = 1 WHERE id = %s',
                (password_hash, student['id']))
    try:
        cur.execute("UPDATE system_settings SET setting_value = '0' WHERE setting_key = 'maintenance_mode'")
    except Exception:
        pass
    cur.close()
    conn.close()

    student_pages = list(STUDENT_PAGES)
    if student.get('applicant_id'):
        student_pages.append('/enrollment-form/%d' % student['applicant_id'])

    return {
        'pages': {'anon': PUBLIC_PAGES, 'admin': ADMIN_PAGES, 'cashier': CASHIER_PAGES,
                  'accounting': ACCOUNTING_PAGES, 'student': student_pages},
        'accounts': {
            'admin': {'kind': 'staff', 'username': admin['username']},
            'cashier': {'kind': 'staff', 'username': cashier['username']},
            'accounting': {'kind': 'staff', 'username': accounting['username']},
            'student': {'kind': 'student', 'email': student['email']},
        },
    }


# ---------------------------------------------------------------------------
# tiny HTTP session (cookies + keep-alive + CSRF token)
# ---------------------------------------------------------------------------

CSRF_META = re.compile(rb'<meta[^>]+name=["\']csrf-token["\'][^>]+content=["\']([^"\']+)', re.I)
CSRF_META_REV = re.compile(rb'<meta[^>]+content=["\']([^"\']+)["\'][^>]+name=["\']csrf-token["\']', re.I)


def extract_csrf(html):
    m = CSRF_META.search(html) or CSRF_META_REV.search(html)
    return m.group(1).decode('ascii') if m else ''


class Resp:
    def __init__(self, status, headers, body, ms):
        self.status = status
        self.headers = headers
        self.body = body
        self.ms = ms


class Session:
    def __init__(self, host, port, timeout=60):
        self.host = host
        self.port = port
        self.timeout = timeout
        self.cookies = {}
        self.conn = self._connect()

    def _connect(self):
        return HTTPConnection(self.host, self.port, timeout=self.timeout)

    def close(self):
        try:
            self.conn.close()
        except Exception:
            pass

    def _reconnect(self):
        self.close()
        self.conn = self._connect()

    def request(self, method, path, form=None):
        headers = {'User-Agent': 'PGPC-LoadTest/1.0', 'Accept': 'text/html,*/*;q=0.8'}
        if self.cookies:
            headers['Cookie'] = '; '.join('%s=%s' % kv for kv in self.cookies.items())
        body = None
        if form is not None:
            body = urlencode(form).encode('ascii')
            headers['Content-Type'] = 'application/x-www-form-urlencoded'
        t0 = time.perf_counter()
        try:
            self.conn.request(method, path, body=body, headers=headers)
            raw = self.conn.getresponse()
        except (HTTPException, OSError):
            self._reconnect()
            raise
        data = raw.read()
        ms = (time.perf_counter() - t0) * 1000.0
        resp_headers = {}
        for name, value in raw.getheaders():
            lname = name.lower()
            if lname == 'set-cookie':
                pair = value.split(';', 1)[0]
                if '=' in pair:
                    key, val = pair.split('=', 1)
                    self.cookies[key.strip()] = val.strip()
            resp_headers[lname] = value
        return Resp(raw.status, resp_headers, data, ms)


def login(session, accounts, role):
    if role == 'anon':
        return
    acct = accounts[role]
    if acct['kind'] == 'staff':
        page = session.request('GET', '/admin')
        if page.status != 200:
            raise RuntimeError('staff login page returned %s' % page.status)
        token = extract_csrf(page.body)
        resp = session.request('POST', '/admin_login',
                               {'username': acct['username'], 'password': PASSWORD, 'csrf_token': token})
        if resp.status not in (302, 303):
            raise RuntimeError('staff login rejected (HTTP %s)' % resp.status)
        location = resp.headers.get('location', '')
        if 'admin_login' in location or location.endswith('/admin'):
            raise RuntimeError('staff credentials rejected')
    else:
        page = session.request('GET', '/student-login')
        if page.status != 200:
            raise RuntimeError('student login page returned %s' % page.status)
        token = extract_csrf(page.body)
        resp = session.request('POST', '/student-login',
                               {'email': acct['email'], 'password': PASSWORD, 'csrf_token': token})
        if resp.status not in (302, 303):
            raise RuntimeError('student login rejected (HTTP %s)' % resp.status)
        location = resp.headers.get('location', '')
        if 'student-login' in location or 'student_login' in location:
            raise RuntimeError('student credentials rejected')


# ---------------------------------------------------------------------------
# statistics helpers
# ---------------------------------------------------------------------------

def pct(sorted_values, q):
    if not sorted_values:
        return 0.0
    if len(sorted_values) == 1:
        return sorted_values[0]
    pos = (len(sorted_values) - 1) * q
    lo = int(pos)
    hi = min(lo + 1, len(sorted_values) - 1)
    frac = pos - lo
    return sorted_values[lo] * (1 - frac) + sorted_values[hi] * frac


def summarise(values):
    values = sorted(values)
    return {
        'median': round(statistics.median(values), 1) if values else 0.0,
        'p90': round(pct(values, 0.90), 1),
        'p95': round(pct(values, 0.95), 1),
        'p99': round(pct(values, 0.99), 1),
        'max': round(values[-1], 1) if values else 0.0,
    }


# ---------------------------------------------------------------------------
# database + load samplers
# ---------------------------------------------------------------------------

DB_VARS = ('Questions', 'Com_select', 'Connections', 'Threads_connected', 'Threads_running',
           'Innodb_rows_read')


def db_snapshot(conn):
    cur = conn.cursor()
    placeholders = ', '.join(['%s'] * len(DB_VARS))
    cur.execute('SHOW GLOBAL STATUS WHERE Variable_name IN (%s)' % placeholders, DB_VARS)
    out = {name: int(value) for name, value in cur.fetchall()}
    cur.close()
    return out


class DbSampler(threading.Thread):
    def __init__(self, conn, stop_event):
        super().__init__(daemon=True)
        self.conn = conn
        self.stop_event = stop_event
        self.max_connected = 0
        self.max_running = 0
        self.error = None

    def run(self):
        try:
            while not self.stop_event.is_set():
                cur = self.conn.cursor()
                cur.execute("SHOW GLOBAL STATUS WHERE Variable_name IN "
                            "('Threads_connected','Threads_running')")
                status = {name: int(value) for name, value in cur.fetchall()}
                cur.close()
                self.max_connected = max(self.max_connected, status.get('Threads_connected', 0))
                self.max_running = max(self.max_running, status.get('Threads_running', 0))
                time.sleep(0.2)
        except Exception as e:  # sampler must never break the run
            self.error = '%s: %s' % (type(e).__name__, e)


# ---------------------------------------------------------------------------
# one virtual user
# ---------------------------------------------------------------------------

class VirtualUser(threading.Thread):
    def __init__(self, role, accounts, workload, endpoint, start_event, stop_event, think_ms):
        super().__init__(daemon=True)
        self.role = role
        self.accounts = accounts
        self.workload = workload
        self.endpoint = endpoint
        self.start_event = start_event
        self.stop_event = stop_event
        self.think_ms = think_ms
        self.ready = threading.Event()
        self.error = None
        self.results = []          # (path, ms, status, bytes, error_name)

    def run(self):
        session = None
        try:
            session = Session(self.endpoint[0], self.endpoint[1])
            login(session, self.accounts, self.role)
            self.ready.set()
            self.start_event.wait()
            pages = self.workload[self.role]
            index = 0
            while not self.stop_event.is_set():
                path = pages[index % len(pages)]
                index += 1
                t_think = random.uniform(0, self.think_ms / 1000.0) if self.think_ms else 0
                if t_think:
                    time.sleep(t_think)
                try:
                    resp = session.request('GET', path)
                    self.results.append((path, resp.ms, resp.status, len(resp.body), ''))
                except Exception as e:
                    self.results.append((path, 0.0, 0, 0, type(e).__name__))
        except Exception as e:
            self.error = '%s: %s' % (type(e).__name__, e)
            self.ready.set()
        finally:
            if session is not None:
                session.close()


# ---------------------------------------------------------------------------
# server side (child process)
# ---------------------------------------------------------------------------

def serve(host, port, threads):
    from waitress import serve as waitress_serve
    from website import create_app
    app = create_app()
    waitress_serve(app, host=host, port=port, threads=threads, ident=None,
                   connection_limit=500, channel_timeout=180)


def wait_for_server(host, port, timeout=90):
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            conn = HTTPConnection(host, port, timeout=5)
            conn.request('GET', '/')
            resp = conn.getresponse()
            resp.read()
            conn.close()
            if resp.status == 200:
                return True
        except (HTTPException, OSError):
            pass
        time.sleep(0.5)
    return False


# ---------------------------------------------------------------------------
# one concurrency level
# ---------------------------------------------------------------------------

def level_plan(level):
    roles = []
    remaining = level
    for role, weight in ROLE_WEIGHTS:
        take = max(1, round(level * weight / 100.0)) if remaining > 0 else 0
        take = min(take, remaining)
        roles.extend([role] * take)
        remaining -= take
    while remaining > 0:
        roles.append('anon')
        remaining -= 1
    return roles


def run_level(level, data, endpoints, duration, think_ms):
    accounts = data['accounts']
    workload = data['pages']
    roles = level_plan(level)

    start_event = threading.Event()
    stop_event = threading.Event()

    users = [VirtualUser(role, accounts, workload, endpoints[i % len(endpoints)],
                         start_event, stop_event, think_ms)
             for i, role in enumerate(roles)]
    login_deadline = time.time() + max(120, 3 * level)
    for user in users:
        user.start()
    for user in users:
        while not user.ready.is_set():
            if time.time() > login_deadline:
                stop_event.set()
                raise RuntimeError('timed out waiting for virtual users to log in')
            time.sleep(0.02)

    login_errors = sorted({u.error for u in users if u.error})
    if login_errors:
        stop_event.set()
        for user in users:
            user.join(timeout=5)
        raise RuntimeError('virtual user setup failed: ' + '; '.join(login_errors))

    db_conn = None
    sampler = None
    db_before = db_after = None
    try:
        db_conn = db_connect()
        db_before = db_snapshot(db_conn)
        sampler_stop = threading.Event()
        sampler = DbSampler(db_conn, sampler_stop)
        sampler.start()

        t0 = time.perf_counter()
        start_event.set()
        time.sleep(duration)
        stop_event.set()
        for user in users:
            user.join(timeout=120)
        elapsed = time.perf_counter() - t0

        sampler_stop.set()
        sampler.join(timeout=10)
        db_after = db_snapshot(db_conn)
    finally:
        if db_conn:
            try:
                db_conn.close()
            except Exception:
                pass

    results = [row for user in users for row in user.results]
    times = [row[1] for row in results if row[4] == '']
    errors = [row for row in results if row[4] != '']
    bad_status = [row for row in results if row[4] == '' and row[2] >= 500]
    redirects = [row for row in results if row[4] == '' and 300 <= row[2] < 400]
    status_counts = {}
    for row in results:
        key = 'ERR' if row[4] else str(row[2])
        status_counts[key] = status_counts.get(key, 0) + 1

    page_stats = {}
    for row in results:
        path = row[0]
        entry = page_stats.setdefault(path, {'times': [], 'errors': 0, 'non200': 0})
        if row[4]:
            entry['errors'] += 1
        else:
            entry['times'].append(row[1])
            if row[2] != 200:
                entry['non200'] += 1
    pages_out = {}
    for path, entry in sorted(page_stats.items()):
        stats = summarise(entry['times'])
        stats.update(count=len(entry['times']) + entry['errors'], errors=entry['errors'],
                     non200=entry['non200'])
        pages_out[path] = stats

    db_out = {}
    if db_before and db_after and elapsed > 0:
        db_out = {
            'queries_per_sec': round((db_after.get('Questions', 0) - db_before.get('Questions', 0)) / elapsed, 1),
            'selects_per_sec': round((db_after.get('Com_select', 0) - db_before.get('Com_select', 0)) / elapsed, 1),
            'new_connections': db_after.get('Connections', 0) - db_before.get('Connections', 0),
            'max_threads_connected': sampler.max_connected if sampler else None,
            'max_threads_running': sampler.max_running if sampler else None,
        }

    return {
        'users': level,
        'duration_s': round(elapsed, 2),
        'requests': len(results),
        'rps': round(len(results) / elapsed, 2) if elapsed > 0 else 0,
        'errors': len(errors) + len(bad_status),
        'transport_errors': len(errors),
        'http_5xx': len(bad_status),
        'redirects': len(redirects),
        'status_counts': status_counts,
        'latency_ms': summarise(times),
        'db': db_out,
        'pages': pages_out,
    }


# ---------------------------------------------------------------------------
# main
# ---------------------------------------------------------------------------

def main():
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--serve', action='store_true', help=argparse.SUPPRESS)
    parser.add_argument('--label', default='run')
    parser.add_argument('--levels', default='1,5,10,25,50')
    parser.add_argument('--duration', type=float, default=10.0, help='seconds per level')
    parser.add_argument('--think-ms', type=float, default=0.0,
                        help='maximum random pause between requests (0 = stress test)')
    parser.add_argument('--host', default='127.0.0.1')
    parser.add_argument('--port', type=int, default=5055)
    parser.add_argument('--server-threads', type=int, default=0,
                        help='Waitress threads per process (default: enough per process + 8)')
    parser.add_argument('--processes', type=int, default=1,
                        help='app processes, like gunicorn workers (each gets its own port)')
    parser.add_argument('--external', action='store_true',
                        help='use an already-running server at --host:--port')
    args = parser.parse_args()

    if args.serve:
        serve(args.host, args.port, args.server_threads or 64)
        return

    levels = [int(x) for x in args.levels.split(',') if x.strip()]
    if not levels:
        sys.exit('No levels given')
    max_level = max(levels)
    processes = max(1, args.processes)
    per_process_users = (max_level + processes - 1) // processes
    server_threads = args.server_threads or max(32, per_process_users + 8)
    endpoints = [(args.host, args.port + i) for i in range(processes)] if not args.external \
        else [(args.host, args.port)]

    out_dir = os.path.join(ROOT, 'perf_reports', 'load_%s' % args.label)
    os.makedirs(out_dir, exist_ok=True)

    print('Cloned database: %s (suffix ok)' % DB_NAME)
    print('Seeding load-test credentials for existing accounts...')
    data = seed_accounts()
    print('Warming up...')

    servers = []
    server_logs = []
    try:
        if not args.external:
            env = dict(os.environ)
            for i, (host, port) in enumerate(endpoints):
                log_path = os.path.join(out_dir, 'server.log' if processes == 1 else 'server_%d.log' % (i + 1))
                log = open(log_path, 'wb')
                server_logs.append(log)
                cmd = [sys.executable, os.path.abspath(__file__), '--serve', '--host', host,
                       '--port', str(port), '--server-threads', str(server_threads)]
                servers.append(subprocess.Popen(cmd, cwd=ROOT, env=env, stdout=log,
                                                stderr=subprocess.STDOUT))
            for host, port in endpoints:
                if not wait_for_server(host, port):
                    sys.exit('Server on port %d did not start; see %s' %
                             (port, os.path.join(out_dir, 'server*.log')))
        else:
            if not wait_for_server(args.host, args.port, timeout=15):
                sys.exit('No server answering at http://%s:%d/' % (args.host, args.port))

        # warm-up: one real login per role and one GET per page on every process
        # (templates and the small caches are per process)
        warm_errors = []
        warm_redirects = []
        for host, port in endpoints:
            for role in ('anon', 'admin', 'cashier', 'accounting', 'student'):
                session = Session(host, port)
                try:
                    login(session, data['accounts'], role)
                    for path in data['pages'][role]:
                        resp = session.request('GET', path)
                        if role == 'anon' or resp.status == 200:
                            continue
                        location = resp.headers.get('location', '')
                        if resp.status in (301, 302, 303, 307, 308) and 'login' not in location.lower():
                            warm_redirects.append('%s %s -> %s %s' % (role, path, resp.status, location))
                        else:
                            warm_errors.append('%s %s -> %s %s' % (role, path, resp.status, location))
                except Exception as e:
                    warm_errors.append('%s login failed: %s: %s' % (role, type(e).__name__, e))
                finally:
                    session.close()
        if warm_errors:
            sys.exit('Warm-up failed:\n  ' + '\n  '.join(sorted(set(warm_errors))))
        if warm_redirects:
            print('Warm-up notes (normal app redirects, still measured):')
            for note in warm_redirects:
                print('  ' + note)
        print('Warm-up ok (all roles log in, protected pages reachable).\n')

        print('%6s %8s %8s %8s %8s %8s %8s %8s %8s' %
              ('users', 'reqs', 'rps', 'p50', 'p95', 'p99', 'max', 'errors', 'db_q/s'))
        results = []
        for level in levels:
            level_result = run_level(level, data, endpoints, args.duration, args.think_ms)
            results.append(level_result)
            lat = level_result['latency_ms']
            print('%6d %8d %8.1f %8.0f %8.0f %8.0f %8.0f %8d %8s' % (
                level, level_result['requests'], level_result['rps'], lat['median'], lat['p95'],
                lat['p99'], lat['max'], level_result['errors'],
                level_result['db'].get('queries_per_sec', '-')))

        write_report(out_dir, args, levels, results, server_threads, processes)
        print('\nSaved: %s' % os.path.relpath(out_dir, ROOT))
    finally:
        for server in servers:
            server.terminate()
        for server in servers:
            try:
                server.wait(timeout=15)
            except subprocess.TimeoutExpired:
                server.kill()
        for log in server_logs:
            log.close()


def mysql_max_connections():
    try:
        conn = db_connect()
        cur = conn.cursor()
        cur.execute('SELECT @@max_connections')
        value = int(cur.fetchone()[0])
        cur.close()
        conn.close()
        return value
    except Exception:
        return None


def write_report(out_dir, args, levels, results, server_threads, processes):
    import datetime

    max_connections = mysql_max_connections()
    payload = {
        'generated_at': datetime.datetime.now().isoformat(timespec='seconds'),
        'python': sys.version.split()[0],
        'platform': platform.platform(),
        'cpu_count': os.cpu_count(),
        'database': DB_NAME + ' (clone)',
        'server': 'waitress, %d process(es), %d threads each' % (processes, server_threads),
        'mysql_max_connections': max_connections,
        'levels': levels,
        'duration_s': args.duration,
        'think_ms': args.think_ms,
        'results': results,
    }
    with open(os.path.join(out_dir, 'results.json'), 'w', encoding='utf-8') as fh:
        json.dump(payload, fh, indent=2)

    load_line = ('- Load: %d s per level, no think time (stress test)' % args.duration
                 if not args.think_ms else
                 '- Load: %d s per level, up to %.0f ms think time' % (args.duration, args.think_ms))
    lines = [
        '# Load test: %s' % args.label, '',
        '- When: %s' % payload['generated_at'],
        '- Machine: %s, Python %s, %s CPUs' % (payload['platform'], payload['python'], payload['cpu_count']),
        '- Database: `%s` (local; a clone, never production)' % payload['database'],
        '- App server: %s' % payload['server'],
        '- MySQL max_connections: %s' % (max_connections if max_connections else 'unknown'),
        load_line,
        '- Workload mix: public pages (40%), admin/registrar (25%), cashier (15%), '
        'accounting (10%), student (10%)',
        '',
        'Note: MySQL runs on the same machine as the app; production has separate network '
        'latency. Each process is a separate Python process (like a gunicorn worker), so '
        'adding processes is how this app gets more CPU cores.',
        '',
        '## Results per concurrency level', '',
        '| Users | Requests | Req/s | Median ms | p90 | p95 | p99 | Max ms | Errors | Redirects | DB queries/s | DB max conns |',
        '|---|---|---|---|---|---|---|---|---|---|---|---|',
    ]
    for r in results:
        lat = r['latency_ms']
        lines.append('| %d | %d | %.1f | %.0f | %.0f | %.0f | %.0f | %.0f | %d | %d | %s | %s |' % (
            r['users'], r['requests'], r['rps'], lat['median'], lat['p90'], lat['p95'], lat['p99'],
            lat['max'], r['errors'], r['redirects'],
            r['db'].get('queries_per_sec', '-'), r['db'].get('max_threads_connected', '-')))

    worst = results[-1]
    lines += ['', '## Slowest pages at %d concurrent users' % worst['users'], '',
              '| Page | Count | Median ms | p95 | p99 | Max ms | Errors | Non-200 |',
              '|---|---|---|---|---|---|---|---|']
    ordered = sorted(worst['pages'].items(), key=lambda kv: kv[1]['p95'], reverse=True)
    for path, s in ordered[:20]:
        lines.append('| %s | %d | %.0f | %.0f | %.0f | %.0f | %d | %d |' % (
            path, s['count'], s['median'], s['p95'], s['p99'], s['max'], s['errors'], s['non200']))

    lines += ['', '## Status codes at %d users' % worst['users'], '']
    for status, count in sorted(worst['status_counts'].items()):
        lines.append('* %s: %d' % (status, count))

    with open(os.path.join(out_dir, 'report.md'), 'w', encoding='utf-8') as fh:
        fh.write('\n'.join(lines) + '\n')


if __name__ == '__main__':
    main()
