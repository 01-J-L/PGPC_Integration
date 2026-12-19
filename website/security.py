"""Round 4 security hardening (2026-11-30): headers, sign-in throttling, session reset,
configuration checks.

* ``init_app(app)`` - security headers on every response, cookie/session limits, the
  optional reverse-proxy fix, and start-up warnings for unsafe production settings.
* ``Throttle`` - failed sign-in / OTP / reset counters kept in the database
  (table ``auth_throttle``) so the limit is shared by every gunicorn worker and survives
  restarts. Keys are hashed, so no e-mail address or username is stored in that table.
  A short one-minute cooldown starts after 3 wrong passwords, and reset e-mails to the
  same address must be at least 60 seconds apart (on top of the hourly cap).
* ``start_authenticated_session()`` - clears the whole session before a login writes
  its identity, so a student can never inherit a staff role left in the same browser
  (and the other way round).

Environment variables (all optional):
  TRUST_PROXY_HOPS        number of reverse proxies in front of the app (nginx = 1).
                          0 (default) ignores X-Forwarded-* headers, which a client could fake.
  SESSION_MAX_AGE_HOURS   oldest accepted session cookie, counted from its last change (default 12).
  APP_ENV=production      refuse to start with debug mode on.
"""
import hashlib
import ipaddress
import os

from flask import request, session
from sqlalchemy import text

LOGIN_LIMIT, LOGIN_WINDOW, LOGIN_LOCK = 5, 15 * 60, 15 * 60        # per account (hard lock)
LOGIN_COOLDOWN_LIMIT, LOGIN_COOLDOWN = 3, 60                       # per account (short cooldown)
IP_LIMIT, IP_WINDOW, IP_LOCK = 30, 15 * 60, 15 * 60                # per client address
OTP_LIMIT, OTP_WINDOW = 5, 10 * 60                                 # wrong codes per issued OTP
SEND_LIMIT, SEND_WINDOW, SEND_LOCK = 5, 60 * 60, 60 * 60           # OTP / reset e-mails per address
SEND_COOLDOWN = 60                                                 # seconds between two e-mails to one address
LOOKUP_LIMIT, LOOKUP_WINDOW, LOOKUP_LOCK = 120, 15 * 60, 15 * 60   # student-number checks per client address
                                                                   # (a computer lab shares one address)
CONTACT_LIMIT, CONTACT_WINDOW = 5, 60 * 60                         # contact-form messages per client address
CONTACT_ALL_LIMIT, CONTACT_ALL_WINDOW = 50, 24 * 60 * 60           # contact-form messages per day, all visitors

LOCKED_MESSAGE = 'Too many attempts. Please wait 15 minutes and try again.'
SEND_LOCKED_MESSAGE = 'Too many requests for this address. Please wait an hour and try again.'


def _wait_text(seconds):
    seconds = max(1, int(seconds or 0))
    if seconds >= 60:
        minutes = (seconds + 59) // 60
        return f'{minutes} minute{"s" if minutes != 1 else ""}'
    return f'{seconds} second{"s" if seconds != 1 else ""}'


def login_wait_message(seconds):
    return f'Too many attempts. Please try again in {_wait_text(seconds)}.'


def send_wait_message(seconds):
    return f'Please wait {_wait_text(seconds)} before requesting another e-mail.'


def _truthy(value):
    return str(value or '').strip().lower() in ('1', 'true', 't', 'yes', 'on')


# ---------------------------------------------------------------------------
# throttle
# ---------------------------------------------------------------------------

def throttle_key(kind, identifier):
    digest = hashlib.sha256(str(identifier or '').strip().lower().encode('utf-8')).hexdigest()[:40]
    return f'{kind}:{digest}'


def client_ip():
    return request.remote_addr or ''


def ip_limit_applies(addr=None):
    """Per-address limits only make sense when the address is the real client: either the
    app sees clients directly, or TRUST_PROXY_HOPS tells ProxyFix to read X-Forwarded-For.
    Behind nginx without it, every student would share 127.0.0.1 and lock each other out."""
    addr = addr if addr is not None else client_ip()
    if int(os.getenv('TRUST_PROXY_HOPS', '0') or 0) > 0:
        return bool(addr)
    try:
        return not ipaddress.ip_address(addr).is_loopback
    except ValueError:
        return False


