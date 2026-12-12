"""2026-12-H (CR-6): when may a teacher submit, and the state of every class.

A teacher can submit only when the administrator's switch is ON **and** a deadline is set **and** the
server's Manila time is not past the deadline (or the teacher's own extension). `decide()` is that rule;
it is asked again inside the submit transaction with the rows locked, so a page opened before the
deadline cannot submit after it.

Draft scores may be saved at any time in the active term. A submitted class is locked (screen and Excel
import) until the administrator returns it. Submitted grades are not copied to the registrar's
`student_grades`.
"""

import json
from datetime import datetime

from sqlalchemy import text

from website import db
from website.admin_tools.common import audit
from website.grading import classes as C, formula as F, labs as L
from website.models import ClassSubmission, GradeExtension, GradeWindow

FLAG = 'h6_grade_submission'
NOT_STARTED, DRAFT, SUBMITTED, RETURNED = 'not started', 'draft', 'submitted', 'returned'
REASON_MIN = 5


class WindowError(Exception):
    pass


def ready():
    from website.schema_guard import table_exists
    return C.tied() and table_exists('class_submissions')


def enabled():
    from website import feature_flags
    return feature_flags.enabled(FLAG) and ready()


def now():
    from website.timeutil import now_ph
    return now_ph()


def _fmt(d):
    return d.strftime('%b %d, %Y %I:%M %p')


# ---------------------------------------------------------------------------
# the rule (pure)
# ---------------------------------------------------------------------------

def decide(is_open, deadline, extension, at):
    """{'ok', 'until', 'extended', 'reason'}. Exactly at the deadline is still in time; a minute later is not."""
    if not is_open:
        return {'ok': False, 'until': None, 'extended': False, 'reason': 'Grade submission is closed. You can still save draft scores.'}
    if deadline is None:
        return {'ok': False, 'until': None, 'extended': False,
                'reason': 'Grade submission is open but no deadline is set yet, so grades cannot be submitted. Ask the administrator.'}
    until = max(deadline, extension) if extension else deadline
    extended = until > deadline
    if at > until:
        return {'ok': False, 'until': until, 'extended': extended,
                'reason': 'The deadline was %s. Ask the administrator for an extension.' % _fmt(until)}
    return {'ok': True, 'until': until, 'extended': extended, 'reason': None}


def time_left(until, at):
    s = int((until - at).total_seconds())
    if s < 0:
        return 'past'
    d, h, m = s // 86400, s % 86400 // 3600, s % 3600 // 60
    return ('%d day%s %d h' % (d, '' if d == 1 else 's', h)) if d else ('%d h %d min' % (h, m)) if h else '%d min' % m


# ---------------------------------------------------------------------------
# reading
# ---------------------------------------------------------------------------

def window(term_id, lock=False):
    q = GradeWindow.query.filter_by(academic_term_id=term_id)
    return (q.with_for_update(read=True).populate_existing() if lock else q).first()


def extensions(term_id):
    return {e.user_id: e for e in GradeExtension.query.filter_by(academic_term_id=term_id)}


def decision(term_id, user_id, at=None, lock=False):
    w = window(term_id, lock)
    q = GradeExtension.query.filter_by(academic_term_id=term_id, user_id=user_id)
    e = (q.with_for_update(read=True).populate_existing() if lock else q).first()
    return decide(bool(w and w.is_open), w.deadline if w else None, e.until if e else None, at or now())


def submissions(term_id):
    return {s.faculty_assignment_id: s for s in ClassSubmission.query.filter_by(academic_term_id=term_id)} if ready() else {}


def submission(cls, lock=False):
    if not ready() or not C.has_id(cls.term):
        return None
    q = ClassSubmission.query.filter_by(academic_term_id=cls.term.id, faculty_assignment_id=cls.assignment.id)
    return (q.with_for_update().populate_existing() if lock else q).first()


