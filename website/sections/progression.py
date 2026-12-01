"""Section progression at re-enrollment (2026-12 enrollment flow, E).

Admin setting ``section_progression_mode`` (system_settings):

* ``locked`` (default, toggle ON  "Keep students in their section letter"): 2A stays the A
  section - 2A -> 2A from the 1st to the 2nd semester, 2A -> 3A into the next school year.
* ``choose`` (toggle OFF "Let students choose their section"): the student picks one of the
  active sections of the target year that still has seats.

| Transition                         | Year | Locked       | Choose                   |
|------------------------------------|------|--------------|--------------------------|
| 1st sem -> 2nd sem (same school yr) | same | 2A -> 2A     | 2A / 2B / 2C             |
| 2nd sem -> next school year 1st sem | +1   | 2A -> 3A     | 3A / 3B / 3C             |

A missing / inactive / full target section in locked mode is NEVER replaced silently by another
one: `problem` is set, the student is told the Registrar will assign the section, and the
Registrar sees the student flagged "Needs section" in the Enrolling list.

Shifters and students without a previous section always choose. 4th year -> next school year,
summer and midyear terms keep the year rule of `_re_enrollment_plan` / `_calculate_next_term`
(see the report); this module only decides the SECTION for the year it is given.

`plan_section` / `plan_for_year` are pure (no database); `get_mode` / `set_mode` and
`sections_with_seats` are the small database helpers.
"""

import json
import re
from datetime import datetime

from website.sections.year_rules import SectionRuleError, ordinal, section_year, year_number

LOCKED, CHOOSE = 'locked', 'choose'
MODES = (LOCKED, CHOOSE)
SETTING_KEY = 'section_progression_mode'
MODE_LABELS = {LOCKED: 'Keep students in their section letter', CHOOSE: 'Let students choose their section'}
NOT_AVAILABLE_MESSAGE = 'Your section is not available yet; the Registrar will assign you.'


# ---------------------------------------------------------------------------
# pure rules
# ---------------------------------------------------------------------------

def sem_code(value):
    """'1' / '2' / '3' (summer or midyear) from '1st Semester', '2', 'Second', 'Summer' ... else None."""
    s = re.sub(r'\s+', ' ', str(value or '')).strip().lower()
    if not s:
        return None
    if 'summer' in s or 'midyear' in s or 'mid-year' in s or s.startswith('3'):
        return '3'
    if s.startswith('2') or 'second' in s:
        return '2'
    if s.startswith('1') or 'first' in s:
        return '1'
    return None


def next_year_number(prev_year, prev_sem, next_sem, max_year=4):
    """Year of the next term: same year 1st -> 2nd semester, +1 from a 2nd semester into a 1st.
    A last-year student stays at the last year (graduating; `_calculate_next_term` keeps it too)."""
    y = year_number(prev_year)
    if y is None:
        return None
    if sem_code(prev_sem) == '2' and sem_code(next_sem) == '1':
        return min(y + 1, max_year) if y < max_year else y
    return y


def _get(s, k, d=None):
    return s.get(k, d) if isinstance(s, dict) else getattr(s, k, d)


def _letter(s):
    letter = (_get(s, 'section_letter') or '').strip().upper()
    if letter:
        return letter
    m = re.match(r'\s*\d\s*([A-Za-z]+)', str(_get(s, 'section_name') or _get(s, 'name') or ''))
    return m.group(1).upper() if m else ''


def _year_of(s):
    try:
        return section_year(_get(s, 'section_name') or _get(s, 'name'), _get(s, 'year_level'))
    except SectionRuleError:
        return None


def seats_left(s):
    return max(0, int(_get(s, 'max_students') or 0) - int(_get(s, 'taken') or 0))


def _option(s):
    return {'id': _get(s, 'id'), 'name': _get(s, 'section_name') or _get(s, 'name'), 'letter': _letter(s),
            'max': int(_get(s, 'max_students') or 0), 'taken': int(_get(s, 'taken') or 0), 'left': seats_left(s)}


