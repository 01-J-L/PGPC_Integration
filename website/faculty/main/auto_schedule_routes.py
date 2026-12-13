"""Automatic Assign on the section schedule grid (website/faculty/auto_schedule.py does the scheduling).

Three JSON endpoints used by the wizard on section_schedule_grid_final.html:

    GET  .../setup    curricula, subjects not yet scheduled, teachers, rooms and remembered fixed days
    POST .../preview  run the scheduler; nothing is saved
    POST .../apply    check the previewed classes again and save them as drafts

The manual add / edit / delete of the grid (routes.section_schedule_grid) is not used or changed here.
"""

import re
from collections import Counter

from flask import flash, jsonify, request, url_for
from flask_login import current_user, login_required
from sqlalchemy import text

from website import db
from website.curriculum.service import normalize_code
from website.faculty import auto_schedule as A
from website.faculty import permissions, term as faculty_term
from website.faculty.main.routes import DAYS_OF_WEEK, academic_term_status, main
from website.faculty.scheduling import (find_section, get_section_version, load_ids_for_semester, program_versions,
                                        resolve_subject, save_section_version, set_load_term, subjects_for)
from website.models import Program, Room, TeachingLoad, User

_URL = '/section-grid/auto/prog<program_id>/sec<section_name>/sem<int:semester>'
_LOCK = 'pgpc_auto_schedule'


class _Refused(Exception):
    def __init__(self, message, status=400):
        super(_Refused, self).__init__(message)
        self.message, self.status = message, status


def _context(program_id, section_name, semester, curriculum_id=None):
    """Everything about the section the wizard needs (the same rules as the grid page)."""
    program = Program.query.get_or_404(program_id)
    permissions.require_program(program)
    if semester not in (1, 2, 3):
        raise _Refused('Unknown semester.', 404)
    if section_name.lower().startswith((program.program_code or '').lower()):
        section_name = section_name[len(program.program_code or ''):].strip()
    label = '%s %s' % (program.program_code, section_name)

    setting = faculty_term.setting('school_year')
    school_year = setting.value.strip() if setting and setting.value else None

    section = find_section(program_id, section_name)
    version = get_section_version(section, program_id, curriculum_id)

    year = None
    try:
        year = int(section_name[0])
    except (ValueError, IndexError):
        pass
    if year is None and section is not None and section.year_level:
        found = re.search(r'\d+', section.year_level)
        if found:
            year = int(found.group())

    scheduled = Counter()
    if school_year:
        for load in TeachingLoad.query.filter(TeachingLoad.section == label, TeachingLoad.school_year == school_year,
                                              TeachingLoad.id.in_(load_ids_for_semester(semester, program_id) or [0])):
            scheduled[normalize_code(load.course_code)] += 1

    subjects = subjects_for(version, year, semester) if version is not None else []
    lab_types = {}
    try:
        from website.grading import labs
        lab_types = labs.subject_types([s.id for s in subjects])
    except Exception:                                    # grading tables missing: every subject is a lecture
        db.session.rollback()
    offered, rows, seen = {}, [], set()
    for s in subjects:
        key = normalize_code(s.code_key or s.subject_code)
        if not key or key in seen:
            continue
        seen.add(key)
        row = {'key': key, 'subject_code': s.subject_code, 'description': s.description,
               'units': float(s.units or 0), 'is_lab': lab_types.get(s.id) == 'lab', 'scheduled': scheduled[key]}
        rows.append(row)
        if not scheduled[key]:
            offered[key] = row

    teachers = (User.query.filter(User.role.in_(permissions.TEACHING_ROLES), User.status == 'active')
                .order_by(User.full_name).all())
    rooms = [r.room_name for r in Room.query.order_by(Room.room_name).all()]
    return {'program': program, 'section_name': section_name, 'label': label, 'school_year': school_year,
            'semester': semester, 'section': section, 'version': version, 'year': year, 'rows': rows,
            'offered': offered, 'teachers': teachers, 'rooms': rooms}


def _refuse_closed():
    ended, message = academic_term_status()
    if ended:
        raise _Refused('%s Scheduling is locked until the academic term is updated.' % message, 409)


def _json_error(e):
    return jsonify({'ok': False, 'error': e.message}), e.status


def _plan(ctx, data):
    """(settings, [(subject, [Meeting])]) from a wizard request, refused when anything is off."""
    if not ctx['school_year']:
        raise _Refused('The school year is not set in System Settings.')
    if ctx['version'] is None:
        raise _Refused('This program has no curriculum. Add one before using Automatic Assign.')
    try:
        settings = A.read_settings(data)
        subjects = A.read_subjects(data, ctx['offered'], {t.id for t in ctx['teachers']}, ctx['rooms'])
    except A.Invalid as e:
        raise _Refused(str(e))
    return settings, subjects


def _teacher_names(ctx):
    return {t.id: t.full_name for t in ctx['teachers']}


