"""2026-12-H (CR-2, CR-6): a class of ONE academic term.

`grades` and `faculty_assignments` have no term. Two side tables add it without touching them:

* `grade_terms`           the term (and section) a `grades` row belongs to
* `class_term_settings`   the perfect scores of a class in a term

Every read and write here is for one term, so scores of last year never reappear and are never
overwritten; a student who retakes a subject gets a new `grades` row and keeps the old one.
Rows from before this release were linked by migration 0035 only where the schedule leaves no doubt;
the others stay exactly as they are and are listed on the Grade Submission page for the administrator.

Until migration 0035 has run (`tied()` is False) everything behaves as before.
"""

import json
from collections import defaultdict
from datetime import datetime
from types import SimpleNamespace

from sqlalchemy import bindparam, text
from sqlalchemy.orm import joinedload

from website import db
from website.curriculum.service import normalize_code
from website.grading import formula as F, labs
from website.models import (AcademicTerm, Applicant, FacultyAssignment, Grade, GradeTerm, ClassTermSetting, Program, RegistrationForm, Section,
                            Subject, TeachingLoad)

MIGRATION = '0035_grade_terms'

SCORE_FIELDS = []                                    # every raw score column of `grades`
MAX_OF = {}                                          # score column -> perfect-score attribute
for _t in ('p', 'm', 'f'):
    for _kind in ('q', 'act'):
        for _i in range(1, 6):
            SCORE_FIELDS.append('%s_%s%d' % (_t, _kind, _i))
            MAX_OF[SCORE_FIELDS[-1]] = '%s_max_%s%d' % (_t, _kind, _i)
    for _f, _m in (('recit', 'r'), ('exam', 'exam')):
        SCORE_FIELDS.append('%s_%s' % (_t, _f))
        MAX_OF[SCORE_FIELDS[-1]] = '%s_max_%s' % (_t, _m)
MAX_FIELDS = list(MAX_OF.values())


class ClassError(Exception):
    pass


def _q(sql, **params):
    stmt = text(sql)
    for k, v in params.items():
        if isinstance(v, (list, tuple, set)):
            stmt = stmt.bindparams(bindparam(k, expanding=True))
            params[k] = list(v) or [0]
    return db.session.execute(stmt, params)


def tied():
    from website.schema_guard import migration_applied
    return migration_applied(MIGRATION)


# ---------------------------------------------------------------------------
# term
# ---------------------------------------------------------------------------

def current_term():
    """The AcademicTerm the faculty side works in, or None: the active term of Enrollment; while none is active, the last one
    (school_year + current_semester). See website/faculty/term.py."""
    from website.faculty import term as faculty_term
    from website.terms import SEMESTER_LABELS, semester_number
    rows = faculty_term.current()
    if rows['term'] is not None:
        return rows['term']
    year, sem = rows['school_year'] or '', semester_number(rows['current_semester'])
    if not year or sem is None:
        return None
    return (AcademicTerm.query.filter_by(year_name=year, semester=SEMESTER_LABELS[sem]).first()
            or SimpleNamespace(id=None, year_name=year, semester=SEMESTER_LABELS[sem]))      # not in academic_terms yet


def has_id(term):
    return term is not None and term.id is not None


def terms_with_records(faculty_id):
    """Terms in which the teacher has linked scores, newest first (for the read-only history)."""
    if not tied():
        return []
    from website.terms import order_key
    rows = db.session.query(AcademicTerm.id, AcademicTerm.year_name, AcademicTerm.semester).filter(AcademicTerm.id.in_(db.session.query(GradeTerm.academic_term_id).filter_by(faculty_id=faculty_id))).all()
    return sorted(rows, key=lambda t: order_key(t.year_name, t.semester) or (0, 0), reverse=True)


# ---------------------------------------------------------------------------
# a class
# ---------------------------------------------------------------------------

