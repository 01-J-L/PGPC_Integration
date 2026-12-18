"""Registration form (REGFORM) rules - Phase 3.

One form per student per academic term. The registrar builds it from the
student's curriculum (Phase 2):

* Regular students: the subjects of their year level and semester are filled
  in automatically; the registrar only assigns sections.
* Irregular students: the registrar adds/removes subjects one by one from the
  whole curriculum. Every addition is checked against the student's academic
  history, prerequisites, the unit limit, section availability/capacity and
  schedule conflicts.

Academic history source (decision pending Q6): the registrar grade record
`student_grades` (what the student portal and the registrar pages show).
Faculty class-record grades (`grades`) that were never posted are NOT counted.

Unit limit (decision pending Q7): the larger of the term's configured
max_units (academic_terms.max_units) and the curriculum load of the student's
own year/semester, so a regular load is never refused.

Already-passed subjects can never be added (no override until Q8 is decided).
Subject prerequisites that are not passed block the subject. Requirements the
system cannot verify (free-text notes, or a subject taken in a term whose
grade is not recorded yet) need an explicit registrar acknowledgement, which
is logged.
"""

import json
import re
from datetime import datetime
from decimal import Decimal

from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from website import db
from website.models import (
    AcademicTerm, Applicant, CurriculumSubject, CurriculumVersion, Program, RegistrationForm,
    RegistrationFormChange, RegistrationFormSubject, Section, TeachingLoad, Course, YEAR_LABELS, SEMESTER_LABELS,
)
from website.curriculum import service as curriculum_service
from website.curriculum.service import normalize_code, term_label, term_order

PASSED_REMARKS = {'PASSED', 'PASS', 'P'}
NOT_PASSED_REMARKS = {'FAILED', 'FAIL', 'F', 'INCOMPLETE', 'INC', 'DROPPED', 'DRP', 'DRP.', 'NO GRADE', 'NG', 'W', 'WITHDRAWN'}
DEFAULT_MAX_UNITS = Decimal('26')
DAY_ABBR = {'monday': 'MON', 'tuesday': 'TUE', 'wednesday': 'WED', 'thursday': 'THU', 'friday': 'FRI',
            'saturday': 'SAT', 'sunday': 'SUN'}


class RegformError(Exception):
    def __init__(self, *messages):
        self.messages = [m for m in messages if m]
        super().__init__('; '.join(self.messages))


class NeedsAcknowledgement(RegformError):
    """The action is allowed only after the registrar acknowledges these points."""


# ---------------------------------------------------------------------------
# small helpers
# ---------------------------------------------------------------------------

def year_level_to_int(value):
    m = re.search(r'(\d)', str(value or ''))
    return int(m.group(1)) if m else None


def semester_to_int(value):
    s = str(value or '').lower()
    if 'summer' in s or 'midyear' in s:
        return 3
    if s.startswith('2') or 'second' in s:
        return 2
    if s.startswith('1') or 'first' in s:
        return 1
    return None


def _log(form_id, action, actor, subject_code=None, details=None):
    db.session.add(RegistrationFormChange(
        registration_form_id=form_id, action=action, subject_code=subject_code,
        details=json.dumps(details, default=str, ensure_ascii=False) if details is not None else None,
        performed_by=actor.name, performed_role=actor.role, performed_at=datetime.now()))


def section_label(section):
    code = section.program.program_code if section.program else ''
    return f"{code} {section.name}".strip()


def fmt_units(value):
    d = Decimal(str(value or 0))
    return str(int(d)) if d == d.to_integral_value() else str(d.quantize(Decimal('0.1')))


def _fmt_time(t):
    return t.strftime('%I:%M').lstrip('0') + t.strftime('%p').lower()[0]


# ---------------------------------------------------------------------------
# context: student, term, curriculum, history
# ---------------------------------------------------------------------------

# ---------------------------------------------------------------------------
# 2026-12-E (CR-1): unit limit
# ---------------------------------------------------------------------------
#
# Precedence (also in docs/REPORT_2026-12_E_CHANGE_REQUESTS_QA.md):
#     1. the Registrar's override on ONE registration form   (registration_forms.max_units, logged)
#     2. the program's Max Units                              (programs.max_units)
#     3. the academic term's Max Units                         (academic_terms.max_units)
#     4. DEFAULT_MAX_UNITS (26)
# and never below the student's regular curriculum load for the term. A form stores its limit
# when it is created, so changing a program or a term never rewrites an existing form.

MAX_UNITS_STEP = Decimal('0.5')


def _positive_decimal(value):
    try:
        d = Decimal(str(value))
    except Exception:
        return None
    return d if d.is_finite() and d > 0 else None


def configured_max_units(program, term):
    """(limit, source) from the program, else the term, else 26. Pure apart from the flag read.
    source is 'program' | 'term' | 'default'."""
    from website import feature_flags
    prog = _positive_decimal(getattr(program, 'max_units', None)) if program is not None else None
    if prog is not None and feature_flags.enabled('cr1_program_max_units'):
        return prog, 'program'
    t = _positive_decimal(getattr(term, 'max_units', None)) if term is not None else None
    if t is not None:
        return t, 'term'
    return DEFAULT_MAX_UNITS, 'default'


def max_units_upper_bound():
    from website import feature_flags
    return _positive_decimal(feature_flags.setting('regform_max_units_upper_bound')) or Decimal('60')


def validate_max_units(value, upper_bound, at_least=Decimal('0'), at_least_label=None, allow_half=True):
    """Pure. A unit limit typed by staff -> Decimal, or RegformError with a clear message.
    numeric, > 0, <= upper_bound, a multiple of 0.5 (or whole when allow_half is False),
    and not below `at_least` (the units already on the form / the regular load)."""
    raw = ('' if value is None else str(value)).strip()
    if not raw:
        raise RegformError('Enter the maximum number of units.')
    try:
        d = Decimal(raw)
    except Exception:
        raise RegformError(f'"{raw[:20]}" is not a number. Enter the maximum units, for example 26 or 27.5.')
    if not d.is_finite() or d <= 0:
        raise RegformError('The maximum units must be greater than 0.')
    if d > upper_bound:
        raise RegformError(f'The maximum units cannot be more than {fmt_units(upper_bound)}.')
    step = MAX_UNITS_STEP if allow_half else Decimal('1')
    if d % step != 0:
        raise RegformError('Use whole or half units (for example 26 or 26.5).' if allow_half
                           else 'Use whole units (for example 26 or 40).')
    if d < at_least:
        raise RegformError(f'The maximum units cannot be below {fmt_units(at_least)}'
                           + (f' ({at_least_label}).' if at_least_label else '.'))
    return d.quantize(Decimal('0.1'))


def has_max_units_override(form):
    return RegistrationFormChange.query.filter_by(registration_form_id=form.id, action='max_units').first() is not None


MAX_UNITS_ROLES = ('registrar', 'admin', 'superadmin')


def set_max_units(form_id, actor, value, reason):
    """Override the unit limit of ONE registration form (Registrar / Admin), with a reason.

    Allowed while the form is a draft, including a finalized form reopened for changes (also
    after check-in, under the existing reopen rules). Logged in registration_form_changes with
    who, when, the old and new value and the reason. Never touches money: the limit only
    decides which subjects may still be added."""
    from website import feature_flags
    if (actor.role or '').strip().lower() not in MAX_UNITS_ROLES:
        raise RegformError('Only the Registrar or an administrator can change the unit limit.')
    if not feature_flags.enabled('cr1_regform_max_units_override'):
        raise RegformError('Changing the unit limit of one form is switched off (System Settings).')
    form = _lock_form(form_id)
    _require_draft(form)
    reason = (reason or '').strip()
    if len(reason) < 3:
        raise RegformError('Give the reason for changing the unit limit.')
    ctx = context_for(form)
    total = Decimal(str(form.total_units or 0))
    floor, label = (total, 'the units already on this form') if total >= ctx.regular_load else \
        (ctx.regular_load, "the student's regular curriculum load")
    new = validate_max_units(value, max_units_upper_bound(), at_least=floor, at_least_label=label)
    before = Decimal(str(form.max_units or 0))
    if new == before:
        raise RegformError(f'The unit limit is already {fmt_units(before)}.')
    form.max_units = new
    _log(form.id, 'max_units', actor, details={'before': before, 'after': new, 'reason': reason,
                                               'computed_limit': ctx.max_units, 'computed_source': ctx.max_units_source})
    db.session.flush()
    return form, before


