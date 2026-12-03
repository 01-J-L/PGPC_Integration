"""Send a test e-mail through the AhaSend HTTP API using values from .env.

Usage (from the project root):

    python scripts/test_ahasend.py you@example.com

The script reads AHA_SEND_ACCOUNT_ID, AHA_SEND_API_KEY, AHA_SEND_API_URL,
AHA_SEND_SANDBOX, MAIL_DEFAULT_SENDER_EMAIL and MAIL_DEFAULT_SENDER_NAME
from .env, so it tests the exact credentials and sender the app will use.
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


def main():
    account_id = _env("AHA_SEND_ACCOUNT_ID")
    api_key = _env("AHA_SEND_API_KEY")
    base_url = _env("AHA_SEND_API_URL", "https://api.ahasend.com").rstrip("/")
    sandbox = _env("AHA_SEND_SANDBOX", "False").lower() in ("true", "1", "t")
    sender_name = _env("MAIL_DEFAULT_SENDER_NAME", "PGPC")
    sender_email = _env("MAIL_DEFAULT_SENDER_EMAIL")

    missing = [
        name for name, value in (
            ("AHA_SEND_ACCOUNT_ID", account_id),
            ("AHA_SEND_API_KEY", api_key),
            ("MAIL_DEFAULT_SENDER_EMAIL", sender_email),
        ) if not value
    ]
    if missing:
        print("Missing in .env: " + ", ".join(missing))
        return 1

    if sender_email.lower().endswith("@gmail.com"):
        print(
            "WARNING: MAIL_DEFAULT_SENDER_EMAIL is a Gmail address. AhaSend only "
            "sends from a verified domain, so this test will probably fail. "
            "Use an address on the domain you verified in AhaSend."
        )

    recipient = sys.argv[1] if len(sys.argv) > 1 else input("Send test e-mail to: ").strip()
    if not recipient:
        print("No recipient given.")
        return 1

    payload = {
        "from": {"email": sender_email, "name": sender_name},
        "recipients": [{"email": recipient}],
        "subject": "AhaSend test from PGPC",
        "text_content": "This is a test e-mail sent through the AhaSend HTTP API.",
        "html_content": "<p>This is a test e-mail sent through the <b>AhaSend</b> HTTP API.</p>",
    }
    if sandbox:
        payload["sandbox"] = True

    url = f"{base_url}/v2/accounts/{account_id}/messages"
    request = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
            "Accept": "application/json",
        },
        method="POST",
    )

    print(f"POST {url}")
    print(f"From: {sender_name} <{sender_email}>")
    print(f"To:   {recipient}")
    print(f"Mode: {'SANDBOX (no real delivery)' if sandbox else 'PRODUCTION'}")

    try:
        with urllib.request.urlopen(request, timeout=15) as response:
            body = response.read().decode("utf-8", "replace")
            print(f"HTTP {response.status}: {body}")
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
