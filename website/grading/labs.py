"""2026-12: classes of a subject with Laboratory (GRADING_SHEET_TEMPLATE_LAB.xlsx).

* The administrator marks a curriculum subject 'Lecture only' or 'with Laboratory' (subject_grading_types; no row = Lecture).
* A class (teacher + subject + section) of a term is a lab class when its subject is. The subject of a class is found through
  the class's own curriculum first: the curriculum its schedule was made for (teaching_load_terms.curriculum_version_id), else
  the curricula of the section's program. The curricula reuse codes ("CS 324" Graphics, "CS324" Programming Languages), so
  when those disagree the program's default curriculum decides, then the newest.
* A submitted class keeps the sheet it was submitted with (submission_grading_types).
* The laboratory scores are in grade_lab_scores (one row per class-record row); their perfect scores are in the class's
  term settings (class_term_settings.max_scores, the same JSON as the other perfect scores; default 100).

Everything here is inactive until migration 0044 is applied: every class is then a lecture class, as before.

2026-12 (school sheets): the 6th Finals activity of GRADING SHEET LECTURE ONLY (f_act6) has no column in `grades`; it is
kept in grade_extra_scores (migration 0045) and handled here like the lab scores (EXTRA_FIELDS; perfect score f_max_act6,
default 0 so that no existing class changes).
"""

from datetime import datetime

from sqlalchemy import bindparam, text

from website import db

MIGRATION = '0044_lab_grading'
LECTURE, LAB = 'lecture', 'lab'
TYPES = ((LECTURE, 'Lecture only'), (LAB, 'with Laboratory'))
PERIOD_LETTERS = ('p', 'm', 'f')
LAB_FIELDS = ['%s_%s' % (t, k) for t in PERIOD_LETTERS for k in ('lab1', 'lab2', 'lab3', 'prac')]
LAB_MAX_OF = {f: '%s_max_%s' % (f[0], f[2:]) for f in LAB_FIELDS}          # p_lab1 -> p_max_lab1, p_prac -> p_max_prac
LAB_MAX_FIELDS = list(LAB_MAX_OF.values())
DEFAULT_MAX = 100
EXTRA_MIGRATION = '0045_grade_extra_scores'
EXTRA_FIELDS = ['f_act6']
EXTRA_MAX_OF = {'f_act6': 'f_max_act6'}
ALL_MAX_OF = dict(LAB_MAX_OF, **EXTRA_MAX_OF)                    # every score kept outside `grades` -> its perfect score
ALL_MAX_FIELDS = list(ALL_MAX_OF.values())
DEFAULTS = dict({f: DEFAULT_MAX for f in LAB_MAX_FIELDS}, f_max_act6=0)


def ready():
    from website.schema_guard import migration_applied
    return migration_applied(MIGRATION)


def extras_ready():
    from website.schema_guard import migration_applied
    return migration_applied(EXTRA_MIGRATION)


def label(kind):
    return dict(TYPES).get(kind, 'Lecture only')


def field_label(field):
    t = {'p': 'Prelim', 'm': 'Midterm', 'f': 'Finals'}[field[0]]
    rest = field[2:]
    if rest.startswith('act'):
        return '%s Activity %s' % (t, rest[3:])
    return '%s %s' % (t, 'Practical Exam' if rest == 'prac' else 'Lab Exercise %s' % rest[-1])


# ---------------------------------------------------------------------------
# subject type
# ---------------------------------------------------------------------------

def subject_types(curriculum_subject_ids):
    """{curriculum_subject_id: 'lecture' | 'lab'} (missing = lecture)."""
    ids = [i for i in set(curriculum_subject_ids or ()) if i]
    if not ids or not ready():
        return {}
    return dict(db.session.execute(text("SELECT curriculum_subject_id, grading_type FROM subject_grading_types "
                                        "WHERE curriculum_subject_id IN :ids").bindparams(bindparam('ids', expanding=True)),
                                   {'ids': ids}).fetchall())


def set_subject_type(curriculum_subject_id, kind, actor_name):
    """Set the sheet of one curriculum subject. Returns (before, after). Audited by the caller."""
    from website.models import SubjectGradingType
    if kind not in (LECTURE, LAB):
        raise ValueError('Choose Lecture only or with Laboratory.')
    if not ready():
        raise ValueError('The database migration 0044 (Lecture / Laboratory grading) has not been applied yet.')
    row = db.session.get(SubjectGradingType, curriculum_subject_id)
    before = row.grading_type if row else LECTURE
    if row is None:
        row = SubjectGradingType(curriculum_subject_id=curriculum_subject_id)
        db.session.add(row)
    row.grading_type, row.updated_by, row.updated_at = kind, actor_name, datetime.now()
    return before, kind


