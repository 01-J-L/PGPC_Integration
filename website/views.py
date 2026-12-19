# --- START OF FILE views.py ---

from flask import Blueprint, render_template, session, redirect, url_for, request, flash, current_app
from .auth import get_db_connection, _send_email, _get_active_term, _get_program_list, _is_email_trigger_enabled
import mysql.connector # Import for error handling
import datetime
import traceback
from collections import defaultdict
from .auth import get_db_connection, _get_active_term, _get_program_list, _calculate_next_term
from flask import redirect, url_for


views = Blueprint('views', __name__)

def _get_program_details_from_db(program_id=None):
    """Fetches all programs or a single program with all related details from the database."""
    conn = None
    cursor = None
    programs = {}
    try:
        conn = get_db_connection()
        if not conn: return {} if program_id is None else None
        
        cursor = conn.cursor(dictionary=True)
        
        base_query = "SELECT * FROM programs"
        params = []
        if program_id:
            base_query += " WHERE program_id = %s"
            params.append(program_id)
        
        cursor.execute(base_query, tuple(params))
        programs_list = cursor.fetchall()

        for p in programs_list:
            current_program_id = p['program_id']
            # Add a 'id' key to match old data structure if needed by templates
            p['id'] = current_program_id
            programs[current_program_id] = p
            
            # Fetch related data
            cursor.execute("SELECT objective_text FROM program_objectives WHERE program_id = %s", (current_program_id,))
            programs[current_program_id]['objectives'] = [row['objective_text'] for row in cursor.fetchall()]

            cursor.execute("SELECT career_text FROM program_careers WHERE program_id = %s", (current_program_id,))
            programs[current_program_id]['career_opportunities'] = [row['career_text'] for row in cursor.fetchall()]

            cursor.execute("SELECT course_code, course_name, course_description as `desc` FROM program_courses WHERE program_id = %s ORDER BY id", (current_program_id,))
            programs[current_program_id]['core_courses'] = cursor.fetchall()

    except Exception as e:
        print(f"Database error in _get_program_details_from_db: {e}")
        traceback.print_exc()
        return {} if program_id is None else None
    finally:
        if cursor: cursor.close()
        if conn and conn.is_connected(): conn.close()
    
    if program_id:
        return programs.get(program_id)
    return programs

# ----------------- HOME PAGE -----------------
@views.route('/')
def home():
    # perf phase 2: the public data below is the same for every visitor, so it is read at
    # most once per HOME_CACHE_SECONDS (default 60) per worker. Any staff save (news,
    # announcements, slides, FAQs, programs, admission steps, ...) clears it in every
    # worker at once. A failed read is never cached. Each request gets its own copy.
    import copy
    from . import perf_cache as _perf_cache
    data = _perf_cache.cached('public_home', _perf_cache.env_seconds('HOME_CACHE_SECONDS', 60),
                              _load_public_home_data, keep=lambda d: d.get('_ok'))
    data = copy.deepcopy(data)
    data.pop('_ok', None)
    return render_template("index.html",
                           student_logged_in='student_id' in session,
                           **data)


def _load_public_home_data():
    """Read the public home page data (SELECT only). '_ok' is False if any read failed."""
    ok = True
    programs_from_db = list(_get_program_details_from_db().values())
    news_articles = []
    announcements = []
    hero_slides = []
    admission_steps = [] 
    faqs = []
    conn = None
    cursor = None
    try:
        conn = get_db_connection()
        if conn:
            cursor = conn.cursor(dictionary=True)
            
            cursor.execute("SELECT * FROM news_articles ORDER BY publish_date DESC, id DESC")
            news_articles = cursor.fetchall()
            
            from website import announcements as _ann
            cursor.execute(_ann.public_list_sql(cursor))
            announcements = [_ann.decorate(r) for r in cursor.fetchall()]

            cursor.execute("SELECT * FROM hero_slides WHERE is_active = TRUE ORDER BY sort_order ASC, id DESC")
            hero_slides = cursor.fetchall()

            cursor.execute("SELECT * FROM admission_steps ORDER BY step_number ASC")
            admission_steps = cursor.fetchall()

            cursor.execute("SELECT * FROM faqs ORDER BY sort_order ASC")
            faqs = cursor.fetchall()

    except Exception as e:
        ok = False
        print(f"Error fetching homepage data: {e}")
        traceback.print_exc()
    finally:
        if cursor: cursor.close()
        if conn and conn.is_connected(): conn.close()
    if not conn:
        ok = False

    # An empty program list can also mean the program read failed: then do not cache.
    return dict(_ok=ok and bool(programs_from_db),
                programs=programs_from_db,
                news_articles=news_articles,
                announcements=announcements,
                hero_slides=hero_slides,
                admission_steps=admission_steps,
                faqs=faqs)

