"""Accounting screens for enrollment assessments, verification and policy (Phase 4).

URL prefix: /accounting/enrollment-finance
"""

from flask import Blueprint, render_template, request, redirect, url_for, flash, session
from urllib.parse import urlparse

from website import db
from website.models import AcademicTerm, EnrollmentAssessment, Applicant, YEAR_LABELS
from website.curriculum.service import Actor
from website.finance import service
from website.timeutil import today_ph
from website.finance.service import FinanceError
from website.finance import statement as statement_service
from website.checkin.service import is_checked_in
from website.garciano import GARCIANO_CHOICES
from sqlalchemy import text

finance = Blueprint('finance', __name__)

VIEW_ROLES = ('cashier', 'accounting', 'admin')


@finance.app_template_filter('peso')
def _peso(value):
    return service.peso(value)


@finance.app_template_filter('units')
def _units(value):
    """2026-12-C: 21.0 -> '21', 10.5 -> '10.5'."""
    return service.fmt_units(value)


def _actor():
    return Actor(session.get('user_name'), session.get('user_role'))


def _back(default):
    ref = request.referrer or ''
    return redirect(ref if ref and urlparse(ref).netloc == request.host else default)


@finance.route('/')
def index():
    role = session.get('user_role')
    if role not in VIEW_ROLES:
        return redirect(url_for('auth.admin_login'))
    terms = AcademicTerm.query.order_by(AcademicTerm.year_name.desc(), AcademicTerm.semester.desc()).all()
    active = AcademicTerm.query.filter_by(is_active=True).first()
    term_id = request.args.get('term_id', type=int) or (active.id if active else (terms[0].id if terms else None))
    status = request.args.get('status') or ''
    rows = []
    if term_id:
        # 2026-12: the official assessment exists only after enrollment. Students who are
        # enrolling (registration form for the term, no assessment yet) are listed too, so
        # Accounting can see their down payment and give clearance before enrollment.
        from website.models import RegistrationForm
        forms = RegistrationForm.query.filter_by(academic_term_id=term_id).all()
        forms_by_suid = {f.student_user_id: f for f in forms}
        entries = [(ea.student_user_id, ea.applicant_id, ea, forms_by_suid.get(ea.student_user_id))
                   for ea in EnrollmentAssessment.query.filter_by(academic_term_id=term_id).all()]
        assessed = {e[0] for e in entries}
        entries += [(f.student_user_id, f.applicant_id, None, f)
                    for f in forms if f.student_user_id not in assessed]
        # 2026-12 perf: one prefetch for the whole page instead of ~54 queries per student.
        term_obj = db.session.get(AcademicTerm, term_id)
        suids = [e[0] for e in entries]
        summaries = service.summary_bulk(suids, term_id)
        dp_ctx = service._dp_prefetch(term_obj, suids)
        applicants = {a.applicant_id: a for a in Applicant.query.filter(
            Applicant.applicant_id.in_([e[1] for e in entries])).all()} if entries else {}
        for suid, aid, ea, form in entries:
            s = summaries.get(suid) or service.summary(suid, term_id)
            req = service._required_dp_from(suid, term_obj, dp_ctx) if term_obj else None
            dp = service._down_payment_status_from(suid, aid, term_obj, dp_ctx, req, with_note=False) if term_obj else None
            ok, why = service._check_policy_from(s, suid, term_id, term_obj, dp_ctx, req=req)
            label = s['verification_status'] if status in ('For Verification', 'Payment Verified') else s['payment_status']
            if status and label != status:
                continue
            rows.append({'ea': ea, 'form': form, 'applicant_id': aid, 'applicant': applicants.get(aid), 's': s,
                         'dp': dp, 'policy_ok': ok, 'policy_why': why,
                         'cleared': dp_ctx['clearance'].get(suid, False),
                         'checked_in': suid in dp_ctx['checkins']})
        rows.sort(key=lambda r: ((r['applicant'].last_name or '').lower(), (r['applicant'].first_name or '').lower()))
    # down payments of the term that are not yet on a charge (the student may have no assessment yet)
    down = []
    if term_id:
        from website.models import DownPayment
        held = DownPayment.query.filter_by(academic_term_id=term_id, status='held').order_by(DownPayment.id).all()
        if held:
            # 2026-12 perf: one query for the payments and one for the applicants, instead of
            # a payment + term + applicant query per held down payment.
            pays = {r['id']: dict(r) for r in service._q(
                "SELECT p.id, p.amount_paid, p.payment_date, p.receipt_number, p.cashier_username, pv.verified_by, "
                "(pr.id IS NOT NULL) AS reversed FROM payments p LEFT JOIN payment_verifications pv ON pv.payment_id = p.id "
                "LEFT JOIN payment_reversals pr ON pr.payment_id = p.id WHERE p.id IN :ids",
                ids=[dp.payment_id for dp in held]).mappings()}
            term_obj = db.session.get(AcademicTerm, term_id)
            apps = {a.applicant_id: a for a in Applicant.query.filter(
                Applicant.applicant_id.in_({dp.applicant_id for dp in held})).all()}
            for dp in held:
                p = pays.get(dp.payment_id)
                if p and not p['reversed']:
                    down.append({'dp': dp, 'p': p, 'applicant': apps.get(dp.applicant_id),
                                 'description': service.down_payment_description(term_obj.year_name, term_obj.semester),
                                 'note': service.down_payment_note(dp.student_user_id, dp.applicant_id, term_obj, dp.status)})
    base = 'admin_base.html' if role == 'admin' else 'accounting_base.html'
    return render_template('finance/index.html', rows=rows, terms=terms, term_id=term_id, status=status,
                           policy=service.get_policy(), modes=service.SELECTABLE_POLICY_MODES, base_template=base,
                           can_edit_policy=role in ('accounting', 'admin'), years=YEAR_LABELS, active_page='enrollment_finance',
                           down=down)


