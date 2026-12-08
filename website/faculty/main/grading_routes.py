"""Class records, grade submission window and grading formula (2026-12-H, CR-6 and CR-8).

Part of the `faculty_main` blueprint. Who may open what: website/faculty/permissions.py. The rules are in
website/grading/: classes (term-bound classes, lists and scores), windows (submission), formula.
"""

import io
import json
from datetime import datetime

from flask import abort, flash, jsonify, redirect, render_template, request, send_file, url_for
from flask_login import current_user, login_required
from sqlalchemy.exc import IntegrityError, OperationalError

from website import db
from website.faculty import permissions
from website.faculty.accounts import actor_from
from website.faculty.main.routes import grading_faculty_id, main
from website.grading import classes as C, formula as F, windows as W
from website.models import AcademicTerm, FacultyAssignment, User

BUSY = 'Another change to this class was being saved at the same moment. Nothing was saved; please try again.'


def _int(value):
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _term():
    """(term, is an earlier term): the current term, or ?term_id= of an earlier one (read-only)."""
    now_term = C.current_term()
    tid = _int(request.args.get('term_id'))
    if tid is None or (C.has_id(now_term) and tid == now_term.id):
        return now_term, False
    t = db.session.get(AcademicTerm, tid)
    return (t, True) if t is not None else (now_term, False)


def _classes(term, past):
    return C.past_classes(grading_faculty_id(), term) if past else C.classes_for(grading_faculty_id(), term)


def _own_class(assignment_id, allow_past=True):
    """The signed-in teacher's own class, or (None, ...) with a message. Nobody opens another teacher's class here."""
    term, past = _term()
    if past and not allow_past:
        flash('An earlier term can only be viewed.', 'danger')
        return None, True
    cls = next((c for c in _classes(term, past) if c.assignment.id == _int(assignment_id)), None)
    if cls is None:
        flash('This class is not in your schedule.', 'danger')
    return cls, past


def _open_class(cls, past=False):
    recs = C.records([cls], cls.term)
    return C.rosters([cls], cls.term, recs, current=not past)[cls.key], recs[cls.key]


def _back(cls=None):
    return redirect(url_for('faculty_main.grading_grade_management', assignment_id=cls.assignment.id if cls else None))


# ---------------------------------------------------------------------------
# the teacher
# ---------------------------------------------------------------------------

@main.route("/grades/dashboard")
@login_required
def grading_faculty_dashboard():
    term = C.current_term()
    classes = _classes(term, False)
    recs = C.records(classes, term)
    lists = C.rosters(classes, term, recs)
    program_counts, class_progress = {}, []
    total_students = total_passed = total_failed = 0
    for c in classes:
        students = lists[c.key]
        count = len(students)
        total_students += count
        code = c.section.program.program_code if c.section and c.section.program else 'Unknown'
        program_counts[code] = program_counts.get(code, 0) + count
        points = [recs[c.key][s.applicant_id].final_grade_point for s in students
                  if s.applicant_id in recs[c.key] and recs[c.key][s.applicant_id].final_grade_point is not None]
        total_failed += sum(1 for p in points if p > F.PASSING)
        total_passed += sum(1 for p in points if p <= F.PASSING)
        class_progress.append({'subject': c.subject.subject_code, 'section': '%s %s' % (code, c.section.name), 'total': count,
                               'graded': len(points), 'percentage': round(len(points) / count * 100) if count else 0})
    return render_template('grading/faculty/dashboard.html', title='Faculty Dashboard', active_nav='dashboard',
                           total_classes=len(classes), total_students=total_students,
                           program_labels=json.dumps(list(program_counts)), program_data=json.dumps(list(program_counts.values())),
                           total_passed=total_passed, total_failed=total_failed, class_progress=class_progress)


@main.route("/grades/manage_classes")
@login_required
def grading_manage_classes():
    return render_template('grading/faculty/manage_classes.html', title="My Class Load", active_nav='manage_classes',
                           current_assignments=_classes(C.current_term(), False))


@main.route("/grades/remove_assignment/<int:assignment_id>", methods=['GET'])
@login_required
def grading_remove_assignment(assignment_id):
    flash('Classes follow the section schedule. Ask your dean to change the schedule instead.', 'info')
    return redirect(url_for('faculty_main.grading_manage_classes'))