@views.route('/announcements/<int:announcement_id>')
def announcement_detail(announcement_id):
    """Full text of one active announcement (round 2, 8.2)."""
    from website import announcements as _ann
    conn = get_db_connection()
    cursor = conn.cursor(dictionary=True)
    try:
        extra = ", category, is_important" if _ann.has_extra_columns(cursor) else ""
        cursor.execute(f"SELECT id, title, content, created_at, updated_at, image_filename{extra} FROM announcements "
                       "WHERE id = %s AND is_active = TRUE", (announcement_id,))
        row = cursor.fetchone()
    finally:
        cursor.close()
        conn.close()
    if not row:
        flash("That announcement is no longer available.", "info")
        return redirect(url_for('views.home') + '#announcements')
    return render_template('announcement_detail.html', a=_ann.decorate(row),
                           student_logged_in='student_id' in session)

# ----------------- SEO -----------------
@views.route('/robots.txt')
def robots_txt():
    site_base = current_app.config.get('SITE_URL') or request.url_root.rstrip('/')
    sitemap_url = f"{site_base}/sitemap.xml"
    lines = [
        "User-agent: *",
        "Allow: /",
        "",
        f"Sitemap: {sitemap_url}",
        "",
    ]
    return current_app.response_class("\n".join(lines), mimetype='text/plain')

@views.after_app_request
def add_noindex_header(response):
    path = request.path or ''
    private_prefixes = ('/admin', '/cashier', '/accounting', '/student', '/faculty',
                        '/api', '/my-statement', '/new-student', '/existing_or_not',
                        '/application-status', '/enrollment-form', '/admin-load', '/teachers-load',
                        '/grading-admin')
    if path.startswith(private_prefixes):
        response.headers['X-Robots-Tag'] = 'noindex, nofollow'
    return response

@views.route('/sitemap.xml')
def sitemap_xml():
    today = datetime.date.today().isoformat()
    site_base = current_app.config.get('SITE_URL') or request.url_root.rstrip('/')
    pages = [
        (f"{site_base}/", '1.0'),
        (f"{site_base}/about", '0.8'),
        (f"{site_base}/contact", '0.7'),
    ]
    for program in _get_program_details_from_db().values():
        program_id = program.get('program_id') or program.get('id')
        if program_id:
            pages.append((f"{site_base}/program/{program_id}", '0.6'))
    xml = ['<?xml version="1.0" encoding="UTF-8"?>',
           '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">']
    for loc, priority in pages:
        xml.append('  <url>')
        xml.append(f'    <loc>{loc}</loc>')
        xml.append(f'    <lastmod>{today}</lastmod>')
        xml.append(f'    <priority>{priority}</priority>')
        xml.append('  </url>')
    xml.append('</urlset>')
    return current_app.response_class("\n".join(xml), mimetype='application/xml')

# ----------------- ABOUT -----------------
@views.route('/about', methods=['GET', 'POST'])
def about():
    faculty_by_category = {'leadership': [], 'faculty': [], 'support': []}
    page_content = {} 
    
    conn = None
    cursor = None
    try:
        conn = get_db_connection()
        if conn:
            cursor = conn.cursor(dictionary=True)
            
            cursor.execute("SELECT name, role, image_filename, category FROM faculty ORDER BY category, id")
            all_faculty = cursor.fetchall()
            for member in all_faculty:
                if member['category'] in faculty_by_category:
                    faculty_by_category[member['category']].append(member)
            
            cursor.execute("SELECT content_key, content_value FROM page_content")
            content_rows = cursor.fetchall()
            page_content = {row['content_key']: row['content_value'] for row in content_rows}

    except Exception as e:
        print(f"Error fetching about page data: {e}")
    finally:
        if cursor: cursor.close()
        if conn and conn.is_connected(): conn.close()

    return render_template('about.html', 
                           student_logged_in='student_id' in session,
                           faculty_data=faculty_by_category,
                           content=page_content)

@views.route('/my-receipts/<int:payment_id>')
def my_receipt(payment_id):
    """2026-12 (phase 16): a student views/prints the receipt of THEIR OWN payment only."""
    if 'student_id' not in session:
        return redirect(url_for('auth.student_login_page'))
    from website.finance import service as _fin
    r = _fin.receipt_data(payment_id)
    if r is None or r['student_user_id'] != session['student_id'] or r['payment']['is_reversal'] \
            or r['payment'].get('category_method') in _fin.CREDIT_METHODS:
        flash('Receipt not found.', 'warning')
        return redirect(url_for('views.view_student_statement'))
    return render_template('finance/receipt.html', r=r, back_url=url_for('views.view_student_statement'))


