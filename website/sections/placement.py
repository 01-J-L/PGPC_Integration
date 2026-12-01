"""Section seats and the staff "Force to Enrolling" placement (2026-12 enrollment flow, C).

Seats
-----
A seat in a section is taken by an applicant whose section_id is that section and whose
status is 'Enrolling' or 'Enrolled' (SEAT_STATUSES). A student who was returned to
'Eligible for Enrollment' keeps section_id (so everyone can see what was submitted) but no
longer holds a seat. `sections.current_students` is a cached copy of that count and is
recomputed by `sync_current_students` for every section a change touches.

The older screens (student section change, `_assign_section_automatically`) still count every
applicant whose section_id matches, which can only over-count; see the report.

Force to Enrolling
------------------
`force_to_enrolling` is the only way a staff screen moves students to 'Enrolling'. It needs a
year level and a section, checks the year-level rule (`assert_section_allowed`), locks the
section row and the students, re-checks the capacity for the whole batch and either changes
every student or none. Callers commit or roll back.
"""

import json
from datetime import datetime

from sqlalchemy import bindparam, text

from website import db
from website.enrollment_status import ELIGIBLE, check_transition, is_existing_student
from website.sections.year_rules import (SectionRuleError, assert_section_allowed, ordinal, same_year_sections,
                                         year_number)

SEAT_STATUSES = ('Enrolling', 'Enrolled')
STAFF_ROLES = ('admin', 'registrar')


class PlacementError(Exception):
    def __init__(self, *messages):
        self.messages = [m for m in messages if m]
        super().__init__('; '.join(self.messages))


# ---------------------------------------------------------------------------
# pure helpers (unit-tested in tests_unit)
# ---------------------------------------------------------------------------

def capacity_label(name, taken, maximum):
    """'2A — 37/40' (taken / capacity)."""
    return '%s — %d/%d' % (name, int(taken or 0), int(maximum or 0))


def batch_capacity_error(need, taken, maximum):
    """None when `need` more students fit, else 'needs N seats, has M'."""
    left = max(0, int(maximum or 0) - int(taken or 0))
    if need > left:
        return 'The section needs %d seat(s), has %d.' % (need, left)
    return None


def mixed_programs_error(programs):
    """programs: iterable of program titles of the selected students."""
    distinct = sorted({(p or '').strip() or '(no program)' for p in programs})
    if len(distinct) > 1:
        return 'All selected students must belong to the same program. Selected: %s.' % ', '.join(distinct)
    return None


def parse_ids(raw):
    if isinstance(raw, str):
        raw = [x for x in raw.split(',') if x.strip()]
    try:
        ids = sorted({int(x) for x in (raw or [])})
    except (TypeError, ValueError):
        raise PlacementError('Invalid student selection.')
    if not ids or any(i <= 0 for i in ids):
        raise PlacementError('Select at least one student.')
    return ids


# ---------------------------------------------------------------------------
# database helpers (SQLAlchemy session; run inside the caller's transaction)
# ---------------------------------------------------------------------------

def _q(sql, **params):
    stmt = text(sql)
    for k, v in params.items():
        if isinstance(v, (list, tuple, set)):
            stmt = stmt.bindparams(bindparam(k, expanding=True))
    return db.session.execute(stmt, {k: (list(v) if isinstance(v, (tuple, set)) else v) for k, v in params.items()})


def _raw_cursor():
    return db.session.connection().connection.cursor(dictionary=True)


def seat_counts(section_ids, exclude_applicant_ids=(), lock=False):
    """{section_id: seats taken}.

    lock=True makes it a LOCKING read: under REPEATABLE READ a plain SELECT returns the
    transaction's snapshot (taken at its first read, possibly before another request committed
    a seat), while a locking read always sees the latest committed rows. Every capacity check
    that decides a placement uses lock=True, after the section row itself is locked."""
    ids = [int(i) for i in section_ids if i]
    if not ids:
        return {}
    excl = [int(i) for i in exclude_applicant_ids] or [0]
    rows = _q("SELECT section_id, COUNT(*) FROM applicants WHERE section_id IN :ids "
              "AND application_status IN :st AND applicant_id NOT IN :ex GROUP BY section_id"
              + (" LOCK IN SHARE MODE" if lock else ""),
              ids=tuple(ids), st=SEAT_STATUSES, ex=tuple(excl)).fetchall()
    out = {i: 0 for i in ids}
    out.update({int(r[0]): int(r[1]) for r in rows})
    return out