class Context:
    """Everything needed to build or validate one student's REGFORM for a term."""

    def __init__(self, applicant_id, term_id, curriculum_version_id=None, year_level=None,
                 semester=None, program_id=None):
        self.applicant = db.session.get(Applicant, applicant_id)
        if self.applicant is None:
            raise RegformError('Student application not found.')
        self.term = db.session.get(AcademicTerm, term_id)
        if self.term is None:
            raise RegformError('Academic term not found.')
        self.student_user_id = self.applicant.student_user_id
        title = (self.applicant.program_choice or '').strip()
        # An existing form keeps the program/level it was created with, even when the
        # application was later edited or a newer application picked another program.
        self.program = db.session.get(Program, program_id) if program_id else None
        if self.program is None and title:
            self.program = Program.query.filter(db.func.trim(Program.title) == title).first()
        if self.program is None:
            raise RegformError(f"The student's program '{title or '(none)'}' does not match any program.")
        self.semester = semester if semester is not None else semester_to_int(self.term.semester)
        if self.semester is None:
            raise RegformError(f"Cannot tell the semester of term '{self.term.semester}'.")
        self.year_level = year_level if year_level is not None \
            else year_level_to_int(self.applicant.enrollment_year_level)
        if self.year_level is None:
            # Older applications sometimes only carry the level on the term record.
            row = db.session.execute(text(
                "SELECT year_level FROM student_enrollment_records "
                "WHERE student_user_id = :s AND academic_term_id = :t ORDER BY id DESC LIMIT 1"),
                {'s': self.student_user_id, 't': term_id}).first()
            if row:
                self.year_level = year_level_to_int(row[0])
        if self.year_level is None:
            raise RegformError("The student's year level is not set. Set it on the application first.")
        self.curriculum, self.curriculum_source = None, None
        if curriculum_version_id:
            # An existing form keeps the curriculum it was built from (or last moved to
            # through change_curriculum), independent of later assignment changes.
            version = db.session.get(CurriculumVersion, curriculum_version_id)
            if version is not None:
                self.curriculum, self.curriculum_source = version, 'assigned'
        if self.curriculum is None:
            self.curriculum, self.curriculum_source = curriculum_service.resolve_student_curriculum(
                self.student_user_id, self.program.program_id)
        if self.curriculum is None:
            raise RegformError(f"No curriculum applies to this student: assign one under Curriculum for "
                               f"{self.program.program_code or self.program.program_id}. "
                               f"The program default is not used automatically.")
        self.subjects = self.curriculum.subjects.all()
        self.by_key = {s.code_key: s for s in self.subjects}
        self.history = academic_history(self.student_user_id, exclude_term=self.term)
        self.passed_units = sum((h['units'] for h in self.history.values() if h['status'] == 'passed'), Decimal('0'))
        own_term = [s for s in self.subjects if (s.year_level, s.semester) == (self.year_level, self.semester)]
        self.regular_subjects = own_term
        regular_load = sum((Decimal(s.units) for s in own_term), Decimal('0'))
        self.regular_load = regular_load
        # 2026-12-E (CR-1): program -> term -> 26; never below the regular curriculum load
        configured, self.max_units_source = configured_max_units(self.program, self.term)
        self.max_units = max(configured, regular_load)

    # --- classification -------------------------------------------------
    def back_subjects(self):
        """Curriculum subjects of EARLIER terms that are not passed yet."""
        mine = term_order(self.year_level, self.semester)
        return [s for s in self.subjects
                if term_order(s.year_level, s.semester) < mine and self.history.get(s.code_key, {}).get('status') != 'passed']

    def recorded_terms(self):
        """Curriculum terms (year, semester) in which the student has ANY record."""
        if not hasattr(self, '_recorded_terms'):
            self._recorded_terms = {(s.year_level, s.semester) for s in self.subjects if self.history.get(s.code_key)}
        return self._recorded_terms

    def prerequisite_state(self, cs):
        """History status of a prerequisite subject; 'unrecorded' when the student has no
        record at all for that curriculum term (grades never encoded), 'not_taken' when
        the term has records but not this subject."""
        h = self.history.get(cs.code_key)
        if h:
            return h['status']
        return 'not_taken' if (cs.year_level, cs.semester) in self.recorded_terms() else 'unrecorded'

    def classify_back_subjects(self):
        """2026-11 audit (3.1): split the not-passed earlier subjects by what the record shows.

        * 'deficient'   - failed / incomplete / dropped / taken without a passing grade,
                          or not taken although the student has grades for that term:
                          real evidence of an irregular load.
        * 'in_progress' - on a finalized registration form of an earlier term, grade not
                          posted yet: NOT a deficiency (the student is simply waiting).
        * 'unrecorded'  - no record at all for a curriculum term in which the student has
                          no grades either (typical for existing students whose earlier
                          grades were never encoded, or a newly assigned curriculum):
                          unknown, so it must not make the student Irregular by itself.
        """
        recorded_terms = self.recorded_terms()
        out = {'deficient': [], 'in_progress': [], 'unrecorded': []}
        for s in self.back_subjects():
            h = self.history.get(s.code_key)
            if h is None:
                out['deficient' if (s.year_level, s.semester) in recorded_terms else 'unrecorded'].append(s)
            elif h['status'] == 'in_progress':
                out['in_progress'].append(s)
            else:
                out['deficient'].append(s)
        return out

    def suggested_classification(self):
        """Regular unless the ACTUAL academic record and load justify Irregular
        (2026-11 audit, 3.1). Missing records and grades not yet posted are reported as
        notes for the registrar, never turned into an Irregular classification."""
        reasons, notes = [], []
        groups = self.classify_back_subjects()
        deficient = groups['deficient']
        if deficient:
            reasons.append('Back subject(s) from earlier terms: ' + ', '.join(s.subject_code for s in deficient[:12])
                           + (' ...' if len(deficient) > 12 else ''))
        back_keys = {s.code_key for s in self.back_subjects()}
        unresolved = [h['code'] for k, h in self.history.items()
                      if h['status'] in ('failed', 'incomplete', 'dropped') and k not in back_keys
                      and k in self.by_key]
        if unresolved:
            reasons.append('Failed/incomplete/dropped: ' + ', '.join(unresolved[:12]))
        if not self.regular_subjects:
            reasons.append(f'The curriculum has no subjects for {term_label(self.year_level, self.semester)}.')
        blocked = [cs.subject_code for cs in self.regular_subjects
                   if self.history.get(cs.code_key, {}).get('status') != 'passed'
                   and any(p.kind == 'subject' and p.prerequisite is not None
                           and self.history.get(p.prerequisite.code_key, {}).get('status') in ('failed', 'incomplete', 'dropped')
                           for p in cs.prerequisites)]
        if blocked:
            reasons.append('Prerequisite failed for: ' + ', '.join(blocked[:12]))
        if groups['in_progress']:
            notes.append('%d earlier subject(s) have no grade posted yet' % len(groups['in_progress']))
        if groups['unrecorded']:
            notes.append('%d earlier subject(s) have no record in the system; verify the student\'s grades'
                         % len(groups['unrecorded']))
        if reasons:
            return 'Irregular', '; '.join(reasons + notes)
        if not any(term_order(s.year_level, s.semester) < term_order(self.year_level, self.semester) for s in self.subjects):
            return 'Regular', '; '.join(['First term of the curriculum.'] + notes)
        if notes:
            return 'Regular', 'No failed or missing subject on record (' + '; '.join(notes) + ').'
        return 'Regular', 'Has passed every earlier curriculum subject.'