def _cleared(student_user_id, term_id):
    return bool(db.session.execute(text("SELECT is_approved_by_accounting FROM student_enrollment_records "
                                        "WHERE student_user_id = :s AND academic_term_id = :t"),
                                   {'s': student_user_id, 't': term_id}).scalar())


@finance.route('/policy', methods=['POST'])
def policy():
    if session.get('user_role') not in ('accounting', 'admin'):
        flash('Only accounting or an administrator can change the enrollment payment policy.', 'danger')
        return redirect(url_for('finance.index'))
    try:
        service.save_policy(_actor(), request.form.get('mode'), request.form.get('min_down_payment'),
                            request.form.get('require_verification') == '1')
        db.session.commit()
        flash('Enrollment payment policy saved.', 'success')
    except FinanceError as e:
        db.session.rollback()
        flash(' '.join(e.messages), 'danger')
    return redirect(url_for('finance.index'))


@finance.route('/payments/<int:payment_id>/verify', methods=['POST'])
def verify(payment_id):
    if session.get('user_role') not in VIEW_ROLES:
        return redirect(url_for('auth.admin_login'))
    try:
        service.verify_payment(_actor(), payment_id, request.form.get('notes'))
        db.session.commit()
        flash(f'Payment #{payment_id} verified.', 'success')
    except FinanceError as e:
        db.session.rollback()
        flash(' '.join(e.messages), 'danger')
    return _back(url_for('finance.index'))


@finance.route('/forms/<int:form_id>/regenerate', methods=['POST'])
def regenerate(form_id):
    if session.get('user_role') != 'accounting':
        flash('Only accounting can regenerate an assessment.', 'danger')
        return _back(url_for('finance.index'))
    try:
        ea, rep = service.regenerate(form_id, _actor())
        db.session.commit()
        msg = f"Assessment updated: {len(rep['created'])} new charge(s), {len(rep['adopted'])} existing charge(s) linked."
        if rep['no_longer_matching']:
            msg += ' No longer matching the fee rules (adjust manually if needed): ' + ', '.join(rep['no_longer_matching'])
        flash(msg, 'success')
    except FinanceError as e:
        db.session.rollback()
        flash(' '.join(e.messages), 'danger')
    return _back(url_for('finance.index'))


# ---------------------------------------------------------------------------
# fee descriptions (the dropdown of the batch assessment form)
# ---------------------------------------------------------------------------

@finance.route('/fee-descriptions', methods=['POST'])
def add_fee_description():
    if session.get('user_role') not in VIEW_ROLES:
        return redirect(url_for('auth.admin_login'))
    try:
        fd, created = service.add_fee_description(_actor(), request.form.get('name'), request.form.get('amount'))
        db.session.commit()
        flash(f'"{fd.name}" {service.peso(fd.amount)} {"added to" if created else "is back in"} the fee descriptions.', 'success')
    except FinanceError as e:
        db.session.rollback()
        flash(' '.join(e.messages), 'danger')
    return redirect(url_for('auth.create_batch_assessment') + '#fee-descriptions')


