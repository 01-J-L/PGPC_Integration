"""Sections -> Arrange Students: scope, preview, apply and undo (2026-12 enrollment flow, F; 2026-12-H, CR-3).

Who is arranged: students of the program whose year level FOR THE ACTIVE TERM is the chosen one and whose status is
'Eligible for Enrollment' (year = the next level, as the student's own re-enrollment computes it), 'Enrolling' or - since
2026-12-H - 'Enrolled' for the active term. Dropped, Not Enrolled and archived students are never part of it. Left out and
listed with the reason: no account, already has class scores this term, a subject the registrar placed by hand would overlap,
and - unless the box is ticked - checked in or finalized registration form.

Preview saves nothing. Apply recomputes the same plan (same seed) with the section and student rows locked and refuses if
anything changed since the preview (students, sections, capacity or another batch), so a double click or a second staff
member never applies twice. Registration forms follow with the rule of admin_tools/section_transfer (subjects of the old block
section move, subjects placed by hand stay); check-in, assessment, fees and numbers are not touched. Every apply is a batch
(section_assignment_batches / _items / _snapshots) that the latest-first Undo restores exactly, or refuses as a whole.
Callers commit or roll back.

With flag h3_equalize_shuffle off (or migration 0038 missing) the rules of the first version apply: Shuffle and Rank only,
nobody who is Enrolled or checked in.
"""

import hashlib
import json
import random
from datetime import datetime

from sqlalchemy import bindparam, text

from website import db
from website.enrollment_status import ELIGIBLE
from website.models import (AcademicTerm, EnrollmentAuditLog, Program, RegistrationForm, RegistrationFormChange, Section,
                            SectionAssignmentBatch, SectionAssignmentBatchItem, SectionAssignmentSnapshot)
from website.sections import arrange as A
from website.sections.placement import SEAT_STATUSES, expected_year, sync_current_students
from website.sections.year_rules import ordinal, same_year_sections, year_number

STAFF = ('admin', 'registrar')
INCLUDED_STATUSES = (ELIGIBLE, 'Enrolling')
CHUNK = 500


def extended():
    """2026-12-H rules (Equalize, even mix, Enrolled students, exact undo) are in use."""
    from website import feature_flags
    from website.schema_guard import table_exists
    return feature_flags.enabled('h3_equalize_shuffle') and table_exists('section_assignment_snapshots')


def methods():
    return {m: A.METHOD_LABELS[m] for m in A.METHODS if m != A.EQUALIZE or extended()}


def _q(sql, **params):
    stmt = text(sql)
    for k, v in params.items():
        if isinstance(v, (list, tuple, set)):
            stmt = stmt.bindparams(bindparam(k, expanding=True))
    return db.session.execute(stmt, {k: (list(v) if isinstance(v, (tuple, set)) else v) for k, v in params.items()})


def active_term():
    return AcademicTerm.query.filter_by(is_active=True).first()


def _check_actor(actor):
    if (actor.role or '').strip().lower() not in STAFF:
        raise A.ArrangeError('Only the registrar or an administrator can arrange sections.')


def _program(program_id):
    p = db.session.get(Program, program_id) if program_id else None
    if p is None:
        raise A.ArrangeError('Choose a program.')
    return p


def _year(year):
    y = year_number(year)
    if y is None or not 1 <= y <= 5:
        raise A.ArrangeError('Choose a year level.')
    return y


def latest_batch(program_id, year, term_id, lock=False):
    """The latest batch not undone. lock=True: a locking read (latest committed data, see placement.seat_counts)."""
    q = SectionAssignmentBatch.query.filter_by(program_id=program_id, year_level=year, academic_term_id=term_id,
                                               undone_at=None).order_by(SectionAssignmentBatch.id.desc())
    if lock:
        q = q.with_for_update(read=True)
    return q.first()