def academic_history(student_user_id, exclude_term=None):
    """{code_key: {'status','code','units','terms','grade'}} from the registrar grade
    record (student_grades) plus subjects on FINALIZED registration forms of other
    terms that have no grade yet ('in_progress')."""
    rows = db.session.execute(text("""
        SELECT s.subject_code, s.units, sg.grade, sg.remarks, sg.academic_year, sg.semester
        FROM student_grades sg JOIN subjects s ON s.id = sg.subject_id
        WHERE sg.student_user_id = :sid
        ORDER BY sg.academic_year, sg.semester, sg.id
    """), {'sid': student_user_id}).fetchall()
    out = {}
    for code, units, grade, remarks, ay, sem in rows:
        key = normalize_code(code)
        r = (remarks or '').strip().upper()
        if r in PASSED_REMARKS:
            status = 'passed'
        elif r in ('INCOMPLETE', 'INC'):
            status = 'incomplete'
        elif r in ('DROPPED', 'DRP', 'DRP.', 'W', 'WITHDRAWN'):
            status = 'dropped'
        elif r in NOT_PASSED_REMARKS:
            status = 'failed'
        elif grade is not None:
            status = 'passed' if Decimal(grade) <= Decimal('3.0') else 'failed'
        else:
            status = 'no_grade'
        h = out.setdefault(key, {'code': code, 'units': Decimal(units or 0), 'terms': [], 'status': status, 'grade': grade})
        h['terms'].append(f'{ay} {sem}')
        # Rows are in chronological order: the latest attempt wins, except that a
        # pass is never undone by a later non-pass record.
        if h['status'] != 'passed':
            h['status'], h['grade'] = status, grade
    # finalized forms of other terms whose subjects have no grade yet
    q = """SELECT l.code_key, l.subject_code, l.units, t.year_name, t.semester
           FROM registration_form_subjects l JOIN registration_forms f ON f.id = l.registration_form_id
           JOIN academic_terms t ON t.id = f.academic_term_id
           WHERE f.student_user_id = :sid AND f.status = 'finalized'"""
    params = {'sid': student_user_id}
    if exclude_term is not None:
        q += " AND f.academic_term_id <> :tid"
        params['tid'] = exclude_term.id
    for key, code, units, ay, sem in db.session.execute(text(q), params).fetchall():
        if key not in out:
            out[key] = {'code': code, 'units': Decimal(units or 0), 'terms': [f'{ay} {sem}'], 'status': 'in_progress', 'grade': None}
    return out


# ---------------------------------------------------------------------------
# sections & schedules
# ---------------------------------------------------------------------------

def _loads_for_term(term):
    """The term's PUBLISHED classes. A draft class (Automatic Assign / unsaved grid, is_published=False) is
    not a schedule yet: it is not offered, not printed and does not count in the conflict checks of the
    registration form until the scheduler clicks "Save & Notify Faculty"."""
    from sqlalchemy.orm import joinedload
    return TeachingLoad.query.options(joinedload(TeachingLoad.teacher)).filter(
        TeachingLoad.school_year == term.year_name, TeachingLoad.is_published.is_(True)).all()


def _legacy_semester_filter(loads, semester):
    """Before 2026-12-H the semester of a class came only from the legacy `courses` table (flag h2_offered_subjects off)."""
    sems = {}
    for c in Course.query.all():
        sems.setdefault(normalize_code(c.course_code), set()).add(c.semester)
    return [l for l in loads if not sems.get(normalize_code(l.course_code)) or semester in sems[normalize_code(l.course_code)]]


def current_schedules(form):
    """{line id: schedule text or ''} of a form's subjects, read from the PUBLISHED classes now. The pages show this,
    not the copy saved on the line, which may be a draft class's schedule (saved before drafts stopped counting) or an
    older schedule. {} when the term cannot be read (the saved copy is then shown)."""
    from types import SimpleNamespace
    try:
        if form.term is None:
            return {}
        offerings = offerings_for(SimpleNamespace(term=form.term, semester=form.semester))
        return {ln.id: (offerings.schedule_text(ln.code_key, ln.section_id) if ln.section_id else '') for ln in form.lines}
    except Exception as e:                    # showing a form never fails because of this
        print('[WARN] current schedules of form %s: %s' % (getattr(form, 'id', '?'), e))
        return {}


def offerings_for(ctx):
    """The term's class offerings, built once per request (the form page, validation and
    the section lists used to rebuild it - all teaching loads and sections - several times)."""
    try:
        from flask import g, has_app_context
        if has_app_context():
            cache = g.setdefault('_regform_offerings', {})
            key = (getattr(ctx.term, 'id', None), ctx.semester)
            if key not in cache:
                cache[key] = Offerings(ctx.term, ctx.semester)
            return cache[key]
    except RuntimeError:
        pass
    return Offerings(ctx.term, ctx.semester)


class Offerings:
    """Class schedules (teaching_loads) of the term, grouped by subject and section."""

    def __init__(self, term, semester):
        from website import feature_flags
        from website.faculty.scheduling import loads_in_semester, sections_by_label
        self.term = term
        labels = sections_by_label()
        self.by_key = {}         # code_key -> {section_id: [loads]}, of EVERY program
        loads = _loads_for_term(term)
        # the same school year also holds the other semester's classes; 2026-12-H (CR-2): the scheduler's own
        # term row decides, so a 1st-semester subject opened in the 2nd semester is offered
        self.any_program = feature_flags.enabled('h2_offered_subjects')
        for load in (loads_in_semester if self.any_program else _legacy_semester_filter)(loads, semester):
            key = normalize_code(load.course_code)
            sec = labels.get((load.section or '').strip().upper())
            if sec is None:
                continue
            self.by_key.setdefault(key, {}).setdefault(sec.id, []).append(load)
        self.sections = {s.id: s for s in labels.values()}

    def sections_for(self, code_key):
        return [self.sections[sid] for sid in self.by_key.get(code_key, {})]

    def loads(self, code_key, section_id):
        return self.by_key.get(code_key, {}).get(section_id, [])

    def schedule_text(self, code_key, section_id):
        loads = sorted(self.loads(code_key, section_id),
                       key=lambda l: (list(DAY_ABBR).index(l.day.lower()) if l.day and l.day.lower() in DAY_ABBR else 9, l.time_start))
        parts = []
        for l in loads:
            day = DAY_ABBR.get((l.day or '').lower(), (l.day or '')[:3].upper())
            parts.append(f"{day} {_fmt_time(l.time_start)}-{_fmt_time(l.time_end)}" + (f" {l.room}" if l.room else ''))
        return '; '.join(parts)

    def is_offered(self, code_key):
        if not self.any_program:
            return bool(self.by_key.get(code_key))
        return any(self.sections[sid].is_active for sid in self.by_key.get(code_key, {}))

    def teachers(self, code_key, section_id):
        return ', '.join(sorted({l.teacher.full_name for l in self.loads(code_key, section_id) if l.teacher is not None}))

    # --- same subject, not only the same code -----------------------------------------------------
    # The curricula reuse codes for different subjects ("CS 324" Graphics in one BSCS curriculum, "CS324"
    # Programming Languages in another). A class of another section or program is refused for a student's subject
    # only when it is POSITIVELY another subject: its title is the title of a different curriculum subject with
    # that code. The class's title: the subject of its scheduled curriculum (teaching_load_terms.curriculum_version_id),
    # else the description typed on the class. An unknown, abbreviated or code-only title: the code decides.
    def _subject_titles(self):
        if hasattr(self, '_titles'):
            return self._titles
        from sqlalchemy import bindparam
        loads = [l for secs in self.by_key.values() for ls in secs.values() for l in ls]
        self._titles, self._curriculum_titles = {}, {}
        if not loads:
            return self._titles
        for k, d in db.session.execute(text("SELECT code_key, description FROM curriculum_subjects WHERE code_key IN :k")
                                       .bindparams(bindparam('k', expanding=True)), {'k': list(self.by_key)}).fetchall():
            if subject_title_key(d):
                self._curriculum_titles.setdefault(k, set()).add(subject_title_key(d))
        versions = dict(db.session.execute(text(
            "SELECT teaching_load_id, curriculum_version_id FROM teaching_load_terms WHERE curriculum_version_id IS NOT NULL "
            "AND teaching_load_id IN :ids").bindparams(bindparam('ids', expanding=True)), {'ids': [l.id for l in loads]}).fetchall())
        names = {}
        if versions:
            for v, k, d in db.session.execute(text(
                    "SELECT curriculum_version_id, code_key, description FROM curriculum_subjects WHERE curriculum_version_id IN :v")
                    .bindparams(bindparam('v', expanding=True)), {'v': list(set(versions.values()))}).fetchall():
                names.setdefault((v, k), d)
        for l in loads:
            key = normalize_code(l.course_code)
            self._titles[l.id] = subject_title_key(names.get((versions.get(l.id), key)) or l.course_description)
        return self._titles

    def same_subject(self, cs, section_id):
        titles = self._subject_titles()
        mine = subject_title_key(cs.description)
        others = self._curriculum_titles.get(cs.code_key, set()) - {mine}
        seen = {titles.get(l.id) for l in self.loads(cs.code_key, section_id)}
        # refused only when every class of that section is a known OTHER subject of this code
        return not (seen and all(t in others for t in seen))

    def offered_for(self, cs):
        """is_offered() for one curriculum subject: a class with its code that is also the same subject."""
        return any((self.sections[sid].is_active or not self.any_program) and self.same_subject(cs, sid)
                   for sid in self.by_key.get(cs.code_key, {}))


