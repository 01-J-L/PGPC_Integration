from flask import Blueprint, render_template, request, flash, redirect, session, url_for, jsonify, current_app, Response, send_file, g
import mysql.connector
from werkzeug.security import generate_password_hash, check_password_hash
from werkzeug.utils import secure_filename
import datetime
from datetime import timedelta, date
import base64
import traceback
import secrets
import hmac
import os
import io
import time
from collections import defaultdict
# perf phase 2: pandas is imported inside the 6 Excel import/export functions that use it,
# so it is not loaded into every worker at start-up and on every reload.
import re
from flask import send_file
import os
from flask import send_from_directory
from werkzeug.utils import secure_filename
from collections import defaultdict
from flask import jsonify
import datetime
import calendar
import openpyxl
from openpyxl.styles import Font, Alignment, Border, Side
from openpyxl.utils import get_column_letter
from openpyxl import load_workbook
import subprocess # Required for running system commands
from flask import send_file, Response, current_app
import tempfile
import json
import shutil
import hashlib
from decimal import Decimal
from flask import abort
from . import messaging
from . import security
from . import perf_cache as _perf_cache
from .mailer import send_email as send_via_provider, hostinger_mail_enabled, public_url
from .passwords import password_error, RULE_TEXT as PASSWORD_RULE_TEXT
from .timeutil import DB_TIME_ZONE as _DB_TIME_ZONE, today_ph as _today_ph, today_input as _today_input


# ----------------- BLUEPRINT SETUP -----------------
auth = Blueprint('auth', __name__)

# Register the filter
@auth.app_template_filter('to_words')
def to_words_filter(amount):
    return amount_to_words(amount)
# ----------------- DATABASE CONNECTION -----------------
def _clean_non_negative_int(value):
    """Counts / ages typed by a student or staff: non-negative whole numbers only.

    Text and blank input become an empty string, a negative number is clamped to 0,
    and any decimal part is dropped, so the database never stores "-2" children or a
    fractional head count."""
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return ''
    try:
        number = Decimal(text.replace(',', ''))
    except Exception:
        return ''
    if number < 0:
        number = Decimal('0')
    return str(int(number))


STUDENT_ID_PATTERN = re.compile(r'^P\d{9}$')
STUDENT_ID_RULE = 'Student ID must start with P followed by 9 digits (e.g., P202400000).'


def _valid_student_id(value):
    """True when `value` is a PGPC student ID: P + 9 digits (P202400000)."""
    return bool(STUDENT_ID_PATTERN.fullmatch(str(value or '').strip().upper()))


def _whole_peso(value):
    """Parse an amount typed into a finance form; returns a Decimal or raises ValueError.

    PGPC finance enters whole pesos only (no centavos)."""
    text = str(value or '').strip().replace(',', '').replace('\u20b1', '').replace('PHP', '').strip()
    if not text:
        raise ValueError('Enter an amount.')
    amount = Decimal(text)
    if amount <= 0:
        raise ValueError('Enter an amount greater than zero.')
    if amount != amount.to_integral_value():
        raise ValueError('Enter a whole number of pesos (decimals are not allowed).')
    return amount


def get_db_connection():
    try:
        # print("--- Attempting to Read DB Environment Variables ---")
        env_db_host_from_os = os.getenv('DB_HOST')
        env_db_user_from_os = os.getenv('DB_USER')
        # For logging actual password existence, not value
        # env_db_password_exists_from_os = "Yes" if os.getenv('DB_PASSWORD') else "No"
        env_db_password_from_os = os.getenv('DB_PASSWORD') # Actual password value from env
        env_db_name_from_os = os.getenv('DB_NAME')
        env_db_port_str_from_os = os.getenv('DB_PORT') # Port from env is a string

        # print(f"Raw os.getenv('DB_HOST'): {env_db_host_from_os}")
        # print(f"Raw os.getenv('DB_USER'): {env_db_user_from_os}")
        # print(f"Raw os.getenv('DB_PASSWORD') exists: {env_db_password_exists_from_os}")
        # print(f"Raw os.getenv('DB_NAME'): {env_db_name_from_os}")
        # print(f"Raw os.getenv('DB_PORT'): {env_db_port_str_from_os}")
        # print("--- End of Reading DB Environment Variables ---")

        # Defaults (non-secret values). The DB password MUST come from the environment (.env).
        DEFAULT_HOST = 'localhost'
        DEFAULT_USER = 'root'
        DEFAULT_DB_NAME = 'expired'
        DEFAULT_PORT_STR = '3306'
        
        db_host = env_db_host_from_os or DEFAULT_HOST
        db_user = env_db_user_from_os or DEFAULT_USER
        db_password = env_db_password_from_os or ''
        db_name = env_db_name_from_os or DEFAULT_DB_NAME
        
        effective_port_str = env_db_port_str_from_os or DEFAULT_PORT_STR
        
        db_port = 3306
        try:
            db_port = int(effective_port_str)
        except (ValueError, TypeError):
            db_port = 3306
        
        # print(f"Attempting DB connection with: Host='{db_host}', Port={db_port}, User='{db_user}', Database='{db_name}'")

        conn = mysql.connector.connect(
        host=db_host,
        user=db_user,
        password=db_password,
        database=db_name,
        port=db_port,
        time_zone=_DB_TIME_ZONE,      # 2026-12-C (CR-5): NOW()/CURDATE() in Manila time
    )
        # print("Database connection successful.")
        return conn
    except mysql.connector.Error as err:
        print(f"Database connection error: {err}")
        traceback.print_exc()
        return None

# ----------------- FILE PROCESSING HELPER -----------------
def process_uploaded_file(file_storage, file_description_for_error, max_size_mb=5):
    if file_storage and file_storage.filename != '':
        filename = secure_filename(file_storage.filename)
        mimetype = file_storage.mimetype

        allowed_mimetypes = ['image/jpeg', 'image/png', 'image/jpg', 'image/webp', 'application/pdf']
        allowed_extensions = ['.jpg', '.jpeg', '.png', '.webp', '.pdf']
        file_ext = os.path.splitext(filename)[1].lower()

        is_image = mimetype in ['image/jpeg', 'image/png', 'image/jpg', 'image/webp'] or file_ext in ['.jpg', '.jpeg', '.png', '.webp']
        is_pdf = mimetype == 'application/pdf' or file_ext == '.pdf'

        if not (is_image or is_pdf):
             return None, None, None, f"Invalid file type for {file_description_for_error} ('{filename}'). Allowed: PDF, JPG, PNG, WEBP."

        file_storage.seek(0, os.SEEK_END)
        file_length = file_storage.tell()
        file_storage.seek(0)

        if file_length == 0:
            return None, None, None, f"{file_description_for_error} ('{filename}') is empty. Please upload a valid file."

        max_bytes = max_size_mb * 1024 * 1024
        if file_length > max_bytes:
            return None, None, None, f"{file_description_for_error} ('{filename}') is too large (max {max_size_mb}MB)."

        file_data = file_storage.read()
        # 2026-11 audit (security): trust the CONTENT, not the browser-sent Content-Type or
        # the extension. An HTML/script file renamed .png is refused, and the stored type is
        # always one of the allowed types (it is used again when the file is served).
        from website.documents import content_type
        kind, safe_mimetype = content_type(file_data, filename)
        if kind is None:
            return None, None, None, (f"{file_description_for_error} ('{filename}') is not a valid PDF, JPG, PNG or WEBP "
                                      f"file, or its extension does not match its content.")
        return file_data, filename, safe_mimetype, None
    return None, None, None, None


def save_image_to_uploads(file_storage, prefix='img'):
    """Saves an image file to the UPLOAD_FOLDER and returns the new filename."""
    if not file_storage or not file_storage.filename:
        return None, "No file provided."

    allowed_extensions = {'.png', '.jpg', '.jpeg', '.webp'}
    file_ext = os.path.splitext(file_storage.filename)[1].lower()

    if file_ext not in allowed_extensions:
        return None, f"Invalid image type. Allowed: {', '.join(allowed_extensions)}"
    
    # Create a unique filename to prevent overwrites and conflicts
    timestamp = int(time.time())
    secure_name = secure_filename(os.path.splitext(file_storage.filename)[0])
    new_filename = f"{prefix}_{secure_name}_{timestamp}{file_ext}"
    
    try:
        save_path = os.path.join(current_app.config['UPLOAD_FOLDER'], new_filename)
        file_storage.save(save_path)
        return new_filename, None
    except Exception as e:
        print(f"Error saving file: {e}")
        traceback.print_exc()
        return None, "Server error while saving the file. Please try again."

def delete_image_from_uploads(filename):
    """Deletes an image file from the UPLOAD_FOLDER."""
    if not filename:
        return
    try:
        file_path = os.path.join(current_app.config['UPLOAD_FOLDER'], filename)
        if os.path.exists(file_path):
            os.remove(file_path)
    except Exception as e:
        print(f"Error deleting file {filename}: {e}")
        traceback.print_exc()

# (P1-11: removed an earlier, never-used duplicate of save_file_to_uploads(); the definition below is the one in effect)
    
# --- Helper: Amount to Words ---
def amount_to_words(n):
    """Converts a number to words (e.g., 500 -> Five Hundred)."""
    try:
        n = float(n)
    except:
        return "Invalid Amount"
        
    units = ["", "One", "Two", "Three", "Four", "Five", "Six", "Seven", "Eight", "Nine"]
    teens = ["", "Eleven", "Twelve", "Thirteen", "Fourteen", "Fifteen", "Sixteen", "Seventeen", "Eighteen", "Nineteen"]
    tens = ["", "Ten", "Twenty", "Thirty", "Forty", "Fifty", "Sixty", "Seventy", "Eighty", "Ninety"]
    thousands = ["", "Thousand", "Million", "Billion"]

    def num999(n):
        c = n % 10
        b = ((n % 100) - c) // 10
        a = ((n % 1000) - (b * 10) - c) // 100
        t = ""
        if a != 0:
            t += units[a] + " Hundred "
        if b <= 1:
            if n % 100 == 0: return t
            if b == 0: t += units[c]
            if b == 1:
                if c == 0: t += "Ten"
                else: t += teens[c]
        else:
            t += tens[b]
            if c > 0: t += " " + units[c]
        return t

    if n == 0: return "Zero Pesos"
    
    parts = []
    # Integer part
    i = 0
    int_part = int(n)
    while int_part > 0:
        if int_part % 1000 != 0:
            parts.insert(0, num999(int_part % 1000) + " " + thousands[i])
        int_part //= 1000
        i += 1
    
    text = " ".join(parts).strip() + " Pesos"

    # Decimal part (Centavos)
    cents = int(round((n - int(n)) * 100))
    if cents > 0:
        text += f" and {cents}/100"
    
    return text

# ----------------- EMAIL otp -----------------

# (P1-11: removed an earlier, never-used duplicate of send_otp_email(); the definition below is the one in effect)


@auth.route('/admin/student/statement/<int:applicant_id>')
def admin_view_student_statement(applicant_id):
    """Statement of Account of one student (2026-11 audit, Phase 8): computed from the
    ledger (finance.statement), with an optional date range, verified/unverified
    payments apart and reversed entries excluded from the payment total."""
    allowed_roles = ['admin', 'registrar', 'cashier', 'accounting']   # OSA / Guidance: no balances
    if session.get('user_role') not in allowed_roles:
        return redirect(url_for('auth.admin'))
    from website.finance import statement as _st
    conn = None; cursor = None
    try:
        conn = get_db_connection()
        cursor = conn.cursor(dictionary=True)
        cursor.execute("""
            SELECT applicant_id, student_user_id, first_name, last_name, middle_name, old_student_id, control_number,
                   program_choice, enrollment_year_level, enrollment_semester, academic_year, application_status
            FROM applicants WHERE applicant_id = %s
        """, (applicant_id,))
        student = cursor.fetchone()
    finally:
        if cursor: cursor.close()
        if conn: conn.close()
    if not student:
        flash("Student not found.", "danger")
        return redirect(url_for('auth.admin_dashboard'))
    student['display_id'] = student['old_student_id'] or student['control_number'] or 'N/A'
    date_from = _st.parse_date(request.args.get('date_from'))
    date_to = _st.parse_date(request.args.get('date_to'))
    t = _st.student_statement(_st.applicant_ids_for(student), date_from, date_to)
    return render_template('admin_view_statement.html', student=student, t=t, date_from=date_from, date_to=date_to,
                           total_balance=t['remaining'],
                           print_mode=request.args.get('print') == '1',
                           today_date=datetime.date.today().strftime('%B %d, %Y'))


# ----------------- BACKUP & RESTORE -----------------

@auth.route('/admin/system/backup-restore')
def admin_backup_restore_page():
    if session.get('user_role') != 'admin': # Strictly Admin only
        return redirect(url_for('auth.admin_dashboard'))
    
    _, stats = _get_all_applications_and_stats()
    return render_template('admin_backup_restore.html', stats=stats, active_page='backup_restore')

def _backup_actor():
    return f"{session.get('user_name')} ({session.get('user_role')}, id {session.get('user_id')})"


def _backup_audit_db(action, details):
    try:
        from website import db as _db
        from website.models import EnrollmentAuditLog
        _db.session.add(EnrollmentAuditLog(action=action, details=json.dumps(details, default=str, ensure_ascii=False),
                                           performed_by=session.get('user_name') or 'admin',
                                           performed_role=session.get('user_role'), performed_at=datetime.datetime.now()))
        _db.session.commit()
    except Exception as e:
        print(f"[WARN] backup audit not written: {e}")


@auth.route('/admin/system/download-backup', methods=['POST'])
def admin_download_backup():
    """2026-11 audit (Phase 7): OPTION 1 'sql' = database only (.sql);
    OPTION 2 'complete' = database + uploaded files (.zip with checksums)."""
    if session.get('user_role') != 'admin': return redirect(url_for('auth.admin'))
    from website.backup import service as bk
    kind = request.form.get('kind') or 'sql'
    if kind not in ('sql', 'complete'):
        flash("Choose a backup type.", "warning")
        return redirect(url_for('auth.admin_backup_restore_page'))
    stamp = datetime.datetime.now().strftime('%Y-%m-%d_%H-%M')
    tmpdir = tempfile.mkdtemp(prefix='pgpc_dl_')
    try:
        if kind == 'sql':
            path = os.path.join(tmpdir, f'backup_pgpc_{stamp}.sql')
            method = bk.dump_sql(path)
            mimetype, details = 'application/sql', {'kind': 'sql', 'method': method}
        else:
            path = os.path.join(tmpdir, f'backup_pgpc_complete_{stamp}.zip')
            manifest = bk.build_complete_backup(path, current_app.static_folder)
            mimetype, details = 'application/zip', {'kind': 'complete', 'files': len(manifest['files']),
                                                    'method': manifest['dump_method']}
        details['size'] = os.path.getsize(path)
        bk.audit_file(current_app.instance_path, 'backup_download', _backup_actor(), details)
        _backup_audit_db('system_backup', details)
        with open(path, 'rb') as f:
            data = f.read()
        return Response(data, mimetype=mimetype,
                        headers={"Content-Disposition": f"attachment; filename={os.path.basename(path)}",
                                 "Cache-Control": "no-store"})
    except Exception as e:
        print(f"Backup Error: {e}")
        traceback.print_exc()
        flash(f"The backup could not be created: {e}", "danger")
        return redirect(url_for('auth.admin_backup_restore_page'))
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)


@auth.route('/admin/system/restore-data', methods=['POST'])
def admin_restore_data():
    """2026-11 audit (Phase 7): validated restore with automatic pre-restore backup and rollback."""
    if session.get('user_role') != 'admin': return redirect(url_for('auth.admin'))
    from website.backup import service as bk
    file = request.files.get('backup_file')
    if not file or not file.filename:
        flash("No file selected.", "warning")
        return redirect(url_for('auth.admin_backup_restore_page'))
    name = file.filename.lower()
    kind = 'zip' if name.endswith('.zip') else ('sql' if name.endswith('.sql') else None)
    if kind is None:
        flash("Upload a .sql (database only) or .zip (complete) backup.", "danger")
        return redirect(url_for('auth.admin_backup_restore_page'))
    if (request.form.get('confirm_text') or '').strip() != 'RESTORE' or request.form.get('acknowledge') != '1':
        flash("Type RESTORE and tick the confirmation box: a restore replaces the current data.", "danger")
        return redirect(url_for('auth.admin_backup_restore_page'))
    # administrator re-authentication
    conn = get_db_connection()
    cursor = conn.cursor(dictionary=True)
    try:
        cursor.execute("SELECT * FROM users WHERE id = %s", (session.get('user_id'),))
        me = cursor.fetchone()
    finally:
        cursor.close()
        conn.close()
    if not me or (me.get('role') or '').lower() != 'admin' or not _staff_password_ok(me, request.form.get('admin_password')):
        bk.audit_file(current_app.instance_path, 'restore_refused', _backup_actor(), {'reason': 'password'})
        flash("Your administrator password is not correct. Nothing was restored.", "danger")
        return redirect(url_for('auth.admin_backup_restore_page'))
    steps = []
    tmpdir = tempfile.mkdtemp(prefix='pgpc_up_')
    try:
        path = os.path.join(tmpdir, 'upload.' + kind)
        file.save(path)
        steps.append(f"received {secure_filename(file.filename)} ({os.path.getsize(path):,} bytes)")
        result = bk.restore(path, kind, current_app.static_folder, current_app.instance_path, steps.append)
        details = {'kind': kind, 'file': file.filename, 'pre_restore_backup': result['pre_restore_backup'],
                   'statements': result['statements']}
        bk.audit_file(current_app.instance_path, 'restore_done', _backup_actor(), details)
        _backup_audit_db('system_restore', details)
        ok, message = True, "Restore completed. Please log in again if user accounts changed."
    except bk.BackupError as e:
        bk.audit_file(current_app.instance_path, 'restore_failed', _backup_actor(), {'error': str(e), 'steps': steps})
        ok, message = False, str(e)
    except Exception as e:
        traceback.print_exc()
        bk.audit_file(current_app.instance_path, 'restore_failed', _backup_actor(), {'error': str(e), 'steps': steps})
        ok, message = False, f"Unexpected error during restore: {e}"
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)
    return render_template('admin_restore_result.html', ok=ok, message=message, steps=steps,
                           active_page='backup_restore')


@auth.route('/admin/users/toggle-permission', methods=['POST'])
def admin_toggle_user_permission():
    # Only Main Admin can change permissions
    if session.get('user_role') != 'admin':
        return jsonify({"success": False, "message": "Unauthorized"}), 401

    data = request.get_json()
    user_id = data.get('user_id')
    can_edit = data.get('can_edit')

    conn = None; cursor = None
    try:
        conn = get_db_connection()
        cursor = conn.cursor(dictionary=True)

        # Prevent disabling the main admin's own rights
        cursor.execute("SELECT role FROM users WHERE id = %s", (user_id,))
        target_user = cursor.fetchone()
        if target_user and target_user['role'] == 'admin':
             return jsonify({"success": False, "message": "Cannot restrict Administrator account."}), 403

        # Update permission
        cursor.execute("UPDATE users SET can_edit = %s WHERE id = %s", (can_edit, user_id))
        conn.commit()
        
        status_text = "enabled" if can_edit else "disabled"
        return jsonify({"success": True, "message": f"Edit privilege {status_text}."})

    except Exception as e:
        print(f"Error toggling permission: {e}")
        return jsonify({"success": False, "message": "Database error"}), 500
    finally:
        if cursor: cursor.close()
        if conn: conn.close()

@auth.route('/admin/manage-downloads', methods=['GET', 'POST'])
def admin_manage_downloads():
    if session.get('user_role') not in ['admin', 'registrar', 'secretary']: return redirect(url_for('auth.admin'))
    
    conn = None
    cursor = None
    
    # Configuration for download folder
    DOWNLOAD_FOLDER = os.path.join(current_app.static_folder, 'uploads', 'downloads')
    os.makedirs(DOWNLOAD_FOLDER, exist_ok=True) 

    try:
        conn = get_db_connection()
        
        # --- HANDLE POST (Upload) ---
        if request.method == 'POST':
            title = request.form.get('title')
            category = request.form.get('category')
            
            # New Targeting Fields
            target_program = request.form.get('target_program') or 'All'
            target_year_level = request.form.get('target_year_level') or 'All'
            target_section = request.form.get('target_section') or 'All'
            
            file = request.files.get('file')

            from website.student_files import check_upload as _check_download   # review 2026-12-18 (H-3)
            _download_error = _check_download(file) if file else None
            if not title or not category or not file:
                flash("Title, Category, and File are required.", "danger")
            elif _download_error:
                flash(_download_error, "danger")
            else:
                filename = secure_filename(file.filename)
                timestamp = int(time.time())
                save_name = f"{timestamp}_{filename}"
                
                try:
                    file.save(os.path.join(DOWNLOAD_FOLDER, save_name))
                    
                    cursor = conn.cursor()
                    # Updated Query to include targeting fields
                    cursor.execute("""
                        INSERT INTO student_downloads 
                        (category, title, filename, target_program, target_year_level, target_section) 
                        VALUES (%s, %s, %s, %s, %s, %s)
                    """, (category, title, save_name, target_program, target_year_level, target_section))
                    conn.commit()
                    flash("File uploaded successfully.", "success")
                except Exception as e:
                    print(f"Upload Error: {e}")
                    flash("Error saving file.", "danger")
            
            return redirect(url_for('auth.admin_manage_downloads'))

        # --- HANDLE GET (List Files & Filter Options) ---
        cursor = conn.cursor(dictionary=True)
        
        # 1. Fetch Files
        cursor.execute("SELECT * FROM student_downloads ORDER BY category, uploaded_at DESC")
        files = cursor.fetchall()
        
        grouped_files = defaultdict(list)
        for f in files:
            grouped_files[f['category']].append(f)

        # 2. Fetch Options for Dropdowns
        cursor.execute("SELECT title FROM programs ORDER BY title")
        programs = cursor.fetchall()
        
        cursor.execute("SELECT DISTINCT section_name FROM sections ORDER BY section_name")
        sections = cursor.fetchall()

        _, stats = _get_all_applications_and_stats()
        
        return render_template('admin_manage_downloads.html', 
                               grouped_files=grouped_files, 
                               programs=programs,
                               sections=sections,
                               stats=stats, 
                               active_page='manage_content')

    except Exception as e:
        print(f"Error in manage downloads: {e}")
        traceback.print_exc()
        flash(f"Error: {e}", "danger")
        return redirect(url_for('auth.admin_manage_content'))
    finally:
        if cursor: cursor.close()
        if conn: conn.close()

@auth.route('/admin/downloads/edit/<int:file_id>', methods=['POST'])
def admin_edit_download(file_id):
    if session.get('user_role') not in ['admin', 'registrar', 'secretary']: return redirect(url_for('auth.admin'))
    
    conn = None
    cursor = None
    DOWNLOAD_FOLDER = os.path.join(current_app.static_folder, 'uploads', 'downloads')

    try:
        conn = get_db_connection()
        cursor = conn.cursor(dictionary=True)

        # 1. Collect Form Data
        title = request.form.get('title')
        category = request.form.get('category')
        target_program = request.form.get('target_program')
        target_year_level = request.form.get('target_year_level')
        target_section = request.form.get('target_section')
        file = request.files.get('file') # Optional

        if not title or not category:
            flash("Title and Category are required.", "danger")
            return redirect(url_for('auth.admin_manage_downloads'))

        # 2. Handle File Replacement (if a new file is uploaded)
        filename_update_sql = ""
        params = [title, category, target_program, target_year_level, target_section]

        if file and file.filename:
            from website.student_files import check_upload as _check_download   # review 2026-12-18 (H-3)
            _download_error = _check_download(file)
            if _download_error:
                flash(_download_error, "danger")
                return redirect(url_for('auth.admin_manage_downloads'))
            # Get old filename to delete
            cursor.execute("SELECT filename FROM student_downloads WHERE id = %s", (file_id,))
            old_record = cursor.fetchone()
            
            # Save new file
            filename = secure_filename(file.filename)
            timestamp = int(time.time())
            save_name = f"{timestamp}_{filename}"
            file.save(os.path.join(DOWNLOAD_FOLDER, save_name))
            
            # Delete old file
            if old_record and old_record['filename']:
                old_path = os.path.join(DOWNLOAD_FOLDER, old_record['filename'])
                if os.path.exists(old_path):
                    os.remove(old_path)
            
            filename_update_sql = ", filename = %s"
            params.append(save_name)

        # 3. Update Database
        params.append(file_id) # Add ID for WHERE clause
        
        query = f"""
            UPDATE student_downloads 
            SET title = %s, category = %s, target_program = %s, target_year_level = %s, target_section = %s
            {filename_update_sql}
            WHERE id = %s
        """
        
        cursor.execute(query, tuple(params))
        conn.commit()
        flash("Resource updated successfully.", "success")

    except Exception as e:
        print(f"Update Error: {e}")
        flash("Error updating resource.", "danger")
    finally:
        if cursor: cursor.close()
        if conn: conn.close()

    return redirect(url_for('auth.admin_manage_downloads'))

@auth.route('/admin/downloads/delete/<int:file_id>', methods=['POST'])
def admin_delete_download(file_id):
    if session.get('user_role') not in ['admin', 'registrar', 'secretary']: return redirect(url_for('auth.admin'))
    
    conn = None
    cursor = None
    DOWNLOAD_FOLDER = os.path.join(current_app.static_folder, 'uploads', 'downloads')

    try:
        conn = get_db_connection()
        cursor = conn.cursor(dictionary=True)
        
        # Get filename to delete from disk
        cursor.execute("SELECT filename FROM student_downloads WHERE id = %s", (file_id,))
        file_record = cursor.fetchone()
        
        if file_record:
            # Delete from DB
            cursor.execute("DELETE FROM student_downloads WHERE id = %s", (file_id,))
            conn.commit()
            
            # Delete from Disk
            file_path = os.path.join(DOWNLOAD_FOLDER, file_record['filename'])
            if os.path.exists(file_path):
                os.remove(file_path)
                
            flash("Resource deleted.", "success")
        else:
            flash("File not found.", "warning")

    except Exception as e:
        flash(f"Error deleting file: {e}", "danger")
    finally:
        if cursor: cursor.close()
        if conn: conn.close()
        
    return redirect(url_for('auth.admin_manage_downloads'))

@auth.route('/student/messenger', methods=['GET', 'POST'])
def student_messenger():
    if 'student_id' not in session: return redirect(url_for('auth.student_login_page'))
    
    # Get specific department from URL or default to registrar
    dept = request.args.get('dept', 'registrar')
    if dept not in messaging.STUDENT_DEPARTMENTS:
        dept = 'registrar'

    conn = get_db_connection()
    cursor = conn.cursor(dictionary=True)

    # latest applicant record of this student (one thread per student and office)
    cursor.execute("SELECT applicant_id, first_name, last_name, program_choice, last_updated_at FROM applicants "
                   "WHERE student_user_id = %s ORDER BY applicant_id DESC LIMIT 1", (session['student_id'],))
    app = cursor.fetchone()
    if not app:
        cursor.close(); conn.close()
        flash('Please complete your application before using the messenger.', 'info')
        return redirect(url_for('views.application_status_page'))

    if request.method == 'POST':
        msg_text, err = messaging.clean_text(request.form.get('message'))
        if err:
            flash(err, 'error')
        elif messaging.has_lifecycle_columns(cursor):
            cursor.execute("""
                INSERT INTO application_messages (applicant_id, sender_type, sender_name, admin_role, message_text, sender_user_id)
                VALUES (%s, 'student', %s, %s, %s, %s)
            """, (app['applicant_id'], f"{app['first_name']} {app['last_name']}", dept, msg_text, session['student_id']))
            conn.commit()
        else:
            cursor.execute("""
                INSERT INTO application_messages (applicant_id, sender_type, sender_name, admin_role, message_text)
                VALUES (%s, 'student', %s, %s, %s)
            """, (app['applicant_id'], f"{app['first_name']} {app['last_name']}", dept, msg_text))
            conn.commit()
        cursor.close(); conn.close()
        return redirect(url_for('auth.student_messenger', dept=dept))

    # Fetch ONLY messages for the selected department (The DM logic); deleted ones are hidden.
    cursor.execute(
        "SELECT * FROM application_messages WHERE applicant_id = %s AND admin_role = %s"
        + messaging.live_filter(cursor) + " ORDER BY created_at ASC", (app['applicant_id'], dept))
    messages = cursor.fetchall()
    now = messaging.db_now(cursor)
    actor = messaging.current_actor()
    for m in messages:
        m['can_edit'] = messaging.can_edit_now(m, actor, now, session['student_id'])
        m['can_delete'] = messaging.delete_decision(m, actor, session['student_id'])[0]
    
    # Mark as read
    cursor.execute("UPDATE application_messages SET is_read = TRUE WHERE applicant_id = %s AND sender_type = 'admin' AND admin_role = %s", (app['applicant_id'], dept))
    conn.commit()
    
    cursor.close()
    conn.close()
    return render_template('student_messenger.html', messages=messages, application=app, current_dept=dept, student_logged_in=True)


MESSAGE_ALLOWED_ROLES = ['admin', 'registrar', 'guidance', 'osa']


def _can_view_messages():
    return bool(session.get('is_superadmin')) or session.get('user_role') in MESSAGE_ALLOWED_ROLES


@auth.route('/admin/messenger')
def admin_messenger_list():
    if not _can_view_messages():
        return redirect(url_for('auth.admin'))

    role = session.get('user_role')

    conn = get_db_connection()
    cursor = conn.cursor(dictionary=True)
    
    # ADMINS ONLY SEE MESSAGES TAGGED FOR THEIR ROLE
    cursor.execute("""
        SELECT a.applicant_id, a.first_name, a.last_name,
        (SELECT message_text FROM application_messages WHERE applicant_id = a.applicant_id AND admin_role = %s{live} ORDER BY created_at DESC LIMIT 1) as last_msg,
        (SELECT COUNT(*) FROM application_messages WHERE applicant_id = a.applicant_id AND is_read = FALSE AND sender_type = 'student' AND admin_role = %s{live}) as unread_count
        FROM applicants a
        WHERE EXISTS (SELECT 1 FROM application_messages WHERE applicant_id = a.applicant_id AND admin_role = %s{live})
        ORDER BY unread_count DESC
    """.replace('{live}', messaging.live_filter(cursor)), (role, role, role))
    chat_list = cursor.fetchall()

    # Students available for a new (specific or bulk) message.
    cursor.execute("""
        SELECT applicant_id, first_name, last_name, old_student_id, control_number,
               program_choice, enrollment_year_level, section_id
        FROM applicants
        WHERE application_status = 'Enrolled'
        ORDER BY last_name ASC, first_name ASC
    """)
    students = cursor.fetchall()
    
    cursor.close()
    conn.close()
    return render_template('admin_messenger.html', chat_list=chat_list, students=students,
                           active_page='messenger')

@auth.route('/admin/messenger/chat/<int:applicant_id>', methods=['GET', 'POST'])
def admin_chat_view(applicant_id):
    if not _can_view_messages():
        return redirect(url_for('auth.admin'))

    role = session.get('user_role')

    conn = get_db_connection()
    cursor = conn.cursor(dictionary=True)
    
    cursor.execute("SELECT first_name, last_name, student_user_id FROM applicants WHERE applicant_id = %s", (applicant_id,))
    student = cursor.fetchone()
    if not student:
        cursor.close(); conn.close()
        abort(404)

    if request.method == 'POST':
        msg_text, err = messaging.clean_text(request.form.get('message'))
        if err:
            flash(err, 'error')
        elif messaging.has_lifecycle_columns(cursor):
            cursor.execute("""
                INSERT INTO application_messages (applicant_id, sender_type, sender_name, admin_role, message_text, sender_user_id)
                VALUES (%s, 'admin', %s, %s, %s, %s)
            """, (applicant_id, session.get('user_name'), role, msg_text, session.get('user_id')))
            conn.commit()
        else:
            cursor.execute("""
                INSERT INTO application_messages (applicant_id, sender_type, sender_name, admin_role, message_text)
                VALUES (%s, 'admin', %s, %s, %s)
            """, (applicant_id, session.get('user_name'), role, msg_text))
            conn.commit()
        cursor.close(); conn.close()
        return redirect(url_for('auth.admin_chat_view', applicant_id=applicant_id))

    # Each office has its own private thread with the student; deleted messages are hidden.
    cursor.execute("SELECT * FROM application_messages WHERE applicant_id = %s AND admin_role = %s"
                   + messaging.live_filter(cursor) + " ORDER BY created_at ASC", (applicant_id, role))
    messages = cursor.fetchall()
    now = messaging.db_now(cursor)
    actor = messaging.current_actor()
    for m in messages:
        m['can_edit'] = messaging.can_edit_now(m, actor, now, student['student_user_id'])
        m['can_delete'] = messaging.delete_decision(m, actor, student['student_user_id'])[0]
    
    # Mark student messages as read
    cursor.execute("UPDATE application_messages SET is_read = TRUE WHERE applicant_id = %s AND admin_role = %s AND sender_type = 'student'",
                   (applicant_id, role))
    conn.commit()
    
    cursor.close()
    conn.close()
    return render_template('admin_chat_window.html', messages=messages, student=student, applicant_id=applicant_id)


def _message_action(fn, actor):
    """Run an edit/delete with its own connection: (ok, message, http status)."""
    if actor is None:
        return False, "Please log in again.", 401
    conn = get_db_connection()
    if not conn:
        return False, "The database is not available. Nothing was changed.", 503
    try:
        return fn(conn)
    except Exception as e:
        print(f"Message action failed: {e}")
        traceback.print_exc()
        return False, "Could not change the message. Nothing was changed.", 500
    finally:
        conn.close()


@auth.route('/messages/<int:message_id>/edit', methods=['POST'])
def message_edit(message_id):
    """Edit a sent message (sender or administrator, 15 minutes). JSON or form post."""
    actor = messaging.current_actor()
    data = request.get_json(silent=True) or request.form
    ok, msg, status = _message_action(lambda conn: messaging.edit_message(conn, message_id, data.get('message'), actor), actor)
    if request.is_json or request.accept_mimetypes.best == 'application/json':
        return jsonify({"success": ok, "message": msg}), status
    flash(msg, 'success' if ok else 'error')
    return redirect(request.referrer or url_for('views.home'))


@auth.route('/messages/<int:message_id>/delete', methods=['POST'])
def message_delete(message_id):
    """Soft-delete a message (sender or administrator); kept in the audit log."""
    actor = messaging.current_actor()
    ok, msg, status = _message_action(lambda conn: messaging.delete_message(conn, message_id, actor), actor)
    if request.is_json or request.accept_mimetypes.best == 'application/json':
        return jsonify({"success": ok, "message": msg}), status
    flash(msg, 'success' if ok else 'error')
    return redirect(request.referrer or url_for('views.home'))


@auth.route('/admin/messenger/bulk', methods=['POST'])
def admin_bulk_message():
    """Send one message to several students (or to one, for a specific message)."""
    if not _can_view_messages():
        return jsonify({"success": False, "message": "Unauthorized"}), 401

    data = request.get_json(silent=True) or {}
    raw_ids = data.get('ids') or []
    message = (data.get('message') or '').strip()

    if not isinstance(raw_ids, list) or not raw_ids:
        return jsonify({"success": False, "message": "Select at least one student."}), 400
    if not message:
        return jsonify({"success": False, "message": "Please type a message."}), 400

    try:
        ids = sorted({int(i) for i in raw_ids})
    except (TypeError, ValueError):
        return jsonify({"success": False, "message": "Invalid student selection."}), 400

    role = session.get('user_role')
    conn = None
    cursor = None
    try:
        conn = get_db_connection()
        cursor = conn.cursor(dictionary=True)

        placeholders = ', '.join(['%s'] * len(ids))
        # OSA only messages students who are actually enrolled.
        if role == 'osa':
            cursor.execute(
                f"SELECT applicant_id FROM applicants WHERE applicant_id IN ({placeholders}) "
                "AND application_status = 'Enrolled'", tuple(ids))
        else:
            cursor.execute(
                f"SELECT applicant_id FROM applicants WHERE applicant_id IN ({placeholders})", tuple(ids))
        valid_ids = [row['applicant_id'] for row in cursor.fetchall()]

        if not valid_ids:
            return jsonify({"success": False, "message": "No valid enrolled students selected."}), 400

        if len(message) > messaging.MAX_LENGTH:
            return jsonify({"success": False, "message": f"A message can have at most {messaging.MAX_LENGTH} characters."}), 400
        if messaging.has_lifecycle_columns(cursor):
            cursor.executemany("""
                INSERT INTO application_messages (applicant_id, sender_type, sender_name, admin_role, message_text, sender_user_id)
                VALUES (%s, 'admin', %s, %s, %s, %s)
            """, [(aid, session.get('user_name'), role, message, session.get('user_id')) for aid in valid_ids])
        else:
            cursor.executemany("""
                INSERT INTO application_messages (applicant_id, sender_type, sender_name, admin_role, message_text)
                VALUES (%s, 'admin', %s, %s, %s)
            """, [(aid, session.get('user_name'), role, message) for aid in valid_ids])
        conn.commit()

        skipped = len(ids) - len(valid_ids)
        msg = f"Message sent to {len(valid_ids)} student(s)."
        if skipped:
            msg += f" {skipped} selection(s) skipped (not enrolled)."
        return jsonify({"success": True, "message": msg, "sent": len(valid_ids)})
    except Exception as e:
        if conn: conn.rollback()
        print(f"Error sending bulk message: {e}")
        traceback.print_exc()
        return jsonify({"success": False, "message": "Could not send the message."}), 500
    finally:
        if cursor: cursor.close()
        if conn: conn.close()

# --- NEW/MODIFIED ACADEMIC TERM & SETTINGS MANAGEMENT ---
@auth.route('/admin/manage-academic-term', methods=['GET', 'POST'])
def admin_manage_academic_term():
    if session.get('user_role') not in ['admin', 'registrar']: return redirect(url_for('auth.admin'))

    # Handle POST for updating the enrollment year or last used sequence number
    if request.method == 'POST':
        new_year = request.form.get('enrollment_year')
        new_sequence = request.form.get('last_sequence_number')
        conn_update = None
        cursor_update = None
        try:
            conn_update = get_db_connection()
            cursor_update = conn_update.cursor()

            if new_year:
                if new_year.isdigit() and len(new_year) == 4:
                    cursor_update.execute("UPDATE system_settings SET setting_value = %s WHERE setting_key = 'current_enrollment_year'", (new_year,))
                    conn_update.commit()
                    flash(f"Current Enrollment Year has been updated to {new_year}.", "success")
                else:
                    flash("Invalid year format. Please enter a 4-digit year.", "danger")

            if new_sequence is not None and new_sequence != '':
                if new_sequence.isdigit() and int(new_sequence) >= 0:
                    cursor_update.execute("UPDATE system_settings SET setting_value = %s WHERE setting_key = 'last_sequence_number'", (str(int(new_sequence)),))
                    conn_update.commit()
                    flash(f"Last Used Sequence Number has been updated to {int(new_sequence)}.", "success")
                else:
                    flash("Invalid sequence number. Please enter a non-negative whole number.", "danger")
        except Exception as e:
            flash(f"Error updating settings: {e}", "danger")
            if conn_update:
                conn_update.rollback()
        finally:
            if cursor_update: cursor_update.close()
            if conn_update: conn_update.close()
        return redirect(url_for('auth.admin_manage_academic_term'))

    # Handle GET request to display the page
    academic_terms = []
    settings = {}
    ov = None
    conn = None; cursor = None
    try:
        conn = get_db_connection()
        if conn:
            cursor = conn.cursor(dictionary=True, buffered=True)
            from website import terms as _terms
            ov = _terms.overview(cursor)                 # 2026-12-H (CR-7): terms with dates, mode, last changes
            academic_terms = ov['terms']
            
            cursor.execute("SELECT setting_key, setting_value FROM system_settings")
            for row in cursor.fetchall():
                settings[row['setting_key']] = row['setting_value']
    except Exception as e:
        flash(f"Error fetching page data: {e}", "danger")
    finally:
        if cursor: cursor.close()
        if conn: conn.close()

    _, stats = _get_all_applications_and_stats()
    return render_template('admin_manage_school_year.html', 
                           academic_terms=academic_terms, ov=ov,
                           settings=settings, 
                           stats=stats, 
                           active_page='manage_academic_term')

@auth.route('/admin/academic-term/progression-mode', methods=['POST'])
def admin_section_progression_mode():
    """2026-12 (E): Keep students in their section letter (locked) / Let students choose (choose)."""
    if session.get('user_role') not in ['admin', 'registrar']:
        return redirect(url_for('auth.admin'))
    from website.sections import progression as _prog
    mode = request.form.get('mode')
    if mode not in _prog.MODES:
        flash("Choose how sections progress.", "danger")
        return redirect(url_for('auth.admin_manage_academic_term'))
    conn = get_db_connection()
    cur = conn.cursor(dictionary=True)
    try:
        before = _prog.set_mode(cur, mode, session.get('user_name'), session.get('user_role'))
        conn.commit()
        flash("Section progression: %s." % _prog.MODE_LABELS[mode] + ("" if before != mode else " (unchanged)"), "success")
    except Exception as e:
        conn.rollback()
        flash(f"The setting could not be saved: {e}", "danger")
    finally:
        cur.close()
        conn.close()
    return redirect(url_for('auth.admin_manage_academic_term') + '#section-progression')


def _unit_limit_from_form(raw, allow_blank=False):
    """2026-12-E (CR-1): (value, error) for the Max Units of a program or an academic term.
    Both columns are INTEGER, so whole units only; 1 .. the configured upper bound (default 60).
    Blank -> (None, None) when allowed (a program without its own limit uses the term's)."""
    from website.registration.service import RegformError, max_units_upper_bound, validate_max_units
    if allow_blank and not (raw or '').strip():
        return None, None
    try:
        return int(validate_max_units(raw, max_units_upper_bound(), allow_half=False)), None
    except RegformError as e:
        return None, ' '.join(e.messages)


@auth.route('/admin/academic-term/add', methods=['POST'])
def admin_add_academic_term():
    if session.get('user_role') not in ['admin', 'registrar']: return redirect(url_for('auth.admin'))
    
    year_name = request.form.get('year_name')
    semester = request.form.get('semester')
    max_units, units_error = _unit_limit_from_form(request.form.get('max_units') or '26')   # 2026-12-E (CR-1)
    if units_error:
        flash(units_error, "danger")
        return redirect(url_for('auth.admin_manage_academic_term'))

    if not year_name or not year_name.strip() or not semester:
        flash("Academic year and semester cannot be empty.", "danger")
        return redirect(url_for('auth.admin_manage_academic_term'))

    conn = None; cursor = None
    try:
        conn = get_db_connection()
        if conn:
            cursor = conn.cursor()
            # Updated INSERT query
            cursor.execute("INSERT INTO academic_terms (year_name, semester, is_active, max_units) VALUES (%s, %s, %s, %s)", (year_name.strip(), semester, False, max_units))
            conn.commit()
            flash(f"Academic Term '{year_name} - {semester}' added successfully.", "success")
    except mysql.connector.Error as err:
        if err.errno == 1062: # Duplicate entry
            flash(f"Academic Term '{year_name} - {semester}' already exists.", "danger")
        else:
            flash(f"Database error: {err}", "danger")
    except Exception as e:
        flash(f"An error occurred: {e}", "danger")
    finally:
        if cursor: cursor.close()
        if conn: conn.close()
        
    return redirect(url_for('auth.admin_manage_academic_term'))

@auth.route('/admin/academic-term/update/<int:term_id>', methods=['POST'])
def admin_update_term_units(term_id):
    if session.get('user_role') not in ['admin', 'registrar']: return redirect(url_for('auth.admin'))
    
    new_max, units_error = _unit_limit_from_form(request.form.get('max_units'))   # 2026-12-E (CR-1)
    if units_error:
        flash(units_error, "danger")
        return redirect(url_for('auth.admin_manage_academic_term'))
    conn = None; cursor = None
    try:
        conn = get_db_connection()
        cursor = conn.cursor()
        cursor.execute("UPDATE academic_terms SET max_units = %s WHERE id = %s", (new_max, term_id))
        conn.commit()
        flash("Max units updated.", "success")
    except Exception as e:
        flash(f"Error: {e}", "danger")
    finally:
        if cursor: cursor.close()
        if conn: conn.close()
    return redirect(url_for('auth.admin_manage_academic_term'))

from website.terms import toggle_refusal as term_toggle_refusal   # noqa: E402  2026-12-H: one term service (website/terms.py)


def term_delete_refusal(term):
    """2026-12-G (BUG-G02), pure. term: {'is_active', ...} or None."""
    if term is None:
        return 'That academic term no longer exists.'
    if term.get('is_active'):
        return 'The active term cannot be deleted. Open another term first.'
    return None


def _term_actor():
    return session.get('user_name'), session.get('user_role')


@auth.route('/admin/academic-term/toggle/<int:term_id>', methods=['POST'])
def admin_toggle_academic_term(term_id):
    """2026-12-H (CR-7): open or close a term through website/terms.py (the same service the faculty screen and the
    automatic change use): one transaction, the state is checked with the term rows locked."""
    if session.get('user_role') not in ['admin', 'registrar']: return redirect(url_for('auth.admin'))
    from website import terms
    conn = None; cursor = None
    try:
        conn = get_db_connection()
        if conn:
            cursor = conn.cursor(dictionary=True, buffered=True)
            res = terms.change(cursor, request.form.get('action'), term_id, *_term_actor(), trigger='enrollment')
            conn.commit()
            if request.form.get('action') == 'open':
                flash(f"Term opened. {res['moved']} student(s) moved to 'Eligible for Enrollment'.", "success")
            else:
                flash("Academic term has been closed. Eligible students reverted to Enrolled status.", "info")
    except terms.TermError as e:
        conn.rollback()
        flash(str(e), 'warning')
    except Exception as e:
        flash(f"An error occurred: {e}", "danger")
        traceback.print_exc()
        if conn: conn.rollback()
    finally:
        if cursor: cursor.close()
        if conn: conn.close()

    return redirect(url_for('auth.admin_manage_academic_term'))


@auth.route('/admin/academic-term/<int:term_id>/open')
def admin_preview_open_term(term_id):
    """What opening this term will do, before it is done."""
    if session.get('user_role') not in ['admin', 'registrar']: return redirect(url_for('auth.admin'))
    from website import terms
    conn = get_db_connection()
    cursor = conn.cursor(dictionary=True, buffered=True)
    try:
        fx = terms.effects(cursor, term_id)
    except terms.TermError as e:
        flash(str(e), 'warning')
        return redirect(url_for('auth.admin_manage_academic_term'))
    finally:
        cursor.close()
        conn.close()
    _, stats = _get_all_applications_and_stats()
    return render_template('admin_open_term.html', fx=fx, stats=stats, active_page='manage_academic_term')


def _term_setting(work):
    """Run one change of the term dates / mode / faculty copy: commit, or change nothing and say why."""
    from website import terms
    conn = get_db_connection()
    cursor = conn.cursor(dictionary=True, buffered=True)
    try:
        message = work(terms, cursor)
        conn.commit()
        flash(message or 'No change to save.', 'success' if message else 'info')
    except terms.TermError as e:
        conn.rollback()
        flash(str(e), 'danger')
    except Exception as e:
        conn.rollback()
        traceback.print_exc()
        flash(f'Nothing was changed: {e}', 'danger')
    finally:
        cursor.close()
        conn.close()
    return redirect(url_for('auth.admin_manage_academic_term') + '#term-change')


@auth.route('/admin/academic-term/<int:term_id>/dates', methods=['POST'])
def admin_save_term_dates(term_id):
    if session.get('user_role') not in ['admin', 'registrar']: return redirect(url_for('auth.admin'))
    from website.timeutil import parse_input_date
    raw = [(request.form.get(k) or '').strip() for k in ('start_date', 'end_date')]
    dates = [parse_input_date(r) for r in raw]
    if any(r and d is None for r, d in zip(raw, dates)):
        flash('Enter valid dates.', 'danger')
        return redirect(url_for('auth.admin_manage_academic_term'))
    return _term_setting(lambda terms, cur: 'Term dates saved.' if terms.save_dates(cur, term_id, *dates, *_term_actor()) else None)


@auth.route('/admin/academic-term/mode', methods=['POST'])
def admin_term_mode():
    """Manual (default) or automatic term change. Administrator only."""
    if session.get('user_role') != 'admin': return redirect(url_for('auth.admin'))
    on = request.form.get('mode') == 'automatic'
    return _term_setting(lambda terms, cur: ('Automatic term change is ON.' if on else 'Automatic term change is OFF: an administrator '
                         'opens every term.') if terms.set_automatic(cur, on, *_term_actor(), actor_is_admin=True) else None)


@auth.route('/admin/academic-term/align-faculty', methods=['POST'])
def admin_align_faculty_term():
    """The two sides disagreed before 2026-12-H: copy the ACTIVE enrollment term to the faculty side. Moves no student."""
    if session.get('user_role') != 'admin': return redirect(url_for('auth.admin'))

    def work(terms, cur):
        return 'The faculty side now uses %s too.' % terms.term_label(terms.realign(cur, *_term_actor()))
    return _term_setting(work)

@auth.route('/student/initiate-enrollment', methods=['POST'])
def student_initiate_enrollment():
    if 'student_id' not in session:
        return redirect(url_for('auth.student_login_page'))
        
    conn = None
    cursor = None
    try:
        conn = get_db_connection()
        cursor = conn.cursor(dictionary=True)
        
        student_user_id = session['student_id']
        
        # Check if student is eligible
        cursor.execute("""
            SELECT applicant_id FROM applicants 
            WHERE student_user_id = %s AND application_status = 'Eligible for Enrollment'
        """, (student_user_id,))
        app = cursor.fetchone()
        
        if app:
            # REMOVED: status update query.
            # We just send them to the form. Their status remains "Eligible for Enrollment"
            return redirect(url_for('views.enrollment_form_page', applicant_id=app['applicant_id']))
        else:
            # Fallback for those already in Enrolling status
            cursor.execute("""
                SELECT applicant_id FROM applicants 
                WHERE student_user_id = %s AND application_status = 'Enrolling'
            """, (student_user_id,))
            already = cursor.fetchone()
            if already:
                return redirect(url_for('views.enrollment_form_page', applicant_id=already['applicant_id']))
                
            flash("You are not currently eligible to initiate enrollment.", "warning")
            return redirect(url_for('views.application_status_page'))
            
    except Exception as e:
        print(f"Error initiating enrollment: {e}")
        return redirect(url_for('views.application_status_page'))
    finally:
        if cursor: cursor.close()
        if conn: conn.close()

@auth.route('/admin/academic-term/delete/<int:term_id>', methods=['POST'])
def admin_delete_academic_term(term_id):
    if session.get('user_role') not in ['admin', 'registrar']:
        return redirect(url_for('auth.admin'))

    conn = None
    cursor = None
    try:
        conn = get_db_connection()
        if conn:
            cursor = conn.cursor(dictionary=True)
            
            # Check if any applications are associated with this term
            cursor.execute("SELECT year_name, semester, is_active FROM academic_terms WHERE id = %s FOR UPDATE", (term_id,))
            term_to_delete = cursor.fetchone()
            refusal = term_delete_refusal(term_to_delete)          # 2026-12-G (BUG-G02)
            if refusal:
                conn.rollback()
                flash(refusal, "danger")
                return redirect(url_for('auth.admin_manage_academic_term'))
            if term_to_delete:
                cursor.execute("SELECT COUNT(*) as count FROM applicants WHERE academic_year = %s", (term_to_delete['year_name'],))
                app_count = cursor.fetchone()['count']

                if app_count > 0:
                    flash(f"Cannot delete term '{term_to_delete['year_name']} - {term_to_delete['semester']}' because {app_count} application(s) are associated with it.", "danger")
                    return redirect(url_for('auth.admin_manage_academic_term'))

            # If no applications are associated, proceed with deletion
            cursor.execute("DELETE FROM academic_terms WHERE id = %s", (term_id,))
            conn.commit()
            flash("Academic term deleted successfully.", "success")
        else:
            flash("Database connection failed.", "danger")
    except mysql.connector.Error as e:
        if conn: conn.rollback()
        if e.errno == 1451:     # 2026-12-G (BUG-G02): a registration form, assessment, check-in... still uses the term
            flash("This term cannot be deleted because registration forms, assessments, payments or other records "
                  "still belong to it. Nothing was deleted.", "danger")
        else:
            flash(f"An error occurred while deleting the term: {e}", "danger")
            traceback.print_exc()
    except Exception as e:
        flash(f"An error occurred while deleting the term: {e}", "danger")
        traceback.print_exc()
        if conn: conn.rollback()
    finally:
        if cursor: cursor.close()
        if conn: conn.close()
    
    return redirect(url_for('auth.admin_manage_academic_term'))


# ----------------- EMAIL SETTINGS HELPER -----------------
def _is_email_trigger_enabled(trigger_name):
    """
    Checks if a specific email trigger is enabled in system_settings.
    Defaults to True if setting is missing to ensure critical emails (like OTP) go out unless explicitly disabled.
    trigger_name: an email trigger key, e.g. 'email_trigger_student', 'email_trigger_admin'
                  or 'email_trigger_forgot_password'.
    """
    conn = None
    cursor = None
    try:
        conn = get_db_connection()
        if conn:
            cursor = conn.cursor(dictionary=True)
            cursor.execute("SELECT setting_value FROM system_settings WHERE setting_key = %s", (trigger_name,))
            result = cursor.fetchone()
            
            # If setting exists, return True only if value is 'true'
            if result:
                return result['setting_value'] == 'true'
            
        return True # Default ON if db connection fails or setting missing
    except Exception as e:
        print(f"Error checking email trigger setting: {e}")
        return True 
    finally:
        if cursor: cursor.close()
        if conn: conn.close()

# ----------------- EMAIL SENDING HELPER FUNCTIONS -----------------

def _send_email(subject, recipients, html_body, sender_name_override=None):
    """
    Base function to send emails.
    Uses the Hostinger Mail API when configured, otherwise Flask-Mail SMTP.
    """
    # 1. Check Credentials (Hostinger Mail API needs its token; SMTP needs username/password)
    if not hostinger_mail_enabled():
        username = current_app.config.get('MAIL_USERNAME')
        password = current_app.config.get('MAIL_PASSWORD')
        if not username or not password:
            print("CRITICAL ERROR: MAIL_USERNAME or MAIL_PASSWORD is missing in .env file.")
            return False

    # 2. Configure Sender
    effective_sender_name = sender_name_override or current_app.config.get('MAIL_SENDER_NAME')
    default_sender_config = current_app.config.get('MAIL_DEFAULT_SENDER')
    sender_email_address = None

    if isinstance(default_sender_config, tuple):
        sender_email_address = default_sender_config[1]
        if not effective_sender_name: effective_sender_name = default_sender_config[0]
    elif isinstance(default_sender_config, str):
        sender_email_address = default_sender_config

    if not sender_email_address:
        sender_email_address = current_app.config.get('MAIL_USERNAME')

    if not effective_sender_name:
        effective_sender_name = "PGPC System"

    final_sender = (effective_sender_name, sender_email_address)

    # 3. Attempt Send
    return send_via_provider(
        subject=subject,
        recipients=recipients,
        html_body=html_body,
        sender=final_sender,
    )
    
def send_otp_email(user_email, otp_code):
    """
    Sends an OTP email.
    INDEPENDENT: This function DOES NOT check admin settings. It ALWAYS attempts to send.
    """
    sender_name_from_config = current_app.config.get('MAIL_SENDER_NAME', 'Padre Garcia Polytechnic College')
    subject = f"Verify Your PGPC Account - OTP: {otp_code} - {sender_name_from_config}"
    
    try:
        verify_url = public_url('auth.verify_otp_page')
    except RuntimeError:
        verify_url = f"{current_app.config.get('PREFERRED_URL_SCHEME', 'http')}://{current_app.config.get('SERVER_NAME', 'your-domain.com')}/verify-otp"

    try:
        html_body = render_template(
            'email/otp_verification_email.html',
            user_email=user_email,
            otp_code=otp_code,
            verify_url=verify_url,
            sender_name=sender_name_from_config,
            now=datetime.datetime.now()
        )
    except Exception as e_template:
        print(f"TEMPLATE ERROR: {e_template}")
        html_body = f"<p>Your OTP is: <strong>{otp_code}</strong></p>"
        
    # Direct call to send, bypassing any 'email_trigger_student' checks
    return _send_email(subject, [user_email], html_body, sender_name_override=sender_name_from_config)

def send_application_status_email(applicant_email, applicant_name, new_status, application_id, program_choice=None, exam_status=None, permit_details=None, old_student_id=None, control_number=None, academic_year=None):
    
    # --- CHECK TOGGLE ---
    if not _is_email_trigger_enabled('email_trigger_student'):
        print(f"Student email trigger disabled via Admin Panel. Skipping status update email to {applicant_email} for status '{new_status}'.")
        return False
    # --------------------

    sender_name_from_config = current_app.config.get('MAIL_SENDER_NAME', 'Padre Garcia Polytechnic College')
    
    # ID Formatting Logic
    if old_student_id:
        app_id_formatted = old_student_id
    elif control_number:
        app_id_formatted = control_number
    else:
        # Fallback for older records
        year_prefix = academic_year[:4] if academic_year else '2025'
        app_id_formatted = f"P{year_prefix}{application_id:04d}"

    subject, template_name = "", ""
    
    email_context = {
        'applicant_name': applicant_name, 'application_id_formatted': app_id_formatted,
        'program_choice': program_choice, 'sender_name': sender_name_from_config,
        'now': datetime.datetime.now(), 'exam_status': exam_status, 'application_status': new_status,
        'application': permit_details 
    }

    status_map = {
        'Approved': ('email/application_approved_email.html', f"Application {app_id_formatted} Approved"),
        'Scheduled': ('email/exam_scheduled_email.html', f"Admission Exam Scheduled for {app_id_formatted}"),
        'Rejected': ('email/application_rejected_email.html', f"Application {app_id_formatted} Update"),
        'Passed': ('email/application_passed_email.html', f"Congratulations! Application {app_id_formatted} Processed: Passed"),
        'Failed': ('email/application_failed_email.html', f"Application {app_id_formatted} Processed: Failed"),
        'Enrolled': ('email/enrollment_approved_email.html', f"Enrollment Confirmed for Application {app_id_formatted}!"),
        'Not Enrolled': ('email/application_not_enrolled_email.html', f"Application {app_id_formatted} Update: Not Enrolled"),
    }
    exam_status_map = {
        'Passed': ('email/exam_passed_email.html', f"Admission Exam Result for {app_id_formatted}"),
        'Failed': ('email/exam_failed_email.html', f"Admission Exam Result for {app_id_formatted}"),
    }

    if new_status in status_map:
        template_name, base_subject = status_map[new_status]
        subject = base_subject
        if new_status == 'Approved' and exam_status == 'Passed':
            subject = f"Congratulations! Application {app_id_formatted} Approved & Exam Passed"
        elif new_status == 'Rejected' and exam_status == 'Failed':
            subject = f"Application {app_id_formatted} Update (Exam Result)"
        subject += f" - {sender_name_from_config}"
    elif exam_status in exam_status_map and new_status not in status_map: 
        template_name, subject_base = exam_status_map[exam_status]
        subject = f"{subject_base} - {sender_name_from_config}"
    else:
        # Status changes that don't trigger emails (like Pending -> In Review)
        # print(f"Notice: Email not configured for application status '{new_status}'...") 
        return False

    try:
        html_body = render_template(template_name, **email_context)
    except Exception as e_template:
        print(f"CRITICAL: Email template '{template_name}' not found or error rendering. Error: {e_template}")
        # Round 4: the applicant's own name is untrusted input; escape it (and the other
        # values) before they go into an HTML e-mail, so no markup or links can be injected.
        from markupsafe import escape as _esc
        applicant_name, app_id_formatted = _esc(applicant_name), _esc(app_id_formatted)
        sender_name_from_config, exam_status = _esc(sender_name_from_config), _esc(exam_status) if exam_status else exam_status
        if new_status == 'Scheduled':
             html_body = f"<p>Dear {applicant_name},</p><p>Your admission exam for application {app_id_formatted} has been scheduled. Please check the student portal for details or await further communication.</p>"
        elif new_status == 'Enrolled':
            html_body = f"<p>Dear {applicant_name},</p><p>Congratulations! Your enrollment for application {app_id_formatted} has been confirmed. Welcome to {sender_name_from_config}!</p>"
        elif new_status == 'Not Enrolled':
            html_body = f"<p>Dear {applicant_name},</p><p>This is an update regarding your application {app_id_formatted}. Your status has been set to 'Not Enrolled' as the enrollment period may have concluded. If this is a mistake, please contact the registrar's office immediately.</p>"
        else: 
            html_body = f"<p>Dear {applicant_name},</p><p>There is an update on your application {app_id_formatted}. Status: {new_status}. Exam: {exam_status or 'N/A'}.</p>"

    return _send_email(subject, [applicant_email], html_body, sender_name_override=sender_name_from_config)


def send_status_restored_email(applicant_id, status):
    """2026-12-H (CR-4): tell the student the Dropped / Not Enrolled status was undone. Only when the existing
    'status change' e-mail switch is on; a mail problem never undoes the restore."""
    if not _is_email_trigger_enabled('email_trigger_student'):
        return False
    conn = cur = None
    try:
        conn = get_db_connection()
        cur = conn.cursor(dictionary=True)
        cur.execute("SELECT a.first_name, a.last_name, COALESCE(su.email, a.email_address) AS email FROM applicants a "
                    "LEFT JOIN student_users su ON su.id = a.student_user_id WHERE a.applicant_id = %s", (applicant_id,))
        r = cur.fetchone()
        if not r or not r['email']:
            return False
        from markupsafe import escape as _esc
        sender = current_app.config.get('MAIL_SENDER_NAME', 'Padre Garcia Polytechnic College')
        body = (f"<p>Dear {_esc(r['first_name'])} {_esc(r['last_name'])},</p><p>Your student status has been restored. "
                f"It is now <strong>{_esc(status)}</strong>. If you have questions, please contact the Registrar's Office.</p>")
        return _send_email(f"Your student status was restored - {sender}", [r['email']], body, sender_name_override=sender)
    except Exception as e:
        print(f"[WARN] status-restored e-mail not sent for applicant {applicant_id}: {e}")
        return False
    finally:
        if cur: cur.close()
        if conn: conn.close()


def send_enrollment_rejection_email(applicant_email, applicant_name, application_id, reason, old_student_id=None, control_number=None, academic_year=None):
    
    # --- CHECK TOGGLE ---
    if not _is_email_trigger_enabled('email_trigger_student'):
        print(f"Student email trigger disabled. Skipping rejection email to {applicant_email}.")
        return False
    # --------------------

    sender_name_from_config = current_app.config.get('MAIL_SENDER_NAME', 'Padre Garcia Polytechnic College')
    
    if old_student_id:
        app_id_formatted = old_student_id
    elif control_number:
        app_id_formatted = control_number
    else:
        year_prefix = academic_year[:4] if academic_year else '2025'
        app_id_formatted = f"P{year_prefix}{application_id:04d}"

    subject = f"Update on Your Enrollment for Application {app_id_formatted} - {sender_name_from_config}"
    
    try:
        status_url = public_url('views.application_status_page')
    except RuntimeError:
        status_url = f"{current_app.config.get('PREFERRED_URL_SCHEME', 'http')}://{current_app.config.get('SERVER_NAME', 'your-domain.com')}/application-status"

    email_context = {
        'applicant_name': applicant_name,
        'application_id_formatted': app_id_formatted,
        'reason': reason,
        'status_url': status_url,
        'sender_name': sender_name_from_config,
        'now': datetime.datetime.now()
    }
    
    template_name = 'email/enrollment_rejected_email.html'
    try:
        html_body = render_template(template_name, **email_context)
    except Exception as e_template:
        print(f"CRITICAL: Email template '{template_name}' not found. Error: {e_template}")
        from markupsafe import escape as _esc          # Round 4: no HTML injection into the e-mail
        html_body = f"<p>Dear {_esc(applicant_name)},</p><p>Your enrollment could not be approved: {_esc(reason)}</p>"

    return _send_email(subject, [applicant_email], html_body, sender_name_override=sender_name_from_config)


def send_password_reset_email(user_email, token):
    # Password resets are user-initiated critical actions, so they ignore the bulk
    # "student email notifications" toggle. They do respect their own, separate
    # admin switch so the admin can turn reset links off without disabling the rest.
    if not _is_email_trigger_enabled('email_trigger_forgot_password'):
        print("Forgot-password e-mail trigger disabled. Skipping reset e-mail.")
        return False, None
    sender_name_from_config = current_app.config.get('MAIL_SENDER_NAME', 'Padre Garcia Polytechnic College')
    try:
        reset_url = public_url('auth.reset_password_page', token=token)
    except RuntimeError as e:
        print(f"CRITICAL: Cannot generate external reset URL. Error: {e}")
        return False, None

    subject = f"Password Reset Request - {sender_name_from_config}"
    html_body = render_template('email/reset_password_email.html', reset_url=reset_url, user_email=user_email, sender_name=sender_name_from_config, now=datetime.datetime.now())
    email_sent = _send_email(subject, [user_email], html_body, sender_name_override=sender_name_from_config)
    return email_sent, reset_url

def send_admin_created_account_email(user_email, user_full_name, temporary_password):
    # This is triggered by ADMIN action. It might fall under Admin trigger or Student trigger.
    # Since it sends TO a student, checking student trigger makes sense.
    if not _is_email_trigger_enabled('email_trigger_student'):
         print(f"Student email trigger disabled. Skipping admin-created account email to {user_email}.")
         return False

    sender_name_from_config = current_app.config.get('MAIL_SENDER_NAME', 'Padre Garcia Polytechnic College')
    try:
        login_url = public_url('auth.student_login_page')
    except RuntimeError:
        login_url = f"{current_app.config.get('PREFERRED_URL_SCHEME', 'http')}://{current_app.config.get('SERVER_NAME', 'your-domain.com')}/student-login"

    subject = f"Your PGPC Student Account Has Been Created - {sender_name_from_config}"
    try:
        html_body = render_template('email/admin_created_account_email.html', user_full_name=user_full_name, user_email=user_email, temporary_password=temporary_password, login_url=login_url, sender_name=sender_name_from_config, now=datetime.datetime.now())
    except Exception as e_template:
        html_body = f"<p>Dear {user_full_name},</p><p>Account created. Email: {user_email}, Temp Pass: {temporary_password}</p>"
        
    return _send_email(subject, [user_email], html_body, sender_name_override=sender_name_from_config)

def _prepare_print_transcript(student_user_id, for_student=False):
    """
    Helper to fetch and organize grades for printing Class Cards.
    Returns: student_info, transcript_data (dict grouped by Term)
    """
    conn = get_db_connection()
    cursor = conn.cursor(dictionary=True)
    
    # 1. Fetch Student Info
    cursor.execute("""
        SELECT a.first_name, a.last_name, a.old_student_id, a.control_number, a.program_choice 
        FROM applicants a
        WHERE a.student_user_id = %s 
        ORDER BY a.submitted_at DESC LIMIT 1
    """, (student_user_id,))
    student_info = cursor.fetchone()
    
    if not student_info:
        conn.close()
        return None, None

    # 2. Fetch All Grades
    cursor.execute("""
        SELECT 
            sg.id, sg.subject_id, sg.updated_at,
            sg.academic_year, 
            sg.semester, 
            s.subject_code, 
            s.subject_title, 
            s.units,
            s.year_level,
            sg.grade, 
            sg.remarks
        FROM student_grades sg
        JOIN subjects s ON sg.subject_id = s.id
        WHERE sg.student_user_id = %s
        ORDER BY sg.academic_year DESC, sg.semester DESC, s.subject_code ASC
    """, (student_user_id,))
    
    all_grades = cursor.fetchall()
    conn.close()
    # 2026-11 audit round 2 (2.6): official curriculum subject, counted once (also in the GWA)
    from website.grades.subject_identity import dedupe_grade_rows
    all_grades, _dupes = dedupe_grade_rows(all_grades, student_user_id)

    # Phase 7: a student's own class card shows only the terms they may see.
    if for_student:
        from website.grades import visibility
        allowed = {(t['academic_year'], t['semester']) for t in visibility.student_terms(student_user_id) if t['visible']}
        all_grades = [g for g in all_grades if (visibility.norm(g['academic_year']), visibility.norm(g['semester'])) in allowed]

    # 3. Group by Term (Year + Sem) and Calculate GWA
    transcript = {}
    
    for grade in all_grades:
        term_key = f"{grade['academic_year']} - {grade['semester']}"
        
        if term_key not in transcript:
            transcript[term_key] = {
                'academic_year': grade['academic_year'],
                'semester': grade['semester'],
                'subjects': [],
                'total_units': 0.0,
                'weighted_sum': 0.0,
                'gwa_units': 0.0
            }
        
        # Add subject to list
        transcript[term_key]['subjects'].append(grade)
        
        # Convert DB types to float to prevent TypeError (Decimal vs Float)
        units_val = float(grade['units']) if grade['units'] is not None else 0.0
        
        # Add to total units
        transcript[term_key]['total_units'] += units_val

        # Calculate GWA (Only include subjects with numeric grades > 0)
        # We explicitly cast to float here to fix the error
        if grade['grade'] is not None:
            grade_val = float(grade['grade'])
            
            if grade_val > 0:
                transcript[term_key]['weighted_sum'] += (grade_val * units_val)
                transcript[term_key]['gwa_units'] += units_val
            
    # Finalize GWA
    for key, data in transcript.items():
        if data['gwa_units'] > 0:
            data['gwa'] = data['weighted_sum'] / data['gwa_units']
        else:
            data['gwa'] = 0.0
            
    return student_info, transcript

# ----------------- ADMIN HELPERS -----------------
# ----------------- Admission id -----------------
def _generate_admission_id(cursor):
    """
    Generates a temporary Admission ID (A00001).
    """
    try:
        cursor.execute("SELECT setting_value FROM system_settings WHERE setting_key = 'last_admission_sequence' FOR UPDATE")
        row = cursor.fetchone()
        
        if not row:
            cursor.execute("INSERT INTO system_settings (setting_key, setting_value) VALUES ('last_admission_sequence', '0')")
            last_sequence = 0
        else:
            # FIX: Handle Dict vs Tuple
            if isinstance(row, dict):
                last_sequence = int(row['setting_value'])
            else:
                last_sequence = int(row[0])

        new_sequence = last_sequence + 1
        
        cursor.execute("UPDATE system_settings SET setting_value = %s WHERE setting_key = 'last_admission_sequence'", (str(new_sequence),))
        
        return f"A{new_sequence:05d}"
    except Exception as e:
        print(f"Error generating admission ID: {e}")
        raise e

# --- MODIFIED: New Student ID Generation Helper ---
def _generate_student_id(cursor):
    """
    Generates a new unique student ID (P-Series).
    Handles both dictionary cursors and standard tuple cursors to prevent type errors.
    """
    try:
        # 1. Get the current enrollment year setting
        cursor.execute("SELECT setting_value FROM system_settings WHERE setting_key = 'current_enrollment_year'")
        year_row = cursor.fetchone()
        
        # 2. Get and lock the global sequence number to prevent race conditions
        cursor.execute("SELECT setting_value FROM system_settings WHERE setting_key = 'last_sequence_number' FOR UPDATE")
        seq_row = cursor.fetchone()

        # --- FIX: Handle Cursor Type (Dict vs Tuple) ---
        # If row is a dictionary (from dictionary=True cursor), access by key
        # If row is a tuple (from standard cursor), access by index 0
        year = str(year_row['setting_value'] if isinstance(year_row, dict) else year_row[0]).strip() if year_row else ''
        raw_seq = seq_row['setting_value'] if isinstance(seq_row, dict) else seq_row[0] if seq_row else None
        # -----------------------------------------------

        # Self-heal: seed missing/broken settings so IDs can still be generated
        if not year or not year.isdigit():
            year = None
            cursor.execute("SELECT setting_value FROM system_settings WHERE setting_key = 'school_year'")
            sy_row = cursor.fetchone()
            school_year = str(sy_row['setting_value'] if isinstance(sy_row, dict) else sy_row[0]).strip() if sy_row else ''
            if len(school_year) >= 4 and school_year[:4].isdigit():
                year = school_year[:4]
            else:
                year = str(datetime.date.today().year)

            if year_row:
                cursor.execute("UPDATE system_settings SET setting_value = %s WHERE setting_key = 'current_enrollment_year'", (year,))
            else:
                cursor.execute("INSERT INTO system_settings (setting_key, setting_value) VALUES ('current_enrollment_year', %s)", (year,))

        try:
            last_sequence = int(raw_seq)
        except (TypeError, ValueError):
            last_sequence = 0
            # Seed from the highest P-ID already in use so a number is never reissued
            try:
                cursor.execute("SELECT old_student_id, control_number FROM applicants")
                for row in cursor.fetchall() or []:
                    vals = (row['old_student_id'], row['control_number']) if isinstance(row, dict) else (row[0], row[1])
                    for v in vals:
                        v = str(v or '')
                        # P + 4-digit year + 5-digit sequence (e.g. P202500363)
                        if len(v) == 10 and v[0] == 'P' and v[1:].isdigit():
                            last_sequence = max(last_sequence, int(v[5:]))
            except Exception as scan_err:
                print(f"Could not scan existing student IDs: {scan_err}")

            if seq_row:
                cursor.execute("UPDATE system_settings SET setting_value = %s WHERE setting_key = 'last_sequence_number'", (str(last_sequence),))
            else:
                cursor.execute("INSERT INTO system_settings (setting_key, setting_value) VALUES ('last_sequence_number', %s)", (str(last_sequence),))
        # -----------------------------------------------
        
        # 3. Increment the sequence
        new_sequence = last_sequence + 1
        # 2026-12-D (F3): staff may now type a student ID by hand. Never hand out a number that
        # is already held by a student (applicants or student_users); skip to the next free one.
        for _ in range(1000):
            candidate = f"P{year}{new_sequence:05d}"
            cursor.execute("SELECT 1 FROM applicants WHERE old_student_id = %s OR control_number = %s "
                           "UNION ALL SELECT 1 FROM student_users WHERE old_student_id = %s LIMIT 1",
                           (candidate, candidate, candidate))
            if not cursor.fetchall():
                break
            new_sequence += 1
        
        # 4. Update the sequence number in the database immediately
        cursor.execute("UPDATE system_settings SET setting_value = %s WHERE setting_key = 'last_sequence_number'", (str(new_sequence),))
        
        # 5. Format the new ID (P<YYYY><5-digit-number>)
        new_student_id = f"P{year}{new_sequence:05d}"
        
        return new_student_id
    except Exception as e:
        print(f"Error generating student ID: {e}")
        traceback.print_exc()
        raise e  # Re-raise to trigger a rollback in the calling function

def _get_program_list():
    """Fetches a simple list of program titles from the DB for filtering."""
    programs = []
    conn = None
    cursor = None
    try:
        conn = get_db_connection()
        if conn:
            cursor = conn.cursor(dictionary=True)
            # Fetching just the title as it's used for filtering value and display
            cursor.execute("SELECT title FROM programs ORDER BY title ASC")
            programs = cursor.fetchall()
    except Exception as e:
        print(f"Error fetching program list: {e}")
        traceback.print_exc()
    finally:
        if cursor: cursor.close()
        if conn and conn.is_connected(): conn.close()
    return programs

def _get_all_sections():
    """Fetches all sections for filter dropdowns."""
    sections = []
    conn = None
    cursor = None
    try:
        conn = get_db_connection()
        if conn:
            cursor = conn.cursor(dictionary=True)
            # 2026-11 audit round 2 (2.4): one entry per REAL section (id), labelled with its
            # program. The old list was bare section names ("1A" exists in every program), so the
            # dropdown repeated 1A, 1A, 1A ... and choosing one matched students of every program.
            cursor.execute("""
                SELECT s.id, s.section_name, s.program_id, s.year_level, s.school_year, s.semester, s.is_active,
                       p.program_code, p.title AS program_title
                FROM sections s LEFT JOIN programs p ON p.program_id = s.program_id
                ORDER BY p.program_code, s.year_level, s.section_name
            """)
            sections = cursor.fetchall()
            for sec in sections:
                sec['label'] = f"{(sec.get('program_code') or sec.get('program_id') or '').upper()} {sec['section_name']}".strip()
    except Exception as e:
        print(f"Error fetching sections: {e}")
    finally:
        if cursor: cursor.close()
        if conn: conn.close()
    return sections

_missed_exam_last_run = [0.0]


def _check_and_update_missed_exams():
    """
    Automatically updates the exam_status of scheduled applicants to 'Not Taken'
    if their exam date has passed and their status is still null.
    Returns the number of updated records.
    """
    # perf phase 2 (approved by the owner): runs at most once per MISSED_EXAM_CHECK_SECONDS
    # (default 300 = 5 minutes) per worker instead of on every admin list load. The UPDATE
    # itself is unchanged. MISSED_EXAM_CHECK_SECONDS=0 restores "every load".
    interval = _perf_cache.env_seconds('MISSED_EXAM_CHECK_SECONDS', 300)
    if interval > 0:
        now_mono = time.monotonic()
        if _missed_exam_last_run[0] and now_mono - _missed_exam_last_run[0] < interval:
            return 0
        _missed_exam_last_run[0] = now_mono
    conn = None
    cursor = None
    updated_count = 0
    try:
        conn = get_db_connection()
        if conn:
            cursor = conn.cursor()
            # CURDATE() gets the current date.
            # We update applicants who were scheduled, have a past exam date, and have no exam status yet.
            query = """
                UPDATE applicants
                SET exam_status = 'Not Taken', last_updated_at = NOW()
                WHERE 
                    (application_status = 'Scheduled' OR (application_status = 'Approved' AND permit_exam_date IS NOT NULL))
                    AND permit_exam_date < CURDATE()
                    AND (exam_status IS NULL OR exam_status = '')
            """
            cursor.execute(query)
            conn.commit()
            updated_count = cursor.rowcount
    except Exception as e:
        print(f"Error checking for missed exams: {e}")
        traceback.print_exc()
        if conn: conn.rollback()
    finally:
        if cursor: cursor.close()
        if conn and conn.is_connected(): conn.close()
    return updated_count

def _get_active_term():
    """Fetches the currently active academic term."""
    conn = None; cursor = None
    try:
        conn = get_db_connection()
        if conn:
            cursor = conn.cursor(dictionary=True)
            cursor.execute("SELECT * FROM academic_terms WHERE is_active = TRUE LIMIT 1")
            return cursor.fetchone()
    except Exception as e:
        print(f"Error fetching active academic term: {e}")
    finally:
        if cursor: cursor.close()
        if conn: conn.close()
    return None

def _get_all_school_years():
    """Fetches a list of all school year names."""
    school_years = []
    conn = None; cursor = None
    try:
        conn = get_db_connection()
        if conn:
            cursor = conn.cursor(dictionary=True)
            cursor.execute("SELECT DISTINCT year_name FROM academic_terms ORDER BY year_name DESC")
            school_years = cursor.fetchall()
    except Exception as e:
        print(f"Error fetching all school years: {e}")
    finally:
        if cursor: cursor.close()
        if conn: conn.close()
    return school_years

def _auto_assign_fees(cursor, applicant_id, student_data):
    """
    Appends new fees to the student's ledger based on their CURRENT Program, Year, and Semester.
    Does not care about existing balances; simply adds new matching assessments.
    """
    try:
        # 1. Fetch all active batch assessment rules
        cursor.execute("SELECT * FROM batch_assessments_log")
        batches = cursor.fetchall()
        
        assigned_count = 0
        
        # 2. Extract context from the student's record
        stud_course = student_data.get('program_choice')
        stud_year = student_data.get('enrollment_year_level')
        stud_sem = student_data.get('enrollment_semester')   
        
        # 3. Residency check for local discounts/fees
        # 2026-12-D (F9): the single Garciano rule (PSGC address, else the typed city)
        from website.garciano import is_garciano as _is_garciano
        is_garciano = _is_garciano({'applicant_id': applicant_id,
                                    'permanent_address_city_municipality': student_data.get('permanent_address_city_municipality')})

        for batch in batches:
            # --- MATCHING LOGIC ---
            # 2026-12: deactivated rules and rules of another academic year are skipped
            if batch.get('is_active') is not None and not batch.get('is_active'):
                continue
            ty = (batch.get('target_year') or '').strip()
            if ty and ty != 'All' and ty != (student_data.get('academic_year') or '').strip():
                continue
            if batch.get('semester') and batch['semester'] != 'All' and batch['semester'] != stud_sem:
                continue
            if batch['course'] and batch['course'] != 'All' and batch['course'] != stud_course:
                continue
            if batch['year_level'] and batch['year_level'] != 'All' and batch['year_level'] != stud_year:
                continue
            if batch['scope'] == 'garciano' and not is_garciano:
                continue
            if batch['scope'] == 'non_garciano' and is_garciano:
                continue

            # 4. PREVENT DUPLICATES: skip only if THIS batch is already on the SOA.
            # The key is the batch row itself (batch_id), not the description, so a
            # '2nd Semester' batch sharing a description with the '1st Semester' one
            # is still charged when the student re-enrolls for the new term.
            # Rows created before batch_id existed fall back to a description match.
            cursor.execute("""
                SELECT id FROM assessments 
                WHERE student_id = %s 
                  AND (batch_id = %s OR (batch_id IS NULL AND description = %s))
            """, (applicant_id, batch['id'], batch['description']))
            
            if not cursor.fetchone():
                cursor.execute("""
                    INSERT INTO assessments (student_id, description, total_amount, balance, amount_paid, status, created_at, batch_id)
                    VALUES (%s, %s, %s, %s, 0.00, 'unpaid', NOW(), %s)
                """, (applicant_id, batch['description'], batch['amount'], batch['amount'], batch['id']))
                assigned_count += 1
        
        return assigned_count
    except Exception as e:
        # P1-07: re-raise so the caller rolls the whole enrollment back instead of
        # committing a student as Enrolling/Enrolled with a missing fee ledger.
        print(f"Error in _auto_assign_fees: {e}")
        raise

def _audit_enrollment_change(action, applicant_id, details):
    """2026-11 audit: record a sensitive registrar change in enrollment_audit_log."""
    try:
        from website import db as _db
        from website.models import EnrollmentAuditLog, Applicant
        a = _db.session.get(Applicant, applicant_id)
        _db.session.add(EnrollmentAuditLog(action=action, applicant_id=applicant_id,
                                           student_user_id=a.student_user_id if a else None,
                                           details=json.dumps(details, default=str, ensure_ascii=False),
                                           performed_by=session.get('user_name') or 'unknown',
                                           performed_role=session.get('user_role'), performed_at=datetime.datetime.now()))
        _db.session.commit()
    except Exception as e:
        print(f"[WARN] enrollment audit not written ({action}): {e}")


LEGACY_FEES_ON_SUBMIT_KEY = 'legacy_fees_on_enrollment_submit'


def _legacy_fees_on_submit(cursor):
    """2026-11 audit (2.6): True only when an administrator kept the old behaviour of
    charging the fee rules as soon as a student submits the enrollment form (before the
    registration form is finalized). Default: off."""
    try:
        cursor.execute("SELECT setting_value FROM system_settings WHERE setting_key = %s", (LEGACY_FEES_ON_SUBMIT_KEY,))
        row = cursor.fetchone()
    except Exception:
        return False
    if not row:
        return False
    value = row['setting_value'] if isinstance(row, dict) else row[0]
    return str(value).strip().lower() in ('1', 'true', 'yes', 'on')


def _delete_form_drafts(cursor, student_user_id, form_keys):
    """2026-11 audit (6.1): a submitted form's autosave draft is discarded in the same
    transaction, so an old draft can never be restored over the submitted record."""
    if not student_user_id or not form_keys:
        return
    try:
        placeholders = ', '.join(['%s'] * len(form_keys))
        cursor.execute(f"DELETE FROM form_drafts WHERE student_user_id = %s AND form_key IN ({placeholders})",
                       (student_user_id, *form_keys))
    except Exception as e:      # the table exists once migration 0012 ran / create_all created it
        print(f"[WARN] could not discard form drafts: {e}")


def _ensure_enrolled_balance(cursor, applicant_id):
    """
    Called every time a student reaches 'Enrolled'.
    Re-reads the student's record and runs the cumulative fee trigger so the
    ledger (and therefore the displayed balance) is counted automatically.
    Idempotent: _auto_assign_fees skips fees already present on the SOA.
    Returns the number of newly added assessment rows.
    """
    try:
        cursor.execute("SELECT * FROM applicants WHERE applicant_id = %s", (applicant_id,))
        student = cursor.fetchone()
        if not student:
            return 0
        return _auto_assign_fees(cursor, applicant_id, student)
    except Exception as e:
        print(f"Error in _ensure_enrolled_balance for {applicant_id}: {e}")
        raise  # P1-07

def _assign_permanent_student_id(cursor, applicant_id, student_type_val=None):
    """
    Converts a NEW student's temporary admission ID (e.g. A00006) into a permanent
    P-series ID (e.g. P202600363) the moment they are enrolled.
    Safe to call repeatedly: students that already hold a P-ID are left untouched.
    Returns the new ID, or '' when nothing was changed.
    """
    try:
        cursor.execute("""
            SELECT enrollment_student_type, student_user_id, old_student_id, control_number
            FROM applicants WHERE applicant_id = %s
        """, (applicant_id,))
        stu = cursor.fetchone()
        if not stu:
            return ''

        # New vs existing: prefer the caller's knowledge (student_users.student_type),
        # otherwise read the value stored at enrollment submission.
        if student_type_val is not None:
            is_new = str(student_type_val).strip().lower() == 'new'
        else:
            stu_type = str(stu.get('enrollment_student_type') or '').strip().lower()
            if not stu_type and stu.get('student_user_id'):
                cursor.execute("SELECT student_type FROM student_users WHERE id = %s", (stu['student_user_id'],))
                su = cursor.fetchone()
                stu_type = str(su.get('student_type') or '').strip().lower() if su else ''
            is_new = (stu_type == 'new')

        if not is_new:
            return ''

        current_id = str(stu.get('old_student_id') or stu.get('control_number') or '')
        if current_id.startswith('P'):
            return ''

        new_permanent_id = _generate_student_id(cursor)
        cursor.execute("UPDATE applicants SET old_student_id = %s, control_number = %s WHERE applicant_id = %s",
                       (new_permanent_id, new_permanent_id, applicant_id))
        if stu.get('student_user_id'):
            cursor.execute("UPDATE student_users SET old_student_id = %s WHERE id = %s",
                           (new_permanent_id, stu['student_user_id']))
        return new_permanent_id
    except Exception as e:
        # P1-07: never leave a student Enrolled without a permanent ID.
        print(f"Error assigning permanent student ID for {applicant_id}: {e}")
        raise

# ----------------- HELPER: AUTO PROGRESSION LOGIC -----------------
def _calculate_next_term(current_year_str, current_sem_str):
    """
    Calculates the next academic level based on current status.
    Returns: (next_year_str, next_sem_str, is_graduating)
    """
    if not current_year_str or not current_sem_str:
        return None, None, False

    # 1. Parse Year (e.g., "1st Year" -> 1)
    try:
        year_int = int(current_year_str[0]) 
    except:
        return current_year_str, current_sem_str, False

    # 2. Logic
    next_year_int = year_int
    next_sem_str = ""
    is_graduating = False

    if "1st" in current_sem_str:
        # 1st Sem -> 2nd Sem (Same Year)
        next_sem_str = "2nd Semester"
    elif "2nd" in current_sem_str:
        # 2nd Sem -> 1st Sem (Next Year)
        if year_int < 4:
            next_year_int = year_int + 1
            next_sem_str = "1st Semester"
        else:
            # Already 4th Year 2nd Sem
            return current_year_str, current_sem_str, True # Flag as graduating/done
    elif "Summer" in current_sem_str:
         # Summer -> Next Year 1st Sem (usually)
         if year_int < 4:
            next_year_int = year_int + 1
            next_sem_str = "1st Semester"
    
    # Format Year String
    suffix = "th"
    if next_year_int == 1: suffix = "st"
    elif next_year_int == 2: suffix = "nd"
    elif next_year_int == 3: suffix = "rd"
    
    next_year_str = f"{next_year_int}{suffix} Year"

    return next_year_str, next_sem_str, False

# --- Performance (perf-optimization, phase 1) -------------------------------------------
# The admin lists used "SELECT a.*", which also read the 14 uploaded document columns
# (MEDIUMBLOB, up to 16 MB each) of EVERY applicant on every admin page, only for the
# loop below to turn each file into the text "Decode Error". No list template shows those
# columns (checked: the 14 list templates and admin_base.html), and the dashboard now
# sends only its 5 chart fields, so the file columns are left out of the list query.
# Every other column is still selected, in the same order as a.* (read from
# information_schema, so columns added later by migrations are included too).
# Pages that show or download a file use their own single-row queries (unchanged).
_LIST_FILE_COLUMNS = frozenset((
    'photo', 'shs_diploma_file', 'shs_card_file', 'birth_certificate_file',
    'enrollment_good_moral_file', 'enrollment_psa_birth_file', 'enrollment_photos_2x2_file',
    'enrollment_entrance_fee_proof_file', 'enrollment_voters_id_file', 'enrollment_cbs_file',
    'enrollment_brgy_cert_file', 'enrollment_shs_card_file', 'enrollment_shs_diploma_file',
    'pwd_id_file',
))
_BLOB_TYPES = ('tinyblob', 'blob', 'mediumblob', 'longblob')
_APPLICANT_LIST_COLS_TTL = 300          # seconds; a column added by a migration shows up within 5 minutes
_applicant_list_cols_cache = {'at': 0.0, 'value': None}


def _as_text(value):
    return value.decode('utf-8') if isinstance(value, (bytes, bytearray)) else value


def _applicant_list_select(cursor):
    """Return (select_sql, left_out_file_columns) for the applicants list, or (None, ()) so the
    caller falls back to the original 'a.*' query. Cached per worker process."""
    now = time.time()
    cached = _applicant_list_cols_cache['value']
    if cached is not None and now - _applicant_list_cols_cache['at'] < _APPLICANT_LIST_COLS_TTL:
        return cached
    result = (None, ())
    try:
        cursor.execute("""
            SELECT COLUMN_NAME AS col_name, DATA_TYPE AS col_type FROM information_schema.COLUMNS
            WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'applicants'
            ORDER BY ORDINAL_POSITION
        """)
        cols = cursor.fetchall()
        if cols:
            parts, file_cols = [], []
            for c in cols:
                name = _as_text(c['col_name'])
                dtype = str(_as_text(c['col_type']) or '').lower()
                quoted = '`' + name.replace('`', '``') + '`'
                if name in _LIST_FILE_COLUMNS and dtype in _BLOB_TYPES:
                    file_cols.append(name)          # left out of the list (not read at all)
                else:
                    parts.append('a.' + quoted)
            result = (', '.join(parts), tuple(file_cols))
    except Exception as e:
        print(f"[WARN] applicants column list unavailable, using a.*: {e}")
        return (None, ())          # not cached: try again on the next request
    _applicant_list_cols_cache['value'] = result
    _applicant_list_cols_cache['at'] = now
    return result


# The dashboard charts (admin_dashboard2.html) read only these fields of each application.
_DASHBOARD_CHART_FIELDS = ('application_status', 'submitted_at', 'date_of_application',
                           'decision_date', 'last_updated_at')


def _dashboard_chart_rows(applications):
    """perf: the dashboard used to embed EVERY column of EVERY applicant in the page as JSON
    (addresses, income, ...). Its charts use only the fields above, so only those are sent."""
    return [{k: app[k] for k in _DASHBOARD_CHART_FIELDS if k in app} for app in applications]


def _get_all_applications_and_stats(school_year=None):
    """Helper function to fetch all applications, stats, AND financial data."""
    updated_count = _check_and_update_missed_exams()
    if updated_count > 0:
        flash(f"{updated_count} scheduled applicant(s) from past dates were automatically marked as 'Did Not Attend'.", "info")

    applications = []
    stats = {
        'total_applications': 0, 'pending': 0, 'approved': 0, 'scheduled': 0, 
        'rejected': 0, 'passed': 0, 'failed': 0, 'not_taken': 0, 'enrolling': 0,
        'enrolled': 0, 'dropped': 0, 'not_enrolled': 0, 'eligible_for_enrollment': 0
    }
    conn = None
    cursor = None
    try:
        conn = get_db_connection()
        if not conn:
            flash("Database connection error.", "danger")
            return [], stats

        cursor = conn.cursor(dictionary=True)
        
        # MODIFIED QUERY: Added subqueries to calculate total_balance and total_paid from assessments table
        # Performance phase 1: applicant columns without the uploaded files (see _applicant_list_select).
        applicant_cols, _file_cols = _applicant_list_select(cursor)
        base_query = """
            SELECT """ + (applicant_cols or "a.*") + """, su.email as student_account_email, p.program_id, s.section_name,
            (SELECT SUM(balance) FROM assessments WHERE student_id = a.applicant_id) as total_balance,
            (SELECT SUM(amount_paid) FROM assessments WHERE student_id = a.applicant_id) as total_paid
            FROM applicants a 
            LEFT JOIN student_users su ON a.student_user_id = su.id 
            LEFT JOIN programs p ON TRIM(a.program_choice) = TRIM(p.title)
            LEFT JOIN sections s ON a.section_id = s.id
        """
        params = []
        where = []
        if school_year:
            where.append("a.academic_year = %s")
            params.append(school_year)
        # 2026-12-E (delete fix): archived students are hidden from the application lists
        from website.admin_tools.delete_student import archived_filter_sql
        if archived_filter_sql('a'):
            where.append(archived_filter_sql('a'))
        if where:
            base_query += " WHERE " + " AND ".join(where)
        
        base_query += " ORDER BY a.submitted_at DESC, a.applicant_id DESC"      # 2026-12-H: a fixed order for equal times
        
        cursor.execute(base_query, tuple(params))
        applications = cursor.fetchall()
        
        stats['total_applications'] = len(applications)
        approved_awaiting_schedule_count = 0
        scheduled_count = 0
        not_taken_count = 0

        for app in applications:
            # Decode bytes if necessary
            for key, value in app.items(): 
                if isinstance(value, bytes):
                    try: 
                        app[key] = value.decode('utf-8')
                    except UnicodeDecodeError: 
                        app[key] = "Decode Error"
            
            if app.get('average_family_income'):
                app['average_family_income'] = app['average_family_income'].replace('_', ' ')

            # --- FINANCIAL STATUS LOGIC ---
            balance = app.get('total_balance')
            paid = app.get('total_paid')

            if balance is None:
                # No assessments found
                app['financial_status'] = 'No Assessment'
                app['display_balance'] = 0.00
            elif float(balance) <= 0:
                app['financial_status'] = 'Fully Paid'
                app['display_balance'] = 0.00
            elif paid and float(paid) > 0:
                app['financial_status'] = 'Partial'
                app['display_balance'] = float(balance)
            else:
                app['financial_status'] = 'Unpaid'
                app['display_balance'] = float(balance)
            # -----------------------------
            
            # Stats calculation (unchanged)
            if app.get('exam_status') == 'Not Taken':
                not_taken_count += 1

            is_scheduled_and_attending = (
                (app.get('application_status') == 'Scheduled' or
                 (app.get('application_status') == 'Approved' and 
                  app.get('permit_exam_date') and 
                  app.get('permit_exam_time') and 
                  app.get('permit_testing_room')))
                and app.get('exam_status') != 'Not Taken'
            )

            if is_scheduled_and_attending:
                scheduled_count += 1
            elif app.get('application_status') == 'Approved':
                approved_awaiting_schedule_count += 1
            
            status_key = app.get('application_status','').lower().replace(' ', '_')
            if status_key in stats:
                 stats[status_key] += 1
        
        stats['approved'] = approved_awaiting_schedule_count
        stats['scheduled'] = scheduled_count
        stats['not_taken'] = not_taken_count

    except Exception as e:
        flash(f"Error loading application data: {e}", "danger")
        traceback.print_exc()
    finally:
        if cursor: cursor.close()
        if conn and conn.is_connected(): conn.close()

    return applications, stats

def _recalculate_subject_availability(cursor, student_user_id, program_id):
    """
    Recalculates and updates the availability status for all subjects in a program
    based on a student's failed prerequisites.
    NOTE: This function assumes the 'subjects' table has an 'availability_status' column.
    """
    if not all([cursor, student_user_id, program_id]):
        return

    try:
        # 1. Get all subjects the student has failed
        cursor.execute("SELECT subject_id FROM student_grades WHERE student_user_id = %s AND remarks = 'Failed'", (student_user_id,))
        failed_subject_ids = {row['subject_id'] for row in cursor.fetchall()}

        # 2. Get all subjects in the program's curriculum
        cursor.execute("SELECT id, prerequisite_subject_id FROM subjects WHERE program_id = %s", (program_id,))
        all_program_subjects = cursor.fetchall()

        subjects_to_update = []
        for subject in all_program_subjects:
            prereq_id = subject.get('prerequisite_subject_id')
            new_status = 'Available'
            if prereq_id and prereq_id in failed_subject_ids:
                new_status = 'Unavailable'
            
            # Prepare for bulk update
            subjects_to_update.append((new_status, subject['id']))
        
        # 3. Perform a bulk update on the subjects table
        # NOTE: This updates the table for ALL students viewing this curriculum, 
        # but the frontend logic will still show the correct state based on the calculated disabled_subjects_info.
        # A more advanced implementation would have a separate student_subject_availability table.
        # For now, this recalculation happens on each load.

    except Exception as e:
        print(f"Error recalculating subject availability: {e}")
        traceback.print_exc()
        # Don't proceed with a partial update
        return

def _get_student_status_and_failed_subjects(cursor, student_user_id):
    """
    Determines a student's academic status (Regular/Irregular) and returns a set of failed/incomplete subject IDs.
    """
    if not student_user_id or not cursor:
        return "N/A", set()
    
    # MODIFIED: Also check for 'Incomplete' remarks
    cursor.execute("""
        SELECT subject_id FROM student_grades 
        WHERE student_user_id = %s AND remarks IN ('Failed', 'Incomplete')
    """, (student_user_id,))
    
    failed_subjects_rows = cursor.fetchall()
    failed_subject_ids = {row['subject_id'] for row in failed_subjects_rows}
    
    status = "Irregular" if failed_subject_ids else "Regular"
    
    return status, failed_subject_ids


def _render_applications_page(template_name, active_page, applications, stats, programs, all_school_years, selected_school_year, page_title="All Applications", filter_status=None, filter_exam_status=None):
    """Helper to render application list pages with filtering."""
    filtered_apps = applications
    if filter_status:
        if filter_status == 'Approved':
            filtered_apps = [
                app for app in applications 
                if app.get('application_status') == 'Approved' and not (
                    app.get('permit_exam_date') and app.get('permit_exam_time') and app.get('permit_testing_room')
                )
            ]
        elif filter_status == 'Scheduled':
            filtered_apps = [
                app for app in applications 
                if (app.get('application_status') == 'Scheduled' or
                    (app.get('application_status') == 'Approved' and 
                     app.get('permit_exam_date') and 
                     app.get('permit_exam_time') and 
                     app.get('permit_testing_room')))
                and app.get('exam_status') != 'Not Taken'
            ]
        else:
            filtered_apps = [app for app in applications if app.get('application_status') == filter_status]
    elif filter_exam_status:
        filtered_apps = [app for app in applications if app.get('exam_status') == filter_exam_status]
            
    return render_template(template_name, applications=filtered_apps, stats=stats, active_page=active_page, page_title=page_title, programs=programs, all_school_years=all_school_years, selected_school_year=selected_school_year)

# (P1-11: removed an earlier, never-used duplicate of admin_print_grade_card(); the definition below is the one in effect)


@auth.route('/admin/grades/<int:student_user_id>/print-card')
def admin_print_grade_card(student_user_id):
    # Check permissions
    if session.get('user_role') not in ['admin', 'registrar']:   # OSA / Guidance: no grades
        return redirect(url_for('auth.admin'))
        
    student, transcript = _prepare_print_transcript(student_user_id)
    
    if not student:
        flash("Student not found.", "danger")
        return redirect(request.referrer)
        
    return render_template('printable_class_card.html', student=student, transcript=transcript)


@auth.route('/my-grades/print-card')
def student_print_grade_card():
    # Check login
    if 'student_id' not in session:
        return redirect(url_for('auth.student_login_page'))
        
    student_user_id = session['student_id']
    student, transcript = _prepare_print_transcript(student_user_id, for_student=True)
    
    if not student:
        flash("Record not found.", "danger")
        return redirect(url_for('views.application_status_page'))
        
    return render_template('printable_class_card.html', student=student, transcript=transcript)

# ----------------- ACCOUNTING ROUTES -----------------

@auth.route('/accounting/chart-of-accounts', methods=['GET'])
def chart_of_accounts():
    if session.get('user_role') != 'accounting': return redirect(url_for('auth.admin_login'))
    
    conn = get_db_connection()
    cursor = conn.cursor(dictionary=True)
    try:
        cursor.execute("SELECT * FROM chart_of_accounts ORDER BY account_code")
        accounts = cursor.fetchall()
    finally:
        cursor.close()
        conn.close()
        
    return render_template('chart_of_accounts.html', accounts=accounts)

@auth.route('/accounting/add-account', methods=['POST'])
def add_account():
    if session.get('user_role') != 'accounting': return redirect(url_for('auth.admin_login'))
    
    code = request.form.get('account_code')
    name = request.form.get('account_name')
    acct_type = request.form.get('type')
    
    conn = get_db_connection()
    cursor = conn.cursor()
    try:
        cursor.execute("INSERT INTO chart_of_accounts (account_code, account_name, type) VALUES (%s, %s, %s)", 
                       (code, name, acct_type))
        conn.commit()
        flash("Account added successfully.", "success")
    except Exception as e:
        flash(f"Error adding account: {e}", "danger")
    finally:
        cursor.close()
        conn.close()
    return redirect(url_for('auth.chart_of_accounts'))

@auth.route('/accounting/delete-account/<int:id>', methods=['POST'])
def delete_account(id):
    if session.get('user_role') != 'accounting': return redirect(url_for('auth.admin_login'))
    
    conn = get_db_connection()
    cursor = conn.cursor()
    try:
        cursor.execute("DELETE FROM chart_of_accounts WHERE id = %s", (id,))
        conn.commit()
        flash("Account deleted.", "success")
    except Exception as e:
        flash("Cannot delete this account. It might be in use.", "danger")
    finally:
        cursor.close()
        conn.close()
    return redirect(url_for('auth.chart_of_accounts'))

@auth.route('/accounting/journal', methods=['GET'])
def journal_entries():
    if session.get('user_role') != 'accounting': return redirect(url_for('auth.admin_login'))
    
    start_date = request.args.get('start_date')
    end_date = request.args.get('end_date')
    
    query = """
        SELECT je.id, je.entry_date, je.description, je.reference_number
        FROM journal_entries je
    """
    params = []
    
    if start_date and end_date:
        query += " WHERE je.entry_date BETWEEN %s AND %s"
        params.extend([start_date, end_date])
    
    query += " ORDER BY je.entry_date DESC, je.id DESC"
    
    conn = get_db_connection()
    cursor = conn.cursor(dictionary=True)
    entries = []
    try:
        cursor.execute(query, tuple(params))
        headers = cursor.fetchall()
        
        for head in headers:
            cursor.execute("""
                SELECT jl.*, ca.account_name, ca.account_code 
                FROM journal_lines jl
                JOIN chart_of_accounts ca ON jl.account_id = ca.id
                WHERE jl.journal_entry_id = %s
            """, (head['id'],))
            lines = cursor.fetchall()
            head['lines'] = lines
            entries.append(head)
    finally:
        cursor.close()
        conn.close()
        
    return render_template('journal_entries.html', entries=entries, start_date=start_date, end_date=end_date)

# --- NEW: Save Receipt Layout via AJAX ---
_LAYOUT_POS_RE = re.compile(r'^-?\d{1,3}(\.\d{1,4})?%$')
_LAYOUT_FONT_RE = re.compile(r'^\d{1,2}(\.\d{1,2})?px$')


@auth.route('/admin/save-receipt-layout', methods=['POST'])
def save_receipt_layout():
    if session.get('user_role') not in ['admin', 'accounting', 'cashier']:
        return jsonify({"success": False, "message": "Unauthorized"}), 401

    data = request.get_json(silent=True) or {}
    items = data.get('layout') or []
    known = {f[0] for f in _RECEIPT_FIELD_DEFAULTS}
    rows = []
    for item in items:
        fid = str(item.get('id') or '')
        top, left, size = str(item.get('top') or ''), str(item.get('left') or ''), str(item.get('fontSize') or '14px')
        if fid not in known or not _LAYOUT_POS_RE.match(top) or not _LAYOUT_POS_RE.match(left) or not _LAYOUT_FONT_RE.match(size):
            return jsonify({"success": False, "message": f"Invalid position for field '{fid}'."}), 400
        rows.append((fid, top, left, size))
    if not rows:
        return jsonify({"success": False, "message": "Nothing to save."}), 400
    conn = get_db_connection()
    cursor = conn.cursor()
    try:
        for fid, top, left, size in rows:
            # 2026-11 audit (2.5): UPSERT. The table starts empty, so the old UPDATE saved nothing.
            cursor.execute("""
                INSERT INTO receipt_layout_settings (field_id, top_pos, left_pos, font_size, is_visible)
                VALUES (%s, %s, %s, %s, 1)
                ON DUPLICATE KEY UPDATE top_pos = VALUES(top_pos), left_pos = VALUES(left_pos), font_size = VALUES(font_size)
            """, (fid, top, left, size))
        conn.commit()
        return jsonify({"success": True, "message": "Layout saved permanently!"})
    except Exception as e:
        conn.rollback()
        print(f"Save Error: {e}")
        return jsonify({"success": False, "message": "The layout could not be saved."}), 500
    finally:
        cursor.close()
        conn.close()


def _set_system_setting(cursor, key, value):
    cursor.execute("INSERT INTO system_settings (setting_key, setting_value) VALUES (%s, %s) "
                   "ON DUPLICATE KEY UPDATE setting_value = VALUES(setting_value)", (key, value))


def _get_system_setting(cursor, key, default=None):
    cursor.execute("SELECT setting_value FROM system_settings WHERE setting_key = %s", (key,))
    row = cursor.fetchone()
    if not row:
        return default
    return row['setting_value'] if isinstance(row, dict) else row[0]


_RECEIPT_IMAGE_KINDS = {'background': ('receipt_background_file', 'receipt_bg', 'Receipt template image'),
                        'logo': ('print_logo_file', 'print_logo', 'College logo')}


def _receipt_audit(action, details):
    try:
        from website.finance import service as _fin
        from website.curriculum.service import Actor
        from website import db as _db
        _fin._audit(action, Actor(session.get('user_name'), session.get('user_role')), details=details)
        _db.session.commit()
    except Exception as e:
        print(f"[WARN] receipt audit not written: {e}")


# --- Upload / replace a receipt template image or the college logo ---
@auth.route('/admin/upload-receipt-bg', methods=['POST'])
def upload_receipt_bg():
    """2026-11 audit (2.5). The old version only UPDATEd system_settings, and the
    'receipt_background_file' row did not exist, so every upload was silently lost."""
    if session.get('user_role') not in ['admin', 'accounting', 'cashier']:
        return redirect(url_for('auth.admin_login'))
    from website.branding import validate_image_upload
    kind = request.form.get('kind') or 'background'
    if kind not in _RECEIPT_IMAGE_KINDS:
        flash("Unknown image type.", "danger")
        return redirect(url_for('auth.receipt_layout_tool'))
    key, prefix, label = _RECEIPT_IMAGE_KINDS[kind]
    file = request.files.get('receipt_bg') or request.files.get('image')
    error, _ = validate_image_upload(file)
    if error:
        flash(error, "danger")
        return redirect(url_for('auth.receipt_layout_tool'))
    filename, error = save_image_to_uploads(file, prefix=prefix)
    if error:
        flash(error, "danger")
        return redirect(url_for('auth.receipt_layout_tool'))
    conn = get_db_connection()
    cursor = conn.cursor(dictionary=True)
    try:
        previous = _get_system_setting(cursor, key)
        _set_system_setting(cursor, key, filename)
        conn.commit()
    except Exception as e:
        conn.rollback()
        delete_image_from_uploads(filename)
        print(f"Error saving receipt image setting: {e}")
        flash("The image could not be saved.", "danger")
        return redirect(url_for('auth.receipt_layout_tool'))
    finally:
        cursor.close()
        conn.close()
    if previous and previous != filename and os.path.basename(previous).startswith(prefix + '_'):
        delete_image_from_uploads(os.path.basename(previous))
    _receipt_audit('receipt_image_upload', {'kind': kind, 'file': filename, 'replaced': previous})
    flash(f"{label} updated.", "success")
    return redirect(url_for('auth.receipt_layout_tool'))


@auth.route('/admin/receipt-image/remove', methods=['POST'])
def remove_receipt_image():
    if session.get('user_role') not in ['admin', 'accounting', 'cashier']:
        return redirect(url_for('auth.admin_login'))
    kind = request.form.get('kind') or 'background'
    if kind not in _RECEIPT_IMAGE_KINDS:
        flash("Unknown image type.", "danger")
        return redirect(url_for('auth.receipt_layout_tool'))
    key, prefix, label = _RECEIPT_IMAGE_KINDS[kind]
    conn = get_db_connection()
    cursor = conn.cursor(dictionary=True)
    try:
        previous = _get_system_setting(cursor, key)
        cursor.execute("DELETE FROM system_settings WHERE setting_key = %s", (key,))
        conn.commit()
    finally:
        cursor.close()
        conn.close()
    if previous and os.path.basename(previous).startswith(prefix + '_'):
        delete_image_from_uploads(os.path.basename(previous))
    _receipt_audit('receipt_image_remove', {'kind': kind, 'file': previous})
    flash(f"{label} removed." + (" The default college logo is used." if kind == 'logo' else ""), "success")
    return redirect(url_for('auth.receipt_layout_tool'))


@auth.route('/admin/receipt-print-settings', methods=['POST'])
def receipt_print_settings():
    if session.get('user_role') not in ['admin', 'accounting', 'cashier']:
        return redirect(url_for('auth.admin_login'))
    from website.branding import RECEIPT_PRINT_BG_KEY, RECEIPT_SHOW_HEADER_KEY
    print_bg = '1' if request.form.get('print_background') == '1' else '0'
    header = '1' if request.form.get('show_header') == '1' else '0'
    conn = get_db_connection()
    cursor = conn.cursor()
    try:
        _set_system_setting(cursor, RECEIPT_PRINT_BG_KEY, print_bg)
        _set_system_setting(cursor, RECEIPT_SHOW_HEADER_KEY, header)
        conn.commit()
    finally:
        cursor.close()
        conn.close()
    _receipt_audit('receipt_print_settings', {'print_background': print_bg, 'show_header': header})
    flash("Receipt print settings saved.", "success")
    return redirect(url_for('auth.receipt_layout_tool'))


def _receipt_settings(cursor):
    """Background file (or None), whether it prints, whether the college header prints."""
    from website.branding import RECEIPT_PRINT_BG_KEY, RECEIPT_SHOW_HEADER_KEY, upload_exists
    bg = _get_system_setting(cursor, 'receipt_background_file')
    if bg and not upload_exists(bg):
        bg = None
    return {'bg_file': os.path.basename(bg) if bg else None,
            'print_background': _get_system_setting(cursor, RECEIPT_PRINT_BG_KEY, '0') == '1',
            'show_header': _get_system_setting(cursor, RECEIPT_SHOW_HEADER_KEY, '1') != '0'}


# Receipt fields placed by the layout tool. Until a cashier saves a layout the
# table is empty, and the templates read layout.<field>.top_pos directly, so
# printing a receipt raised UndefinedError right after every payment (P1-13).
_RECEIPT_FIELD_DEFAULTS = [
    ('dragDate', '12%', '70%'), ('dragName', '24%', '15%'), ('dragDesc', '36%', '15%'),
    ('dragAmount', '36%', '70%'), ('dragTotal', '60%', '70%'), ('dragWords', '70%', '15%'),
    ('dragOfficer', '85%', '60%'), ('dragOR', '12%', '15%'),
]


def _receipt_layout(cursor):
    cursor.execute("SELECT * FROM receipt_layout_settings")
    saved = {item['field_id']: item for item in cursor.fetchall()}
    layout = {}
    for field_id, top, left in _RECEIPT_FIELD_DEFAULTS:
        layout[field_id] = saved.get(field_id) or {
            'field_id': field_id, 'top_pos': top, 'left_pos': left, 'font_size': '14px', 'is_visible': True}
    for field_id, item in saved.items():
        layout.setdefault(field_id, item)
    return layout


# --- MODIFIED: Print Receipt Route to fetch saved positions ---
@auth.route('/cashier/print-receipt/<int:payment_id>')
def print_receipt(payment_id):
    if session.get('user_role') not in ['cashier', 'accounting']:
        return redirect(url_for('auth.admin_login'))

    conn = get_db_connection()
    cursor = conn.cursor(dictionary=True)

    try:
        # 1. Fetch Payment Data (your existing query)
        cursor.execute("SELECT p.*, a.first_name, a.last_name, COALESCE(NULLIF(a.old_student_id, ''), a.control_number) AS student_number, "
                       "COALESCE(asm.description, p.remark) as fee_description FROM payments p JOIN applicants a ON p.student_id = a.applicant_id LEFT JOIN assessments asm ON p.assessment_id = asm.id WHERE p.id = %s", (payment_id,))
        payment = cursor.fetchone()

        if not payment:
            flash("Payment record not found.", "warning")
            return redirect(url_for('auth.cashier_dashboard'))
        # 2026-12: the same description as every other page ("Enrollment Down Payment -
        # 2026-2027 1st Semester" for a down payment, even after it moved onto the Tuition
        # Fee), with the short tuition note; printing is logged and never creates a payment.
        from website import db as _db
        from website.finance import service as _fin
        from website.curriculum.service import Actor as _Actor
        rd = _fin.receipt_data(payment_id)
        if rd:
            # 2026-12-C (CR-6): the short print label ('Enrollment DP \u2013 AY 2026-27 1st Sem') so the
            # nature-of-collection text stays inside its box; the full description stays on screen
            payment['fee_description'] = rd['print_label']
            payment['full_description'] = rd['description']
            payment['remark'] = None
        # 2026-12-E (CR-4): the PGPC_RECEIPT_WRITER (cath) format, unless switched off or ?layout=movable
        from website import feature_flags as _ff
        cath = rd is not None and _ff.enabled('cr4_receipt_cath_format') and request.args.get('layout') != 'movable'
        _fin.log_receipt_print(_Actor(session.get('user_name'), session.get('user_role')), payment_id,
                               'official receipt (cath)' if cath else 'preprinted form')
        _db.session.commit()
        if cath:
            from website.models import Applicant as _Applicant
            from website.finance import receipt_cath as _rc
            _app = _db.session.get(_Applicant, payment['student_id'])
            _garciano = _app is not None and _fin.residency_of(_app) == 'resident'
            _settings = _rc.load_settings()
            return _render_cath_receipt(_rc.values(rd, _garciano, _settings), _settings, test_print=False,
                                        back_url=url_for('auth.update_payment', student_id_db=payment['student_id']))

        # 2. Fetch Layout Settings (defaults for fields never positioned)
        layout = _receipt_layout(cursor)

        # 3. Template image and print options (2026-11 audit, 2.5)
        rs = _receipt_settings(cursor)

    finally:
        cursor.close()
        conn.close()

    return render_template('print_receipt_movable.html', payment=payment, layout=layout, bg_file=rs['bg_file'],
                           receipt_settings=rs)


def _render_cath_receipt(values, settings, test_print, back_url=None, calibration=False):
    """2026-12-E (CR-4): render finance/receipt_cath.html (geometry from website/finance/receipt_cath.py)."""
    from website.finance import receipt_cath as rc
    page_w, page_h = rc.page_css(settings)                          # 2026-12-H (CR-9)
    return render_template('finance/receipt_cath.html', v=values, fields=rc.layout(), test_print=test_print, calibration=calibration,
                           rulers=rc.rulers(settings['receipt_paper_width_mm'], settings['receipt_paper_height_mm']) if calibration else [],
                           page_w=page_w, page_h=page_h, grid_w=rc.GRID_WIDTH_PT, grid_h=rc.GRID_HEIGHT_PT,
                           margin_l=round(rc.MARGINS_IN['left'], 4), margin_t=round(rc.MARGINS_IN['top'], 4),
                           pad=rc.CELL_PAD_PT, offset_x=settings['receipt_offset_x_mm'], offset_y=settings['receipt_offset_y_mm'],
                           back_url=back_url, settings_url=url_for('auth.receipt_cath_settings'))


@auth.route('/cashier/print-receipt/calibration')
def print_receipt_calibration():
    """2026-12-H (CR-9): paper outline, 100 mm rulers and a box around every field, to measure with a real ruler. No payment."""
    if session.get('user_role') not in ['cashier', 'accounting', 'admin']:
        return redirect(url_for('auth.admin_login'))
    from website import feature_flags as ff
    from website.finance import receipt_cath as rc
    if not ff.enabled('h9_receipt_paper'):
        return redirect(url_for('auth.print_receipt_test'))
    settings = rc.load_settings()
    return _render_cath_receipt(rc.sample_values(settings), settings, test_print=True, calibration=True,
                                back_url=url_for('auth.receipt_cath_settings'))


@auth.route('/cashier/print-receipt/test')
def print_receipt_test():
    """2026-12-E (CR-4): test print with the workbook's sample data (no payment involved)."""
    if session.get('user_role') not in ['cashier', 'accounting', 'admin']:
        return redirect(url_for('auth.admin_login'))
    from website.finance import receipt_cath as rc
    settings = rc.load_settings()
    return _render_cath_receipt(rc.sample_values(settings), settings, test_print=True,
                                back_url=url_for('auth.receipt_cath_settings'))


_RECEIPT_CATH_ADMIN_KEYS = ('receipt_place', 'receipt_officer_name', 'receipt_treasurer_name', 'receipt_treasurer_title')
_RECEIPT_CATH_STAFF_KEYS = ('receipt_date_format', 'receipt_offset_x_mm', 'receipt_offset_y_mm',
                            'receipt_paper_width_mm', 'receipt_paper_height_mm')


@auth.route('/cashier/receipt-settings', methods=['GET', 'POST'])
def receipt_cath_settings():
    """2026-12-E (CR-4): place, officer and treasurer name/title (admin), date format and the
    printer calibration offset in mm (admin, accounting, cashier)."""
    role = session.get('user_role')
    if role not in ['cashier', 'accounting', 'admin']:
        return redirect(url_for('auth.admin_login'))
    from website import feature_flags as ff
    from website import db as _db
    from website.finance import receipt_cath as rc
    if request.method == 'POST':
        changes, errors = {}, []
        for key in _RECEIPT_CATH_STAFF_KEYS + (_RECEIPT_CATH_ADMIN_KEYS if role == 'admin' else ()):
            if key not in request.form:
                continue
            raw = (request.form.get(key) or '').strip()
            if key == 'receipt_date_format' and raw not in ff.RECEIPT_DATE_FORMATS:
                errors.append('Choose a date format from the list.')
                continue
            if key.startswith('receipt_offset_'):
                try:
                    num = float(raw or 0)
                except ValueError:
                    errors.append('The offset must be a number of millimetres.')
                    continue
                if not -20 <= num <= 20:
                    errors.append('The offset must be between -20 and 20 mm.')
                    continue
                raw = ('%.1f' % num)
            if key in rc.PAPER_LIMITS_MM:                             # 2026-12-H (CR-9)
                if not ff.enabled('h9_receipt_paper'):
                    continue
                low, high = rc.PAPER_LIMITS_MM[key]
                try:
                    num = float(raw)
                except ValueError:
                    num = 0
                if not low <= num <= high:
                    errors.append('The paper %s must be between %d and %d mm.' % ('width' if 'width' in key else 'height', low, high))
                    continue
                raw = '%g' % round(num, 1)
            if key in _RECEIPT_CATH_ADMIN_KEYS:
                raw = raw.upper()[:80]
                if not raw:
                    errors.append('The place, officer, treasurer name and title cannot be empty.')
                    continue
            if raw != ff.setting(key):
                changes[key] = {'before': ff.setting(key), 'after': raw}
                ff.save(key, raw)
        if errors:
            _db.session.rollback()
            flash(' '.join(errors), 'danger')
        else:
            _db.session.commit()
            if changes:
                _receipt_audit('receipt_cath_settings', changes)
            flash('Receipt settings saved.' if changes else 'Nothing changed.', 'success')
        return redirect(url_for('auth.receipt_cath_settings'))
    return render_template('finance/receipt_cath_settings.html', settings=rc.load_settings(),
                           date_formats=ff.RECEIPT_DATE_FORMATS, can_edit_names=(role == 'admin'),
                           enabled=ff.enabled('cr4_receipt_cath_format'), page_w=rc.page_css(rc.load_settings())[0],
                           page_h=rc.page_css(rc.load_settings())[1], paper_on=ff.enabled('h9_receipt_paper'), limits=rc.PAPER_LIMITS_MM,
                           warnings=rc.settings_warnings(rc.load_settings()) if ff.enabled('h9_receipt_paper') else [])


@auth.route('/cashier/receipt-layout-tool', methods=['GET'])
def receipt_layout_tool():
    if session.get('user_role') not in ['cashier', 'accounting', 'admin']:
        return redirect(url_for('auth.admin_login'))
    
    conn = get_db_connection()
    cursor = conn.cursor(dictionary=True)
    
    try:
        # 1. Fetch Layout Settings (Positions and Font Sizes; defaults if unsaved)
        layout = _receipt_layout(cursor)
        
        # 2. Template image and print options (2026-11 audit, 2.5)
        rs = _receipt_settings(cursor)
        bg_file = rs['bg_file']

        # 3. Optional: Fetch payment data if a test ID is provided in URL
        payment_id = request.args.get('payment_id')
        payment_data = None
        if payment_id:
            cursor.execute("""
                SELECT p.*, a.first_name, a.last_name, asm.description as fee_description
                FROM payments p
                JOIN applicants a ON p.student_id = a.applicant_id
                LEFT JOIN assessments asm ON p.assessment_id = asm.id
                WHERE p.id = %s
            """, (payment_id,))
            payment_data = cursor.fetchone()

        return render_template('receipt_layout_tool.html', 
                               layout=layout, 
                               bg_file=bg_file, 
                               receipt_settings=rs,
                               payment=payment_data)

    except Exception as e:
        print(f"Error loading designer: {e}")
        flash("Could not load layout settings. Ensure the database table exists.", "danger")
        return redirect(url_for('auth.cashier_dashboard'))
    finally:
        cursor.close()
        conn.close()
# ----------------- STUDENT DISCOUNT ROUTES -----------------

# --- IN auth.py ---

@auth.route('/student/discount/search', methods=['GET'])
def search_students_for_discount():
    """2026-12: type-ahead for the Add Student form on /student/discount.

    Matches an ENROLLED student by first/last name, "Last, First" or by student ID
    (old student number / control number / applicant id) so staff no longer have to
    remember the number."""
    if session.get('user_role') not in ['cashier', 'accounting']:
        return jsonify({'students': []}), 403
    q = (request.args.get('q') or '').strip()
    if len(q) < 2:
        return jsonify({'students': []})
    like = '%' + q + '%'
    conn = get_db_connection()
    cursor = conn.cursor(dictionary=True)
    try:
        cursor.execute("""
            SELECT applicant_id AS id, old_student_id, control_number, first_name, last_name,
                   program_choice AS course, enrollment_year_level AS year_level, organization
            FROM applicants
            WHERE application_status = 'Enrolled'
              AND (first_name LIKE %s OR last_name LIKE %s
                   OR CONCAT(first_name, ' ', last_name) LIKE %s
                   OR CONCAT(last_name, ' ', first_name) LIKE %s
                   OR CONCAT(last_name, ', ', first_name) LIKE %s
                   OR old_student_id LIKE %s OR control_number LIKE %s
                   OR CAST(applicant_id AS CHAR) = %s)
            ORDER BY last_name, first_name
            LIMIT 15
        """, (like, like, like, like, like, like, like, q))
        rows = cursor.fetchall()
    except Exception as e:
        print(f"Error searching students for discount: {e}")
        rows = []
    finally:
        cursor.close()
        conn.close()
    return jsonify({'students': [{
        'id': r['id'],
        'student_id': r['old_student_id'] or r['control_number'] or str(r['id']),
        'name': f"{r['last_name']}, {r['first_name']}",
        'course': r['course'] or '',
        'year_level': r['year_level'] or '',
        'organization': r['organization'] or '',
    } for r in rows]})


@auth.route('/student/discount', methods=['GET', 'POST'])
def student_discount():
    if session.get('user_role') not in ['cashier', 'accounting']:
        return redirect(url_for('auth.admin_login'))

    base_template = 'accounting_base.html' 
    conn = get_db_connection()
    cursor = conn.cursor(dictionary=True)

    try:
        # --- HANDLE POST ACTIONS ---
        if request.method == 'POST':
            action = request.form.get('action')
            
            if action == 'add_org':
                name = request.form.get('name')
                amount = request.form.get('amount')
                try:
                    discount_value = _whole_peso(amount)
                    cursor.execute("INSERT INTO organization_discounts (name, discount_amount) VALUES (%s, %s)", (name, discount_value))
                    conn.commit()
                    flash(f"Discount rule for '{name}' added.", "success")
                except ValueError as err:
                    flash(f"Invalid discount amount: {err}", "danger")
                except mysql.connector.Error as err:
                    flash(f"Error: {err}", "danger")

            elif action == 'delete_org':
                org_id = request.form.get('org_id')
                cursor.execute("DELETE FROM organization_discounts WHERE id = %s", (org_id,))
                conn.commit()
                flash("Discount rule deleted.", "success")

            # --- NEW: Manually Add Student to Org ---
            elif action == 'add_student_to_org':
                applicant_id = request.form.get('applicant_id', type=int)
                student_identifier = (request.form.get('student_identifier') or '').strip()  # ID or Name
                org_name = (request.form.get('org_name') or '').strip()

                cursor.execute("SELECT id FROM organization_discounts WHERE name = %s", (org_name,))
                if not org_name or cursor.fetchone() is None:
                    flash("Choose an organization to assign the student to.", "warning")
                    return redirect(url_for('auth.student_discount'))

                def enrolled_matches(where, params):
                    cursor.execute("SELECT applicant_id, first_name, last_name FROM applicants "
                                   "WHERE application_status = 'Enrolled' AND (" + where + ") "
                                   "ORDER BY last_name, first_name LIMIT 6", params)
                    return cursor.fetchall()

                if applicant_id:
                    # a student picked from the name search
                    matches = enrolled_matches("applicant_id = %s", (applicant_id,))
                elif student_identifier:
                    matches = enrolled_matches("old_student_id = %s OR control_number = %s "
                                               "OR CAST(applicant_id AS CHAR) = %s",
                                               (student_identifier, student_identifier, student_identifier))
                    if not matches:
                        # 2026-12: staff can search by name instead of remembering the student number
                        like = '%' + student_identifier + '%'
                        matches = enrolled_matches("first_name LIKE %s OR last_name LIKE %s "
                                                   "OR CONCAT(first_name, ' ', last_name) LIKE %s "
                                                   "OR CONCAT(last_name, ' ', first_name) LIKE %s "
                                                   "OR CONCAT(last_name, ', ', first_name) LIKE %s",
                                                   (like, like, like, like, like))
                else:
                    matches = []

                if len(matches) == 1:
                    student = matches[0]
                    # Update their organization field
                    cursor.execute("UPDATE applicants SET organization = %s WHERE applicant_id = %s", (org_name, student['applicant_id']))
                    conn.commit()
                    flash(f"Added {student['first_name']} {student['last_name']} to {org_name}.", "success")
                elif matches:
                    names = ', '.join(f"{m['first_name']} {m['last_name']}" for m in matches[:3])
                    flash(f"Several enrolled students match '{student_identifier}': {names}. "
                          "Pick the exact student from the search results.", "warning")
                else:
                    done = f"'{student_identifier}'" if student_identifier else 'that search'
                    flash(f"No enrolled student found for {done}.", "danger")
            
            return redirect(url_for('auth.student_discount'))

        # --- HANDLE GET (View Data) ---
        
        # 1. Get Discount Rules
        cursor.execute("SELECT * FROM organization_discounts ORDER BY name")
        organizations = cursor.fetchall()
        org_rules = {org['name']: org['discount_amount'] for org in organizations}
        org_ids = {org['name']: org['id'] for org in organizations}

        # 2. Get Students with Organizations
        # Filters
        course_filter = request.args.get('course')
        year_filter = request.args.get('year_level')

        query = """
            SELECT applicant_id as id, old_student_id, first_name, last_name, program_choice as course, 
                   enrollment_year_level as year_level, organization
            FROM applicants 
            WHERE application_status = 'Enrolled' 
            AND organization IS NOT NULL 
            AND organization != ''
        """
        params = []
        
        if course_filter:
            query += " AND program_choice = %s"
            params.append(course_filter)
        if year_filter:
            query += " AND enrollment_year_level = %s"
            params.append(year_filter)
            
        cursor.execute(query, tuple(params))
        students_raw = cursor.fetchall()

        # 3. Get Applied Status
        cursor.execute("SELECT student_id FROM student_discounts_applied")
        applied_set = {row['student_id'] for row in cursor.fetchall()}

        # 4. Merge Data
        student_list = []
        for s in students_raw:
            org_name = s['organization']
            discount = org_rules.get(org_name, 0)
            is_applied = s['id'] in applied_set
            
            # Format display ID
            s['display_id'] = s['old_student_id'] or s['id']

            student_list.append({
                'student': s,
                'discount_amount': discount,
                'is_applied': is_applied,
                'org_id': org_ids.get(org_name)
            })

    except Exception as e:
        print(f"Error in student discount: {e}")
        flash("An error occurred loading the page.", "danger")
        organizations = []
        student_list = []
    finally:
        cursor.close()
        conn.close()

    return render_template('student_discount.html', 
                           organizations=organizations, 
                           students=student_list,
                           course=request.args.get('course'),
                           year_level=request.args.get('year_level'),
                           base_template=base_template)

@auth.route('/student/discount/apply/<int:student_id>', methods=['POST'])
def apply_org_discount(student_id):
    if session.get('user_role') not in ['cashier', 'accounting']:
        return redirect(url_for('auth.admin_login'))

    from website import db as _db
    from website.models import Applicant, OrganizationDiscount, StudentDiscountApplied
    from website.finance import service as finance
    from website.curriculum.service import Actor
    actor = Actor(session.get('user_name'), session.get('user_role'))

    try:
        student = _db.session.get(Applicant, student_id)
        if student is None or not (student.organization or '').strip():
            flash("Student does not belong to an organization.", "warning")
            return redirect(url_for('auth.student_discount'))

        rule = OrganizationDiscount.query.filter_by(name=student.organization).first()
        if rule is None:
            flash(f"No discount rule found for {student.organization}.", "warning")
            return redirect(url_for('auth.student_discount'))

        if StudentDiscountApplied.query.filter_by(student_id=student_id, org_discount_id=rule.id).first():
            flash("Discount already applied to this student.", "warning")
            return redirect(url_for('auth.student_discount'))

        # 2026-12: a term's other assessment fees are part of the Tuition - the discount is
        # applied to the whole term account and capped at what it still owes. Anything beyond
        # the balance is NOT recorded (no unapplied excess / negative balance).
        _, applied = finance.apply_organization_discount(actor, student_id, rule.id,
                                                         rule.discount_amount, rule.name)
        _db.session.commit()
        message = f"Discount of {finance.peso(applied)} applied successfully."
        unused = Decimal(str(rule.discount_amount)) - Decimal(str(applied))
        if unused > 0:
            message += (f" The organization's {finance.peso(rule.discount_amount)} discount exceeded the "
                        f"balance by {finance.peso(unused)}; only the balance was credited.")
        flash(message, "success")
    except finance.FinanceError as e:
        _db.session.rollback()
        flash(' '.join(e.messages), "warning")
    except Exception as e:
        _db.session.rollback()
        print(f"Error applying discount: {e}")
        flash("Error applying discount.", "danger")

    return redirect(url_for('auth.student_discount'))

# ----------------- RETURN VOUCHER ROUTES -----------------

# --- IN auth.py ---

@auth.route('/return-voucher', methods=['GET'])
def return_voucher():
    # 1. Permissions
    if session.get('user_role') not in ['cashier', 'accounting']:
        return redirect(url_for('auth.admin_login'))

    conn = get_db_connection()
    cursor = conn.cursor(dictionary=True)

    try:
        # 2. Get Filters
        school_year = request.args.get('school_year')
        semester = request.args.get('semester')
        course = request.args.get('course')
        year_level = request.args.get('year_level')
        section = request.args.get('section')
        status_filter = request.args.get('status')
        search_query = request.args.get('query', '')

        # 3. Handle Defaults (Crucial for the "Update Term" logic)
        # If the user hasn't selected a specific term, default to the Active Term.
        # This ensures the UI always shows the status for *some* specific term.
        active_term = _get_active_term()
        if not school_year and active_term:
            school_year = active_term['year_name']
        if not semester and active_term:
            semester = active_term['semester']

        # 4. Fetch Students (Garciano only)
        # We query students regardless of term history, but filter by current enrollment data
        query = """
            SELECT a.applicant_id as id, a.old_student_id as student_id, a.first_name, a.last_name,
                   a.program_choice as course, a.enrollment_year_level as year_level,
                   s.section_name as section
            FROM applicants a
            LEFT JOIN sections s ON a.section_id = s.id
            WHERE a.application_status = 'Enrolled'
        """
        # 2026-12-D (F9): the single Garciano rule (PSGC address, else the typed city)
        from website.garciano import garciano_sql
        query += " AND " + garciano_sql('a')
        params = []

        if course:
            query += " AND a.program_choice = %s"
            params.append(course)
        if year_level:
            query += " AND a.enrollment_year_level = %s"
            params.append(year_level)
        if section:
            query += " AND s.section_name = %s"
            params.append(section)
        if search_query:
            query += " AND (a.last_name LIKE %s OR a.first_name LIKE %s OR a.old_student_id LIKE %s)"
            search_term = f"%{search_query}%"
            params.extend([search_term, search_term, search_term])
        
        query += " ORDER BY a.last_name ASC"

        cursor.execute(query, tuple(params))
        all_students = cursor.fetchall()

        # 5. Fetch Returned IDs for the SPECIFIC Selected Term
        # This is the logic that resets the button when you change the term.
        # It only grabs IDs that have been marked returned for the filtered School Year & Semester.
        cursor.execute("""
            SELECT student_id 
            FROM voucher_returns 
            WHERE school_year = %s AND semester = %s
        """, (school_year, semester))
        
        returned_rows = cursor.fetchall()
        returned_ids = {row['student_id'] for row in returned_rows}

        # 6. Process Final List & Counts
        final_list = []
        returned_count = 0
        not_returned_count = 0

        for stud in all_students:
            is_returned = stud['id'] in returned_ids
            
            if is_returned: returned_count += 1
            else: not_returned_count += 1

            # Apply Status Filter (Returned vs Not Returned view)
            if status_filter == 'returned' and not is_returned: continue
            if status_filter == 'not_returned' and is_returned: continue
            
            final_list.append(stud)

        # 2026-12-C (CR-3): the voucher amount is computed by the system = the term's tuition not
        # yet covered by credits (units x rate breakdown shown read-only); nobody types it.
        from website.finance import service as _fin
        from website.models import AcademicTerm as _Term
        term_obj = _Term.query.filter_by(year_name=school_year, semester=semester).first() if school_year and semester else None
        quotes = _fin.voucher_quotes_bulk([s['id'] for s in final_list], term_obj) if term_obj else {}

        # Voucher NUMBER assigned by OSA (verified here against the printed voucher), and the
        # look-up "which student was this number assigned to?" for the selected term.
        from website.finance import voucher_numbers as _vn
        vn_ready = _vn.ready()
        voucher_numbers = _vn.for_term_bulk([s['id'] for s in final_list], school_year, semester)
        lookup_number = _vn.normalize(request.args.get('voucher_no'))
        lookup = None
        if lookup_number and vn_ready:
            rec = _vn.find_by_number(lookup_number, school_year, semester)
            if rec:
                cursor.execute("SELECT applicant_id AS id, old_student_id AS student_id, first_name, last_name, "
                               "program_choice AS course, enrollment_year_level AS year_level FROM applicants "
                               "WHERE applicant_id = %s", (rec['student_id'],))
                lookup = {'record': rec, 'student': cursor.fetchone()}
            else:
                lookup = {'record': None, 'student': None}

        # Fetch all school years for dropdown
        all_sy = _get_all_school_years()

        return render_template('return_voucher.html', quotes=quotes, term_obj=term_obj,
                               voucher_numbers=voucher_numbers, vn_ready=vn_ready,
                               lookup_number=lookup_number, lookup=lookup,
                               submission_token=_fin.new_submission_token(), 
                               students=final_list,
                               returned_ids=returned_ids,
                               returned_count=returned_count,
                               not_returned_count=not_returned_count,
                               all_school_years=all_sy,
                               # Pass back filters so they stick in the form
                               school_year=school_year, semester=semester,
                               course=course, year_level=year_level,
                               section=section, status_filter=status_filter,
                               search_query=search_query,
                               base_template='accounting_base.html')

    except Exception as e:
        print(f"Error in return_voucher view: {e}")
        traceback.print_exc()
        flash("An error occurred loading the page.", "danger")
        return redirect(url_for('auth.cashier_dashboard'))
    finally:
        if cursor: cursor.close()
        if conn: conn.close()

@auth.route('/submit-voucher/<int:student_id_db>', methods=['POST'])
def submit_voucher(student_id_db):
    """2026-12-C (CR-3): the voucher covers the FULL tuition of the term. The amount is computed by
    the finance service (tuition minus credits already on it) and applied to the Tuition Fee only;
    a typed amount is ignored. One voucher per student and term; double submits are absorbed by
    the form token."""
    if session.get('user_role') not in ['cashier', 'accounting']:
        return redirect(url_for('auth.admin_login'))
    from website import db as _db
    from website.finance import service as _fin
    from website.models import AcademicTerm as _Term
    from website.curriculum.service import Actor as _Actor
    school_year = request.form.get('school_year')
    semester = request.form.get('semester')
    if not school_year or not semester:
        active = _get_active_term()
        if active:
            school_year = school_year or active['year_name']
            semester = semester or active['semester']
    back = request.referrer or url_for('auth.return_voucher')
    term = _Term.query.filter_by(year_name=school_year, semester=semester).first() if school_year and semester else None
    if term is None:
        flash("Please select a specific School Year and Semester.", "warning")
        return redirect(back)
    try:
        pid, amount, dup = _fin.apply_voucher(_Actor(session.get('user_name'), session.get('user_role')),
                                              student_id_db, term.id, request.form.get('submission_token'))
        _db.session.commit()
        if dup:
            flash("This voucher was already submitted.", "info")
        else:
            flash("Voucher returned for %s %s: %s credited to the Tuition Fee (full tuition). "
                  "The balance left is the other assessment fees." % (term.year_name, term.semester, _fin.peso(amount)),
                  "success")
    except _fin.FinanceError as e:
        _db.session.rollback()
        flash(' '.join(e.messages), "warning")
    except Exception as e:
        _db.session.rollback()
        traceback.print_exc()
        flash("The voucher could not be recorded and nothing was changed.", "danger")
    return redirect(back)


def _voucher_number_back(default_endpoint):
    """Back to the page the form was posted from (same host only)."""
    from urllib.parse import urlparse
    ref = request.referrer or ''
    return redirect(ref if ref and urlparse(ref).netloc == request.host else url_for(default_endpoint))


@auth.route('/osa/voucher-number/<int:applicant_id>', methods=['POST'])
def osa_assign_voucher_number(applicant_id):
    """OSA assigns / edits the number of a Garciano student's printed voucher for the ACTIVE term.
    OSA handles the number only (no amounts). Audited in finance_audit_log."""
    if session.get('user_role') != 'osa':
        flash("Only the Office of Student Affairs (OSA) can assign voucher numbers.", "danger")
        return redirect(url_for('auth.admin_login'))
    from website import db as _db
    from website.finance import voucher_numbers as _vn
    from website.finance.service import FinanceError as _FinErr
    from website.curriculum.service import Actor as _Actor
    back = _voucher_number_back('auth.admin_enrolled_applications')
    active = _get_active_term()
    if not active:
        flash("There is no active school year and semester; the voucher number was not saved.", "warning")
        return back
    try:
        outcome = _vn.assign(_Actor(session.get('user_name'), session.get('user_role')), applicant_id,
                             active['year_name'], active['semester'], request.form.get('voucher_number'))
        _db.session.commit()
        if outcome == 'unchanged':
            flash("The voucher number is unchanged.", "info")
        elif outcome == 'changed':
            flash("Voucher number changed to %s for %s %s. Accounting must verify the new number."
                  % (_vn.normalize(request.form.get('voucher_number')), active['year_name'], active['semester']), "success")
        else:
            flash("Voucher number %s assigned for %s %s." % (_vn.normalize(request.form.get('voucher_number')),
                                                          active['year_name'], active['semester']), "success")
    except _FinErr as e:
        _db.session.rollback()
        flash(' '.join(e.messages), "warning")
    except Exception:
        _db.session.rollback()
        traceback.print_exc()
        flash("The voucher number could not be saved and nothing was changed.", "danger")
    return back


@auth.route('/voucher-number/verify/<int:applicant_id>', methods=['POST'])
def verify_voucher_number(applicant_id):
    """Accounting / cashier type the number from the printed voucher; it must match OSA's number
    for that student and term. A match is marked verified (who + when); a mismatch changes nothing."""
    if session.get('user_role') not in ['cashier', 'accounting']:
        flash("Only Accounting or the cashier can verify voucher numbers.", "danger")
        return redirect(url_for('auth.admin_login'))
    from website import db as _db
    from website.finance import voucher_numbers as _vn
    from website.finance.service import FinanceError as _FinErr
    from website.curriculum.service import Actor as _Actor
    back = _voucher_number_back('auth.return_voucher')
    school_year = request.form.get('school_year')
    semester = request.form.get('semester')
    if not school_year or not semester:
        active = _get_active_term()
        if active:
            school_year = school_year or active['year_name']
            semester = semester or active['semester']
    typed = _vn.normalize(request.form.get('voucher_number'))
    try:
        outcome, rec = _vn.verify(_Actor(session.get('user_name'), session.get('user_role')), applicant_id,
                                  school_year, semester, typed)
        _db.session.commit()      # the verification, or the audit row of a mismatch
        if outcome == 'verified':
            flash("Voucher number %s matches the number assigned by OSA. Verified for %s %s."
                  % (typed, school_year, semester), "success")
        elif outcome == 'already_verified':
            flash("Voucher number %s matches; it was already verified by %s." % (typed, rec.get('verified_by') or 'Accounting'),
                  "info")
        elif outcome == 'not_assigned':
            flash("OSA has not assigned a voucher number to this student for %s %s. Nothing was verified."
                  % (school_year, semester), "danger")
        else:
            flash("Voucher number %s does NOT match the number OSA assigned to this student for %s %s. "
                  "Nothing was verified." % (typed, school_year, semester), "danger")
    except _FinErr as e:
        _db.session.rollback()
        flash(' '.join(e.messages), "warning")
    except Exception:
        _db.session.rollback()
        traceback.print_exc()
        flash("The voucher number could not be verified and nothing was changed.", "danger")
    return back

@auth.route('/clear-filters')
def clear_filters():
    # Redirect to the referring page without query parameters
    referer = request.referrer
    if referer:
        return redirect(referer.split('?')[0])
    return redirect(url_for('auth.cashier_dashboard'))

# ----------------- CASHIER DASHBOARD -----------------
@auth.route('/cashier/dashboard')
def cashier_dashboard():
    # 1. Allow both roles
    if session.get('user_role') not in ['cashier', 'accounting']:
        return redirect(url_for('auth.admin_login'))

    # 2. Determine correct base template
    base_template = 'accounting_base.html'

    conn = None
    cursor = None
    stats = {
        'monthly_collections': 0,
        'today_collections': 0,
        'total_students': 0,
        'padre_garcia_students': 0
    }
    recent_activities = []
    
    try:
        conn = get_db_connection()
        cursor = conn.cursor(dictionary=True)
        
        # 2026-11 audit (2.2): collections count only valid money received (no reversal
        # contra entries, no reversed payments, no discount/voucher credits), so a revised
        # payment is counted once at its corrected amount and the total can never go negative.
        from website.finance import service as _fin
        _today = _today_ph()
        _t = _fin.collection_totals(_today, _today)
        _m = _fin.collection_totals(_today.replace(day=1), _today)
        stats['today_collections'] = _t['total']
        stats['monthly_collections'] = _m['total']
        stats['today_verified'] = _t['verified']
        stats['monthly_verified'] = _m['verified']
        stats['today_reversed'] = _t['reversed_count']

        cursor.execute("SELECT COUNT(*) as count FROM applicants WHERE application_status = 'Enrolled'")
        total_stud_res = cursor.fetchone()
        stats['total_students'] = total_stud_res['count'] if total_stud_res else 0

        from website.garciano import garciano_sql
        cursor.execute("SELECT COUNT(*) as count FROM applicants a WHERE a.application_status = 'Enrolled' AND " + garciano_sql('a'))
        local_res = cursor.fetchone()
        stats['padre_garcia_students'] = local_res['count'] if local_res else 0

        cursor.execute("""
            SELECT p.*, a.first_name, a.last_name 
            FROM payments p
            JOIN applicants a ON p.student_id = a.applicant_id
            ORDER BY p.payment_date DESC, p.id DESC LIMIT 5
        """)
        raw_activities = cursor.fetchall()
        
        for act in raw_activities:
            recent_activities.append({
                'student': {'first_name': act['first_name'], 'last_name': act['last_name']},
                'amount_paid': act['amount_paid'],
                'remark': act['remark'] or 'Payment',
                'payment_date': act['payment_date']
            })

    except Exception as e:
        print(f"Error loading cashier dashboard: {e}")
        traceback.print_exc()
    finally:
        if cursor: cursor.close()
        if conn: conn.close()

    # 3. Pass base_template to render
    return render_template('cashier_dashboard.html', 
                           stats=stats, 
                           recent_activities=recent_activities, 
                           current_year=datetime.datetime.now().year,
                           base_template=base_template)

# ----------------- CASHIER SUPPORTING ROUTES -----------------
@auth.route('/cashier/student-records', methods=['GET'])
def student_records():
    # 1. Security Check
    if session.get('user_role') not in ['cashier', 'accounting']: 
        return redirect(url_for('auth.admin_login'))
    
    base_template = 'accounting_base.html'
    
    # 2. Fetch Filter Options for the UI
    all_school_years = _get_all_school_years()
    programs = _get_program_list()
    sections = _get_all_sections()
    
    conn = get_db_connection()
    cursor = conn.cursor(dictionary=True)
    
    # 3. Fetch Students who are/were in the enrollment process
    # This includes current students, dropouts, and those awaiting re-enrollment
    sql = """
        SELECT a.applicant_id as id, a.old_student_id as student_id, a.student_user_id,
               a.first_name, a.last_name,
               a.program_choice as course, a.enrollment_year_level as year_level,
               a.enrollment_semester as semester, a.academic_year, a.application_status,
               s.section_name as section, {garciano} AS is_garciano
        FROM applicants a
        LEFT JOIN sections s ON a.section_id = s.id
        WHERE a.application_status IN ('Enrolled', 'Dropped', 'Not Enrolled', 'Eligible for Enrollment', 'Enrolling')
        ORDER BY a.last_name ASC
    """
    # 2026-12-D (F12): Garciano flag from the single rule (website/garciano.py)
    from website.garciano import garciano_sql
    sql = sql.replace('{garciano}', garciano_sql('a'))
    
    cursor.execute(sql)
    students = cursor.fetchall()
    
    # 4. Calculate Financial Balances for each student
    # 2026-12: an enrolling student has no official assessment yet, so the down payment that
    # Accounting set on the Assessments page is what they owe. Show what is still to pay of it
    # (paid ones read as ₱0.00) instead of a misleading ₱0.00 "Paid".
    from website.finance import service as finance
    active_term = _get_active_term()
    for stud in students:
        cursor.execute("SELECT SUM(balance) as total_bal FROM assessments WHERE student_id = %s", (stud['id'],))
        bal_res = cursor.fetchone()
        stud['total_balance'] = float(bal_res['total_bal']) if bal_res['total_bal'] else 0.0
        stud['down_payment'] = None
        if stud['application_status'] == 'Enrolling' and stud.get('student_user_id') and active_term:
            try:
                dp = finance.down_payment_balance(stud['student_user_id'], stud['id'], active_term['id'])
            except Exception as e:
                print(f"Down payment balance unavailable for applicant {stud['id']}: {e}")
                dp = None
            if dp is not None:
                stud['down_payment'] = dp
                still = float(dp['still_to_pay'])
                # the down payment is an advance toward the term's fees, not an extra charge
                if still > stud['total_balance']:
                    stud['total_balance'] = still
        
        # Determine human-readable payment status
        if stud['total_balance'] == 0: 
            stud['payment_status'] = 'Paid'
        elif stud['total_balance'] > 0: 
            stud['payment_status'] = 'Partial'
        else: 
            stud['payment_status'] = 'Overpaid'

    cursor.close()
    conn.close()
    
    from website.finance.student_assistants import sa_ids_active_term
    return render_template('student_records.html', 
                           students=students, sa_ids=sa_ids_active_term(),
                           all_school_years=all_school_years,
                           programs=programs,
                           sections=sections,
                           base_template=base_template)

@auth.route('/cashier/export-student-records')
def export_student_records():
    import pandas as pd  # perf phase 2: loaded only when this export/import runs
    # 1. Security Check
    if session.get('user_role') not in ['cashier', 'accounting']:
        return redirect(url_for('auth.admin_login'))

    # 2. Retrieve Filter Parameters from the URL
    query_search = request.args.get('query', '').lower()
    program_filter = request.args.get('program')
    status_filter = request.args.get('status') # Admission Status (Enrolled, Dropped, etc.)

    conn = get_db_connection()
    cursor = conn.cursor(dictionary=True)

    try:
        # 3. Base SQL Query
        # We select relevant student info and use a subquery to get the Total Balance
        sql = """
            SELECT a.applicant_id as id, 
                   a.old_student_id as student_id, 
                   a.student_user_id,
                   a.first_name, 
                   a.last_name,
                   a.program_choice as course, 
                   a.enrollment_year_level as year_level,
                   s.section_name as section,
                   a.application_status,
                   (SELECT SUM(balance) FROM assessments WHERE student_id = a.applicant_id) as total_balance,
                   {garciano} AS is_garciano
            FROM applicants a
            LEFT JOIN sections s ON a.section_id = s.id
            WHERE a.application_status IN ('Enrolled', 'Dropped', 'Not Enrolled', 'Eligible for Enrollment', 'Enrolling')
        """
        
        # 2026-12-D (F12): the Garciano flag and filter (single rule, website/garciano.py)
        from website.garciano import garciano_sql
        sql = sql.replace('{garciano}', garciano_sql('a'))
        residency_filter = request.args.get('residency') or ''
        cursor.execute(sql)
        all_students = cursor.fetchall()

        # 2026-12: the same down payment figure the Student Records page shows
        from website.finance import service as finance
        active_term = _get_active_term()

        # 4. Filter Data in Python (to handle complex string matching and calculated statuses)
        filtered_data = []

        for stud in all_students:
            # Handle Null balance
            balance = float(stud['total_balance']) if stud['total_balance'] else 0.0
            if stud['application_status'] == 'Enrolling' and stud.get('student_user_id') and active_term:
                try:
                    dp = finance.down_payment_balance(stud['student_user_id'], stud['id'], active_term['id'])
                except Exception as e:
                    print(f"Down payment balance unavailable for applicant {stud['id']}: {e}")
                    dp = None
                if dp is not None and float(dp['still_to_pay']) > balance:
                    balance = float(dp['still_to_pay'])
            
            # Determine Payment Status string for the Excel file
            payment_status = 'Unpaid'
            if balance == 0:
                payment_status = 'Paid'
            elif balance > 0:
                payment_status = 'Partial'
            else:
                payment_status = 'Overpaid'

            # --- Apply Filters ---
            # A. Search Filter
            if query_search:
                search_pool = f"{stud['last_name']} {stud['first_name']} {stud['student_id']}".lower()
                if query_search not in search_pool:
                    continue
            
            # B. Program Filter
            if program_filter and stud['course'] != program_filter:
                continue
            
            # C. Admission Status Filter
            if status_filter and stud['application_status'] != status_filter:
                continue

            # D. Residency (Garciano / Non-Garciano)
            if residency_filter == 'garciano' and not stud.get('is_garciano'):
                continue
            if residency_filter == 'non_garciano' and stud.get('is_garciano'):
                continue

            # 5. Map Data to Excel Columns
            filtered_data.append({
                'Student ID': stud['student_id'] or 'N/A',
                'Last Name': stud['last_name'].upper(),
                'First Name': stud['first_name'].upper(),
                'Program': stud['course'],
                'Year Level': stud['year_level'],
                'Section': stud['section'] or 'Unassigned',
                'Admission Status': stud['application_status'],
                'Residency': 'Garciano' if stud.get('is_garciano') else 'Non-Garciano',
                'Total Balance': balance,
                'Payment Status': payment_status
            })

        # 6. Check if data exists
        if not filtered_data:
            flash("No records found matching the current filters to export.", "warning")
            return redirect(url_for('auth.student_records'))

        # 7. Generate Excel using Pandas
        df = pd.DataFrame(filtered_data)
        output = io.BytesIO()
        
        with pd.ExcelWriter(output, engine='openpyxl') as writer:
            df.to_excel(writer, index=False, sheet_name='Student Financial Records')
            
            # Auto-adjust column widths for better readability
            worksheet = writer.sheets['Student Financial Records']
            for column_cells in worksheet.columns:
                length = max(len(str(cell.value)) for cell in column_cells)
                worksheet.column_dimensions[column_cells[0].column_letter].width = length + 2
        
        output.seek(0)
        filename = f"Student_Records_Export_{datetime.date.today()}.xlsx"

        return send_file(output, 
                         as_attachment=True, 
                         download_name=filename, 
                         mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")

    except Exception as e:
        print(f"Export Error: {e}")
        flash("An error occurred while generating the Excel file.", "danger")
        return redirect(url_for('auth.student_records'))
    finally:
        cursor.close()
        conn.close()

@auth.route('/my-payment-history')
def student_view_payment_history():
    if 'student_id' not in session:
        flash("Please log in to view payment history.", "warning")
        return redirect(url_for('auth.student_login_page'))

    student_user_id = session['student_id']
    conn = None
    cursor = None
    
    try:
        conn = get_db_connection()
        cursor = conn.cursor(dictionary=True)
        
        # 1. FIX: Select ALL columns (*) so the template has access to names, photos, etc.
        cursor.execute("SELECT * FROM applicants WHERE student_user_id = %s ORDER BY submitted_at DESC LIMIT 1", (student_user_id,))
        student = cursor.fetchone()
        
        if not student:
            flash("No student record found.", "danger")
            return redirect(url_for('views.application_status_page'))
            
        applicant_id = student['applicant_id']

        # Fetch Payments with Assessment Description
        cursor.execute("""
            SELECT p.*, a.description as assessment_description
            FROM payments p
            LEFT JOIN assessments a ON p.assessment_id = a.id
            WHERE p.student_id = %s
            ORDER BY p.payment_date DESC, p.id DESC
        """, (applicant_id,))
        payments = cursor.fetchall()
        
        total_paid = sum(p['amount_paid'] for p in payments)
        
        # 2. FIX: Pass 'application=student' to the template
        return render_template('student_payment_history.html', 
                               payments=payments, 
                               total_paid=total_paid,
                               application=student,  
                               student_logged_in=True)

    except Exception as e:
        print(f"Error fetching payment history: {e}")
        # traceback.print_exc() # Uncomment for more details in terminal
        flash("An error occurred.", "danger")
        return redirect(url_for('views.view_student_statement'))
    finally:
        if cursor: cursor.close()
        if conn: conn.close()


@auth.route('/cashier/payment/<int:student_id_db>', methods=['GET', 'POST'])
def update_payment(student_id_db):
    # 1. Security Check
    if session.get('user_role') not in ['cashier', 'accounting']:
        return redirect(url_for('auth.admin_login'))

    from website import db as _db
    from website.finance import service as finance
    from website.curriculum.service import Actor
    actor = Actor(session.get('user_name'), session.get('user_role'))
    base_template = 'accounting_base.html'

    # --- HANDLE POST (Record Payment) ---
    # Phase 4: Decimal amounts, balance recomputed from the payment rows, a
    # one-time form token (no double recording), required unique O.R. number.
    if request.method == 'POST':
        receipt_number = (request.form.get('receipt_number') or '').strip()
        if not receipt_number:
            flash("Official Receipt No. is required.", "warning")
            return redirect(url_for('auth.update_payment', student_id_db=student_id_db))
        try:
            if request.form.get('assessment_id') == 'down':
                # enrollment down payment: before the fees exist; applied to the Tuition Fee later
                _term = _get_active_term()
                payment_id, duplicate = finance.record_down_payment(
                    actor, student_id_db, _term['id'] if _term else None, request.form.get('amount'),
                    request.form.get('payment_date'), request.form.get('payment_method'), request.form.get('remark'),
                    receipt_number, request.form.get('submission_token'))
            else:
                payment_id, duplicate = finance.record_payment(
                    actor, student_id_db, request.form.get('assessment_id', type=int), request.form.get('amount'),
                    request.form.get('payment_date'), request.form.get('payment_method'), request.form.get('remark'),
                    receipt_number, request.form.get('submission_token'))
            _db.session.commit()
        except finance.FinanceError as e:
            _db.session.rollback()
            flash(' '.join(e.messages), "warning")
            return redirect(url_for('auth.update_payment', student_id_db=student_id_db))
        except Exception as e:
            _db.session.rollback()
            print(f"Error recording payment: {e}")
            traceback.print_exc()
            flash("An error occurred while recording the payment. Nothing was saved.", "danger")
            return redirect(url_for('auth.update_payment', student_id_db=student_id_db))
        if duplicate:
            flash("This payment form was already submitted; the payment was recorded only once.", "info")
            return redirect(url_for('auth.update_payment', student_id_db=student_id_db))

        conn = get_db_connection()
        cursor = conn.cursor(dictionary=True)
        try:
            cursor.execute("SELECT setting_value FROM system_settings WHERE setting_key = 'issuance_of_receipt'")
            setting_row = cursor.fetchone()
        finally:
            cursor.close()
            conn.close()
        should_print = not (setting_row and setting_row['setting_value'] == 'false')
        if should_print:
            flash("Payment recorded successfully! Preparing receipt...", "success")
            return redirect(url_for('auth.print_receipt', payment_id=payment_id))
        flash("Payment recorded successfully. (Receipt printing is disabled)", "success")
        return redirect(url_for('auth.update_payment', student_id_db=student_id_db))

    # --- HANDLE GET (View Page) ---
    conn = get_db_connection()
    cursor = conn.cursor(dictionary=True)
    student, assessments, payment_history = None, [], []
    try:
        cursor.execute("""
            SELECT a.applicant_id, a.student_user_id, a.old_student_id, a.control_number, a.application_status,
                   a.first_name, a.last_name, a.program_choice as course, a.permanent_address_city_municipality,
                   a.enrollment_year_level as year_level, s.section_name as section, a.email_address as email
            FROM applicants a
            LEFT JOIN sections s ON a.section_id = s.id
            WHERE a.applicant_id = %s
        """, (student_id_db,))
        student = cursor.fetchone()
        if student:
            student['display_id'] = student['old_student_id'] or student['control_number'] or 'N/A'
            # Show the same Garciano rule the tuition and voucher use (website/garciano.py)
            from website.garciano import is_garciano
            student['is_garciano'] = is_garciano(student)
        cursor.execute("SELECT * FROM assessments WHERE student_id = %s ORDER BY created_at DESC", (student_id_db,))
        assessments = cursor.fetchall()
    except Exception as e:
        print(f"Error in update_payment: {e}")
        traceback.print_exc()
        flash("An error occurred loading the payment page.", "danger")
    finally:
        if cursor: cursor.close()
        if conn: conn.close()

    term_summary = None
    assessment_accounts = []
    if student:
        payment_history = list(reversed(finance.payment_rows([student_id_db])))
        active = _get_active_term()
        if active and student.get('student_user_id'):
            term_summary = finance.summary(student['student_user_id'], active['id'])
            finance.attach_down_payment(term_summary, student['student_user_id'], active['id'])
            term_summary['term_label'] = f"{active['year_name']} {active['semester']}"
            term_summary['requirement'] = finance.enrollment_requirement(student['student_user_id'], active['id'], term_summary)
            from website.checkin.service import is_checked_in as _checked_in
            # 2026-11 audit (2.1): offer the down payment only while none is recorded for the term
            term_summary['existing_down_payment'] = finance.valid_down_payment(student['student_user_id'], active['id'])
            term_summary['checked_in'] = _checked_in(student['student_user_id'], active['id'])
            term_summary['down_payment_allowed'] = (not term_summary['checked_in']
                                                    and term_summary['existing_down_payment'] is None)
            # Round 3: the down payment may not exceed the Tuition Fee (also enforced on save)
            term_summary['down_payment_max'] = None
            if term_summary['down_payment_allowed'] and term_summary.get('term') is not None:
                term_summary['down_payment_max'], _ = finance.tuition_ceiling(
                    student['student_user_id'], student['applicant_id'], term_summary['term'])
        # 2026-12: before enrollment the enrolling term's charges take no separate payment
        # (only the single down payment); show which term each charge belongs to.
        locked_ids, _ = finance.pre_enrollment_locked_ids(student_id_db)
        labels = finance.charge_term_labels([a['id'] for a in assessments])
        # 2026-12: a term's other assessment fees are part of the Tuition - ONE payable item
        # per term (the Tuition Fee charge, with the whole term's balance)
        payables = finance.payable_items([a['id'] for a in assessments])
        for a in assessments:
            a['locked_pre_enrollment'] = a['id'] in locked_ids
            a['term_label'] = labels.get(a['id'])
            a['pay'] = payables.get(a['id'])
        # 2026-12: the Unpaid Assessments list shows ONE account per term - the Tuition Fee
        # (with the other assessment fees included), never the fees as separate debts.
        assessment_accounts = [a for a in finance.payable_accounts([a['id'] for a in assessments])
                               if a['balance'] > 0]

    return render_template('update_payment.html',
                           student=student,
                           assessments=assessments,
                           assessment_accounts=assessment_accounts,
                           payment_history=payment_history,
                           term_summary=term_summary,
                           submission_token=finance.new_submission_token(),
                           user_role=session.get('user_role'),
                           user_name=session.get('user_name'),
                           today_date=_today_input(),     # CR-5: Manila date, not the server's
                           base_template=base_template)


@auth.route('/cashier/payment/<int:student_id_db>/undo', methods=['POST'])
def undo_last_payment(student_id_db):
    """Phase 4: "Undo" no longer deletes the payment. It REVERSES the latest
    payment (a contra entry is added and both rows are kept), with a reason."""
    if session.get('user_role') not in ['cashier', 'accounting']:
        return redirect(url_for('auth.admin_login'))
    from website import db as _db
    from website.finance import service as finance
    from website.curriculum.service import Actor
    actor = Actor(session.get('user_name'), session.get('user_role'))
    try:
        payment_id = request.form.get('payment_id', type=int) or finance.last_reversible_payment(student_id_db)
        if not payment_id:
            flash("No payment to reverse for this student.", "warning")
            return redirect(url_for('auth.update_payment', student_id_db=student_id_db))
        p = finance._payment(payment_id, lock=False)
        if p['student_id'] != student_id_db:
            flash("That payment does not belong to this student.", "danger")
            return redirect(url_for('auth.update_payment', student_id_db=student_id_db))
        finance.reverse_payment(actor, payment_id, request.form.get('reason'))
        _db.session.commit()
        flash(f"Payment #{payment_id} of {finance.peso(p['amount_paid'])} was reversed. Both entries are kept in the history.", "success")
    except finance.FinanceError as e:
        _db.session.rollback()
        flash(' '.join(e.messages), "warning")
    except Exception as e:
        _db.session.rollback()
        print(f"Error reversing payment: {e}")
        traceback.print_exc()
        flash("Error reversing payment. Nothing was changed.", "danger")
    return redirect(url_for('auth.update_payment', student_id_db=student_id_db))

@auth.route('/cashier/payment/<int:student_id_db>/revise/<int:payment_id>', methods=['POST'])
def revise_payment(student_id_db, payment_id):
    """2026-11 audit (2.2): correct a payment amount. The original payment is kept and
    reversed; the corrected amount is a new payment; the revision is recorded with the
    previous amount, revised amount, reason, user and time (finance.revise_payment)."""
    if session.get('user_role') not in ['cashier', 'accounting']:
        return redirect(url_for('auth.admin_login'))
    from website import db as _db
    from website.finance import service as finance
    from website.curriculum.service import Actor
    actor = Actor(session.get('user_name'), session.get('user_role'))
    try:
        p = finance._payment(payment_id, lock=False)
        if p['student_id'] != student_id_db:
            flash("That payment does not belong to this student.", "danger")
            return redirect(url_for('auth.update_payment', student_id_db=student_id_db))
        token = request.form.get('submission_token')
        prior = _db.session.get(finance.PaymentSubmission, token) if token else None
        if prior is not None:
            flash("This revision was already submitted; it was processed only once.", "info")
            return redirect(url_for('auth.update_payment', student_id_db=student_id_db))
        # 2026-12-F: the corrected cash payment gets its own O.R. number (was dropped: saved without one)
        new_id = finance.revise_payment(actor, payment_id, request.form.get('amount'), request.form.get('reason'), token,
                                        receipt_number=request.form.get('receipt_number'))
        _db.session.commit()
        flash(f"Payment #{payment_id} revised from {finance.peso(p['amount_paid'])} to "
              f"{finance.peso(request.form.get('amount'))} (new payment #{new_id}). The original is kept in the history.", "success")
    except finance.FinanceError as e:
        _db.session.rollback()
        flash(' '.join(e.messages), "warning")
    except Exception as e:
        _db.session.rollback()
        print(f"Error revising payment: {e}")
        traceback.print_exc()
        flash("Error revising the payment. Nothing was changed.", "danger")
    return redirect(url_for('auth.update_payment', student_id_db=student_id_db))

# --- IN auth.py ---

@auth.route('/cashier/student-history/<int:student_id>')
def cashier_view_history(student_id):
    if session.get('user_role') not in ['cashier', 'accounting']:
        return redirect(url_for('auth.admin_login'))

    conn = get_db_connection()
    cursor = conn.cursor(dictionary=True)
    
    try:
        # 1. Fetch Student Basic Info
        cursor.execute("""
            SELECT applicant_id, old_student_id, control_number, first_name, last_name,
                   program_choice as course, enrollment_year_level as year_level,
                   permanent_address_city_municipality
            FROM applicants
            WHERE applicant_id = %s
        """, (student_id,))
        student = cursor.fetchone()
        
        if student:
            student['display_id'] = student['old_student_id'] or student['control_number'] or 'N/A'
            from website.garciano import is_garciano
            student['is_garciano'] = is_garciano(student)

        # 2. Fetch Detailed Payment History
        # We join assessments to get the description
        # We calculate total paid as well
        cursor.execute("""
            SELECT p.*, a.description as assessment_description, 
                   # Generate a receipt number string if not exists (using ID)
                   CONCAT('BTG-', LPAD(p.id, 6, '0')) as receipt_number
            FROM payments p
            LEFT JOIN assessments a ON p.assessment_id = a.id
            WHERE p.student_id = %s
            ORDER BY p.payment_date DESC, p.id DESC
        """, (student_id,))
        history = cursor.fetchall()

        total_paid = sum(row['amount_paid'] for row in history)

    except Exception as e:
        print(f"Error fetching history: {e}")
        student = None
        history = []
        total_paid = 0
    finally:
        cursor.close()
        conn.close()

    return render_template('view_payment_history.html', 
                           student=student, 
                           history=history, 
                           total_paid=total_paid,
                           base_template='accounting_base.html')

@auth.route('/cashier/batch-assessment', methods=['GET', 'POST'])
def create_batch_assessment():
    """Accounting's fee rules (batch_assessments_log).

    2026-12: managed by website.finance.service (validated Decimal amounts, academic year,
    duplicate prevention, deactivation instead of deletion, audit trail). Only ACCOUNTING
    may change fees; the cashier can view them. A new rule is added to the official
    assessment of students already enrolled for the active term whose registration form it
    matches (linked to that term); everyone else gets it when they are enrolled."""
    from website import db as _db
    from website.finance import service as finance
    from website.curriculum.service import Actor
    if session.get('user_role') not in ['cashier', 'accounting']:
        return redirect(url_for('auth.admin_login'))
    base_template = 'accounting_base.html'

    if request.method == 'POST':
        try:
            rule_id, applied = finance.create_fee_rule(Actor(session.get('user_name'), session.get('user_role')), request.form)
            _db.session.commit()
            flash(f"Fee rule #{rule_id} created. Added to the official assessment of {applied} enrolled student(s) of the "
                  f"active term; other students get it when they are enrolled.", "success")
        except finance.FinanceError as e:
            _db.session.rollback()
            flash(' '.join(e.messages), "danger")
        except Exception as e:
            _db.session.rollback()
            traceback.print_exc()
            flash("The fee rule could not be saved; nothing was changed.", "danger")
        return redirect(url_for('auth.create_batch_assessment'))

    from sqlalchemy import text as _text
    from website.models import Program
    rows = _db.session.execute(_text("SELECT * FROM batch_assessments_log ORDER BY COALESCE(is_active, 1) DESC, created_at DESC"))
    history = [dict(r) for r in rows.mappings()]
    active_term = _get_active_term()
    years = [r[0] for r in _db.session.execute(_text("SELECT DISTINCT year_name FROM academic_terms ORDER BY year_name DESC"))]
    # For the small note under Add New Assessment: if the chosen fee + target already exists,
    # point Accounting at its Edit button (the duplicate rule itself is still refused below).
    active_rules = [{'id': h['id'], 'description': h.get('description') or '', 'amount': str(h.get('amount') or 0),
                     'target_year': h.get('target_year') or 'All', 'semester': h.get('semester') or 'All',
                     'course': h.get('course') or 'All', 'year_level': h.get('year_level') or 'All',
                     'scope': h.get('scope') or 'All'}
                    for h in history if (h.get('is_active') is None or h.get('is_active'))]
    return render_template('create_batch_assessment.html',
                           history=history,
                           fee_descriptions=finance.fee_descriptions(),
                           fee_description_options=finance.fee_description_options(),
                           all_fee_descriptions=finance.fee_descriptions(include_hidden=True),
                           down_payment_rules=finance.down_payment_rules(),
                           programs=Program.query.order_by(Program.title).all(),
                           active_rules=active_rules,
                           active_semester=active_term['semester'] if active_term else '',
                           active_year=active_term['year_name'] if active_term else '',
                           academic_years=years,
                           can_manage_fees=session.get('user_role') in finance.FEE_ROLES,
                           base_template=base_template)


@auth.route('/cashier/batch-assessment/edit/<int:batch_id>', methods=['POST'])
def edit_batch_assessment(batch_id):
    from website import db as _db
    from website.finance import service as finance
    from website.curriculum.service import Actor
    if session.get('user_role') not in ['cashier', 'accounting']:
        return redirect(url_for('auth.admin_login'))
    try:
        out = finance.update_fee_rule(Actor(session.get('user_name'), session.get('user_role')), batch_id, request.form,
                                      request.form.get('adjustment_reason'))
        _db.session.commit()
        msg = f"Fee rule updated. {out['provisional_updated']} charge(s) not yet assessed were updated"
        if out['assessed_adjusted']:
            msg += f"; {out['assessed_adjusted']} charge(s) in official assessments were adjusted (audited)"
        if out['assessed_unchanged']:
            msg += (f"; {out['assessed_unchanged']} charge(s) in official assessments were NOT changed - give an "
                    f"adjustment reason to change them")
        flash(msg + '.', "success")
    except finance.FinanceError as e:
        _db.session.rollback()
        flash(' '.join(e.messages), "danger")
    except Exception:
        _db.session.rollback()
        traceback.print_exc()
        flash("The fee rule could not be updated; nothing was changed.", "danger")
    return redirect(url_for('auth.create_batch_assessment'))


@auth.route('/cashier/batch-assessment/delete/<int:batch_id>', methods=['POST'])
def delete_batch_assessment(batch_id):
    """Delete a fee rule for good, or deactivate/reactivate it. Charges already made are never
    deleted; a rule already used on a charge can only be deactivated."""
    from website import db as _db
    from website.finance import service as finance
    from website.curriculum.service import Actor
    if session.get('user_role') not in ['cashier', 'accounting']:
        return redirect(url_for('auth.admin_login'))
    actor = Actor(session.get('user_name'), session.get('user_role'))
    action = request.form.get('action')
    try:
        if action == 'delete':
            rule = finance.delete_fee_rule(actor, batch_id)
            _db.session.commit()
            flash('Fee rule "%s" was deleted.' % rule['description'], "success")
        else:
            active = action == 'activate'
            finance.set_fee_rule_active(actor, batch_id, active, request.form.get('reason'))
            _db.session.commit()
            flash("Fee rule reactivated." if active else
                  "Fee rule deactivated. It is no longer applied to new assessments; existing charges are kept.", "success")
    except finance.FinanceError as e:
        _db.session.rollback()
        flash(' '.join(e.messages), "danger")
    return redirect(url_for('auth.create_batch_assessment'))

@auth.route('/cashier/batch-assessment/down-payment', methods=['POST'])
def create_down_payment_rule():
    """2026-12: Accounting sets a minimum enrollment down payment (separate card on the
    Assessments page). It is required only for students who are still enrolling."""
    from website import db as _db
    from website.finance import service as finance
    from website.curriculum.service import Actor
    if session.get('user_role') not in ['cashier', 'accounting']:
        return redirect(url_for('auth.admin_login'))
    try:
        row = finance.save_down_payment_rule(Actor(session.get('user_name'), session.get('user_role')), request.form)
        _db.session.commit()
        flash(f"Down payment rule #{row.id} saved: {finance.peso(row.amount)} for {row.course if row.course != 'All' else 'all courses'}"
              f"{', ' + row.year_level if row.year_level != 'All' else ''}.", "success")
    except finance.FinanceError as e:
        _db.session.rollback()
        flash(' '.join(e.messages), "danger")
    except Exception:
        _db.session.rollback()
        traceback.print_exc()
        flash("The down payment rule could not be saved; nothing was changed.", "danger")
    return redirect(url_for('auth.create_batch_assessment'))


@auth.route('/cashier/batch-assessment/down-payment/<int:rule_id>/amount', methods=['POST'])
def update_down_payment_rule_amount(rule_id):
    """2026-12: change the minimum of an existing down payment rule (audited)."""
    from website import db as _db
    from website.finance import service as finance
    from website.curriculum.service import Actor
    if session.get('user_role') not in ['cashier', 'accounting']:
        return redirect(url_for('auth.admin_login'))
    try:
        row = finance.update_down_payment_rule_amount(Actor(session.get('user_name'), session.get('user_role')),
                                                      rule_id, request.form.get('amount'))
        _db.session.commit()
        flash(f"Minimum down payment of rule #{row.id} is now {finance.peso(row.amount)}.", "success")
    except finance.FinanceError as e:
        _db.session.rollback()
        flash(' '.join(e.messages), "danger")
    return redirect(url_for('auth.create_batch_assessment'))


@auth.route('/cashier/batch-assessment/down-payment/<int:rule_id>/<action>', methods=['POST'])
def toggle_down_payment_rule(rule_id, action):
    """Deactivate/activate a down payment rule; deactivated rules are kept for history."""
    from website import db as _db
    from website.finance import service as finance
    from website.curriculum.service import Actor
    if session.get('user_role') not in ['cashier', 'accounting']:
        return redirect(url_for('auth.admin_login'))
    active = action == 'activate'
    try:
        finance.set_down_payment_rule_active(Actor(session.get('user_name'), session.get('user_role')), rule_id, active)
        _db.session.commit()
        flash("Down payment rule reactivated." if active else
              "Down payment rule deactivated. Existing enrollments are not changed.", "success")
    except finance.FinanceError as e:
        _db.session.rollback()
        flash(' '.join(e.messages), "danger")
    return redirect(url_for('auth.create_batch_assessment'))


@auth.route('/cashier/generate-report', methods=['GET'])
def generate_report():
    # 1. Check Permissions
    if session.get('user_role') not in ['cashier', 'accounting']:
        return redirect(url_for('auth.admin_login'))
    
    # 2. Determine Base Template
    base_template = 'accounting_base.html'

    # 3. Get Filter Parameters
    filter_type = request.args.get('filter_type')
    start_date_str = request.args.get('start_date')
    end_date_str = request.args.get('end_date')
    
    course = request.args.get('course')
    year_level = request.args.get('year_level')
    section = request.args.get('section')

    conn = get_db_connection()
    cursor = conn.cursor(dictionary=True)

    # 4. Determine Date Range based on Filter Type
    start_date = None
    end_date = None
    active_filter_display = "Custom Range"
    today = _today_ph()

    if filter_type == 'daily':
        start_date = today
        end_date = today
        active_filter_display = f"Daily Sales ({today.strftime('%b %d, %Y')})"
    elif filter_type == 'weekly':
        end_date = today
        start_date = today - timedelta(days=7)
        active_filter_display = "Last 7 Days"
    elif filter_type == 'monthly':
        # First day of current month
        start_date = today.replace(day=1)
        # Last day of current month
        last_day = calendar.monthrange(today.year, today.month)[1]
        end_date = today.replace(day=last_day)
        active_filter_display = f"Current Month ({today.strftime('%B %Y')})"
    else:
        # Custom Range from inputs
        if start_date_str:
            start_date = datetime.datetime.strptime(start_date_str, '%Y-%m-%d').date()
        if end_date_str:
            end_date = datetime.datetime.strptime(end_date_str, '%Y-%m-%d').date()

    # 5. Build Query
    query = """
        SELECT p.payment_date, p.amount_paid, p.remark, p.payment_method,
               a.first_name, a.last_name, a.program_choice as course, 
               a.enrollment_year_level as year_level, a.enrollment_semester as semester,
               s.section_name as section
        FROM payments p
        JOIN applicants a ON p.student_id = a.applicant_id
        LEFT JOIN sections s ON a.section_id = s.id
        WHERE 1=1
    """
    params = []

    if start_date:
        query += " AND DATE(p.payment_date) >= %s"
        params.append(start_date)
    if end_date:
        query += " AND DATE(p.payment_date) <= %s"
        params.append(end_date)
        
    if course and course != 'All Courses':
        query += " AND a.program_choice = %s"
        params.append(course)
    if year_level and year_level != 'All Years':
        query += " AND a.enrollment_year_level = %s"
        params.append(year_level)
    if section and section != 'All Sections':
        query += " AND s.section_name = %s"
        params.append(section)

    # 2026-11 audit (2.2): only valid collections (see finance.VALID_COLLECTION_WHERE)
    from website.finance.service import VALID_COLLECTION_WHERE as _VALID
    query += " AND " + _VALID
    query += " ORDER BY p.payment_date DESC, p.id DESC"

    try:
        cursor.execute(query, tuple(params))
        reports = cursor.fetchall()
        
        # Re-structure for template consistency (putting student data inside a 'student' dict)
        formatted_reports = []
        total_amount = Decimal('0.00')
        
        for r in reports:
            total_amount += Decimal(str(r['amount_paid']))
            formatted_reports.append({
                'payment_date': r['payment_date'],
                'amount_paid': r['amount_paid'],
                'remark': r['remark'],
                'student': {
                    'first_name': r['first_name'],
                    'last_name': r['last_name'],
                    'course': r['course'],
                    'year_level': r['year_level'],
                    'semester': r['semester'],
                    'section': r['section'] or 'N/A'
                }
            })

    except Exception as e:
        print(f"Error generating report: {e}")
        formatted_reports = []
        total_amount = Decimal('0.00')
    finally:
        cursor.close()
        conn.close()

    # 6. Render
    return render_template('generate_report.html', 
                           reports=formatted_reports, 
                           total="{:,.2f}".format(total_amount), 
                           report_date=datetime.date.today().strftime('%B %d, %Y'),
                           active_filter_display=active_filter_display,
                           # Pass back filters to keep form populated
                           filter=filter_type,
                           start_date=start_date,
                           end_date=end_date,
                           course=course,
                           base_template=base_template)

# --- IN auth.py ---

@auth.route('/cashier/activity-history', methods=['GET'])
def activity_history():
    # 1. Permissions
    if session.get('user_role') not in ['cashier', 'accounting']:
        return redirect(url_for('auth.admin_login'))
    
    base_template = 'accounting_base.html'

    # 2. Get Filters & View Mode
    school_year = request.args.get('school_year')
    semester = request.args.get('semester')
    course = request.args.get('course')
    year_level = request.args.get('year_level')
    section = request.args.get('section')
    remark = request.args.get('remark')
    start_date = request.args.get('start_date')
    end_date = request.args.get('end_date')
    
    # Check if "View All" is requested
    view_all = request.args.get('view_all') == 'true'

    conn = get_db_connection()
    cursor = conn.cursor(dictionary=True)

    # 3. Build Query
    query = """
        SELECT p.*, 
               a.first_name, a.last_name, a.program_choice as course, 
               a.enrollment_year_level as year_level, a.enrollment_semester as semester,
               a.academic_year,
               s.section_name as section
        FROM payments p
        JOIN applicants a ON p.student_id = a.applicant_id
        LEFT JOIN sections s ON a.section_id = s.id
        WHERE 1=1
    """
    params = []

    if school_year:
        query += " AND a.academic_year = %s"
        params.append(school_year)
    if semester:
        query += " AND a.enrollment_semester = %s"
        params.append(semester)
    if course and course != 'All Courses':
        query += " AND a.program_choice = %s"
        params.append(course)
    if year_level and year_level != 'All Years':
        query += " AND a.enrollment_year_level = %s"
        params.append(year_level)
    if section and section != 'All Sections':
        query += " AND s.section_name = %s"
        params.append(section)
    if remark:
        query += " AND p.remark = %s"
        params.append(remark)
    if start_date:
        query += " AND DATE(p.payment_date) >= %s"
        params.append(start_date)
    if end_date:
        query += " AND DATE(p.payment_date) <= %s"
        params.append(end_date)

    query += " ORDER BY p.payment_date DESC, p.id DESC"
    
    # 4. Apply LIMIT if not viewing all
    if not view_all:
        query += " LIMIT 100"

    try:
        cursor.execute(query, tuple(params))
        raw_history = cursor.fetchall()
        
        history = []
        for row in raw_history:
            history.append({
                'payment_date': row['payment_date'],
                'amount_paid': row['amount_paid'],
                'type': row['payment_method'],
                'remark': row['remark'],
                'cashier_username': row['cashier_username'],
                'student': {
                    'first_name': row['first_name'],
                    'last_name': row['last_name'],
                    'course': row['course'],
                    'section': row['section'] or 'N/A',
                    'semester': row['semester']
                }
            })
            
        # Check if there are more records than displayed (simple check)
        cursor.execute("SELECT COUNT(*) as count FROM payments")
        total_records = cursor.fetchone()['count']
        has_more = total_records > 100 and not view_all

    except Exception as e:
        print(f"Error fetching activity history: {e}")
        history = []
        has_more = False
    finally:
        cursor.close()
        conn.close()

    return render_template('activity_history.html', 
                           history=history, 
                           all_school_years=_get_all_school_years(),
                           report_date=datetime.date.today().strftime('%B %d, %Y'),
                           # Pass back filters
                           school_year=school_year, semester_filter=semester,
                           course_filter=course, year_level=year_level,
                           remark_filter=remark, start_date=start_date, end_date=end_date,
                           # View state
                           view_all=view_all,
                           has_more=has_more,
                           base_template=base_template)

@auth.route('/cashier/export-activity')
def export_activity_excel():
    import pandas as pd  # perf phase 2: loaded only when this export/import runs
    if session.get('user_role') not in ['cashier', 'accounting']:
        return redirect(url_for('auth.admin_login'))

    # 1. Get Filters (Same as activity_history)
    school_year = request.args.get('school_year')
    semester = request.args.get('semester')
    course = request.args.get('course')
    year_level = request.args.get('year_level')
    section = request.args.get('section')
    remark = request.args.get('remark')
    start_date = request.args.get('start_date')
    end_date = request.args.get('end_date')

    conn = get_db_connection()
    cursor = conn.cursor(dictionary=True)

    # 2. Build Query
    query = """
        SELECT p.payment_date AS 'Date',
               CONCAT(a.last_name, ', ', a.first_name) AS 'Student Name',
               a.program_choice AS 'Course',
               s.section_name AS 'Section',
               p.amount_paid AS 'Amount',
               p.payment_method AS 'Type',
               p.remark AS 'Remark',
               p.cashier_username AS 'Cashier'
        FROM payments p
        JOIN applicants a ON p.student_id = a.applicant_id
        LEFT JOIN sections s ON a.section_id = s.id
        WHERE 1=1
    """
    params = []

    if school_year:
        query += " AND a.academic_year = %s"
        params.append(school_year)
    if semester:
        query += " AND a.enrollment_semester = %s"
        params.append(semester)
    if course and course != 'All Courses':
        query += " AND a.program_choice = %s"
        params.append(course)
    if year_level and year_level != 'All Years':
        query += " AND a.enrollment_year_level = %s"
        params.append(year_level)
    if section and section != 'All Sections':
        query += " AND s.section_name = %s"
        params.append(section)
    if remark:
        query += " AND p.remark = %s"
        params.append(remark)
    if start_date:
        query += " AND DATE(p.payment_date) >= %s"
        params.append(start_date)
    if end_date:
        query += " AND DATE(p.payment_date) <= %s"
        params.append(end_date)

    query += " ORDER BY p.payment_date DESC"

    try:
        cursor.execute(query, tuple(params))
        data = cursor.fetchall()
        
        if not data:
            flash("No data to export.", "warning")
            return redirect(request.referrer)

        # 3. Create DataFrame
        df = pd.DataFrame(data)
        
        # Format output
        output = io.BytesIO()
        with pd.ExcelWriter(output, engine='openpyxl') as writer:
            df.to_excel(writer, index=False, sheet_name='Activity Log')
            # Auto-adjust columns
            worksheet = writer.sheets['Activity Log']
            for column_cells in worksheet.columns:
                length = max(len(str(cell.value)) for cell in column_cells)
                worksheet.column_dimensions[column_cells[0].column_letter].width = length + 2
        
        output.seek(0)
        filename = f"Payment_Activity_{datetime.date.today()}.xlsx"

        return send_file(output, 
                         as_attachment=True, 
                         download_name=filename, 
                         mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")

    except Exception as e:
        print(f"Export error: {e}")
        flash("An error occurred during export.", "danger")
        return redirect(request.referrer)
    finally:
        cursor.close()
        conn.close()

# ----------------- ACCOUNTING DASHBOARD -----------------
@auth.route('/accounting/dashboard')
def accounting_dashboard():
    if session.get('user_role') != 'accounting':
        return redirect(url_for('auth.admin_login'))

    # For now, we can redirect to the Journal Entries as the main dashboard,
    # or render a specific summary page if you create one.
    # Here is a basic summary implementation:
    
    conn = None
    cursor = None
    total_revenue = 0
    total_expenses = 0
    
    try:
        conn = get_db_connection()
        cursor = conn.cursor(dictionary=True)
        
        # Example: Calculate totals from journal lines linked to Revenue/Expense accounts
        # Assuming a 'chart_of_accounts' table exists with 'type' column
        
        cursor.execute("""
            SELECT SUM(jl.credit) as revenue 
            FROM journal_lines jl
            JOIN chart_of_accounts ca ON jl.account_id = ca.id
            WHERE ca.type = 'Revenue'
        """)
        rev_res = cursor.fetchone()
        total_revenue = rev_res['revenue'] if rev_res and rev_res['revenue'] else 0

        cursor.execute("""
            SELECT SUM(jl.debit) as expenses 
            FROM journal_lines jl
            JOIN chart_of_accounts ca ON jl.account_id = ca.id
            WHERE ca.type = 'Expense'
        """)
        exp_res = cursor.fetchone()
        total_expenses = exp_res['expenses'] if exp_res and exp_res['expenses'] else 0

    except Exception as e:
        print(f"Error loading accounting dashboard: {e}")
    finally:
        if cursor: cursor.close()
        if conn: conn.close()

    return render_template('accounting_dashboard.html', 
                           total_revenue=total_revenue, 
                           total_expenses=total_expenses,
                           net_income=total_revenue - total_expenses)


# ----------------- LIVE DATA SYNC -----------------

@auth.route('/api/live-data-version', methods=['GET'])
def live_data_version():
    """Returns a fingerprint of finance-related tables so open pages can
    auto-refresh when another user adds/edits a payment or assessment."""
    if session.get('user_role') not in ['cashier', 'accounting', 'admin', 'registrar']:
        return jsonify({"error": "Unauthorized"}), 401

    # perf phase 2: every open staff tab polls this; the 12-subquery fingerprint is shared
    # for LIVE_DATA_CACHE_SECONDS (default 10) per worker. A staff save clears it at once.
    version = _perf_cache.cached('live_data_version',
                                 _perf_cache.env_seconds('LIVE_DATA_CACHE_SECONDS', 10),
                                 _compute_live_data_version, keep=lambda v: v != "0")
    return jsonify({"version": version})


def _compute_live_data_version():
    """Read-only fingerprint of the finance tables ("0" when it cannot be computed)."""
    conn = None
    cursor = None
    try:
        conn = get_db_connection()
        if not conn:
            return "0"

        cursor = conn.cursor(dictionary=True)
        cursor.execute("""
            SELECT
                (SELECT COUNT(*) FROM payments) AS payments_count,
                (SELECT COALESCE(MAX(id), 0) FROM payments) AS payments_max_id,
                (SELECT COALESCE(SUM(amount_paid), 0) FROM payments) AS payments_total,
                (SELECT COUNT(*) FROM assessments) AS assessments_count,
                (SELECT COALESCE(MAX(id), 0) FROM assessments) AS assessments_max_id,
                (SELECT COALESCE(SUM(balance), 0) FROM assessments) AS assessments_balance,
                (SELECT COALESCE(SUM(amount_paid), 0) FROM assessments) AS assessments_paid,
                (SELECT COALESCE(MAX(last_updated_at), '1970-01-01 00:00:00') FROM applicants) AS applicants_updated,
                (SELECT COUNT(*) FROM applicants) AS applicants_count,
                (SELECT COUNT(*) FROM voucher_returns) AS voucher_returns_count,
                (SELECT COUNT(*) FROM student_discounts_applied) AS discounts_count,
                (SELECT COUNT(*) FROM batch_assessments_log) AS batches_count
        """)
        row = cursor.fetchone()
        fingerprint = json.dumps(row, default=str, sort_keys=True)
        return hashlib.md5(fingerprint.encode()).hexdigest()

    except Exception as e:
        print(f"Error in live_data_version: {e}")
        return "0"
    finally:
        if cursor: cursor.close()
        if conn: conn.close()

# ----------------- ADMIN ROUTES -----------------

@auth.route('/admin/dashboard', methods=['GET'])
def admin_dashboard():
    role = session.get('user_role')
    if role not in ['admin', 'registrar']:
        if role in ['guidance', 'osa']:
            return redirect(url_for('auth.admin_enrolled_applications'))
        flash("⚠️ Log in for dashboard.", "warning")
        return redirect(url_for('auth.admin'))
    
    selected_sy = request.args.get('sy')
    all_sy = _get_all_school_years()
    applications, stats = _get_all_applications_and_stats(school_year=selected_sy)
    
    active_term = _get_active_term()
    active_school_year = f"{active_term['year_name']} - {active_term['semester']}" if active_term else "Not Set"
        
    return render_template('admin_dashboard2.html', 
                           applications=_dashboard_chart_rows(applications), 
                           stats=stats, 
                           active_page='dashboard',
                           active_school_year=active_school_year,
                           all_school_years=all_sy,
                           selected_school_year=selected_sy)


@auth.route('/president/dashboard', methods=['GET'])
def president_dashboard():
    if session.get('user_role') != 'president':
        return redirect(url_for('auth.admin'))
    selected_sy = request.args.get('sy')
    all_sy = _get_all_school_years()
    applications, stats = _get_all_applications_and_stats(school_year=selected_sy)

    active_term = _get_active_term()
    active_school_year = f"{active_term['year_name']} - {active_term['semester']}" if active_term else "Not Set"

    return render_template('admin_dashboard2.html',
                           applications=_dashboard_chart_rows(applications),
                           stats=stats,
                           active_page='dashboard',
                           active_school_year=active_school_year,
                           all_school_years=all_sy,
                           selected_school_year=selected_sy)


# --- ADMIN APPLICATION VIEW ROUTES ---
@auth.route('/admin/applications/all')
def admin_all_applications():
    if session.get('user_role') not in ['admin', 'registrar']: return redirect(url_for('auth.admin'))
    selected_sy = request.args.get('sy')
    all_sy = _get_all_school_years()
    applications, stats = _get_all_applications_and_stats(school_year=selected_sy)
    programs = _get_program_list()
    return _render_applications_page('admin_all_applications.html', 'all_applications', applications, stats, programs, all_sy, selected_sy, page_title="All Applications")

@auth.route('/admin/applications/pending')
def admin_pending_applications():
    if session.get('user_role') not in ['admin', 'registrar']: return redirect(url_for('auth.admin'))
    selected_sy = request.args.get('sy')
    all_sy = _get_all_school_years()
    applications, stats = _get_all_applications_and_stats(school_year=selected_sy)
    programs = _get_program_list()
    return _render_applications_page('admin_pending.html', 'pending', applications, stats, programs, all_sy, selected_sy, page_title="Pending Applications", filter_status='Pending')

@auth.route('/admin/applications/approved')
def admin_approved_applications():
    if session.get('user_role') not in ['admin', 'registrar']: return redirect(url_for('auth.admin'))
    selected_sy = request.args.get('sy')
    all_sy = _get_all_school_years()
    applications, stats = _get_all_applications_and_stats(school_year=selected_sy)
    programs = _get_program_list()
    return _render_applications_page('admin_approved.html', 'approved', applications, stats, programs, all_sy, selected_sy, page_title="Approved Applications", filter_status='Approved')

@auth.route('/admin/applications/scheduled')
def admin_scheduled_applications():
    if session.get('user_role') not in ['admin', 'registrar']: return redirect(url_for('auth.admin'))
    selected_sy = request.args.get('sy')
    all_sy = _get_all_school_years()
    applications, stats = _get_all_applications_and_stats(school_year=selected_sy)
    programs = _get_program_list()
    return _render_applications_page('admin_scheduled.html', 'scheduled', applications, stats, programs, all_sy, selected_sy, page_title="Scheduled Applications", filter_status='Scheduled')

@auth.route('/admin/applications/not-taken')
def admin_not_taken_applications():
    if session.get('user_role') not in ['admin', 'registrar']: return redirect(url_for('auth.admin'))
    selected_sy = request.args.get('sy')
    all_sy = _get_all_school_years()
    applications, stats = _get_all_applications_and_stats(school_year=selected_sy)
    programs = _get_program_list()
    return _render_applications_page('admin_not_taken.html', 'not_taken', applications, stats, programs, all_sy, selected_sy, page_title="Did Not Attend Exam", filter_exam_status='Not Taken')

@auth.route('/admin/applications/rejected')
def admin_rejected_applications():
    if session.get('user_role') not in ['admin', 'registrar']: return redirect(url_for('auth.admin'))
    selected_sy = request.args.get('sy')
    all_sy = _get_all_school_years()
    applications, stats = _get_all_applications_and_stats(school_year=selected_sy)
    programs = _get_program_list()
    return _render_applications_page('admin_rejected.html', 'rejected', applications, stats, programs, all_sy, selected_sy, page_title="Rejected Applications", filter_status='Rejected')

@auth.route('/admin/applications/passed')
def admin_passed_applications():
    if session.get('user_role') not in ['admin', 'registrar', 'president']: return redirect(url_for('auth.admin'))
    selected_sy = request.args.get('sy')
    all_sy = _get_all_school_years()
    applications, stats = _get_all_applications_and_stats(school_year=selected_sy)
    programs = _get_program_list()
    return _render_applications_page('admin_passed.html', 'passed', applications, stats, programs, all_sy, selected_sy, page_title="Passed Applications", filter_status='Passed')


@auth.route('/admin/applications/eligible')
def admin_eligible_applications():
    if session.get('user_role') not in ['admin', 'registrar']: return redirect(url_for('auth.admin'))
    selected_sy = request.args.get('sy')
    all_sy = _get_all_school_years()
    applications, stats = _get_all_applications_and_stats(school_year=selected_sy)
    programs = _get_program_list()
    sections = _get_all_sections() # <-- NEW
    return render_template('admin_eligible.html', 
                           applications=[app for app in applications if app.get('application_status') == 'Eligible for Enrollment'], 
                           stats=stats, programs=programs, sections=sections, # <-- Pass sections
                           all_school_years=all_sy, selected_school_year=selected_sy, 
                           page_title="Eligible for Enrollment", active_page='eligible')

@auth.route('/admin/applications/enrolling')
def admin_enrolling_applications():
    if session.get('user_role') not in ['admin', 'registrar']: return redirect(url_for('auth.admin'))
    selected_sy = request.args.get('sy')
    all_sy = _get_all_school_years()
    applications, stats = _get_all_applications_and_stats(school_year=selected_sy)
    programs = _get_program_list()
    sections = _get_all_sections() # <-- NEW
    # 2026-12 (E): ?needs_section=1 lists the students the progression could not place
    needs_section = request.args.get('needs_section') == '1'
    rows = [app for app in applications if app.get('application_status') == 'Enrolling'
            and (not needs_section or not app.get('section_id'))]
    return render_template('admin_enrolling.html', 
                           applications=rows, needs_section=needs_section,
                           stats=stats, programs=programs, sections=sections, # <-- Pass sections
                           all_school_years=all_sy, selected_school_year=selected_sy, 
                           page_title="Enrolling Applications", active_page='enrolling')

def _attach_voucher_status(applications, school_year=None):
    """Flag students who already have a Garciano voucher return recorded.

    A student counts as 'Voucher Passed' when any voucher return exists. When a
    school year is selected on the page, only returns for that year are used.
    """
    if not applications:
        return applications

    conn = None
    cursor = None
    try:
        conn = get_db_connection()
        cursor = conn.cursor(dictionary=True)

        if school_year:
            cursor.execute("""
                SELECT student_id, school_year, semester, amount, returned_at
                FROM voucher_returns
                WHERE school_year = %s
                ORDER BY returned_at DESC
            """, (school_year,))
        else:
            cursor.execute("""
                SELECT student_id, school_year, semester, amount, returned_at
                FROM voucher_returns
                ORDER BY returned_at DESC
            """)

        vouchers = {}
        for row in cursor.fetchall():
            # Keep the newest return when a student has more than one.
            vouchers.setdefault(row['student_id'], row)

        for app in applications:
            info = vouchers.get(app.get('applicant_id'))
            app['voucher_passed'] = bool(info)
            app['voucher_info'] = info
    except Exception as e:
        print(f"Error loading voucher status: {e}")
        for app in applications:
            app.setdefault('voucher_passed', False)
            app.setdefault('voucher_info', None)
    finally:
        if cursor: cursor.close()
        if conn: conn.close()

    # Voucher NUMBER of the active term (OSA assigns it, Accounting verifies it). Loaded apart from
    # the block above so a failure here never clears the Voucher Passed badges. No amounts.
    try:
        from website.finance import voucher_numbers as _vn
        active = _get_active_term()
        nums = _vn.for_term_bulk([a.get('applicant_id') for a in applications],
                                 active['year_name'], active['semester']) if active else {}
        for app in applications:
            app['voucher_number_info'] = nums.get(app.get('applicant_id'))
            app['voucher_number_term'] = active
            app['voucher_numbers_ready'] = bool(active) and _vn.ready()
    except Exception as e:
        print(f"Error loading voucher numbers: {e}")
        for app in applications:
            app.setdefault('voucher_number_info', None)
            app.setdefault('voucher_number_term', None)
            app.setdefault('voucher_numbers_ready', False)

    return applications


@auth.route('/admin/applications/enrolled')
def admin_enrolled_applications():
    allowed_roles = ['admin', 'registrar', 'guidance', 'osa', 'president']
    if session.get('user_role') not in allowed_roles: return redirect(url_for('auth.admin'))
    selected_sy = request.args.get('sy')
    all_sy = _get_all_school_years()
    applications, stats = _get_all_applications_and_stats(school_year=selected_sy)
    enrolled = [app for app in applications if app.get('application_status') == 'Enrolled']
    _attach_voucher_status(enrolled, selected_sy)
    programs = _get_program_list()
    sections = _get_all_sections() # <-- NEW
    return render_template('admin_enrolled.html', 
                           applications=enrolled,
                           stats=stats, programs=programs, sections=sections, # <-- Pass sections
                           all_school_years=all_sy, selected_school_year=selected_sy, 
                           page_title="Enrolled Students", active_page='enrolled')

@auth.route('/admin/applications/dropped')
def admin_dropped_applications():
    if session.get('user_role') not in ['admin', 'registrar']: return redirect(url_for('auth.admin'))
    selected_sy = request.args.get('sy')
    all_sy = _get_all_school_years()
    applications, stats = _get_all_applications_and_stats(school_year=selected_sy)
    programs = _get_program_list()
    return _render_applications_page('admin_dropped.html', 'dropped', applications, stats, programs, all_sy, selected_sy, page_title="Dropped Students", filter_status='Dropped')

@auth.route('/admin/applications/failed')
def admin_failed_applications():
    if session.get('user_role') not in ['admin', 'registrar']: return redirect(url_for('auth.admin'))
    selected_sy = request.args.get('sy')
    all_sy = _get_all_school_years()
    applications, stats = _get_all_applications_and_stats(school_year=selected_sy)
    programs = _get_program_list()
    return _render_applications_page('admin_failed.html', 'failed', applications, stats, programs, all_sy, selected_sy, page_title="Failed Applications", filter_status='Failed')

@auth.route('/admin/applications/not-enrolled')
def admin_not_enrolled_applications():
    if session.get('user_role') not in ['admin', 'registrar']: return redirect(url_for('auth.admin'))
    selected_sy = request.args.get('sy')
    all_sy = _get_all_school_years()
    applications, stats = _get_all_applications_and_stats(school_year=selected_sy)
    programs = _get_program_list()
    return _render_applications_page('admin_not_enrolled.html', 'not_enrolled', applications, stats, programs, all_sy, selected_sy, page_title="Not Enrolled Applications", filter_status='Not Enrolled')

@auth.route('/admin/registered-accounts')
def admin_registered_accounts():
    """Student accounts that were created but have not submitted any form yet.

    These accounts have no row in `applicants`, so they never appeared on the
    applications pages. The Registrar / Admin can see and delete them here.
    """
    if session.get('user_role') not in ['admin', 'registrar']:
        return redirect(url_for('auth.admin'))

    query = (request.args.get('q') or '').strip()
    conn = None
    cursor = None
    try:
        conn = get_db_connection()
        cursor = conn.cursor(dictionary=True)
        sql = """
            SELECT su.id, su.email, su.old_student_id, su.student_type, su.is_verified,
                   su.created_at, su.updated_at
            FROM student_users su
            WHERE NOT EXISTS (SELECT 1 FROM applicants a WHERE a.student_user_id = su.id)
        """
        params = []
        if query:
            sql += " AND (su.email LIKE %s OR su.old_student_id LIKE %s)"
            like = f"%{query}%"
            params.extend([like, like])
        sql += " ORDER BY su.created_at DESC, su.id DESC"
        cursor.execute(sql, tuple(params))
        accounts = cursor.fetchall()

        # A saved draft is still not a submitted form, but it is useful to show.
        cursor.execute("SELECT DISTINCT student_user_id FROM form_drafts")
        draft_ids = {row['student_user_id'] for row in cursor.fetchall()}
        for account in accounts:
            account['has_draft'] = account['id'] in draft_ids
    except Exception as e:
        print(f"Error loading registered accounts: {e}")
        traceback.print_exc()
        flash("The registered accounts could not be loaded.", "danger")
        return redirect(url_for('auth.admin_dashboard'))
    finally:
        if cursor:
            cursor.close()
        if conn:
            conn.close()

    from website.admin_tools import registered_accounts as _accounts          # 2026-12-I (3.1): the Edit button
    return render_template('admin_registered_accounts.html', accounts=accounts, query=query,
                           active_page='registered_accounts', can_edit_accounts=_accounts.enabled(), account_stamp=_accounts.stamp)


def _registered_account_action(work):
    """2026-12-I (3.1): one staff change of an account without a form: check, save, go back to the same search."""
    from website import db
    from website.admin_tools import registered_accounts as accounts
    from website.admin_tools.common import AdminToolError, current_actor
    if session.get('user_role') not in ['admin', 'registrar']:
        return redirect(url_for('auth.admin'))
    back = redirect(url_for('auth.admin_registered_accounts', q=(request.form.get('q') or '').strip() or None))
    if not accounts.enabled():
        flash('Editing registered accounts is switched off (Feature Flags).', 'danger')
        return back
    db.session.rollback()                        # read the state NOW, not the snapshot of an earlier query
    try:
        work(accounts, current_actor(), db)
    except AdminToolError as e:
        db.session.rollback()
        flash(' '.join(e.messages), 'danger')
    except Exception:
        db.session.rollback()
        traceback.print_exc()
        flash('The account could not be changed. Nothing was saved.', 'danger')
    return back


@auth.route('/admin/registered-accounts/<int:student_user_id>/edit', methods=['POST'])
def admin_edit_registered_account(student_user_id):
    def work(accounts, actor, db):
        changes = accounts.edit(actor, student_user_id, request.form)
        db.session.commit()
        if changes:
            flash('Account saved. ' + ' '.join('%s: %s \u2192 %s.' % c for c in changes), 'success')
        else:
            flash('No change to save.', 'info')
    return _registered_account_action(work)


@auth.route('/admin/registered-accounts/<int:student_user_id>/reset-link', methods=['POST'])
def admin_reset_registered_account(student_user_id):
    """Send the student the normal password reset link. Staff never see or type a password."""
    def work(accounts, actor, db):
        if not _is_email_trigger_enabled('email_trigger_forgot_password'):
            flash('Password reset e-mails are switched off (Manage Content, System Notifications).', 'danger')
            return
        email, token = accounts.new_reset_token(actor, student_user_id)
        wait = security.send_wait('reset-student', email)
        if wait or not security.send_allowed('reset-student', email):
            db.session.rollback()
            flash(security.send_wait_message(wait) if wait else security.SEND_LOCKED_MESSAGE, 'danger')
            return
        db.session.commit()
        if send_password_reset_email(email, token)[0]:
            flash('A password reset link was sent to %s. It works for one hour.' % email, 'success')
        else:
            flash('The reset e-mail to %s could not be sent. Check the e-mail settings.' % email, 'danger')
    return _registered_account_action(work)


@auth.route('/admin/registered-accounts/<int:student_user_id>/delete', methods=['POST'])
def admin_delete_registered_account(student_user_id):
    """Delete an account that has no submitted form. Accounts with an
    application are refused; they must be handled from the applications page."""
    if session.get('user_role') not in ['admin', 'registrar']:
        return redirect(url_for('auth.admin'))

    conn = None
    cursor = None
    try:
        conn = get_db_connection()
        cursor = conn.cursor(dictionary=True)

        cursor.execute("SELECT id, email FROM student_users WHERE id = %s", (student_user_id,))
        account = cursor.fetchone()
        if not account:
            flash("That account no longer exists.", "warning")
            return redirect(url_for('auth.admin_registered_accounts'))

        cursor.execute("SELECT COUNT(*) AS total FROM applicants WHERE student_user_id = %s", (student_user_id,))
        if cursor.fetchone()['total']:
            flash("This account already has an application, so it can no longer be deleted here.", "danger")
            return redirect(url_for('auth.admin_registered_accounts'))

        cursor.execute("DELETE FROM form_drafts WHERE student_user_id = %s", (student_user_id,))
        cursor.execute("DELETE FROM student_users WHERE id = %s", (student_user_id,))
        conn.commit()
        flash(f"Registered account {account['email']} was deleted.", "success")
    except mysql.connector.Error as e:
        if conn:
            conn.rollback()
        print(f"Error deleting registered account: {e}")
        traceback.print_exc()
        flash("This account could not be deleted because other records still use it.", "danger")
    except Exception as e:
        if conn:
            conn.rollback()
        print(f"Error deleting registered account: {e}")
        traceback.print_exc()
        flash("The account could not be deleted. Nothing was changed.", "danger")
    finally:
        if cursor:
            cursor.close()
        if conn:
            conn.close()

    return redirect(url_for('auth.admin_registered_accounts'))


@auth.route('/admin/add-application')
def admin_add_application_page():
    if session.get('user_role') not in ['admin', 'registrar']: return redirect(url_for('auth.admin'))
    
    active_term = _get_active_term()
    if not active_term:
        flash("Cannot add application: Admissions are currently closed (no active school year).", "warning")
        return redirect(url_for('auth.admin_dashboard'))

    _, stats = _get_all_applications_and_stats() # We only need stats for the sidebar
    today_date = _today_input()
    programs_list = _get_program_list()
    return render_template('admin_new_applicants.html', stats=stats, active_page='add_application', today_date_for_form=today_date, programs=programs_list, active_school_year=active_term['year_name'])

@auth.route('/admin/application/<int:applicant_id>/update-inventory', methods=['POST'])
def admin_update_inventory(applicant_id):
    # 1. Check Role
    if session.get('user_role') not in ['admin', 'registrar', 'guidance', 'osa']:
        return jsonify({"success": False, "message": "Unauthorized role."}), 401

    # 2. Check Permission
    if not session.get('can_edit_student'):
        return jsonify({"success": False, "message": "❌ Permission Denied: Edit privilege is disabled for your account."}), 403

    conn = None; cursor = None
    try:
        conn = get_db_connection()
        cursor = conn.cursor()

        # 3. Handle Address Unification (Address fields are often the cause of errors)
        # We use .get() to avoid KeyErrors if field is missing in form
        street = request.form.get('address_street', '').strip()
        city = request.form.get('address_city', '').strip()
        province = request.form.get('address_province', '').strip()

        update_clauses = []
        update_values = []

        # Only update address if fields are present in the form submission
        if 'address_city' in request.form:
            update_clauses.append("permanent_address_street_barangay = %s")
            update_values.append(street)
            
            update_clauses.append("permanent_address_city_municipality = %s")
            update_values.append(city)
            
            update_clauses.append("permanent_address_province = %s")
            update_values.append(province)

            # Combined Inventory Address
            full_address_parts = [part for part in [street, city, province] if part]
            full_address_string = ", ".join(full_address_parts)
            update_clauses.append("inventory_complete_address = %s")
            update_values.append(full_address_string)

        # 4. Standard Inventory Fields
        inventory_fields = [
            'inventory_gender', 'inventory_age', 'inventory_religion', 
            'inventory_mobile_number', 'inventory_facebook_account', 
            'inventory_health_condition', 'inventory_interest_hobbies',
            'inventory_pre_elementary_school', 'inventory_pre_elementary_dates', 'inventory_pre_elementary_awards',
            'inventory_elementary_school', 'inventory_elementary_dates', 'inventory_elementary_awards',
            'inventory_secondary_school', 'inventory_secondary_dates', 'inventory_secondary_awards',
            'inventory_vocational_school', 'inventory_vocational_dates', 'inventory_vocational_awards',
            'inventory_father_name', 'inventory_father_age', 'inventory_father_status', 
            'inventory_father_education', 'inventory_father_occupation', 'inventory_father_contact',
            'inventory_mother_name', 'inventory_mother_age', 'inventory_mother_status', 
            'inventory_mother_education', 'inventory_mother_occupation', 'inventory_mother_contact',
            'inventory_guardian_name', 'inventory_guardian_relationship', 'inventory_guardian_contact',
            'inventory_parents_marital_status', 'inventory_number_of_children', 
            'inventory_number_of_brothers', 'inventory_number_of_sisters', 
            'inventory_family_income', 'inventory_family_description',
            'inventory_favorite_colors', 'inventory_favorite_sports', 'inventory_favorite_foods',
            'inventory_emergency_contact_name', 'inventory_emergency_contact_number', 'inventory_emergency_contact_relationship'
        ]

        # Sync Map (Inventory -> Main Profile)
        sync_map = {
            'inventory_gender': 'sex',
            'inventory_religion': 'religion',
            'inventory_mobile_number': 'mobile_number',
            'inventory_father_name': 'father_name',
            'inventory_father_occupation': 'father_occupation',
            'inventory_father_contact': 'father_contact_number',
            'inventory_mother_name': 'mother_maiden_name',
            'inventory_mother_occupation': 'mother_occupation',
            'inventory_mother_contact': 'mother_contact_number',
            'inventory_guardian_name': 'guardian_name',
            'inventory_guardian_contact': 'guardian_contact_number',
            'inventory_family_income': 'average_family_income'
        }

        for field in inventory_fields:
            if field in request.form:
                val = request.form.get(field)

                # Counts and ages must stay non-negative whole numbers here too.
                if field in ('inventory_age', 'inventory_father_age', 'inventory_mother_age',
                             'inventory_number_of_children', 'inventory_number_of_brothers',
                             'inventory_number_of_sisters'):
                    val = _clean_non_negative_int(val)

                # Update Inventory Field
                update_clauses.append(f"{field} = %s")
                update_values.append(val)

                # Sync to Main Profile
                if field in sync_map:
                    main_col = sync_map[field]
                    update_clauses.append(f"{main_col} = %s")
                    update_values.append(val)

        # 5. Execute Update
        if update_clauses:
            update_clauses.append("last_updated_at = %s")
            update_values.append(datetime.datetime.now())
            
            update_values.append(applicant_id) # For WHERE clause

            sql = f"UPDATE applicants SET {', '.join(update_clauses)} WHERE applicant_id = %s"
            
            # DEBUG PRINT: Check what is being sent to DB
            # print(f"Executing SQL: {sql}")
            # print(f"Values: {update_values}")

            cursor.execute(sql, tuple(update_values))
            conn.commit()
            return jsonify({"success": True, "message": "Inventory updated successfully."})
        else:
            return jsonify({"success": True, "message": "No fields to update."})

    except mysql.connector.Error as db_err:
        print(f"Database Error in admin_update_inventory: {db_err}")
        return jsonify({"success": False, "message": f"Database Error: {db_err}"}), 500
    except Exception as e:
        print(f"General Error in admin_update_inventory: {e}")
        traceback.print_exc()
        return jsonify({"success": False, "message": f"Server error: {str(e)}"}), 500
    finally:
        if cursor: cursor.close()
        if conn: conn.close()

@auth.route('/admin/reports/grades', methods=['GET'])
def admin_grade_reports():
    if session.get('user_role') not in ['admin', 'registrar']:
        return redirect(url_for('auth.admin'))

    conn = None
    cursor = None
    try:
        conn = get_db_connection()
        cursor = conn.cursor(dictionary=True)
        
        # Fetch options for dropdowns
        cursor.execute("SELECT DISTINCT year_name FROM academic_terms ORDER BY year_name DESC")
        school_years = cursor.fetchall()
        
        cursor.execute("SELECT program_id, title FROM programs ORDER BY title")
        programs = cursor.fetchall()
        
        # 2026-11 audit round 2 (2.4): program-labelled sections, listed per chosen program/year
        cursor.execute("""SELECT s.id, s.section_name, s.program_id, s.year_level, p.program_code
                          FROM sections s LEFT JOIN programs p ON p.program_id = s.program_id
                          WHERE s.is_active = TRUE ORDER BY p.program_code, s.year_level, s.section_name""")
        sections = cursor.fetchall()
        
        # Get active term for default selection
        active_term = _get_active_term()
        
    except Exception as e:
        print(f"Error loading report page: {e}")
        flash("Error loading form data.", "danger")
        return redirect(url_for('auth.admin_dashboard'))
    finally:
        if cursor: cursor.close()
        if conn: conn.close()

    return render_template('admin_export_grade_sheet.html', 
                           school_years=school_years, 
                           programs=programs, 
                           sections=sections,
                           active_term=active_term, active_page='grade_reports')

@auth.route('/api/get-program-subjects/<program_id>/<year>/<semester>')
def api_get_program_subjects(program_id, year, semester):
    # API to populate Subject dropdown dynamically
    # Security review 2026-12-18 (M-2): staff only (used by the grade-sheet export page)
    if not (session.get('user_role') or session.get('is_superadmin')):
        return jsonify({"error": "Unauthorized"}), 401
    conn = get_db_connection()
    cursor = conn.cursor(dictionary=True)
    
    # Map string semester to int if necessary, or matches DB
    sem_map = {'1st Semester': 1, '2nd Semester': 2, 'Summer': 3}
    sem_int = sem_map.get(semester, 1)
    
    # Clean up year level (e.g., "1st Year" -> 1)
    year_int = 1
    if '1' in year: year_int = 1
    elif '2' in year: year_int = 2
    elif '3' in year: year_int = 3
    elif '4' in year: year_int = 4
    
    cursor.close()
    conn.close()
    # 2026-11 audit round 2 (2.6): the curriculum's subjects, one entry each (the legacy
    # subjects table may hold "PATHFit 1" and "PATHFIT1" for the same subject)
    from website.grades.subject_identity import program_subject_options
    return jsonify(program_subject_options(program_id, year_int, sem_int))



@auth.route('/admin/enrollment-review/<int:applicant_id>')
def admin_enrollment_review_page(applicant_id):
    if session.get('user_role') not in ['admin', 'registrar']: return redirect(url_for('auth.admin'))

    conn = None
    cursor = None
    try:
        conn = get_db_connection()
        if not conn:
            flash("Database connection error.", "danger")
            return redirect(url_for('auth.admin_enrolling_applications'))

        cursor = conn.cursor(dictionary=True)
        # MODIFIED: Removed approval columns from this query as they are now term-specific
        cursor.execute("""
            SELECT a.*, p.program_id
            FROM applicants a
            LEFT JOIN programs p ON TRIM(a.program_choice) = TRIM(p.title)
            WHERE a.applicant_id = %s
        """, (applicant_id,))
        application = cursor.fetchone()

        if not application or application['application_status'] not in ['Enrolling', 'Enrolled']:
            flash("Enrollment application not found or is not in a valid status for review.", "warning")
            return redirect(url_for('auth.admin_enrolling_applications'))
        
        # NEW LOGIC: Handle term selection and fetch term-specific data
        all_academic_terms = []
        cursor.execute("SELECT id, year_name, semester FROM academic_terms ORDER BY year_name DESC, semester DESC")
        all_academic_terms = cursor.fetchall()

        selected_term_id = request.args.get('term_id', type=int)
        if not selected_term_id:
             active_term = _get_active_term()
             if active_term:
                 selected_term_id = active_term['id']
             elif all_academic_terms:
                 selected_term_id = all_academic_terms[0]['id']

        enrollment_record = None
        if selected_term_id and application.get('student_user_id'):
            cursor.execute("""
                SELECT * FROM student_enrollment_records
                WHERE student_user_id = %s AND academic_term_id = %s
            """, (application['student_user_id'], selected_term_id))
            enrollment_record = cursor.fetchone()

        # --- Accounting payment hint (P1-05) ---
        # The checkbox shows ONLY what is stored in student_enrollment_records.
        # The old code ticked it on screen (never saved) whenever total paid >=
        # 'enrollment_approval_min_payment', which defaulted to 0, so students who
        # had paid nothing looked accounting-approved. The computed figure is now
        # shown as a hint next to the checkbox instead.
        accounting_hint = None
        if application.get('applicant_id'):
            from decimal import Decimal, InvalidOperation
            cursor.execute("SELECT setting_value FROM system_settings WHERE setting_key = 'enrollment_approval_min_payment'")
            row = cursor.fetchone()
            try:
                min_payment = Decimal(str(row['setting_value'])) if row and row['setting_value'] not in (None, '') else None
            except InvalidOperation:
                min_payment = None
            cursor.execute("SELECT COALESCE(SUM(amount_paid), 0) AS total FROM payments WHERE student_id = %s", (application['applicant_id'],))
            total_row = cursor.fetchone()
            total_paid = Decimal(str(total_row['total'])) if total_row else Decimal('0')
            accounting_hint = {
                'total_paid': total_paid,
                'min_payment': min_payment,
                # A requirement is only "met" when one is configured and something was paid.
                'requirement_met': bool(min_payment is not None and total_paid > 0 and total_paid >= min_payment),
            }

        # Phase 3: this term's registration form (REGFORM), if any
        regform = None
        regform_ready, assigned_curriculum = None, None
        if selected_term_id and application.get('student_user_id'):
            cursor.execute("""
                SELECT id, status, classification, total_units, max_units,
                       (SELECT COUNT(*) FROM registration_form_subjects WHERE registration_form_id = registration_forms.id) AS subjects
                FROM registration_forms WHERE student_user_id = %s AND academic_term_id = %s
            """, (application['student_user_id'], selected_term_id))
            regform = cursor.fetchone()
            if regform is None:
                # 2026-12: say exactly WHY the form cannot be prepared yet instead of
                # always sending the registrar to the curriculum page.
                try:
                    from website.registration import service as reg_service
                    _rctx = reg_service.Context(application['applicant_id'], selected_term_id)
                    regform_ready = {'ok': True, 'curriculum': _rctx.curriculum.name,
                                     'curriculum_source': _rctx.curriculum_source}
                except Exception as reg_err:
                    msg = ' '.join(getattr(reg_err, 'messages', []) or [str(reg_err)])
                    low = msg.lower()
                    kind = 'year_level' if 'year level' in low else ('curriculum' if 'curriculum' in low else 'other')
                    regform_ready = {'ok': False, 'message': msg, 'kind': kind}
                # Show the assignment the student already has, even when something else
                # (e.g. a missing year level) blocks preparing the form.
                if application.get('program_id'):
                    try:
                        from website.curriculum import service as curriculum_service
                        _cv, _src = curriculum_service.resolve_student_curriculum(
                            application['student_user_id'], application['program_id'], allow_default=False)
                        if _cv is not None:
                            assigned_curriculum = {'name': _cv.name, 'source': _src}
                    except Exception:
                        pass

        # Phase 4: term balance and payment-policy status for the registrar
        term_summary, policy_ok, policy_why = None, None, None
        if selected_term_id and application.get('student_user_id'):
            try:
                from website.finance import service as finance
                term_summary = finance.summary(application['student_user_id'], selected_term_id)
                finance.attach_down_payment(term_summary, application['student_user_id'], selected_term_id)
                policy_ok, policy_why = finance.check_policy(application['student_user_id'], selected_term_id, term_summary)
            except Exception as fin_err:
                print(f"[WARN] finance summary unavailable: {fin_err}")

        # Phase 5: approval checklist and check-in state for the selected term
        checklist_state, is_active_term = None, False
        if selected_term_id and application.get('student_user_id'):
            from website.checkin import service as checkin_service
            from website.models import Applicant as _Applicant
            from website import db as _db
            checklist_state = checkin_service.checklist(_db.session.get(_Applicant, application['applicant_id']),
                                                        selected_term_id, session.get('user_role'))
            _active = checkin_service.active_term()
            is_active_term = bool(_active and _active.id == selected_term_id)

        student_user_id = application.get('student_user_id')
        program_id = application.get('program_id')

        # --- MODIFIED LOGIC ---
        has_grades = False
        subjects_by_year = {}
        student_grades = {}
        student_academic_status = None # Default to None

        if student_user_id and program_id:
            cursor.execute("SELECT 1 FROM student_grades WHERE student_user_id = %s LIMIT 1", (student_user_id,))
            if cursor.fetchone():
                has_grades = True

            # Determine academic status if student is currently enrolled (even if no grades yet) OR has a grade history.
            if application['application_status'] == 'Enrolled' or has_grades:
                student_academic_status, _ = _get_student_status_and_failed_subjects(cursor, student_user_id)
        # --- END MODIFIED LOGIC ---

            cursor.execute("""
                SELECT id, subject_code, subject_title, year_level, semester 
                FROM subjects WHERE program_id = %s ORDER BY year_level, semester, subject_code
            """, (program_id,))
            all_subjects = cursor.fetchall()

            cursor.execute("""
                SELECT subject_id, grade, remarks FROM student_grades WHERE student_user_id = %s
            """, (student_user_id,))
            grades_list = cursor.fetchall()
            student_grades = {grade['subject_id']: grade for grade in grades_list}

            for subject in all_subjects:
                year = subject['year_level']
                semester = subject['semester']
                if year not in subjects_by_year:
                    subjects_by_year[year] = {}
                if semester not in subjects_by_year[year]:
                    subjects_by_year[year][semester] = []
                subjects_by_year[year][semester].append(subject)

        inventory_fields_map = {
            'inventory_gender': 'Gender', 'inventory_age': 'Age', 'inventory_religion': 'Religion', 
            'inventory_complete_address': 'Complete Address', 'inventory_mobile_number': 'Mobile Number', 
            'inventory_facebook_account': 'Facebook Account', 'inventory_interest_hobbies': 'Interests/Hobbies', 
            'inventory_health_condition': 'Health Condition', 'inventory_pre_elementary_school': 'Pre-Elementary School', 
            'inventory_pre_elementary_dates': 'Pre-Elementary Dates', 'inventory_pre_elementary_awards': 'Pre-Elementary Awards', 
            'inventory_elementary_school': 'Elementary School', 'inventory_elementary_dates': 'Elementary Dates', 
            'inventory_elementary_awards': 'Elementary Awards', 'inventory_secondary_school': 'Secondary School', 
            'inventory_secondary_dates': 'Secondary Dates', 'inventory_secondary_awards': 'Secondary Awards', 
            'inventory_vocational_school': 'Vocational School', 'inventory_vocational_dates': 'Vocational Dates', 
            'inventory_vocational_awards': 'Vocational Awards', 'inventory_father_name': "Father's Name", 
            'inventory_father_age': "Father's Age", 'inventory_father_status': "Father's Status", 
            'inventory_father_education': "Father's Education", 'inventory_father_occupation': "Father's Occupation", 
            'inventory_father_contact': "Father's Contact", 'inventory_mother_name': "Mother's Name", 
            'inventory_mother_age': "Mother's Age", 'inventory_mother_status': "Mother's Status", 
            'inventory_mother_education': "Mother's Education", 'inventory_mother_occupation': "Mother's Occupation", 
            'inventory_mother_contact': "Mother's Contact", 'inventory_parents_marital_status': "Parents' Marital Status", 
            'inventory_number_of_children': 'Number of Children', 'inventory_number_of_brothers': 'Number of Brothers', 
            'inventory_number_of_sisters': 'Number of Sisters', 'inventory_guardian_name': "Guardian's Name", 
            'inventory_guardian_relationship': "Guardian's Relationship", 'inventory_guardian_contact': "Guardian's Contact", 
            'inventory_family_income': 'Family Income', 'inventory_favorite_colors': 'Favorite Colors', 
            'inventory_favorite_sports': 'Favorite Sports', 'inventory_favorite_foods': 'Favorite Foods', 
            'inventory_family_description': 'Family Description', 'inventory_emergency_contact_name': 'Emergency Contact Name', 
            'inventory_emergency_contact_number': 'Emergency Contact Number', 'inventory_emergency_contact_relationship': 'Emergency Contact Relationship'
        }

        enrollment_details = {
            'Student Type': application.get('enrollment_student_type'),
            'Year Level': application.get('enrollment_year_level'),
            'Semester': application.get('enrollment_semester')
        }

        inventory_data = {label: application.get(db_field) for db_field, label in inventory_fields_map.items() if application.get(db_field)}

        documents = {
            'Initial': {
                '2x2 Photo': bool(application.get('photo')),
                'SHS Diploma': bool(application.get('shs_diploma_file')),
                'SHS Card': bool(application.get('shs_card_file')),
                'Birth Certificate': bool(application.get('birth_certificate_file'))
            },
            'Enrollment': {
                'Form 138': bool(application.get('shs_card_file')),
                'SHS Diploma (Enrollment)': bool(application.get('shs_diploma_file')),
                'Good Moral Cert.': bool(application.get('good_moral_file')),
                'PSA Birth Cert.': bool(application.get('birth_certificate_file')),
                '2x2 Photos': bool(application.get('photos_2x2_file')),
                'Entrance Fee Proof': bool(application.get('entrance_fee_proof_file')),
                "Voter's ID": bool(application.get('voters_id_file')),
                'Verified CBS': bool(application.get('cbs_file')),
                'Brgy. Certification': bool(application.get('brgy_cert_file'))
            }
        }

        _, stats = _get_all_applications_and_stats()

        # 2026-12-C (CR-7): read-only "Previous Section" note
        from website.sections import progression as _prog_note
        _sel_term = next((t for t in (all_academic_terms or []) if t.get('id') == selected_term_id), None) or _get_active_term()
        previous_section_label = _prog_note.previous_section_note(cursor, application, _sel_term)

        from website.student_edit import latest_for_staff
        return render_template('admin_enrollment_review.html', 
                               student_edit=latest_for_staff(cursor, applicant_id),
                               previous_section_label=previous_section_label,
                               application=application, 
                               stats=stats,
                               enrollment_details=enrollment_details,
                               inventory_data=inventory_data,
                               documents=documents,
                               has_grades=has_grades,
                               subjects_by_year=subjects_by_year,
                               student_grades=student_grades,
                               student_academic_status=student_academic_status,
                               all_academic_terms=all_academic_terms,
                               selected_term_id=selected_term_id,
                               enrollment_record=enrollment_record,
                               accounting_hint=accounting_hint,
                               regform=regform,
                               regform_ready=regform_ready, assigned_curriculum=assigned_curriculum,
                               term_summary=term_summary, policy_ok=policy_ok, policy_why=policy_why,
                               cl=checklist_state, is_active_term=is_active_term, user_role=session.get('user_role'),
                               override=_override_view(checklist_state, is_active_term),
                               active_page='enrolling')

    except Exception as e:
        flash(f"Error loading enrollment review page: {e}", "danger")
        traceback.print_exc()
        return redirect(url_for('auth.admin_enrolling_applications'))
    finally:
        if cursor: cursor.close()
        if conn and conn.is_connected(): conn.close()


def _override_view(cl, is_active_term):
    """2026-12: what the review page shows about the Registrar enrollment override."""
    if not cl:
        return None
    from website.checkin import service as _cs
    soft, hard = _cs.override_status(cl, defer_payment=True) if not cl.get('ready') else ([], [])
    pay = _cs.payment_item(cl) if not cl.get('ready') else None
    return {'allowed': bool(is_active_term) and _cs.can_override(session.get('user_role'), cl),
            'incomplete': soft, 'not_overridable': hard, 'record': cl.get('override'), 'payment': pay,
            'registrar_only': session.get('user_role') not in _cs.OVERRIDE_ROLES,
            'min_reason': _cs.OVERRIDE_REASON_MIN}


# --- NEW ROUTE FOR HANDLING APPROVAL CHECKBOXES ---
@auth.route('/admin/enrollment/<int:applicant_id>/toggle-approval', methods=['POST'])
def admin_toggle_enrollment_approval(applicant_id):
    """Old checkbox endpoint, kept for compatibility. Phase 5: it records the
    matching checklist line through the checklist service, which enforces who may
    approve it (Accounting clearance: accounting/admin; Dean/President: as configured)."""
    if session.get('user_role') not in ['admin', 'registrar', 'accounting']:
        return jsonify({"success": False, "message": "Unauthorized"}), 401
    data = request.get_json(silent=True) or {}
    code = {'accounting': 'payment', 'dean': 'dean', 'president': 'president'}.get(data.get('role'))
    if not code or not data.get('term_id'):
        return jsonify({"success": False, "message": "Missing or invalid role or term ID."}), 400
    from website import db as _db
    from website.checkin import service as checkin_service
    try:
        if data.get('status'):
            checkin_service.approve_item(_checkin_actor(), applicant_id, data['term_id'], code, data.get('notes'))
        else:
            checkin_service.revoke_item(_checkin_actor(), applicant_id, data['term_id'], code, data.get('reason'))
        _db.session.commit()
    except checkin_service.CheckinError as e:
        _db.session.rollback()
        return jsonify({"success": False, "message": ' '.join(e.messages)}), 400
    return jsonify({"success": True, "message": "Approval %s for this term." % ('recorded' if data.get('status') else 'revoked')})
# --- END NEW ROUTE ---

def _checkin_actor():
    from website.curriculum.service import Actor
    return Actor(session.get('user_name'), session.get('user_role'))


def _check_in_json(applicant_id, term_id, manual_section_id=None):
    """Phase 5: run one registrar check-in and answer the review page / status menus in JSON."""
    from website import db as _db
    from website.checkin import service as checkin_service
    from website.checkin.routes import notify_enrolled
    try:
        res = checkin_service.check_in(_checkin_actor(), applicant_id, term_id, manual_section_id)
        _db.session.commit()
    except checkin_service.CheckinError as e:
        _db.session.rollback()
        return jsonify({"success": False, "message": ' '.join(e.messages)}), 400
    except Exception as e:
        _db.session.rollback()
        traceback.print_exc()
        msgs = getattr(e, 'messages', None)
        return jsonify({"success": False, "message": "The check-in could not be completed and nothing was changed: "
                        + (' '.join(msgs) if msgs else str(e))}), 500
    notify_enrolled(res)
    msg = f"{res['name']} is checked in and officially enrolled. Control No. {res['control_number']}."
    if res['new_id']:
        msg += f" New ID: {res['new_id']} assigned."
    out = {"success": True, "message": msg + res['fee_note'], "reload": True}
    if res.get('form_id'):
        out['redirect'] = url_for('registration.print_form', form_id=res['form_id'])
    return jsonify(out)


def _sync_section_seats(cursor, section_ids):
    """sections.current_students (cached seat count) of the sections a status change touches."""
    for sid in section_ids:
        cursor.execute("UPDATE sections s SET s.current_students = (SELECT COUNT(*) FROM applicants a WHERE a.section_id = s.id "
                       "AND a.application_status IN ('Enrolling', 'Enrolled')) WHERE s.id = %s", (sid,))


@auth.route('/admin/enrollment/<int:applicant_id>/action', methods=['POST'])
def admin_enrollment_action(applicant_id):
    # 1. Security Check: Restrict to authorized roles
    if session.get('user_role') not in ['admin', 'registrar']:
        return jsonify({"success": False, "message": "Unauthorized"}), 401
    
    data = request.get_json()
    action = data.get('action') # 'approve', 'reject', or 'drop'
    rejection_reason = data.get('reason')
    academic_term_id = data.get('term_id')
    
    # Clean manual_section_id (Ensures empty strings/None are handled for MySQL INT column)
    manual_section_id = data.get('manual_section_id')
    if manual_section_id == "" or manual_section_id == "None" or manual_section_id is None:
        manual_section_id = None

    if action not in ('approve', 'reject', 'drop') or not academic_term_id:
        return jsonify({"success": False, "message": "Invalid action or missing term ID."}), 400

    # Phase 5: 'approve' is the registrar check-in. It enforces the approval
    # checklist on the server and runs the enrollment steps in one transaction.
    if action == 'approve':
        return _check_in_json(applicant_id, academic_term_id, manual_section_id)
    if action == 'reject':
        # 2026-12 (D): a returned enrollment goes back to 'Eligible for Enrollment' (it used to be
        # set back to 'Enrolling', so the student never left the queue). One transaction:
        # status, reason, seat release, registration form reopened, audit.
        from website import db as _db
        from website.checkin import service as checkin_service
        try:
            res = checkin_service.return_enrollment(_checkin_actor(), applicant_id, academic_term_id, rejection_reason)
            _db.session.commit()
        except checkin_service.CheckinError as e:
            _db.session.rollback()
            return jsonify({"success": False, "message": ' '.join(e.messages)}), 400
        except Exception as e:
            _db.session.rollback()
            traceback.print_exc()
            return jsonify({"success": False, "message": "The enrollment could not be returned and nothing was changed: %s" % e}), 500
        try:
            from website.enrollment_status import ELIGIBLE
            if res.get('email'):
                send_application_status_email(res['email'], res['name'], ELIGIBLE, applicant_id)
        except Exception as err:     # noqa: BLE001 - a mail problem never undoes the return
            print(f"[WARN] return e-mail not sent for applicant {applicant_id}: {err}")
        msg = "Enrollment returned to the student (now Eligible for Enrollment). The reason is shown on their status page."
        if res['regform_reopened']:
            msg += " The registration form was reopened; finalize it again before the check-in."
        return jsonify({"success": True, "message": msg, "reload": True})

    conn = None
    cursor = None
    try:
        conn = get_db_connection()
        cursor = conn.cursor(dictionary=True)

        cursor.execute("SELECT id FROM academic_terms WHERE id = %s", (academic_term_id,))
        if not cursor.fetchone():
            return jsonify({"success": False, "message": "Academic term not found."}), 400

        # 2. Fetch the student's CURRENT data (Includes levels set by student during re-enrollment)
        cursor.execute("""
            SELECT student_user_id, first_name, last_name, email_address, 
                   program_choice, enrollment_year_level, enrollment_semester, 
                   enrollment_student_type, section_id, old_student_id, 
                   control_number, academic_year, permanent_address_city_municipality,
                   admin_notes
            FROM applicants WHERE applicant_id = %s
        """, (applicant_id,))
        app_data = cursor.fetchone()

        if not app_data:
            return jsonify({"success": False, "message": "Application not found."}), 404
        
        student_user_id = app_data['student_user_id']
        generated_id_msg = "" 
        fee_msg = ""

        # ==========================================
        # ACTION: DROP
        # ==========================================
        if action == 'drop':
            new_status_record = 'Dropped'
            # 2026-12-H (CR-4): keep the state right before the drop (same transaction), so it can be undone
            from website.admin_tools import status_undo
            _why = status_undo.reason_error('Dropped', rejection_reason)
            if _why:
                return jsonify({"success": False, "message": _why}), 400
            snap = status_undo.capture(cursor, [applicant_id], 'Dropped', session.get('user_name'), session.get('user_role'),
                                       rejection_reason, record_term_id=academic_term_id)
            if not snap['ids']:
                conn.rollback()
                return jsonify({"success": False, "message": "This student is already Dropped. Nothing was changed."}), 409
            cursor.execute("UPDATE applicants SET application_status = 'Dropped', last_updated_at = NOW() WHERE applicant_id = %s", (applicant_id,))
            _sync_section_seats(cursor, snap['sections'])
        
        # (2026-12: 'reject' is handled above by checkin.service.return_enrollment)

        # 3. Update the Official Term Record (History)
        # P1-06: upsert, so a term record always exists after a registrar decision.
        # (The plain UPDATE silently did nothing when no checklist box had been
        # ticked for the term, leaving no per-term enrollment history.)
        cursor.execute("""
            INSERT INTO student_enrollment_records
                (student_user_id, academic_term_id, year_level, enrollment_semester, enrollment_status)
            VALUES (%s, %s, %s, %s, %s)
            ON DUPLICATE KEY UPDATE
                enrollment_status = VALUES(enrollment_status),
                year_level = COALESCE(VALUES(year_level), year_level),
                enrollment_semester = COALESCE(VALUES(enrollment_semester), enrollment_semester)
        """, (student_user_id, academic_term_id, app_data.get('enrollment_year_level'),
              app_data.get('enrollment_semester'), new_status_record))

        conn.commit()
        
        # 4. Notify Student via Email (Asynchronous call recommended if setup)
        applicant_name = f"{app_data['first_name']} {app_data['last_name']}"
        send_application_status_email(app_data['email_address'], applicant_name, new_status_record, applicant_id)
        
        return jsonify({
            "success": True, 
            "message": f"Action '{action}' processed.{generated_id_msg}{fee_msg}",
            "reload": True
        })

    except Exception as e:
        if conn: conn.rollback()
        print(f"CRITICAL ERROR in admin_enrollment_action: {e}")
        return jsonify({"success": False, "message": f"Server Error: {str(e)}"}), 500
    finally:
        if cursor: cursor.close()
        if conn: conn.close()

# NEW: Admin Document Upload Route
@auth.route('/admin/enrollment/<int:applicant_id>/upload-doc', methods=['POST'])
def admin_upload_enrollment_doc(applicant_id):
    if session.get('user_role') not in ['admin', 'registrar']:
        return jsonify({"success": False, "message": "Unauthorized"}), 401

    doc_type = request.form.get('doc_type')
    file_storage = request.files.get('file')

    if not doc_type or not file_storage or not file_storage.filename:
        return jsonify({"success": False, "message": "Missing document type or file."}), 400

    # CORRECTED: This map now points to the correct, prefixed DB columns from your schema.
    doc_map = {
        # 2026-11 audit (Phase 5): staff can also replace the admission documents
        'diploma': ('shs_diploma', 'SHS Diploma / Good Moral'),
        'card': ('shs_card', 'SHS Card / Brgy. Certificate'),
        'birth_cert': ('birth_certificate', 'PSA Birth Certificate'),
        'shs_card': ('enrollment_shs_card', 'Form 138 (SHS Card)'),
        'shs_diploma': ('enrollment_shs_diploma', 'SHS Diploma'),
        'good_moral': ('enrollment_good_moral', 'Good Moral Cert.'),
        'psa_birth': ('enrollment_psa_birth', 'PSA Birth Cert.'),
        'photos_2x2': ('enrollment_photos_2x2', '2x2 Photos'),
        'entrance_fee_proof': ('enrollment_entrance_fee_proof', 'Entrance Fee Proof'),
        'voters_id': ('enrollment_voters_id', "Voter's ID"),
        'cbs': ('enrollment_cbs', 'Verified CBS'),
        'brgy_cert': ('enrollment_brgy_cert', 'Brgy. Certification')
    }

    if doc_type not in doc_map:
        return jsonify({"success": False, "message": "Invalid document type."}), 400

    db_prefix, doc_desc = doc_map[doc_type]
    
    file_data, filename, mimetype, error = process_uploaded_file(file_storage, doc_desc, max_size_mb=5)
    if error:
        return jsonify({"success": False, "message": error}), 400

    conn = None
    cursor = None
    try:
        conn = get_db_connection()
        if not conn:
            return jsonify({"success": False, "message": "Database connection error."}), 500
        
        cursor = conn.cursor(dictionary=True)

        # 2026-11 audit (Phase 5): the replaced file is kept in document_history
        from website.documents import DOCUMENTS, replace_document
        key = next((k for k, v in DOCUMENTS.items() if v[0] == db_prefix), None)
        replaced = replace_document(cursor, applicant_id, key, file_data, filename, mimetype,
                                    session.get('user_name'), session.get('user_role'))
        conn.commit()
        _audit_enrollment_change('document_replace' if replaced else 'document_upload', applicant_id,
                                 {'document': doc_desc, 'filename': filename, 'previous_kept': replaced})
        
        return jsonify({"success": True, "message": f"'{doc_desc}' {'replaced (previous file kept in the history)' if replaced else 'uploaded'} successfully."})

    except Exception as e:
        if conn: conn.rollback()
        print(f"Error uploading document for applicant {applicant_id}: {e}")
        traceback.print_exc()
        return jsonify({"success": False, "message": "Server error during file upload."}), 500
    finally:
        if cursor: cursor.close()
        if conn and conn.is_connected(): conn.close()


@auth.route('/admin/application/<int:applicant_id>/permit-details', methods=['POST'])
def admin_save_permit_details(applicant_id):
    if session.get('user_role') not in ['admin', 'registrar']: return jsonify({"success": False, "message": "Unauthorized"}), 401
    
    form_permit_exam_date = request.form.get('permit_exam_date')
    form_permit_exam_time = request.form.get('permit_exam_time')
    form_permit_testing_room = request.form.get('permit_testing_room')

    conn = None; cursor = None
    
    try:
        conn = get_db_connection()
        if not conn: return jsonify({"success": False, "message": "Database connection error"}), 500
        
        cursor = conn.cursor(dictionary=True)
        cursor.execute("SELECT applicant_id, old_student_id, control_number FROM applicants WHERE applicant_id = %s", (applicant_id,))
        application = cursor.fetchone()

        if not application:
            return jsonify({"success": False, "message": "Application not found."}), 404

        permit_exam_date_to_db = None
        if form_permit_exam_date and form_permit_exam_date.strip():
            try: 
                permit_exam_date_to_db = datetime.datetime.strptime(form_permit_exam_date, '%Y-%m-%d').date()
            except ValueError: 
                return jsonify({"success": False, "message": "Invalid date format for exam date. Use YYYY-MM-DD."}), 400
        
        # When saving/updating permit details (i.e., rescheduling), reset exam_status to NULL
        cursor.execute("""
            UPDATE applicants 
            SET permit_exam_date=%s, permit_exam_time=%s, permit_testing_room=%s, exam_status=NULL, last_updated_at=NOW() 
            WHERE applicant_id=%s
        """, (
            permit_exam_date_to_db,
            form_permit_exam_time.strip() if form_permit_exam_time else None, 
            form_permit_testing_room.strip() if form_permit_testing_room else None, 
            applicant_id
        ))
        conn.commit()
        
        display_id = application.get('old_student_id') or application.get('control_number') or f"App #{applicant_id}"

        if cursor.rowcount > 0: 
            cursor.execute("SELECT permit_control_no FROM applicants WHERE applicant_id = %s", (applicant_id,))
            current_pcn_data = cursor.fetchone()
            current_pcn = current_pcn_data['permit_control_no'] if current_pcn_data else None

            saved_data = {
                "permit_control_no": current_pcn,
                "permit_exam_date": str(permit_exam_date_to_db) if permit_exam_date_to_db else None,
                "permit_exam_time": form_permit_exam_time.strip() if form_permit_exam_time else None,
                "permit_testing_room": form_permit_testing_room.strip() if form_permit_testing_room else None
            }
            return jsonify({"success": True, "message": f"Permit details for {display_id} saved and exam status reset.", "data": saved_data })

        cursor.execute("SELECT COUNT(*) as count FROM applicants WHERE applicant_id = %s", (applicant_id,))
        check_app_exists = cursor.fetchone()
        if check_app_exists and check_app_exists['count'] > 0:
             return jsonify({"success": True, "message": "Permit details saved (no change detected)."})
        
        return jsonify({"success": False, "message": "Application not found during update attempt."}), 404
    except Exception as e:
        print(f"Error saving permit details for {applicant_id}: {e}"); traceback.print_exc()
        return jsonify({"success": False, "message": "Server error saving permit details."}), 500
    finally:
        if cursor: cursor.close()
        if conn and conn.is_connected(): conn.close()


@auth.route('/admin/application/<int:applicant_id>/update-ids', methods=['POST'])
def admin_update_application_ids(applicant_id):
    if session.get('user_role') not in ['admin', 'registrar'] and not session.get('is_superadmin'):
        return jsonify({"success": False, "message": "Unauthorized"}), 401
    
    old_student_id = (request.form.get('old_student_id') or '').strip().upper() or None
    control_number = (request.form.get('control_number') or '').strip() or None
    # 2026-12 QA (F-03): a blank or missing field means "no change". An empty POST (stale
    # tab, double click, script) used to wipe the student number of an enrolled student.
    if not old_student_id and not control_number:
        return jsonify({"success": False, "message": "Nothing to save: enter a Student ID or a Control Number."}), 400

    if old_student_id and not _valid_student_id(old_student_id):
        return jsonify({"success": False, "message": STUDENT_ID_RULE}), 400

    conn = None
    cursor = None
    try:
        conn = get_db_connection()
        if not conn:
            return jsonify({"success": False, "message": "Database connection error."}), 500
        
        cursor = conn.cursor(dictionary=True)
        
        cursor.execute(
            "SELECT applicant_id, student_user_id, old_student_id, control_number FROM applicants WHERE applicant_id = %s",
            (applicant_id,)
        )
        app_data = cursor.fetchone()
        if not app_data:
            return jsonify({"success": False, "message": "Application not found."}), 404

        student_user_id = app_data.get('student_user_id')
        if not old_student_id:
            old_student_id = app_data.get('old_student_id')     # F-03: blank keeps the current value
        if not control_number:
            control_number = app_data.get('control_number')

        # Security check: If a new old_student_id is provided, check if it's already in use by
        # another student account (other applications of the same student are allowed).
        if old_student_id:
            if student_user_id:
                cursor.execute(
                    "SELECT id FROM student_users WHERE old_student_id = %s AND id <> %s LIMIT 1",
                    (old_student_id, student_user_id)
                )
                if cursor.fetchone():
                    return jsonify({"success": False, "message": f"The ID '{old_student_id}' is already in use by another student."}), 409
            cursor.execute(
                "SELECT applicant_id FROM applicants WHERE old_student_id = %s AND applicant_id <> %s "
                "AND (student_user_id IS NULL OR student_user_id <> %s) LIMIT 1",
                (old_student_id, applicant_id, student_user_id or 0)
            )
            if cursor.fetchone():
                return jsonify({"success": False, "message": f"The ID '{old_student_id}' is already in use by another student."}), 409

        # Update applicants table (works even before a student account is linked)
        cursor.execute("""
            UPDATE applicants 
            SET old_student_id = %s, control_number = %s, last_updated_at = NOW() 
            WHERE applicant_id = %s
        """, (old_student_id, control_number, applicant_id))
        
        # Update the linked student account, when there is one
        if student_user_id:
            cursor.execute("""
                UPDATE student_users
                SET old_student_id = %s, updated_at = NOW()
                WHERE id = %s
            """, (old_student_id, student_user_id))
        
        conn.commit()

        _audit_enrollment_change('edit_student_ids', applicant_id, {
            'before': {
                'old_student_id': app_data.get('old_student_id'),
                'control_number': app_data.get('control_number'),
            },
            'after': {
                'old_student_id': old_student_id,
                'control_number': control_number,
            },
        })
        
        return jsonify({"success": True, "message": "Student IDs updated successfully."})

    except mysql.connector.Error as err:
        if conn: conn.rollback()
        print(f"DB Error updating IDs for applicant {applicant_id}: {err}")
        traceback.print_exc()
        return jsonify({"success": False, "message": f"Database error: {err.msg}"}), 500
    except Exception as e:
        if conn: conn.rollback()
        print(f"Error updating IDs for applicant {applicant_id}: {e}")
        traceback.print_exc()
        return jsonify({"success": False, "message": "A server error occurred."}), 500
    finally:
        if cursor: cursor.close()
        if conn and conn.is_connected(): conn.close()

# ----------------- NEW: ADMIN GRADES MANAGEMENT SECTION -----------------
@auth.route('/admin/grades/<int:student_user_id>')
def admin_manage_grades_page(student_user_id):
    if session.get('user_role') not in ['admin', 'registrar']:   # OSA / Guidance: no grades
        return redirect(url_for('auth.admin'))

    conn = None
    cursor = None
    try:
        conn = get_db_connection()
        if not conn:
            flash("Database connection error.", "danger")
            return redirect(url_for('auth.admin_enrolled_applications'))

        cursor = conn.cursor(dictionary=True)
        
        # 1. Get Student Info
        cursor.execute("""
            SELECT 
                u.id as student_user_id, u.old_student_id, 
                a.first_name, a.last_name, a.program_choice, p.program_id, 
                a.academic_year, a.application_status, a.control_number,
                a.enrollment_year_level, a.enrollment_semester
            FROM student_users u
            JOIN applicants a ON u.id = a.student_user_id
            JOIN programs p ON a.program_choice = p.title
            WHERE u.id = %s
            ORDER BY a.submitted_at DESC
            LIMIT 1
        """, (student_user_id,))
        student = cursor.fetchone()

        if not student:
            flash("Student not found or has no application.", "warning")
            return redirect(url_for('auth.admin_enrolled_applications'))

        # 2. Get all subjects for the student's program
        cursor.execute("""
            SELECT s.id, s.subject_code, s.subject_title, s.units, s.year_level, s.semester, s.prerequisite_subject_id, 
                   p.subject_code as prerequisite_code 
            FROM subjects s
            LEFT JOIN subjects p ON s.prerequisite_subject_id = p.id
            WHERE s.program_id = %s 
            ORDER BY s.year_level, s.semester, s.subject_code
        """, (student['program_id'],))
        all_subjects = cursor.fetchall()

        # 3. Get existing grades (Updated to include percentage)
        cursor.execute("""
            SELECT subject_id, grade, percentage, remarks, academic_year, semester 
            FROM student_grades 
            WHERE student_user_id = %s
        """, (student_user_id,))
        grades_list = cursor.fetchall()
        
        # Map grades by subject_id for easy lookup in template
        student_grades = {grade['subject_id']: grade for grade in grades_list}
        
        # 4. Determine academic status
        student_academic_status, failed_or_incomplete_ids = _get_student_status_and_failed_subjects(cursor, student_user_id)
        
        # 5. Get student's current term context
        student_current_year = None
        student_current_sem = None
        if student.get('enrollment_year_level') and student.get('enrollment_semester'):
            year_map = {'1st Year': 1, '2nd Year': 2, '3rd Year': 3, '4th Year': 4, '5th Year': 5}
            sem_map = {'1st Semester': 1, '2nd Semester': 2, 'Summer': 3, 'Summer / Midyear': 3}
            student_current_year = year_map.get(student['enrollment_year_level'])
            student_current_sem = sem_map.get(student['enrollment_semester'])

        # 6. Calculate Subject Availability
        subject_id_to_code_map = {s['id']: s['subject_code'] for s in all_subjects}
        disabled_subjects_info = {}
        for subject in all_subjects:
            prereq_id = subject.get('prerequisite_subject_id')
            subject_year = subject.get('year_level')
            subject_sem = subject.get('semester')
            is_disabled = False
            reason = ""

            if prereq_id and prereq_id in failed_or_incomplete_ids:
                prereq_code = subject_id_to_code_map.get(prereq_id, 'Unknown')
                is_disabled = True
                reason = f"Prerequisite '{prereq_code}' is Failed or Incomplete."

            if not is_disabled and student_current_year is not None and student_current_sem is not None:
                if subject_year > student_current_year:
                    is_disabled = True
                    reason = "Subject is for a higher year level."
                elif subject_year == student_current_year and subject_sem > student_current_sem:
                    is_disabled = True
                    reason = "Subject is for a later semester in the current year."
            
            if is_disabled:
                disabled_subjects_info[subject['id']] = reason

        # 7. Organize subjects by Year and Semester
        subjects_by_year = {}
        for subject in all_subjects:
            year = subject['year_level']
            semester = subject['semester']
            if year not in subjects_by_year:
                subjects_by_year[year] = {}
            if semester not in subjects_by_year[year]:
                subjects_by_year[year][semester] = []
            subjects_by_year[year][semester].append(subject)

        # 8. Fetch Max Units Allowed
        max_units_allowed = 26 
        if student.get('academic_year') and student.get('enrollment_semester'):
             cursor.execute("SELECT max_units FROM academic_terms WHERE year_name = %s AND semester = %s", 
                            (student['academic_year'], student['enrollment_semester']))
             term_data = cursor.fetchone()
             if term_data:
                 max_units_allowed = term_data['max_units']

        _, stats = _get_all_applications_and_stats()

        return render_template('admin_manage_grades.html', 
                               student=student, 
                               subjects_by_year=subjects_by_year, 
                               student_grades=student_grades,
                               stats=stats,
                               student_academic_status=student_academic_status,
                               disabled_subjects_info=disabled_subjects_info,
                               active_school_year=student.get('academic_year'),
                               max_units_allowed=max_units_allowed, 
                               # OSA (and any future read-only staff role) can view
                               # grades and export/print, but never edit them.
                               can_edit_grades=session.get('user_role') in ['admin', 'registrar'],
                               active_page='enrolling')
    except Exception as e:
        flash(f"Error loading grades page: {e}", "danger")
        traceback.print_exc()
        return redirect(url_for('auth.admin_enrolling_applications'))
    finally:
        if cursor: cursor.close()
        if conn and conn.is_connected(): conn.close()
        
@auth.route('/admin/application/<int:applicant_id>/update-level-section', methods=['POST'])
def admin_update_student_level_section(applicant_id):
    # 1. Check Permissions
    if session.get('user_role') not in ['admin', 'registrar']:
        return jsonify({"success": False, "message": "Unauthorized"}), 401

    # 2. Get Data
    new_program = request.form.get('program_choice') # <-- Capture Program
    new_year_level = request.form.get('year_level')
    new_section_id = request.form.get('section_id')

    if not new_year_level or not new_section_id or not new_program:
        return jsonify({"success": False, "message": "Program, Year Level and Section are required."}), 400

    conn = None
    cursor = None
    try:
        conn = get_db_connection()
        cursor = conn.cursor(dictionary=True)

        # 2026-11 audit (4.2): the section must be of the student's (new) program and year level
        from website.sections.year_rules import assert_section_allowed, SectionRuleError
        try:
            assert_section_allowed(cursor, new_section_id, new_year_level, program_title=new_program)
        except SectionRuleError as e:
            return jsonify({"success": False, "message": str(e)}), 400
        cursor.execute("SELECT enrollment_year_level, section_id, program_choice FROM applicants WHERE applicant_id = %s", (applicant_id,))
        _before = cursor.fetchone()

        # 3. Update Database
        # We update program_choice, year level, section_id, and ensure is_section_permanent is True (since admin set it manually)
        cursor.execute("""
            UPDATE applicants 
            SET program_choice = %s,
                enrollment_year_level = %s, 
                section_id = %s, 
                is_section_permanent = TRUE,
                last_updated_at = NOW()
            WHERE applicant_id = %s
        """, (new_program, new_year_level, new_section_id, applicant_id))
        
        conn.commit()
        
        _audit_enrollment_change('placement_change', applicant_id,
                                 {'before': _before, 'after': {'program_choice': new_program, 'year_level': new_year_level,
                                                               'section_id': new_section_id}})

        # Get Section Name for response message
        cursor.execute("SELECT section_name FROM sections WHERE id = %s", (new_section_id,))
        sec_res = cursor.fetchone()
        sec_name = sec_res['section_name'] if sec_res else "Unknown"

        return jsonify({
            "success": True, 
            "message": f"Student placement updated: {new_program} / {new_year_level} / Section {sec_name}."
        })

    except Exception as e:
        print(f"Error updating level/section: {e}")
        return jsonify({"success": False, "message": "Server error."}), 500
    finally:
        if cursor: cursor.close()
        if conn: conn.close()



@auth.route('/admin/application/<int:applicant_id>/notes', methods=['POST', 'GET'])
def admin_save_application_notes(applicant_id):
    if session.get('user_role') not in ['admin', 'registrar'] and not session.get('is_superadmin'):
        return jsonify({"success": False, "message": "Unauthorized"}), 401
    
    conn = None; cursor = None
    try:
        conn = get_db_connection()
        if not conn: return jsonify({"success": False, "message": "Database connection error"}), 500
        
        if request.method == 'GET':
            cursor = conn.cursor(dictionary=True)
            cursor.execute("SELECT admin_notes FROM applicants WHERE applicant_id = %s", (applicant_id,))
            result = cursor.fetchone()
            if result:
                return jsonify({"success": True, "notes": result.get('admin_notes') or ""})
            return jsonify({"success": False, "message": "Application not found."}), 404

        if request.method == 'POST':
            data = request.get_json()
            if not isinstance(data, dict):
                return jsonify({"success": False, "message": "Invalid JSON format."}), 400
            notes = data.get('notes', '')

            # 1. Update the note in database
            cursor = conn.cursor()
            cursor.execute("UPDATE applicants SET admin_notes = %s, last_updated_at = NOW() WHERE applicant_id = %s", (notes, applicant_id))
            conn.commit()
            
            rows_affected = cursor.rowcount
            cursor.close() # Close this cursor before opening another

            # 2. Handle Email Notification (if enabled and note is not empty)
            email_sent_msg = ""
            if _is_email_trigger_enabled('email_trigger_notes') and notes.strip():
                cursor = conn.cursor(dictionary=True)
                cursor.execute("SELECT email_address, first_name, last_name, old_student_id, control_number FROM applicants WHERE applicant_id = %s", (applicant_id,))
                student = cursor.fetchone()
                cursor.close()
                
                if student and student['email_address']:
                    subject = "Update on Your Application: New Admin Note"
                    body = f"""
                    <p>Dear {student['first_name']} {student['last_name']},</p>
                    <p>An administrator has updated the notes on your application:</p>
                    <blockquote style="background-color: #f3f4f6; padding: 15px; border-left: 4px solid #4f46e5; margin: 10px 0;">
                        {notes}
                    </blockquote>
                    <p>Please log in to your student portal to view the full status of your application.</p>
                    """
                    if _send_email(subject, [student['email_address']], body):
                        email_sent_msg = " Email notification sent."
                    else:
                        email_sent_msg = " Email notification failed."

            # 3. Prepare response message (re-fetch ID if needed, or use passed ID)
            cursor = conn.cursor(dictionary=True)
            cursor.execute("SELECT old_student_id, control_number FROM applicants WHERE applicant_id = %s", (applicant_id,))
            app_ids = cursor.fetchone()
            display_id = app_ids['old_student_id'] if app_ids else (app_ids['control_number'] if app_ids else f"App #{applicant_id}")

            if rows_affected > 0: 
                return jsonify({"success": True, "message": f"Notes for {display_id} saved.{email_sent_msg}"})
            
            # Even if rowcount is 0 (same note saved), we return success
            return jsonify({"success": True, "message": f"Notes saved (no changes detected).{email_sent_msg}"})
            
    except Exception as e:
        print(f"Error handling notes for {applicant_id}: {e}"); traceback.print_exc()
        return jsonify({"success": False, "message": "Server error processing notes."}), 500
    finally:
        if cursor: cursor.close()
        if conn and conn.is_connected(): conn.close()

@auth.route('/admin/grades/<int:student_user_id>/save', methods=['POST'])
def admin_save_grades(student_user_id):
    if session.get('user_role') not in ['admin', 'registrar']:
        return jsonify({"success": False, "message": "Unauthorized"}), 401
    
    data = request.get_json()
    grades_to_save = data.get('grades')

    if not grades_to_save:
        return jsonify({"success": True, "message": "No grades to save."})

    conn = None
    cursor = None
    try:
        conn = get_db_connection()
        if not conn:
            return jsonify({"success": False, "message": "Database connection error."}), 500
        
        cursor = conn.cursor()
        
        # UPDATED SQL QUERY
        sql = """
            INSERT INTO student_grades (student_user_id, subject_id, grade, percentage, remarks, academic_year, semester, created_at, updated_at)
            VALUES (%s, %s, %s, %s, %s, %s, %s, NOW(), NOW())
            ON DUPLICATE KEY UPDATE 
                grade = VALUES(grade), 
                percentage = VALUES(percentage),
                remarks = VALUES(remarks),
                updated_at = NOW()
        """
        
        records_to_insert = []
        for grade_info in grades_to_save:
            grade_to_save = grade_info.get('grade') 
            
            # --- PERCENTAGE HANDLING ---
            percentage_to_save = grade_info.get('percentage')
            # Convert to None if empty string or None, otherwise ensure Int
            if percentage_to_save == '' or percentage_to_save is None:
                percentage_to_save = None
            else:
                try:
                    percentage_to_save = int(percentage_to_save)
                except:
                    percentage_to_save = None
            # ---------------------------

            remarks_to_save = grade_info.get('remarks')

            # Auto "Incomplete" Logic
            if grade_to_save is None and not remarks_to_save:
                remarks_to_save = 'Incomplete'
            if grade_to_save is not None and not remarks_to_save:
                remarks_to_save = 'Incomplete'
            
            db_grade_value = grade_to_save if grade_to_save is not None else 0.00
            
            # Ensure the order matches the SQL VALUES (%s...) above exactly
            records_to_insert.append((
                student_user_id,
                grade_info['subject_id'],
                db_grade_value,
                percentage_to_save, # <--- Passed here
                remarks_to_save,
                grade_info['academic_year'],
                grade_info['semester']
            ))

        cursor.executemany(sql, records_to_insert)
        conn.commit()
        
        return jsonify({"success": True, "message": f"{len(records_to_insert)} grade record(s) saved successfully."})

    except Exception as e:
        if conn: conn.rollback()
        print(f"Error saving grades for student {student_user_id}: {e}")
        traceback.print_exc()
        return jsonify({"success": False, "message": "A server error occurred while saving grades."}), 500
    finally:
        if cursor: cursor.close()
        if conn: conn.close()


# ----------------- GRADE EXPORT/IMPORT ROUTES -----------------

@auth.route('/admin/reports/generate-grade-sheet', methods=['POST'])
def admin_generate_grade_sheet():
    if session.get('user_role') not in ['admin', 'registrar']:
        return redirect(url_for('auth.admin'))

    # 1. Get Form Data
    section_id = request.form.get('section_id')
    subject_id = request.form.get('subject_id')
    instructor_name = request.form.get('instructor_name', 'TBA') 
    academic_year = request.form.get('academic_year')
    semester = request.form.get('semester')

    conn = get_db_connection()
    cursor = conn.cursor(dictionary=True)

    try:
        # 2. Fetch Metadata (Section Name, Subject Details)
        cursor.execute("SELECT section_name FROM sections WHERE id = %s", (section_id,))
        section_data = cursor.fetchone()
        section_name = section_data['section_name'] if section_data else "Unknown"

        cursor.execute("SELECT subject_code, subject_title, units FROM subjects WHERE id = %s", (subject_id,))
        subject_data = cursor.fetchone()
        
        # 3. Fetch Students and Grades (Including Percentage)
        query = """
            SELECT a.last_name, a.first_name, a.middle_name, sg.grade, sg.percentage, sg.remarks
            FROM applicants a
            JOIN student_users su ON a.student_user_id = su.id
            LEFT JOIN student_grades sg ON su.id = sg.student_user_id AND sg.subject_id = %s
            WHERE a.section_id = %s 
            AND a.application_status = 'Enrolled'
            ORDER BY a.sex ASC, a.last_name ASC
        """
        cursor.execute(query, (subject_id, section_id))
        students = cursor.fetchall()

        # 4. Setup Excel using OpenPyXL
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = "Report on Grades"

        # --- STYLING CONSTANTS ---
        thin_border = Border(left=Side(style='thin'), right=Side(style='thin'), top=Side(style='thin'), bottom=Side(style='thin'))
        center_align = Alignment(horizontal='center', vertical='center', wrap_text=True)
        left_align = Alignment(horizontal='left', vertical='center')
        bold_font = Font(bold=True, name='Arial', size=10)
        regular_font = Font(name='Arial', size=10)

        # --- HEADER ---
        ws.merge_cells('A1:K1')
        ws['A1'] = "PADRE GARCIA POLYTECHNIC COLLEGE"
        ws['A1'].font = Font(bold=True, size=14, name='Arial')
        ws['A1'].alignment = center_align
        
        ws.merge_cells('A2:K2')
        ws['A2'] = "Brgy. Castillo, Padre Garcia, Batangas"
        ws['A2'].alignment = center_align

        ws.merge_cells('A3:K3')
        ws['A3'] = "REPORT ON GRADES"
        ws['A3'].font = Font(bold=True, size=12)
        ws['A3'].alignment = center_align

        ws.merge_cells('A4:K4')
        ws['A4'] = "OVERALL GRADE"
        ws['A4'].font = Font(bold=True, size=12)
        ws['A4'].alignment = center_align

        # --- METADATA ROW ---
        ws['A6'] = "Name :"
        ws.merge_cells('B6:E6')
        ws['B6'] = instructor_name.upper()
        ws['B6'].font = bold_font
        ws['B6'].border = Border(bottom=Side(style='thin'))
        
        ws['F6'] = semester.upper()
        ws['F6'].alignment = center_align
        ws['F6'].border = Border(bottom=Side(style='thin'))
        
        ws['G6'] = "Semester / Academic Year:"
        ws.merge_cells('H6:J6')
        ws['H6'] = academic_year
        ws['H6'].border = Border(bottom=Side(style='thin'))
        ws['H6'].alignment = center_align

        ws['A7'] = "Course/Code:"
        ws.merge_cells('B7:E7')
        ws['B7'] = f"{subject_data['subject_code']} - {subject_data['subject_title']}"
        ws['B7'].font = bold_font
        ws['B7'].border = Border(bottom=Side(style='thin'))
        
        ws['J7'] = "Units:"
        ws['K7'] = subject_data['units']
        ws['K7'].alignment = center_align
        ws['K7'].border = Border(bottom=Side(style='thin'))

        ws['A8'] = "Course/Sec:"
        ws.merge_cells('B8:E8')
        ws['B8'] = section_name
        ws['B8'].font = bold_font
        ws['B8'].border = Border(bottom=Side(style='thin'))

        # --- TABLE COLUMNS SETUP ---
        ws['A10'] = "No"
        ws.merge_cells('B10:C10')
        ws['B10'] = "Name of Student"
        ws['D10'] = "PERCENTAGE"
        ws['E10'] = "GRADE POINT"
        
        ws['G10'] = "No"
        ws.merge_cells('H10:I10')
        ws['H10'] = "Name of Student"
        ws['J10'] = "PERCENTAGE"
        ws['K10'] = "GRADE POINT"

        for col in ['A', 'B', 'D', 'E', 'G', 'H', 'J', 'K']:
            cell = ws[f'{col}10']
            cell.border = thin_border
            cell.font = Font(bold=True, size=8)
            cell.alignment = center_align

        # --- FILLING STUDENT DATA ---
        row_start = 11
        max_rows_per_col = 30 
        
        for i, student in enumerate(students):
            if i < max_rows_per_col:
                curr = row_start + i
                c_no, c_name, c_perc, c_grade = 'A', 'B', 'D', 'E'
                ws.merge_cells(f'B{curr}:C{curr}')
            else:
                curr = row_start + (i - max_rows_per_col)
                c_no, c_name, c_perc, c_grade = 'G', 'H', 'J', 'K'
                ws.merge_cells(f'H{curr}:I{curr}')

            full_name = f"{student['last_name']}, {student['first_name']}"
            if student['middle_name']:
                full_name += f" {student['middle_name'][0]}."
            
            grade = student['grade']
            percentage = student['percentage']
            
            disp_grade = f"{grade:.2f}" if grade is not None and grade > 0 else ""
            disp_perc = str(percentage) if percentage else ""

            is_red = False
            if student['remarks'] == 'Failed' or (grade and grade > 3.0):
                is_red = True
            
            font_style = Font(color="FF0000") if is_red else regular_font

            ws[f'{c_no}{curr}'] = i + 1
            ws[f'{c_name}{curr}'] = full_name.upper()
            ws[f'{c_perc}{curr}'] = disp_perc
            ws[f'{c_grade}{curr}'] = disp_grade

            for c in [c_no, c_name, c_perc, c_grade]:
                cell = ws[f'{c}{curr}']
                cell.border = thin_border
                cell.font = regular_font
                cell.alignment = center_align
            
            ws[f'{c_name}{curr}'].alignment = Alignment(horizontal='left', vertical='center')
            
            if is_red:
                ws[f'{c_perc}{curr}'].font = font_style
                ws[f'{c_grade}{curr}'].font = font_style

        # --- FOOTER SIGNATORIES ---
        footer_row = row_start + max_rows_per_col + 2
        ws[f'A{footer_row}'] = "Prepared by:"
        ws[f'G{footer_row}'] = f"Date Submitted: {datetime.date.today().strftime('%B %d, %Y')}"
        
        sig_row = footer_row + 3
        
        ws.merge_cells(f'A{sig_row}:C{sig_row}')
        ws[f'A{sig_row}'] = instructor_name.upper()
        ws[f'A{sig_row}'].font = Font(bold=True, underline='single')
        ws[f'A{sig_row}'].alignment = center_align
        
        ws.merge_cells(f'A{sig_row+1}:C{sig_row+1}')
        ws[f'A{sig_row+1}'] = "Instructor"
        ws[f'A{sig_row+1}'].alignment = center_align

        ws[f'G{footer_row}'] = "Recommending Approval:"
        ws.merge_cells(f'G{sig_row}:I{sig_row}')
        ws[f'G{sig_row}'] = "_______________________"
        ws[f'G{sig_row}'].alignment = center_align
        
        ws.merge_cells(f'G{sig_row+1}:I{sig_row+1}')
        ws[f'G{sig_row+1}'] = "College Dean"
        ws[f'G{sig_row+1}'].alignment = center_align

        # Grading System Legend
        legend_row = sig_row + 4
        ws.merge_cells(f'A{legend_row}:K{legend_row+5}')
        legend_cell = ws[f'A{legend_row}']
        legend_cell.value = "GRADING SYSTEM\n1.00 - 96-100 Excellent  |  1.25 - 94-95 Very Good\n1.50 - 91-93 Very Good  |  1.75 - 88-90 Good\n2.00 - 85-87 Good  |  2.25 - 82-84 Good\n2.50 - 79-81 Satisfactory  |  2.75 - 76-78 Satisfactory\n3.00 - 75 Passing  |  5.00 - Failed\nINC - Incomplete  |  UD - Unofficially Dropped"
        legend_cell.font = Font(size=8)
        legend_cell.alignment = center_align
        legend_cell.border = Border(top=Side(style='medium'), bottom=Side(style='medium'), left=Side(style='medium'), right=Side(style='medium'))

        ws.column_dimensions['B'].width = 25
        ws.column_dimensions['H'].width = 25
        ws.column_dimensions['C'].width = 2
        ws.column_dimensions['I'].width = 2

        output = io.BytesIO()
        wb.save(output)
        output.seek(0)

        filename = f"Grades_{section_name.replace(' ', '_')}_{subject_data['subject_code']}.xlsx"
        return send_file(output, as_attachment=True, download_name=filename, 
                         mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")

    except Exception as e:
        print(f"Error generating excel: {e}")
        traceback.print_exc()
        flash("An error occurred generating the report.", "danger")
        return redirect(url_for('auth.admin_grade_reports'))
    finally:
        if cursor: cursor.close()
        if conn: conn.close()

@auth.route('/admin/grades/<int:student_user_id>/export')
def admin_export_grades(student_user_id):
    import pandas as pd  # perf phase 2: loaded only when this export/import runs
    if session.get('user_role') not in ['admin', 'registrar']:   # OSA / Guidance: no grades
        return redirect(url_for('auth.admin'))

    year_filter = request.args.get('year')
    semester_filter = request.args.get('semester')

    conn = None
    cursor = None
    try:
        conn = get_db_connection()
        cursor = conn.cursor(dictionary=True)

        # 1. Get Student Info
        cursor.execute("SELECT first_name, last_name FROM applicants WHERE student_user_id = %s", (student_user_id,))
        student = cursor.fetchone()
        student_name = f"{student['first_name']}_{student['last_name']}" if student else "Student"

        # 2. Get Program ID
        cursor.execute("""
            SELECT p.program_id 
            FROM student_users u
            JOIN applicants a ON u.id = a.student_user_id
            JOIN programs p ON a.program_choice = p.title
            WHERE u.id = %s
        """, (student_user_id,))
        program_data = cursor.fetchone()
        
        if not program_data:
            flash("Student program not found.", "danger")
            return redirect(request.referrer)

        # 3. Build Query - NOW INCLUDES PERCENTAGE
        base_query = """
            SELECT 
                s.subject_code AS 'Code',
                s.subject_title AS 'Subject Title',
                sg.percentage AS 'Percentage',
                sg.grade AS 'Grade'
            FROM subjects s
            LEFT JOIN student_grades sg ON s.id = sg.subject_id AND sg.student_user_id = %s
            WHERE s.program_id = %s
        """
        params = [student_user_id, program_data['program_id']]

        if year_filter and year_filter != 'all':
            base_query += " AND s.year_level = %s"
            params.append(year_filter)
        
        if semester_filter and semester_filter != 'all':
            base_query += " AND s.semester = %s"
            params.append(semester_filter)

        base_query += " ORDER BY s.year_level, s.semester, s.subject_code"

        cursor.execute(base_query, tuple(params))
        data = cursor.fetchall()

        # 4. Process Data
        for row in data:
            # Clean up Grade Point
            if row['Grade'] is None or row['Grade'] == 0.00:
                row['Grade'] = ""
            # Clean up Percentage
            if row['Percentage'] is None or row['Percentage'] == 0:
                row['Percentage'] = ""
        
        df = pd.DataFrame(data)

        # 5. Create Excel
        output = io.BytesIO()
        with pd.ExcelWriter(output, engine='openpyxl') as writer:
            df.to_excel(writer, index=False, sheet_name='Grades')
            
            worksheet = writer.sheets['Grades']
            for column_cells in worksheet.columns:
                length = max(len(str(cell.value)) if cell.value else 0 for cell in column_cells)
                worksheet.column_dimensions[column_cells[0].column_letter].width = length + 4

        output.seek(0)
        
        filter_suffix = ""
        if year_filter and year_filter != 'all': filter_suffix += f"_Y{year_filter}"
        if semester_filter and semester_filter != 'all': filter_suffix += f"_S{semester_filter}"

        filename = f"Grades_{student_name}{filter_suffix}.xlsx"
        
        return send_file(
            output,
            as_attachment=True,
            download_name=filename,
            mimetype='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'
        )

    except Exception as e:
        print(f"Export Error: {e}")
        traceback.print_exc()
        flash("Error exporting grades.", "danger")
        return redirect(request.referrer)
    finally:
        if cursor: cursor.close()
        if conn: conn.close()

@auth.route('/admin/reports/import-grade-sheet', methods=['POST'])
def admin_import_grade_sheet():
    if session.get('user_role') not in ['admin', 'registrar']:
        return redirect(url_for('auth.admin'))

    section_id = request.form.get('section_id')
    subject_id = request.form.get('subject_id')
    academic_year = request.form.get('academic_year')
    semester = request.form.get('semester')
    file = request.files.get('file')

    if not all([section_id, subject_id, file]):
        flash("Missing required fields or file.", "danger")
        return redirect(url_for('auth.admin_grade_reports'))

    updated_count = 0
    errors = []

    try:
        # 1. LOAD WORKBOOK WITH data_only=True
        # This tells openpyxl to ignore formulas (e.g. =SUM(A1:A5)) and read the 
        # last calculated value (e.g. 15) stored by Excel.
        # Required for linked cells or formula-based grades.
        wb = load_workbook(file, data_only=True)
        ws = wb.active 

        conn = get_db_connection()
        cursor = conn.cursor(dictionary=True)
        
        # Standard Layout: (Name Col, Percentage Col, Grade Col)
        # Left Side: Name=B(2), Perc=D(4), Grade=E(5)
        # Right Side: Name=H(8), Perc=J(10), Grade=K(11)
        layout_cols = [(2, 4, 5), (8, 10, 11)]
        
        # We start reading from row 11 based on the template structure
        for row_idx in range(11, 60): 
            for name_col, perc_col, grade_col in layout_cols:
                
                # --- A. READ NAME ---
                cell_name = ws.cell(row=row_idx, column=name_col).value
                if not cell_name or str(cell_name).strip() == "":
                    continue # Skip empty rows
                
                name_str = str(cell_name).strip()
                
                # Skip Headers/Garbage
                invalid_starts = ["NAME", "GRADE", "PERCENTAGE", "NO", ":", "."]
                if any(name_str.upper().startswith(x) for x in invalid_starts):
                    continue
                # Skip if name is just a number (row index)
                try:
                    float(name_str)
                    continue
                except ValueError:
                    pass

                # --- B. READ GRADE (With Flexible Column Logic) ---
                raw_grade = ws.cell(row=row_idx, column=grade_col).value
                raw_perc = ws.cell(row=row_idx, column=perc_col).value

                # FIX: Handle "Colon" layout (Name | : | Grade) shown in user screenshot
                # If we read a colon, assume the data is shifted one column to the right
                if str(raw_grade).strip() == ":":
                    raw_grade = ws.cell(row=row_idx, column=grade_col + 1).value
                
                if str(raw_perc).strip() == ":":
                    raw_perc = ws.cell(row=row_idx, column=perc_col + 1).value

                # --- C. VALIDATE EXCEL ERRORS ---
                # data_only=True returns strings like '#REF!' if formula failed
                excel_errors = ["#REF!", "#VALUE!", "#DIV/0!", "#NAME?", "#N/A", "#NUM!", "#NULL!"]
                if str(raw_grade) in excel_errors:
                    errors.append(f"Row {row_idx}: Grade for '{name_str}' has an Excel error ({raw_grade}). Please open file in Excel and fix formulas.")
                    continue

                # --- D. PROCESS NUMERIC VALUES ---
                grade_val = 0.00
                is_valid_grade = False

                if raw_grade is not None and str(raw_grade).strip() not in ["", "-"]:
                    try:
                        grade_val = float(raw_grade)
                        is_valid_grade = True
                    except (ValueError, TypeError):
                        # If value exists but isn't a number (and wasn't a colon/header), flag it
                        # errors.append(f"Row {row_idx}: Invalid grade '{raw_grade}' for {name_str}")
                        pass # Or ignore/treat as incomplete

                percentage_val = None
                try:
                    if raw_perc is not None and str(raw_perc).strip() not in ["", "-", ":"]:
                        percentage_val = int(float(raw_perc))
                except:
                    percentage_val = None

                # Only process if we found a valid name format
                if ',' not in name_str:
                    continue

                # --- E. SAVE TO DATABASE ---
                parts = name_str.split(',')
                last_name = parts[0].strip()
                # Handle cases like "DELA CRUZ, JUAN" vs "DELA CRUZ, JUAN JR."
                first_name_part = parts[1].strip().split(' ')[0] 

                # Find student in THIS section
                cursor.execute("""
                    SELECT a.student_user_id 
                    FROM applicants a
                    WHERE a.section_id = %s 
                    AND a.last_name LIKE %s 
                    AND a.first_name LIKE %s
                    AND a.application_status = 'Enrolled'
                    LIMIT 1
                """, (section_id, f"%{last_name}%", f"%{first_name_part}%"))
                
                student = cursor.fetchone()

                if student:
                    remarks = 'Passed'
                    if grade_val > 3.0: remarks = 'Failed'
                    elif grade_val == 0.0 or not is_valid_grade: remarks = 'Incomplete'
                    elif grade_val == 5.0: remarks = 'Failed'

                    cursor.execute("""
                        INSERT INTO student_grades (student_user_id, subject_id, grade, percentage, remarks, academic_year, semester, created_at, updated_at)
                        VALUES (%s, %s, %s, %s, %s, %s, %s, NOW(), NOW())
                        ON DUPLICATE KEY UPDATE 
                            grade = VALUES(grade), 
                            percentage = VALUES(percentage),
                            remarks = VALUES(remarks),
                            updated_at = NOW()
                    """, (student['student_user_id'], subject_id, grade_val, percentage_val, remarks, academic_year, semester))
                    updated_count += 1
                else:
                    # Optional: log students not found in DB
                    # errors.append(f"Student not found: {name_str}")
                    pass

        conn.commit()
        
        if updated_count > 0:
            flash(f"✅ Successfully imported/updated {updated_count} grades.", "success")
        else:
            flash("⚠️ No valid student grades were found to import.", "warning")

        if errors:
            # Show first 3 errors to avoid clutter
            error_html = "<br>".join(errors[:3])
            if len(errors) > 3: error_html += f"<br>...and {len(errors)-3} more issues."
            flash(f"Import completed with warnings:<br>{error_html}", "warning")

    except Exception as e:
        print(f"Import Error: {e}")
        import traceback
        traceback.print_exc()
        flash("An error occurred during import. Ensure the file is not corrupted.", "danger")
    finally:
        if cursor: cursor.close()
        if conn: conn.close()

    return redirect(url_for('auth.admin_grade_reports'))

@auth.route('/admin/grades/<int:student_user_id>/import', methods=['POST'])
def admin_import_grades(student_user_id):
    import pandas as pd  # perf phase 2: loaded only when this export/import runs
    if session.get('user_role') not in ['admin', 'registrar']:
        return jsonify({"success": False, "message": "Unauthorized"}), 401

    file = request.files.get('file')
    if not file or not file.filename.endswith(('.xlsx', '.xls')):
        return jsonify({"success": False, "message": "Invalid file. Please upload an Excel file."}), 400

    conn = None
    cursor = None
    try:
        df = pd.read_excel(file)
        df.columns = df.columns.str.strip()

        # Support flexible column names
        df.rename(columns={
            'Subject Code': 'Code', 
            'Subject Title': 'Subject Title',
            'Percentage': 'Percentage',
            'Grade': 'Grade'
        }, inplace=True)

        if 'Code' not in df.columns:
             return jsonify({"success": False, "message": "Invalid format. 'Code' column is missing."}), 400

        conn = get_db_connection()
        cursor = conn.cursor(dictionary=True)

        # 1. Get Program ID
        cursor.execute("""
            SELECT p.program_id 
            FROM student_users u
            JOIN applicants a ON u.id = a.student_user_id
            JOIN programs p ON a.program_choice = p.title
            WHERE u.id = %s
        """, (student_user_id,))
        program_data = cursor.fetchone()
        
        if not program_data:
            return jsonify({"success": False, "message": "Student program not found."}), 404
            
        program_id = program_data['program_id']

        # 2. Get Subject Map
        cursor.execute("SELECT id, subject_code, semester FROM subjects WHERE program_id = %s", (program_id,))
        subject_map = {row['subject_code'].strip().upper(): {'id': row['id'], 'sem_num': row['semester']} for row in cursor.fetchall()}

        # 3. Get Active Year
        active_term = _get_active_term()
        default_ay = active_term['year_name'] if active_term else '2025-2026'

        # UPDATED QUERY: Includes Percentage
        insert_query = """
            INSERT INTO student_grades (student_user_id, subject_id, grade, percentage, remarks, academic_year, semester, created_at, updated_at)
            VALUES (%s, %s, %s, %s, %s, %s, %s, NOW(), NOW())
            ON DUPLICATE KEY UPDATE 
                grade = VALUES(grade), 
                percentage = VALUES(percentage),
                remarks = VALUES(remarks),
                academic_year = VALUES(academic_year),
                semester = VALUES(semester),
                updated_at = NOW()
        """

        params_list = []

        for _, row in df.iterrows():
            code = str(row['Code']).strip().upper()
            
            if code in subject_map:
                subj_info = subject_map[code]
                subject_id = subj_info['id']
                
                # --- Parse Values ---
                raw_grade = row.get('Grade')
                raw_perc = row.get('Percentage')
                
                grade_to_save = 0.00
                perc_to_save = None
                remarks_to_save = ''

                # Percentage Logic
                if not pd.isna(raw_perc) and str(raw_perc).strip() != '':
                    try:
                        perc_to_save = int(float(raw_perc))
                    except:
                        perc_to_save = None

                # Grade Logic & Remarks
                if pd.isna(raw_grade) or str(raw_grade).strip() == '':
                    grade_to_save = 0.00
                    # Only clear remarks if both are empty
                    if perc_to_save is None:
                         remarks_to_save = '' 
                    else:
                         # If we have percentage but no grade, infer 'Incomplete' or calculate grade?
                         # For now, defaulting to Incomplete if grade is missing
                         remarks_to_save = 'Incomplete' 
                else:
                    try:
                        grade_val = float(raw_grade)
                        grade_to_save = grade_val
                        
                        if 1.0 <= grade_val <= 3.0: remarks_to_save = "Passed"
                        elif grade_val > 3.0: remarks_to_save = "Failed"
                        elif grade_val == 0.0: remarks_to_save = "Incomplete"
                        else: remarks_to_save = "Failed"

                    except ValueError:
                        grade_to_save = 0.00
                        remarks_to_save = str(raw_grade).strip()

                # Semester Context
                ay = default_ay
                sem_num = subj_info['sem_num']
                if sem_num == 1: sem_str = '1st Semester'
                elif sem_num == 2: sem_str = '2nd Semester'
                elif sem_num == 3: sem_str = 'Summer / Midyear'
                else: sem_str = '1st Semester'

                params_list.append((student_user_id, subject_id, grade_to_save, perc_to_save, remarks_to_save, ay, sem_str))

        if params_list:
            insert_cursor = conn.cursor()
            insert_cursor.executemany(insert_query, params_list)
            conn.commit()
            insert_cursor.close()

        return jsonify({"success": True, "message": "Grades imported successfully."})

    except Exception as e:
        print(f"Import Error: {e}")
        traceback.print_exc()
        return jsonify({"success": False, "message": f"Server error: {str(e)}"}), 500
    finally:
        if cursor: cursor.close()
        if conn: conn.close()

# ----------------- EXPORT APPLICATIONS LIST ROUTE -----------------
@auth.route('/admin/export-applications/<export_type>')
def admin_export_applications_list(export_type):
    import pandas as pd  # perf phase 2: loaded only when this export/import runs
    if session.get('user_role') not in ['admin', 'registrar']:
        return redirect(url_for('auth.admin'))

    conn = None
    cursor = None
    try:
        conn = get_db_connection()
        cursor = conn.cursor(dictionary=True)

        # Base Query
        query = """
            SELECT 
                COALESCE(old_student_id, control_number, CONCAT('App #', applicant_id)) AS `Student ID`,
                CONCAT(first_name, ' ', last_name) AS `Applicant Name`,
                program_choice AS `Program`,
                email_address AS `Email`,
                mobile_number AS `Mobile`,
                application_status AS `Status`,
                exam_status AS `Exam Status`,
                DATE_FORMAT(submitted_at, '%Y-%m-%d') AS `Date Submitted`
            FROM applicants
        """
        
        params = []
        where_clause = ""

        # Filtering Logic based on export_type
        if export_type == 'pending':
            where_clause = " WHERE application_status = 'Pending'"
        elif export_type == 'approved':
            # Approved but not yet scheduled
            where_clause = " WHERE application_status = 'Approved' AND (permit_exam_date IS NULL OR permit_exam_date = '')"
        elif export_type == 'scheduled':
            where_clause = """ 
                WHERE (application_status = 'Scheduled' 
                OR (application_status = 'Approved' AND permit_exam_date IS NOT NULL))
                AND (exam_status IS NULL OR exam_status != 'Not Taken')
            """
        elif export_type == 'not_taken':
            where_clause = " WHERE exam_status = 'Not Taken'"
        elif export_type == 'rejected':
            where_clause = " WHERE application_status = 'Rejected'"
        elif export_type == 'passed':
            where_clause = " WHERE application_status = 'Passed'"
        elif export_type == 'failed':
            where_clause = " WHERE application_status = 'Failed'"
        elif export_type == 'eligible': 
            where_clause = " WHERE application_status = 'Eligible for Enrollment'"
        elif export_type == 'enrolling':
            where_clause = " WHERE application_status = 'Enrolling'"
        elif export_type == 'enrolled':
            where_clause = " WHERE application_status = 'Enrolled'"
        elif export_type == 'dropped':
            where_clause = " WHERE application_status = 'Dropped'"
        elif export_type == 'not_enrolled':
            where_clause = " WHERE application_status = 'Not Enrolled'"
        elif export_type == 'all':
            where_clause = "" # No filter

        final_query = query + where_clause + " ORDER BY submitted_at DESC"
        
        cursor.execute(final_query, params)
        data = cursor.fetchall()

        if not data:
            flash("No records found to export.", "info")
            return redirect(request.referrer)

        # Create DataFrame
        df = pd.DataFrame(data)
        
        # Generate Excel
        output = io.BytesIO()
        with pd.ExcelWriter(output, engine='openpyxl') as writer:
            df.to_excel(writer, index=False, sheet_name='Applications')
            # Simple column width adjustment
            worksheet = writer.sheets['Applications']
            for column_cells in worksheet.columns:
                length = max(len(str(cell.value)) for cell in column_cells)
                worksheet.column_dimensions[column_cells[0].column_letter].width = length + 2

        output.seek(0)
        filename = f"List_{export_type.title()}_{datetime.datetime.now().strftime('%Y%m%d')}.xlsx"
        
        return send_file(
            output,
            as_attachment=True,
            download_name=filename,
            mimetype='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'
        )

    except Exception as e:
        print(f"Export List Error: {e}")
        traceback.print_exc()
        flash("An error occurred during export.", "danger")
        return redirect(request.referrer)
    finally:
        if cursor: cursor.close()
        if conn: conn.close()

# ----------------- ADMIN CONTENT MANAGEMENT -----------------
@auth.route('/admin/manage-content')
def admin_manage_content():
    if session.get('user_role') not in ['admin', 'registrar', 'secretary']: 
        return redirect(url_for('auth.admin'))
    _, stats = _get_all_applications_and_stats()
    return render_template('admin_manage_content.html', stats=stats, active_page='manage_content')

# --- Programs ---
@auth.route('/admin/manage-programs')
def admin_manage_programs():
    if session.get('user_role') not in ['admin', 'registrar','secretary']: return redirect(url_for('auth.admin'))
    _, stats = _get_all_applications_and_stats()
    programs = []
    conn = None
    cursor = None
    try:
        conn = get_db_connection()
        if conn:
            cursor = conn.cursor(dictionary=True)
            # ADDED: max_units to the SELECT query
            cursor.execute("SELECT program_id, title, description, hero_image_filename, max_units FROM programs ORDER BY title")
            programs = cursor.fetchall()
    except Exception as e:
        flash(f"Error fetching programs: {e}", "danger")
        traceback.print_exc()
    finally:
        if cursor: cursor.close()
        if conn and conn.is_connected(): conn.close()
    
    return render_template('admin_manage_programs.html', programs=programs, stats=stats, active_page='manage_programs')

@auth.route('/admin/manage-programs/import-curriculum', methods=['POST'])
def admin_import_curriculum():
    import pandas as pd  # perf phase 2: loaded only when this export/import runs
    if session.get('user_role') not in ['admin', 'registrar', 'secretary']:
        return redirect(url_for('auth.admin'))
    file = request.files.get('curriculum_file')
    if not file or not file.filename:
        flash('Please select an Excel file to import.', 'danger')
        return redirect(url_for('auth.admin_manage_programs'))

    conn = None
    cursor = None
    try:
        df = pd.read_excel(file)
        required_columns = ['PROGRAM_CODE', 'YEAR', 'SEMESTER', 'COURSE_CODE', 'COURSE_DESCRIPTION', 'UNITS']
        if not all(col in df.columns for col in required_columns):
            flash('The uploaded Excel file is missing one or more required columns. Please use the correct template.', 'danger')
            return redirect(url_for('auth.admin_manage_programs'))

        conn = get_db_connection()
        if not conn:
            flash('Database connection failed.', 'danger')
            return redirect(url_for('auth.admin_manage_programs'))

        cursor = conn.cursor()
        courses_added = 0
        errors = []
        for index, row in df.iterrows():
            program_code = str(row['PROGRAM_CODE']).strip()
            course_code = str(row['COURSE_CODE']).strip().upper()
            course_desc = str(row['COURSE_DESCRIPTION']).strip()

            # Match by program_code OR program_id (case-insensitive) so programs
            # created by either the admission or the faculty admin resolve to the same row.
            cursor.execute(
                "SELECT program_id FROM programs WHERE LOWER(program_code) = %s OR LOWER(program_id) = %s",
                (program_code.lower(), program_code.lower())
            )
            program = cursor.fetchone()
            if not program:
                errors.append(f"Row {index + 2}: Program '{program_code}' not found. Add it first.")
                continue

            program_id = program[0]
            cursor.execute("SELECT COUNT(*) FROM courses WHERE program_id = %s AND course_code = %s", (program_id, course_code))
            if cursor.fetchone()[0] > 0:
                continue

            cursor.execute(
                "INSERT INTO courses (program_id, year, semester, course_code, course_description, units) VALUES (%s, %s, %s, %s, %s, %s)",
                (program_id, int(row['YEAR']), int(row['SEMESTER']), course_code, course_desc, float(row['UNITS']))
            )
            courses_added += 1

            # SYNC to faculty + admission curriculum tables so both admins see the same data.
            # 1. program_courses -> admission program form & website program page
            cursor.execute("SELECT COUNT(*) FROM program_courses WHERE program_id = %s AND course_code = %s", (program_id, course_code))
            if cursor.fetchone()[0] == 0:
                cursor.execute(
                    "INSERT INTO program_courses (program_id, course_code, course_name, course_description) VALUES (%s, %s, %s, %s)",
                    (program_id, course_code, course_desc, course_desc)
                )
            # 2. subjects -> admission enrollment / grades / Manage Subjects
            cursor.execute(
                "SELECT COUNT(*) FROM subjects WHERE program_id = %s AND LOWER(subject_title) = %s",
                (program_id, course_desc.lower())
            )
            if cursor.fetchone()[0] == 0:
                cursor.execute(
                    "INSERT INTO subjects (program_id, subject_code, subject_title, units, semester, year_level) VALUES (%s, %s, %s, %s, %s, %s)",
                    (program_id, course_code, course_desc, float(row['UNITS']), int(row['SEMESTER']), int(row['YEAR']))
                )

        conn.commit()
        if courses_added > 0:
            flash(f'Successfully imported {courses_added} new courses.', 'success')
        else:
            flash('No new courses were imported (duplicates skipped).', 'warning')
        if errors:
            flash('<br>'.join(errors[:5]), 'danger')
    except Exception as e:
        if conn:
            conn.rollback()
        traceback.print_exc()
        flash(f'An error occurred while processing the file: {e}', 'danger')
    finally:
        if cursor:
            cursor.close()
        if conn and conn.is_connected():
            conn.close()
    return redirect(url_for('auth.admin_manage_programs'))

@auth.route('/admin/program/form', defaults={'program_id': None}, methods=['GET', 'POST'])
@auth.route('/admin/program/form/<program_id>', methods=['GET', 'POST'])
def admin_program_form(program_id):
    if session.get('user_role') not in ['admin', 'registrar', 'secretary']:  return redirect(url_for('auth.admin'))
    
    from .views import _get_program_details_from_db

    conn = None; cursor = None
    try:
        if request.method == 'POST':
            conn = get_db_connection()
            if not conn:
                flash("Database connection failed.", "danger")
                return redirect(url_for('auth.admin_manage_programs'))
            
            cursor = conn.cursor()
            
            # --- Get form data ---
            new_program_id = request.form.get('program_id').lower()
            title = request.form.get('title')
            description = request.form.get('description')
            
            # 2026-12-E (CR-1): validated; blank = no program limit (the term's applies)
            max_units, units_error = _unit_limit_from_form(request.form.get('max_units'), allow_blank=True)
            if units_error:
                flash(units_error, "danger")
                return redirect(request.url)
            if program_id:
                cursor.execute("SELECT max_units FROM programs WHERE program_id = %s", (program_id,))
                _row = cursor.fetchone()
                _old_max_units = _row[0] if _row else None
                if _old_max_units != max_units:
                    g._program_max_units_audit = {'program_id': program_id, 'before': _old_max_units, 'after': max_units,
                                                  'note': 'applies to registration forms created from now on'}
            
            objectives = request.form.getlist('objectives[]')
            careers = request.form.getlist('careers[]')
            course_codes = request.form.getlist('course_codes[]')
            course_names = request.form.getlist('course_names[]')
            course_descs = request.form.getlist('course_descs[]')
            
            # ... (Image handling code remains the same) ...
            image_file = request.files.get('hero_image')
            new_image_filename = None
            if image_file and image_file.filename:
                new_image_filename, error = save_image_to_uploads(image_file, prefix='program')
                if error:
                    flash(f"Image upload error: {error}", "danger")
                    return redirect(request.url)

            if program_id: # --- UPDATE ---
                # ... (Old image deletion logic remains same) ...
                if new_image_filename:
                    cursor.execute("SELECT hero_image_filename FROM programs WHERE program_id = %s", (program_id,))
                    old_filename_row = cursor.fetchone()
                    if old_filename_row and old_filename_row[0]:
                        delete_image_from_uploads(old_filename_row[0])

                image_sql_part = ", hero_image_filename = %s" if new_image_filename else ""
                
                # MODIFIED: Update query to include max_units
                # the faculty system finds a program by its code ('BPA 1A'): fill it when the program has none yet
                update_sql = (f"UPDATE programs SET title = %s, description = %s, max_units = %s{image_sql_part}, "
                              "program_code = COALESCE(NULLIF(TRIM(program_code), ''), UPPER(program_id)), "
                              "program_name = COALESCE(NULLIF(TRIM(program_name), ''), title) WHERE program_id = %s")
                update_params = [title, description, max_units]
                if new_image_filename: update_params.append(new_image_filename)
                update_params.append(program_id)
                
                cursor.execute(update_sql, tuple(update_params))

                # ... (Related tables delete logic remains same) ...
                cursor.execute("DELETE FROM program_objectives WHERE program_id = %s", (program_id,))
                cursor.execute("DELETE FROM program_careers WHERE program_id = %s", (program_id,))
                cursor.execute("DELETE FROM program_courses WHERE program_id = %s", (program_id,))
            
            else: # --- INSERT ---
                # MODIFIED: Insert query to include max_units
                cursor.execute(
                    "INSERT INTO programs (program_id, title, description, max_units, hero_image_filename, admission_link_endpoint, "
                    "program_code, program_name) VALUES (%s, %s, %s, %s, %s, %s, %s, %s)",
                    (new_program_id, title, description, max_units, new_image_filename, 'views.existing_or_not',
                     new_program_id.upper(), title)
                )
            
            target_id = program_id or new_program_id
            
            # ... (Re-insert related data logic remains same) ...
            if objectives:
                cursor.executemany("INSERT INTO program_objectives (program_id, objective_text) VALUES (%s, %s)", [(target_id, o) for o in objectives if o.strip()])
            if careers:
                cursor.executemany("INSERT INTO program_careers (program_id, career_text) VALUES (%s, %s)", [(target_id, c) for c in careers if c.strip()])
            if course_codes and len(course_codes) == len(course_names) == len(course_descs):
                courses_data = [
                    (target_id, code, name, desc) for code, name, desc in zip(course_codes, course_names, course_descs) if code.strip() and name.strip()
                ]
                cursor.executemany("INSERT INTO program_courses (program_id, course_code, course_name, course_description) VALUES (%s, %s, %s, %s)", courses_data)

            conn.commit()
            if getattr(g, '_program_max_units_audit', None):
                _receipt_audit('program_max_units', g._program_max_units_audit)      # 2026-12-E (CR-1)
            flash(f"Program '{title}' saved successfully!", "success")
            return redirect(url_for('auth.admin_manage_programs'))

        # --- GET Request ---
        # ... (GET logic remains the same) ...
        program_data = None
        if program_id:
            program_data = _get_program_details_from_db(program_id)
            if not program_data:
                flash(f"Program with ID '{program_id}' not found.", "danger")
                return redirect(url_for('auth.admin_manage_programs'))
        
        _, stats = _get_all_applications_and_stats()
        return render_template('admin_program_form.html', program=program_data, stats=stats, active_page='manage_programs')

    except Exception as e:
        # ... (Error handling remains same) ...
        flash(f"An error occurred: {e}", "danger")
        traceback.print_exc()
        if conn: conn.rollback()
        return redirect(url_for('auth.admin_manage_programs'))
    finally:
        if cursor: cursor.close()
        if conn and conn.is_connected(): conn.close()

# --- HELPER: Save Generic File (PDF/Image) ---
# (P1-11: removed an earlier, never-used duplicate of save_file_to_uploads(); the definition below is the one in effect)

def save_file_to_uploads(file_storage, prefix='hero'):
    if not file_storage or not file_storage.filename:
        return None, "No file provided."

    # EXTENDED allowed list to include mp4
    allowed_extensions = {'.png', '.jpg', '.jpeg', '.webp', '.pdf', '.mp4', '.mov'}
    file_ext = os.path.splitext(file_storage.filename)[1].lower()

    if file_ext not in allowed_extensions:
        return None, f"Invalid file type. Allowed: Photos or MP4 Video."
    
    timestamp = int(time.time())
    secure_name = secure_filename(os.path.splitext(file_storage.filename)[0])
    new_filename = f"{prefix}_{secure_name}_{timestamp}{file_ext}"
    
    try:
        save_path = os.path.join(current_app.config['UPLOAD_FOLDER'], new_filename)
        file_storage.save(save_path)
        return new_filename, None
    except Exception as e:
        return None, str(e)

# --- ROUTE: Admin Manage Sidebar (Updated to fetch uploads & programs) ---
@auth.route('/admin/manage-sidebar-content', methods=['GET', 'POST'])
def admin_manage_sidebar_content():
    if session.get('user_role') not in ['admin', 'registrar', 'secretary']: return redirect(url_for('auth.admin'))
    
    conn = None; cursor = None
    try:
        conn = get_db_connection()
        
        if request.method == 'POST':
            # ... (Existing POST logic for text content remains here) ...
            cursor = conn.cursor()
            fields = [
                'sidebar_info_title', 'sidebar_info_1', 'sidebar_info_2', 'sidebar_info_3',
                'sidebar_contact_title', 'sidebar_phone_label', 
                'sidebar_email_label', 'sidebar_email_value', 
                'sidebar_hours_label', 'sidebar_hours_value',
                'status_msg_pending', 'status_msg_review', 'status_msg_approved', 
                'status_msg_scheduled', 
                'status_msg_rejected', 'status_msg_passed', 'status_msg_failed', 
                'status_msg_enrolling', 'status_msg_enrolled', 'status_msg_dropped', 
                'status_msg_not_enrolled',
                'requirements_header_text'
            ]
            for key in fields:
                if key not in request.form:     # 2026-12 QA (F-05): an unsent field keeps its text
                    continue
                value = request.form.get(key, '')
                cursor.execute("""
                    INSERT INTO page_content (content_key, content_value) VALUES (%s, %s)
                    ON DUPLICATE KEY UPDATE content_value = %s
                """, (key, value, value))
            conn.commit()
            flash("Content updated successfully.", "success")
            return redirect(url_for('auth.admin_manage_sidebar_content'))

        # GET Request
        cursor = conn.cursor(dictionary=True)
        
        # 1. Fetch Page Content
        cursor.execute("SELECT * FROM page_content")
        content = {row['content_key']: row['content_value'] for row in cursor.fetchall()}

        # 2. Fetch Requirements
        cursor.execute("SELECT * FROM status_requirements ORDER BY id ASC")
        requirements = defaultdict(list)
        for row in cursor.fetchall():
            requirements[row['status_key']].append(row)

        # 3. NEW: Fetch Programs (for the dropdown)
        cursor.execute("SELECT program_id, title FROM programs ORDER BY title")
        programs = cursor.fetchall()

        # 4. NEW: Fetch Status Uploads (Updated with COLLATE)
        cursor.execute("""
            SELECT u.*, p.title as program_title 
            FROM status_uploads u 
            LEFT JOIN programs p ON u.program_id COLLATE utf8mb4_unicode_ci = p.program_id COLLATE utf8mb4_unicode_ci
            ORDER BY u.uploaded_at DESC
        """)
        uploads_raw = cursor.fetchall()
        uploads = defaultdict(list)
        for row in uploads_raw:
            uploads[row['status_key']].append(row)

        _, stats = _get_all_applications_and_stats()
        
        return render_template('admin_manage_sidebar_content.html', 
                               content=content, 
                               requirements=requirements, 
                               programs=programs,  # Pass programs
                               uploads=uploads,    # Pass uploads
                               stats=stats, 
                               active_page='manage_sidebar_content')

    except Exception as e:
        flash(f"Error: {e}", "danger")
        traceback.print_exc()
        return redirect(url_for('auth.admin_manage_content'))
    finally:
        if cursor: cursor.close()
        if conn: conn.close()

# --- NEW ROUTE: Upload Status File ---
@auth.route('/admin/status-file/upload', methods=['POST'])
def admin_upload_status_file():
    if session.get('user_role') not in ['admin', 'registrar']: return jsonify({'success': False, 'message': 'Unauthorized'}), 401
    
    status_key = request.form.get('status_key')
    display_name = request.form.get('display_name')
    program_id = request.form.get('program_id') # Can be empty string for "All"
    if program_id == "": program_id = None 

    file = request.files.get('file')

    if not status_key or not display_name or not file:
        flash("Missing required fields.", "danger")
        return redirect(url_for('auth.admin_manage_sidebar_content'))

    filename, error = save_file_to_uploads(file, prefix='status_doc')
    if error:
        flash(f"Upload error: {error}", "danger")
        return redirect(url_for('auth.admin_manage_sidebar_content'))

    file_type = 'image' if filename.endswith(('.png', '.jpg', '.jpeg', '.webp')) else 'pdf'

    conn = get_db_connection()
    cursor = conn.cursor()
    try:
        cursor.execute("""
            INSERT INTO status_uploads (status_key, program_id, file_filename, display_name, file_type) 
            VALUES (%s, %s, %s, %s, %s)
        """, (status_key, program_id, filename, display_name, file_type))
        conn.commit()
        flash("File uploaded successfully.", "success")
    except Exception as e:
        print(f"DB Error: {e}")
        flash("Database error saving file info.", "danger")
    finally:
        cursor.close()
        conn.close()

    return redirect(url_for('auth.admin_manage_sidebar_content'))

# --- NEW ROUTE: Delete Status File ---
@auth.route('/admin/status-file/delete/<int:file_id>', methods=['POST'])
def admin_delete_status_file(file_id):
    if session.get('user_role') not in ['admin', 'registrar']: return redirect(url_for('auth.admin'))
    
    conn = get_db_connection()
    cursor = conn.cursor(dictionary=True)
    try:
        cursor.execute("SELECT file_filename FROM status_uploads WHERE id = %s", (file_id,))
        file_record = cursor.fetchone()
        
        if file_record:
            delete_image_from_uploads(file_record['file_filename']) # Helper deletes files
            cursor.execute("DELETE FROM status_uploads WHERE id = %s", (file_id,))
            conn.commit()
            flash("File deleted.", "success")
    except Exception as e:
        flash(f"Error: {e}", "danger")
    finally:
        cursor.close()
        conn.close()
        
    return redirect(url_for('auth.admin_manage_sidebar_content'))

# --- NEW ROUTE: Download Status File ---
@auth.route('/download/status-file/<filename>')
def download_status_file(filename):
    # Security review 2026-12-18 (M-1): signed-in users only, and only names that are
    # registered status files (not any file that happens to be in the upload folder).
    if not (session.get('user_role') or session.get('is_superadmin') or session.get('student_id')):
        return redirect(url_for('auth.student_login_page'))
    conn = get_db_connection()
    if not conn:
        return "Database connection error", 503
    cursor = conn.cursor()
    try:
        cursor.execute("SELECT 1 FROM status_uploads WHERE file_filename = %s LIMIT 1", (filename,))
        known = cursor.fetchone() is not None
    finally:
        cursor.close()
        conn.close()
    if not known:
        return "Not found", 404
    return send_from_directory(current_app.config['UPLOAD_FOLDER'], filename, as_attachment=True)


# --- NEW: Add Requirement ---
@auth.route('/admin/requirement/add', methods=['POST'])
def admin_add_requirement():
    if session.get('user_role') not in ['admin', 'registrar']: return jsonify({'success': False, 'message': 'Unauthorized'}), 401
    
    status_key = request.form.get('status_key')
    req_text = request.form.get('requirement_text')
    
    if not status_key or not req_text:
        flash("Missing data.", "danger")
        return redirect(url_for('auth.admin_manage_sidebar_content'))

    conn = get_db_connection()
    cursor = conn.cursor()
    try:
        cursor.execute("INSERT INTO status_requirements (status_key, requirement_text) VALUES (%s, %s)", (status_key, req_text))
        conn.commit()
        flash("Requirement added.", "success")
    except Exception as e:
        flash(f"Error: {e}", "danger")
    finally:
        cursor.close()
        conn.close()
        
    return redirect(url_for('auth.admin_manage_sidebar_content'))

# --- NEW: Delete Requirement ---
@auth.route('/admin/requirement/delete/<int:req_id>', methods=['POST'])
def admin_delete_requirement(req_id):
    if session.get('user_role') not in ['admin', 'registrar']: return redirect(url_for('auth.admin'))
    
    conn = get_db_connection()
    cursor = conn.cursor()
    try:
        cursor.execute("DELETE FROM status_requirements WHERE id = %s", (req_id,))
        conn.commit()
        flash("Requirement removed.", "success")
    except Exception as e:
        flash(f"Error: {e}", "danger")
    finally:
        cursor.close()
        conn.close()
        
    return redirect(url_for('auth.admin_manage_sidebar_content'))



def _program_delete_blockers(cursor, program_id, program_title):
    """Return human-readable reasons why a program must not be hard-deleted.

    Anything that is academic or enrollment history blocks the delete; pure
    configuration (subjects, empty sections, website text) does not.
    """
    checks = [
        ("grade record(s)", "SELECT COUNT(*) AS n FROM student_grades WHERE subject_id IN (SELECT id FROM subjects WHERE program_id = %s)", (program_id,)),
        ("class record grade(s)", "SELECT COUNT(*) AS n FROM grades WHERE subject_id IN (SELECT id FROM subjects WHERE program_id = %s)", (program_id,)),
        ("student application(s)", "SELECT COUNT(*) AS n FROM applicants WHERE TRIM(program_choice) = TRIM(%s) OR section_id IN (SELECT id FROM sections WHERE program_id = %s)", (program_title or '', program_id)),
        ("faculty class assignment(s)", "SELECT COUNT(*) AS n FROM faculty_assignments WHERE subject_id IN (SELECT id FROM subjects WHERE program_id = %s) OR section_id IN (SELECT id FROM sections WHERE program_id = %s)", (program_id, program_id)),
        ("curriculum version(s)", "SELECT COUNT(*) AS n FROM curriculum_versions WHERE program_id = %s", (program_id,)),
        # Phase 8: registration forms / lines pointing at the program's sections
        ("registration form(s)", "SELECT COUNT(*) AS n FROM registration_forms WHERE program_id = %s OR section_id IN (SELECT id FROM sections WHERE program_id = %s)", (program_id, program_id)),
        ("registration-form subject line(s)", "SELECT COUNT(*) AS n FROM registration_form_subjects WHERE section_id IN (SELECT id FROM sections WHERE program_id = %s)", (program_id,)),
        # teaching_loads.section stores the label "<PROGRAM_CODE> <SECTION>" (no FK).
        ("scheduled class(es)", """SELECT COUNT(*) AS n FROM sections s
                                   JOIN programs p ON p.program_id = s.program_id
                                   JOIN teaching_loads tl ON tl.section = CONCAT(p.program_code, ' ', s.section_name)
                                   WHERE s.program_id = %s""", (program_id,)),
    ]
    reasons = []
    for label, sql, params in checks:
        cursor.execute(sql, params)
        row = cursor.fetchone()
        n = row['n'] if isinstance(row, dict) else row[0]
        if n:
            reasons.append(f"{n} {label}")
    return reasons


@auth.route('/admin/program/delete/<program_id>', methods=['POST'])
def admin_delete_program(program_id):
    if session.get('user_role') not in ['admin', 'registrar', 'secretary']: return redirect(url_for('auth.admin'))
    conn = None; cursor = None
    try:
        conn = get_db_connection()
        if not conn:
            flash("Database connection failed.", "danger")
            return redirect(url_for('auth.admin_manage_programs'))
        
        cursor = conn.cursor(dictionary=True)
        cursor.execute("SELECT title, hero_image_filename FROM programs WHERE program_id = %s", (program_id,))
        program = cursor.fetchone()
        if not program:
            flash("Program not found.", "warning")
            return redirect(url_for('auth.admin_manage_programs'))

        # Block deletion if user accounts still reference this program
        cursor.execute("SELECT COUNT(*) AS cnt FROM users WHERE program_id = %s", (program_id,))
        if cursor.fetchone()['cnt']:
            conn.rollback()
            flash(f"Cannot delete program '{program_id.upper()}'. It is still assigned to user account(s). Reassign or remove those accounts first.", "danger")
            return redirect(url_for('auth.admin_manage_programs'))

        # P1-02: never destroy historical academic records. A program that has
        # grades, students, faculty assignments or scheduled classes cannot be
        # deleted here (it used to DELETE every student_grades/grades row).
        blockers = _program_delete_blockers(cursor, program_id, program['title'])
        if blockers:
            conn.rollback()
            flash(f"Cannot delete program '{program_id.upper()}' because it has historical records: "
                  f"{', '.join(blockers)}. Remove it from the website listing instead of deleting it.", "danger")
            return redirect(url_for('auth.admin_manage_programs'))

        # Delete from all related tables in dependency order to satisfy foreign key constraints.
        # Only configuration rows remain at this point (no grades / students / loads).
        cursor.execute("""
            DELETE FROM subject_prerequisites
            WHERE subject_id IN (SELECT id FROM subjects WHERE program_id = %s)
               OR prerequisite_id IN (SELECT id FROM subjects WHERE program_id = %s)
        """, (program_id, program_id))
        cursor.execute("""
            DELETE FROM prerequisites
            WHERE subject_id IN (SELECT id FROM subjects WHERE program_id = %s)
               OR prerequisite_subject_id IN (SELECT id FROM subjects WHERE program_id = %s)
        """, (program_id, program_id))
        cursor.execute("""
            DELETE FROM faculty_assignments
            WHERE subject_id IN (SELECT id FROM subjects WHERE program_id = %s)
               OR section_id IN (SELECT id FROM sections WHERE program_id = %s)
        """, (program_id, program_id))
        cursor.execute("UPDATE subjects SET prerequisite_subject_id = NULL WHERE program_id = %s", (program_id,))
        cursor.execute("DELETE FROM subjects WHERE program_id = %s", (program_id,))
        cursor.execute("UPDATE applicants SET section_id = NULL WHERE section_id IN (SELECT id FROM sections WHERE program_id = %s)", (program_id,))
        cursor.execute("DELETE FROM section_archives WHERE section_id IN (SELECT id FROM sections WHERE program_id = %s)", (program_id,))
        cursor.execute("DELETE FROM sections WHERE program_id = %s", (program_id,))
        cursor.execute("DELETE FROM program_courses WHERE program_id = %s", (program_id,))
        cursor.execute("DELETE FROM program_careers WHERE program_id = %s", (program_id,))
        cursor.execute("DELETE FROM program_objectives WHERE program_id = %s", (program_id,))
        cursor.execute("DELETE FROM courses WHERE program_id = %s", (program_id,))
        cursor.execute("DELETE FROM programs WHERE program_id = %s", (program_id,))

        conn.commit()
        # Remove the hero image only after the delete really happened.
        if program.get('hero_image_filename'):
            delete_image_from_uploads(program['hero_image_filename'])
        flash(f"Program '{program_id.upper()}' and its curriculum setup have been deleted.", "success")
    except Exception as e:
        flash(f"Error deleting program: {e}", "danger")
        traceback.print_exc()
        if conn: conn.rollback()
    finally:
        if cursor: cursor.close()
        if conn and conn.is_connected(): conn.close()
    
    return redirect(url_for('auth.admin_manage_programs'))

# --- Subjects (Curriculum) ---
@auth.route('/admin/program/<program_id>/subjects')
def admin_manage_subjects(program_id):
    if session.get('user_role') not in ['admin', 'registrar', 'secretary']: return redirect(url_for('auth.admin'))
    
    _, stats = _get_all_applications_and_stats()
    subjects = []
    program = None # Initialize program variable
    conn = None
    cursor = None
    try:
        conn = get_db_connection()
        if conn:
            cursor = conn.cursor(dictionary=True)
            # Get program details (Added total_units to query)
            cursor.execute("SELECT title, total_units FROM programs WHERE program_id = %s", (program_id,))
            program = cursor.fetchone()

            # Get all subjects
            cursor.execute("""
                SELECT s.*, p.subject_code as prerequisite_code 
                FROM subjects s
                LEFT JOIN subjects p ON s.prerequisite_subject_id = p.id
                WHERE s.program_id = %s 
                ORDER BY s.year_level, s.semester, s.subject_code
            """, (program_id,))
            subjects = cursor.fetchall()
    except Exception as e:
        flash(f"Error fetching subjects: {e}", "danger")
        traceback.print_exc()
    finally:
        if cursor: cursor.close()
        if conn and conn.is_connected(): conn.close()
    
    return render_template('admin_program_subjects.html', 
                           subjects=subjects, 
                           stats=stats, 
                           program_id=program_id,
                           program=program, # Pass the full program object
                           active_page='manage_programs')

@auth.route('/admin/program/<program_id>/update-units', methods=['POST'])
def admin_update_program_units(program_id):
    if session.get('user_role') not in ['admin', 'registrar', 'secretary']: return redirect(url_for('auth.admin'))
    
    # 2026-12 QA (F-04): a blank or bad value used to set total_units to NULL.
    raw_units = (request.form.get('total_units') or '').strip()
    try:
        total_units = int(raw_units)
    except ValueError:
        total_units = None
    if total_units is None or not (0 <= total_units <= 1000):
        flash("Total units not changed: enter a whole number (0 or more).", "warning")
        return redirect(url_for('auth.admin_manage_subjects', program_id=program_id))
    
    conn = None
    cursor = None
    try:
        conn = get_db_connection()
        cursor = conn.cursor()
        cursor.execute("UPDATE programs SET total_units = %s WHERE program_id = %s", (total_units, program_id))
        conn.commit()
        flash("Total units updated successfully.", "success")
    except Exception as e:
        flash(f"Error updating units: {e}", "danger")
    finally:
        if cursor: cursor.close()
        if conn: conn.close()
        
    return redirect(url_for('auth.admin_manage_subjects', program_id=program_id))

@auth.route('/edit-application/<int:applicant_id>', methods=['GET', 'POST'])
def edit_application_page(applicant_id):
    if 'student_id' not in session:
        flash("⚠️ Please log in to edit your application.", "warning")
        return redirect(url_for('auth.student_login_page'))

    student_user_id = session['student_id']
    conn = None
    cursor = None

    try:
        conn = get_db_connection()
        if not conn:
            flash("Database connection error.", "danger")
            return redirect(url_for('views.application_status_page'))
        
        cursor = conn.cursor(dictionary=True)

        # Security Check: Ensure the logged-in user owns this application
        cursor.execute("SELECT * FROM applicants WHERE applicant_id = %s AND student_user_id = %s"
                       + (" FOR UPDATE" if request.method == 'POST' else ""), (applicant_id, student_user_id))
        application = cursor.fetchone()

        if not application:
            flash("Application not found or you do not have permission to edit it.", "danger")
            return redirect(url_for('views.application_status_page'))
        
        # 2026-12 (A): editable until the application reaches 'Enrolling' (one rule, also used by the
        # status page's Edit button); once evaluated, the program is locked.
        # 2026-12-H (CR-1): form_settings.student_can decides for the button, this page and the POST.
        from website.enrollment_status import is_program_locked, is_evaluated
        from website import form_settings as _fs, student_edit as _se
        _can = _fs.student_permissions(application)
        if not _can['admission'] and _can['extended']:
            flash(_fs.refusal('admission', application), "warning")
            return redirect(url_for('views.application_status_page'))
        if not _can['admission']:
            flash(f"This application cannot be edited because its status is '{application['application_status']}'.", "warning")
            return redirect(url_for('views.application_status_page'))
        program_locked = is_program_locked(application['application_status'])
        # 2026-12-D (F1): Form Settings - editing switch, hidden / read-only fields
        _fs_eff = _fs.by_input_name('admission')
        _up_eff = _fs.by_input_name('uploads')
        form_locked = not _can['extended'] and not _fs.form_editable('admission')
        can_upload = _can['upload'] if _can['extended'] else True
        _term_row = _get_active_term()
        city_locked = _can['extended'] and _se.has_assessment(cursor, student_user_id, _term_row['id'] if _term_row else None)

        if request.method == 'POST' and form_locked:
            flash("Editing of submitted admission forms is turned off by the school. Contact the Registrar's Office for changes.", "warning")
            return redirect(url_for('auth.edit_application_page', applicant_id=applicant_id))

        if request.method == 'POST':
            # --- Handle Form Submission (UPDATE logic) ---
            update_clauses = []
            update_values = []
            # 2026-12-D (F9): PSGC address dropdowns (validated); the old text columns keep their format
            from website import psgc as _psgc
            _psgc_addr = _psgc_street = None
            _addr_cols = None
            if _fs.accepts_edit(_fs_eff, 'permanent_address_city_municipality'):
                try:
                    _addr_cols, _psgc_addr, _psgc_street = _psgc.address_from_post(request.form, required=False)
                except _psgc.AddressError as _ae:
                    flash("⚠️ " + str(_ae), "danger")
                    return redirect(url_for('auth.edit_application_page', applicant_id=applicant_id))
            try:
                _se.refuse_files(request.files, can_upload)
                if city_locked:
                    _pre = _psgc.preselect(application)
                    _posted_city = _addr_cols['permanent_address_city_municipality'] if _addr_cols else request.form.get('permanent_address_city_municipality')
                    _posted_prov = _addr_cols['permanent_address_province'] if _addr_cols else request.form.get('permanent_address_province')
                    _same = (_psgc_addr['city_code'] == _pre['city']) if (_psgc_addr and _pre.get('city')) else \
                        all(v is None or _se.text_of(v).lower() == _se.text_of(application.get(c)).lower()
                            for v, c in ((_posted_city, 'permanent_address_city_municipality'), (_posted_prov, 'permanent_address_province')))
                    if not _same:
                        raise _se.EditError(_se.CITY_LOCKED + ' Nothing was saved.')
            except _se.EditError as _ee:
                conn.rollback()
                flash("⚠️ " + str(_ee), "danger")
                return redirect(url_for('auth.edit_application_page', applicant_id=applicant_id))

            # Process text fields
            field_list = [
                'program_choice', 'last_name', 'first_name', 'middle_name', 'date_of_birth', 'place_of_birth',
                'sex', 'civil_status', 'religion', 'citizenship', 'mobile_number', 'email_address',
                'permanent_address_street_barangay', 'permanent_address_city_municipality',
                'permanent_address_province', 'permanent_address_postal_code',
                'cultural_minority_group', 'physical_disability',
                'father_name', 'father_occupation', 'father_company_address', 'father_contact_number',
                'mother_maiden_name', 'mother_occupation', 'mother_company_address', 'mother_contact_number',
                'guardian_name', 'guardian_occupation', 'guardian_company_address', 'guardian_contact_number',
                'senior_high_school', 'senior_high_school_address', 'senior_high_school_track_strand',
                'senior_high_school_year_from', 'senior_high_school_year_to',
                'tertiary_school', 'tertiary_school_address', 'tertiary_course',
                'tertiary_year_from', 'tertiary_year_to'
            ]
            # 2026-12 (A/B): the program is never taken from the form once evaluated; the strand is
            # resolved from the list / "Others"; a field missing from the POST is left unchanged.
            from website.strands import resolve_strand
            strand_val, strand_err = resolve_strand(request.form.get('senior_high_school_track_strand'),
                                                    request.form.get('senior_high_school_track_strand_other'))
            if strand_err:
                flash("⚠️ " + strand_err, "danger")
                return redirect(url_for('auth.edit_application_page', applicant_id=applicant_id))
            program_change_ignored = False
            changed = []
            _values = {}
            for field in field_list:
                if field == 'program_choice' and program_locked:
                    program_change_ignored = (request.form.get('program_choice') or application.get('program_choice') or '').strip() \
                        != (application.get('program_choice') or '').strip()
                    continue
                if not _fs.accepts_edit(_fs_eff, field):
                    continue              # 2026-12-D (F1): hidden or read-only: the stored value is kept
                if city_locked and field in ('permanent_address_city_municipality', 'permanent_address_province'):
                    continue              # 2026-12-H (CR-1): the stored text decides the tuition; never rewritten here
                if _addr_cols and field in _addr_cols:
                    val = _addr_cols[field]
                elif field == 'senior_high_school_track_strand':
                    val = strand_val
                elif field not in request.form:
                    continue
                else:
                    val = request.form.get(field)
                    val = val.strip() if val and isinstance(val, str) else val
                old_val = application.get(field)
                if ('' if old_val is None else str(old_val).strip()) != ('' if val is None else str(val)):
                    changed.append(field)
                    _values[field] = [old_val, val]
                update_clauses.append(f"{field} = %s")
                update_values.append(val)

            # Process file fields (only if a new file is uploaded)
            file_fields = {
                'photo': 'photo',
                'shs_diploma_file_input': 'shs_diploma',
                'shs_card_file_input': 'shs_card',
                'birth_certificate_file_input': 'birth_certificate'
            }
            for form_key, db_prefix in file_fields.items():
                if not _fs.is_visible(_up_eff, form_key):
                    continue              # 2026-12-D (F1): hidden upload - a posted file is ignored
                file_storage = request.files.get(form_key)
                if file_storage and file_storage.filename:
                    data, fname, mtype, err = process_uploaded_file(file_storage, f"New {db_prefix} file")
                    if err:
                        flash(f"⚠️ {err}", "danger")
                        return redirect(url_for('auth.edit_application_page', applicant_id=applicant_id))
                    
                    changed.append(db_prefix if db_prefix == 'photo' else db_prefix + '_file')   # name only, never the content
                    if _can['extended'] and db_prefix != 'photo':
                        # 2026-12-H (CR-1): the previous file is kept, as on My Documents
                        from website import documents as _docs
                        _docs.replace_document(cursor, applicant_id, _docs.APPLICATION_FIELDS[form_key], data, fname, mtype,
                                               'student:%s' % student_user_id, 'student')
                    elif db_prefix == 'photo':
                        # Special handling for the 'photo' field which has columns 'photo' and 'photo_mimetype'
                        update_clauses.append("photo = %s")
                        update_values.append(data)
                        update_clauses.append("photo_mimetype = %s")
                        update_values.append(mtype)
                    else:
                        # Standard handling for other document fields with _file, _filename, _mimetype pattern
                        update_clauses.append(f"{db_prefix}_file = %s")
                        update_values.append(data)
                        update_clauses.append(f"{db_prefix}_filename = %s")
                        update_values.append(fname)
                        update_clauses.append(f"{db_prefix}_mimetype = %s")
                        update_values.append(mtype)

            # Add last_updated timestamp and build final query
            update_clauses.append("last_updated_at = %s")
            update_values.append(datetime.datetime.now())
            
            update_query = f"UPDATE applicants SET {', '.join(update_clauses)} WHERE applicant_id = %s"
            update_values.append(applicant_id)

            update_cursor = conn.cursor()
            update_cursor.execute(update_query, tuple(update_values))
            if _psgc_addr:
                _psgc.save_address_raw(update_cursor, applicant_id, _psgc_addr, _psgc_street, 'student')
            # 2026-12 (A): audit the student's edit (field names only, never file contents)
            _se.audit(update_cursor, 'student_edit_application', application, _term_row['id'] if _term_row else None, _values,
                      [c for c in changed if c not in _values],
                      {'after_evaluation': is_evaluated(application['application_status']), 'program_change_ignored': program_change_ignored})
            conn.commit()
            update_cursor.close()

            flash("✅ Your application has been updated successfully!" +
                  (" Your program was not changed: it is locked after the evaluation." if program_change_ignored else ""),
                  "success")
            return redirect(url_for('views.application_status_page'))

        # --- Handle GET request (Show the form) ---
        all_programs = _get_program_list()
        from website import psgc as _psgc
        return render_template('edit_application.html', 
                               application=application, 
                               programs=all_programs, 
                               program_locked=program_locked,
                               form_locked=form_locked, psgc_pre=_psgc.preselect(application),
                               can_upload=can_upload, city_locked=city_locked, city_locked_message=_se.CITY_LOCKED,
                               student_logged_in=True)

    except Exception as e:
        flash(f"An error occurred: {e}", "danger")
        traceback.print_exc()
        return redirect(url_for('views.application_status_page'))
    finally:
        if cursor: cursor.close()
        if conn and conn.is_connected(): conn.close()

# --- Manage About Page Content ---
# --- auth.py ---

@auth.route('/admin/manage-about-content', methods=['GET', 'POST'])
def admin_manage_about_content():
    if session.get('user_role') not in ['admin', 'registrar', 'secretary']: 
        return redirect(url_for('auth.admin'))
    
    conn = None; cursor = None
    try:
        conn = get_db_connection()
        if request.method == 'POST':
            cursor = conn.cursor()

            # 1. Update Text Fields
            text_fields = [
                'community_title', 'community_text', 'president_name', 'president_role', 'president_desc',
                'about_identity_title', 'about_slogan', 'about_vision_text', 'about_mission_text', 'about_core_values',
                # Hero Fields
                'about_hero_title', 'about_hero_subtitle', 'about_hero_type' 
            ]
            
            for key in text_fields:
                if key not in request.form:     # 2026-12 QA (F-05): an unsent field keeps its text
                    continue
                value = request.form.get(key, '')
                cursor.execute("""
                    INSERT INTO page_content (content_key, content_value) VALUES (%s, %s)
                    ON DUPLICATE KEY UPDATE content_value = %s
                """, (key, value, value))

            # 2. Handle Media Upload (Image or Video)
            file = request.files.get('about_hero_bg_file')
            if file and file.filename != '':
                # Use save_file_to_uploads (your generic helper) to allow .mp4
                new_filename, error = save_file_to_uploads(file, prefix='hero')
                if not error:
                    cursor.execute("""
                        INSERT INTO page_content (content_key, content_value) VALUES (%s, %s)
                        ON DUPLICATE KEY UPDATE content_value = %s
                    """, ('about_hero_bg_file', new_filename, new_filename))

            # Handle other images (president, community, etc)
            other_images = [('community_image', 'community'), ('president_image', 'president'), ('about_identity_image', 'identity')]
            for form_key, prefix in other_images:
                f = request.files.get(form_key)
                if f and f.filename != '':
                    fname, err = save_image_to_uploads(f, prefix=prefix)
                    if not err:
                        cursor.execute("INSERT INTO page_content (content_key, content_value) VALUES (%s, %s) ON DUPLICATE KEY UPDATE content_value = %s", (form_key, fname, fname))

            conn.commit()
            flash("✅ About page updated successfully!", "success")
            return redirect(url_for('auth.admin_manage_about_content'))

        # GET Logic
        cursor = conn.cursor(dictionary=True)
        cursor.execute("SELECT content_key, content_value FROM page_content")
        content = {row['content_key']: row['content_value'] for row in cursor.fetchall()}
        _, stats = _get_all_applications_and_stats()
        return render_template('admin_manage_about_content.html', content=content, stats=stats, active_page='manage_about_content')

    except Exception as e:
        flash(f"Error: {e}", "danger")
        return redirect(url_for('auth.admin_manage_content'))
    finally:
        if cursor: cursor.close()
        if conn: conn.close()

# --- Manage Contact & General Content ---

@auth.route('/admin/manage-contact-content', methods=['GET', 'POST'])
def admin_manage_contact_content():
    if session.get('user_role') not in ['admin', 'registrar', 'secretary']: 
        return redirect(url_for('auth.admin'))
    
    conn = None; cursor = None
    try:
        conn = get_db_connection()
        
        if request.method == 'POST':
            cursor = conn.cursor()

            # 1. Handle Page Content Text Fields
            text_fields = [
                'contact_email', 'contact_phone', 
                'contact_address', 'contact_hours', 'contact_map_url',
                'footer_title', 'footer_subtitle', 'footer_connect_text', 'footer_facebook_link',
                'consent_title', 'consent_text', 'oath_title', 'oath_text',
                'sidebar_info_title', 'sidebar_info_1', 'sidebar_info_2', 'sidebar_info_3',
                'sidebar_contact_title', 'sidebar_phone_label', 'sidebar_email_label', 'sidebar_email_value', 
                'sidebar_hours_label', 'sidebar_hours_value',
                'requirements_header_text',
                'status_msg_pending', 'status_msg_review', 'status_msg_approved', 'status_msg_scheduled', 
                'status_msg_rejected', 'status_msg_passed', 'status_msg_failed', 'status_msg_enrolling', 
                'status_msg_enrolled', 'status_msg_dropped', 'status_msg_not_enrolled'
            ]
            
            for key in text_fields:
                if key not in request.form:     # 2026-12 QA (F-05): an unsent field keeps its text
                    continue
                value = request.form.get(key, '')
                cursor.execute("""
                    INSERT INTO page_content (content_key, content_value) VALUES (%s, %s)
                    ON DUPLICATE KEY UPDATE content_value = %s
                """, (key, value, value))

            # 2. Handle Toggles (Email Triggers & Finance)
            # Checkboxes return 'true' if checked, nothing if unchecked. We map this to 'true'/'false' strings.
            toggle_fields = ['email_trigger_student', 'email_trigger_admin', 'email_trigger_notes', 'email_trigger_announcements', 'email_trigger_forgot_password', 'issuance_of_receipt']
            for tf in toggle_fields:
                val = 'true' if tf in request.form else 'false'
                cursor.execute("""
                    INSERT INTO system_settings (setting_key, setting_value) VALUES (%s, %s)
                    ON DUPLICATE KEY UPDATE setting_value = %s
                """, (tf, val, val))

            # 3. Handle Footer Logo Upload
            file = request.files.get('footer_logo_image')
            if file and file.filename:
                new_filename, error = save_image_to_uploads(file, prefix='logo')
                if not error:
                    cursor.execute("""
                        INSERT INTO page_content (content_key, content_value) VALUES ('footer_logo_image', %s)
                        ON DUPLICATE KEY UPDATE content_value = %s
                    """, (new_filename, new_filename))

            conn.commit()
            flash("Website settings updated successfully.", "success")
            return redirect(url_for('auth.admin_manage_contact_content'))

        # --- GET Request ---
        cursor = conn.cursor(dictionary=True)
        
        # 1. Fetch Page Content
        cursor.execute("SELECT * FROM page_content")
        rows = cursor.fetchall()
        content = {row['content_key']: row['content_value'] for row in rows}
        
        # 2. Fetch System Settings (Admissions Toggles, Email Triggers, Finance)
        cursor.execute("SELECT setting_key, setting_value FROM system_settings")
        settings_rows = cursor.fetchall()
        for row in settings_rows:
            content[row['setting_key']] = row['setting_value']

        # Set defaults if keys don't exist yet
        content.setdefault('admission_open_new', 'true')
        content.setdefault('admission_open_old', 'true')
        content.setdefault('email_trigger_student', 'true')
        content.setdefault('email_trigger_admin', 'true')
        content.setdefault('email_trigger_notes', 'true')
        content.setdefault('email_trigger_announcements', 'true')
        content.setdefault('email_trigger_forgot_password', 'true')
        content.setdefault('issuance_of_receipt', 'true')

        # 3. Fetch Social Media Links & Requirements & Uploads (Existing logic)
        cursor.execute("SELECT * FROM social_media_links")
        social_links = cursor.fetchall()

        cursor.execute("SELECT * FROM status_requirements ORDER BY id ASC")
        requirements = defaultdict(list)
        for row in cursor.fetchall():
            requirements[row['status_key']].append(row)

        cursor.execute("SELECT program_id, title FROM programs ORDER BY title")
        programs = cursor.fetchall()

        cursor.execute("""
            SELECT u.*, p.title as program_title 
            FROM status_uploads u 
            LEFT JOIN programs p ON u.program_id COLLATE utf8mb4_unicode_ci = p.program_id COLLATE utf8mb4_unicode_ci
            ORDER BY u.uploaded_at DESC
        """)
        uploads_raw = cursor.fetchall()
        uploads = defaultdict(list)
        for row in uploads_raw:
            uploads[row['status_key']].append(row)

        _, stats = _get_all_applications_and_stats()
        
        return render_template('admin_manage_contact_content.html', 
                               content=content, 
                               stats=stats, 
                               social_links=social_links,
                               requirements=requirements,
                               programs=programs,
                               uploads=uploads,
                               active_page='manage_contact_content')

    except Exception as e:
        flash(f"Error: {e}", "danger")
        traceback.print_exc()
        return redirect(url_for('auth.admin_manage_content'))
    finally:
        if cursor: cursor.close()
        if conn: conn.close()

# --- OPEN FILE: auth.py ---

@auth.route('/admin/toggle-registration', methods=['POST'])
def admin_toggle_registration():
    if session.get('user_role') not in ['admin', 'registrar', 'secretary']: 
        return redirect(url_for('auth.admin'))
    
    target_setting = request.form.get('setting_key')
    
    # UPDATED: Added 'enable_account_creation' to valid keys
    if target_setting not in ['admission_open_new', 'admission_open_old', 'enable_account_creation']:
        flash("Invalid setting key.", "danger")
        return redirect(url_for('auth.admin_manage_contact_content'))

    conn = None; cursor = None
    try:
        conn = get_db_connection()
        cursor = conn.cursor(dictionary=True)
        
        cursor.execute("SELECT setting_value FROM system_settings WHERE setting_key = %s", (target_setting,))
        row = cursor.fetchone()
        
        current_status = row['setting_value'] == 'true' if row else True
        new_status = 'false' if current_status else 'true'
        
        cursor.execute("""
            INSERT INTO system_settings (setting_key, setting_value) VALUES (%s, %s)
            ON DUPLICATE KEY UPDATE setting_value = %s
        """, (target_setting, new_status, new_status))
        
        conn.commit()
        
        # Determine readable name for flash message
        names = {
            'admission_open_new': "New Student Admission",
            'admission_open_old': "Old Student Admission",
            'enable_account_creation': "Global Account Creation"
        }
        
        status_text = "OPEN/VISIBLE" if new_status == 'true' else "CLOSED/HIDDEN"
        flash(f"{names.get(target_setting)} is now {status_text}.", "success" if new_status == 'true' else "warning")
        
    except Exception as e:
        print(f"Error toggling registration: {e}")
        flash("Error updating status.", "danger")
    finally:
        if cursor: cursor.close()
        if conn: conn.close()

    return redirect(url_for('auth.admin_manage_contact_content'))
        
# --- Hero Slider Management ---
@auth.route('/admin/manage-slider')
def admin_manage_slider():
    if session.get('user_role') not in ['admin', 'registrar', 'secretary']: return redirect(url_for('auth.admin'))
    _, stats = _get_all_applications_and_stats()
    slides = []
    conn = None; cursor = None
    try:
        conn = get_db_connection()
        cursor = conn.cursor(dictionary=True)
        cursor.execute("SELECT * FROM hero_slides ORDER BY sort_order ASC, id DESC")
        slides = cursor.fetchall()
    except Exception as e:
        flash(f"Error fetching slides: {e}", "danger")
    finally:
        if cursor: cursor.close()
        if conn and conn.is_connected(): conn.close()
    return render_template('admin_manage_slider.html', slides=slides, stats=stats, active_page='manage_slider')

@auth.route('/admin/slider/form', defaults={'slide_id': None}, methods=['GET', 'POST'])
@auth.route('/admin/slider/form/<int:slide_id>', methods=['GET', 'POST'])
def admin_slider_form(slide_id):
    if session.get('user_role') not in ['admin', 'registrar', 'secretary']: return redirect(url_for('auth.admin'))
    conn = None; cursor = None
    try:
        conn = get_db_connection()
        if request.method == 'POST':
            intro_text = request.form.get('intro_text')
            title_text = request.form.get('title_text')
            highlight_text = request.form.get('highlight_text')
            button_text = request.form.get('button_text')
            button_link = request.form.get('button_link')
            sort_order = request.form.get('sort_order', 0)
            is_active = 'is_active' in request.form
            image_file = request.files.get('image')

            cursor = conn.cursor(dictionary=True)
            new_image_filename = None
            if image_file and image_file.filename:
                new_image_filename, error = save_image_to_uploads(image_file, prefix='slide')
                if error:
                    flash(f"Image upload error: {error}", "danger")
                    return redirect(request.url)

            if slide_id: # Update
                if new_image_filename:
                    cursor.execute("SELECT image_filename FROM hero_slides WHERE id = %s", (slide_id,))
                    old_file = cursor.fetchone()
                    if old_file and old_file['image_filename']:
                        delete_image_from_uploads(old_file['image_filename'])
                
                img_sql = ", image_filename = %s" if new_image_filename else ""
                params = [intro_text, title_text, highlight_text, button_text, button_link, sort_order, is_active]
                if new_image_filename: params.append(new_image_filename)
                params.append(slide_id)
                
                cursor.execute(f"""
                    UPDATE hero_slides 
                    SET intro_text=%s, title_text=%s, highlight_text=%s, button_text=%s, button_link=%s, sort_order=%s, is_active=%s{img_sql} 
                    WHERE id=%s
                """, tuple(params))
            else: # Insert
                cursor.execute("""
                    INSERT INTO hero_slides (intro_text, title_text, highlight_text, button_text, button_link, sort_order, is_active, image_filename) 
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
                """, (intro_text, title_text, highlight_text, button_text, button_link, sort_order, is_active, new_image_filename))
            
            conn.commit()
            flash("Slide saved successfully!", "success")
            return redirect(url_for('auth.admin_manage_slider'))

        # GET Request
        slide = None
        if slide_id:
            cursor = conn.cursor(dictionary=True)
            cursor.execute("SELECT * FROM hero_slides WHERE id = %s", (slide_id,))
            slide = cursor.fetchone()
            if not slide: flash("Slide not found.", "danger"); return redirect(url_for('auth.admin_manage_slider'))
        
        _, stats = _get_all_applications_and_stats()
        return render_template('admin_slider_form.html', slide=slide, stats=stats, active_page='manage_slider')

    except Exception as e:
        flash(f"An error occurred: {e}", "danger")
        traceback.print_exc()
        return redirect(url_for('auth.admin_manage_slider'))
    finally:
        if cursor: cursor.close()
        if conn and conn.is_connected(): conn.close()

@auth.route('/admin/slider/delete/<int:slide_id>', methods=['POST'])
def admin_delete_slide(slide_id):
    if session.get('user_role') not in ['admin', 'registrar', 'secretary']: return redirect(url_for('auth.admin'))
    conn = None; cursor = None
    try:
        conn = get_db_connection()
        cursor = conn.cursor(dictionary=True)
        cursor.execute("SELECT image_filename FROM hero_slides WHERE id = %s", (slide_id,))
        slide = cursor.fetchone()
        if slide and slide['image_filename']:
            delete_image_from_uploads(slide['image_filename'])
        
        cursor.execute("DELETE FROM hero_slides WHERE id = %s", (slide_id,))
        conn.commit()
        flash("Slide deleted.", "success")
    except Exception as e:
        flash(f"Error deleting slide: {e}", "danger")
    finally:
        if cursor: cursor.close()
        if conn and conn.is_connected(): conn.close()
    return redirect(url_for('auth.admin_manage_slider'))

# --- Admission Steps Management ---
@auth.route('/admin/manage-admission')
def admin_manage_admission():
    if session.get('user_role') not in ['admin', 'registrar', 'secretary']: return redirect(url_for('auth.admin'))
    _, stats = _get_all_applications_and_stats()
    steps = []
    conn = None; cursor = None
    try:
        conn = get_db_connection()
        cursor = conn.cursor(dictionary=True)
        cursor.execute("SELECT * FROM admission_steps ORDER BY step_number ASC")
        steps = cursor.fetchall()
    finally:
        if cursor: cursor.close()
        if conn: conn.close()
    return render_template('admin_manage_admission.html', steps=steps, stats=stats, active_page='manage_admission')

@auth.route('/admin/admission/form', defaults={'step_id': None}, methods=['GET', 'POST'])
@auth.route('/admin/admission/form/<int:step_id>', methods=['GET', 'POST'])
def admin_admission_form(step_id):
    if session.get('user_role') not in ['admin', 'registrar', 'secretary']: return redirect(url_for('auth.admin'))
    conn = None; cursor = None
    try:
        conn = get_db_connection()
        if request.method == 'POST':
            step_number = request.form.get('step_number')
            title = request.form.get('title')
            description = request.form.get('description')
            
            cursor = conn.cursor()
            if step_id:
                cursor.execute("UPDATE admission_steps SET step_number=%s, title=%s, description=%s WHERE id=%s", (step_number, title, description, step_id))
            else:
                cursor.execute("INSERT INTO admission_steps (step_number, title, description) VALUES (%s, %s, %s)", (step_number, title, description))
            conn.commit()
            flash("Admission step saved.", "success")
            return redirect(url_for('auth.admin_manage_admission'))

        step = None
        if step_id:
            cursor = conn.cursor(dictionary=True)
            cursor.execute("SELECT * FROM admission_steps WHERE id=%s", (step_id,))
            step = cursor.fetchone()
        
        _, stats = _get_all_applications_and_stats()
        return render_template('admin_admission_form.html', step=step, stats=stats, active_page='manage_admission')
    except Exception as e:
        flash(f"Error: {e}", "danger")
        return redirect(url_for('auth.admin_manage_admission'))
    finally:
        if cursor: cursor.close()
        if conn: conn.close()

@auth.route('/admin/admission/delete/<int:step_id>', methods=['POST'])
def admin_delete_admission(step_id):
    if session.get('user_role') not in ['admin', 'registrar', 'secretary']: return redirect(url_for('auth.admin'))
    conn = get_db_connection()
    cursor = conn.cursor()
    cursor.execute("DELETE FROM admission_steps WHERE id=%s", (step_id,))
    conn.commit()
    cursor.close()
    conn.close()
    flash("Step deleted.", "success")
    return redirect(url_for('auth.admin_manage_admission'))

# --- FAQ Management ---
@auth.route('/admin/manage-faqs')
def admin_manage_faqs():
    if session.get('user_role') not in ['admin', 'registrar', 'secretary']: return redirect(url_for('auth.admin'))
    _, stats = _get_all_applications_and_stats()
    faqs = []
    conn = None; cursor = None
    try:
        conn = get_db_connection()
        cursor = conn.cursor(dictionary=True)
        cursor.execute("SELECT * FROM faqs ORDER BY sort_order ASC")
        faqs = cursor.fetchall()
    finally:
        if cursor: cursor.close()
        if conn: conn.close()
    return render_template('admin_manage_faqs.html', faqs=faqs, stats=stats, active_page='manage_faqs')


@auth.route('/admin/social-media/add', methods=['POST'])
def admin_add_social_media():
    if session.get('user_role') not in ['admin', 'registrar']: 
        return redirect(url_for('auth.admin'))
    
    platform = request.form.get('platform')
    url = request.form.get('url')
    
    if not platform or not url:
        flash("Platform and URL are required.", "danger")
        return redirect(url_for('auth.admin_manage_contact_content'))

    # Map Platform to RemixIcon classes (used in your index/base footers)
    icons = {
        'Facebook': 'ri-facebook-box-fill',
        'Twitter': 'ri-twitter-x-fill',
        'Instagram': 'ri-instagram-line',
        'YouTube': 'ri-youtube-fill',
        'LinkedIn': 'ri-linkedin-box-fill',
        'TikTok': 'ri-tiktok-fill',
        'Website': 'ri-global-line'
    }
    icon_class = icons.get(platform, 'ri-link')

    conn = None
    cursor = None
    try:
        conn = get_db_connection()
        cursor = conn.cursor()
        cursor.execute("INSERT INTO social_media_links (platform_name, url, icon_class) VALUES (%s, %s, %s)", 
                       (platform, url, icon_class))
        conn.commit()
        flash(f"{platform} link added successfully.", "success")
    except Exception as e:
        flash(f"Error adding link: {e}", "danger")
    finally:
        if cursor: cursor.close()
        if conn: conn.close()
        
    return redirect(url_for('auth.admin_manage_contact_content'))

@auth.route('/admin/social-media/delete/<int:link_id>', methods=['POST'])
def admin_delete_social_media(link_id):
    if session.get('user_role') not in ['admin', 'registrar']: return redirect(url_for('auth.admin'))
    
    conn = get_db_connection()
    cursor = conn.cursor()
    try:
        cursor.execute("DELETE FROM social_media_links WHERE id = %s", (link_id,))
        conn.commit()
        flash("Link deleted.", "success")
    except Exception as e:
        flash(f"Error deleting link: {e}", "danger")
    finally:
        cursor.close()
        conn.close()
        
    return redirect(url_for('auth.admin_manage_contact_content'))

@auth.route('/admin/faq/form', defaults={'faq_id': None}, methods=['GET', 'POST'])
@auth.route('/admin/faq/form/<int:faq_id>', methods=['GET', 'POST'])
def admin_faq_form(faq_id):
    if session.get('user_role') not in ['admin', 'registrar', 'secretary']: return redirect(url_for('auth.admin'))
    conn = None; cursor = None
    try:
        conn = get_db_connection()
        if request.method == 'POST':
            question = request.form.get('question')
            answer = request.form.get('answer')
            sort_order = request.form.get('sort_order', 0)
            
            cursor = conn.cursor()
            if faq_id:
                cursor.execute("UPDATE faqs SET question=%s, answer=%s, sort_order=%s WHERE id=%s", (question, answer, sort_order, faq_id))
            else:
                cursor.execute("INSERT INTO faqs (question, answer, sort_order) VALUES (%s, %s, %s)", (question, answer, sort_order))
            conn.commit()
            flash("FAQ saved.", "success")
            return redirect(url_for('auth.admin_manage_faqs'))

        faq = None
        if faq_id:
            cursor = conn.cursor(dictionary=True)
            cursor.execute("SELECT * FROM faqs WHERE id=%s", (faq_id,))
            faq = cursor.fetchone()
        
        _, stats = _get_all_applications_and_stats()
        return render_template('admin_faq_form.html', faq=faq, stats=stats, active_page='manage_faqs')
    except Exception as e:
        flash(f"Error: {e}", "danger")
        return redirect(url_for('auth.admin_manage_faqs'))
    finally:
        if cursor: cursor.close()
        if conn: conn.close()

@auth.route('/admin/faq/delete/<int:faq_id>', methods=['POST'])
def admin_delete_faq(faq_id):
    if session.get('user_role') not in ['admin', 'registrar', 'secretary']: return redirect(url_for('auth.admin'))
    conn = get_db_connection()
    cursor = conn.cursor()
    cursor.execute("DELETE FROM faqs WHERE id=%s", (faq_id,))
    conn.commit()
    cursor.close()
    conn.close()
    flash("FAQ deleted.", "success")
    return redirect(url_for('auth.admin_manage_faqs'))

# NEW: Endpoint for instant photo update
@auth.route('/edit-application/<int:applicant_id>/update-photo', methods=['POST'])
def update_application_photo(applicant_id):
    if 'student_id' not in session:
        return jsonify({"success": False, "message": "Authentication required."}), 401

    student_user_id = session['student_id']
    conn = None
    cursor = None
    try:
        conn = get_db_connection()
        if not conn:
            return jsonify({"success": False, "message": "Database connection error."}), 500
        
        cursor = conn.cursor(dictionary=True)
        # Security check: Ensure the user owns this application
        cursor.execute("SELECT applicant_id, student_user_id, first_name, last_name, application_status FROM applicants WHERE applicant_id = %s", (applicant_id,))
        app = cursor.fetchone()

        if not app or app['student_user_id'] != student_user_id:
            return jsonify({"success": False, "message": "Unauthorized access."}), 403
        from website import form_settings as _fs, student_edit as _se
        _can = _fs.student_permissions(app)
        if _can['extended'] and not _can['upload']:              # 2026-12-H (CR-1): the Upload Files switch
            return jsonify({"success": False, "message": _fs.refusal('upload', app)}), 403
        
        photo_file = request.files.get('photo')
        if not photo_file or not photo_file.filename:
            return jsonify({"success": False, "message": "No photo file provided."}), 400

        photo_data, _, photo_mimetype, error = process_uploaded_file(photo_file, "2x2 Photo", max_size_mb=5)
        if error:
            return jsonify({"success": False, "message": error}), 400

        # Update the database with the new photo
        update_cursor = conn.cursor()
        update_cursor.execute("""
            UPDATE applicants 
            SET photo = %s, photo_mimetype = %s, last_updated_at = NOW() 
            WHERE applicant_id = %s
        """, (photo_data, photo_mimetype, applicant_id))
        if _can['extended']:
            _t = _get_active_term()
            _se.audit(update_cursor, 'student_upload_document', app, _t['id'] if _t else None, {}, ['photo'])
        conn.commit()
        update_cursor.close()

        return jsonify({"success": True, "message": "Photo updated successfully."})

    except Exception as e:
        if conn: conn.rollback()
        print(f"Error updating photo for applicant {applicant_id}: {e}")
        traceback.print_exc()
        return jsonify({"success": False, "message": "A server error occurred."}), 500
    finally:
        if cursor: cursor.close()
        if conn and conn.is_connected(): conn.close()


@auth.route('/admin/program/<program_id>/subject/add', methods=['GET', 'POST'])
@auth.route('/admin/subject/<int:subject_id>/edit', methods=['GET', 'POST'])
def admin_subject_form(program_id=None, subject_id=None):
    if session.get('user_role') not in ['admin', 'registrar']: return redirect(url_for('auth.admin'))
    
    conn = None
    cursor = None
    try:
        conn = get_db_connection()
        if not conn:
            flash("Database connection failed.", "danger")
            return redirect(url_for('auth.admin_manage_programs'))

        if request.method == 'POST':
            # On POST, we get the program_id from a hidden form field
            target_program_id = request.form.get('program_id')
            subject_code = request.form.get('subject_code')
            subject_title = request.form.get('subject_title')
            units = request.form.get('units')
            year_level = request.form.get('year_level')
            semester = request.form.get('semester')
            prerequisite_id = request.form.get('prerequisite_subject_id')
            if not prerequisite_id or prerequisite_id == 'None':
                prerequisite_id = None

            cursor = conn.cursor()
            if subject_id: # Update
                cursor.execute("""
                    UPDATE subjects 
                    SET subject_code=%s, subject_title=%s, units=%s, year_level=%s, semester=%s, prerequisite_subject_id=%s, program_id=%s
                    WHERE id=%s
                """, (subject_code, subject_title, units, year_level, semester, prerequisite_id, target_program_id, subject_id))
            else: # Insert
                cursor.execute("""
                    INSERT INTO subjects (program_id, subject_code, subject_title, units, year_level, semester, prerequisite_subject_id) 
                    VALUES (%s, %s, %s, %s, %s, %s, %s)
                """, (target_program_id, subject_code, subject_title, units, year_level, semester, prerequisite_id))
            
            conn.commit()
            flash(f"Subject '{subject_code}' saved successfully!", "success")
            return redirect(url_for('auth.admin_manage_subjects', program_id=target_program_id))

        # GET Request
        subject = None
        program_title = ""
        potential_prerequisites = []
        target_program_id_for_form = program_id # Use program_id from URL if adding

        cursor = conn.cursor(dictionary=True)
        if subject_id:
            cursor.execute("SELECT * FROM subjects WHERE id = %s", (subject_id,))
            subject = cursor.fetchone()
            if not subject:
                flash("Subject not found.", "danger")
                return redirect(url_for('auth.admin_manage_programs'))
            # When editing, the program_id comes from the subject data itself
            target_program_id_for_form = subject['program_id']

        # Get program title for the form header
        cursor.execute("SELECT title FROM programs WHERE program_id = %s", (target_program_id_for_form,))
        program = cursor.fetchone()
        if program:
            program_title = program['title']
        else:
             flash(f"Program with ID '{target_program_id_for_form}' not found.", "danger")
             return redirect(url_for('auth.admin_manage_programs'))

        # Fetch potential prerequisites from the same program
        cursor.execute("SELECT id, subject_code, subject_title FROM subjects WHERE program_id = %s ORDER BY subject_code", (target_program_id_for_form,))
        potential_prerequisites = cursor.fetchall()

        _, stats = _get_all_applications_and_stats()
        return render_template('admin_subject_form.html', 
                               subject=subject, 
                               stats=stats,
                               program_id=target_program_id_for_form,
                               program_title=program_title,
                               potential_prerequisites=potential_prerequisites,
                               active_page='manage_programs')

    except Exception as e:
        flash(f"An error occurred: {e}", "danger")
        traceback.print_exc()
        if conn: conn.rollback()
        return redirect(url_for('auth.admin_manage_programs'))
    finally:
        if cursor: cursor.close()
        if conn and conn.is_connected(): conn.close()

@auth.route('/admin/subject/delete/<int:subject_id>', methods=['POST'])
def admin_delete_subject(subject_id):
    if session.get('user_role') not in ['admin', 'registrar']: return redirect(url_for('auth.admin'))
    conn = None; cursor = None
    program_id_to_redirect = None
    try:
        conn = get_db_connection()
        if not conn:
            flash("Database connection failed.", "danger")
            return redirect(url_for('auth.admin_manage_programs'))
        
        cursor = conn.cursor(dictionary=True)
        # First, get the program_id so we know where to redirect back to
        cursor.execute("SELECT program_id FROM subjects WHERE id = %s", (subject_id,))
        subject = cursor.fetchone()
        if subject:
            program_id_to_redirect = subject['program_id']

        # Now, delete the subject
        cursor.execute("DELETE FROM subjects WHERE id = %s", (subject_id,))
        conn.commit()
        flash("Subject deleted successfully.", "success")
    except Exception as e:
        flash(f"Error deleting subject: {e}", "danger")
        traceback.print_exc()
        if conn: conn.rollback()
    finally:
        if cursor: cursor.close()
        if conn and conn.is_connected(): conn.close()
    
    if program_id_to_redirect:
        return redirect(url_for('auth.admin_manage_subjects', program_id=program_id_to_redirect))
    return redirect(url_for('auth.admin_manage_programs'))


# --- News ---
@auth.route('/admin/manage-news')
def admin_manage_news():
    if session.get('user_role') not in ['admin', 'registrar','secretary']: return redirect(url_for('auth.admin'))
    _, stats = _get_all_applications_and_stats()
    articles = []
    conn = None; cursor = None
    try:
        conn = get_db_connection()
        cursor = conn.cursor(dictionary=True)
        cursor.execute("SELECT * FROM news_articles ORDER BY publish_date DESC, id DESC")
        articles = cursor.fetchall()
    except Exception as e:
        flash(f"Error fetching news articles: {e}", "danger")
    finally:
        if cursor: cursor.close()
        if conn and conn.is_connected(): conn.close()
    return render_template('admin_manage_news.html', articles=articles, stats=stats, active_page='manage_news')

@auth.route('/admin/news/form', defaults={'article_id': None}, methods=['GET', 'POST'])
@auth.route('/admin/news/form/<int:article_id>', methods=['GET', 'POST'])
def admin_news_form(article_id):
    if session.get('user_role') not in ['admin', 'registrar', 'secretary']: return redirect(url_for('auth.admin'))
    conn = None; cursor = None
    try:
        conn = get_db_connection()
        if request.method == 'POST':
            title = request.form.get('title')
            publish_date_str = request.form.get('publish_date')
            publish_date = datetime.datetime.strptime(publish_date_str, '%Y-%m-%d').date() if publish_date_str else None
            description = request.form.get('description')
            read_more_link = request.form.get('read_more_link')
            image_file = request.files.get('image')

            cursor = conn.cursor(dictionary=True)
            new_image_filename = None
            if image_file and image_file.filename:
                new_image_filename, error = save_image_to_uploads(image_file, prefix='news')
                if error:
                    flash(f"Image upload error: {error}", "danger")
                    return redirect(request.url)

            if article_id: # Update
                if new_image_filename:
                    cursor.execute("SELECT image_filename FROM news_articles WHERE id = %s", (article_id,))
                    old_file = cursor.fetchone()
                    if old_file and old_file['image_filename']:
                        delete_image_from_uploads(old_file['image_filename'])
                
                img_sql = ", image_filename = %s" if new_image_filename else ""
                params = [title, publish_date, description, read_more_link]
                if new_image_filename: params.append(new_image_filename)
                params.append(article_id)
                cursor.execute(f"UPDATE news_articles SET title=%s, publish_date=%s, description=%s, read_more_link=%s{img_sql} WHERE id=%s", tuple(params))
            else: # Insert
                cursor.execute("INSERT INTO news_articles (title, publish_date, description, read_more_link, image_filename) VALUES (%s, %s, %s, %s, %s)",
                               (title, publish_date, description, read_more_link, new_image_filename))
            conn.commit()
            flash("News article saved!", "success")
            return redirect(url_for('auth.admin_manage_news'))

        # GET Request
        article = None
        if article_id:
            cursor = conn.cursor(dictionary=True)
            cursor.execute("SELECT * FROM news_articles WHERE id = %s", (article_id,))
            article = cursor.fetchone()
            if not article: flash("Article not found.", "danger"); return redirect(url_for('auth.admin_manage_news'))
        
        _, stats = _get_all_applications_and_stats()
        return render_template('admin_news_form.html', article=article, stats=stats, active_page='manage_news')
    except Exception as e:
        flash(f"An error occurred: {e}", "danger")
        traceback.print_exc()
        return redirect(url_for('auth.admin_manage_news'))
    finally:
        if cursor: cursor.close()
        if conn and conn.is_connected(): conn.close()

@auth.route('/admin/news/delete/<int:article_id>', methods=['POST'])
def admin_delete_news(article_id):
    if session.get('user_role') not in ['admin', 'registrar', 'secretary']: return redirect(url_for('auth.admin'))
    conn = None; cursor = None
    try:
        conn = get_db_connection()
        cursor = conn.cursor(dictionary=True)
        cursor.execute("SELECT image_filename FROM news_articles WHERE id = %s", (article_id,))
        article = cursor.fetchone()
        if article and article['image_filename']:
            delete_image_from_uploads(article['image_filename'])
        cursor.execute("DELETE FROM news_articles WHERE id = %s", (article_id,))
        conn.commit()
        flash("News article deleted.", "success")
    except Exception as e:
        flash(f"Error deleting article: {e}", "danger")
    finally:
        if cursor: cursor.close()
        if conn and conn.is_connected(): conn.close()
    return redirect(url_for('auth.admin_manage_news'))

# --- Faculty ---
@auth.route('/admin/manage-faculty')
def admin_manage_faculty():
    if session.get('user_role') not in ['admin', 'registrar', 'secretary']: return redirect(url_for('auth.admin'))
    _, stats = _get_all_applications_and_stats()
    faculty = []
    conn = None; cursor = None
    try:
        conn = get_db_connection()
        cursor = conn.cursor(dictionary=True)
        cursor.execute("SELECT * FROM faculty ORDER BY category, id")
        faculty = cursor.fetchall()
    except Exception as e:
        flash(f"Error fetching faculty: {e}", "danger")
    finally:
        if cursor: cursor.close()
        if conn and conn.is_connected(): conn.close()
    return render_template('admin_manage_faculty.html', faculty=faculty, stats=stats, active_page='manage_faculty')

@auth.route('/admin/faculty/form', defaults={'member_id': None}, methods=['GET', 'POST'])
@auth.route('/admin/faculty/form/<int:member_id>', methods=['GET', 'POST'])
def admin_faculty_form(member_id):
    if session.get('user_role') not in ['admin', 'registrar', 'secretary']: return redirect(url_for('auth.admin'))
    conn = None; cursor = None
    try:
        conn = get_db_connection()
        if request.method == 'POST':
            name = request.form.get('name')
            role = request.form.get('role')
            category = request.form.get('category')
            image_file = request.files.get('image')

            cursor = conn.cursor(dictionary=True)
            new_image_filename = None
            if image_file and image_file.filename:
                new_image_filename, error = save_image_to_uploads(image_file, prefix='faculty')
                if error:
                    flash(f"Image upload error: {error}", "danger")
                    return redirect(request.url)

            if member_id: # Update
                if new_image_filename:
                    cursor.execute("SELECT image_filename FROM faculty WHERE id = %s", (member_id,))
                    old_file = cursor.fetchone()
                    if old_file and old_file['image_filename']:
                        delete_image_from_uploads(old_file['image_filename'])
                
                img_sql = ", image_filename = %s" if new_image_filename else ""
                params = [name, role, category]
                if new_image_filename: params.append(new_image_filename)
                params.append(member_id)
                cursor.execute(f"UPDATE faculty SET name=%s, role=%s, category=%s{img_sql} WHERE id=%s", tuple(params))
            else: # Insert
                cursor.execute("INSERT INTO faculty (name, role, category, image_filename) VALUES (%s, %s, %s, %s)",
                               (name, role, category, new_image_filename))
            conn.commit()
            flash("Faculty/Staff member saved!", "success")
            return redirect(url_for('auth.admin_manage_faculty'))

        # GET Request
        member = None
        if member_id:
            cursor = conn.cursor(dictionary=True)
            cursor.execute("SELECT * FROM faculty WHERE id = %s", (member_id,))
            member = cursor.fetchone()
            if not member: flash("Member not found.", "danger"); return redirect(url_for('auth.admin_manage_faculty'))
        
        _, stats = _get_all_applications_and_stats()
        return render_template('admin_faculty_form.html', member=member, stats=stats, active_page='manage_faculty')
    except Exception as e:
        flash(f"An error occurred: {e}", "danger")
        traceback.print_exc()
        return redirect(url_for('auth.admin_manage_faculty'))
    finally:
        if cursor: cursor.close()
        if conn and conn.is_connected(): conn.close()

@auth.route('/admin/faculty/delete/<int:member_id>', methods=['POST'])
def admin_delete_faculty(member_id):
    if session.get('user_role') not in ['admin', 'registrar', 'secretary']: return redirect(url_for('auth.admin'))
    conn = None; cursor = None
    try:
        conn = get_db_connection()
        cursor = conn.cursor(dictionary=True)
        cursor.execute("SELECT image_filename FROM faculty WHERE id = %s", (member_id,))
        member = cursor.fetchone()
        if member and member['image_filename']:
            delete_image_from_uploads(member['image_filename'])
        cursor.execute("DELETE FROM faculty WHERE id = %s", (member_id,))
        conn.commit()
        flash("Faculty/Staff member deleted.", "success")
    except Exception as e:
        flash(f"Error deleting member: {e}", "danger")
    finally:
        if cursor: cursor.close()
        if conn and conn.is_connected(): conn.close()
    return redirect(url_for('auth.admin_manage_faculty'))

# --- Announcements ---
@auth.route('/admin/manage-announcements')
def admin_manage_announcements():
    if session.get('user_role') not in ['admin', 'registrar', 'secretary']: return redirect(url_for('auth.admin'))
    _, stats = _get_all_applications_and_stats()
    announcements = []
    conn = None; cursor = None
    try:
        conn = get_db_connection()
        cursor = conn.cursor(dictionary=True)
        cursor.execute("SELECT * FROM announcements ORDER BY created_at DESC")
        announcements = cursor.fetchall()
    except Exception as e:
        flash(f"Error fetching announcements: {e}", "danger")
    finally:
        if cursor: cursor.close()
        if conn and conn.is_connected(): conn.close()
    return render_template('admin_manage_announcements.html', announcements=announcements, stats=stats, active_page='manage_announcements')

@auth.route('/admin/announcement/form', defaults={'announcement_id': None}, methods=['GET', 'POST'])
@auth.route('/admin/announcement/form/<int:announcement_id>', methods=['GET', 'POST'])
def admin_announcement_form(announcement_id):
    if session.get('user_role') not in ['admin', 'registrar', 'secretary']: return redirect(url_for('auth.admin'))
    conn = None; cursor = None
    try:
        conn = get_db_connection()
        if not conn:
            flash("Database connection failed.", "danger")
            return redirect(url_for('auth.admin_manage_announcements'))

        if request.method == 'POST':
            from website import announcements as _ann
            data, errors = _ann.clean_form(request.form)      # round 2 (8.2): server-side validation
            if errors:
                for e_msg in errors:
                    flash(e_msg, "danger")
                return redirect(request.url)
            title, content, is_active = data['title'], data['content'], data['is_active']
            image_file = request.files.get('image')

            cursor = conn.cursor(dictionary=True)
            with_extra = _ann.has_extra_columns(cursor)
            new_image_filename = None
            if image_file and image_file.filename:
                new_image_filename, error = save_image_to_uploads(image_file, prefix='announcement')
                if error:
                    flash(f"Image upload error: {error}", "danger")
                    return redirect(request.url)

            if announcement_id: # Update
                if new_image_filename:
                    cursor.execute("SELECT image_filename FROM announcements WHERE id = %s", (announcement_id,))
                    old_file = cursor.fetchone()
                    if old_file and old_file['image_filename']:
                        delete_image_from_uploads(old_file['image_filename'])
                
                img_sql = ", image_filename = %s" if new_image_filename else ""
                extra_sql = ", category = %s, is_important = %s" if with_extra else ""
                params = [title, content, is_active]
                if with_extra: params += [data['category'], data['is_important']]
                if new_image_filename: params.append(new_image_filename)
                params.append(announcement_id)

                # the publication date is kept: editing no longer resets created_at
                update_cursor = conn.cursor()
                update_cursor.execute(f"UPDATE announcements SET title=%s, content=%s, is_active=%s, updated_at=NOW(){extra_sql}{img_sql} WHERE id=%s", tuple(params))
                update_cursor.close()

            else: # Insert
                insert_cursor = conn.cursor()
                if with_extra:
                    insert_cursor.execute("INSERT INTO announcements (title, content, is_active, image_filename, category, is_important) "
                                          "VALUES (%s, %s, %s, %s, %s, %s)",
                                          (title, content, is_active, new_image_filename, data['category'], data['is_important']))
                else:
                    insert_cursor.execute("INSERT INTO announcements (title, content, is_active, image_filename) VALUES (%s, %s, %s, %s)",
                                          (title, content, is_active, new_image_filename))
                insert_cursor.close()
            
            conn.commit()

            # --- NEW: Email Blast Logic ---
            # Check if Announcement is ACTIVE and if Email Blast is ENABLED
            if is_active and _is_email_trigger_enabled('email_trigger_announcements'):
                # Fetch ALL distinct emails from applicants
                cursor = conn.cursor(dictionary=True)
                cursor.execute("SELECT DISTINCT email_address FROM applicants WHERE email_address IS NOT NULL AND email_address != ''")
                email_rows = cursor.fetchall()
                recipients = [row['email_address'] for row in email_rows]
                cursor.close()
                
                if recipients:
                    sender_name = current_app.config.get('MAIL_SENDER_NAME', 'PGPC')
                    
                    email_subject = f"New Announcement: {title}"
                    from markupsafe import escape as _esc
                    email_body = f"""
                    <h2>{_esc(title)}</h2>
                    <p>{_esc(_ann.plain_text(content))}</p>
                    <hr>
                    <p>Visit our website for more details.</p>
                    """
                    
                    # Each recipient gets an individual copy (no addresses shared).
                    # Send in batches to keep each mailer call bounded.
                    try:
                        all_sent = True
                        for start in range(0, len(recipients), 100):
                            batch = recipients[start:start + 100]
                            if not send_via_provider(
                                subject=email_subject,
                                recipients=batch,
                                html_body=email_body,
                                sender_name_override=sender_name,
                            ):
                                all_sent = False
                        if all_sent:
                            flash("Announcement saved and email blast sent to all students.", "success")
                        else:
                            flash("Announcement saved, but some email blast messages failed.", "warning")
                        return redirect(url_for('auth.admin_manage_announcements'))
                    except Exception as e:
                        print(f"Email Blast Error: {e}")
                        flash("Announcement saved, but failed to send email blast.", "warning")
            # ------------------------------

            flash("Announcement saved successfully!", "success")
            return redirect(url_for('auth.admin_manage_announcements'))

        # GET Request
        announcement = None
        if announcement_id:
            cursor = conn.cursor(dictionary=True)
            cursor.execute("SELECT * FROM announcements WHERE id = %s", (announcement_id,))
            announcement = cursor.fetchone()
            if not announcement:
                flash("Announcement not found.", "danger")
                return redirect(url_for('auth.admin_manage_announcements'))
        
        _, stats = _get_all_applications_and_stats()
        from website import announcements as _ann
        return render_template('admin_announcement_form.html', announcement=announcement, stats=stats, active_page='manage_announcements',
                               categories=_ann.CATEGORIES)

    except Exception as e:
        flash(f"An error occurred: {e}", "danger")
        traceback.print_exc()
        if conn: conn.rollback()
        return redirect(url_for('auth.admin_manage_announcements'))
    finally:
        if cursor: cursor.close()
        if conn and conn.is_connected(): conn.close()

@auth.route('/admin/announcement/delete/<int:announcement_id>', methods=['POST'])
def admin_delete_announcement(announcement_id):
    if session.get('user_role') not in ['admin', 'registrar', 'secretary']: return redirect(url_for('auth.admin'))
    conn = None; cursor = None
    try:
        conn = get_db_connection()
        cursor = conn.cursor(dictionary=True)
        # First, delete the associated image file from the server
        cursor.execute("SELECT image_filename FROM announcements WHERE id = %s", (announcement_id,))
        announcement = cursor.fetchone()
        if announcement and announcement['image_filename']:
            delete_image_from_uploads(announcement['image_filename'])
        
        # Then, delete the record from the database
        cursor.execute("DELETE FROM announcements WHERE id = %s", (announcement_id,))
        conn.commit()
        flash("Announcement deleted.", "success")
    except Exception as e:
        flash(f"Error deleting announcement: {e}", "danger")
        if conn: conn.rollback()
    finally:
        if cursor: cursor.close()
        if conn and conn.is_connected(): conn.close()
    return redirect(url_for('auth.admin_manage_announcements'))

@auth.route('/admin/announcement/toggle/<int:announcement_id>', methods=['POST'])
def admin_toggle_announcement(announcement_id):
    if session.get('user_role') not in ['admin', 'registrar', 'secretary']:
        return jsonify({"success": False, "message": "Unauthorized"}), 401
    
    conn = None; cursor = None
    try:
        conn = get_db_connection()
        cursor = conn.cursor()
        # Toggle the is_active field
        cursor.execute("UPDATE announcements SET is_active = NOT is_active, updated_at=NOW() WHERE id = %s", (announcement_id,))
        conn.commit()
        if cursor.rowcount > 0:
            cursor.execute("SELECT is_active FROM announcements WHERE id = %s", (announcement_id,))
            new_status = cursor.fetchone()[0]
            return jsonify({"success": True, "message": "Status updated", "is_active": bool(new_status)})
        else:
            return jsonify({"success": False, "message": "Announcement not found"}), 404
    except Exception as e:
        print(f"Error toggling announcement {announcement_id}: {e}")
        return jsonify({"success": False, "message": "Server error"}), 500
    finally:
        if cursor: cursor.close()
        if conn and conn.is_connected(): conn.close()


# --- NEW ROUTE FOR REAL-TIME EMAIL CHECK ---
@auth.route('/admin/check-email', methods=['POST'])
def admin_check_email_exists():
    if session.get('user_role') not in ['admin', 'registrar']:
        return jsonify({"error": "Unauthorized"}), 401
    
    email = request.json.get('email')
    if not email:
        return jsonify({"exists": False}) # No email to check

    conn = None; cursor = None
    try:
        conn = get_db_connection()
        if not conn:
            return jsonify({"error": "Database connection failed"}), 500
        
        cursor = conn.cursor(dictionary=True)
        cursor.execute("""
            SELECT applicant_id FROM applicants 
            WHERE email_address = %s 
            AND application_status IN ('Pending', 'In Review', 'Approved', 'Scheduled', 'Passed', 'Enrolling')
        """, (email,))
        
        if cursor.fetchone():
            return jsonify({"exists": True})
        else:
            return jsonify({"exists": False})

    except Exception as e:
        print(f"Error checking email existence: {e}")
        return jsonify({"error": "Server error during email check"}), 500
    finally:
        if cursor: cursor.close()
        if conn and conn.is_connected(): conn.close()

@auth.route('/admin/create_application_by_admin', methods=['POST'])
def admin_add_application_by_admin_action():
    if session.get('user_role') not in ['admin', 'registrar']: return jsonify({"success": False, "message": "Unauthorized"}), 401
    if request.method != 'POST': return jsonify({"success": False, "message": "Invalid request method."}), 405

    conn = None
    MAX_PHOTO_SIZE_MB, MAX_DOC_SIZE_MB = 5, 5

    try:
        active_term = _get_active_term()
        if not active_term:
            return jsonify({"success": False, "message": "Cannot add application: Admissions are currently closed (no active school year)."}), 400

        conn = get_db_connection()
        if not conn: return jsonify({"success": False, "message": "Database connection error."}), 500
        
        conn.start_transaction()
        cursor = conn.cursor(dictionary=True)

        student_type = request.form.get('student_type', 'new')
        old_student_id = (request.form.get('old_student_id') or '').strip().upper() or None

        if student_type == 'old':
            if not old_student_id or not old_student_id.strip():
                return jsonify({"success": False, "message": "Old Student ID is required for existing students."}), 400
            if not _valid_student_id(old_student_id):
                return jsonify({"success": False, "message": STUDENT_ID_RULE}), 400
            
            # Server-side check for duplicate Old Student ID
            cursor.execute("SELECT id FROM student_users WHERE old_student_id = %s", (old_student_id,))
            if cursor.fetchone():
                return jsonify({"success": False, "message": f"Old Student ID '{old_student_id}' is already registered to an account."}), 409

        field_list = [
            'program_choice', 'last_name', 'first_name', 'middle_name', 'date_of_birth', 'place_of_birth',
            'sex', 'civil_status', 'religion', 'citizenship', 'mobile_number', 'email_address',
            'permanent_address_street_barangay', 'permanent_address_city_municipality',
            'permanent_address_province', 'permanent_address_postal_code',
            'cultural_minority_group', 'physical_disability',
            'date_of_application', 'academic_year', 'average_family_income',
            'father_name', 'father_occupation', 'father_company_address', 'father_contact_number',
            'mother_maiden_name', 'mother_occupation', 'mother_company_address', 'mother_contact_number',
            'guardian_name', 'guardian_occupation', 'guardian_company_address', 'guardian_contact_number',
            'senior_high_school', 'senior_high_school_address', 'senior_high_school_track_strand',
            'senior_high_school_year_from', 'senior_high_school_year_to',
            'tertiary_school', 'tertiary_school_address', 'tertiary_course',
            'tertiary_year_from', 'tertiary_year_to', 'agreements', 'final_submission_date'
        ]
        # MODIFIED: Guardian is required, Father/Mother are not.
        req_text_fields = [f for f in field_list if f != 'final_submission_date' and f not in [
            'middle_name', 
            'father_name', 'father_occupation', 'father_company_address', 'father_contact_number',
            'mother_maiden_name', 'mother_occupation', 'mother_company_address', 'mother_contact_number',
            'tertiary_school', 'tertiary_school_address', 'tertiary_course', 
            'tertiary_year_from', 'tertiary_year_to'
        ]]
        req_date_fields = ['date_of_birth', 'date_of_application']
        
        form_data = {}
        for field in field_list:
            val = request.form.get(field)
            if field in req_text_fields and (not val or not val.strip()): return jsonify({"success": False, "message": f"{field.replace('_',' ').title()} is required."}), 400
            if field in req_date_fields and not val: return jsonify({"success": False, "message": f"{field.replace('_',' ').title()} date is required."}), 400
            if field == 'agreements' and val != 'Yes': return jsonify({"success": False, "message": "Admin must confirm agreement."}), 400
            form_data[field] = val.strip() if val and isinstance(val, str) else val
        # Always the day the application is actually submitted; never the posted value.
        form_data['final_submission_date'] = date.today().isoformat()
        # 2026-12 (B): strand list + "Others" (the typed strand is stored)
        from website.strands import resolve_strand
        form_data['senior_high_school_track_strand'], _strand_err = resolve_strand(
            request.form.get('senior_high_school_track_strand'), request.form.get('senior_high_school_track_strand_other'))
        if _strand_err:
            return jsonify({"success": False, "message": _strand_err}), 400
        
        # MODIFIED: Check for duplicate full name
        first_name_check = form_data.get('first_name', '').strip().lower()
        last_name_check = form_data.get('last_name', '').strip().lower()
        middle_name_check = form_data.get('middle_name', '').strip().lower()

        cursor.execute("""
            SELECT applicant_id FROM applicants 
            WHERE LOWER(TRIM(first_name)) = %s 
              AND LOWER(TRIM(last_name)) = %s 
              AND LOWER(TRIM(COALESCE(middle_name, ''))) = %s
        """, (first_name_check, last_name_check, middle_name_check))

        if cursor.fetchone():
            conn.rollback() 
            return jsonify({"success": False, "message": "An applicant with this full name already exists in the database."}), 409
        
        applicant_email = form_data.get('email_address')
        if not applicant_email: return jsonify({"success": False, "message": "Email is required."}), 400

        cursor.execute("""
            SELECT applicant_id FROM applicants 
            WHERE email_address = %s 
            AND application_status IN ('Pending', 'In Review', 'Approved', 'Scheduled', 'Passed', 'Enrolling')
        """, (applicant_email,))
        if cursor.fetchone():
            return jsonify({"success": False, "message": f"An active application already exists for the email '{applicant_email}'."}), 409
        
        student_user_id, temp_pass, acc_msg = None, None, ""
        cursor.execute("SELECT id FROM student_users WHERE email = %s", (applicant_email,))
        existing_user = cursor.fetchone()
        
        if existing_user:
            student_user_id = existing_user['id']
            cursor.execute("SELECT applicant_id FROM applicants WHERE student_user_id = %s AND application_status IN ('Pending', 'In Review', 'Approved', 'Scheduled', 'Passed', 'Enrolling')", (student_user_id,))
            if cursor.fetchone():
                return jsonify({"success": False, "message": f"This email is already linked to an account with an active application."}), 409
            acc_msg = f"Linked to existing student account (ID: {student_user_id})."
        else:
            temp_pass = secrets.token_urlsafe(10)
            hashed_pass = generate_password_hash(temp_pass, method='pbkdf2:sha256')
            try:
                cursor.execute("INSERT INTO student_users (email, password, is_verified, created_at, updated_at, student_type, old_student_id) VALUES (%s, %s, TRUE, NOW(), NOW(), %s, %s)", 
                                         (applicant_email, hashed_pass, student_type, old_student_id if student_type == 'old' else None))
                student_user_id = cursor.lastrowid
                if not student_user_id: 
                    raise Exception("Failed to get last row ID for new student user.")
                acc_msg = f"New student account created (ID: {student_user_id})."
            except mysql.connector.Error as user_err:
                raise Exception(f"DB error creating student account: {user_err}") from user_err

        # MODIFIED: Generate 'A' ID for new students immediately
        new_control_number = None
        if student_type == 'new':
             new_control_number = _generate_admission_id(cursor) # Generates A00001
             if not new_control_number:
                raise Exception("Failed to generate admission ID.")

        files_data = {}
        file_fields = {
            'photo': ('2x2 Photo', MAX_PHOTO_SIZE_MB), 
            'shs_diploma_file_input': ('SHS Diploma', MAX_DOC_SIZE_MB),
            'shs_card_file_input': ('SHS Card', MAX_DOC_SIZE_MB),
            'birth_certificate_file_input': ('Birth Certificate', MAX_DOC_SIZE_MB)
        }
        for form_key, (desc, max_size) in file_fields.items():
            file_store = request.files.get(form_key)
            if file_store and file_store.filename:
                data, fname, mtype, err = process_uploaded_file(file_store, desc, max_size)
                if err: return jsonify({"success": False, "message": f"{desc} Error: {err}"}), 400
                files_data[form_key] = {'data': data, 'filename': fname, 'mimetype': mtype}

        db_cols = [
            'student_user_id', 'program_choice', 'last_name', 'first_name', 'middle_name', 'date_of_birth', 'place_of_birth',
            'sex', 'civil_status', 'religion', 'citizenship', 'mobile_number', 'email_address',
            'permanent_address_street_barangay', 'permanent_address_city_municipality',
            'permanent_address_province', 'permanent_address_postal_code',
            'cultural_minority_group', 'physical_disability', 'control_number', 'permit_control_no',
            'date_of_application', 'academic_year', 'average_family_income',
            'father_name', 'father_occupation', 'father_company_address', 'father_contact_number',
            'mother_maiden_name', 'mother_occupation', 'mother_company_address', 'mother_contact_number',
            'guardian_name', 'guardian_occupation', 'guardian_company_address', 'guardian_contact_number',
            'senior_high_school', 'senior_high_school_address', 'senior_high_school_track_strand',
            'senior_high_school_year_from', 'senior_high_school_year_to',
            'tertiary_school', 'tertiary_school_address', 'tertiary_course',
            'tertiary_year_from', 'tertiary_year_to', 'agreements', 'final_submission_date', 'old_student_id',
            'photo', 'photo_mimetype', 'shs_diploma_file', 'shs_diploma_filename', 'shs_diploma_mimetype',
            'shs_card_file', 'shs_card_filename', 'shs_card_mimetype',
            'birth_certificate_file', 'birth_certificate_filename', 'birth_certificate_mimetype',
            'application_status', 'submitted_at', 'last_updated_at', 'exam_status'
        ]
        
        final_insert_vals = []
        now_dt = datetime.datetime.now()
        application_status_to_set = 'Enrolling' if student_type == 'old' else 'Pending'

        val_map = {
            'student_user_id': student_user_id, 'control_number': new_control_number, 'permit_control_no': None,
            'old_student_id': old_student_id if student_type == 'old' else None, 'academic_year': active_term['year_name'],
            'photo': files_data.get('photo', {}).get('data'), 'photo_mimetype': files_data.get('photo', {}).get('mimetype'),
            'shs_diploma_file': files_data.get('shs_diploma_file_input', {}).get('data'),
            'shs_diploma_filename': files_data.get('shs_diploma_file_input', {}).get('filename'),
            'shs_diploma_mimetype': files_data.get('shs_diploma_file_input', {}).get('mimetype'),
            'shs_card_file': files_data.get('shs_card_file_input', {}).get('data'),
            'shs_card_filename': files_data.get('shs_card_file_input', {}).get('filename'),
            'shs_card_mimetype': files_data.get('shs_card_file_input', {}).get('mimetype'),
            'birth_certificate_file': files_data.get('birth_certificate_file_input', {}).get('data'),
            'birth_certificate_filename': files_data.get('birth_certificate_file_input', {}).get('filename'),
            'birth_certificate_mimetype': files_data.get('birth_certificate_file_input', {}).get('mimetype'),
            'application_status': application_status_to_set, 'submitted_at': now_dt, 'last_updated_at': now_dt,
            'exam_status': None
        }
        
        for col in db_cols:
            final_insert_vals.append(val_map.get(col, form_data.get(col)))

        if len(final_insert_vals) != len(db_cols):
             raise Exception(f"Internal Error: Column count mismatch ({len(final_insert_vals)} vs {len(db_cols)}).")

        query = f"INSERT INTO applicants (`{ '`, `'.join(db_cols) }`) VALUES ({ ', '.join(['%s']*len(db_cols)) })"
        cursor.execute(query, tuple(final_insert_vals))
        new_app_id = cursor.lastrowid
        
        conn.commit()
        
        email_notif_msg = ""
        if temp_pass and student_user_id:
            full_name = f"{form_data.get('first_name','')} {form_data.get('last_name','_')}".strip()
            email_sent = send_admin_created_account_email(applicant_email, full_name, temp_pass)
            email_notif_msg = " Account credentials email sent." if email_sent else " Failed to send credentials email."
        
        # MODIFIED: Use new_control_number for display
        display_id = new_control_number or old_student_id or f"App #{new_app_id}"
        final_message = f"Application {display_id} added. {acc_msg}{email_notif_msg}"
        if not temp_pass and existing_user:
            final_message += " No email was sent because the student is an existing user."

        return jsonify({"success": True, "message": final_message})

        

    except Exception as e:
        if conn: conn.rollback()
        print(f"Unexpected Error (Admin Add App): {e}"); traceback.print_exc()
        return jsonify({"success": False, "message": f"Unexpected error: {e}"}), 500
    finally:
        if cursor: cursor.close()
        if conn and conn.is_connected(): conn.close()

@auth.route('/admin', methods=['GET'])
def admin():
    return render_template("admin.html")

@auth.route('/logout', methods=['GET', 'POST'])
def logout():
    """Sign out of the student / staff portal (round 2, 7.2).

    POST (with the CSRF token, checked by CSRFProtect) is what the pages use now; GET
    still works for old bookmarks and links. The whole session is cleared (student and
    staff keys alike), the response may not be cached, and the browser is told to drop
    cached pages so Back does not show the admission form or a dashboard again."""
    was_student = bool(session.get('student_id'))
    was_staff = bool(session.get('user_id'))
    session.clear()
    flash("✅ You have been logged out.", "success")
    # students go to the student login; staff keep the previous destination (home page)
    target = url_for('auth.student_login_page') if (was_student and not was_staff) else url_for('views.home')
    resp = redirect(target, code=303)
    resp.headers['Cache-Control'] = 'no-store, no-cache, must-revalidate, max-age=0'
    resp.headers['Pragma'] = 'no-cache'
    return resp

# --- IN auth.py ---

def _staff_password_ok(user_row, password):
    """Null-safe password check for rows from `users` (P1-08).

    Mirrors User.check_password(): accepts the current hash and the legacy
    `password_hash_alt` kept by the users/system_users merge, and never raises
    when a hash is NULL or malformed.
    """
    if not user_row or not password:
        return False
    for stored in (user_row.get('password_hash'), user_row.get('password_hash_alt')):
        if not stored:
            continue
        try:
            if check_password_hash(stored, password):
                return True
        except (ValueError, TypeError):
            continue
    return False


@auth.route('/admin_login', methods=['GET', 'POST'])
def admin_login():
    # --- Handle GET requests ---
    if request.method == 'GET':
        return redirect(url_for('auth.admin'))

    username = (request.form.get('username') or '').strip()
    password = request.form.get('password')

    # Round 4: brute-force protection (per account, and per client address when known)
    wait = security.login_wait('staff', username)
    if wait:
        flash(security.login_wait_message(wait), 'danger')
        return render_template('admin.html'), 429

    conn = None
    cursor = None
    try:
        conn = get_db_connection()
        cursor = conn.cursor(dictionary=True)

        # 1. Look the account up in the single identity table.
        cursor.execute("SELECT * FROM users WHERE username = %s", (username,))
        user = cursor.fetchone()

        # 2. FALLBACK / INITIAL SETUP (For first-time deployment)
        # The bootstrap password comes from the ADMIN_INITIAL_PASSWORD environment variable (.env).
        initial_admin_password = os.getenv('ADMIN_INITIAL_PASSWORD')
        if (not user and username == 'admin' and initial_admin_password
                and password == initial_admin_password):
             hashed = generate_password_hash(initial_admin_password, method='pbkdf2:sha256')
             cursor.execute(
                 "INSERT INTO users (username, email, password_hash, role, status, full_name, `system`, can_edit) "
                 "VALUES (%s, %s, %s, 'admin', 'active', %s, 'admission', 1)",
                 # P1-08: users.email is NOT NULL UNIQUE, so the old NULL made the
                 # first-deployment bootstrap fail. Use a local placeholder address.
                 ('admin', 'admin@pgpc.local', hashed, 'System Administrator'))
             conn.commit()

             security.start_authenticated_session()
             session['user_role'] = 'admin'
             session['user_name'] = 'System Administrator'
             session['user_id'] = cursor.lastrowid # Capture ID of new user
             session['can_edit_student'] = True # Admin always has edit rights

             flash("⚠️ Initial Admin account created successfully. You are logged in.", "success")
             return redirect(url_for('auth.admin_dashboard'))

        # 3. STANDARD LOGIN
        if not _staff_password_ok(user, password):
            # Round 4: one answer for "no such user" and "wrong password", counted for the lockout.
            # (A superadmin account is never revealed on bad credentials.)
            security.login_failed('staff', username)
            flash('Invalid credentials', "danger")
            return redirect(url_for('auth.admin'))

        if user and user['role'] == 'superadmin':
            # Superadmin accounts must use the dedicated /superadminlogin page
            flash('Superadmin accounts must log in through the Superadmin Panel.', "danger")
            return redirect(url_for('auth.admin'))

        if user and user.get('system', 'admission') not in ('admission', None):
            # Portal separation: faculty/grading accounts have their own login.
            where = '/teachers-load/admin' if user.get('role') in ('admin', 'dean', 'program_chair') else '/teachers-load/login'
            flash('That account belongs to the Faculty system. Please log in at %s.' % where, "danger")
            return redirect(url_for('auth.admin'))

        if user and _staff_password_ok(user, password):
            security.login_succeeded('staff', username)
            # Round 4: no student identity (or older staff role) survives into this session
            security.start_authenticated_session()
            session['user_id'] = user['id']
            session['user_name'] = user['full_name']

            # 2026-12 (G): every role check compares lower-case names ('accounting'); a role typed
            # 'Accounting ' in users.role used to lock the account out of its own pages.
            user['role'] = (user['role'] or '').strip().lower()
            session['user_role'] = user['role']
            # Store permission in session (Default True for Admin, others check DB)
            if user['role'] == 'admin':
                session['can_edit_student'] = True
            else:
                # 1 = True, 0 = False in MySQL
                session['can_edit_student'] = bool(user.get('can_edit', 1))

            flash(f"? Welcome back, {user['full_name']}!", "success")

            # If maintenance mode is ON, send Admin straight to the
            # maintenance control panel (dashboard would be blocked).
            cursor.execute("SELECT setting_value FROM system_settings WHERE setting_key = 'maintenance_mode'")
            maint_row = cursor.fetchone()
            if maint_row and maint_row['setting_value'] == '1':
                return redirect(url_for('auth.admin_maintenance'))

            # --- REDIRECT LOGIC BASED ON ROLE ---

            # Cashier & Accounting -> Cashier Dashboard
            if user['role'] in ['cashier', 'accounting']:
                return redirect(url_for('auth.cashier_dashboard'))
            
            # Guidance & OSA -> Enrolled Students List
            elif user['role'] in ['guidance', 'osa']:
                return redirect(url_for('auth.admin_enrolled_applications'))
            
            # Secretary -> Content Management (No access to student data)
            elif user['role'] == 'secretary':
                return redirect(url_for('auth.admin_manage_content'))
            
            # President -> President Dashboard
            elif user['role'] == 'president':
                return redirect(url_for('auth.president_dashboard'))
                
            # Admin & Registrar -> Main Admin Dashboard
            else:
                return redirect(url_for('auth.admin_dashboard'))
        else:
            flash('Invalid credentials', "danger")
            return redirect(url_for('auth.admin'))
            
    except Exception as e:
        flash("Login failed because of a server error. Please try again.", "danger")
        print(f"Login Error: {e}")
        return redirect(url_for('auth.admin'))
    finally:
        if cursor: cursor.close()
        if conn: conn.close()

@auth.route('/superadminlogin', methods=['GET', 'POST'])
def superadmin_login():
    # Already logged in as superadmin -> go straight to the control panel
    if session.get('is_superadmin'):
        return redirect(url_for('auth.admin_maintenance'))

    if request.method == 'GET':
        return render_template("superadmin_login.html")

    username = (request.form.get('username') or '').strip()
    password = request.form.get('password')

    # Round 4: brute-force protection
    wait = security.login_wait('superadmin', username)
    if wait:
        flash(security.login_wait_message(wait), 'danger')
        return render_template("superadmin_login.html"), 429

    conn = None
    cursor = None
    try:
        conn = get_db_connection()
        cursor = conn.cursor(dictionary=True)

        cursor.execute("SELECT * FROM users WHERE username = %s AND role = 'superadmin'", (username,))
        user = cursor.fetchone()

        if not (user and _staff_password_ok(user, password)):
            security.login_failed('superadmin', username)

        if user and _staff_password_ok(user, password):
            security.login_succeeded('superadmin', username)
            session.clear()
            session['user_id'] = user['id']
            session['user_name'] = user['full_name']
            # Keep full admin access so every admin permission check keeps working,
            # plus the marker used by the maintenance-mode gate.
            session['user_role'] = 'admin'
            session['is_superadmin'] = True
            session['can_edit_student'] = True

            flash(f"Welcome back, {user['full_name']}!", "success")
            return redirect(url_for('auth.admin_maintenance'))

        flash('Invalid credentials', "danger")
        return redirect(url_for('auth.superadmin_login'))

    except Exception as e:
        flash("Login failed because of a server error. Please try again.", "danger")
        print(f"Superadmin Login Error: {e}")
        return redirect(url_for('auth.superadmin_login'))
    finally:
        if cursor: cursor.close()
        if conn: conn.close()

@auth.route('/admin/maintenance', methods=['GET', 'POST'])
def admin_maintenance():
    # Superadmin only: nobody else may turn the whole website on or off
    if not session.get('is_superadmin'):
        flash("Only the Superadministrator can turn the website on or off.", "danger")
        return redirect(url_for('auth.admin'))

    conn = None
    cursor = None
    try:
        conn = get_db_connection()
        cursor = conn.cursor(dictionary=True)

        if request.method == 'POST':
            action = request.form.get('action')
            new_value = '1' if action == 'enable' else '0'
            cursor.execute("SELECT setting_key FROM system_settings WHERE setting_key = 'maintenance_mode'")
            if cursor.fetchone():
                cursor.execute("UPDATE system_settings SET setting_value = %s WHERE setting_key = 'maintenance_mode'", (new_value,))
            else:
                cursor.execute("INSERT INTO system_settings (setting_key, setting_value) VALUES ('maintenance_mode', %s)", (new_value,))
            conn.commit()
            if new_value == '1':
                flash("Maintenance mode ENABLED. All systems are now offline for regular users.", "success")
            else:
                flash("Maintenance mode DISABLED. All systems are back online.", "success")
            return redirect(url_for('auth.admin_maintenance'))

        cursor.execute("SELECT setting_value FROM system_settings WHERE setting_key = 'maintenance_mode'")
        row = cursor.fetchone()
        maintenance_on = bool(row and row['setting_value'] == '1')

        # Stats for the sidebar
        _, stats = _get_all_applications_and_stats()
        return render_template('admin_maintenance.html', maintenance_on=maintenance_on, stats=stats, active_page='maintenance')
    except Exception as e:
        flash(f"Error: {e}", "danger")
        return redirect(url_for('auth.admin_dashboard'))
    finally:
        if cursor: cursor.close()
        if conn: conn.close()

@auth.route('/admin/manage-users')
def admin_manage_users():
    if session.get('user_role') != 'admin':
        flash("Unauthorized access.", "danger")
        return redirect(url_for('auth.admin_dashboard'))

    conn = get_db_connection()
    cursor = conn.cursor(dictionary=True)

    # There is no separate grading administrator: the CCBA and COC deans
    # (role='dean', system='faculty') already hold every grading permission.
    # Every account lives in `users`; `system` says which portal it belongs to.
    cursor.execute("""
        SELECT id, username, role, full_name, created_at, can_edit, department, email,
               COALESCE(`system`, 'faculty') AS `system`
        FROM users
        WHERE role != 'superadmin' OR %s
        ORDER BY `system`, role, username
    """, (1 if session.get('is_superadmin') else 0,))

    users = cursor.fetchall()
    for u in users:
        u['source'] = 'users'

    cursor.close()
    conn.close()

    _, stats = _get_all_applications_and_stats()

    return render_template('admin_manage_users.html', users=users, stats=stats, active_page='manage_users')


# 1. UPDATE: admin_add_user (Enforce Single Admin Rule)
@auth.route('/admin/users/add', methods=['POST'])
def admin_add_user():
    if session.get('user_role') != 'admin': return redirect(url_for('auth.admin'))
    
    username = (request.form.get('username') or '').strip()
    password = request.form.get('password')
    full_name = request.form.get('full_name')
    role = (request.form.get('role') or '').strip().lower()     # 2026-12 (G): stored lower-case
    system = request.form.get('system', 'admission')
    department = request.form.get('department') or None
    email = (request.form.get('email') or '').strip() or None

    # --- PREDEFINED ADMIN ACCOUNT ROLES: route to the correct system/table ---
    # The deans administer both the faculty system and the grading screens;
    # there is no separate grading administrator account.
    special_admin_roles = {
        'ccba_admin': ('faculty', 'CCBA'),
        'coc_admin': ('faculty', 'COC'),
    }
    if role in special_admin_roles:
        target_system, department = special_admin_roles[role]
        if target_system == 'faculty' and not email:
            flash("Email is required for a Faculty admin account.", "danger")
            return redirect(url_for('auth.admin_manage_users'))
        system = target_system

    if not all([username, password, full_name, role]):
        flash("All fields are required.", "danger")
        return redirect(url_for('auth.admin_manage_users'))

    conn = None
    cursor = None
    try:
        conn = get_db_connection()
        cursor = conn.cursor(dictionary=True)

        # --- FACULTY SYSTEM: the account is created as a Dean ---
        if system == 'faculty':
            if not department or department not in ('CCBA', 'COC'):
                flash("Please select a department (CCBA or COC) for a Faculty admin.", "danger")
                return redirect(url_for('auth.admin_manage_users'))
            if not email:
                flash("Email is required for a Faculty admin account.", "danger")
                return redirect(url_for('auth.admin_manage_users'))
            role = 'dean'

        # --- ADMISSION SYSTEM: only one Administrator account ---
        elif system == 'admission' and role == 'admin':
            cursor.execute("SELECT id FROM users WHERE role = 'admin' AND COALESCE(`system`, 'admission') = 'admission'")
            if cursor.fetchone():
                flash("Operation Failed: There can only be one Administrator account.", "danger")
                return redirect(url_for('auth.admin_manage_users'))
        # ---------------------------------

        if password_error(password):              # security review 2026-12-18 (L-7): the shared rule
            flash(password_error(password), "danger")
            return redirect(url_for('auth.admin_manage_users'))

        hashed_password = generate_password_hash(password, method='pbkdf2:sha256')

        # users.email is NOT NULL UNIQUE, but Admission staff accounts are created
        # without an e-mail address (the form hides that field). Fall back to a
        # local placeholder, exactly like the first-deployment admin account.
        if not email:
            email = f'{username}@pgpc.local'

        # One namespace: a username/email can only be used once across all systems.
        cursor.execute(
            "SELECT id FROM users WHERE username = %s OR (email IS NOT NULL AND email = %s)",
            (username, email))
        if cursor.fetchone():
            flash("That username or email is already registered.", "danger")
            return redirect(url_for('auth.admin_manage_users'))

        cursor.execute("""
            INSERT INTO users (username, email, password_hash, role, status, full_name, department, `system`, can_edit)
            VALUES (%s, %s, %s, %s, 'active', %s, %s, %s, 1)
        """, (username, email, hashed_password, role, full_name, department, system))
        conn.commit()
        flash(f"User '{username}' ({role}, {system}) added successfully.", "success")

    except mysql.connector.Error as err:
        if err.errno == 1062:
            flash("Username already exists.", "danger")
        else:
            flash(f"Database error: {err}", "danger")
    finally:
        if cursor: cursor.close()
        if conn: conn.close()
        
    return redirect(url_for('auth.admin_manage_users'))

# 2. UPDATE: admin_delete_user (Protect Admin Account)
@auth.route('/admin/users/delete/<int:user_id>', methods=['POST'])
def admin_delete_user(user_id):
    if session.get('user_role') != 'admin': return redirect(url_for('auth.admin'))
    
    conn = None
    cursor = None
    try:
        conn = get_db_connection()
        cursor = conn.cursor(dictionary=True)

        # Check user role before deleting
        cursor.execute("SELECT role, `system` FROM users WHERE id = %s", (user_id,))
        target_user = cursor.fetchone()

        # The admission Administrator and the Super Administrator are protected.
        if target_user and target_user['role'] in ('admin', 'superadmin'):
            flash("Critical Action Blocked: The main Administrator account cannot be deleted.", "danger")
            return redirect(url_for('auth.admin_manage_users'))

        # Proceed with delete
        cursor.execute("DELETE FROM users WHERE id = %s", (user_id,))
        conn.commit()
        flash("User deleted successfully.", "success")

    except Exception as e:
        flash(f"Error deleting user: {e}", "danger")
    finally:
        if cursor: cursor.close()
        if conn: conn.close()
    
    return redirect(url_for('auth.admin_manage_users'))

@auth.route('/admin/users/edit', methods=['POST'])
def admin_edit_user():
    if session.get('user_role') != 'admin': return redirect(url_for('auth.admin'))
    
    user_id = request.form.get('user_id')
    full_name = request.form.get('full_name')
    username = (request.form.get('username') or '').strip()
    role = (request.form.get('role') or '').strip().lower()     # 2026-12 (G): stored lower-case
    department = request.form.get('department') or None
    email = (request.form.get('email') or '').strip() or None

    if not all([user_id, full_name, username, role]):
        flash("Missing required fields.", "danger")
        return redirect(url_for('auth.admin_manage_users'))

    conn = None
    cursor = None
    try:
        conn = get_db_connection()
        cursor = conn.cursor(dictionary=True)

        cursor.execute("SELECT role, `system`, email FROM users WHERE id = %s", (user_id,))
        current_user_data = cursor.fetchone()

        if not current_user_data:
            flash("User not found.", "danger")
            return redirect(url_for('auth.admin_manage_users'))

        # Prevent demoting/renaming the main Admin account (Self-lockout protection)
        if current_user_data['role'] == 'admin':
            role = 'admin'

        # users.email is NOT NULL: keep the stored address when the field is left
        # blank, or fall back to a local placeholder for accounts without one.
        if not email:
            email = current_user_data.get('email') or f'{username}@pgpc.local'

        # One namespace: username/email must stay unique across all systems.
        cursor.execute(
            "SELECT id FROM users WHERE (username = %s OR (email IS NOT NULL AND email = %s)) AND id != %s",
            (username, email, user_id))
        if cursor.fetchone():
            flash(f"Username or email '{username}' is already taken.", "danger")
            return redirect(url_for('auth.admin_manage_users'))

        # Execute Update
        cursor.execute("""
            UPDATE users
            SET full_name = %s, username = %s, role = %s, department = %s, email = %s
            WHERE id = %s
        """, (full_name, username, role, department, email, user_id))

        conn.commit()
        flash(f"User '{username}' updated successfully.", "success")

    except Exception as e:
        flash(f"Error updating user: {e}", "danger")
    finally:
        if cursor: cursor.close()
        if conn: conn.close()

    return redirect(url_for('auth.admin_manage_users'))

# 3. NEW ROUTE: Change User Password (Admin Action)
@auth.route('/admin/users/change-password', methods=['POST'])
def admin_change_user_password():
    if session.get('user_role') != 'admin': return redirect(url_for('auth.admin'))

    user_id = request.form.get('user_id')
    new_password = request.form.get('new_password')

    if not user_id or not new_password:
        flash("Missing data for password reset.", "danger")
        return redirect(url_for('auth.admin_manage_users'))
    
    if password_error(new_password):
        flash(password_error(new_password), "warning")
        return redirect(url_for('auth.admin_manage_users'))

    conn = None
    cursor = None
    try:
        conn = get_db_connection()
        cursor = conn.cursor()

        hashed_password = generate_password_hash(new_password, method='pbkdf2:sha256')

        # Single identity table, single password column.
        cursor.execute("UPDATE users SET password_hash = %s, password_hash_alt = NULL WHERE id = %s",
                       (hashed_password, user_id))
        conn.commit()
        
        flash("User password updated successfully.", "success")

    except Exception as e:
        flash(f"Error updating password: {e}", "danger")
    finally:
        if cursor: cursor.close()
        if conn: conn.close()

    return redirect(url_for('auth.admin_manage_users'))


@auth.route('/admin/application/<int:applicant_id>/print', methods=['GET'])
def admin_print_application_form(applicant_id):
    if session.get('user_role') not in ['admin', 'registrar', 'guidance', 'osa']:
        flash("⚠️ Please log in to access this page.", "warning")
        return redirect(url_for('auth.admin'))
    conn = None; cursor = None
    try:
        conn = get_db_connection()
        if not conn: flash("Database connection error.", "danger"); return redirect(url_for('auth.admin_dashboard'))
        cursor = conn.cursor(dictionary=True)
        cursor.execute("SELECT a.*, su.email as student_account_email FROM applicants a LEFT JOIN student_users su ON a.student_user_id = su.id WHERE a.applicant_id = %s", (applicant_id,))
        app_data = cursor.fetchone()
        if not app_data: flash("Application not found.", "danger"); return redirect(url_for('auth.admin_dashboard'))

        application = app_data.copy()
        string_fields = [
            'program_choice', 'last_name', 'first_name', 'middle_name', 'place_of_birth', 'sex', 'civil_status', 
            'religion', 'citizenship', 'mobile_number', 'email_address', 'permanent_address_street_barangay', 
            'permanent_address_city_municipality', 'permanent_address_province', 'permanent_address_postal_code',
            'cultural_minority_group', 'physical_disability', 'average_family_income', 'father_name', 
            'father_occupation', 'father_company_address', 'father_contact_number', 'mother_maiden_name', 
            'mother_occupation', 'mother_company_address', 'mother_contact_number', 'guardian_name', 
            'guardian_occupation', 'guardian_company_address', 'guardian_contact_number', 'senior_high_school', 
            'senior_high_school_address', 'senior_high_school_track_strand', 'senior_high_school_year_from', 
            'senior_high_school_year_to', 'tertiary_school', 'tertiary_school_address', 'tertiary_course', 
            'tertiary_year_from', 'tertiary_year_to', 'agreements', 'academic_year', 'permit_control_no', 
            'permit_exam_time', 'permit_testing_room', 'control_number', 'application_status', 'exam_status', 'admin_notes'
        ]
        for key in string_fields:
            if key in application and isinstance(application[key], bytes):
                try: application[key] = application[key].decode('utf-8')
                except UnicodeDecodeError: application[key] = f"Undecodable ({len(application[key])} bytes)"
            elif key in application and application[key] is not None and not isinstance(application[key], (str, int, float, datetime.date, datetime.datetime)):
                 application[key] = str(application[key])

        if application.get('photo') and isinstance(application['photo'], bytes):
            fmt = "jpeg"
            if application['photo'].startswith(b'\x89PNG\r\n\x1a\n'): fmt = "png"
            application['photo_base64'] = f"data:image/{fmt};base64,{base64.b64encode(application['photo']).decode('utf-8')}"
        else: application['photo_base64'] = None

        date_fields_display = ['date_of_birth', 'date_of_application', 'final_submission_date', 'permit_exam_date']
        datetime_fields_display = ['submitted_at', 'decision_date', 'last_updated_at']
        for field in date_fields_display + datetime_fields_display:
            val = application.get(field)
            if isinstance(val, (datetime.datetime, datetime.date)):
                application[field + '_formatted'] = val.strftime('%B %d, %Y' if field in date_fields_display else '%Y-%m-%d %I:%M %p')
            elif val: application[field + '_formatted'] = str(val)
            else: application[field + '_formatted'] = 'N/A'
        
        all_expected_for_template = string_fields + date_fields_display + datetime_fields_display
        for key in all_expected_for_template:
            application.setdefault(key, '')
            application.setdefault(key + '_formatted', 'N/A' if application[key] == '' else str(application[key]))

        return render_template('printable_application_form.html', application=application)
    except Exception as e:
        flash(f"Error printing application: {e}", "danger"); traceback.print_exc()
        return redirect(url_for('auth.admin_dashboard'))
    finally:
        if cursor: cursor.close()
        if conn and conn.is_connected(): conn.close()



@auth.route('/admin/inventory/<int:applicant_id>/print', methods=['GET'])
def admin_print_inventory_form(applicant_id):
    if session.get('user_role') not in ['admin', 'registrar', 'guidance', 'osa']:
        flash("⚠️ Please log in to access this page.", "warning")
        return redirect(url_for('auth.admin'))
    
    conn = None; cursor = None
    try:
        conn = get_db_connection()
        if not conn: 
            flash("Database connection error.", "danger")
            return redirect(url_for('auth.admin_dashboard'))
            
        cursor = conn.cursor(dictionary=True)
        # Fetch all data, including inventory fields
        cursor.execute("SELECT * FROM applicants WHERE applicant_id = %s", (applicant_id,))
        application_data = cursor.fetchone()
        
        if not application_data: 
            flash("Application not found.", "danger")
            return redirect(url_for('auth.admin_dashboard'))

        # The new template will handle displaying the inventory fields
        return render_template('printable_inventory_form.html', application=application_data)
        
    except Exception as e:
        flash(f"Error generating inventory form: {e}", "danger")
        traceback.print_exc()
        return redirect(url_for('auth.admin_dashboard'))
    finally:
        if cursor: cursor.close()
        if conn and conn.is_connected(): conn.close()

@auth.route('/admin/application/view/<int:applicant_id>')
def admin_view_application_page(applicant_id):
    if session.get('user_role') not in ['admin', 'registrar', 'guidance', 'osa']:
        flash("⚠️ Please log in to access this page.", "warning")
        return redirect(url_for('auth.admin'))
    conn = None
    cursor = None
    try:
        conn = get_db_connection()
        if not conn:
            flash("Database connection error.", "danger")
            return redirect(url_for('auth.admin_dashboard'))
        
        cursor = conn.cursor(dictionary=True)
        
        # Modified query to fetch section_name via JOIN
        cursor.execute("""
            SELECT 
                a.*, 
                su.email as student_account_email,
                s.section_name
            FROM applicants a 
            LEFT JOIN student_users su ON a.student_user_id = su.id 
            LEFT JOIN sections s ON a.section_id = s.id
            WHERE a.applicant_id = %s
        """, (applicant_id,))
        app_data = cursor.fetchone()
        
        if not app_data:
            flash("Application not found.", "danger")
            return redirect(url_for('auth.admin_dashboard'))

        # Process data for template
        application = app_data.copy()

        # --- Check for Academic Status (Regular/Irregular) ---
        student_academic_status = None
        # Check for academic status if student is enrolled, or has been enrolled before (has grades).
        if application.get('student_user_id'):
            cursor.execute("SELECT 1 FROM student_grades WHERE student_user_id = %s LIMIT 1", (application.get('student_user_id'),))
            has_grades = cursor.fetchone()
            if application.get('application_status') == 'Enrolled' or has_grades:
                student_academic_status, _ = _get_student_status_and_failed_subjects(cursor, application['student_user_id'])
        
        # Define all columns that contain binary file data to prevent them from being decoded as text.
        file_columns = {
            'photo', 'shs_diploma_file', 'shs_card_file', 'birth_certificate_file',
            'enrollment_good_moral_file', 'enrollment_photos_2x2_file', 'enrollment_entrance_fee_proof_file',
            'enrollment_voters_id_file', 'enrollment_cbs_file', 'enrollment_brgy_cert_file',
            'enrollment_psa_birth_file', 
            'pwd_id_file'  
        }

        for key, value in application.items():
            # Only attempt to decode byte strings that are NOT file data columns.
            if isinstance(value, bytes) and key not in file_columns:
                try:
                    application[key] = value.decode('utf-8')
                except UnicodeDecodeError:
                    application[key] = "Binary Data"
        
        if application.get('photo') and isinstance(application['photo'], bytes):
            application['photo_base64'] = f"data:image/jpeg;base64,{base64.b64encode(application['photo']).decode('utf-8')}"
        else:
            application['photo_base64'] = None
        
        # Format dates for display
        date_fields_to_format = ['date_of_birth', 'date_of_application', 'final_submission_date', 'permit_exam_date']
        datetime_fields_to_format = ['submitted_at', 'decision_date', 'last_updated_at']

        for field in date_fields_to_format:
            if application.get(field) and isinstance(application.get(field), (datetime.date, datetime.datetime)):
                application[field + '_formatted'] = application[field].strftime('%B %d, %Y')
        
        for field in datetime_fields_to_format:
            if application.get(field) and isinstance(application.get(field), (datetime.date, datetime.datetime)):
                 application[field + '_formatted'] = application[field].strftime('%Y-%m-%d %I:%M %p')

        # Pass stats to the base template for sidebar rendering
        _, stats = _get_all_applications_and_stats()

        # NEW: Fetch list of programs for the edit modal
        programs = _get_program_list()

        # 2026-12 (A): the latest edit the student made after the evaluation ("In Review" passed)
        from website.student_edit import latest_for_staff
        student_edit = latest_for_staff(cursor, applicant_id)

        return render_template('admin_view_application_layout.html', 
                               application=application, 
                               student_edit=student_edit,
                               stats=stats, 
                               programs=programs, # Pass programs list here
                               student_academic_status=student_academic_status, 
                               active_page='all_applications')
    except Exception as e:
        flash(f"Error viewing application: {e}", "danger")
        traceback.print_exc()
        return redirect(url_for('auth.admin_dashboard'))
    finally:
        if cursor: cursor.close()
        if conn and conn.is_connected(): conn.close()

# ----------------- STUDENT AUTHENTICATION ROUTES -----------------

# NEW: Endpoint for checking if an old_student_id exists
@auth.route('/check-student-id', methods=['POST'])
def check_student_id_exists():
    student_id = ((request.get_json(silent=True) or {}).get('student_id') or '').strip().upper()
    if not student_id:
        return jsonify({"exists": False})
    # Security review 2026-12-18 (M-2): this answer tells whether a student number has an
    # account, so a script could list them all. Limit lookups per client address.
    if security.ip_limit_applies():
        _key = security.throttle_key('sid-lookup', security.client_ip())
        if security.Throttle.is_locked(_key):
            return jsonify({"error": "Too many checks. Please wait a few minutes and try again."}), 429
        security.Throttle.hit(_key, security.LOOKUP_LIMIT, security.LOOKUP_WINDOW, security.LOOKUP_LOCK)

    conn = None
    cursor = None
    try:
        conn = get_db_connection()
        if not conn:
            return jsonify({"error": "Database connection failed"}), 500
        
        cursor = conn.cursor(dictionary=True)
        
        # MODIFIED: Only return true if the ID exists AND the account is verified
        cursor.execute("SELECT id FROM student_users WHERE old_student_id = %s AND is_verified = 1", (student_id,))
        
        if cursor.fetchone():
            return jsonify({"exists": True})
        else:
            return jsonify({"exists": False})

    except Exception as e:
        print(f"Error checking student ID existence: {e}")
        return jsonify({"error": "Server error during student ID check"}), 500
    finally:
        if cursor: cursor.close()
        if conn and conn.is_connected(): conn.close()

@auth.route('/create-student-account', methods=['GET', 'POST'])
def create_student_account_page(): 
    if 'student_id' in session: return redirect(url_for('views.application_status_page'))
    
    # 1. Check if Account Creation is Enabled (Global Switch)
    conn = get_db_connection()
    cursor = conn.cursor(dictionary=True)
    cursor.execute("SELECT setting_value FROM system_settings WHERE setting_key = 'enable_account_creation'")
    acct_setting = cursor.fetchone()
    # Default to True if not set
    is_account_creation_open = acct_setting['setting_value'] == 'true' if acct_setting else True
    
    # Also check specific admission toggles for logic inside POST
    cursor.execute("SELECT setting_value FROM system_settings WHERE setting_key = 'admission_open_new'")
    new_open_row = cursor.fetchone()
    is_new_open = new_open_row['setting_value'] == 'true' if new_open_row else True
    
    cursor.close()
    conn.close()

    # If Global switch is OFF, block POST actions
    if not is_account_creation_open:
        if request.method == 'POST':
             flash("Account creation is currently disabled by the administrator.", "danger")
             return redirect(url_for('views.home'))
        # If GET, the template will render the "Closed" message instead of the form

    if request.method == 'POST':
        email = request.form.get('email')
        password = request.form.get('password')
        confirm_password = request.form.get('confirm_password')
        student_type = request.form.get('student_type')
        old_student_id = (request.form.get('old_student_id') or '').strip().upper() or None

        # --- LOGIC: Block specific types if closed ---
        if not is_new_open and student_type == 'new':
            flash("New student admission is currently closed. Only old/existing students can register at this time.", "warning")
            return redirect(url_for('auth.create_student_account_page'))
        # ---------------------------------------------

        if not all([email, password, confirm_password, student_type]):
            flash('Please fill out all fields.', 'warning')
            return redirect(url_for('auth.create_student_account_page'))

        # An OTP was just sent to this address: keep the same 60s cooldown as
        # the resend button instead of silently sending another e-mail.
        wait = security.send_wait('otp-student', email)
        if wait:
            flash(security.send_wait_message(wait), 'warning')
            return redirect(url_for('auth.create_student_account_page'))
        
        conn = None; cursor = None
        try:
            conn = get_db_connection()
            if not conn: flash("Database error.", "danger"); return redirect(url_for('auth.create_student_account_page'))
            cursor = conn.cursor(dictionary=True)

            # --- OLD STUDENT ID LOGIC ---
            if student_type == 'old':
                if not old_student_id or not old_student_id.strip():
                    flash('Please provide your Old Student ID.', 'danger')
                    return redirect(url_for('auth.create_student_account_page'))
                if not _valid_student_id(old_student_id):
                    flash(STUDENT_ID_RULE, 'danger')
                    return redirect(url_for('auth.create_student_account_page'))
                
                # Check if ID is taken
                cursor.execute("SELECT id, is_verified, email FROM student_users WHERE old_student_id = %s", (old_student_id,))
                id_holder = cursor.fetchone()

                if id_holder:
                    if id_holder['is_verified']:
                        # Case 1: ID is already permanently registered. BLOCK.
                        flash('This Old Student ID is already registered and verified. Please log in.', 'danger')
                        return redirect(url_for('auth.create_student_account_page'))
                    elif id_holder['email'] != email:
                        # Case 2: ID is held by an UNVERIFIED account with a DIFFERENT email. (Stale record)
                        cursor.execute("DELETE FROM student_users WHERE id = %s", (id_holder['id'],))
                        conn.commit()
            
            if password != confirm_password: flash('Passwords do not match.', 'danger'); return redirect(url_for('auth.create_student_account_page'))
            pw_error = password_error(password)          # round 2 (7.1): server-side rule
            if pw_error: flash(pw_error, 'danger'); return redirect(url_for('auth.create_student_account_page'))
            
            hashed_password = generate_password_hash(password, method='pbkdf2:sha256')
            otp_code = f"{secrets.randbelow(1000000):06d}" 
            otp_expiry = datetime.datetime.now() + timedelta(minutes=10)

            cursor.execute("SELECT email, is_verified FROM student_users WHERE email = %s", (email,))
            existing_user = cursor.fetchone()

            if existing_user:
                if existing_user['is_verified']:
                    flash('Email already registered and verified. Please log in.', 'danger')
                    return redirect(url_for('auth.student_login_page'))
                else:
                    # Account exists but not verified. Update details.
                    cursor.execute("""
                        UPDATE student_users 
                        SET password = %s, otp_code = %s, otp_expiry = %s, student_type = %s, old_student_id = %s, updated_at = NOW()
                        WHERE email = %s
                    """, (hashed_password, otp_code, otp_expiry, student_type, old_student_id if student_type == 'old' else None, email))
                    conn.commit()
                    if not security.register_send('otp-student', email, cooldown=False):
                        flash(security.SEND_LOCKED_MESSAGE, 'danger')
                    elif send_otp_email(email, otp_code):
                        flash('Account existed but was not verified. A new OTP has been sent. Please verify.', 'info')
                    else:
                        flash('Failed to send OTP email.', 'danger')
                    session['pending_verification_email'] = email 
                    return redirect(url_for('auth.verify_otp_page'))
            
            # Create new account
            cursor.execute("""
                INSERT INTO student_users 
                (email, password, created_at, updated_at, otp_code, otp_expiry, is_verified, student_type, old_student_id) 
                VALUES (%s, %s, NOW(), NOW(), %s, %s, %s, %s, %s)
            """, (email, hashed_password, otp_code, otp_expiry, False, student_type, old_student_id if student_type == 'old' else None))
            conn.commit()
            
            if not security.register_send('otp-student', email, cooldown=False):
                flash(security.SEND_LOCKED_MESSAGE, 'danger')
            elif send_otp_email(email, otp_code):
                flash('✅ Account created! Please check your email for an OTP.', 'success')
            else:
                flash('Account created, but failed to send OTP.', 'warning')
            
            session['pending_verification_email'] = email 
            return redirect(url_for('auth.verify_otp_page'))

        except mysql.connector.Error as db_err:
            if db_err.errno == 1062: 
                 flash('Email or Student ID already registered. Please try logging in.', 'danger')
            else:
                flash(f'Database error creating account: {db_err}', 'danger')
            traceback.print_exc()
            return redirect(url_for('auth.create_student_account_page'))
        except Exception as e:
            flash(f'Error creating account: {e}', 'danger'); traceback.print_exc()
            return redirect(url_for('auth.create_student_account_page'))
        finally:
            if cursor: cursor.close()
            if conn and conn.is_connected(): conn.close()
            
    return render_template('create_account.html')

def _old_sid_lock_name(old_student_id):
    """2026-12-G (BUG-G03): MySQL named lock for one Old Student ID (GET_LOCK names are max 64 chars)."""
    return 'pgpc_old_sid:' + hashlib.sha1(old_student_id.strip().upper().encode('utf-8')).hexdigest()[:40]


def _render_verify_otp(email, **context):
    """Render the OTP page with the server's real resend cooldown for this address."""
    return render_template(
        'verify_otp.html',
        email=email,
        resend_wait=security.send_wait('otp-student', email) if email else 0,
        **context,
    )


@auth.route('/verify-otp', methods=['GET', 'POST'])
def verify_otp_page():
    email_to_verify = session.get('pending_verification_email')
    if not email_to_verify: 
        email_to_verify = request.form.get('email_for_verification') 
        if not email_to_verify and request.args.get('email'): 
            email_to_verify = request.args.get('email')
            session['pending_verification_email'] = email_to_verify 
        elif not email_to_verify :
            flash("No email found for verification. Please start by creating an account or trying to log in.", "warning")
            return redirect(url_for('auth.create_student_account_page'))

    if request.method == 'POST':
        otp_entered = request.form.get('otp_code')
        email_from_form = request.form.get('email_for_verification')
        if email_from_form and email_from_form != email_to_verify: 
            email_to_verify = email_from_form
            session['pending_verification_email'] = email_to_verify

        if not otp_entered:
            flash("Please enter the OTP.", "warning")
            return _render_verify_otp(email_to_verify)

        conn = None; cursor = None
        try:
            conn = get_db_connection()
            if not conn:
                flash("Database connection error.", "danger")
                return _render_verify_otp(email_to_verify)
            
            cursor = conn.cursor(dictionary=True)
            cursor.execute("SELECT id, otp_code, otp_expiry, is_verified, old_student_id FROM student_users WHERE email = %s", (email_to_verify,))
            user = cursor.fetchone()

            if not user:
                # Round 4: same answer as a wrong code, so the page does not reveal which addresses exist
                flash("Invalid OTP. Please try again.", "danger")
                return _render_verify_otp(email_to_verify)
            
            if user['is_verified']:
                flash("Account already verified. You can log in.", "info")
                session.pop('pending_verification_email', None) 
                return redirect(url_for('auth.student_login_page'))

            db_otp_expiry = user['otp_expiry']
            if isinstance(db_otp_expiry, str): 
                try: db_otp_expiry = datetime.datetime.fromisoformat(db_otp_expiry)
                except ValueError:
                    flash("OTP expiry data error. Contact support.", "danger")
                    return _render_verify_otp(email_to_verify)
            
            if not user['otp_code'] or not db_otp_expiry :
                flash("OTP not set or issue with expiry for this account. Try resending OTP.", "danger")
                return _render_verify_otp(email_to_verify, show_resend=True)

            if db_otp_expiry < datetime.datetime.now():
                flash("OTP has expired. Please request a new one.", "danger")
                return _render_verify_otp(email_to_verify, show_resend=True)

            otp_key = security.throttle_key('otp-student', email_to_verify)
            if hmac.compare_digest(str(user['otp_code']), str(otp_entered).strip()):
                # 2026-12-G (BUG-G03): the Old Student ID is checked at sign-up only, without a lock, so two
                # accounts (two e-mails, two tabs) could both be verified for the SAME student number.
                # Re-check under a named lock at the moment of verification.
                old_sid = (user.get('old_student_id') or '').strip()
                if old_sid:
                    cursor.execute("SELECT GET_LOCK(%s, 10) AS got", (_old_sid_lock_name(old_sid),))
                    if not ((cursor.fetchall() or [{}])[0]).get('got'):
                        flash("The system is busy. Please try again in a moment.", "warning")
                        return _render_verify_otp(email_to_verify)
                    try:
                        cursor.execute("SELECT id FROM student_users WHERE old_student_id = %s AND is_verified = TRUE "
                                       "AND id <> %s LIMIT 1", (old_sid, user['id']))
                        if cursor.fetchall():
                            conn.rollback()
                            flash("This Old Student ID is already registered to another verified account. "
                                  "Please log in with that account or ask the Registrar for help.", "danger")
                            return _render_verify_otp(email_to_verify)
                        cursor.execute("""
                            UPDATE student_users
                            SET is_verified = TRUE, otp_code = NULL, otp_expiry = NULL, updated_at = NOW()
                            WHERE id = %s
                        """, (user['id'],))
                        conn.commit()
                    finally:
                        cursor.execute("SELECT RELEASE_LOCK(%s)", (_old_sid_lock_name(old_sid),))
                        cursor.fetchall()
                else:
                    cursor.execute("""
                        UPDATE student_users
                        SET is_verified = TRUE, otp_code = NULL, otp_expiry = NULL, updated_at = NOW()
                        WHERE id = %s
                    """, (user['id'],))
                    conn.commit()
                security.Throttle.reset(otp_key)
                flash("✅ Account verified successfully! You can now log in.", "success")
                session.pop('pending_verification_email', None)
                return redirect(url_for('auth.student_login_page'))
            else:
                # Round 4: a 6-digit code allows only a few guesses; then it is void and a new one is needed
                wrong = security.Throttle.hit(otp_key, security.OTP_LIMIT, security.OTP_WINDOW, security.OTP_WINDOW)
                if wrong >= security.OTP_LIMIT:
                    cursor.execute("UPDATE student_users SET otp_code = NULL, otp_expiry = NULL WHERE id = %s", (user['id'],))
                    conn.commit()
                    security.Throttle.reset(otp_key)
                    flash("Too many wrong codes. This code is no longer valid; please request a new one.", "danger")
                    return _render_verify_otp(email_to_verify, show_resend=True)
                flash("Invalid OTP. Please try again.", "danger")
                return _render_verify_otp(email_to_verify)

        except Exception:
            flash("An error occurred during OTP verification. Please try again.", "danger")
            traceback.print_exc()
            return _render_verify_otp(email_to_verify)
        finally:
            if cursor: cursor.close()
            if conn and conn.is_connected(): conn.close()

    return _render_verify_otp(email_to_verify)

@auth.route('/resend-otp', methods=['POST'])
def resend_otp_action():
    email_to_resend = request.form.get('email') 
    
    if not email_to_resend:
        flash("Email not provided for OTP resend.", "warning")
        email_to_resend = session.get('pending_verification_email')
        if not email_to_resend:
             return redirect(url_for('auth.create_student_account_page'))

    conn = None; cursor = None
    try:
        conn = get_db_connection()
        if not conn:
            flash("Database connection error.", "danger")
            return redirect(url_for('auth.verify_otp_page', email=email_to_resend))

        cursor = conn.cursor(dictionary=True)
        cursor.execute("SELECT id, is_verified FROM student_users WHERE email = %s", (email_to_resend,))
        user = cursor.fetchone()

        # Round 4: the same answer whether or not the address has an unverified account
        generic = "If an unverified account uses this address, a new OTP has been sent to it."
        wait = security.send_wait('otp-student', email_to_resend)
        if wait:
            flash(security.send_wait_message(wait), "danger")
            session['pending_verification_email'] = email_to_resend
            return _render_verify_otp(email_to_resend), 429
        if not security.send_allowed('otp-student', email_to_resend):
            flash(security.SEND_LOCKED_MESSAGE, "danger")
            session['pending_verification_email'] = email_to_resend
            return _render_verify_otp(email_to_resend), 429
        if not user or user['is_verified']:
            flash(generic, "info")
            session['pending_verification_email'] = email_to_resend
            return redirect(url_for('auth.verify_otp_page'))

        new_otp_code = f"{secrets.randbelow(1000000):06d}"
        new_otp_expiry = datetime.datetime.now() + timedelta(minutes=10)

        cursor.execute("""
            UPDATE student_users 
            SET otp_code = %s, otp_expiry = %s, updated_at = NOW()
            WHERE id = %s
        """, (new_otp_code, new_otp_expiry, user['id']))
        conn.commit()
        security.Throttle.reset(security.throttle_key('otp-student', email_to_resend))   # new code, new guesses

        email_sent = send_otp_email(email_to_resend, new_otp_code)
        if email_sent:
            flash(generic, "success")
        else:
            flash("Failed to send new OTP. Please try again later or contact support.", "danger")

        session['pending_verification_email'] = email_to_resend
        return redirect(url_for('auth.verify_otp_page'))

    except Exception:
        flash("Error resending OTP. Please try again.", "danger")
        traceback.print_exc()
        if email_to_resend:
            session['pending_verification_email'] = email_to_resend
        return redirect(url_for('auth.verify_otp_page'))
    finally:
        if cursor: cursor.close()
        if conn and conn.is_connected(): conn.close()

@auth.route('/student-login', methods=['GET', 'POST'])
def student_login_page(): 
    # If already logged in, let the views controller decide where to go
    if 'student_id' in session: return redirect(url_for('views.application_status_page'))

    if request.method == 'POST':
        email, password = request.form.get('email'), request.form.get('password')
        if not email or not password: flash('Please fill out all fields.', 'warning'); return redirect(url_for('auth.student_login_page'))
        email = email.strip()
        # Round 4: brute-force protection (per account, and per client address when known)
        wait = security.login_wait('student', email)
        if wait:
            flash(security.login_wait_message(wait), 'danger')
            return render_template('student_login.html'), 429

        conn = None; cursor = None
        try:
            conn = get_db_connection()
            if not conn: flash("Database error.", "danger"); return redirect(url_for('auth.student_login_page'))
            cursor = conn.cursor(dictionary=True)
            cursor.execute("SELECT id, email, password, is_verified FROM student_users WHERE email = %s", (email,))
            user = cursor.fetchone()

            try:
                password_ok = bool(user and user.get('password')) and check_password_hash(user['password'], password)
            except (ValueError, TypeError):          # malformed stored hash
                password_ok = False
            if not password_ok:
                security.login_failed('student', email)
                flash('Invalid email or password.', 'danger')
                return redirect(url_for('auth.student_login_page'))

            if user:
                if not user['is_verified']:
                    flash('Your account is not verified. Please check your email for an OTP.', 'warning')
                    session['pending_verification_email'] = email
                    return redirect(url_for('auth.verify_otp_page'))

                from website.admin_tools.delete_student import is_archived as _is_archived
                if check_password_hash(user['password'], password) and _is_archived(user['id']):
                    # 2026-12-E (delete fix): an archived student cannot log in
                    flash('This student account is archived. Please contact the Registrar.', 'danger')
                    return redirect(url_for('auth.student_login_page'))
                if check_password_hash(user['password'], password):
                    security.login_succeeded('student', email)
                    # Round 4: no identity (e.g. a staff role) survives from the previous visitor
                    security.start_authenticated_session()
                    session['student_id'] = user['id']
                    session['student_email'] = user['email']
                    session.pop('pending_verification_email', None) 
                    
                    flash('✅ Login successful!', 'success')

                    # --- MODIFIED REDIRECT LOGIC ---
                    # Check Application Status to determine destination
                    cursor.execute("""
                        SELECT applicant_id, application_status 
                        FROM applicants 
                        WHERE student_user_id = %s 
                        ORDER BY submitted_at DESC LIMIT 1
                    """, (user['id'],))
                    app = cursor.fetchone()

                    if not app:
                        # Case 1: No application yet -> Go to New Student Form
                        return redirect(url_for('views.new_student'))
                    
                    elif app['application_status'] == 'Passed':
                        # Case 2: Passed (Exam passed OR Old Student initial registration) -> Go to Enrollment Form
                        return redirect(url_for('views.enrollment_form_page', applicant_id=app['applicant_id']))
                    
                    else:
                        # Case 3: Standard Status (Pending, Enrolled, etc.) -> Go to Dashboard
                        return redirect(url_for('views.application_status_page'))
                    # -------------------------------

                else:
                    flash('Invalid email or password.', 'danger')
                    return redirect(url_for('auth.student_login_page'))
            else:
                flash('Invalid email or password.', 'danger')
                return redirect(url_for('auth.student_login_page'))
        except Exception:
            # Round 4: the details go to the server log, never to the page
            flash('Login failed because of a server error. Please try again.', 'danger'); traceback.print_exc()
            return redirect(url_for('auth.student_login_page'))
        finally:
            if cursor: cursor.close()
            if conn and conn.is_connected(): conn.close()
    return render_template('student_login.html')

# ----------------- STUDENT FORGOT/RESET PASSWORD ROUTES -----------------
@auth.route('/forgot-password', methods=['GET', 'POST'])
def forgot_password_request_page(): 
    if request.method == 'POST':
        email = (request.form.get('email') or '').strip()
        if not email: flash("Please enter your email.", "warning"); return redirect(url_for('auth.forgot_password_request_page'))
        # Separate admin switch (Manage Content -> System Notifications). Turning it off
        # stops reset links without affecting the other student e-mails, and the message
        # below is the same whether or not the address exists.
        if not _is_email_trigger_enabled('email_trigger_forgot_password'):
            flash("Password reset by email is currently unavailable. Please contact the registrar's office for help.", "warning")
            return redirect(url_for('auth.forgot_password_request_page'))
        # Round 4: one answer for registered and unknown addresses (no account discovery),
        # and a cap on reset e-mails per address.
        generic = "If that email address is registered, a password reset link has been sent to it."
        conn = None; cursor = None
        try:
            conn = get_db_connection()
            if not conn: flash("Database error.", "danger"); return redirect(url_for('auth.forgot_password_request_page'))
            cursor = conn.cursor(dictionary=True)
            cursor.execute("SELECT id FROM student_users WHERE email = %s", (email,))
            user = cursor.fetchone()

            # Staff accounts (faculty / admission) live in `users`, not
            # `student_users`. Look them up too so the same "Forgot password"
            # page works for every account type instead of silently doing
            # nothing for staff addresses.
            staff_user = None
            if not user:
                from .models import User as StaffUser
                staff_user = StaffUser.query.filter_by(email=email).first()

            kind = 'reset-student' if user else ('reset-faculty' if staff_user else 'reset-student')
            wait = security.send_wait(kind, email)
            if wait:
                flash(security.send_wait_message(wait), "danger")
                return render_template('forgot_password_request.html'), 429
            if not security.send_allowed(kind, email):
                flash(security.SEND_LOCKED_MESSAGE, "danger")
                return render_template('forgot_password_request.html'), 429

            if user:
                token = secrets.token_urlsafe(32)
                expiry = datetime.datetime.now() + timedelta(hours=1)
                cursor.execute("UPDATE student_users SET reset_token = %s, reset_token_expiry = %s WHERE id = %s", (token, expiry, user['id']))
                conn.commit()
                email_sent, _reset_url = send_password_reset_email(email, token)
                if not email_sent:
                    # never log the link itself: it is a live password-reset credential
                    print(f"[WARN] Password reset e-mail could not be sent (student_users.id={user['id']}).")
            elif staff_user:
                from .faculty.auth.routes import send_password_reset_email as send_staff_password_reset_email
                if not send_staff_password_reset_email(staff_user):
                    print(f"[WARN] Password reset e-mail could not be sent (users.id={staff_user.id}).")
            flash(generic, "success")
            return redirect(url_for('auth.forgot_password_request_page'))
        except Exception:
            flash('Error processing request. Please try again.', "danger"); traceback.print_exc()
            return redirect(url_for('auth.forgot_password_request_page'))
        finally:
            if cursor: cursor.close()
            if conn and conn.is_connected(): conn.close()
    return render_template('forgot_password_request.html')

@auth.route('/reset-password/<token>', methods=['GET', 'POST'])
def reset_password_page(token): 
    conn = None; cursor = None
    try:
        conn = get_db_connection()
        if not conn: flash("Database error.", "danger"); return redirect(url_for('auth.forgot_password_request_page'))
        cursor = conn.cursor(dictionary=True)
        cursor.execute("SELECT id, reset_token_expiry FROM student_users WHERE reset_token = %s", (token,))
        user = cursor.fetchone()

        if not user: flash("Invalid token.", "danger"); return redirect(url_for('auth.forgot_password_request_page'))
        
        expiry_time = user.get('reset_token_expiry')
        if isinstance(expiry_time, str): 
            try: expiry_time = datetime.datetime.fromisoformat(expiry_time) 
            except ValueError: 
                flash("Token expiry format error.", "danger"); return redirect(url_for('auth.forgot_password_request_page'))

        if not expiry_time or expiry_time < datetime.datetime.now():
            flash("Token expired.", "danger")
            cursor.execute("UPDATE student_users SET reset_token = NULL, reset_token_expiry = NULL WHERE id = %s", (user['id'],))
            conn.commit()
            return redirect(url_for('auth.forgot_password_request_page'))

        if request.method == 'POST':
            password, confirm_pass = request.form.get('password'), request.form.get('confirm_password')
            if not all([password, confirm_pass]): flash("Fill all fields.", "warning"); return render_template('reset_password_form.html', token=token)
            if password != confirm_pass: flash("Passwords don't match.", "danger"); return render_template('reset_password_form.html', token=token)
            if password_error(password): flash(password_error(password), 'danger'); return render_template('reset_password_form.html', token=token)   # review 2026-12-18 (L-7)
            
            hashed_pass = generate_password_hash(password, method='pbkdf2:sha256')
            cursor.execute("UPDATE student_users SET password = %s, reset_token = NULL, reset_token_expiry = NULL, updated_at = NOW() WHERE id = %s", (hashed_pass, user['id']))
            conn.commit()
            flash('✅ Password reset! Please log in.', 'success')
            return redirect(url_for('auth.student_login_page'))
        
        return render_template('reset_password_form.html', token=token)

    except Exception as e:
        flash(f'Error resetting password: {e}', 'danger'); traceback.print_exc()
        return redirect(url_for('auth.forgot_password_request_page'))
    finally:
        if cursor: cursor.close()
        if conn and conn.is_connected(): conn.close()

# ----------------- NEW ROUTE: STUDENT CHANGE PASSWORD (LOGGED IN) -----------------
@auth.route('/change-password', methods=['GET', 'POST'])
def change_password_page():
    if 'student_id' not in session:
        flash("⚠️ Please log in to change your password.", "warning")
        return redirect(url_for('auth.student_login_page'))

    student_id = session['student_id']
    conn = None
    cursor = None
    
    # --- FIX START: Fetch Student Info for Sidebar ---
    student_app = None
    try:
        conn = get_db_connection()
        cursor = conn.cursor(dictionary=True)
        cursor.execute("SELECT * FROM applicants WHERE student_user_id = %s ORDER BY submitted_at DESC LIMIT 1", (student_id,))
        student_app = cursor.fetchone()
    except Exception as e:
        print(f"Error fetching student info for sidebar: {e}")
    # --- FIX END ---

    if request.method == 'POST':
        current_password = request.form.get('current_password')
        new_password = request.form.get('new_password')
        confirm_new_password = request.form.get('confirm_new_password')

        if not all([current_password, new_password, confirm_new_password]):
            flash("Please fill out all fields.", "danger")
            return redirect(url_for('auth.change_password_page'))

        if new_password != confirm_new_password:
            flash("New passwords do not match.", "danger")
            return redirect(url_for('auth.change_password_page'))

        if password_error(new_password):        # security review 2026-12-18 (L-7): the shared rule
            flash(password_error(new_password), "danger")
            return redirect(url_for('auth.change_password_page'))

        try:
            # Re-using existing connection
            cursor.execute("SELECT password FROM student_users WHERE id = %s", (student_id,))
            user = cursor.fetchone()

            if not user or not check_password_hash(user['password'], current_password):
                flash("Incorrect current password.", "danger")
                return redirect(url_for('auth.change_password_page'))

            hashed_new_password = generate_password_hash(new_password, method='pbkdf2:sha256')
            cursor.execute("UPDATE student_users SET password = %s, updated_at = NOW() WHERE id = %s", (hashed_new_password, student_id))
            conn.commit()
            
            flash("✅ Your password has been changed successfully.", "success")
            return redirect(url_for('views.application_status_page'))

        except Exception as e:
            flash(f"An error occurred: {e}", "danger")
            traceback.print_exc()
            return redirect(url_for('auth.change_password_page'))
        finally:
            if cursor: cursor.close()
            if conn: conn.close()
    
    # GET request: Render template with application data
    return render_template('change_password.html', 
                           student_logged_in=True, 
                           application=student_app)


# ----------------- APPLICATION FORM SUBMISSION (NEW STUDENT) -----------------
@auth.route('/submit_application', methods=['POST'])
def submit_application():
    if 'student_id' not in session: flash("⚠️ Log in to submit.", "warning"); return redirect(url_for('auth.student_login_page'))
    if request.method != 'POST': return redirect(url_for('views.new_student'))
    
    active_term = _get_active_term()
    if not active_term:
        flash("⚠️ Admissions are currently closed. Cannot submit application.", "warning")
        return redirect(url_for('views.home'))

    conn = None; cursor = None
    student_user_id = session['student_id']
    MAX_PHOTO_SIZE_MB, MAX_DOC_SIZE_MB = 5, 5

    try:
        conn = get_db_connection()
        if not conn:
            flash("Database error.", "danger")
            return redirect(url_for('views.new_student'))

        conn.start_transaction()
        cursor = conn.cursor(dictionary=True)

        # 1. Process Standard Files
        # 2026-11 audit (Phase 5): the three admission documents are REQUIRED for new students
        # and OPTIONAL for existing students (normally already on file; they can be uploaded
        # later from "My Documents" and are not needed to enroll).
        _is_old = (request.form.get('student_type', 'new') == 'old')
        # 2026-12-D (F1): the Form Settings decide which fields/uploads are shown and required.
        from website import form_settings as _fs
        _fs_eff = _fs.by_input_name('admission')
        _up_eff = _fs.by_input_name('uploads')
        files_to_upload = {
            'photo': ('2x2 Photo', MAX_PHOTO_SIZE_MB, _fs.upload_required('photo', not _is_old, False)),
            'shs_diploma_file_input': ('SHS Diploma', MAX_DOC_SIZE_MB, _fs.upload_required('shs_diploma_file_input', not _is_old, not _is_old)),
            'shs_card_file_input': ('SHS Card', MAX_DOC_SIZE_MB, _fs.upload_required('shs_card_file_input', not _is_old, not _is_old)),
            'birth_certificate_file_input': ('Birth Certificate', MAX_DOC_SIZE_MB, _fs.upload_required('birth_certificate_file_input', not _is_old, not _is_old))
        }
        processed_files = {}
        for key, (desc, max_size, is_required) in files_to_upload.items():
            if not _fs.is_visible(_up_eff, key):
                continue                      # hidden upload: never required, a posted file is ignored
            file_storage = request.files.get(key)
            data, fname, mtype, err = process_uploaded_file(file_storage, desc, max_size)
            if err: flash(f"⚠️ {err}", "danger"); return redirect(url_for('views.new_student'))
            if is_required and not data: flash(f"⚠️ {desc} is required.", "danger"); return redirect(url_for('views.new_student'))
            if data: processed_files[key] = {'data': data, 'filename': fname, 'mimetype': mtype}

        # 2. NEW: Handle Conditional PWD File
        physical_disability_status = request.form.get('physical_disability')
        if physical_disability_status == 'Yes' and _fs.is_visible(_fs_eff, 'physical_disability') \
                and _fs.is_visible(_up_eff, 'pwd_id_file_input'):
            pwd_file_storage = request.files.get('pwd_id_file_input')
            if pwd_file_storage and pwd_file_storage.filename:
                p_data, p_fname, p_mtype, p_err = process_uploaded_file(pwd_file_storage, "PWD/Medical Certificate", MAX_DOC_SIZE_MB)
                if p_err:
                    flash(f"⚠️ {p_err}", "danger")
                    return redirect(url_for('views.new_student'))
                processed_files['pwd_id_file_input'] = {'data': p_data, 'filename': p_fname, 'mimetype': p_mtype}
            elif _fs.upload_required('pwd_id_file_input', True, True):
                flash("⚠️ PWD ID or Medical Certificate is required when selecting 'Yes'.", "danger")
                return redirect(url_for('views.new_student'))

        # 3. Process Text Fields
        field_list = [
            'program_choice', 'last_name', 'first_name', 'middle_name', 'date_of_birth', 'place_of_birth',
            'sex', 'civil_status', 'religion', 'citizenship', 'mobile_number', 'email_address',
            'permanent_address_street_barangay', 'permanent_address_city_municipality',
            'permanent_address_province', 'permanent_address_postal_code',
            'cultural_minority_group', 'physical_disability',
            'date_of_application', 'academic_year', 'average_family_income',
            'father_name', 'father_occupation', 'father_company_address', 'father_contact_number',
            'mother_maiden_name', 'mother_occupation', 'mother_company_address', 'mother_contact_number',
            'guardian_name', 'guardian_occupation', 'guardian_company_address', 'guardian_contact_number',
            'senior_high_school', 'senior_high_school_address', 'senior_high_school_track_strand',
            'senior_high_school_year_from', 'senior_high_school_year_to',
            'tertiary_school', 'tertiary_school_address', 'tertiary_course',
            'tertiary_year_from', 'tertiary_year_to', 'agreements', 'final_submission_date'
        ]
        # Guardian is required, Father/Mother are not.
        req_text_fields = [f for f in field_list if f != 'final_submission_date' and f not in [
            'middle_name', 
            'father_name', 'father_occupation', 'father_company_address', 'father_contact_number',
            'mother_maiden_name', 'mother_occupation', 'mother_company_address', 'mother_contact_number',
            'tertiary_school', 'tertiary_school_address', 'tertiary_course', 
            'tertiary_year_from', 'tertiary_year_to'
        ]]
        req_date_fields = ['date_of_birth', 'date_of_application']
        # 2026-12-D (F1): a field switched to Optional is not required; a HIDDEN field is never
        # required, its posted value is ignored and a NOT NULL column gets its safe default.
        req_text_fields = [f for f in field_list if f != 'final_submission_date' and _fs.is_required(_fs_eff, f, f in req_text_fields)]
        
        # 2026-12-D (F9): permanent address from the PSGC dropdowns (validated). The three old text
        # columns are filled from the chosen places, in their old format, before the required check.
        from website import psgc as _psgc
        try:
            _addr_cols, _psgc_addr, _psgc_street = _psgc.address_from_post(request.form, required=True)
        except _psgc.AddressError as _ae:
            flash("⚠️ " + str(_ae), "danger")
            return redirect(url_for('views.new_student'))
        _addr_cols = _addr_cols or {}

        form_data = {}
        for field in field_list:
            val = _addr_cols[field] if field in _addr_cols else request.form.get(field)
            if not _fs.is_visible(_fs_eff, field):
                form_data[field] = _fs.admission_value(_fs_eff, field, None)
                continue
            if field in req_text_fields and (not val or not val.strip()): flash(f"⚠️ {field.replace('_',' ').title()} is required.", "danger"); return redirect(url_for('views.new_student'))
            if field in req_date_fields and not val: flash(f"⚠️ {field.replace('_',' ').title()} date required.", "danger"); return redirect(url_for('views.new_student'))
            if field == 'agreements' and val != 'Yes': flash("⚠️ Agree to terms.", "danger"); return redirect(url_for('views.new_student'))
            form_data[field] = val.strip() if val and isinstance(val, str) else val
        # Always the day the application is actually submitted; never the posted value.
        form_data['final_submission_date'] = date.today().isoformat()
        # 2026-12 (B): strand list + "Others" (the typed strand is stored)
        from website.strands import resolve_strand
        if _fs.is_visible(_fs_eff, 'senior_high_school_track_strand'):
            form_data['senior_high_school_track_strand'], _strand_err = resolve_strand(
                request.form.get('senior_high_school_track_strand'), request.form.get('senior_high_school_track_strand_other'))
            if _strand_err and not (not _fs.is_required(_fs_eff, 'senior_high_school_track_strand', True)
                                    and not (request.form.get('senior_high_school_track_strand') or '').strip()):
                flash("⚠️ " + _strand_err, "danger")
                return redirect(url_for('views.new_student'))
            if not form_data['senior_high_school_track_strand']:
                form_data['senior_high_school_track_strand'] = _fs.NA      # optional and left empty (NOT NULL column)

        # Validate Date of Birth (must be at least 16 years old)
        dob_str = form_data.get('date_of_birth')
        if dob_str:
            try:
                dob = date.fromisoformat(dob_str)
                today = date.today()
                age = today.year - dob.year - ((today.month, today.day) < (dob.month, dob.day))
                if age < 16:
                    flash("⚠️ You must be at least 16 years old to apply.", "danger")
                    return redirect(url_for('views.new_student'))
            except ValueError:
                flash("⚠️ Invalid Date of Birth format.", "danger")
                return redirect(url_for('views.new_student'))

        # Validate Mobile Number (must be 11 digits starting with 09)
        mobile = form_data.get('mobile_number', '')
        if mobile and not re.match(r'^09\d{9}$', mobile):
            flash("⚠️ Mobile number must be exactly 11 digits and start with 09 (e.g., 09123456789).", "danger")
            return redirect(url_for('views.new_student'))

        # Validate Guardian Contact Number (must be 11 digits starting with 09)
        guardian_contact = form_data.get('guardian_contact_number', '')
        if guardian_contact and not re.match(r'^09\d{9}$', guardian_contact):
            flash("⚠️ Guardian contact number must be exactly 11 digits and start with 09 (e.g., 09123456789).", "danger")
            return redirect(url_for('views.new_student'))

        # Validate Father Contact Number (if provided, must be 11 digits starting with 09)
        father_contact = form_data.get('father_contact_number', '')
        if father_contact and not re.match(r'^09\d{9}$', father_contact):
            flash("⚠️ Father's contact number must be exactly 11 digits and start with 09 (e.g., 09123456789).", "danger")
            return redirect(url_for('views.new_student'))

        # Validate Mother Contact Number (if provided, must be 11 digits starting with 09)
        mother_contact = form_data.get('mother_contact_number', '')
        if mother_contact and not re.match(r'^09\d{9}$', mother_contact):
            flash("⚠️ Mother's contact number must be exactly 11 digits and start with 09 (e.g., 09123456789).", "danger")
            return redirect(url_for('views.new_student'))

        # 2026-12-E (BUG-E02): serialise submissions of ONE student account. Without this lock a double
        # click / two tabs both pass the two duplicate SELECTs below and insert two applications.
        cursor.execute("SELECT id FROM student_users WHERE id = %s FOR UPDATE", (student_user_id,))
        cursor.fetchall()

        # Check for duplicate full name
        first_name = form_data.get('first_name', '').strip().lower()
        last_name = form_data.get('last_name', '').strip().lower()
        middle_name = form_data.get('middle_name', '').strip().lower()
        
        cursor.execute("""
            SELECT applicant_id FROM applicants 
            WHERE LOWER(TRIM(first_name)) = %s 
              AND LOWER(TRIM(last_name)) = %s 
              AND LOWER(TRIM(COALESCE(middle_name, ''))) = %s
        """, (first_name, last_name, middle_name))
        
        if cursor.fetchone():
            conn.rollback()
            flash('An applicant with this full name already exists. Please contact admissions if you believe this is an error.', 'danger')
            return redirect(url_for('views.new_student'))
        
        cursor.execute("SELECT applicant_id FROM applicants WHERE student_user_id = %s AND application_status IN ('Pending', 'In Review', 'Approved', 'Passed', 'Scheduled', 'Enrolling', 'Eligible for Enrollment')", (student_user_id,))
        if cursor.fetchone(): 
            conn.rollback()
            flash("⚠️ Active/Approved/Passed/Scheduled application exists.", "warning"); 
            return redirect(url_for('views.application_status_page'))

        student_type = request.form.get('student_type', 'new')
        old_student_id = (request.form.get('old_student_id') or '').strip().upper() or None
        if student_type == 'old' and old_student_id and not _valid_student_id(old_student_id):
            conn.rollback()
            flash(STUDENT_ID_RULE, 'danger')
            return redirect(url_for('views.new_student'))
        
        # Generate Admission ID (A-series) for new students
        new_control_number = None
        if student_type == 'new':
            new_control_number = _generate_admission_id(cursor)
            if not new_control_number:
                raise Exception("Failed to generate admission ID.")
        
        # 2026-11 audit (3.6): an existing student never becomes 'Passed' (that status belongs
        # to the new-student admission/exam workflow). They are 'Eligible for Enrollment'
        # until they submit the enrollment form, so going Back or leaving the form keeps
        # them eligible instead of showing them as an admission result.
        from website.enrollment_status import initial_status_for_application
        has_inventory = None
        if student_type == 'old':
            cursor.execute("""
                SELECT 1 FROM applicants 
                WHERE student_user_id = %s AND inventory_gender IS NOT NULL AND inventory_gender != '' 
                LIMIT 1
            """, (student_user_id,))
            has_inventory = cursor.fetchone()
        application_status = initial_status_for_application(student_type == 'old', bool(has_inventory))
        
        db_cols_app_insert = [
            'student_user_id', 'program_choice', 'last_name', 'first_name', 'middle_name', 'date_of_birth', 'place_of_birth', 'sex', 'civil_status', 
            'religion', 'citizenship', 'mobile_number', 'email_address', 'permanent_address_street_barangay', 
            'permanent_address_city_municipality', 'permanent_address_province', 'permanent_address_postal_code', 
            'cultural_minority_group', 'physical_disability', 'control_number', 'permit_control_no', 'old_student_id',
            'date_of_application', 'academic_year', 
            'average_family_income', 'father_name', 'father_occupation', 'father_company_address', 'father_contact_number', 
            'mother_maiden_name', 'mother_occupation', 'mother_company_address', 'mother_contact_number', 'guardian_name', 
            'guardian_occupation', 'guardian_company_address', 'guardian_contact_number', 'senior_high_school', 
            'senior_high_school_address', 'senior_high_school_track_strand', 'senior_high_school_year_from', 
            'senior_high_school_year_to', 'tertiary_school', 'tertiary_school_address', 'tertiary_course', 
            'tertiary_year_from', 'tertiary_year_to', 'agreements', 'final_submission_date', 'photo', 'photo_mimetype',
            'shs_diploma_file', 'shs_diploma_filename', 'shs_diploma_mimetype', 'shs_card_file', 'shs_card_filename', 
            'shs_card_mimetype', 'birth_certificate_file', 'birth_certificate_filename', 'birth_certificate_mimetype', 
            'application_status', 'submitted_at', 'last_updated_at', 'exam_status', 'enrollment_student_type',
            'pwd_id_file', 'pwd_id_filename', 'pwd_id_mimetype'
        ]
        now_dt = datetime.datetime.now()
        
        val_map = {
            'student_user_id': student_user_id, 'control_number': new_control_number, 'permit_control_no': None,
            'old_student_id': old_student_id, 'academic_year': active_term['year_name'],
            'photo': processed_files.get('photo', {}).get('data'),
            'photo_mimetype': processed_files.get('photo', {}).get('mimetype'),
            'shs_diploma_file': processed_files.get('shs_diploma_file_input', {}).get('data'),
            'shs_diploma_filename': processed_files.get('shs_diploma_file_input', {}).get('filename'),
            'shs_diploma_mimetype': processed_files.get('shs_diploma_file_input', {}).get('mimetype'),
            'shs_card_file': processed_files.get('shs_card_file_input', {}).get('data'),
            'shs_card_filename': processed_files.get('shs_card_file_input', {}).get('filename'),
            'shs_card_mimetype': processed_files.get('shs_card_file_input', {}).get('mimetype'),
            'birth_certificate_file': processed_files.get('birth_certificate_file_input', {}).get('data'),
            'birth_certificate_filename': processed_files.get('birth_certificate_file_input', {}).get('filename'),
            'birth_certificate_mimetype': processed_files.get('birth_certificate_file_input', {}).get('mimetype'),
            'pwd_id_file': processed_files.get('pwd_id_file_input', {}).get('data'),
            'pwd_id_filename': processed_files.get('pwd_id_file_input', {}).get('filename'),
            'pwd_id_mimetype': processed_files.get('pwd_id_file_input', {}).get('mimetype'),
            'application_status': application_status, 'submitted_at': now_dt, 'last_updated_at': now_dt, 
            'exam_status': None, 'enrollment_student_type': 'Existing' if student_type == 'old' else 'New'
        }

        app_insert_vals = [val_map.get(col, form_data.get(col)) for col in db_cols_app_insert]
        
        if len(app_insert_vals) != len(db_cols_app_insert):
            raise Exception(f"Internal error: Mismatch {len(app_insert_vals)} vs {len(db_cols_app_insert)}.")

        insert_cursor = conn.cursor()
        query = f"INSERT INTO applicants (`{ '`, `'.join(db_cols_app_insert) }`) VALUES ({ ', '.join(['%s']*len(db_cols_app_insert)) })"
        insert_cursor.execute(query, tuple(app_insert_vals))
        new_applicant_id = insert_cursor.lastrowid
        insert_cursor.close()
        if _psgc_addr:
            _psgc.save_address_raw(cursor, new_applicant_id, _psgc_addr, _psgc_street, 'student')
        # 2026-11 audit (6.1): the autosaved draft is discarded with the submission
        _delete_form_drafts(cursor, student_user_id, ('admission',))
        
        conn.commit()

        # --- OPTIONAL: Notify Admin of New Application (Respects Toggle) ---
        if _is_email_trigger_enabled('email_trigger_admin'):
            admin_email = current_app.config.get('ADMIN_EMAIL')
            if admin_email:
                applicant_name = f"{form_data.get('first_name')} {form_data.get('last_name')}"
                email_subject = f"New Student Application: {applicant_name}"
                email_body = f"""
                <h3>New Application Received</h3>
                <p><strong>Applicant:</strong> {applicant_name}</p>
                <p><strong>Program:</strong> {form_data.get('program_choice')}</p>
                <p><strong>Type:</strong> {student_type.title()}</p>
                <p>Please log in to the admin panel to review.</p>
                """
                _send_email(email_subject, [admin_email], email_body)
        # -------------------------------------------------------------------
        
        if application_status == 'Passed':
            flash("✅ Application submitted! Please complete the enrollment & inventory form to proceed.", "success")
            return redirect(url_for('views.enrollment_form_page', applicant_id=new_applicant_id))
        else: 
            flash("✅ Application submitted! Check status now.", "success")
            return redirect(url_for('views.application_status_page'))

    except Exception as e:
        if conn: conn.rollback()
        flash(f"⚠️ Error submitting: {e}", "danger"); traceback.print_exc()
        return redirect(url_for('views.new_student'))
    finally:
        if cursor: cursor.close()
        if conn and conn.is_connected(): conn.close()


# ----------------- STUDENT ENROLLMENT ROUTES -----------------
# P1-09: the duplicate auth.enrollment_form_page view (same URL as
# views.enrollment_form_page, never reachable because views registers first)
# was removed; all links now use views.enrollment_form_page.

# Helper to get Program ID from Title (needed because applicants table stores Title)
def _get_program_id_by_title(cursor, title):
    cursor.execute("SELECT program_id FROM programs WHERE title = %s", (title,))
    res = cursor.fetchone()
    if res:
        if isinstance(res, dict): return res['program_id']
        return res[0]
    return None

# Helper to auto-assign a section based on capacity
def _assign_section_automatically(cursor, applicant_id, program_id, year_level):
    """
    Finds available sections for the program and year level.
    Assigns the student to the FIRST section with space (First-Come, First-Served).
    Returns the assigned section_id or None if all sections are full.
    """
    # 1. Get all active sections for this program and year, ordered by letter (A, B, C).
    # 2026-11 audit (4.2): the year is compared by NUMBER ('3rd Year' == 'Third Year') and a
    # section whose name disagrees with its year level ('1A' stored as 3rd Year) is skipped.
    from website.sections.year_rules import same_year_sections
    cursor.execute("""
        SELECT id, section_name, max_students, year_level
        FROM sections 
        WHERE program_id = %s AND is_active = TRUE 
        ORDER BY section_letter ASC, section_name ASC
    """, (program_id,))
    sections = same_year_sections([r if isinstance(r, dict) else
                                   {'id': r[0], 'section_name': r[1], 'max_students': r[2], 'year_level': r[3]}
                                   for r in cursor.fetchall()], year_level)

    if not sections:
        print(f"No sections found for {program_id} {year_level}")
        return None

    for section in sections:
        # Handle both dictionary and tuple cursors for safety
        if isinstance(section, dict):
            sec_id = section['id']
            sec_name = section['section_name']
            max_students = section['max_students']
        else:
            sec_id = section[0]
            sec_name = section[1]
            max_students = section[2]

        # 2. Check current count for this section
        cursor.execute("SELECT COUNT(*) as count FROM applicants WHERE section_id = %s", (sec_id,))
        res = cursor.fetchone()
        
        current_count = 0
        if res:
            if isinstance(res, dict):
                current_count = res['count']
            else:
                current_count = res[0]

        # 3. If space exists, assign immediately (First-Come, First-Served Logic)
        if current_count < max_students:
            # Execute Update
            cursor.execute("""
                UPDATE applicants 
                SET section_id = %s, is_section_permanent = TRUE 
                WHERE applicant_id = %s
            """, (sec_id, applicant_id))
            
            print(f"Auto-assigned applicant {applicant_id} to section {sec_name} ({current_count + 1}/{max_students})")
            return sec_id
    
    print(f"All sections full for {program_id} {year_level}")
    return None

@auth.route('/admin/manage-sections/capacity', methods=['POST'])
def admin_sections_bulk_capacity():
    """Bulk capacity: {ids, capacity, resolution?, mode: 'preview'|'apply'} -> JSON plan."""
    if session.get('user_role') not in ['admin', 'registrar']:
        return jsonify({"success": False, "message": "Unauthorized"}), 403
    from website.sections import capacity as _cap
    data = request.get_json(silent=True) or {}
    mode = data.get('mode', 'preview')
    resolution = data.get('resolution') or None
    conn = None
    try:
        ids = _cap.parse_ids(data.get('ids'))
        new_capacity = _cap.parse_capacity(data.get('capacity'))
        conn = get_db_connection()
        if not conn:
            return jsonify({"success": False, "message": "The database is not available. Nothing was changed."}), 503
        if mode == 'apply':
            result = _cap.apply(conn, ids, new_capacity, resolution,
                                session.get('user_name') or str(session.get('user_id')), session.get('user_role'))
            if result['blocked']:
                return jsonify({"success": False, "message": (
                    f"{result['conflicts']} section(s) already hold more students than {new_capacity}. "
                    "Choose how to handle them, then confirm again."), **result}), 409
            return jsonify({"success": True, "message": f"Capacity updated for {result['updated']} section(s).", **result})
        cur = conn.cursor(dictionary=True)
        try:
            result = _cap.preview(cur, ids, new_capacity, resolution)
        finally:
            cur.close()
        return jsonify({"success": True, **result})
    except _cap.CapacityError as e:
        return jsonify({"success": False, "message": str(e)}), 400
    except Exception as e:
        print(f"Error in bulk capacity: {e}")
        traceback.print_exc()
        return jsonify({"success": False, "message": "Could not update the capacities. Nothing was changed."}), 500
    finally:
        if conn: conn.close()


@auth.route('/admin/manage-sections', methods=['GET', 'POST'])
def admin_manage_sections():
    if session.get('user_role') not in ['admin', 'registrar']: 
        return redirect(url_for('auth.admin'))

    conn = None
    cursor = None
    try:
        conn = get_db_connection()
        cursor = conn.cursor(dictionary=True)

        # --- HANDLE POST REQUESTS ---
        if request.method == 'POST':
            action = request.form.get('action')
            
            # 1. GENERATE SECTIONS
            if action == 'generate':
                program_id = request.form.get('program_id')
                year_level = request.form.get('year_level')
                num_sections = int(request.form.get('num_sections'))
                max_students = int(request.form.get('max_students'))
                semester = int(request.form.get('semester', 1))
                
                cursor.execute("SELECT setting_value FROM system_settings WHERE setting_key = 'school_year'")
                row = cursor.fetchone()
                school_year = row['setting_value'] if row else None
                
                import string
                letters = string.ascii_uppercase[:num_sections]
                year_digit = year_level[0]
                for letter in letters:
                    # Use the same naming convention as the faculty "Manage Sections"
                    # hub ("1A" without the program code prefix) so sections appear
                    # consistently across the grading system and scheduling hub.
                    section_name = f"{year_digit}{letter}"
                    cursor.execute("""
                        INSERT INTO sections (program_id, year_level, section_name, section_letter, max_students, semester, school_year)
                        VALUES (%s, %s, %s, %s, %s, %s, %s)
                        ON DUPLICATE KEY UPDATE max_students = %s,
                            is_active = IF(id IN (SELECT section_id FROM section_archives WHERE is_archived = 1), is_active, TRUE)
                    """, (program_id, year_level, section_name, letter, max_students, semester, school_year, max_students))
                conn.commit()
                flash(f"Generated {num_sections} sections.", "success")

            # 2. EDIT SECTION
            elif action == 'edit_section':
                from website.sections import capacity as _cap
                section_id = request.form.get('section_id')
                is_active = True if request.form.get('is_active_edit') else False
                try:
                    max_students = _cap.parse_capacity(request.form.get('max_students_edit'))
                except _cap.CapacityError as ce:
                    max_students, cap_error = None, str(ce)
                else:
                    cap_error = None
                    cursor.execute("SELECT COUNT(*) AS n FROM applicants WHERE section_id = %s", (section_id,))
                    assigned = cursor.fetchone()['n']
                    if assigned > max_students:
                        cap_error = (f"This section has {assigned} assigned student(s); the capacity cannot be "
                                     f"lower than that. Move students first or enter at least {assigned}.")
                cursor.execute("SELECT 1 FROM section_archives WHERE section_id = %s AND is_archived = 1", (section_id,))
                archived = cursor.fetchone()
                if cap_error:
                    flash(cap_error, "danger")
                elif is_active and archived:
                    flash("This section is archived. Restore it before making it active.", "danger")
                else:
                    cursor.execute("UPDATE sections SET max_students = %s, is_active = %s WHERE id = %s", (max_students, is_active, section_id))
                    conn.commit()
                    flash("Section updated.", "success")

            # 3. DELETE SECTION
            # Phase 8: delete only unused sections; archive the others (website/sections/protection.py)
            elif action in ('delete_section', 'archive_section', 'restore_section'):
                from website import db as _db
                from website.sections import protection
                actor = _checkin_actor()
                section_id = request.form.get('section_id')
                try:
                    if action == 'delete_section':
                        name = protection.delete(actor, section_id)
                        msg = f'Section "{name}" deleted.'
                    elif action == 'archive_section':
                        sec = protection.archive(actor, section_id, request.form.get('reason'))
                        msg = f'Section "{protection.display_name(sec)}" archived. Its records are kept; it no longer takes new students.'
                    else:
                        sec = protection.restore(actor, section_id, request.form.get('reason'))
                        msg = f'Section "{protection.display_name(sec)}" restored.'
                    _db.session.commit()
                    flash(msg, "success")
                except protection.SectionError as e:
                    _db.session.rollback()
                    flash(' '.join(e.messages), "danger")

            # 4. EQUALIZE / DISTRIBUTE STUDENTS
            elif action == 'distribute_year_level':
                from website.sections import arrange_service
                program_title = request.form.get('program_title')
                year_str = request.form.get('year_level')
                cursor.execute("SELECT program_id FROM programs WHERE title = %s", (program_title,))
                prog_row = cursor.fetchone()
                if not prog_row:
                    flash("Program not found.", "danger")
                elif arrange_service.extended():
                    # 2026-12-H (CR-3): never saves at once any more; opens the preview (apply and undo are there)
                    return redirect(url_for('section_tools.arrange', program_id=prog_row['program_id'], year=year_str,
                                            method='equalize', preview='1'))
                else:
                    program_id = prog_row['program_id']
                    # 2026-11 audit (4.2): only sections of that year (by number; mislabeled sections skipped)
                    from website.sections.year_rules import same_year_sections
                    cursor.execute("SELECT id, max_students, section_name, year_level FROM sections WHERE program_id = %s AND is_active = TRUE ORDER BY section_letter, section_name", (program_id,))
                    sections = same_year_sections(cursor.fetchall(), year_str)
                    # Scope matches the counts on this page: every active enrollee PLUS anyone
                    # already holding a section (their seat is counted either way).
                    cursor.execute("""
                        SELECT applicant_id FROM applicants
                        WHERE program_choice = %s AND enrollment_year_level = %s
                          AND (application_status IN ('Enrolling', 'Enrolled', 'Eligible for Enrollment')
                               OR section_id IS NOT NULL)
                        ORDER BY last_name, applicant_id
                    """, (program_title, year_str))
                    all_students = cursor.fetchall()

                    if not sections:
                        flash("No active sections to distribute into.", "warning")
                    elif not all_students:
                        flash("No students to distribute for this year level.", "warning")
                    else:
                        base_count = len(all_students) // len(sections)
                        remainder = len(all_students) % len(sections)
                        idx = 0
                        placed = 0
                        overflow = 0
                        for i, sec in enumerate(sections):
                            target = base_count + (1 if i < remainder else 0)
                            target = min(target, sec['max_students'])
                            for _ in range(target):
                                if idx < len(all_students):
                                    cursor.execute("UPDATE applicants SET section_id = %s, is_section_permanent = TRUE WHERE applicant_id = %s", (sec['id'], all_students[idx]['applicant_id']))
                                    idx += 1
                                    placed += 1
                        # More students than seats: fill whatever space is left anywhere.
                        while idx < len(all_students):
                            sid = all_students[idx]['applicant_id']
                            idx += 1
                            for sec in sections:
                                cursor.execute("SELECT COUNT(*) AS count FROM applicants WHERE section_id = %s", (sec['id'],))
                                if cursor.fetchone()['count'] < sec['max_students']:
                                    cursor.execute("UPDATE applicants SET section_id = %s, is_section_permanent = TRUE WHERE applicant_id = %s", (sec['id'], sid))
                                    placed += 1
                                    break
                            else:
                                overflow += 1

                        conn.commit()
                        flash(f"Students distributed equally across {len(sections)} sections ({placed} placed).", "success")
                        if overflow:
                            flash(f"{overflow} student(s) left unassigned - all sections are full.", "warning")
            
            return redirect(url_for('auth.admin_manage_sections'))

        # --- HANDLE GET REQUEST (THE FIX IS HERE) ---
        
        # 1. Fetch Page Content & System Settings (This fixes the 'content' undefined error)
        content = {}
        cursor.execute("SELECT content_key, content_value FROM page_content")
        for row in cursor.fetchall():
            content[row['content_key']] = row['content_value']
            
        cursor.execute("SELECT setting_key, setting_value FROM system_settings")
        for row in cursor.fetchall():
            content[row['setting_key']] = row['setting_value']

        # 2. Fetch Programs for Dropdown
        cursor.execute("SELECT program_id, title FROM programs ORDER BY title")
        programs = cursor.fetchall()
        
        # 3. Fetch All Sections with Student Counts
        cursor.execute("""
            SELECT s.*, p.title as program_title,
            (SELECT COUNT(*) FROM applicants a WHERE a.section_id = s.id) as current_students,
            (SELECT sa.is_archived FROM section_archives sa WHERE sa.section_id = s.id) as is_archived,
            (SELECT sa.reason FROM section_archives sa WHERE sa.section_id = s.id AND sa.is_archived = 1) as archive_reason
            FROM sections s
            JOIN programs p ON s.program_id = p.program_id
            ORDER BY p.title, s.year_level, s.section_letter
        """)
        all_sections = cursor.fetchall()
        
        # 4. Group Data for UI
        sections_by_program_year = defaultdict(lambda: defaultdict(list))
        for sec in all_sections:
            sections_by_program_year[sec['program_title']][sec['year_level']].append(sec)

        # 5. Get Sidebar Stats
        _, stats = _get_all_applications_and_stats() 

        return render_template('admin_manage_sections.html', 
                               programs=programs, 
                               sections_by_program_year=sections_by_program_year,
                               school_years=sorted({s['school_year'] for s in all_sections if s.get('school_year')}, reverse=True),
                               content=content, # <--- Passing the dictionary to the template
                               stats=stats, 
                               active_page='manage_sections')

    except Exception as e:
        print(f"Error in manage sections: {e}")
        traceback.print_exc()
        flash(f"Error: {e}", "danger")
        return redirect(url_for('auth.admin_dashboard'))
    finally:
        if cursor: cursor.close()
        if conn: conn.close()

def _section_masterlist_rows(section_id):
    """(section, students, statuses) for one section masterlist.

    Shared by the printable page and the Excel download so both always show the
    same students. `section` is None when the id no longer exists.
    """
    statuses = request.args.getlist('status') or ['Enrolled', 'Enrolling']
    conn = get_db_connection()
    cursor = conn.cursor(dictionary=True)
    try:
        cursor.execute("""SELECT s.*, p.title AS program_title, p.program_code
                          FROM sections s LEFT JOIN programs p ON p.program_id = s.program_id WHERE s.id = %s""", (section_id,))
        section = cursor.fetchone()
        if not section:
            return None, [], statuses
        placeholders = ', '.join(['%s'] * len(statuses))
        cursor.execute(f"""
            SELECT a.applicant_id, a.student_user_id, a.old_student_id, a.control_number, a.last_name, a.first_name,
                   a.middle_name, a.sex, a.application_status, a.enrollment_student_type, a.enrollment_year_level,
                   a.enrollment_semester, a.academic_year, a.mobile_number,
                   (SELECT cn.number FROM control_numbers cn JOIN academic_terms t ON t.id = cn.academic_term_id
                     WHERE cn.student_user_id = a.student_user_id AND t.is_active = 1 LIMIT 1) AS enrollment_control_number
            FROM applicants a
            WHERE a.section_id = %s AND a.application_status IN ({placeholders})
            ORDER BY a.last_name, a.first_name, a.middle_name
        """, (section_id, *statuses))
        return section, cursor.fetchall(), statuses
    finally:
        cursor.close()
        conn.close()


def _section_masterlist_term_labels(section):
    term = _get_active_term()
    semester_label = {1: '1st Semester', 2: '2nd Semester', 3: 'Summer'}.get(section.get('semester')) if section.get('semester') else None
    return (section.get('school_year') or (term['year_name'] if term else ''),
            semester_label or (term['semester'] if term else ''))


@auth.route('/admin/sections/<int:section_id>/masterlist')
def print_section_masterlist(section_id):
    """2026-11 audit (4.1): printable A4 masterlist of one section, with the complete
    institution name, academic year, semester, course, year level and section."""
    if session.get('user_role') not in ['admin', 'registrar', 'guidance', 'osa', 'secretary']:
        return redirect(url_for('auth.admin_login'))
    try:
        section, students, statuses = _section_masterlist_rows(section_id)
    except Exception as e:
        print(f"Error printing masterlist: {e}")
        traceback.print_exc()
        flash("The masterlist could not be prepared.", "danger")
        return redirect(url_for('auth.admin_manage_sections'))
    if not section:
        flash("Section not found.", "danger")
        return redirect(url_for('auth.admin_manage_sections'))
    academic_year, semester = _section_masterlist_term_labels(section)
    return render_template('section_masterlist_print.html', section=section, students=students,
                           academic_year=academic_year, semester=semester,
                           statuses=statuses, printed_at=datetime.datetime.now())


@auth.route('/admin/sections/<int:section_id>/masterlist/download')
def download_section_masterlist(section_id):
    """Download the same section masterlist as an Excel (.xlsx) file."""
    if session.get('user_role') not in ['admin', 'registrar', 'guidance', 'osa', 'secretary']:
        return redirect(url_for('auth.admin_login'))
    try:
        section, students, statuses = _section_masterlist_rows(section_id)
    except Exception as e:
        print(f"Error downloading masterlist: {e}")
        traceback.print_exc()
        flash("The masterlist could not be prepared.", "danger")
        return redirect(url_for('auth.admin_manage_sections'))
    if not section:
        flash("Section not found.", "danger")
        return redirect(url_for('auth.admin_manage_sections'))

    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font
    from .branding import INSTITUTION_NAME

    academic_year, semester = _section_masterlist_term_labels(section)
    program_label = section.get('program_title') or section.get('program_id') or ''
    program_code = section.get('program_code') or section.get('program_id') or ''

    wb = Workbook()
    ws = wb.active
    ws.title = 'Section Masterlist'
    ws.append([INSTITUTION_NAME])
    ws.append(['Section Masterlist'])
    ws.append(['Program: %s (%s)' % (program_label, program_code)])
    ws.append(['Academic Year:', academic_year or '', 'Semester:', semester or ''])
    ws.append(['Year Level:', section.get('year_level') or '', 'Course:', program_code,
               'Section:', section.get('section_name') or ''])
    ws.append(['Students:', len(students), 'Capacity:', section.get('max_students') or ''])
    ws.append([])
    ws.append(['#', 'Student No.', 'Student Name', 'Sex', 'Type', 'Status'])
    for cell in ws[8]:
        cell.font = Font(bold=True)
        cell.alignment = Alignment(horizontal='center')
    ws['A1'].font = Font(bold=True, size=13)
    ws['A2'].font = Font(bold=True, size=12)
    for i, student in enumerate(students, 1):
        middle = (student.get('middle_name') or '')
        middle = (' ' + middle[:1] + '.') if middle else ''
        ws.append([
            i,
            student.get('old_student_id') or student.get('control_number') or '',
            '%s, %s%s' % ((student.get('last_name') or '').upper(), student.get('first_name') or '', middle),
            (student.get('sex') or '')[:1],
            student.get('enrollment_student_type') or '',
            student.get('application_status') or '',
        ])
    for col, width in zip('ABCDEF', (6, 18, 48, 7, 12, 15)):
        ws.column_dimensions[col].width = width
    ws.freeze_panes = 'A9'
    ws.append([])
    ws.append(['', 'Total students: %d' % len(students)])

    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    safe_name = re.sub(r'[^A-Za-z0-9_-]+', '_', '%s_%s' % (program_code, section.get('section_name') or 'section')).strip('_')
    filename = 'Section_Masterlist_%s_%s.xlsx' % (safe_name or str(section_id), datetime.date.today())
    return send_file(buf, as_attachment=True, download_name=filename,
                     mimetype='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')


@auth.route('/api/get-sections')
def api_get_sections():
    # Security review 2026-12-18 (M-2): staff or a signed-in student (enrollment form)
    if not (session.get('user_role') or session.get('is_superadmin') or session.get('student_id')):
        return jsonify({"error": "Unauthorized"}), 401
    program_title = request.args.get('program')
    year_level = request.args.get('year')
    
    conn = get_db_connection()
    cursor = conn.cursor(dictionary=True)
    
    cursor.execute("SELECT program_id FROM programs WHERE title = %s", (program_title,))
    res = cursor.fetchone()
    
    sections = []
    if res:
        prog_id = res['program_id']
        # Modified query to include current count
        cursor.execute("""
            SELECT s.id, s.section_name, s.max_students,
            (SELECT COUNT(*) FROM applicants a WHERE a.section_id = s.id) as current_count
            FROM sections s
            WHERE s.program_id = %s AND s.year_level = %s AND s.is_active = TRUE 
            ORDER BY s.section_name
        """, (prog_id, year_level))
        sections = cursor.fetchall()
    
    cursor.close()
    conn.close()
    return jsonify(sections)

def _save_enrollment_edit(applicant_id, student_user_id):
    """2026-12-H (CR-1): the update-only save (website/student_edit.py) and the answer to the student."""
    from website import student_edit as _se
    conn = get_db_connection()
    try:
        _t = _get_active_term()
        changed = _se.update_enrollment(conn, applicant_id, student_user_id, request.form, request.files, _t['id'] if _t else None,
                                        process_uploaded_file, _clean_non_negative_int)
        cur = conn.cursor()
        _delete_form_drafts(cur, student_user_id, ('enrollment',))
        conn.commit()
        cur.close()
        flash("✅ Your enrollment form was updated." if changed else "Nothing was changed.", "success" if changed else "info")
    except _se.EditError as e:
        flash("⚠️ " + str(e), "danger")
        from website import form_settings as _fs
        cur = conn.cursor(dictionary=True)
        cur.execute("SELECT application_status FROM applicants WHERE applicant_id = %s AND student_user_id = %s", (applicant_id, student_user_id))
        app = cur.fetchone()
        cur.close()
        if app and _fs.student_can('enrollment', app):                 # a correctable mistake: back to the form
            return redirect(url_for('views.enrollment_form_page', applicant_id=applicant_id))
    finally:
        conn.close()
    return redirect(url_for('views.application_status_page'))


@auth.route('/enrollment-form/<int:applicant_id>/update', methods=['POST'])
def update_enrollment_form(applicant_id):
    """2026-12-H (CR-1): an Enrolling / Enrolled student corrects the submitted enrollment form (inventory and files only)."""
    if 'student_id' not in session:
        flash("⚠️ Please log in to edit your enrollment form.", "warning")
        return redirect(url_for('auth.student_login_page'))
    from website import feature_flags, form_settings as _fs
    if not feature_flags.enabled(_fs.EXTENDED_FLAG):
        flash(_fs.OFF_MESSAGES['enrollment'], "warning")
        return redirect(url_for('views.application_status_page'))
    return _save_enrollment_edit(applicant_id, session['student_id'])


# 2. Update the submit_enrollment function
@auth.route('/submit-enrollment/<int:applicant_id>', methods=['POST'])
def submit_enrollment(applicant_id):
    if 'student_id' not in session:
        flash("⚠️ Please log in to submit enrollment.", "warning")
        return redirect(url_for('auth.student_login_page'))

    student_user_id = session['student_id']
    conn = None
    cursor = None
    try:
        conn = get_db_connection()
        cursor = conn.cursor(dictionary=True)
        
        # Fetch Application Data
        cursor.execute("SELECT * FROM applicants WHERE applicant_id = %s AND student_user_id = %s", (applicant_id, student_user_id))
        application = cursor.fetchone()
        
        if not application:
            flash("Application not found or unauthorized.", "danger")
            return redirect(url_for('views.application_status_page'))

        # 2026-12-H (CR-1): a form that is already submitted is corrected on the update-only path, also when it is
        # posted from an old tab; the enrollment steps below (status, section, ID, fees) never run a second time.
        from website import form_settings as _fs
        if application['application_status'] in ('Enrolling', 'Enrolled') and _fs.student_permissions(application)['extended']:
            return _save_enrollment_edit(applicant_id, student_user_id)

        # Phase 9: the same gate as the GET form (views.enrollment_form_page). Without it a
        # Pending / Rejected / Failed applicant, or an already enrolled student, could POST
        # this form directly and become 'Enrolling' with a permanent ID and fees.
        if application['application_status'] not in ('Passed', 'Enrolling', 'Eligible for Enrollment'):
            flash(f"This application is not ready for enrollment (Status: {application['application_status']}).", "warning")
            return redirect(url_for('views.application_status_page'))
        _active = _get_active_term()
        if _active:
            cursor.execute("SELECT 1 FROM enrollment_checkins WHERE student_user_id = %s AND academic_term_id = %s AND active = 1",
                           (student_user_id, _active['id']))
            if cursor.fetchone():
                flash("You are already officially enrolled for this term. Contact the Registrar's Office for changes.", "warning")
                return redirect(url_for('views.application_status_page'))

        # 2026-12-D (F1): the school can stop students from changing a SUBMITTED enrollment form
        if application['application_status'] == 'Enrolling' and not _fs.form_editable('enrollment'):
            flash("Your enrollment form is already submitted and editing is turned off. Contact the Registrar's Office for changes.", "warning")
            return redirect(url_for('views.application_status_page'))
        _fs_eff = _fs.by_input_name('enrollment')
        _up_eff = _fs.by_input_name('uploads')

        # Check User Type (New vs Old)
        cursor.execute("SELECT student_type FROM student_users WHERE id = %s", (student_user_id,))
        user_data = cursor.fetchone()
        student_type_val = user_data['student_type'] if user_data else 'new'
        
        # Get Basic Form Data
        year_level = request.form.get('year_level')
        semester = request.form.get('semester')
        program_choice = request.form.get('program_choice')
        manual_section_id = request.form.get('section_id') 

        update_clauses = []
        update_values = []

        # --- 1. HANDLE DOCUMENTS (Existing Logic) ---
        enrollment_files_map = {
            'enrollment_shs_card_file_input': 'enrollment_shs_card',
            'enrollment_shs_diploma_file_input': 'enrollment_shs_diploma',
            'enrollment_good_moral_file_input': 'enrollment_good_moral',
            'enrollment_psa_birth_file_input': 'enrollment_psa_birth',
            'enrollment_photos_2x2_file_input': 'enrollment_photos_2x2',
            'enrollment_entrance_fee_proof_file_input': 'enrollment_entrance_fee_proof',
            'enrollment_voters_id_file_input': 'enrollment_voters_id',
            'enrollment_cbs_file_input': 'enrollment_cbs',
            'enrollment_brgy_cert_file_input': 'enrollment_brgy_cert'
        }
        
        for form_name, db_prefix in enrollment_files_map.items():
            if not _fs.is_visible(_up_eff, form_name):
                continue                  # 2026-12-D (F1): hidden upload - a posted file is ignored
            file_storage = request.files.get(form_name)
            if not (file_storage and file_storage.filename) and _fs.upload_required(form_name, True, False) \
                    and not application.get(db_prefix + '_filename'):
                flash("⚠️ Please upload the required document: %s." % _fs.effective('uploads')[form_name]['label'], "danger")
                return redirect(url_for('views.enrollment_form_page', applicant_id=applicant_id))
            if file_storage and file_storage.filename:
                file_data, filename, mimetype, error = process_uploaded_file(file_storage, "Document") 
                if not error:
                    update_clauses.extend([f"{db_prefix}_file = %s", f"{db_prefix}_filename = %s", f"{db_prefix}_mimetype = %s"])
                    update_values.extend([file_data, filename, mimetype])

        # --- 2. HANDLE INVENTORY FIELDS (NEW CODE) ---
        from website.student_edit import INVENTORY_MAP as inventory_map      # DB column -> HTML input name

        for db_col, form_name in inventory_map.items():
            if not _fs.accepts_edit(_fs_eff, form_name) and (application.get('application_status') == 'Enrolling'
                                                             or not _fs.is_visible(_fs_eff, form_name)):
                continue                  # 2026-12-D (F1): hidden / read-only field: the stored value is kept
            val = request.form.get(form_name)
            # Counts and ages are non-negative whole numbers: a student cannot submit
            # "-2" brothers, "1.5" children or a negative age.
            if db_col in ('inventory_age', 'inventory_father_age', 'inventory_mother_age',
                          'inventory_number_of_children', 'inventory_number_of_brothers',
                          'inventory_number_of_sisters'):
                val = _clean_non_negative_int(val)
            # We update even if empty string to allow clearing or setting data
            update_clauses.append(f"{db_col} = %s")
            update_values.append(val)

        # --- 3. SECTION LOGIC (Existing) ---
        section_id_to_update = None
        is_permanent = False
        
        if manual_section_id and student_type_val == 'old':
            # 2026-11 audit (4.2): enforced on the server, not only in the dropdown
            from website.sections.year_rules import assert_section_allowed, SectionRuleError
            try:
                assert_section_allowed(cursor, manual_section_id, year_level, program_title=program_choice)
            except SectionRuleError as e:
                flash(f"⚠️ {e}", "danger")
                return redirect(url_for('views.enrollment_form_page', applicant_id=applicant_id))
            section_id_to_update = manual_section_id
            is_permanent = True 
        elif program_choice and year_level:
            # AUTO-PLACE anyone who still has no section: 1A fills first, then 1B, 1C...
            # Students who already hold a section keep it (a re-submit after "Equalize"
            # must not drag them back into section A), unless they shifted programs.
            cursor.execute("SELECT program_id FROM programs WHERE title = %s", (program_choice,))
            prog_res = cursor.fetchone()
            if prog_res:
                program_code = prog_res['program_id']
                keep_existing = False
                if application.get('section_id'):
                    # 2026-11 audit (4.2): keep the current section only when it is of the same
                    # program AND of the student's (possibly new) year level
                    from website.sections.year_rules import load_section, check_section_for_student
                    sec_res = load_section(cursor, application['section_id'])
                    keep_existing = bool(sec_res and check_section_for_student(sec_res, year_level, program_code) is None)

                if not keep_existing:
                    section_id_to_update = _assign_section_automatically(cursor, applicant_id, program_code, year_level)
                    if section_id_to_update:
                        is_permanent = True

        # --- 4. CORE FIELDS (Existing) ---
        update_clauses.extend([
            "enrollment_student_type = %s",
            "enrollment_year_level = %s",
            "enrollment_semester = %s",
            "program_choice = %s", 
            "application_status = 'Enrolling'", # STATUS SET TO ENROLLING ON SUBMIT
            "last_updated_at = %s"
        ])
        
        db_student_type_str = 'Existing' if student_type_val == 'old' else 'New'
        update_values.extend([db_student_type_str, year_level, semester, program_choice, datetime.datetime.now()])
        # 2026-12 QA: record the academic year the student is enrolling in (the active term), as
        # the re-enrollment does. Applicants keep the year of their APPLICATION otherwise, so a
        # freshman who applied in 2026-2027 but enrolls in 2027-2028 was listed and filtered
        # under the wrong school year.
        if _active:
            update_clauses.append("academic_year = %s")
            update_values.append(_active['year_name'])

        if section_id_to_update:
            update_clauses.append("section_id = %s")
            update_values.append(section_id_to_update)
            update_clauses.append("is_section_permanent = %s")
            update_values.append(is_permanent)

        # --- 5. EXECUTE UPDATE ---
        query = f"UPDATE applicants SET {', '.join(update_clauses)} WHERE applicant_id = %s"
        update_values.append(applicant_id)
        
        update_cursor = conn.cursor()
        update_cursor.execute(query, tuple(update_values))

        # --- 6. PERMANENT STUDENT ID (NEW STUDENTS) ---
        # A00006 -> P202600363 as soon as the new student enrolls.
        # Skipped when a P-ID already exists, so re-submits / admin approval stay safe.
        new_permanent_id = _assign_permanent_student_id(cursor, applicant_id, student_type_val)
        generated_id_msg = f" Your Student ID: {new_permanent_id}." if new_permanent_id else ""

        # --- 7. AUTO BALANCE FROM BATCH ASSESSMENT MANAGEMENT ---
        # Re-reads the saved record (new year level / semester / program) and appends
        # every matching batch assessment to the student's ledger. Idempotent.
        cursor.execute("SELECT * FROM applicants WHERE applicant_id = %s", (applicant_id,))
        updated_student = cursor.fetchone()
        # 2026-11 audit (2.6): no charges from incomplete enrollment information. Fees are
        # assessed from the FINALIZED registration form; the old submit-time fee step only
        # runs if an administrator explicitly keeps it on (system setting).
        fees_added = (_auto_assign_fees(cursor, applicant_id, updated_student)
                      if updated_student and _legacy_fees_on_submit(cursor) else 0)
        _delete_form_drafts(cursor, student_user_id, ('enrollment', 're_enrollment'))

        conn.commit()
        update_cursor.close()

        fee_msg = (f" {fees_added} fee(s) added to your balance." if fees_added else
                   " Your assessment is prepared when the Registrar finalizes your registration form.")
        flash(f"✅ Enrollment and Inventory submitted successfully!{generated_id_msg}{fee_msg}", "success")
        return redirect(url_for('views.application_status_page'))

    except Exception as e:
        if conn: conn.rollback()
        print(f"Error submitting enrollment: {e}") # Debug print
        traceback.print_exc()
        flash(f"Error: {e}", "danger")
        return redirect(url_for('views.application_status_page'))
    finally:
        if cursor: cursor.close()
        if conn: conn.close()

def _re_enrollment_plan(app_data, active_term, submitted_program):
    """(program, year level, mode) for a continuing student's re-enrollment.

    mode 'shift'    : another program, allowed in a 1st semester only -> 1st Year;
    mode 'keep'     : round 3 (QA) - this is a RE-SUBMIT for the same term, so nothing
                      advances again (1st Yr 2nd Sem -> 2nd Yr on the first submit used to
                      become 3rd Yr on the second);
    mode 'progress' : the next level after the stored one; when the stored level or
                      semester is missing the current level is kept instead of saving
                      an empty one (that blocked the registration form and the check-in)."""
    current_program = app_data.get('program_choice')
    submitted_program = submitted_program or current_program
    # 2026-12 (D): a student whose enrollment was RETURNED ('Eligible for Enrollment' again, already
    # placed in this term) re-submits too; advancing again would skip a year.
    already = (app_data.get('application_status') in ('Enrolling', 'Eligible for Enrollment')
               and (app_data.get('academic_year') or '') == active_term['year_name']
               and (app_data.get('enrollment_semester') or '') == active_term['semester'])
    if already and submitted_program == current_program:
        return current_program, app_data.get('enrollment_year_level'), 'keep'
    if active_term['semester'] == '1st Semester' and submitted_program != current_program:
        return submitted_program, '1st Year', 'shift'
    if already:
        return current_program, app_data.get('enrollment_year_level'), 'progress'
    nxt, _, _ = _calculate_next_term(app_data.get('enrollment_year_level'), app_data.get('enrollment_semester'))
    return current_program, (nxt or app_data.get('enrollment_year_level')), 'progress'


def _re_enrollment_section_plan(cursor, app_data, final_program, final_year, mode, prog_mode, lock=False, chosen=None):
    """2026-12 (E): the section plan of a re-enrollment (progression.plan_for_year), or None when the
    current section simply stays (no year to progress, or a same-term re-submission in locked mode /
    without a new choice)."""
    from website.sections import progression as _prog
    from website.sections.year_rules import program_id_for_title
    if not final_year or (mode == 'keep' and (prog_mode == _prog.LOCKED or not chosen)):
        return None
    target_pid = program_id_for_title(cursor, final_program)
    prev = _prog.previous_section(cursor, app_data.get('section_id'))
    same_program = bool(prev and target_pid and str(prev['program_id']).lower() == str(target_pid).lower())
    secs = _prog.sections_with_seats(cursor, target_pid, app_data.get('applicant_id'), lock=lock) if target_pid else []
    plan = _prog.plan_for_year(final_year, _prog._letter(prev) if same_program else None, prog_mode, secs,
                               force_choose=(mode == 'shift' or not same_program))
    plan['program_id'] = target_pid
    return plan


@auth.route('/student/re-enrollment/shift-sections')
def student_shift_sections():
    """2026-12 (E): 1st-year sections with seats of the program a shifter picked (student session)."""
    if 'student_id' not in session:
        return jsonify({"success": False, "sections": []}), 401
    from website.sections import progression as _prog
    from website.sections.year_rules import program_id_for_title
    conn = get_db_connection()
    cur = conn.cursor(dictionary=True)
    try:
        cur.execute("SELECT applicant_id FROM applicants WHERE student_user_id = %s ORDER BY applicant_id DESC LIMIT 1",
                    (session['student_id'],))
        me = cur.fetchone()
        pid = program_id_for_title(cur, request.args.get('program'))
        if not me or not pid:
            return jsonify({"success": True, "sections": []})
        plan = _prog.plan_for_year('1st Year', None, _prog.CHOOSE, _prog.sections_with_seats(cur, pid, me['applicant_id']))
        return jsonify({"success": True, "sections": [{k: o[k] for k in ('id', 'name', 'left')} for o in plan['options']]})
    finally:
        cur.close()
        conn.close()


@auth.route('/submit-re-enrollment/<int:applicant_id>', methods=['POST'])
def submit_re_enrollment(applicant_id):
    if 'student_id' not in session:
        return redirect(url_for('auth.student_login_page'))

    student_user_id = session['student_id']
    conn = None; cursor = None
    try:
        conn = get_db_connection()
        cursor = conn.cursor(dictionary=True)
        
        cursor.execute("SELECT * FROM applicants WHERE applicant_id = %s AND student_user_id = %s", (applicant_id, student_user_id))
        app_data = cursor.fetchone()
        active_term = _get_active_term()

        if not app_data or not active_term:
            flash("System error: Enrollment is currently unavailable.", "danger")
            return redirect(url_for('views.application_status_page'))
        # Round 3 (QA): the same gate as the page that shows this form, and never for a
        # student already checked in for the term (a POST could reset an enrolled student
        # back to 'Enrolling' and wipe the section).
        from website import form_settings as _fs
        if app_data['application_status'] in ('Enrolling', 'Enrolled') and _fs.student_permissions(app_data)['extended']:
            # 2026-12-H (CR-1): already submitted; program, year and section are no longer the student's to change
            flash("Your enrollment is already submitted. Contact the Registrar's Office to change your program or section.", "warning")
            return redirect(url_for('views.application_status_page'))
        if app_data['application_status'] not in ('Eligible for Enrollment', 'Enrolling'):
            flash(f"This application is not open for re-enrollment (Status: {app_data['application_status']}).", "warning")
            return redirect(url_for('views.application_status_page'))
        cursor.execute("SELECT 1 FROM enrollment_checkins WHERE student_user_id = %s AND academic_term_id = %s AND active = 1",
                       (student_user_id, active_term['id']))
        if cursor.fetchone():
            flash("You are already officially enrolled for this term. Contact the Registrar's Office for changes.", "warning")
            return redirect(url_for('views.application_status_page'))

        # --- SHIFTING & PROGRESSION LOGIC ---
        submitted_program = request.form.get('program_choice')
        
        final_program = app_data['program_choice']
        final_year = ""
        final_section_id = None

        final_program, final_year, mode = _re_enrollment_plan(app_data, active_term, submitted_program)

        # 2026-12 (E): the section follows the admin's progression setting (website/sections/progression.py).
        # Locked: same letter (2A -> 2A, 2A -> 3A); choose: the student picks a section with seats;
        # shifters and students without a section always choose. A missing / inactive / full target
        # is NEVER replaced silently by another section: the section stays empty, the student is told,
        # and the Registrar sees "Needs section" in the Enrolling list.
        from website.sections import progression as _prog
        from website.sections.year_rules import program_id_for_title
        plan_note = None
        final_section_id = None
        prog_mode = _prog.get_mode(cursor)
        chosen = request.form.get('section_id')
        plan = _re_enrollment_section_plan(cursor, app_data, final_program, final_year, mode, prog_mode,
                                           lock=True, chosen=chosen)
        if plan is None:
            # nothing to progress, or a re-submission for the same term: the section stays
            final_section_id = app_data['section_id']
        else:
            if plan['mode'] == _prog.LOCKED:
                final_section_id = plan['section_id']
                plan_note = plan['problem']
            elif not plan['options']:
                plan_note = plan['problem']
            else:
                err = _prog.validate_choice(plan, chosen)     # never trust the client: re-checked with rows locked
                if err:
                    conn.rollback()
                    flash(err, "danger")
                    return redirect(url_for('views.enrollment_form_page', applicant_id=applicant_id))
                final_section_id = int(chosen)

        cursor.execute("""
            UPDATE applicants SET
                program_choice = %s,
                enrollment_year_level = %s,
                enrollment_semester = %s,
                section_id = %s,
                academic_year = %s,
                application_status = 'Enrolling',
                enrollment_student_type = 'Existing',
                last_updated_at = NOW()
            WHERE applicant_id = %s
        """, (final_program, final_year, active_term['semester'], final_section_id, active_term['year_name'], applicant_id))
        
        # 2. IMMEDIATE CUMULATIVE FEE INJECTION
        # Re-fetch data to get the newly updated year/sem for accurate matching
        cursor.execute("SELECT * FROM applicants WHERE applicant_id = %s", (applicant_id,))
        updated_student = cursor.fetchone()
        # 2026-11 audit (2.6): see submit_enrollment
        fees_added = _auto_assign_fees(cursor, applicant_id, updated_student) if _legacy_fees_on_submit(cursor) else 0
        _delete_form_drafts(cursor, student_user_id, ('enrollment', 're_enrollment'))
        cursor.execute("INSERT INTO enrollment_audit_log (action, student_user_id, applicant_id, academic_term_id, details, "
                       "performed_by, performed_role, performed_at) VALUES ('re_enrollment_section', %s, %s, %s, %s, %s, 'student', NOW())",
                       (student_user_id, applicant_id, active_term['id'],
                        json.dumps({'mode': mode, 'year': final_year, 'from_section': app_data['section_id'],
                                    'section_id': final_section_id, 'problem': plan_note}),
                        ('%s %s' % (app_data.get('first_name') or '', app_data.get('last_name') or '')).strip()[:150]))
        cursor.execute("UPDATE sections s SET s.current_students = (SELECT COUNT(*) FROM applicants a WHERE a.section_id = s.id "
                       "AND a.application_status IN ('Enrolling', 'Enrolled')) WHERE s.id IN (%s, %s)",
                       (app_data['section_id'] or 0, final_section_id or 0))

        conn.commit()
        flash("✅ Submission successful." + (f" {fees_added} new fees added to your ledger." if fees_added else
                                             " Your assessment is prepared when the Registrar finalizes your registration form.")
              + (" " + _prog.NOT_AVAILABLE_MESSAGE if plan_note else ""),
              "success")
        return redirect(url_for('views.application_status_page'))

    except Exception as e:
        if conn: conn.rollback()
        flash(f"Error: {e}", "danger")
        return redirect(url_for('views.application_status_page'))
    finally:
        if cursor: cursor.close()
        if conn: conn.close()

@auth.route('/student/change-section', methods=['POST'])
def student_change_section():
    if 'student_id' not in session:
        flash("Please log in.", "warning")
        return redirect(url_for('auth.student_login_page'))

    # Security review 2026-12-18 (H-4): no page links here, and a direct POST let an enrolled
    # student move themselves into any open section of their program/year, around the
    # registrar's section tools. Off unless the feature flag is switched on.
    from website import feature_flags as _ff
    if not _ff.enabled('student_self_section_change'):
        flash("Section changes are handled by the Registrar's Office.", "warning")
        return redirect(url_for('views.application_status_page'))

    student_user_id = session['student_id']
    new_section_id = request.form.get('new_section_id')

    if not new_section_id:
        flash("Please select a valid section.", "warning")
        return redirect(url_for('views.application_status_page'))

    conn = None
    cursor = None
    try:
        conn = get_db_connection()
        cursor = conn.cursor(dictionary=True)

        # 1. Get Current Student Details
        cursor.execute("""
            SELECT applicant_id, program_choice, enrollment_year_level, section_id, application_status
            FROM applicants 
            WHERE student_user_id = %s
            ORDER BY submitted_at DESC LIMIT 1
        """, (student_user_id,))
        student = cursor.fetchone()

        if not student or student['application_status'] != 'Enrolled':
            flash("You must be enrolled to change sections.", "danger")
            return redirect(url_for('views.application_status_page'))

        # 2. Get Target Section Details
        cursor.execute("SELECT * FROM sections WHERE id = %s", (new_section_id,))
        target_section = cursor.fetchone()

        if not target_section:
            flash("Section not found.", "danger")
            return redirect(url_for('views.application_status_page'))

        # 3. Security Check: Does Section match Student's Program & Year?
        # We need the program_id for the student's program title
        cursor.execute("SELECT program_id FROM programs WHERE title = %s", (student['program_choice'],))
        prog_data = cursor.fetchone()
        
        from website.sections.year_rules import check_section_for_student
        _err = check_section_for_student(target_section, student['enrollment_year_level'],
                                         prog_data['program_id'] if prog_data else '__none__')
        if not prog_data or _err:
            flash(_err or "Invalid section selection for your course/year.", "danger")
            return redirect(url_for('views.application_status_page'))

        # 4. Capacity Check
        cursor.execute("SELECT COUNT(*) as count FROM applicants WHERE section_id = %s", (new_section_id,))
        current_count = cursor.fetchone()['count']

        if current_count >= target_section['max_students']:
            flash(f"Section {target_section['section_name']} is full.", "danger")
            return redirect(url_for('views.application_status_page'))

        # 5. Update
        cursor = conn.cursor() # Switch to non-dictionary cursor for update if needed, or stick to dict
        cursor.execute("""
            UPDATE applicants 
            SET section_id = %s, is_section_permanent = TRUE 
            WHERE applicant_id = %s
        """, (new_section_id, student['applicant_id']))
        
        conn.commit()
        flash(f"Successfully transferred to section {target_section['section_name']}.", "success")

    except Exception as e:
        print(f"Error changing section: {e}")
        flash("An error occurred while changing sections.", "danger")
    finally:
        if cursor: cursor.close()
        if conn: conn.close()

    return redirect(url_for('views.application_status_page'))

# ----------------- ADMIN APPLICATION MANAGEMENT API ROUTES -----------------
def _force_enrolling_json(ids, year_level, section_id):
    """2026-12 (C): staff 'Force to Enrolling' for one or many students, all or nothing."""
    from website import db as _db
    from website.sections import placement
    try:
        res = placement.force_to_enrolling(_checkin_actor(), ids, year_level, section_id)
        _db.session.commit()
    except placement.PlacementError as e:
        _db.session.rollback()
        return jsonify({"success": False, "message": ' '.join(e.messages)}), 400
    except Exception as e:
        _db.session.rollback()
        traceback.print_exc()
        return jsonify({"success": False, "message": "Nothing was changed: %s" % e}), 500
    return jsonify({"success": True, "new_status": "Enrolling",
                    "message": "%d student(s) moved to Enrolling: %s, %s, section %s (%s)." % (
                        res['count'], res['program'], res['year_level'], res['section'], res['term'])})


@auth.route('/admin/application/<int:applicant_id>/status', methods=['POST'])
def admin_update_application_status(applicant_id):
    if session.get('user_role') not in ['admin', 'registrar']: return jsonify({"success": False, "message": "Unauthorized"}), 401
    new_status = request.form.get('status')
    valid_statuses = ['Pending', 'In Review', 'Approved', 'Scheduled', 'Rejected', 'Passed', 'Failed', 'Eligible for Enrollment', 'Enrolling', 'Dropped', 'Enrolled', 'Not Enrolled']
    if not new_status or new_status not in valid_statuses: return jsonify({"success": False, "message": "Invalid status"}), 400
    # Phase 5: 'Enrolled' is only reachable through the registrar check-in (checklist enforced).
    if new_status == 'Enrolled':
        return _check_in_json(applicant_id, None)
    # 2026-12 (C): a staff screen moves a student to 'Enrolling' only with a year level and a
    # section (Force/Push/Revert to Enrolling all come here).
    if new_status == 'Enrolling':
        return _force_enrolling_json([applicant_id], request.form.get('year_level'), request.form.get('section_id'))

    conn = None; cursor = None 
    try:
        conn = get_db_connection()
        if not conn: return jsonify({"success": False, "message": "DB error"}), 500
        
        cursor = conn.cursor(dictionary=True)
        # MODIFIED: Added control_number and academic_year to the query
        cursor.execute("SELECT a.first_name, a.last_name, a.program_choice, a.exam_status, a.permit_control_no, su.email as student_account_email, a.email_address as application_form_email, a.old_student_id, a.control_number, a.academic_year, a.student_user_id, a.enrollment_student_type, a.application_status, a.original_enrollment_status, su.student_type AS account_student_type FROM applicants a LEFT JOIN student_users su ON a.student_user_id = su.id WHERE a.applicant_id = %s", (applicant_id,))
        app_info = cursor.fetchone()
        if not app_info: return jsonify({"success": False, "message": "App not found"}), 404

        # 2026-11 audit (3.6): validated status transitions (server side)
        from website.enrollment_status import check_transition, is_existing_student
        _err = check_transition(app_info.get('application_status'), new_status,
                                is_existing_student(app_info.get('enrollment_student_type'), app_info.get('account_student_type'),
                                                    app_info.get('old_student_id'), app_info.get('original_enrollment_status')))
        if _err:
            return jsonify({"success": False, "message": _err}), 400

        # 2026-12-H (CR-4): 'Dropped' / 'Not Enrolled' need a reason and leave a snapshot for the undo
        from website.admin_tools import status_undo
        closed_sections = []
        if new_status in status_undo.CLOSING:
            _why = status_undo.reason_error(new_status, request.form.get('reason'))
            if _why:
                return jsonify({"success": False, "message": _why}), 400
            snap = status_undo.capture(cursor, [applicant_id], new_status, session.get('user_name'), session.get('user_role'),
                                       request.form.get('reason'))
            if not snap['ids']:
                conn.rollback()
                return jsonify({"success": False, "message": f"This student is already {new_status}. Nothing was changed."}), 409
            closed_sections = snap['sections']

        email_to_notify = app_info.get('student_account_email') or app_info.get('application_form_email')
        applicant_name = f"{app_info.get('first_name','')} {app_info.get('last_name','')}".strip()
        now_dt = datetime.datetime.now()
        
        generated_permit_control_no = app_info.get('permit_control_no') 
        new_permit_control_no_generated_flag = False

        sql_update_parts = ["application_status = %s", "last_updated_at = %s"]
        params_update = [new_status, now_dt]

        # When main status is set to Passed or Failed, sync the exam_status as well.
        if new_status == 'Passed':
            sql_update_parts.append("exam_status = %s")
            params_update.append('Passed')
        elif new_status == 'Failed':
            sql_update_parts.append("exam_status = %s")
            params_update.append('Failed')

        if new_status in ['Approved', 'Rejected', 'Passed', 'Failed', 'Dropped', 'Enrolled', 'Not Enrolled']:
            sql_update_parts.append("decision_date = %s")
            params_update.append(now_dt)
        else:
            sql_update_parts.append("decision_date = NULL") 

        if new_status == 'Approved' and not generated_permit_control_no:
            cursor.execute("SELECT MAX(CAST(permit_control_no AS UNSIGNED)) as max_pcn FROM applicants WHERE permit_control_no REGEXP '^[0-9]+$'")
            max_pcn_row = cursor.fetchone()
            next_pcn_int = 1
            if max_pcn_row and max_pcn_row['max_pcn'] is not None:
                next_pcn_int = int(max_pcn_row['max_pcn']) + 1
            generated_permit_control_no = f"{next_pcn_int:04d}" 
            new_permit_control_no_generated_flag = True
            sql_update_parts.append("permit_control_no = %s")
            params_update.append(generated_permit_control_no)
        
        if new_status in ['Pending', 'In Review', 'Rejected']:
            sql_update_parts.extend(["permit_exam_date = NULL", "permit_exam_time = NULL", "permit_testing_room = NULL"])

        params_update.append(applicant_id)
        final_sql = f"UPDATE applicants SET {', '.join(sql_update_parts)} WHERE applicant_id = %s"
        
        update_cursor = conn.cursor() 
        update_cursor.execute(final_sql, tuple(params_update))
        _sync_section_seats(update_cursor, closed_sections)

        # MODIFIED: When finalizing as Enrolled, assign a permanent 'P' ID to New students
        # who are still using a temporary admission 'A' ID (mirrors the enrollment approve flow).
        fees_added = 0
        new_permanent_id = ''
        if new_status == 'Enrolled':
            # A00006 -> P202600363 for new students reaching 'Enrolled'
            new_permanent_id = _assign_permanent_student_id(cursor, applicant_id)

            # AUTO COUNT BALANCE: reaching 'Enrolled' triggers the fee ledger count.
            fees_added = _ensure_enrolled_balance(cursor, applicant_id)

        conn.commit()
        update_cursor.close()

        email_sent = False
        permit_details_for_email = None
        
        if new_status in ['Approved', 'Scheduled', 'Rejected', 'Passed', 'Failed', 'Dropped', 'Enrolled', 'Not Enrolled'] and email_to_notify:
            if new_status == 'Scheduled' or (new_status == 'Approved' and new_permit_control_no_generated_flag):
                details_cursor = conn.cursor(dictionary=True)
                details_cursor.execute("SELECT permit_exam_date, permit_exam_time, permit_testing_room, permit_control_no FROM applicants WHERE applicant_id = %s", (applicant_id,))
                permit_data = details_cursor.fetchone()
                details_cursor.close()
                permit_details_for_email = permit_data 
            
            cursor.execute("SELECT exam_status FROM applicants WHERE applicant_id = %s", (applicant_id,))
            latest_app_info = cursor.fetchone()
            current_exam_status = latest_app_info['exam_status'] if latest_app_info else app_info.get('exam_status')

            # MODIFIED: Pass control_number and academic_year to the email function
            email_sent = send_application_status_email(
                email_to_notify, 
                applicant_name, 
                new_status, 
                applicant_id, 
                app_info.get('program_choice'), 
                current_exam_status,
                permit_details=permit_details_for_email,
                old_student_id=new_permanent_id or app_info.get('old_student_id'),
                control_number=new_permanent_id or app_info.get('control_number'),
                academic_year=app_info.get('academic_year')
            )
        
        # MODIFIED: Updated ID formatting logic
        old_student_id = new_permanent_id or app_info.get('old_student_id')
        control_number = new_permanent_id or app_info.get('control_number')
        display_id = old_student_id or control_number or f"App #{applicant_id}"
        msg = f"Action processed for {display_id}: Status set to {new_status}."
        if new_permanent_id:
            msg += f" Permanent Student ID: {new_permanent_id} assigned."

        if new_permit_control_no_generated_flag:
             msg += f" Permit Control No. {generated_permit_control_no} assigned."

        if new_status == 'Enrolled':
            msg += f" {fees_added} new assessment(s) added to balance." if fees_added > 0 else " Balance counted from ledger."
        
        if new_status in ['Approved', 'Scheduled', 'Rejected', 'Passed', 'Failed', 'Dropped', 'Enrolled', 'Not Enrolled']:
             msg += " Notification email sent." if email_sent else " Notification email failed to send."

        effective_pcn = generated_permit_control_no if new_permit_control_no_generated_flag else app_info.get('permit_control_no')
        if permit_details_for_email and permit_details_for_email.get('permit_control_no'):
            effective_pcn = permit_details_for_email.get('permit_control_no')

        return jsonify({"success": True, "message": msg, "new_status": new_status, "applicant_id": applicant_id, "permit_control_no": effective_pcn })

    except mysql.connector.Error as db_err:
        if conn: conn.rollback()
        print(f"Database error updating status for {applicant_id}: {db_err}"); traceback.print_exc()
        return jsonify({"success": False, "message": f"Database error: {db_err.msg}"}), 500
    except Exception as e:
        if conn: conn.rollback()
        print(f"Error updating status for {applicant_id}: {e}"); traceback.print_exc()
        return jsonify({"success": False, "message": "Server error"}), 500
    finally:
        if cursor: cursor.close()
        if conn and conn.is_connected(): conn.close()


@auth.route('/admin/application/<int:applicant_id>/exam-status', methods=['POST'])
def admin_update_exam_status(applicant_id):
    if session.get('user_role') not in ['admin', 'registrar']: return jsonify({"success": False, "message": "Unauthorized"}), 401
    new_exam_status = request.form.get('exam_status')
    valid_exam_statuses = ['Passed', 'Failed', 'Not Taken', None, "null", ""]
    if new_exam_status not in valid_exam_statuses: return jsonify({"success": False, "message": "Invalid exam status."}), 400
    if new_exam_status in ["null", ""]: new_exam_status = None

    conn = None; cursor = None; app_info_cursor = None
    try:
        conn = get_db_connection()
        if not conn: return jsonify({"success": False, "message": "DB error"}), 500

        app_info_cursor = conn.cursor(dictionary=True)
        app_info_cursor.execute("SELECT a.first_name, a.last_name, a.program_choice, a.application_status, su.email as student_account_email, a.email_address as application_form_email, a.old_student_id, a.control_number, a.academic_year FROM applicants a LEFT JOIN student_users su ON a.student_user_id = su.id WHERE a.applicant_id = %s", (applicant_id,))
        app_info = app_info_cursor.fetchone()
        if not app_info: return jsonify({"success": False, "message": "App not found."}), 404
        
        cursor = conn.cursor()
        cursor.execute("UPDATE applicants SET exam_status = %s, last_updated_at = NOW() WHERE applicant_id = %s", (new_exam_status, applicant_id))
        conn.commit()

        if cursor.rowcount > 0:
            email_to_notify = app_info.get('student_account_email') or app_info.get('application_form_email')
            applicant_name = f"{app_info.get('first_name','')} {app_info.get('last_name','')}".strip()
            email_sent = False
            if new_exam_status in ['Passed', 'Failed'] and email_to_notify and app_info.get('application_status') not in ['Approved', 'Scheduled', 'Rejected', 'Passed', 'Failed']:
                email_sent = send_application_status_email(email_to_notify, applicant_name, app_info.get('application_status'), applicant_id, app_info.get('program_choice'), new_exam_status, old_student_id=app_info.get('old_student_id'), control_number=app_info.get('control_number'), academic_year=app_info.get('academic_year'))
            
            old_student_id = app_info.get('old_student_id')
            control_number = app_info.get('control_number')
            display_id = old_student_id or control_number or f"App #{applicant_id}"
            msg = f"Exam status for {display_id} to '{new_exam_status or 'Not Set'}'."

            if new_exam_status in ['Passed', 'Failed'] and email_to_notify and app_info.get('application_status') not in ['Approved', 'Scheduled', 'Rejected', 'Passed', 'Failed']:
                 msg += " Email sent." if email_sent else " Email failed."
            return jsonify({"success": True, "message": msg, "new_exam_status": new_exam_status, "applicant_id": applicant_id})
        else:
            cursor.execute("SELECT exam_status FROM applicants WHERE applicant_id = %s", (applicant_id,))
            db_status_row = cursor.fetchone()
            current_db_exam_status = db_status_row[0] if db_status_row else None 
            if current_db_exam_status == new_exam_status: 
                 return jsonify({"success": True, "message": f"Exam status already '{new_exam_status or 'Not Set'}'." , "new_exam_status": new_exam_status, "applicant_id": applicant_id})
            return jsonify({"success": False, "message": "App not found or status not updated."}), 404 
    except Exception as e:
        print(f"Error updating exam status for {applicant_id}: {e}"); traceback.print_exc()
        return jsonify({"success": False, "message": "Server error"}), 500
    finally:
        if app_info_cursor: app_info_cursor.close()
        if cursor: cursor.close()
        if conn and conn.is_connected(): conn.close()

# 2026-12 QA (F-01): ON DELETE CASCADE tables that hold money; any row refuses the delete.
_DELETE_BLOCKING_MONEY_TABLES = (
    ('payments', 'payment(s) / O.R.'),
    ('assessments', 'assessment(s)'),
    ('student_discounts_applied', 'applied discount(s)'),
    ('voucher_returns', 'voucher return(s)'),
)

@auth.route('/admin/application/<int:applicant_id>/delete', methods=['POST'])
def admin_delete_application(applicant_id):
    if session.get('user_role') not in ['admin', 'registrar']: return jsonify({"success": False, "message": "Unauthorized"}), 401
    conn = None; cursor = None
    try:
        conn = get_db_connection()
        if not conn: return jsonify({"success": False, "message": "DB error"}), 500
        cursor = conn.cursor(dictionary=True)
        cursor.execute("SELECT applicant_id, first_name, last_name, application_status, program_choice, "
                       "student_user_id, old_student_id, control_number FROM applicants WHERE applicant_id = %s FOR UPDATE",
                       (applicant_id,))
        snapshot = cursor.fetchone()
        if not snapshot:
            conn.rollback()
            return jsonify({"success": False, "message": "App not found"}), 404
        # 2026-12 QA (F-01): these tables are ON DELETE CASCADE, so deleting the applicant used
        # to erase paid O.R.s, assessments, discounts and voucher returns without a trace.
        # Money records are never deleted with an application.
        kept = []
        for table, label in _DELETE_BLOCKING_MONEY_TABLES:
            cursor.execute(f"SELECT COUNT(*) AS n FROM {table} WHERE student_id = %s", (applicant_id,))
            n = (cursor.fetchone() or {}).get('n') or 0
            if n:
                kept.append(f"{n} {label}")
        if kept:
            conn.rollback()
            return jsonify({"success": False, "message":
                            f"Application #{applicant_id} cannot be deleted: it has {', '.join(kept)}. "
                            "Money records are kept. Set the status to Dropped or Not Enrolled instead."}), 409
        cursor.execute("DELETE FROM applicants WHERE applicant_id = %s", (applicant_id,))
        conn.commit()
        _audit_enrollment_change('delete_application', applicant_id, {'deleted': snapshot})
        return jsonify({"success": True, "message": f"Application #{applicant_id} deleted."})
    except mysql.connector.Error as e:
        if conn:
            try: conn.rollback()
            except Exception: pass
        if getattr(e, 'errno', None) == 1451:     # F-01: a form, check-in, address... still uses it (was a 500)
            return jsonify({"success": False, "message":
                            f"Application #{applicant_id} cannot be deleted: the student already has enrollment records "
                            "(registration form, check-in, control number...). Set the status to Dropped or Not Enrolled instead."}), 409
        print(f"Error deleting {applicant_id}: {e}"); traceback.print_exc()
        return jsonify({"success": False, "message": "Server error deleting."}), 500
    except Exception as e:
        print(f"Error deleting {applicant_id}: {e}"); traceback.print_exc()
        return jsonify({"success": False, "message": "Server error deleting."}), 500
    finally:
        if cursor: cursor.close()
        if conn and conn.is_connected(): conn.close()

@auth.route('/admin/applications/bulk-update-status', methods=['POST'])
def admin_bulk_update_status():
    if session.get('user_role') not in ['admin', 'registrar']:
        return jsonify({"success": False, "message": "Unauthorized"}), 401
    
    data = request.get_json()
    ids = data.get('ids')
    action = data.get('action')
    action_type = data.get('type', 'status') # 'status' or 'exam_status'

    if not ids or not isinstance(ids, list) or not action:
        return jsonify({"success": False, "message": "Invalid request. Missing IDs or action."}), 400

    # 2026-12 (C): bulk Force to Enrolling - same program, one section, capacity for the whole batch
    if action_type == 'status' and action == 'Enrolling':
        return _force_enrolling_json(ids, data.get('year_level'), data.get('section_id'))

    # Phase 5: bulk 'Enrolled' = one registrar check-in per student, each with its
    # own checklist check and transaction. Students who are not ready are listed.
    if action_type == 'status' and action == 'Enrolled':
        from website import db as _db
        from website.checkin import service as checkin_service
        from website.checkin.routes import notify_enrolled
        done, failed = [], []
        for raw_id in ids:
            try:
                res = checkin_service.check_in(_checkin_actor(), int(raw_id), None)
                _db.session.commit()
                done.append(res)
            except (checkin_service.CheckinError, ValueError) as e:
                _db.session.rollback()
                failed.append({'id': raw_id, 'reason': ' '.join(getattr(e, 'messages', [str(e)]))})
            except Exception as e:      # round 3 (QA): one failing student must not stop (or 500) the batch
                _db.session.rollback()
                traceback.print_exc()
                failed.append({'id': raw_id, 'reason': ' '.join(getattr(e, 'messages', None) or [str(e) or 'unexpected error'])})
        for res in done:
            notify_enrolled(res)
        msg = f"{len(done)} student(s) checked in and enrolled."
        if failed:
            msg += f" {len(failed)} not checked in: " + ' | '.join(f"#{f['id']}: {f['reason']}" for f in failed[:10])
        return jsonify({"success": bool(done) or not failed, "message": msg, "failed": failed})

    conn = None
    cursor = None
    try:
        conn = get_db_connection()
        if not conn:
            return jsonify({"success": False, "message": "Database connection error."}), 500
        
        cursor = conn.cursor(dictionary=True)

        # 2026-12-H (CR-4): one batch id for the whole selection; students who already have the status are skipped
        from website.admin_tools import status_undo
        closing = action_type == 'status' and action in status_undo.CLOSING
        closed_sections = []
        if closing:
            _why = status_undo.reason_error(action, data.get('reason'))
            if _why:
                return jsonify({"success": False, "message": _why}), 400
            try:
                snap = status_undo.capture(cursor, ids, action, session.get('user_name'), session.get('user_role'), data.get('reason'))
            except (TypeError, ValueError):
                return jsonify({"success": False, "message": "Invalid student selection."}), 400
            if not snap['ids']:
                conn.rollback()
                return jsonify({"success": False, "message": f"The selected students are already {action}. Nothing was changed."}), 409
            ids, closed_sections = snap['ids'], snap['sections']
        
        id_placeholders = ', '.join(['%s'] * len(ids))

        # --- Fetch applicant data for email notifications BEFORE updating ---
        applicants_to_notify = []
        email_triggering_actions = ['Approved', 'Scheduled', 'Rejected', 'Passed', 'Failed', 'Enrolled', 'Not Enrolled']
        if action in email_triggering_actions:
            query_fetch = f"""
                SELECT a.applicant_id, a.first_name, a.last_name, a.program_choice, a.academic_year,
                       su.email as student_account_email, a.email_address as application_form_email, a.old_student_id, a.control_number
                FROM applicants a 
                LEFT JOIN student_users su ON a.student_user_id = su.id
                WHERE a.applicant_id IN ({id_placeholders})
            """
            cursor.execute(query_fetch, tuple(ids))
            applicants_to_notify = cursor.fetchall()


        # --- Perform the database update ---
        if action_type == 'status':
            valid_statuses = ['Pending', 'In Review', 'Approved', 'Rejected', 'Passed', 'Failed', 'Eligible for Enrollment', 'Enrolling', 'Dropped', 'Enrolled', 'Not Enrolled']
            if action not in valid_statuses:
                return jsonify({"success": False, "message": f"Invalid status action: {action}"}), 400
            # 2026-11 audit (3.6): the same transition rules as the single update
            from website.enrollment_status import check_transition, is_existing_student
            cursor.execute(f"""SELECT a.applicant_id, a.application_status, a.enrollment_student_type, a.old_student_id,
                                       a.original_enrollment_status, su.student_type AS account_student_type
                                FROM applicants a LEFT JOIN student_users su ON su.id = a.student_user_id
                                WHERE a.applicant_id IN ({id_placeholders})""", tuple(ids))
            refused = []
            for r in cursor.fetchall():
                why = check_transition(r['application_status'], action, is_existing_student(
                    r['enrollment_student_type'], r['account_student_type'], r['old_student_id'], r['original_enrollment_status']))
                if why:
                    refused.append(f"#{r['applicant_id']}: {why}")
            if refused:
                return jsonify({"success": False, "message": "Nothing was changed. " + ' | '.join(refused[:10])}), 400
            
            sql_parts = ["application_status = %s", "last_updated_at = NOW()"]
            params = [action]
            
            if action in ['Approved', 'Rejected', 'Passed', 'Failed', 'Dropped', 'Enrolled', 'Not Enrolled']:
                sql_parts.append("decision_date = NOW()")
            else:
                sql_parts.append("decision_date = NULL")

            if action == 'Passed':
                sql_parts.append("exam_status = 'Passed'")
            elif action == 'Failed':
                sql_parts.append("exam_status = 'Failed'")
            
            if action in ['Pending', 'In Review', 'Rejected']:
                sql_parts.extend(["permit_exam_date = NULL", "permit_exam_time = NULL", "permit_testing_room = NULL"])

            sql_query = f"UPDATE applicants SET {', '.join(sql_parts)} WHERE applicant_id IN ({id_placeholders})"
            params.extend(ids)
            cursor.execute(sql_query, tuple(params))

            # NEW STUDENT ID + AUTO COUNT BALANCE: every student moved to 'Enrolled'
            # gets a permanent 'P' ID (A00006 -> P202600363) and the fee ledger
            # counted automatically (duplicate fees are skipped).
            if action == 'Enrolled':
                for aid in ids:
                    _assign_permanent_student_id(cursor, aid)
                    _ensure_enrolled_balance(cursor, aid)

        elif action_type == 'exam_status':
            valid_exam_statuses = ['Passed', 'Failed', 'Not Taken']
            if action not in valid_exam_statuses:
                 return jsonify({"success": False, "message": f"Invalid exam status action: {action}"}), 400

            sql_query = f"UPDATE applicants SET exam_status = %s, last_updated_at = NOW() WHERE applicant_id IN ({id_placeholders})"
            cursor.execute(sql_query, (action, *ids))
            
        else:
            return jsonify({"success": False, "message": "Invalid action type."}), 400

        updated_rows = cursor.rowcount
        _sync_section_seats(cursor, closed_sections)
        conn.commit()
        
        # --- Send emails after successful commit ---
        emails_sent_count = 0
        emails_failed_count = 0
        if applicants_to_notify:
            for app_data in applicants_to_notify:
                email_to_notify = app_data.get('student_account_email') or app_data.get('application_form_email')
                applicant_name = f"{app_data.get('first_name', '')} {app_data.get('last_name', '')}".strip()
                
                if email_to_notify:
                    email_sent = send_application_status_email(
                        applicant_email=email_to_notify,
                        applicant_name=applicant_name,
                        new_status=action,
                        application_id=app_data['applicant_id'],
                        program_choice=app_data.get('program_choice'),
                        old_student_id=app_data.get('old_student_id'),
                        control_number=app_data.get('control_number'),
                        academic_year=app_data.get('academic_year')
                    )
                    if email_sent:
                        emails_sent_count += 1
                    else:
                        emails_failed_count += 1

        # --- Construct final message ---
        final_message = f"{updated_rows} application(s) updated."
        if emails_sent_count > 0 or emails_failed_count > 0:
            final_message += f" {emails_sent_count} email(s) sent"
            if emails_failed_count > 0:
                final_message += f", {emails_failed_count} failed."
            else:
                final_message += "."

        return jsonify({"success": True, "message": final_message})

    except Exception as e:
        if conn: conn.rollback()
        print(f"Error during bulk update: {e}")
        traceback.print_exc()
        return jsonify({"success": False, "message": "A server error occurred during the bulk update."}), 500
    finally:
        if cursor: cursor.close()
        if conn and conn.is_connected(): conn.close()



@auth.route('/admin/applications/bulk-permit-update', methods=['POST'])
def admin_bulk_permit_update():
    if session.get('user_role') not in ['admin', 'registrar']:
        return jsonify({"success": False, "message": "Unauthorized"}), 401
    
    data = request.get_json()
    ids = data.get('ids')
    details = data.get('details')

    if not ids or not isinstance(ids, list) or not details:
        return jsonify({"success": False, "message": "Invalid request. Missing IDs or details."}), 400

    exam_date = details.get('date')
    exam_time = details.get('time')
    exam_room = details.get('room')

    exam_date_obj = None
    if exam_date:
        try:
            exam_date_obj = datetime.datetime.strptime(exam_date, '%Y-%m-%d').date()
        except ValueError:
            return jsonify({"success": False, "message": "Invalid date format. Use YYYY-MM-DD."}), 400

    conn = None
    cursor = None
    try:
        conn = get_db_connection()
        if not conn:
            return jsonify({"success": False, "message": "Database connection error."}), 500
        
        cursor = conn.cursor(dictionary=True)

        id_placeholders = ', '.join(['%s'] * len(ids))
        
        query_fetch = f"""
            SELECT a.applicant_id, a.first_name, a.last_name, a.program_choice, a.academic_year,
                   su.email as student_account_email, a.email_address as application_form_email, a.old_student_id, a.control_number
            FROM applicants a 
            LEFT JOIN student_users su ON a.student_user_id = su.id
            WHERE a.applicant_id IN ({id_placeholders})
        """
        cursor.execute(query_fetch, tuple(ids))
        applicants_to_notify = cursor.fetchall()

        update_query = f"""
            UPDATE applicants 
            SET 
                permit_exam_date = %s, 
                permit_exam_time = %s, 
                permit_testing_room = %s,
                application_status = 'Scheduled',
                exam_status = NULL,
                last_updated_at = NOW()
            WHERE applicant_id IN ({id_placeholders})
        """
        params = [exam_date_obj, exam_time, exam_room] + ids
        cursor.execute(update_query, tuple(params))
        updated_rows = cursor.rowcount
        conn.commit()

        emails_sent_count = 0
        emails_failed_count = 0
        if applicants_to_notify:
            for app_data in applicants_to_notify:
                email_to_notify = app_data.get('student_account_email') or app_data.get('application_form_email')
                applicant_name = f"{app_data.get('first_name', '')} {app_data.get('last_name', '')}".strip()
                
                if email_to_notify:
                    permit_details_for_email = {
                        'permit_exam_date': exam_date_obj,
                        'permit_exam_time': exam_time,
                        'permit_testing_room': exam_room
                    }
                    email_sent = send_application_status_email(
                        applicant_email=email_to_notify,
                        applicant_name=applicant_name,
                        new_status='Scheduled',
                        application_id=app_data['applicant_id'],
                        program_choice=app_data.get('program_choice'),
                        permit_details=permit_details_for_email,
                        old_student_id=app_data.get('old_student_id'),
                        control_number=app_data.get('control_number'),
                        academic_year=app_data.get('academic_year')
                    )
                    if email_sent: emails_sent_count += 1
                    else: emails_failed_count += 1
        
        final_message = f"{updated_rows} application(s) scheduled successfully."
        if emails_sent_count > 0 or emails_failed_count > 0:
            final_message += f" {emails_sent_count} email(s) sent"
            if emails_failed_count > 0:
                final_message += f", {emails_failed_count} failed."
            else:
                final_message += "."

        return jsonify({"success": True, "message": final_message})

    except Exception as e:
        if conn: conn.rollback()
        print(f"Error during bulk permit update: {e}")
        traceback.print_exc()
        return jsonify({"success": False, "message": "A server error occurred during the bulk update."}), 500
    finally:
        if cursor: cursor.close()
        if conn and conn.is_connected(): conn.close()

@auth.route('/admin/application/<int:applicant_id>/details', methods=['GET'])
def admin_get_application_details(applicant_id):
    if session.get('user_role') not in ['admin', 'registrar', 'president'] and not session.get('is_superadmin'):
        return jsonify({"success": False, "message": "Unauthorized"}), 401
    conn = None; cursor = None
    try:
        conn = get_db_connection()
        if not conn: return jsonify({"success": False, "message": "DB error"}), 500
        cursor = conn.cursor(dictionary=True)
        cursor.execute("SELECT a.*, su.email as student_account_email FROM applicants a LEFT JOIN student_users su ON a.student_user_id = su.id WHERE a.applicant_id = %s", (applicant_id,))
        app_data = cursor.fetchone()
        if app_data:
            for key, value in app_data.items():
                if isinstance(value, (datetime.datetime, datetime.date)): app_data[key] = value.isoformat()
                elif key == 'photo' and isinstance(value, bytes):
                    fmt = "jpeg"
                    if value.startswith(b'\x89PNG\r\n\x1a\n'): fmt = "png"
                    app_data[key] = f"data:image/{fmt};base64,{base64.b64encode(value).decode('utf-8')}" if value else None
                elif key in ['shs_diploma_file', 'shs_card_file', 'birth_certificate_file']:
                    app_data[key] = bool(value)
                elif isinstance(value, bytes): 
                    try: app_data[key] = value.decode('utf-8')
                    except UnicodeDecodeError: app_data[key] = f"Binary ({len(value)} bytes)"
            return jsonify({"success": True, "data": app_data})
        return jsonify({"success": False, "message": "App not found"}), 404
    except Exception as e:
        print(f"Error fetching details for {applicant_id}: {e}"); traceback.print_exc()
        return jsonify({"success": False, "message": "Server error"}), 500
    finally:
        if cursor: cursor.close()
        if conn and conn.is_connected(): conn.close()

@auth.route('/applicant-photo/<int:applicant_id>')
def get_applicant_photo(applicant_id):
    # Updated to include registrar, guidance, and osa
    is_admin = session.get('user_role') in ['admin', 'registrar', 'guidance', 'osa']
    student_user_id = session.get('student_id')
    if not is_admin and not student_user_id:
        return "Unauthorized", 401

    conn = None
    cursor = None
    try:
        conn = get_db_connection()
        if not conn:
            return send_file(os.path.join(current_app.static_folder, 'images', 'default_avatar.png'), mimetype='image/png')
        
        cursor = conn.cursor(dictionary=True)

        if not is_admin:
            cursor.execute("SELECT student_user_id FROM applicants WHERE applicant_id = %s", (applicant_id,))
            app_owner = cursor.fetchone()
            if not app_owner or app_owner['student_user_id'] != student_user_id:
                return "Forbidden", 403

        cursor.execute("SELECT photo, photo_mimetype FROM applicants WHERE applicant_id = %s", (applicant_id,))
        result = cursor.fetchone()

        if result and result.get('photo'):
            photo_data = result['photo']
            mimetype = result.get('photo_mimetype', 'image/jpeg') 
            return send_file(io.BytesIO(photo_data), mimetype=mimetype)
        else:
            return send_file(os.path.join(current_app.static_folder, 'images', 'default_avatar.png'), mimetype='image/png')
    except Exception as e:
        print(f"Error serving photo for applicant {applicant_id}: {e}")
        traceback.print_exc()
        return send_file(os.path.join(current_app.static_folder, 'images', 'default_avatar.png'), mimetype='image/png')
    finally:
        if cursor: cursor.close()
        if conn and conn.is_connected(): conn.close()
@auth.route('/applicant-document/<int:applicant_id>/<doc_type>')
def get_applicant_document(applicant_id, doc_type):
    # Updated to include registrar, guidance, and osa
    is_admin = session.get('user_role') in ['admin', 'registrar', 'guidance', 'osa']
    student_user_id = session.get('student_id')
    if not is_admin and not student_user_id:
        return "Unauthorized", 401

    # Check if a download is being forced
    force_download = request.args.get('action') == 'download'

    # CORRECTED: This map now points to the correct, prefixed DB columns from your schema.
    doc_map = {
        # Initial Application Documents
        'diploma': ('shs_diploma_file', 'shs_diploma_mimetype', 'shs_diploma_filename'),
        'card': ('shs_card_file', 'shs_card_mimetype', 'shs_card_filename'),
        'birth_cert': ('birth_certificate_file', 'birth_certificate_mimetype', 'birth_certificate_filename'),
        # Enrollment Documents (now mapping to their actual prefixed DB columns)
        'enrollment_card': ('enrollment_shs_card_file', 'enrollment_shs_card_mimetype', 'enrollment_shs_card_filename'),
        'enrollment_diploma': ('enrollment_shs_diploma_file', 'enrollment_shs_diploma_mimetype', 'enrollment_shs_diploma_filename'),
        'enrollment_good_moral': ('enrollment_good_moral_file', 'enrollment_good_moral_mimetype', 'enrollment_good_moral_filename'),
        'enrollment_psa': ('enrollment_psa_birth_file', 'enrollment_psa_birth_mimetype', 'enrollment_psa_birth_filename'),
        'enrollment_photos': ('enrollment_photos_2x2_file', 'enrollment_photos_2x2_mimetype', 'enrollment_photos_2x2_filename'),
        'enrollment_fee': ('enrollment_entrance_fee_proof_file', 'enrollment_entrance_fee_proof_mimetype', 'enrollment_entrance_fee_proof_filename'),
        'enrollment_voters': ('enrollment_voters_id_file', 'enrollment_voters_id_mimetype', 'enrollment_voters_id_filename'),
        'enrollment_cbs': ('enrollment_cbs_file', 'enrollment_cbs_mimetype', 'enrollment_cbs_filename'),
        'enrollment_brgy': ('enrollment_brgy_cert_file', 'enrollment_brgy_cert_mimetype', 'enrollment_brgy_cert_filename'),
        'pwd_id': ('pwd_id_file', 'pwd_id_mimetype', 'pwd_id_filename')
    }

    if doc_type not in doc_map:
        return "Invalid document type", 404

    file_col, mime_col, fname_col = doc_map[doc_type]

    conn = None
    cursor = None
    try:
        conn = get_db_connection()
        if not conn:
            return "Database connection error", 500
        
        cursor = conn.cursor(dictionary=True)

        if not is_admin:
            cursor.execute("SELECT student_user_id FROM applicants WHERE applicant_id = %s", (applicant_id,))
            app_owner = cursor.fetchone()
            if not app_owner or app_owner['student_user_id'] != student_user_id:
                return "Forbidden", 403

        cursor.execute(f"SELECT {file_col}, {mime_col}, {fname_col} FROM applicants WHERE applicant_id = %s", (applicant_id,))
        result = cursor.fetchone()

        if result and result.get(file_col):
            doc_data = result[file_col]
            # 2026-11 audit (security): never echo a stored, client-supplied Content-Type
            from website.documents import serve_mimetype
            mimetype = serve_mimetype(result.get(mime_col), doc_data)
            filename = secure_filename(result.get(fname_col) or '') or f"{doc_type}_{applicant_id}.bin"

            resp = send_file(
                io.BytesIO(doc_data),
                mimetype=mimetype,
                as_attachment=force_download or mimetype == 'application/octet-stream',
                download_name=filename
            )
            resp.headers['X-Content-Type-Options'] = 'nosniff'
            resp.headers['Cache-Control'] = 'private, no-store'
            resp.headers['Content-Security-Policy'] = "default-src 'none'; img-src 'self' data:; style-src 'unsafe-inline'; sandbox"
            return resp
        else:
            return "Document not found", 404
    except Exception as e:
        print(f"Error serving document '{doc_type}' for applicant {applicant_id}: {e}")
        traceback.print_exc()
        return "Server error", 500
    finally:
        if cursor: cursor.close()
        if conn and conn.is_connected(): conn.close()

# ----------------- 2026-11 audit (6.1): FORM AUTOSAVE / DRAFT RECOVERY -----------------

def _draft_context(cursor, student_user_id):
    cursor.execute("SELECT applicant_id, application_status FROM applicants WHERE student_user_id = %s", (student_user_id,))
    return cursor.fetchall()


@auth.route('/student/form-draft/<form_key>', methods=['GET', 'POST'])
def student_form_draft(form_key):
    """GET: the student's saved draft of the form. POST (JSON {data, applicant_id}): save it."""
    if 'student_id' not in session:
        return jsonify({"success": False, "message": "Please log in again."}), 401
    from website import form_drafts as fd
    if form_key not in fd.FORM_KEYS:
        return jsonify({"success": False, "message": "Unknown form."}), 404
    student_user_id = session['student_id']
    conn = get_db_connection()
    cursor = conn.cursor(dictionary=True)
    try:
        apps = _draft_context(cursor, student_user_id)
        if request.method == 'GET':
            applicant_id = request.args.get('applicant_id', type=int)
            why = fd.can_save(form_key, apps, applicant_id)
            cursor.execute("SELECT data, revision, updated_at, applicant_id FROM form_drafts "
                           "WHERE student_user_id = %s AND form_key = %s", (student_user_id, form_key))
            row = cursor.fetchone()
            if row is None or why or (form_key != 'admission' and row['applicant_id'] not in (None, applicant_id)):
                # nothing to restore, or the form was already submitted: never restore an old draft over it
                return jsonify({"success": True, "data": {}, "locked": bool(why)})
            try:
                data = json.loads(row['data'])
            except ValueError:
                data = {}
            return jsonify({"success": True, "data": data, "revision": row['revision'],
                            "updated_at": row['updated_at'].strftime('%b %d, %Y %I:%M %p') if row['updated_at'] else ''})
        payload = request.get_json(silent=True) or {}
        applicant_id = payload.get('applicant_id')
        try:
            applicant_id = int(applicant_id) if applicant_id not in (None, '') else None
        except (TypeError, ValueError):
            return jsonify({"success": False, "message": "Invalid application."}), 400
        why = fd.can_save(form_key, apps, applicant_id)
        if why:
            return jsonify({"success": False, "message": why}), 409
        try:
            _, encoded = fd.clean(payload.get('data'))
        except fd.DraftError as e:
            return jsonify({"success": False, "message": e.message}), e.status
        # one draft per student and form (unique key): never duplicated
        cursor.execute("""INSERT INTO form_drafts (student_user_id, form_key, applicant_id, data, revision, updated_at)
                          VALUES (%s, %s, %s, %s, 1, NOW())
                          ON DUPLICATE KEY UPDATE data = VALUES(data), applicant_id = VALUES(applicant_id),
                                                  revision = revision + 1, updated_at = NOW()""",
                       (student_user_id, form_key, applicant_id, encoded))
        conn.commit()
        return jsonify({"success": True})
    except Exception as e:
        conn.rollback()
        print(f"Error in form draft ({form_key}): {e}")
        return jsonify({"success": False, "message": "The draft could not be saved."}), 500
    finally:
        cursor.close()
        conn.close()


@auth.route('/student/form-draft/<form_key>/discard', methods=['POST'])
def student_form_draft_discard(form_key):
    if 'student_id' not in session:
        return jsonify({"success": False}), 401
    conn = get_db_connection()
    cursor = conn.cursor()
    try:
        _delete_form_drafts(cursor, session['student_id'], (form_key,))
        conn.commit()
    finally:
        cursor.close()
        conn.close()
    return jsonify({"success": True})


@auth.route('/student/documents', methods=['GET', 'POST'])
def student_documents():
    """2026-11 audit (Phase 5): the student sees which documents are Required / Optional,
    uploads a missing one later, or replaces one (the previous file is kept)."""
    if 'student_id' not in session:
        return redirect(url_for('auth.student_login_page'))
    from website import documents as docs
    from website import form_settings as fs
    from website.enrollment_status import is_existing_student
    student_user_id = session['student_id']
    conn = get_db_connection()
    cursor = conn.cursor(dictionary=True)
    try:
        cursor.execute("""SELECT a.*, su.student_type AS account_student_type FROM applicants a
                          LEFT JOIN student_users su ON su.id = a.student_user_id
                          WHERE a.student_user_id = %s ORDER BY a.applicant_id DESC LIMIT 1""", (student_user_id,))
        app = cursor.fetchone()
        if not app:
            flash("No application found for your account.", "info")
            return redirect(url_for('views.application_status_page'))
        existing = is_existing_student(app.get('enrollment_student_type'), app.get('account_student_type'),
                                       app.get('old_student_id'), app.get('original_enrollment_status'))
        _can = fs.student_permissions(app)
        can_upload = _can['upload']
        if request.method == 'POST':
            key = request.form.get('doc_key')
            if not can_upload and _can['extended']:
                flash(fs.refusal('upload', app), "warning")
            elif not can_upload:
                flash("Documents can no longer be changed online at this status. Please see the Registrar's Office.", "warning")
            elif key not in docs.DOCUMENTS:
                flash("Unknown document.", "danger")
            else:
                data, fname, mtype, err = process_uploaded_file(request.files.get('file'), docs.DOCUMENTS[key][1], 5)
                if err or not data:
                    flash(err or "Choose a file to upload.", "danger")
                else:
                    replaced = docs.replace_document(cursor, app['applicant_id'], key, data, fname, mtype,
                                                     'student:%s' % student_user_id, 'student')
                    if _can['extended']:
                        from website import student_edit as _se
                        _t = _get_active_term()
                        _se.audit(cursor, 'student_upload_document', app, _t['id'] if _t else None, {}, [docs.DOCUMENTS[key][0] + '_file'])
                    conn.commit()
                    flash(f"{docs.DOCUMENTS[key][1]} {'replaced' if replaced else 'uploaded'}.", "success")
            return redirect(url_for('auth.student_documents'))
        items = docs.checklist(app, existing)
    finally:
        cursor.close()
        conn.close()
    return render_template('student_documents.html', application=app, items=items, existing=existing,
                           can_upload=can_upload, uploads_off=_can['extended'] and not can_upload,
                           uploads_message=fs.refusal('upload', app), student_logged_in=True)


@auth.route('/my-grades')
def view_student_grades():
    if 'student_id' not in session:
        flash("⚠️ Please log in to view your grades.", "warning")
        return redirect(url_for('auth.student_login_page'))

    student_user_id = session['student_id']
    conn = None
    cursor = None
    try:
        conn = get_db_connection()
        if not conn:
            flash("Database connection error.", "danger")
            return redirect(url_for('views.application_status_page'))
        
        cursor = conn.cursor(dictionary=True)
        
        # MODIFIED: Select * so that applicant_id and other sidebar data are available
        cursor.execute("""
            SELECT *
            FROM applicants 
            WHERE student_user_id = %s
            ORDER BY submitted_at DESC
            LIMIT 1
        """, (student_user_id,))
        student_info = cursor.fetchone()

        if not student_info:
            flash("No application found for your account. Cannot display grades.", "info")
            return redirect(url_for('views.application_status_page'))
        
        # Phase 7: only released terms without a hold (see website/grades/visibility.py)
        from website.grades import visibility
        grade_terms = visibility.student_terms(student_user_id)

        return render_template('student_grades.html',
                               student=student_info,
                               application=student_info, # <--- FIX: Added this line
                               grade_terms=grade_terms,
                               student_logged_in=True)

    except Exception as e:
        flash(f"An error occurred while fetching grades: {e}", "danger")
        traceback.print_exc()
        return redirect(url_for('views.application_status_page'))
    finally:
        if cursor: cursor.close()
        if conn and conn.is_connected(): conn.close()
