"""Send a test e-mail through the Sendliberty HTTP API using values from .env.

Usage (from the project root):

    python scripts/test_sendliberty.py you@example.com

The script reads SENDLIBERTY_API_KEY, SENDLIBERTY_API_URL,
MAIL_DEFAULT_SENDER_EMAIL and MAIL_DEFAULT_SENDER_NAME from .env, so it tests
the exact credentials and sender the app will use.
"""

import json
import os
import sys
import urllib.error
import urllib.request
from email.utils import formataddr

from dotenv import load_dotenv

load_dotenv()


def _env(name, default=""):
    return (os.getenv(name) or default).strip()


def main():
    api_key = _env("SENDLIBERTY_API_KEY")
    base_url = _env("SENDLIBERTY_API_URL", "https://sendliberty.com").rstrip("/")
    sender_name = _env("MAIL_DEFAULT_SENDER_NAME", "PGPC")
    sender_email = _env("MAIL_DEFAULT_SENDER_EMAIL")

    missing = [
        name for name, value in (
            ("SENDLIBERTY_API_KEY", api_key),
            ("MAIL_DEFAULT_SENDER_EMAIL", sender_email),
        ) if not value
    ]
    if missing:
        print("Missing in .env: " + ", ".join(missing))
        return 1

    recipient = sys.argv[1] if len(sys.argv) > 1 else input("Send test e-mail to: ").strip()
    if not recipient:
        print("No recipient given.")
        return 1

    payload = {
        "from": formataddr((sender_name, sender_email)),
        "to": recipient,
        "subject": "Sendliberty test from PGPC",
        "text": "This is a test e-mail sent through the Sendliberty HTTP API.",
        "html": "<p>This is a test e-mail sent through the <b>Sendliberty</b> HTTP API.</p>",
    }

    url = f"{base_url}/api/send"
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
    print(f"From: {payload['from']}")
    print(f"To:   {recipient}")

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