def find_conflicts(lines, offerings):
    """[(code_a, code_b, day)] for lines whose assigned sections meet at the same time."""
    slots = []
    for ln in lines:
        if not ln.section_id:
            continue
        for l in offerings.loads(ln.code_key, ln.section_id):
            slots.append((ln.subject_code, (l.day or '').lower(), l.time_start, l.time_end))
    out = set()
    for i in range(len(slots)):
        for j in range(i + 1, len(slots)):
            a, b = slots[i], slots[j]
            if a[0] != b[0] and a[1] == b[1] and a[2] < b[3] and b[2] < a[3]:
                out.add((min(a[0], b[0]), max(a[0], b[0]), a[1].title()))
    return sorted(out)


def _section_usage(term_id, section_id, code_key, exclude_form_id=None):
    q = """SELECT COUNT(*) FROM registration_form_subjects l JOIN registration_forms f ON f.id = l.registration_form_id
           WHERE f.academic_term_id = :t AND f.status <> 'cancelled' AND l.section_id = :s AND l.code_key = :k"""
    params = {'t': term_id, 's': section_id, 'k': code_key}
    if exclude_form_id:
        q += " AND f.id <> :f"
        params['f'] = exclude_form_id
    return db.session.execute(text(q), params).scalar() or 0


def subject_title_key(title):
    """'Graphics and Visual Computing' == 'graphics & visual  computing.': letters and digits only, any case."""
    return ' '.join(re.sub(r'[^0-9a-z]+', ' ', (title or '').lower().replace('&', ' and ')).split()) or None


def valid_sections(ctx, offerings, cs):
    """Sections a curriculum subject can be taken in this term: any section of any program whose class has the
    same code AND is the same subject (Offerings.same_subject)."""
    offered = [s for s in offerings.sections_for(cs.code_key) if offerings.same_subject(cs, s.id)]
    if offered:
        own = lambda s: (s.program_id != ctx.program.program_id, section_label(s))      # the student's own program first
        return sorted((s for s in offered if s.is_active), key=own)
    # Not scheduled yet: any active section of the student's program for that subject's year level.
    yl = YEAR_LABELS.get(cs.year_level)
    return Section.query.filter_by(program_id=ctx.program.program_id, year_level=yl, is_active=True).order_by(Section.name).all()


def seats_taken(term_id, exclude_form_id=None):
    """{(section_id, code_key): students} on the term's registration forms: one query for the whole page. The same
    count _section_usage() checks, with the section locked, when the subject is saved."""
    return {(s, k): n for s, k, n in db.session.execute(text(
        "SELECT l.section_id, l.code_key, COUNT(*) FROM registration_form_subjects l JOIN registration_forms f "
        "ON f.id = l.registration_form_id WHERE f.academic_term_id = :t AND f.status <> 'cancelled' AND l.section_id IS NOT NULL "
        "AND f.id <> :f GROUP BY l.section_id, l.code_key"), {'t': term_id, 'f': exclude_form_id or 0}).fetchall()}


def section_choice(offerings, section, code_key, taken):
    """One line of the section dropdown: 'BPA 1B · MON 8:00a-11:00a · J. Cruz · 32/40'."""
    n, cap = taken.get((section.id, code_key), 0), int(section.max_students or 0)
    parts = [section_label(section), offerings.schedule_text(code_key, section.id) or 'no schedule yet',
             offerings.teachers(code_key, section.id), '%d/%d' % (n, cap) if cap else '%d' % n]
    full = bool(cap and n >= cap)
    return {'id': section.id, 'label': ' · '.join(p for p in parts if p) + (' (full)' if full else ''), 'full': full, 'seats': (n, cap)}


# ---------------------------------------------------------------------------
# eligibility of one curriculum subject
# ---------------------------------------------------------------------------

def evaluate_subject(ctx, cs, form=None, offerings=None):
    """{'errors': [...], 'acks': [...], 'info': [...]} for adding `cs` to the form."""
    errors, acks, info = [], [], []
    h = ctx.history.get(cs.code_key)
    if h and h['status'] == 'passed':
        errors.append(f"Already passed ({', '.join(h['terms'])}).")
    elif h and h['status'] == 'in_progress':
        acks.append(f"Taken in {', '.join(h['terms'])} and no grade is recorded yet.")
    elif h and h['status'] in ('failed', 'incomplete', 'dropped'):
        info.append(f"Previously {h['status']} ({', '.join(h['terms'])}).")
    if form is not None and any(l.code_key == cs.code_key for l in form.lines):
        errors.append('Already on this registration form.')
    for p in cs.prerequisites:
        if p.kind == 'subject' and p.prerequisite is not None:
            pstate = ctx.prerequisite_state(p.prerequisite)
            if pstate == 'in_progress':
                # 2026-11 audit (3.2): taken last term, grade not posted yet - confirm, do not block
                acks.append(f"Prerequisite {p.prerequisite.subject_code} is in progress (no grade posted yet).")
            elif pstate == 'unrecorded':
                # 2026-11 audit (3.1): no grades of that term are in the system at all
                acks.append(f"Prerequisite {p.prerequisite.subject_code} has no record in the system; verify the student's grades.")
            elif pstate != 'passed':
                errors.append(f"Prerequisite {p.prerequisite.subject_code} not passed ({pstate.replace('_', ' ')}).")
        elif p.kind == 'standing' and p.min_year_level:
            if ctx.year_level < p.min_year_level:
                errors.append(f"Requires {YEAR_LABELS.get(p.min_year_level)} standing (student is {YEAR_LABELS.get(ctx.year_level)}).")
        elif p.kind == 'units' and p.min_units is not None:
            if ctx.passed_units < Decimal(p.min_units):
                errors.append(f"Requires {p.label()} (student has {fmt_units(ctx.passed_units)} passed units).")
        elif p.kind == 'other':
            acks.append(f"Requirement to verify: {p.requirement_text}")
    if cs.year_level > ctx.year_level:
        info.append(f"From {YEAR_LABELS.get(cs.year_level)} of the curriculum (student is {YEAR_LABELS.get(ctx.year_level)}).")
    if cs.semester != ctx.semester:
        info.append(f"Scheduled in the curriculum for {SEMESTER_LABELS.get(cs.semester)}, not this term's semester.")
    if offerings is not None and not offerings.offered_for(cs):
        info.append('No class schedule for this subject in this term yet.')
    return {'errors': errors, 'acks': acks, 'info': info}