# --- OPEN FILE: views.py ---
@views.route('/my-statement')
def view_student_statement():
    if 'student_id' not in session:
        flash("⚠️ Please log in to view your statement of account.", "warning")
        return redirect(url_for('auth.student_login_page'))

    student_user_id = session['student_id']
    conn = None
    cursor = None
    assessments = []
    payments = []
    student_info = None
    total_balance = 0.0
    account = None

    try:
        conn = get_db_connection()
        if not conn:
            flash("Database connection error.", "danger")
            return redirect(url_for('views.application_status_page'))
        
        cursor = conn.cursor(dictionary=True)
        
        # 1. Get Applicant ID and Basic Info
        # MODIFIED: Added * to ensure all fields needed by header are present
        cursor.execute("""
            SELECT *
            FROM applicants 
            WHERE student_user_id = %s
            ORDER BY submitted_at DESC
            LIMIT 1
        """, (student_user_id,))
        student_info = cursor.fetchone()

        if not student_info:
            flash("No application record found.", "warning")
            return redirect(url_for('views.application_status_page'))
            
        applicant_id_db = student_info['applicant_id']
        
        # Add display_id logic if missing in DB fetch (needed for template)
        student_info['display_id'] = student_info['old_student_id'] or student_info['control_number'] or 'N/A'

        # 2026-11 round 2 (item 6): the student's view depends on the enrollment stage and is
        # built on the server (website/finance/student_view.py). While enrolling, no tuition
        # assessment or balance is loaded at all; once enrolled, the full statement with
        # "Less: Enrollment Payment" - from the same summary() Accounting uses.
        from website.checkin.service import active_term as _active_term
        from website.finance import student_view as _sv
        term = _active_term()
        if term is not None:
            account = _sv.for_student(student_user_id, term)
        elif student_info.get('application_status') == 'Enrolled':
            # no active term: the whole account, read-only (enrolled students only).
            # 2026-12: built from the ledger by the finance module (Decimal, reversals and
            # credits handled) instead of SUM(assessments.balance) as a float.
            account = _sv.for_history(student_user_id)
        else:
            account = {'stage': 'none'}

    except Exception as e:
        print(f"Error fetching statement: {e}")
        traceback.print_exc()
        flash("An error occurred loading your financial records.", "danger")
        return redirect(url_for('views.application_status_page'))
    finally:
        if cursor: cursor.close()
        if conn and conn.is_connected(): conn.close()

    return render_template('student_statement.html', 
                           student=student_info, 
                           application=student_info,
                           assessments=assessments, 
                           payments=payments,
                           total_balance=total_balance,
                           account=account,
                           now=datetime.datetime.now(),
                           student_logged_in=True)

@views.app_context_processor
def inject_global_content():
    conn = None
    cursor = None
    global_content = {}
    global_socials = [] # This holds our links
    global_requirements = defaultdict(list)
    
    try:
        conn = get_db_connection()
        if conn:
            cursor = conn.cursor(dictionary=True)
            
            # 1. Fetch Page Content (Text fields)
            keys = ('contact_email', 'contact_phone', 'contact_address', 'contact_map_url', 'contact_hours',
                    'footer_title', 'footer_subtitle', 'footer_connect_text', 'footer_facebook_link', 'footer_logo_image',
                    'consent_title', 'consent_text', 'oath_title', 'oath_text',
                    'sidebar_info_title', 'sidebar_info_1', 'sidebar_info_2', 'sidebar_info_3',
                    'sidebar_contact_title', 'sidebar_phone_label', 'sidebar_email_label', 'sidebar_email_value', 'sidebar_hours_label', 'sidebar_hours_value',
                    'status_msg_pending', 'status_msg_review', 'status_msg_approved', 
                    'status_msg_scheduled', 'status_msg_rejected', 'status_msg_passed', 'status_msg_failed', 
                    'status_msg_enrolling', 'status_msg_enrolled', 'status_msg_dropped', 
                    'status_msg_not_enrolled', 'requirements_header_text')
            
            format_strings = ','.join(['%s'] * len(keys))
            cursor.execute(f"SELECT content_key, content_value FROM page_content WHERE content_key IN ({format_strings})", keys)
            rows = cursor.fetchall()
            global_content = {row['content_key']: row['content_value'] for row in rows}
            
            # 2. Fetch System Settings (Toggles)
            cursor.execute("SELECT setting_key, setting_value FROM system_settings")
            for row in cursor.fetchall():
                global_content[row['setting_key']] = row['setting_value']

            # 3. Fetch Social Media Links for the footer
            cursor.execute("SELECT platform_name, url, icon_class FROM social_media_links ORDER BY platform_name ASC")
            global_socials = cursor.fetchall()

            # 4. Fetch Status Requirements
            cursor.execute("SELECT status_key, requirement_text FROM status_requirements")
            for row in cursor.fetchall():
                global_requirements[row['status_key']].append(row)

    except Exception as e:
        print(f"Error injecting global content: {e}")
    finally:
        if cursor: cursor.close()
        if conn and conn.is_connected(): conn.close()
        
    path = request.path or '/'
    public_paths = path == '/' or path.startswith(('/about', '/contact', '/program/'))
    seo_noindex = not public_paths
    return dict(global_content=global_content, global_socials=global_socials, global_requirements=global_requirements, seo_noindex=seo_noindex)

# ----------------- CONTACT PAGE -----------------
@views.route('/contact', methods=['GET'])
def contact_page():
    return render_template('contact.html', student_logged_in='student_id' in session)