def history(program_id=None, year=None, term_id=None, limit=30):
    q = SectionAssignmentBatch.query
    if program_id:
        q = q.filter_by(program_id=program_id)
    if year:
        q = q.filter_by(year_level=year)
    if term_id:
        q = q.filter_by(academic_term_id=term_id)
    return q.order_by(SectionAssignmentBatch.id.desc()).limit(limit).all()


def _sections(program_id, y, lock=False):
    sql = ("SELECT id, section_name, section_letter, year_level, max_students, is_active FROM sections "
           "WHERE program_id = :p AND is_active = 1 ORDER BY id")
    if lock:
        sql += " FOR UPDATE"
    rows = [dict(r) for r in _q(sql, p=program_id).mappings().all()]
    return same_year_sections(rows, ordinal(y))


def _forms(users, term_id, lock=False):
    """{student_user_id: RegistrationForm of the term} with the lines, in three queries for the whole group."""
    from sqlalchemy.orm import selectinload
    from website.models import RegistrationFormSubject
    if lock:                              # lock first (id order), then read the fresh rows
        db.session.query(RegistrationForm.id).filter(RegistrationForm.student_user_id.in_(users), RegistrationForm.academic_term_id ==
                                                     term_id).order_by(RegistrationForm.id).with_for_update().all()
    q = RegistrationForm.query.filter(RegistrationForm.student_user_id.in_(users), RegistrationForm.academic_term_id == term_id)
    q = q.options(selectinload(RegistrationForm.lines).joinedload(RegistrationFormSubject.curriculum_subject))
    if lock:
        q = q.populate_existing()
    return {f.student_user_id: f for f in q.all()}


def _checked_in(users, term_id, lock=False):
    """{student_user_id: when} of the active check-ins of the term."""
    return dict(_q("SELECT student_user_id, MAX(checked_in_at) FROM enrollment_checkins WHERE student_user_id IN :u AND academic_term_id = :t "
                   "AND active = 1 GROUP BY student_user_id" + (" LOCK IN SHARE MODE" if lock else ""), u=users or [0], t=term_id).fetchall())


def _with_scores(applicant_ids, term_id, lock=False):
    """Applicants who already have a class score this term. Rows linked by migration 0035 hold 0 for 'blank', newer ones NULL."""
    from website.grading.classes import SCORE_FIELDS, tied
    if not tied() or not applicant_ids:
        return set()
    any_score = ' OR '.join('g.%s > 0' % c for c in SCORE_FIELDS)
    not_blank = ' OR '.join('g.%s IS NOT NULL' % c for c in SCORE_FIELDS)
    return {r[0] for r in _q("SELECT DISTINCT gt.student_id FROM grade_terms gt JOIN grades g ON g.id = gt.grade_id WHERE "
                             "gt.academic_term_id = :t AND gt.student_id IN :ids AND ((%s) OR (gt.linked_by <> 'migration 0035' AND (%s)))"
                             % (any_score, not_blank) + (" LOCK IN SHARE MODE" if lock else ""), t=term_id, ids=applicant_ids).fetchall()}


def _hand_placed_conflict(form, sections):
    """'2B' when a subject the registrar placed by hand would overlap the class schedule of that section, else None."""
    if form is None or all(ln.section_id in (None, form.section_id) for ln in form.lines):
        return None
    offerings = _offerings(form)
    for s in sections:
        if _conflicts(form, db.session.get(Section, s['id']), offerings):
            return s['section_name']
    return None


def _offerings(form):
    from types import SimpleNamespace
    from website.registration.service import offerings_for
    return offerings_for(SimpleNamespace(term=form.term, semester=form.semester))


def _conflicts(form, target, offerings):
    from types import SimpleNamespace
    from website.admin_tools.section_transfer import lines_to_move
    from website.registration.service import find_conflicts
    move, stay = lines_to_move(form, target, offerings)
    return find_conflicts([SimpleNamespace(subject_code=l.subject_code, code_key=l.code_key, section_id=target.id) for l in move]
                          + list(stay), offerings)