class Throttle:
    """Counters in `auth_throttle`. Every call runs in its own short transaction.
    On a database error the check fails open (logged): a broken counter must not stop
    every student from signing in during enrollment."""

    @staticmethod
    def _engine():
        from website import db
        return db.engine

    @classmethod
    def is_locked(cls, key):
        try:
            with cls._engine().begin() as c:
                return bool(c.execute(text("SELECT locked_until > NOW() FROM auth_throttle WHERE throttle_key = :k"),
                                      {'k': key}).scalar())
        except Exception as e:  # pragma: no cover - logged, fail open
            print(f'[WARN] throttle check failed: {type(e).__name__}')
            return False

    @classmethod
    def failures(cls, key, window):
        try:
            with cls._engine().begin() as c:
                return int(c.execute(text("SELECT failures FROM auth_throttle WHERE throttle_key = :k "
                                          "AND window_started >= NOW() - INTERVAL :w SECOND"),
                                     {'k': key, 'w': window}).scalar() or 0)
        except Exception as e:  # pragma: no cover
            print(f'[WARN] throttle read failed: {type(e).__name__}')
            return 0

    @classmethod
    def hit(cls, key, limit, window, lock):
        """Count one event; lock the key for `lock` seconds once `limit` events fall inside
        `window` seconds. Returns the count in the current window."""
        try:
            with cls._engine().begin() as c:
                # MySQL applies the SET list left to right: `failures` is computed from the
                # old window_started, then window_started itself is moved.
                c.execute(text("""
                    INSERT INTO auth_throttle (throttle_key, failures, window_started, locked_until)
                    VALUES (:k, 1, NOW(), NULL)
                    ON DUPLICATE KEY UPDATE
                        failures = IF(window_started < NOW() - INTERVAL :w SECOND, 1, failures + 1),
                        window_started = IF(window_started < NOW() - INTERVAL :w SECOND, NOW(), window_started)
                """), {'k': key, 'w': window})
                n = int(c.execute(text("SELECT failures FROM auth_throttle WHERE throttle_key = :k"), {'k': key}).scalar() or 0)
                if n >= limit:
                    c.execute(text("UPDATE auth_throttle SET locked_until = NOW() + INTERVAL :l SECOND WHERE throttle_key = :k"),
                              {'k': key, 'l': lock})
                return n
        except Exception as e:  # pragma: no cover
            print(f'[WARN] throttle update failed: {type(e).__name__}')
            return 0

    @classmethod
    def remaining(cls, key):
        """Seconds until `key` may be used again (0 when it is not locked)."""
        try:
            with cls._engine().begin() as c:
                n = c.execute(text("SELECT TIMESTAMPDIFF(SECOND, NOW(), locked_until) "
                                   "FROM auth_throttle WHERE throttle_key = :k"), {'k': key}).scalar()
                return max(0, int(n or 0))
        except Exception as e:  # pragma: no cover
            print(f'[WARN] throttle read failed: {type(e).__name__}')
            return 0

    @classmethod
    def lock(cls, key, seconds):
        """Set (or extend) a lock on `key` without counting a failure."""
        try:
            with cls._engine().begin() as c:
                c.execute(text("""
                    INSERT INTO auth_throttle (throttle_key, failures, window_started, locked_until)
                    VALUES (:k, 0, NOW(), NOW() + INTERVAL :s SECOND)
                    ON DUPLICATE KEY UPDATE locked_until = NOW() + INTERVAL :s SECOND
                """), {'k': key, 's': seconds})
        except Exception as e:  # pragma: no cover
            print(f'[WARN] throttle lock failed: {type(e).__name__}')

    @classmethod
    def reset(cls, key):
        try:
            with cls._engine().begin() as c:
                c.execute(text("DELETE FROM auth_throttle WHERE throttle_key = :k"), {'k': key})
        except Exception as e:  # pragma: no cover
            print(f'[WARN] throttle reset failed: {type(e).__name__}')


