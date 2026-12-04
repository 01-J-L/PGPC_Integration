"""Performance phase 2 (DB-free): short caches for the live-data version, the maintenance
switch and the public home page; optional missed-exam throttle (off by default)."""

import os
import time

import pytest

from website import perf_cache, auth


@pytest.fixture(autouse=True)
def _clean_cache(monkeypatch):
    perf_cache.clear()
    for name in ('LIVE_DATA_CACHE_SECONDS', 'MAINTENANCE_CACHE_SECONDS', 'HOME_CACHE_SECONDS',
                 'MISSED_EXAM_CHECK_SECONDS'):
        monkeypatch.delenv(name, raising=False)
    yield
    perf_cache.clear()


# --- perf_cache core ------------------------------------------------------------------

def test_cached_value_is_reused_within_ttl_and_recomputed_after():
    calls = []
    compute = lambda: calls.append(1) or len(calls)
    assert perf_cache.cached('k', 0.2, compute) == 1
    assert perf_cache.cached('k', 0.2, compute) == 1
    time.sleep(0.25)
    assert perf_cache.cached('k', 0.2, compute) == 2


def test_ttl_zero_disables_caching():
    calls = []
    for _ in range(3):
        perf_cache.cached('k', 0, lambda: calls.append(1))
    assert len(calls) == 3


def test_refused_values_are_not_cached():
    calls = []
    compute = lambda: calls.append(1) or '0'
    perf_cache.cached('k', 60, compute, keep=lambda v: v != '0')
    perf_cache.cached('k', 60, compute, keep=lambda v: v != '0')
    assert len(calls) == 2


def test_bump_from_another_worker_invalidates(app):
    # Another worker = someone else touching the shared version file.
    calls = []
    compute = lambda: calls.append(1) or len(calls)
    perf_cache.cached('k', 60, compute)
    path = perf_cache._version_path
    assert path and path.startswith(app.instance_path)
    with open(path, 'w') as fh:
        fh.write('other worker\n')
    future = time.time() + 5
    os.utime(path, (future, future))
    assert perf_cache.cached('k', 60, compute) == 2


def test_staff_post_bumps_but_student_and_get_do_not(app):
    before = perf_cache.current_version()
    with app.test_request_context('/x', method='GET'):
        from flask import session
        session['user_role'] = 'admin'
        app.process_response(app.response_class('ok'))
    assert perf_cache.current_version() == before                 # GET: no bump
    with app.test_request_context('/x', method='POST'):
        from flask import session
        session['student_id'] = 5
        app.process_response(app.response_class('ok'))
    assert perf_cache.current_version() == before                 # student POST: no bump
    time.sleep(0.01)
    with app.test_request_context('/x', method='POST'):
        from flask import session
        session['user_role'] = 'registrar'
        app.process_response(app.response_class('ok'))
    assert perf_cache.current_version() != before                 # staff POST: bump
    v = perf_cache.current_version()
    with app.test_request_context('/x', method='POST'):
        from flask import session
        session['user_role'] = 'registrar'
        app.process_response(app.response_class('bad', status=400))
    assert perf_cache.current_version() == v                      # failed POST: no bump


# --- /api/live-data-version -------------------------------------------------------------

def _counting_live(monkeypatch, value='abc'):
    calls = []
    monkeypatch.setattr(auth, '_compute_live_data_version', lambda: calls.append(1) or value)
    return calls


def test_live_version_checks_authorization_before_cache(app, monkeypatch):
    calls = _counting_live(monkeypatch)
    c = app.test_client()
    with c.session_transaction() as s:
        s['user_role'] = 'cashier'
    assert c.get('/api/live-data-version').get_json() == {'version': 'abc'}
    anon = app.test_client()
    r = anon.get('/api/live-data-version')                        # cached value exists...
    assert r.status_code == 401 and r.get_json() == {'error': 'Unauthorized'}   # ...still refused
    with anon.session_transaction() as s:
        s['user_role'] = 'student'
    assert anon.get('/api/live-data-version').status_code == 401
    assert len(calls) == 1


def test_live_version_is_shared_for_ten_seconds(app, monkeypatch):
    calls = _counting_live(monkeypatch)
    c = app.test_client()
    with c.session_transaction() as s:
        s['user_role'] = 'accounting'
    for _ in range(5):
        assert c.get('/api/live-data-version').get_json() == {'version': 'abc'}
    assert len(calls) == 1


def test_live_version_error_is_not_cached(app, monkeypatch):
    calls = _counting_live(monkeypatch, value='0')
    c = app.test_client()
    with c.session_transaction() as s:
        s['user_role'] = 'admin'
    assert c.get('/api/live-data-version').get_json() == {'version': '0'}
    c.get('/api/live-data-version')
    assert len(calls) == 2


def test_poll_interval_is_30_seconds():
    src = open('website/templates/_live_sync.html', encoding='utf-8').read()
    assert 'const POLL_MS = 30000;' in src
    assert 'document.hidden' in src and 'formDirty' in src         # visibility/dirty logic kept


# --- missed-exam update -----------------------------------------------------------------

class _Conn:
    def __init__(self, log): self.log = log
    def cursor(self, *a, **k): return _Cur(self.log)
    def commit(self): pass
    def rollback(self): pass
    def is_connected(self): return True
    def close(self): pass


class _Cur:
    rowcount = 0
    def __init__(self, log): self.log = log
    def execute(self, sql, *a): self.log.append(sql)
    def close(self): pass


