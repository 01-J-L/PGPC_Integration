# app/main/routes.py

from flask import Blueprint, render_template, flash, redirect, url_for, jsonify, request, session, current_app
from flask_login import login_required, logout_user, current_user
from website import db
from website.mailer import send_message
from website.faculty.models import User, TeachingLoad, TeachingLoadTerm, SectionCurriculum, Program, Course, TimeSlot, SubstitutionRequest, Notification, SystemSetting, Section, Room, ProgramCourse, Subject, FacultyAssignment, Applicant, Grade, CurriculumVersion
from website.models import DeanProgram
from website.faculty.auth.forms import AdminAddUserForm, UserFilterForm
from website.faculty import accounts, load_notices, permissions, term as faculty_term

from website.faculty.main.forms import ScheduleForm, DeleteScheduleForm, AddTimeSlotForm, SubstitutionRequestForm, SystemSettingsForm, EditProfileForm, ProgramForm, SchoolYearAnalyticsForm, SectionGridScheduleForm, EditScheduleForm, CourseForm, CreateSectionForm, DeleteSectionForm, RoomForm, UpdateRateForm, UploadProofForm, GradingSubjectForm

from website.curriculum.service import normalize_code
from website.faculty.scheduling import (
    find_section,
    get_section_version,
    program_versions,
    save_section_version,
    subject_choices,
    resolve_subject,
    set_load_term,
    load_semester,
    load_ids_for_semester,
    semesters_by_load,
)

from website.terms import SEMESTER_LABELS, semester_number
from datetime import datetime, time, timedelta
from collections import defaultdict
from sqlalchemy import func, and_, or_, text
from sqlalchemy.orm import joinedload
from flask_mail import Message
import json
from flask import send_file, send_from_directory
import io
import re
import os
from werkzeug.utils import secure_filename

main = Blueprint('faculty_main', __name__, template_folder='templates')


@main.app_template_filter('semester_name')
def semester_name(value):
    """1 / '2' / 3 -> '1st Semester' / '2nd Semester' / 'Summer'."""
    return SEMESTER_LABELS.get(semester_number(value), 'Semester %s' % value)


@main.app_template_filter('section_display_name')
def section_display_name(section_name, program_code):
    if section_name and program_code and section_name.strip().lower().startswith(program_code.lower()):
        return section_name.strip()[len(program_code):].strip()
    return section_name


DAYS_OF_WEEK = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday"]

# Filter labels of the department dropdowns; the map itself is permissions.DEPARTMENT_PROGRAMS
DEPARTMENT_MAP = {'Dean - %s' % dept: list(codes) for dept, codes in permissions.DEPARTMENT_PROGRAMS.items()}

# 2026-12-H (CR-5): roles and program scope live in website/faculty/permissions.py
permissions.init_blueprint(main)


def is_faculty_admin():
    return current_user.is_authenticated and permissions.role_of() in permissions.ADMIN_ROLES


def can_manage_faculty_system():
    return permissions.can('schedule.manage')


def _natural_sort_key(value):
    """Split text/number pairs so 'Room 10' sorts after 'Room 9'."""
    return [int(part) if part.isdigit() else part.lower() for part in re.split(r'([0-9]+)', str(value))]


def _fix_time(t):
    """Treat midnight as 12:00 (end-of-day) instead of 00:00 on schedule grids."""
    return t.replace(hour=12) if t.hour == 0 else t


def parse_time_input(value, default=None):
    """Parse a time from either a native picker ("19:00") or a typed value.

    Accepts 24-hour and 12-hour strings so the native time pickers and any
    older/bookmarked forms both work.
    """
    if not value:
        return default
    raw = re.sub(r"\s+", " ", str(value).strip().upper().replace(".", ""))
    for fmt in ("%H:%M", "%H:%M:%S", "%I:%M %p", "%I:%M%p", "%I %p"):
        try:
            return datetime.strptime(raw, fmt).time()
        except ValueError:
            continue
    return default


def academic_term_status():
    """Return (ended, message) for the active academic term.

    The term is closed once today is past the stored school-year end date or the
    semester end date. A missing or unreadable date is treated as still open so
    a half-configured term does not lock scheduling out.
    """
    today = datetime.now().date()
    checks = (
        ('school_year_end', 'The current School Year has ended.'),
        ('semester_end_date', 'The current Semester has ended.'),
    )
    for key, message in checks:
        row = faculty_term.setting(key)
        if not row or not row.value or not row.value.strip():
            continue
        try:
            end_date = datetime.strptime(row.value.strip(), '%Y-%m-%d').date()
        except ValueError:
            continue
        if today > end_date:
            return True, message
    return False, None


def term_closed_response(endpoint='faculty_main.manage_section_schedule_hub', **values):
    """Redirect with an explanation when the active term has already ended."""
    ended, message = academic_term_status()
    if not ended:
        return None
    where = 'Enrollment, Academic Term,' if faculty_term.current()['follows'] else 'System Settings'
    flash(f'{message} Update the academic term in {where} before assigning loads.', 'error')
    return redirect(url_for(endpoint, **values))


def open_section_semester():
    """The semester of the current term, in which every active section may be scheduled (None = only as before).

    `sections` has one row per program, year and name; `semester` and `school_year` are those of its creation. Without this,
    "1A" of last term could neither be picked nor created again after the term changed."""
    now = faculty_term.current()
    return semester_number(now['current_semester']) if now['follows'] else None


def get_faculty_program_scope():
    """Program codes the signed-in manager may see (every program for the administrator)."""
    if not can_manage_faculty_system():
        return []
    scope = permissions.program_scope()
    codes = [c for (c,) in db.session.query(Program.program_code).order_by(Program.program_code).all() if c]
    return codes if scope is None else [c for c in codes if c.upper() in scope]


def department_filter_choices(all_label='All Departments'):
    """Department / program filter of the list screens, limited to the user's own programs."""
    allowed = {c.upper() for c in get_faculty_program_scope()}
    depts = [d for d, codes in DEPARTMENT_MAP.items() if {c.upper() for c in codes} & allowed]
    if not is_faculty_admin():
        depts = [d for d in depts if {c.upper() for c in DEPARTMENT_MAP[d]} <= permissions.program_scope()]
    return [('', all_label)] + [(d, d) for d in depts] + [(c, c) for c in get_faculty_program_scope()]


def department_filter_codes(selected):
    """The program codes a chosen filter stands for, never outside the user's scope."""
    allowed = get_faculty_program_scope()
    if not selected:
        return allowed
    wanted = {c.upper() for c in DEPARTMENT_MAP.get(selected, [selected])}
    return [c for c in allowed if c.upper() in wanted]


def send_schedule_update_email(faculty, schedule_details, action):
    """Sends an email to faculty about a schedule change."""
    
    if action == 'added':
        subject = 'A New Class Has Been Added to Your Schedule'
        action_text = 'A new class has been added to your teaching load:'
    elif action == 'updated':
        subject = 'Your Teaching Schedule Has Been Updated'
        action_text = 'A class in your teaching load has been updated to the following:'
    elif action == 'deleted':
        subject = 'A Class Has Been Removed From Your Schedule'
        action_text = 'The following class has been removed from your teaching load:'
    else:
        return # Do nothing if action is unknown

    try:
        msg = Message(subject,
                      recipients=[faculty.email])
        
        # Create a formatted HTML body for the email
        msg.html = render_template(
            'faculty/email/schedule_update.html', 
            faculty=faculty, 
            details=schedule_details, 
            action_text=action_text
        )
        
        send_message(msg)
    except Exception as e:
        # If email fails, flash a warning to the dean but don't crash
        flash(f"Warning: The schedule was saved, but the notification email to {faculty.email} could not be sent. Error: {e}", 'warning')


def send_substitution_notification_emails(substitution_request):
    """Emails AND creates in-app notifications for all deans and other faculty."""
    load = substitution_request.teaching_load
    
    # --- START: MODIFIED DEAN NOTIFICATION LOGIC ---
    deans = User.query.filter_by(role='dean').all()
    for dean in deans:
        # Create in-app notification for the dean
        dean_message = (f"{load.teacher.full_name} has requested a substitute for their "
                        f"{load.course_code} class on {substitution_request.date_of_absence.strftime('%B %d, %Y')}.")
        dean_notification = Notification(user_id=dean.id, message=dean_message, substitution_request_id=substitution_request.id)
        db.session.add(dean_notification)

        # Send email to the dean
        try:
            msg = Message('Faculty Substitution Request', recipients=[dean.email])
            msg.html = render_template('faculty/email/substitution_notice_dean.html', request=substitution_request, load=load)
            send_message(msg)
        except Exception as e:
            print(f"Failed to send email to dean {dean.email}: {e}")
    # --- END: MODIFIED DEAN NOTIFICATION LOGIC ---

    # --- START: MODIFIED FACULTY NOTIFICATION LOGIC ---
    other_faculty = User.query.filter(User.id != load.user_id, User.role.in_(permissions.TEACHING_ROLES), User.status == 'active').all()
    for faculty in other_faculty:
        # Create in-app notification for other faculty
        faculty_message = (f"An opportunity to substitute for {load.teacher.full_name}'s "
                           f"{load.course_code} class is available on {substitution_request.date_of_absence.strftime('%B %d, %Y')}.")
        faculty_notification = Notification(user_id=faculty.id, message=faculty_message, substitution_request_id=substitution_request.id)
        db.session.add(faculty_notification)

        # Send email to other faculty
        try:
            msg = Message('Opportunity to Substitute a Class', recipients=[faculty.email])
            msg.html = render_template('faculty/email/substitution_opportunity.html', request=substitution_request, load=load)
            send_message(msg)
        except Exception as e:
            print(f"Failed to send email to faculty {faculty.email}: {e}")
    # --- END: MODIFIED FACULTY NOTIFICATION LOGIC ---
    
    # Commit all the new Notification objects to the database at once
    db.session.commit()

@main.route('/')
@main.route('/dashboard')
@login_required
def dashboard():
    # --- School Year and Semester logic ---
    current_semester_setting = faculty_term.setting('current_semester')
    current_semester = int(current_semester_setting.value) if current_semester_setting else 1
    school_year_setting = faculty_term.setting('school_year')
    active_school_year = school_year_setting.value if school_year_setting else None

    # --- IMPROVED EXPIRATION CHECK (Checks Both) ---
    term_ended, expiration_alert = academic_term_status()
    # -----------------------------

    if can_manage_faculty_system():
        filter_form = UserFilterForm(request.args)
        
        allowed_program_codes = get_faculty_program_scope()

        if is_faculty_admin():
            # System admin outranks every dean: both department groups are available.
            department_choices = [('', 'All Departments')] + [(dept, dept) for dept in DEPARTMENT_MAP]
        else:
            # A dean (or chair): the default is every program held, combined; each one can be picked alone below.
            department_choices = [('', 'My programs (%s)' % ' + '.join(allowed_program_codes)
                                   if len(allowed_program_codes) > 1 else 'My program')]

        if allowed_program_codes:
            program_depts = db.session.query(Program.program_code)\
                                    .filter(Program.program_code.in_(allowed_program_codes))\
                                    .distinct().all()
            department_choices.extend([(dept[0], dept[0]) for dept in program_depts])
        
        filter_form.department.choices = department_choices

        selected_department = request.args.get('department', '')
        if selected_department and selected_department not in {v for v, _ in department_choices}:
            selected_department = ''                # an old link or a program no longer held: the combined view
        
        requested_program_codes = []
        if selected_department:
            if selected_department in DEPARTMENT_MAP:
                requested_program_codes = DEPARTMENT_MAP[selected_department]
            else:
                requested_program_codes = [selected_department]
        
        program_codes_to_query = [code for code in requested_program_codes if code in allowed_program_codes]

        if not selected_department:
             program_codes_to_query = allowed_program_codes

        is_aggregate_view = (not selected_department) or (selected_department in DEPARTMENT_MAP)
        base_count_query = db.session.query(User).filter(User.role == 'faculty', User.status == 'active')

        if is_aggregate_view:
            total_faculty = base_count_query.outerjoin(Program, User.program_id == Program.id).filter(
                or_(
                    Program.program_code.in_(allowed_program_codes), 
                    User.expertise_type == 'GENED',                  
                    User.expertise_type == 'Minor'                   
                )
            ).count()
        else:
            total_faculty = base_count_query.join(Program, User.program_id == Program.id).filter(
                Program.program_code.in_(program_codes_to_query)
            ).count()

        chart_faculty_query = db.session.query(User).filter(User.role == 'faculty', User.status == 'active')
        faculty_by_dept_query = chart_faculty_query.join(Program, User.program_id == Program.id)\
                                                  .with_entities(Program.program_code, func.count(User.id))\
                                                  .group_by(Program.program_code)
        
        if program_codes_to_query:
            faculty_by_dept_query = faculty_by_dept_query.filter(Program.program_code.in_(program_codes_to_query))
        else:
            faculty_by_dept_query = faculty_by_dept_query.filter(Program.program_code.in_(allowed_program_codes))

        faculty_by_dept_results = faculty_by_dept_query.order_by(func.count(User.id).desc()).all()
        dept_labels = [dept if dept else 'N/A' for dept, count in faculty_by_dept_results]
        dept_counts = [count for dept, count in faculty_by_dept_results]
        
        if is_aggregate_view:
            gened_count = db.session.query(User).filter(
                or_(User.expertise_type == 'GENED', User.expertise_type == 'Minor'),
                User.role == 'faculty', User.status == 'active'
            ).count()
            if gened_count > 0:
                dept_labels.append(permissions.EXPERTISE_LABELS["GENED"])
                dept_counts.append(gened_count)

        pending_approvals_count = User.query.filter_by(status='pending').count()
        pending_approvals_list = User.query.filter_by(status='pending').order_by(User.full_name).limit(5).all()
        
        absence_reports = 0
        recent_sub_requests = []
        if active_school_year:
            absence_reports = SubstitutionRequest.query.join(TeachingLoad, SubstitutionRequest.teaching_load_id == TeachingLoad.id)\
                                                    .filter(TeachingLoad.school_year == active_school_year, SubstitutionRequest.status != 'completed').count()
            recent_sub_requests = SubstitutionRequest.query.join(TeachingLoad, SubstitutionRequest.teaching_load_id == TeachingLoad.id)\
                                                    .filter(TeachingLoad.school_year == active_school_year).order_by(SubstitutionRequest.timestamp.desc()).limit(5).all()
        
        course_codes_in_sem = db.session.query(Course.course_code).filter(Course.semester == current_semester).distinct().scalar_subquery()
        
        base_schedule_query = TeachingLoad.query.filter(
            TeachingLoad.course_code.in_(course_codes_in_sem), 
            TeachingLoad.school_year == active_school_year,
            TeachingLoad.day.in_(DAYS_OF_WEEK),
            TeachingLoad.is_published == True 
        )

        if program_codes_to_query:
            section_filters_selected = [TeachingLoad.section.like(f"{code} %") for code in program_codes_to_query]
            base_schedule_query = base_schedule_query.filter(or_(*section_filters_selected))
        else:
            section_filters_base = [TeachingLoad.section.like(f"{code} %") for code in allowed_program_codes]
            base_schedule_query = base_schedule_query.filter(or_(*section_filters_base))

        active_schedules = base_schedule_query.count()
        
        schedules_by_day_results = base_schedule_query.with_entities(
            TeachingLoad.day, func.count(TeachingLoad.id)
        ).group_by(TeachingLoad.day).all()

        now = datetime.now()
        current_day = now.strftime('%A')
        current_time = now.time()
        
        available_faculty = []
        if now.weekday() < 6 and active_school_year:
            if is_aggregate_view:
                avail_faculty_query = db.session.query(User).outerjoin(Program, User.program_id == Program.id).filter(
                    User.role == 'faculty', User.status == 'active',
                    or_(Program.program_code.in_(allowed_program_codes), User.expertise_type == 'GENED', User.expertise_type == 'Minor')
                )
            else:
                avail_faculty_query = db.session.query(User).join(Program, User.program_id == Program.id).filter(
                    User.role == 'faculty', User.status == 'active',
                    Program.program_code.in_(program_codes_to_query)
                )
                
            all_relevant_faculty = avail_faculty_query.order_by(User.full_name).all()

            if all_relevant_faculty:
                active_faculty_ids = [f.id for f in all_relevant_faculty]
                busy_faculty_ids_query = db.session.query(TeachingLoad.user_id).filter(
                    TeachingLoad.user_id.in_(active_faculty_ids), TeachingLoad.day == current_day,
                    TeachingLoad.time_start <= current_time, TeachingLoad.time_end > current_time,
                    TeachingLoad.course_code.in_(course_codes_in_sem),
                    TeachingLoad.school_year == active_school_year
                ).distinct()
                busy_ids = {id for id, in busy_faculty_ids_query.all()}
                available_faculty = [f for f in all_relevant_faculty if f.id not in busy_ids]

        schedules_by_day_map = dict(schedules_by_day_results)
        day_labels = DAYS_OF_WEEK
        day_counts = [schedules_by_day_map.get(day, 0) for day in day_labels]

        chart_data = {'dept_labels': dept_labels, 'dept_counts': dept_counts, 'day_labels': day_labels, 'day_counts': day_counts}
        filter_form.department.data = selected_department
        # --- END DEAN LOGIC ---

        return render_template('faculty/dashboard.html', 
                               title='Dashboard', 
                               expiration_alert=expiration_alert, # <--- PASSED HERE
                               total_faculty=total_faculty, 
                               pending_approvals=pending_approvals_count, 
                               active_schedules=active_schedules, 
                               absence_reports=absence_reports, 
                               pending_approvals_list=pending_approvals_list, 
                               recent_sub_requests=recent_sub_requests, 
                               available_faculty=available_faculty, 
                               current_time_str=now.strftime('%I:%M %p'), 
                               chart_data=chart_data, 
                               filter_form=filter_form, 
                               selected_department=selected_department)
    
    else: # Faculty view
        course_codes_in_sem = db.session.query(Course.course_code).filter(Course.semester == current_semester).distinct().scalar_subquery()
        total_classes = db.session.query(func.count(TeachingLoad.id)).filter(
            TeachingLoad.user_id == current_user.id, 
            TeachingLoad.course_code.in_(course_codes_in_sem),
            TeachingLoad.school_year == active_school_year,
            TeachingLoad.is_published == True
        ).scalar() or 0
        course_units_subquery = db.session.query(Course.course_code, func.avg(Course.units).label('units')).filter(Course.semester == current_semester).group_by(Course.course_code).subquery()
        total_units_query = db.session.query(func.sum(course_units_subquery.c.units))\
                                    .select_from(TeachingLoad)\
                                    .join(course_units_subquery, TeachingLoad.course_code == course_units_subquery.c.course_code)\
                                    .filter(TeachingLoad.user_id == current_user.id, TeachingLoad.school_year == active_school_year, TeachingLoad.is_published == True).scalar()
        total_units = float(total_units_query) if total_units_query is not None else 0.0

        # Subjects the grading admin assigned to this faculty for the current
        # semester that are not already part of a scheduled teaching load, so
        # assigning a subject is reflected here instead of showing 0/0.
        scheduled_course_codes = {code for code, in db.session.query(TeachingLoad.course_code).filter(
            TeachingLoad.user_id == current_user.id,
            TeachingLoad.school_year == active_school_year,
            TeachingLoad.is_published == True
        ).all()}
        assigned_subjects = db.session.query(Subject).join(
            FacultyAssignment, FacultyAssignment.subject_id == Subject.id
        ).filter(
            FacultyAssignment.faculty_id == grading_faculty_id(),
            Subject.semester == current_semester
        ).all()
        extra_subjects = [s for s in assigned_subjects if s.subject_code not in scheduled_course_codes]
        total_classes += len(extra_subjects)
        total_units += sum(float(s.units or 0) for s in extra_subjects)
        pending_sub_requests = 0
        if active_school_year:
            pending_sub_requests = Notification.query.join(SubstitutionRequest, Notification.substitution_request_id == SubstitutionRequest.id)\
                                                    .join(TeachingLoad, SubstitutionRequest.teaching_load_id == TeachingLoad.id)\
                                                    .filter(Notification.user_id == current_user.id, Notification.is_read == False, 
                                                            TeachingLoad.school_year == active_school_year).count()
        today_schedule_data = []
        now = datetime.now()
        current_day = now.strftime('%A') 
        if now.weekday() < 6 and active_school_year:
            today_schedules_query = db.session.query(TeachingLoad).filter(
                TeachingLoad.user_id == current_user.id, 
                TeachingLoad.day == current_day, 
                TeachingLoad.course_code.in_(course_codes_in_sem),
                TeachingLoad.school_year == active_school_year,
                TeachingLoad.is_published == True
            ).order_by(TeachingLoad.time_start).all()
            today_schedule_data = [{'time': f"{load.time_start.strftime('%I:%M %p')} - {load.time_end.strftime('%I:%M %p')}", 'course': load.course_code, 'section': load.section, 'room': load.room} for load in today_schedules_query]
            
        return render_template('faculty/dashboard.html', 
                               title='Dashboard', 
                               expiration_alert=expiration_alert, 
                               total_classes=total_classes, 
                               total_units=int(total_units), 
                               pending_sub_requests=pending_sub_requests, 
                               today_schedule=today_schedule_data)
    