@finance.route('/fee-descriptions/<int:fd_id>/amount', methods=['POST'])
def update_fee_description_amount(fd_id):
    """Accounting edits the saved amount of a fee description (it pre-fills the Amount field
    of Add New Assessment; the fee rules keep their own amounts)."""
    if session.get('user_role') not in VIEW_ROLES:
        return redirect(url_for('auth.admin_login'))
    try:
        fd = service.set_fee_description_amount(_actor(), fd_id, request.form.get('amount'))
        db.session.commit()
        flash(f'The amount of "{fd.name}" is now {service.peso(fd.amount)}.', 'success')
    except FinanceError as e:
        db.session.rollback()
        flash(' '.join(e.messages), 'danger')
    return redirect(url_for('auth.create_batch_assessment') + '#fee-descriptions')


@finance.route('/fee-descriptions/<int:fd_id>/delete', methods=['POST'])
def delete_fee_description(fd_id):
    """Delete a name from the Assessment Description dropdown. Existing fee rules and official
    charges keep their description."""
    if session.get('user_role') not in VIEW_ROLES:
        return redirect(url_for('auth.admin_login'))
    try:
        name = service.delete_fee_description(_actor(), fd_id)
        db.session.commit()
        flash(f'"{name}" was deleted from the fee descriptions. Existing fee rules keep their description.', 'success')
    except FinanceError as e:
        db.session.rollback()
        flash(' '.join(e.messages), 'danger')
    return redirect(url_for('auth.create_batch_assessment') + '#fee-descriptions')


@finance.route('/fee-descriptions/<int:fd_id>/<action>', methods=['POST'])
def toggle_fee_description(fd_id, action):
    if session.get('user_role') not in VIEW_ROLES:
        return redirect(url_for('auth.admin_login'))
    try:
        fd = service.set_fee_description_active(_actor(), fd_id, action == 'show')
        db.session.commit()
        flash(f'"{fd.name}" is {"shown in" if fd.is_active else "hidden from"} the dropdown.', 'success')
    except FinanceError as e:
        db.session.rollback()
        flash(' '.join(e.messages), 'danger')
    return redirect(url_for('auth.create_batch_assessment') + '#fee-descriptions')


# ---------------------------------------------------------------------------
# 2026-11 audit (Phase 8): Statement of Account - list with filters, print, export
# ---------------------------------------------------------------------------

STATEMENT_ROLES = ('cashier', 'accounting', 'admin', 'registrar')


@finance.route('/charges/<int:assessment_id>/adjust', methods=['POST'])
def adjust_charge(assessment_id):
    """2026-12: authorized, audited adjustment of one charge (Accounting only)."""
    if session.get('user_role') != 'accounting':
        flash('Only accounting can adjust charges.', 'danger')
        return _back(url_for('finance.index'))
    try:
        before, after = service.adjust_charge(_actor(), assessment_id, request.form.get('amount'), request.form.get('reason'))
        db.session.commit()
        flash('Charge adjusted from %s to %s (recorded in the audit log).' % (service.peso(before), service.peso(after)), 'success')
    except FinanceError as e:
        db.session.rollback()
        flash(' '.join(e.messages), 'danger')
    return _back(url_for('finance.index'))


@finance.route('/receipts/<int:payment_id>')
def receipt(payment_id):
    """2026-12 (phase 16): complete official receipt; reprinting never creates a payment."""
    if session.get('user_role') not in ('cashier', 'accounting'):
        return redirect(url_for('auth.admin_login'))
    r = service.receipt_data(payment_id)
    if r is None:
        flash('Payment record not found.', 'warning')
        return redirect(url_for('auth.cashier_dashboard'))
    service.log_receipt_print(_actor(), payment_id, 'reprint' if r['is_reprint'] else 'print')
    db.session.commit()
    return render_template('finance/receipt.html', r=r,
                           back_url=url_for('auth.update_payment', student_id_db=r['payment']['student_id']))


def _statement_filters():
    keys = ('date_from', 'date_to', 'academic_year', 'semester', 'course', 'year_level', 'payment_status', 'q', 'residency',
            'classification')
    f = {k: (request.args.get(k) or '').strip() for k in keys}
    if f['residency'] not in ('', 'garciano', 'non_garciano'):       # 2026-12-D (F12)
        f['residency'] = ''
    if f['classification'] not in ('', 'regular', 'irregular'):
        f['classification'] = ''
    return f


def _filter_options():
    from website.auth import _get_all_school_years, _get_program_list
    return {'school_years': [r['year_name'] for r in _get_all_school_years()],
            'programs': [r['title'] for r in _get_program_list()],
            'semesters': ['1st Semester', '2nd Semester', 'Summer'],
            'year_levels': list(YEAR_LABELS.values()), 'statuses': statement_service.PAYMENT_STATUSES,
            'residencies': GARCIANO_CHOICES, 'classifications': statement_service.CLASSIFICATION_CHOICES}


