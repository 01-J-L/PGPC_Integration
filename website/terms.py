"""2026-12-H (CR-7): the ONE service that changes the academic term.

Used by Enrollment -> Academic Term, Faculty -> System Settings and scripts/advance_term.py, so a
change always does the same things in one transaction:

1. lock every term row and decide from the state NOW (a stale tab or a second admin is refused);
2. move the Enrolled students to 'Eligible for Enrollment' (exactly what the enrollment screen did);
3. activate the term (`academic_terms.is_active`);
4. write the faculty copy: `school_year`, `current_semester`, the term and school-year dates,
   `school_year_history` and `grading_settings`;
5. audit who or what changed it.

Functions take a mysql-connector dictionary cursor; the caller commits or rolls back.

Closing a term ("revert") works as before: no term is active for enrollment and waiting students go
back to Enrolled. The faculty side keeps the last term, because classes and grading go on while
enrollment is closed.

Automatic change: `h7_automatic_term` = '1' and `advance()` called by a timer. A term is opened by
date at most once (`academic_term_dates.auto_opened_at`), never backwards, also after downtime or
with several servers.
"""

import json
import re
from datetime import date, datetime, timedelta

SEMESTER_LABELS = {1: '1st Semester', 2: '2nd Semester', 3: 'Summer'}
AUTO_KEY = 'h7_automatic_term'
NOTICE_DAYS = 7
MIGRATION = '0034_academic_term_dates'


class TermError(Exception):
    pass


# ---------------------------------------------------------------------------
# pure rules
# ---------------------------------------------------------------------------

def semester_number(value):
    s = str(value or '').strip().lower()
    if 'summer' in s or 'midyear' in s or s.startswith('3'):
        return 3
    if s.startswith('2') or 'second' in s:
        return 2
    if s.startswith('1') or 'first' in s:
        return 1
    return None


def order_key(year_name, semester):
    """Chronological key of a term, or None when the year or the semester cannot be read."""
    m = re.match(r'\s*(\d{4})', str(year_name or ''))
    sem = semester_number(semester)
    return (int(m.group(1)), sem) if m and sem else None


def term_label(t):
    return '%s, %s' % (t['semester'], t['year_name'])


def toggle_refusal(action, term_id, active_by_id):
    """2026-12-G (BUG-G01). Why an open/close request must NOT run, or None.
    active_by_id: {term_id: is_active} read under a row lock in the same transaction."""
    if term_id not in active_by_id:
        return 'That academic term no longer exists. Reload the page.'
    if action not in ('open', 'close'):
        return 'Unknown action. Nothing was changed.'
    if action == 'open' and active_by_id[term_id]:
        return 'That term is already the active term, so nothing was changed (the page was out of date).'
    if action == 'close' and not active_by_id[term_id]:
        return ('That term is not the active term any more, so nothing was changed. Reload the page: closing it now '
                'would revert the students of the term that is open.')
    return None


def schedule_problems(terms, current_key):
    """Why the automatic change cannot be trusted with these dates ([] = fine).

    terms: dicts with year_name, semester, start_date, end_date. Only the current term and the ones
    after it matter. The next term needs a start date; dates must be in term order without overlap."""
    if current_key is None:
        return ['There is no current academic term.']
    rows = sorted(((order_key(t['year_name'], t['semester']), t) for t in terms
                   if order_key(t['year_name'], t['semester'])), key=lambda x: x[0])
    rows = [(k, t) for k, t in rows if k >= current_key]
    out = []
    dated = [(k, t) for k, t in rows if t.get('start_date')]
    if not any(k > current_key for k, _ in dated):
        out.append('There is no next term with a start date. Add the next term and its dates first.')
    for _, t in dated:
        if not t.get('end_date'):
            out.append('%s has no end date.' % term_label(t))
        elif t['end_date'] <= t['start_date']:
            out.append('%s ends on or before its start date.' % term_label(t))
    for (_, a), (_, b) in zip(dated, dated[1:]):
        if b['start_date'] <= a['start_date']:
            out.append('%s starts before %s: the dates are in the wrong order.' % (term_label(b), term_label(a)))
        elif a.get('end_date') and b['start_date'] <= a['end_date']:
            out.append('%s starts before %s has ended: the dates overlap.' % (term_label(b), term_label(a)))
    undated = [t for k, t in rows if k > current_key and not t.get('start_date')
               and any(k2 > k for k2, _ in dated)]
    out += ['%s has no dates but a later term has.' % term_label(t) for t in undated]
    return out