def scope(program_id, year, include_finalized=False, lock=False):
    """Sections, included students (with the reason others are left out) for program/year/active term.
    include_finalized: 2026-12-H it covers checked-in students too (one clearly labelled box)."""
    new = extended()
    term = active_term()
    if term is None:
        raise A.ArrangeError('There is no active academic term.')
    prog = _program(program_id)
    y = _year(year)
    sections = _sections(prog.id, y, lock=lock)
    lock_sql = ' ORDER BY a.applicant_id FOR UPDATE' if lock else ' ORDER BY a.last_name, a.first_name, a.applicant_id'
    rows = [dict(r) for r in _q(
        "SELECT a.applicant_id, a.student_user_id, a.first_name, a.middle_name, a.last_name, a.application_status, a.enrollment_year_level, "
        "a.enrollment_semester, a.academic_year, a.section_id, a.program_choice, a.is_section_permanent FROM applicants a "
        "WHERE TRIM(a.program_choice) = TRIM(:t) AND a.application_status IN :st" + lock_sql,
        t=prog.title, st=INCLUDED_STATUSES + (('Enrolled',) if new else ())).mappings().all()]
    mine = []
    for r in rows:
        if r['application_status'] == ELIGIBLE:
            yr = expected_year(r, term)
        else:
            if (r['academic_year'] or '').strip() != term.year_name or (r['enrollment_semester'] or '').strip() != term.semester:
                continue                                   # enrolling / enrolled for another term: not part of this scope
            yr = r['enrollment_year_level']
        if year_number(yr) == y:
            mine.append(r)
    users = [r['student_user_id'] for r in mine if r['student_user_id']] or [0]
    checkins, forms = _checked_in(users, term.id, lock), _forms(users, term.id, lock)
    archived, scored = set(), set()
    if new:
        from website.schema_guard import table_exists
        if table_exists('archived_students'):
            archived = {r[0] for r in _q("SELECT student_user_id FROM archived_students WHERE restored_at IS NULL AND student_user_id IN :u",
                                         u=users).fetchall()}
        scored = _with_scores([r['applicant_id'] for r in mine], term.id, lock)
    included, excluded = [], []
    for r in mine:
        u = r['student_user_id']
        form = forms.get(u)
        final = form is not None and form.status == 'finalized'
        r['form'] = form if (form is not None and form.status != 'cancelled') else None
        r['finalized_form_id'] = form.id if final else None
        r['checked_in'] = u in checkins
        if not u:
            reason = 'no account'
        elif u in archived:
            reason = 'archived'
        elif r['checked_in'] and not (new and include_finalized):
            reason = 'checked in'
        elif final and not include_finalized:
            reason = 'regform finalized'
        elif r['applicant_id'] in scored:
            reason = 'already has class scores this term'
        else:
            clash = _hand_placed_conflict(r['form'], sections) if new else None
            reason = 'a subject placed by hand overlaps the schedule of %s' % clash if clash else None
        (excluded if reason else included).append(dict(r, reason=reason))
    inc_ids = [r['applicant_id'] for r in included]
    taken = {}
    if sections:
        for sid, n in _q("SELECT section_id, COUNT(*) FROM applicants WHERE section_id IN :ids AND application_status IN :st "
                         "AND applicant_id NOT IN :inc GROUP BY section_id" + (" LOCK IN SHARE MODE" if lock else ""),
                         ids=[s['id'] for s in sections], st=SEAT_STATUSES, inc=inc_ids or [0]).fetchall():
            taken[int(sid)] = int(n)
    secs = [{'id': s['id'], 'name': s['section_name'], 'letter': (s['section_letter'] or '').upper(),
             'max': int(s['max_students'] or 0), 'staying': taken.get(s['id'], 0),
             'room': max(0, int(s['max_students'] or 0) - taken.get(s['id'], 0))} for s in sections]
    last = latest_batch(prog.id, y, term.id, lock=lock)
    return {'term': term, 'program': prog, 'year': y, 'sections': secs, 'included': included, 'excluded': excluded,
            'last_batch_id': last.id if last else 0, 'extended': new,
            'tickable': sum(1 for r in excluded if r['reason'] in ('checked in', 'regform finalized'))}