@finance.route('/statements')
def statements():
    role = session.get('user_role')
    if role not in STATEMENT_ROLES:
        return redirect(url_for('auth.admin_login'))
    f = _statement_filters()
    if f['date_from'] and f['date_to'] and statement_service.parse_date(f['date_from']) and \
            statement_service.parse_date(f['date_to']) and f['date_from'] > f['date_to']:
        flash('"Date From" is after "Date To".', 'warning')
        rows = []
    else:
        rows = statement_service.statements(f)
    if request.args.get('export') == 'csv':
        from flask import Response
        from datetime import date as _date
        _audit_statement('statement_export', f, len(rows))
        return Response('﻿' + statement_service.to_csv(rows), mimetype='text/csv; charset=utf-8',
                        headers={'Content-Disposition': 'attachment; filename=statement_of_account_%s.csv' % today_ph()})
    template = 'finance/statements_print.html' if request.args.get('print') == '1' else 'finance/statements.html'
    if template.endswith('print.html'):
        _audit_statement('statement_print', f, len(rows))
    base = {'accounting': 'accounting_base.html', 'cashier': 'accounting_base.html'}.get(role, 'admin_base.html')
    from website.finance.student_assistants import sa_ids_active_term
    return render_template(template, rows=rows, totals=statement_service.grand_totals(rows), f=f, opts=_filter_options(),
                           base_template=base, active_page='statements', sa_ids=sa_ids_active_term())


def _audit_statement(action, filters, count):
    try:
        service._audit(action, _actor(), details={'filters': filters, 'students': count})
        db.session.commit()
    except Exception:          # an audit failure never blocks reading a statement
        db.session.rollback()



# ---------------------------------------------------------------------------
# 2026-12 master prompt: down payment requirements, financial exceptions,
# pending down payments, daily collections / reconciliation, reports
# ---------------------------------------------------------------------------

def _terms():
    return AcademicTerm.query.order_by(AcademicTerm.year_name.desc(), AcademicTerm.semester.desc()).all()


def _term_id_arg():
    active = AcademicTerm.query.filter_by(is_active=True).first()
    return request.values.get('term_id', type=int) or (active.id if active else None)


def _base():
    return 'admin_base.html' if session.get('user_role') == 'admin' else 'accounting_base.html'


# ---------------------------------------------------------------------------
# 2026-12-C (CR-1): Tuition per Unit - tuition = units on the Reg Form x rate per unit
# ---------------------------------------------------------------------------

TUITION_RATE_VIEW_ROLES = ('accounting', 'cashier')      # cashier: read-only; Admin/Registrar: no access


@finance.route('/tuition-per-unit', methods=['GET'])
def tuition_rates():
    role = session.get('user_role')
    if role not in TUITION_RATE_VIEW_ROLES:
        return redirect(url_for('auth.admin_login'))
    from website.models import Program
    terms = AcademicTerm.query.order_by(AcademicTerm.year_name.desc(), AcademicTerm.semester.desc()).all()
    active = AcademicTerm.query.filter_by(is_active=True).first()
    years = sorted({t.year_name for t in terms}, reverse=True)
    missing = service.students_missing_tuition(active.id) if active else []
    edit = None
    if request.args.get('edit', type=int):
        edit = next((r for r in service.tuition_rates() if r['id'] == request.args.get('edit', type=int)), None)
    audit = db.session.execute(text(
        "SELECT action, details, performed_by, performed_role, performed_at FROM finance_audit_log "
        "WHERE action LIKE 'tuition_rate_%' ORDER BY id DESC LIMIT 30")).mappings().all()
    return render_template('finance/tuition_rates.html', rates=service.tuition_rates(), years=years,
                           semesters=[s for s in service.FEE_SEMESTERS if s != 'All'],
                           programs=Program.query.order_by(Program.title).all(),
                           residencies=service.RESIDENCY_LABELS, can_edit=role in service.TUITION_RATE_ROLES,
                           active=active, missing=missing, edit=edit, audit=audit,
                           base_template=_base(), active_page='tuition_rates')


def _rate_redirect():
    return redirect(url_for('finance.tuition_rates'))


def _rate_denied():
    """None when the caller may change rates; otherwise the response: not signed in as staff -> the
    login page; staff without the right (cashier) -> back to the read-only page with a message."""
    role = session.get('user_role')
    if role in service.TUITION_RATE_ROLES:
        return None
    if role not in TUITION_RATE_VIEW_ROLES:
        return redirect(url_for('auth.admin_login'))
    flash('Only Accounting can set the tuition per unit.', 'danger')
    return _rate_redirect()


