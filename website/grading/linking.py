"""2026-12-H (CR-6): which academic term does an existing `grades` row belong to?

The class schedule is the only evidence. A row is linked only when exactly ONE term is possible:

* the teacher has classes of that subject (same normalized code) in exactly one school year + semester, or
* in several, but the student's finalized registration forms contain the subject in exactly one of them.

Everything else is left alone and listed (Grade Submission page, scripts/grade_term_report.py).
Used by migration 0035 and by the report script, with a plain cursor, read-only.
"""

import json
from collections import Counter, defaultdict

MIGRATED_BY = 'migration 0035'


def _rows(cur, sql):
    cur.execute(sql)
    return [tuple(r) for r in cur.fetchall()]


def _exists(cur, table):
    cur.execute("SELECT 1 FROM information_schema.TABLES WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = %s", (table,))
    return cur.fetchone() is not None


def analyse(cur):
    """{'links': [(grade_id, term_id, student, subject, faculty, section or None)], 'settings': [(assignment_id, term_id, json)],
    'uncertain': [(grade_id, faculty, subject_id, reason)]} - reads only. `cur` returns tuples."""
    from website.curriculum.service import normalize_code
    from website.grading.classes import MAX_FIELDS
    from website.terms import order_key, semester_number
    terms = {order_key(y, s): i for i, y, s in _rows(cur, "SELECT id, year_name, semester FROM academic_terms") if order_key(y, s)}
    codes = {i: normalize_code(c) for i, c in _rows(cur, "SELECT id, subject_code FROM subjects")}
    explicit = dict(_rows(cur, "SELECT teaching_load_id, semester FROM teaching_load_terms")) if _exists(cur, 'teaching_load_terms') else {}
    course_sems = defaultdict(set)
    for c, s in _rows(cur, "SELECT course_code, semester FROM courses"):
        course_sems[normalize_code(c)].add(s)
    labels = {}
    for i, code, name in _rows(cur, "SELECT s.id, p.program_code, s.section_name FROM sections s JOIN programs p ON p.program_id = s.program_id"):
        code, name = (code or '').strip().upper(), (name or '').strip().upper()
        labels[name if name.startswith(code + ' ') else ('%s %s' % (code, name)).strip()] = i
    # (teacher, code) -> {(year key, semester): {section ids}}; None = the semester of a class is not certain
    taught, doubtful = defaultdict(lambda: defaultdict(set)), set()
    for lid, uid, code, label, year in _rows(cur, "SELECT id, user_id, course_code, section, school_year FROM teaching_loads"):
        key = (uid, normalize_code(code))
        sems = {explicit[lid]} if lid in explicit else course_sems.get(key[1], set())
        if len(sems) != 1 or order_key(year, next(iter(sems))) is None:
            doubtful.add(key)
            continue
        taught[key][order_key(year, next(iter(sems)))].add(labels.get((label or '').strip().upper()))
    home = dict(_rows(cur, "SELECT applicant_id, section_id FROM applicants WHERE section_id IS NOT NULL"))
    formed = defaultdict(dict)                        # (student, code) -> {term key: section}
    if _exists(cur, 'registration_forms'):
        for app, code, sec, y, s in _rows(cur, "SELECT f.applicant_id, l.code_key, l.section_id, t.year_name, t.semester "
                                               "FROM registration_form_subjects l JOIN registration_forms f ON f.id = l.registration_form_id "
                                               "JOIN academic_terms t ON t.id = f.academic_term_id WHERE f.status = 'finalized'"):
            formed[(app, code)][order_key(y, s)] = sec
    links, uncertain, seen = [], [], set()
    for gid, student, subject, faculty in _rows(cur, "SELECT id, student_id, subject_id, faculty_id FROM grades ORDER BY id"):
        key = (faculty, codes.get(subject))
        possible = set(taught.get(key, ()))
        if key in doubtful:
            uncertain.append((gid, faculty, subject, 'the semester of a class in the schedule is not clear'))
            continue
        if not possible:
            uncertain.append((gid, faculty, subject, 'the teacher has no class of this subject in the schedule'))
            continue
        if len(possible) > 1:
            by_form = possible & set(formed.get((student, key[1]), ()))
            if len(by_form) != 1:
                uncertain.append((gid, faculty, subject, 'the teacher had this subject in %d terms' % len(possible)))
                continue
            possible = by_form
        tk = possible.pop()
        if tk not in terms:
            uncertain.append((gid, faculty, subject, 'the academic term %s / %s does not exist' % tk))
            continue
        secs = {s for s in taught[key][tk] if s}
        f_sec = formed.get((student, key[1]), {}).get(tk)
        sec = f_sec if f_sec in secs else home.get(student) if home.get(student) in secs else next(iter(secs)) if len(secs) == 1 else None
        uniq = (terms[tk], faculty, subject, sec, student)
        if uniq in seen or (uniq[:3] + (None, student)) in seen:
            uncertain.append((gid, faculty, subject, 'a second row of the same student, subject and term'))
            continue
        seen.update({uniq, uniq[:3] + (None, student)})
        links.append((gid, terms[tk], student, subject, faculty, sec))
    used = {(f, s, sec, t) for _, t, _, s, f, sec in links}
    any_section = {(f, s, t) for f, s, sec, t in used if sec is None}
    settings = []
    cols = ', '.join('`%s`' % m for m in MAX_FIELDS)
    for r in _rows(cur, "SELECT id, faculty_id, subject_id, section_id, %s FROM faculty_assignments ORDER BY id" % cols):
        for t in sorted({t for f, s, sec, t in used if (f, s, sec) == tuple(r[1:4])} | {t for f, s, t in any_section if (f, s) == tuple(r[1:3])}):
            settings.append((r[0], t, json.dumps(dict(zip(MAX_FIELDS, [v or 0 for v in r[4:]])))))
    return {'links': links, 'settings': settings, 'uncertain': uncertain}


def statements(cur, chunk=500):
    """INSERT IGNORE statements of migration 0035."""
    res = analyse(cur)
    out = []
    for i in range(0, len(res['links']), chunk):
        out.append("INSERT IGNORE INTO grade_terms (grade_id, academic_term_id, student_id, subject_id, faculty_id, section_id, linked_by) VALUES "
                   + ', '.join("(%d, %d, %d, %d, %d, %s, '%s')" % (g, t, st, su, f, 'NULL' if sec is None else int(sec), MIGRATED_BY)
                               for g, t, st, su, f, sec in res['links'][i:i + chunk]))
    for i in range(0, len(res['settings']), chunk):
        out.append("INSERT IGNORE INTO class_term_settings (faculty_assignment_id, academic_term_id, max_scores, updated_by) VALUES "
                   + ', '.join("(%d, %d, '%s', '%s')" % (a, t, j, MIGRATED_BY) for a, t, j in res['settings'][i:i + chunk]))
    return out


def reasons(uncertain):
    return Counter(u[3] for u in uncertain)
