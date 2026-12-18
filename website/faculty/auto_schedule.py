"""Automatic Assign for one section's schedule (the "Automatic Assign" button on the section grid).

The administrator chooses, per subject, the teacher, how many lecture and laboratory meetings a week and how long each
one is, the rooms each may use and (optionally) a fixed day. This module picks the day, time and room of every meeting.

It never changes the manual add / edit / delete of the section grid. Results are saved as DRAFTS (is_published=False),
the same as a class added by hand, so nothing reaches a teacher before "Save & Notify Faculty".

Conflict rules are those of the manual form and of scheduling.find_conflicts(): within the school year and semester,
two classes on the same day may not overlap when they share the room, the section or the teacher. They are checked
against every saved class of the term (all programs and sections, drafts included) and against the meetings placed in
the same run, and checked again right before saving.

The algorithm is a backtracking constraint search:

* every meeting gets the list of (day, start, room) slots that are free for its room, teacher and the section;
* the meeting with the fewest slots left is placed first (minimum remaining values);
* its slots are tried best-first by a score (spread a subject over different days, keep the section's day compact and
  balanced, start earlier, prefer the first room in the pool);
* after each placement the other meetings lose the slots that now overlap it (forward checking); when one has none
  left, the search undoes the last choice and tries the next slot (backtracking);
* after a step or time limit it stops and places what it can, explaining why the rest did not fit.
"""

import time as _time
from collections import Counter
from datetime import datetime, time

from website import db
from website.curriculum.service import normalize_code

DAYS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday"]
LECTURE, LAB = 'lec', 'lab'
KIND_LABEL = {LECTURE: 'Lecture', LAB: 'Laboratory'}

STEP_LIMIT = 200000
TIME_LIMIT = 4.0


# ---------------------------------------------------------------------------
# times
# ---------------------------------------------------------------------------

def to_minutes(value):
    """'07:30' / time(7, 30) -> 450. None when unreadable."""
    if value is None or value == '':
        return None
    if isinstance(value, time):
        return value.hour * 60 + value.minute
    try:
        hh, mm = str(value).strip().split(':')[:2]
        hh, mm = int(hh), int(mm)
    except (ValueError, TypeError):
        return None
    if not (0 <= hh <= 23 and 0 <= mm <= 59):
        return None
    return hh * 60 + mm


