"""Small in-process caches for data that every request used to re-read from MySQL
(perf-optimization, phase 2).

Nothing here writes to the database. Every cache is per gunicorn worker and short-lived.
So that a change made by staff is seen at once by ALL workers (not only the one that
handled the edit), every successful staff POST touches a small "version" file in the
Flask instance folder; each worker drops its cached values when that file changes.
If the file cannot be written, the caches still expire on their own (TTL).
"""

import os
import threading
import time

_lock = threading.Lock()
_values = {}                 # key -> (stored_at, version, value)
_version_path = None
_local_version = 0.0         # used when the version file is unavailable


def init_app(app):
    """Wire the version file and the 'staff changed something' hook into the app."""
    global _version_path
    try:
        os.makedirs(app.instance_path, exist_ok=True)
        _version_path = os.path.join(app.instance_path, 'content_version.stamp')
    except OSError as e:
        print(f"[WARN] perf cache: instance folder unavailable ({e}); caches use TTL only")
        _version_path = None

    from flask import request, session

    @app.after_request
    def _bump_after_staff_write(resp):
        try:
            if (request.method in ('POST', 'PUT', 'PATCH', 'DELETE') and resp.status_code < 400
                    and _is_staff_session(session)):
                bump()
        except Exception as e:          # never let the cache break a response
            print(f"[WARN] perf cache bump failed: {e}")
        return resp


def _is_staff_session(session):
    if session.get('user_role') or session.get('is_superadmin'):
        return True
    try:
        from flask_login import current_user
        return bool(current_user and current_user.is_authenticated)
    except Exception:
        return False


def current_version():
    if _version_path:
        try:
            return os.stat(_version_path).st_mtime_ns
        except FileNotFoundError:
            return 0
        except OSError:
            pass
    return _local_version


def bump():
    """Mark every cached value (in every worker) as out of date."""
    global _local_version
    _local_version = time.time()
    with _lock:
        _values.clear()
    if _version_path:
        try:
            with open(_version_path, 'w', encoding='ascii') as fh:
                fh.write('%.6f\n' % time.time())
            now = time.time()
            os.utime(_version_path, (now, now))
        except OSError as e:
            print(f"[WARN] perf cache: cannot write version file ({e}); other workers refresh by TTL")


def cached(key, ttl, compute, keep=lambda value: True):
    """Return the cached value for `key`, or compute() it and cache it for `ttl` seconds.
    ttl <= 0 turns caching off. `keep(value)` can refuse to cache a value (e.g. an error)."""
    if ttl <= 0:
        return compute()
    version = current_version()          # read BEFORE computing: an edit during compute wins
    with _lock:
        entry = _values.get(key)
    if entry:
        stored_at, stored_version, value = entry
        if time.monotonic() - stored_at < ttl and stored_version == version:
            return value
    value = compute()
    if keep(value):
        with _lock:
            _values[key] = (time.monotonic(), version, value)
    return value


def clear():
    with _lock:
        _values.clear()


def env_seconds(name, default):
    try:
        return max(0.0, float(os.environ.get(name, default)))
    except (TypeError, ValueError):
        return float(default)