@main.route("/grades/grade_management", methods=['GET', 'POST'])
@login_required
def grading_grade_management():
    if request.method == 'POST':
        return _save_scores()
    term, past = _term()
    classes = _classes(term, past)
    wanted = _int(request.args.get('assignment_id'))
    cls = next((c for c in classes if c.assignment.id == wanted), None)
    students, recs, sub = [], {}, None
    if cls is not None:
        students, recs = _open_class(cls, past)
        sub = W.submission(cls)
    submitted = sub is not None and sub.status == W.SUBMITTED
    use_window = W.enabled() and C.has_id(term)
    at = W.now()
    may = W.decision(term.id, current_user.id, at) if use_window else {'ok': False, 'reason': None, 'until': None, 'extended': False}
    version = W.version_of(cls, sub) if cls is not None else F.for_term(term)
    unlinked = C.unlinked_count(grading_faculty_id()) if not past else 0
    return render_template(
        'grading/faculty/grade_management.html', title='Grade Management', active_nav='grades', assignments=classes,
        selected_assignment=cls, students=students, grades_dict=recs, term=term, past=past, submission=sub, submitted=submitted,
        locked=past or submitted, use_window=use_window, may=may, left=W.time_left(may['until'], at) if may['ok'] else None,
        old_terms=[t for t in C.terms_with_records(grading_faculty_id()) if not C.has_id(term) or past or t.id != term.id],
        unlinked=unlinked, score=_score_text, point_of=lambda s: '%.2f' % F.grade_point(version.definition, s),
        pct=lambda period, part: F.percent_label(version.definition['components'][period][part]))


def _score_text(grade, field):
    """What a score cell shows: blank, 18 or 18.5. A function, not a template macro: a class of 40 has 1,440 cells."""
    value = getattr(grade, field) if grade else None
    return '' if value is None else '%g' % value


def _save_scores():
    """Save the whole class record as a draft. All or nothing; refused when the class was submitted meanwhile."""
    cls, _ = _own_class(request.form.get('assignment_id'), allow_past=False)
    if cls is None:
        return _back()
    try:
        # the class list is read before the lock; scores and the state are read again behind it
        names = {s.applicant_id: s.name for s in _open_class(cls)[0]}
        db.session.rollback()
        W.check_editable(cls)
        recs = C.records([cls], cls.term, lock=True)[cls.key]
        maxes = C.parse_maxes(request.form)
        errors = []
        C.save_maxes(cls, maxes, current_user.full_name)
        version = F.for_term(cls.term)
        posted = {_int(x) for x in request.form.getlist('student_id')}
        mine = sorted(posted & set(names))                   # an id that is not in the class list is ignored
        C.ensure_rows(cls, mine, recs)
        for sid in mine:
            g = recs[sid]
            for field in C.SCORE_FIELDS:
                blank, value = C.parse_score(request.form.get('%s_%d' % (field, sid)), maxes[C.MAX_OF[field]],
                                             '%s — %s' % (names[sid], C.field_label(field)), errors)
                setattr(g, field, None if blank else value)
            if not errors:
                F.apply(version.definition, cls, g)
        if errors:
            db.session.rollback()
            for msg in errors[:20]:
                flash(msg, 'danger')
            flash('No grades were saved. Please correct the invalid entries above.', 'warning')
            return _back(cls)
        db.session.commit()
    except (C.ClassError, W.WindowError) as e:
        db.session.rollback()
        flash(str(e), 'danger')
        return _back(cls)
    except (IntegrityError, OperationalError):
        db.session.rollback()
        flash(BUSY, 'danger')
        return _back(cls)
    if request.form.get('action') == 'review' and W.enabled():
        return redirect(url_for('faculty_main.grading_submit_class', assignment_id=cls.assignment.id))
    flash('Draft saved. You can still change it.' if W.enabled() else 'Grades updated successfully.', 'success')
    return _back(cls)


