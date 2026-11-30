"""One official identity per subject (2026-11 audit round 2, 2.6).

Root cause of "PATHFit 1 / PATHFIT1 / Physical Activities Toward Health and Fitness 1 /
PE" in the grades: the legacy `subjects` table holds several rows for what the
curriculum calls ONE subject (imports created "PATHFit 1" and "PATHFIT1"; codes are
unique per spelling), and grade screens printed whatever row a grade happened to point
to. The assigned curriculum is the source of truth:

* a `subjects` row is the official subject when the curriculum links it
  (curriculum_subjects.subject_id), or when its code is the same code once spaces and
  letter case are ignored (normalize_code: "PATHFit 1" == "PATHFIT1");
* the official code/description/units shown are the curriculum's;
* names are NEVER used to merge ("PE" is not "PATHFit 1" unless the curriculum links it);
* grade rows are never changed or deleted: when one student has two grade rows of the
  same official subject in the same term, the display shows the subject once (the row
  linked by the curriculum, else the latest one) and reports the other as a duplicate
  for the registrar to review (scripts/subject_duplicates.py).
"""

from sqlalchemy import bindparam, text

from website import db
from website.curriculum.service import normalize_code


def curriculum_version_for(student_user_id):
    """The student's assigned curriculum version id (current assignment, else the version
    of their latest registration form), or None."""
    vid = db.session.execute(text(
        "SELECT curriculum_version_id FROM student_curricula WHERE student_user_id = :s AND ended_at IS NULL "
        "ORDER BY id DESC LIMIT 1"), {'s': student_user_id}).scalar()
    if vid:
        return vid
    return db.session.execute(text(
        "SELECT curriculum_version_id FROM registration_forms WHERE student_user_id = :s ORDER BY academic_term_id DESC, id DESC "
        "LIMIT 1"), {'s': student_user_id}).scalar()


def official_map(version_id, subject_ids):
    """{subjects.id: {'code', 'title', 'units', 'key', 'curriculum_subject_id', 'linked'}} for the given
    legacy subject ids, resolved against one curriculum version."""
    if not version_id or not subject_ids:
        return {}
    cs = db.session.execute(text(
        "SELECT id, subject_code, code_key, description, units, subject_id FROM curriculum_subjects "
        "WHERE curriculum_version_id = :v"), {'v': version_id}).mappings().all()
    by_sid = {r['subject_id']: r for r in cs if r['subject_id']}
    by_key = {}
    for r in cs:
        by_key.setdefault(r['code_key'], r)
    stmt = text("SELECT id, subject_code FROM subjects WHERE id IN :ids").bindparams(bindparam('ids', expanding=True))
    out = {}
    for sid, code in db.session.execute(stmt, {'ids': list(subject_ids)}).all():
        r = by_sid.get(sid)
        linked = r is not None
        if r is None:
            r = by_key.get(normalize_code(code))
        if r is not None:
            out[sid] = {'code': r['subject_code'], 'title': r['description'], 'units': r['units'], 'key': r['code_key'],
                        'curriculum_subject_id': r['id'], 'linked': linked}
    return out


def dedupe_grade_rows(rows, student_user_id, version_id=None):
    """Official code/title on every grade row and one row per (term, subject).

    rows: dicts with subject_id, subject_code, subject_title, units, academic_year, semester
    (+ optional updated_at / id). Returns (rows, duplicates) where duplicates lists the
    hidden rows (still stored in the database)."""
    if not rows:
        return [], []
    version_id = version_id or curriculum_version_for(student_user_id)
    omap = official_map(version_id, {r['subject_id'] for r in rows if r.get('subject_id')})
    kept, order, dupes = {}, [], []
    for r in rows:
        r = dict(r)
        off = omap.get(r.get('subject_id'))
        if off:
            r['legacy_code'] = r.get('subject_code')
            r['subject_code'], r['subject_title'] = off['code'], off['title']
            if off['units'] is not None:
                r['units'] = off['units']
            ident = ('cs', off['curriculum_subject_id'])
        else:
            ident = ('code', normalize_code(r.get('subject_code')))
        key = ((r.get('academic_year') or '').strip(), (r.get('semester') or '').strip(), ident)
        if key not in kept:
            kept[key] = r
            order.append(key)
            r['_linked'] = bool(off and off['linked'])
            continue
        cur = kept[key]
        r['_linked'] = bool(off and off['linked'])
        if _rank(r) > _rank(cur):
            dupes.append(cur)
            kept[key] = r
        else:
            dupes.append(r)
    return [kept[k] for k in order], dupes


def _rank(r):
    """The row kept when a subject appears twice: linked by the curriculum first, then the latest."""
    import datetime
    return (bool(r.get('_linked')), r.get('updated_at') or datetime.datetime.min, r.get('id') or 0)


def program_subject_options(program_id, year_level, semester):
    """Subjects for a program/year/semester picker (grade sheets): the active default
    curriculum's subjects linked to their `subjects` row, one per subject; legacy rows
    only when no curriculum exists, de-duplicated by normalized code."""
    vid = db.session.execute(text(
        "SELECT id FROM curriculum_versions WHERE program_id = :p AND status = 'active' "
        "ORDER BY is_default_for_new DESC, effective_academic_year DESC, id DESC LIMIT 1"), {'p': program_id}).scalar()
    legacy = db.session.execute(text(
        "SELECT id, subject_code, subject_title FROM subjects WHERE program_id = :p AND year_level = :y AND semester = :s "
        "ORDER BY subject_code, id"), {'p': program_id, 'y': year_level, 's': semester}).mappings().all()
    if vid:
        cs = db.session.execute(text(
            "SELECT cs.subject_code, cs.code_key, cs.description, cs.subject_id FROM curriculum_subjects cs "
            "WHERE cs.curriculum_version_id = :v AND cs.year_level = :y AND cs.semester = :s ORDER BY cs.sort_order, cs.id"),
            {'v': vid, 'y': year_level, 's': semester}).mappings().all()
        if cs:
            all_prog = db.session.execute(text("SELECT id, subject_code FROM subjects WHERE program_id = :p ORDER BY id"),
                                          {'p': program_id}).all()
            by_key = {}
            for sid, code in all_prog:
                by_key.setdefault(normalize_code(code), sid)
            out = []
            for r in cs:
                sid = r['subject_id'] or by_key.get(r['code_key'])
                if sid:      # grades are stored against a subjects row
                    out.append({'id': sid, 'subject_code': r['subject_code'], 'subject_title': r['description']})
            return out
    seen, out = set(), []
    for r in legacy:
        k = normalize_code(r['subject_code'])
        if k in seen:
            continue
        seen.add(k)
        out.append(dict(r))
    return out