@views.route('/submit-contact-form', methods=['POST'])
def submit_contact_form():
    if request.method == 'POST':
        name = request.form.get('name')
        email = request.form.get('email')
        subject_user = request.form.get('subject')
        message_user = request.form.get('message')

        if not all([name, email, subject_user, message_user]):
            flash('Please fill out all fields in the contact form.', 'danger')
            return redirect(url_for('views.contact_page'))
        
        if "@" not in email or "." not in email:
            flash('Please enter a valid email address.', 'danger')
            return redirect(url_for('views.contact_page'))
        # Pentest 2026-12-19 (N-1): limited per address and per day, so the form cannot use up
        # the mail quota that OTP and password-reset e-mails need.
        from . import security
        if not security.contact_allowed():
            flash('Too many messages were sent from the contact form. Please try again later.', 'warning')
            return redirect(url_for('views.contact_page'))

        # --- CHECK ADMIN EMAIL TRIGGER ---
        if not _is_email_trigger_enabled('email_trigger_admin'):
            # If admin emails are off, we just acknowledge the submission but don't send the email
            print("Admin email trigger disabled. Skipping contact form email.")
            flash('✅ Thank you for your message! We have received your submission.', 'success')
            return redirect(url_for('views.contact_page'))
        # ---------------------------------

        admin_email = current_app.config.get('ADMIN_EMAIL')
        if not admin_email:
            flash('The system is not configured to receive messages currently. Please try alternative contact methods.', 'danger')
            print("CRITICAL: ADMIN_EMAIL not configured. Contact form submission failed.")
            return redirect(url_for('views.contact_page'))

        # Pentest 2026-12-19 (N-1): every visitor value is escaped, so the admin receives text,
        # never the visitor's links, images or markup; the subject is kept on one line.
        from html import escape
        subject_line = ' '.join(subject_user.split())[:150]
        name, email = escape(name[:200]), escape(email[:254])
        subject_user, message_user = escape(subject_line), escape(message_user[:5000])
        email_subject = f"Contact Form Submission: {subject_line}"
        
        email_html_body = f"""
        <h3>New Contact Form Submission</h3>
        <p>You have received a new message from your website's contact form:</p>
        <hr>
        <p><strong>Name:</strong> {name}</p>
        <p><strong>Email:</strong> {email}</p>
        <p><strong>Subject:</strong> {subject_user}</p>
        <p><strong>Message:</strong></p>
        <p style="white-space: pre-wrap;">{message_user}</p>
        <hr>
        <p><small>This message was sent on {datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S')}.</small></p>
        """
        
        # A fixed sender name: the visitor's name is shown in the body only, never as the sender.
        sender_name_override = "PGPC Website Contact Form"

        email_sent = _send_email(
            subject=email_subject,
            recipients=[admin_email],
            html_body=email_html_body,
            sender_name_override=sender_name_override
        )

        if email_sent:
            flash('✅ Thank you for your message! We will get back to you shortly.', 'success')
        else:
            flash('⚠️ Sorry, there was an error sending your message. Please try again later or use an alternative contact method.', 'danger')
        
        return redirect(url_for('views.contact_page'))
    return redirect(url_for('views.contact_page'))

@views.route('/student/downloads/file/<int:file_id>')
def student_download_file(file_id):
    """Security review 2026-12-18 (H-3): one Downloads file, for the staff who manage them or
    for a student the file is targeted at (same rule as the Resources page). Replaces the
    public /static/uploads/downloads/ URL."""
    import os
    from flask import abort, send_from_directory
    from . import student_files as SF
    staff = session.get('user_role') in SF.STAFF_ROLES or bool(session.get('is_superadmin'))
    student_user_id = session.get('student_id')
    if not staff and not student_user_id:
        flash("Please log in to access resources.", "warning")
        return redirect(url_for('auth.student_login_page'))
    conn = cursor = None
    try:
        conn = get_db_connection()
        if not conn:
            abort(503)
        cursor = conn.cursor(dictionary=True)
        cursor.execute("SELECT id, filename, target_program, target_year_level, target_section "
                       "FROM student_downloads WHERE id = %s", (file_id,))
        row = cursor.fetchone()
        if not row or not row.get('filename'):
            abort(404)
        if not staff:
            cursor.execute("""
                SELECT a.program_choice, a.enrollment_year_level, s.section_name
                FROM applicants a LEFT JOIN sections s ON a.section_id = s.id
                WHERE a.student_user_id = %s ORDER BY a.submitted_at DESC LIMIT 1
            """, (student_user_id,))
            me = cursor.fetchone()
            if not me or not SF.student_may_see(row, me['program_choice'], me['enrollment_year_level'],
                                                me['section_name']):
                abort(404)            # 404, not 403: do not confirm that the file exists
    finally:
        if cursor: cursor.close()
        if conn: conn.close()
    mimetype, inline_ok = SF.send_info(row['filename'])
    inline = inline_ok and request.args.get('view') == '1'
    download_name = row['filename'].split('_', 1)[1] if '_' in row['filename'] else row['filename']
    resp = send_from_directory(SF.folder(current_app.static_folder), os.path.basename(row['filename']),
                               mimetype=mimetype, as_attachment=not inline, download_name=download_name)
    resp.headers['X-Content-Type-Options'] = 'nosniff'
    resp.headers['Cache-Control'] = 'private, no-store'
    return resp