def next_scheduled(terms, current_key):
    """The next term the automatic change will open (the first later one with a start date), or None."""
    later = [(order_key(t['year_name'], t['semester']), t) for t in terms
             if t.get('start_date') and not t.get('auto_opened_at')]
    later = sorted([(k, t) for k, t in later if k and current_key and k > current_key], key=lambda x: x[0])
    return later[0][1] if later else None


def due_terms(terms, current_key, today):
    """Later terms whose start date has come and that the timer has never handled, oldest first."""
    out = [(order_key(t['year_name'], t['semester']), t) for t in terms
           if t.get('start_date') and t['start_date'] <= today and not t.get('auto_opened_at')]
    return [t for k, t in sorted([x for x in out if x[0] and current_key and x[0] > current_key], key=lambda x: x[0])]


# ---------------------------------------------------------------------------
# reading
# ---------------------------------------------------------------------------

def _scalar(cur, sql, params=()):
    cur.execute(sql, params)
    row = cur.fetchone()
    return next(iter(row.values())) if row else None


def dates_ready(cur):
    return _scalar(cur, "SELECT COUNT(*) AS n FROM information_schema.TABLES WHERE TABLE_SCHEMA = DATABASE() "
                        "AND TABLE_NAME = 'academic_term_dates'") in (1, '1')


def all_terms(cur):
    """Every term with its dates, in chronological order."""
    if dates_ready(cur):
        cur.execute("SELECT t.id, t.year_name, t.semester, t.is_active, t.max_units, d.start_date, d.end_date, d.auto_opened_at, "
                    "d.updated_by, d.updated_at FROM academic_terms t LEFT JOIN academic_term_dates d ON d.academic_term_id = t.id")
    else:
        cur.execute("SELECT id, year_name, semester, is_active, max_units, NULL AS start_date, NULL AS end_date, "
                    "NULL AS auto_opened_at, NULL AS updated_by, NULL AS updated_at FROM academic_terms")
    rows = cur.fetchall()
    return sorted(rows, key=lambda t: (order_key(t['year_name'], t['semester']) or (0, 0), t['id']))


def _settings(cur, *keys):
    cur.execute("SELECT setting_key, setting_value FROM system_settings WHERE setting_key IN (%s)"
                % ', '.join(['%s'] * len(keys)), keys)
    return {r['setting_key']: r['setting_value'] for r in cur.fetchall()}


def automatic_on(cur):
    return str(_settings(cur, AUTO_KEY).get(AUTO_KEY) or '0').strip() == '1'


def overview(cur, today=None):
    """Everything the two term screens show, in a handful of queries."""
    today = today or date.today()
    terms = all_terms(cur)
    st = _settings(cur, AUTO_KEY, 'school_year', 'current_semester')
    active = next((t for t in terms if t['is_active']), None)
    faculty_key = order_key(st.get('school_year'), st.get('current_semester'))
    current = order_key(active['year_name'], active['semester']) if active else faculty_key
    nxt = next_scheduled(terms, current)
    auto = str(st.get(AUTO_KEY) or '0').strip() == '1'
    cur.execute("SELECT action, details, performed_by, performed_role, performed_at FROM enrollment_audit_log "
                "WHERE action IN ('term_open', 'term_close') ORDER BY id DESC LIMIT 5")
    changes = cur.fetchall()
    for c in changes:
        try:
            c['info'] = json.loads(c['details'] or '{}')
        except ValueError:
            c['info'] = {}
    out = {'terms': terms, 'active': active, 'auto': auto, 'next': nxt, 'problems': schedule_problems(terms, current),
           'changes': changes, 'dates_ready': dates_ready(cur), 'mismatch': None, 'notice': None,
           'faculty_year': st.get('school_year'), 'faculty_semester': st.get('current_semester')}
    if active and faculty_key != order_key(active['year_name'], active['semester']):
        out['mismatch'] = '%s %s' % (SEMESTER_LABELS.get(semester_number(st.get('current_semester')), '(no semester)'),
                                     st.get('school_year') or '(no school year)')
    out['inconsistent'] = inconsistencies(cur, terms)        # 2026-12-I (3.4)
    if auto and nxt and nxt['start_date'] - today <= timedelta(days=NOTICE_DAYS):
        out['notice'] = effects(cur, nxt['id'])
    return out


