from flask import Flask
from flask_mail import Mail
from flask_sqlalchemy import SQLAlchemy 
from flask_login import LoginManager, current_user   
from dotenv import load_dotenv
from urllib.parse import quote_plus
from pathlib import Path
import os
from flask import request, session, render_template, flash, redirect, jsonify
from flask_wtf.csrf import CSRFProtect, CSRFError

# Load environment variables from the project-root .env (explicit path so the
# server finds it regardless of the working directory). Values already set in
# the environment still win, so tests and deployments can override .env.
load_dotenv(dotenv_path=Path(__file__).resolve().parent.parent / '.env')

# Initialize Extensions
mail = Mail()
db = SQLAlchemy()
login_manager = LoginManager()
csrf = CSRFProtect()

def create_app():
    app = Flask(__name__)

    # --- 1. Main App Configuration ---
    # SECRET_KEY MUST be set in the .env file (FLASK_SECRET_KEY). No hardcoded fallback.
    app.config['SECRET_KEY'] = os.getenv('FLASK_SECRET_KEY')
    if not app.config['SECRET_KEY']:
        raise RuntimeError("FLASK_SECRET_KEY is not set. Add it to the .env file.")
    app.debug = os.getenv('FLASK_DEBUG', 'False').lower() in ('true', '1', 't')

    # --- 1b. Session cookie / CSRF hardening (Phase 1, P1-01) ---
    # Tokens stay valid for the whole login session so long-open registrar and
    # cashier pages do not fail on submit. Set SESSION_COOKIE_SECURE=True in
    # .env once the site is served over HTTPS.
    app.config['SESSION_COOKIE_HTTPONLY'] = True
    app.config['SESSION_COOKIE_SAMESITE'] = 'Lax'
    app.config['SESSION_COOKIE_SECURE'] = os.getenv('SESSION_COOKIE_SECURE', 'False').lower() in ('true', '1', 't')
    app.config['WTF_CSRF_TIME_LIMIT'] = None

    # --- 2. File Upload Configuration ---
    upload_folder = os.path.join(app.root_path, 'static', 'images', 'uploads')
    os.makedirs(upload_folder, exist_ok=True)
    app.config['UPLOAD_FOLDER'] = upload_folder
    app.config['MAX_CONTENT_LENGTH'] = 100 * 1024 * 1024

    # --- 3. Email Configuration ---
    app.config['MAIL_SERVER'] = os.getenv('MAIL_SERVER')
    app.config['MAIL_PORT'] = int(os.getenv('MAIL_PORT', 587))
    app.config['MAIL_USE_TLS'] = os.getenv('MAIL_USE_TLS', 'True').lower() in ('true', '1', 't')
    app.config['MAIL_USE_SSL'] = os.getenv('MAIL_USE_SSL', 'False').lower() in ('true', '1', 't')
    app.config['MAIL_USERNAME'] = os.getenv('MAIL_USERNAME')
    app.config['MAIL_PASSWORD'] = os.getenv('MAIL_PASSWORD')
    
    # Sender Config
    default_sender_email = os.getenv('MAIL_DEFAULT_SENDER_EMAIL')
    default_sender_name = os.getenv('MAIL_DEFAULT_SENDER_NAME')
    if default_sender_name and default_sender_email:
        app.config['MAIL_DEFAULT_SENDER'] = (default_sender_name, default_sender_email)
    elif default_sender_email:
        app.config['MAIL_DEFAULT_SENDER'] = default_sender_email
    else:
        app.config['MAIL_DEFAULT_SENDER'] = os.getenv('MAIL_USERNAME')

    app.config['MAIL_SENDER_NAME'] = os.getenv('MAIL_SENDER_NAME', 'Padre Garcia Polytechnic College')
    app.config['ADMIN_EMAIL'] = os.getenv('ADMIN_EMAIL')

    # --- 3b. Hostinger Mail API (used instead of SMTP when the token is set) ---
    app.config['HOSTINGER_MAIL_API_TOKEN'] = os.getenv('HOSTINGER_MAIL_API_TOKEN')
    app.config['HOSTINGER_MAIL_API_URL'] = os.getenv('HOSTINGER_MAIL_API_URL', 'https://api.mail.hostinger.com')
    app.config['HOSTINGER_MAILBOX_RESOURCE_ID'] = os.getenv('HOSTINGER_MAILBOX_RESOURCE_ID')
    app.config['HOSTINGER_MAIL_TIMEOUT'] = int(os.getenv('HOSTINGER_MAIL_TIMEOUT', 15))
    # Test data uses example.com; those addresses always bounce. Skip them
    # unless this is explicitly turned on (e.g. a local MailHog catch-all).
    app.config['MAIL_ALLOW_RESERVED_DOMAINS'] = (
        os.getenv('MAIL_ALLOW_RESERVED_DOMAINS', 'False').lower() in ('true', '1', 't')
    )

    from .mailer import log_message
    log_message(
        "startup: Hostinger Mail API enabled=%s sender=%s"
        % (
            bool(app.config.get('HOSTINGER_MAIL_API_TOKEN')),
            app.config.get('MAIL_DEFAULT_SENDER'),
        )
    )

    # --- 4. SERVER CONFIG ---
    app.config['SERVER_NAME'] = os.getenv('FLASK_SERVER_NAME')
    app.config['PREFERRED_URL_SCHEME'] = os.getenv('FLASK_PREFERRED_URL_SCHEME', 'http')
    app.config['GOOGLE_SITE_VERIFICATION'] = os.getenv('GOOGLE_SITE_VERIFICATION', '')
    app.config['BING_SITE_VERIFICATION'] = os.getenv('BING_SITE_VERIFICATION', '')
    app.config['SITE_URL'] = os.getenv('SITE_URL', '').rstrip('/')

    # =========================================================
    # FACULTY SYSTEM INTEGRATION (DATABASE)
    # =========================================================

    db_user = os.environ.get('DB_USER', 'root')
    db_password = os.environ.get('DB_PASSWORD', '')
    db_host = os.environ.get('DB_HOST', 'localhost')
    db_port = os.environ.get('DB_PORT', '3306')
    db_name = os.environ.get('DB_NAME', 'expired')
    # Credentials/DB name must be URL-encoded: characters like @ : / # in a
    # password would otherwise be parsed as part of the host/path.
    app.config['SQLALCHEMY_DATABASE_URI'] = (
        f'mysql+mysqlconnector://{quote_plus(db_user)}:{quote_plus(db_password)}'
        f'@{db_host}:{db_port}/{quote_plus(db_name)}'
    )
    app.config['SQLALCHEMY_TRACK_MODIFICATIONS'] = False
    # 2026-12-C (CR-5): business dates are Manila dates. The process and every MySQL session
    # use Asia/Manila / +08:00, so NOW()/CURDATE()/CURRENT_TIMESTAMP and date.today() agree
    # with what the cashier sees, also on a VPS that runs in UTC.
    from .timeutil import DB_TIME_ZONE as _DB_TZ, apply_process_timezone as _apply_tz
    _apply_tz()
    # perf phase 3: pool_recycle replaces pooled SQLAlchemy connections before MySQL's idle
    # timeout can close them (pool_pre_ping stays on; time_zone is set on every new connection).
    app.config['SQLALCHEMY_ENGINE_OPTIONS'] = {'connect_args': {'time_zone': _DB_TZ}, 'pool_pre_ping': True,
                                               'pool_recycle': int(os.getenv('DB_POOL_RECYCLE', '280') or 280)}

    # Initialize Extensions with App
    mail.init_app(app)
    db.init_app(app)
    login_manager.init_app(app)
    csrf.init_app(app)

    @app.errorhandler(CSRFError)
    def handle_csrf_error(e):
        # JSON callers (fetch) get a JSON error; normal form posts go back to
        # the page they came from with a readable message instead of a bare 400.
        wants_json = request.is_json or 'application/json' in (request.headers.get('Accept') or '')
        message = 'Your session security token is missing or expired. Please reload the page and try again.'
        if wants_json:
            return jsonify({'success': False, 'message': message}), 400
        flash(message, 'danger')
        from urllib.parse import urlparse
        ref = request.referrer or ''
        back = ref if ref and urlparse(ref).netloc == request.host else '/'
        return redirect(back), 302

    # Round 4: security headers, session/cookie limits, proxy trust, config warnings
    from .security import init_app as _init_security
    _init_security(app)
    # Security review 2026-12-18 (H-2): |clean_html and |highlight for staff-edited rich text
    from .html_sanitize import init_app as _init_html_sanitize
    _init_html_sanitize(app)
    # Security review 2026-12-18 (H-3): Downloads files only through the checked route
    from .student_files import init_app as _init_student_files
    _init_student_files(app)

    # 2026-11 audit: institution branding (full name + logo) for every printed document
    from .branding import branding as _branding, INSTITUTION_NAME as _INSTITUTION_NAME
    app.jinja_env.globals['branding'] = _branding
    app.jinja_env.globals['INSTITUTION_NAME'] = _INSTITUTION_NAME
    # 2026-12-C (CR-5): one date format (MM/DD/YYYY) for receipts and lists
    from .timeutil import init_app as _init_timeutil
    _init_timeutil(app)
    # 2026-12 (B): one strand list for every admission form
    from .strands import STRANDS as _STRANDS, strand_choice as _strand_choice
    app.jinja_env.globals['SHS_STRANDS'] = _STRANDS
    app.jinja_env.globals['strand_choice'] = _strand_choice
    # 2026-11 audit round 2 (2.2): one source for the sidebar counters on every staff page
    from .sidebar_counts import init_app as _init_sidebar_counts
    _init_sidebar_counts(app)

    # Round 2 (7.2): pages shown to a signed-in user are never kept by the browser cache,
    # so after logout the Back button cannot bring the admission form or a dashboard back.
    from flask import session as _session

    @app.after_request
    def _no_store_for_signed_in(resp):
        if (_session.get('student_id') or _session.get('user_id')) and resp.mimetype == 'text/html':
            resp.headers['Cache-Control'] = 'no-store, no-cache, must-revalidate, max-age=0'
            resp.headers['Pragma'] = 'no-cache'
            resp.headers['Expires'] = '0'
        return resp

    # Login Manager Setup for Faculty
    login_manager.login_view = 'faculty_auth.login'
    login_manager.login_message_category = 'info'

    # --- 5. Register Blueprints ---
    
    # A. ADMISSION SYSTEM BLUEPRINTS
    from .views import views
    from .auth import auth

    app.register_blueprint(views, url_prefix='/')
    app.register_blueprint(auth, url_prefix='/')

    # Phase 2: registrar curriculum management
    from .curriculum.routes import curriculum
    app.register_blueprint(curriculum, url_prefix='/admin/curriculum')

    # Phase 3: registration forms (registrar) + student's own finalized form
    from .registration.routes import registration, student_registration
    app.register_blueprint(registration, url_prefix='/admin/registration')
    app.register_blueprint(student_registration, url_prefix='/')

    # Phase 4: enrollment assessments, payment verification and policy
    from .finance.routes import finance
    app.register_blueprint(finance, url_prefix='/accounting/enrollment-finance')

    # Phase 5: approval checklist and registrar check-in
    from .checkin.routes import checkin
    app.register_blueprint(checkin, url_prefix='/admin/enrollment-checkin')

    # 2026-12 enrollment flow: section placement (Force to Enrolling) and Arrange Students
    from .sections.routes import section_tools
    app.register_blueprint(section_tools, url_prefix='/admin/section-tools')

    # 2026-12 (H): the student's Clearance page and its sidebar badge
    from .student_clearance import register as _register_clearance
    _register_clearance(app)

    # 2026-12-D: admin tools (form settings, irregular masterlist, edit student / ID, section transfer, delete)
    from .admin_tools.routes import admin_tools
    app.register_blueprint(admin_tools, url_prefix='/admin/tools')
    from .form_settings import client_payload as _fs_payload, effective as _fs_effective, form_editable as _fs_editable
    app.jinja_env.globals['form_settings_payload'] = _fs_payload
    app.jinja_env.globals['form_settings_effective'] = _fs_effective
    app.jinja_env.globals['form_editable'] = _fs_editable
    from .form_settings import sidebar_links as _fs_links                    # 2026-12-H (CR-1)
    app.jinja_env.globals['student_edit_links'] = _fs_links
    from .finance.student_assistants import student_flags as _student_flags
    app.jinja_env.globals['student_flags'] = _student_flags
    # 2026-12-H (CR-4): the Undo buttons (lists and student page); the server checks again
    @app.context_processor
    def _undo_enabled():
        if request.endpoint in ('auth.admin_dropped_applications', 'auth.admin_not_enrolled_applications',
                                'auth.admin_view_application_page'):
            from .admin_tools.status_undo import enabled
            return {'undo_enabled': enabled()}
        return {}

    # Phase 7: grade visibility (release per term / program, holds)
    from .grades.routes import grade_release
    app.register_blueprint(grade_release, url_prefix='/admin/grade-release')

    # B. FACULTY SYSTEM BLUEPRINTS (Imported from the pasted 'faculty' folder)
    # Note: We wrap this in try/except so the app doesn't crash if files are missing
    try:
        # Import the 'auth' variable from the faculty routes
        from .faculty.auth.routes import auth as faculty_auth
        from .faculty.main.routes import main as faculty_main
        
        # Register it with the prefix /teachers-load
        app.register_blueprint(faculty_auth, url_prefix='/teachers-load')
        app.register_blueprint(faculty_main, url_prefix='/faculty')
        
        print("[OK] Faculty System Integrated Successfully")
    except ImportError as e:
        print(f"[WARN] Faculty System Import Error: {e}")

    # C. GRADING SYSTEM (merged into faculty system - routes in faculty/main/routes.py)

    # perf phase 2: short in-process caches (website/perf_cache.py); a successful staff
    # POST clears them in every worker.
    from . import perf_cache as _perf_cache
    _perf_cache.init_app(app)

    # --- 5.5 GLOBAL MAINTENANCE MODE GATE ---
    # When maintenance_mode = '1' in system_settings, block everything for
    # everyone except the superadmin. The superadmin login page stays
    # reachable so they can log in and turn maintenance off again.
    @app.before_request
    def check_maintenance_mode():
        if request.endpoint == 'static':
            return
        if session.get('user_role') == 'superadmin' or session.get('is_superadmin'):
            return
        # Keep the login pages + login/logout endpoints reachable at all times
        if request.endpoint in ('auth.admin', 'auth.admin_login', 'auth.superadmin_login', 'auth.logout', 'auth.admin_maintenance'):
            return
        try:
            from .models import SystemSetting

            def _maintenance_value():
                setting = SystemSetting.query.get('maintenance_mode')
                return setting.value if setting else None

            # perf phase 2: read at most once per MAINTENANCE_CACHE_SECONDS (default 10) per
            # worker instead of on every request; switching it in the admin panel clears the
            # cache at once (staff POST), so it never takes longer than this to apply.
            value = _perf_cache.cached('maintenance_mode',
                                       _perf_cache.env_seconds('MAINTENANCE_CACHE_SECONDS', 10),
                                       _maintenance_value)
            if value == '1':
                return render_template('maintenance.html'), 503
        except Exception as e:
            print(f"[WARN] Maintenance check error: {e}")
        return

    @app.context_processor
    def inject_faculty_notifications():
        count = 0
        pending = 0
        if current_user.is_authenticated:
            try:
                # Check if the current user is actually a Faculty User (has 'expertise_type')
                # This prevents errors if an Admission Admin logs in and visits a faculty page
                if hasattr(current_user, 'expertise_type'):
                    from website.faculty.models import Notification
                    count = Notification.query.filter_by(user_id=current_user.id, is_read=False).count()
                    # the red number on "Pending Approvals": only the accounts that can approve see it
                    from website.faculty import permissions
                    if permissions.can('users.manage'):
                        from website.faculty import accounts
                        pending = accounts.pending_query().count()
            except Exception:
                pass # Fail silently if table doesn't exist or other error
        
        return dict(unread_notif_count=count, pending_approvals_count=pending)   

    # --- 6. AUTO-CREATE DATABASE TABLES ON STARTUP ---
    # Imports all model definitions and creates any missing tables so a fresh
    # deployment only needs to set up the database itself (db.create_all()).
    try:
        from . import models as _models  # noqa: F401
        with app.app_context():
            db.create_all()
        print("[OK] Database tables verified (create_all ran successfully).")
    except Exception as e:
        print(f"[WARN] Database auto-create failed: {e}")

    # --- 7. REPORT PENDING SCHEMA MIGRATIONS (never applied automatically) ---
    try:
        from .schema_migrations import pending as _pending_migrations
        with app.app_context():
            raw = db.engine.raw_connection()
            try:
                todo = _pending_migrations(raw)
                raw.commit()
            finally:
                raw.close()
        if todo:
            print(f"[WARN] {len(todo)} database migration(s) pending: "
                  f"{', '.join(m['id'] for m in todo)}. Back up the database, then run: "
                  f"python scripts/migrate.py apply --backup-done")
    except Exception as e:
        print(f"[WARN] Could not check schema migrations: {e}")

    return app
