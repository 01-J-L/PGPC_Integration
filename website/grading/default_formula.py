"""2026-12-J: migration 0041 makes the school's 40-based formula (formula.PGPC40) the default.

It is a new VERSION of the general formula, from the current term onward. Nothing else decides: administrators change it on the
Grading Formula page as before, and earlier terms, submitted classes and teachers with an own formula keep theirs.

The stored results of the DRAFT classes of the current term are calculated again, as saving a formula on the page does. The values
before and after are kept in `formula_default_changes`, so a rollback can put them back. Raw scores are never touched.
"""

import json
from types import SimpleNamespace

from website.grading import formula as F

NAME = 'migration 0041'
RESULTS = ('prelim_grade', 'midterm_grade', 'midterm_standing', 'final_term_grade', 'final_grade', 'final_grade_point')
SCORES = [t + k for t in 'pmf' for k in ('_q1', '_q2', '_q3', '_q4', '_q5', '_recit', '_act1', '_act2', '_act3', '_act4', '_act5', '_exam')]


def _rows(cur, sql, params=()):
    cur.execute(sql, params)
    names = [d[0] for d in cur.description]
    return [dict(zip(names, r)) for r in cur.fetchall()]


def current_term(cur):
    """The active term, else the last one of the faculty side, else None."""
    from website.terms import order_key
    terms = _rows(cur, "SELECT id, year_name, semester, is_active FROM academic_terms ORDER BY id")
    active = next((t for t in terms if t['is_active']), None)
    if active or not terms:
        return active
    st = {r['setting_key']: r['setting_value'] for r in _rows(cur, "SELECT setting_key, setting_value FROM system_settings "
                                                                  "WHERE setting_key IN ('school_year', 'current_semester')")}
    key = order_key(st.get('school_year'), st.get('current_semester'))
    return next((t for t in terms if key and order_key(t['year_name'], t['semester']) == key), None)


def with_own_formula(cur, term):
    from website.terms import order_key
    key, out = order_key(term['year_name'], term['semester']), {}
    for r in _rows(cur, "SELECT o.faculty_id, o.definition, t.year_name, t.semester FROM grading_formula_overrides o "
                        "JOIN academic_terms t ON t.id = o.effective_term_id ORDER BY o.id DESC"):
        if r['faculty_id'] not in out and order_key(r['year_name'], r['semester']) <= key:
            out[r['faculty_id']] = r['definition'] is not None
    return {f for f, own in out.items() if own}


def _ns(values):
    """What formula.parts_of() needs, from plain columns."""
    ns = SimpleNamespace(**values)
    for t in 'pmf':
        for kind, total, perfect in (('q', '_quiz_total', '_total_max_q'), ('act', '_act_total', '_total_max_a')):
            if t + '_max_q1' in values:
                setattr(ns, t + perfect, sum(int(values.get('%s_max_%s%d' % (t, kind, i)) or 0) for i in range(1, 6)))
            else:
                a, b, c, d, e = (values['%s_%s%d' % (t, kind, i)] or 0 for i in range(1, 6))
                setattr(ns, t + total, a + b + c + d + e)
    return ns


def draft_changes(cur, term, definition):
    """[(grade id, old results, new results)] of the draft classes of the term whose results change."""
    own = with_own_formula(cur, term)
    classes = {}
    for a in _rows(cur, "SELECT a.*, s.max_scores, c.status FROM faculty_assignments a LEFT JOIN class_term_settings s ON s.faculty_assignment_id = a.id "
                        "AND s.academic_term_id = %s LEFT JOIN class_submissions c ON c.faculty_assignment_id = a.id AND c.academic_term_id = %s "
                        "ORDER BY a.id DESC", (term['id'], term['id'])):
        classes.setdefault((a['faculty_id'], a['subject_id']), {})[a['section_id']] = a
    out = []
    for g in _rows(cur, "SELECT g.*, t.section_id FROM grades g JOIN grade_terms t ON t.grade_id = g.id WHERE t.academic_term_id = %s", (term['id'],)):
        mine = classes.get((g['faculty_id'], g['subject_id']), {})
        a = mine.get(g['section_id']) if g['section_id'] else next(iter(mine.values())) if len(mine) == 1 else None
        if a is None or a['status'] == 'submitted' or g['faculty_id'] in own or g['final_grade'] is None:
            continue
        new = F.compute(definition, F.parts_of(_ns(json.loads(a['max_scores']) if a['max_scores'] else a), _ns({k: g[k] for k in SCORES})))
        if any(g[k] != new[k] for k in RESULTS):
            out.append((g['id'], [g[k] for k in RESULTS], [new[k] for k in RESULTS]))
    return out


def version_sql(term_id):
    definition = json.dumps(F.normalized(F.PGPC40)).replace('\\', '\\\\').replace("'", "''")
    return ("INSERT INTO grading_formulas (version_no, effective_term_id, definition, reason, created_by, created_at) SELECT COALESCE(MAX(version_no), 0) + 1, %s, "
            "'%s', 'The 40-based grading sheet of the school (default)', '%s', NOW() FROM grading_formulas" % (term_id or 'NULL', definition, NAME))


def build(cur):
    """The statements of the migration that are still needed."""
    if _rows(cur, "SELECT id FROM grading_formulas WHERE created_by = %s", (NAME,)):
        return []
    term = current_term(cur)
    changes, out = draft_changes(cur, term, F.PGPC40) if term else [], []
    num = lambda v: 'NULL' if v is None else repr(float(v))
    cols = ', '.join(['old_' + k for k in RESULTS] + ['new_' + k for k in RESULTS])
    for i in range(0, len(changes), 500):
        out.append('INSERT IGNORE INTO formula_default_changes (grade_id, %s) VALUES %s' % (cols, ', '.join(
            '(%d, %s)' % (gid, ', '.join(map(num, old + new))) for gid, old, new in changes[i:i + 500])))
    if changes:
        out.append('UPDATE grades g JOIN formula_default_changes c ON c.grade_id = g.id SET ' + ', '.join('g.%s = c.new_%s' % (k, k) for k in RESULTS))
    return out + [version_sql(term['id'] if term else None)]


# put back only what nobody changed since
ROLLBACK = ['UPDATE grades g JOIN formula_default_changes c ON c.grade_id = g.id SET %s WHERE %s' % (
                ', '.join('g.%s = c.old_%s' % (k, k) for k in RESULTS), ' AND '.join('g.%s <=> c.new_%s' % (k, k) for k in RESULTS)),
            "DELETE FROM grading_formulas WHERE created_by = '%s'" % NAME]
GUARD = ("SELECT (SELECT COUNT(*) FROM class_submissions s JOIN grading_formulas f ON f.id = s.formula_id WHERE f.created_by = '%s') + "
         "(SELECT COUNT(*) FROM grading_formulas n JOIN grading_formulas f ON f.created_by = '%s' AND n.id > f.id) + "
         "(SELECT COUNT(*) FROM formula_default_changes c JOIN grades g ON g.id = c.grade_id WHERE NOT (g.final_grade <=> c.new_final_grade))" % (NAME, NAME))
