"""2026-12 perf: the Enrollment Check-in queue must not rebuild every student's checklist.

The page ran `queue()` -> `checklist()` -> `finance.summary()` once per student BEFORE
paginating: ~38 queries per row (14,256 queries / 14 s for 372 rows on the test data, more on
the live term). The facts are now prefetched once and the balance is only computed for the
rows actually displayed. These tests pin the result to the old per-student loop.
"""

import pytest

from conftest import login_as
from test_phase3_regform import world, student_in, create                 # noqa: F401  (fixtures)
from test_phase4_finance import fees, finalized, run, reset_policy        # noqa: F401  (fixtures)
from test_phase5_checkin import ready_student


def set_policy(dbx, mode):
    dbx.x("INSERT INTO system_settings (setting_key, setting_value) VALUES ('enrollment_payment_policy', %s) "
          "ON DUPLICATE KEY UPDATE setting_value = VALUES(setting_value)", (mode,))
    if mode == 'minimum':
        dbx.x("INSERT INTO system_settings (setting_key, setting_value) VALUES ('enrollment_approval_min_payment', '1000') "
              "ON DUPLICATE KEY UPDATE setting_value = '1000'")


def _reference_queue(term, role=None, filters=None, include_eligible=False):
    """The original queue() body, kept as the oracle for the batched version."""
    from website.checkin import service as S
    from website.checkin import filters as F
    f = dict(filters or {})
    pre = {k: f.get(k) for k in ('program', 'year_level', 'academic_year', 'semester', 'section', 'enrollment_status', 'q')}
    statuses = S.CHECKIN_STATUSES + ((S.PRECLEAR_STATUS,) if include_eligible else ())
    apps = S.Applicant.query.filter(S.Applicant.application_status.in_(statuses),
                                    S.Applicant.student_user_id.isnot(None)) \
        .order_by(S.Applicant.last_name, S.Applicant.first_name, S.Applicant.applicant_id.desc()).all()
    rows = []
    for a in apps:
        if any(pre.values()) and not F.row_matches({'applicant': a}, {k: v for k, v in pre.items() if k != 'q'}):
            continue
        ci = S.active_checkin(a.student_user_id, term.id)
        if a.application_status == 'Enrolled' and ci is None and S._form(a.student_user_id, term.id) is None:
            continue
        if f.get('student_type') and S.student_kind(a, term.id) != f['student_type']:
            continue
        cl = S.checklist(a, term.id, role)
        if f.get('q') and not S.matches_search(a, f['q'], cl['control_number']):
            continue
        state = 'checked_in' if ci else ('ready' if cl['ready'] else 'pending')
        if f.get('checklist_status') and state != f['checklist_status']:
            continue
        rows.append({'applicant': a, 'cl': cl, 'state': state, 'checkin': ci,
                     'done': sum(1 for i in cl['items'] if i['met']), 'total': len(cl['items'])})
    return rows


def _snapshot(rows):
    return [(r['applicant'].applicant_id, r['state'], r['done'], r['total'], r['cl']['kind'],
             r['cl']['control_number'], tuple(r['cl']['blockers']), tuple(r['cl']['preflight']),
             r['cl']['ready'], r['cl']['policy_ok'], r['cl']['policy_why'],
             tuple((i['req'].code, i['met'], i['approved'], i['can_act'], i['detail'], i['by'],
                    i['dp']['state'] if i['dp'] else None) for i in r['cl']['items']),
             r['cl']['override'].id if r['cl']['override'] else None,
             r['cl']['summary']['remaining'], r['cl']['summary']['payment_status'])
            for r in rows]


def _compare(app, world, filters=None, include_eligible=False, role=None):
    from website.checkin import service as S

    def fn():
        term = S.active_term()
        got = S.queue(term, filters=filters, include_eligible=include_eligible, role=role, light=True)
        S.fill_queue_summaries(got, term.id)       # what the page does for the visible rows
        ref = _reference_queue(term, role=role, filters=filters, include_eligible=include_eligible)
        return _snapshot(got), _snapshot(ref)
    return run(app, fn)


