"""Central e-mail sending for the PGPC system.

When HOSTINGER_MAIL_API_TOKEN is configured, messages are sent through the
Hostinger Mail API (https://api.mail.hostinger.com). Otherwise the existing
Flask-Mail SMTP configuration is used, so the system keeps working without the
API.
"""

import html as _html
import json
import os
import re
import traceback
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime
from email.utils import formataddr, parseaddr

from flask import current_app, has_request_context, request, url_for
from flask_mail import Message

DEFAULT_API_URL = 'https://api.mail.hostinger.com'
LOG_PATH = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    'email_debug.log',
)

# RFC 2606 / RFC 6761 reserved domains. Mail sent here always bounces, and
# hard bounces hurt the sending mailbox's reputation. Test data (the test
# suite, add_test_students.py, add_sample_students.py) uses these addresses.
RESERVED_EMAIL_DOMAINS = (
    'example.com', 'example.net', 'example.org',
    'test', 'example', 'invalid', 'localhost', 'local',
)


_EMAIL_IN_TEXT = re.compile(r'([A-Za-z0-9._%+-])[A-Za-z0-9._%+-]*@([A-Za-z0-9.-]+\.[A-Za-z]{2,})')


def mask_emails(text):
    """j***@gmail.com: enough to tell messages apart, without keeping the address in the log."""
    return _EMAIL_IN_TEXT.sub(lambda m: m.group(1) + '***@' + m.group(2), str(text))


def log_message(message):
    """Print a line and append it to email_debug.log for local debugging.

    Pentest 2026-12-19 (N-6): e-mail addresses are masked, in the file and on the console."""
    line = f"[{datetime.now().isoformat(timespec='seconds')}] {mask_emails(message)}"
    print(line)
    try:
        with open(LOG_PATH, 'a', encoding='utf-8') as handle:
            handle.write(line + '\n')
    except OSError:
        pass


def _config(name, default=None):
    value = current_app.config.get(name)
    return default if value in (None, '') else value


class UnsafeLinkHost(RuntimeError):
    """No SITE_URL / SERVER_NAME is configured and the request came in under a public host name."""


def _is_dev_host(host):
    """localhost, 127.0.0.1, ::1, *.localhost and *.test: names a stranger cannot point at us."""
    name = (urllib.parse.urlsplit('//' + (host or '')).hostname or '').lower()
    return name in ('localhost', '127.0.0.1', '::1') or name.endswith(('.localhost', '.test'))


def public_url(endpoint, **values):
    """Build an absolute URL for e-mails, preferring the configured SITE_URL.

    Pentest 2026-12-19 (N-2): the request's Host header (or X-Forwarded-Host) is chosen by the
    client, so a reset link built from it could point at an attacker's site. Without SITE_URL
    (or SERVER_NAME) only a local development host is used; any other host raises
    UnsafeLinkHost (a RuntimeError, which every caller already handles) and nothing is linked."""
    site_url = (_config('SITE_URL') or '').rstrip('/')
    if not site_url and _config('SERVER_NAME'):
        site_url = f"{_config('PREFERRED_URL_SCHEME', 'https')}://{_config('SERVER_NAME')}"
    if has_request_context():
        path = url_for(endpoint, **values)
        if site_url:
            return f"{site_url}{path}"
        if not _is_dev_host(request.host):
            log_message('E-mail link refused: SITE_URL is not set and the request host is not local. '
                        'Set SITE_URL=https://<your domain> in .env.')
            raise UnsafeLinkHost('SITE_URL is not configured')
        return url_for(endpoint, _external=True, **values)
    with current_app.test_request_context('/'):
        path = url_for(endpoint, **values)
        if site_url:
            return f"{site_url}{path}"
        return url_for(endpoint, _external=True, **values)


def hostinger_mail_enabled():
    """True when a Hostinger Mail API token is present in the app config."""
    return bool(_config('HOSTINGER_MAIL_API_TOKEN'))


def _normalize_sender(sender):
    """Return (name, email) from a Flask-Mail style sender value."""
    name = None
    email = None
    if isinstance(sender, (tuple, list)) and len(sender) == 2:
        name, email = sender[0], sender[1]
    elif isinstance(sender, str) and sender:
        name, email = parseaddr(sender)
        if not email:
            email, name = name, None
    if not email:
        default_sender = current_app.config.get('MAIL_DEFAULT_SENDER')
        if isinstance(default_sender, (tuple, list)) and len(default_sender) == 2:
            name, email = default_sender[0], default_sender[1]
        elif isinstance(default_sender, str) and default_sender:
            email = default_sender
    if not email:
        email = current_app.config.get('MAIL_USERNAME')
    if not name:
        name = current_app.config.get('MAIL_SENDER_NAME')
    return name, email