@main.route('/users', methods=['GET', 'POST'])
@login_required
def user_management():

    add_user_form = AdminAddUserForm()
    filter_form = UserFilterForm(request.args)

    all_programs = Program.query.order_by(Program.program_code).all()
    add_user_form.program.choices = [(p.id, p.program_code) for p in all_programs]
    filter_form.department.choices = department_filter_choices()

    # --- HANDLE USER CREATION (POST) ---
    if request.method == 'POST' and not add_user_form.validate():
        for errors in add_user_form.errors.values():
            flash(errors[0], 'error')
        return redirect(url_for('faculty_main.user_management'))
    if request.method == 'POST':
        role = add_user_form.role.data
        username = (add_user_form.username.data or '').strip() or None
        try:
            if User.query.filter_by(email=add_user_form.email.data).first():
                raise accounts.AccountError('This email is already registered.')
            if username and User.query.filter_by(username=username).first():
                raise accounts.AccountError('This admin username is already taken.')
            if role == permissions.DEAN and not username:
                raise accounts.AccountError('Admin Username is required when creating a new Dean.')
            expertise = add_user_form.expertise_type.data or None
            program = add_user_form.program.data
            if role == permissions.TEACHER:
                if expertise == 'PROFED' and not program:
                    raise accounts.AccountError('You must select a program for a Professional Subject Teacher.')
                if expertise != 'PROFED':
                    program = None                     # GENED teachers do not belong to one program
            elif role == permissions.CHAIR:
                expertise = 'PROFED'
            held = _held_programs_from_form() if role == permissions.DEAN else []
            department, program_id = accounts.role_fields(role, add_user_form.department.data, program, held)
            new_user = User(full_name=add_user_form.full_name.data, email=add_user_form.email.data, role=role,
                            status='active', system='faculty', username=username, department=department,
                            program_id=program_id, expertise_type=expertise if role != permissions.DEAN else None)
            new_user.set_password(add_user_form.password.data)
            db.session.add(new_user)
            db.session.flush()
            accounts.set_held_programs(new_user, held)
            accounts._audit('faculty_account_add', accounts.actor_from(current_user), new_user, {})
            db.session.commit()
            flash(f'User "{new_user.full_name}" has been created successfully.', 'success')
        except accounts.AccountError as e:
            db.session.rollback()
            flash(str(e), 'error')
        return redirect(url_for('faculty_main.user_management'))

    # --- HANDLE FILTERING AND LIST DISPLAY (GET) ---
    if 'department' in request.args:
        selected_department = request.args.get('department')
        session['selected_department_users'] = selected_department
    elif 'reset' in request.args or 'clear' in request.args:
        session.pop('selected_department_users', None)
        return redirect(url_for('faculty_main.user_management'))
    else:
        selected_department = session.get('selected_department_users', '') 
    
    # Dean, Program Chair and Teacher only: enrollment staff never appear here
    query = accounts.managed_query().outerjoin(Program, User.program_id == Program.id)

    role_filter = filter_form.role.data
    dept_filter = selected_department

    if role_filter:
        query = query.filter(User.role == role_filter)

    if dept_filter:
        dept_conditions = []

        if role_filter not in ('dean', 'program_chair'):
            # Include GENED and Minor in filters if specific program isn't strictly required by logic, 
            # or adjust based on your preference. Usually generic filters include generic faculty.
            dept_conditions.append(User.expertise_type == 'GENED') 
            dept_conditions.append(User.expertise_type == 'Minor') # Legacy support

        if dept_filter in DEPARTMENT_MAP:
            # If filtering by a Dean's Department (e.g., "Dean - CCBA")
            program_codes = DEPARTMENT_MAP[dept_filter]
            dean_department_key = dept_filter.split(' - ')[1]
            
            if role_filter in (None, '', 'dean'):
                dept_conditions.append(and_(User.role == 'dean', User.department == dean_department_key))
                dept_conditions.append(and_(User.role == 'dean', _holds_any(program_codes)))
            if role_filter in (None, '', 'program_chair'):
                dept_conditions.append(and_(User.role == 'program_chair', Program.program_code.in_(program_codes)))
            
            if role_filter != 'dean':
                # Include PROFEDs belonging to programs under this Dean
                dept_conditions.append(and_(
                    or_(User.expertise_type == 'PROFED', User.expertise_type == 'Major'), 
                    Program.program_code.in_(program_codes)
                ))
        
        else:
            # If filtering by a specific Program (e.g., "BSCS")
            if role_filter in (None, '', 'dean'):
                dept_conditions.append(and_(User.role == 'dean', _holds_any([dept_filter])))
            if role_filter != 'dean':
                dept_conditions.append(and_(
                    or_(User.expertise_type == 'PROFED', User.expertise_type == 'Major', User.role == 'program_chair'),
                    Program.program_code == dept_filter
                ))

        if dept_conditions:
            query = query.filter(or_(*dept_conditions))
        else:
            # If filter exists but matches nothing valid
            query = query.filter(False)
            
    user_list = query.order_by(User.role.desc(), User.full_name).all()

    held_by_user, held_ids_by_user = {}, {}
    for row in (DeanProgram.query.join(Program, DeanProgram.program_id == Program.id)
                .filter(DeanProgram.user_id.in_([u.id for u in user_list] or [0])).order_by(Program.program_code).all()):
        held_by_user.setdefault(row.user_id, []).append(row.program.program_code)
        held_ids_by_user.setdefault(row.user_id, []).append(row.program_id)

    filter_form.department.data = selected_department

    return render_template('faculty/user_management.html', title='User Management', user_list=user_list, form=add_user_form, filter_form=filter_form,
                           programs=all_programs, role_choices=accounts.ROLE_CHOICES,
                           departments=list(permissions.DEPARTMENT_PROGRAMS),
                           held_by_user=held_by_user, held_ids_by_user=held_ids_by_user,
                           has_history=accounts.ids_with_history([u.id for u in user_list]))

def scheduling_faculty_list(selected_department=''):
    """The teachers the scheduling page lists for a department filter ('' = the user's own scope)."""
    program_codes_to_query = department_filter_codes(selected_department)

    # --- 1. GET GENED FACULTY (Visible to Everyone) ---
    # Includes 'GENED' (New) and 'Minor' (Old)
    gened_faculty = User.query.filter(
        User.role == 'faculty', 
        User.status == 'active', 
        or_(User.expertise_type == 'GENED', User.expertise_type == 'Minor')
    ).all()

    # --- 2. GET PROFED FACULTY (Filtered by Department) ---
    # Includes 'PROFED' (New) and 'Major' (Old)
    profed_faculty_query = User.query.filter(
        User.role == 'faculty', 
        User.status == 'active', 
        or_(User.expertise_type == 'PROFED', User.expertise_type == 'Major')
    )
    
    # Apply Department/Program Filter
    profed_faculty_query = profed_faculty_query.join(Program, User.program_id == Program.id)\
                                             .filter(Program.program_code.in_(program_codes_to_query or ['']))

    profed_faculty = profed_faculty_query.all()
    if is_faculty_admin() and not selected_department:      # teachers whose program is not set yet
        profed_faculty += User.query.filter(User.role == 'faculty', User.status == 'active', User.program_id.is_(None),
                                            or_(User.expertise_type == 'PROFED', User.expertise_type == 'Major')).all()

    # 2026-12-H (CR-5): deans and program chairs may teach too
    leaders = User.query.filter(User.role.in_((permissions.DEAN, permissions.CHAIR)), User.status == 'active').all()
    wanted = {c.upper() for c in program_codes_to_query}
    profed_faculty += [u for u in leaders if permissions.program_scope(u) & wanted]

    # --- 3. COMBINE & SORT ---
    # Use a dictionary to remove duplicates if a user accidentally appears in both lists
    all_faculty_map = {user.id: user for user in gened_faculty + profed_faculty}
    return sorted(all_faculty_map.values(), key=lambda x: x.full_name)


@main.route('/scheduling')
@login_required
def scheduling():
    # View only, one teacher at a time; classes are added on the section pages or imported from a load file
    filter_form = UserFilterForm(request.args)
    filter_form.department.choices = department_filter_choices()
    selected_department = request.args.get('department', '')
    faculty_list = scheduling_faculty_list(selected_department)
    filter_form.department.data = selected_department
    
    term_ended, term_ended_message = academic_term_status()
    from website.faculty import scheduling as faculty_scheduling
    school_year, semester = _active_term()
    clashes = [c for c in faculty_scheduling.find_conflicts(school_year, semester)
               if permissions.label_in_scope(c['a'].section) or permissions.label_in_scope(c['b'].section)]
    return render_template('faculty/scheduling_hub.html', title='Select Faculty to Schedule', faculty_list=faculty_list, filter_form=filter_form, selected_department=selected_department, term_ended=term_ended, term_ended_message=term_ended_message,
                           conflicts=_conflict_rows(clashes, semester))

def _conflict_rows(conflicts, semester, here=None):
    """Display rows of scheduling.find_conflicts(): text and a link to each other section's page."""
    from website.faculty import scheduling as faculty_scheduling
    programs = {(p.program_code or '').upper(): p for p in Program.query.all() if p.program_code}

    def link(label):
        words = (label or '').split()
        program = programs.get(words[0].upper()) if words else None
        if program is None or len(words) < 2:
            return None
        return url_for('faculty_main.section_schedule_grid', program_id=program.id,
                       section_name=' '.join(words[1:]), semester=semester)

    def describe(load):
        who = (load.teacher.full_name or '').strip() if load.teacher else 'no teacher'
        return '%s %s, %s-%s, %s' % (load.course_code, load.section, show_time(load.time_start),
                                     show_time(load.time_end), who)

    rows = []
    for c in conflicts:
        a, b = c['a'], c['b']
        if here and (b.section or '').upper() == here.upper() and (a.section or '').upper() != here.upper():
            a, b = b, a                               # this section's class first
        rows.append({'day': c['day'], 'time': '%s-%s' % (show_time(c['start']), show_time(c['end'])),
                     'what': ' and '.join(c['reasons']), 'a': describe(a), 'b': describe(b),
                     'a_link': link(a.section), 'b_link': link(b.section),
                     'same_section': (a.section or '').upper() == (b.section or '').upper()})
    return rows


def show_time(t):
    return t.strftime('%I:%M %p').lstrip('0') if t else ''


def _active_term():
    """(school year, semester) of the active term, or (None, None)."""
    year = faculty_term.setting('school_year')
    sem = faculty_term.setting('current_semester')
    school_year = year.value.strip() if year and year.value else None
    semester = int(sem.value) if sem and str(sem.value).strip().isdigit() else None
    return school_year, semester


@main.route('/scheduling/import', methods=['GET', 'POST'])
@login_required
def import_faculty_loads():
    """Upload a "Summary of Faculty Loading" .docx, check every row, then save it in one go."""
    from website.faculty import load_import
    school_year, semester = _active_term()
    if not school_year or not semester:
        flash('Set the active school year and semester first.', 'error')
        return redirect(url_for('faculty_main.scheduling'))
    blocked = term_closed_response('faculty_main.scheduling')
    if blocked:
        return blocked
    context = {'title': 'Import Faculty Loads', 'school_year': school_year, 'semester': semester,
               'term_label': '%s, %s' % (SEMESTER_LABELS.get(semester, 'Semester %s' % semester), school_year)}
    if request.method == 'GET':
        return render_template('faculty/load_import.html', **context)

    step = request.form.get('step', 'preview')
    try:
        if step == 'preview':
            upload = request.files.get('load_file')
            if upload is None or not upload.filename:
                flash('Choose the load file (.docx) to upload.', 'error')
                return render_template('faculty/load_import.html', **context)
            if not upload.filename.lower().endswith('.docx'):
                flash('Only Word files (.docx) can be imported. Save the file as .docx first.', 'error')
                return render_template('faculty/load_import.html', **context)
            parsed = load_import.read_docx(io.BytesIO(upload.read()))
            parsed['filename'] = secure_filename(upload.filename) or 'load file'
        else:
            parsed = load_import.unsign(request.form.get('token'))
        chosen = {k[len('teacher_'):]: v for k, v in request.form.items() if k.startswith('teacher_') and v}
        curriculum_choice = {k[len('curriculum_'):].replace('_', ':'): v for k, v in request.form.items()
                             if k.startswith('curriculum_') and v}
        result = load_import.preview(parsed, school_year, semester, chosen=chosen, in_scope=permissions.label_in_scope,
                                     curriculum_choice=curriculum_choice)

        if step == 'confirm':
            counts = load_import.apply(result, school_year, semester,
                                       create_missing=bool(request.form.get('create_missing')),
                                       allow_conflicts=bool(request.form.get('allow_conflicts')))
            flash('Imported %(loads)d class meetings and %(duties)d consultation/advising/other entries for %(teachers)d '
                  'teachers (%(removed)d earlier classes replaced; %(sections)d sections and %(rooms)d rooms created; '
                  'curriculum set on %(curricula)d sections). '
                  'The classes are drafts: open each section on the Section Schedule page and click "Save & Notify '
                  'Faculty" to publish them.' % counts, 'success')
            return redirect(url_for('faculty_main.scheduling'))
    except load_import.ImportError_ as e:
        flash(str(e), 'error')
        if step == 'preview' or 'result' not in locals():
            return render_template('faculty/load_import.html', **context)
    return render_template('faculty/load_import.html', result=result, token=load_import.sign(parsed), parsed=parsed,
                           chosen=chosen, teachers=load_import.teacher_choices(),
                           create_missing=bool(request.form.get('create_missing')),
                           allow_conflicts=bool(request.form.get('allow_conflicts')),
                           show_hm=load_import.show_hm, **context)


def _export_people(faculty_id, department):
    if faculty_id:
        return [User.query.get_or_404(faculty_id)]
    return scheduling_faculty_list(department or '')


@main.route('/scheduling/export', methods=['GET'])
@login_required
def export_faculty_loads_page():
    from website.faculty import load_export
    school_year, semester = _active_term()
    filter_form = UserFilterForm(request.args)
    filter_form.department.choices = department_filter_choices()
    return render_template('faculty/load_export.html', title='Export Faculty Loads', signers=load_export.default_signatories(),
                           faculty_list=scheduling_faculty_list(request.args.get('department', '')),
                           departments=filter_form.department.choices, selected_department=request.args.get('department', ''),
                           term_label=load_export.term_label(school_year, semester) if school_year and semester else '')


@main.route('/scheduling/export/<fmt>', methods=['GET', 'POST'])
@login_required
def export_faculty_loads(fmt):
    """The Summary of Faculty Loading of one teacher (faculty_id) or of everyone listed, as .docx or a print page."""
    from website.faculty import load_export
    if fmt not in ('docx', 'print'):
        return redirect(url_for('faculty_main.export_faculty_loads_page'))
    school_year, semester = _active_term()
    if not school_year or not semester:
        flash('Set the active school year and semester first.', 'error')
        return redirect(url_for('faculty_main.scheduling'))
    values = request.form if request.method == 'POST' else request.args
    signers = load_export.default_signatories()
    if request.method == 'POST':
        signers = {k: (values.get(k) or '').strip() for k in load_export.SIGN_KEYS}
        if values.get('remember'):
            load_export.save_signatories(signers)
    people = _export_people(values.get('faculty_id', type=int), values.get('department'))
    units = load_export._Units()
    sheets = [load_export.sheet_for(u, school_year, semester, units) for u in people]
    if not values.get('faculty_id'):
        sheets = [sh for sh in sheets if sh['rows']]          # "all faculty": only those with a load
    if not sheets:
        flash('No loads to export for the active term.', 'info')
        return redirect(url_for('faculty_main.export_faculty_loads_page'))
    if fmt == 'print':
        return render_template('faculty/load_sheets_print.html', sheets=sheets, signers=signers,
                               term_label=load_export.term_label(school_year, semester))
    data = load_export.build_docx(sheets, school_year, semester, signers)
    name = ('Faculty-Loading-%s.docx' % re.sub(r'[^A-Za-z0-9]+', '-', sheets[0]['name']).strip('-')
            if len(sheets) == 1 else 'Summary-of-Faculty-Loading-%s-Sem%s.docx' % (school_year, semester))
    return send_file(io.BytesIO(data), as_attachment=True, download_name=name,
                     mimetype='application/vnd.openxmlformats-officedocument.wordprocessingml.document')


@main.route('/schedule-grid/<int:faculty_id>/sem/<int:semester>', methods=['GET', 'POST'])
@login_required
def schedule_grid(faculty_id, semester):
        
    faculty_member = User.query.get_or_404(faculty_id)
    # View only: classes are added and changed on the section schedule pages, or imported from a load file
    if request.method == 'POST':
        flash('This page is view-only. Add or change classes on the Section Schedule page, or import a load file.', 'info')
        return redirect(url_for('faculty_main.schedule_grid', faculty_id=faculty_id, semester=semester))
    schedule_id_to_edit = None
    schedule_to_edit = None
    
    form = ScheduleForm()
    
    # Settings
    school_year_setting = faculty_term.setting('school_year')
    active_school_year = school_year_setting.value.strip() if school_year_setting and school_year_setting.value else None
    
    # 1. Load Rooms (Force reload to prevent empty choices)
    all_rooms = Room.query.order_by(Room.room_name).all()
    form.room.choices = [(r.room_name, r.room_name) for r in all_rooms]
    if not form.room.choices:
        form.room.choices = [('', 'No Rooms Created')]

    # Pre-populate Form for POST checks
    if schedule_to_edit and request.method == 'GET':
        form = ScheduleForm(obj=schedule_to_edit)
        form.time_start.data = schedule_to_edit.time_start.strftime('%I:%M %p')
        form.time_end.data = schedule_to_edit.time_end.strftime('%I:%M %p')
        form.room.data = schedule_to_edit.room
        
        # We don't set form.program/course/section here for the UI anymore, 
        # we handle that via the 'edit_data' variable sent to JavaScript below.
        # But we need to set valid choices for validation to pass if user submits immediately.
        current_section_name = schedule_to_edit.section
        form.section.choices = [(current_section_name, current_section_name)]
        form.section.data = current_section_name

    if not schedule_to_edit and request.method == 'GET' and not form.program.data:
        # Check if faculty has a specific program assigned (PROFED/Major)
        if faculty_member.program_id:
            # Verify this program has courses in this semester to avoid errors
            has_courses = Program.query.filter(Program.id == faculty_member.program_id, Program.courses.any(Course.semester == semester)).first()
            if has_courses:
                form.program.data = has_courses

    # --- DYNAMIC CHOICES (FIXED) ---
    # We allow ALL programs to be selected. 
    # This prevents the issue where "BSCS" (ID 4) is hidden because the faculty is "General Ed".
    program_query = Program.query.filter(Program.courses.any(Course.semester == semester),
                                         Program.program_code.in_(get_faculty_program_scope() or ['']))
    form.program.query = program_query.order_by(Program.program_code)

    # Dynamic choices update on POST
    if request.method == 'POST' and form.program.data:
        form.course.choices = [(c.id, f"{c.course_code} - {c.course_description}") for c in Course.query.filter_by(program_id=form.program.data.id, semester=semester).order_by(Course.course_code).all()]
        if active_school_year:
            # We fetch all sections for validation purposes
            potential_sections = Section.query.filter_by(program_id=form.program.data.id, semester=semester).all()
            form.section.choices = [(s.name, s.name) for s in potential_sections]

    # Handlers
    delete_form = DeleteScheduleForm()
    time_slot_form = AddTimeSlotForm()

    if 'add_time_slot_submit' in request.form:
        return redirect(url_for('faculty_main.schedule_grid', faculty_id=faculty_id, semester=semester))

    if 'add_schedule_submit' in request.form:
        blocked = term_closed_response(
            'faculty_main.schedule_grid', faculty_id=faculty_id, semester=semester)
        if blocked:
            return blocked
        if hasattr(form, 'faculty'): del form.faculty
        # We skip validating choices for dynamic fields strictly because JS modifies them
        form.course.choices = [(form.course.data, 'selected')] 
        form.section.choices = [(form.section.data, 'selected')]

        if form.validate():
            if not active_school_year:
                flash('Error: Active school year not set.', 'error')
                return redirect(url_for('faculty_main.schedule_grid', faculty_id=faculty_id, semester=semester))
            try:
                t_start_str = form.time_start.data.strip(); t_end_str = form.time_end.data.strip()
                if len(t_start_str.split(':')[0]) == 1: t_start_str = "0" + t_start_str
                if len(t_end_str.split(':')[0]) == 1: t_end_str = "0" + t_end_str
                time_start = datetime.strptime(t_start_str, '%I:%M %p').time()
                time_end = datetime.strptime(t_end_str, '%I:%M %p').time()
            except:
                flash('Invalid time format.', 'error')
                return redirect(url_for('faculty_main.schedule_grid', faculty_id=faculty_id, semester=semester))

            permissions.require_program(form.program.data)
            if schedule_to_edit is not None:
                permissions.require_label(schedule_to_edit.section)
            schedule = schedule_to_edit or TeachingLoad(teacher=faculty_member)
            selected_course = Course.query.get(form.course.data)
            
            # Construct Full Section Name
            # If the user selected a Program (e.g. BSCS) and a section (e.g. 2A), 
            # we combine them -> "BSCS 2A" unless it already contains it.
            raw_section = form.section.data
            prog_code = form.program.data.program_code
            if raw_section.startswith(prog_code):
                 full_section_name = raw_section
            else:
                 full_section_name = f"{prog_code} {raw_section}"

            # Conflict Checking
            conflicts = []
            semester_ids = load_ids_for_semester(semester)
            # 1. Faculty Conflict
            f_conf = TeachingLoad.query.filter(
                TeachingLoad.user_id == faculty_id,
                TeachingLoad.id.in_(semester_ids),
                TeachingLoad.day == form.day.data, TeachingLoad.time_start < time_end, TeachingLoad.time_end > time_start, 
                TeachingLoad.school_year == active_school_year
            )
            if schedule_to_edit: f_conf = f_conf.filter(TeachingLoad.id != schedule_to_edit.id)
            if f_conf.first(): conflicts.append(f"Faculty {faculty_member.full_name} has a class.")

            # 2. Section Conflict
            s_conf = db.session.query(TeachingLoad).filter(
                TeachingLoad.section == full_section_name, TeachingLoad.day == form.day.data,
                TeachingLoad.time_start < time_end, TeachingLoad.time_end > time_start,
                TeachingLoad.id.in_(semester_ids), TeachingLoad.school_year == active_school_year
            )
            if schedule_to_edit: s_conf = s_conf.filter(TeachingLoad.id != schedule_to_edit.id)
            if s_conf.first(): conflicts.append(f"Section {full_section_name} has a class.")

            # 3. Room Conflict
            r_conf = TeachingLoad.query.filter(
                TeachingLoad.room == form.room.data, TeachingLoad.id.in_(semester_ids), 
                TeachingLoad.day == form.day.data, TeachingLoad.time_start < time_end, TeachingLoad.time_end > time_start, 
                TeachingLoad.school_year == active_school_year
            )
            if schedule_to_edit: r_conf = r_conf.filter(TeachingLoad.id != schedule_to_edit.id)
            if r_conf.first(): conflicts.append(f"Room {form.room.data} is booked.")

            if conflicts:
                flash(" | ".join(conflicts), 'error')
            else:
                notices = load_notices.Notices(current_user.id)                      # 2026-12-I (3.6)
                before = load_notices.snapshot(schedule, semester) if schedule_to_edit else None
                schedule.section = full_section_name
                schedule.course_code = selected_course.course_code
                schedule.course_description = selected_course.course_description
                schedule.day = form.day.data
                schedule.time_start = time_start
                schedule.time_end = time_end
                schedule.room = form.room.data
                schedule.school_year = active_school_year
                if not schedule_to_edit: db.session.add(schedule)
                db.session.flush()
                # Record the term so the semester filters (conflicts, grids,
                # faculty schedule) do not depend on the legacy course row.
                set_load_term(schedule, semester, None)
                notices.add(before, load_notices.snapshot(schedule, semester))
                notices.store()
                db.session.commit()
                notices.deliver()
                flash('Schedule saved successfully.', 'success')

            return redirect(url_for('faculty_main.schedule_grid', faculty_id=faculty_id, semester=semester))
        else:
            for f, e in form.errors.items(): flash(f"{f}: {e[0]}", 'error')

    # --- GAP-MERGING WATERFALL LOGIC (Same as before) ---
    schedules = []
    if active_school_year:
        schedules = db.session.query(TeachingLoad)\
            .filter(
                TeachingLoad.user_id == faculty_id, 
                TeachingLoad.id.in_(load_ids_for_semester(semester)),
                TeachingLoad.school_year == active_school_year
            ).all()

    pending_lookup = {req.teaching_load_id: req for req in SubstitutionRequest.query.filter_by(original_teacher_id=faculty_id, status='pending').all()}
    schedules_by_day = defaultdict(list)
    for s in schedules: 
        schedules_by_day[s.day].append({'schedule': s, 'has_pending_request': s.id in pending_lookup})

    schedule_grid_data = []
    today_date = datetime.now().date()
    current_time = datetime.combine(today_date, datetime.strptime("07:00", "%H:%M").time())
    limit_time = datetime.combine(today_date, datetime.strptime("17:30", "%H:%M").time())
    if schedules:
        max_sched_end = max(s.time_end for s in schedules)
        max_sched_end_dt = datetime.combine(today_date, max_sched_end)
        if max_sched_end_dt > limit_time: limit_time = max_sched_end_dt

    while current_time < limit_time:
        row_start = current_time
        next_hard_stop = None
        has_class_starting_now = False
        for day in DAYS_OF_WEEK:
            for item in schedules_by_day[day]:
                s_start = datetime.combine(today_date, item['schedule'].time_start)
                if s_start == row_start: has_class_starting_now = True
                elif s_start > row_start: 
                    if next_hard_stop is None or s_start < next_hard_stop: next_hard_stop = s_start
        row_end = row_start + timedelta(minutes=30)
        if not has_class_starting_now and next_hard_stop:
            gap_minutes = (next_hard_stop - row_start).total_seconds() / 60
            if gap_minutes <= 120: row_end = next_hard_stop
        
        row_days = []
        max_end_found = row_end 
        for day in DAYS_OF_WEEK:
            found = None
            for item in schedules_by_day[day]:
                sched_start = datetime.combine(today_date, item['schedule'].time_start)
                sched_end = datetime.combine(today_date, item['schedule'].time_end)
                if sched_start == row_start:
                    found = item
                    if sched_end > max_end_found: max_end_found = sched_end
                    break
            row_days.append(found)
        row_end = max_end_found
        
        class VirtualSlot:
            def __init__(self, s, e):
                self.id = 0; self.is_default = True; self.start_time = s.time(); self.end_time = e.time()
        
        schedule_grid_data.append({
            'slot': VirtualSlot(row_start, row_end),
            'display_time': f"{row_start.strftime('%I:%M').lstrip('0')} - {row_end.strftime('%I:%M %p').lstrip('0')}", 
            'form_start': row_start.strftime('%I:%M %p'),
            'form_end': row_end.strftime('%I:%M %p'),
            'days': row_days
        })
        current_time = row_end

    # --- PREPARE DATA FOR JAVASCRIPT EDIT MODAL (CORRECTED) ---
    edit_data = {}
    if schedule_to_edit:
        full_section = schedule_to_edit.section.strip()
        
        # 1. Determine Program
        found_program = None
        course_obj = Course.query.filter_by(course_code=schedule_to_edit.course_code).first()
        if course_obj and course_obj.program:
            found_program = course_obj.program
        
        if not found_program:
            all_programs = Program.query.all()
            all_programs = [p for p in all_programs if (p.program_code or '').strip()]
            all_programs.sort(key=lambda x: len(x.program_code), reverse=True)
            for prog in all_programs:
                if full_section.startswith(prog.program_code):
                    found_program = prog
                    break

        # 2. Identify Course Info
        course_id = course_obj.id if course_obj else ''
        course_text = f"{course_obj.course_code} - {course_obj.course_description}" if course_obj else ''

        # 3. Explicitly Pass Room and Section
        # This fixes the issue where room/section might be missing in the form object
        section_name = full_section
        room_name = schedule_to_edit.room.strip() if schedule_to_edit.room else ""

        edit_data = {
            'program_id': found_program.id if found_program else '',
            'course_id': course_id,
            'course_text': course_text,
            'section': section_name,
            'room': room_name  # <--- EXPLICIT ROOM PASSING
        }
        print(f"DEBUG: Edit Data Final: {edit_data}")

    # Ensure rooms are never empty
    all_rooms_refresh = Room.query.order_by(Room.room_name).all()
    form.room.choices = [(r.room_name, r.room_name) for r in all_rooms_refresh]
    if not form.room.choices: form.room.choices = [('', 'No Rooms Created')]

    term_ended, term_ended_message = academic_term_status()

    from website.faculty import load_export
    duties = load_export.duties_for(faculty_member.id, active_school_year, semester) if active_school_year else []
    return render_template('faculty/schedule_grid.html', title=f"Schedule of {faculty_member.full_name}",
                           read_only=True, duties=duties, 
                           faculty=faculty_member, semester=semester, time_slots=[], 
                           days=DAYS_OF_WEEK, schedule_grid=schedule_grid_data, form=form, 
                           time_slot_form=time_slot_form, delete_form=delete_form, 
                           editing_schedule_id=schedule_id_to_edit,
                           edit_data=edit_data,
                           faculty_program_id=faculty_member.program_id if faculty_member.program_id else '',
                           term_ended=term_ended,
                           term_ended_message=term_ended_message)