# ---------------------------------------------------------------------------
# class type
# ---------------------------------------------------------------------------

def _candidates(assignment):
    """[(curriculum_version_id, grading_type, is_default)] of the curriculum subjects this class can be: the code of the class's
    subject in the curricula of the section's program, and the curriculum rows linked to the class's subject."""
    from website.curriculum.service import normalize_code
    subject, section = assignment.subject, assignment.section
    key = normalize_code(subject.subject_code if subject else '')
    program_id = section.program_id if section is not None else None
    rows = db.session.execute(text(
        "SELECT cs.id, cs.curriculum_version_id, v.is_default_for_new, COALESCE(t.grading_type, 'lecture') "
        "FROM curriculum_subjects cs JOIN curriculum_versions v ON v.id = cs.curriculum_version_id "
        "LEFT JOIN subject_grading_types t ON t.curriculum_subject_id = cs.id "
        "WHERE (cs.code_key = :k AND v.program_id = :p) OR cs.subject_id = :s"),
        {'k': key, 'p': program_id or '', 's': assignment.subject_id or 0}).fetchall()
    return [(v, kind, bool(d)) for _, v, d, kind in rows]


def _scheduled_versions(assignment, term):
    """Curriculum versions the class's schedule of the term was made for."""
    from website.curriculum.service import normalize_code
    from website.faculty.scheduling import _labels
    section = assignment.section
    if term is None or section is None or assignment.subject is None:
        return set()
    labels = _labels(section.program.program_code if section.program else '', section.name)
    key = normalize_code(assignment.subject.subject_code)
    rows = db.session.execute(text(
        "SELECT l.course_code, l.section, t.curriculum_version_id FROM teaching_loads l "
        "JOIN teaching_load_terms t ON t.teaching_load_id = l.id "
        "WHERE l.user_id = :u AND l.school_year = :y AND t.curriculum_version_id IS NOT NULL"),
        {'u': assignment.faculty_id, 'y': getattr(term, 'year_name', None) or ''}).fetchall()
    return {v for code, sec, v in rows if normalize_code(code) == key and (sec or '').strip().upper() in labels}


def resolve(assignment, term):
    """'lecture' | 'lab' of a class from the subject marks (not the submitted snapshot)."""
    found = _candidates(assignment)
    if not found:
        return LECTURE
    kinds = {k for _, k, _ in found}
    if len(kinds) == 1:
        return kinds.pop()
    scheduled = _scheduled_versions(assignment, term)
    pick = [k for v, k, _ in found if v in scheduled] or [k for _, k, d in found if d]
    if len(set(pick)) == 1:
        return pick[0]
    return max(found, key=lambda r: r[0])[1]                  # the newest curriculum


def type_of(assignment, term):
    """The sheet of a class in a term: the one it was submitted with while it is submitted, else resolve(). Cached for the
    request."""
    if not ready() or assignment is None:
        return LECTURE
    from flask import g, has_app_context
    cache = g.setdefault('_lab_types', {}) if has_app_context() else {}
    key = (assignment.id, getattr(term, 'id', None))
    if key not in cache:
        snap = None
        if getattr(term, 'id', None):
            snap = db.session.execute(text(
                "SELECT st.grading_type FROM class_submissions s JOIN submission_grading_types st ON st.class_submission_id = s.id "
                "WHERE s.faculty_assignment_id = :a AND s.academic_term_id = :t AND s.status = 'submitted'"),
                {'a': assignment.id, 't': term.id}).scalar()
        cache[key] = snap or resolve(assignment, term)
    return cache[key]


def why_lecture(cls, version, submitted=False):
    """2026-12: why a class whose subject is With Lab in a curriculum still has the Lecture sheet (None = it does not, or
    the subject is Lecture only everywhere). Shown on Grade Management so the teacher, dean or chair sees the reason."""
    from website.grading import formula as F
    if cls is None or not ready():
        return None
    found = _candidates(cls.assignment)
    if not any(k == LAB for _, k, _ in found):
        return None                                                    # Lecture only in every curriculum: nothing to explain
    if cls.is_lab:
        if F.has_lab(version.definition):
            return None
        if getattr(version, 'override_id', None):
            return ('This subject is With Lab, but your own grading formula (set by the Administrator for you) has no '
                    'Laboratory part, so the Lecture sheet is used. Ask the Administrator to tick Laboratory in your own '
                    'formula (Grading Formula, Teachers with an own formula), or to remove your own formula so the general one is used.')
        return ('This subject is With Lab, but the grading formula of this term has no Laboratory part, so the Lecture '
                'sheet is used. Ask the Administrator to tick Laboratory in Grading Formula.')
    if submitted:
        return ('This class was submitted with the Lecture sheet before the subject was set to With Lab. It keeps that '
                'sheet while it is submitted; once the Registrar or the Administrator returns it, the Lab sheet is used.')
    from website.models import CurriculumVersion
    lecture_in = sorted({v for v, k, _ in found if k != LAB})
    names = [cv.name for cv in CurriculumVersion.query.filter(CurriculumVersion.id.in_(lecture_in or [0])).all()]
    return ('This subject is With Lab in one curriculum but still Lecture only in %s, which is the curriculum this '
            "class's schedule follows. Set it to With Lab there too (Curriculum, the subject's sheet type)."
            % (', '.join(names) or 'another curriculum'))


