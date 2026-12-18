"""Teacher availability (2026-12, migration 0049): the days and hours a teacher can teach in a term.

* The administrator, a dean or a program chair sets it (page "Teacher Availability", capability schedule.manage).
  Who they may set it for is the same as who they may schedule: an administrator every teacher, a dean the teachers of
  the programs in scope plus the GenEd teachers, a program chair permissions.schedulable_teachers() of the own program.
* Rows are the FREE windows of a day (faculty_availability). A teacher with no row for the term is available at any
  time, as before, so nothing changes until someone enters it.
* It is enforced where a teacher is placed: the section grid's add / edit (routes.py), the grid's busy check
  (/api/check-availability: an unavailable teacher is reported busy) and Automatic Assign (auto_schedule.term_busy adds
  the hours outside the windows as "busy" for that teacher).
* Classes already saved outside new windows are never deleted: the page lists them so they can be moved.
"""

from datetime import datetime, time

from website import db

TABLE = 'faculty_availability'
DAYS = ('Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday')
UNAVAILABLE_LABEL = 'NOT AVAILABLE'          # the "section" of the busy blocks Automatic Assign gets (auto_schedule)
DAY_START, DAY_END = 0, 24 * 60


class AvailabilityError(ValueError):
    pass


def ready():
    from website.schema_guard import table_exists
    return table_exists(TABLE)


def current_term():
    """(school_year, semester number) of the faculty portal's current term, or (None, None)."""
    from website.faculty import term as faculty_term
    cur = faculty_term.current()
    try:
        sem = int(cur.get('current_semester') or 0) or None
    except (TypeError, ValueError):
        sem = None
    return (cur.get('school_year') or None), sem


def _minutes(t):
    return t.hour * 60 + t.minute if t is not None else None


def _rows(school_year, semester, user_ids=None):
    from website.models import FacultyAvailability as FA
    if not (ready() and school_year and semester):
        return []
    q = FA.query.filter(FA.school_year == school_year, FA.semester == int(semester))
    if user_ids is not None:
        q = q.filter(FA.user_id.in_(list(user_ids) or [0]))
    return q.order_by(FA.user_id, FA.day, FA.time_start).all()


def windows(school_year, semester, user_ids=None):
    """{user id: {day: [(start minute, end minute)]}} of the teachers who have availability set for the term."""
    out = {}
    for r in _rows(school_year, semester, user_ids):
        out.setdefault(r.user_id, {}).setdefault(r.day, []).append((_minutes(r.time_start), _minutes(r.time_end)))
    return out


def fits(user_windows, day, start, end):
    """Is [start, end) (minutes) inside one free window of the day? user_windows None = nothing set = always."""
    if user_windows is None:
        return True
    return any(a <= start and end <= b for a, b in user_windows.get(day, ()))


def is_available(user_id, day, time_start, time_end, school_year, semester):
    w = windows(school_year, semester, [user_id]).get(user_id)
    return fits(w, day, _minutes(time_start), _minutes(time_end))


def unavailable_ids(day, time_start, time_end, school_year, semester):
    """Ids of the teachers who have availability set and are NOT free for the whole of this slot."""
    s, e = _minutes(time_start), _minutes(time_end)
    return {uid for uid, w in windows(school_year, semester).items() if not fits(w, day, s, e)}


def describe(user_windows):
    """'Mon 8:00a-12:00p, 1:00p-5:00p; Tue ...' (or 'Any time' when nothing is set)."""
    if not user_windows:
        return 'Any time'
    parts = []
    for day in DAYS:
        spans = user_windows.get(day)
        if spans:
            parts.append('%s %s' % (day[:3], ', '.join('%s-%s' % (_label(a), _label(b)) for a, b in sorted(spans))))
    return '; '.join(parts) if parts else 'Not available on any day'


def _label(minutes):
    h, m = divmod(minutes, 60)
    suffix = 'a' if h < 12 else 'p'
    h12 = h % 12 or 12
    return '%d:%02d%s' % (h12, m, suffix)


def blocked_spans(user_windows):
    """{day: [(start, end)]} of the hours OUTSIDE the windows (what Automatic Assign treats as busy)."""
    out = {}
    for day in DAYS:
        spans = sorted(user_windows.get(day, ()))
        cur, gaps = DAY_START, []
        for a, b in spans:
            if a > cur:
                gaps.append((cur, a))
            cur = max(cur, b)
        if cur < DAY_END:
            gaps.append((cur, DAY_END))
        out[day] = gaps
    return out