def _print_day_rows(schedules, days):
    """The printed section schedule: each day column lists its own classes from morning to evening.

    There is no shared time column, so a class is never cut into pieces by other days' times: a class is one
    box with its own time and the instructor right below. Back-to-back meetings of the same class (same
    subject, teacher and room) on a day are one box. Returns rows of cells, one cell per day (None when that
    day has fewer classes): {'s': the first meeting, 'time': "1:00 - 4:00 PM"}.
    """
    def label(start, end):
        return '%s - %s' % (start.strftime('%I:%M').lstrip('0'), end.strftime('%I:%M %p').lstrip('0'))

    columns = []
    for day in days:
        boxes = []
        for s in sorted((x for x in schedules if x.day == day and x.time_start and x.time_end),
                        key=lambda x: (_fix_time(x.time_start), _fix_time(x.time_end))):
            start, end = _fix_time(s.time_start), _fix_time(s.time_end)
            last = boxes[-1] if boxes else None
            if (last and last['end'] == start and last['s'].course_code == s.course_code
                    and last['s'].user_id == s.user_id and (last['s'].room or '') == (s.room or '')):
                last['end'] = end
            else:
                boxes.append({'s': s, 'start': start, 'end': end})
        for box in boxes:
            box['time'] = label(box['start'], box['end'])
        columns.append(boxes)
    height = max((len(c) for c in columns), default=0)
    return [[c[i] if i < len(c) else None for c in columns] for i in range(height)]


@main.route('/section-grid/prog<program_id>/sec<section_name>/sem<int:semester>', methods=['GET', 'POST'])
@login_required
def section_schedule_grid(program_id, section_name, semester):

    # --- 1. SETUP VARIABLES ---
    program = Program.query.get_or_404(program_id)
    permissions.require_program(program)
    # Sections created by the admin "Manage Sections" page store their name with
    # the program code prefix (e.g. "bscs 1A"). Strip it so the grid uses the
    # same "<program_code> <name>" convention (e.g. "BSCS 1A").
    if section_name.lower().startswith(program.program_code.lower()):
        section_name = section_name[len(program.program_code):].strip()
    full_section_name = f"{program.program_code} {section_name}"
    
    school_year_setting = faculty_term.setting('school_year')
    current_school_year = school_year_setting.value.strip() if school_year_setting and school_year_setting.value else None

    # Which curriculum this section is scheduled under. A program can have
    # several active versions (new freshmen vs. older batches), so the choice
    # is kept per section and can be changed from the page header.
    section_obj = find_section(program_id, section_name)
    curriculum_versions = program_versions(program_id)
    selected_curriculum = get_section_version(
        section_obj, program_id, request.args.get('curriculum'))
    if request.method == 'GET' and request.args.get('curriculum') and selected_curriculum is not None:
        save_section_version(section_obj, selected_curriculum, current_user.full_name)

    section_year = None
    try: section_year = int(section_name[0])
    except: pass
    if section_year is None and section_obj is not None and section_obj.year_level:
        year_match = re.search(r'\d+', section_obj.year_level)
        if year_match:
            section_year = int(year_match.group())

    # Forms
    add_form = SectionGridScheduleForm()
    edit_form = EditScheduleForm()
    delete_form = DeleteScheduleForm()

    # --- 2. POPULATE DROPDOWNS ---
    # A program chair gets the program's PROFED teachers + every GENED teacher (permissions.schedulable_teachers)
    relevant_faculty = permissions.schedulable_teachers(program)
    faculty_choices = [(str(f.id), f.full_name) for f in relevant_faculty]

    # Subjects come from the chosen curriculum version. Loads that are already
    # on this section but belong to another (older) curriculum are kept so they
    # can still be edited.
    existing_loads = []
    if current_school_year:
        existing_loads = TeachingLoad.query.filter(
            TeachingLoad.section == full_section_name,
            TeachingLoad.school_year == current_school_year,
            TeachingLoad.id.in_(load_ids_for_semester(semester, program_id)),
        ).all()

    if selected_curriculum is not None:
        course_choices = subject_choices(
            selected_curriculum, section_year, semester, existing_loads)
    else:
        # No curriculum versions for this program: keep the legacy list.
        courses_query = Course.query.filter_by(program_id=program_id, semester=semester)
        if section_year: courses_query = courses_query.filter(Course.year == section_year)
        course_choices = [
            (normalize_code(c.course_code), f"{c.course_code} - {c.course_description}")
            for c in courses_query.order_by(Course.course_code).all()
        ]
    
    all_rooms = Room.query.order_by(Room.room_name).all()
    room_choices = [(r.room_name, r.room_name) for r in all_rooms] or [('', 'No Rooms Created')]

    # Apply choices
    add_form.course.choices = course_choices
    add_form.faculty.choices = faculty_choices
    add_form.room.choices = room_choices
    add_form.day.choices = [(d, d) for d in DAYS_OF_WEEK]

    edit_form.course.choices = course_choices
    edit_form.faculty.choices = faculty_choices
    edit_form.room.choices = room_choices
    edit_form.day.choices = [(d, d) for d in DAYS_OF_WEEK]

    # --- 3. HANDLE ADD SCHEDULE ---
    if 'add_schedule_submit' in request.form:
        blocked = term_closed_response(
            'faculty_main.section_schedule_grid',
            program_id=program_id, section_name=section_name, semester=semester)
        if blocked:
            return blocked
        add_form.course.choices = [(add_form.course.data, 'selected')]
        add_form.faculty.choices = [(add_form.faculty.data, 'selected')]
        add_form.room.choices = [(add_form.room.data, 'selected')]
        
        if add_form.validate():
            if not current_school_year: 
                flash('Error: School year not set.', 'error')
            else:
                try:
                    time_start = parse_time_input(add_form.time_start.data)
                    time_end = parse_time_input(add_form.time_end.data)
                    if not time_start or not time_end:
                        flash('Invalid time. Use the time pickers.', 'error')
                        raise ValueError('unparseable time')

                    resolved = resolve_subject(
                        selected_curriculum, add_form.course.data, program_id)
                    if resolved is None:
                        flash('That subject is not part of the selected curriculum.', 'error')
                        raise ValueError('unknown subject')
                    faculty_member = next((u for u in relevant_faculty if str(u.id) == str(add_form.faculty.data)), None)
                    if faculty_member is None:
                        flash('Choose a teacher from the list: a program chair can assign the program\'s teachers '
                              'and the GenEd teachers.', 'error')
                        raise ValueError('choose a teacher from the list')

                    # Overlap checks are scoped to this semester as well as the
                    # school year so the two semesters do not block each other.
                    # The term comes from teaching_load_terms for new loads and
                    # from the course row for legacy ones.
                    semester_ids = load_ids_for_semester(semester)

                    def _overlap(*criteria, **extra):
                        return (TeachingLoad.query
                                .filter(*criteria,
                                        TeachingLoad.school_year == current_school_year,
                                        TeachingLoad.id.in_(semester_ids),
                                        TeachingLoad.day == add_form.day.data,
                                        TeachingLoad.time_start < time_end,
                                        TeachingLoad.time_end > time_start,
                                        **extra)
                                .first())

                    if time_start >= time_end:
                        flash('Error: the end time must be after the start time.', 'error')
                    else:
                        faculty_conflict = _overlap(TeachingLoad.user_id == faculty_member.id)
                        section_conflict = _overlap(TeachingLoad.section == full_section_name)
                        room_conflict = _overlap(TeachingLoad.room == add_form.room.data)

                        if faculty_conflict: flash(f'Conflict: {faculty_member.full_name} is busy at that time.', 'error')
                        elif section_conflict: flash(f'Conflict: {full_section_name} already has a class at that time.', 'error')
                        elif room_conflict: flash(f'Conflict: {add_form.room.data} is already occupied at that time.', 'error')
                        else:
                            new_schedule = TeachingLoad(
                                teacher=faculty_member, 
                                section=full_section_name, 
                                course_code=resolved['code'], 
                                course_description=resolved['description'], 
                                day=add_form.day.data, 
                                time_start=time_start, 
                                time_end=time_end, 
                                room=add_form.room.data, 
                                school_year=current_school_year,
                                is_published=False 
                            )
                            db.session.add(new_schedule)
                            db.session.flush()
                            set_load_term(new_schedule, semester, selected_curriculum)
                            db.session.commit()
                            flash('Class added as DRAFT. Click "Save & Notify Faculty" to finalize.', 'info')
                except Exception as e:
                    if str(e) not in ('unparseable time', 'unknown subject'):
                        flash(f'Error: {str(e)}', 'error')
            return redirect(url_for('faculty_main.section_schedule_grid', program_id=program_id, section_name=section_name, semester=semester))
        else:
            for f, e in add_form.errors.items(): flash(f"Add Error ({f}): {', '.join(e)}", 'error')

    # --- 5. HANDLE EDIT SCHEDULE ---
    if 'update_schedule_submit' in request.form:
        blocked = term_closed_response(
            'faculty_main.section_schedule_grid',
            program_id=program_id, section_name=section_name, semester=semester)
        if blocked:
            return blocked
        edit_form.course.choices = [(edit_form.course.data, 'selected')]
        edit_form.faculty.choices = [(edit_form.faculty.data, 'selected')]
        edit_form.room.choices = [(edit_form.room.data, 'selected')]

        if edit_form.validate():
            schedule_to_edit = TeachingLoad.query.get_or_404(edit_form.schedule_id.data)
            permissions.require_label(schedule_to_edit.section)      # the id comes from the form
            try:
                time_start = parse_time_input(request.form.get('time_start'))
                time_end = parse_time_input(request.form.get('time_end'))
                if not time_start or not time_end:
                    flash('Invalid time. Use the time pickers.', 'error')
                    raise ValueError('unparseable time')

                resolved = resolve_subject(
                    selected_curriculum, edit_form.course.data, program_id)
                if resolved is None:
                    flash('That subject is not part of the selected curriculum.', 'error')
                    raise ValueError('unknown subject')
                faculty_member = next((u for u in relevant_faculty if str(u.id) == str(edit_form.faculty.data)), None)
                if faculty_member is None and str(schedule_to_edit.user_id) == str(edit_form.faculty.data):
                    faculty_member = schedule_to_edit.teacher          # keeps a teacher given before the program rule
                if faculty_member is None:
                    flash('Choose a teacher from the list: a program chair can assign the program\'s teachers '
                          'and the GenEd teachers.', 'error')
                    raise ValueError('choose a teacher from the list')
                new_room = edit_form.room.data
                new_day = edit_form.day.data or schedule_to_edit.day
                if new_day not in DAYS_OF_WEEK:
                    new_day = schedule_to_edit.day

                # Overlap checks (excluding this row) are scoped to the semester
                # and the school year so the two semesters do not block each other.
                semester_ids = load_ids_for_semester(semester)

                def _overlap(*criteria, **extra):
                    return (TeachingLoad.query
                            .filter(*criteria,
                                    TeachingLoad.id != schedule_to_edit.id,
                                    TeachingLoad.school_year == schedule_to_edit.school_year,
                                    TeachingLoad.id.in_(semester_ids),
                                    TeachingLoad.day == new_day,
                                    TeachingLoad.time_start < time_end,
                                    TeachingLoad.time_end > time_start,
                                    **extra)
                            .first())

                if time_start >= time_end:
                    flash('Error: the end time must be after the start time.', 'error')
                else:
                    faculty_conflict = _overlap(TeachingLoad.user_id == faculty_member.id)
                    section_conflict = _overlap(TeachingLoad.section == full_section_name)
                    room_conflict = _overlap(TeachingLoad.room == new_room)

                    if faculty_conflict: flash(f'Conflict: {faculty_member.full_name} is busy at that time.', 'error')
                    elif section_conflict: flash(f'Conflict: {full_section_name} already has a class at that time.', 'error')
                    elif room_conflict: flash(f'Conflict: {new_room} is already occupied at that time.', 'error')
                    else:
                        notices = load_notices.Notices(current_user.id)                      # 2026-12-I (3.6)
                        before = load_notices.snapshot(schedule_to_edit, semester)
                        schedule_to_edit.user_id = faculty_member.id
                        schedule_to_edit.course_code = resolved['code']
                        schedule_to_edit.course_description = resolved['description']
                        schedule_to_edit.day = new_day
                        schedule_to_edit.time_start = time_start
                        schedule_to_edit.time_end = time_end
                        schedule_to_edit.room = new_room
                        set_load_term(schedule_to_edit, semester, selected_curriculum)
                        notices.add(before, load_notices.snapshot(schedule_to_edit, semester))
                        notices.store()
                        db.session.commit()
                        notices.deliver()
                        flash('Schedule updated.', 'success')
                        if schedule_to_edit.is_published and notices.mode == load_notices.BEFORE:
                            send_schedule_update_email(faculty_member, {'course': f"{schedule_to_edit.course_code}", 'section': schedule_to_edit.section, 'day': schedule_to_edit.day, 'time': f"{schedule_to_edit.time_start} - {schedule_to_edit.time_end}", 'room': schedule_to_edit.room}, 'updated')
            except Exception as e:
                if str(e) not in ('unparseable time', 'unknown subject'):
                    flash(f'Invalid data: {str(e)}', 'error')
            return redirect(url_for('faculty_main.section_schedule_grid', program_id=program_id, section_name=section_name, semester=semester))
        else:
            for f, e in edit_form.errors.items(): flash(f"Edit Error ({f}): {', '.join(e)}", 'error')

    # --- 6. DISPLAY LOGIC ---
    schedules = []
    if current_school_year:
        schedules = (TeachingLoad.query
            .filter(
                TeachingLoad.section == full_section_name,
                TeachingLoad.school_year == current_school_year,
                TeachingLoad.id.in_(load_ids_for_semester(semester, program_id)),
            )
            .options(joinedload(TeachingLoad.teacher)).all())

    schedules_by_day = defaultdict(list)
    for s in schedules:
        schedules_by_day[s.day].append(s)

    today_date = datetime.now().date()

    # Rows follow the assigned time frames: a 7:00-10:00 class is one
    # "7:00 - 10:00 AM" row, not three hourly ones. Only genuinely free time is
    # split into hourly rows, so there is still an empty cell to click.
    day_start = datetime.combine(today_date, time(7, 0))
    day_end = datetime.combine(today_date, time(21, 0))

    intervals = []
    for s in schedules:
        s_start = datetime.combine(today_date, s.time_start)
        s_end = datetime.combine(today_date, s.time_end)
        if s_end > s_start:
            intervals.append((s_start, s_end))

    # Merge only classes that actually overlap (they can be on different days).
    # Back-to-back classes like 07:00-10:00 and 10:00-13:00 stay separate, so
    # each one keeps its own row and card.
    busy = []
    for start, end in sorted(intervals):
        if busy and start < busy[-1][1]:
            busy[-1] = (busy[-1][0], max(busy[-1][1], end))
        else:
            busy.append((start, end))

    # Widen the working day when a class starts earlier or runs later.
    grid_start = min([day_start] + [b[0] for b in busy])
    grid_end = max([day_end] + [b[1] for b in busy])

    # A class that ends at the very bottom would leave no empty cell under it,
    # so the whole grid looked like a single row after such an edit. Keep one
    # free hour below the last class.
    if busy and busy[-1][1] >= grid_end:
        grid_end = busy[-1][1] + timedelta(hours=1)

    boundaries = {grid_start, grid_end}
    # Every class start/end is a boundary. When classes overlap on different
    # days the shared time axis needs those cuts, otherwise a card that starts
    # inside a merged block is never drawn.
    for start, end in intervals:
        boundaries.add(start)
        boundaries.add(end)

    # Hourly boundaries, but only inside free stretches.
    cursor_dt = grid_start
    for start, end in busy:
        while cursor_dt + timedelta(minutes=60) <= start:
            cursor_dt += timedelta(minutes=60)
            if cursor_dt < start:
                boundaries.add(cursor_dt)
        boundaries.add(start)
        boundaries.add(end)
        cursor_dt = max(cursor_dt, end)
    while cursor_dt + timedelta(minutes=60) <= grid_end:
        cursor_dt += timedelta(minutes=60)
        if cursor_dt < grid_end:
            boundaries.add(cursor_dt)

    boundaries = sorted(boundaries)
    boundary_index = {dt: i for i, dt in enumerate(boundaries)}

    def _row_label(start_dt, end_dt):
        start_txt = start_dt.strftime('%I:%M').lstrip('0')
        if start_dt.strftime('%p') != end_dt.strftime('%p'):
            start_txt += ' ' + start_dt.strftime('%p')
        return f"{start_txt} - {end_dt.strftime('%I:%M %p').lstrip('0')}"

    schedule_grid_data = []
    for i in range(len(boundaries) - 1):
        row_start, row_end = boundaries[i], boundaries[i + 1]
        row_days = []
        for day in DAYS_OF_WEEK:
            cell = {'schedule': None, 'rowspan': 1, 'skip': False}
            for s in schedules_by_day[day]:
                s_start = datetime.combine(today_date, s.time_start)
                s_end = datetime.combine(today_date, s.time_end)
                if s_start == row_start:
                    # The card spans every row the class covers.
                    cell = {'schedule': s,
                            'rowspan': max(1, boundary_index.get(s_end, i + 1) - i),
                            'skip': False}
                    break
                if s_start < row_start < s_end:
                    # Covered by a card rendered in an earlier row.
                    cell = {'schedule': None, 'rowspan': 1, 'skip': True}
                    break
            row_days.append(cell)

        schedule_grid_data.append({
            'display_time': _row_label(row_start, row_end),
            'form_start': row_start.strftime('%H:%M'),
            'form_end': row_end.strftime('%H:%M'),
            'days': row_days,
        })

    # --- 7. PRINT: one column per day, one box per class ---
    print_rows = _print_day_rows(schedules, DAYS_OF_WEEK)

    # Restore Choices
    add_form.course.choices = course_choices
    add_form.faculty.choices = faculty_choices
    add_form.room.choices = room_choices
    
    edit_form.course.choices = course_choices
    edit_form.faculty.choices = faculty_choices
    edit_form.room.choices = room_choices

    section_info = { 'program': program.program_name or program.title or program.id, 'section': section_name, 'semester_display': semester_name(semester) }
    
    # --- 9. DRAFT CHECK ---
    # Use the same semester filter as the grid so drafts from the other
    # semester do not light up the "Save & Notify Faculty" button.
    has_drafts = TeachingLoad.query.filter(
        TeachingLoad.section == full_section_name,
        TeachingLoad.is_published == False,
        TeachingLoad.id.in_(load_ids_for_semester(semester, program_id)),
    ).count() > 0

    # Options for the start/end dropdowns, every half hour across the school
    # day. Picking from a list is much faster than spinning the native clock.
    time_options = []
    option_dt = datetime.combine(today_date, time(6, 0))
    while option_dt <= datetime.combine(today_date, time(23, 0)):
        time_options.append((option_dt.strftime('%H:%M'), option_dt.strftime('%I:%M %p').lstrip('0')))
        option_dt += timedelta(minutes=30)

    term_ended, term_ended_message = academic_term_status()

    # classes of this section that overlap a saved class (same room, section or teacher)
    from website.faculty import scheduling as faculty_scheduling
    clashes = [c for c in faculty_scheduling.find_conflicts(current_school_year, semester)
               if full_section_name.upper() in ((c['a'].section or '').upper(), (c['b'].section or '').upper())]
    conflict_ids = {l.id for c in clashes for l in (c['a'], c['b'])}
    conflicts = _conflict_rows(clashes, semester, here=full_section_name)

    return render_template('faculty/section_schedule_grid_final.html', conflicts=conflicts, conflict_ids=conflict_ids,
                           title=f"Scheduling for {full_section_name}", program=program,
                           section_name=section_name, semester=semester,
                           days=DAYS_OF_WEEK, 
                           schedule_grid=schedule_grid_data,
                           print_rows=print_rows,
                           time_options=time_options,
                           add_form=add_form, edit_form=edit_form, delete_form=delete_form,
                           section_info=section_info,
                           curriculum_versions=curriculum_versions,
                           selected_curriculum=selected_curriculum,
                           active_school_year=current_school_year,
                           has_drafts=has_drafts,
                           term_ended=term_ended,
                           term_ended_message=term_ended_message)

