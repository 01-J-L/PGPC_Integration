"""2026-12-H (CR-5): the ONE permission map of the faculty portal.

Who may do what used to be written as role lists inside ~50 route functions. It is now:

* `CAN`        capability -> roles
* `ENDPOINTS`  every endpoint of the `faculty_main` blueprint -> capability

`enforce()` runs before every request of the blueprint and refuses an endpoint whose capability the
signed-in role does not have. An endpoint missing from `ENDPOINTS` is refused for everybody (and
tests_unit/test_2026_12_h_permissions.py fails), so a new route cannot be forgotten.

A capability says what KIND of thing a role may do; `program_scope()` says for WHICH programs:

    admin, superadmin   every program
    dean                the programs chosen for the dean in User Management (dean_programs); a dean
                        without any keeps the programs of users.department (DEPARTMENT_PROGRAMS)
    program_chair       the one program in users.program_id
    faculty (teacher)   none (own classes only, checked by the grading code)

A dean without a department, or a chair without a program, has an EMPTY scope (never "everything").
"""

from flask import abort, flash, jsonify, redirect, render_template, request, url_for
from flask_login import current_user

TEACHER, CHAIR, DEAN, ADMIN, SUPER = 'faculty', 'program_chair', 'dean', 'admin', 'superadmin'
ROLE_LABELS = {TEACHER: 'Teacher', CHAIR: 'Program Chair', DEAN: 'Dean', ADMIN: 'Administrator', SUPER: 'Superadmin'}

ADMIN_ROLES = (ADMIN, SUPER)
MANAGER_ROLES = (ADMIN, SUPER, DEAN, CHAIR)
TEACHING_ROLES = (TEACHER, CHAIR, DEAN)            # may hold classes and be picked as the teacher of one
EVERYONE = (ADMIN, SUPER, DEAN, CHAIR, TEACHER)

# users.department of a dean -> program codes
DEPARTMENT_PROGRAMS = {'CCBA': ('BSCS', 'BSMA', 'BPA'), 'COC': ('BSCRIM',)}

CAN = {
    'portal': EVERYONE,                            # own dashboard, notifications, own profile
    'users.manage': ADMIN_ROLES,                   # list, approve, add, role, deactivate, delete
    'users.reset_password': (ADMIN, SUPER, DEAN),  # a dean: teachers / chairs of the own programs + GenEd
    'system.manage': ADMIN_ROLES,
    'maintenance': (SUPER,),
    'terms.view': EVERYONE,
    'terms.manage': ADMIN_ROLES,
    'window.view': EVERYONE,                       # a teacher sees only the own classes
    'window.manage': ADMIN_ROLES,
    'formula.view': EVERYONE,
    'formula.manage': ADMIN_ROLES,
    'schedule.manage': MANAGER_ROLES,              # + program scope
    'schedule.own': TEACHING_ROLES,
    'rooms.manage': (ADMIN, SUPER, DEAN),          # rooms are shared by every program: a chair uses, not edits them
    'programs.view': MANAGER_ROLES,
    'programs.manage': (ADMIN, SUPER, DEAN),       # + program scope
    'records.view': MANAGER_ROLES,                 # grade records and submission status, + program scope
    'grades.encode': TEACHING_ROLES,               # own classes only; never the admin
    'grades.admin_edit': ADMIN_ROLES,              # correct a record from Student Records: reason and history (2026-12-I)
    'attendance.own': TEACHING_ROLES,              # attendance of the own classes only (like grades.encode)
}

