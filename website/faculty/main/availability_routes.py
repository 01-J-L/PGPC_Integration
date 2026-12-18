"""Teacher Availability page (2026-12): the administrator, a dean or a program chair sets the days and hours a teacher
can teach in the current term (website/faculty/availability.py)."""

from flask import flash, redirect, render_template, request, url_for
from flask_login import current_user, login_required

from website import db
from website.faculty import availability as AV, permissions
from website.faculty.main.routes import main


def _teacher_or_refuse(teacher_id):
    teacher = next((t for t in AV.manageable_teachers(current_user) if t.id == teacher_id), None)
    if teacher is None:              # refused and stopped here (server-side, whatever the page showed)
        permissions._abort_denied('You can set the availability of your own programs\' teachers and the GenEd '
                                  'teachers only. Nothing was changed.')
    return teacher


@main.route('/availability')
@login_required
def faculty_availability():
    school_year, semester = AV.current_term()
    teachers = AV.manageable_teachers(current_user)
    q = (request.args.get('q') or '').strip().lower()
    shown = [t for t in teachers if not q or q in (t.full_name or '').lower()]
    win = AV.windows(school_year, semester, [t.id for t in teachers]) if teachers else {}
    selected = None
    try:
        selected_id = int(request.args.get('teacher_id') or 0)
    except ValueError:
        selected_id = 0
    if selected_id:
        selected = next((t for t in teachers if t.id == selected_id), None)
    editor = None
    if selected is not None:
        mine = win.get(selected.id) or {}
        editor = {
            'teacher': selected,
            'rows': {d: [('%02d:%02d' % divmod(a, 60), '%02d:%02d' % divmod(b, 60)) for a, b in sorted(mine.get(d, ()))]
                     for d in AV.DAYS},
            'set': selected.id in win,
            'outside': AV.outside_classes(selected.id, school_year, semester),
        }
    return render_template('faculty/availability.html', title='Teacher Availability', teachers=shown, total=len(teachers),
                           q=q, windows=win, describe=AV.describe, editor=editor, days=AV.DAYS, ready=AV.ready(),
                           school_year=school_year, semester=semester)


@main.route('/availability/<int:teacher_id>', methods=['POST'])
@login_required
def save_faculty_availability(teacher_id):
    teacher = _teacher_or_refuse(teacher_id)
    back = redirect(url_for('faculty_main.faculty_availability', teacher_id=teacher_id))
    school_year, semester = AV.current_term()
    if request.form.get('any_time') == '1':
        rows = []
    else:
        rows = list(zip(request.form.getlist('day'), request.form.getlist('start'), request.form.getlist('end')))
    try:
        parsed = AV.parse(rows)
        if request.form.get('any_time') != '1' and not parsed:
            raise AV.AvailabilityError('Enter at least one day and time, or choose "Available any time".')
        before, after = AV.save(teacher, school_year, semester, parsed, current_user.full_name, permissions.role_of())
        db.session.commit()
        if before == after:
            flash('Nothing changed for %s.' % teacher.full_name, 'info')
        else:
            flash('%s: availability saved (%s).' % (teacher.full_name, after), 'success')
        outside = AV.outside_classes(teacher.id, school_year, semester)
        if outside:
            flash('%d class(es) of %s are outside these hours. They were kept; move them in the section schedule.'
                  % (len(outside), teacher.full_name), 'warning')
    except AV.AvailabilityError as e:
        db.session.rollback()
        flash(str(e), 'error')
    return back
