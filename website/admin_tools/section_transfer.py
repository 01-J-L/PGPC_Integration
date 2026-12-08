"""F4 (2026-12-D): move a student to another section (Admin or Registrar).

One transaction:

1. ``applicants.section_id`` -> the new section (the section masterlist reads it live);
2. the CURRENT term's registration form: its home/block section, and - depending on
   ``move_lines`` - its subject lines:
     * 'block' (default): the lines that followed the old block section move when the new section
       offers the subject; lines the registrar put in other sections (irregular) stay;
     * 'all': every line the new section offers moves;
     * 'none': only the home section changes.
   This also works on a FINALIZED form: the transfer is logged as a registration-form change and
   the reprint shows the new section. Schedules are re-read from the new section.
3. ``sections.current_students`` of both sections is recomputed.

Rules kept: the target must exist, be active and not archived; capacity is checked with the
section row locked (a full section refuses); the year level / program rule of
sections/year_rules.py applies unless the user overrides it WITH a reason; moving a student whose
section is marked permanent (is_section_permanent) needs a reason too - a reason is always asked.
Grades are keyed by student and subject, never by section, so nothing of the term is lost.
Audit: enrollment_audit_log 'section_transfer' (old -> new, actor, reason, lines moved).
"""

from datetime import datetime

from sqlalchemy import text

from website import db
from website.admin_tools.common import AdminToolError, audit, active_term

MOVE_MODES = ('block', 'all', 'none')
REASON_MIN = 5


def _q(sql, **p):
    return db.session.execute(text(sql), p)


def _label(sec):
    if not sec:
        return None
    return ('%s %s' % (sec.get('program_code') or sec.get('program_id') or '', sec.get('section_name') or '')).strip()


def context(applicant_id):
    """What the transfer screen shows: the student, current section, term form and the options."""
    from website.sections.placement import section_options
    from website.registration.service import get_form
    a = _q("SELECT a.applicant_id, a.student_user_id, a.first_name, a.last_name, a.old_student_id, a.control_number, "
           "a.program_choice, a.enrollment_year_level, a.section_id, a.is_section_permanent, a.application_status, "
           "p.program_id FROM applicants a LEFT JOIN programs p ON TRIM(p.title) = TRIM(a.program_choice) "
           "WHERE a.applicant_id = :a", a=applicant_id).mappings().first()
    if a is None:
        raise AdminToolError('Student application not found.')
    a = dict(a)
    term = active_term()
    form = get_form(a['student_user_id'], term.id) if (term and a['student_user_id']) else None
    year = ('%s' % form.year_level) if form is not None else a['enrollment_year_level']
    program_id = form.program_id if form is not None else a['program_id']
    current = None
    if a['section_id']:
        current = _q("SELECT s.*, p.program_code FROM sections s LEFT JOIN programs p ON p.program_id = s.program_id "
                     "WHERE s.id = :s", s=a['section_id']).mappings().first()
    opts = section_options(program_id, year, exclude_applicant_ids=[applicant_id]) if program_id else []
    others = _q("SELECT s.id, s.section_name, s.year_level, s.max_students, s.is_active, p.program_code FROM sections s "
                "LEFT JOIN programs p ON p.program_id = s.program_id WHERE s.is_active = 1 ORDER BY p.program_code, "
                "s.year_level, s.section_name").mappings().all()
    return {'a': a, 'term': term, 'form': form, 'current': dict(current) if current else None,
            'current_label': _label(dict(current)) if current else None, 'options': opts,
            'all_sections': [dict(r) for r in others], 'program_id': program_id, 'year': year}


def lines_to_move(form, target, offerings, mode='block'):
    """(lines that follow the student to `target`, lines that stay). Nothing is written. Also used by
    Sections -> Arrange Students, so a batch move and a single transfer treat a form the same way."""
    from website.registration.service import YEAR_LABELS
    move, stay = [], []
    for ln in form.lines:
        follows_block = form.section_id is not None and ln.section_id == form.section_id
        offered = [s for s in offerings.sections_for(ln.code_key)]
        if offered:
            possible = target.is_active and any(s.id == target.id for s in offered)
        else:                                # not scheduled yet: the program's section of the subject's year level
            possible = (target.is_active and target.program_id == form.program_id
                        and target.year_level == YEAR_LABELS.get(ln.curriculum_subject.year_level))
        if mode == 'none' or (mode == 'block' and not follows_block and ln.section_id is not None) or not possible:
            stay.append(ln)
        else:
            move.append(ln)
    return move, stay