# ---------------------------------------------------------------------------
# form lifecycle
# ---------------------------------------------------------------------------

def get_form(student_user_id, term_id, lock=False):
    q = RegistrationForm.query.filter_by(student_user_id=student_user_id, academic_term_id=term_id)
    if lock:
        q = q.with_for_update()
    return q.first()


def _lock_form(form_id):
    f = RegistrationForm.query.filter_by(id=form_id).with_for_update().first()
    if f is None:
        raise RegformError('Registration form not found.')
    return f


def _require_draft(form):
    if form.status == 'finalized':
        raise RegformError('This registration form is finalized. Reopen it to make changes.')
    if form.status == 'cancelled':
        raise RegformError('This registration form is cancelled.')


def _recalc(form):
    form.total_units = sum((Decimal(l.units) for l in form.lines), Decimal('0'))


def _snapshot(form):
    return [{'code': l.subject_code, 'units': l.units, 'section': section_label(l.section) if l.section else None,
             'schedule': l.schedule_text} for l in form.lines]


def _new_line(form, cs, actor, source, section, offerings):
    ln = RegistrationFormSubject(
        curriculum_subject_id=cs.id, subject_code=cs.subject_code, code_key=cs.code_key,
        description=cs.description, units=cs.units, year_level=cs.year_level, semester=cs.semester,
        section_id=section.id if section else None,
        schedule_text=offerings.schedule_text(cs.code_key, section.id) if section else None,
        source=source, added_by=actor.name, added_at=datetime.now())
    # Append through the relationship only (it sets the FK and saves the row).
    # Adding it to the session first would let an autoflush load it into
    # form.lines and the append would list it twice.
    form.lines.append(ln)
    return ln


def _default_section(ctx, offerings, cs, block_section):
    options = valid_sections(ctx, offerings, cs)
    if block_section is not None and any(s.id == block_section.id for s in options):
        return block_section
    if block_section is not None and not offerings.offered_for(cs) and block_section.program_id == ctx.program.program_id:
        return block_section
    return options[0] if len(options) == 1 else None


def create_form(applicant_id, term_id, actor):
    """Create the student's form for the term (or return the existing one)."""
    ctx = Context(applicant_id, term_id)
    existing = get_form(ctx.student_user_id, term_id)
    if existing is not None:
        return existing, ctx, False
    classification, reason = ctx.suggested_classification()
    block = db.session.get(Section, ctx.applicant.section_id) if ctx.applicant.section_id else None
    if block is not None:
        # Round 3 (QA): a continuing student still carries LAST term's section (e.g. 1A while
        # now 2nd Year). It must not become the new form's home section: that form then
        # finalized fine but the check-in refused it.
        from website.sections.year_rules import check_section_for_student
        if check_section_for_student(block, ctx.year_level, ctx.program.program_id):
            block = None
    form = RegistrationForm(
        student_user_id=ctx.student_user_id, applicant_id=ctx.applicant.applicant_id, academic_term_id=term_id,
        curriculum_version_id=ctx.curriculum.id, program_id=ctx.program.program_id, year_level=ctx.year_level,
        semester=ctx.semester, classification=classification, classification_reason=reason[:255],
        status='draft', section_id=block.id if block else None, max_units=ctx.max_units,
        created_by=actor.name, created_at=datetime.now())
    db.session.add(form)
    try:
        db.session.flush()
    except IntegrityError:
        db.session.rollback()   # another registrar created it a moment ago
        return get_form(ctx.student_user_id, term_id), Context(applicant_id, term_id), False
    offerings = offerings_for(ctx)
    added = []
    if classification == 'Regular':
        for cs in ctx.regular_subjects:
            if ctx.history.get(cs.code_key, {}).get('status') == 'passed':
                continue
            _new_line(form, cs, actor, 'curriculum', _default_section(ctx, offerings, cs, block), offerings)
            added.append(cs.subject_code)
    else:
        # Suggest this term's subjects the student is eligible for; the registrar adjusts.
        for cs in ctx.regular_subjects:
            ev = evaluate_subject(ctx, cs, form)
            if not ev['errors'] and not ev['acks']:
                _new_line(form, cs, actor, 'curriculum', _default_section(ctx, offerings, cs, block), offerings)
                added.append(cs.subject_code)
    _recalc(form)
    _log(form.id, 'create', actor, details={'classification': classification, 'reason': reason,
                                            'curriculum': ctx.curriculum.name, 'curriculum_source': ctx.curriculum_source,
                                            'subjects': added, 'max_units': ctx.max_units,
                                            'max_units_source': ctx.max_units_source})
    return form, ctx, True


def context_for(form):
    """Context for an EXISTING form. The form's own program, level, semester and curriculum
    win over whatever the application/assignment says today: a prepared form must stay
    editable/finalizable even after the student's records changed."""
    return Context(form.applicant_id, form.academic_term_id,
                   curriculum_version_id=form.curriculum_version_id, year_level=form.year_level,
                   semester=form.semester, program_id=form.program_id)


def set_classification(form_id, actor, classification, reason):
    form = _lock_form(form_id)
    _require_draft(form)
    if classification not in ('Regular', 'Irregular'):
        raise RegformError('Choose Regular or Irregular.')
    reason = (reason or '').strip()
    if not reason:
        raise RegformError('Give a reason for the classification change.')
    if classification == form.classification:
        if classification == 'Regular':
            rebuild_regular_load(form, actor)      # "Rebuild regular load" on a Regular form
            db.session.flush()
        return form
    before = form.classification
    if classification == 'Regular':
        rebuild_regular_load(form, actor)
    form.classification, form.classification_reason = classification, reason[:255]
    _log(form.id, 'classification', actor, details={'before': before, 'after': classification, 'reason': reason})
    db.session.flush()
    return form


def rebuild_regular_load(form, actor, log=True):
    """Replace the lines by the curriculum subjects of the term (not yet passed).

    2026-11 audit (3.2): switching Irregular -> Regular used to drop every section the
    registrar had chosen, so Finalize stayed disabled ('... has no section') although the
    classification change itself was valid. A subject keeps the section it already had on
    the form when that section still offers it; otherwise the home/block section, the
    student's own section, or the only valid section is used."""
    ctx = context_for(form)
    offerings = offerings_for(ctx)
    old = _snapshot(form)
    kept_sections = {ln.code_key: ln.section for ln in form.lines if ln.section_id}
    for ln in list(form.lines):
        form.lines.remove(ln)
        db.session.delete(ln)
    db.session.flush()
    block = form.section or (db.session.get(Section, ctx.applicant.section_id) if ctx.applicant.section_id else None)
    for cs in ctx.regular_subjects:
        if ctx.history.get(cs.code_key, {}).get('status') == 'passed':
            continue
        prior = kept_sections.get(cs.code_key)
        options = valid_sections(ctx, offerings, cs)
        section = prior if prior is not None and any(o.id == prior.id for o in options) else \
            _default_section(ctx, offerings, cs, block)
        _new_line(form, cs, actor, 'curriculum', section, offerings)
    _recalc(form)
    # the unit limit follows the regular load of the term
    regular_load = sum((Decimal(s.units) for s in ctx.regular_subjects), Decimal('0'))
    if Decimal(form.max_units or 0) < regular_load:
        form.max_units = regular_load
    if log:
        _log(form.id, 'rebuild_regular', actor, details={'before': old, 'after': _snapshot(form)})
    return form