_BY_CAPABILITY = {
    'portal': ('dashboard', 'view_notifications', 'mark_notification_read', 'delete_notification',
               'clear_all_notifications', 'faculty_profile',
               'grading_get_sections_for_filters', 'grading_get_subjects_for_filters'),
    'users.manage': ('user_management', 'pending_approvals', 'approve_faculty', 'delete_user', 'deactivate_user',
                     'reactivate_user', 'edit_user_role', 'grading_admin_approvals', 'grading_admin_faculty_records',
                     'grading_add_faculty', 'grading_delete_faculty'),
    'users.reset_password': ('reset_user_password', 'email_new_password'),
    'system.manage': ('reset_time_slots', 'delete_time_slot', 'save_assignment_notice', 'save_import_policy'),
    'maintenance': ('grading_admin_maintenance', 'grading_delete_program'),
    'terms.view': ('system_settings', 'grading_settings'),
    'schedule.manage': ('scheduling', 'schedule_grid', 'section_schedule_grid', 'get_courses', 'get_sections',
                        'check_availability', 'delete_schedule', 'delete_section_schedule', 'publish_section_schedule',
                        'manage_section_schedule_hub', 'delete_section', 'archive_section', 'restore_section',
                        'schedule_dispatcher', 'print_faculty_schedule', 'print_all_schedules', 'room_schedule',
                        'manage_rooms',
                        'analytics', 'school_year_analytics', 'grading_admin_assign_loads',
                        'grading_remove_faculty_load', 'grading_admin_add_irregular_student',
                        'import_faculty_loads', 'export_faculty_loads', 'export_faculty_loads_page',
                        'auto_schedule_setup', 'auto_schedule_preview', 'auto_schedule_apply',
                        'auto_schedule_undo', 'clear_section_schedule', 'clear_all_schedules', 'save_scheduling_drafts',
                        'faculty_availability', 'save_faculty_availability'),
    'rooms.manage': ('delete_room',),
    'programs.view': ('manage_programs', 'view_program_curriculum', 'grading_manage_programs', 'grading_add_program',
                      'grading_view_program_subjects', 'download_template'),
    'programs.manage': ('edit_program', 'delete_program', 'manage_program_courses', 'delete_course',
                        'grading_add_subject', 'grading_delete_subject'),
    'records.view': ('grading_admin_dashboard', 'grading_student_records', 'grading_view_student_grades',
                     'grading_print_student_grades', 'grading_print_student_records', 'grade_class_record',
                     'grading_gwa', 'grading_gwa_export'),
    'grades.admin_edit': ('grade_admin_edit',),
    'window.view': ('grade_submission',),            # every manager sees the own programs, a teacher the own classes
    'window.manage': ('grade_window_switch', 'grade_window_deadline', 'grade_window_extend', 'grade_return',
                      'grade_link_term'),
    'formula.view': ('grading_formula',),
    'formula.manage': ('grading_formula_preview', 'grading_formula_save'),
    'schedule.own': ('my_schedule', 'my_analytics', 'my_salary'),
    'grades.encode': ('grading_faculty_dashboard', 'grading_manage_classes', 'grading_remove_assignment',
                      'grading_grade_management', 'grading_export_grades', 'grading_grades_template',
                      'grading_import_grades', 'grading_print_faculty_report', 'grading_submit_class'),
    'attendance.own': ('attendance', 'attendance_add_date', 'attendance_delete_date', 'attendance_save',
                       'attendance_template', 'attendance_export', 'attendance_import'),
}
ENDPOINTS = {e: cap for cap, names in _BY_CAPABILITY.items() for e in names}
PUBLIC_ENDPOINTS = ('grading_logout',)
STRICT = ('grades.admin_edit',)                    # refused with a plain 403, not sent back to the dashboard


def role_of(user=None):
    user = current_user if user is None else user
    return (getattr(user, 'role', None) or '').strip().lower()


def can(capability, user=None):
    """Server-side check; also used by the templates (faculty_can) to hide what would be refused."""
    user = current_user if user is None else user
    return bool(getattr(user, 'is_authenticated', False)) and role_of(user) in CAN.get(capability, ())


def role_label(role):
    return ROLE_LABELS.get((role or '').strip().lower(), (role or '').replace('_', ' ').title())


# Stored expertise codes stay PROFED / GENED (old rows may say Major / Minor); people see these names.
EXPERTISE_LABELS = {
    'PROFED': 'Professional Subject Teacher',
    'MAJOR': 'Professional Subject Teacher',
    'GENED': 'GenEd Subject Teacher',
    'MINOR': 'GenEd Subject Teacher',
}
EXPERTISE_CHOICES = [('PROFED', EXPERTISE_LABELS['PROFED']), ('GENED', EXPERTISE_LABELS['GENED'])]


GENED_CODES = ('GENED', 'MINOR')
PROFED_CODES = ('PROFED', 'MAJOR')


def is_gened(user):
    return (getattr(user, 'expertise_type', None) or '').strip().upper() in GENED_CODES


