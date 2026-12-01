"""Sections -> Arrange Students: scope, preview, apply and undo (2026-12 enrollment flow, F).

Who is arranged: applicants of the program whose year level FOR THE ACTIVE TERM is the chosen one
and whose status is 'Eligible for Enrollment' (year = the next level, as the student's own
re-enrollment computes it) or 'Enrolling' (for the active term), with a student account, not
checked in, and - unless "Include students with a finalized registration form" is ticked - no
finalized registration form for the term. Everyone else in that program/year is listed with the
reason and never moved.

Preview saves nothing. Apply recomputes the same plan (same seed) with the section and student
rows locked and refuses if anything changed since the preview (students, sections, capacity or
another batch), so a double click or a second staff member never applies twice. Every apply is a
batch (section_assignment_batches / _items) that the latest-first Undo restores exactly, or
refuses as a whole. Callers commit or roll back.
"""

import hashlib
import json
import random
from datetime import datetime

from sqlalchemy import bindparam, text

from website import db
from website.enrollment_status import ELIGIBLE
from website.models import (AcademicTerm, EnrollmentAuditLog, Program, RegistrationForm, SectionAssignmentBatch,
                            SectionAssignmentBatchItem)
from website.sections import arrange as A
from website.sections.placement import SEAT_STATUSES, expected_year, sync_current_students
from website.sections.year_rules import ordinal, same_year_sections, year_number

STAFF = ('admin', 'registrar')
INCLUDED_STATUSES = (ELIGIBLE, 'Enrolling')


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


def scope(program_id, year, include_finalized=False, lock=False):
    """Sections, included students (with the reason others are left out) for program/year/active term."""
    term = active_term()
    if term is None:
        raise A.ArrangeError('There is no active academic term.')
    prog = _program(program_id)
    y = _year(year)
    sections = _sections(prog.id, y, lock=lock)
    lock_sql = ' ORDER BY a.applicant_id FOR UPDATE' if lock else ' ORDER BY a.last_name, a.first_name, a.applicant_id'
    rows = [dict(r) for r in _q(
        "SELECT a.applicant_id, a.student_user_id, a.first_name, a.last_name, a.application_status, a.enrollment_year_level, "
        "a.enrollment_semester, a.academic_year, a.section_id, a.program_choice FROM applicants a "
        "WHERE TRIM(a.program_choice) = TRIM(:t) AND a.application_status IN :st" + lock_sql,
        t=prog.title, st=INCLUDED_STATUSES).mappings().all()]
    included, excluded = [], []
    for r in rows:
        if r['application_status'] == 'Enrolling':
            if (r['academic_year'] or '').strip() != term.year_name or (r['enrollment_semester'] or '').strip() != term.semester:
                continue                                   # enrolling for another term: not part of this scope
            yr = r['enrollment_year_level']
        else:
            yr = expected_year(r, term)
        if year_number(yr) != y:
            continue
        reason = None
        form = None
        if not r['student_user_id']:
            reason = 'no account'
        elif _q("SELECT 1 FROM enrollment_checkins WHERE student_user_id = :s AND academic_term_id = :t AND active = 1"
                + (" LOCK IN SHARE MODE" if lock else ""), s=r['student_user_id'], t=term.id).fetchone():
            reason = 'checked in'
        else:
            fq = RegistrationForm.query.filter_by(student_user_id=r['student_user_id'], academic_term_id=term.id)
            form = (fq.with_for_update(read=True) if lock else fq).first()
            if form is not None and form.status == 'finalized' and not include_finalized:
                reason = 'regform finalized'
        r['finalized_form_id'] = form.id if (form is not None and form.status == 'finalized') else None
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
            'last_batch_id': last.id if last else 0}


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
                      'b': sc['last_batch_id'], 'm': method, 't': target, 'seed': seed, 'f': bool(include_finalized)})
    return hashlib.sha256(raw.encode()).hexdigest()[:32]


def plan(program_id, year, method, target=A.EVEN, seed=None, include_finalized=False, lock=False):
    """The preview (and, with lock=True, the exact plan apply writes)."""
    if method not in A.METHODS:
        raise A.ArrangeError('Choose Shuffle or Rank by grade.')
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
    if method == A.SHUFFLE:
        assignment = A.shuffle_assign([r['applicant_id'] for r in inc], sc['sections'], seed, target)
    else:
        for r in inc:
            r['gwa'] = _gwa(r['student_user_id'], sc['term'])
        ordered, scale = A.rank_order(inc)
        inc = ordered
        assignment = A.ranked_assign([r['applicant_id'] for r in ordered], sc['sections'], target)
    names = {s['id']: s['name'] for s in sc['sections']}
    rows = [{'applicant_id': r['applicant_id'], 'name': '%s, %s' % (r['last_name'], r['first_name']),
             'status': r['application_status'], 'old': r['section_id'], 'new': assignment[r['applicant_id']],
             'old_name': names.get(r['section_id']) or (('#%s' % r['section_id']) if r['section_id'] else '—'),
             'new_name': names[assignment[r['applicant_id']]], 'gwa': r.get('gwa'),
             'no_grade': method == A.GRADE_DESC and r.get('gwa') is None,
             'finalized_form_id': r.get('finalized_form_id')} for r in inc]
    counts = A.section_counts(assignment, sc['sections'], {s['id']: s['staying'] for s in sc['sections']})
    return dict(sc, method=method, target=target, seed=seed, scale=scale, rows=rows, assignment=assignment,
                counts=counts, include_finalized=bool(include_finalized),
                fingerprint=_fingerprint(sc, method, target, seed, include_finalized))