def _gwa(student_user_id, term):
    """GWA of the most recent COMPLETED term (not the active one), from the grade module's own
    computation (auth._prepare_print_transcript: unit-weighted, numeric grades > 0). None if none."""
    from website.auth import _prepare_print_transcript
    from website.sections.progression import sem_code
    _, transcript = _prepare_print_transcript(student_user_id)
    best = None
    for t in (transcript or {}).values():
        if not t.get('gwa'):
            continue
        if (str(t['academic_year']).strip(), sem_code(t['semester'])) == (term.year_name, sem_code(term.semester)):
            continue
        key = (str(t['academic_year']).strip(), sem_code(t['semester']) or '0')
        if best is None or key > best[0]:
            best = (key, round(float(t['gwa']), 4))
    return best[1] if best else None


def _fingerprint(sc, method, target, seed, include_finalized):
    raw = json.dumps({'s': [[s['id'], s['max'], s['staying']] for s in sc['sections']],
                      'i': sorted([r['applicant_id'], r['section_id']] for r in sc['included']),
                      'b': sc['last_batch_id'], 'm': method, 't': target, 'seed': seed, 'f': bool(include_finalized), 'x': sc['extended']})
    return hashlib.sha256(raw.encode()).hexdigest()[:32]


def plan(program_id, year, method, target=A.EVEN, seed=None, include_finalized=False, lock=False):
    """The preview (and, with lock=True, the exact plan apply writes)."""
    if method not in methods():
        raise A.ArrangeError('Choose a method: %s.' % ', '.join(methods().values()))
    if target not in A.TARGET_MODES:
        raise A.ArrangeError('Choose "even split" or "fill to capacity".')
    sc = scope(program_id, year, include_finalized, lock=lock)
    if not sc['sections']:
        raise A.ArrangeError('%s has no active %s section.' % (sc['program'].title, ordinal(sc['year'])))
    if seed in (None, ''):
        seed = random.SystemRandom().randrange(1, 2 ** 31) if method == A.SHUFFLE else 0
    try:
        seed = int(seed)
    except (TypeError, ValueError):
        raise A.ArrangeError('Invalid seed.')
    inc = sc['included']
    scale = None
    if method == A.EQUALIZE:
        inc = sorted(inc, key=A.name_order)
        assignment = A.equalize_assign(inc, sc['sections'], target)
    elif method == A.SHUFFLE and sc['extended']:
        assignment = A.mix_assign({r['applicant_id']: r['section_id'] for r in inc}, sc['sections'], seed, target)
    elif method == A.SHUFFLE:
        assignment = A.shuffle_assign([r['applicant_id'] for r in inc], sc['sections'], seed, target)
    else:
        for r in inc:
            r['gwa'] = _gwa(r['student_user_id'], sc['term'])
        ordered, scale = A.rank_order(inc)
        inc = ordered
        assignment = A.ranked_assign([r['applicant_id'] for r in ordered], sc['sections'], target)
    names = {s['id']: s['name'] for s in sc['sections']}
    outside = {r['section_id'] for r in inc if r['section_id']} - set(names)
    old_names = dict(names, **dict(_q("SELECT id, section_name FROM sections WHERE id IN :i", i=outside or [0]).fetchall())) if outside else names
    rows = [{'applicant_id': r['applicant_id'], 'name': '%s, %s' % (r['last_name'], r['first_name']),
             'status': r['application_status'], 'old': r['section_id'], 'new': assignment[r['applicant_id']],
             'old_name': old_names.get(r['section_id']) or (('#%s' % r['section_id']) if r['section_id'] else '—'),
             'new_name': names[assignment[r['applicant_id']]], 'gwa': r.get('gwa'),
             'no_grade': method == A.GRADE_DESC and r.get('gwa') is None,
             'finalized_form_id': r.get('finalized_form_id'), 'checked_in': r.get('checked_in'), 'form': r.get('form'),
             'permanent': r.get('is_section_permanent'), 'sort': A.name_order(r), 'student_user_id': r['student_user_id']} for r in inc]
    counts = A.section_counts(assignment, sc['sections'], {s['id']: s['staying'] for s in sc['sections']})
    lists = [dict(s, students=sorted((r for r in rows if r['new'] == s['id']), key=lambda r: r['sort'])) for s in sc['sections']]
    return dict(sc, method=method, target=target, seed=seed, scale=scale, rows=rows, assignment=assignment,
                lists=lists, moving=sum(1 for r in rows if r['old'] != r['new']),
                counts=counts, include_finalized=bool(include_finalized),
                fingerprint=_fingerprint(sc, method, target, seed, include_finalized))