@main.route("/grades/submit/<int:assignment_id>", methods=['GET', 'POST'])
@login_required
def grading_submit_class(assignment_id):
    """GET: the summary (missing scores, failing students). POST: submit; everything is checked again."""
    if not W.enabled():
        flash('Grade submission is not in use.', 'info')
        return _back()
    cls, _ = _own_class(assignment_id, allow_past=False)
    if cls is None:
        return _back()
    if request.method == 'POST':
        try:
            actor = actor_from(current_user)
            db.session.rollback()
            W.submit(actor, cls)
            db.session.commit()
            flash('%s was submitted. The class is now locked.' % cls.label, 'success')
        except W.WindowError as e:
            db.session.rollback()
            flash(str(e), 'danger')
        except (IntegrityError, OperationalError):
            db.session.rollback()
            flash(BUSY, 'danger')
        return _back(cls)
    sub = W.submission(cls)
    if sub is not None and sub.status == W.SUBMITTED:
        flash('This class is already submitted.', 'info')
        return _back(cls)
    students, recs = _open_class(cls)
    at = W.now()
    may = W.decision(cls.term.id, current_user.id, at)
    return render_template('grading/faculty/submit_summary.html', title='Submit Grades', cls=cls, info=W.summary(cls, students, recs),
                           may=may, left=W.time_left(may['until'], at) if may['ok'] else None)


# ---------------------------------------------------------------------------
# Excel and print
# ---------------------------------------------------------------------------

# (Excel header label, grade column field) for every raw-score column.
GRADING_COLUMN_SPECS = []
for _term_key, _label in (('p', 'PRELIM'), ('m', 'MIDTERM'), ('f', 'FINALS')):
    GRADING_COLUMN_SPECS += [(f'{_label} QUIZ {_i}', f'{_term_key}_q{_i}') for _i in range(1, 6)]
    GRADING_COLUMN_SPECS.append((f'{_label} RECITATION', f'{_term_key}_recit'))
    GRADING_COLUMN_SPECS += [(f'{_label} ACTIVITY {_i}', f'{_term_key}_act{_i}') for _i in range(1, 6)]
    GRADING_COLUMN_SPECS.append((f'{_label} EXAM', f'{_term_key}_exam'))


def _grading_header_map(ws, header_row):
    """Build {column_index: grade_field} from a header row, plus id/name columns."""
    mapping, id_col, name_col = {}, None, None
    specs = dict(GRADING_COLUMN_SPECS)
    for cell in ws[header_row]:
        label = str(cell.value or '').strip().upper()
        if label in ('STUDENT ID', 'ID', 'STUDENT NO', 'STUDENT NUMBER'):
            id_col = cell.column
        elif label in ('STUDENT NAME', 'NAME'):
            name_col = cell.column
        elif label in specs:
            mapping[cell.column] = specs[label]
    return id_col, name_col, mapping


def _grading_write_sheet(ws, cls, students, grades_dict, include_scores):
    """Write the shared header/metadata/table layout used by export and template."""
    from openpyxl.styles import Alignment, Border, Font, PatternFill, Side

    ws['A1'] = 'GRADE MANAGEMENT SHEET'
    ws['A1'].font = Font(bold=True, size=14)
    ws['A2'] = f'Subject: {cls.subject.subject_code} - {cls.subject.subject_title}'
    ws['A3'] = f"Section: {cls.section.program.program_code if cls.section.program else ''} {cls.section.name}" + (
        f'   Term: {cls.term.semester} {cls.term.year_name}' if cls.term is not None else '')

    headers = ['STUDENT ID', 'STUDENT NAME'] + [h for h, _ in GRADING_COLUMN_SPECS]
    thin = Side(style='thin', color='B0B0B0')
    border = Border(left=thin, right=thin, top=thin, bottom=thin)
    header_fill = PatternFill('solid', fgColor='DBEAFE')
    header_row = 5
    for col, header in enumerate(headers, start=1):
        cell = ws.cell(row=header_row, column=col, value=header)
        cell.font = Font(bold=True, size=10)
        cell.fill = header_fill
        cell.alignment = Alignment(horizontal='center', vertical='center', wrap_text=True)
        cell.border = border
    for row_offset, student in enumerate(students, start=1):
        g = grades_dict.get(student.applicant_id)
        row = header_row + row_offset
        ws.cell(row=row, column=1, value=student.old_student_id or '').border = border
        ws.cell(row=row, column=2, value=student.name).border = border
        for col, (_, field) in enumerate(GRADING_COLUMN_SPECS, start=3):
            raw = getattr(g, field, None) if include_scores and g is not None else None
            cell = ws.cell(row=row, column=col, value='' if raw is None else raw)
            cell.alignment = Alignment(horizontal='center')
            cell.border = border
    ws.column_dimensions['A'].width = 16
    ws.column_dimensions['B'].width = 34
    for col in range(3, 3 + len(GRADING_COLUMN_SPECS)):
        ws.column_dimensions[ws.cell(row=header_row, column=col).column_letter].width = 13
    ws.row_dimensions[header_row].height = 34
    ws.freeze_panes = ws.cell(row=header_row + 1, column=3)
    return header_row


