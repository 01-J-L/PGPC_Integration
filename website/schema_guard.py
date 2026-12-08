"""2026-12-D: "does this new table exist yet?" without breaking the caller's transaction.

The new features read tables added by migrations 0024-0028. On a server where the migration has
not run, a SELECT on a missing table would raise, and rolling the session back to recover would
throw away the caller's pending work (e.g. a check-in). So callers ask first. A positive answer
is cached for the life of the process; a negative one is re-checked after 60 s, so applying the
migration needs no restart.
"""

import time

from sqlalchemy import text

_cache = {}
RECHECK_SECONDS = 60


def table_exists(name):
    hit = _cache.get(name)
    now = time.time()
    if hit is not None and (hit[0] or now - hit[1] < RECHECK_SECONDS):
        return hit[0]
    from website import db
    try:
        ok = db.session.execute(text("SELECT 1 FROM information_schema.TABLES WHERE TABLE_SCHEMA = DATABASE() "
                                     "AND TABLE_NAME = :t"), {'t': name}).fetchone() is not None
    except Exception:
        ok = False
    _cache[name] = (ok, now)
    return ok


def migration_applied(migration_id):
    """Is this migration recorded in `schema_migrations`? For tables that also need seeded rows: db.create_all()
    creates a missing table at start-up, but EMPTY. Cached like table_exists()."""
    key = 'migration:' + migration_id
    hit = _cache.get(key)
    now = time.time()
    if hit is not None and (hit[0] or now - hit[1] < RECHECK_SECONDS):
        return hit[0]
    from website import db
    ok = table_exists('schema_migrations') and db.session.execute(
        text("SELECT 1 FROM schema_migrations WHERE id = :i"), {'i': migration_id}).fetchone() is not None
    _cache[key] = (ok, now)
    return ok


def forget(name=None):
    """Tests: drop the cached answer (all tables when name is None)."""
    if name is None:
        _cache.clear()
    else:
        _cache.pop(name, None)