class TermClass:
    """A FacultyAssignment in one term. Reads like the assignment; the perfect scores are the term's own."""

    def __init__(self, assignment, term, maxes=None, saved=False, lab_maxes=None):
        self.assignment, self.term = assignment, term
        self.maxes = maxes if maxes is not None else {f: getattr(assignment, f) or 0 for f in MAX_FIELDS}
        self.lab_maxes = lab_maxes if lab_maxes is not None else labs.maxes_from(None)
        self.settings_saved = saved
        self._grading_type = None

    @property
    def grading_type(self):
        """'lecture' or 'lab' (website/grading/labs.py)."""
        if self._grading_type is None:
            self._grading_type = labs.type_of(self.assignment, self.term)
        return self._grading_type

    @property
    def is_lab(self):
        return self.grading_type == labs.LAB

    def __getattr__(self, name):
        if name in ('maxes', 'assignment', 'lab_maxes', '_grading_type'):
            raise AttributeError(name)
        if name in self.__dict__.get('lab_maxes', {}):
            return self.lab_maxes[name]
        if name in self.maxes:
            return self.maxes[name]
        if name[1:] in ('_total_max_q', '_total_max_a'):
            kind = 'q' if name.endswith('q') else 'act'
            return sum(self.maxes['%s_max_%s%d' % (name[0], kind, i)] or 0 for i in range(1, 6))
        return getattr(self.assignment, name)

    @property
    def key(self):
        a = self.assignment
        return (a.faculty_id, a.subject_id, a.section_id)

    @property
    def code_key(self):
        return normalize_code(self.assignment.subject.subject_code)

    @property
    def label(self):
        s = self.assignment.section
        return '%s %s %s' % (self.assignment.subject.subject_code, s.program.program_code if s.program else '', s.name)


def wrap(assignments, term):
    """TermClass for each assignment, with the term's perfect scores (one query)."""
    saved = {}
    if tied() and has_id(term) and assignments:
        for r in ClassTermSetting.query.filter(ClassTermSetting.academic_term_id == term.id,
                                               ClassTermSetting.faculty_assignment_id.in_([a.id for a in assignments])):
            saved[r.faculty_assignment_id] = json.loads(r.max_scores)
    return [TermClass(a, term, {f: int(saved[a.id].get(f) or 0) for f in MAX_FIELDS} if a.id in saved else None, a.id in saved,
                      labs.maxes_from(saved.get(a.id)))
            for a in assignments]


def scheduled(term, faculty_ids=None):
    """The published classes of a term from the section schedule: {(user_id, subject_id, section_id): [loads]}.
    The semester comes from teaching_load_terms first (website/faculty/scheduling.py)."""
    from website.faculty.scheduling import loads_in_semester, section_ids_by_label
    from website.terms import semester_number
    q = TeachingLoad.query.filter_by(is_published=True)
    if faculty_ids is not None:
        q = q.filter(TeachingLoad.user_id.in_(list(faculty_ids) or [0]))
    if term is not None:
        q = q.filter(TeachingLoad.school_year == term.year_name)
    loads = q.order_by(TeachingLoad.course_code, TeachingLoad.section).all()
    if term is not None:
        loads = loads_in_semester(loads, semester_number(term.semester))
    if not loads:
        return {}
    subjects = subject_ids({l.course_code for l in loads})
    sections = section_ids_by_label(l.section for l in loads)
    out = {}
    for l in loads:
        subject, section = subjects.get(normalize_code(l.course_code)), sections.get((l.section or '').strip().upper())
        if subject is not None and section is not None:
            out.setdefault((l.user_id, subject, section), []).append(l)
    return out


def subject_ids(codes):
    """{normalized code: subject id}. 'GE 101' and 'GE101' are the same subject; titles are never compared."""
    keys = {normalize_code(c) for c in codes}
    plain = db.func.upper(db.func.replace(db.func.replace(Subject.subject_code, ' ', ''), '\t', ''))
    out = {}
    for sid, code in db.session.query(Subject.id, Subject.subject_code).filter(plain.in_(keys or {''})).order_by(Subject.id):
        k = normalize_code(code)
        if k in keys and (k not in out or code in codes):            # the oldest row, unless a later one is spelled like the schedule
            out[k] = sid
    return out