def test_missed_exam_update_runs_once_per_5_minutes_by_default(monkeypatch):
    log = []
    monkeypatch.setattr(auth, 'get_db_connection', lambda: _Conn(log))
    auth._missed_exam_last_run[0] = 0.0
    for _ in range(3):
        auth._check_and_update_missed_exams()
    assert len(log) == 1 and 'UPDATE applicants' in log[0]
    auth._missed_exam_last_run[0] -= 301                 # 5 minutes later
    auth._check_and_update_missed_exams()
    assert len(log) == 2
    auth._missed_exam_last_run[0] = 0.0


def test_missed_exam_update_every_time_when_set_to_zero(monkeypatch):
    log = []
    monkeypatch.setattr(auth, 'get_db_connection', lambda: _Conn(log))
    monkeypatch.setenv('MISSED_EXAM_CHECK_SECONDS', '0')
    auth._missed_exam_last_run[0] = 0.0
    for _ in range(3):
        auth._check_and_update_missed_exams()
    assert len(log) == 3 and all('UPDATE applicants' in q for q in log)
    auth._missed_exam_last_run[0] = 0.0


def test_missed_exam_sql_is_unchanged():
    import inspect
    src = inspect.getsource(auth._check_and_update_missed_exams)
    assert """SET exam_status = 'Not Taken', last_updated_at = NOW()""" in src
    assert "AND permit_exam_date < CURDATE()" in src


# --- pandas is loaded lazily ------------------------------------------------------------

def test_pandas_not_imported_at_module_level():
    src = open('website/auth.py', encoding='utf-8').read()
    top = src.split('\ndef ', 1)[0]
    assert 'import pandas' not in top.replace('# perf phase 2: pandas is imported', '')
    for fn in ('export_student_records', 'export_activity_excel', 'admin_export_grades',
               'admin_import_grades', 'admin_export_applications_list', 'admin_import_curriculum'):
        body = src.split('def %s(' % fn, 1)[1].split('\ndef ', 1)[0]
        assert 'import pandas as pd' in body, fn
    # every pd. usage lives in one of those functions
    for chunk in src.split('\ndef ')[1:]:
        if 'pd.' in chunk.replace('upd.', '').replace('_pd.', ''):
            assert 'import pandas as pd' in chunk, chunk[:60]


# --- public home page -------------------------------------------------------------------

def _counting_home(monkeypatch, ok=True):
    from website import views
    calls = []

    def load():
        calls.append(1)
        return dict(_ok=ok, programs=[], news_articles=[], announcements=[], hero_slides=[],
                    admission_steps=[], faqs=[{'question': 'Q%d' % len(calls), 'answer': 'A'}])
    monkeypatch.setattr(views, '_load_public_home_data', load)
    return calls


def test_home_data_cached_and_cleared_by_staff_save(app, monkeypatch):
    calls = _counting_home(monkeypatch)
    c = app.test_client()
    first = c.get('/')
    assert first.status_code == 200 and b'Q1' in first.data
    assert b'Q1' in c.get('/').data and len(calls) == 1          # served from cache
    staff = app.test_client()
    with staff.session_transaction() as s:
        s['user_role'] = 'secretary'
    time.sleep(0.01)
    staff.post('/robots.txt')                                     # any staff POST (405 -> no bump)
    assert len(calls) == 1
    perf_cache.bump()                                             # what a successful save does
    assert b'Q2' in c.get('/').data and len(calls) == 2          # admins see the change at once


def test_home_failed_read_is_not_cached(app, monkeypatch):
    calls = _counting_home(monkeypatch, ok=False)
    app.test_client().get('/')
    app.test_client().get('/')
    assert len(calls) == 2


def test_home_shows_logged_in_state_per_visitor(app, monkeypatch):
    _counting_home(monkeypatch)
    anon = app.test_client().get('/').data
    stu = app.test_client()
    with stu.session_transaction() as s:
        s['student_id'] = 1
    # student_logged_in is computed per request, never cached
    from website import views
    import inspect
    assert "student_logged_in='student_id' in session" in inspect.getsource(views.home)


# --- maintenance switch -----------------------------------------------------------------

class _Setting:
    def __init__(self, value): self.value = value


def _fake_setting(app, monkeypatch, box, calls):
    from website import models

    class Q:
        def get(self, key):
            calls.append(key)
            return _Setting(box['value'])
    with app.app_context():       # reading the original 'query' needs an app context
        monkeypatch.setattr(models.SystemSetting, 'query', Q())


def test_maintenance_read_is_cached_and_switch_applies_at_once(app, monkeypatch):
    box, calls = {'value': '0'}, []
    _fake_setting(app, monkeypatch, box, calls)
    c = app.test_client()
    for _ in range(4):
        assert c.get('/robots.txt').status_code == 200
    assert len(calls) == 1                                        # one read, not four
    box['value'] = '1'
    perf_cache.bump()                                             # admin saved the switch
    assert c.get('/robots.txt').status_code == 503                # applies immediately


def test_superadmin_and_login_pages_still_bypass_maintenance(app, monkeypatch):
    box, calls = {'value': '1'}, []
    _fake_setting(app, monkeypatch, box, calls)
    sa = app.test_client()
    with sa.session_transaction() as s:
        s['user_role'] = 'superadmin'
    assert sa.get('/robots.txt').status_code == 200
    assert calls == []                                            # superadmin never queries
    anon = app.test_client()
    assert anon.get('/robots.txt').status_code == 503
    assert anon.get('/admin').status_code != 503                  # admin login page reachable


# --- phase 3: engine options ------------------------------------------------------------

def test_engine_keeps_pre_ping_and_time_zone_and_adds_recycle(app):
    opts = app.config['SQLALCHEMY_ENGINE_OPTIONS']
    assert opts['pool_pre_ping'] is True
    assert opts['pool_recycle'] == 280
    assert opts['connect_args'] == {'time_zone': '+08:00'}
