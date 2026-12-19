"""2026-12-D admin tools (URL prefix /admin/tools).

F1 Form Settings, F2 Irregular Students Masterlist, F3 Edit Student (info + Student ID),
F4 Section transfer, F10 Delete student. Every route checks the role on the server; every POST
is covered by the global CSRFProtect. Services raise AdminToolError; routes flash and roll back.
"""

import json

from flask import Blueprint, Response, abort, flash, redirect, render_template, request, session, url_for

from website import db
from website.admin_tools import common
from website.admin_tools.common import AdminToolError, current_actor, role_ok

admin_tools = Blueprint('admin_tools', __name__)

FORM_SETTINGS_ADMIN = ('admin',)
FORM_SETTINGS_REGISTRAR = ('registrar',)          # Enrollment form (and its uploads) only


def _deny(message='You do not have permission to use this page.'):
    flash(message, 'danger')
    return redirect(url_for('auth.admin'))


def _fail(e):
    db.session.rollback()
    flash(' '.join(e.messages) if isinstance(e, AdminToolError) else str(e), 'danger')


def _stats():
    try:
        from website.auth import _get_all_applications_and_stats
        return _get_all_applications_and_stats()[1]
    except Exception:
        return {}


# ---------------------------------------------------------------------------
# F1 Form Settings
# ---------------------------------------------------------------------------

def _local_path(target):
    """Pentest 2026-12-19 (N-5): only a path on this site. Browsers read '/\\host' as '//host',
    so a backslash is refused too, as is anything with a scheme or a host."""
    from urllib.parse import urlsplit
    if not target or not target.startswith('/') or '\\' in target or target.startswith('//'):
        return False
    parts = urlsplit(target)
    return not parts.scheme and not parts.netloc and not any(ord(ch) < 32 for ch in target)


@admin_tools.route('/form-settings/switch', methods=['POST'])
def form_settings_switch():
    """2026-12-H (CR-1): one of the three switches on top of Form Settings."""
    from website import feature_flags, form_settings as fs
    scope = _form_settings_scope()
    if scope is None:
        return _deny()
    action, value = request.form.get('switch'), request.form.get('value')
    needs = {'admission': 'admission', 'enrollment': 'enrollment', 'upload': 'documents'}.get(action)
    tab = request.form.get('tab') or scope['forms'][0]
    if needs is None or value not in ('0', '1'):
        flash('Unknown switch.', 'danger')
    elif needs not in scope['forms']:
        flash('Only an administrator can change this switch.', 'danger')
    elif not feature_flags.enabled(fs.EXTENDED_FLAG):
        flash('Turn on "H CR-1" in Feature Flags first.', 'danger')
    else:
        changed = fs.set_switch(current_actor(), action, value == '1')
        db.session.commit()
        flash('%s is %s. It applies to the next page a student opens.' % (fs.SWITCHES[action][1], 'ON' if value == '1' else 'OFF')
              if changed else 'No change to save.', 'success' if changed else 'info')
    return redirect(url_for('admin_tools.form_settings', tab=tab))


def _form_settings_scope():
    """Which forms/sections the signed-in user may change: None = not allowed."""
    if role_ok(FORM_SETTINGS_ADMIN):
        return {'forms': ('admission', 'enrollment', 'uploads', 'documents'), 'upload_sections': None}
    if role_ok(FORM_SETTINGS_REGISTRAR):
        return {'forms': ('enrollment', 'uploads', 'documents'), 'upload_sections': ('enrollment_docs',)}
    return None