def version_of(cls, sub=None):
    """The formula version of a class: the one it was submitted with, else the teacher's own one, else the one of its term."""
    if sub is not None and sub.status == SUBMITTED and sub.formula_id:
        v = submitted_version(sub.id, sub.formula_id)
        if v is not None:
            return v
    return F.for_term(cls.term, cls.key[0])


def submitted_version(submission_id, formula_id):
    own = submitted_overrides([submission_id]).get(submission_id)
    return (F.override_by_id(own) if own else None) or F.by_id(formula_id)


def submitted_overrides(submission_ids):
    """{class_submissions.id: override id} of classes submitted with a teacher's own formula (3.5b)."""
    if not submission_ids or not F.overrides():                      # nobody ever had one: no query
        return {}
    from website.models import SubmissionFormulaOverride as L
    return dict(db.session.query(L.class_submission_id, L.override_id).filter(L.class_submission_id.in_(list(submission_ids))).all())


def _remember_override(sub, version):
    """The link between a submission and the own formula it used; gone again when the class is submitted with the general one."""
    from website.models import SubmissionFormulaOverride as L
    if not F.overrides():
        return
    row = db.session.get(L, sub.id)
    if version.override_id is None:
        if row is not None:
            db.session.delete(row)
    elif row is None:
        db.session.add(L(class_submission_id=sub.id, override_id=version.override_id))
    else:
        row.override_id = version.override_id


def check_editable(cls):
    """Inside the saving transaction: refuse when the class is submitted (also when a second tab just did it)."""
    sub = submission(cls, lock=True)
    if sub is not None and sub.status == SUBMITTED:
        raise WindowError('This class was submitted on %s and is locked. Ask the administrator to return it first. '
                          'Nothing was saved.' % _fmt(sub.submitted_at))
    return sub


def summary(cls, students, recs):
    """What the teacher confirms: students without a score in a part that has a perfect score, and failing students."""
    irregular = getattr(students, 'irregular_ids', ())
    definition = version_of(cls).definition
    lab = F.has_lab(definition) and cls.is_lab
    if F.is_sheet(definition):
        # the school grading sheet: only its own columns (hidden Q4/Q5 and the like are not asked for)
        from website.grading import school_sheet as X
        fields = X.score_fields(X.kind_of(lab))
        wanted = [(f, C.field_label(f)) for f in fields if f in C.MAX_OF and (cls.maxes.get(C.MAX_OF[f]) or 0) > 0]
        lab_wanted = [(f, L.field_label(f)) for f in fields if f in L.ALL_MAX_OF and L.max_of(cls, L.ALL_MAX_OF[f]) > 0]
        lab = True
    else:
        wanted = [(f, C.field_label(f)) for f in C.SCORE_FIELDS if (cls.maxes.get(C.MAX_OF[f]) or 0) > 0]
        lab_wanted = [(f, L.field_label(f)) for f in L.LAB_FIELDS if L.max_of(cls, L.LAB_MAX_OF[f]) > 0] if lab else []
    if lab:
        L.load(recs.values())
    missing, failing = [], []
    for s in students:
        g = recs.get(s.applicant_id)
        gaps = [label for f, label in wanted if g is None or not (getattr(g, f) or 0)]
        gaps += [label for f, label in lab_wanted if g is None or not (L.scores_of(g).get(f) or 0)]
        wanted_all = len(wanted) + len(lab_wanted)
        if gaps:
            missing.append({'student': s, 'fields': gaps, 'all': len(gaps) == wanted_all, 'irregular': s.applicant_id in irregular})
        point = g.final_grade_point if g is not None else None
        if point is None or point > F.PASSING:
            failing.append({'student': s, 'point': point, 'score': g.final_grade if g is not None else None,
                            'irregular': s.applicant_id in irregular})
    return {'missing': missing, 'failing': failing, 'total': len(students), 'parts': len(wanted) + len(lab_wanted)}


# ---------------------------------------------------------------------------
# the teacher
# ---------------------------------------------------------------------------