def sync_current_students(section_ids):
    """Recompute the cached sections.current_students of these sections from the seats."""
    ids = sorted({int(i) for i in section_ids if i})
    if not ids:
        return
    _q("UPDATE sections s SET s.current_students = (SELECT COUNT(*) FROM applicants a WHERE a.section_id = s.id "
       "AND a.application_status IN :st) WHERE s.id IN :ids", st=SEAT_STATUSES, ids=tuple(ids))


def lock_sections(section_ids):
    """SELECT ... FOR UPDATE on the sections (id order, so two requests never deadlock)."""
    ids = sorted({int(i) for i in section_ids if i})
    if not ids:
        return {}
    rows = _q("SELECT s.id, s.section_name, s.section_letter, s.year_level, s.program_id, s.is_active, s.max_students, "
              "p.program_code FROM sections s LEFT JOIN programs p ON p.program_id = s.program_id "
              "WHERE s.id IN :ids ORDER BY s.id FOR UPDATE", ids=tuple(ids)).mappings().all()
    return {r['id']: dict(r) for r in rows}


def program_id_for(title):
    row = _q("SELECT program_id FROM programs WHERE TRIM(title) = TRIM(:t)", t=title or '').fetchone()
    return row[0] if row else None


def section_options(program_id, year_level, need=0, exclude_applicant_ids=()):
    """Active sections of the program and year, with seats left: list of dicts
    {id, name, letter, max, taken, left, label, fits}."""
    if not program_id or year_number(year_level) is None:
        return []
    rows = _q("SELECT id, section_name, section_letter, year_level, max_students, is_active FROM sections "
              "WHERE program_id = :p AND is_active = 1 ORDER BY section_letter, section_name", p=program_id).mappings().all()
    rows = same_year_sections([dict(r) for r in rows], year_level)
    taken = seat_counts([r['id'] for r in rows], exclude_applicant_ids)
    out = []
    for r in rows:
        t = taken.get(r['id'], 0)
        mx = int(r['max_students'] or 0)
        out.append({'id': r['id'], 'name': r['section_name'], 'letter': r['section_letter'], 'max': mx, 'taken': t,
                    'left': max(0, mx - t), 'label': capacity_label(r['section_name'], t, mx),
                    'fits': max(0, mx - t) >= int(need or 0)})
    return out


def _active_term():
    from website.models import AcademicTerm
    return AcademicTerm.query.filter_by(is_active=True).first()


def expected_year(app_row, term):
    """The year level the modal pre-selects: the next level after the stored one for a
    continuing student (same rule as the student's own re-enrollment, `_re_enrollment_plan`),
    otherwise the stored level, else 1st Year."""
    stored = app_row.get('enrollment_year_level')
    if term is not None and app_row.get('application_status') == ELIGIBLE:
        from website.auth import _re_enrollment_plan
        _, yr, _ = _re_enrollment_plan(app_row, {'year_name': term.year_name, 'semester': term.semester}, None)
        if year_number(yr):
            return ordinal(year_number(yr))
    return ordinal(year_number(stored)) if year_number(stored) else '1st Year'


def placement_context(applicant_ids):
    """What the Force-to-Enrolling modal needs before the staff member picks anything."""
    ids = parse_ids(applicant_ids)
    rows = _q("SELECT applicant_id, first_name, last_name, program_choice, application_status, enrollment_year_level, "
              "enrollment_semester, academic_year, section_id FROM applicants WHERE applicant_id IN :ids",
              ids=tuple(ids)).mappings().all()
    rows = [dict(r) for r in rows]
    if len(rows) != len(ids):
        raise PlacementError('Some selected students no longer exist. Reload the page.')
    err = mixed_programs_error(r['program_choice'] for r in rows)
    if err:
        raise PlacementError(err)
    term = _active_term()
    if term is None:
        raise PlacementError('There is no active academic term.')
    program = rows[0]['program_choice']
    pid = program_id_for(program)
    if pid is None:
        raise PlacementError('Program "%s" was not found.' % program)
    years = sorted({expected_year(r, term) for r in rows}, key=lambda y: year_number(y) or 0)
    return {'program': program, 'program_id': pid, 'count': len(rows), 'expected_year': years[0],
            'expected_years': years, 'term': '%s %s' % (term.year_name, term.semester),
            'students': ['%s, %s' % (r['last_name'], r['first_name']) for r in rows][:50]}