@main.route(_URL + '/setup', methods=['GET'])
@login_required
def auto_schedule_setup(program_id, section_name, semester):
    try:
        ctx = _context(program_id, section_name, semester, request.args.get('curriculum'))
    except _Refused as e:
        return _json_error(e)
    version = ctx['version']
    term_loads = []
    if ctx['school_year']:
        term_loads = TeachingLoad.query.filter(TeachingLoad.school_year == ctx['school_year'],
                                               TeachingLoad.id.in_(load_ids_for_semester(semester) or [0])).all()
    suggested = A.suggested_teachers(set(ctx['offered']), term_loads, ctx['teachers'])
    fixed = A.fixed_days(ctx['program'].program_id)
    lec_rooms, lab_rooms = A.guess_room_pools(ctx['rooms'])
    ended, ended_message = academic_term_status()
    for row in ctx['rows']:
        row['teacher_id'] = suggested.get(row['key'])
        row['fixed_day'] = fixed.get(row['key'], '')
    last_settings, last_run = A.run_summary(A.last_run(ctx['label'], ctx['school_year'], semester))
    return jsonify({
        'ok': True,
        'section': ctx['label'],
        'school_year': ctx['school_year'],
        'curriculum': {'id': version.id, 'name': version.name} if version else None,
        'curricula': [{'id': v.id, 'name': v.name, 'default': bool(v.is_default_for_new)}
                      for v in program_versions(ctx['program'].program_id)],
        'subjects': ctx['rows'],
        'teachers': [{'id': t.id, 'name': t.full_name} for t in ctx['teachers']],
        'rooms': ctx['rooms'],
        'lecture_rooms': lec_rooms,
        'lab_rooms': lab_rooms,
        'days': DAYS_OF_WEEK,
        'locked': ended_message if ended else None,
        'last_settings': last_settings,
        'last_run': last_run,
    })


@main.route(_URL + '/preview', methods=['POST'])
@login_required
def auto_schedule_preview(program_id, section_name, semester):
    data = request.get_json(silent=True) or {}
    try:
        ctx = _context(program_id, section_name, semester, data.get('curriculum_id'))
        _refuse_closed()
        settings, subjects = _plan(ctx, data)
    except _Refused as e:
        return _json_error(e)

    meetings = [m for _, ms in subjects for m in ms]
    busy = A.term_busy(ctx['school_year'], semester, ctx['label'])
    result = A.solve(meetings, busy, settings)

    names, info = _teacher_names(ctx), {s['key']: s for s, _ in subjects}
    placed = []
    for m in meetings:
        v = result['placed'].get(m.key)
        if v is None:
            continue
        day, start, end, room = v
        placed.append({'key': m.key, 'code': m.code, 'subject_code': info[m.code]['subject_code'],
                       'description': info[m.code]['description'], 'kind': A.KIND_LABEL[m.kind],
                       'teacher_id': m.teacher_id, 'teacher': names.get(m.teacher_id, ''),
                       'day': day, 'start': A.hhmm(start), 'end': A.hhmm(end), 'room': room,
                       'time': '%s - %s' % (A.label_time(start), A.label_time(end))})
    order = {d: i for i, d in enumerate(DAYS_OF_WEEK)}
    placed.sort(key=lambda p: (order.get(p['day'], 9), p['start']))
    unplaced = []
    for m in meetings:
        if m.key in result['unplaced']:
            reason = result['unplaced'][m.key].replace('the teacher', names.get(m.teacher_id, 'the teacher'))
            unplaced.append({'key': m.key, 'subject_code': info[m.code]['subject_code'], 'kind': A.KIND_LABEL[m.kind],
                             'hours': m.minutes / 60.0, 'reason': reason})
    return jsonify({'ok': True, 'complete': result['complete'], 'placed': placed, 'unplaced': unplaced,
                    'meetings': len(meetings)})