def _history(value):
    try:
        rows = json.loads(value or '[]')
        return [str(y) for y in rows if y] if isinstance(rows, list) else None
    except (TypeError, ValueError):
        return None


def inconsistencies(cur, terms=None):
    """2026-12-I (3.4): every place that holds a copy of the term and does not agree with the active one ([] = all agree).
    Only reads. `sync_faculty` (Academic Term page, or scripts/check_terms.py --repair) is the repair."""
    terms = all_terms(cur) if terms is None else terms
    active = [t for t in terms if t['is_active']]
    st = _settings(cur, 'school_year', 'current_semester', 'semester_start_date', 'semester_end_date', 'school_year_history')
    copy = order_key(st.get('school_year'), st.get('current_semester'))
    name = lambda year, sem: '%s %s' % (SEMESTER_LABELS.get(semester_number(sem), '(no semester)'), year or '(no school year)')
    out = []
    if len(active) > 1:
        out.append('More than one term is active: %s.' % ', '.join(term_label(t) for t in active))
    if active:
        want, what = active[0], 'Enrollment uses %s' % term_label(active[0])
        if copy != order_key(want['year_name'], want['semester']):
            out.append('%s, the faculty settings (school_year, current_semester) say %s.' % (what, name(st.get('school_year'), st.get('current_semester'))))
    else:
        want = next((t for t in terms if copy and order_key(t['year_name'], t['semester']) == copy), None)
        what = 'The last term is %s' % (term_label(want) if want else name(st.get('school_year'), st.get('current_semester')))
        if want is None:
            if terms:
                out.append('No term is active and the faculty settings say %s, which is not in the list of terms.'
                           % name(st.get('school_year'), st.get('current_semester')))
            return out
    key = order_key(want['year_name'], want['semester'])
    cur.execute("SELECT active_school_year, active_semester FROM grading_settings ORDER BY id")
    for g in cur.fetchall():
        if order_key(g['active_school_year'], g['active_semester']) != key:
            out.append('%s, grading_settings says %s.' % (what, name(g['active_school_year'], g['active_semester'])))
    years = _history(st.get('school_year_history'))
    if years is None:
        out.append('school_year_history cannot be read.')
    elif want['year_name'].strip() not in years and len(json.dumps(years + [want['year_name']])) <= 255:
        out.append('school_year_history does not have %s.' % want['year_name'].strip())
    if copy == key and want.get('start_date') and want.get('end_date'):
        dates = [(st.get(k) or '').strip() for k in ('semester_start_date', 'semester_end_date')]
        if dates != [str(want['start_date']), str(want['end_date'])]:
            out.append('The dates of %s are %s to %s, the faculty settings say %s to %s.'
                       % (term_label(want), want['start_date'], want['end_date'], dates[0] or '(none)', dates[1] or '(none)'))
    return out


def realign(cur, actor_name, actor_role):
    """Copy the active term (none active: the last one) to the faculty side again. Moves no student. The caller commits."""
    cur.execute("SELECT id, is_active FROM academic_terms ORDER BY id FOR UPDATE")
    target = next((r['id'] for r in cur.fetchall() if r['is_active']), None)
    if target is None:
        st = _settings(cur, 'school_year', 'current_semester')
        copy = order_key(st.get('school_year'), st.get('current_semester'))
        target = next((t['id'] for t in all_terms(cur) if copy and order_key(t['year_name'], t['semester']) == copy), None)
    if target is None:
        raise TermError('There is no active term and no last term to copy. Open a term first.')
    t = sync_faculty(cur, target)
    _audit(cur, 'term_align_faculty', actor_name, actor_role, {'term': term_label(t)}, target)
    return t