def _send_sheet(assignment_id, include_scores, prefix):
    from openpyxl import Workbook
    cls, past = _own_class(assignment_id)
    if cls is None:
        return _back()
    students, recs = _open_class(cls, past)
    wb = Workbook()
    wb.active.title = 'Grades'
    _grading_write_sheet(wb.active, cls, students, recs, include_scores)
    output = io.BytesIO()
    wb.save(output)
    output.seek(0)
    return send_file(output, as_attachment=True,
                     download_name=f'{prefix}_{cls.subject.subject_code}_{cls.section.name}.xlsx'.replace(' ', ''),
                     mimetype='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')


@main.route("/grades/grade_management/export/<int:assignment_id>")
@login_required
def grading_export_grades(assignment_id):
    return _send_sheet(assignment_id, True, 'Grades')


@main.route("/grades/grade_management/template/<int:assignment_id>")
@login_required
def grading_grades_template(assignment_id):
    return _send_sheet(assignment_id, False, 'Template_Grades')


@main.route("/grades/grade_management/import/<int:assignment_id>", methods=['POST'])
@login_required
def grading_import_grades(assignment_id):
    from openpyxl import load_workbook
    cls, _ = _own_class(assignment_id, allow_past=False)
    if cls is None:
        return _back()
    file = request.files.get('file')
    if not file or not file.filename:
        flash('Please choose an Excel file to import.', 'danger')
        return _back(cls)
    if not file.filename.lower().endswith(('.xlsx', '.xlsm')):
        flash('Only .xlsx Excel files are supported.', 'danger')
        return _back(cls)
    try:
        ws = load_workbook(file, data_only=True).active
    except Exception:
        flash('The uploaded file could not be opened as an Excel workbook.', 'danger')
        return _back(cls)
    header_row = next((r for r in range(1, 16) if all(_grading_header_map(ws, r)[1:])), None)
    if header_row is None:
        flash('No header row found. Please use the downloaded template file.', 'danger')
        return _back(cls)
    id_col, name_col, col_fields = _grading_header_map(ws, header_row)

    students = _open_class(cls)[0]
    by_id = {s.old_student_id: s for s in students if s.old_student_id}
    by_name = {}
    for s in students:
        for key in ((s.name or '').strip().upper(), f"{(s.last_name or '').strip().upper()}, {(s.first_name or '').strip().upper()}"):
            by_name[key] = None if key in by_name and by_name[key] is not s else s      # two students, one name: needs the ID
    names = {s.applicant_id: s.name for s in students}
    errors, updated, skipped, touched = [], 0, 0, set()
    try:
        db.session.rollback()
        W.check_editable(cls)
        recs = C.records([cls], cls.term, lock=True)[cls.key]
        version = F.for_term(cls.term)
        if not cls.settings_saved:
            C.save_maxes(cls, cls.maxes, current_user.full_name)
        for row in ws.iter_rows(min_row=header_row + 1, max_row=ws.max_row):
            value = lambda col: row[col - 1].value if col and col <= len(row) else None
            id_str = '' if value(id_col) is None else str(value(id_col)).strip()
            name_str = '' if value(name_col) is None else str(value(name_col)).strip()
            if not id_str and not name_str:
                continue
            student = by_id.get(id_str) if id_str else None
            if student is None and name_str:
                student = by_name.get(name_str.upper())
            if student is None:
                skipped += 1
                errors.append(f"'{name_str or id_str}' is not in this class list — skipped.")
                continue
            sid = student.applicant_id
            if sid in touched:
                continue
            touched.add(sid)
            scores = {}
            for col, field in col_fields.items():
                bad = []
                blank, v = C.parse_score(value(col), cls.maxes[C.MAX_OF[field]], f'{names[sid]} — {C.field_label(field)}', bad)
                errors += bad
                if not blank and not bad:
                    scores[field] = v
            if scores:
                g = C.row_for(cls, sid, recs)
                for field, v in scores.items():
                    setattr(g, field, v)
                F.apply(version.definition, cls, g)
                updated += 1
        if not updated:
            db.session.rollback()
        else:
            db.session.commit()
    except W.WindowError as e:
        db.session.rollback()
        flash(str(e), 'danger')
        return _back(cls)
    except (IntegrityError, OperationalError):
        db.session.rollback()
        flash(BUSY, 'danger')
        return _back(cls)
    if updated:
        flash(f'Successfully imported grades for {updated} student(s).', 'success')
    elif errors:
        flash('No grades were imported. Please correct the file and try again.', 'warning')
    else:
        flash('No grade values were found in the uploaded file.', 'warning')
    if skipped:
        flash(f'{skipped} row(s) did not match a student in this class.', 'warning')
    for msg in errors[:10]:
        flash(msg, 'warning' if updated else 'danger')
    if len(errors) > 10:
        flash(f'...and {len(errors) - 10} more issues.', 'warning')
    return _back(cls)