def plan_for_year(year, prev_letter, mode, sections, force_choose=False):
    """Section plan for a student going into `year`.

    sections: every section of the student's (target) program, dicts with id, section_name,
    section_letter, year_level, is_active, max_students and taken (seats already taken)."""
    y = year_number(year)
    letter = (prev_letter or '').strip().upper()
    eff = CHOOSE if (force_choose or not letter or mode not in MODES) else mode
    out ={'year': y, 'mode': eff, 'section_id': None, 'options': [], 'problem': None, 'target': None}
    if y is None:
        out['problem'] = "The student's year level is not set."
        return out
    same_year = [s for s in sections if _year_of(s) == y]
    if eff == LOCKED:
        target_name = '%d%s' % (y, letter)
        out['target'] = target_name
        match = [s for s in same_year if _letter(s) == letter]
        active = [s for s in match if _get(s, 'is_active') in (None, True, 1)]
        if not match:
            out['problem'] = 'Target section %s does not exist.' % target_name
        elif not active:
            out['problem'] = 'Target section %s is not active.' % target_name
        elif seats_left(active[0]) <= 0:
            out['problem'] = 'Target section %s is full.' % target_name
        else:
            out['section_id'] = _get(active[0], 'id')
        return out
    opts = [_option(s) for s in same_year if _get(s, 'is_active') in (None, True, 1) and seats_left(s) > 0]
    out['options'] = sorted(opts, key=lambda o: (o['letter'], str(o['name'])))
    if not out['options']:
        out['problem'] = 'No %s section has seats left.' % ordinal(y)
    return out


def plan_section(prev_year, prev_letter, prev_sem, next_sem, mode, sections, shifter=False):
    """The rule of the table above (prev_sem / next_sem: '1' or '2')."""
    year = next_year_number(prev_year, prev_sem, next_sem)
    return plan_for_year(year, prev_letter, mode, sections, force_choose=shifter)


def validate_choice(plan, section_id):
    """None when `section_id` is one of the plan's options (choose mode), else the error."""
    try:
        sid = int(section_id)
    except (TypeError, ValueError):
        return 'Choose your section.'
    if not any(o['id'] == sid for o in plan.get('options') or []):
        return 'That section cannot be chosen (other program or year, inactive, or full). Choose again.'
    return None


# ---------------------------------------------------------------------------
# database helpers (mysql-connector dictionary cursor, as auth.py uses)
# ---------------------------------------------------------------------------

def get_mode(cursor):
    cursor.execute("SELECT setting_value FROM system_settings WHERE setting_key = %s", (SETTING_KEY,))
    row = cursor.fetchone()
    val = (row['setting_value'] if isinstance(row, dict) else row[0]) if row else None
    return val if val in MODES else LOCKED


def set_mode(cursor, mode, actor_name, actor_role):
    if mode not in MODES:
        raise ValueError('Unknown section progression mode.')
    before = get_mode(cursor)
    cursor.execute("INSERT INTO system_settings (setting_key, setting_value) VALUES (%s, %s) "
                   "ON DUPLICATE KEY UPDATE setting_value = VALUES(setting_value)", (SETTING_KEY, mode))
    cursor.execute("INSERT INTO enrollment_audit_log (action, details, performed_by, performed_role, performed_at) "
                   "VALUES ('section_progression_mode', %s, %s, %s, %s)",
                   (json.dumps({'before': before, 'after': mode}), (actor_name or '')[:150], (actor_role or '')[:30],
                    datetime.now()))
    return before


def sections_with_seats(cursor, program_id, exclude_applicant_id=None, lock=False):
    """Every section of the program with `taken` = seats held by Enrolling / Enrolled students.

    lock=True: the section rows are locked (FOR UPDATE) first, then the seats are counted with a
    LOCKING read, which sees the latest committed rows (a plain read would return the snapshot of
    the request's first SELECT and could let two students take the last seat)."""
    cursor.execute("SELECT s.id, s.section_name, s.section_letter, s.year_level, s.is_active, s.max_students "
                   "FROM sections s WHERE s.program_id = %s ORDER BY s.id" + (" FOR UPDATE" if lock else ""), (program_id,))
    rows = [dict(r) for r in cursor.fetchall()]
    if not rows:
        return rows
    ids = [r['id'] for r in rows]
    cursor.execute("SELECT section_id, COUNT(*) AS n FROM applicants WHERE section_id IN (%s) "
                   "AND application_status IN ('Enrolling', 'Enrolled') AND applicant_id <> %%s GROUP BY section_id%s"
                   % (', '.join(['%s'] * len(ids)), " LOCK IN SHARE MODE" if lock else ""), tuple(ids) + (exclude_applicant_id or 0,))
    taken = {}
    for r in cursor.fetchall():
        taken[r['section_id'] if isinstance(r, dict) else r[0]] = int(r['n'] if isinstance(r, dict) else r[1])
    for r in rows:
        r['taken'] = taken.get(r['id'], 0)
    return rows


def previous_section(cursor, section_id):
    if not section_id:
        return None
    cursor.execute("SELECT id, section_name, section_letter, year_level, program_id FROM sections WHERE id = %s", (section_id,))
    return cursor.fetchone()