def effects(cur, term_id):
    """What opening `term_id` will do: shown before a manual change and 7 days before an automatic one."""
    cur.execute("SELECT id, year_name, semester, is_active FROM academic_terms WHERE id = %s", (term_id,))
    target = cur.fetchone()
    if not target:
        raise TermError('That academic term no longer exists. Reload the page.')
    cur.execute("SELECT id, year_name, semester FROM academic_terms WHERE is_active = 1 ORDER BY id LIMIT 1")
    active = cur.fetchone()
    out = {'target': target, 'active': active,
           'moves': _scalar(cur, "SELECT COUNT(*) AS n FROM applicants WHERE application_status = 'Enrolled'") or 0,
           'enrolling': _scalar(cur, "SELECT COUNT(*) AS n FROM applicants WHERE application_status = 'Enrolling'") or 0,
           'unsubmitted': None, 'warnings': []}
    tk, ak = order_key(target['year_name'], target['semester']), active and order_key(active['year_name'], active['semester'])
    if ak and tk and tk < ak:
        out['warnings'].append('%s is EARLIER than the active term (%s).' % (term_label(target), term_label(active)))
    from flask import has_app_context
    if active and has_app_context():                     # the timer script has no app and does not need this number
        from website.grading.windows import unsubmitted_count
        out['unsubmitted'] = unsubmitted_count(cur, active['id'])
    return out


# ---------------------------------------------------------------------------
# changing
# ---------------------------------------------------------------------------

def _audit(cur, action, actor_name, actor_role, details, term_id=None):
    cur.execute("INSERT INTO enrollment_audit_log (action, academic_term_id, details, performed_by, performed_role, performed_at) "
                "VALUES (%s, %s, %s, %s, %s, NOW())", (action, term_id, json.dumps(details, default=str, ensure_ascii=False),
                                                       (actor_name or 'unknown')[:150], (actor_role or '')[:30]))


def _set(cur, key, value):
    cur.execute("INSERT INTO system_settings (setting_key, setting_value) VALUES (%s, %s) "
                "ON DUPLICATE KEY UPDATE setting_value = VALUES(setting_value)", (key, '' if value is None else str(value)))


def sync_faculty(cur, term_id):
    """Write the faculty / grading copy of the term: the same term on both sides after every change."""
    cur.execute("SELECT id, year_name, semester FROM academic_terms WHERE id = %s", (term_id,))
    t = cur.fetchone()
    if not t:
        return None
    num = semester_number(t['semester']) or 1
    _set(cur, 'school_year', t['year_name'].strip())
    _set(cur, 'current_semester', num)
    rows = [r for r in all_terms(cur) if (r['year_name'] or '').strip() == t['year_name'].strip()]
    me = next((r for r in rows if r['id'] == term_id), {})
    # Dates of the OLD term would lock scheduling the moment the new term opens: no date = not locked.
    _set(cur, 'semester_start_date', me.get('start_date'))
    _set(cur, 'semester_end_date', me.get('end_date'))
    complete = all(r.get('start_date') and r.get('end_date') for r in rows) and rows
    _set(cur, 'school_year_start', min(r['start_date'] for r in rows) if complete else None)
    _set(cur, 'school_year_end', max(r['end_date'] for r in rows) if complete else None)
    history = _history(_settings(cur, 'school_year_history').get('school_year_history')) or []
    if t['year_name'].strip() not in history:
        new = json.dumps(sorted(set(history) | {t['year_name'].strip()}, reverse=True))
        if len(new) <= 255:                                   # system_settings.setting_value
            _set(cur, 'school_year_history', new)
    cur.execute("SELECT id FROM grading_settings ORDER BY id LIMIT 1")
    g = cur.fetchone()
    if g:
        cur.execute("UPDATE grading_settings SET active_school_year = %s, active_semester = %s WHERE id = %s",
                    (t['year_name'].strip(), t['semester'], g['id']))
    else:
        cur.execute("INSERT INTO grading_settings (active_school_year, active_semester) VALUES (%s, %s)",
                    (t['year_name'].strip(), t['semester']))
    return t