def submit(actor, cls):
    """Submit one class. Everything is decided again here, with the window and the class row locked. Caller commits."""
    if not enabled():
        raise WindowError('Grade submission is not in use.')
    if not C.has_id(cls.term):
        raise WindowError('There is no current academic term.')
    # one row per class and term; two tabs cannot both create it
    db.session.execute(text("INSERT IGNORE INTO class_submissions (academic_term_id, faculty_assignment_id, status, submit_count) "
                            "VALUES (:t, :a, :s, 0)"), {'t': cls.term.id, 'a': cls.assignment.id, 's': DRAFT})
    sub = submission(cls, lock=True)
    if sub.status == SUBMITTED:
        raise WindowError('This class was already submitted on %s.' % _fmt(sub.submitted_at))
    at = now()
    d = decision(cls.term.id, actor.user_id, at, lock=True)
    if not d['ok']:
        raise WindowError(d['reason'] + ' Nothing was submitted.')
    recs = C.records([cls], cls.term, lock=True)[cls.key]
    students = C.rosters([cls], cls.term, {cls.key: recs})[cls.key]
    if not students:
        raise WindowError('This class has no student.')
    if not any(C.has_score(recs.get(s.applicant_id)) for s in students):
        raise WindowError('No score has been encoded in this class yet.')
    version = F.for_term(cls.term, cls.key[0])
    C.ensure_rows(cls, [s.applicant_id for s in students], recs)      # a student without any score is submitted as 5.00
    C.recalc(cls, [recs[s.applicant_id] for s in students], version)
    if not cls.settings_saved:
        C.save_maxes(cls, cls.maxes, actor.name)
    before = sub.status
    sub.status, sub.submitted_at, sub.submitted_by, sub.formula_id = SUBMITTED, at, actor.name, version.id or F.for_term(cls.term).id
    _remember_override(sub, version)
    L.remember_submitted(sub, cls.grading_type)          # the sheet (lecture / lab) it is submitted with
    sub.on_extension, sub.submit_count = d['extended'] and at > window(cls.term.id).deadline, (sub.submit_count or 0) + 1
    info = summary(cls, students, recs)
    audit('grades_submit', actor, {'class': cls.label, 'assignment_id': cls.assignment.id, 'before': before, 'after': SUBMITTED,
                                   'students': info['total'], 'missing': len(info['missing']), 'failing': len(info['failing']),
                                   'formula_version': version.number, 'own_formula': bool(version.override_id), 'on_extension': bool(sub.on_extension),
                                   'grading_sheet': cls.grading_type}, term_id=cls.term.id)
    db.session.flush()
    return sub


# ---------------------------------------------------------------------------
# the administrator
# ---------------------------------------------------------------------------

def _reason(value):
    value = (value or '').strip()
    if len(value) < REASON_MIN:
        raise WindowError('Give a reason (at least %d characters).' % REASON_MIN)
    return value[:500]


def _locked_window(term_id):
    db.session.execute(text("INSERT IGNORE INTO grade_windows (academic_term_id, is_open) VALUES (:t, 0)"), {'t': term_id})
    return GradeWindow.query.filter_by(academic_term_id=term_id).with_for_update().populate_existing().first()


def _stamp(w, actor):
    w.updated_by, w.updated_at = actor.name, now()


def set_open(actor, term_id, on, reason):
    w = _locked_window(term_id)
    if bool(w.is_open) == bool(on):
        raise WindowError('Grade submission is already %s.' % ('open' if on else 'closed'))
    reason = _reason(reason)
    audit('grade_window_switch', actor, {'before': bool(w.is_open), 'after': bool(on), 'deadline': w.deadline, 'reason': reason}, term_id=term_id)
    w.is_open = bool(on)
    _stamp(w, actor)
    return w


def set_deadline(actor, term_id, deadline, reason):
    """Set or extend the deadline for everyone."""
    if deadline is None:
        raise WindowError('Enter the deadline date and time.')
    reason = _reason(reason)
    w = _locked_window(term_id)
    if w.deadline == deadline:
        raise WindowError('That is already the deadline.')
    audit('grade_window_deadline', actor, {'before': w.deadline, 'after': deadline, 'reason': reason}, term_id=term_id)
    w.deadline = deadline
    _stamp(w, actor)
    return w


