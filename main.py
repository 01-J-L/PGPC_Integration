import os
from pathlib import Path
from dotenv import load_dotenv

load_dotenv(dotenv_path=Path(__file__).resolve().parent / '.env', override=True)

from website import create_app
app = create_app()

if __name__ == "__main__":
    from werkzeug.serving import run_simple
    run_simple('127.0.0.1', 5000, app, use_reloader=True)