def classes_for(faculty_id, term):
    """The teacher's classes of the term. The per-class settings row is created the first time (as before)."""
    if not faculty_id:
        return []
    keys = scheduled(term, [faculty_id])
    have = {}
    for a in (FacultyAssignment.query.filter_by(faculty_id=faculty_id)
              .options(joinedload(FacultyAssignment.subject), joinedload(FacultyAssignment.section).joinedload(Section.program))
              .order_by(FacultyAssignment.id.desc())):
        have[(a.faculty_id, a.subject_id, a.section_id)] = a             # the oldest row of a key wins, as before
    new = [k for k in keys if k not in have]
    for uid, subject_id, section_id in new:
        a = FacultyAssignment(faculty_id=uid, subject_id=subject_id, section_id=section_id)
        db.session.add(a)
        have[(uid, subject_id, section_id)] = a
    if new:
        db.session.commit()
    return wrap([have[k] for k in keys], term)


def past_classes(faculty_id, term):
    """Classes of an earlier term that have linked scores (read-only)."""
    keys = {(r.subject_id, r.section_id) for r in GradeTerm.query.filter_by(faculty_id=faculty_id, academic_term_id=term.id)}
    rows = [a for a in FacultyAssignment.query.filter_by(faculty_id=faculty_id).order_by(FacultyAssignment.id)
            if (a.subject_id, a.section_id) in keys or (a.subject_id, None) in keys]
    return wrap(rows, term)


# ---------------------------------------------------------------------------
# who is in the class, and their scores
# ---------------------------------------------------------------------------

def _placements(term, code_keys):
    """{code_key: {applicant_id: section_id}} of the finalized registration forms of the term."""
    placed = defaultdict(dict)
    if code_keys:
        for code, app, sec in _q("SELECT l.code_key, f.applicant_id, l.section_id FROM registration_form_subjects l "
                                 "JOIN registration_forms f ON f.id = l.registration_form_id WHERE f.academic_term_id = :t "
                                 "AND f.status = 'finalized' AND l.code_key IN :k", t=term.id, k=code_keys):
            placed[code][app] = sec
    return placed


def records(classes, term, lock=False):
    """{class key: {student_id: Grade}} of the term, in two queries whatever the number of classes."""
    out = {c.key: {} for c in classes}
    if not classes:
        return out
    faculty = {c.key[0] for c in classes}
    subjects = {c.key[1] for c in classes}
    q = Grade.query.filter(Grade.faculty_id.in_(faculty), Grade.subject_id.in_(subjects)).order_by(Grade.id)
    if lock:
        q = q.with_for_update().populate_existing()
    if not tied() or not has_id(term):
        for g in q.all():
            for k in out:
                if k[0] == g.faculty_id and k[1] == g.subject_id:
                    out[k][g.student_id] = g
        return out
    if not lock:
        for g, sec in (db.session.query(Grade, GradeTerm.section_id).join(GradeTerm, GradeTerm.grade_id == Grade.id).filter(
                GradeTerm.academic_term_id == term.id, GradeTerm.faculty_id.in_(faculty), GradeTerm.subject_id.in_(subjects),
                Grade.faculty_id.in_(faculty), Grade.subject_id.in_(subjects)).order_by(Grade.id)):
            for k in out:
                if k[0] == g.faculty_id and k[1] == g.subject_id and sec in (None, k[2]):
                    out[k][g.student_id] = g
        return out
    links = {r.grade_id: r for r in GradeTerm.query.filter(GradeTerm.academic_term_id == term.id, GradeTerm.faculty_id.in_(faculty),
                                                           GradeTerm.subject_id.in_(subjects))}
    if not links:
        return out
    for g in q.filter(Grade.id.in_(list(links))).all():
        sec = links[g.id].section_id
        for k in out:
            if k[0] == g.faculty_id and k[1] == g.subject_id and sec in (None, k[2]):
                out[k][g.student_id] = g
    return out


class Roster(list):
    """The students of one class in the order of every list: regular A-Z, then irregular A-Z (2026-12-I, 3.7).
    Reads like the plain list it used to be; `label_before` says where the IRREGULAR line goes."""

    LABEL = 'IRREGULAR'

    def __init__(self, students=(), irregular_ids=()):
        self.irregular_ids = frozenset(irregular_ids)
        super().__init__(sorted(students, key=lambda a: a.applicant_id in self.irregular_ids))      # stable: A-Z stays
        self.first_irregular = next((a.applicant_id for a in self if a.applicant_id in self.irregular_ids), None)

    def label_before(self, student):
        return self.first_irregular is not None and student.applicant_id == self.first_irregular