# Who may get a personal extension: teachers and program chairs. Deans are left out.
EXTENDABLE_ROLES = ('faculty', 'program_chair')


def extend_teacher(actor, term_id, user_id, until, reason):
    from website.faculty import permissions as P
    from website.models import User
    reason = _reason(reason)
    w = _locked_window(term_id)
    if w.deadline is None:
        raise WindowError('Set the deadline for everyone first.')
    if until is None or until <= w.deadline:
        raise WindowError('The extension must be later than the deadline of %s.' % _fmt(w.deadline))
    u = db.session.get(User, user_id)
    if u is None or u.system != 'faculty' or u.role not in P.TEACHING_ROLES:
        raise WindowError('Choose the teacher.')
    if u.role not in EXTENDABLE_ROLES:
        raise WindowError('%s is a dean: extensions are for teachers and program chairs only.' % u.full_name)
    e = GradeExtension.query.filter_by(academic_term_id=term_id, user_id=user_id).with_for_update().first()
    before = e.until if e else None
    if e is None:
        e = GradeExtension(academic_term_id=term_id, user_id=user_id)
        db.session.add(e)
    e.until, e.reason, e.created_by, e.created_at = until, reason, actor.name, now()
    audit('grade_window_extension', actor, {'teacher': u.full_name, 'user_id': user_id, 'before': before, 'after': until,
                                            'reason': reason}, term_id=term_id)
    return e, u


def extend_teachers(actor, term_id, user_ids, until, reason):
    """The same extension for several teachers at once: all of them or none (one transaction)."""
    ids = list(dict.fromkeys(i for i in user_ids if i))
    if not ids:
        raise WindowError('Choose at least one teacher.')
    return [extend_teacher(actor, term_id, i, until, reason) for i in ids]


def give_back(actor, term_id, assignment_id, reason):
    """Return a submitted class to the teacher. The window or an extension must be open to submit it again."""
    reason = _reason(reason)
    sub = (ClassSubmission.query.filter_by(academic_term_id=term_id, faculty_assignment_id=assignment_id)
           .with_for_update().populate_existing().first())
    if sub is None or sub.status != SUBMITTED:
        raise WindowError('This class is not submitted (any more). Nothing was changed.')
    audit('grades_return', actor, {'assignment_id': assignment_id, 'before': SUBMITTED, 'after': RETURNED, 'reason': reason,
                                   'submitted_at': sub.submitted_at, 'submitted_by': sub.submitted_by}, term_id=term_id)
    sub.status, sub.returned_by, sub.returned_at, sub.return_reason = RETURNED, actor.name, now(), reason
    return sub


# ---------------------------------------------------------------------------
# progress of every class
# ---------------------------------------------------------------------------

def progress(term, in_scope=lambda section: True):
    """One row per scheduled class of the term (a fixed number of queries). Classes a teacher never opened are there too."""
    from sqlalchemy.orm import joinedload
    from website.models import FacultyAssignment, Section, Subject, User
    keys = C.scheduled(term)
    if not keys:
        return []
    sections = {s.id: s for s in Section.query.options(joinedload(Section.program)).filter(Section.id.in_({k[2] for k in keys}))}
    keys = [k for k in keys if in_scope(sections[k[2]])]
    if not keys:
        return []
    users = {u.id: u for u in User.query.filter(User.id.in_({k[0] for k in keys}))}
    subjects = {s.id: s for s in Subject.query.filter(Subject.id.in_({k[1] for k in keys}))}
    have = {}
    for a in FacultyAssignment.query.filter(FacultyAssignment.faculty_id.in_(users)).order_by(FacultyAssignment.id.desc()):
        have[(a.faculty_id, a.subject_id, a.section_id)] = a
    rows = []
    opened = C.wrap([have[k] for k in keys if k in have], term)
    recs = C.records(opened, term)
    lists = C.rosters(opened, term, recs)
    subs, ext, w, at = submissions(term.id), extensions(term.id), window(term.id), now()
    by_key = {c.key: c for c in opened}
    for k in keys:
        c = by_key.get(k)
        sub = subs.get(c.assignment.id) if c else None
        students = lists.get(k, [])
        scored = sum(1 for s in students if C.has_score(recs[k].get(s.applicant_id))) if c else 0
        state = sub.status if sub is not None and sub.status in (SUBMITTED, RETURNED) else DRAFT if scored else NOT_STARTED
        e = ext.get(k[0])
        d = decide(bool(w and w.is_open), w.deadline if w else None, e.until if e else None, at)
        until = max([x for x in (w.deadline if w else None, e.until if e else None) if x], default=None)
        rows.append({'key': k, 'assignment_id': c.assignment.id if c else None, 'teacher': users[k[0]], 'subject': subjects[k[1]],
                     'section': sections[k[2]], 'students': len(students) if c else None, 'scored': scored, 'state': state, 'sub': sub,
                     'late': state != SUBMITTED and until is not None and at > until, 'extension': e, 'may_submit': d['ok']})
    rows.sort(key=lambda r: (r['teacher'].full_name.lower(), r['subject'].subject_code, r['section'].name))
    return rows