@admin_tools.route('/form-settings', methods=['GET', 'POST'])
def form_settings():
    from website import form_settings as fs
    scope = _form_settings_scope()
    if scope is None:
        return _deny()
    from website import feature_flags
    extended = feature_flags.enabled(fs.EXTENDED_FLAG)
    can_switch = {a: need in scope['forms'] for a, need in (('admission', 'admission'), ('enrollment', 'enrollment'), ('upload', 'documents'))}
    if extended:                              # the "documents" tab is the Upload Files switch on top of the page now
        scope = dict(scope, forms=tuple(x for x in scope['forms'] if x != fs.DOCUMENTS_TAB))
    tab = request.values.get('tab') or scope['forms'][0]
    if tab not in scope['forms']:
        tab = scope['forms'][0]
    if request.method == 'POST':
        if tab == fs.DOCUMENTS_TAB:
            try:
                # The form posts a hidden "0" and, when ticked, a checkbox "1" under the
                # same name; .get() would always return the hidden "0".
                wanted = '1' in request.form.getlist('documents_upload')
                change = fs.set_enrolled_uploads(current_actor(), wanted)
                db.session.commit()
                if change:
                    flash('%s saved: students can %s upload documents.' % (
                        fs.DOCUMENTS_TAB_LABEL, 'now' if wanted else 'no longer'), 'success')
                else:
                    flash('No change to save.', 'info')
            except (ValueError, AdminToolError) as e:
                db.session.rollback()
                flash(str(e), 'danger')
            return redirect(url_for('admin_tools.form_settings', tab=tab))
        posted = {}
        allowed_sections = scope['upload_sections']
        keys = [f.key for f in fs.fields(tab)] + [fs.SECTION_PREFIX + s for s, _ in fs.SECTIONS[tab]]
        for key in keys:
            f = fs.field(tab, key)
            if tab == 'uploads' and allowed_sections is not None:
                sec = f.section if f else key[len(fs.SECTION_PREFIX):]
                if sec not in allowed_sections:
                    continue
            if ('v__' + key) not in request.form:
                continue              # not on the submitted page: leave that switch as it is
            posted[key] = {'visible': request.form.get('v__' + key) == '1',
                           'required': request.form.get('r__' + key) == '1',
                           'editable': request.form.get('e__' + key, '1') == '1'}
        editable = None
        if tab in fs.EDITABLE_KEYS and not extended:
            editable = request.form.get('form_editable') == '1'
        try:
            changes, edit_change = fs.save(current_actor(), tab, posted, editable=editable)
            db.session.commit()
            n = len(changes) + (1 if edit_change else 0)
            flash('%s saved: %d change(s). They apply to the student forms immediately.' % (fs.FORM_LABELS[tab], n)
                  if n else 'No change to save.', 'success' if n else 'info')
        except (ValueError, AdminToolError) as e:
            db.session.rollback()
            flash(str(e), 'danger')
        return redirect(url_for('admin_tools.form_settings', tab=tab))
    from sqlalchemy import text
    toggles = {r[0]: r[1] for r in db.session.execute(text(
        "SELECT setting_key, setting_value FROM system_settings WHERE setting_key IN "
        "('admission_open_new', 'admission_open_old')"))}
    if tab == fs.DOCUMENTS_TAB:
        return render_template('admin_tools/form_settings.html', tab=tab, scope=scope, sections=[], fs=fs, switches=None,
                               form_editable=None, documents_upload_allowed=fs.enrolled_uploads_allowed(),
                               admission_open_new=toggles.get('admission_open_new', 'true') != 'false',
                               admission_open_old=toggles.get('admission_open_old', 'true') != 'false',
                               stats=_stats(), active_page='form_settings')
    eff = fs.effective(tab)
    rows = fs._rows(tab)
    sections = []
    for sec, label in fs.SECTIONS[tab]:
        srow = rows.get(fs.SECTION_PREFIX + sec)
        locked = tab == 'uploads' and scope['upload_sections'] is not None and sec not in scope['upload_sections']
        sections.append({'key': sec, 'label': label, 'visible': True if srow is None else bool(srow['is_visible']),
                         'locked': locked,
                         'fields': [(f, eff[f.key], (rows.get(f.key) or {}).get('is_visible', True))
                                    for f in fs.fields(tab) if f.section == sec]})
    return render_template('admin_tools/form_settings.html', tab=tab, scope=scope, sections=sections, fs=fs,
                           switches=fs.switch_panel() if extended else None, can_switch=can_switch,
                           form_editable=fs.form_editable(tab) if tab in fs.EDITABLE_KEYS and not extended else None,
                           admission_open_new=toggles.get('admission_open_new', 'true') != 'false',
                           admission_open_old=toggles.get('admission_open_old', 'true') != 'false',
                           stats=_stats(), active_page='form_settings')


# ---------------------------------------------------------------------------
# F2 Irregular Students Masterlist
# ---------------------------------------------------------------------------

