"""2026-12-I (3.5a): the administrator corrects one student's class record from Student Records.

* The same score columns, the same checks (classes.parse_score / parse_maxes) and the same calculation as the teacher's
  screen. A result is never typed: it is computed with the formula version of that class (windows.version_of), which for a
  submitted class is the version it was submitted with.
* The perfect scores belong to the whole class. Changing one recalculates every student of the class, so it needs its own
  tick, and every record that changes gets its own history row.
* A submitted class and an earlier term can be corrected, only with the confirmation tick. The submission keeps its status,
  date and version: nothing is re-opened, re-submitted or released. `student_grades` (what students see) is not touched.
* A reason is always required. `grade_edit_audit` keeps the values before and after; it is never changed.
* The class state and the score rows are locked in the teacher's order, so an edit and a teacher's save cannot mix. A page
  opened before somebody else's change is refused (`seen`).
"""

import hashlib
import json
from datetime import datetime
from types import SimpleNamespace

from website import db
from website.admin_tools.common import audit
from website.grading import classes as C, formula as F, windows as W
from website.models import (AcademicTerm, ClassTermSetting, FacultyAssignment, Grade, GradeEditAudit, GradeTerm, Subject, User)

FLAG = 'i4_admin_grade_edit'
MIGRATION = '0039_grade_edit_audit'
RESULTS = ('prelim_grade', 'midterm_grade', 'midterm_standing', 'final_term_grade', 'final_grade', 'final_grade_point')
RESULT_LABELS = dict(zip(RESULTS, ('Prelim', 'Midterm', 'Midterm standing', 'Finals', 'Final grade', 'Grade point')))


class EditError(Exception):
    def __init__(self, *messages):
        self.messages = list(messages)
        super().__init__(' '.join(self.messages))


def enabled():
    from website import feature_flags
    from website.schema_guard import migration_applied
    return feature_flags.enabled(FLAG) and migration_applied(MIGRATION) and C.tied()


def find(grade_id):
    """The record with its class and term, or EditError when it cannot be edited safely."""
    g = db.session.get(Grade, grade_id)
    if g is None:
        return None
    link = db.session.get(GradeTerm, grade_id)
    if link is None:
        raise EditError('This older record has no academic term yet. Assign its term first (Grade Submission, records without a term).')
    term = db.session.get(AcademicTerm, link.academic_term_id)
    q = FacultyAssignment.query.filter_by(faculty_id=g.faculty_id, subject_id=g.subject_id)
    rows = (q.filter_by(section_id=link.section_id) if link.section_id else q).order_by(FacultyAssignment.id).all()
    if link.section_id is None and len(rows) > 1:            # an older record: the class whose perfect scores of that term are stored
        stored = {r.faculty_assignment_id for r in ClassTermSetting.query.filter(
            ClassTermSetting.academic_term_id == term.id, ClassTermSetting.faculty_assignment_id.in_([a.id for a in rows]))}
        rows = [a for a in rows if a.id in stored]
        rows = rows if len(rows) == 1 else []
    if not rows:
        raise EditError('The class of this record is not certain, so its perfect scores are not known. Ask the teacher to correct it.')
    now = C.current_term()
    return SimpleNamespace(grade=g, cls=C.wrap(rows[:1], term)[0], term=term, past=not (C.has_id(now) and now.id == term.id))


def stamp(grade, cls, sub):
    """What the administrator is looking at, as a short text: a save from an out-of-date page is refused."""
    state = [[getattr(grade, f) for f in C.SCORE_FIELDS], [cls.maxes.get(m) or 0 for m in C.MAX_FIELDS], sub.status if sub is not None else None]
    return hashlib.sha256(json.dumps(state).encode()).hexdigest()[:24]


def _values(grade, cls):
    return dict({f: getattr(grade, f) for f in C.SCORE_FIELDS + list(RESULTS)}, perfect={m: cls.maxes.get(m) or 0 for m in C.MAX_FIELDS})