@finance.route('/tuition-per-unit/add', methods=['POST'])
def add_tuition_rate():
    denied = _rate_denied()
    if denied:
        return denied
    try:
        r = service.create_tuition_rate(_actor(), request.form)
        db.session.commit()
        flash('Tuition per unit saved: %s per unit.' % service.peso(r.rate_per_unit), 'success')
    except FinanceError as e:
        db.session.rollback()
        flash(' '.join(e.messages), 'danger')
    return _rate_redirect()


@finance.route('/tuition-per-unit/<int:rate_id>/edit', methods=['POST'])
def edit_tuition_rate(rate_id):
    denied = _rate_denied()
    if denied:
        return denied
    try:
        service.update_tuition_rate(_actor(), rate_id, request.form, request.form.get('reason'))
        db.session.commit()
        flash('Rate updated. Assessments already generated keep the rate they were made with.', 'success')
    except FinanceError as e:
        db.session.rollback()
        flash(' '.join(e.messages), 'danger')
        return redirect(url_for('finance.tuition_rates', edit=rate_id))
    return _rate_redirect()


@finance.route('/tuition-per-unit/<int:rate_id>/<action>', methods=['POST'])
def toggle_tuition_rate(rate_id, action):
    denied = _rate_denied()
    if denied:
        return denied
    if action not in ('activate', 'deactivate'):
        return _rate_redirect()
    try:
        service.set_tuition_rate_active(_actor(), rate_id, action == 'activate', request.form.get('reason'))
        db.session.commit()
        flash('Rate %s.' % ('reactivated' if action == 'activate' else 'deactivated'), 'success')
    except FinanceError as e:
        db.session.rollback()
        flash(' '.join(e.messages), 'danger')
    return _rate_redirect()


@finance.route('/tuition-per-unit/apply-missing', methods=['POST'])
def apply_missing_tuition():
    denied = _rate_denied()
    if denied:
        return denied
    active = AcademicTerm.query.filter_by(is_active=True).first()
    if active is None:
        flash('There is no active academic term.', 'warning')
        return _rate_redirect()
    try:
        added, missing = service.apply_missing_tuition(_actor(), active.id)
        db.session.commit()
        msg = 'Tuition added to %d enrolled student(s).' % added
        if missing:
            msg += ' %d still have no rate for their residency/program.' % missing
        flash(msg, 'success' if not missing else 'warning')
    except FinanceError as e:
        db.session.rollback()
        flash(' '.join(e.messages), 'danger')
    return _rate_redirect()


@finance.route('/down-payment-requirements', methods=['GET', 'POST'])
def dp_requirements():
    """Accounting sets the down payment required per academic term, program or student."""
    role = session.get('user_role')
    if role not in VIEW_ROLES:
        return redirect(url_for('auth.admin_login'))
    term_id = _term_id_arg()
    if request.method == 'POST':
        try:
            if request.form.get('action') in ('deactivate', 'activate'):
                service.set_dp_requirement_active(_actor(), request.form.get('requirement_id'),
                                                  request.form.get('action') == 'activate', request.form.get('reason'))
                msg = 'Requirement updated.'
            else:
                sid = None
                if request.form.get('scope') == 'student':
                    st = service.find_student(request.form.get('student'))
                    if st is None or not st.student_user_id:
                        raise FinanceError('Student not found (enter the student number or control number).')
                    sid = st.student_user_id
                service.save_dp_requirement(_actor(), term_id, request.form.get('scope'), request.form.get('amount'),
                                            request.form.get('program_id'), sid, request.form.get('reason'),
                                            request.form.get('notes'))
                msg = 'Down payment requirement saved.'
            db.session.commit()
            flash(msg, 'success')
        except FinanceError as e:
            db.session.rollback()
            flash(' '.join(e.messages), 'danger')
        return redirect(url_for('finance.dp_requirements', term_id=term_id))
    from website.models import DownPaymentRequirement as R, Program, StudentUser
    rows = []
    for r in R.query.filter_by(academic_term_id=term_id).order_by(R.scope, R.id).all() if term_id else []:
        who = 'All students'
        if r.scope == 'program':
            p = db.session.get(Program, r.program_id)
            who = (p.program_code or p.title) if p else r.program_id
        elif r.scope == 'student':
            a = Applicant.query.filter_by(student_user_id=r.student_user_id).order_by(Applicant.applicant_id.desc()).first()
            who = ('%s, %s (%s)' % (a.last_name, a.first_name, a.old_student_id or a.control_number)) if a else 'student #%s' % r.student_user_id
        rows.append({'r': r, 'who': who, 'paid': service._covered_paid_count(r.academic_term_id, r.scope, r.program_id, r.student_user_id)})
    return render_template('finance/dp_requirements.html', rows=rows, terms=_terms(), term_id=term_id, scopes=service.DP_SCOPES,
                           programs=Program.query.order_by(Program.title).all(), can_edit=role == 'accounting',
                           policy=service.get_policy(), base_template=_base(), active_page='dp_requirements')


