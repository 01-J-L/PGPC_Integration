"""2026-12 enrollment flow: section tools (registrar / administrator).

URL prefix: /admin/section-tools

* placement/context, placement/sections - JSON for the "Force to Enrolling" modal (C)
* arrange (+ preview / apply / undo)   - Sections -> Arrange Students (F)
"""

from flask import Blueprint, jsonify, request, session

from website import db
from website.sections import placement

section_tools = Blueprint('section_tools', __name__)

STAFF = placement.STAFF_ROLES


def _staff():
    return (session.get('user_role') or '') in STAFF


@section_tools.route('/placement/context')
def placement_context():
    if not _staff():
        return jsonify({'success': False, 'message': 'Unauthorized'}), 401
    try:
        ctx = placement.placement_context(request.args.get('ids', ''))
    except placement.PlacementError as e:
        return jsonify({'success': False, 'message': ' '.join(e.messages)}), 400
    finally:
        db.session.rollback()
    return jsonify(dict(ctx, success=True))


@section_tools.route('/placement/sections')
def placement_sections():
    """Active sections of the program and year (same_year_sections), with the seats left."""
    if not _staff():
        return jsonify({'success': False, 'message': 'Unauthorized'}), 401
    need = request.args.get('need', type=int) or 0
    try:
        exclude = placement.parse_ids(request.args.get('ids')) if request.args.get('ids') else ()
    except placement.PlacementError:
        exclude = ()
    rows = placement.section_options(request.args.get('program_id'), request.args.get('year'), need, exclude)
    db.session.rollback()
    return jsonify({'success': True, 'sections': rows})


# ---------------------------------------------------------------------------
# F: Sections -> Arrange Students (shuffle / rank by grade, preview -> apply -> undo)
# ---------------------------------------------------------------------------

def _actor():
    from website.curriculum.service import Actor
    return Actor(session.get('user_name'), session.get('user_role'))


def _arrange_args(src):
    from website.sections.year_rules import year_number
    year = (src.get('year') or '').strip()
    return {'program_id': (src.get('program_id') or '').strip(), 'year': str(year_number(year) or year),
            'method': src.get('method') or 'shuffle', 'target': src.get('target') or 'even',
            'seed': (src.get('seed') or '').strip() or None, 'include_finalized': src.get('include_finalized') == '1'}


@section_tools.route('/arrange')
def arrange():
    from flask import flash, redirect, render_template, url_for
    from website.models import Program
    from website.sections import arrange as A, arrange_service as svc
    if not _staff():
        flash('Only the registrar or an administrator can arrange sections.', 'danger')
        return redirect(url_for('auth.admin'))
    args = _arrange_args(request.args)
    term = svc.active_term()
    programs = Program.query.order_by(Program.title).all()
    sc = pv = None
    error = None
    if term is None:
        error = 'There is no active academic term.'
    elif args['program_id'] and args['year']:
        try:
            if request.args.get('preview') == '1':
                pv = svc.plan(args['program_id'], args['year'], args['method'], args['target'], args['seed'],
                              args['include_finalized'])
                sc = pv
            else:
                sc = svc.scope(args['program_id'], args['year'], args['include_finalized'])
        except A.ArrangeError as e:
            error = ' '.join(e.messages)
    hist = svc.history(args['program_id'] or None, int(args['year']) if args['year'].isdigit() else None,
                       term.id if term else None) if term else []
    latest = {}
    for b in hist:
        key = (b.program_id, b.year_level, b.academic_term_id)
        if b.undone_at is None and key not in latest:
            latest[key] = b.id
    # 2026-12-H: no rollback before rendering; it made every object (each program of the list) load again, one query each.
    # A preview writes nothing and the session is closed at the end of the request.
    return render_template('sections/arrange.html', programs=programs, args=args, term=term, sc=sc, pv=pv,
                           error=error, history=hist, latest_ids=set(latest.values()), methods=svc.methods(),
                           labels=A.METHOD_LABELS, extended=svc.extended(),
                           active_page='manage_sections')


@section_tools.route('/arrange/apply', methods=['POST'])
def arrange_apply():
    from flask import flash, redirect, url_for
    from website.sections import arrange as A, arrange_service as svc
    if not _staff():
        flash('Only the registrar or an administrator can arrange sections.', 'danger')
        return redirect(url_for('auth.admin'))
    args = _arrange_args(request.form)
    back = url_for('section_tools.arrange', program_id=args['program_id'], year=args['year'])
    try:
        batch, p = svc.apply(_actor(), args['program_id'], args['year'], args['method'], args['target'], args['seed'],
                             args['include_finalized'], request.form.get('fingerprint'))
        db.session.commit()
        moved = sum(1 for r in p['rows'] if r['old'] != r['new'])
        flash('Arrangement #%d applied: %d student(s) moved (%s).' % (batch.id, moved, A.METHOD_LABELS[batch.method]),
              'success')
        if p['kept']:
            flash('These subjects have no class in the new section and stayed in the old one: ' + '; '.join(p['kept'][:10])
                  + ('; and %d more student(s)' % (len(p['kept']) - 10) if len(p['kept']) > 10 else '') + '.', 'warning')
    except A.ArrangeError as e:
        db.session.rollback()
        flash(' '.join(e.messages), 'danger')
    except Exception as e:      # lock timeout / deadlock with a concurrent apply: one wins, this one is refused
        db.session.rollback()
        flash('The arrangement could not be applied and nothing was changed (%s). Preview again.' % e.__class__.__name__,
              'danger')
    return redirect(back)


@section_tools.route('/arrange/undo/<int:batch_id>', methods=['POST'])
def arrange_undo(batch_id):
    from flask import flash, redirect, url_for
    from website.sections import arrange as A, arrange_service as svc
    if not _staff():
        flash('Only the registrar or an administrator can arrange sections.', 'danger')
        return redirect(url_for('auth.admin'))
    try:
        batch, n = svc.undo(_actor(), batch_id)
        db.session.commit()
        flash('Arrangement #%d undone: %d student(s) back in their previous section.' % (batch.id, n), 'success')
        return redirect(url_for('section_tools.arrange', program_id=batch.program_id, year=batch.year_level))
    except A.ArrangeError as e:
        db.session.rollback()
        flash(' '.join(e.messages), 'danger')
    return redirect(request.referrer or url_for('section_tools.arrange'))