@views.route('/student/resources')
def student_resources():
    if 'student_id' not in session:
        flash("Please log in to access resources.", "warning")
        return redirect(url_for('auth.student_login_page'))

    student_user_id = session['student_id']
    conn = None
    cursor = None
    grouped_files = defaultdict(list)
    student_info = None

    try:
        conn = get_db_connection()
        cursor = conn.cursor(dictionary=True)
        
        # 1. Get Student's Academic Info
        # MODIFIED: Select * or specific fields needed for the header (applicant_id, first_name, last_name, etc)
        cursor.execute("""
            SELECT a.*, s.section_name
            FROM applicants a
            LEFT JOIN sections s ON a.section_id = s.id
            WHERE a.student_user_id = %s
            ORDER BY a.submitted_at DESC LIMIT 1
        """, (student_user_id,))
        student_info = cursor.fetchone()

        if student_info:
            my_program = student_info['program_choice']
            my_year = student_info['enrollment_year_level']
            my_section = student_info['section_name'] or 'Unassigned'
            
            # 2. Fetch files
            query = """
                SELECT * FROM student_downloads 
                WHERE 
                    (target_program = 'All' OR target_program = %s)
                AND 
                    (target_year_level = 'All' OR target_year_level = %s)
                AND 
                    (target_section = 'All' OR target_section = %s)
                ORDER BY category, uploaded_at DESC
            """
            cursor.execute(query, (my_program, my_year, my_section))
            files = cursor.fetchall()

            for f in files:
                grouped_files[f['category']].append(f)

    except Exception as e:
        print(f"Error fetching resources: {e}")
        traceback.print_exc()
    finally:
        if cursor: cursor.close()
        if conn: conn.close()

    return render_template('student_downloads.html', 
                           grouped_files=grouped_files,
                           application=student_info, 
                           student_logged_in=True) 


# ----------------- VIEW PROGRAM PAGE -----------------
@views.route('/program/<program_id>')
def view_program_page(program_id):
    program_data = _get_program_details_from_db(program_id)

    if not program_data:
        flash(f"The program details for '{program_id.upper()}' are not yet available or the program does not exist.", "warning")
        return redirect(url_for('views.home'))

    program_context = program_data.copy()
    if program_data.get('hero_image_filename'):
        program_context['hero_image_url'] = url_for('static', filename=f"images/uploads/{program_data['hero_image_filename']}")
    else:
        program_context['hero_image_url'] = url_for('static', filename='images/default_program_hero.jpg')

    program_context['admission_link'] = url_for(program_data.get('admission_link_endpoint', 'views.existing_or_not'))
    
    return render_template(
        "view_program.html",
        program=program_context,
        student_logged_in='student_id' in session
    )