def _remap_lines_to_curriculum(form, ctx):
    """Keep the subjects that also exist in the new curriculum (matching code key).

    Irregular forms may hold back subjects that are not part of the chosen curriculum;
    those lines are removed. A subject's snapshot and section are updated to the new
    curriculum row, and a section that no longer offers the subject is cleared."""
    offerings = offerings_for(ctx)
    kept, removed = [], []
    for ln in list(form.lines):
        cs = ctx.by_key.get(ln.code_key)
        if cs is None:
            removed.append(ln.subject_code)
            form.lines.remove(ln)
            db.session.delete(ln)
            continue
        ln.curriculum_subject_id = cs.id
        ln.subject_code, ln.description, ln.units = cs.subject_code, cs.description, cs.units
        ln.year_level, ln.semester = cs.year_level, cs.semester
        if ln.section_id:
            options = valid_sections(ctx, offerings, cs)
            if any(o.id == ln.section_id for o in options):
                ln.schedule_text = offerings.schedule_text(cs.code_key, ln.section_id)
            else:
                ln.section_id, ln.schedule_text = None, None
        kept.append(cs.subject_code)
    _recalc(form)
    # 2026-12-E (CR-1): a Registrar override is kept (only the regular-load floor applies to it)
    floor = ctx.regular_load if has_max_units_override(form) else ctx.max_units
    if Decimal(form.max_units or 0) < floor:
        form.max_units = floor
    return kept, removed


def change_curriculum(form_id, actor, version_id, reason):
    """Move a draft (including reopened) form to another active curriculum.

    The student's curriculum assignment is changed as well, so later forms and the
    student portal follow the new plan. The subject lines are rebuilt from that
    curriculum: a Regular form gets the regular load of the term, an Irregular form
    keeps every subject that also exists in the new curriculum. Finalized forms are
    refused - they must be reopened first, which is exactly the flow this supports."""
    form = _lock_form(form_id)
    _require_draft(form)
    reason = (reason or '').strip()
    if not reason:
        raise RegformError('Give a reason for changing the curriculum.')
    try:
        version = db.session.get(CurriculumVersion, int(version_id))
    except (TypeError, ValueError):
        version = None
    if version is None:
        raise RegformError('Choose the curriculum to assign.')
    if version.program_id != form.program_id:
        raise RegformError('That curriculum belongs to another program.')
    if version.status != 'active':
        raise RegformError('Students can only be assigned to an active curriculum.')
    if version.id == form.curriculum_version_id:
        raise RegformError('This form already uses that curriculum.')

    before_name = form.curriculum.name
    before_lines = _snapshot(form)
    try:
        curriculum_service.assign_students(version.id, [form.student_user_id], actor, reason=reason)
    except curriculum_service.CurriculumError as e:
        raise RegformError(*e.messages)

    form.curriculum_version_id = version.id
    db.session.flush()
    if form.classification == 'Regular':
        rebuild_regular_load(form, actor, log=False)
        old_codes = [l['code'] for l in before_lines]
        new_codes = [l['code'] for l in _snapshot(form)]
        kept = [c for c in old_codes if c in new_codes]
        removed = [c for c in old_codes if c not in new_codes]
    else:
        kept, removed = _remap_lines_to_curriculum(form, context_for(form))
    db.session.flush()
    _log(form.id, 'curriculum', actor, details={
        'before': before_name, 'after': version.name, 'reason': reason,
        'before_subjects': before_lines, 'after_subjects': _snapshot(form),
        'removed': removed,
    })
    return form, {'kept': kept, 'removed': removed}


def change_year_level(form_id, actor, year_level, reason):
    """Change the year level of a draft (including reopened) form.

    Same rules as change_curriculum: the form must be a draft, a reason is required and the
    change is logged with the subjects before and after. The student's year level on the
    application is updated too (check-in copies it from the finalized form anyway). A Regular
    form is rebuilt with the regular load of the new year and the same semester; an Irregular
    form keeps its chosen subjects. A home section of another year is cleared, since a student
    may only join a section of their own year."""
    from website.sections.year_rules import check_section_for_student
    form = _lock_form(form_id)
    _require_draft(form)
    reason = (reason or '').strip()
    if not reason:
        raise RegformError('Give a reason for changing the year level.')
    try:
        new = int(year_level)
    except (TypeError, ValueError):
        new = None
    top = (form.curriculum.max_year_level if form.curriculum else None) or 4
    if new is None or not 1 <= new <= top:
        raise RegformError(f'Choose a year level from {YEAR_LABELS.get(1)} to {YEAR_LABELS.get(top, top)}.')
    if new == form.year_level:
        raise RegformError(f'This form is already {YEAR_LABELS.get(new)}.')

    before, before_lines = form.year_level, _snapshot(form)
    applicant = db.session.get(Applicant, form.applicant_id)
    before_student = applicant.enrollment_year_level if applicant else None
    form.year_level = new
    cleared = None
    if form.section_id and check_section_for_student(db.session.get(Section, form.section_id), new, form.program_id):
        cleared = section_label(form.section)
        form.section_id = None
        form.section = None
    if applicant is not None:
        applicant.enrollment_year_level = YEAR_LABELS.get(new)
    db.session.flush()
    if form.classification == 'Regular':
        rebuild_regular_load(form, actor, log=False)
    db.session.flush()
    _log(form.id, 'year_level', actor, details={
        'before': YEAR_LABELS.get(before), 'after': YEAR_LABELS.get(new), 'reason': reason,
        'student_year_level_before': before_student, 'home_section_cleared': cleared,
        'before_subjects': before_lines, 'after_subjects': _snapshot(form),
    })
    return form, {'section_cleared': cleared}


def add_subject(form_id, actor, curriculum_subject_id, section_id=None, acknowledge=False, remarks=None):
    form = _lock_form(form_id)
    _require_draft(form)
    if form.classification != 'Irregular':
        raise RegformError('A regular student takes exactly the curriculum subjects of the term. '
                           'Mark the student Irregular (with a reason) to customize the subjects.')
    cs = db.session.get(CurriculumSubject, curriculum_subject_id) if curriculum_subject_id else None
    if cs is None or cs.curriculum_version_id != form.curriculum_version_id:
        raise RegformError("That subject is not part of the student's curriculum.")
    ctx = context_for(form)
    offerings = offerings_for(ctx)
    ev = evaluate_subject(ctx, cs, form, offerings)
    if ev['errors']:
        raise RegformError(f'{cs.subject_code} cannot be added:', *ev['errors'])
    if ev['acks'] and not acknowledge:
        raise NeedsAcknowledgement(f'{cs.subject_code} needs your confirmation:', *ev['acks'])
    new_total = Decimal(form.total_units or 0) + Decimal(cs.units)
    if new_total > Decimal(form.max_units):
        raise RegformError(f'Adding {cs.subject_code} ({fmt_units(cs.units)} units) would bring the load to {fmt_units(new_total)} units; '
                           f'the limit for this student is {fmt_units(Decimal(form.max_units))}.')
    section = _validate_section(ctx, offerings, form, cs, section_id) if section_id else _default_section(ctx, offerings, cs, form.section)
    ln = _new_line(form, cs, actor, 'back_subject' if term_order(cs.year_level, cs.semester) < term_order(form.year_level, form.semester) else 'added',
                   section, offerings)
    ln.remarks = (remarks or '').strip()[:255] or None
    conflicts = find_conflicts(form.lines, offerings)
    if conflicts:
        raise RegformError('Schedule conflict: ' + '; '.join(f'{a} and {b} on {d}' for a, b, d in conflicts))
    _recalc(form)
    _log(form.id, 'add', actor, cs.subject_code, {'units': cs.units, 'section': section_label(section) if section else None,
                                                  'acknowledged': ev['acks'] if acknowledge else [], 'info': ev['info']})
    return ln


def remove_subject(form_id, actor, line_id):
    form = _lock_form(form_id)
    _require_draft(form)
    if form.classification != 'Irregular':
        raise RegformError('Mark the student Irregular (with a reason) to remove curriculum subjects.')
    ln = next((l for l in form.lines if l.id == int(line_id)), None)
    if ln is None:
        raise RegformError('Subject not on this form.')
    snap = {'units': ln.units, 'section': section_label(ln.section) if ln.section else None}
    form.lines.remove(ln)
    db.session.delete(ln)
    _recalc(form)
    _log(form.id, 'remove', actor, ln.subject_code, snap)


