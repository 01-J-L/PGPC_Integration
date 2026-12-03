"""Central e-mail sending for the PGPC system.

When AHA_SEND_API_KEY and AHA_SEND_ACCOUNT_ID are configured, messages are
sent through the AhaSend HTTP API v2. Otherwise the existing Flask-Mail SMTP
configuration is used, so the system keeps working during migration.
"""

import html as _html
import json
import os
import re
import traceback
import urllib.error
import urllib.request
from datetime import datetime
from email.utils import parseaddr

from flask import current_app
from flask_mail import Message

DEFAULT_API_URL = 'https://api.ahasend.com'
LOG_PATH = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    'email_debug.log',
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


def ahasend_enabled():
    """True when both AhaSend credentials are present in the app config."""
    return bool(_config('AHA_SEND_ACCOUNT_ID') and _config('AHA_SEND_API_KEY'))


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


def _html_to_text(html_body):
    text = re.sub(r'<(script|style)[^>]*>.*?</\1>', ' ', html_body or '', flags=re.S | re.I)
    text = re.sub(r'<br\s*/?>', '\n', text, flags=re.I)
    text = re.sub(r'</p>', '\n\n', text, flags=re.I)
    text = re.sub(r'<[^>]+>', ' ', text)
    text = _html.unescape(text)
    return re.sub(r'[ \t]+', ' ', text).strip()


def _post_to_ahasend(payload):
    account_id = _config('AHA_SEND_ACCOUNT_ID')
    api_key = _config('AHA_SEND_API_KEY')
    base_url = (_config('AHA_SEND_API_URL', DEFAULT_API_URL) or DEFAULT_API_URL).rstrip('/')
    url = f"{base_url}/v2/accounts/{account_id}/messages"
    log_message(
        "AhaSend request: from=%s recipients=%s sandbox=%s"
        % (
            payload.get('from'),
            [item.get('email') for item in payload.get('recipients', [])],
            payload.get('sandbox', False),
        )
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
        timeout = int(_config('AHA_SEND_TIMEOUT', 15))
        with urllib.request.urlopen(request, timeout=timeout) as response:
            body = response.read().decode('utf-8', 'replace')
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode('utf-8', 'replace')
        log_message(f"CRITICAL AHASEND ERROR ({exc.code}): {detail}")
        return False
    except Exception as exc:
        log_message(f"CRITICAL AHASEND CONNECTION ERROR: {exc}")
        traceback.print_exc()
        return False

    try:
        data = json.loads(body)
    except ValueError:
        log_message(f"CRITICAL AHASEND RESPONSE ERROR: {body}")
        return False

    failed = [
        item for item in data.get('data', [])
        if item.get('status') == 'error'
    ]
    if failed:
        for item in failed:
            log_message(f"CRITICAL AHASEND REJECTED {item.get('recipient', {}).get('email')}: {item.get('error')}")
        return False

    return True


def _send_via_ahasend(subject, recipients, html_body, text_body, sender, reply_to):
    name, email = _normalize_sender(sender)
    if not email:
        log_message("CRITICAL ERROR: No sender e-mail address configured for AhaSend.")
        return False

    payload = {
        'from': {'email': email},
        'recipients': [{'email': address} for address in recipients],
        'subject': subject or '',
    }
    if name:
        payload['from']['name'] = name
    if html_body:
        payload['html_content'] = html_body
    if text_body:
        payload['text_content'] = text_body
    elif html_body:
        payload['text_content'] = _html_to_text(html_body)
    if reply_to:
        reply_name, reply_email = _normalize_sender(reply_to)
        if reply_email:
            payload['reply_to'] = {'email': reply_email}
            if reply_name:
                payload['reply_to']['name'] = reply_name
    if _config('AHA_SEND_SANDBOX', False):
        payload['sandbox'] = True

    return _post_to_ahasend(payload)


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
    """Send one e-mail through AhaSend (preferred) or Flask-Mail SMTP.

    ``recipients`` may be a single address or a list. When AhaSend is used,
    each recipient receives an individual copy, so no address is exposed to
    the others.
    """
    if isinstance(recipients, str):
        recipients = [recipients]
    recipients = _normalize_addresses(recipients)
    if not recipients:
        log_message("CRITICAL ERROR: No valid e-mail recipients supplied.")
        return False

    name, email = _normalize_sender(sender)
    if sender_name_override:
        name = sender_name_override
    sender = (name, email) if email else None

    if ahasend_enabled():
        sent = _send_via_ahasend(subject, recipients, html_body, text_body, sender, reply_to)
        if sent:
            log_message(f"SUCCESS: Email '{subject}' sent via AhaSend to {recipients}.")
        return sent

    sent = _send_via_smtp(subject, recipients, html_body, text_body, sender)
    if sent:
        log_message(f"SUCCESS: Email '{subject}' sent via SMTP to {recipients}.")
    return sent


def send_message(msg):
    """Send a pre-built flask_mail.Message through the configured provider."""
    if ahasend_enabled():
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
        log_message(f"SUCCESS: Email '{msg.subject}' sent via SMTP to {msg.recipients}.")
        return True
    except Exception as exc:
        log_message(f"CRITICAL SENDING ERROR: {exc}")
        traceback.print_exc()
        return False