@finance.route('/exceptions', methods=['GET', 'POST'])
def exceptions():
    """Authorized financial exceptions: deferred payment, payment arrangement, waiver, adjustment."""
    role = session.get('user_role')
    if role not in VIEW_ROLES:
        return redirect(url_for('auth.admin_login'))
    term_id = _term_id_arg()
    if request.method == 'POST':
        try:
            if request.form.get('action') in ('cancelled', 'fulfilled'):
                service.close_financial_exception(_actor(), request.form.get('exception_id'), request.form.get('action'),
                                                  request.form.get('reason'))
                msg = 'Exception %s.' % request.form.get('action')
            else:
                st = service.find_student(request.form.get('student'))
                if st is None:
                    raise FinanceError('Student not found (enter the student number or control number).')
                exc = service.create_financial_exception(
                    _actor(), st.applicant_id, term_id, request.form.get('exception_type'), request.form.get('amount'),
                    request.form.get('reason'), request.form.get('period_start'), request.form.get('period_end'),
                    request.form.get('assessment_id', type=int), session.get('user_id'))
                msg = '%s #%s recorded.' % (service.EXCEPTION_TYPES[exc.exception_type], exc.id)
            db.session.commit()
            flash(msg, 'success')
        except FinanceError as e:
            db.session.rollback()
            flash(' '.join(e.messages), 'danger')
        return redirect(url_for('finance.exceptions', term_id=term_id))
    status = request.args.get('status') or ''
    etype = request.args.get('type') or ''
    charges = []
    st = service.find_student(request.args.get('student')) if request.args.get('student') else None
    if st is not None and st.student_user_id:
        charges = service.student_charges(st.student_user_id)
    return render_template('finance/exceptions.html', rows=service.exception_rows(term_id, status or None, etype or None),
                           terms=_terms(), term_id=term_id, types=service.EXCEPTION_TYPES, status=status, etype=etype,
                           student=st, charges=charges, can_edit=role == 'accounting', base_template=_base(),
                           active_page='financial_exceptions')


@finance.route('/pending-down-payments')
def pending_down_payments():
    """Students enrolling in the term whose required down payment is not (fully) received."""
    if session.get('user_role') not in VIEW_ROLES:
        return redirect(url_for('auth.admin_login'))
    term_id = _term_id_arg()
    term = db.session.get(AcademicTerm, term_id) if term_id else None
    q = (request.args.get('q') or '').strip().lower()
    rows = []
    if term is not None:
        # 2026-12 perf: pending_down_payment_rows() prefetches the down-payment facts once
        # instead of running ~27 queries per student.
        rows = service.pending_down_payment_rows(term, q)
    return render_template('finance/pending_down_payments.html', rows=rows, terms=_terms(), term_id=term_id, term=term, q=q,
                           base_template=_base(), active_page='pending_down_payments')


@finance.route('/collections', methods=['GET', 'POST'])
def collections():
    """Daily collections (valid money received) by cashier and method, reversals, and the
    cashier's cash count (reconciliation)."""
    role = session.get('user_role')
    if role not in VIEW_ROLES:
        return redirect(url_for('auth.admin_login'))
    from datetime import date as _date
    day = statement_service.parse_date(request.values.get('date')) or today_ph()
    cashier = request.values.get('cashier') or (session.get('user_name') if role == 'cashier' else '')
    if role == 'cashier':
        cashier = session.get('user_name')            # a cashier sees and reconciles their own day
    if request.method == 'POST':
        try:
            service.save_reconciliation(_actor(), day.isoformat(), cashier or session.get('user_name'),
                                        request.form.get('counted_cash'), request.form.get('notes'))
            db.session.commit()
            flash('Collections reconciled.', 'success')
        except FinanceError as e:
            db.session.rollback()
            flash(' '.join(e.messages), 'danger')
        return redirect(url_for('finance.collections', date=day.isoformat(), cashier=cashier))
    rows = service.collection_rows(day, day, cashier or None)
    from website.models import CashReconciliation as C
    recs = C.query.filter_by(collection_date=day).order_by(C.cashier_username).all()
    cashiers = [r[0] for r in db.session.execute(text("SELECT DISTINCT cashier_username FROM payments WHERE cashier_username IS NOT NULL "
                                                      "ORDER BY cashier_username"))]
    return render_template('finance/collections.html', rows=rows, day=day, cashier=cashier, cashiers=cashiers,
                           by_method=service.group_totals(rows, 'payment_method'),
                           by_category=service.group_totals(rows, 'category'),
                           by_cashier=service.group_totals(rows, 'cashier_username'),
                           total=sum((r['amount_paid'] for r in rows), service.money(0)),
                           reversed=service.reversed_rows(day, day, cashier or None), recs=recs,
                           base_template=_base(), active_page='collections')


