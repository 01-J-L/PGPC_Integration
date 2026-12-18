"""Registrar REGFORM screens (Phase 3).

URL prefix: /admin/registration (registrar + admin), plus /my-registration
for the logged-in student (own finalized forms only).
"""

from functools import wraps

from flask import Blueprint, render_template, request, redirect, url_for, flash, session, abort

from website import db
from website.models import (AcademicTerm, Applicant, CurriculumVersion, RegistrationForm, RegistrationFormChange,
                            Section, Program, YEAR_LABELS, SEMESTER_LABELS)
from website.curriculum.service import Actor, term_label
from website.registration import service
from website.registration.service import RegformError, NeedsAcknowledgement, fmt_units

registration = Blueprint('registration', __name__)
student_registration = Blueprint('student_registration', __name__)

MANAGE_ROLES = ('admin', 'registrar')


def registrar_required(view):
    @wraps(view)
    def wrapped(*args, **kwargs):
        if session.get('user_role') not in MANAGE_ROLES:
            flash('Only the registrar or an administrator can manage registration forms.', 'danger')
            return redirect(url_for('auth.admin'))
        return view(*args, **kwargs)
    return wrapped


def _actor():
    return Actor(session.get('user_name'), session.get('user_role'))


def _fail(e):
    db.session.rollback()
    msgs = e.messages if isinstance(e, RegformError) else [str(e)]
    flash(' '.join(msgs), 'danger')


def _active_term():
    return AcademicTerm.query.filter_by(is_active=True).first()


def _form_or_404(form_id):
    f = db.session.get(RegistrationForm, form_id)
    if f is None:
        abort(404)
    return f


@registration.app_template_filter('fmt_units')
def _fmt_units_filter(v):
    return fmt_units(v)


# ---------------------------------------------------------------------------
# list
# ---------------------------------------------------------------------------

@registration.route('/')
@registrar_required
def index():
    """2026-11 audit round 2 (2.1): the list used to load every Applicant row in full
    (including all document BLOBs), then lazily the program, applicant and subject lines
    of each form one by one (N+1), and filtered the search in Python. Now: only the
    columns shown are loaded, related rows come in two batched queries, the search and
    program filters run in SQL, subject counts are one GROUP BY, and both lists are paged."""
    from sqlalchemy import func, or_
    from sqlalchemy.orm import contains_eager, joinedload, load_only
    from website.models import RegistrationFormSubject
    from website.checkin.filters import page_window
    terms = AcademicTerm.query.order_by(AcademicTerm.year_name.desc(), AcademicTerm.semester.desc()).all()
    active = next((t for t in terms if t.is_active), None)
    term_id = request.args.get('term_id', type=int) or (active.id if active else (terms[0].id if terms else None))
    status = request.args.get('status') or ''
    program_id = request.args.get('program') or ''
    search = (request.args.get('q') or '').strip()
    like = '%' + search.replace('\\', '\\\\').replace('%', r'\%').replace('_', r'\_') + '%' if search else None
    shown = load_only(Applicant.applicant_id, Applicant.student_user_id, Applicant.first_name, Applicant.last_name,
                      Applicant.old_student_id, Applicant.control_number, Applicant.program_choice,
                      Applicant.enrollment_year_level, Applicant.application_status)
    forms_page = {'rows': [], 'page': 1, 'pages': 1, 'per_page': 10, 'total': 0, 'first': 0, 'last': 0}
    counts = {}
    missing_page = dict(forms_page)
    if term_id:
        q = RegistrationForm.query.filter(RegistrationForm.academic_term_id == term_id) \
            .join(Applicant, Applicant.applicant_id == RegistrationForm.applicant_id) \
            .options(contains_eager(RegistrationForm.applicant).options(shown), joinedload(RegistrationForm.program))
        if status:
            q = q.filter(RegistrationForm.status == status)
        if program_id:
            q = q.filter(RegistrationForm.program_id == program_id)
        if like:
            q = q.filter(or_(Applicant.old_student_id.like(like), Applicant.control_number.like(like),
                             RegistrationForm.control_number.like(like), Applicant.last_name.like(like),
                             Applicant.first_name.like(like),
                             func.concat(Applicant.last_name, ', ', Applicant.first_name).like(like),
                             func.concat(Applicant.first_name, ' ', Applicant.last_name).like(like)))
        total = q.order_by(None).count()
        forms_page = page_window(total, request.args.get('page'), request.args.get('per_page') or 10)
        forms_page['rows'] = q.order_by(Applicant.last_name, Applicant.first_name, RegistrationForm.id) \
            .offset(forms_page['offset']).limit(forms_page['per_page']).all()
        ids = [f.id for f in forms_page['rows']]
        if ids:
            counts = dict(db.session.query(RegistrationFormSubject.registration_form_id, func.count(RegistrationFormSubject.id))
                          .filter(RegistrationFormSubject.registration_form_id.in_(ids))
                          .group_by(RegistrationFormSubject.registration_form_id).all())
        # Enrolling / enrolled students of the term with no form yet (latest application per student)
        latest = db.session.query(func.max(Applicant.applicant_id)) \
            .filter(Applicant.application_status.in_(['Enrolling', 'Enrolled']), Applicant.student_user_id.isnot(None)) \
            .group_by(Applicant.student_user_id)
        have = db.session.query(RegistrationForm.student_user_id).filter(RegistrationForm.academic_term_id == term_id)
        mq = Applicant.query.options(shown).filter(Applicant.applicant_id.in_(latest),
                                                   ~Applicant.student_user_id.in_(have))
        if program_id:
            prog = db.session.get(Program, program_id)
            mq = mq.filter(func.trim(Applicant.program_choice) == ((prog.title or '').strip() if prog else '__none__'))
        if like:
            mq = mq.filter(or_(Applicant.old_student_id.like(like), Applicant.control_number.like(like),
                               Applicant.last_name.like(like), Applicant.first_name.like(like),
                               func.concat(Applicant.last_name, ', ', Applicant.first_name).like(like),
                               func.concat(Applicant.first_name, ' ', Applicant.last_name).like(like)))
        mtotal = mq.order_by(None).count()
        missing_page = page_window(mtotal, request.args.get('mpage'), 10)
        missing_page['rows'] = mq.order_by(Applicant.last_name, Applicant.first_name) \
            .offset(missing_page['offset']).limit(missing_page['per_page']).all()
    return render_template('registration/index.html', forms=forms_page['rows'], forms_page=forms_page, line_counts=counts,
                           missing=missing_page['rows'], missing_page=missing_page, terms=terms, term_id=term_id,
                           status=status, program_id=program_id, q=search, programs=Program.query.order_by(Program.program_code).all(),
                           years=YEAR_LABELS, semesters=SEMESTER_LABELS, active_page='registration_forms')