# ----------------- APPLICATION STATUS PAGE -----------------
@views.route('/application-status')
def application_status_page():
    if 'student_id' not in session:
        flash("⚠️ Please log in to view your application status.", "warning")
        return redirect(url_for('auth.student_login_page'))

    student_user_id = session['student_id']
    application_data = None
    current_term_grades = []
    status_downloads = [] 
    active_term = _get_active_term()
    conn = None
    cursor = None

    try:
        conn = get_db_connection()
        if conn:
            cursor = conn.cursor(dictionary=True)
            # Fetch main application data
            cursor.execute("""
                SELECT 
                    a.applicant_id, a.first_name, a.last_name, a.program_choice, 
                    a.application_status, a.email_address, a.submitted_at,
                    a.admin_notes, a.decision_date,
                    a.permit_control_no, a.permit_exam_date, a.permit_exam_time, a.permit_testing_room,
                    a.photo, a.middle_name, a.date_of_birth, a.place_of_birth, a.sex, a.civil_status,
                    a.academic_year, a.senior_high_school, a.senior_high_school_track_strand, a.senior_high_school_year_to,
                    a.exam_status, a.old_student_id, a.student_user_id, a.control_number,
                    a.original_enrollment_status, a.enrollment_year_level, a.enrollment_semester,
                    p.program_id as program_code,
                    s.section_name 
                FROM applicants a
                LEFT JOIN programs p ON a.program_choice = p.title
                LEFT JOIN sections s ON a.section_id = s.id
                WHERE a.student_user_id = %s 
                ORDER BY a.submitted_at DESC 
                LIMIT 1
            """, (student_user_id,))
            application_data = cursor.fetchone()
        
        # --- Redirect Logic based on Status ---
        if not application_data:
            # Quit during new student form -> Send back to New Student Form
            flash("Please complete your application form.", "info")
            return redirect(url_for('views.new_student'))
        
        if application_data['application_status'] == 'Passed':
            # Quit during enrollment form (Old or New passed) -> Send back to Enrollment Form
            flash("Please complete your enrollment details.", "info")
            return redirect(url_for('views.enrollment_form_page', applicant_id=application_data['applicant_id']))
        # --------------------------------------

        # --- SECTION VISIBILITY LOGIC (NEW) ---
        # Only show section if status is 'Enrolled'
        if application_data['application_status'] != 'Enrolled':
            application_data['section_name'] = None
        # --------------------------------------

        # --- Fetch Status Downloads ---
        status_key_map = {
            'Pending': 'status_msg_pending',
            'In Review': 'status_msg_review',
            'Approved': 'status_msg_approved',
            'Scheduled': 'status_msg_scheduled',
            'Rejected': 'status_msg_rejected',
            'Passed': 'status_msg_passed',
            'Failed': 'status_msg_failed',
            'Enrolling': 'status_msg_enrolling',
            'Enrolled': 'status_msg_enrolled',
            'Dropped': 'status_msg_dropped',
            'Not Enrolled': 'status_msg_not_enrolled',
            'Eligible for Enrollment': 'status_msg_enrolling'
        }
        
        current_status_key = status_key_map.get(application_data['application_status'])
        
        if current_status_key and conn:
            program_id = application_data.get('program_code')
            cursor.execute("""
                SELECT * FROM status_uploads 
                WHERE status_key = %s 
                AND (program_id IS NULL OR program_id = %s OR program_id = '')
            """, (current_status_key, program_id))
            status_downloads = cursor.fetchall()

        # --- Fetch Grades (Only for Enrolled/Enrolling/Dropped) ---
        if application_data.get('application_status') in ['Enrolled', 'Enrolling', 'Dropped'] and active_term and conn:
            try:
                cursor.execute("""
                    SELECT s.subject_code, s.subject_title, sg.grade, sg.remarks
                    FROM student_grades sg
                    JOIN subjects s ON sg.subject_id = s.id
                    WHERE sg.student_user_id = %s
                    AND sg.academic_year = %s
                    AND sg.semester = %s
                    ORDER BY s.subject_code ASC
                """, (
                    application_data['student_user_id'],
                    active_term['year_name'],
                    active_term['semester']
                ))
                current_term_grades = cursor.fetchall()
                # Phase 7: hide the term's grades unless released and not on hold
                from website.grades import visibility as _gv
                if current_term_grades and not _gv.visibility(application_data['student_user_id'],
                                                               active_term['year_name'], active_term['semester'])[0]:
                    current_term_grades = []
            except Exception as e_grades:
                print(f"Error fetching grades: {e_grades}")
                traceback.print_exc()

    except mysql.connector.Error as err:
        flash(f"Database Error: {err}", "danger")
        return redirect(url_for('views.home'))
    except Exception as e:
        flash(f"An unexpected error occurred: {str(e)}", "danger")
        traceback.print_exc()
        return redirect(url_for('views.home'))
    finally:
        if cursor: cursor.close()
        if conn and conn.is_connected(): conn.close()

    # What Accounting requires before check-in (Phase 4 policy), shown while enrolling
    enrollment_payment = None
    try:
        if application_data and active_term and application_data.get('student_user_id') and \
                application_data.get('application_status') in ('Passed', 'Eligible for Enrollment', 'Enrolling'):
            from website.finance import service as _fin
            from website.checkin.service import is_checked_in as _checked_in
            if not _checked_in(application_data['student_user_id'], active_term['id']):
                enrollment_payment = _fin.enrollment_requirement(application_data['student_user_id'], active_term['id'])
                # round 2 (item 6): same four figures as the statement page, nothing about tuition
                from website.finance import student_view as _sv
                from website.models import AcademicTerm as _AT
                _term = _AT.query.get(active_term['id'])
                if _term is not None:
                    enrollment_payment = dict(enrollment_payment, account=_sv.for_student(application_data['student_user_id'], _term))
    except Exception as e_pay:
        print(f"[WARN] enrollment payment requirement unavailable: {e_pay}")

    # 2026-12 (D): a returned enrollment shows the registrar's reason while the student is eligible again
    enrollment_return = None
    try:
        if application_data and active_term and application_data.get('application_status') == 'Eligible for Enrollment':
            from website.models import EnrollmentReturn as _ER
            enrollment_return = _ER.query.filter_by(applicant_id=application_data['applicant_id'],
                                                    academic_term_id=active_term['id']).order_by(_ER.id.desc()).first()
    except Exception as e_ret:
        print(f"[WARN] enrollment return unavailable: {e_ret}")

    from website import form_settings as _form_settings                # 2026-12-H (CR-1): one decision for every button
    return render_template(
        "pending_application.html", 
        application=application_data, 
        enrollment_return=enrollment_return,
        student_can=_form_settings.student_permissions(application_data),
        enrollment_payment=enrollment_payment,
        current_term_grades=current_term_grades,
        status_downloads=status_downloads,
        active_term=active_term,
        student_logged_in='student_id' in session
    )