REPORT_PERIODS = ('daily', 'weekly', 'monthly', 'custom', 'term', 'year')


@finance.route('/reports')
def reports():
    """Financial reports, all computed from the ledger with the same rules as every page."""
    if session.get('user_role') not in VIEW_ROLES:
        return redirect(url_for('auth.admin_login'))
    from datetime import date as _date, timedelta
    today = today_ph()
    period = request.args.get('period') or 'monthly'
    term_id = _term_id_arg()
    term = db.session.get(AcademicTerm, term_id) if term_id else None
    year_name = request.args.get('year') or (term.year_name if term else '')
    df = dt = None
    coll_term = None
    if period == 'daily':
        df = dt = today
    elif period == 'weekly':
        df, dt = today - timedelta(days=6), today
    elif period == 'monthly':
        df, dt = today.replace(day=1), today
    elif period == 'custom':
        df = statement_service.parse_date(request.args.get('date_from'))
        dt = statement_service.parse_date(request.args.get('date_to'))
    elif period == 'term':
        coll_term = term_id
    rows = service.collection_rows(df, dt, None, coll_term)
    if period == 'year' and year_name:
        rows = [r for r in rows if (r['term_year'] or r['dp_year']) == year_name]
    balances = service.term_balance_rows(term_id) if term_id else []
    groups = {'Unpaid': [], 'Partially Paid': [], 'Fully Paid': [], 'Assessment Not Yet Generated': [], 'No Fees Assessed': []}
    for b in balances:
        groups.setdefault(b['s']['payment_status'], []).append(b)
    zero = service.money(0)
    exc = service.exception_rows(term_id) if term_id else []
    return render_template('finance/reports.html', period=period, periods=REPORT_PERIODS, df=df, dt=dt, terms=_terms(),
                           term_id=term_id, term=term, year_name=year_name,
                           years=sorted({t.year_name for t in _terms()}, reverse=True),
                           rows=rows, total=sum((r['amount_paid'] for r in rows), zero),
                           by_category=service.group_totals(rows, 'category'), by_method=service.group_totals(rows, 'payment_method'),
                           balances=balances, groups=groups,
                           outstanding=sum((b['s']['remaining'] for b in balances), zero),
                           credits=[b for b in balances if b['s']['unapplied_credit'] > 0],
                           deferred=[e for e in exc if e['e'].exception_type in service.DEFERRAL_TYPES and e['e'].status == 'active'],
                           waived=[e for e in exc if e['e'].exception_type == 'waiver' and e['e'].status == 'active'],
                           reversed=service.reversed_rows(df, dt), base_template=_base(), active_page='financial_reports')


# ---------------------------------------------------------------------------
# 2026-12-D (F8): Student Assistants - no enrollment down payment
# ---------------------------------------------------------------------------

@finance.route('/student-assistants', methods=['GET', 'POST'])
def student_assistants():
    """Accounting tags a student as Student Assistant (SA) for a term by entering the Student ID.
    Cashier and admin can see the list (read-only for the cashier)."""
    from website.finance import student_assistants as sa
    role = session.get('user_role')
    if role not in VIEW_ROLES:
        return redirect(url_for('auth.admin_login'))
    term_id = _term_id_arg()
    if request.method == 'POST':
        if role not in sa.SA_ROLES:
            flash('Only Accounting can tag or untag Student Assistants.', 'danger')
            return redirect(url_for('finance.student_assistants', term_id=term_id))
        try:
            if request.form.get('action') == 'untag':
                row = sa.untag(_actor(), request.form.get('sa_id'), request.form.get('reason'))
                msg = ('Student Assistant tag removed. Normal down payment rules apply again and the miscellaneous-fee waiver '
                       'was reversed (contra entries); payments are unchanged.')
            else:
                app = sa.tag(_actor(), request.form.get('student_id'), request.form.get('term_id', type=int) or term_id,
                             request.form.get('remarks'))
                msg = ('%s %s is now a Student Assistant: no enrollment down payment and no miscellaneous fees this term '
                       '(an assessment made before this rule is listed under Existing data).' % (app.first_name, app.last_name))
            db.session.commit()
            flash(msg, 'success')
        except sa.StudentAssistantError as e:
            db.session.rollback()
            flash(' '.join(e.messages), 'danger')
        return redirect(url_for('finance.student_assistants', term_id=term_id, q=request.args.get('q') or ''))
    q = (request.args.get('q') or '').strip().lower()
    rows = sa.rows(term_id)
    if q:
        rows = [r for r in rows if q in ' '.join(str(r.get(k) or '') for k in
                                                 ('last_name', 'first_name', 'old_student_id', 'control_number')).lower()]
    return render_template('finance/student_assistants.html', rows=rows, terms=_terms(), term_id=term_id, q=q,
                           can_edit=role in sa.SA_ROLES, base_template=_base(), active_page='student_assistants')