@main.route("/grades/print_report/<int:assignment_id>/<report_type>")
@login_required
def grading_print_faculty_report(assignment_id, report_type):
    cls, past = _own_class(assignment_id)
    if cls is None:
        return _back()
    column, title = {'prelim': ('prelim_grade', 'PRELIM GRADE'), 'midterm': ('midterm_grade', 'MIDTERM GRADE'),
                     'finals': ('final_term_grade', 'FINAL TERM GRADE')}.get(report_type, (None, None))
    if column is None:
        abort(404)
    students, recs = _open_class(cls, past)
    version = W.version_of(cls, W.submission(cls))
    rows = []
    for s in students:
        g = recs.get(s.applicant_id)
        pct = (getattr(g, column) or 0) if g is not None else 0
        rows.append({'name': s.name, 'percentage': pct,
                     'grade_point': 5.00 if g is None else 0 if pct == 0 else F.grade_point(version.definition, pct)})
    return render_template('grading/faculty/print_rog.html', assignment=cls, students=rows, report_title=title,
                           current_date=datetime.now().strftime("%Y-%m-%d"))


# ---------------------------------------------------------------------------
# Grade Submission (administrator: manage; dean / program chair: own programs; teacher: own classes)
# ---------------------------------------------------------------------------

@main.route('/grade-submission')
@login_required
def grade_submission():
    term, past = _term()
    rows, w, unlinked = [], None, []
    manage = permissions.can('window.manage')
    if C.has_id(term):
        if permissions.can('records.view'):
            rows = W.progress(term, lambda s: permissions.code_in_scope(s.program.program_code if s.program else ''))
        else:
            rows = [r for r in W.progress(term) if r['key'][0] == current_user.id]
        w = W.window(term.id) if W.ready() else None
    if manage:
        unlinked = C.unlinked_groups()
    counts = {k: sum(1 for r in rows if r['state'] == k) for k in (W.NOT_STARTED, W.DRAFT, W.SUBMITTED, W.RETURNED)}
    counts['late'] = sum(1 for r in rows if r['late'])
    teachers = (User.query.filter(User.role.in_(permissions.TEACHING_ROLES), User.system == 'faculty', User.status == 'active')
                .order_by(User.full_name).all()) if manage else []
    terms = AcademicTerm.query.order_by(AcademicTerm.year_name.desc(), AcademicTerm.semester.desc()).all()
    return render_template('grading/admin/grade_submission.html', title='Grade Submission', term=term, rows=rows, window=w, counts=counts,
                           manage=manage, past=past, teachers=teachers, unlinked=unlinked, terms=terms, enabled=W.enabled(), ready=W.ready(),
                           now=W.now(), extensions=W.extensions(term.id) if W.ready() and C.has_id(term) else {})