# ----------------- EXISTING OR NOT -----------------
@views.route('/existing_or_not', methods=['GET', 'POST'])
def existing_or_not():
    active_term = _get_active_term()
    if not active_term:
        flash("Admissions are currently closed. Please check back later.", "warning")
        return redirect(url_for('views.home'))

    if 'student_id' in session:
        student_user_id = session['student_id']
        conn = None
        cursor = None
        try:
            conn = get_db_connection()
            if conn:
                cursor = conn.cursor(dictionary=True)
                cursor.execute("""
                    SELECT applicant_id FROM applicants 
                    WHERE student_user_id = %s 
                    AND application_status IN ('Pending', 'In Review', 'Approved', 'Passed', 'Scheduled', 'Eligible for Enrollment', 'Enrolling')
                """, (student_user_id,))
                
                active_application = cursor.fetchone()

                if active_application:
                    flash("You already have an active application. Here is its status.", "info")
                    return redirect(url_for('views.application_status_page'))
                else:
                    return redirect(url_for('views.new_student'))
            
        except mysql.connector.Error as err:
            flash(f"Database Error: Could not check application status. {err}", "danger")
            return redirect(url_for('views.home'))
        finally:
            if cursor: cursor.close()
            if conn and conn.is_connected(): conn.close()
    
    return render_template('existing_or_not.html', student_logged_in='student_id' in session)

# ----------------- ENROLLMENT FORMS -----------------
# Use _get_program_list to populate dropdown in both enrollment forms

@views.route('/enrollment-form/<int:applicant_id>', methods=['GET'])
def enrollment_form_page(applicant_id):
    from website import form_settings as _form_settings
    # 1. Security Check: Ensure user is logged in
    if 'student_id' not in session:
        flash("⚠️ Please log in to access the enrollment form.", "warning")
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
        
        # 2. Fetch application data and ensure the logged-in student owns this record
        cursor.execute("""
            SELECT * FROM applicants 
            WHERE applicant_id = %s AND student_user_id = %s
        """, (applicant_id, student_user_id))
        application = cursor.fetchone()
        
        if not application:
            flash("Application not found or you do not have permission to access it.", "danger")
            return redirect(url_for('views.application_status_page'))
        
        # 3. Check if the student is eligible to see the form
        # 'Passed' = New student cleared for enrollment
        # 'Eligible for Enrollment' = Old student cleared for the next term
        # 'Enrolling' = Student who has already clicked "Proceed" but hasn't finished the form
        # 2026-12-H (CR-1): an already-submitted form (Enrolling, Enrolled) opens as an update-only page
        # when the school's switch is ON; OFF, or an old bookmark: back to the status page with a message.
        can = _form_settings.student_permissions(application)
        if can['extended'] and application['application_status'] in ('Enrolling', 'Enrolled'):
            if not can['enrollment']:
                flash(_form_settings.refusal('enrollment', application), "warning")
                return redirect(url_for('views.application_status_page'))
            cursor.execute("SELECT section_name FROM sections WHERE id = %s", (application.get('section_id') or 0,))
            sec = cursor.fetchone()
            return render_template('enrollment_form.html', application=application, calculated_age=application.get('inventory_age') or '',
                                   docs_submitted={}, programs=[], active_term=_get_active_term(), student_logged_in=True,
                                   update_only=True, can_upload=can['upload'], section_name=sec['section_name'] if sec else None)

        allowed_statuses = ['Passed', 'Enrolling', 'Eligible for Enrollment']
        if application['application_status'] not in allowed_statuses:
            flash(f"This application is not ready for enrollment (Status: {application['application_status']}).", "warning")
            return redirect(url_for('views.application_status_page'))
            
        # 4. Fetch prerequisites for the forms
        active_term = _get_active_term() 
        all_programs = _get_program_list()

        # 2026-12-C (CR-7): read-only "Previous Section" note on both forms
        from website.sections import progression as _prog_note
        previous_section_label = _prog_note.previous_section_note(cursor, application, active_term)

        # 5. Check if this is a Re-enrollment (Existing student returning for a new term)
        # We check the original_enrollment_status set during the term-opening process
        is_re_enrollment = application.get('original_enrollment_status') == 'Enrolled'

        # =========================================================
        # BRANCH A: RE-ENROLLMENT LOGIC (Continuing Students)
        # =========================================================
        if is_re_enrollment:
            curr_year = application.get('enrollment_year_level')
            curr_sem = application.get('enrollment_semester')
            
            # Calculate next academic level (e.g. 1st Year 2nd Sem -> 2nd Year 1st Sem)
            # Function imported from auth.py
            next_year, next_sem, is_graduating = _calculate_next_term(curr_year, curr_sem)
            # Round 3 (QA): already submitted for this term -> show the level that was saved
            # (2026-12 D: also after the registrar returned the enrollment)
            if (application.get('application_status') in ('Enrolling', 'Eligible for Enrollment') and active_term
                    and application.get('academic_year') == active_term['year_name']
                    and application.get('enrollment_semester') == active_term['semester']):
                next_year, next_sem, is_graduating = curr_year, curr_sem, False

            # 2026-12 (E): the section the student will get (locked) or may choose
            section_plan = None
            current_section = None
            if active_term:
                from .auth import _re_enrollment_plan, _re_enrollment_section_plan
                from website.sections import progression as _prog
                _p, _y, _m = _re_enrollment_plan(application, active_term, None)
                _mode = _prog.get_mode(cursor)
                section_plan = _re_enrollment_section_plan(cursor, application, _p, _y, _m, _mode)
                if section_plan is None and application.get('section_id'):
                    current_section = _prog.previous_section(cursor, application['section_id'])

            return render_template('re_enrollment_form.html', 
                                   previous_section_label=previous_section_label,
                                   section_plan=section_plan,
                                   current_section=current_section,
                                   not_available_message='Your section is not available yet; the Registrar will assign you.',
                                   application=application, 
                                   active_term=active_term,
                                   active_school_year=active_term['year_name'] if active_term else application.get('academic_year'),
                                   student_logged_in=True,
                                   projected_year=next_year,
                                   projected_sem=next_sem,
                                   is_graduating=is_graduating,
                                   programs=all_programs)

        # =========================================================
        # BRANCH B: NEW STUDENT ENROLLMENT LOGIC (Initial Enrollment)
        # =========================================================
        else:
            # Calculate Age from Date of Birth for auto-filling the inventory part of the form
            age_val = ''
            if application.get('date_of_birth'):
                from datetime import date
                today = date.today()
                dob = application['date_of_birth']
                # Standard age formula
                age_val = today.year - dob.year - ((today.month, today.day) < (dob.month, dob.day))

            # Determine which documents were already provided during the initial application step
            # This allows the frontend to show "Previously Submitted" status
            docs_submitted = {
                'diploma': bool(application.get('shs_diploma_file')),
                'card': bool(application.get('shs_card_file')),
                'birth_cert': bool(application.get('birth_certificate_file')),
                'photo': bool(application.get('photo'))
            }

            return render_template('enrollment_form.html', 
                                   previous_section_label=previous_section_label,
                                   application=application, 
                                   calculated_age=age_val, 
                                   docs_submitted=docs_submitted, 
                                   programs=all_programs,
                                   active_term=active_term,
                                   student_logged_in=True)

    except Exception as e:
        print(f"Error loading enrollment form: {e}")
        import traceback
        traceback.print_exc()
        flash("An error occurred loading the enrollment form. Please try again.", "danger")
        return redirect(url_for('views.application_status_page'))
    finally:
        if cursor: cursor.close()
        if conn and conn.is_connected(): conn.close()
        
