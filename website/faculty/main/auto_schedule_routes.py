"""Automatic Assign on the section schedule grid (website/faculty/auto_schedule.py does the scheduling).

Three JSON endpoints used by the wizard on section_schedule_grid_final.html:

    GET  .../setup    curricula, subjects not yet scheduled, teachers, rooms, remembered fixed days and the other
                      sections of the same year level
    POST .../preview  run the scheduler; nothing is saved
    POST .../apply    check the previewed classes again and save them as drafts

Phase 3: one run may schedule several sections of the year level (`sections`: the other sections' names; the
section of the page is always included), and a subject's teacher may be "auto" (the system picks one of the
teachers who taught the subject before, within `teacher_max_hours` a week).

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
from website.models import Program, Room, Section, TeachingLoad, User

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


def _display_name(program, section):
    name = section.name or ''
    code = program.program_code or ''
    if code and name.lower().startswith(code.lower()):
        name = name[len(code):].strip()
    return name


def _year_of(name, year_level):
    if name[:1].isdigit():
        return int(name[0])
    found = re.search(r'\d+', year_level or '')
    return int(found.group()) if found else None


def _siblings(ctx):
    """[name] of the program's other sections of the same year level that can be scheduled this term."""
    if ctx['year'] is None:
        return []
    from website.sections.protection import archived_ids
    archived = archived_ids()
    out = []
    for sec in Section.query.filter_by(program_id=ctx['program'].program_id).all():
        name = _display_name(ctx['program'], sec)
        if (sec.id in archived or not name or name.upper() == ctx['section_name'].upper() or
                _year_of(name, sec.year_level) != ctx['year']):
            continue
        if not (sec.is_active or sec.school_year in (None, ctx['school_year'])):
            continue
        if name not in out:
            out.append(name)
    return sorted(out, key=lambda n: [int(t) if t.isdigit() else t.lower() for t in re.split('([0-9]+)', n)])


def _plan_all(ctx, data):
    """(settings, [(ctx, [(subject, [Meeting])])]) for the page's section and the other sections asked for.

    A subject already scheduled in another section is left out there (its classes stay as they are)."""
    settings, subjects = _plan(ctx, data)
    asked = data.get('sections') or []
    if not isinstance(asked, list):
        raise _Refused('The sections could not be read.')
    allowed = {n.upper(): n for n in _siblings(ctx)}
    out, seen = [(ctx, subjects)], {ctx['section_name'].upper()}
    for name in asked:
        real = allowed.get(str(name or '').strip().upper())
        if real is None:
            raise _Refused('%s is not a section of %s year %s.' % (name, ctx['program'].program_code, ctx['year']))
        if real.upper() in seen:
            continue
        seen.add(real.upper())
        other = _context(ctx['program'].program_id, real, ctx['semester'], ctx['version'].id if ctx['version'] else None)
        out.append((other, [(sub, ms) for sub, ms in subjects if sub['key'] in other['offered']]))
    return settings, out