def _manage_window(work, done):
    term = C.current_term()
    if not W.enabled() or not C.has_id(term):
        flash('Grade submission is switched off (Feature flags) or there is no current term.', 'danger')
        return redirect(url_for('faculty_main.grade_submission'))
    try:
        actor = actor_from(current_user)
        db.session.rollback()
        res = work(actor, term.id)
        db.session.commit()
        flash(done(res) if callable(done) else done, 'success')
    except W.WindowError as e:
        db.session.rollback()
        flash(str(e), 'danger')
    except (IntegrityError, OperationalError):
        db.session.rollback()
        flash('Somebody else changed this at the same moment. Nothing was changed; please try again.', 'danger')
    return redirect(url_for('faculty_main.grade_submission'))


def _when(name):
    """'2026-12-18T17:00' of a datetime-local input: Manila time, as everywhere in the system."""
    raw = (request.form.get(name) or '').strip()
    for fmt in ('%Y-%m-%dT%H:%M', '%Y-%m-%dT%H:%M:%S'):
        try:
            return datetime.strptime(raw, fmt)
        except ValueError:
            continue
    return None


@main.route('/grade-submission/switch', methods=['POST'])
@login_required
def grade_window_switch():
    on = request.form.get('open') == '1'
    return _manage_window(lambda a, t: W.set_open(a, t, on, request.form.get('reason')),
                          'Grade submission is %s.' % ('OPEN' if on else 'CLOSED'))


@main.route('/grade-submission/deadline', methods=['POST'])
@login_required
def grade_window_deadline():
    return _manage_window(lambda a, t: W.set_deadline(a, t, _when('deadline'), request.form.get('reason')),
                          lambda w: 'The deadline for everyone is %s.' % W._fmt(w.deadline))


@main.route('/grade-submission/extend', methods=['POST'])
@login_required
def grade_window_extend():
    return _manage_window(lambda a, t: W.extend_teacher(a, t, _int(request.form.get('user_id')) or 0, _when('until'), request.form.get('reason')),
                          lambda r: '%s may submit until %s.' % (r[1].full_name, W._fmt(r[0].until)))


@main.route('/grade-submission/return/<int:assignment_id>', methods=['POST'])
@login_required
def grade_return(assignment_id):
    """Also works while the feature is switched off, so a locked class can always be opened again."""
    term = C.current_term()
    try:
        actor = actor_from(current_user)
        db.session.rollback()
        W.give_back(actor, term.id if C.has_id(term) else 0, assignment_id, request.form.get('reason'))
        db.session.commit()
        flash('The class was returned to the teacher.', 'success')
    except W.WindowError as e:
        db.session.rollback()
        flash(str(e), 'danger')
    return redirect(url_for('faculty_main.grade_submission'))


@main.route('/grade-submission/link-term', methods=['POST'])
@login_required
def grade_link_term():
    """Say which term older scores belong to (adds link rows; the scores are not changed)."""
    from website.admin_tools.common import audit
    fid, sid, tid = (_int(request.form.get(k)) for k in ('faculty_id', 'subject_id', 'term_id'))
    try:
        if not C.tied():
            raise C.ClassError('The database migration 0035 has not been applied yet.')
        actor = actor_from(current_user)
        db.session.rollback()
        done, left = C.link_group(actor.name, fid, sid, tid)
        audit('grade_term_link', actor, {'faculty_id': fid, 'subject_id': sid, 'linked': done, 'left_out': left}, term_id=tid)
        db.session.commit()
        flash('%d score row(s) now belong to that term.%s' % (done, ' %d left out: the student already has scores there.' % left if left else ''),
              'success' if done else 'warning')
    except (C.ClassError, IntegrityError) as e:
        db.session.rollback()
        flash(str(e) if isinstance(e, C.ClassError) else 'Nothing was changed.', 'danger')
    return redirect(url_for('faculty_main.grade_submission') + '#unlinked')


