"""DB-free unit tests (2026-11 audit).

These run WITHOUT MySQL/MariaDB:  python -m pytest tests_unit -q
They cover the pure rules (money/statement arithmetic, status transitions,
year-level sections, filters, SQL backup validation, ZIP safety, upload sniffing,
draft cleaning) and render the new/changed templates with sample data.
The MySQL integration suite stays in tests/ (see tests/conftest.py).
"""

import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

os.environ.setdefault('FLASK_SECRET_KEY', 'pgpc-unit-secret')
# Unit tests must never trigger a real Hostinger Mail API/ SMTP delivery from a production .env.
os.environ['HOSTINGER_MAIL_API_TOKEN'] = ''
# Nothing here needs the database. When run alone, point at an unreachable server so a
# test that touched MySQL would fail loudly; when run together with tests/ keep its DB_*.
if not os.environ.get('DB_NAME', '').endswith('_test'):
    os.environ['DB_HOST'] = '127.0.0.1'
    os.environ['DB_PORT'] = '1'
    os.environ['DB_NAME'] = 'pgpc_unit_nodb'

import pytest  # noqa: E402


@pytest.fixture(scope='session')
def app():
    from website import create_app
    a = create_app()
    a.config.update(TESTING=True, WTF_CSRF_ENABLED=False, SERVER_NAME='localhost')
    return a
