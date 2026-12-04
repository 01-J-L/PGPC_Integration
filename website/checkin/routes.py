"""Phase 5 screens: check-in queue, checklist actions, check-in / undo, checklist settings.

URL prefix: /admin/enrollment-checkin
"""

from urllib.parse import urlparse

from flask import Blueprint, render_template, request, redirect, url_for, flash, session

from sqlalchemy import text

from website import db
from website.models import AcademicTerm
from website.curriculum.service import Actor
from website.checkin import service
from website.checkin.service import CheckinError
from website.checkin import filters as cfilters

checkin = Blueprint('checkin', __name__)


@checkin.app_template_filter('fromjson')
def _fromjson(value):
    import json
    try:
        return json.loads(value) if value else []
    except (TypeError, ValueError):
        return []


def _actor():
    return Actor(session.get('user_name'), session.get('user_role'))


def _back(default):
    ref = request.referrer or ''
    return redirect(ref if ref and urlparse(ref).netloc == request.host else default)


def _review_url(applicant_id, term_id=None):
    return url_for('auth.admin_enrollment_review_page', applicant_id=applicant_id, term_id=term_id) + '#checklist'


def _fail(e):
    db.session.rollback()
    flash(' '.join(e.messages), 'danger')


@checkin.route('/')
def queue():
    if session.get('user_role') not in service.CHECKIN_ROLES:
        return redirect(url_for('auth.admin_login'))
    term = service.active_term()
    f = cfilters.read_filters(request.args)
    rows = service.queue(term, filters=f, light=True) if term else []
    page = cfilters.paginate(rows, request.args.get('page'), request.args.get('per_page') or 10)
    if term:
        service.fill_queue_summaries(page['rows'], term.id)
    return render_template('checkin/queue.html', rows=page['rows'], page=page, term=term, f=f,
                           state=f['checklist_status'], q=f['q'], opts=cfilters.options(service.filter_option_rows()),
                           active_page='checkin_queue')


@checkin.route('/approvals')
def approvals():
    """Checklist lines the logged-in office approves (e.g. a line 'approved by Accounting')."""
    role = session.get('user_role')
    if role not in service.ADMISSION_ROLES:
        return redirect(url_for('auth.admin_login'))
    term = service.active_term()
    f = cfilters.read_filters(request.args)
    if 'approval_status' not in request.args and 'show' not in request.args:
        f['approval_status'] = 'pending'          # default view: waiting for my approval
    show = 'pending' if f['approval_status'] == 'pending' else 'all'
    search = f['q']
    include_eligible = request.args.get('include_eligible') == '1'
    all_rows = service.approvals_for(role, term, filters=f, include_eligible=include_eligible) if term else []
    page = cfilters.paginate(all_rows, request.args.get('page'), request.args.get('per_page') or 10)
    rows = page['rows']
    lines = [r for r in service.requirements() if service.norm_role(role) in r.roles and r.kind != 'regform']
    # 2026-12 (G): an empty page always says why
    empty_reasons = [] if all_rows else service.approvals_empty_reasons(role, term, include_eligible)
    # cashier pages use the finance layout (it has the mobile menu; cashier_base has none)
    base = {'accounting': 'accounting_base.html', 'cashier': 'accounting_base.html'}.get(role, 'admin_base.html')
    option_rows = service.filter_option_rows()
    opts = cfilters.options(option_rows)
    opts['sections'] = cfilters.section_options(option_rows, f, service.section_label)
    return render_template('checkin/approvals.html', rows=rows, page=page, f=f, opts=opts, term=term, show=show, q=search,
                           lines=lines, role=role, base_template=base, active_page='checklist_approvals',
                           include_eligible=include_eligible, empty_reasons=empty_reasons,
                           auto_status=service.auto_status)


@checkin.route('/<int:applicant_id>/items/<code>/approve', methods=['POST'])
def approve_item(applicant_id, code):
    if session.get('user_role') not in service.ADMISSION_ROLES:
        return redirect(url_for('auth.admin_login'))
    try:
        row = service.approve_item(_actor(), applicant_id, request.form.get('term_id'), code, request.form.get('notes'))
        db.session.commit()
        flash('"%s" approved.' % row.requirement.label, 'success')
    except CheckinError as e:
        _fail(e)
    return _back(_review_url(applicant_id))


@checkin.route('/<int:applicant_id>/items/<code>/revoke', methods=['POST'])
def revoke_item(applicant_id, code):
    if session.get('user_role') not in service.ADMISSION_ROLES:
        return redirect(url_for('auth.admin_login'))
    try:
        row = service.revoke_item(_actor(), applicant_id, request.form.get('term_id'), code, request.form.get('reason'))
        db.session.commit()
        flash('"%s" revoked.' % row.requirement.label, 'success')
    except CheckinError as e:
        _fail(e)
    return _back(_review_url(applicant_id))