@admin_tools.route('/irregular-masterlist')
def irregular_masterlist():
    from website.admin_tools import irregular
    if not role_ok(common.MASTERLIST_VIEW_ROLES):
        return _deny()
    term = common.active_term()
    term_id = request.args.get('term_id', type=int) or (term.id if term else None)
    f = {k: (request.args.get(k) or '').strip() for k in ('program', 'year_level', 'section_id', 'status', 'q')}
    data = irregular.rows(term_id, f['program'], f['year_level'], f['section_id'], f['status'], f['q'])
    opts = irregular.options(term_id)
    t = next((x for x in opts['terms'] if x['id'] == term_id), None)
    term_label = ('%s %s' % (t['year_name'], t['semester'])) if t else ''
    parts = []
    if f['program']:
        p = next((x for x in opts['programs'] if x['program_id'] == f['program']), None)
        parts.append('Program: %s' % ((p or {}).get('program_code') or f['program']))
    if f['year_level']:
        parts.append('Year: %s' % irregular.YEAR_LABELS.get(int(f['year_level']), f['year_level']) if f['year_level'].isdigit() else f['year_level'])
    if f['section_id']:
        s = next((x for x in opts['sections'] if str(x['id']) == f['section_id']), None)
        parts.append('Section: %s %s' % ((s or {}).get('program_code') or '', (s or {}).get('section_name') or ''))
    if f['status']:
        parts.append('Reg form: %s' % f['status'])
    if f['q']:
        parts.append('Search: "%s"' % f['q'])
    filters_label = '; '.join(parts) or 'All irregular students of the term'
    if request.args.get('export') == 'xlsx':
        body = irregular.to_xlsx(data, term_label, filters_label)
        return Response(body, mimetype='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
                        headers={'Content-Disposition': 'attachment; filename=irregular_students_%s.xlsx'
                                 % term_label.replace(' ', '_').replace('/', '-')})
    template = 'admin_tools/irregular_masterlist_print.html' if request.args.get('print') == '1' \
        else 'admin_tools/irregular_masterlist.html'
    return render_template(template, rows=data, f=f, term_id=term_id, term_label=term_label, opts=opts,
                           filters_label=filters_label, stats=_stats(), active_page='irregular_masterlist',
                           read_only=not role_ok(common.STAFF_EDIT_ROLES))


# ---------------------------------------------------------------------------
# GWA consolidation of a term (registrar and administrator: every program)
# ---------------------------------------------------------------------------

GWA_ROLES = ('admin', 'registrar')


def _gwa(export):
    from website.grading import classes as C, gwa
    if not role_ok(GWA_ROLES):
        return _deny()
    ctx, programs = gwa.page_data(request.args, None, C.current_term())
    if export:
        if ctx['term'] is None:
            flash('There is no academic term.', 'danger')
            return redirect(url_for('admin_tools.gwa_consolidation'))
        return gwa.export_response(ctx['sheets'], ctx['term'], programs, ctx['summary'])
    args = {k: v for k, v in request.args.items() if k in ('term_id', 'program', 'drafts', 'year', 'section', 'kind')}
    return render_template('admin_tools/gwa.html', page_url=url_for('admin_tools.gwa_consolidation'),
                           export_url=url_for('admin_tools.gwa_consolidation_export', **args),
                           stats=_stats(), active_page='gwa_consolidation', **ctx)


@admin_tools.route('/gwa')
def gwa_consolidation():
    return _gwa(False)


@admin_tools.route('/gwa/export')
def gwa_consolidation_export():
    return _gwa(True)


# ---------------------------------------------------------------------------
# F3 Edit student information and Student ID
# ---------------------------------------------------------------------------

@admin_tools.route('/student/<int:applicant_id>/edit', methods=['GET', 'POST'])
def edit_student(applicant_id):
    from website.admin_tools import student_edit as se
    from website import psgc
    if not role_ok(common.STAFF_EDIT_ROLES):
        return _deny('Only the Registrar or an administrator can edit student information.')
    cur = se.load(applicant_id)
    if cur is None:
        abort(404)
    if request.method == 'POST':
        try:
            data = {c: request.form.get(c) for c in se.COLUMNS if c in request.form}
            if 'old_student_id' in request.form:
                data['old_student_id'] = request.form.get('old_student_id')
            address, street = None, None
            if request.form.get('address_mode') == 'psgc':
                try:
                    address, street = psgc.from_form(request.form)
                except psgc.AddressError as e:
                    raise AdminToolError(str(e))
                for c in ('permanent_address_street_barangay', 'permanent_address_city_municipality',
                          'permanent_address_province'):
                    data.pop(c, None)            # the dropdowns decide these three
            res = se.edit_student(current_actor(), applicant_id, data, request.form.get('reason'), address, street)
            db.session.commit()
            msg = []
            if res['id_change']:
                msg.append('Student ID changed from %s to %s.' % (res['id_change'][0] or '(none)', res['id_change'][1]))
            if res['changed']:
                msg.append('%d field(s) updated.' % len(res['changed']))
            flash(' '.join(msg) or 'Nothing changed.', 'success' if msg else 'info')
            return redirect(url_for('admin_tools.edit_student', applicant_id=applicant_id))
        except AdminToolError as e:
            _fail(e)
            cur = dict(cur, **{k: v for k, v in request.form.items() if k in se.COLUMNS or k == 'old_student_id'})
    pre = psgc.preselect(cur)
    from website.finance.student_assistants import is_student_assistant
    term = common.active_term()
    return render_template('admin_tools/edit_student.html', a=cur, se=se, history=se.history(applicant_id), pre=pre,
                           psgc_edition=psgc.edition(), stats=_stats(), active_page='enrolled',
                           is_sa=is_student_assistant(cur['student_user_id'], term.id if term else None),
                           is_admin=role_ok(common.ADMIN_ROLES))