# ---------------------------------------------------------------------------
# one student
# ---------------------------------------------------------------------------

@registration.route('/student/<int:applicant_id>')
@registrar_required
def student(applicant_id):
    applicant = db.session.get(Applicant, applicant_id) or abort(404)
    terms = AcademicTerm.query.order_by(AcademicTerm.year_name.desc(), AcademicTerm.semester.desc()).all()
    active = _active_term()
    term_id = request.args.get('term_id', type=int) or (active.id if active else None)
    if term_id:
        form = service.get_form(applicant.student_user_id, term_id)
        if form is not None:
            return redirect(url_for('registration.form', form_id=form.id))
    ctx, ctx_error, suggestion = None, None, None
    ctx_error_kind = None
    if term_id:
        try:
            ctx = service.Context(applicant_id, term_id)
            suggestion = ctx.suggested_classification()
        except RegformError as e:
            ctx_error = ' '.join(e.messages)
            low = ctx_error.lower()
            ctx_error_kind = 'year_level' if 'year level' in low else ('curriculum' if 'curriculum' in low else 'other')
    history_forms = RegistrationForm.query.filter_by(student_user_id=applicant.student_user_id) \
                                          .order_by(RegistrationForm.academic_term_id.desc()).all()
    return render_template('registration/start.html', applicant=applicant, terms=terms, term_id=term_id, ctx=ctx,
                           ctx_error=ctx_error, ctx_error_kind=ctx_error_kind, suggestion=suggestion,
                           history_forms=history_forms,
                           years=YEAR_LABELS, semesters=SEMESTER_LABELS, active_page='registration_forms')


@registration.route('/student/<int:applicant_id>/create', methods=['POST'])
@registrar_required
def create(applicant_id):
    term_id = request.form.get('term_id', type=int)
    try:
        form, _, created = service.create_form(applicant_id, term_id, _actor())
        db.session.commit()
    except RegformError as e:
        _fail(e)
        return redirect(url_for('registration.student', applicant_id=applicant_id, term_id=term_id or ''))
    if created:
        flash(f'{form.classification} registration form created with {len(form.lines)} subject(s).', 'success')
    return redirect(url_for('registration.form', form_id=form.id))