def transfer(actor, applicant_id, target_section_id, reason, override=False, move_lines='block'):
    """Move the student. Returns a summary dict. Raises AdminToolError; the caller commits."""
    from website.sections.placement import lock_sections, seat_counts, sync_current_students
    from website.sections.protection import is_archived
    from website.sections.year_rules import check_section_for_student
    from website.registration import service as rs
    from website.models import Section, RegistrationFormChange
    import json

    reason = (reason or '').strip()
    if len(reason) < REASON_MIN:
        raise AdminToolError('Give the reason for the section transfer (at least %d characters).' % REASON_MIN)
    if move_lines not in MOVE_MODES:
        move_lines = 'block'
    try:
        target_id = int(target_section_id)
    except (TypeError, ValueError):
        raise AdminToolError('Choose the new section.')

    a = _q("SELECT applicant_id, student_user_id, first_name, last_name, section_id, is_section_permanent, "
           "enrollment_year_level, program_choice, application_status FROM applicants WHERE applicant_id = :a FOR UPDATE",
           a=applicant_id).mappings().first()
    if a is None:
        raise AdminToolError('Student application not found.')
    old_id = a['section_id']
    if old_id == target_id:
        raise AdminToolError('The student is already in that section.')
    locked = lock_sections([i for i in (old_id, target_id) if i])
    target = locked.get(target_id)
    if target is None:
        raise AdminToolError('The chosen section does not exist.')
    if not target['is_active']:
        raise AdminToolError('Section %s is inactive.' % _label(target))
    if is_archived(target_id):
        raise AdminToolError('Section %s is archived; restore it first.' % _label(target))

    term = active_term()
    form = rs.get_form(a['student_user_id'], term.id, lock=True) if (term and a['student_user_id']) else None
    year = form.year_level if form is not None else a['enrollment_year_level']
    program_id = form.program_id if form is not None else _q(
        "SELECT program_id FROM programs WHERE TRIM(title) = TRIM(:t)", t=a['program_choice'] or '').scalar()
    rule_error = check_section_for_student(target, year, program_id)
    if rule_error and not override:
        raise AdminToolError(rule_error + ' Tick "override" (the reason is recorded) to transfer anyway.')
    if rule_error and override and len(reason) < 10:
        raise AdminToolError('An override needs a reason of at least 10 characters.')

    taken = seat_counts([target_id], exclude_applicant_ids=[applicant_id], lock=True).get(target_id, 0)
    if target['max_students'] and taken >= int(target['max_students']):
        raise AdminToolError('Section %s is full (%d/%d).' % (_label(target), taken, int(target['max_students'])))

    _q("UPDATE applicants SET section_id = :s, last_updated_at = NOW() WHERE applicant_id = :a", s=target_id, a=applicant_id)

    moved, kept = [], []
    form_info = None
    if form is not None:
        ctx = rs.context_for(form)
        offerings = rs.offerings_for(ctx)
        before = rs._snapshot(form)
        sec = db.session.get(Section, target_id)
        to_move, to_keep = lines_to_move(form, sec, offerings, move_lines)
        kept = [ln.subject_code for ln in to_keep]
        for ln in to_move:
            used = rs._section_usage(form.academic_term_id, target_id, ln.code_key, exclude_form_id=form.id)
            if sec.max_students and used >= sec.max_students:
                raise AdminToolError('%s is full for %s (%d/%d).' % (_label(target), ln.subject_code, used, sec.max_students))
            ln.section_id, ln.section = target_id, sec
            ln.schedule_text = offerings.schedule_text(ln.code_key, target_id) or None
            moved.append(ln.subject_code)
        db.session.flush()
        conflicts = rs.find_conflicts(form.lines, offerings)
        if conflicts:
            raise AdminToolError('Schedule conflict after the transfer: ' +
                                 '; '.join('%s and %s on %s' % c for c in conflicts) + '. Nothing was changed.')
        form.section_id, form.section = target_id, sec
        db.session.add(RegistrationFormChange(
            registration_form_id=form.id, action='section_transfer',
            details=json.dumps({'before_section': _label(locked.get(old_id)) if old_id else None,
                                'after_section': _label(target), 'mode': move_lines, 'moved': moved, 'kept': kept,
                                'reason': reason, 'override': bool(rule_error), 'form_status': form.status,
                                'before': before, 'after': rs._snapshot(form)}, default=str, ensure_ascii=False),
            performed_by=actor.name, performed_role=actor.role, performed_at=datetime.now()))
        form_info = {'id': form.id, 'status': form.status}

    db.session.flush()
    sync_current_students([i for i in (old_id, target_id) if i])
    audit('section_transfer', actor, {
        'before': {'section_id': old_id, 'label': _label(locked.get(old_id)) if old_id else None},
        'after': {'section_id': target_id, 'label': _label(target)}, 'reason': reason,
        'override_year_program_rule': rule_error if rule_error else None,
        'was_permanent': bool(a['is_section_permanent']), 'registration_form': form_info,
        'lines_moved': moved, 'lines_kept': kept, 'mode': move_lines},
        applicant_id=applicant_id, student_user_id=a['student_user_id'], term_id=term.id if term else None)
    db.session.flush()
    return {'from': _label(locked.get(old_id)) if old_id else None, 'to': _label(target), 'moved': moved, 'kept': kept,
            'form': form_info}
