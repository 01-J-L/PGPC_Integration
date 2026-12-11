"""Curriculum-aware helpers for section scheduling.

The scheduling screens used to list subjects from the legacy `courses` table.
The registrar now keeps versioned curricula (`curriculum_versions` /
`curriculum_subjects`), and one program can have several active versions at the
same time: new freshmen follow the newest plan while older batches keep theirs.

These helpers let a section pick the curriculum version it is scheduled under
and make the subject dropdowns, conflict checks and semester filters use that
version instead of `courses`.

Two small tables support this without altering the legacy ones:

* `section_curricula`  - the version chosen for a section
* `teaching_load_terms` - the term/version a scheduled class belongs to

`db.create_all()` creates both on startup.
"""

from website import db
from website.curriculum.service import normalize_code
from website.models import (
    Course,
    CurriculumSubject,
    CurriculumVersion,
    Section,
    SectionCurriculum,
    TeachingLoad,
    TeachingLoadTerm,
)

# Archived versions are still schedulable: the cohorts that entered under them
# keep their plan. Drafts are not offered.
SCHEDULABLE_STATUSES = ('active', 'archived')


def find_section(program_id, section_name):
    """Return the `sections` row for a grid URL.

    Section names come in two shapes: the faculty screens use "1A" while the
    admin "Manage Sections" page stores "BSCS 1A". Match both.
    """
    wanted = (section_name or '').strip().lower()
    if not wanted:
        return None
    for section in Section.query.filter_by(program_id=program_id).all():
        name = (section.name or '').strip().lower()
        if name == wanted or name.endswith(' ' + wanted):
            return section
    return None


def program_versions(program_id):
    """Curriculum versions that can be scheduled, default/newest first."""
    return (
        CurriculumVersion.query
        .filter(
            CurriculumVersion.program_id == program_id,
            CurriculumVersion.status.in_(SCHEDULABLE_STATUSES),
        )
        .order_by(
            CurriculumVersion.is_default_for_new.desc(),
            CurriculumVersion.effective_academic_year.desc(),
            CurriculumVersion.id.desc(),
        )
        .all()
    )


def get_section_version(section, program_id, requested_id=None):
    """The curriculum a section uses.

    Order: an explicitly requested version, the saved section choice, the
    program's default-for-new-students version, then the newest schedulable
    version. Returns None when the program has no curricula at all, in which
    case callers keep the legacy course list.
    """
    versions = program_versions(program_id)
    if not versions:
        return None
    by_id = {v.id: v for v in versions}

    if requested_id:
        try:
            requested = by_id.get(int(requested_id))
        except (TypeError, ValueError):
            requested = None
        if requested is not None:
            return requested

    if section is not None:
        link = db.session.get(SectionCurriculum, section.id)
        if link is not None and link.curriculum_version_id in by_id:
            return by_id[link.curriculum_version_id]

    for version in versions:
        if version.is_default_for_new:
            return version
    return versions[0]


def save_section_version(section, version, actor_name=None):
    """Remember which curriculum a section is scheduled under."""
    if section is None or version is None:
        return
    link = db.session.get(SectionCurriculum, section.id)
    if link is None:
        link = SectionCurriculum(section_id=section.id, curriculum_version_id=version.id)
        db.session.add(link)
    elif link.curriculum_version_id != version.id:
        link.curriculum_version_id = version.id
    link.updated_by = actor_name
    db.session.commit()


def subjects_for(version, year_level, semester):
    """Curriculum subjects offered to a section in one term."""
    if version is None or not year_level:
        return []
    return (
        CurriculumSubject.query
        .filter_by(curriculum_version_id=version.id, year_level=year_level, semester=semester)
        .order_by(CurriculumSubject.sort_order, CurriculumSubject.subject_code)
        .all()
    )


def subject_choices(version, year_level, semester, extra_loads=None):
    """(value, label) pairs for the subject dropdowns.

    Values are normalized codes so "GE 101" and "GE101" are the same subject.
    Loads that are already scheduled but are not part of the chosen curriculum
    are kept in the list (marked legacy) so they can still be edited.
    """
    choices = []
    seen = set()
    for subject in subjects_for(version, year_level, semester):
        key = normalize_code(subject.code_key or subject.subject_code)
        if key in seen:
            continue
        seen.add(key)
        choices.append((key, f"{subject.subject_code} - {subject.description}"))

    for load in extra_loads or []:
        key = normalize_code(load.course_code)
        if not key or key in seen:
            continue
        seen.add(key)
        choices.append((key, f"{load.course_code} - {load.course_description or ''} (legacy)"))
    return choices