def _plain_error(e):
    """A readable message for an unexpected error (finance / control-number errors carry .messages)."""
    msgs = getattr(e, 'messages', None)
    return ' '.join(msgs) if msgs else (str(e) or e.__class__.__name__)


@checkin.route('/<int:applicant_id>/check-in', methods=['POST'])
def do_check_in(applicant_id):
    if session.get('user_role') not in service.CHECKIN_ROLES:
        return redirect(url_for('auth.admin_login'))
    term_id = request.form.get('term_id', type=int)
    try:
        res = service.check_in(_actor(), applicant_id, term_id, request.form.get('manual_section_id'))
        db.session.commit()
    except CheckinError as e:
        db.session.rollback()
        _fail(e)
        return _back(_review_url(applicant_id, term_id))
    except Exception as e:      # round 3 (QA): never a 500 page; nothing is half-saved
        db.session.rollback()
        import traceback
        traceback.print_exc()
        flash('The check-in could not be completed and nothing was changed: %s' % _plain_error(e), 'danger')
        return _back(_review_url(applicant_id, term_id))
    notify_enrolled(res)
    flash('%s is checked in and officially enrolled. Control No. %s.%s%s' % (
        res['name'], res['control_number'], ' New student ID: %s.' % res['new_id'] if res['new_id'] else '', res['fee_note']), 'success')
    return _back(_review_url(applicant_id, term_id))


@checkin.route('/<int:applicant_id>/override', methods=['POST'])
def override_check_in(applicant_id):
    """2026-12: a Registrar enrolls a student whose approvals are incomplete. Registrar
    accounts only (not admin, accounting, cashier or students); reason and confirmation are
    required; the checklist rows are not changed; the override is recorded and audited."""
    role = session.get('user_role')
    if role not in service.CHECKIN_ROLES:
        return redirect(url_for('auth.admin_login'))
    term_id = request.form.get('term_id', type=int)
    if role not in service.OVERRIDE_ROLES:
        flash('Only a Registrar account can enroll a student with incomplete approvals.', 'danger')
        return _back(_review_url(applicant_id, term_id))
    override = {'reason': request.form.get('reason'), 'confirmed': request.form.get('confirm') == 'yes',
                'user_id': session.get('user_id'), 'defer_payment': request.form.get('defer_payment') == 'yes'}
    try:
        res = service.check_in(_actor(), applicant_id, term_id, request.form.get('manual_section_id'), override=override)
        db.session.commit()
    except CheckinError as e:
        _fail(e)
        return _back(_review_url(applicant_id, term_id))
    except Exception as e:
        db.session.rollback()
        import traceback
        traceback.print_exc()
        flash('The check-in could not be completed and nothing was changed: %s' % _plain_error(e), 'danger')
        return _back(_review_url(applicant_id, term_id))
    notify_enrolled(res)
    flash('%s is enrolled by REGISTRAR OVERRIDE (approvals incomplete; recorded with your reason). Control No. %s.%s%s' % (
        res['name'], res['control_number'], ' New student ID: %s.' % res['new_id'] if res['new_id'] else '', res['fee_note']), 'warning')
    return _back(_review_url(applicant_id, term_id))


@checkin.route('/<int:applicant_id>/undo', methods=['POST'])
def undo(applicant_id):
    if session.get('user_role') not in service.CHECKIN_ROLES:
        return redirect(url_for('auth.admin_login'))
    term_id = request.form.get('term_id', type=int)
    try:
        service.undo_check_in(_actor(), applicant_id, term_id, request.form.get('reason'))
        db.session.commit()
        flash('Check-in withdrawn; the student is back to Enrolling.', 'success')
    except CheckinError as e:
        _fail(e)
    return _back(_review_url(applicant_id, term_id))


@checkin.route('/requirements', methods=['GET', 'POST'])
def requirements():
    if session.get('user_role') != 'admin':
        flash('Only an administrator can change the enrollment checklist.', 'danger')
        return redirect(url_for('checkin.queue') if session.get('user_role') == 'registrar' else url_for('auth.admin_login'))
    if request.method == 'POST':
        data = {k: request.form.get(k) for k in ('label', 'description', 'applies_to', 'is_required', 'is_active', 'sort_order')}
        data['approver_roles'] = request.form.getlist('approver_roles')
        try:
            req = service.save_requirement(_actor(), data, request.form.get('id') or None)
            db.session.commit()
            flash('Checklist item "%s" saved.' % req.label, 'success')
        except CheckinError as e:
            _fail(e)
        return redirect(url_for('checkin.requirements'))
    from website.finance import service as finance
    mode = finance.get_policy()['mode']
    reqs = service.requirements(include_inactive=True)
    return render_template('checkin/requirements.html', reqs=reqs, policy_mode=mode,
                           notices={r.id: service.line_notice(r, mode) for r in reqs},
                           rows={r['req'].id: r for r in service.requirement_rows()},
                           roles=service.ADMISSION_ROLES, kinds=service.KINDS, applies=service.APPLIES,
                           active_page='checkin_requirements')