@registration.route('/forms/<int:form_id>')
@registrar_required
def form(form_id):
    f = _form_or_404(form_id)
    ctx, ctx_error = None, None
    available, offerings, sections_by_line, errors, warnings = [], None, {}, [], []
    try:
        ctx = service.context_for(f)
        available, offerings = service.available_subjects(ctx, f)
        taken = service.seats_taken(f.academic_term_id)
        for ln in f.lines:
            sections_by_line[ln.id] = [service.section_choice(offerings, s, ln.code_key, taken)
                                       for s in service.valid_sections(ctx, offerings, ln.curriculum_subject)]
        if f.status == 'draft':
            errors, warnings = service.validate_for_finalize(f, ctx)
    except RegformError as e:
        ctx_error = ' '.join(e.messages)
    from website.sections.year_rules import same_year_sections
    block_options = same_year_sections(Section.query.filter_by(program_id=f.program_id, is_active=True)
                                       .order_by(Section.year_level, Section.name).all(), f.year_level)
    log = RegistrationFormChange.query.filter_by(registration_form_id=f.id).order_by(RegistrationFormChange.id.desc()).limit(60).all()
    pending_ack = session.pop('regform_ack', None)
    from website.finance import service as finance
    term_summary = finance.summary(f.student_user_id, f.academic_term_id)
    finance.attach_down_payment(term_summary, f.student_user_id, f.academic_term_id)
    policy_ok, policy_why = finance.check_policy(f.student_user_id, f.academic_term_id, term_summary)
    tuition_preview = finance.unit_tuition_for_form(f)       # 2026-12-C (CR-1)
    # 2026-12-D: post-check-in change flag (F11), Student Assistant badge (F8)
    from website.checkin.service import is_checked_in
    from website.finance.student_assistants import is_student_assistant
    post_checkin_flag = service.open_post_checkin_flag(f.id)
    # 2026-12-D: editable curricula for the "Change curriculum" action while the form is
    # draft (including a finalized form that was reopened for changes).
    curricula = [v for v in CurriculumVersion.query.filter_by(program_id=f.program_id)
                 .order_by(CurriculumVersion.effective_academic_year.desc(), CurriculumVersion.id.desc()).all()
                 if v.status == 'active' or v.id == f.curriculum_version_id]
    from website import feature_flags
    max_units_editable = feature_flags.enabled('cr1_regform_max_units_override')
    return render_template('registration/form.html', tuition_preview=tuition_preview, f=f,
                           schedules=service.current_schedules(f),
                           max_units_editable=max_units_editable,
                           max_units_upper_bound=service.fmt_units(service.max_units_upper_bound()),
                           post_checkin_flag=post_checkin_flag, curricula=curricula,
                           checked_in=is_checked_in(f.student_user_id, f.academic_term_id),
                           is_sa=is_student_assistant(f.student_user_id, f.academic_term_id), ctx=ctx, ctx_error=ctx_error, available=available,
                           sections_by_line=sections_by_line, block_options=block_options, errors=errors,
                           warnings=warnings, log=log, pending_ack=pending_ack, term_label=term_label,
                           term_summary=term_summary, policy_ok=policy_ok, policy_why=policy_why,
                           years=YEAR_LABELS, semesters=SEMESTER_LABELS, section_label=service.section_label,
                           active_page='registration_forms')


def _back(form_id, anchor=''):
    return redirect(url_for('registration.form', form_id=form_id) + anchor)


@registration.route('/forms/<int:form_id>/add', methods=['POST'])
@registrar_required
def add(form_id):
    cs_id = request.form.get('curriculum_subject_id', type=int)
    try:
        ln = service.add_subject(form_id, _actor(), cs_id, section_id=request.form.get('section_id') or None,
                                 acknowledge=request.form.get('acknowledge') == '1', remarks=request.form.get('remarks'))
        db.session.commit()
        flash(f'{ln.subject_code} added.', 'success')
    except NeedsAcknowledgement as e:
        db.session.rollback()
        session['regform_ack'] = {'curriculum_subject_id': cs_id, 'section_id': request.form.get('section_id') or '',
                                  'messages': e.messages}
    except RegformError as e:
        _fail(e)
    return _back(form_id, '#selected')


@registration.route('/forms/<int:form_id>/lines/<int:line_id>/remove', methods=['POST'])
@registrar_required
def remove(form_id, line_id):
    try:
        service.remove_subject(form_id, _actor(), line_id)
        db.session.commit()
        flash('Subject removed.', 'success')
    except RegformError as e:
        _fail(e)
    return _back(form_id, '#selected')