def find_course(program_id, code):
    """Legacy `courses` row for a code, ignoring spacing/case."""
    key = normalize_code(code)
    if not key:
        return None
    for course in Course.query.filter_by(program_id=program_id).all():
        if normalize_code(course.course_code) == key:
            return course
    return None


def ensure_course(program_id, subject_code, description, units, year_level, semester):
    """Make sure a curriculum subject also exists in the legacy `courses` table.

    Other screens (faculty schedule, analytics, workload) still read `courses`,
    so a subject added to a curriculum after the last import would otherwise be
    invisible to them. Existing rows are never changed.
    """
    course = find_course(program_id, subject_code)
    if course is not None:
        return course
    try:
        units_int = int(round(float(units)))
    except (TypeError, ValueError):
        units_int = 3
    course = Course(
        program_id=program_id,
        course_code=subject_code,
        course_description=description or subject_code,
        units=units_int,
        year=year_level or 1,
        semester=semester or 1,
    )
    db.session.add(course)
    return course


def _from_course(course, curriculum_subject=None):
    return {
        'code': course.course_code,
        'description': course.course_description,
        'units': course.units,
        'year_level': course.year,
        'semester': course.semester,
        'curriculum_subject': curriculum_subject,
        'course': course,
    }


def resolve_subject(version, code, program_id):
    """Find what a posted subject value refers to.

    Returns a dict with the fields needed for a teaching load. The subject is
    looked up in the chosen curriculum first, then in the legacy courses table.
    Older pages and scripts post the numeric `courses.id`, so that is accepted
    too and mapped back to its code.
    """
    raw = (code or '').strip()
    if not raw:
        return None

    # Legacy numeric course id (the dropdown used to post Course.id).
    if raw.isdigit():
        course = db.session.get(Course, int(raw))
        if course is not None:
            return _from_course(course)

    key = normalize_code(raw)
    if not key:
        return None

    if version is not None:
        subject = (
            CurriculumSubject.query
            .filter_by(curriculum_version_id=version.id, code_key=key)
            .first()
        )
        if subject is not None:
            course = ensure_course(program_id, subject.subject_code, subject.description,
                                   subject.units, subject.year_level, subject.semester)
            result = _from_course(course, subject)
            # Keep the curriculum's official spelling and units.
            result['code'] = subject.subject_code
            result['description'] = subject.description
            result['units'] = subject.units
            return result

    course = find_course(program_id, key)
    if course is not None:
        return _from_course(course)
    return None


def set_load_term(load, semester, version):
    """Record the term (and curriculum) of a teaching load."""
    term = db.session.get(TeachingLoadTerm, load.id)
    if term is None:
        term = TeachingLoadTerm(teaching_load_id=load.id, semester=semester)
        db.session.add(term)
    term.semester = semester
    if version is not None:
        term.curriculum_version_id = version.id
    return term


def load_semester(load):
    """The semester a load belongs to (term row first, then its course row)."""
    term = db.session.get(TeachingLoadTerm, load.id)
    if term is not None:
        return term.semester
    course = Course.query.filter_by(course_code=load.course_code).first()
    return course.semester if course else 1


def load_ids_for_semester(semester, program_id=None):
    """IDs of teaching loads that belong to a semester.

    New loads use `teaching_load_terms`; legacy loads (no term row) keep the
    old behaviour and inherit the term of their `courses` row. When
    `program_id` is given only that program's legacy courses are considered.
    """
    try:
        semester = int(semester)
    except (TypeError, ValueError):
        return set()

    explicit = dict(
        db.session.query(TeachingLoadTerm.teaching_load_id, TeachingLoadTerm.semester).all()
    )
    ids = {load_id for load_id, sem in explicit.items() if sem == semester}

    legacy_query = TeachingLoad.query
    if explicit:
        legacy_query = legacy_query.filter(~TeachingLoad.id.in_(list(explicit)))

    course_query = Course.query.filter_by(semester=semester)
    if program_id:
        course_query = course_query.filter_by(program_id=program_id)
    legacy_codes = {normalize_code(course.course_code) for course in course_query.all()}
    if legacy_codes:
        for load in legacy_query.all():
            if normalize_code(load.course_code) in legacy_codes:
                ids.add(load.id)
    return ids


# ---------------------------------------------------------------------------
# 2026-12-H (CR-2): ONE answer to "which semester does this class belong to?"
# ---------------------------------------------------------------------------