# ---------------------------------------------------------------------------
# F4 Section transfer
# ---------------------------------------------------------------------------

@admin_tools.route('/student/<int:applicant_id>/transfer-section', methods=['GET', 'POST'])
def transfer_section(applicant_id):
    from website.admin_tools import section_transfer as st
    if not role_ok(common.STAFF_EDIT_ROLES):
        return _deny('Only the Registrar or an administrator can transfer a student to another section.')
    if request.method == 'POST':
        try:
            res = st.transfer(current_actor(), applicant_id, request.form.get('section_id'), request.form.get('reason'),
                              override=request.form.get('override') == '1',
                              move_lines=request.form.get('move_lines') or 'block')
            db.session.commit()
            flash('Transferred from %s to %s.%s%s' % (
                res['from'] or '(no section)', res['to'],
                (' Subjects moved: %s.' % ', '.join(res['moved'])) if res['moved'] else '',
                (' Kept in their sections: %s.' % ', '.join(res['kept'])) if res['kept'] else ''), 'success')
            nxt = request.form.get('next') or ''
            if _local_path(nxt):
                return redirect(nxt)
            return redirect(url_for('admin_tools.transfer_section', applicant_id=applicant_id))
        except AdminToolError as e:
            _fail(e)
    try:
        ctx = st.context(applicant_id)
    except AdminToolError:
        abort(404)
    return render_template('admin_tools/transfer_section.html', c=ctx, stats=_stats(), active_page='enrolled',
                           next_url=request.args.get('next') or '')


# ---------------------------------------------------------------------------
# F10 Delete student
# ---------------------------------------------------------------------------

@admin_tools.route('/student/<int:applicant_id>/delete', methods=['GET', 'POST'])
def delete_student(applicant_id):
    from website.admin_tools import delete_student as ds
    if not role_ok(common.ADMIN_ROLES):
        return _deny('Only an administrator can delete a student.')
    if request.method == 'POST' and request.form.get('action') == 'archive':
        # 2026-12-E (delete fix): hide the student; nothing is deleted
        try:
            row = ds.archive(current_actor(), applicant_id, request.form.get('confirm_text'), request.form.get('reason'))
            db.session.commit()
            flash('Student %s archived: hidden from the application lists and unable to log in. Payments, receipts and '
                  'reports are unchanged.' % row.student_name, 'success')
            return redirect(url_for('auth.admin_all_applications'))
        except AdminToolError as e:
            _fail(e)
    elif request.method == 'POST':
        try:
            res = ds.delete(current_actor(), applicant_id, request.form.get('confirm_text'), request.form.get('reason'),
                            money_confirmed=request.form.get('confirm_money') == '1')
            db.session.commit()
            flash('Student %s deleted. %d row(s) removed; a copy is kept in the deletion archive (#%d).'
                  % (res['name'], sum(res['counts'].values()), res['archive_id']), 'success')
            return redirect(url_for('auth.admin_all_applications'))
        except AdminToolError as e:
            _fail(e)
        except Exception as e:                       # any database error: nothing was deleted
            db.session.rollback()
            flash('The student was NOT deleted (the change was rolled back): %s' % e, 'danger')
    try:
        info = ds.preview(applicant_id)
    except AdminToolError:
        abort(404)
    return render_template('admin_tools/delete_student.html', info=info, stats=_stats(), active_page='all_applications')