# ----------------- NEW STUDENT (Application Form) -----------------
@views.route('/new-student')
def new_student():
    if 'student_id' not in session:
        flash("⚠️ Please log in to access the application form.", "warning")
        return redirect(url_for('auth.student_login_page'))
    
    active_term = _get_active_term()
    if not active_term:
        flash("Admissions are currently closed. Please check back later.", "warning")
        return redirect(url_for('views.home'))
    
    student_user_id = session['student_id']
    student_type = 'new'
    old_student_id = None
    conn = None
    cursor = None
    try:
        conn = get_db_connection()
        if conn:
            cursor = conn.cursor(dictionary=True)
            cursor.execute("SELECT student_type, old_student_id FROM student_users WHERE id = %s", (student_user_id,))
            user_data = cursor.fetchone()
            if user_data:
                student_type = user_data.get('student_type', 'new')
                old_student_id = user_data.get('old_student_id')
    except Exception as e:
        print(f"Error fetching student type for new application form: {e}")
        traceback.print_exc()
    finally:
        if cursor: cursor.close()
        if conn and conn.is_connected(): conn.close()
    
    all_programs = list(_get_program_details_from_db().values())
    student_email_from_session = session.get('student_email', '') 
    today_date_str = datetime.date.today().strftime('%Y-%m-%d')
    return render_template(
        'new_student.html', 
        student_logged_in='student_id' in session,
        today_date_for_form=today_date_str,
        student_email=student_email_from_session,
        programs=all_programs,
        student_type=student_type,
        old_student_id=old_student_id,
        active_school_year=active_term['year_name']
    )

@views.route('/teachers-load')
def redirect_to_faculty_login():
    return redirect(url_for('faculty_auth.login'))


@views.route('/admin-load', defaults={'rest': ''})
@views.route('/admin-load/<path:rest>', methods=['GET', 'POST'])
def old_faculty_login_address(rest):
    """The faculty sign-in pages moved from /admin-load to /teachers-load. Old bookmarks and the links in
    e-mails already sent (password resets) keep working; 308 keeps a POST a POST."""
    target = '/teachers-load/' + rest
    if request.query_string:
        target += '?' + request.query_string.decode('latin-1')
    return redirect(target, code=308)

@views.route('/grading-admin')
def shortcut_to_grading_admin():
    # Instantly redirects the user to the Grading System's admin page!
    return redirect('/grading-system/admin')