def _lock_program(program_id):
    """Take every lock before the first ordinary read: under REPEATABLE READ that read fixes what the transaction sees, so from
    here on the plan is made from the latest committed sections, students and registration forms."""
    db.session.rollback()
    _q("SELECT id FROM sections WHERE program_id = :p ORDER BY id FOR UPDATE", p=program_id).fetchall()
    _q("SELECT a.applicant_id FROM applicants a WHERE TRIM(a.program_choice) = (SELECT TRIM(title) FROM programs WHERE program_id = :p "
       "LOCK IN SHARE MODE) AND a.application_status IN :st ORDER BY a.applicant_id FOR UPDATE", p=program_id,
       st=INCLUDED_STATUSES + ('Enrolled',)).fetchall()
    term = _q("SELECT id FROM academic_terms WHERE is_active = 1 LOCK IN SHARE MODE").fetchone()
    _q("SELECT id FROM registration_forms WHERE program_id = :p AND academic_term_id = :t ORDER BY id FOR UPDATE",
       p=program_id, t=term[0] if term else 0).fetchall()


def apply(actor, program_id, year, method, target, seed, include_finalized, fingerprint):
    _check_actor(actor)
    _lock_program(program_id)
    p = plan(program_id, year, method, target, seed, include_finalized, lock=True)
    if not fingerprint or fingerprint != p['fingerprint']:
        raise A.ArrangeError('The students, sections, capacities or arrangements changed since your preview '
                             '(another staff member may have applied one). Nothing was changed; preview again.')
    if not p['rows']:
        raise A.ArrangeError('There is no student to arrange.')
    for s in p['sections']:                                     # capacity re-checked with the rows locked
        if p['counts'][s['id']] > s['max']:
            raise A.ArrangeError('%s would have %d students for %d seats. Nothing was changed.'
                                 % (s['name'], p['counts'][s['id']], s['max']))
    now = datetime.now()
    batch = SectionAssignmentBatch(program_id=p['program'].id, year_level=p['year'], academic_term_id=p['term'].id,
                                   method=method, target=target, seed=p['seed'], created_by=actor.name or '',
                                   created_role=(actor.role or '').strip().lower(), created_at=now)
    db.session.add(batch)
    db.session.flush()
    touched = set()
    movers = [r for r in p['rows'] if r['old'] != r['new']]
    for r in p['rows']:
        db.session.add(SectionAssignmentBatchItem(batch_id=batch.id, applicant_id=r['applicant_id'],
                                                  old_section_id=r['old'], new_section_id=r['new']))
    for r in movers:
        touched.update([r['old'], r['new']])
    by_section = {}
    for r in movers:
        by_section.setdefault(r['new'], []).append(r['applicant_id'])
    # like the old Equalize button: a section given by the staff is marked permanent
    mark = ', is_section_permanent = 1' if p['extended'] else ''
    for sid, ids in sorted(by_section.items()):
        for i in range(0, len(ids), CHUNK):
            _q("UPDATE applicants SET section_id = :s, last_updated_at = NOW()" + mark + " WHERE applicant_id IN :ids", s=sid, ids=ids[i:i + CHUNK])
    p['kept'] = []
    if p['extended']:
        _move_forms(actor, batch, p, movers)
    else:
        for r in movers:
            if r['finalized_form_id']:
                _move_finalized_form(actor, r['finalized_form_id'], r['new'])
    db.session.flush()
    sync_current_students(touched)
    db.session.add(EnrollmentAuditLog(
        action='section_arrange_apply', academic_term_id=p['term'].id, performed_by=actor.name,
        performed_role=actor.role, performed_at=now,
        details=json.dumps({'batch_id': batch.id, 'program': p['program'].title, 'year': p['year'], 'method': method,
                            'target': target, 'seed': p['seed'], 'scale': p['scale'],
                            'included_checked_in_and_finalized': p['include_finalized'], 'kept_subjects': p['kept'],
                            'moved': [[r['applicant_id'], r['old'], r['new']] for r in p['rows'] if r['old'] != r['new']]})))
    return batch, p