def _history(ctx, plans):
    codes = {sub['key'] for _, subjects in plans for sub, ms in subjects if any(m.teacher_id is None for m in ms)}
    return A.teacher_history(codes, [t.id for t in ctx['teachers']])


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
    history = A.teacher_history({r['key'] for r in ctx['rows']}, [t.id for t in ctx['teachers']])
    for row in ctx['rows']:
        row['pickable'] = len(history.get(row['key']) or ())
    others = []
    if ctx['school_year'] and version is not None:
        for name in _siblings(ctx):
            other = _context(ctx['program'].program_id, name, semester, version.id)
            others.append({'name': name, 'label': other['label'],
                           'scheduled': sum(1 for r in other['rows'] if r['scheduled']),
                           'open': len(other['offered'])})
    return jsonify({
        'year': ctx['year'],
        'other_sections': others,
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
        settings, plans = _plan_all(ctx, data)
    except _Refused as e:
        return _json_error(e)

    busy = A.term_busy(ctx['school_year'], semester)
    result = A.schedule([(c['label'], subjects) for c, subjects in plans], busy, settings, _history(ctx, plans))

    names = _teacher_names(ctx)
    info = {s['key']: s for _, subjects in plans for s, _ in subjects}
    short = {c['label'].strip().upper(): c['section_name'] for c, _ in plans}
    order = {d: i for i, d in enumerate(DAYS_OF_WEEK)}
    placed, unplaced = [], []
    for m in result['meetings']:
        label = A.label_of(m)
        v = result['placed'].get(m.key)
        if v is not None:
            day, start, end, room = v
            placed.append({'key': m.key, 'section': short[label], 'code': m.code,
                           'subject_code': info[m.code]['subject_code'], 'description': info[m.code]['description'],
                           'kind': A.KIND_LABEL[m.kind], 'teacher_id': m.teacher_id,
                           'teacher': names.get(m.teacher_id, ''), 'picked': (label, m.code) in result['picked'],
                           'day': day, 'start': A.hhmm(start), 'end': A.hhmm(end), 'room': room,
                           'time': '%s - %s' % (A.label_time(start), A.label_time(end))})
        elif m.key in result['unplaced']:
            reason = result['unplaced'][m.key].replace('the teacher', names.get(m.teacher_id, 'the teacher'))
            unplaced.append({'key': m.key, 'section': short[label], 'subject_code': info[m.code]['subject_code'],
                             'kind': A.KIND_LABEL[m.kind], 'hours': m.minutes / 60.0, 'reason': reason})
    placed.sort(key=lambda p: (order.get(p['day'], 9), p['start'], p['section']))
    skipped = [{'section': c['section_name'], 'subjects': [s['subject_code'] for s, _ in plans[0][1]
                                                          if s['key'] not in {x['key'] for x, _ in subjects}]}
               for c, subjects in plans[1:]]
    return jsonify({'ok': True, 'complete': result['complete'], 'placed': placed, 'unplaced': unplaced,
                    'meetings': len(result['meetings']), 'sections': [c['section_name'] for c, _ in plans],
                    'skipped': [x for x in skipped if x['subjects']]})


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
        settings, plans = _plan_all(ctx, data)
        busy = A.term_busy(ctx['school_year'], semester)
        rows = _checked_placements(data.get('placements'), plans, settings, _history(ctx, plans), busy)

        clashes = A.plan_conflicts([(r['meeting'].key, r['day'], r['start'], r['end'], r['room'], r['teacher_id'],
                                     r['label']) for r in rows], busy)
        if clashes:
            raise _Refused('Some classes were saved by someone else since the preview, so %s no longer fit%s. '
                           'Nothing was saved. Run the preview again.'
                           % (_listing(clashes, rows), '' if len(clashes) != 1 else 's'), 409)

        teachers = {t.id: t for t in ctx['teachers']}
        version = ctx['version']
        created = {c['label']: [] for c, _ in plans}
        for r in rows:
            m = r['meeting']
            resolved = resolve_subject(version, m.code, ctx['program'].program_id)
            if resolved is None:
                raise _Refused('%s is not part of the selected curriculum.' % m.code)
            load = TeachingLoad(teacher=teachers[r['teacher_id']], section=r['label'], course_code=resolved['code'],
                                course_description=resolved['description'], day=r['day'],
                                time_start=A.to_time(r['start']), time_end=A.to_time(r['end']), room=r['room'],
                                school_year=ctx['school_year'], is_published=False)
            db.session.add(load)
            db.session.flush()
            set_load_term(load, semester, version)
            created[r['label']].append(load.id)
        for c, _ in plans:
            if created[c['label']]:
                A.record_run(ctx['program'].program_id, c['label'], ctx['school_year'], semester, data,
                             created[c['label']], current_user.full_name)
        if data.get('remember_fixed_days'):
            A.remember_fixed_days(ctx['program'].program_id, [(s['key'], s['fixed_day']) for s, _ in plans[0][1]],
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

    for c, _ in plans:
        if created[c['label']] or c is ctx:
            save_section_version(c['section'], ctx['version'], current_user.full_name)
    done = [(c['section_name'], len(created[c['label']])) for c, _ in plans if created[c['label']]]
    where = '' if len(plans) == 1 else ' (%s)' % ', '.join('%s: %d' % d for d in done)
    flash('Automatic Assign added %d class%s as DRAFTS%s. Check them, then click "Save & Notify Faculty".'
          % (len(rows), '' if len(rows) == 1 else 'es', where), 'info')
    return jsonify({'ok': True, 'saved': len(rows), 'sections': dict(done),
                    'redirect': url_for('faculty_main.section_schedule_grid', program_id=ctx['program'].program_id,
                                        section_name=ctx['section_name'], semester=semester)})


def _checked_placements(raw, plans, settings, history, busy):
    """The previewed placements, each checked against its meeting (length, day, hours, room, teacher).

    A fixed teacher must be the one chosen; a picked teacher must have taught the subject before, keep one
    teacher per subject and section, and stay within the weekly limit."""
    meetings = {}
    for i, (c, subjects) in enumerate(plans):
        for _, ms in subjects:
            for m in ms:
                key = A.section_key(i, c['label'], m.key)
                meetings[key] = (c['label'], m.copy(key, c['label'], m.teacher_id))
    if not isinstance(raw, list) or not raw:
        raise _Refused('There is nothing to save. Run the preview first.')
    rows, seen, per_subject = [], set(), {}
    minutes = A.term_minutes(busy)
    for p in raw:
        if not isinstance(p, dict):
            raise _Refused('The preview could not be read. Run it again.')
        label, m = meetings.get(p.get('key'), (None, None))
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
        try:
            teacher = int(p.get('teacher_id'))
        except (TypeError, ValueError):
            teacher = None
        if m.teacher_id is not None:
            ok = teacher in (None, m.teacher_id)        # an older wizard sends no teacher for a chosen one
            teacher = m.teacher_id
        else:
            ok = (teacher in (history.get(m.code) or ()) and
                  per_subject.setdefault((label, m.code), teacher) == teacher)
            minutes[teacher] += m.minutes
            cap = settings.get('teacher_cap')
            if ok and cap is not None and minutes[teacher] > cap:
                raise _Refused('A picked teacher would teach more than %g hours a week. Run the preview again.'
                               % (cap / 60.0))
        if not ok:
            raise _Refused('The preview does not match the teachers any more. Run it again.')
        rows.append({'meeting': m, 'label': label, 'teacher_id': teacher, 'day': day, 'start': start, 'end': end,
                     'room': room})
    return rows


def _listing(clashes, rows):
    keys = []
    for key, _, _ in clashes:
        code = key.rsplit('-', 2)[0].replace('|', ' ')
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