def login_wait(kind, identifier):
    """Seconds until this account (or this client address) may try to sign in again."""
    waits = [Throttle.remaining(throttle_key('login-' + kind, identifier)),
             Throttle.remaining(throttle_key('login-cool-' + kind, identifier))]
    if ip_limit_applies():
        waits.append(Throttle.remaining(throttle_key('login-ip', client_ip())))
    return max(waits)


def login_blocked(kind, identifier):
    """True when this account (or this client address) is locked after failed sign-ins."""
    return login_wait(kind, identifier) > 0


def login_failed(kind, identifier):
    # 3 wrong passwords inside the window: a one-minute cooldown (the "keep guessing" case)
    Throttle.hit(throttle_key('login-cool-' + kind, identifier),
                 LOGIN_COOLDOWN_LIMIT, LOGIN_WINDOW, LOGIN_COOLDOWN)
    # 5 wrong passwords: the longer hard lock stays as the backstop
    Throttle.hit(throttle_key('login-' + kind, identifier), LOGIN_LIMIT, LOGIN_WINDOW, LOGIN_LOCK)
    if ip_limit_applies():
        Throttle.hit(throttle_key('login-ip', client_ip()), IP_LIMIT, IP_WINDOW, IP_LOCK)


def login_succeeded(kind, identifier):
    Throttle.reset(throttle_key('login-' + kind, identifier))
    Throttle.reset(throttle_key('login-cool-' + kind, identifier))


def contact_allowed():
    """Pentest 2026-12-19 (N-1): the public contact form e-mails the admin, so it is limited
    per client address (when the real address is known, see ip_limit_applies) and overall,
    which protects the mail quota that OTP and reset e-mails depend on."""
    limits = []
    if ip_limit_applies():
        limits.append((throttle_key('contact-ip', client_ip()), CONTACT_LIMIT, CONTACT_WINDOW))
    limits.append(('contact-all', CONTACT_ALL_LIMIT, CONTACT_ALL_WINDOW))
    if any(Throttle.is_locked(key) for key, _, _ in limits):
        return False
    for key, limit, window in limits:
        if Throttle.hit(key, limit + 1, window, window) > limit:
            return False
    return True


def send_wait(kind, address):
    """Seconds until another OTP / reset e-mail may be sent to this address (0 = now)."""
    return max(Throttle.remaining(throttle_key('send-' + kind, address)),
               Throttle.remaining(throttle_key('send-cool-' + kind, address)))


def send_allowed(kind, address):
    """Count one outgoing OTP / reset e-mail for `address`; False once the limit is used."""
    key = throttle_key('send-' + kind, address)
    if Throttle.is_locked(key) or send_wait(kind, address) > 0:
        return False
    return register_send(kind, address)


def register_send(kind, address, cooldown=True):
    """Count an OTP / reset e-mail that was actually sent and start the 60s cooldown.

    Used by flows that send an e-mail without going through ``send_allowed``
    first (account creation), so the hourly cap still applies. Pass
    ``cooldown=False`` when the e-mail is the first one for a brand-new account,
    so the student can resend immediately if it never arrived.
    """
    key = throttle_key('send-' + kind, address)
    if Throttle.is_locked(key):
        return False
    allowed = Throttle.hit(key, SEND_LIMIT + 1, SEND_WINDOW, SEND_LOCK) <= SEND_LIMIT
    if allowed and cooldown:
        Throttle.lock(throttle_key('send-cool-' + kind, address), SEND_COOLDOWN)
    return allowed


# ---------------------------------------------------------------------------
# session
# ---------------------------------------------------------------------------

def start_authenticated_session():
    """Drop everything from the previous visitor (student or staff identity, flashes are
    kept) before a login stores the new identity. Flask's session is a signed cookie, so
    clearing it also replaces the cookie value; a fresh CSRF token is issued on demand."""
    flashes = session.get('_flashes')
    session.clear()
    if flashes:
        session['_flashes'] = flashes