def _state(form):
    """The part of a registration form an arrangement changes."""
    return None if form is None else {
        'id': form.id, 'status': form.status, 'section': form.section_id,
        'finalized_at': form.finalized_at.isoformat() if form.finalized_at else None,
        'lines': sorted([ln.id, ln.section_id, ln.schedule_text] for ln in form.lines)}


def _usage(term_id, section_ids):
    """{(section_id, code_key): students on the term's registration forms}."""
    return {(s, k): n for s, k, n in _q(
        "SELECT l.section_id, l.code_key, COUNT(*) FROM registration_form_subjects l JOIN registration_forms f "
        "ON f.id = l.registration_form_id WHERE f.academic_term_id = :t AND f.status <> 'cancelled' AND l.section_id IN :s "
        "GROUP BY l.section_id, l.code_key", t=term_id, s=section_ids or [0]).fetchall()}


def _move_forms(actor, batch, p, movers):
    """Let the registration forms follow, with the rule of section_transfer, and store what Undo needs. The capacity of each
    class is checked after everyone has moved (students swap places), the class schedule per student."""
    from website.admin_tools.section_transfer import lines_to_move
    from website.registration.service import _snapshot, find_conflicts, section_label
    secs = {s['id']: db.session.get(Section, s['id']) for s in p['sections']}
    before_usage = _usage(p['term'].id, list(secs))
    now, problems = datetime.now(), []
    for r in movers:
        form, target = r['form'], secs[r['new']]
        before = _state(form)
        if form is not None:
            offerings, shown = _offerings(form), _snapshot(form)
            move, stay = lines_to_move(form, target, offerings)
            for ln in move:
                ln.section_id, ln.section = target.id, target
                ln.schedule_text = offerings.schedule_text(ln.code_key, target.id) or None
            clash = find_conflicts(form.lines, offerings)
            if clash:
                problems.append('%s: schedule conflict in %s (%s)' % (r['name'], target.name, '; '.join('%s and %s on %s' % c for c in clash)))
            old_home = form.section_id
            form.section_id, form.section = target.id, target
            left = [ln.subject_code for ln in stay if old_home is not None and ln.section_id == old_home]
            if left:
                p['kept'].append('%s: %s' % (r['name'], ', '.join(left)))
            db.session.add(RegistrationFormChange(
                registration_form_id=form.id, action='section_transfer', performed_by=actor.name, performed_role=actor.role, performed_at=now,
                details=json.dumps({'before_section': r['old_name'], 'after_section': section_label(target), 'mode': 'block',
                                    'moved': [ln.subject_code for ln in move], 'kept': [ln.subject_code for ln in stay],
                                    'reason': 'Sections -> Arrange Students #%d' % batch.id, 'form_status': form.status,
                                    'before': shown, 'after': _snapshot(form)}, default=str, ensure_ascii=False)))
        db.session.add(SectionAssignmentSnapshot(batch_id=batch.id, applicant_id=r['applicant_id'], data=json.dumps(
            {'permanent': None if r['permanent'] is None else int(r['permanent']), 'before': before, 'after': _state(form)}, ensure_ascii=False)))
    db.session.flush()
    for (sid, key), n in sorted(_usage(p['term'].id, list(secs)).items()):
        if secs[sid].max_students and n > secs[sid].max_students and n > before_usage.get((sid, key), 0):
            problems.append('%s would have %d students in %s for %d seats' % (secs[sid].name, n, key, secs[sid].max_students))
    if problems:
        raise A.ArrangeError('Nothing was changed. ' + ' | '.join(problems[:15]))