def to_time(minutes):
    return time(minutes // 60, minutes % 60)


def hhmm(minutes):
    return '%02d:%02d' % (minutes // 60, minutes % 60)


def label_time(minutes):
    return datetime.combine(datetime.today(), to_time(minutes)).strftime('%I:%M %p').lstrip('0')


# ---------------------------------------------------------------------------
# the search (no database)
# ---------------------------------------------------------------------------

class Meeting(object):
    """One class meeting to place: e.g. the 2nd lecture of CC 104 in BSCS 1A.

    `section` is the schedule label ('' when one section is scheduled alone, as in the unit tests)."""
    __slots__ = ('key', 'code', 'kind', 'minutes', 'teacher_id', 'rooms', 'fixed_day', 'section')

    def __init__(self, key, code, kind, minutes, teacher_id, rooms, fixed_day=None, section=''):
        self.key, self.code, self.kind, self.minutes = key, code, kind, int(minutes)
        self.teacher_id, self.rooms, self.fixed_day = teacher_id, list(rooms), fixed_day or None
        self.section = (section or '').strip().upper()

    def copy(self, key, section, teacher_id):
        return Meeting(key, self.code, self.kind, self.minutes, teacher_id, self.rooms, self.fixed_day, section)


class Busy(object):
    """A saved class: what it occupies. `section` is its schedule label; True / False are kept for the single-section
    callers: True = the section being scheduled (label ''), False = another section."""
    __slots__ = ('day', 'start', 'end', 'room', 'teacher_id', 'section')

    def __init__(self, day, start, end, room, teacher_id, section):
        self.day, self.start, self.end = day, start, end
        self.room, self.teacher_id = (room or '').strip().upper(), teacher_id
        if section is True:
            section = ''
        elif section is False or section is None:
            section = None
        else:
            section = section.strip().upper()
        self.section = section


def _overlaps(a_start, a_end, b_start, b_end):
    return a_start < b_end and b_start < a_end


def _domain(meeting, busy_by_day, settings):
    """Free (day, start, end, room) slots of a meeting, and why the others are not free."""
    days = [meeting.fixed_day] if meeting.fixed_day else settings['days']
    lunch = settings.get('lunch')
    step = settings.get('step') or 30
    values, blocked = [], Counter()
    rooms = [(r, r.strip().upper()) for r in meeting.rooms]
    for day in days:
        busy = busy_by_day.get(day, ())
        start = settings['start']
        while start + meeting.minutes <= settings['end']:
            end = start + meeting.minutes
            if lunch and _overlaps(start, end, lunch[0], lunch[1]):
                blocked['lunch'] += 1
            else:
                here = [b for b in busy if _overlaps(start, end, b.start, b.end)]
                if any(b.section == meeting.section for b in here):
                    blocked['section'] += 1
                elif meeting.teacher_id and any(b.teacher_id == meeting.teacher_id for b in here):
                    blocked['teacher'] += 1
                else:
                    taken = {b.room for b in here}
                    free = [(day, start, end, room) for room, key in rooms if key not in taken]
                    if free:
                        values.extend(free)
                    else:
                        blocked['room'] += 1
            start += step
    return values, blocked


def _why(meeting, blocked, settings):
    hours = meeting.minutes / 60.0
    long_ = ('%g-hour' % hours)
    if not meeting.rooms:
        return 'No room was chosen for it.'
    if not sum(blocked.values()) or meeting.minutes > settings['end'] - settings['start']:
        return ('A %s meeting does not fit between %s and %s.'
                % (long_, label_time(settings['start']), label_time(settings['end'])))
    parts = []
    names = {'section': 'the section already has a class', 'teacher': 'the teacher is busy',
             'room': 'every chosen room is taken', 'lunch': 'it would cross the lunch break'}
    for key in ('section', 'teacher', 'room', 'lunch'):
        if blocked[key]:
            parts.append('%s (%d)' % (names[key], blocked[key]))
    where = meeting.fixed_day or ', '.join(settings['days'])
    return 'No free time on %s: %s.' % (where, '; '.join(parts))


def solve(meetings, busy, settings, step_limit=STEP_LIMIT, time_limit=TIME_LIMIT):
    """Place every meeting without a conflict. The meetings may belong to several sections.

    meetings  [Meeting]
    busy      [Busy]: every saved class of the term
    settings  {'days': [...], 'start': min, 'end': min, 'lunch': (min, min) | None, 'step': min,
               'max_minutes': per day for each section | None}

    Returns {'placed': {key: (day, start, end, room)}, 'unplaced': {key: reason}, 'complete': bool, 'steps': n}.
    """
    busy_by_day = {}
    for b in busy:
        busy_by_day.setdefault(b.day, []).append(b)

    by_key = {m.key: m for m in meetings}
    domains, reasons = {}, {}
    for m in meetings:
        values, blocked = _domain(m, busy_by_day, settings)
        domains[m.key] = values
        if not values:
            reasons[m.key] = _why(m, blocked, settings)

    # each section's classes per day: the saved ones + the ones placed in this run
    sections = {m.section for m in meetings}
    section_day = {}
    for b in busy:
        if b.section in sections:
            section_day.setdefault((b.section, b.day), []).append((b.start, b.end))
    max_minutes = settings.get('max_minutes')
    day_minutes = Counter({k: sum(e - s for s, e in iv) for k, iv in section_day.items()})
    subject_days = {}
    order = {d: i for i, d in enumerate(DAYS)}

    def score(m, v):
        day, start, end, room = v
        s = 0.0
        if subject_days.get((m.section, m.code), Counter())[day]:
            s += 1000                                    # spread a subject over different days
        s += day_minutes[(m.section, day)] / 60.0 * 6    # balance the days
        intervals = section_day.get((m.section, day)) or []
        if intervals:
            gap = min(max(0, start - e, s_ - end) for s_, e in intervals)
            s += gap / 30.0 * 3                          # no long waits between classes
        s += (start - settings['start']) / 60.0          # earlier first
        s += m.rooms.index(room) * 0.5 if room in m.rooms else 0
        s += order.get(day, 9) * 0.01
        return s

    def fits(m, v):
        return not max_minutes or day_minutes[(m.section, v[0])] + m.minutes <= max_minutes

    started, steps = _time.time(), [0]
    placed = {}

    class Stop(Exception):
        pass

    def place(m, v):
        placed[m.key] = v
        section_day.setdefault((m.section, v[0]), []).append((v[1], v[2]))
        day_minutes[(m.section, v[0])] += m.minutes
        subject_days.setdefault((m.section, m.code), Counter())[v[0]] += 1

    def unplace(m, v):
        del placed[m.key]
        section_day[(m.section, v[0])].remove((v[1], v[2]))
        day_minutes[(m.section, v[0])] -= m.minutes
        subject_days[(m.section, m.code)][v[0]] -= 1

    def still_free(m, v, n, x):
        """Can open meeting `n` still use slot `x` once `m` sits in slot `v`?"""
        if x[0] != v[0]:
            return True
        if _overlaps(v[1], v[2], x[1], x[2]) and (
                n.section == m.section or (n.teacher_id and n.teacher_id == m.teacher_id) or
                x[3].strip().upper() == v[3].strip().upper()):
            return False
        return n.section != m.section or fits(n, x)

    def prune(m, open_keys, v, live):
        """Forward checking: the slots of the open meetings that are still possible after `v` is placed."""
        out = {}
        for k in open_keys:
            n = by_key[k]
            kept = [x for x in live[k] if still_free(m, v, n, x)]
            if not kept:
                return None
            out[k] = kept
        return out

    def pick(open_keys, live):
        return min(open_keys, key=lambda k: (len(live[k]), -by_key[k].minutes, k))

    def search(open_keys, live):
        if not open_keys:
            return True
        steps[0] += 1
        if steps[0] > step_limit or _time.time() - started > time_limit:
            raise Stop()
        k = pick(open_keys, live)
        m = by_key[k]
        rest = [x for x in open_keys if x != k]
        for v in sorted((v for v in live[k] if fits(m, v)), key=lambda v: (score(m, v), v)):
            place(m, v)
            narrowed = prune(m, rest, v, live)
            if narrowed is not None and search(rest, narrowed):
                return True
            unplace(m, v)
        return False

    open_keys = [m.key for m in meetings if domains[m.key]]
    complete = False
    try:
        complete = search(open_keys, {k: domains[k] for k in open_keys}) and not reasons
    except Stop:
        complete = False
    except RecursionError:                               # never with a year level's subjects; be safe anyway
        complete = False

    if len(placed) != len(open_keys):
        # The full search failed or ran out of time: place what fits, hardest first, without going back.
        for m in meetings:
            if m.key in placed:
                unplace(m, placed[m.key])
        live = {k: list(domains[k]) for k in open_keys}
        remaining = list(open_keys)
        while remaining:
            k = pick(remaining, live)
            m = by_key[k]
            remaining.remove(k)
            options = sorted((v for v in live[k] if fits(m, v)), key=lambda v: (score(m, v), v))
            if not options:
                reasons[k] = ('Its free times are all used by the other subjects placed in this run. '
                              'Allow more class days or hours, or choose more rooms.')
                continue
            place(m, options[0])
            for other in remaining:
                n = by_key[other]
                live[other] = [x for x in live[other] if still_free(m, options[0], n, x)]
        complete = False

    return {'placed': dict(placed), 'unplaced': reasons, 'complete': complete and not reasons, 'steps': steps[0]}


def plan_conflicts(placements, busy):
    """Hard-rule check of finished placements: [(key, other, what)] for every overlap (empty = safe).

    placements  [(key, day, start, end, room, teacher_id[, section label])]
    busy        [Busy] (saved classes of the term)
    """
    rows = [tuple(p) + ('',) * (7 - len(p)) for p in placements]
    found = []
    for i, (key, day, start, end, room, teacher, section) in enumerate(rows):
        room_key = (room or '').strip().upper()
        section = (section or '').strip().upper()
        for b in busy:
            if b.day != day or not _overlaps(start, end, b.start, b.end):
                continue
            if b.section == section:
                found.append((key, b, 'section'))
            elif teacher and b.teacher_id == teacher:
                found.append((key, b, 'teacher'))
            elif room_key and b.room == room_key:
                found.append((key, b, 'room'))
        for other in rows[i + 1:]:
            if other[1] != day or not _overlaps(start, end, other[2], other[3]):
                continue
            if (other[6] or '').strip().upper() == section:
                found.append((key, other[0], 'section'))
            elif teacher and other[5] == teacher:
                found.append((key, other[0], 'teacher'))
            elif room_key and (other[4] or '').strip().upper() == room_key:
                found.append((key, other[0], 'room'))
    return found


# ---------------------------------------------------------------------------
# picking the teacher (phase 3)
# ---------------------------------------------------------------------------

AUTO = 'auto'


def pick_teachers(requests, history, loads, cap, exclude=None):
    """Choose a teacher for every (section, subject) the system should staff. No database.

    requests  [(section, code, minutes)]: minutes = the subject's weekly hours in that section
    history   {code: Counter({teacher id: times taught})}: only teachers who taught the subject before may be picked
    loads     Counter({teacher id: minutes}) already taught this term (updated as teachers are picked)
    cap       most minutes a week for a picked teacher (None = no cap)
    exclude   {(section, code): {teacher ids}} not to use again (they could not be fitted in an earlier try)

    The same teacher is kept for a subject across sections when they still have room; otherwise the one with the
    lightest week. Returns ({(section, code): teacher id}, {(section, code): reason}).
    """
    exclude = exclude or {}
    loads = Counter(loads)
    chosen, missing, by_code = {}, {}, {}
    order = sorted(requests, key=lambda r: (len(history.get(r[1]) or ()), r[1], r[0]))
    for section, code, minutes in order:
        taught = history.get(code) or Counter()
        pool = [t for t in taught if t not in exclude.get((section, code), ())]
        if not taught:
            missing[(section, code)] = 'No teacher has taught it before, so the system cannot pick one. Choose the teacher.'
            continue
        fitting = [t for t in pool if cap is None or loads[t] + minutes <= cap]
        if not fitting:
            missing[(section, code)] = ('Every teacher who taught it before is full (%d h a week) or busy at the free times. '
                                        'Choose the teacher, or raise the weekly limit.' % ((cap or 0) // 60))
            continue
        same = by_code.get(code, Counter())
        best = min(fitting, key=lambda t: (-same[t], loads[t], -taught[t], t))
        chosen[(section, code)] = best
        loads[best] += minutes
        by_code.setdefault(code, Counter())[best] += 1
    return chosen, missing


def schedule(sections, busy, settings, history=None, rounds=4, **limits):
    """Schedule several sections in one run, picking teachers where asked. No database.

    sections  [(label, [(subject row, [Meeting])])]: the meetings of the wizard's subject table (teacher_id None =
              the system picks), placed once for every section
    history   {code: Counter({teacher id: classes})} for the picked teachers (see teacher_history)

    A picked teacher whose subject could not be fully placed is swapped for the next one and the run is tried again
    (at most `rounds` times); the run with the most placed meetings is kept.
    Returns solve()'s result plus 'meetings' [Meeting] (teachers filled in) and 'picked' {(LABEL, code): teacher id}.
    """
    history = history or {}
    base, requests = [], []
    for i, (label, subjects) in enumerate(sections):
        for subject, templates in subjects:
            for m in templates:
                base.append(m.copy(section_key(i, label, m.key), label, m.teacher_id))
            if any(m.teacher_id is None for m in templates):
                requests.append((label.strip().upper(), subject['key'], sum(m.minutes for m in templates)))
    exclude, best = {}, None
    for _ in range(max(1, rounds)):
        chosen, missing = pick_teachers(requests, history, term_minutes(busy), settings.get('teacher_cap'), exclude)
        meetings, waiting = [], {}
        for m in base:
            n = m.copy(m.key, m.section, m.teacher_id)
            pair = (label_of(m), m.code)
            if m.teacher_id is None:
                if pair in missing:
                    waiting[n.key] = missing[pair]
                    meetings.append(n)
                    continue
                n.teacher_id = chosen[pair]
            meetings.append(n)
        result = solve([m for m in meetings if m.key not in waiting], busy, settings, **limits)
        result['unplaced'].update(waiting)
        result['complete'] = result['complete'] and not waiting
        result['meetings'], result['picked'] = meetings, chosen
        if best is None or len(result['placed']) > len(best['placed']):
            best = result
        retry = False
        for m in meetings:
            pair = (label_of(m), m.code)
            if m.key in result['unplaced'] and m.key not in waiting and pair in chosen:
                exclude.setdefault(pair, set()).add(chosen[pair])
                retry = True
        if not retry:
            break
    return best


def section_key(index, label, key):
    """A meeting's key in a run: the first section (the page's) keeps the plain key, the others get "<label>|"."""
    return key if index == 0 else '%s|%s' % (label, key)


def label_of(meeting):
    """The (upper-case) section label of a meeting."""
    return meeting.section


def teacher_history(codes, teacher_ids):
    """{code: Counter({teacher id: classes})} of every saved class of these subjects, any term."""
    from website.models import TeachingLoad
    codes, allowed = set(codes), set(teacher_ids)
    out = {}
    if not codes:
        return out
    key = db.func.upper(db.func.replace(TeachingLoad.course_code, ' ', ''))
    for code, user_id, n in (db.session.query(key, TeachingLoad.user_id, db.func.count())
                             .filter(key.in_(list(codes))).group_by(key, TeachingLoad.user_id)):
        code = normalize_code(code)
        if user_id in allowed and code in codes:
            out.setdefault(code, Counter())[user_id] += n
    return out


def term_minutes(busy):
    """Counter({teacher id: minutes}) of the saved classes of the term."""
    from website.faculty.availability import UNAVAILABLE_LABEL
    out = Counter()
    for b in busy:
        if b.teacher_id and b.section != UNAVAILABLE_LABEL:      # hours outside the availability are not classes
            out[b.teacher_id] += b.end - b.start
    return out


# ---------------------------------------------------------------------------
# reading the request
# ---------------------------------------------------------------------------

class Invalid(ValueError):
    pass


def _hours_to_minutes(value, what):
    if value in (None, ''):
        return 0
    try:
        hours = float(value)
    except (TypeError, ValueError):
        raise Invalid('%s: enter the hours as a number, e.g. 1.5.' % what)
    minutes = int(round(hours * 60))
    if minutes == 0:
        return 0
    if minutes < 30 or minutes > 8 * 60 or minutes % 15:
        raise Invalid('%s: a meeting must last between 0.5 and 8 hours, in quarter hours.' % what)
    return minutes


def _count(value, what):
    if value in (None, ''):
        return 0
    try:
        n = int(value)
    except (TypeError, ValueError):
        raise Invalid('%s: enter a whole number of meetings.' % what)
    if n < 0 or n > 6:
        raise Invalid('%s: 0 to 6 meetings a week.' % what)
    return n


def read_settings(data):
    days = [d for d in DAYS if d in (data.get('days') or [])]
    if not days:
        raise Invalid('Choose at least one class day.')
    start, end = to_minutes(data.get('start')), to_minutes(data.get('end'))
    if start is None or end is None or start >= end:
        raise Invalid('Set the school hours: the end must be after the start.')
    lunch = None
    ls, le = to_minutes(data.get('lunch_start')), to_minutes(data.get('lunch_end'))
    if ls is not None or le is not None:
        if ls is None or le is None or ls >= le:
            raise Invalid('Set both ends of the lunch break, or leave both empty.')
        lunch = (ls, le)
    max_minutes = None
    if data.get('max_hours') not in (None, ''):
        try:
            max_minutes = int(round(float(data['max_hours']) * 60))
        except (TypeError, ValueError):
            raise Invalid('Most hours a day: enter a number.')
        if max_minutes <= 0:
            max_minutes = None
    teacher_cap = None
    if data.get('teacher_max_hours') not in (None, ''):
        try:
            teacher_cap = int(round(float(data['teacher_max_hours']) * 60))
        except (TypeError, ValueError):
            raise Invalid('Most hours a week per teacher: enter a number.')
        if teacher_cap <= 0:
            teacher_cap = None
    return {'days': days, 'start': start, 'end': end, 'lunch': lunch, 'step': 30, 'max_minutes': max_minutes,
            'teacher_cap': teacher_cap}


def read_subjects(data, offered, teacher_ids, room_names):
    """[(subject row, [Meeting])] from the wizard's subject table.

    offered      {code_key: {'subject_code', 'description', ...}} (curriculum subjects of the term, not yet scheduled)
    teacher_ids  ids of the teachers that may be chosen
    room_names   rooms that exist
    """
    rooms_ok = {r.strip().upper(): r for r in room_names}
    out = []
    for row in data.get('subjects') or []:
        if not row.get('include'):
            continue
        key = normalize_code(row.get('code'))
        subject = offered.get(key)
        if subject is None:
            raise Invalid('%s is not an unscheduled subject of this curriculum and term.' % (row.get('code') or 'A subject'))
        name = subject['subject_code']
        if row.get('teacher_id') == AUTO:
            teacher = None                               # the system picks one per section (pick_teachers)
        else:
            try:
                teacher = int(row.get('teacher_id'))
            except (TypeError, ValueError):
                raise Invalid('%s: choose the teacher, or "Let the system pick".' % name)
            if teacher not in teacher_ids:
                raise Invalid('%s: choose a teacher from the list.' % name)
        fixed = row.get('fixed_day') or None
        if fixed is not None and fixed not in DAYS:
            raise Invalid('%s: the fixed day is not a school day.' % name)
        meetings = []
        for kind in (LECTURE, LAB):
            what = '%s %s' % (name, KIND_LABEL[kind].lower())
            count = _count(row.get('%s_meetings' % kind), what)
            minutes = _hours_to_minutes(row.get('%s_hours' % kind), what)
            if not count:
                continue
            if not minutes:
                raise Invalid('%s: set the hours of each meeting.' % what)
            rooms = []
            for r in row.get('%s_rooms' % kind) or []:
                real = rooms_ok.get((r or '').strip().upper())
                if real is None:
                    raise Invalid('%s: the room "%s" does not exist.' % (what, r))
                if real not in rooms:
                    rooms.append(real)
            if not rooms:
                raise Invalid('%s: choose at least one room.' % what)
            for i in range(count):
                meetings.append(Meeting('%s-%s-%d' % (key, kind, i + 1), key, kind, minutes, teacher, rooms, fixed))
        if not meetings:
            raise Invalid('%s: set at least one lecture or laboratory meeting.' % name)
        out.append((dict(subject, key=key, teacher_id=teacher, fixed_day=fixed), meetings))
    if not out:
        raise Invalid('Tick at least one subject to schedule.')
    return out


# ---------------------------------------------------------------------------
# the database side
# ---------------------------------------------------------------------------

def term_busy(school_year, semester, section_label=None):
    """Every saved class of the term, drafts included (same scope as the manual conflict checks), with its section label."""
    from website.faculty.scheduling import load_ids_for_semester
    from website.models import TeachingLoad
    if not school_year:
        return []
    ids = load_ids_for_semester(semester)
    out = []
    for load in TeachingLoad.query.filter(TeachingLoad.school_year == school_year,
                                          TeachingLoad.id.in_(ids or [0])).all():
        if not (load.day and load.time_start and load.time_end):
            continue
        out.append(Busy(load.day, to_minutes(load.time_start), to_minutes(load.time_end), load.room, load.user_id,
                        load.section or ''))
    # 2026-12: the hours outside a teacher's availability are busy for that teacher (website/faculty/availability.py)
    from website.faculty import availability as AV
    for uid, user_windows in AV.windows(school_year, semester).items():
        for day, spans in AV.blocked_spans(user_windows).items():
            out += [Busy(day, a, b, '', uid, AV.UNAVAILABLE_LABEL) for a, b in spans]
    return out


def fixed_days(program_id):
    """{code_key: day} remembered for a program."""
    from website.models import AutoScheduleFixedDay
    try:
        return {r.code_key: r.day for r in AutoScheduleFixedDay.query.filter_by(program_id=program_id).all()}
    except Exception:                                    # table not created yet (migration pending)
        db.session.rollback()
        return {}


def remember_fixed_days(program_id, rows, actor_name):
    """Store the fixed day of every subject of the wizard for the program (an empty day removes the rule)."""
    from sqlalchemy import inspect
    from website.models import AutoScheduleFixedDay
    if not inspect(db.engine).has_table(AutoScheduleFixedDay.__tablename__):
        return False                                     # table not created yet: the classes are still saved
    for key, day in rows:
        rule = db.session.get(AutoScheduleFixedDay, (program_id, key))
        if day:
            if rule is None:
                rule = AutoScheduleFixedDay(program_id=program_id, code_key=key)
                db.session.add(rule)
            rule.day, rule.updated_by, rule.updated_at = day, actor_name, datetime.now()
        elif rule is not None:
            db.session.delete(rule)
    return True


def suggested_teachers(codes, term_loads, teachers):
    """{code_key: teacher id} - who teaches the subject in another section this term, else whose
    "subjects taught" names it."""
    allowed = {t.id for t in teachers}
    counts = {}
    for load in term_loads:
        key = normalize_code(load.course_code)
        if key in codes and load.user_id in allowed:
            counts.setdefault(key, Counter())[load.user_id] += 1
    out = {k: c.most_common(1)[0][0] for k, c in counts.items()}
    for key in codes:
        if key in out:
            continue
        for t in teachers:
            taught = normalize_code(t.subjects_taught or '')
            if key and taught and key in taught:
                out[key] = t.id
                break
    return out


def guess_room_pools(room_names):
    """(lecture rooms, laboratory rooms) by name: names with "lab" are laboratories."""
    labs = [r for r in room_names if 'LAB' in r.upper()]
    lectures = [r for r in room_names if r not in labs]
    return (lectures or list(room_names)), (labs or list(room_names))


# ---------------------------------------------------------------------------
# saved runs: settings to run again, and "Undo last Automatic Assign"
# ---------------------------------------------------------------------------

SETTING_KEYS = ('curriculum_id', 'days', 'start', 'end', 'lunch_start', 'lunch_end', 'max_hours', 'remember_fixed_days',
                'lecture_rooms', 'lab_rooms', 'teacher_max_hours', 'sections')
SUBJECT_KEYS = ('code', 'include', 'teacher_id', 'fixed_day', 'lec_meetings', 'lec_hours', 'lab_meetings', 'lab_hours',
                'lec_rooms', 'lab_rooms', 'custom_rooms')


def settings_json(data):
    """The wizard's settings worth keeping (no placements), as JSON."""
    import json
    keep = {k: data.get(k) for k in SETTING_KEYS if k in data}
    keep['subjects'] = [{k: row.get(k) for k in SUBJECT_KEYS if k in row}
                        for row in (data.get('subjects') or []) if isinstance(row, dict)][:60]
    return json.dumps(keep)


def runs_ready():
    from sqlalchemy import inspect
    return inspect(db.engine).has_table('auto_schedule_run_loads')


def record_run(program_id, label, school_year, semester, data, load_ids, actor_name):
    """Remember a saved run and the classes it created. Returns the run, or None before the migration."""
    from website.models import AutoScheduleRun, AutoScheduleRunLoad
    if not runs_ready():
        return None
    run = AutoScheduleRun(program_id=program_id, section=label, school_year=school_year, semester=semester,
                          settings=settings_json(data), created_by=actor_name, created_at=datetime.now())
    db.session.add(run)
    db.session.flush()
    for load_id in load_ids:
        db.session.add(AutoScheduleRunLoad(run_id=run.id, teaching_load_id=load_id))
    return run


def last_run(label, school_year, semester):
    """The newest saved run of a section in a term (undone or not), or None."""
    from website.models import AutoScheduleRun
    if not school_year or not runs_ready():
        return None
    return (AutoScheduleRun.query.filter_by(section=label, school_year=school_year, semester=semester)
            .order_by(AutoScheduleRun.id.desc()).first())


def run_classes(run):
    """(drafts, published) classes of a run that still exist."""
    from website.models import AutoScheduleRunLoad, TeachingLoad
    loads = (TeachingLoad.query.join(AutoScheduleRunLoad, AutoScheduleRunLoad.teaching_load_id == TeachingLoad.id)
             .filter(AutoScheduleRunLoad.run_id == run.id).all())
    return [l for l in loads if not l.is_published], [l for l in loads if l.is_published]


def run_summary(run):
    """What the wizard shows about the last run."""
    import json
    if run is None:
        return None, None
    drafts, published = run_classes(run)
    try:
        settings = json.loads(run.settings)
    except ValueError:
        settings = None
    return settings, {'id': run.id, 'by': run.created_by or '', 'at': run.created_at.strftime('%b %d, %Y %I:%M %p'),
                      'undone': run.undone_at is not None,
                      'undone_at': run.undone_at.strftime('%b %d, %Y %I:%M %p') if run.undone_at else None,
                      'drafts': len(drafts), 'published': len(published)}


def undo(run, actor_name):
    """Delete the run's classes that are still drafts. Published ones (teachers were notified) are kept.
    Returns (removed, kept). The caller commits."""
    from website.models import AutoScheduleRunLoad, TeachingLoadTerm
    drafts, published = run_classes(run)
    for load in drafts:
        # as the manual delete: the term row first (older databases may lack the ON DELETE CASCADE)
        TeachingLoadTerm.query.filter_by(teaching_load_id=load.id).delete()
        AutoScheduleRunLoad.query.filter_by(teaching_load_id=load.id).delete()
        db.session.delete(load)
    run.undone_at, run.undone_by = datetime.now(), actor_name
    return len(drafts), len(published)