def _validate_section(ctx, offerings, form, cs, section_id):
    try:
        sid = int(section_id)
    except (TypeError, ValueError):
        raise RegformError('Choose a section.')
    options = {s.id: s for s in valid_sections(ctx, offerings, cs)}
    if sid not in options:
        raise RegformError(f'That section does not offer {cs.subject_code} this term.')
    # Lock the section row so two registrars cannot both take the last seat.
    sec = Section.query.filter_by(id=sid).with_for_update().first()
    if not sec.is_active:
        raise RegformError(f'Section {section_label(sec)} is inactive.')
    used = _section_usage(form.academic_term_id, sid, cs.code_key, exclude_form_id=form.id)
    if sec.max_students and used >= sec.max_students:
        raise RegformError(f'{section_label(sec)} is full for {cs.subject_code} ({used}/{sec.max_students}).')
    return sec


def assign_section(form_id, actor, line_id, section_id):
    form = _lock_form(form_id)
    _require_draft(form)
    ln = next((l for l in form.lines if l.id == int(line_id)), None)
    if ln is None:
        raise RegformError('Subject not on this form.')
    ctx = context_for(form)
    offerings = offerings_for(ctx)
    before = section_label(ln.section) if ln.section else None
    if section_id in (None, ''):
        ln.section_id, ln.schedule_text = None, None
    else:
        sec = _validate_section(ctx, offerings, form, ln.curriculum_subject, section_id)
        ln.section_id, ln.section = sec.id, sec
        ln.schedule_text = offerings.schedule_text(ln.code_key, sec.id)
    db.session.flush()
    conflicts = find_conflicts(form.lines, offerings)
    if conflicts:
        raise RegformError('Schedule conflict: ' + '; '.join(f'{a} and {b} on {d}' for a, b, d in conflicts))
    _log(form.id, 'section', actor, ln.subject_code, {'before': before, 'after': section_label(ln.section) if ln.section else None})
    return ln


def assign_block_section(form_id, actor, section_id):
    """Set the home section and put every subject it offers into it."""
    form = _lock_form(form_id)
    _require_draft(form)
    ctx = context_for(form)
    offerings = offerings_for(ctx)
    sec = Section.query.filter_by(id=int(section_id), program_id=form.program_id).with_for_update().first() if section_id else None
    if sec is None or not sec.is_active:
        raise RegformError("Choose an active section of the student's program.")
    # 2026-11 audit (4.2): the home section must be of the student's year level
    from website.sections.year_rules import check_section_for_student
    err = check_section_for_student(sec, form.year_level, form.program_id)
    if err:
        raise RegformError(err)
    before = _snapshot(form)
    moved = []
    for ln in form.lines:
        options = {s.id for s in valid_sections(ctx, offerings, ln.curriculum_subject)}
        if sec.id in options:
            used = _section_usage(form.academic_term_id, sec.id, ln.code_key, exclude_form_id=form.id)
            if sec.max_students and used >= sec.max_students:
                raise RegformError(f'{section_label(sec)} is full for {ln.subject_code} ({used}/{sec.max_students}).')
            ln.section_id, ln.section = sec.id, sec
            ln.schedule_text = offerings.schedule_text(ln.code_key, sec.id)
            moved.append(ln.subject_code)
    db.session.flush()
    conflicts = find_conflicts(form.lines, offerings)
    if conflicts:
        raise RegformError('Schedule conflict: ' + '; '.join(f'{a} and {b} on {d}' for a, b, d in conflicts))
    form.section_id, form.section = sec.id, sec
    _log(form.id, 'block_section', actor, details={'section': section_label(sec), 'subjects': moved,
                                                   'before': before})
    return sec, moved


def validate_for_finalize(form, ctx=None):
    ctx = ctx or context_for(form)
    offerings = offerings_for(ctx)
    errors, warnings = [], []
    if not form.lines:
        errors.append('The form has no subjects.')
    if form.section_id:
        # Round 3 (QA): the home section is checked here as well as at check-in
        from website.sections.year_rules import check_section_for_student
        err = check_section_for_student(db.session.get(Section, form.section_id), form.year_level, form.program_id)
        if err:
            errors.append('Home section: ' + err)
    if Decimal(form.total_units or 0) > Decimal(form.max_units):
        errors.append(f'Total units {fmt_units(form.total_units)} exceed the limit of {fmt_units(Decimal(form.max_units))}.')
    for ln in form.lines:
        cs = ln.curriculum_subject
        h = ctx.history.get(cs.code_key)
        if h and h['status'] == 'passed':
            errors.append(f'{ln.subject_code} is already passed.')
        for p in cs.prerequisites:
            if p.kind != 'subject' or p.prerequisite is None:
                continue
            pstatus = ctx.prerequisite_state(p.prerequisite)
            if pstatus == 'in_progress':
                warnings.append(f'{ln.subject_code}: prerequisite {p.prerequisite.subject_code} has no grade posted yet.')
            elif pstatus == 'unrecorded':
                warnings.append(f'{ln.subject_code}: prerequisite {p.prerequisite.subject_code} has no record in the system '
                                f'(verify the student\'s grades).')
            elif pstatus != 'passed':
                errors.append(f'{ln.subject_code}: prerequisite {p.prerequisite.subject_code} is not passed.')
        if not ln.section_id:
            # no class / section for it yet: the form can still be finalized (prints as TBA); choose the section later
            warnings.append(f'{ln.subject_code}: no section yet (prints as TBA). Reopen the form to choose one when '
                            f'the class is scheduled.')
        elif not offerings.loads(ln.code_key, ln.section_id):
            # the student can be enrolled before the schedule is complete: the subject prints as TBA (only published
            # classes count; a draft class is not a schedule yet)
            warnings.append(f'{ln.subject_code}: no class schedule yet in {section_label(ln.section)} (prints as TBA).')
    for a, b, d in find_conflicts(form.lines, offerings):
        errors.append(f'Schedule conflict: {a} and {b} on {d}.')
    if form.classification == 'Regular':
        expected = {s.code_key: s for s in ctx.regular_subjects if ctx.history.get(s.code_key, {}).get('status') != 'passed'}
        listed = {l.code_key: l for l in form.lines}
        missing = [expected[k].subject_code for k in expected if k not in listed]
        extra = [listed[k].subject_code for k in listed if k not in expected]
        if missing or extra:
            errors.append('A regular form must list exactly the curriculum subjects of the term'
                          + (f' (missing: {", ".join(missing)})' if missing else '')
                          + (f' (not in this term\'s curriculum load: {", ".join(extra)})' if extra else '')
                          + '. Use "Rebuild regular load" or mark the student Irregular.')
    return errors, warnings