def is_irregular(section_id, home_section, form, current):
    """Is this student a guest in the class of `section_id`? `form`: (classification, section_id) of the finalized registration
    form of the term, or None.

    Irregular = the registrar classified the student Irregular, or the student's own section is another one (a subject taken
    with another section or program, a back subject, a student added by hand). In an earlier term only the form counts:
    today's section says nothing about last year."""
    if form is not None and form[0] == 'Irregular':
        return True
    # this term's finalized form says where the student belongs; the section on file may still be last year's (a form
    # sets it only when the student has none), which made every returning student look irregular (2026-12)
    home = (form[1] if form and form[1] else home_section) if current else (form[1] if form else None)
    if home is None:
        return current and form is None                  # no section and no form: only adding by hand puts a student here
    return home != section_id


def rosters(classes, term, recs=None, current=True):
    """{class key: Roster of Applicant}: regular students by name, then irregular students by name.

    * a student with a finalized registration form of the term is in the class the FORM says, also when the
      section belongs to another program, and never in the home section's class of that subject;
    * a student without a finalized form is in the class of the home section (as before);
    * a student who already has scores in this class, and whose form does not place the subject elsewhere, stays.

    For an earlier term (current=False) today's home sections mean nothing: only forms and scores count."""
    from website import feature_flags
    recs = recs if recs is not None else records(classes, term)
    flags = feature_flags.enabled_many('h2_offered_subjects', 'i7_roster_regular_first')
    use_forms = has_id(term) and flags['h2_offered_subjects']
    placed = _placements(term, {c.code_key for c in classes}) if use_forms else {}
    ids = {c.key: set() for c in classes}
    home = defaultdict(set)
    if current:
        # the students of the home sections, without those whose finalized form decides
        for app, sec in _q("SELECT a.applicant_id, a.section_id FROM applicants a WHERE a.section_id IN :s" + (
                " AND NOT EXISTS (SELECT 1 FROM registration_forms f WHERE f.applicant_id = a.applicant_id AND f.academic_term_id = :t "
                "AND f.status = 'finalized')" if use_forms else ""), s={c.key[2] for c in classes}, **({'t': term.id} if use_forms else {})):
            home[sec].add(app)
    for c in classes:
        by_form = placed.get(c.code_key, {})
        mine = ids[c.key]
        mine |= home[c.key[2]]
        mine |= {a for a, sec in by_form.items() if sec == c.key[2]}
        mine |= {s for s in recs[c.key] if by_form.get(s, c.key[2]) == c.key[2]}
    everyone = set().union(*ids.values()) if ids else set()
    cols = (Applicant.applicant_id, Applicant.first_name, Applicant.last_name, Applicant.middle_name, Applicant.old_student_id,
            Applicant.control_number, Applicant.section_id, Applicant.application_status, Applicant.program_choice,
            Applicant.student_user_id)
    from sqlalchemy.orm import lazyload, load_only
    q = Applicant.query.options(load_only(*cols), lazyload(Applicant.section)).filter(Applicant.applicant_id.in_(everyone or {0}))
    split, forms = flags['i7_roster_regular_first'], {}
    if split and has_id(term):                           # the same query also brings the student's form of the term
        rows = q.outerjoin(RegistrationForm, db.and_(RegistrationForm.applicant_id == Applicant.applicant_id, RegistrationForm.academic_term_id == term.id,
                                                     RegistrationForm.status == 'finalized')).add_columns(
            RegistrationForm.id, RegistrationForm.classification, RegistrationForm.section_id).all()
        people = {a.applicant_id: a for a, *_ in rows}
        forms = {a.applicant_id: (kind, sec) for a, fid, kind, sec in rows if fid is not None}
    else:
        people = {a.applicant_id: a for a in q}
    name = lambda a: ((a.last_name or '').lower(), (a.first_name or '').lower(), a.applicant_id)
    out = {}
    for k, v in ids.items():
        mine = sorted((people[i] for i in v if i in people), key=name)
        out[k] = Roster(mine, [a.applicant_id for a in mine if is_irregular(k[2], a.section_id, forms.get(a.applicant_id), current)] if split else ())
    return out


