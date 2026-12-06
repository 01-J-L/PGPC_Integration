"""Send a test e-mail through the Hostinger Mail API using values from .env.

Usage (from the project root):

    python scripts/test_hostinger_mail.py you@example.com

The script reads HOSTINGER_MAIL_API_TOKEN, HOSTINGER_MAIL_API_URL,
HOSTINGER_MAILBOX_RESOURCE_ID, MAIL_DEFAULT_SENDER_EMAIL and
MAIL_DEFAULT_SENDER_NAME from .env, so it tests the exact credentials the app
will use. If HOSTINGER_MAILBOX_RESOURCE_ID is empty, the mailbox is discovered
from the token via GET /api/v1/me.
"""

import json
import os
import sys
import urllib.error
import urllib.request

from dotenv import load_dotenv

load_dotenv()


def _env(name, default=""):
    return (os.getenv(name) or default).strip()


def _request(method, url, token, payload=None):
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    request = urllib.request.Request(
        url,
        data=data,
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
            "Accept": "application/json",
            "User-Agent": "PGPC-Mailer/1.0 (+https://pgpc.college)",
        },
        method=method,
    )
    with urllib.request.urlopen(request, timeout=15) as response:
        body = response.read().decode("utf-8", "replace")
        return response.status, body


def main():
    token = _env("HOSTINGER_MAIL_API_TOKEN")
    base_url = _env("HOSTINGER_MAIL_API_URL", "https://api.mail.hostinger.com").rstrip("/")
    resource_id = _env("HOSTINGER_MAILBOX_RESOURCE_ID")
    sender_email = _env("MAIL_DEFAULT_SENDER_EMAIL")
    sender_name = _env("MAIL_DEFAULT_SENDER_NAME", "PGPC")

    missing = [
        name for name, value in (
            ("HOSTINGER_MAIL_API_TOKEN", token),
        ) if not value
    ]
    if missing:
        print("Missing in .env: " + ", ".join(missing))
        return 1

    if not resource_id:
        try:
            status, body = _request("GET", f"{base_url}/api/v1/me", token)
        except urllib.error.HTTPError as exc:
            print(f"HTTP {exc.code} on /api/v1/me: {exc.read().decode('utf-8', 'replace')}")
            return 1
        except Exception as exc:
            print(f"Connection error: {exc}")
            return 1

        mailboxes = (json.loads(body or "{}").get("data") or {}).get("mailboxes") or []
        if not mailboxes:
            print("The API token has no mailboxes.")
            return 1
        chosen = None
        for mailbox in mailboxes:
            if sender_email and mailbox.get("address", "").lower() == sender_email.lower():
                chosen = mailbox
                break
        if not chosen and len(mailboxes) == 1:
            chosen = mailboxes[0]
        if not chosen:
            print("Available mailboxes:")
            for mailbox in mailboxes:
                print(f"  {mailbox.get('resourceId')}  {mailbox.get('address')}")
            print("Set HOSTINGER_MAILBOX_RESOURCE_ID in .env (or fix MAIL_DEFAULT_SENDER_EMAIL).")
            return 1
        resource_id = chosen["resourceId"]
        print(f"Mailbox: {chosen.get('address')} ({resource_id})")

    recipient = sys.argv[1] if len(sys.argv) > 1 else input("Send test e-mail to: ").strip()
    if not recipient:
        print("No recipient given.")
        return 1

    payload = {
        "to": [recipient],
        "displayName": sender_name,
        "subject": "Hostinger Mail API test from PGPC",
        "text": "This is a test e-mail sent through the Hostinger Mail API.",
        "html": "<p>This is a test e-mail sent through the <b>Hostinger Mail API</b>.</p>",
    }

    url = f"{base_url}/api/v1/mailboxes/{resource_id}/send"
    print(f"POST {url}")
    print(f"From: {sender_email or '(mailbox address)'}")
    print(f"To:   {recipient}")

    try:
        status, body = _request("POST", url, token, payload)
        print(f"HTTP {status}: {body or 'accepted for delivery'}")
        return 0
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", "replace")
        print(f"HTTP {exc.code}: {detail}")
        return 1
    except Exception as exc:
        print(f"Connection error: {exc}")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
