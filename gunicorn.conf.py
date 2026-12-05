"""gunicorn settings (perf, 2026-12-04).

gunicorn reads this file by itself when it is started from this folder (the systemd service's
WorkingDirectory), so the existing service picks it up at the next restart. Settings given on
the command line (for example --workers 3 --bind 127.0.0.1:8000 in the service's ExecStart)
still win over this file.

Why: with the old setting (3 plain workers) only 3 requests could run at the same time; one
slow page (an Excel export, a long list) made every other user wait -> "loading" everywhere.
With threads each worker answers several requests at once.

Change without editing this file (in .env or the service's Environment=):
    GUNICORN_WORKERS=3      number of worker processes (default: from CPU cores and RAM)
    GUNICORN_THREADS=4      threads per worker; 1 = old behaviour (plain sync workers)
    GUNICORN_TIMEOUT=120
To undo completely: delete this file and restart the service.
"""

import os
import multiprocessing


def _env_int(name, default):
    try:
        return int(os.environ.get(name, '') or default)
    except ValueError:
        return default


def _ram_mb():
    try:
        with open('/proc/meminfo') as fh:
            for line in fh:
                if line.startswith('MemTotal:'):
                    return int(line.split()[1]) // 1024
    except OSError:
        pass
    return 0


def _auto_workers():
    cores = multiprocessing.cpu_count() or 1
    want = cores + 1
    ram = _ram_mb()
    if ram:
        # ~220 MB per worker; keep ~40 % of the RAM for MySQL/MariaDB and the system
        want = min(want, max(2, int(ram * 0.6 // 220)))
    return max(2, min(want, 9))


workers = _env_int('GUNICORN_WORKERS', 0) or _auto_workers()
threads = max(1, _env_int('GUNICORN_THREADS', 4))
worker_class = 'gthread' if threads > 1 else 'sync'
timeout = _env_int('GUNICORN_TIMEOUT', 120)
graceful_timeout = 30
keepalive = 5
# replace each worker after ~2000 requests (staggered) so memory cannot slowly grow for weeks
max_requests = _env_int('GUNICORN_MAX_REQUESTS', 2000)
max_requests_jitter = 200