def _normalize_addresses(addresses):
    result = []
    for address in addresses or []:
        if isinstance(address, (tuple, list)) and len(address) == 2:
            address = address[1]
        _, email = parseaddr(str(address))
        if email:
            result.append(email)
    return result


def _is_reserved_address(address):
    domain = address.rsplit('@', 1)[-1].strip().lower().rstrip('.')
    return any(
        domain == reserved or domain.endswith('.' + reserved)
        for reserved in RESERVED_EMAIL_DOMAINS
    )


def _drop_reserved_addresses(addresses):
    """Remove test/reserved recipients so they can never bounce production mail."""
    if _config('MAIL_ALLOW_RESERVED_DOMAINS', False):
        return list(addresses)
    allowed = []
    for address in addresses:
        if _is_reserved_address(address):
            log_message(f"SKIPPED reserved test address: {address}")
        else:
            allowed.append(address)
    return allowed


def _html_to_text(html_body):
    text = re.sub(r'<(script|style)[^>]*>.*?</\1>', ' ', html_body or '', flags=re.S | re.I)
    text = re.sub(r'<br\s*/?>', '\n', text, flags=re.I)
    text = re.sub(r'</p>', '\n\n', text, flags=re.I)
    text = re.sub(r'<[^>]+>', ' ', text)
    text = _html.unescape(text)
    return re.sub(r'[ \t]+', ' ', text).strip()


def _hostinger_request(method, path, payload=None):
    """Call the Hostinger Mail API. Returns parsed JSON, {} for empty responses,
    or None on failure."""
    token = _config('HOSTINGER_MAIL_API_TOKEN')
    base_url = (_config('HOSTINGER_MAIL_API_URL', DEFAULT_API_URL) or DEFAULT_API_URL).rstrip('/')
    url = f"{base_url}{path}"
    data = json.dumps(payload).encode('utf-8') if payload is not None else None

    request = urllib.request.Request(
        url,
        data=data,
        headers={
            'Authorization': f'Bearer {token}',
            'Content-Type': 'application/json',
            'Accept': 'application/json',
            'User-Agent': 'PGPC-Mailer/1.0 (+https://pgpc.college)',
        },
        method=method,
    )

    try:
        timeout = int(_config('HOSTINGER_MAIL_TIMEOUT', 15))
        with urllib.request.urlopen(request, timeout=timeout) as response:
            body = response.read().decode('utf-8', 'replace')
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode('utf-8', 'replace')
        log_message(f"CRITICAL HOSTINGER MAIL ERROR ({exc.code}): {detail}")
        return None
    except Exception as exc:
        log_message(f"CRITICAL HOSTINGER MAIL CONNECTION ERROR: {exc}")
        traceback.print_exc()
        return None

    if not body:
        return {}

    try:
        return json.loads(body)
    except ValueError:
        log_message(f"CRITICAL HOSTINGER MAIL RESPONSE ERROR: {body}")
        return None


def _hostinger_mailbox_resource_id():
    """Return the mailbox resource ID, discovering it from the token if needed."""
    resource_id = _config('HOSTINGER_MAILBOX_RESOURCE_ID')
    if resource_id:
        return resource_id

    cached = current_app.config.get('_HOSTINGER_MAILBOX_RESOURCE_ID')
    if cached:
        return cached

    data = _hostinger_request('GET', '/api/v1/me')
    mailboxes = ((data or {}).get('data') or {}).get('mailboxes') or []
    if not mailboxes:
        log_message("CRITICAL HOSTINGER MAIL ERROR: No mailboxes available to this API token.")
        return None

    wanted = (
        _config('MAIL_DEFAULT_SENDER_EMAIL') or _config('MAIL_USERNAME') or ''
    ).strip().lower()
    chosen = None
    for mailbox in mailboxes:
        if wanted and (mailbox.get('address') or '').strip().lower() == wanted:
            chosen = mailbox
            break
    if not chosen and len(mailboxes) == 1:
        chosen = mailboxes[0]
    if not chosen and not wanted:
        chosen = mailboxes[0]
    if not chosen:
        log_message(
            f"CRITICAL HOSTINGER MAIL ERROR: Mailbox {wanted} not found for this API token."
        )
        return None

    resource_id = chosen.get('resourceId')
    if not resource_id:
        log_message("CRITICAL HOSTINGER MAIL ERROR: Mailbox resource ID missing from API response.")
        return None

    current_app.config['_HOSTINGER_MAILBOX_RESOURCE_ID'] = resource_id
    return resource_id


