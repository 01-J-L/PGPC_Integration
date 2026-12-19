"""Class attendance of a teacher's own classes (2026-12). Part of the `faculty_main` blueprint.

The classes and their students are those of Grade Management (website/grading/classes.py); the rules are in
website/faculty/attendance.py. Who may open these pages: website/faculty/permissions.py ('attendance.own').
"""

import io

from flask import flash, redirect, render_template, request, send_file, url_for
from flask_login import current_user, login_required
from werkzeug.utils import secure_filename

from website import db
from website.faculty import attendance as A
from website.faculty.main.routes import grading_faculty_id, main
from website.grading import classes as C
from website.timeutil import parse_input_date, today_input, today_ph

XLSX = 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'


def _int(value):
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _context():
    """(term, school year, semester, the teacher's classes of the active term)."""
    term = C.current_term()
    year, sem = A.term_key(term)
    classes = C.classes_for(grading_faculty_id(), term) if year and sem else []
    return term, year, sem, classes


def _own(assignment_id):
    """(class, term, year, sem) of the signed-in teacher's own class of the active term, or None with a message."""
    term, year, sem, classes = _context()
    cls = next((c for c in classes if c.assignment.id == _int(assignment_id)), None)
    if cls is None:
        flash('This class is not in your schedule for the current term.', 'error')
        return None
    return cls, term, year, sem


def _students(cls, term):
    return C.rosters([cls], term)[cls.key]


def _back(cls=None):
    return redirect(url_for('faculty_main.attendance', assignment_id=cls.assignment.id if cls is not None else None))


def _term_label(term):
    return '%s %s' % (term.semester, term.year_name) if term is not None else ''


def _actor():
    return (current_user.full_name or current_user.username or '')[:150]


@main.route('/attendance')
@login_required
def attendance():
    return _page(_int(request.args.get('assignment_id')))


def _page(assignment_id, preview=None, token=None):
    term, year, sem, classes = _context()
    cls = next((c for c in classes if c.assignment.id == assignment_id), None)
    students, session_list, mark_map, summary = [], [], {}, {}
    if cls is not None:
        students = _students(cls, term)
        session_list = A.sessions(cls, year, sem)
        mark_map = A.marks(session_list)
        summary = A.summarize(students, session_list, mark_map)
    return render_template('faculty/attendance.html', title='Attendance', active_nav='attendance', classes=classes,
                           selected=cls, term=term, has_term=bool(year and sem), students=students, sessions=session_list,
                           marks=mark_map, summary=summary, statuses=A.STATUSES, pct_text=A.pct_text, label=A.class_label,
                           student_code=A.student_code, today=today_input(), preview=preview, token=token)


@main.route('/attendance/<int:assignment_id>/date', methods=['POST'])
@login_required
def attendance_add_date(assignment_id):
    found = _own(assignment_id)
    if found is None:
        return _back()
    cls, term, year, sem = found
    day = parse_input_date(request.form.get('meeting_date'))
    if day is None:
        flash('Choose the date of the meeting.', 'error')
        return _back(cls)
    if day > today_ph():
        flash('%s is in the future. Attendance is recorded on or after the day of the meeting.' % day.strftime('%b %d, %Y'), 'error')
        return _back(cls)
    _, created = A.add_date(cls, year, sem, day, _actor())
    db.session.commit()
    flash(('Added the meeting of %s.' if created else 'The meeting of %s is already on the sheet.') % day.strftime('%b %d, %Y'),
          'success' if created else 'info')
    return _back(cls)


@main.route('/attendance/<int:assignment_id>/date/<int:session_id>/delete', methods=['POST'])
@login_required
def attendance_delete_date(assignment_id, session_id):
    found = _own(assignment_id)
    if found is None:
        return _back()
    cls, term, year, sem = found
    s = next((x for x in A.sessions(cls, year, sem) if x.id == session_id), None)
    if s is None:
        flash('That meeting is not on this class sheet.', 'error')
        return _back(cls)
    when = s.meeting_date.strftime('%b %d, %Y')
    db.session.delete(s)
    db.session.commit()
    flash('Removed the meeting of %s and its marks.' % when, 'success')
    return _back(cls)