@main.route('/api/get-courses/<program_id>/sem/<int:semester>')
@login_required
def get_courses(program_id, semester):
    print(f"DEBUG: API CALLED for Program {program_id}, Sem {semester}") # <--- Look for this in your terminal
    
    # 1. Fetch courses sorted by Year then Code
    courses = Course.query.filter_by(program_id=program_id, semester=semester).order_by(Course.year, Course.course_code).all()
    
    # 2. Bucket by Year
    buckets = defaultdict(list)
    for c in courses:
        # Force integer conversion, default to 0 if something is wrong
        try:
            y = int(c.year)
        except:
            y = 0
        buckets[y].append(c)

    # 3. Sort years to ensure order (1, 2, 3...)
    sorted_years = sorted(buckets.keys())
    
    final_list = []

    # 4. Generate Groups with STRICT Mapping
    for year_val in sorted_years:
        # Explicitly map the database value to the label
        if year_val == 1:
            label = "1st Year"
        elif year_val == 2:
            label = "2nd Year"
        elif year_val == 3:
            label = "3rd Year"
        elif year_val == 4:
            label = "4th Year"
        elif year_val >= 5:
            label = f"{year_val}th Year"
        else:
            # Handle 0 or weird numbers
            label = "Unassigned Year"

        # Create the list of courses for this year
        children = []
        for c in buckets[year_val]:
            children.append({
                "id": c.id,
                "text": f"{c.course_code} - {c.course_description}",
                "year": c.year
            })
        
        # Add to final list as a Group
        final_list.append({
            "text": label,
            "children": children
        })
        
    return jsonify({'courses': final_list})

@main.route('/delete-time-slot/<int:slot_id>', methods=['POST'])
@login_required
def delete_time_slot(slot_id):
    slot_to_delete = TimeSlot.query.get_or_404(slot_id)
    if TeachingLoad.query.filter(TeachingLoad.time_start >= slot_to_delete.start_time, TeachingLoad.time_end <= slot_to_delete.end_time).first():
        flash('Cannot delete a time row that contains scheduled classes.', 'error')
    elif slot_to_delete.is_default:
        flash('Cannot delete a default time row.', 'error')
    else:
        db.session.delete(slot_to_delete)
        db.session.commit()
        flash('Custom time row has been deleted.', 'success')
    return redirect(request.referrer or url_for('faculty_main.dashboard'))

@main.route('/my-schedule')
@login_required
def my_schedule():

    request_mode = request.args.get('request_sub', 'false').lower() == 'true'

    school_year_setting = faculty_term.setting('school_year')
    active_school_year = school_year_setting.value if school_year_setting else "N/A"
    
    # --- 1. Fetch Data Function ---
    # 2026-12-I: the teacher's own classes once, then the semester of each (it used to read every class of the school per semester)
    my_loads = TeachingLoad.query.filter_by(user_id=current_user.id, school_year=active_school_year, is_published=True).all() \
        if active_school_year and active_school_year != "N/A" else []
    my_semesters = semesters_by_load(my_loads)

    def get_raw_schedules(semester):
        return [l for l in my_loads if semester in (my_semesters[l.id] or ())]

    # --- 2. Waterfall Grid (For Screen Display) ---
    def generate_waterfall_grid(schedules):
        schedules_by_day = defaultdict(list)
        for s in schedules: schedules_by_day[s.day].append({'schedule': s})

        grid_data = []
        today_date = datetime.now().date()
        current_time = datetime.combine(today_date, datetime.strptime("07:00", "%H:%M").time())
        limit_time = datetime.combine(today_date, datetime.strptime("21:00", "%H:%M").time())
        
        if schedules:
            max_end = max(s.time_end for s in schedules)
            max_end_dt = datetime.combine(today_date, max_end)
            if max_end_dt > limit_time: limit_time = max_end_dt

        while current_time < limit_time:
            row_start = current_time
            next_hard_stop = None
            has_class_starting_now = False
            
            for day in DAYS_OF_WEEK:
                for item in schedules_by_day[day]:
                    s_start = datetime.combine(today_date, item['schedule'].time_start)
                    if s_start == row_start: has_class_starting_now = True
                    elif s_start > row_start: 
                        if next_hard_stop is None or s_start < next_hard_stop: next_hard_stop = s_start

            row_end = row_start + timedelta(minutes=30)
            if not has_class_starting_now and next_hard_stop:
                gap_minutes = (next_hard_stop - row_start).total_seconds() / 60
                if gap_minutes <= 120: row_end = next_hard_stop

            row_days = []
            max_end_found = row_end
            
            for day in DAYS_OF_WEEK:
                found = None
                for item in schedules_by_day[day]:
                    sched_start = datetime.combine(today_date, item['schedule'].time_start)
                    sched_end = datetime.combine(today_date, item['schedule'].time_end)
                    if sched_start == row_start:
                        found = item
                        if sched_end > max_end_found: max_end_found = sched_end
                        break
                row_days.append(found)
            
            row_end = max_end_found
            start_str = row_start.strftime('%I:%M').lstrip('0')
            end_str = row_end.strftime('%I:%M %p').lstrip('0')

            grid_data.append({
                'display_time': f"{start_str} - {end_str}",
                'days': row_days
            })
            current_time = row_end
            
        return grid_data

    # --- 3. Compact Grid (For Printing) ---
    def generate_compact_print_grid(schedules):
        if not schedules: return []
        
        time_points = set()
        
        for s in schedules:
            time_points.add(_fix_time(s.time_start))
            time_points.add(_fix_time(s.time_end))
            
        sorted_times = sorted(list(time_points))
        grid = []
        
        for i in range(len(sorted_times) - 1):
            start = sorted_times[i]
            end = sorted_times[i+1]
            if start.hour < 6: continue 

            row_days = []
            has_data = False
            for day in DAYS_OF_WEEK:
                active_sched = None
                for s in schedules:
                    if s.day == day:
                        if _fix_time(s.time_start) <= start and _fix_time(s.time_end) >= end:
                            active_sched = s; break
                row_days.append(active_sched)
                if active_sched: has_data = True
            
            t_str = f"{start.strftime('%I:%M').lstrip('0')} - {end.strftime('%I:%M %p').lstrip('0')}"
            grid.append({'display_time': t_str, 'days': row_days, 'is_gap': not has_data})
        return grid

    # Execute Logic
    semesters = []                                           # 2026-12-I (3.4): all three semesters
    for number, label in SEMESTER_LABELS.items():
        raw = get_raw_schedules(number)
        semesters.append({'number': number, 'label': label, 'grid': generate_waterfall_grid(raw), 'print': generate_compact_print_grid(raw)})
    now_semester = faculty_term.setting('current_semester')

    return render_template('faculty/my_schedule.html', title='My Schedule', 
                           days=DAYS_OF_WEEK, 
                           semesters=semesters, current_semester=semester_number(now_semester.value) or 1 if now_semester else 1,
                           active_school_year=active_school_year,
                           request_mode=request_mode)


@main.route('/section-schedule-hub', methods=['GET', 'POST'])
@login_required
def manage_section_schedule_hub():

    form = CreateSectionForm() 
    delete_form = DeleteSectionForm() 
    
    school_year_setting = faculty_term.setting('school_year')
    active_school_year = school_year_setting.value if school_year_setting else None
    
    # --- 1. HANDLE FORM SUBMISSION ---
    if form.validate_on_submit():
        blocked = term_closed_response()
        if blocked:
            return blocked
        if not active_school_year:
            flash('Cannot create a section because the active school year is not set.', 'error')
            return redirect(url_for('faculty_main.manage_section_schedule_hub'))
        
        program = form.program.data
        permissions.require_program(program)
        name = form.section_name.data.upper().strip()
        semester = int(form.semester.data)
        
        year_digit = None
        section_letter = None
        for ch in name:
            if ch.isdigit() and year_digit is None:
                year_digit = ch
            elif ch.isalpha():
                section_letter = ch
                break
        if not year_digit or not section_letter:
            flash('Section name must include a year digit and a letter (e.g., 1C).', 'error')
            return redirect(url_for('faculty_main.manage_section_schedule_hub', default_program=program.id))
        
        year_level = {'1': '1st Year', '2': '2nd Year', '3': '3rd Year', '4': '4th Year'}.get(year_digit, f'{year_digit}th Year')
        
        existing = Section.query.filter_by(program_id=program.id, name=name, semester=semester, school_year=active_school_year).first()
        
        if existing:
            flash(f'Section "{program.program_code} {name}" already exists.', 'error')
            return redirect(url_for('faculty_main.manage_section_schedule_hub', default_program=program.id))
        else:
            try:
                new_section = Section(
                    program_id=program.id,
                    name=name,
                    year_level=year_level,
                    section_letter=section_letter,
                    semester=semester,
                    school_year=active_school_year,
                    is_active=True
                )
                db.session.add(new_section)
                db.session.commit()
                flash(f'Successfully created section "{program.program_code} {name}".', 'success')
            except Exception:
                db.session.rollback()
                flash(f'Could not create section "{program.program_code} {name}". It may already exist for this year level.', 'error')
        
        return redirect(url_for('faculty_main.manage_section_schedule_hub', default_program=program.id))

    # --- 2. HANDLE PRE-SELECTION ---
    default_program_id = request.args.get('default_program')
    if default_program_id and not form.is_submitted():
        pre_selected_program = Program.query.get(default_program_id)
        if pre_selected_program:
            form.program.data = pre_selected_program

    # --- 3. LOAD DATA FOR DISPLAY ---
    programs_with_sections = []
    if active_school_year:
        # FIX: Natural Sort for the Section List
        # Also include sections created by the admin "Manage Sections" page,
        # which are stored without a school_year (NULL) and follow the
        # "<program_code> <name>" naming convention (e.g. "bscs 1A").
        of_this_year = lambda s: s.school_year is None or s.school_year == active_school_year
        now_semester = open_section_semester()
        all_sections_raw = [s for s in Section.query.all() if of_this_year(s) or (now_semester and s.is_active)]
        
        def natural_key(s):
            return [int(text) if text.isdigit() else text.lower() for text in re.split('([0-9]+)', s.name)]
            
        all_sections_this_year = sorted(all_sections_raw, key=natural_key)

        sections_by_program = defaultdict(list)
        for sec in all_sections_this_year:
            sections_by_program[sec.program_id].append(sec)
            
        all_programs = Program.query.filter(Program.program_code.in_(get_faculty_program_scope() or [''])).order_by(Program.program_code).all()
        for program in all_programs:
            program_sections = sections_by_program.get(program.id, [])
            
            by_semester = {n: defaultdict(list) for n in SEMESTER_LABELS}

            for section in program_sections:
                # Normalize admin-style section names ("bscs 1A") for display only;
                # do NOT mutate the ORM object (that would trigger an autoflush).
                section_display_name = section.name
                if section.name and section.program and section.program.program_code and section.name.lower().startswith(section.program.program_code.lower()):
                    section_display_name = section.name[len(section.program.program_code):].strip()
                year = 0
                if section.name and section.name[0].isdigit():
                    try: year = int(section.name[0])
                    except: year = 0
                else:
                    # Handle admin-style names like "bscs 1A" or rely on year_level
                    match = re.search(r'(\d+)', section.name or '')
                    if match:
                        try: year = int(match.group(1))
                        except: year = 0
                    if not year and section.year_level:
                        match = re.search(r'(\d+)', section.year_level or '')
                        if match:
                            try: year = int(match.group(1))
                            except: year = 0

                if year:
                    own = section.semester if section.semester in by_semester else 1
                    for n in {own} if of_this_year(section) else set():
                        by_semester[n][year].append((section, section_display_name))
                    # 2026-12-I (3.4): a section is one row for all terms, so every section can be scheduled in the current term
                    if now_semester and section.is_active and not (of_this_year(section) and own == now_semester):
                        by_semester[now_semester][year].append((section, section_display_name))

            if program_sections:
                programs_with_sections.append({
                    'program': program, 
                    # Summer only where there is something to show
                    'semesters': [(n, SEMESTER_LABELS[n], years) for n, years in by_semester.items() if n != 3 or years]
                })

    term_ended, term_ended_message = academic_term_status()

    from website.sections.protection import archived_ids
    section_curriculum_names = {}
    for section in Section.query.all():
        link = db.session.get(SectionCurriculum, section.id)
        if link is not None and link.version is not None:
            section_curriculum_names[section.id] = link.version.name
    return render_template('faculty/manage_section_schedule_hub.html', 
                           title='Manage Sections', archived_ids=archived_ids(),
                           form=form,
                           delete_form=delete_form, 
                           programs_with_sections=programs_with_sections,
                           active_school_year=active_school_year,
                           section_curriculum_names=section_curriculum_names,
                           term_ended=term_ended,
                           term_ended_message=term_ended_message)

@main.route('/approvals')
@login_required
def pending_approvals():
    pending_list = accounts.pending_query().order_by(User.full_name).all()
    return render_template('faculty/approvals.html', title='Pending Approvals', pending_list=pending_list)

@main.route('/approve/<int:user_id>', methods=['POST'])
@login_required
def approve_faculty(user_id):
    return _account_action('faculty_main.pending_approvals', accounts.approve, user_id,
                           done='Faculty member "%s" has been approved.')

@main.route('/delete-schedule/<int:schedule_id>/sem/<int:semester>', methods=['POST'])
@login_required
def delete_schedule(schedule_id, semester):

    blocked = term_closed_response()
    if blocked:
        return blocked

    form = DeleteScheduleForm()
    if form.validate_on_submit():
        schedule_to_delete = TeachingLoad.query.get_or_404(schedule_id)
        permissions.require_label(schedule_to_delete.section)
        faculty_member = schedule_to_delete.teacher
        faculty_id = faculty_member.id

        # --- START: GATHER DETAILS BEFORE DELETING ---
        schedule_details = {
            'course': f"{schedule_to_delete.course_code} - {schedule_to_delete.course_description}",
            'section': schedule_to_delete.section,
            'day': schedule_to_delete.day,
            'time': f"{schedule_to_delete.time_start.strftime('%I:%M %p')} - {schedule_to_delete.time_end.strftime('%I:%M %p')}",
            'room': schedule_to_delete.room
        }
        # --- END: GATHER DETAILS ---
        
        notices = load_notices.Notices(current_user.id)                      # 2026-12-I (3.6)
        notices.add(load_notices.snapshot(schedule_to_delete, load_semester(schedule_to_delete)), None)
        TeachingLoadTerm.query.filter_by(teaching_load_id=schedule_to_delete.id).delete()
        db.session.delete(schedule_to_delete)
        notices.store()
        db.session.commit()
        notices.deliver()
        flash('Schedule has been deleted successfully.', 'success')
        
        # --- START: SEND EMAIL NOTIFICATION ---
        if notices.mode == load_notices.BEFORE:
            send_schedule_update_email(faculty_member, schedule_details, 'deleted')
        # --- END: SEND EMAIL NOTIFICATION ---

        return redirect(url_for('faculty_main.schedule_grid', faculty_id=faculty_id, semester=semester))
    else:
        flash('Error: Could not delete schedule. Invalid request.', 'error')
        schedule = TeachingLoad.query.get_or_404(schedule_id)
        return redirect(url_for('faculty_main.schedule_grid', faculty_id=schedule.teacher.id, semester=semester))

@main.route('/profile/<int:user_id>', methods=['GET', 'POST'])
@login_required
def faculty_profile(user_id):
    # 2026-12-H (CR-5): this page let ANY signed-in user edit ANY account, enrollment staff and the
    # administrator included (change the e-mail, then reset the password). Now: your own profile, the
    # administrator for dean / chair / teacher accounts, and a read-only view for deans and chairs.
    is_self = user_id == current_user.id
    faculty = current_user._get_current_object() if is_self else accounts.get_managed(user_id)
    may_edit = is_self or permissions.can('users.manage')
    if not may_edit and not permissions.can('schedule.manage'):
        return permissions.denied('You can only open your own profile.')
    if not may_edit and (request.method == 'POST' or request.args.get('edit') == 'true'):
        return permissions.denied('Only the administrator or the owner can edit this profile.')
    form = EditProfileForm(obj=faculty)

    # 1. Handle Saving the Form (POST)
    if form.validate_on_submit():
        other = User.query.filter(User.email == form.email.data, User.id != faculty.id).first()
        if other is not None:
            flash('That email address is already used by another account.', 'error')
            return redirect(url_for('faculty_main.faculty_profile', user_id=faculty.id, edit='true'))
        # This saves simple fields like name, email, contact_number
        keep_program = faculty.program if faculty.role in (permissions.CHAIR, permissions.DEAN) else None
        form.populate_obj(faculty)
        
        # --- FIX START: Manually Save Program ---
        # Because form.major_program doesn't match user.program automatically
        if faculty.role in (permissions.CHAIR, permissions.DEAN):
            # the program of a Program Chair is the access scope: only User Management changes it
            faculty.program = keep_program
        elif form.expertise_type.data == 'PROFED':
            if form.major_program.data:
                faculty.program = form.major_program.data
            else:
                # Handle case where PROFED is selected but no program (optional safety)
                pass 
        else:
            # If GENED, clear the program
            faculty.program = None
        # --- FIX END ---

        try:
            db.session.commit()
            flash('Profile updated successfully.', 'success')
            # Redirect to the MAIN profile view (removing ?edit=true)
            return redirect(url_for('faculty_main.faculty_profile', user_id=faculty.id))
        except Exception as e:
            db.session.rollback()
            flash(f'Error updating profile: {str(e)}', 'error')

    # 2. DECIDE WHICH HTML FILE TO SHOW
    if request.args.get('edit') == 'true' or (request.method == 'POST' and not form.validate()):
        # Pre-fill the major_program field if it exists
        if faculty.program:
            form.major_program.data = faculty.program

        return render_template('faculty/edit_profile.html', title='Edit Profile', user=faculty, form=form)

    # 3. Default: Show the View-Only Page
    return render_template('faculty/profile.html', title='Faculty Profile', faculty=faculty, may_edit=may_edit)

@main.route('/substitute/new/<int:teaching_load_id>', methods=['GET', 'POST'])
@login_required
def create_substitution_request(teaching_load_id):
    load = TeachingLoad.query.get_or_404(teaching_load_id)
    
    # the teacher of the class, or a manager of its program
    if load.user_id != current_user.id and not (permissions.can('schedule.manage') and permissions.label_in_scope(load.section)):
        flash('You do not have permission to request a substitute for this class.', 'error')
        return redirect(url_for('faculty_main.dashboard'))

    # Check for existing pending request
    existing_request = SubstitutionRequest.query.filter_by(
        teaching_load_id=load.id,
        status='pending'
    ).first()

    if existing_request:
        return render_template('faculty/view_substitution_status.html', title='Request Status', sub_request=existing_request, load=load)

    course = Course.query.filter_by(course_code=load.course_code).first()
    if not course:
        flash('Error: The course for this schedule could not be found.', 'error')
        return redirect(url_for('faculty_main.dashboard'))

    form = SubstitutionRequestForm()
    if form.validate_on_submit():
        # Double check for duplicates
        if SubstitutionRequest.query.filter_by(teaching_load_id=load.id, date_of_absence=form.date_of_absence.data).first():
             flash('A request for this date already exists.', 'warning')
             return redirect(request.referrer or url_for('faculty_main.dashboard'))

        sub_request = SubstitutionRequest(
            teaching_load_id=load.id, 
            original_teacher_id=load.user_id, # Use the load's teacher, not necessarily current_user
            date_of_absence=form.date_of_absence.data, 
            reason=form.reason.data, 
            status='pending'
        )
        db.session.add(sub_request)
        db.session.commit()
        
        send_substitution_notification_emails(sub_request)

        flash('Substitution request has been submitted.', 'success')
        
        # Redirect based on role
        if can_manage_faculty_system():
            # If Dean/Admin created it, go to the selection page immediately
            return redirect(url_for('faculty_main.select_substitutes', sub_request_id=sub_request.id))
        else:
            return redirect(url_for('faculty_main.my_schedule'))

    return render_template('faculty/create_substitution_request.html', title='Request a Substitute', form=form, load=load, course=course)


@main.route('/substitute/select/<int:sub_request_id>', methods=['GET'])
@login_required
def select_substitutes(sub_request_id):
    sub_request = SubstitutionRequest.query.get_or_404(sub_request_id)
    load = sub_request.teaching_load
    permissions.require_label(load.section)
    course = Course.query.filter_by(course_code=load.course_code).first()
    description = course.course_description if course else (load.course_description or '')
    load_sem = load_semester(load)
    semester_ids = load_ids_for_semester(load_sem)
    all_potential_substitutes = User.query.filter(User.id != load.user_id, User.role.in_(permissions.TEACHING_ROLES), User.status == 'active').all()
    available_faculty = []
    conflicted_faculty = []
    for faculty in all_potential_substitutes:
        is_qualified = description in (faculty.subjects_taught or "")
        conflict = TeachingLoad.query.filter(
            TeachingLoad.user_id == faculty.id,
            TeachingLoad.id.in_(semester_ids),
            TeachingLoad.school_year == load.school_year,
            TeachingLoad.day == load.day,
            TeachingLoad.time_start < load.time_end,
            TeachingLoad.time_end > load.time_start,
        ).first()
        if conflict:
            conflicted_faculty.append({'faculty': faculty, 'is_qualified': is_qualified})
        else:
            available_faculty.append({'faculty': faculty, 'is_qualified': is_qualified})
    return render_template('faculty/select_substitutes.html', title='Select Substitutes to Notify', sub_request=sub_request, available_faculty=available_faculty, conflicted_faculty=conflicted_faculty)