# ---------------------------------------------------------------------------
# app wiring
# ---------------------------------------------------------------------------

REMEMBER_COOKIE_NAME = 'pgpc_remember'

CSP = "frame-ancestors 'self'; object-src 'none'; base-uri 'self'; form-action 'self'"
PERMISSIONS_POLICY = 'camera=(), microphone=(), geolocation=(), payment=(), usb=()'


def init_app(app):
    from datetime import timedelta

    secure = bool(app.config.get('SESSION_COOKIE_SECURE'))
    # Flask checks the session signature's age against this on EVERY request, so it caps
    # how long a copied cookie stays usable (default would be 31 days).
    app.config['PERMANENT_SESSION_LIFETIME'] = timedelta(hours=float(os.getenv('SESSION_MAX_AGE_HOURS', '12') or 12))
    # Flask-Login "remember me" (faculty portal)
    app.config['REMEMBER_COOKIE_SECURE'] = secure
    app.config['REMEMBER_COOKIE_HTTPONLY'] = True
    app.config['REMEMBER_COOKIE_SAMESITE'] = 'Lax'
    app.config['REMEMBER_COOKIE_DURATION'] = timedelta(days=14)
    # Security review 2026-12-18 (L-2): a new name, so every remember-me cookie issued before the
    # password-bound ids is ignored (Flask-Login's cookie has no expiry of its own on the server).
    app.config['REMEMBER_COOKIE_NAME'] = REMEMBER_COOKIE_NAME

    hops = int(os.getenv('TRUST_PROXY_HOPS', '0') or 0)
    if hops > 0:
        from werkzeug.middleware.proxy_fix import ProxyFix
        # Pentest 2026-12-19 (N-2): X-Forwarded-Host is not trusted (nginx passes Host itself).
        app.wsgi_app = ProxyFix(app.wsgi_app, x_for=hops, x_proto=hops, x_host=0)

    @app.after_request
    def _security_headers(resp):
        h = resp.headers
        h.setdefault('X-Content-Type-Options', 'nosniff')
        h.setdefault('X-Frame-Options', 'SAMEORIGIN')
        # strict-origin-when-cross-origin keeps the same-origin Referer that Flask-WTF's
        # HTTPS CSRF check needs; "no-referrer" would break every form over https.
        h.setdefault('Referrer-Policy', 'strict-origin-when-cross-origin')
        h.setdefault('Permissions-Policy', PERMISSIONS_POLICY)
        h.setdefault('Content-Security-Policy', CSP)
        if secure or request.is_secure:
            h.setdefault('Strict-Transport-Security', 'max-age=31536000; includeSubDomains')
        return resp

    _check_production_config(app)


def _check_production_config(app):
    production = (os.getenv('APP_ENV') or os.getenv('FLASK_ENV') or '').strip().lower() == 'production'
    if production and app.debug:
        raise RuntimeError('Refusing to start: FLASK_DEBUG is on while APP_ENV=production.')
    key = app.config.get('SECRET_KEY') or ''
    if len(key) < 32:
        print('[WARN] FLASK_SECRET_KEY is shorter than 32 characters; generate one with: '
              'python -c "import secrets; print(secrets.token_hex(32))"')
    if (app.config.get('PREFERRED_URL_SCHEME') == 'https' or production) and not app.config.get('SESSION_COOKIE_SECURE'):
        print('[WARN] The site is configured for https but SESSION_COOKIE_SECURE is off; '
              'set SESSION_COOKIE_SECURE=True in .env once HTTPS works.')
    if production and not (app.config.get('SITE_URL') or app.config.get('SERVER_NAME')):
        print('[WARN] SITE_URL is not set: e-mails will not contain links (reset, verification). '
              'Set SITE_URL=https://<your domain> in .env.')
    if production and os.getenv('ADMIN_INITIAL_PASSWORD'):
        print('[WARN] ADMIN_INITIAL_PASSWORD is still set. Remove it from .env once the first admin exists.')