def forget():
    from flask import g, has_app_context
    if has_app_context():
        g.pop('_lab_types', None)


def remember_submitted(submission, kind):
    """Keep the sheet a class is submitted with (called by windows.submit)."""
    from website.models import SubmissionGradingType
    if not ready() or submission is None or submission.id is None:
        return
    row = db.session.get(SubmissionGradingType, submission.id)
    if row is None:
        db.session.add(SubmissionGradingType(class_submission_id=submission.id, grading_type=kind))
    else:
        row.grading_type = kind


# ---------------------------------------------------------------------------
# scores and perfect scores
# ---------------------------------------------------------------------------

def load(grades):
    """Attach the lab (and extra) scores to many rows with one query a table (then scores_of() reads no more)."""
    from website.models import GradeExtraScore, GradeLabScore
    grades = [g for g in grades if g is not None]
    for g in grades:
        g.__dict__.setdefault('_lab_scores', {})
    ids = [g.id for g in grades if g.id]
    if not ids or not ready():
        return
    by_id = {r.grade_id: r for r in GradeLabScore.query.filter(GradeLabScore.grade_id.in_(ids))}
    extra = {r.grade_id: r for r in GradeExtraScore.query.filter(GradeExtraScore.grade_id.in_(ids))} if extras_ready() else {}
    for g in grades:
        r, x = by_id.get(g.id), extra.get(g.id)
        g.__dict__['_lab_scores'] = dict({f: getattr(r, f) for f in LAB_FIELDS} if r else {},
                                         **({f: getattr(x, f) for f in EXTRA_FIELDS} if x else {}))


def scores_of(grade):
    """{field: value} of a row's lab scores ({} = none)."""
    if grade is None:
        return {}
    if '_lab_scores' not in grade.__dict__:
        load([grade])
    return grade.__dict__.get('_lab_scores') or {}


def set_scores(grade, values):
    """Save lab / extra scores {field: value or None (blank)} of a row. Returns True when one changed."""
    from website.models import GradeExtraScore, GradeLabScore
    if not ready():
        return False
    db.session.flush()
    changed = False
    now = dict(scores_of(grade))
    for model, fields, ok in ((GradeLabScore, LAB_FIELDS, True), (GradeExtraScore, EXTRA_FIELDS, extras_ready())):
        mine = {f: v for f, v in values.items() if f in fields}
        if not mine or not ok:
            continue
        row = db.session.get(model, grade.id)
        if row is None:
            if all(v is None for v in mine.values()):
                continue
            row = model(grade_id=grade.id, **{f: None for f in fields})
            db.session.add(row)
        for f, v in mine.items():                       # None = blank (no score yet), as in `grades`
            if getattr(row, f) != v:
                setattr(row, f, v)
                changed = True
        now.update({f: getattr(row, f) for f in fields})
    grade.__dict__['_lab_scores'] = now
    return changed


def has_score(grade):
    return any((v or 0) > 0 for v in scores_of(grade).values())


def max_of(cls, field):
    """A lab / extra perfect score of a class (term setting; default 100, the 6th activity 0)."""
    maxes = getattr(cls, 'lab_maxes', None) or {}
    v = maxes.get(field)
    return DEFAULTS.get(field, DEFAULT_MAX) if v is None else v


def maxes_from(saved):
    """The lab / extra perfect scores in a saved term-settings JSON (missing ones: default)."""
    saved = saved or {}
    return {f: int(saved[f]) if saved.get(f) is not None else DEFAULTS[f] for f in ALL_MAX_FIELDS}


def parse_maxes(form, cls, fields=None):
    """{lab / extra max field: int} from the class record form (a field that is not posted keeps the class's value)."""
    from website.grading.classes import ClassError
    out, bad = {}, []
    for f in fields or ALL_MAX_FIELDS:
        raw = form.get(f)
        if raw is None:
            out[f] = max_of(cls, f)
            continue
        raw = raw.strip()
        try:
            v = int(raw) if raw else 0
            if not 0 <= v <= 1000:
                raise ValueError
            out[f] = v
        except ValueError:
            bad.append('%s perfect score: "%s" is not a whole number from 0 to 1000.'
                       % (field_label(next(k for k, m in ALL_MAX_OF.items() if m == f)), raw[:20]))
    if bad:
        raise ClassError(' '.join(bad))
    return out