def parse(form_rows):
    """[(day, 'HH:MM', 'HH:MM')] from the page -> [(day, time, time)], checked: a known day, start before end, no two
    windows of a day overlapping."""
    out, errors = [], []
    for day, start, end in form_rows:
        day = (day or '').strip().title()
        if not (start or end):
            continue
        if day not in DAYS:
            errors.append('Unknown day "%s".' % day)
            continue
        try:
            a = datetime.strptime((start or '').strip()[:5], '%H:%M').time()
            b = datetime.strptime((end or '').strip()[:5], '%H:%M').time()
        except ValueError:
            errors.append('%s: enter both the start and the end time.' % day)
            continue
        if a >= b:
            errors.append('%s: the end time must be after the start time (%s-%s).' % (day, start, end))
            continue
        out.append((day, a, b))
    for day in DAYS:
        spans = sorted((_minutes(a), _minutes(b)) for d, a, b in out if d == day)
        for (a1, b1), (a2, b2) in zip(spans, spans[1:]):
            if a2 < b1:
                errors.append('%s: two times overlap (%s-%s and %s-%s). Join them into one.'
                              % (day, _label(a1), _label(b1), _label(a2), _label(b2)))
    if errors:
        raise AvailabilityError(' '.join(errors))
    return out


def save(teacher, school_year, semester, rows, actor_name, actor_role):
    """Replace the teacher's availability of the term with `rows` [(day, time, time)] ([] = available any time again).
    Audited. The caller commits."""
    from website.models import FacultyAvailability as FA
    from website.admin_tools.common import audit
    from types import SimpleNamespace
    if not ready():
        raise AvailabilityError('Teacher availability is not set up yet on this server (database migration '
                                '0049_faculty_availability has not been applied).')
    if not (school_year and semester):
        raise AvailabilityError('There is no current school year and semester. Set the academic term first.')
    before = describe(windows(school_year, semester, [teacher.id]).get(teacher.id))
    FA.query.filter_by(user_id=teacher.id, school_year=school_year, semester=int(semester)).delete()
    now = datetime.now()
    for day, a, b in rows:
        db.session.add(FA(user_id=teacher.id, school_year=school_year, semester=int(semester), day=day, time_start=a,
                          time_end=b, updated_by=actor_name, updated_at=now))
    db.session.flush()
    after = describe(windows(school_year, semester, [teacher.id]).get(teacher.id))
    audit('faculty_availability', SimpleNamespace(name=actor_name or '', role=actor_role or ''),
          {'teacher_id': teacher.id, 'teacher': teacher.full_name, 'school_year': school_year, 'semester': semester,
           'before': before, 'after': after})
    return before, after


def outside_classes(teacher_id, school_year, semester):
    """The teacher's saved classes of the term that are outside the availability (they are kept; to be moved)."""
    from website.faculty.scheduling import load_ids_for_semester
    from website.models import TeachingLoad
    w = windows(school_year, semester, [teacher_id]).get(teacher_id)
    if w is None:
        return []
    loads = TeachingLoad.query.filter(TeachingLoad.user_id == teacher_id, TeachingLoad.school_year == school_year,
                                      TeachingLoad.id.in_(load_ids_for_semester(semester) or [0])).all()
    return [l for l in loads if l.day and l.time_start and l.time_end
            and not fits(w, l.day, _minutes(l.time_start), _minutes(l.time_end))]


def manageable_teachers(user):
    """The teachers this administrator / dean / chair may set the availability of."""
    from website.faculty import permissions as P
    from website.models import Program, User
    role = P.role_of(user)
    teachers = (User.query.filter(User.role.in_(P.TEACHING_ROLES), User.status == 'active')
                .order_by(User.full_name).all())
    if role in P.ADMIN_ROLES:
        return teachers
    if role == P.CHAIR:
        return P.schedulable_teachers(user.program_id, user) if user.program_id else [t for t in teachers if P.is_gened(t)]
    if role == P.DEAN:
        scope = P.program_scope(user) or set()
        codes = {p.id: (p.program_code or '').upper() for p in Program.query.all()}
        return [t for t in teachers if P.is_gened(t) or codes.get(t.program_id) in scope]
    return []