@main.route('/attendance/<int:assignment_id>/save', methods=['POST'])
@login_required
def attendance_save(assignment_id):
    found = _own(assignment_id)
    if found is None:
        return _back()
    cls, term, year, sem = found
    session_list = A.sessions(cls, year, sem)
    students = _students(cls, term)
    wanted, bad = {}, 0
    for s in session_list:
        for st in students:
            name = 'm_%d_%d' % (s.id, st.applicant_id)
            if name not in request.form:
                continue
            code = A.parse_code(request.form.get(name))
            if code is None:
                bad += 1
                continue
            wanted[(s.id, st.applicant_id)] = code
    added, changed, cleared = A.set_marks(session_list, wanted, _actor())
    db.session.commit()
    if added or changed or cleared:
        flash('Attendance saved: %d marked, %d changed, %d cleared.' % (added, changed, cleared), 'success')
    else:
        flash('Nothing changed.', 'info')
    if bad:
        flash('%d cell(s) did not hold P, A, L or E and were not saved.' % bad, 'warning')
    return _back(cls)


def _send(cls, term, year, sem, include_marks, prefix):
    students = _students(cls, term)
    session_list = A.sessions(cls, year, sem)
    wb = A.write_workbook(cls, year, sem, _term_label(term), students, session_list, A.marks(session_list), include_marks)
    out = io.BytesIO()
    wb.save(out)
    out.seek(0)
    sec = cls.assignment.section
    name = '%s_%s_%s%s.xlsx' % (prefix, cls.assignment.subject.subject_code, sec.program.program_code if sec.program else '', sec.name)
    return send_file(out, as_attachment=True, download_name=secure_filename(name.replace(' ', '')) or 'attendance.xlsx', mimetype=XLSX)


@main.route('/attendance/<int:assignment_id>/template')
@login_required
def attendance_template(assignment_id):
    found = _own(assignment_id)
    if found is None:
        return _back()
    return _send(*found, include_marks=False, prefix='Template_Attendance')


@main.route('/attendance/<int:assignment_id>/export')
@login_required
def attendance_export(assignment_id):
    found = _own(assignment_id)
    if found is None:
        return _back()
    return _send(*found, include_marks=True, prefix='Attendance')


@main.route('/attendance/<int:assignment_id>/import', methods=['POST'])
@login_required
def attendance_import(assignment_id):
    """step=preview: check the uploaded file and show what saving would do. step=confirm: save the checked file."""
    found = _own(assignment_id)
    if found is None:
        return _back()
    cls, term, year, sem = found
    step = request.form.get('step', 'preview')
    try:
        if step == 'confirm':
            data = A.unsign(request.form.get('token'))
            if (data.get('assignment'), data.get('school_year'), data.get('semester')) != (cls.assignment.id, year, sem):
                raise A.AttendanceError('The preview was made for another class or term. Upload the file again.')
            roster = {st.applicant_id for st in _students(cls, term)}
            entries = [e for e in data['entries'] if e[0] in roster]       # a student who left the class since the preview
            created, added, changed = A.apply_import(cls, year, sem, entries, _actor())
            db.session.commit()
            flash('Imported attendance from %s: %d meeting date(s) added, %d mark(s) added, %d changed.'
                  % (data.get('filename') or 'the file', created, added, changed), 'success')
            return _back(cls)
        upload = request.files.get('file')
        if upload is None or not upload.filename:
            raise A.AttendanceError('Please choose an Excel file to import.')
        if not upload.filename.lower().endswith(('.xlsx', '.xlsm')):
            raise A.AttendanceError('Only .xlsx Excel files are supported.')
        stream = io.BytesIO(upload.read())
        wb = A.open_upload(stream)
        result = A.read_upload(wb, cls, year, sem, _students(cls, term))
    except A.AttendanceError as e:
        db.session.rollback()
        flash(str(e), 'error')
        return _back(cls)
    result['filename'] = secure_filename(upload.filename) or 'the file'
    result.update(A.compare(cls, year, sem, result['entries']))
    token = A.sign({'assignment': cls.assignment.id, 'school_year': year, 'semester': sem, 'entries': result['entries'],
                    'filename': result['filename']})
    return _page(cls.assignment.id, preview=result, token=token)