def test_batched_queue_matches_the_per_student_checklist(app, client, dbx, world, fees, reset_policy):
    set_policy(dbx, 'clearance')
    ready_student(app, client, dbx, world)                 # finalized + documents + clearance
    finalized(client, dbx, world, enroll=False)            # finalized form, no approvals
    student_in(dbx, world, section='1B')                   # no form yet
    finalized(client, dbx, world, enroll=True)             # checked in
    old = student_in(dbx, world, section='1A')             # Enrolled last term, no form: skipped
    dbx.x("UPDATE applicants SET application_status='Enrolled' WHERE applicant_id=%s", (old['applicant_id'],))
    old_with_form = student_in(dbx, world, section='1A')   # Enrolled, but enrolling for this term
    dbx.x("UPDATE applicants SET application_status='Enrolled' WHERE applicant_id=%s", (old_with_form['applicant_id'],))
    create(client, old_with_form, world['t1'])

    for f in ({}, {'program': world['title']}, {'program': world['title'], 'checklist_status': 'pending'},
              {'program': world['title'], 'checklist_status': 'ready'},
              {'program': world['title'], 'checklist_status': 'checked_in'},
              {'program': world['title'], 'student_type': 'new'}):
        got, ref = _compare(app, world, f)
        assert got == ref, f
    got, ref = _compare(app, world, {'program': world['title']})
    assert got and any(r[1] == 'checked_in' for r in got)


@pytest.mark.parametrize('mode', ['minimum', 'partial'])
def test_batched_queue_matches_under_a_payment_policy(app, client, dbx, world, fees, reset_policy, mode):
    set_policy(dbx, mode)
    finalized(client, dbx, world, enroll=False)
    student_in(dbx, world, section='1B')
    got, ref = _compare(app, world, {'program': world['title']})
    assert got == ref
    assert got


def test_batched_queue_matches_with_a_down_payment_rule(app, client, dbx, world, fees, reset_policy):
    set_policy(dbx, 'minimum')
    dbx.x("INSERT INTO down_payment_rules (target_year, semester, course, year_level, amount, is_active) "
          "VALUES ('All','All',%s,'All',1000,1)", (world['title'],))
    try:
        finalized(client, dbx, world, enroll=False)
        student_in(dbx, world, section='1B')
        got, ref = _compare(app, world, {'program': world['title']})
        assert got == ref
        assert got
    finally:
        dbx.x("DELETE FROM down_payment_rules WHERE course=%s", (world['title'],))


def _query_count(app, fn):
    from sqlalchemy import event
    from website import db
    with app.app_context():
        n = {'q': 0}

        def before(conn, cursor, statement, params, context, executemany):
            n['q'] += 1

        event.listen(db.engine, 'before_cursor_execute', before)
        try:
            fn()
        finally:
            event.remove(db.engine, 'before_cursor_execute', before)
            db.session.remove()
        return n['q']


def test_queue_query_count_does_not_grow_with_the_number_of_students(app, client, dbx, world, fees, reset_policy):
    """The page was ~38 queries per student. The light queue must stay flat."""
    set_policy(dbx, 'clearance')
    for _ in range(2):
        student_in(dbx, world, section='1A')
    from website.checkin import service as S
    f = {'program': world['title']}
    base = _query_count(app, lambda: S.queue(S.active_term(), filters=f, light=True))
    for _ in range(8):
        student_in(dbx, world, section='1B')
    more = _query_count(app, lambda: S.queue(S.active_term(), filters=f, light=True))
    assert base < 80
    assert more - base <= 5, 'per-student queries are back (%d -> %d)' % (base, more)


def test_queue_page_fills_the_balance_of_the_displayed_rows(app, client, dbx, world, fees, reset_policy):
    """The balance is computed after pagination, but the visible page must still show it."""
    set_policy(dbx, 'clearance')
    s = finalized(client, dbx, world, enroll=True)        # official assessment: 4,200.75 due
    login_as(client, 'registrar', name='Reg One')
    html = client.get('/admin/enrollment-checkin/',
                      query_string={'program': world['title'], 'state': 'checked_in'}).get_data(as_text=True)
    assert str(s['applicant_id']) in html and '4,200.75' in html