@main.route('/substitute/notify/<int:sub_request_id>', methods=['POST'])
@login_required
def send_notifications(sub_request_id):
    sub_request = SubstitutionRequest.query.get_or_404(sub_request_id)
    load = sub_request.teaching_load
    permissions.require_label(load.section)
    faculty_ids_to_notify = request.form.getlist('faculty_ids')
    if not faculty_ids_to_notify:
        flash('You did not select any faculty to notify.', 'warning')
        return redirect(url_for('faculty_main.select_substitutes', sub_request_id=sub_request.id))
    for faculty_id in faculty_ids_to_notify:
        message = (f"A substitute is needed for {load.course_code} ({load.course_description}) "
                   f"on {sub_request.date_of_absence.strftime('%B %d, %Y')}. "
                   f"This class is taught by {load.teacher.full_name}.")
        notification = Notification(user_id=faculty_id, substitution_request_id=sub_request.id, message=message)
        db.session.add(notification)
    sub_request.status = 'pending'
    db.session.commit()
    flash(f'Successfully notified {len(faculty_ids_to_notify)} faculty members.', 'success')
    return redirect(url_for('faculty_main.schedule_grid', faculty_id=load.user_id, semester=load_semester(load)))

@main.route('/notifications')
@login_required
def view_notifications():
    # FIX: Removed 'is_read=False' so read notifications stay on the list
    notifications = Notification.query.filter_by(user_id=current_user.id).order_by(Notification.timestamp.desc()).all()
    return render_template('faculty/notifications.html', title='Notifications', notifications=notifications)

@main.route('/notification/read/<int:notification_id>', methods=['POST'])
@login_required
def mark_notification_read(notification_id):
    notification = Notification.query.get_or_404(notification_id)
    if notification.user_id != current_user.id:
        return redirect(url_for('faculty_main.view_notifications'))
    
    notification.is_read = True
    db.session.commit()
    
    # It will reload the page, but the notification will STAY (just styled differently)
    return redirect(url_for('faculty_main.view_notifications'))

@main.route('/notification/delete/<int:notification_id>', methods=['POST'])
@login_required
def delete_notification(notification_id):
    notification = Notification.query.get_or_404(notification_id)
    if notification.user_id != current_user.id:
        return redirect(url_for('faculty_main.view_notifications'))
    
    db.session.delete(notification)
    db.session.commit()
    
    flash('Notification removed.', 'success')
    return redirect(url_for('faculty_main.view_notifications'))

@main.route('/notifications/clear-all', methods=['POST'])
@login_required
def clear_all_notifications():
    # FIX: Actually DELETE all notifications for this user
    Notification.query.filter_by(user_id=current_user.id).delete()
    
    db.session.commit()
    flash('All notifications deleted.', 'success')
    return redirect(url_for('faculty_main.view_notifications'))

@main.route('/substitute/accept/<int:notification_id>', methods=['POST'])
@login_required
def accept_substitution(notification_id):
    notification = Notification.query.get_or_404(notification_id)
    if notification.user_id != current_user.id:
        return redirect(url_for('faculty_main.view_notifications'))
    sub_request = notification.substitution_request
    if sub_request.status != 'pending':
        flash('This substitution request is no longer active.', 'warning')
        notification.is_read = True
        db.session.commit()
        return redirect(url_for('faculty_main.view_notifications'))
    sub_request.status = 'accepted'
    sub_request.substitute_teacher_id = current_user.id
    deans = User.query.filter_by(role='dean').all()
    for dean in deans:
        message = (f"{current_user.full_name} has accepted the request to substitute for "
                   f"{sub_request.original_teacher.full_name}'s {sub_request.teaching_load.course_code} class "
                   f"on {sub_request.date_of_absence.strftime('%B %d, %Y')}.")
        dean_notification = Notification(user_id=dean.id, message=message)
        db.session.add(dean_notification)
    other_notifications = Notification.query.filter(Notification.substitution_request_id == sub_request.id, Notification.id != notification.id).all()
    for notif in other_notifications:
        notif.is_read = True
    notification.is_read = True
    db.session.commit()
    flash('You have successfully accepted the substitution. The dean has been notified.', 'success')
    return redirect(url_for('faculty_main.view_notifications'))


def _setting_value(key):
    row = faculty_term.setting(key) if key in faculty_term.KEYS else SystemSetting.query.filter_by(key=key).first()
    return row.value.strip() if row and row.value and row.value.strip() else None


def _setting_date(key):
    value = _setting_value(key)
    if not value:
        return None
    try:
        return datetime.strptime(value, '%Y-%m-%d').date()
    except ValueError:
        return None


def _term_cursor():
    """A mysql-connector cursor inside the session's transaction (website/terms.py works on cursors)."""
    return db.session.connection().connection.cursor(dictionary=True, buffered=True)


@main.route('/system-settings', methods=['GET', 'POST'])
@login_required
def system_settings():

    follows = faculty_term.current()['follows']
    if request.method == 'POST':
        permissions.require('terms.manage')
        if follows:                                          # 2026-12-I (3.4): one source of truth
            flash('The academic term is set in Enrollment, Academic Term. Nothing was changed here.', 'error')
            return redirect(url_for('faculty_main.system_settings'))

    form = SystemSettingsForm()
    confirm = None

    # --- 1. THE TERM CURRENTLY IN USE ---
    current_year = _setting_value('school_year')
    if not current_year:
        active_term = db.session.execute(
            text("SELECT year_name FROM academic_terms WHERE is_active = TRUE LIMIT 1")
        ).fetchone()
        grading_row = db.session.execute(
            text("SELECT active_school_year FROM grading_settings LIMIT 1")
        ).fetchone()
        if active_term and active_term[0]:
            current_year = active_term[0]
        elif grading_row and grading_row[0]:
            current_year = grading_row[0]

    current_semester = _setting_value('current_semester')
    if current_semester not in ('1', '2', '3'):
        grading_sem = db.session.execute(
            text("SELECT active_semester FROM grading_settings LIMIT 1")
        ).fetchone()
        current_semester = '1'
        if grading_sem and grading_sem[0]:
            current_semester = str(semester_number(grading_sem[0]) or 1)

    # --- 2. SCHOOL YEARS AVAILABLE IN THE DROPDOWN ---
    history_list = []
    history_value = _setting_value('school_year_history')
    if history_value:
        try:
            history_list = [str(year) for year in json.loads(history_value) if year]
        except (TypeError, ValueError):
            history_list = []

    for (year,) in db.session.query(TeachingLoad.school_year).distinct().all():
        if year and year not in history_list:
            history_list.append(year)
    if current_year and current_year not in history_list:
        history_list.append(current_year)

    history_list = sorted(set(history_list), reverse=True)
    form.select_year.choices = [(year, year) for year in history_list] or [('', 'No school years yet')]

    # --- 3. SAVE THE ACTIVE TERM ---
    if request.method == 'POST' and not form.validate_on_submit():
        for field_name, messages in form.errors.items():
            label = getattr(form, field_name).label.text
            for message in messages:
                flash(f'{label}: {message}', 'error')
    elif request.method == 'POST':
        selected_year = (form.select_year.data or '').strip()
        new_year = (form.new_year.data or '').strip()
        school_year = new_year or selected_year
        semester = form.current_semester.data
        sy_start = form.active_start_date.data
        sy_end = form.active_end_date.data
        sem_start = form.sem_start_date.data
        sem_end = form.sem_end_date.data

        errors = []
        if not school_year:
            errors.append('Choose a school year or enter a new one.')
        elif new_year and not re.fullmatch(r'\d{4}\s*-\s*\d{4}', new_year):
            errors.append('A new school year must look like 2026-2027.')
        if not all((sy_start, sy_end, sem_start, sem_end)):
            errors.append('Fill in the school year and semester start and end dates.')
        else:
            if sy_start >= sy_end:
                errors.append('The school year end date must be after its start date.')
            if sem_start >= sem_end:
                errors.append('The semester end date must be after its start date.')
            if sem_start < sy_start or sem_end > sy_end:
                errors.append('The semester dates must fall inside the school year.')

        if errors:
            for message in errors:
                flash(message, 'error')
        else:
            school_year = re.sub(r'\s*-\s*', '-', new_year) if new_year else selected_year

            # 2026-12-H (CR-7): the same service as Enrollment -> Academic Term. Changing the term moves the
            # Enrolled students too, so the effects are shown first and the change needs a confirmation.
            from website import terms
            db.session.rollback()
            cur = _term_cursor()
            try:
                term_id = terms.ensure_term(cur, school_year, semester)
                active = next((t for t in terms.all_terms(cur) if t['is_active']), None)
                is_change = active is None or active['id'] != term_id
                if is_change and request.form.get('confirm_change') != str(term_id):
                    effects = terms.effects(cur, term_id)
                    db.session.commit()                      # a new school year is kept (inactive) while confirming
                    confirm = {'fx': effects, 'fields': {k: v for k, v in request.form.items()
                                                         if k not in ('csrf_token', 'confirm_change')}}
                else:
                    who = (current_user.full_name, current_user.role)
                    if terms.dates_ready(cur):
                        terms.save_dates(cur, term_id, sem_start, sem_end, *who)
                    moved = terms.change(cur, 'open', term_id, *who, trigger='faculty')['moved'] if is_change else None
                    for key, value in (('school_year', school_year), ('current_semester', semester),
                                       ('school_year_start', sy_start), ('school_year_end', sy_end),
                                       ('semester_start_date', sem_start), ('semester_end_date', sem_end)):
                        terms._set(cur, key, value)
                    db.session.commit()
                    semester_label = semester_name(semester)
                    faculty_term.forget()
                    flash(f'Academic term set to {school_year} — {semester_label}.' + (
                        f" {moved} student(s) moved to 'Eligible for Enrollment'." if moved is not None else ' Dates saved.'), 'success')
                    return redirect(url_for('faculty_main.system_settings'))
            except terms.TermError as e:
                db.session.rollback()
                flash(str(e), 'error')
            finally:
                cur.close()

    # --- 4. PRE-FILL THE FORM (only when opening the page) ---
    if request.method == 'GET':
        if current_year:
            form.select_year.data = (current_year if current_year in history_list
                                     else (history_list[0] if history_list else ''))
        form.current_semester.data = current_semester or '1'
        form.active_start_date.data = _setting_date('school_year_start')
        form.active_end_date.data = _setting_date('school_year_end')
        form.sem_start_date.data = _setting_date('semester_start_date')
        form.sem_end_date.data = _setting_date('semester_end_date')

    sy_start = _setting_date('school_year_start')
    sy_end = _setting_date('school_year_end')
    sem_start = _setting_date('semester_start_date')
    sem_end = _setting_date('semester_end_date')
    today = datetime.now().date()
    term_ended, term_ended_message = academic_term_status()
    semester_label = semester_name(current_semester)

    from website import feature_flags, terms as _terms
    from website.grading import sheet as grade_sheet
    _cur = _term_cursor()
    overview = _terms.overview(_cur)
    _cur.close()
    return render_template('faculty/system_settings.html',
                           title='System Settings', confirm=confirm, ov=overview, follows=follows, active=faculty_term.current()['term'],
                           notice_mode=load_notices.mode(), notice_flag=feature_flags.enabled(load_notices.FLAG),
                           import_policy=grade_sheet.policy() if feature_flags.enabled(grade_sheet.CHECK_FLAG) else None,
                           form=form,
                           current_sy=current_year or 'Not Set',
                           current_semester_label=semester_label,
                           sy_start=sy_start, sy_end=sy_end,
                           sem_start=sem_start, sem_end=sem_end,
                           term_status='ended' if term_ended else 'active',
                           term_ended=term_ended,
                           term_ended_message=term_ended_message,
                           today=today)

@main.route('/system-settings/notify-assignment', methods=['POST'])
@login_required
def save_assignment_notice():
    """2026-12-I (3.6): the administrator's ON / OFF switch for notices about teaching loads."""
    from website import feature_flags
    value = request.form.get('notify')
    if value not in ('0', '1') or not feature_flags.enabled(load_notices.FLAG):
        flash('Nothing was changed.', 'error')
    else:
        db.session.rollback()
        changed = load_notices.save_setting(accounts.actor_from(current_user), value == '1')
        db.session.commit()
        flash('Notices to teachers about their loads are %s.' % ('ON' if value == '1' else 'OFF'), 'success' if changed else 'info')
    return redirect(url_for('faculty_main.system_settings') + '#notify-assignment')


@main.route('/system-settings/import-policy', methods=['POST'])
@login_required
def save_import_policy():
    """2026-12-I (3.3): what happens with an uploaded class record whose formulas were changed: refuse it, or warn."""
    from website.grading import sheet
    db.session.rollback()
    changed = sheet.save_policy(accounts.actor_from(current_user), request.form.get('policy'))
    db.session.commit()
    flash('Saved.' if changed else 'Nothing was changed.', 'success' if changed else 'info')
    return redirect(url_for('faculty_main.system_settings') + '#import-policy')


@main.route('/analytics')
@login_required
def analytics():

    filter_form = UserFilterForm(request.args)
    
    filter_form.department.choices = department_filter_choices()

    selected_department = request.args.get('department', default='')
    
    current_semester_setting = faculty_term.setting('current_semester')
    current_semester = int(current_semester_setting.value) if current_semester_setting else 1
    school_year_setting = faculty_term.setting('school_year')
    active_school_year = school_year_setting.value if school_year_setting else None
    
    if not active_school_year:
        flash("The active school year has not been set. Please set it in System Settings.", 'warning')
        return render_template('faculty/analytics.html', title='Faculty Schedule Analytics', 
                               current_semester=current_semester, faculty_workload=[], 
                               room_utilization=[], chart_data={'faculty_labels':[],'faculty_unit_counts':[],'room_labels':[],'room_class_counts':[]}, 
                               filter_form=filter_form, selected_department=selected_department,
                               overloaded_faculty=[], underloaded_faculty=[])

    # --- Faculty workload: the same units as the Summary of Faculty Loading (import / export) ---
    # Each class (subject + section) counts once, however many meetings (LEC / LAB) it has; its units come
    # from the section's curriculum (load_export._Units). The term is the class's own term row, not the old
    # course list. Units of assignments without a class (e.g. OIC Program Chair) count in the overall view.
    from website.faculty import load_export, scheduling as faculty_scheduling

    codes = [c.upper() for c in department_filter_codes(selected_department)]
    overall = not selected_department                  # every program the user may see

    def in_codes(label):
        label = (label or '').strip().upper()
        return any(label == c or label.startswith(c + ' ') for c in codes)

    teachers = {u.id: u for u in User.query.filter(User.role.in_(permissions.TEACHING_ROLES), User.status == 'active').all()}
    totals = load_export.workload(active_school_year, current_semester, user_ids=list(teachers), codes=codes,
                                  assignments=overall)
    term_ids = faculty_scheduling.load_ids_for_semester(current_semester)
    term_loads = [l for l in TeachingLoad.query.filter(
        TeachingLoad.school_year == active_school_year, TeachingLoad.is_published == True,
        TeachingLoad.id.in_(term_ids or [0])).all() if in_codes(l.section)]

    faculty_workload = []
    MAX_UNITS = 30.0
    for uid in sorted(totals, key=lambda i: (teachers[i].full_name or '').upper()):
        units = totals[uid]['units']
        percentage = min((units / MAX_UNITS) * 100, 100)
        status_color = 'bg-green-500'
        if units > MAX_UNITS: status_color = 'bg-red-500'
        elif percentage >= 90: status_color = 'bg-yellow-500'
        faculty_workload.append({
            'faculty': teachers[uid], 'class_count': totals[uid]['classes'], 'unit_sum': units,
            'load_percentage': percentage, 'status_color': status_color, 'is_overloaded': units > MAX_UNITS
        })

    UNDERLOAD_THRESHOLD = 15
    overloaded_faculty = [item for item in faculty_workload if item['is_overloaded']]
    underloaded_faculty = [item for item in faculty_workload if item['unit_sum'] > 0 and item['unit_sum'] < UNDERLOAD_THRESHOLD]

    # --- Room utilization: class meetings per room in the term ---
    room_counts = defaultdict(int)
    for load in term_loads:
        if (load.room or '').strip():
            room_counts[load.room.strip()] += 1
    room_utilization = [{'room': room, 'count': count}
                        for room, count in sorted(room_counts.items(), key=lambda x: (-x[1], x[0]))]

    faculty_workload_sorted_for_chart = sorted(faculty_workload, key=lambda x: x['unit_sum'], reverse=True)
    

    chart_data = {
        'faculty_labels': [item['faculty'].full_name for item in faculty_workload_sorted_for_chart],
        'faculty_unit_counts': [item['unit_sum'] for item in faculty_workload_sorted_for_chart],
        'room_labels': [item['room'] for item in room_utilization], # FIX: Removed "Room " prefix
        'room_class_counts': [item['count'] for item in room_utilization]
    }

    filter_form.department.data = selected_department

    return render_template('faculty/analytics.html', title='Faculty Schedule Analytics', 
                           current_semester=current_semester, faculty_workload=faculty_workload, 
                           room_utilization=room_utilization, chart_data=chart_data, 
                           filter_form=filter_form, selected_department=selected_department,
                           overloaded_faculty=overloaded_faculty, underloaded_faculty=underloaded_faculty)

@main.route('/absence-reports')
@login_required
def absence_reports_list():
    
    # 1. Get Active School Year
    sy_setting = faculty_term.setting('school_year')
    active_sy = sy_setting.value if sy_setting else None

    # 2. Base Query (Filter by School Year)
    query = SubstitutionRequest.query.join(TeachingLoad).filter(
        TeachingLoad.school_year == active_sy
    )
    
    # Get all records for processing
    all_reports = [r for r in query.options(joinedload(SubstitutionRequest.teaching_load))
                   .order_by(SubstitutionRequest.timestamp.desc()).all()
                   if permissions.label_in_scope(r.teaching_load.section)]

    # --- 3. CALCULATE KPIS ---
    total_requests = len(all_reports)
    
    # Count Successful (Accepted or Completed)
    covered_count = sum(1 for r in all_reports if r.status in ['accepted', 'completed'])
    sub_rate = round((covered_count / total_requests * 100), 1) if total_requests > 0 else 0
    
    pending_count = sum(1 for r in all_reports if r.status == 'pending')

    # Calculate Peak Day (e.g., "Monday")
    day_counts = defaultdict(int)
    for r in all_reports:
        day_name = r.date_of_absence.strftime('%A')
        day_counts[day_name] += 1
    peak_day = max(day_counts, key=day_counts.get) if day_counts else "N/A"


    # --- 4. LEADERBOARDS ---
    
    # Top Substitutes (The Heroes)
    sub_counts = defaultdict(int)
    for r in all_reports:
        if r.substitute_teacher:
            sub_counts[r.substitute_teacher.full_name] += 1
    
    # Sort and take Top 5
    top_substitutes = sorted(sub_counts.items(), key=lambda x: x[1], reverse=True)[:5]

    # Top Requesters (Neutral renaming)
    req_counts = defaultdict(int)
    for r in all_reports:
        req_counts[r.original_teacher.full_name] += 1
    
    top_requesters = sorted(req_counts.items(), key=lambda x: x[1], reverse=True)[:5]


    # --- 5. CHART DATA (Monthly Trend) ---
    # Initialize current academic months (approximate)
    month_data = defaultdict(int)
    for r in all_reports:
        month_key = r.date_of_absence.strftime('%b') # e.g., "Jan", "Feb"
        month_data[month_key] += 1
    
    # Prepare data for Chart.js
    chart_labels = list(month_data.keys())
    chart_values = list(month_data.values())

    chart_payload = {
        'labels': chart_labels,
        'data': chart_values,
        'top_subs_labels': [x[0] for x in top_substitutes],
        'top_subs_data': [x[1] for x in top_substitutes],
        'top_req_labels': [x[0] for x in top_requesters],
        'top_req_data': [x[1] for x in top_requesters]
    }

    return render_template('faculty/absence_reports.html', 
                           title='Absence & Substitution Reports', 
                           reports=all_reports,
                           total_requests=total_requests,
                           sub_rate=sub_rate,
                           pending_count=pending_count,
                           peak_day=peak_day,
                           chart_data=chart_payload)


@main.route('/absence-report/complete/<int:report_id>', methods=['POST'])
@login_required
def mark_report_completed(report_id):
        
    report = SubstitutionRequest.query.get_or_404(report_id)
    permissions.require_label(report.teaching_load.section)
    report.status = 'completed'
    db.session.commit()
    
    flash('Report has been marked as completed.', 'success')
    return redirect(url_for('faculty_main.absence_reports_list'))

@main.route('/schedule-for/<int:faculty_id>')
@login_required
def schedule_dispatcher(faculty_id):
    
    # Get the active semester from the database setting
    current_semester_setting = faculty_term.setting('current_semester')
    active_semester = int(current_semester_setting.value) if current_semester_setting else 1
    
    # Redirect to the specific schedule grid for the active semester
    return redirect(url_for('faculty_main.schedule_grid', faculty_id=faculty_id, semester=active_semester))