@admin_tools.route('/archived-students', methods=['GET', 'POST'])
def archived_students():
    """2026-12-E (delete fix): archived students (admin) with Restore."""
    from website.admin_tools import delete_student as ds
    if not role_ok(common.ADMIN_ROLES):
        return _deny('Only an administrator can see archived students.')
    if request.method == 'POST':
        try:
            ds.restore(current_actor(), request.form.get('archive_id'), request.form.get('reason'))
            db.session.commit()
            flash('Student restored: visible again and able to log in.', 'success')
        except AdminToolError as e:
            _fail(e)
        return redirect(url_for('admin_tools.archived_students'))
    rows = []
    if ds._archive_ready():
        from website.models import ArchivedStudent
        rows = ArchivedStudent.query.order_by(ArchivedStudent.restored_at.isnot(None), ArchivedStudent.archived_at.desc()).all()
    return render_template('admin_tools/archived_students.html', rows=rows, ready=ds._archive_ready(), stats=_stats(),
                           active_page='all_applications')


@admin_tools.route('/feature-flags', methods=['GET', 'POST'])
def feature_flags_page():
    """2026-12-E: switch a change request off (or on) without a deploy (admin, audited)."""
    from website import feature_flags as ff
    if not role_ok(common.ADMIN_ROLES):
        return _deny('Only an administrator can change feature flags.')
    if request.method == 'POST':
        key = request.form.get('flag')
        if key not in ff.FLAGS:
            flash('Unknown flag.', 'danger')
            return redirect(url_for('admin_tools.feature_flags_page'))
        value = '1' if request.form.get('value') == '1' else '0'
        if key == 'h7_automatic_term':                   # this switch checks the term dates first
            flash('Use Academic Term to switch the automatic term change; it checks the dates first.', 'info')
            return redirect(url_for('auth.admin_manage_academic_term') + '#term-change')
        before = '1' if ff.enabled(key) else '0'
        ff.save(key, value)
        common.audit('feature_flag', current_actor(), {'flag': key, 'before': before, 'after': value})
        db.session.commit()
        flash('%s is now %s.' % (key, 'ON' if value == '1' else 'OFF'), 'success')
        return redirect(url_for('admin_tools.feature_flags_page'))
    return render_template('admin_tools/feature_flags.html', flags=ff.all_flags(), stats=_stats(), active_page='feature_flags')


# ---------------------------------------------------------------------------
# 2026-12-H (CR-4): undo Dropped / Not Enrolled
# ---------------------------------------------------------------------------

@admin_tools.route('/undo-status', methods=['GET', 'POST'])
def undo_status():
    """GET shows what will be restored (?ids=1,2 or ?batch=...; without either: the recent batches).
    POST restores. Everything is decided again on the server with the rows locked."""
    from website.admin_tools import status_undo as su
    from website.sections.placement import PlacementError, parse_ids
    if not role_ok(common.STAFF_EDIT_ROLES):
        return _deny('Only the Registrar or an administrator can undo a dropped student.')
    if not su.enabled():
        return _deny('Undo is switched off, or the database migration 0033 has not been applied yet.')
    batch = (request.values.get('batch') or '').strip()
    raw = request.values.get('ids') or ''
    try:
        ids = parse_ids(raw) if raw else (su.batch_members(batch) if batch else [])
    except PlacementError as e:
        flash(' '.join(e.messages), 'danger')
        ids = []
    if request.method == 'POST' and ids:
        choices = {i: request.form['status_%d' % i] for i in ids if request.form.get('status_%d' % i)}
        try:
            done, refused = su.restore(current_actor(), ids, request.form.get('reason'), choices)
            db.session.commit()
        except AdminToolError as e:
            _fail(e)
            return redirect(url_for('admin_tools.undo_status', ids=raw or None, batch=batch or None))
        except Exception as e:                      # lock timeout / deadlock: nothing was changed
            db.session.rollback()
            flash('Nothing was restored (%s). Try again.' % e.__class__.__name__, 'danger')
            return redirect(url_for('admin_tools.undo_status', ids=raw or None, batch=batch or None))
        for p in done:
            flash('%s is "%s" again.%s' % (p['name'], p['target'], ' ' + ' '.join(p['notes']) if p['notes'] else ''),
                  'warning' if p['notes'] else 'success')
        for p in refused:
            flash('%s was not changed: %s' % (p['name'], p['refusal']), 'danger')
        from website.auth import send_status_restored_email
        for p in done:
            send_status_restored_email(p['applicant_id'], p['target'])
        return redirect(url_for('auth.admin_not_enrolled_applications' if done and done[0]['current'] == 'Not Enrolled'
                                else 'auth.admin_dropped_applications'))
    plans = su.plans(ids) if ids else []
    batches = su.recent_batches() if not ids else []
    db.session.rollback()
    return render_template('admin_tools/undo_status.html', plans=plans, batches=batches, ids=','.join(map(str, ids)), batch=batch,
                           stats=_stats(), active_page='dropped')