def change(cur, action, term_id, actor_name, actor_role, trigger):
    """Open or close a term. Returns {'moved', 'reverted', 'term'}; raises TermError when refused (nothing written)."""
    cur.execute("SELECT id, is_active FROM academic_terms ORDER BY id FOR UPDATE")
    state = {r['id']: bool(r['is_active']) for r in cur.fetchall()}
    why = toggle_refusal(action, term_id, state)
    if why:
        raise TermError(why)
    before = next((i for i, on in state.items() if on), None)
    if action == 'open':
        # Only students who are 'Enrolled' now move; Dropped / Not Enrolled / Enrolling stay.
        cur.execute("""
            UPDATE applicants
            SET application_status = 'Eligible for Enrollment',
                original_enrollment_status = 'Enrolled',
                original_academic_term = CONCAT(academic_year, ' - ', enrollment_semester)
            WHERE application_status = 'Enrolled'
        """)
        moved = cur.rowcount
        cur.execute("UPDATE academic_terms SET is_active = FALSE")
        cur.execute("UPDATE academic_terms SET is_active = TRUE WHERE id = %s", (term_id,))
        term = sync_faculty(cur, term_id)
        _audit(cur, 'term_open', actor_name, actor_role,
               {'from_term_id': before, 'to_term_id': term_id, 'term': term_label(term) if term else None, 'moved': moved,
                'trigger': trigger}, term_id)
        return {'moved': moved, 'reverted': 0, 'term': term}
    # close / revert: only students still waiting who were Enrolled before
    cur.execute("""
        SELECT applicant_id FROM applicants
        WHERE application_status = 'Eligible for Enrollment'
          AND original_enrollment_status = 'Enrolled'
    """)
    ids = [r['applicant_id'] for r in cur.fetchall()]
    cur.execute("""
        UPDATE applicants
        SET application_status = 'Enrolled',
            original_enrollment_status = NULL,
            original_academic_term = NULL
        WHERE application_status = 'Eligible for Enrollment'
          AND original_enrollment_status = 'Enrolled'
    """)
    # as before: a permanent 'P' ID when missing, and the matching fees re-checked (duplicates are skipped)
    from website.auth import _assign_permanent_student_id, _ensure_enrolled_balance
    for rid in ids:
        _assign_permanent_student_id(cur, rid)
        _ensure_enrolled_balance(cur, rid)
    cur.execute("UPDATE academic_terms SET is_active = FALSE WHERE id = %s", (term_id,))
    _audit(cur, 'term_close', actor_name, actor_role, {'term_id': term_id, 'reverted': len(ids), 'trigger': trigger}, term_id)
    return {'moved': 0, 'reverted': len(ids), 'term': None}


def ensure_term(cur, year_name, semester_num, max_units=26):
    """Id of the term, created (inactive) when missing."""
    label = SEMESTER_LABELS.get(int(semester_num))
    if not label or order_key(year_name, label) is None:
        raise TermError('Choose a school year such as 2026-2027 and a semester.')
    cur.execute("SELECT id FROM academic_terms WHERE year_name = %s AND semester = %s", (year_name, label))
    row = cur.fetchone()
    if row:
        return row['id']
    cur.execute("INSERT INTO academic_terms (year_name, semester, is_active, max_units) VALUES (%s, %s, 0, %s)",
                (year_name, label, max_units))
    return cur.lastrowid