def _move_finalized_form(actor, form_id, section_id):
    """Home section of a FINALIZED registration form, through registration.service: reopen, set the
    block section, finalize again. Finalizing does not touch the assessment (generated at check-in)."""
    from website.registration import service as reg
    try:
        reg.reopen(form_id, actor, 'Sections -> Arrange Students')
        reg.assign_block_section(form_id, actor, section_id)
        reg.finalize(form_id, actor)
    except reg.RegformError as e:
        raise A.ArrangeError('Registration form #%s: %s' % (form_id, ' '.join(e.messages)))


def _snapshots(batch):
    """{applicant_id: snapshot}; empty for a batch applied before 2026-12-H."""
    from website.schema_guard import table_exists
    if not table_exists('section_assignment_snapshots'):
        return {}
    return {s.applicant_id: json.loads(s.data) for s in SectionAssignmentSnapshot.query.filter_by(batch_id=batch.id)}


def _undo_capacity(items, back):
    """Seats taken by others since. A section that was already over its limit before the arrangement does not block."""
    olds = sorted({i.old_section_id for i in back if i.old_section_id})
    maxes = {r[0]: int(r[1] or 0) for r in _q("SELECT id, max_students FROM sections WHERE id IN :i ORDER BY id FOR UPDATE", i=olds or [0]).fetchall()}
    own = {}
    for i in items:
        own[i.old_section_id] = own.get(i.old_section_id, 0) + 1
    from website.sections.placement import seat_counts
    others = seat_counts(olds, exclude_applicant_ids=[i.applicant_id for i in items], lock=True)
    names = {s.id: s.name for s in Section.query.filter(Section.id.in_(olds or [0]))}
    return ['%s has no room any more (%d students for %d seats)' % (names.get(s, '#%s' % s), others.get(s, 0) + own[s], maxes.get(s, 0))
            for s in olds if others.get(s, 0) and maxes.get(s) and others[s] + own[s] > maxes[s]]


def _restore_form(actor, batch, form, before):
    from website.registration.service import _snapshot
    shown = _snapshot(form)
    lines = {ln.id: ln for ln in form.lines}
    for line_id, section_id, schedule in before['lines']:
        lines[line_id].section_id, lines[line_id].schedule_text = section_id, schedule
    form.section_id = before['section']
    db.session.flush()
    db.session.expire(form, ['section'])
    for ln in lines.values():
        db.session.expire(ln, ['section'])
    db.session.add(RegistrationFormChange(
        registration_form_id=form.id, action='section_transfer', performed_by=actor.name, performed_role=actor.role, performed_at=datetime.now(),
        details=json.dumps({'reason': 'Undo of Sections -> Arrange Students #%d' % batch.id, 'form_status': form.status,
                            'before': shown, 'after': _snapshot(form)}, default=str, ensure_ascii=False)))