def _get_schedule_data(faculty_list):
    """
    Helper function to fetch and structure schedule data for printing.
    """
    all_faculty_data = []
    
    FIXED_TIME_SLOTS = [
        ("7:30", "9:00", time(7, 30), time(9, 0)),
        ("9:00", "10:30", time(9, 0), time(10, 30)),
        ("10:45", "12:15", time(10, 45), time(12, 15)),
        ("1:00", "2:30", time(13, 0), time(14, 30)),
        ("2:30", "4:00", time(14, 30), time(16, 0)),
        ("4:00", "5:30", time(16, 0), time(17, 30)),
    ]
    

    # Get the currently active school year and semester from system settings
    current_semester_setting = faculty_term.setting('current_semester')
    current_semester = int(current_semester_setting.value) if current_semester_setting else 1
    
    school_year_setting = faculty_term.setting('school_year')
    active_school_year = school_year_setting.value if school_year_setting else None


    for faculty in faculty_list:
        # If no school year is active, don't query for schedules
        if not active_school_year:
            faculty_schedules = []
        else:

            # The query now filters by the active_school_year as well
            faculty_schedules = db.session.query(TeachingLoad).join(
                Course, TeachingLoad.course_code == Course.course_code
            ).filter(
                TeachingLoad.user_id == faculty.id,
                Course.semester == current_semester,
                TeachingLoad.school_year == active_school_year  
            ).all()


        schedule_grid_data = []
        for slot_start_str, slot_end_str, slot_start_obj, slot_end_obj in FIXED_TIME_SLOTS:
            row_data = {
                'time_label': f"{slot_start_str} - {slot_end_str}",
                'days': []
            }
            for day in DAYS_OF_WEEK:
                found_schedule_data = None
                for schedule in faculty_schedules:
                    if schedule.day == day and (schedule.time_start < slot_end_obj and schedule.time_end > slot_start_obj):
                        
                        is_non_standard = (schedule.time_start != slot_start_obj or schedule.time_end != slot_end_obj)

                        # This time formatting is complex; let's simplify for cross-platform compatibility
                        start_time_f = schedule.time_start.strftime('%I:%M').lstrip('0')
                        end_time_f = schedule.time_end.strftime('%I:%M').lstrip('0')
                        
                        found_schedule_data = {
                            'schedule': schedule,
                            'is_non_standard': is_non_standard,
                            'time_display': f"({start_time_f}-{end_time_f})"
                        }
                        break
                row_data['days'].append(found_schedule_data)
            
            schedule_grid_data.append(row_data)
        
        if faculty_schedules:
            all_faculty_data.append({
                'faculty_name': _format_faculty_name(faculty.full_name),
                'schedule_grid': schedule_grid_data,
            })
            
    return all_faculty_data

def _format_faculty_name(full_name):
    """Formats 'First M Last' to 'LAST, FIRST M.'"""
    parts = full_name.split()
    if len(parts) >= 2:
        last_name = parts[-1]
        first_name = parts[0]
        middle_initial = ""
        if len(parts) > 2:
            # Handle multiple middle names/initials
            middle_initial = " ".join([p[0] + "." for p in parts[1:-1]])
        return f"{last_name.upper()}, {first_name.upper()} {middle_initial}".strip()
    return full_name.upper()

@main.route('/schedule/print/<int:faculty_id>')
@login_required
def print_faculty_schedule(faculty_id):
    
    faculty_member = User.query.get_or_404(faculty_id) 
    faculty_data = _get_schedule_data([faculty_member]) # Pass as a list
    
    return render_template('faculty/print_schedule.html', all_faculty_data=faculty_data)

@main.route('/scheduling/print-all')
@login_required
def print_all_schedules():
    

    # Get the selected department from the URL's query parameter
    selected_department = request.args.get('department', default='')

    # Determine the display name for the header
    department_name = selected_department if selected_department else "All Departments"


    faculty_query = User.query.filter(User.role.in_(permissions.TEACHING_ROLES), User.status == 'active')
    codes = {c.upper() for c in department_filter_codes(selected_department)}
    everyone = is_faculty_admin() and not selected_department
    faculty_list = [u for u in faculty_query.order_by(User.full_name).all()
                    if everyone or permissions.program_scope(u) & codes
                    or (u.program is not None and (u.program.program_code or '').upper() in codes)
                    or u.expertise_type in ('GENED', 'Minor')]
    all_faculty_data = _get_schedule_data(faculty_list)

    return render_template('faculty/print_schedule.html', all_faculty_data=all_faculty_data, department_name=department_name)

@main.route('/manage-programs')
@login_required
def manage_programs():
    """Read-only mirror of the Admission / Registrar curriculum.

    Programs and curricula are created, imported and activated in
    /admin/curriculum. The faculty side only displays that source of truth so
    the two systems can never disagree about what a program contains.
    """

    from website.curriculum import service as curriculum_service

    programs = Program.query.filter(Program.program_code.in_(get_faculty_program_scope() or [''])).order_by(Program.program_code).all()
    selected = (request.args.get('program') or '').strip()

    rows = []
    for program in programs:
        if selected and program.id != selected:
            continue
        versions = (program.curriculum_versions
                    .order_by(CurriculumVersion.effective_academic_year.desc(),
                              CurriculumVersion.id.desc())
                    .all())
        rows.append((program, [(v, curriculum_service.version_summary(v)) for v in versions]))

    return render_template('faculty/program_management.html', title='Manage Programs',
                           rows=rows, programs=programs, selected=selected)


@main.route('/manage-programs/curriculum/<int:version_id>')
@login_required
def view_program_curriculum(version_id):
    """Read-only view of one curriculum version owned by the registrar."""

    from website.curriculum import service as curriculum_service
    from website.models import SEMESTER_LABELS, YEAR_LABELS

    version = CurriculumVersion.query.get_or_404(version_id)
    permissions.require_program(db.session.get(Program, version.program_id))
    return render_template('faculty/curriculum_view.html',
                           title=f'{version.name} - Curriculum',
                           version=version,
                           terms=curriculum_service.grouped_subjects(version),
                           summary=curriculum_service.version_summary(version),
                           semesters=SEMESTER_LABELS, years=YEAR_LABELS)

@main.route('/edit-program/<program_id>', methods=['GET', 'POST'])
@login_required
def edit_program(program_id):
        
    program = Program.query.get_or_404(program_id)
    permissions.require_program(program)
    form = ProgramForm(obj=program)
    
    if form.validate_on_submit():
        # Check if the new program code conflicts with another existing program
        existing_program = Program.query.filter(Program.program_code == form.program_code.data, Program.id != program_id).first()
        if existing_program:
            flash('Another program with this code already exists.', 'error')
        else:
            program.program_code = form.program_code.data
            program.program_name = form.program_name.data
            db.session.commit()
            flash('Program has been updated successfully.', 'success')
            return redirect(url_for('faculty_main.manage_programs'))
            
    return render_template('faculty/edit_program.html', title='Edit Program', form=form, program=program)

@main.route('/delete-program/<program_id>', methods=['POST'])
@login_required
def delete_program(program_id):
        
    program = Program.query.get_or_404(program_id)
    permissions.require_program(program)
    
    # Safety check: Do not allow deletion if courses are associated with this program
    from website.sections import protection
    in_use = protection.program_section_blockers(program_id)
    if program.courses.first():
        flash('Cannot delete this program because it has courses associated with it. Please remove the courses first.', 'error')
    elif in_use:
        # Phase 8: the ORM cascade would otherwise try to delete sections that still have history
        flash('Cannot delete this program: section(s) still in use (%s). Archive the sections instead.'
              % '; '.join('%s: %s' % (name, protection.describe(b)) for name, b in in_use), 'error')
    else:
        db.session.execute(text("DELETE FROM section_archives WHERE section_id IN (SELECT id FROM sections WHERE program_id = :p)"), {'p': program_id})
        db.session.delete(program)
        db.session.commit()
        flash('Program has been deleted successfully.', 'success')
        
    return redirect(url_for('faculty_main.manage_programs'))


@main.route('/program/<program_id>/courses', methods=['GET', 'POST'])
@login_required
def manage_program_courses(program_id):
    
    program = Program.query.get_or_404(program_id)
    permissions.require_program(program)
    form = CourseForm()

    if form.validate_on_submit():
        # Check if a course with the same code already exists for this program
        existing_course = Course.query.filter_by(program_id=program.id, course_code=form.course_code.data).first()
        if existing_course:
            flash(f"A course with the code '{form.course_code.data}' already exists for this program.", 'error')
        else:
            new_course = Course(
                program_id=program.id,
                year=form.year.data,
                semester=form.semester.data,
                course_code=form.course_code.data.upper(),
                course_description=form.course_description.data,
                units=form.units.data
            )
            db.session.add(new_course)
            db.session.commit()
            flash(f"Successfully added course '{new_course.course_code}'.", 'success')
        return redirect(url_for('faculty_main.manage_program_courses', program_id=program_id))

    courses = program.courses.order_by(Course.year, Course.semester, Course.course_code).all()
    
    return render_template('faculty/manage_courses.html', 
                           title=f"Courses for {program.program_code}", 
                           program=program, 
                           courses=courses,
                           form=form)

@main.route('/delete-course/<int:course_id>', methods=['POST'])
@login_required
def delete_course(course_id):
        
    course = Course.query.get_or_404(course_id)
    permissions.require_program(course.program)
    program_id = course.program_id # Save the program_id before deleting

    # Safety Check: Do not delete a course if it's currently in a teaching load
    if TeachingLoad.query.filter_by(course_code=course.course_code).first():
        flash(f"Cannot delete '{course.course_code}' because it is currently assigned to a faculty member's schedule.", 'error')
        return redirect(url_for('faculty_main.manage_program_courses', program_id=program_id))
    
    db.session.delete(course)
    db.session.commit()
    flash(f"Course '{course.course_code}' has been deleted successfully.", 'success')
    
    return redirect(url_for('faculty_main.manage_program_courses', program_id=program_id))

@main.route('/school-year-analytics', methods=['GET', 'POST'])
@login_required
def school_year_analytics():

    form = SchoolYearAnalyticsForm()

    # --- 1. GET ACTIVE SCHOOL YEAR ---
    school_year_setting = faculty_term.setting('school_year')
    active_global_year = school_year_setting.value if school_year_setting else None

    # --- 2. GET YEARS FROM SCHEDULE DATA ---
    existing_years_query = db.session.query(TeachingLoad.school_year).distinct().all()
    available_years = {sy[0] for sy in existing_years_query if sy[0]}
    
    # --- 3. GET YEARS FROM HISTORY (This fixes your issue) ---
    history_setting = SystemSetting.query.filter_by(key='school_year_history').first()
    if history_setting:
        try:
            history_list = json.loads(history_setting.value)
            for h_year in history_list:
                available_years.add(h_year)
        except:
            pass # If JSON is corrupt, just ignore it

    # --- 4. COMBINE AND SORT ---
    if active_global_year:
        available_years.add(active_global_year)
    
    sorted_years = sorted(list(available_years), reverse=True)
    form.school_year.choices = [(y, y) for y in sorted_years]

    analytics_data = None
    selected_school_year = None

    # --- 5. HANDLE SELECTION ---
    # The report form submits as GET (?school_year=...) so it never depends on
    # a CSRF token staying in sync with the session. POST is still accepted for
    # older bookmarks/clients.
    if request.method == 'POST':
        if form.validate_on_submit():
            selected_school_year = form.school_year.data
        else:
            # Never fail silently: surface the errors and still honour the
            # submitted year when it is one we actually offer.
            for field, errors in form.errors.items():
                for err in errors:
                    flash(f'{field}: {err}', 'error')
            submitted_year = (request.form.get('school_year') or '').strip()
            if submitted_year in dict(form.school_year.choices):
                selected_school_year = submitted_year
    else:
        requested_year = (request.args.get('school_year') or '').strip()
        if requested_year in dict(form.school_year.choices):
            selected_school_year = requested_year
        elif active_global_year:
            selected_school_year = active_global_year

    if selected_school_year:
        form.school_year.data = selected_school_year

    # --- 6. GENERATE REPORT ---
    if selected_school_year:
        
        faculty_workload = {}
        MAX_UNITS = 30.0
        
        from website.faculty import load_export
        teachers = {u.id: u for u in User.query.filter(User.role.in_(permissions.TEACHING_ROLES)).all()}
        units_of = load_export._Units()
        for sem in SEMESTER_LABELS:
            # the same totals as the Summary of Faculty Loading: each class once, units from the curriculum
            for uid, row in load_export.workload(selected_school_year, sem, user_ids=list(teachers),
                                                 units=units_of).items():
                name = teachers[uid].full_name
                if name not in faculty_workload:
                    faculty_workload[name] = {'sem1': 0, 'sem2': 0, 'sem3': 0, 'total': 0}
                faculty_workload[name][f'sem{sem}'] = row['units']

        for name, data in faculty_workload.items():
            total = data['sem1'] + data['sem2'] + data['sem3']
            data['total'] = total
            higher_load = max(data['sem1'], data['sem2'], data['sem3'])
            percentage = min((higher_load / MAX_UNITS) * 100, 100)
            status_color = 'bg-green-500'
            if higher_load > MAX_UNITS: status_color = 'bg-red-500'
            elif percentage >= 90: status_color = 'bg-yellow-500'
            data['percentage'] = percentage
            data['status_color'] = status_color

        # classes (subject + section, every term of the year) per program, by the section label "BSCS 3A"
        per_program = defaultdict(set)
        programs_by_code = {(p.program_code or '').upper(): p for p in Program.query.all() if p.program_code}
        for load in TeachingLoad.query.filter(TeachingLoad.school_year == selected_school_year,
                                              TeachingLoad.is_published == True).all():
            code = ((load.section or '').split() or [''])[0].upper()
            if code in programs_by_code:
                per_program[code].add(((load.course_code or '').upper().replace(' ', ''), (load.section or '').upper()))
        program_stats = sorted(({'program_name': programs_by_code[c].program_name or programs_by_code[c].title or c,
                                 'class_count': len(v)} for c, v in per_program.items()),
                               key=lambda x: -x['class_count'])

        analytics_data = {
            'faculty_workload': sorted(faculty_workload.items(), key=lambda item: item[1]['total'], reverse=True),
            'program_stats': program_stats
        }

    return render_template('faculty/school_year_analytics.html', title='School Year Analytics', 
                           form=form, analytics_data=analytics_data, school_year=selected_school_year)

@main.route('/my-analytics')
@login_required
def my_analytics():

    # Every term the user has published classes in, with the totals of the Summary of Faculty Loading
    from website.faculty import load_export
    workload_by_sy = defaultdict(lambda: {n: {'classes': 0, 'units': 0} for n in SEMESTER_LABELS})
    years = sorted({sy for (sy,) in db.session.query(TeachingLoad.school_year).filter(
        TeachingLoad.user_id == current_user.id, TeachingLoad.is_published == True).distinct().all() if sy}, reverse=True)
    units_of = load_export._Units()
    for school_year in years:
        for semester in SEMESTER_LABELS:
            row = load_export.workload(school_year, semester, user_ids=[current_user.id], units=units_of).get(current_user.id)
            if row:
                workload_by_sy[school_year][semester] = {'classes': row['classes'], 'units': row['units']}

    return render_template('faculty/my_analytics.html', title='My Analytics', workload_by_sy=workload_by_sy,
                           labels=SEMESTER_LABELS)

@main.route('/request-substitution')
@login_required
def request_substitution():
    
    # This route now simply redirects to the schedule page in "request mode"
    return redirect(url_for('faculty_main.my_schedule', request_sub='true'))

@main.route('/substitution/accept/<int:request_id>')
@login_required
def accept_substitution_request(request_id):

    sub_request = SubstitutionRequest.query.get_or_404(request_id)

    if sub_request.status != 'pending':
        flash('This substitution request is no longer available.', 'warning')
        return redirect(url_for('faculty_main.dashboard'))
    
    if sub_request.original_teacher_id == current_user.id:
        flash('You cannot accept your own substitution request.', 'error')
        return redirect(url_for('faculty_main.dashboard'))

    # Update the request
    sub_request.status = 'accepted'
    sub_request.substitute_teacher_id = current_user.id
    db.session.commit()


    flash(f'You have successfully accepted the request to substitute for {sub_request.original_teacher.full_name}. Thank you!', 'success')
    return redirect(url_for('faculty_main.my_schedule'))

@main.route('/section-schedule/delete/<int:schedule_id>', methods=['POST'])
@login_required
def delete_section_schedule(schedule_id):
    """
    Deletes a schedule and ensures redirection back to the correct Section Grid
    by parsing the Section Name instead of the Course Program.
    """

    blocked = term_closed_response()
    if blocked:
        return blocked

    delete_form = DeleteScheduleForm()
    if delete_form.validate_on_submit():
        schedule_to_delete = TeachingLoad.query.get_or_404(schedule_id)
        permissions.require_label(schedule_to_delete.section)

        # 1. Capture the Full Section String (e.g., "BSCS 1A")
        full_section_name = schedule_to_delete.section
        
        # 2. Capture Semester (term row first, then the course row)
        semester = load_semester(schedule_to_delete)

        # 3. Determine the correct Program based on the Section Name prefix
        # This ensures that deleting a GENED course still returns you to the BSCS grid.
        target_program = None
        target_section_name = ""
        
        # Programs without a code (possible in older data) cannot own a section label: skip them
        all_programs = [p for p in Program.query.all() if (p.program_code or '').strip()]
        # Sort by length descending to match "BSCS" before "BS" if names overlap
        all_programs.sort(key=lambda p: len(p.program_code.strip()), reverse=True)
        label = (full_section_name or '').strip()

        for prog in all_programs:
            # "BSCS 1A" belongs to BSCS: the whole code, then a space
            code = prog.program_code.strip()
            if label.upper() == code.upper() or label.upper().startswith(code.upper() + ' '):
                target_program = prog
                # Remove the program code to get just "1A"
                target_section_name = label[len(code):].strip()
                break
        
        # 4. Delete the schedule (and its term row)
        notices = load_notices.Notices(current_user.id)                      # 2026-12-I (3.6)
        notices.add(load_notices.snapshot(schedule_to_delete, semester), None)
        TeachingLoadTerm.query.filter_by(teaching_load_id=schedule_to_delete.id).delete()
        db.session.delete(schedule_to_delete)
        notices.store()
        db.session.commit()
        notices.deliver()
        flash('Schedule has been deleted successfully.', 'success')

        # 5. Redirect
        if target_program and target_section_name:
            return redirect(url_for('faculty_main.section_schedule_grid', 
                                    program_id=target_program.id, 
                                    section_name=target_section_name, 
                                    semester=semester))
        else:
            # Fallback if parsing fails
            flash('Could not determine section details for redirection. Returned to Hub.', 'warning')
            return redirect(url_for('faculty_main.manage_section_schedule_hub'))

    else:
        flash('Invalid delete request.', 'error')
        return redirect(url_for('faculty_main.manage_section_schedule_hub'))

@main.route('/section/delete/<int:section_id>', methods=['POST'])
@login_required
def delete_section(section_id):
    """Phase 8: delete only an unused section. A section with schedules, students,
    class records or registration forms is refused (archive it instead). The class
    records (faculty_assignments) used to be deleted silently here."""
    return _section_action(section_id, 'delete')


@main.route('/section/archive/<int:section_id>', methods=['POST'])
@login_required
def archive_section(section_id):
    return _section_action(section_id, 'archive')


@main.route('/section/restore/<int:section_id>', methods=['POST'])
@login_required
def restore_section(section_id):
    return _section_action(section_id, 'restore')


def _section_action(section_id, action):
    from website.curriculum.service import Actor
    from website.sections import protection
    section = Section.query.get_or_404(section_id)
    permissions.require_program(section.program)
    actor = Actor(current_user.full_name, current_user.role)
    try:
        if action == 'delete':
            msg = 'Section "%s" has been deleted.' % protection.delete(actor, section_id)
        elif action == 'archive':
            sec = protection.archive(actor, section_id, request.form.get('reason'))
            msg = 'Section "%s" archived: its schedules and records are kept, it takes no new students.' % protection.display_name(sec)
        else:
            sec = protection.restore(actor, section_id, request.form.get('reason'))
            msg = 'Section "%s" restored.' % protection.display_name(sec)
        db.session.commit()
        flash(msg, 'success')
    except protection.SectionError as e:
        db.session.rollback()
        flash(' '.join(e.messages), 'error')
    return redirect(url_for('faculty_main.manage_section_schedule_hub'))

@main.route('/download-curriculum-template')
@login_required
def download_template():
    """Serves the pre-made curriculum Excel template file."""
    # The 'static' directory is the root. We specify the subdirectory 'downloads'.
    try:
        return send_from_directory(
            'static/downloads', 
            'curriculum_template.xlsx', 
            as_attachment=True
        )
    except FileNotFoundError:
        flash('Error: The template file could not be found on the server.', 'error')
        return redirect(url_for('faculty_main.manage_programs'))
    
@main.route('/api/get-sections/<program_id>/sem/<int:semester>')
@login_required
def get_sections(program_id, semester):
    # 1. Query ALL sections for this program and semester
    all_program_sections = [s for s in Section.query.filter_by(program_id=program_id)
                            if s.semester == semester or (semester == open_section_semester() and s.is_active)]
    
    valid_sections = []
    
    for s in all_program_sections:
        # Extract Year Level from Name (e.g. "BSCS 2A" -> 2, "1B" -> 1)
        # We look for the first digit in the name
        year_level = 0
        import re
        match = re.search(r'\d+', s.name)
        if match:
            year_level = int(match.group())

        valid_sections.append({
            'id': s.name, 
            'text': s.name,
            'year': year_level # <--- Sending Year to Frontend
        })

    # 2. Natural Sort
    try:
        valid_sections.sort(key=lambda s: _natural_sort_key(s['text']))
    except:
        valid_sections.sort(key=lambda x: x['text'])
    
    return jsonify({'sections': valid_sections})

@main.route('/manage-rooms', methods=['GET', 'POST'])
@login_required
def manage_rooms():

    form = RoomForm()
    if request.method == 'POST':
        permissions.require('rooms.manage')
    if form.validate_on_submit():
        # Check if exists (Case insensitive check)
        existing = Room.query.filter(func.lower(Room.room_name) == func.lower(form.room_name.data)).first()
        if existing:
            flash('That room already exists.', 'error')
        else:
            new_room = Room(room_name=form.room_name.data)
            db.session.add(new_room)
            db.session.commit()
            flash('Room added successfully.', 'success')
        return redirect(url_for('faculty_main.manage_rooms'))

    # --- FIX: NATURAL SORTING LOGIC ---
    # 1. Fetch all rooms unsorted
    rooms_raw = Room.query.all()

    # 2. Sort the list naturally (e.g., "Room 10" after "Room 9")
    rooms = sorted(rooms_raw, key=lambda r: _natural_sort_key(r.room_name))
    # ----------------------------------

    return render_template('faculty/manage_rooms.html', title='Manage Rooms', form=form, rooms=rooms)

@main.route('/delete-room/<int:room_id>', methods=['POST'])
@login_required
def delete_room(room_id):
    
    room = Room.query.get_or_404(room_id)


    usage_check = TeachingLoad.query.filter_by(room=room.room_name).first()

    if usage_check:
        flash(f"Cannot delete '{room.room_name}' because it is currently assigned to a class schedule.", 'error')
        return redirect(url_for('faculty_main.manage_rooms'))
    # ------------------------------------------------------

    db.session.delete(room)
    db.session.commit()
    flash('Room deleted successfully.', 'success')
    return redirect(url_for('faculty_main.manage_rooms'))


@main.route('/reset-slots')
@login_required
def reset_time_slots():
    
    # 1. Clear existing slots
    TimeSlot.query.delete()
    db.session.commit()
    
    # 2. Generate 30-min intervals from 7:00 AM to 9:00 PM
    start_time = datetime.strptime("07:00", "%H:%M")
    end_limit = datetime.strptime("21:00", "%H:%M")
    
    current = start_time
    while current < end_limit:
        next_time = current + timedelta(minutes=30)
        # Create slot
        new_slot = TimeSlot(start_time=current.time(), end_time=next_time.time(), is_default=True)
        db.session.add(new_slot)
        current = next_time
        
    db.session.commit()
    return "Time Slots Reset to 30-minute intervals! <a href='/dashboard'>Go Back</a>"