@checkin.route('/requirements/<int:requirement_id>/delete', methods=['POST'])
def delete_requirement(requirement_id):
    if session.get('user_role') != 'admin':
        flash('Only an administrator can change the enrollment checklist.', 'danger')
        return redirect(url_for('auth.admin_login'))
    try:
        snap = service.delete_requirement(_actor(), requirement_id)
        db.session.commit()
        flash('Checklist item "%s" deleted.' % snap['label'], 'success')
    except CheckinError as e:
        _fail(e)
    return redirect(url_for('checkin.requirements'))


@checkin.route('/requirements/<int:requirement_id>/<action>', methods=['POST'])
def archive_requirement(requirement_id, action):
    if session.get('user_role') != 'admin':
        flash('Only an administrator can change the enrollment checklist.', 'danger')
        return redirect(url_for('auth.admin_login'))
    if action not in ('archive', 'restore'):
        flash('Unknown action.', 'danger')
        return redirect(url_for('checkin.requirements'))
    try:
        req = service.set_requirement_archived(_actor(), requirement_id, archived=(action == 'archive'))
        db.session.commit()
        flash('Checklist item "%s" %s.' % (req.label, 'archived (switched off); its approvals are kept' if action == 'archive'
                                           else 'restored'), 'success')
    except CheckinError as e:
        _fail(e)
    return redirect(url_for('checkin.requirements'))


def notify_enrolled(res):
    """Same 'Enrolled' e-mail the old Approve button sent. A mail failure never undoes a check-in."""
    try:
        from website.auth import send_application_status_email
        if res.get('email'):
            send_application_status_email(res['email'], res['name'], 'Enrolled', res['applicant_id'])
    except Exception as err:     # noqa: BLE001 - mail problems are logged only
        print(f"[WARN] enrollment e-mail not sent for applicant {res.get('applicant_id')}: {err}")


# ---------------------------------------------------------------------------
# Phase 6: control numbers
# ---------------------------------------------------------------------------

@checkin.route('/control-numbers')
def control_numbers():
    if session.get('user_role') not in service.CHECKIN_ROLES:
        return redirect(url_for('auth.admin_login'))
    from website.checkin import control
    terms = AcademicTerm.query.order_by(AcademicTerm.year_name.desc(), AcademicTerm.semester.desc()).all()
    term_id = request.args.get('term_id', type=int)
    search = (request.args.get('q') or '').strip()
    active = service.active_term()
    missing = 0
    if active:
        # 2026-12 perf: one query for the check-ins and one for the numbers already issued,
        # instead of control.for_student_term() per checked-in student.
        checked = {r[0] for r in db.session.execute(
            text("SELECT student_user_id FROM enrollment_checkins WHERE academic_term_id = :t AND active = 1"),
            {'t': active.id})}
        issued = {r[0] for r in db.session.execute(
            text("SELECT student_user_id FROM control_numbers WHERE academic_term_id = :t"),
            {'t': active.id})} if checked else set()
        missing = len(checked - issued)
    return render_template('checkin/control_numbers.html', sequences=control.sequences(),
                           rows=control.issued(term_id, search), terms=terms, term_id=term_id, q=search,
                           active=active, missing=missing, school_years=sorted({t.year_name for t in terms}, reverse=True),
                           active_page='control_numbers')


@checkin.route('/control-numbers/next', methods=['POST'])
def control_next():
    if session.get('user_role') not in service.CHECKIN_ROLES:
        return redirect(url_for('auth.admin_login'))
    from website.checkin import control
    try:
        nxt = control.set_next(_actor(), request.form.get('school_year'), request.form.get('next_number'))
        db.session.commit()
        flash('The next control number will be %s.' % nxt, 'success')
    except control.ControlNumberError as e:
        _fail(e)
    return redirect(url_for('checkin.control_numbers'))


@checkin.route('/control-numbers/backfill', methods=['POST'])
def control_backfill():
    if session.get('user_role') not in service.CHECKIN_ROLES:
        return redirect(url_for('auth.admin_login'))
    from website.checkin import control
    term = service.active_term()
    try:
        if term is None:
            raise control.ControlNumberError('There is no active academic term.')
        done = control.backfill(_actor(), term)
        db.session.commit()
        flash(('Issued %d control number(s): %s.' % (len(done), ', '.join(done[:20]) + (' …' if len(done) > 20 else '')))
              if done else 'Every checked-in student of the active term already has a control number.', 'success')
    except control.ControlNumberError as e:
        _fail(e)
    return redirect(url_for('checkin.control_numbers'))