def schedulable_teachers(program, user=None):
    """Active teachers that may be given a class of a section of `program`, by name.

    A program chair gets the PROFED teachers of that program and every GENED teacher; a teacher with no
    expertise set is left out for them. Admins and deans keep every teacher."""
    from website.models import User
    teachers = (User.query.filter(User.role.in_(TEACHING_ROLES), User.status == 'active')
                .order_by(User.full_name).all())
    if role_of(user) != CHAIR:
        return teachers
    program_id = getattr(program, 'program_id', program)
    return [t for t in teachers if is_gened(t) or (
        (t.expertise_type or '').strip().upper() in PROFED_CODES and t.program_id == program_id)]


def expertise_label(code):
    return EXPERTISE_LABELS.get((code or '').strip().upper(), code or '')


# ---------------------------------------------------------------------------
# program scope
# ---------------------------------------------------------------------------

def program_scope(user=None):
    """None = every program, else the set of upper-case program codes this user may manage/see."""
    user = current_user if user is None else user
    role = role_of(user)
    if role in ADMIN_ROLES:
        return None
    if role == DEAN:
        held = dean_program_codes(user)
        if held:
            return held
        return set(DEPARTMENT_PROGRAMS.get((user.department or '').strip().upper(), ()))
    if role == CHAIR:
        return {(user.program.program_code or '').upper()} if user.program is not None else set()
    return set()


def dean_program_codes(user):
    """Upper-case codes of the programs a dean holds (empty when none were chosen). Cached per request."""
    from flask import g, has_app_context
    from website import db
    from website.models import DeanProgram, Program
    uid = getattr(user, 'id', None)
    if uid is None:
        return set()
    cache = g.setdefault('_dean_programs', {}) if has_app_context() else {}
    if uid not in cache:
        rows = (db.session.query(Program.program_code).join(DeanProgram, DeanProgram.program_id == Program.id)
                .filter(DeanProgram.user_id == uid).all())
        cache[uid] = {(c or '').strip().upper() for (c,) in rows if c}
    return set(cache[uid])


def code_in_scope(program_code, user=None):
    scope = program_scope(user)
    return scope is None or (program_code or '').strip().upper() in scope


def label_in_scope(section_label, user=None):
    """A class is scheduled under a label such as 'BSCS 3A': is its program in scope?"""
    scope = program_scope(user)
    label = (section_label or '').strip().upper()
    return scope is None or any(label == c or label.startswith(c + ' ') for c in scope)


def scope_codes_sql(user=None):
    """The scope as a list for .in_(): None = no filter needed; an empty scope matches nothing."""
    scope = program_scope(user)
    return None if scope is None else (sorted(scope) or ['\x00none'])


# ---------------------------------------------------------------------------
# refusing
# ---------------------------------------------------------------------------

def denied(message='You do not have permission to access this page.'):
    if request.path.startswith('/faculty/api/') or request.is_json:
        return jsonify({'success': False, 'message': message}), 403
    flash(message, 'error')
    return redirect(url_for('faculty_main.dashboard'))


def _abort_denied(message):
    resp = denied(message)
    if isinstance(resp, tuple):
        resp, status = resp
        resp.status_code = status
    abort(resp)


def require(capability):
    if not can(capability):
        _abort_denied('You do not have permission to perform this action.')


def require_program(program):
    """Refuse (and stop the request) when `program` is outside the user's scope."""
    if program is None or not code_in_scope(program.program_code):
        _abort_denied('That program is outside your %s. Nothing was changed.'
                      % ('program' if role_of() == CHAIR else 'department'))


def require_label(section_label):
    if not label_in_scope(section_label):
        _abort_denied('That class belongs to another %s. Nothing was changed.'
                      % ('program' if role_of() == CHAIR else 'department'))


def enforce():
    """before_request of the blueprint."""
    name = (request.endpoint or '').rsplit('.', 1)[-1]
    if name in PUBLIC_ENDPOINTS or not current_user.is_authenticated:
        return None                                # @login_required sends visitors to the sign-in page
    cap = ENDPOINTS.get(name)
    if cap is None or not can(cap):
        if name == 'dashboard':                    # an account that does not belong here: never a redirect loop
            return redirect(url_for('faculty_auth.logout'))
        if cap in STRICT:
            return render_template('faculty/forbidden.html', title='Not allowed'), 403
        return denied()
    return None


def init_blueprint(bp):
    bp.before_request(enforce)
    bp.app_template_global('faculty_can')(can)
    bp.app_template_filter('faculty_role')(role_label)
    bp.app_template_filter('expertise_label')(expertise_label)