def _send_via_hostinger_mail(subject, recipient, html_body, text_body, sender):
    resource_id = _hostinger_mailbox_resource_id()
    if not resource_id:
        return False

    name, _email = _normalize_sender(sender)
    payload = {
        'to': [recipient],
        'subject': subject or '',
    }
    if name:
        payload['displayName'] = name
    if html_body:
        payload['html'] = html_body
    if text_body:
        payload['text'] = text_body
    elif html_body:
        payload['text'] = _html_to_text(html_body)

    log_message(f"Hostinger Mail request: to={recipient}")

    path = f"/api/v1/mailboxes/{urllib.parse.quote(resource_id, safe='')}/send"
    result = _hostinger_request('POST', path, payload)
    if result is None:
        return False

    error = result.get('error')
    if error:
        log_message(f"CRITICAL HOSTINGER MAIL REJECTED {recipient}: {error}")
        return False

    return True


def _send_via_smtp(subject, recipients, html_body, text_body, sender):
    mail_handler = current_app.extensions.get('mail')
    if not mail_handler:
        log_message("CRITICAL ERROR: Flask-Mail extension not found.")
        return False

    try:
        msg = Message(
            subject=subject,
            sender=sender,
            recipients=recipients,
            html=html_body,
            body=text_body,
        )
        mail_handler.send(msg)
        return True
    except Exception as exc:
        log_message(f"CRITICAL SENDING ERROR: {exc}")
        traceback.print_exc()
        return False


def send_email(subject, recipients, html_body=None, text_body=None,
               sender=None, sender_name_override=None, reply_to=None):
    """Send one e-mail through the Hostinger Mail API (preferred) or Flask-Mail SMTP.

    ``recipients`` may be a single address or a list. When the Hostinger Mail API
    is used, each recipient receives an individual copy, so no address is exposed
    to the others.
    """
    if isinstance(recipients, str):
        recipients = [recipients]
    recipients = _normalize_addresses(recipients)
    if not recipients:
        log_message("CRITICAL ERROR: No valid e-mail recipients supplied.")
        return False

    recipients = _drop_reserved_addresses(recipients)
    if not recipients:
        log_message("E-mail not sent: every recipient is a reserved test address.")
        return True

    name, email = _normalize_sender(sender)
    if sender_name_override:
        name = sender_name_override
    sender = (name, email) if email else None

    if hostinger_mail_enabled():
        if reply_to:
            log_message("HOSTINGER MAIL WARNING: Reply-To is not supported by the API and was ignored.")
        sent = True
        for recipient in recipients:
            if not _send_via_hostinger_mail(subject, recipient, html_body, text_body, sender):
                sent = False
        if sent:
            log_message(f"SUCCESS: Email sent via Hostinger Mail API to {recipients}.")
        return sent

    sent = _send_via_smtp(subject, recipients, html_body, text_body, sender)
    if sent:
        log_message(f"SUCCESS: Email sent via SMTP to {recipients}.")
    return sent


def send_message(msg):
    """Send a pre-built flask_mail.Message through the configured provider."""
    if hostinger_mail_enabled():
        recipients = list(msg.recipients or []) + list(msg.bcc or []) + list(msg.cc or [])
        return send_email(
            subject=msg.subject or '',
            recipients=recipients,
            html_body=msg.html,
            text_body=msg.body,
            sender=msg.sender,
            reply_to=msg.reply_to,
        )

    mail_handler = current_app.extensions.get('mail')
    if not mail_handler:
        log_message("CRITICAL ERROR: Flask-Mail extension not found.")
        return False
    try:
        mail_handler.send(msg)
        log_message(f"SUCCESS: Email sent via SMTP to {msg.recipients}.")
        return True
    except Exception as exc:
        log_message(f"CRITICAL SENDING ERROR: {exc}")
        traceback.print_exc()
        return False