def has_score(grade):
    return grade is not None and (any((getattr(grade, f) or 0) > 0 for f in SCORE_FIELDS) or labs.has_score(grade))


# ---------------------------------------------------------------------------
# writing
# ---------------------------------------------------------------------------

def ensure_rows(cls, student_ids, existing):
    """A `grades` row of this class and term for every student; missing ones are created (and linked) in one flush."""
    fid, sid, sec = cls.key
    new = [Grade(student_id=s, subject_id=sid, faculty_id=fid) for s in student_ids if s not in existing]
    if not new:
        return existing
    db.session.add_all(new)
    db.session.flush()
    if tied() and has_id(cls.term):
        now = datetime.now()
        db.session.add_all([GradeTerm(grade_id=g.id, academic_term_id=cls.term.id, student_id=g.student_id, subject_id=sid,
                                      faculty_id=fid, section_id=sec, linked_by='system', linked_at=now) for g in new])
        db.session.flush()
    existing.update({g.student_id: g for g in new})
    return existing


def row_for(cls, student_id, existing):
    return ensure_rows(cls, [student_id], existing)[student_id]


def reload_maxes(cls):
    """The perfect scores as they are NOW. Call it with the score rows locked: a plain read would still see the state from
    before the lock (2026-12-I)."""
    row = None
    if tied() and has_id(cls.term):
        row = (ClassTermSetting.query.filter_by(faculty_assignment_id=cls.assignment.id, academic_term_id=cls.term.id)
               .with_for_update().populate_existing().first())
    if row is None:
        db.session.refresh(cls.assignment, attribute_names=MAX_FIELDS, with_for_update=True)
        cls.maxes = {f: getattr(cls.assignment, f) or 0 for f in MAX_FIELDS}
        cls.lab_maxes = labs.maxes_from(None)
    else:
        saved = json.loads(row.max_scores)
        cls.maxes = {f: int(saved.get(f) or 0) for f in MAX_FIELDS}
        cls.lab_maxes = labs.maxes_from(saved)
    cls.settings_saved = row is not None


def save_maxes(cls, maxes, actor_name, lab_maxes=None):
    """The term's perfect scores; the assignment row keeps the latest values too (it is the starting point of the
    next term, and what the previous version of the program reads). The lab perfect scores live in the term settings only."""
    cls.maxes = {f: maxes[f] for f in MAX_FIELDS if f in maxes}
    if lab_maxes is not None:
        cls.lab_maxes = dict(cls.lab_maxes, **lab_maxes)
    for f, v in cls.maxes.items():
        setattr(cls.assignment, f, v)
    if tied() and has_id(cls.term):
        row = db.session.get(ClassTermSetting, (cls.assignment.id, cls.term.id))
        if row is None:
            row = ClassTermSetting(faculty_assignment_id=cls.assignment.id, academic_term_id=cls.term.id, max_scores='{}')
            db.session.add(row)
        stored = dict(cls.maxes)
        if lab_maxes is not None or any(json.loads(row.max_scores or '{}').get(f) is not None for f in labs.ALL_MAX_FIELDS):
            stored.update(cls.lab_maxes)
        row.max_scores, row.updated_by, row.updated_at = json.dumps(stored), actor_name, datetime.now()
        cls.settings_saved = True


def field_label(field):
    t = {'p': 'Prelim', 'm': 'Midterm', 'f': 'Finals'}[field[0]]
    rest = field[2:]
    for start, name in (('recit', 'Recitation'), ('exam', 'Exam')):
        if rest == start:
            return '%s %s' % (t, name)
    return '%s %s %s' % (t, 'Quiz' if rest[0] == 'q' else 'Activity', rest.lstrip('qact'))


def parse_score(raw, perfect, who, errors):
    """(is_blank, value). Blank = no score yet. Text, negative numbers and scores above the perfect score are errors."""
    if raw is None or str(raw).strip() == '':
        return True, None
    try:
        v = float(str(raw).strip())
        if v != v or v in (float('inf'), float('-inf')):
            raise ValueError
    except (TypeError, ValueError):
        errors.append('%s: "%s" is not a valid number.' % (who, str(raw)[:30]))
        return False, None
    if v < 0:
        errors.append('%s: %g is negative.' % (who, v))
    elif perfect and v > perfect:
        errors.append('%s: %g exceeds max %g.' % (who, v, perfect))
    return False, v