def force_to_enrolling(actor, applicant_ids, year_level, section_id):
    """Move the students to 'Enrolling' in the chosen year level and section, all or nothing."""
    if (actor.role or '').strip().lower() not in STAFF_ROLES:
        raise PlacementError('Only the registrar or an administrator can move students to Enrolling.')
    ids = parse_ids(applicant_ids)
    yr = year_number(year_level)
    if yr is None or not 1 <= yr <= 5:
        raise PlacementError('Choose the year level first.')
    try:
        section_id = int(section_id)
    except (TypeError, ValueError):
        raise PlacementError('Choose the section first.')
    term = _active_term()
    if term is None:
        raise PlacementError('There is no active academic term.')
    year_label = ordinal(yr)

    # lock the section first, then the students (always in this order)
    sec = lock_sections([section_id]).get(section_id)
    if sec is None:
        raise PlacementError('The selected section does not exist.')
    apps = _q("SELECT a.applicant_id, a.student_user_id, a.first_name, a.last_name, a.program_choice, a.application_status, "
              "a.enrollment_student_type, a.old_student_id, a.original_enrollment_status, a.section_id, "
              "a.enrollment_year_level, a.enrollment_semester, a.academic_year, su.student_type AS account_student_type "
              "FROM applicants a LEFT JOIN student_users su ON su.id = a.student_user_id "
              "WHERE a.applicant_id IN :ids ORDER BY a.applicant_id FOR UPDATE", ids=tuple(ids)).mappings().all()
    apps = [dict(a) for a in apps]
    if len(apps) != len(ids):
        raise PlacementError('Some selected students no longer exist. Reload the page.')
    err = mixed_programs_error(a['program_choice'] for a in apps)
    if err:
        raise PlacementError(err)
    pid = program_id_for(apps[0]['program_choice'])
    if pid is None:
        raise PlacementError('Program "%s" was not found.' % apps[0]['program_choice'])
    cur = _raw_cursor()
    try:
        assert_section_allowed(cur, section_id, year_label, program_id=pid)
    except SectionRuleError as e:
        raise PlacementError(str(e))
    finally:
        cur.close()

    refused = []
    for a in apps:
        why = check_transition(a['application_status'], 'Enrolling', is_existing_student(
            a['enrollment_student_type'], a['account_student_type'], a['old_student_id'], a['original_enrollment_status']))
        if why:
            refused.append('%s, %s: %s' % (a['last_name'], a['first_name'], why))
        elif a['student_user_id'] and _q("SELECT 1 FROM enrollment_checkins WHERE student_user_id = :s AND "
                                         "academic_term_id = :t AND active = 1", s=a['student_user_id'], t=term.id).fetchone():
            refused.append('%s, %s: already checked in for %s %s; undo the check-in first'
                           % (a['last_name'], a['first_name'], term.year_name, term.semester))
    if refused:
        raise PlacementError('Nothing was changed. ' + ' | '.join(refused[:10]))

    # capacity: students already holding a seat in this section do not need another one
    already = [a['applicant_id'] for a in apps
               if a['section_id'] == section_id and a['application_status'] in SEAT_STATUSES]
    taken = seat_counts([section_id], exclude_applicant_ids=already, lock=True).get(section_id, 0) + len(already)
    need = len(apps) - len(already)
    err = batch_capacity_error(need, taken, sec['max_students'])
    if err:
        raise PlacementError('%s %s' % (sec['section_name'], err) + ' Nothing was changed.')

    now = datetime.now()
    touched = {section_id}
    from website.models import EnrollmentAuditLog
    for a in apps:
        if a['section_id']:
            touched.add(a['section_id'])
        _q("UPDATE applicants SET application_status = 'Enrolling', enrollment_year_level = :y, section_id = :sec, "
           "enrollment_semester = :sem, academic_year = :ay, decision_date = NULL, last_updated_at = :now "
           "WHERE applicant_id = :a", y=year_label, sec=section_id, sem=term.semester, ay=term.year_name, now=now,
           a=a['applicant_id'])
        db.session.add(EnrollmentAuditLog(
            action='force_enrolling', student_user_id=a['student_user_id'], applicant_id=a['applicant_id'],
            academic_term_id=term.id, performed_by=actor.name, performed_role=actor.role, performed_at=now,
            details=json.dumps({'from_status': a['application_status'], 'year_level': [a['enrollment_year_level'], year_label],
                                'section_id': [a['section_id'], section_id], 'semester': term.semester,
                                'academic_year': term.year_name, 'batch_size': len(apps)}, default=str)))
    sync_current_students(touched)
    return {'count': len(apps), 'section': sec['section_name'], 'year_level': year_label,
            'program': apps[0]['program_choice'], 'term': '%s %s' % (term.year_name, term.semester)}
