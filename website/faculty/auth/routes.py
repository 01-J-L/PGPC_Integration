# website/faculty/auth/routes.py

from flask import Blueprint, render_template, redirect, url_for, flash, request
from website import db
from website.faculty.auth.forms import LoginForm, RegistrationForm, PasswordResetRequestForm, PasswordResetForm, VerifyOTPForm
from website.faculty.models import User
from flask_login import current_user, login_user, logout_user
from website.mailer import send_email, public_url
from website import security
import os

# Renamed blueprint to avoid conflict with Admission system
auth = Blueprint('faculty_auth', __name__)

def send_otp_email(user):
    otp = user.generate_otp()
    db.session.commit() 
    send_email(
        'Your Verification Code - Faculty System',
        [user.email],
        text_body=f'''Your verification code is: {otp}

This code will expire in 10 minutes.
If you did not request this, please ignore this email.
''',
    )

def send_password_reset_email(user):
    token = user.get_reset_password_token()
    return send_email(
        'Password Reset Request - Faculty System',
        [user.email],
        text_body=f'''To reset your password, visit the following link:
{public_url('faculty_auth.reset_password', token=token)}

This link will expire in 30 minutes.
If you did not make this request then simply ignore this email.
''',
    )

# Teachers sign in at /teachers-load/login; the administrator, superadmin, deans and
# program chairs sign in at /teachers-load/admin. Each page refuses the other's accounts.
STAFF_ROLES = ('admin', 'superadmin', 'dean', 'program_chair')


def is_staff(user):
    return (getattr(user, 'role', None) or '').strip().lower() in STAFF_ROLES


def _home():
    # The administrator and superadmin land on the grading overview; deans, chairs and teachers on their dashboard.
    if current_user.role in ('admin', 'superadmin'):
        return redirect(url_for('faculty_main.grading_admin_dashboard'))
    return redirect(url_for('faculty_main.dashboard'))


# --- Routes ---
@auth.route('/', methods=['GET', 'POST'])       # Make /teachers-load work directly
@auth.route('/login', methods=['GET', 'POST'])
def login():
    return _sign_in(staff_portal=False)


@auth.route('/admin', methods=['GET', 'POST'])
def admin_login():
    return _sign_in(staff_portal=True)


def _sign_in(staff_portal):
    here = 'faculty_auth.admin_login' if staff_portal else 'faculty_auth.login'
    template = 'faculty/admin_login.html' if staff_portal else 'faculty/login.html'
    if current_user.is_authenticated:
        return _home()
    form = LoginForm()
    if form.validate_on_submit():
        login_identifier = (form.email.data or '').strip()
        password = form.password.data
        # Round 4: brute-force protection (per account, and per client address when known)
        wait = security.login_wait('faculty', login_identifier)
        if wait:
            flash(security.login_wait_message(wait), 'error')
            return render_template(template, title='Sign In', form=form), 429

        # Single identity table: the account's `system` decides which portal
        # it belongs to, but the credential check is the same everywhere.
        user = User.query.filter_by(email=login_identifier).first()
        if user is None:
            user = User.query.filter_by(username=login_identifier).first()

        # FALLBACK / INITIAL SETUP (For first-time deployment)
        # Mirrors the admission system: the first dean account is bootstrapped
        # from the ADMIN_INITIAL_PASSWORD environment variable (.env).
        initial_dean_password = os.getenv('ADMIN_INITIAL_PASSWORD')
        if staff_portal and user is None and initial_dean_password and password == initial_dean_password:
            dean_username = login_identifier.strip()
            dean_spec = {
                'ccbaAdmin': {'full_name': 'Dean Micheal K. Almirez', 'department': 'CCBA'},
                'cocadmin': {'full_name': 'Dean Joy H. Abu', 'department': 'COC'},
            }.get(dean_username)
            if dean_spec and not User.query.filter_by(role='dean').first():
                dean = User(
                    full_name=dean_spec['full_name'],
                    email=f'{dean_username}@pgpc.edu.ph',
                    department=dean_spec['department'],
                    role='dean',
                    status='active',
                    system='faculty',
                )
                dean.username = dean_username
                dean.set_password(initial_dean_password)
                db.session.add(dean)
                db.session.commit()
                flash('Initial Dean account created successfully. You are logged in.', 'success')
                security.start_authenticated_session()
                login_user(dean)
                return redirect(url_for('faculty_main.dashboard'))

        # 2026-12-H (CR-5): first deployment, no 'admin' account yet: the same bootstrap as the enrollment sign-in
        if staff_portal and user is None:
            from website.faculty import accounts
            user = accounts.bootstrap_admin(login_identifier, password, os.getenv('ADMIN_INITIAL_PASSWORD'))

        if user is None or not user.check_password(password):
            security.login_failed('faculty', login_identifier)
            flash('Invalid credentials. Please check your email/username and password.', 'error')
            return redirect(url_for(here))
        security.login_succeeded('faculty', login_identifier)

        # Portal separation: admission-side accounts use the other login page.
        # The superadmin and (2026-12-H, CR-5) the administrator are the exceptions: ONE account,
        # one password, both portals. Nothing is copied and no second 'admin' row exists.
        from website import feature_flags
        both_portals = user.role == 'superadmin' or (user.role == 'admin'
                                                     and feature_flags.enabled('h5_admin_both_portals'))
        if (user.system or 'faculty') == 'admission' and not both_portals:
            flash('That account belongs to the Admission system. Please log in at /admin_login.', 'error')
            return redirect(url_for(here))

        if is_staff(user) != staff_portal:
            # the password was right, but this is the other sign-in page: nothing is signed in
            if staff_portal:
                flash('Teacher accounts sign in at /teachers-load/login.', 'error')
                return redirect(url_for('faculty_auth.login'))
            flash('Administrator, Dean and Program Chair accounts sign in at /teachers-load/admin.', 'error')
            return redirect(url_for('faculty_auth.admin_login'))

        if user.status == 'unverified':
            flash('Your account has not been verified. Please check your email.', 'error')
            return redirect(url_for(here))
        if (user.status or '').strip().lower() == 'inactive':
            flash('This account has been deactivated. Please contact the administrator.', 'error')
            return redirect(url_for(here))
        # Round 4: a self-registered account waits for the dean's approval before it can sign in
        if not user.may_sign_in:
            flash('Your account is awaiting approval by the administrator. You can sign in once it is approved.', 'error')
            return redirect(url_for(here))
        # Round 4: nothing from a previous visitor (e.g. a student or admission session) survives
        security.start_authenticated_session()
        login_user(user, remember=form.remember_me.data)
        return _home()
    return render_template(template, title='Sign In', form=form)