@main.route('/api/check-availability', methods=['GET'])
@login_required
def check_availability():
    # 1. Get Parameters
    day = request.args.get('day')
    start_str = request.args.get('start')
    end_str = request.args.get('end')
    semester = request.args.get('semester')
    exclude_id = request.args.get('exclude_id', type=int) # <--- NEW PARAMETER

    # 2. Get Active School Year
    school_year_setting = faculty_term.setting('school_year')
    active_sy = school_year_setting.value.strip() if school_year_setting and school_year_setting.value else None

    if not (day and start_str and end_str and active_sy):
        return jsonify({'busy_rooms': [], 'busy_sections': [], 'busy_faculty': []})

    try:
        # 3. Parse Time (accepts both the native picker's 24h "19:00" and
        #    older 12h "07:00 PM" values)
        time_start = parse_time_input(start_str)
        time_end = parse_time_input(end_str)
        if not time_start or not time_end:
            return jsonify({'busy_rooms': [], 'busy_sections': [], 'busy_faculty': []})

        # 4. Query Overlapping Schedules
        query = db.session.query(
            TeachingLoad.room,
            TeachingLoad.section,
            TeachingLoad.user_id
        ).filter(
            TeachingLoad.school_year == active_sy,
            TeachingLoad.day == day,
            TeachingLoad.time_start < time_end,
            TeachingLoad.time_end > time_start
        )
        if semester:
            # New loads record their term in teaching_load_terms; legacy loads
            # still fall back to the semester of their course row.
            query = query.filter(TeachingLoad.id.in_(load_ids_for_semester(semester)))

        # 5. EXCLUDE CURRENT SCHEDULE IF EDITING (The Fix)
        if exclude_id:
            query = query.filter(TeachingLoad.id != exclude_id)

        conflicts = query.all()

        # 6. Extract Data
        busy_rooms = [c.room for c in conflicts if c.room]
        busy_faculty = [str(c.user_id) for c in conflicts if c.user_id]
        
        busy_sections = []
        for c in conflicts:
            # Handle "BSCS 2A" vs "2A" mismatch
            if c.section and ' ' in c.section:
                busy_sections.append(c.section.split(' ', 1)[1]) 
            else:
                busy_sections.append(c.section)

        return jsonify({
            'busy_rooms': list(set(busy_rooms)), 
            'busy_sections': list(set(busy_sections)),
            'busy_faculty': list(set(busy_faculty))
        })

    except Exception as e:
        print(f"API Error: {e}")
        return jsonify({'busy_rooms': [], 'busy_sections': [], 'busy_faculty': []})
    

@main.route('/room-schedule', defaults={'room_id': None})
@main.route('/room-schedule/<int:room_id>')
@login_required
def room_schedule(room_id):

    # 1. Get System Settings
    semester_setting = faculty_term.setting('current_semester')
    active_sy_setting = faculty_term.setting('school_year')
    
    current_semester = int(semester_setting.value) if semester_setting else 1
    active_school_year = active_sy_setting.value.strip() if active_sy_setting and active_sy_setting.value else None

    # 2. Get All Rooms (Natural Sort)
    all_rooms_raw = Room.query.all()
    def room_sort_key(r):
        return [int(text) if text.isdigit() else text.lower() for text in re.split('([0-9]+)', r.room_name)]
    all_rooms = sorted(all_rooms_raw, key=room_sort_key)
    
    selected_room = None
    room_schedules = []
    
    if room_id:
        selected_room = Room.query.get_or_404(room_id)
        if active_school_year:
            # Fetch schedules for this room
            room_schedules = db.session.query(TeachingLoad)\
                .join(TeachingLoad.teacher)\
                .filter(
                    TeachingLoad.room == selected_room.room_name,
                    TeachingLoad.school_year == active_school_year,
                    TeachingLoad.id.in_(load_ids_for_semester(current_semester))
                ).options(joinedload(TeachingLoad.teacher)).all()

    # --- 3. DYNAMIC WATERFALL GRID LOGIC ---
    # Map schedules to days
    schedules_by_day = defaultdict(list)
    for s in room_schedules:
        schedules_by_day[s.day].append(s)

    schedule_grid_data = []
    today_date = datetime.now().date()
    
    # Standard Range: 7:00 AM to 9:00 PM
    current_time = datetime.combine(today_date, datetime.strptime("07:00", "%H:%M").time())
    limit_time = datetime.combine(today_date, datetime.strptime("21:00", "%H:%M").time())
    
    # Extend if late classes exist
    if room_schedules:
        max_end = max(s.time_end for s in room_schedules)
        max_end_dt = datetime.combine(today_date, max_end)
        if max_end_dt > limit_time: limit_time = max_end_dt

    while current_time < limit_time:
        row_start = current_time
        
        # Look Ahead Logic
        next_hard_stop = None
        has_class_starting_now = False
        
        for day in DAYS_OF_WEEK:
            for sched in schedules_by_day[day]:
                s_start = datetime.combine(today_date, sched.time_start)
                if s_start == row_start: has_class_starting_now = True
                elif s_start > row_start: 
                    if next_hard_stop is None or s_start < next_hard_stop: next_hard_stop = s_start

        row_end = row_start + timedelta(minutes=30)
        
        if not has_class_starting_now and next_hard_stop:
            gap_minutes = (next_hard_stop - row_start).total_seconds() / 60
            if gap_minutes <= 120: row_end = next_hard_stop

        # Fill Row
        row_days = []
        max_end_found = row_end
        
        for day in DAYS_OF_WEEK:
            found_sched = None
            for sched in schedules_by_day[day]:
                s_start = datetime.combine(today_date, sched.time_start)
                s_end = datetime.combine(today_date, sched.time_end)
                
                if s_start == row_start:
                    found_sched = sched
                    if s_end > max_end_found: max_end_found = s_end
                    break
            row_days.append(found_sched)
        
        row_end = max_end_found
        start_str = row_start.strftime('%I:%M').lstrip('0')
        end_str = row_end.strftime('%I:%M %p').lstrip('0')

        schedule_grid_data.append({
            'display_time': f"{start_str} - {end_str}",
            'days': row_days
        })
        
        current_time = row_end

    return render_template('faculty/room_schedule.html', 
                           title='Room Utilization', 
                           all_rooms=all_rooms, 
                           selected_room=selected_room,
                           schedule_grid=schedule_grid_data,
                           days=DAYS_OF_WEEK,
                           semester=current_semester,
                           school_year=active_school_year)


@main.route('/section-grid/publish/<program_id>/sec<section_name>/sem<int:semester>', methods=['POST'])
@login_required
def publish_section_schedule(program_id, section_name, semester):

    blocked = term_closed_response(
        'faculty_main.section_schedule_grid',
        program_id=program_id, section_name=section_name, semester=semester)
    if blocked:
        return blocked

    program = Program.query.get_or_404(program_id)
    permissions.require_program(program)
    full_section_name = f"{program.program_code} {section_name}"
    
    # Get all DRAFTS for this section
    year = faculty_term.setting('school_year')
    drafts = TeachingLoad.query.filter_by(
        section=full_section_name,
        school_year=year.value if year else None,            # 2026-12-I: a forgotten draft of last year stays a draft
        is_published=False 
    ).filter(
        TeachingLoad.id.in_(load_ids_for_semester(semester, program_id))
    ).with_for_update().populate_existing().all()            # two clicks at once: the second one finds nothing to publish

    if not drafts:
        flash('No changes to save.', 'info')
        return redirect(url_for('faculty_main.section_schedule_grid', program_id=program_id, section_name=section_name, semester=semester))

    # Publish and Notify
    count = 0
    notices = load_notices.Notices(current_user.id)                      # 2026-12-I (3.6)
    for load in drafts:
        load.is_published = True
        notices.add(None, load_notices.snapshot(load, semester))
        count += 1
        if notices.mode != load_notices.BEFORE:
            continue
        
        # Send the notification NOW
        schedule_details = {
            'course': f"{load.course_code}", 
            'section': load.section, 
            'day': load.day, 
            'time': f"{load.time_start.strftime('%I:%M %p')} - {load.time_end.strftime('%I:%M %p')}", 
            'room': load.room
        }
        send_schedule_update_email(load.teacher, schedule_details, 'added')

    notices.store()
    db.session.commit()
    notices.deliver()
    flash(f'Successfully saved and published {count} classes. ' + (
        'Faculty members have been notified.' if notices.mode != load_notices.OFF else 'Notices to teachers are switched off.'), 'success')
    
    return redirect(url_for('faculty_main.section_schedule_grid', program_id=program_id, section_name=section_name, semester=semester))

@main.route('/my-salary', methods=['GET', 'POST'])
@login_required
def my_salary():

    # 1. Handle Rate Update
    form = UpdateRateForm()
    if form.validate_on_submit():
        current_user.hourly_rate = form.hourly_rate.data
        db.session.commit()
        flash('Hourly rate updated successfully.', 'success')
        return redirect(url_for('faculty_main.my_salary'))
    
    if request.method == 'GET':
        form.hourly_rate.data = current_user.hourly_rate

    # 2. Determine Date Range
    today = datetime.now().date()
    start_date_str = request.args.get('start_date')
    end_date_str = request.args.get('end_date')

    if start_date_str and end_date_str:
        start_date = datetime.strptime(start_date_str, '%Y-%m-%d').date()
        end_date = datetime.strptime(end_date_str, '%Y-%m-%d').date()
    else:
        # Default Logic (5th and 20th cut-offs)
        if today.day <= 5:
            # Previous Month 16-End
            if today.month == 1:
                start_date = datetime(today.year - 1, 12, 16).date()
                end_date = datetime(today.year - 1, 12, 31).date()
            else:
                import calendar
                last_day = calendar.monthrange(today.year, today.month - 1)[1]
                start_date = datetime(today.year, today.month - 1, 16).date()
                end_date = datetime(today.year, today.month - 1, last_day).date()
        elif today.day <= 20:
             # Current Month 1-15
             start_date = datetime(today.year, today.month, 1).date()
             end_date = datetime(today.year, today.month, 15).date()
        else:
             # Current Month 16-End
             import calendar
             last_day = calendar.monthrange(today.year, today.month)[1]
             start_date = datetime(today.year, today.month, 16).date()
             end_date = datetime(today.year, today.month, last_day).date()

    # --- HELPER: Fix Time Calculation (Solves Negative Hours) ---
    def calc_duration(t_start, t_end):
        # If time is 00:xx (Midnight), treat as 12:xx (Noon)
        if t_end.hour == 0: t_end = t_end.replace(hour=12)
        if t_start.hour == 0: t_start = t_start.replace(hour=12)
        
        d1 = datetime.combine(datetime.min, t_start)
        d2 = datetime.combine(datetime.min, t_end)
        
        # Calculate difference in hours
        diff = (d2 - d1).total_seconds() / 3600
        
        # Safety: Return absolute value to prevent negative pay
        return abs(diff)

    # 3. CALCULATE SCHEDULED HOURS
    total_scheduled_hours = 0
    active_loads = TeachingLoad.query.filter_by(user_id=current_user.id).all()
    
    delta = timedelta(days=1)
    curr = start_date
    while curr <= end_date:
        day_name = curr.strftime("%A")
        for load in active_loads:
            if load.day == day_name:
                # Use Helper
                dur = calc_duration(load.time_start, load.time_end)
                total_scheduled_hours += dur
        curr += delta

    # 4. CALCULATE DEDUCTIONS (Absences)
    absences = SubstitutionRequest.query.filter(
        SubstitutionRequest.original_teacher_id == current_user.id,
        SubstitutionRequest.date_of_absence >= start_date,
        SubstitutionRequest.date_of_absence <= end_date,
        SubstitutionRequest.status.in_(['pending', 'accepted', 'completed'])
    ).all()

    total_deduction_hours = 0
    deduction_details = []
    
    for abs_req in absences:
        load = abs_req.teaching_load
        # Use Helper
        dur = calc_duration(load.time_start, load.time_end)
        total_deduction_hours += dur
        deduction_details.append({
            'date': abs_req.date_of_absence,
            'course': load.course_code,
            'hours': round(dur, 2),
            'status': abs_req.status
        })

    # 5. CALCULATE ADDITIONS (Substitutions)
    substitutions = SubstitutionRequest.query.filter(
        SubstitutionRequest.substitute_teacher_id == current_user.id,
        SubstitutionRequest.date_of_absence >= start_date,
        SubstitutionRequest.date_of_absence <= end_date,
        SubstitutionRequest.status == 'completed'
    ).all()

    total_sub_hours = 0
    sub_details = []
    
    for sub in substitutions:
        load = sub.teaching_load
        # Use Helper
        dur = calc_duration(load.time_start, load.time_end)
        total_sub_hours += dur
        sub_details.append({
            'id': sub.id,          # <--- Add ID
            'status': sub.status,  # <--- Add Status
            'date': sub.date_of_absence,
            'course': load.course_code,
            'original_teacher': sub.original_teacher.full_name,
            'hours': round(dur, 2)
        })

    # 6. FINAL MATH
    rate = current_user.hourly_rate or 0
    net_hours = total_scheduled_hours - total_deduction_hours + total_sub_hours
    gross_pay = net_hours * rate

    return render_template('faculty/my_salary.html', title='My Salary',
                           form=form,
                           start_date=start_date, end_date=end_date,
                           rate=rate,
                           total_scheduled_hours=round(total_scheduled_hours, 2),
                           total_deduction_hours=round(total_deduction_hours, 2),
                           total_sub_hours=round(total_sub_hours, 2),
                           net_hours=round(net_hours, 2),
                           gross_pay=round(gross_pay, 2),
                           deduction_details=deduction_details,
                           sub_details=sub_details)

@main.route('/substitution/upload-proof/<int:request_id>', methods=['GET', 'POST'])
@login_required
def upload_proof(request_id):
    sub_request = SubstitutionRequest.query.get_or_404(request_id)
    
    # Security: Only the substitute OR the original teacher (if makeup/online) can upload
    if sub_request.substitute_teacher_id != current_user.id and sub_request.original_teacher_id != current_user.id:
        flash('You are not authorized to upload proof for this class.', 'error')
        return redirect(url_for('faculty_main.dashboard'))

    form = UploadProofForm()
    
    if form.validate_on_submit():
        if form.proof.data:
            file = form.proof.data
            filename = secure_filename(f"proof_{sub_request.id}_{current_user.id}_{file.filename}")
            
            # Ensure directory exists
            upload_dir = current_app.config['UPLOAD_FOLDER']
            if not os.path.exists(upload_dir):
                os.makedirs(upload_dir)
                
            file.save(os.path.join(upload_dir, filename))
            
            # Save to DB
            sub_request.proof_file = filename
            sub_request.status = 'completed' # Auto-mark as completed when proof is sent
            db.session.commit()
            
            flash('Proof uploaded successfully. The request is now marked as Completed.', 'success')
            return redirect(url_for('faculty_main.view_notifications')) # Or redirect to My Schedule

    return render_template('faculty/upload_proof.html', title='Upload Proof', form=form, sub_request=sub_request)

def _account_action(back, action, user_id, *args, done='%s'):
    """Run one account change of website/faculty/accounts.py: commit, or change nothing."""
    try:
        res = action(accounts.actor_from(current_user), user_id, *args)
        db.session.commit()
        flash(done % (res if isinstance(res, str) else res.full_name), 'success')
    except accounts.AccountError as e:
        db.session.rollback()
        flash(str(e), 'error')
    return redirect(url_for(back))


@main.route('/user/<int:user_id>/role', methods=['POST'])
@login_required
def edit_user_role(user_id):
    program = db.session.get(Program, request.form.get('program_id') or '')
    return _account_action('faculty_main.user_management', accounts.change_role, user_id, request.form.get('role'),
                           request.form.get('department'), program, request.form.get('reason'),
                           _held_programs_from_form(), done='The role of "%s" was changed.')


def _holds_any(program_codes):
    """SQL condition: the user (a dean) holds one of these programs."""
    return db.session.query(DeanProgram.user_id).join(Program, DeanProgram.program_id == Program.id).filter(
        DeanProgram.user_id == User.id, Program.program_code.in_(list(program_codes) or [''])).exists()


def _held_programs_from_form():
    """The programs ticked for a dean (form field dean_programs, repeated)."""
    ids = [i for i in request.form.getlist('dean_programs') if i]
    return Program.query.filter(Program.id.in_(ids)).order_by(Program.program_code).all() if ids else []


@main.route('/user/<int:user_id>/deactivate', methods=['POST'])
@login_required
def deactivate_user(user_id):
    return _account_action('faculty_main.user_management', accounts.deactivate, user_id, request.form.get('reason'),
                           done='"%s" was deactivated and can no longer sign in. Grades and schedules are kept.')


@main.route('/user/<int:user_id>/reactivate', methods=['POST'])
@login_required
def reactivate_user(user_id):
    return _account_action('faculty_main.user_management', accounts.reactivate, user_id,
                           done='"%s" can sign in again.')


@main.route('/user/delete/<int:user_id>', methods=['POST'])
@login_required
def delete_user(user_id):
    """2026-12-H (CR-5): only an account without grades, classes, schedule or payroll records."""
    return _account_action('faculty_main.user_management', accounts.delete, user_id, done='User "%s" deleted successfully.')

# ===========================================================================
# GRADING SYSTEM (merged from grading blueprint)
# ===========================================================================



def grading_check_prerequisites(student_id, subject_id):
    target_subject = Subject.query.get(subject_id)
    student = Applicant.query.get(student_id)
    if not target_subject or not student:
        return False, "Student or subject not found"
    if not target_subject.prerequisites.count():
        return True, "Allowed"
    for prereq in target_subject.prerequisites:
        passed = False
        # any passing attempt counts (a retake has its own row since 2026-12-H)
        passed = Grade.query.filter(Grade.student_id == student.applicant_id, Grade.subject_id == prereq.id,
                                    Grade.final_grade_point <= 3.0).first() is not None
        if not passed:
            return False, f"Missing Prerequisite: {prereq.subject_code} - {prereq.subject_title}"
    return True, "Allowed"


def grading_get_admin_program_scope():
    """None = every program; else the list of program codes (an empty scope matches nothing)."""
    return permissions.scope_codes_sql()


def grading_admin_required(f):
    """Kept as a marker of the grading records screens; the rule itself is in permissions.ENDPOINTS."""
    return f


def grading_require_student(student):
    """A dean / program chair only opens students of the own programs - also by typing an ID."""
    program = db.session.get(Program, grading_student_program_id(student) or '')
    if permissions.program_scope() is not None:
        permissions.require_program(program)


def grading_faculty_id():
    """id of the logged-in faculty member for grading queries.

    Grades and class assignments are keyed by this id. Identity is now a single
    `users` row, so there is no twin account to resolve any more.
    """
    user = current_user
    if not user.is_authenticated:
        return None
    return user.id


def grading_active_term():
    """(school year, semester) currently open, or (None, None) if unset."""
    year_row = faculty_term.setting('school_year')
    sem_row = faculty_term.setting('current_semester')
    school_year = year_row.value.strip() if year_row and year_row.value else None
    semester = int(sem_row.value) if sem_row and str(sem_row.value).strip().isdigit() else None
    return school_year, semester


@main.route('/logout')
def grading_logout():
    from website.faculty.auth.routes import login_page_for
    target = login_page_for(current_user) if current_user.is_authenticated else url_for('faculty_auth.login')
    logout_user()
    return redirect(target)

# ---------------------------------------------------------------------------
# Admin Routes
# ---------------------------------------------------------------------------

@main.route("/grading-admin/maintenance", methods=['GET', 'POST'])
@login_required
@grading_admin_required
def grading_admin_maintenance():
    if current_user.role != 'superadmin':
        flash('Only the superadministrator can manage maintenance mode.', 'danger')
        return redirect(url_for('faculty_main.grading_admin_dashboard'))

    if request.method == 'POST':
        action = request.form.get('action')
        new_value = '1' if action == 'enable' else '0'
        row = db.session.execute(
            text("SELECT setting_key FROM system_settings WHERE setting_key = 'maintenance_mode'")
        ).fetchone()
        if row:
            db.session.execute(
                text("UPDATE system_settings SET setting_value = :v WHERE setting_key = 'maintenance_mode'"),
                {'v': new_value}
            )
        else:
            db.session.execute(
                text("INSERT INTO system_settings (setting_key, setting_value) VALUES ('maintenance_mode', :v)"),
                {'v': new_value}
            )
        db.session.commit()
        flash(
            "Maintenance mode ENABLED. All systems are now offline." if new_value == '1'
            else "Maintenance mode DISABLED. All systems are back online.",
            "success"
        )
        return redirect(url_for('faculty_main.grading_admin_maintenance'))

    row = db.session.execute(
        text("SELECT setting_value FROM system_settings WHERE setting_key = 'maintenance_mode'")
    ).fetchone()
    maintenance_on = bool(row and row[0] == '1')
    return render_template(
        'grading/admin/admin_maintenance.html',
        title='System Maintenance', active_nav='maintenance',
        maintenance_on=maintenance_on
    )


@main.route("/grading-admin/dashboard")
@login_required
@grading_admin_required
def grading_admin_dashboard():
    scope = grading_get_admin_program_scope()

    pending_approvals = User.query.filter_by(role='faculty', can_edit=False).count()
    faculty_count = User.query.filter_by(role='faculty', can_edit=True).count()

    student_query = Applicant.query.join(Section).join(Program)
    if scope:
        student_query = student_query.filter(Program.program_code.in_(scope))
    student_count = student_query.count()

    dist_query = db.session.query(
        Program.program_code, func.count(Applicant.applicant_id)
    ).select_from(Program).join(Program.sections).join(Section.students if hasattr(Section, 'students') else Section.applicants, isouter=True)
    if scope:
        dist_query = dist_query.filter(Program.program_code.in_(scope))

    try:
        student_dist_results = dist_query.group_by(Program.program_code).all()
    except Exception:
        student_dist_results = []

    student_dist_labels = [row[0] for row in student_dist_results]
    student_dist_data = [row[1] for row in student_dist_results]

    all_students = student_query.all()
    deans_listers_total = 0
    presidents_listers_total = 0
    deans_listers_by_program = defaultdict(int)
    presidents_listers_by_program = defaultdict(int)

    for student in all_students:
        gwa = student.calculate_gwa(year=1, semester=1)
        if gwa > 0:
            grades_for_semester = [
                g for g in student.grades
                if g.subject.year_level == 1 and g.subject.semester == 1
            ]
            has_low_grade = any(
                g.final_grade > 2.25
                for g in grades_for_semester
                if g.final_grade is not None
            )
            if not has_low_grade:
                program_code = student.section.program.program_code if student.section and student.section.program else 'Unknown'
                if gwa <= 1.25:
                    presidents_listers_total += 1
                    presidents_listers_by_program[program_code] += 1
                elif gwa <= 1.75:
                    deans_listers_total += 1
                    deans_listers_by_program[program_code] += 1

    all_programs_query = Program.query.order_by(Program.program_code)
    if scope:
        all_programs_query = all_programs_query.filter(Program.program_code.in_(scope))
    all_program_codes = [p.program_code for p in all_programs_query.all()]
    pl_data = [presidents_listers_by_program.get(code, 0) for code in all_program_codes]
    dl_data = [deans_listers_by_program.get(code, 0) for code in all_program_codes]

    return render_template(
        'grading/admin/dashboard.html',
        title='Grading Admin Dashboard', active_nav='dashboard',
        pending_approvals=pending_approvals,
        student_count=student_count,
        faculty_count=faculty_count,
        deans_listers=deans_listers_total,
        presidents_listers=presidents_listers_total,
        student_dist_labels=json.dumps(student_dist_labels),
        student_dist_data=json.dumps(student_dist_data),
        honor_labels=json.dumps(all_program_codes),
        pl_data=json.dumps(pl_data),
        dl_data=json.dumps(dl_data)
    )