def semesters_by_load(loads):
    """{load id: set of semesters, or None when nothing says it}. Three queries for any number of classes.

    `teaching_load_terms` (what the scheduler chose) decides; only a class without such a row falls back to the
    semester(s) of its subject in the legacy `courses` table. Used by registration (Offerings) and by grading, so
    a 1st-semester subject that is opened in the 2nd semester is offered and its teacher sees the class."""
    loads = list(loads)
    if not loads:
        return {}
    q = db.session.query(TeachingLoadTerm.teaching_load_id, TeachingLoadTerm.semester)
    if len(loads) <= 200:                                 # one teacher, not the whole school
        q = q.filter(TeachingLoadTerm.teaching_load_id.in_([l.id for l in loads]))
    explicit = dict(q.all())
    legacy = {}
    if any(l.id not in explicit for l in loads):
        for code, sem in db.session.query(Course.course_code, Course.semester).all():
            legacy.setdefault(normalize_code(code), set()).add(sem)
    return {l.id: ({explicit[l.id]} if l.id in explicit else legacy.get(normalize_code(l.course_code))) for l in loads}


def loads_in_semester(loads, semester):
    """The loads of one semester. A class whose semester is unknown counts for the semester asked (as registration did)."""
    loads = list(loads)
    if semester is None:
        return loads
    sems = semesters_by_load(loads)
    return [l for l in loads if not sems[l.id] or semester in sems[l.id]]


def _labels(program_code, name):
    code, name = (program_code or '').strip().upper(), (name or '').strip().upper()
    return ([name] if name.startswith(code + ' ') else []) + [('%s %s' % (code, name)).strip()]


def section_ids_by_label(labels):
    """sections_by_label() with the ids only, for these schedule labels (a teacher's pages need nothing else)."""
    from website.models import Program
    labels = {(x or '').strip().upper() for x in labels} or {''}
    out, name_, code_ = {}, db.func.upper(db.func.trim(Section.name)), db.func.upper(db.func.trim(db.func.coalesce(Program.program_code, '')))
    for sid, name, code in db.session.query(Section.id, Section.name, Program.program_code).join(Program, Program.id == Section.program_id).filter(
            db.or_(name_.in_(labels), db.func.trim(db.func.concat(code_, ' ', name_)).in_(labels))).order_by(Section.id.desc()):
        for label in _labels(code, name):
            out[label] = sid
    return out


def sections_by_label():
    """{'BSCS 3A': Section}: the label a class is scheduled under. Sections named "3A" and "bscs 3A" both match."""
    from sqlalchemy.orm import joinedload
    out = {}
    for s in Section.query.options(joinedload(Section.program)).order_by(Section.id.desc()).all():
        if s.program is None:
            continue
        for label in _labels(s.program.program_code, s.name):
            out[label] = s
    return out


def find_conflicts(school_year, semester):
    """Saved classes of a term that overlap: the same room, the same section or the same teacher at the same time.

    Conflicts are only refused while a class is added or edited; an import can save them on purpose ("Import the
    conflicting classes too"), and so can older data. This finds them again so the pages can flag them.
    Returns [{'day', 'start', 'end', 'a', 'b', 'reasons': ['Room 3', 'BSCS 1C', 'teacher X']}], drafts included.
    """
    if not school_year or not semester:
        return []
    ids = load_ids_for_semester(semester)
    loads = (TeachingLoad.query.filter(TeachingLoad.school_year == school_year, TeachingLoad.id.in_(ids or [0]))
             .order_by(TeachingLoad.day, TeachingLoad.time_start, TeachingLoad.id).all())
    by_day = {}
    for load in loads:
        if load.day and load.time_start and load.time_end:
            by_day.setdefault(load.day, []).append(load)
    found = []
    for day, items in by_day.items():
        for i, a in enumerate(items):
            for b in items[i + 1:]:
                if b.time_start >= a.time_end:
                    continue
                if not (a.time_start < b.time_end and b.time_start < a.time_end):
                    continue
                reasons = []
                room = (a.room or '').strip()
                if room and room.upper() == (b.room or '').strip().upper():
                    reasons.append(room)
                if (a.section or '').strip().upper() == (b.section or '').strip().upper():
                    reasons.append(a.section)
                if a.user_id and a.user_id == b.user_id:
                    reasons.append('teacher ' + ((a.teacher.full_name or '').strip() if a.teacher else str(a.user_id)))
                if reasons:
                    found.append({'day': day, 'start': max(a.time_start, b.time_start), 'end': min(a.time_end, b.time_end),
                                  'a': a, 'b': b, 'reasons': reasons})
    order = ['Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday', 'Sunday']
    found.sort(key=lambda c: (order.index(c['day']) if c['day'] in order else 9, c['start']))
    return found