@main.route(_URL + '/apply', methods=['POST'])
@login_required
def auto_schedule_apply(program_id, section_name, semester):
    data = request.get_json(silent=True) or {}
    lock_conn = None
    try:
        ctx = _context(program_id, section_name, semester, data.get('curriculum_id'))
        _refuse_closed()
        # One Automatic Assign at a time, so two runs cannot both take the same free slot.
        # The lock lives on its own connection: the session's connection goes back to the pool on commit.
        lock_conn = db.engine.connect()
        if lock_conn.execute(text('SELECT GET_LOCK(:n, 15)'), {'n': _LOCK}).scalar() != 1:
            raise _Refused('Another Automatic Assign is being saved. Try again in a moment.', 409)
        # read again under the lock: a subject scheduled meanwhile is no longer offered
        ctx = _context(program_id, section_name, semester, data.get('curriculum_id'))
        settings, subjects = _plan(ctx, data)
        rows = _checked_placements(data.get('placements'), subjects, settings)

        busy = A.term_busy(ctx['school_year'], semester, ctx['label'])
        clashes = A.plan_conflicts([(r['meeting'].key, r['day'], r['start'], r['end'], r['room'], r['meeting'].teacher_id)
                                    for r in rows], busy)
        if clashes:
            raise _Refused('Some classes were saved by someone else since the preview, so %s no longer fit%s. '
                           'Nothing was saved. Run the preview again.'
                           % (_listing(clashes, rows), '' if len(clashes) != 1 else 's'), 409)

        teachers = {t.id: t for t in ctx['teachers']}
        version = ctx['version']
        created = []
        for r in rows:
            m = r['meeting']
            resolved = resolve_subject(version, m.code, ctx['program'].program_id)
            if resolved is None:
                raise _Refused('%s is not part of the selected curriculum.' % m.code)
            load = TeachingLoad(teacher=teachers[m.teacher_id], section=ctx['label'], course_code=resolved['code'],
                                course_description=resolved['description'], day=r['day'],
                                time_start=A.to_time(r['start']), time_end=A.to_time(r['end']), room=r['room'],
                                school_year=ctx['school_year'], is_published=False)
            db.session.add(load)
            db.session.flush()
            set_load_term(load, semester, version)
            created.append(load.id)
        A.record_run(ctx['program'].program_id, ctx['label'], ctx['school_year'], semester, data, created,
                     current_user.full_name)
        if data.get('remember_fixed_days'):
            A.remember_fixed_days(ctx['program'].program_id, [(s['key'], s['fixed_day']) for s, _ in subjects],
                                  current_user.full_name)
        db.session.commit()
    except _Refused as e:
        db.session.rollback()
        return _json_error(e)
    except Exception:
        db.session.rollback()
        raise
    finally:
        if lock_conn is not None:
            try:
                lock_conn.execute(text('SELECT RELEASE_LOCK(:n)'), {'n': _LOCK})
            finally:
                lock_conn.close()

    save_section_version(ctx['section'], ctx['version'], current_user.full_name)
    flash('Automatic Assign added %d class%s as DRAFTS. Check them, then click "Save & Notify Faculty".'
          % (len(rows), '' if len(rows) == 1 else 'es'), 'info')
    return jsonify({'ok': True, 'saved': len(rows),
                    'redirect': url_for('faculty_main.section_schedule_grid', program_id=ctx['program'].program_id,
                                        section_name=ctx['section_name'], semester=semester)})


def _checked_placements(raw, subjects, settings):
    """The previewed placements, each checked against its meeting (length, day, hours, room)."""
    meetings = {m.key: m for _, ms in subjects for m in ms}
    if not isinstance(raw, list) or not raw:
        raise _Refused('There is nothing to save. Run the preview first.')
    rows, seen = [], set()
    for p in raw:
        if not isinstance(p, dict):
            raise _Refused('The preview could not be read. Run it again.')
        m = meetings.get(p.get('key'))
        if m is None or m.key in seen:
            raise _Refused('The preview does not match the subjects. Run it again.')
        seen.add(m.key)
        day, start, end, room = p.get('day'), A.to_minutes(p.get('start')), A.to_minutes(p.get('end')), p.get('room')
        allowed_days = [m.fixed_day] if m.fixed_day else settings['days']
        lunch = settings.get('lunch')
        if (day not in allowed_days or start is None or end is None or end - start != m.minutes or
                start < settings['start'] or end > settings['end'] or room not in m.rooms or
                (lunch and start < lunch[1] and lunch[0] < end)):
            raise _Refused('The preview does not match the settings any more. Run it again.')
        rows.append({'meeting': m, 'day': day, 'start': start, 'end': end, 'room': room})
    return rows


def _listing(clashes, rows):
    keys = []
    for key, _, _ in clashes:
        code = key.rsplit('-', 2)[0]
        if code not in keys:
            keys.append(code)
    return ', '.join(keys)


@main.route(_URL + '/undo', methods=['POST'])
@login_required
def auto_schedule_undo(program_id, section_name, semester):
    """Undo last Automatic Assign: delete the classes the newest run of the section created that are still drafts."""
    data = request.get_json(silent=True) or {}
    try:
        ctx = _context(program_id, section_name, semester)
        _refuse_closed()
        run = A.last_run(ctx['label'], ctx['school_year'], semester)
        if run is None or run.undone_at is not None:
            raise _Refused('There is no Automatic Assign to undo for this section.', 409)
        if str(data.get('run_id')) != str(run.id):
            raise _Refused('A newer Automatic Assign was saved meanwhile. Close the wizard, reload the page and try again.', 409)
        removed, kept = A.undo(run, current_user.full_name)
        db.session.commit()
    except _Refused as e:
        db.session.rollback()
        return _json_error(e)
    except Exception:
        db.session.rollback()
        raise
    message = 'Undid the last Automatic Assign: removed %d draft class%s.' % (removed, '' if removed == 1 else 'es')
    if kept:
        message += (' %d class%s already sent to faculty %s kept; delete %s by hand if needed.'
                    % (kept, '' if kept == 1 else 'es', 'was' if kept == 1 else 'were', 'it' if kept == 1 else 'them'))
    flash(message, 'info')
    return jsonify({'ok': True, 'removed': removed, 'kept': kept,
                    'redirect': url_for('faculty_main.section_schedule_grid', program_id=ctx['program'].program_id,
                                        section_name=ctx['section_name'], semester=semester)})