@main.route('/grade-submission/class/<int:assignment_id>')
@login_required
def grade_class_record(assignment_id):
    """Read-only results of one class for the administrator, the dean and the program chair (own programs)."""
    a = FacultyAssignment.query.get_or_404(assignment_id)
    permissions.require_program(a.section.program)
    term, past = _term()
    cls = C.wrap([a], term)[0]
    students, recs = _open_class(cls, past)
    sub = W.submission(cls)
    return render_template('grading/admin/class_record.html', title=cls.label, cls=cls, students=students, recs=recs, sub=sub, term=term,
                           past=past, version=W.version_of(cls, sub))


# ---------------------------------------------------------------------------
# Grading formula
# ---------------------------------------------------------------------------

@main.route('/grading-formula')
@login_required
def grading_formula():
    from website import feature_flags
    from website.schema_guard import migration_applied
    from website.terms import order_key
    term = C.current_term()
    current = F.for_term(term)
    key = order_key(term.year_name, term.semester) if term is not None else None
    starts = [t for t in AcademicTerm.query.all() if order_key(t.year_name, t.semester) and (key is None or order_key(t.year_name, t.semester) >= key)]
    starts.sort(key=lambda t: order_key(t.year_name, t.semester))
    return render_template('grading/admin/formula.html', title='Grading Formula', current=current, versions=F.versions(), F=F, term=term,
                           starts=starts, can_edit=permissions.can('formula.manage') and feature_flags.enabled('h8_grading_formula')
                           and migration_applied('0036_grading_formulas') and C.tied())


def _posted_formula():
    """(definition, starting term) or FormulaError."""
    return F.parse(request.form), db.session.get(AcademicTerm, _int(request.form.get('term_id')) or 0)


@main.route('/grading-formula/preview', methods=['POST'])
@login_required
def grading_formula_preview():
    """Live example (and, with ?impact=1, how many draft classes would change). Changes nothing."""
    try:
        definition, start = _posted_formula()
    except F.FormulaError as e:
        return jsonify({'ok': False, 'errors': e.messages})
    ex = []
    for k in ('quiz', 'recitation', 'activity', 'exam'):
        try:
            ex.append(min(100.0, max(0.0, float(request.form.get('ex_' + k) or 0))))
        except ValueError:
            ex.append(0.0)
    out = {'ok': True, 'example': F.compute(definition, {k: tuple(ex) for k in ('prelim', 'midterm', 'finals')})}
    if request.args.get('impact') == '1':
        term = C.current_term()
        from website.terms import order_key
        applies = start is not None and C.has_id(term) and order_key(start.year_name, start.semester) <= order_key(term.year_name, term.semester)
        out['classes'], out['students'] = W.formula_impact(term, definition) if applies else (0, 0)
        out['applies_now'] = bool(applies)
    db.session.rollback()
    return jsonify(out)


@main.route('/grading-formula/save', methods=['POST'])
@login_required
def grading_formula_save():
    from website import feature_flags
    from website.schema_guard import migration_applied
    back = redirect(url_for('faculty_main.grading_formula'))
    if not feature_flags.enabled('h8_grading_formula') or not migration_applied('0036_grading_formulas'):
        flash('Editing the grading formula is switched off.', 'danger')
        return back
    if request.form.get('confirm') != '1':
        flash('Tick the confirmation first. Nothing was saved.', 'danger')
        return back
    try:
        definition, start = _posted_formula()
        actor = actor_from(current_user)
        db.session.rollback()
        start = db.session.get(AcademicTerm, start.id) if start is not None else None
        row, changed = W.save_formula(actor, definition, start, request.form.get('reason'), C.current_term())
        db.session.commit()
        flash('Version %d is saved. %d draft record(s) were recalculated; submitted grades were not touched.' % (row.version_no, changed), 'success')
    except (F.FormulaError, W.WindowError) as e:
        db.session.rollback()
        for msg in getattr(e, 'messages', [str(e)]):
            flash(msg, 'danger')
    except (IntegrityError, OperationalError):
        db.session.rollback()
        flash('Somebody else saved a formula at the same moment. Nothing was saved; please check and try again.', 'danger')
    return back