def finalize(form_id, actor):
    form = _lock_form(form_id)
    _require_draft(form)
    ctx = context_for(form)
    errors, warnings = validate_for_finalize(form, ctx)
    if errors:
        raise RegformError('The form cannot be finalized yet:', *errors)
    # Refresh schedule snapshots so the printed form shows the current timetable.
    offerings = offerings_for(ctx)
    for ln in form.lines:
        ln.schedule_text = offerings.schedule_text(ln.code_key, ln.section_id) or None
    form.status, form.finalized_by, form.finalized_at = 'finalized', actor.name, datetime.now()
    home_set = False
    if form.section_id and not ctx.applicant.section_id:
        ctx.applicant.section_id = form.section_id   # first home section for the student
        home_set = True
    # 2026-12: the OFFICIAL term assessment is no longer generated here. It is generated
    # when the student is officially enrolled (checkin.service.check_in), and the single
    # enrollment down payment is deducted from it there, exactly once. Finalizing only
    # previews which fee rules will apply, so the registrar is warned early.
    from website.finance import service as finance
    rules = [r for r in finance.matching_fee_rules(form) if not finance.is_tuition(r['description'])]
    # 2026-12-C (CR-1): tuition = units x rate per unit (Tuition per Unit)
    tuition = finance.unit_tuition_for_form(form)
    if not tuition['ok']:
        warnings.append('%s. No Tuition Fee will be charged at enrollment until Accounting sets it in '
                        'Tuition per Unit; a down payment stays an advance until then.' % (tuition['message'] or '').rstrip('.'))
    if not rules:
        warnings.append('No fee rule of Accounting matches this student (program/year/semester/residency) apart from '
                        'the tuition; only the tuition will be charged unless Accounting sets up the other fees.')
    # 2026-12-D (F11): re-finalized after a reopen that happened after check-in -> re-assess now
    reassessment = None
    from website.checkin.service import is_checked_in
    if is_checked_in(form.student_user_id, form.academic_term_id):
        db.session.flush()
        reassessment = _reassess_after_checkin(form, actor, warnings)
    _log(form.id, 'finalize', actor, details={'subjects': _snapshot(form), 'total_units': form.total_units,
                                              'reassessment': reassessment,
                                              'warnings': warnings, 'home_section_set': home_set,
                                              'fee_rules_preview': len(rules),
                                              'tuition_preview': tuition['amount'],
                                              'fee_preview_total': sum((finance.money(r['amount']) for r in rules),
                                                                       finance.money(tuition['amount'] or 0))})
    return form, warnings


REOPEN_ROLES = ('admin', 'registrar', 'superadmin')


def reopen(form_id, actor, reason):
    """Reopen a finalized form for changes (Admin / Registrar, reason required).

    2026-12-D (F11): also AFTER check-in. The check-in, payments, receipts and control numbers stay
    untouched; the student is flagged "REGFORM changed after check-in" (regform_post_checkin_changes)
    for Accounting and the Registrar until the form is finalized again, which re-assesses the term."""
    if (actor.role or '').strip().lower() not in REOPEN_ROLES:
        raise RegformError('Only the Registrar or an administrator can reopen a registration form.')
    form = _lock_form(form_id)
    if form.status != 'finalized':
        raise RegformError('Only a finalized form can be reopened.')
    reason = (reason or '').strip()
    if not reason:
        raise RegformError('Give a reason for reopening the form.')
    from website.checkin.service import is_checked_in
    after_checkin = is_checked_in(form.student_user_id, form.academic_term_id)
    flag = None
    if after_checkin:
        flag = _open_post_checkin_flag(form, actor, reason)
    form.status = 'draft'
    _log(form.id, 'reopen_after_checkin' if after_checkin else 'reopen', actor,
         details={'reason': reason, 'subjects': _snapshot(form), 'total_units': form.total_units,
                  'after_checkin': after_checkin, 'flag_id': flag.id if flag is not None else None})
    return form


def _post_checkin_ready():
    from website.schema_guard import table_exists
    return table_exists('regform_post_checkin_changes')


def open_post_checkin_flag(form_id):
    """The unresolved 'REGFORM changed after check-in' flag of a form, or None."""
    if not _post_checkin_ready():
        return None
    from website.models import RegformPostCheckinChange as F
    return F.query.filter_by(registration_form_id=form_id, resolved_at=None).order_by(F.id.desc()).first()


def flagged_student_ids(term_id):
    """{student_user_id} with an unresolved post-check-in change in the term (for list badges)."""
    if not term_id or not _post_checkin_ready():
        return set()
    from website.models import RegformPostCheckinChange as F
    return {r.student_user_id for r in F.query.filter_by(academic_term_id=term_id, resolved_at=None).all()}


def _open_post_checkin_flag(form, actor, reason):
    if not _post_checkin_ready():
        raise RegformError('The student is already checked in. Reopening after check-in needs database migration '
                           '0028 (python scripts/migrate.py apply); until then undo the check-in first.')
    from website.models import EnrollmentAssessment, RegformPostCheckinChange as F
    existing = open_post_checkin_flag(form.id)
    if existing is not None:
        return existing
    ea = EnrollmentAssessment.query.filter_by(student_user_id=form.student_user_id,
                                              academic_term_id=form.academic_term_id).first()
    row = F(registration_form_id=form.id, student_user_id=form.student_user_id, academic_term_id=form.academic_term_id,
            reason=reason[:1000], units_before=form.total_units,
            assessment_before=ea.total_assessment if ea is not None else None,
            reopened_by=actor.name, reopened_role=actor.role, reopened_at=datetime.now())
    db.session.add(row)
    db.session.flush()
    return row


def _reassess_after_checkin(form, actor, warnings):
    """Re-finalized after a post-check-in reopen: re-assess the term with the existing assessment
    logic (unit tuition at the stored rate for the new units, fee rules, Garciano rate, discounts,
    SA rule) and record the difference as an adjustment in finance_audit_log. Payments, receipts
    and control numbers are never touched. Resolves the flag."""
    from website.finance import service as finance
    from website.models import EnrollmentAssessment
    flag = open_post_checkin_flag(form.id)
    ea_before = EnrollmentAssessment.query.filter_by(student_user_id=form.student_user_id,
                                                     academic_term_id=form.academic_term_id).first()
    total_before = finance.money(ea_before.total_assessment) if ea_before is not None else None
    if flag is not None and flag.assessment_before is not None:
        total_before = finance.money(flag.assessment_before)
    ea, rep = finance.generate_for_form(form, actor)
    total_after = finance.money(ea.total_assessment)
    ch = rep.get('tuition_change')
    if ch and ch.get('refused'):
        warnings.append('Tuition not recomputed: ' + ch['refused'])
    diff = total_after - (total_before or finance.money(0))
    finance._audit('regform_reassessment', actor, applicant_id=form.applicant_id, ea_id=ea.id, details={
        'registration_form_id': form.id, 'reason': flag.reason if flag is not None else None,
        'units_before': flag.units_before if flag is not None else None, 'units_after': form.total_units,
        'assessment_before': total_before, 'assessment_after': total_after, 'adjustment': diff,
        'charges_created': rep.get('created'), 'tuition_change': ch,
        'note': 'Registration form changed after check-in; payments, receipts and control numbers unchanged.'})
    if flag is not None:
        flag.units_after, flag.assessment_after = form.total_units, total_after
        flag.resolved_by, flag.resolved_at = actor.name, datetime.now()
    return {'before': total_before, 'after': total_after, 'adjustment': diff}


# ---------------------------------------------------------------------------
# read model for the screen
# ---------------------------------------------------------------------------

def available_subjects(ctx, form):
    """Every curriculum subject not on the form, with its eligibility."""
    offerings = offerings_for(ctx)
    on_form = {l.code_key for l in form.lines}
    taken = seats_taken(form.academic_term_id, form.id)
    rows = []
    for cs in ctx.subjects:
        if cs.code_key in on_form:
            continue
        ev = evaluate_subject(ctx, cs, form, offerings)
        status = 'blocked' if ev['errors'] else ('confirm' if ev['acks'] else 'eligible')
        h = ctx.history.get(cs.code_key)
        options = valid_sections(ctx, offerings, cs)
        rows.append({'subject': cs, 'eval': ev, 'status': status, 'history': h,
                     'sections': [section_choice(offerings, s, cs.code_key, taken) for s in options],
                     'offered': offerings.offered_for(cs),
                     # classes of the same subject and code in OTHER programs (an irregular student may take them)
                     'other_programs': sorted({section_label(sec) for sec in options
                                               if sec.program_id != ctx.program.program_id and offerings.loads(cs.code_key, sec.id)}),
                     'back': term_order(cs.year_level, cs.semester) < term_order(form.year_level, form.semester)})
    # 2026-12-H (CR-2): what can be taken this term comes first
    rows.sort(key=lambda r: (r['status'] == 'blocked', offerings.any_program and not r['offered'], not r['back'], term_order(r['subject'].year_level, r['subject'].semester),
                             r['subject'].sort_order))
    return rows, offerings