def save(actor, grade_id, form):
    """Apply the posted form. Returns (records changed, class label). The caller commits, or rolls back on EditError."""
    reason = (form.get('reason') or '').strip()
    if len(reason) < W.REASON_MIN:
        raise EditError('Give the reason for this correction (at least %d characters).' % W.REASON_MIN)
    found = find(grade_id)
    if found is None:
        raise EditError('This record no longer exists.')
    cls, term = found.cls, found.term
    sub = W.submission(cls, lock=True)
    recs = C.records([cls], term, lock=True)[cls.key]
    C.reload_maxes(cls)                                       # as they are behind the lock
    g = next((x for x in recs.values() if x.id == grade_id), None)
    if g is None:
        raise EditError('This record no longer exists.')
    if form.get('seen') != stamp(g, cls, sub):
        raise EditError('Somebody changed this record or its class since you opened the page. Nothing was saved. Check the values and try again.')
    status = sub.status if sub is not None else W.DRAFT
    if (status == W.SUBMITTED or found.past) and form.get('confirm_locked') != '1':
        raise EditError('Tick the confirmation: this class is %s. Nothing was saved.' % ('submitted' if status == W.SUBMITTED else 'of an earlier term'))
    try:
        maxes = C.parse_maxes(form)
    except C.ClassError as e:
        raise EditError(str(e))
    errors, scores = [], {}
    for f in C.SCORE_FIELDS:
        blank, v = C.parse_score(form.get(f), maxes[C.MAX_OF[f]], C.field_label(f), errors)
        scores[f] = None if blank else v
    if errors:
        raise EditError(*errors[:20])
    new_perfect = any(maxes[m] != (cls.maxes.get(m) or 0) for m in C.MAX_FIELDS)
    before = {x.id: _values(x, cls) for x in recs.values()}
    if new_perfect:
        if form.get('confirm_class') != '1':
            raise EditError('You changed a perfect score. It belongs to the whole class (%d record(s)): tick "for the whole class" to go on. '
                            'Nothing was saved.' % len(recs))
        over = [C.field_label(f) for x in recs.values() if x is not g for f, m in C.MAX_OF.items() if maxes[m] and (getattr(x, f) or 0) > maxes[m]]
        if over:
            raise EditError('A perfect score is lower than a score another student of the class already has (%s). Nothing was saved.'
                            % ', '.join(sorted(set(over))[:5]))
        _save_perfect(cls, maxes, actor.name, found.past)
    for f, v in scores.items():
        setattr(g, f, v)
    version = W.version_of(cls, sub)
    C.recalc(cls, recs.values() if new_perfect else [g], version)
    changed = []
    for x in recs.values():
        after = _values(x, cls)
        mine = {k: v for k, v in after.items() if k != 'perfect'} != {k: v for k, v in before[x.id].items() if k != 'perfect'}
        if mine or (x is g and new_perfect):
            changed.append(x)
            db.session.add(GradeEditAudit(
                grade_id=x.id, student_id=x.student_id, faculty_id=x.faculty_id, subject_id=x.subject_id, academic_term_id=term.id,
                editor_id=actor.user_id, editor_name=actor.name[:150], editor_role=(actor.role or '')[:30], class_status=status,
                cause='scores' if x is g else 'perfect', reason=reason[:500], before_json=json.dumps(before[x.id]), after_json=json.dumps(after),
                created_at=datetime.now()))
    if not changed:
        raise EditError('Nothing changed.')
    audit('grade_admin_edit', actor, {'class': cls.label, 'assignment_id': cls.assignment.id, 'grade_id': g.id, 'records': len(changed),
                                      'perfect_scores': new_perfect, 'class_status': status, 'past_term': found.past, 'reason': reason[:500],
                                      'formula': version.label}, applicant_id=g.student_id, term_id=term.id)
    db.session.flush()
    return len(changed), cls.label


def _save_perfect(cls, maxes, name, past):
    """The perfect scores of the class in ITS term. For an earlier term the assignment row, the starting point of the next
    term, is left alone."""
    if not past:
        C.save_maxes(cls, maxes, name)
        return
    row = db.session.get(ClassTermSetting, (cls.assignment.id, cls.term.id))
    if row is None:
        row = ClassTermSetting(faculty_assignment_id=cls.assignment.id, academic_term_id=cls.term.id, max_scores='{}')
        db.session.add(row)
    row.max_scores, row.updated_by, row.updated_at = json.dumps(maxes), name, datetime.now()
    cls.maxes = dict(maxes)


# ---------------------------------------------------------------------------
# reading
# ---------------------------------------------------------------------------

def records_of(student_id):
    """Every class record of the student (also of other programs and earlier attempts), newest term first. One query."""
    from website.terms import order_key
    rows = (db.session.query(Grade, Subject.subject_code, Subject.subject_title, User.full_name, AcademicTerm)
            .join(Subject, Subject.id == Grade.subject_id).outerjoin(User, User.id == Grade.faculty_id)
            .outerjoin(GradeTerm, GradeTerm.grade_id == Grade.id).outerjoin(AcademicTerm, AcademicTerm.id == GradeTerm.academic_term_id)
            .filter(Grade.student_id == student_id).all())
    out = [{'grade': g, 'code': code, 'title': title, 'teacher': teacher, 'term': term} for g, code, title, teacher, term in rows]
    when = lambda t: (order_key(t.year_name, t.semester) or (0, 0)) if t is not None else (0, 0)
    out.sort(key=lambda r: (when(r['term']), r['grade'].id), reverse=True)
    return out


def history(student_id, limit=30):
    """[{row, code, changes: [(label, before, after)]}], newest first."""
    rows = (db.session.query(GradeEditAudit, Subject.subject_code).outerjoin(Subject, Subject.id == GradeEditAudit.subject_id)
            .filter(GradeEditAudit.student_id == student_id).order_by(GradeEditAudit.created_at.desc(), GradeEditAudit.id.desc()).limit(limit).all())
    show = lambda v: 'blank' if v is None else '%g' % v
    out = []
    for row, code in rows:
        a, b = json.loads(row.before_json), json.loads(row.after_json)
        changes = [(C.field_label(f), show(a.get(f)), show(b.get(f))) for f in C.SCORE_FIELDS if a.get(f) != b.get(f)]
        changes += [(C.field_label(f) + ' perfect score', show(a['perfect'].get(m)), show(b['perfect'].get(m)))
                    for f, m in C.MAX_OF.items() if a['perfect'].get(m) != b['perfect'].get(m)]
        changes += [(RESULT_LABELS[k], show(a.get(k)), show(b.get(k))) for k in RESULTS if a.get(k) != b.get(k)]
        out.append({'row': row, 'code': code or '(deleted subject)', 'changes': changes})
    return out