@registration.route('/forms/<int:form_id>/lines/<int:line_id>/section', methods=['POST'])
@registrar_required
def line_section(form_id, line_id):
    try:
        ln = service.assign_section(form_id, _actor(), line_id, request.form.get('section_id'))
        db.session.commit()
        flash(f'{ln.subject_code}: section updated.', 'success')
    except RegformError as e:
        _fail(e)
    return _back(form_id, '#selected')


@registration.route('/forms/<int:form_id>/block-section', methods=['POST'])
@registrar_required
def block_section(form_id):
    try:
        sec, moved = service.assign_block_section(form_id, _actor(), request.form.get('section_id'))
        db.session.commit()
        flash(f'Home section set to {service.section_label(sec)}; {len(moved)} subject(s) placed in it.', 'success')
    except (RegformError, ValueError) as e:
        _fail(e)
    return _back(form_id)


@registration.route('/forms/<int:form_id>/classification', methods=['POST'])
@registrar_required
def classification(form_id):
    try:
        f = service.set_classification(form_id, _actor(), request.form.get('classification'), request.form.get('reason'))
        db.session.commit()
        # 2026-11 audit (3.2): say right away whether the form can be finalized, and why not
        try:
            errors, _ = service.validate_for_finalize(f)
        except RegformError as e:
            errors = e.messages
        msg = f'Student marked {f.classification}; {len(f.lines)} subject(s), {service.fmt_units(f.total_units)} units.'
        if errors:
            flash(msg + ' Before finalizing: ' + ' '.join(errors), 'warning')
        else:
            flash(msg + ' The form is ready to finalize.', 'success')
    except RegformError as e:
        _fail(e)
    return _back(form_id)


@registration.route('/forms/<int:form_id>/finalize', methods=['POST'])
@registrar_required
def finalize(form_id):
    try:
        f, warnings = service.finalize(form_id, _actor())
        db.session.commit()
        flash('Registration form finalized.' + (' Note: ' + ' '.join(warnings) if warnings else ''), 'success')
    except RegformError as e:
        _fail(e)
    except Exception as e:                 # 2026-12-D: a re-assessment error (FinanceError) never ends in a 500
        from website.finance.service import FinanceError
        if not isinstance(e, FinanceError):
            raise
        db.session.rollback()
        flash(' '.join(e.messages), 'danger')
    return _back(form_id)


@registration.route('/forms/<int:form_id>/max-units', methods=['POST'])
@registrar_required
def max_units(form_id):
    """2026-12-E (CR-1): override the unit limit of this one form (logged with the reason)."""
    try:
        f, before = service.set_max_units(form_id, _actor(), request.form.get('max_units'), request.form.get('reason'))
        db.session.commit()
        flash(f'Unit limit changed from {fmt_units(before)} to {fmt_units(f.max_units)} for this form. The change is recorded.',
              'success')
    except RegformError as e:
        _fail(e)
    return _back(form_id)


@registration.route('/forms/<int:form_id>/reopen', methods=['POST'])
@registrar_required
def reopen(form_id):
    try:
        service.reopen(form_id, _actor(), request.form.get('reason'))
        db.session.commit()
        flash('Registration form reopened for changes. The change is recorded.', 'info')
    except RegformError as e:
        _fail(e)
    return _back(form_id)


@registration.route('/forms/<int:form_id>/curriculum', methods=['POST'])
@registrar_required
def change_curriculum(form_id):
    """2026-12-D: change the curriculum assigned to a draft/reopened form."""
    try:
        f, result = service.change_curriculum(form_id, _actor(), request.form.get('curriculum_version_id'),
                                              request.form.get('reason'))
        db.session.commit()
        msg = f'Curriculum changed to {f.curriculum.name}; the student assignment was updated.'
        if result['removed']:
            msg += ' Removed from the form: ' + ', '.join(result['removed']) + '.'
        flash(msg, 'success')
    except RegformError as e:
        _fail(e)
    return _back(form_id)


@registration.route('/forms/<int:form_id>/year-level', methods=['POST'])
@registrar_required
def change_year_level(form_id):
    """Change the year level of a draft/reopened form (like the curriculum change)."""
    try:
        f, result = service.change_year_level(form_id, _actor(), request.form.get('year_level'),
                                              request.form.get('reason'))
        db.session.commit()
        msg = f"Year level changed to {YEAR_LABELS.get(f.year_level)}; the student's year level was updated."
        if f.classification == 'Regular':
            msg += ' The subjects were rebuilt with the regular load of the new year.'
        if result['section_cleared']:
            msg += f" Home section {result['section_cleared']} was cleared (another year); choose a new one."
        flash(msg, 'success')
    except RegformError as e:
        _fail(e)
    return _back(form_id)