def recalc_subject(curriculum_subject):
    """Draft classes of the current term whose subject has this code: recalculated with their sheet of now. Returns the
    number of records that changed. Submitted classes keep their stored grades and their sheet."""
    from website.curriculum.service import normalize_code
    from website.grading import classes as C, windows as W
    forget()
    term = C.current_term()
    if not C.has_id(term):
        return 0
    key = curriculum_subject.code_key or normalize_code(curriculum_subject.subject_code)
    cls = [c for c in W.draft_classes(term, lock=True) if c.subject is not None and normalize_code(c.subject.subject_code) == key]
    recs = C.records(cls, term, lock=True)
    return sum(C.recalc(c, recs[c.key].values(), W.version_of(c)) for c in cls)


# ---------------------------------------------------------------------------
# the same subject in the program's other curricula; scores already entered (before a change of sheet)
# ---------------------------------------------------------------------------

def _title_key(text_):
    import re
    return re.sub(r'[^a-z0-9]', '', (text_ or '').lower())


def same_title(a, b):
    """Two curriculum descriptions name the same subject: equal or one inside the other once spaces / punctuation are
    dropped ("Operating System" / "Operating Systems", "Software Engineering 1" / "Software Engineering 1: Analysis and
    Design"), nearly equal ("Application Development ..." / "Applications Development ..."), or most of their words shared
    ("Thesis 1" / "Thesis Writing1", "Life, Works and Writing of Rizal" / "Rizal's Life and Works"). A reused code with
    another subject ("CS324" Graphics and Visual Computing / Programming Languages) does not match."""
    import re
    from difflib import SequenceMatcher
    x, y = _title_key(a), _title_key(b)
    if not x or not y:
        return x == y
    if x == y or x in y or y in x or SequenceMatcher(None, x, y).ratio() >= 0.85:
        return True
    stop = {'and', 'of', 'the', 'in', 'for', 'to', 'with', 'a', 'an', 's'}
    words = lambda t: {w for w in re.findall(r'[a-z]+|\d+', (t or '').lower()) if w not in stop}
    u, v = words(a), words(b)
    return bool(u and v) and len(u & v) / len(u | v) >= 0.5


def same_subjects(curriculum_subject):
    """The same subject in the other curricula of the program: same code and same title (same_title), also through a
    curriculum in between ("Science and Technology" -> "Science, Technology, and Society" -> "... (with Basic CRM)")."""
    from website.curriculum.service import normalize_code
    from website.models import CurriculumSubject, CurriculumVersion
    s = curriculum_subject
    program_id = s.version.program_id if getattr(s, 'version', None) is not None else \
        db.session.get(CurriculumVersion, s.curriculum_version_id).program_id
    key = s.code_key or normalize_code(s.subject_code)
    rows = (CurriculumSubject.query.join(CurriculumVersion, CurriculumVersion.id == CurriculumSubject.curriculum_version_id)
            .filter(CurriculumVersion.program_id == program_id, CurriculumSubject.code_key == key,
                    CurriculumSubject.id != s.id).all())
    found, titles = [], [s.description]
    while True:
        more = [r for r in rows if r not in found and any(same_title(r.description, t) for t in titles)]
        if not more:
            return found
        found += more
        titles += [r.description for r in more]


def scored_drafts(curriculum_subject):
    """Draft classes of the current term of this subject (the program's sections) that already have scores:
    [(class, number of students with a score)]."""
    from website.curriculum.service import normalize_code
    from website.grading import classes as C, windows as W
    from website.models import CurriculumVersion
    term = C.current_term()
    if not C.has_id(term):
        return []
    s = curriculum_subject
    program_id = db.session.get(CurriculumVersion, s.curriculum_version_id).program_id
    key = s.code_key or normalize_code(s.subject_code)
    cls = [c for c in W.draft_classes(term) if c.subject is not None and normalize_code(c.subject.subject_code) == key
           and c.section is not None and c.section.program_id == program_id]
    if not cls:
        return []
    recs = C.records(cls, term)
    out = []
    for c in cls:
        rows = [g for g in recs[c.key].values() if g is not None]
        load(rows)
        n = sum(1 for g in rows if any((getattr(g, f, None) or 0) > 0 for f in C.SCORE_FIELDS) or has_score(g))
        if n:
            out.append((c, n))
    return out


def lab_subject_count():
    """How many curriculum subjects are marked With Laboratory (0 before the migration)."""
    if not ready():
        return 0
    return db.session.execute(text("SELECT COUNT(*) FROM subject_grading_types WHERE grading_type = 'lab'")).scalar() or 0