@main.route("/grading-admin/approvals")
@login_required
@grading_admin_required
def grading_admin_approvals():
    # Phase 2: this screen duplicated the dean's approval queue once both
    # portals shared the `users` table. The queue now lives in one place.
    return redirect(url_for('faculty_main.pending_approvals'))


@main.route("/grading-admin/student_records")
@login_required
@grading_admin_required
def grading_student_records():
    scope = grading_get_admin_program_scope()
    search_query = request.args.get('search', '')
    program_filter = request.args.get('program', '')
    section_filter = request.args.get('section', '')

    students_query = Applicant.query.join(Section).join(Program).order_by(Applicant.last_name)
    if scope:
        students_query = students_query.filter(Program.program_code.in_(scope))

    if search_query:
        search_term = f"%{search_query}%"
        students_query = students_query.filter(
            db.or_(
                Applicant.old_student_id.ilike(search_term),
                Applicant.first_name.ilike(search_term),
                Applicant.last_name.ilike(search_term)
            )
        )
    if program_filter:
        students_query = students_query.filter(Program.id == program_filter)
    if section_filter:
        sections = [s.strip().upper() for s in section_filter.split(',')]
        students_query = students_query.filter(func.upper(Section.name).in_(sections))

    programs_query = Program.query.order_by(Program.program_code)
    if scope:
        programs_query = programs_query.filter(Program.program_code.in_(scope))
    programs = programs_query.all()
    students = students_query.all()

    return render_template(
        'grading/admin/student_records.html',
        title="Student Records", active_nav='student_records',
        students=students, programs=programs,
        search_query=search_query, program_filter=program_filter,
        section_filter=section_filter
    )


def grading_student_program_id(student):
    """Program of a student for the grading screens (P1-15).

    Students without a section (irregular, not yet sectioned, or moved out of a
    deleted section) used to crash the grade view with
    AttributeError: 'NoneType' object has no attribute 'program_id'.
    Fall back to the program the student applied/enrolled for.
    """
    if student.section is not None:
        return student.section.program_id
    if student.program_choice:
        prog = Program.query.filter(func.trim(Program.title) == student.program_choice.strip()).first()
        if prog:
            return prog.id
    return None


def grading_subjects_for_term(student, year, semester):
    """The subject list of a student's grade screens for one term.

    The rows of the legacy `subjects` table are the source of grades, but
    `subject_code` is UNIQUE globally: a subject several programs share
    (GE 109, PATHFIT 4, ...) has a single row filed under one program. The
    sections of the other programs therefore also need the codes of their own
    curriculum, resolved the same way the grade sheets resolve them
    (website.grading.classes.subject_ids), or shared subjects disappear.
    """
    program_id = grading_student_program_id(student)
    found = Subject.query.filter_by(
        program_id=program_id, year_level=year, semester=semester
    ).order_by(Subject.subject_title).all()
    if student.section is None:
        return found

    from website.faculty import scheduling
    from website.grading.classes import subject_ids

    version = scheduling.get_section_version(student.section, program_id)
    codes = [s.subject_code for s in scheduling.subjects_for(version, year, semester)]
    if not codes:
        return found
    ids = set(subject_ids(codes).values()) - {s.id for s in found}
    if not ids:
        return found
    # Only codes filed under ANOTHER program are missing from `found` because of
    # the global UNIQUE(subject_code). A code of this program keeps its legacy
    # term layout, so the screen's existing lists do not change.
    extra = [s for s in Subject.query.filter(Subject.id.in_(ids)).all()
             if s.program_id != program_id]
    if not extra:
        return found
    return sorted(found + extra, key=lambda s: (s.subject_title or '', s.subject_code or ''))


@main.route("/grading-admin/student/<int:student_id>/grades")
@login_required
@grading_admin_required
def grading_view_student_grades(student_id):
    student = Applicant.query.get_or_404(student_id)
    grading_require_student(student)

    selected_year = request.args.get('year', 1, type=int)
    selected_semester = request.args.get('semester', 1, type=int)

    all_subjects = grading_subjects_for_term(student, selected_year, selected_semester)

    from website.grading import admin_edit
    from website.grading.classes import latest_by_subject
    can_edit = permissions.can('grades.admin_edit') and admin_edit.enabled()        # 2026-12-I (3.5a)
    records = admin_edit.records_of(student.applicant_id) if can_edit else []       # newest first: the same rows give the latest attempts
    grades_dict = {r['grade'].subject_id: r['grade'] for r in reversed(records)} if can_edit else latest_by_subject(student.applicant_id)

    display_data = [{'subject': s, 'grade': grades_dict.get(s.id)} for s in all_subjects]

    total_points = total_units_graded = total_units_enrolled = 0
    for item in display_data:
        subject = item['subject']
        grade = item['grade']
        total_units_enrolled += float(subject.units)
        if grade and grade.final_grade_point is not None:
            total_points += grade.final_grade_point * float(subject.units)
            total_units_graded += float(subject.units)

    gwa = round(total_points / total_units_graded, 2) if total_units_graded == total_units_enrolled and total_units_enrolled > 0 else 0

    latin_honor = None
    if gwa > 0:
        has_low_grade = any(
            item['grade'] and item['grade'].final_grade_point and item['grade'].final_grade_point > 2.5
            for item in display_data
        )
        if not has_low_grade:
            if gwa <= 1.25:
                latin_honor = "President's Lister"
            elif gwa <= 1.75:
                latin_honor = "Dean's Lister"

    return render_template(
        'grading/admin/view_student_grades.html', can_edit=can_edit,
        records=records,
        edits=admin_edit.history(student.applicant_id) if can_edit else [],
        title=f"Grades for {student.name}", student=student,
        display_data=display_data, gwa=gwa, latin_honor=latin_honor,
        selected_year=selected_year, selected_semester=selected_semester,
        active_nav='student_records', point_of=grading_point_for_records(grades_dict)
    )


@main.route("/grading-admin/student/<int:student_id>/grades/print")
@login_required
@grading_admin_required
def grading_print_student_grades(student_id):
    student = Applicant.query.get_or_404(student_id)
    grading_require_student(student)

    selected_year = request.args.get('year', 1, type=int)
    selected_semester = request.args.get('semester', 1, type=int)

    all_subjects = grading_subjects_for_term(student, selected_year, selected_semester)

    from website.grading.classes import latest_by_subject
    grades_dict = latest_by_subject(student.applicant_id)

    display_data = [{'subject': s, 'grade': grades_dict.get(s.id)} for s in all_subjects]

    total_points = total_units_graded = total_units_enrolled = 0
    for item in display_data:
        subject = item['subject']
        grade = item['grade']
        total_units_enrolled += float(subject.units)
        if grade and grade.final_grade_point is not None:
            total_points += grade.final_grade_point * float(subject.units)
            total_units_graded += float(subject.units)

    gwa = round(total_points / total_units_graded, 2) if total_units_graded == total_units_enrolled and total_units_enrolled > 0 else 0

    latin_honor = None
    if gwa > 0:
        has_low_grade = any(
            item['grade'] and item['grade'].final_grade_point and item['grade'].final_grade_point > 2.5
            for item in display_data
        )
        if not has_low_grade:
            if gwa <= 1.25:
                latin_honor = "President's Lister"
            elif gwa <= 1.75:
                latin_honor = "Dean's Lister"

    return render_template(
        'grading/admin/print_student_grades.html',
        student=student, display_data=display_data, gwa=gwa,
        latin_honor=latin_honor, selected_year=selected_year,
        selected_semester=selected_semester,
        current_date=datetime.now().strftime("%Y-%m-%d")
    )


@main.route("/grading-admin/faculty_records")
@login_required
@grading_admin_required
def grading_admin_faculty_records():
    # Phase 2: folded into the dean's User Management screen (same `users` table).
    return redirect(url_for('faculty_main.user_management'))


@main.route("/grading-admin/add_faculty", methods=['GET', 'POST'])
@login_required
@grading_admin_required
def grading_add_faculty():
    # Phase 2: the dean's User Management form is the single place that creates
    # faculty accounts (it already covers program/ expertise assignment).
    return redirect(url_for('faculty_main.user_management'))


@main.route("/grading-admin/faculty/<int:user_id>/assign", methods=['GET', 'POST'])
@login_required
@grading_admin_required
def grading_admin_assign_loads(user_id):
    # Grading classes now come from the section schedule, so the old manual
    # "assign loads" screen has no input of its own. Keep the URL working and
    # point the dean at the screen that actually assigns the teacher.
    faculty = User.query.get_or_404(user_id)
    flash(f"{faculty.full_name}'s classes now come from the section schedule.", 'info')
    return redirect(url_for('faculty_main.manage_section_schedule_hub'))


@main.route("/grading-admin/remove_load/<int:assignment_id>", methods=['POST'])
@login_required
@grading_admin_required
def grading_remove_faculty_load(assignment_id):
    flash('Classes follow the section schedule now. Remove the class from the schedule instead.', 'info')
    return redirect(url_for('faculty_main.manage_section_schedule_hub'))


@main.route("/grading-admin/faculty/delete/<int:user_id>", methods=['POST'])
@login_required
@grading_admin_required
def grading_delete_faculty(user_id):
    # One delete path (website/faculty/accounts.py); it never deletes grades.
    return delete_user(user_id)


@main.route("/grading-admin/programs")
@login_required
@grading_admin_required
def grading_manage_programs():
    # Phase 2: folded into the dean's Manage Programs screen (same `programs` table).
    return redirect(url_for('faculty_main.manage_programs'))


@main.route("/grading-admin/programs/add", methods=['GET', 'POST'])
@login_required
@grading_admin_required
def grading_add_program():
    # Phase 2: adding a program happens on the dean's Manage Programs screen.
    return redirect(url_for('faculty_main.manage_programs'))


@main.route("/grading-admin/programs/<program_id>")
@login_required
@grading_admin_required
def grading_view_program_subjects(program_id):
    program = Program.query.get_or_404(program_id)
    permissions.require_program(program)
    subjects = Subject.query.filter_by(program_id=program.id).order_by(
        Subject.year_level, Subject.semester, Subject.subject_code
    ).all()
    return render_template(
        'grading/admin/view_program_subjects.html',
        title=f"{program.program_code} Subjects", active_nav='programs',
        program=program, subjects=subjects
    )


@main.route("/grading-admin/programs/<program_id>/add_subject", methods=['GET', 'POST'])
@login_required
@grading_admin_required
def grading_add_subject(program_id):
    program = Program.query.get_or_404(program_id)
    permissions.require_program(program)
    form = GradingSubjectForm()
    if form.validate_on_submit():
        code = form.code.data.strip().upper()
        # subjects.subject_code is UNIQUE; refuse duplicates instead of a 500.
        if Subject.query.filter_by(subject_code=code).first():
            flash(f'Subject code {code} already exists. Use a different code.', 'danger')
        else:
            subject = Subject(
                subject_code=code, subject_title=form.description.data.strip(),
                units=form.units.data, year_level=int(form.year.data), semester=int(form.semester.data),
                program_id=program.id
            )
            db.session.add(subject)
            db.session.commit()
            flash(f'Subject {subject.subject_code} added to {program.program_code}.', 'success')
            return redirect(url_for('faculty_main.grading_view_program_subjects', program_id=program.id))
    return render_template(
        'grading/admin/add_subject.html',
        title="Add Subject", active_nav='programs', program=program, form=form
    )


@main.route("/grading-admin/delete_program/<program_id>", methods=['POST'])
@login_required
@grading_admin_required
def grading_delete_program(program_id):
    # Force-delete escape hatch: removes a program plus its subjects, sections,
    # courses and grade records, which the dean's safe delete refuses to do.
    # Restricted to the superadmin because it bypasses every safety check.
    if current_user.role != 'superadmin':
        flash('Only the superadministrator can force-delete a program.', 'danger')
        return redirect(url_for('faculty_main.manage_programs'))

    program = Program.query.get_or_404(program_id)
    # Phase 8: even the force delete may not destroy academic or enrollment history
    # (grades, students, class records, schedules, registration forms). It now removes
    # configuration only; archive the sections / hide the program instead.
    from website.auth import _program_delete_blockers
    raw = db.session.connection().connection.cursor(dictionary=True)
    try:
        history = _program_delete_blockers(raw, program_id, program.title)
    finally:
        raw.close()
    if history:
        flash('Cannot delete program "%s": it has %s. Academic and enrollment history is never deleted; '
              'archive its sections and hide the program instead.' % (program.program_code, ', '.join(history)), 'danger')
        return redirect(url_for('faculty_main.manage_programs'))
    try:
        db.session.execute(text("""
            DELETE FROM subject_prerequisites
            WHERE subject_id IN (SELECT id FROM subjects WHERE program_id = :pid)
               OR prerequisite_id IN (SELECT id FROM subjects WHERE program_id = :pid)
        """), {'pid': program_id})
        db.session.execute(text("""
            DELETE FROM prerequisites
            WHERE subject_id IN (SELECT id FROM subjects WHERE program_id = :pid)
               OR prerequisite_subject_id IN (SELECT id FROM subjects WHERE program_id = :pid)
        """), {'pid': program_id})
        db.session.execute(text("""
            DELETE FROM student_grades
            WHERE subject_id IN (SELECT id FROM subjects WHERE program_id = :pid)
        """), {'pid': program_id})
        db.session.execute(text("""
            DELETE FROM grades
            WHERE subject_id IN (SELECT id FROM subjects WHERE program_id = :pid)
        """), {'pid': program_id})
        db.session.execute(text("""
            DELETE FROM faculty_assignments
            WHERE subject_id IN (SELECT id FROM subjects WHERE program_id = :pid)
               OR section_id IN (SELECT id FROM sections WHERE program_id = :pid)
        """), {'pid': program_id})
        db.session.execute(text("UPDATE subjects SET prerequisite_subject_id = NULL WHERE program_id = :pid"), {'pid': program_id})
        db.session.execute(text("DELETE FROM subjects WHERE program_id = :pid"), {'pid': program_id})
        db.session.execute(text("UPDATE applicants SET section_id = NULL WHERE section_id IN (SELECT id FROM sections WHERE program_id = :pid)"), {'pid': program_id})
        db.session.execute(text("DELETE FROM section_archives WHERE section_id IN (SELECT id FROM sections WHERE program_id = :pid)"), {'pid': program_id})
        db.session.execute(text("DELETE FROM sections WHERE program_id = :pid"), {'pid': program_id})
        db.session.execute(text("DELETE FROM program_courses WHERE program_id = :pid"), {'pid': program_id})
        db.session.execute(text("DELETE FROM program_careers WHERE program_id = :pid"), {'pid': program_id})
        db.session.execute(text("DELETE FROM program_objectives WHERE program_id = :pid"), {'pid': program_id})
        db.session.execute(text("DELETE FROM courses WHERE program_id = :pid"), {'pid': program_id})
        db.session.delete(program)
        db.session.commit()
        flash(f'Program "{program.program_code}" and all associated data deleted.', 'success')
    except Exception as e:
        db.session.rollback()
        flash(f'Could not delete program: {e}', 'danger')
    return redirect(url_for('faculty_main.manage_programs'))


@main.route("/grading-admin/delete_subject/<int:subject_id>", methods=['POST'])
@login_required
@grading_admin_required
def grading_delete_subject(subject_id):
    subject = Subject.query.get_or_404(subject_id)
    permissions.require_program(db.session.get(Program, subject.program_id or ''))
    program_id = subject.program_id
    db.session.delete(subject)
    db.session.commit()
    flash('Subject deleted.', 'success')
    return redirect(url_for('faculty_main.grading_view_program_subjects', program_id=program_id))


@main.route("/grading-admin/settings", methods=['GET', 'POST'])
@login_required
@grading_admin_required
def grading_settings():
    # The academic term is owned by /faculty/system-settings, which writes the
    # `system_settings` keys the dashboard and scheduling actually read and
    # keeps `academic_terms` / `grading_settings` in sync. This screen edited a
    # second copy of the same two values and nothing read it back, so saving
    # here silently reverted the real term.
    return redirect(url_for('faculty_main.system_settings'))


@main.route("/grading-admin/student_records/print")
@login_required
@grading_admin_required
def grading_print_student_records():
    scope = grading_get_admin_program_scope()
    search_query = request.args.get('search', '')
    program_filter = request.args.get('program', '')
    section_filter = request.args.get('section', '')

    students_query = Applicant.query.join(Section).join(Program).order_by(Program.title, Section.name, Applicant.last_name)
    if scope:
        students_query = students_query.filter(Program.program_code.in_(scope))

    program_name = None
    if search_query:
        search_term = f"%{search_query}%"
        students_query = students_query.filter(
            db.or_(
                Applicant.old_student_id.ilike(search_term),
                Applicant.first_name.ilike(search_term),
                Applicant.last_name.ilike(search_term)
            )
        )
    if program_filter:
        students_query = students_query.filter(Program.id == program_filter)
        program = Program.query.get(program_filter)
        if program:
            program_name = program.title
    if section_filter:
        sections = [s.strip().upper() for s in section_filter.split(',')]
        students_query = students_query.filter(func.upper(Section.name).in_(sections))

    students = students_query.all()
    return render_template(
        'grading/admin/print_student_records.html',
        students=students, program_name=program_name,
        current_date=datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    )


@main.route("/grading-admin/class/<int:assignment_id>/add_student", methods=['POST'])
@login_required
@grading_admin_required
def grading_admin_add_irregular_student(assignment_id):
    assignment = FacultyAssignment.query.get_or_404(assignment_id)
    permissions.require_program(assignment.section.program)
    student_number = request.form.get('student_number')
    student = Applicant.query.filter_by(old_student_id=student_number).first()
    if not student:
        flash('Student ID not found.', 'danger')
        return redirect(url_for('faculty_main.grade_submission'))

    from website.grading import classes as gc, windows as gw
    cls = gc.wrap([assignment], gc.current_term())[0]
    recs = gc.records([cls], cls.term)[cls.key]
    if student.applicant_id in recs:
        flash('Student is already in this class list.', 'warning')
        return redirect(url_for('faculty_main.grade_submission'))

    is_allowed, message = grading_check_prerequisites(student.applicant_id, assignment.subject_id)
    if not is_allowed:
        flash(f'Cannot add student: {message}', 'danger')
        return redirect(url_for('faculty_main.grade_submission'))
    try:
        gw.check_editable(cls)
        gc.row_for(cls, student.applicant_id, recs)
        db.session.commit()
        flash(f'Irregular Student {student.name} successfully added to class.', 'success')
    except gw.WindowError as e:
        db.session.rollback()
        flash(str(e), 'danger')
    return redirect(url_for('faculty_main.grade_submission'))


def grading_point_for_records(grades):
    """score, grade row -> grade point, with the formula version of the row's own class and term."""
    from website.grading import formula as gf
    from website.models import AcademicTerm, ClassSubmission, FacultyAssignment, GradeTerm
    version = {}
    ids = [g.id for g in grades.values()]
    if ids:
        from website.grading import classes as gc
        rows = (db.session.query(GradeTerm, AcademicTerm, ClassSubmission.id, ClassSubmission.formula_id)
                .join(AcademicTerm, AcademicTerm.id == GradeTerm.academic_term_id)
                .outerjoin(FacultyAssignment, and_(FacultyAssignment.faculty_id == GradeTerm.faculty_id,
                                                   FacultyAssignment.subject_id == GradeTerm.subject_id,
                                                   FacultyAssignment.section_id == GradeTerm.section_id))
                .outerjoin(ClassSubmission, and_(ClassSubmission.faculty_assignment_id == FacultyAssignment.id,
                                                 ClassSubmission.academic_term_id == GradeTerm.academic_term_id,
                                                 ClassSubmission.status == 'submitted'))
                .filter(GradeTerm.grade_id.in_(ids)).all()) if gc.tied() else []
        from website.grading.windows import submitted_overrides
        own = submitted_overrides({sub_id for _, _, sub_id, _ in rows if sub_id})
        for link, term, sub_id, formula_id in rows:
            submitted = (gf.override_by_id(own[sub_id]) if sub_id in own else None) or (gf.by_id(formula_id) if formula_id else None)
            version[link.grade_id] = submitted or gf.for_term(term, link.faculty_id)

    def point_of(score, grade=None):
        if score is None or score == 0:
            return '-'
        v = version.get(grade.id) if grade is not None else None
        return '%.2f' % gf.grade_point((v or gf.for_term(None)).definition, score)
    return point_of


# ---------------------------------------------------------------------------
# AJAX Endpoints
# ---------------------------------------------------------------------------

@main.route('/get_sections_for_filters')
@login_required
def grading_get_sections_for_filters():
    program_id = request.args.get('program_id', type=str)
    year = request.args.get('year', type=int)
    if not program_id or not year:
        return jsonify([])
    year_label = {1: '1st Year', 2: '2nd Year', 3: '3rd Year', 4: '4th Year'}.get(year)
    if not year_label:
        return jsonify([])
    sections = Section.query.filter_by(
        program_id=program_id, year_level=year_label
    ).order_by(Section.name).all()
    return jsonify([{'id': s.id, 'name': s.name} for s in sections])


@main.route('/get_subjects_for_filters')
@login_required
def grading_get_subjects_for_filters():
    program_id = request.args.get('program_id', type=str)
    year = request.args.get('year', type=int)
    semester = request.args.get('semester', type=int)
    if not all([program_id, year, semester]):
        return jsonify([])
    subjects = Subject.query.filter_by(
        program_id=program_id, year_level=year, semester=semester
    ).order_by(Subject.subject_title).all()
    return jsonify([{'id': s.id, 'code': s.subject_code, 'description': s.subject_title} for s in subjects])


# 2026-12-H: class records, submission window and formula (same blueprint)
from website.faculty.main import grading_routes  # noqa: E402,F401

# Automatic Assign on the section schedule grid (same blueprint; the manual grid above is unchanged)
from website.faculty.main import auto_schedule_routes  # noqa: E402,F401
# Clear section: delete all classes of a section's term at once (the one-by-one delete above is unchanged)
from website.faculty.main import section_clear_routes  # noqa: E402,F401
