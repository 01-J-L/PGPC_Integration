"""Central e-mail sending for the PGPC system.

When SENDLIBERTY_API_KEY is configured, messages are sent through the
Sendliberty HTTP API. Otherwise the existing Flask-Mail SMTP configuration is
used, so the system keeps working during migration.
"""

import html as _html
import json
import os
import re
import traceback
import urllib.error
import urllib.request
from datetime import datetime
from email.utils import formataddr, parseaddr

from flask import current_app, has_request_context, url_for
from flask_mail import Message

DEFAULT_API_URL = 'https://sendliberty.com'
LOG_PATH = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    'email_debug.log',
)

# RFC 2606 / RFC 6761 reserved domains. Mail sent here always bounces, and
# hard bounces hurt the connected Sendliberty sender's reputation. Test data
# (the test suite, add_test_students.py, add_sample_students.py) uses these
# addresses.
RESERVED_EMAIL_DOMAINS = (
    'example.com', 'example.net', 'example.org',
    'test', 'example', 'invalid', 'localhost', 'local',
)


def log_message(message):
    """Print a line and append it to email_debug.log for local debugging."""
    line = f"[{datetime.now().isoformat(timespec='seconds')}] {message}"
    print(line)
    try:
        with open(LOG_PATH, 'a', encoding='utf-8') as handle:
            handle.write(line + '\n')
    except OSError:
        pass


def _config(name, default=None):
    value = current_app.config.get(name)
    return default if value in (None, '') else value


def public_url(endpoint, **values):
    """Build an absolute URL for e-mails, preferring the configured SITE_URL."""
    site_url = (_config('SITE_URL') or '').rstrip('/')
    if has_request_context():
        path = url_for(endpoint, **values)
        if site_url:
            return f"{site_url}{path}"
        return url_for(endpoint, _external=True, **values)
    with current_app.test_request_context('/'):
        path = url_for(endpoint, **values)
        if site_url:
            return f"{site_url}{path}"
        return url_for(endpoint, _external=True, **values)


def sendliberty_enabled():
    """True when a Sendliberty API key is present in the app config."""
    return bool(_config('SENDLIBERTY_API_KEY'))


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


def _format_mailbox(name, email):
    """Format a name/address pair the way Sendliberty expects."""
    return formataddr((name, email)) if name else email


def _post_to_sendliberty(payload):
    api_key = _config('SENDLIBERTY_API_KEY')
    base_url = (_config('SENDLIBERTY_API_URL', DEFAULT_API_URL) or DEFAULT_API_URL).rstrip('/')
    url = f"{base_url}/api/send"
    log_message(
        "Sendliberty request: from=%s to=%s"
        % (payload.get('from'), payload.get('to'))
    )

    request = urllib.request.Request(
        url,
        data=json.dumps(payload).encode('utf-8'),
        headers={
            'Authorization': f'Bearer {api_key}',
            'Content-Type': 'application/json',
            'Accept': 'application/json',
        },
        method='POST',
    )

    try:
        timeout = int(_config('SENDLIBERTY_TIMEOUT', 15))
        with urllib.request.urlopen(request, timeout=timeout) as response:
            body = response.read().decode('utf-8', 'replace')
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode('utf-8', 'replace')
        log_message(f"CRITICAL SENDLIBERTY ERROR ({exc.code}): {detail}")
        return False
    except Exception as exc:
        log_message(f"CRITICAL SENDLIBERTY CONNECTION ERROR: {exc}")
        traceback.print_exc()
        return False

    try:
        data = json.loads(body)
    except ValueError:
        log_message(f"CRITICAL SENDLIBERTY RESPONSE ERROR: {body}")
        return False

    if data.get('success') is False:
        error = data.get('error') or data.get('message') or body
        log_message(f"CRITICAL SENDLIBERTY REJECTED {payload.get('to')}: {error}")
        return False

    for issue in (data.get('debug') or {}).get('issues') or []:
        log_message(f"SENDLIBERTY WARNING: {issue}")

    return True


def _send_via_sendliberty(subject, recipient, html_body, text_body, sender, reply_to):
    name, email = _normalize_sender(sender)
    if not email:
        log_message("CRITICAL ERROR: No sender e-mail address configured for Sendliberty.")
        return False

    payload = {
        'from': _format_mailbox(name, email),
        'to': recipient,
        'subject': subject or '',
    }
    if html_body:
        payload['html'] = html_body
    if text_body:
        payload['text'] = text_body
    elif html_body:
        payload['text'] = _html_to_text(html_body)
    if reply_to:
        reply_name, reply_email = _normalize_sender(reply_to)
        if reply_email:
            payload['replyTo'] = _format_mailbox(reply_name, reply_email)

    return _post_to_sendliberty(payload)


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
    """Send one e-mail through Sendliberty (preferred) or Flask-Mail SMTP.

    ``recipients`` may be a single address or a list. When Sendliberty is used,
    each recipient receives an individual copy, so no address is exposed to
    the others.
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

    if sendliberty_enabled():
        sent = True
        for recipient in recipients:
            if not _send_via_sendliberty(subject, recipient, html_body, text_body, sender, reply_to):
                sent = False
        if sent:
            log_message(f"SUCCESS: Email sent via Sendliberty to {recipients}.")
        return sent

    sent = _send_via_smtp(subject, recipients, html_body, text_body, sender)
    if sent:
        log_message(f"SUCCESS: Email sent via SMTP to {recipients}.")
    return sent


def send_message(msg):
    """Send a pre-built flask_mail.Message through the configured provider."""
    if sendliberty_enabled():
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
