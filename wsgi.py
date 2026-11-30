"""Local development server only. Production runs gunicorn (Procfile / docs/DEPLOY_VPS.md).

Round 4: Werkzeug's interactive debugger lets anyone who can trigger an error run code on
the machine, so it is only turned on when FLASK_DEBUG is true, and the server listens on
127.0.0.1 unless DEV_HOST says otherwise.
"""
import os
from main import app
from werkzeug.serving import run_simple

if __name__ == "__main__":
    debug = os.environ.get("FLASK_DEBUG", "False").strip().lower() in ("1", "true", "t", "yes")
    host = os.environ.get("DEV_HOST", "127.0.0.1")
    port = int(os.environ.get("PORT", 5000))
    print(f"Starting development server on {host}:{port} (debugger {'ON' if debug else 'off'})...")
    run_simple(host, port, app, use_reloader=debug, use_debugger=debug)