# --- Admin portal switch (/admin <-> /teachers-load/admin) ---
# The administrator is ONE account in both portals (CR-5). These two routes move between
# them without a second sign-in: each one adds the other portal's identity to the session
# and leaves the current one in place, so switching back and forth keeps both signed in.

def _admin_may_switch(user):
    from website import feature_flags
    return (user is not None
            and (user.role or '').strip().lower() == 'admin'
            and feature_flags.enabled('h5_admin_both_portals')
            and (user.status or '').strip().lower() != 'inactive'
            and user.may_sign_in)


@auth.route('/switch-to-teachers-load')
def switch_from_admission():
    """From the enrollment admin (/admin) to the Teachers Load admin."""
    from flask import session
    if session.get('user_role') != 'admin' or not session.get('user_id'):
        flash('Sign in to the administrator account first.', 'error')
        return redirect(url_for('faculty_auth.admin_login'))
    user = db.session.get(User, int(session['user_id']))
    if not _admin_may_switch(user):
        flash('This account cannot open the Teachers Load admin.', 'error')
        return redirect(url_for('faculty_auth.admin_login'))
    if not (current_user.is_authenticated and current_user.id == user.id):
        login_user(user)
    return _home()


@auth.route('/switch-to-admission')
def switch_to_admission():
    """From the Teachers Load admin to the enrollment admin (/admin)."""
    from flask import session
    if not current_user.is_authenticated or not _admin_may_switch(current_user):
        flash('Only the administrator can open the enrollment admin from here.', 'error')
        return redirect(url_for('faculty_auth.admin_login'))
    if session.get('user_id') != current_user.id or session.get('user_role') != 'admin':
        # the same keys auth.admin_login stores for the administrator
        session['user_id'] = current_user.id
        session['user_name'] = current_user.full_name
        session['user_role'] = 'admin'
        session['can_edit_student'] = True
    return redirect(url_for('auth.admin_dashboard'))


def login_page_for(user):
    return url_for('faculty_auth.admin_login' if is_staff(user) else 'faculty_auth.login')


@auth.route('/logout')
def logout():
    target = login_page_for(current_user) if current_user.is_authenticated else url_for('faculty_auth.login')
    logout_user()
    return redirect(target)

@auth.route('/register', methods=['GET', 'POST'])
def register():
    if current_user.is_authenticated:
        return redirect(url_for('faculty_main.dashboard'))
    form = RegistrationForm()
    if form.validate_on_submit():
        
        existing_user = User.query.filter_by(email=form.email.data).first()
        if existing_user:
            flash('This email address is already registered.', 'error')
            return redirect(url_for('faculty_auth.register'))

        user = User(
            full_name=form.full_name.data, 
            email=form.email.data,
            contact_number=form.contact_number.data,
        )
        
        # Handle PROFED vs GENED
        user.expertise_type = form.expertise_type.data
        if form.expertise_type.data == 'PROFED':
            if not form.major_program.data:
                flash('You must select a program for a Professional Subject Teacher.', 'error')
                return render_template('faculty/register.html', title='Register', form=form)
            user.program_id = form.major_program.data.id
        else: 
            user.program_id = None

        user.subjects_taught = "" 
        user.set_password(form.password.data)
        user.status = 'unverified'
        db.session.add(user)
        db.session.commit()
        
        send_otp_email(user)
        
        flash('A verification code has been sent to your email.', 'success')
        return redirect(url_for('faculty_auth.verify_otp', email=user.email))
        
    return render_template('faculty/register.html', title='Register', form=form)