def parse_maxes(form):
    """{max field: int} from the class record form; ClassError when one is not a whole number from 0 to 1000."""
    out, bad = {}, []
    for field, mf in MAX_OF.items():
        raw = (form.get(mf if not mf.endswith('_exam') else mf[:-4] + 'e') or '').strip()
        try:
            v = int(raw) if raw else 0
            if not 0 <= v <= 1000:
                raise ValueError
            out[mf] = v
        except ValueError:
            bad.append('%s perfect score: "%s" is not a whole number from 0 to 1000.' % (field_label(field), raw[:20]))
    if bad:
        raise ClassError(' '.join(bad))
    return out


def recalc(cls, grades, version):
    if F.is_sheet(version.definition) or (F.has_lab(version.definition) and cls.is_lab):   # the 6th Finals activity / lab scores
        labs.load(grades)
    return sum(1 for g in grades if F.apply(version.definition, cls, g))


# ---------------------------------------------------------------------------
# rows whose term is not certain (administrator)
# ---------------------------------------------------------------------------

def unlinked_groups():
    """Scores from before the update without a term: [{faculty_id, teacher, subject_id, code, n}]."""
    if not tied():
        return []
    return [dict(r) for r in _q(
        "SELECT g.faculty_id, u.full_name AS teacher, g.subject_id, s.subject_code AS code, s.subject_title AS title, COUNT(*) AS n "
        "FROM grades g LEFT JOIN grade_terms gt ON gt.grade_id = g.id LEFT JOIN users u ON u.id = g.faculty_id "
        "LEFT JOIN subjects s ON s.id = g.subject_id WHERE gt.grade_id IS NULL "
        "GROUP BY g.faculty_id, u.full_name, g.subject_id, s.subject_code, s.subject_title ORDER BY u.full_name, s.subject_code").mappings()]


def unlinked_count(faculty_id):
    """How many older score rows of this teacher have no term (the note on the teacher's page)."""
    if not tied():
        return 0
    return _q("SELECT COUNT(*) FROM grades g LEFT JOIN grade_terms gt ON gt.grade_id = g.id WHERE gt.grade_id IS NULL AND g.faculty_id = :f",
              f=faculty_id).scalar() or 0


def link_group(actor_name, faculty_id, subject_id, term_id):
    """Say which term these older rows belong to. Adds link rows only; the scores themselves are not touched.
    A student who already has a row for that term in that class is left out (and counted)."""
    term = db.session.get(AcademicTerm, term_id)
    if term is None:
        raise ClassError('Choose the term.')
    have = {(r.student_id) for r in GradeTerm.query.filter_by(faculty_id=faculty_id, subject_id=subject_id, academic_term_id=term_id)}
    rows = (Grade.query.outerjoin(GradeTerm, GradeTerm.grade_id == Grade.id)
            .filter(Grade.faculty_id == faculty_id, Grade.subject_id == subject_id, GradeTerm.grade_id.is_(None))
            .order_by(Grade.id).with_for_update().all())
    done = 0
    for g in rows:
        if g.student_id in have:
            continue
        have.add(g.student_id)
        db.session.add(GradeTerm(grade_id=g.id, academic_term_id=term_id, student_id=g.student_id, subject_id=subject_id,
                                 faculty_id=faculty_id, section_id=None, linked_by=actor_name[:150], linked_at=datetime.now()))
        done += 1
    return done, len(rows) - done


def latest_by_subject(student_id):
    """{subject_id: Grade}: the newest attempt of every subject (a retake has its own row)."""
    from website.terms import order_key
    rows = Grade.query.filter_by(student_id=student_id).order_by(Grade.id).all()
    if not tied():
        return {g.subject_id: g for g in rows}
    order = {gid: order_key(y, s) or (0, 0) for gid, y, s in _q(
        "SELECT gt.grade_id, t.year_name, t.semester FROM grade_terms gt JOIN academic_terms t ON t.id = gt.academic_term_id "
        "WHERE gt.student_id = :s", s=student_id)}
    return {g.subject_id: g for g in sorted(rows, key=lambda g: (order.get(g.id, (0, 0)), g.id))}
