"""2026-12-G: authorization sweep WITHOUT a database (read-only; never connects anywhere).

Every route is requested (GET and POST) as anonymous, student, cashier, OSA, guidance, secretary and
faculty, with the database pointed at a closed port. A request the role gate BLOCKS comes back as a
redirect / 401 / 403 before any query. A request that gets PAST the gate shows up as 200 or 500
("connection refused"). The report lists, per staff route, which roles get past - check each one
against the intended role list.

    python scripts/authz_sweep_nodb.py            # all routes
    python scripts/authz_sweep_nodb.py /cashier   # only rules matching a regex
"""
import collections
import logging
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
os.environ.update(FLASK_SECRET_KEY='authz-sweep', HOSTINGER_MAIL_API_TOKEN='', MAIL_SERVER='127.0.0.1', MAIL_PORT='1',
                  DB_HOST='127.0.0.1', DB_PORT='1', DB_NAME='authz_sweep_nodb')
logging.disable(logging.CRITICAL)

SESSIONS = {
    'anon': {},
    'student': {'student_id': 999999, 'student_email': 'sweep@example.com'},
    'cashier': {'user_role': 'cashier', 'user_name': 'Sweep', 'user_id': 1},
    'osa': {'user_role': 'osa', 'user_name': 'Sweep', 'user_id': 1},
    'guidance': {'user_role': 'guidance', 'user_name': 'Sweep', 'user_id': 1},
    'secretary': {'user_role': 'secretary', 'user_name': 'Sweep', 'user_id': 1},
    'faculty': {'user_role': 'faculty', 'user_name': 'Sweep', 'user_id': 1},
}
BLOCKED = {301, 302, 303, 401, 403, 404, 405}
STAFF = ('/admin', '/accounting', '/cashier', '/registrar')
PUBLIC = ('/teachers-load', '/admin/login')


def main(pattern=''):
    import builtins
    import traceback
    quiet = builtins.print
    builtins.print = lambda *a, **k: None          # the app prints DB warnings on every request
    traceback.print_exc = lambda *a, **k: None
    try:
        from website import create_app
        app = create_app()
        app.config.update(TESTING=True, WTF_CSRF_ENABLED=False, PROPAGATE_EXCEPTIONS=False)
        result = collections.defaultdict(dict)
        for rule in app.url_map.iter_rules():
            if rule.endpoint == 'static' or (pattern and not re.search(pattern, rule.rule)):
                continue
            url = re.sub(r'<(?:\w+:)?[^>]+>', '1', rule.rule)
            for method in ('GET', 'POST'):
                if method not in rule.methods:
                    continue
                for name, sess in SESSIONS.items():
                    c = app.test_client()
                    with c.session_transaction() as s:
                        s.update(sess)
                    try:
                        code = c.open(url, method=method, data={'action': 'x', 'token': 'a' * 32}).status_code
                    except Exception:
                        code = 'EXC'
                    result[(rule.rule, method)][name] = code
    finally:
        builtins.print = quiet
    issues = 0
    for (rule, method), codes in sorted(result.items()):
        if not rule.startswith(STAFF) or rule.startswith(PUBLIC) or rule == '/admin':
            continue
        past = {r: c for r, c in codes.items() if c not in BLOCKED}
        if past:
            flag = 'ANON/STUDENT!' if ('anon' in past or 'student' in past) else 'staff'
            issues += flag != 'staff'
            print('%-14s %-5s %-70s %s' % (flag, method, rule, past))
    print('\n%d requests, %d rules. Anonymous/student past a staff gate: %d' %
          (sum(len(v) for v in result.values()), len({r for r, _ in result}), issues))
    return 1 if issues else 0


if __name__ == '__main__':
    sys.exit(main(sys.argv[1] if len(sys.argv) > 1 else ''))
