"""Clear a section's schedule: delete all its classes of the current term at once (the "Clear section" button of the
section grid). The one-by-one manual delete (routes.delete_section_schedule) is not changed.

Two choices: only the drafts (not sent to faculty yet), or every class. Removing published classes tells their teachers
the same way the manual delete does (load_notices: one notice per teacher for the whole clear).
"""

from flask import flash, redirect, request, url_for
from flask_login import current_user, login_required

from website import db
from website.faculty import load_notices, permissions, term as faculty_term
from website.faculty.main.routes import academic_term_status, main
from website.faculty.scheduling import load_ids_for_semester
from website.models import Program, TeachingLoad, TeachingLoadTerm

DRAFTS, EVERYTHING = 'drafts', 'all'


def section_classes(program, section_name, semester):
    """(label, school year, [TeachingLoad]) of the section in the current term, the same classes the grid shows."""
    label = '%s %s' % (program.program_code, section_name)
    setting = faculty_term.setting('school_year')
    school_year = setting.value.strip() if setting and setting.value else None
    if not school_year:
        return label, None, []
    loads = TeachingLoad.query.filter(TeachingLoad.section == label, TeachingLoad.school_year == school_year,
                                      TeachingLoad.id.in_(load_ids_for_semester(semester, program.program_id) or [0])).all()
    return label, school_year, loads


def delete_loads(doomed, semester):
    """Delete the classes in one transaction; teachers of published ones get one notice each. Returns how many were published."""
    from website.faculty.auto_schedule import runs_ready
    from website.models import AutoScheduleRunLoad
    runs = runs_ready()                              # the Automatic Assign tables exist (created at start-up)
    notices = load_notices.Notices(current_user.id)
    published = 0
    try:
        for load in doomed:
            notices.add(load_notices.snapshot(load, semester), None)
            published += 1 if load.is_published else 0
            # as the manual delete: the term row first (older databases may lack the ON DELETE CASCADE)
            TeachingLoadTerm.query.filter_by(teaching_load_id=load.id).delete()
            if runs:
                AutoScheduleRunLoad.query.filter_by(teaching_load_id=load.id).delete()
            db.session.delete(load)
        notices.store()
        db.session.commit()
    except Exception:
        db.session.rollback()
        raise
    notices.deliver()
    return published


def term_classes(school_year, semester, department=''):
    """Every class of the term the user may clear on the scheduling page: in their scope, and in the department filter."""
    from sqlalchemy import func, or_
    from website.faculty.main.routes import department_filter_codes
    if not school_year or not semester:
        return []
    query = TeachingLoad.query.filter(TeachingLoad.school_year == school_year,
                                      TeachingLoad.id.in_(load_ids_for_semester(semester) or [0]))
    codes = [c.upper() for c in department_filter_codes(department)] if department else permissions.scope_codes_sql()
    if codes is not None:
        codes = codes or ['\x00none']
        query = query.filter(or_(*[or_(func.upper(TeachingLoad.section) == c,
                                       func.upper(TeachingLoad.section).like(c + ' %')) for c in codes]))
    return [l for l in query.all() if permissions.label_in_scope(l.section)]


@main.route('/scheduling/clear-all', methods=['POST'])
@login_required
def clear_all_schedules():
    """"Clear all schedules" of the scheduling page: every class of the active term in the user's scope at once."""
    from website.faculty.main.routes import _active_term
    department = request.form.get('department', '')
    back = redirect(url_for('faculty_main.scheduling', department=department or None))
    ended, message = academic_term_status()
    if ended:
        flash('%s Scheduling is locked until the academic term is updated. Nothing was deleted.' % message, 'error')
        return back
    scope = request.form.get('scope')
    if scope not in (DRAFTS, EVERYTHING) or request.form.get('confirm') != 'yes':
        flash('Choose what to delete and tick the confirmation. Nothing was deleted.', 'error')
        return back
    school_year, semester = _active_term()
    if not school_year or not semester:
        flash('Set the active school year and semester first.', 'error')
        return back

    loads = term_classes(school_year, semester, department)
    doomed = [l for l in loads if scope == EVERYTHING or not l.is_published]
    if not doomed:
        flash('There are no %s to delete.' % ('draft classes' if scope == DRAFTS else 'classes'), 'info')
        return back
    published = delete_loads(doomed, semester)

    n = len(doomed)
    text = 'Cleared all schedules: deleted %d class%s' % (n, '' if n == 1 else 'es')
    if published:
        text += ' (%d already sent to faculty)' % published
    kept = len(loads) - n
    if kept:
        text += '. %d class%s sent to faculty %s kept' % (kept, '' if kept == 1 else 'es', 'was' if kept == 1 else 'were')
    flash(text + '.', 'success')
    return back


@main.route('/section-grid/clear/prog<program_id>/sec<section_name>/sem<int:semester>', methods=['POST'])
@login_required
def clear_section_schedule(program_id, section_name, semester):
    program = Program.query.get_or_404(program_id)
    permissions.require_program(program)
    if section_name.lower().startswith((program.program_code or '').lower()):
        section_name = section_name[len(program.program_code or ''):].strip()
    back = redirect(url_for('faculty_main.section_schedule_grid', program_id=program.program_id,
                            section_name=section_name, semester=semester))

    ended, message = academic_term_status()
    if ended:
        flash('%s Scheduling is locked until the academic term is updated. Nothing was deleted.' % message, 'error')
        return back
    scope = request.form.get('scope')
    if scope not in (DRAFTS, EVERYTHING) or request.form.get('confirm') != 'yes':
        flash('Choose what to delete and tick the confirmation. Nothing was deleted.', 'error')
        return back

    label, _, loads = section_classes(program, section_name, semester)
    doomed = [l for l in loads if scope == EVERYTHING or not l.is_published]
    if not doomed:
        flash('%s has no %s to delete.' % (label, 'draft classes' if scope == DRAFTS else 'classes'), 'info')
        return back

    published = delete_loads(doomed, semester)

    n = len(doomed)
    text = 'Cleared %s: deleted %d class%s' % (label, n, '' if n == 1 else 'es')
    if published:
        text += ' (%d already sent to faculty)' % published
    kept = len(loads) - n
    if kept:
        text += '. %d class%s sent to faculty %s kept' % (kept, '' if kept == 1 else 'es', 'was' if kept == 1 else 'were')
    flash(text + '.', 'success')
    return back