def save_dates(cur, term_id, start, end, actor_name, actor_role):
    """Start and end date of one term (both or none). The current term's dates are copied to the faculty side."""
    if not dates_ready(cur):
        raise TermError('Term dates need database migration 0034 (python scripts/migrate.py apply).')
    if bool(start) != bool(end):
        raise TermError('Enter both the start and the end date of the term (or leave both empty).')
    if start and end <= start:
        raise TermError('The end date must be after the start date.')
    cur.execute("SELECT id FROM academic_terms WHERE id = %s", (term_id,))
    if not cur.fetchone():
        raise TermError('That academic term no longer exists. Reload the page.')
    cur.execute("SELECT start_date, end_date FROM academic_term_dates WHERE academic_term_id = %s FOR UPDATE", (term_id,))
    old = cur.fetchone() or {'start_date': None, 'end_date': None}
    if (old['start_date'], old['end_date']) == (start, end):
        return False
    cur.execute("INSERT INTO academic_term_dates (academic_term_id, start_date, end_date, updated_by, updated_at) "
                "VALUES (%s, %s, %s, %s, NOW()) ON DUPLICATE KEY UPDATE start_date = VALUES(start_date), "
                "end_date = VALUES(end_date), updated_by = VALUES(updated_by), updated_at = VALUES(updated_at)",
                (term_id, start, end, (actor_name or 'unknown')[:150]))
    if automatic_on(cur):
        o = overview(cur)
        if o['problems']:
            raise TermError('Automatic term change is ON and these dates would break it: ' + ' '.join(o['problems'])
                            + ' Nothing was saved.')
    _audit(cur, 'term_dates', actor_name, actor_role, {'before': old, 'after': {'start_date': start, 'end_date': end}}, term_id)
    cur.execute("SELECT t.id FROM academic_terms t JOIN system_settings y ON y.setting_key = 'school_year' AND y.setting_value = t.year_name "
                "JOIN system_settings s ON s.setting_key = 'current_semester' WHERE t.id = %s AND t.semester = %s",
                (term_id, SEMESTER_LABELS.get(semester_number(_settings(cur, 'current_semester').get('current_semester')), '')))
    if cur.fetchone():
        sync_faculty(cur, term_id)
    return True


def set_automatic(cur, on, actor_name, actor_role, actor_is_admin):
    if not actor_is_admin:
        raise TermError('Only an administrator can switch the automatic term change.')
    was = automatic_on(cur)
    if bool(on) == was:
        return False
    if on:
        if not dates_ready(cur):
            raise TermError('The automatic change needs database migration 0034 (python scripts/migrate.py apply).')
        problems = overview(cur)['problems']
        if problems:
            raise TermError('Automatic stays OFF: ' + ' '.join(problems))
    _set(cur, AUTO_KEY, '1' if on else '0')
    _audit(cur, 'term_mode', actor_name, actor_role, {'before': 'automatic' if was else 'manual',
                                                      'after': 'automatic' if on else 'manual'})
    return True


def advance(cur, today=None, actor_name='Automatic term change'):
    """The timer's step. Safe to run any number of times, from several servers and after downtime.
    Returns (status, message): 'off' | 'nothing' | 'refused' | 'opened'. The caller commits."""
    from website.timeutil import today_ph
    today = today or today_ph()
    cur.execute("SELECT id, is_active FROM academic_terms ORDER BY id FOR UPDATE")     # one runner at a time, state NOW
    cur.fetchall()
    if not dates_ready(cur) or not automatic_on(cur):
        return 'off', 'Automatic term change is OFF.'
    o = overview(cur, today)
    current = (order_key(o['active']['year_name'], o['active']['semester']) if o['active']
               else order_key(o['faculty_year'], o['faculty_semester']))
    due = due_terms(o['terms'], current, today)
    if not due:
        n = o['next']
        return 'nothing', ('Next change: %s on %s.' % (term_label(n), n['start_date'])) if n else 'No next term is scheduled.'
    bad = [p for p in schedule_problems(o['terms'], current) if not p.startswith('There is no next term')]
    if bad:
        return 'refused', 'The term dates are not valid, nothing was changed: ' + ' '.join(bad)
    target = due[-1]                                     # after downtime: straight to the term of today
    res = change(cur, 'open', target['id'], actor_name, 'system', 'automatic')
    for t in due:
        cur.execute("UPDATE academic_term_dates SET auto_opened_at = %s WHERE academic_term_id = %s AND auto_opened_at IS NULL",
                    (datetime.now(), t['id']))
    return 'opened', '%s is now the active term; %d student(s) moved to Eligible for Enrollment.' % (term_label(target), res['moved'])