def unsubmitted_count(cur, term_id):
    """For the term-change preview (website/terms.py): classes of the term without submitted grades, or None when
    grade submission is not in use."""
    if not enabled():
        return None
    from website.models import AcademicTerm
    term = db.session.get(AcademicTerm, term_id)
    if term is None:
        return None
    n = len(C.scheduled(term))
    done = ClassSubmission.query.filter_by(academic_term_id=term_id, status=SUBMITTED).count()
    return max(0, n - done)


# ---------------------------------------------------------------------------
# a new formula version
# ---------------------------------------------------------------------------

def _concerned(classes, term, faculty_id):
    """The classes a formula change is about: those of the teacher, or (general formula) of everybody without an own formula."""
    if faculty_id is not None:
        return [c for c in classes if c.key[0] == faculty_id]
    return [c for c in classes if F.override_for(term, c.key[0]) is None]


def draft_classes(term, lock=False):
    """Classes of the term that are not submitted and have at least one linked score row."""
    from website.models import FacultyAssignment, GradeTerm
    if not C.tied():
        return []
    keys = {(r.faculty_id, r.subject_id, r.section_id) for r in GradeTerm.query.filter_by(academic_term_id=term.id)}
    locked = {a for a, s in submissions(term.id).items() if s.status == SUBMITTED}
    if lock and ready():
        locked = {s.faculty_assignment_id for s in ClassSubmission.query.filter_by(academic_term_id=term.id)
                  .with_for_update().populate_existing() if s.status == SUBMITTED}
    rows = [a for a in FacultyAssignment.query.filter(FacultyAssignment.faculty_id.in_({k[0] for k in keys} or {0}))
            if (a.faculty_id, a.subject_id, a.section_id) in keys and a.id not in locked]
    return C.wrap(rows, term)


def formula_impact(term, definition, faculty_id=None):
    """(classes, students) of the term whose stored draft results would change with `definition`. Changes nothing."""
    cls = _concerned(draft_classes(term), term, faculty_id)
    recs = C.records(cls, term)
    n_classes = n_students = 0
    for c in cls:
        lab = F.has_lab(definition) and c.is_lab
        if lab:
            L.load(recs[c.key].values())
        n = sum(1 for g in recs[c.key].values()
                if any(getattr(g, k) != v for k, v in F.compute(definition, F.parts_of(c, g, lab, definition), lab).items()))
        n_classes, n_students = n_classes + (1 if n else 0), n_students + n
    return n_classes, n_students


def _check_start(effective_term, current):
    from website.terms import order_key
    if effective_term is None:
        raise WindowError('Choose the term the new formula starts from.')
    start = order_key(effective_term.year_name, effective_term.semester)
    cur_key = order_key(current.year_name, current.semester) if current is not None else None
    if start is None or (cur_key and start < cur_key):
        raise WindowError('The formula can start from the current term or a later one, not from a past term.')