# ---------------------------------------------------------------------------
# 2026-12-E (CR-3): existing data - read-only preview + Accounting-triggered apply (rule 2.4)
# ---------------------------------------------------------------------------

CR3_VIEW_ROLES = ('accounting', 'admin')


@finance.route('/existing-data', methods=['GET'])
def cr3_existing_data():
    """Students whose assessment or voucher came BEFORE the CR-3 rules: what would change, by how much.
    Nothing changes from this page unless Accounting presses Apply / Adjust for chosen students."""
    role = session.get('user_role')
    if role not in CR3_VIEW_ROLES:
        return redirect(url_for('auth.admin_login'))
    from website.finance import sa_waivers
    term_id = _term_id_arg()
    term = db.session.get(AcademicTerm, term_id) if term_id else None
    sa_rows = sa_waivers.preview(term_id) if (term and sa_waivers.ready()) else []
    voucher_rows = service.irregular_voucher_preview(term) if term else []
    from website import feature_flags
    return render_template('finance/cr3_existing_data.html', term=term, terms=_terms(), term_id=term_id,
                           sa_rows=sa_rows, voucher_rows=voucher_rows, can_apply=role == 'accounting',
                           sa_ready=sa_waivers.ready(), effective_from=sa_waivers.effective_from(),
                           flags={k: feature_flags.enabled(k) for k in ('cr3a_sa_misc_waiver', 'cr3b_irregular_voucher')},
                           new_token=service.new_submission_token, base_template=_base(), active_page='student_assistants')


@finance.route('/existing-data/sa-apply', methods=['POST'])
def cr3_sa_apply():
    if session.get('user_role') != 'accounting':
        flash('Only Accounting can apply the Student Assistant waiver.', 'danger')
        return redirect(url_for('finance.cr3_existing_data') if session.get('user_role') else url_for('auth.admin_login'))
    from website.finance import sa_waivers
    term_id = request.form.get('term_id', type=int)
    ids = [int(x) for x in request.form.getlist('student_user_id') if str(x).isdigit()]
    if not ids:
        flash('Tick at least one student.', 'warning')
        return redirect(url_for('finance.cr3_existing_data', term_id=term_id))
    try:
        done = sa_waivers.apply_for_students(_actor(), term_id, ids)
        db.session.commit()
        total = sum(done.values(), service.money(0))
        flash('Miscellaneous fees waived for %d student(s): %s in Waiver credits (audited). A second press adds nothing.'
              % (len([v for v in done.values() if v > 0]), service.peso(total)), 'success')
    except (sa_waivers.SaWaiverError, FinanceError) as e:
        db.session.rollback()
        flash(' '.join(getattr(e, 'messages', [str(e)])), 'danger')
    return redirect(url_for('finance.cr3_existing_data', term_id=term_id))


@finance.route('/existing-data/voucher-adjust', methods=['POST'])
def cr3_voucher_adjust():
    if session.get('user_role') != 'accounting':
        flash('Only Accounting can adjust a returned voucher.', 'danger')
        return redirect(url_for('finance.cr3_existing_data') if session.get('user_role') else url_for('auth.admin_login'))
    term_id = request.form.get('term_id', type=int)
    try:
        new_amount = service.adjust_irregular_voucher(_actor(), request.form.get('student_user_id', type=int), term_id,
                                                      request.form.get('reason'), token=request.form.get('token'))
        db.session.commit()
        if new_amount is None:
            flash('This adjustment was already submitted.', 'info')
        else:
            flash('Voucher adjusted to %s (the old voucher credit is reversed and kept; audited).' % service.peso(new_amount),
                  'success')
    except FinanceError as e:
        db.session.rollback()
        flash(str(e), 'danger')
    return redirect(url_for('finance.cr3_existing_data', term_id=term_id))
