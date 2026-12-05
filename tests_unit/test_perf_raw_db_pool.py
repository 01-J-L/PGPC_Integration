"""perf 2026-12-04: the raw get_db_connection() reuses connections (website/raw_db_pool.py).

Runs without MySQL: a fake connection object records what the pool does with it."""

import gc

import pytest

from website import raw_db_pool


class FakeConn:
    opened = 0

    def __init__(self):
        FakeConn.opened += 1
        self.n = FakeConn.opened
        self.alive = True
        self.closed = False
        self.rollbacks = 0
        self.commits = 0
        self.autocommit = False

    def is_connected(self):
        return self.alive and not self.closed

    def cursor(self, *args, **kwargs):
        return ('cursor', args, kwargs)

    def rollback(self):
        self.rollbacks += 1

    def commit(self):
        self.commits += 1

    def close(self):
        self.closed = True


@pytest.fixture(autouse=True)
def fresh_pool(monkeypatch):
    monkeypatch.setenv('RAW_DB_POOL_SIZE', '3')
    raw_db_pool.dispose()
    FakeConn.opened = 0
    yield
    raw_db_pool.dispose()


def test_connection_is_reused_and_rolled_back_on_close():
    c1 = raw_db_pool.get(FakeConn)
    real = c1._fairy.dbapi_connection
    assert c1.cursor(dictionary=True) == ('cursor', (), {'dictionary': True})
    c1.commit()
    c1.close()
    assert real.rollbacks == 1 and real.commits == 1 and not real.closed
    c2 = raw_db_pool.get(FakeConn)
    assert c2._fairy.dbapi_connection is real          # same connection, no new login
    assert FakeConn.opened == 1
    c2.close()


def test_double_close_and_use_after_close_behave_like_a_closed_connection():
    c = raw_db_pool.get(FakeConn)
    c.close()
    c.close()                                           # no error, nothing returned twice
    assert c.is_connected() is False
    with pytest.raises(Exception):
        c.cursor()
    a = raw_db_pool.get(FakeConn)
    b = raw_db_pool.get(FakeConn)
    assert a._fairy.dbapi_connection is not b._fairy.dbapi_connection
    a.close(), b.close()


def test_busy_pool_opens_more_connections_never_waits():
    conns = [raw_db_pool.get(FakeConn) for _ in range(8)]   # pool size 3, overflow unlimited
    assert FakeConn.opened == 8
    assert len({id(c._fairy.dbapi_connection) for c in conns}) == 8
    for c in conns:
        c.close()


def test_dead_connection_is_replaced():
    c = raw_db_pool.get(FakeConn)
    real = c._fairy.dbapi_connection
    c.close()
    real.alive = False                                  # e.g. MySQL restarted
    c2 = raw_db_pool.get(FakeConn)
    assert c2._fairy.dbapi_connection is not real and c2.is_connected()
    c2.close()


def test_autocommit_change_is_undone_before_reuse():
    c = raw_db_pool.get(FakeConn)
    real = c._fairy.dbapi_connection
    c.autocommit = True
    assert real.autocommit is True
    c.close()
    assert real.autocommit is False


def test_with_block_returns_connection():
    with raw_db_pool.get(FakeConn) as c:
        real = c._fairy.dbapi_connection
    assert real.rollbacks == 1
    assert raw_db_pool.get(FakeConn)._fairy.dbapi_connection is real


def test_forgotten_connection_is_rolled_back_before_reuse():
    c = raw_db_pool.get(FakeConn)
    real = c._fairy.dbapi_connection
    del c
    gc.collect()
    assert real.rollbacks >= 1
    c2 = raw_db_pool.get(FakeConn)
    assert c2._fairy.dbapi_connection is real
    c2.close()


def test_size_zero_turns_pooling_off(monkeypatch):
    monkeypatch.setenv('RAW_DB_POOL_SIZE', '0')
    c = raw_db_pool.get(FakeConn)
    assert isinstance(c, FakeConn)                      # plain connection, as before
    c.close()
    assert c.closed


def test_get_db_connection_uses_pool_and_returns_none_when_mysql_is_down(monkeypatch):
    import mysql.connector
    from website import auth

    def refuse(**kw):
        raise mysql.connector.errors.InterfaceError('cannot connect')
    monkeypatch.setattr(mysql.connector, 'connect', refuse)
    assert auth.get_db_connection() is None            # same as before: None, no exception

    seen = []

    def ok(**kw):
        seen.append(kw)
        return FakeConn()
    monkeypatch.setattr(mysql.connector, 'connect', ok)
    raw_db_pool.dispose()
    c = auth.get_db_connection()
    assert isinstance(c, raw_db_pool.PooledConnection)
    assert seen[0]['time_zone'] == auth._DB_TIME_ZONE   # same connect arguments as before
    c.close()
    c = auth.get_db_connection()
    assert len(seen) == 1                               # reused: no second login
    c.close()


def test_static_files_get_browser_cache_headers(app):
    """perf 2026-12-04: site images 7 days, CSS/JS 1 hour, uploads unchanged."""
    c = app.test_client()
    r = c.get('/static/logopgpc.png')
    assert r.status_code == 200 and 'max-age=604800' in r.headers.get('Cache-Control', '')
    r = c.get('/static/js/auto_search.js')
    assert r.status_code == 200 and 'max-age=3600' in r.headers.get('Cache-Control', '')
    assert app.get_send_file_max_age('images/uploads/photo.png') is None