def teachers():
    """Who can have an own formula."""
    from website.faculty import permissions as P
    from website.models import User
    return User.query.filter(User.role.in_(P.TEACHING_ROLES), User.system == 'faculty')


def save_override(actor, faculty_id, definition, effective_term, reason, current):
    """3.5b: the own formula of one teacher from `effective_term` onward; definition None = back to the general formula.
    Only draft classes of that teacher in the current term are recalculated; submitted ones keep their version. Caller commits."""
    from website.models import GradingFormulaOverride, User
    reason = _reason(reason)
    _check_start(effective_term, current)
    teacher = teachers().filter(User.id == faculty_id).with_for_update().populate_existing().first()      # one save per teacher at a time
    if teacher is None:
        raise WindowError('Choose a teacher.')
    F.forget_versions()
    before = F.for_term(effective_term, faculty_id)
    if definition is None and before.override_id is None:
        raise WindowError('%s has no own formula in that term.' % teacher.full_name)
    if definition is not None and F.same(before.definition, definition):
        raise WindowError('Nothing changed: this is already the formula of %s in that term.' % teacher.full_name)
    last = GradingFormulaOverride.query.filter_by(faculty_id=faculty_id).order_by(GradingFormulaOverride.version_no.desc()).first()
    was = F.for_term(current, faculty_id) if current is not None else None
    row = GradingFormulaOverride(faculty_id=faculty_id, version_no=(last.version_no if last else 0) + 1, effective_term_id=effective_term.id,
                                 definition=json.dumps(F.normalized(definition)) if definition is not None else None, reason=reason,
                                 created_by=actor.name, created_at=datetime.now())
    db.session.add(row)
    db.session.flush()
    F.forget_versions()
    changed, now_ = 0, F.for_term(current, faculty_id) if current is not None else None
    if was is not None and (was.id, was.override_id) != (now_.id, now_.override_id):
        cls = _concerned(draft_classes(current, lock=True), current, faculty_id)
        recs = C.records(cls, current, lock=True)
        for c in cls:
            changed += C.recalc(c, recs[c.key].values(), now_)
    audit('grading_formula_teacher', actor, {
        'teacher': teacher.full_name, 'user_id': faculty_id, 'version': row.version_no, 'removed': definition is None,
        'from_term': '%s %s' % (effective_term.year_name, effective_term.semester), 'before': before.definition,
        'after': definition if definition is not None else F.for_term(effective_term).definition, 'reason': reason,
        'drafts_recalculated': changed}, term_id=effective_term.id)
    return row, changed, teacher


def save_formula(actor, definition, effective_term, reason, current):
    """New version from `effective_term` onward. Draft classes of the current term are recalculated when the version
    applies to it; submitted classes are never touched. Caller commits."""
    from website.models import GradingFormula
    reason = _reason(reason)
    _check_start(effective_term, current)
    last = GradingFormula.query.order_by(GradingFormula.id.desc()).with_for_update().first()
    F.forget_versions()
    before = F.for_term(effective_term)
    if F.same(before.definition, definition):
        raise WindowError('Nothing changed: this is already the formula of that term.')
    row = GradingFormula(version_no=(last.version_no if last else 1) + 1, effective_term_id=effective_term.id,
                         definition=json.dumps(F.normalized(definition)), reason=reason, created_by=actor.name, created_at=datetime.now())
    db.session.add(row)
    db.session.flush()
    F.forget_versions()
    changed = 0
    if current is not None and F.for_term(current).id == row.id:
        cls = _concerned(draft_classes(current, lock=True), current, None)
        recs = C.records(cls, current, lock=True)
        for c in cls:
            changed += C.recalc(c, recs[c.key].values(), F.by_id(row.id))
    audit('grading_formula', actor, {'version': row.version_no, 'from_term': '%s %s' % (effective_term.year_name, effective_term.semester),
                                     'before': before.definition, 'after': definition, 'reason': reason, 'drafts_recalculated': changed},
          term_id=effective_term.id)
    return row, changed