def apply(actor, program_id, year, method, target, seed, include_finalized, fingerprint):
    _check_actor(actor)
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
    for r in p['rows']:
        db.session.add(SectionAssignmentBatchItem(batch_id=batch.id, applicant_id=r['applicant_id'],
                                                  old_section_id=r['old'], new_section_id=r['new']))
        if r['old'] != r['new']:
            _q("UPDATE applicants SET section_id = :s, last_updated_at = NOW() WHERE applicant_id = :a",
               s=r['new'], a=r['applicant_id'])
            touched.update([r['old'], r['new']])
            if r['finalized_form_id']:
                _move_finalized_form(actor, r['finalized_form_id'], r['new'])
    db.session.flush()
    sync_current_students(touched)
    db.session.add(EnrollmentAuditLog(
        action='section_arrange_apply', academic_term_id=p['term'].id, performed_by=actor.name,
        performed_role=actor.role, performed_at=now,
        details=json.dumps({'batch_id': batch.id, 'program': p['program'].title, 'year': p['year'], 'method': method,
                            'target': target, 'seed': p['seed'], 'scale': p['scale'],
                            'moved': [[r['applicant_id'], r['old'], r['new']] for r in p['rows'] if r['old'] != r['new']]})))
    return batch, p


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


def undo(actor, batch_id):
    """Restore every student of the LATEST batch of its program/year/term, or nothing."""
    _check_actor(actor)
    batch = SectionAssignmentBatch.query.filter_by(id=batch_id).with_for_update().first() if str(batch_id).isdigit() else None
    if batch is None:
        raise A.ArrangeError('Arrangement not found.')
    if batch.undone_at is not None:
        raise A.ArrangeError('This arrangement was already undone by %s on %s. Nothing to undo.'
                             % (batch.undone_by, batch.undone_at.strftime('%b %d, %Y %I:%M %p')))
    last = latest_batch(batch.program_id, batch.year_level, batch.academic_term_id)
    if last is None or last.id != batch.id:
        raise A.ArrangeError('Only the latest arrangement of this program and year can be undone (undo #%s first).'
                             % (last.id if last else '?'))
    items = SectionAssignmentBatchItem.query.filter_by(batch_id=batch.id).all()
    ids = [i.applicant_id for i in items]
    cur = {r[0]: r for r in _q("SELECT applicant_id, section_id, student_user_id, first_name, last_name FROM applicants "
                               "WHERE applicant_id IN :ids ORDER BY applicant_id FOR UPDATE", ids=ids or [0]).fetchall()}
    blocked = []
    for it in items:
        r = cur.get(it.applicant_id)
        name = '%s, %s' % (r[4], r[3]) if r else '#%s' % it.applicant_id
        if r is None:
            blocked.append('%s: no longer exists' % name)
            continue
        if r[1] != it.new_section_id:
            blocked.append('%s: moved to another section since' % name)
        if r[2] and _q("SELECT 1 FROM enrollment_checkins WHERE student_user_id = :s AND academic_term_id = :t AND active = 1",
                       s=r[2], t=batch.academic_term_id).fetchone():
            blocked.append('%s: checked in' % name)
        if r[2] and _q("SELECT 1 FROM registration_forms WHERE student_user_id = :s AND academic_term_id = :t "
                       "AND status = 'finalized' AND finalized_at >= :at", s=r[2], t=batch.academic_term_id,
                       at=batch.created_at).fetchone():
            blocked.append('%s: registration form finalized' % name)
    if blocked:
        raise A.ArrangeError('Undo refused; nothing was changed. ' + ' | '.join(blocked[:15]))
    touched = set()
    for it in items:
        if it.old_section_id != it.new_section_id:
            _q("UPDATE applicants SET section_id = :s, last_updated_at = NOW() WHERE applicant_id = :a",
               s=it.old_section_id, a=it.applicant_id)
            touched.update([it.old_section_id, it.new_section_id])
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