def undo(actor, batch_id):
    """Restore every student of the LATEST batch of its program/year/term, or nothing."""
    _check_actor(actor)
    db.session.rollback()                                       # locks first, see _lock_program
    batch = SectionAssignmentBatch.query.filter_by(id=batch_id).with_for_update().first() if str(batch_id).isdigit() else None
    if batch is None:
        raise A.ArrangeError('Arrangement not found.')
    if batch.undone_at is not None:
        raise A.ArrangeError('This arrangement was already undone by %s on %s. Nothing to undo.'
                             % (batch.undone_by, batch.undone_at.strftime('%b %d, %Y %I:%M %p')))
    last = latest_batch(batch.program_id, batch.year_level, batch.academic_term_id, lock=True)
    if last is None or last.id != batch.id:
        raise A.ArrangeError('Only the latest arrangement of this program and year can be undone (undo #%s first).'
                             % (last.id if last else '?'))
    items = SectionAssignmentBatchItem.query.filter_by(batch_id=batch.id).with_for_update(read=True).all()
    ids = [i.applicant_id for i in items]
    cur = {r[0]: r for r in _q("SELECT applicant_id, section_id, student_user_id, first_name, last_name, application_status FROM applicants "
                               "WHERE applicant_id IN :ids ORDER BY applicant_id FOR UPDATE", ids=ids or [0]).fetchall()}
    users = [r[2] for r in cur.values() if r[2]] or [0]
    checkins, forms = _checked_in(users, batch.academic_term_id, lock=True), _forms(users, batch.academic_term_id, lock=True)
    snaps = _snapshots(batch)
    scored = _with_scores([i.applicant_id for i in items if i.old_section_id != i.new_section_id], batch.academic_term_id, lock=True) if snaps else set()
    blocked = []
    for it in items:
        r = cur.get(it.applicant_id)
        name = '%s, %s' % (r[4], r[3]) if r else '#%s' % it.applicant_id
        if r is None:
            blocked.append('%s: no longer exists' % name)
            continue
        if r[1] != it.new_section_id:
            blocked.append('%s: moved to another section since' % name)
        if snaps and it.old_section_id == it.new_section_id:
            continue                                          # was not moved: nothing to restore
        if snaps and r[5] in ('Dropped', 'Not Enrolled'):
            blocked.append('%s: is %s now (undo that first)' % (name, r[5]))
        at, form, snap = checkins.get(r[2]), forms.get(r[2]), snaps.get(it.applicant_id)
        if at is not None and (snap is None or at > batch.created_at):
            blocked.append('%s: checked in' % name)
        if form is not None and form.status == 'finalized' and form.finalized_at and (
                form.finalized_at >= batch.created_at if snap is None
                else form.finalized_at.isoformat() != (snap['after'] or {}).get('finalized_at')):
            blocked.append('%s: registration form finalized' % name)
        elif snap is not None and _state(form if form is not None and form.status != 'cancelled' else None) != snap['after']:
            blocked.append('%s: registration form changed since' % name)
        if it.applicant_id in scored:
            blocked.append('%s: has class scores since' % name)
    back = [i for i in items if i.old_section_id != i.new_section_id]
    if snaps:
        blocked += _undo_capacity(items, back)
    if blocked:
        raise A.ArrangeError('Undo refused; nothing was changed. ' + ' | '.join(blocked[:15]))
    touched = set()
    for it in back:
        snap = snaps.get(it.applicant_id)
        mark = ', is_section_permanent = :p' if snap else ''
        _q("UPDATE applicants SET section_id = :s, last_updated_at = NOW()" + mark + " WHERE applicant_id = :a",
           s=it.old_section_id, a=it.applicant_id, **({'p': snap['permanent']} if snap else {}))
        touched.update([it.old_section_id, it.new_section_id])
        if snap and snap['before']:
            _restore_form(actor, batch, forms[cur[it.applicant_id][2]], snap['before'])
    now = datetime.now()
    batch.undone_by, batch.undone_at = actor.name, now
    db.session.flush()
    sync_current_students(touched)
    db.session.add(EnrollmentAuditLog(
        action='section_arrange_undo', academic_term_id=batch.academic_term_id, performed_by=actor.name,
        performed_role=actor.role, performed_at=now,
        details=json.dumps({'batch_id': batch.id, 'restored': [[i.applicant_id, i.new_section_id, i.old_section_id]
                                                               for i in items if i.old_section_id != i.new_section_id]})))
    return batch, sum(1 for i in items if i.old_section_id != i.new_section_id)