@registration.route('/forms/<int:form_id>/print')
@registrar_required
def print_form(form_id):
    f = _form_or_404(form_id)
    return _render_print(f)


def _render_print(f):
    """Round 3: the college's official REG. FORM (website/registration/official_form.py)."""
    from datetime import datetime
    from website.finance import service as finance
    from website.models import EnrollmentAssessment
    from website.registration import official_form as official
    ea = EnrollmentAssessment.query.filter_by(student_user_id=f.student_user_id,
                                              academic_term_id=f.academic_term_id).first()
    if ea is not None and ea.items:
        # 2026-12: the official figures, read from the ledger exactly as finance.summary() totals them
        items, provisional = finance.term_fee_items(ea), False
        tuition_missing = None if any(finance.is_tuition(d) for d, _ in items) else \
            (finance.unit_tuition_for_form(f)['message'] or 'No Tuition Fee on the assessment')
    else:
        # draft (or not yet assessed): the fees Accounting's rules will charge, marked provisional
        try:
            # 2026-12-C (CR-2): tuition is never a fee rule any more - the computed
            # "Tuition Fee (N units x rate)" line is shown instead
            unit = finance.unit_tuition_for_form(f)
            items = ([(unit['description'], unit['amount'])] if unit['ok'] else []) + \
                [(r['description'], r['amount']) for r in finance.matching_fee_rules(f)
                 if not (unit['ok'] and finance.is_tuition(r['description']))]
            tuition_missing = None if unit['ok'] or any(finance.is_tuition(d) for d, _ in items) else unit['message']
        except Exception:
            items, tuition_missing = [], None
        provisional = True
    fees, fee_total = official.fee_rows(items)
    breakdown = official.fee_breakdown(items)       # Tuition / Other Assessment Fees / Total Assessment
    copies = official.COPIES if request.args.get('copies') != 'student' else official.COPIES[:1]
    # 2026-12-D: the Accounting signature area prints the O.R. number and the
    # down payment actually paid for this term (never a required or provisional amount).
    try:
        down_payment = finance.down_payment_checklist_state(f.student_user_id, f.academic_term_id)
    except Exception:
        down_payment = None
    # 2026-12-E (CR-2): O.R. no.(s), down payment(s) and the SOA balance for an enrolled student
    try:
        accounting_block = finance.regform_accounting_block(f.student_user_id, f.academic_term_id)
    except Exception as e:          # printing the form never fails because of this block
        print('[WARN] regform accounting block unavailable: %s' % e)
        accounting_block = None
    try:
        tuition_split = finance.tuition_split(f.student_user_id, f.academic_term_id)      # 2026-12-E (CR-3b)
    except Exception:
        tuition_split = None
    from website import feature_flags
    if feature_flags.enabled('cr2_regform_accounting_block'):
        down_payment = None         # CR-2 replaces the 2026-12-D arm: shown only once the student is enrolled
    return render_template('registration/print.html', f=f, a=f.applicant, years=YEAR_LABELS, semesters=SEMESTER_LABELS,
                           schedules=service.current_schedules(f),
                           section_label=service.section_label, printed_at=datetime.now(), official=official,
                           fees=fees, fee_total=fee_total, breakdown=breakdown, fees_provisional=provisional, copies=copies,
                           tuition_missing=tuition_missing, down_payment=down_payment, accounting_block=accounting_block, tuition_split=tuition_split,
                           residency=official.residency_label(finance.residency_of(f.applicant)),
                           with_permit=request.args.get('permit', '1') != '0')


# ---------------------------------------------------------------------------
# student portal: own finalized forms
# ---------------------------------------------------------------------------

@student_registration.route('/my-registration')
def my_forms():
    sid = session.get('student_id')
    if not sid:
        return redirect(url_for('auth.student_login_page'))
    forms = RegistrationForm.query.filter_by(student_user_id=sid, status='finalized') \
                                  .order_by(RegistrationForm.academic_term_id.desc()).all()
    if not forms:
        flash('You have no finalized registration form yet.', 'info')
        return redirect(url_for('views.application_status_page'))
    return redirect(url_for('student_registration.my_form', form_id=forms[0].id))


@student_registration.route('/my-registration/<int:form_id>')
def my_form(form_id):
    sid = session.get('student_id')
    if not sid:
        return redirect(url_for('auth.student_login_page'))
    f = db.session.get(RegistrationForm, form_id)
    # Ownership + only finalized forms are visible to students.
    if f is None or f.student_user_id != sid or f.status != 'finalized':
        abort(404)
    return _render_print(f)
