"""2026-12 (H): the student Clearance view model and the single student sidebar."""
import datetime
import os

from flask import render_template

from website.student_clearance import clearance_view, office_for

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def line(code, kind='manual', roles=('registrar', 'admin'), met=False, row=None, approvable=True, detail='', **kw):
    d = {'code': code, 'label': code.title(), 'description': None, 'kind': kind, 'roles': list(roles), 'approvable': approvable,
         'met': met, 'required': True, 'row_status': row, 'approved_at': kw.get('at'), 'revoke_reason': kw.get('reason'),
         'detail': detail}
    return d


def test_offices():
    assert office_for('x', 'X', 'manual', ['accounting', 'admin']) == 'Accounting Office'
    assert office_for('x', 'X', 'manual', ['registrar', 'admin']) == "Registrar's Office"
    assert office_for('x', 'X', 'manual', ['osa']) == 'Office of Student Affairs'
    assert office_for('x', 'X', 'manual', ['admin']) == 'Administration'
    assert office_for('dean', 'Dean approval', 'manual', ['admin']) == 'Dean approval'
    assert office_for('regform', 'R', 'regform', ['registrar']) == "Registrar's Office"


def test_states_summary_and_privacy():
    at = datetime.datetime(2026, 12, 1, 9, 30)
    v = clearance_view([
        line('regform', kind='regform', met=False, approvable=False, detail='Registration form is draft.'),
        line('documents', met=True, row='approved', at=at),
        line('library', roles=('osa',), row='revoked', reason='Unreturned book'),
        line('payment', kind='payment', roles=('accounting', 'admin'), approvable=False, met=True,
             detail='Deferred payment #3 authorized by Juan Staff.'),
        line('custom', roles=('accounting',)),
    ], 'Enrolling', False)
    by = {l['code']: l for l in v['lines']}
    assert by['regform']['state'] == 'auto_pending' and by['regform']['automatic'] and 'draft' in by['regform']['detail']
    assert by['documents']['state'] == 'approved' and by['documents']['date'] == at
    assert by['library']['state'] == 'revoked' and by['library']['reason'] == 'Unreturned book'
    assert by['payment']['state'] == 'met' and 'Juan Staff' not in by['payment']['detail']        # no staff names
    assert by['custom']['state'] == 'pending' and by['custom']['what_to_do'] == 'Wait for the Accounting Office to approve.'
    assert by['documents']['what_to_do'] is None
    assert (v['cleared'], v['total'], v['percent'], v['state']) == (2, 5, 40, 'In progress')


def test_overall_state():
    ok = [line('documents', met=True, row='approved')]
    assert clearance_view(ok, 'Enrolling', False)['state'] == 'Ready for enrollment'
    assert clearance_view(ok, 'Eligible for Enrollment', False)['state'] == 'In progress'      # not submitted yet
    assert clearance_view(ok, 'Enrolled', True)['state'] == 'Enrolled'
    assert clearance_view([line('documents')], 'Enrolling', False)['state'] == 'Not started'
    assert clearance_view([], 'Enrolling', False)['percent'] == 0


def test_payment_hints():
    v = clearance_view([line('payment', kind='payment', approvable=False)], 'Enrolling', False)
    assert v['lines'][0]['what_to_do'] == 'Pay the down payment at the Cashier.'
    v = clearance_view([line('payment', kind='payment', roles=('accounting',), approvable=True)], 'Enrolling', False)
    assert v['lines'][0]['what_to_do'] == 'See the Accounting Office for your clearance.'
    v = clearance_view([line('documents')], 'Enrolling', False)
    assert v['lines'][0]['what_to_do'] == 'Submit your documents in My Documents.'


def test_sidebar_partial_highlights_and_lists_clearance(app):
    with app.test_request_context():
        html = render_template('_student_sidebar.html', active_page='clearance')
        assert 'id="ssb-clearance" aria-current="page"' in html and 'Clearance' in html
        for key in ('dashboard', 'statement', 'grades', 'downloads', 'messenger', 'password'):
            assert 'id="ssb-%s"' % key in html


def test_every_student_page_uses_the_one_sidebar():
    tpl = os.path.join(ROOT, 'website', 'templates')
    staff = {'admin_base.html', 'accounting_base.html', 'cashier_base.html'}
    for name in os.listdir(tpl):
        if not name.endswith('.html') or name in staff:
            continue
        src = open(os.path.join(tpl, name), encoding='utf-8').read()
        assert '<aside id="sidebar"' not in src or name == '_student_sidebar.html', name
    for name in ('pending_application.html', 'student_grades.html', 'student_statement.html', 'student_payment_history.html',
                 'student_downloads.html', 'student_messenger.html', 'change_password.html', 'student_clearance.html'):
        assert "{% include '_student_sidebar.html' %}" in open(os.path.join(tpl, name), encoding='utf-8').read(), name