@auth.route('/verify-otp', methods=['GET', 'POST'])
def verify_otp():
    email = request.args.get('email')
    if not email:
        return redirect(url_for('faculty_auth.login'))
        
    user = User.query.filter_by(email=email).first_or_404()
    
    if user.status != 'unverified':
        flash('This account has already been verified.', 'info')
        return redirect(url_for('faculty_auth.login'))

    form = VerifyOTPForm()
    if form.validate_on_submit():
        otp_key = security.throttle_key('otp-faculty', user.email)
        if user.verify_otp(form.otp.data):
            user.status = 'pending'
            db.session.commit()
            security.Throttle.reset(otp_key)
            flash('Congratulations, your email has been verified! Your account is now awaiting approval by the administrator.', 'success')
            return redirect(url_for('faculty_auth.login'))
        else:
            # Round 4: only a few guesses per code; then it is void and a new one is needed
            if security.Throttle.hit(otp_key, security.OTP_LIMIT, security.OTP_WINDOW, security.OTP_WINDOW) >= security.OTP_LIMIT:
                user.otp = None
                user.otp_expiration = None
                db.session.commit()
                security.Throttle.reset(otp_key)
                flash('Too many wrong codes. This code is no longer valid; please request a new one.', 'error')
            else:
                flash('Invalid or expired verification code. Please try again.', 'error')

    return render_template('faculty/verify_otp.html', title='Enter Verification Code', form=form)

@auth.route('/reset_password_request', methods=['GET', 'POST'])
def reset_password_request():
    if current_user.is_authenticated:
        return redirect(url_for('faculty_main.dashboard'))
    form = PasswordResetRequestForm()
    if form.validate_on_submit():
        # The separate "Forgot Password Emails" switch also covers the faculty portal.
        from website.auth import _is_email_trigger_enabled
        if not _is_email_trigger_enabled('email_trigger_forgot_password'):
            flash("Password reset by email is currently unavailable. Please contact the administrator.", 'error')
            return render_template('faculty/reset_password_request.html', title='Reset Password', form=form)
        wait = security.send_wait('reset-faculty', form.email.data)
        if wait:
            flash(security.send_wait_message(wait), 'error')
            return render_template('faculty/reset_password_request.html', title='Reset Password', form=form), 429
        user = User.query.filter_by(email=form.email.data).first()
        if security.send_allowed('reset-faculty', form.email.data) and user:
            try:
                send_password_reset_email(user)
            except RuntimeError:                   # N-2: no SITE_URL, public host: no link is sent
                pass
        flash('Check your email for the instructions to reset your password.', 'success')
        return redirect(url_for('faculty_auth.login'))
    return render_template('faculty/reset_password_request.html', title='Reset Password', form=form)

@auth.route('/reset_password/<token>', methods=['GET', 'POST'])
def reset_password(token):
    if current_user.is_authenticated:
        return redirect(url_for('faculty_main.dashboard'))
    user = User.verify_reset_password_token(token)
    if not user:
        flash('That is an invalid or expired token.', 'error')
        return redirect(url_for('faculty_auth.reset_password_request'))
    form = PasswordResetForm()
    if form.validate_on_submit():
        user.set_password(form.password.data)
        db.session.commit()
        flash('Your password has been reset successfully!', 'success')
        return redirect(url_for('faculty_auth.login'))
    return render_template('faculty/reset_password.html', title='Reset Your Password', form=form)

@auth.route('/resend-otp', methods=['GET'])
def resend_otp():
    email = request.args.get('email')
    if not email:
        flash('Email is required to resend code.', 'error')
        return redirect(url_for('faculty_auth.login'))
    
    user = User.query.filter_by(email=email).first()

    # Round 4: one answer whether or not the address exists, and a cap on e-mails per address
    wait = security.send_wait('otp-faculty', email)
    if wait:
        flash(security.send_wait_message(wait), 'error')
        return redirect(url_for('faculty_auth.verify_otp', email=email))
    allowed = security.send_allowed('otp-faculty', email)
    if not user or user.status != 'unverified':
        flash('If an unverified account uses this address, a new code has been sent to it.', 'info')
        return redirect(url_for('faculty_auth.login'))
    if not allowed:
        flash(security.SEND_LOCKED_MESSAGE, 'error')
        return redirect(url_for('faculty_auth.verify_otp', email=email))

    send_otp_email(user)
    security.Throttle.reset(security.throttle_key('otp-faculty', user.email))

    flash('If an unverified account uses this address, a new code has been sent to it.', 'success')
    return redirect(url_for('faculty_auth.verify_otp', email=email))