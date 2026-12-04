"""2026-12 perf: the Accounting list pages batch their per-student queries.

Before this round the pages ran the per-student helpers in a loop:
`summary()` (~14 queries), `down_payment_status()` (~27), `voucher_quote()` (~16),
`student_statement()` (~5) and `control.for_student_term()` (~2). These tests pin the
batched helpers to the original per-student results and keep the query count flat as the
number of students grows.
"""

from decimal import Decimal

import pytest

from conftest import login_as
from test_phase3_regform import world, student_in, create                 # noqa: F401  (fixtures)
from test_phase4_finance import fees, finalized, run, reset_policy        # noqa: F401  (fixtures)
from test_2026_12_master import down, pay                                # noqa: F401  (helpers)


def fin():
    from website.finance import service
    return service


def _freeze(value):
    if isinstance(value, dict):
        return tuple(sorted((k, _freeze(v)) for k, v in value.items()))
    if isinstance(value, (list, tuple)):
        return tuple(_freeze(v) for v in value)
    if isinstance(value, Decimal):
        return str(value)
    if hasattr(value, 'id') and value.__class__.__name__ in (
            'EnrollmentAssessment', 'AcademicTerm', 'Payment', 'Applicant'):
        return '%s:%s' % (value.__class__.__name__, value.id)
    return value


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


def test_summary_bulk_matches_the_per_student_summary(app, client, dbx, world, fees):
    a = finalized(client, dbx, world, enroll=True)
    b = finalized(client, dbx, world, enroll=True)
    c = finalized(client, dbx, world, enroll=False)
    d = student_in(dbx, world, section='1B')
    down(app, d, world['t1'], 1500)
    with app.app_context():
        from website.models import EnrollmentAssessment
        ea = EnrollmentAssessment.query.filter_by(student_user_id=b['student_user_id'],
                                                  academic_term_id=world['t1']).first()
        aid = ea.items[0].assessment_id
    pay(app, b, aid, 500)
    ids = [s['student_user_id'] for s in (a, b, c, d)]

    def compare():
        bulk = fin().summary_bulk(ids, world['t1'])
        return [(sid, _freeze(fin().summary(sid, world['t1'])), _freeze(bulk[sid])) for sid in ids]
    for sid, one, many in run(app, compare):
        assert one == many, 'summary_bulk differs for student %s' % sid


def test_statements_batch_matches_the_per_student_statement(app, client, dbx, world, fees):
    from website.finance import statement as st
    finalized(client, dbx, world, enroll=True)
    finalized(client, dbx, world, enroll=True)
    finalized(client, dbx, world, enroll=False)
    student_in(dbx, world, section='1B')
    f = {'course': world['title']}

    def compare():
        got = st.statements(f)
        ref = [(student['applicant_id'], _freeze(st.student_statement(st.applicant_ids_for(student))))
               for student in st.search_students(f)]
        return [(s['applicant_id'], _freeze(t)) for s, t in got], ref
    got, ref = run(app, compare)
    assert got == ref
    assert got


def test_voucher_quotes_bulk_matches_the_per_student_quote(app, client, dbx, world, fees):
    s1 = finalized(client, dbx, world, enroll=True)
    s2 = finalized(client, dbx, world, enroll=True)
    for s in (s1, s2):
        dbx.x("UPDATE applicants SET permanent_address_city_municipality='Padre Garcia' WHERE applicant_id=%s",
              (s['applicant_id'],))

    def compare():
        from website import db
        from website.models import AcademicTerm
        term = db.session.get(AcademicTerm, world['t1'])
        ids = [s1['applicant_id'], s2['applicant_id']]
        bulk = fin().voucher_quotes_bulk(ids, term)
        return [(aid, _freeze(fin().voucher_quote(aid, term)), _freeze(bulk[aid])) for aid in ids]
    for aid, one, many in run(app, compare):
        assert one == many, 'voucher_quotes_bulk differs for applicant %s' % aid


def test_down_payment_note_bulk_matches_the_per_student_note(app, client, dbx, world, fees):
    forms = [finalized(client, dbx, world, enroll=False) for _ in range(3)]
    plain = [student_in(dbx, world, section='1B') for _ in range(2)]
    down(app, plain[0], world['t1'], 1500)
    ids = [s['student_user_id'] for s in forms + plain]

    def compare():
        from website import db
        from website.models import AcademicTerm
        term = db.session.get(AcademicTerm, world['t1'])
        ctx = fin()._dp_prefetch(term, ids, with_notes=True)
        out = []
        for s in forms + plain:
            raw = ctx['valid_dp'].get(s['student_user_id'])
            note = fin()._dp_note_from(s['student_user_id'], s['applicant_id'], term, ctx,
                                       raw['status'] if raw else None)
            out.append((s['student_user_id'],
                        fin().down_payment_note(s['student_user_id'], s['applicant_id'], term,
                                                raw['status'] if raw else None), note))
        return out
    for sid, one, many in run(app, compare):
        assert one == many, 'down payment note differs for student %s' % sid


def test_down_payment_prefetch_query_count_is_flat(app, client, dbx, world, fees):
    first = [student_in(dbx, world, section='1A') for _ in range(2)]

    def prefetch(students):
        from website import db
        from website.models import AcademicTerm
        term = db.session.get(AcademicTerm, world['t1'])
        return fin()._dp_prefetch(term, [s['student_user_id'] for s in students], with_notes=True)

    base = _query_count(app, lambda: prefetch(first))
    more = [student_in(dbx, world, section='1B') for _ in range(6)]
    grown = _query_count(app, lambda: prefetch(first + more))
    assert grown - base <= 6, 'per-student queries are back (%d -> %d)' % (base, grown)


def test_finance_index_query_count_is_flat(app, client, dbx, world, fees):
    finalized(client, dbx, world, enroll=True)
    finalized(client, dbx, world, enroll=True)
    login_as(client, 'accounting')
    url = '/accounting/enrollment-finance/?term_id=%d' % world['t1']
    base = _query_count(app, lambda: client.get(url))
    for _ in range(6):
        finalized(client, dbx, world, enroll=True)
    login_as(client, 'accounting')
    grown = _query_count(app, lambda: client.get(url))
    assert grown - base <= 12, 'per-student queries are back (%d -> %d)' % (base, grown)


def test_statements_page_query_count_is_flat(app, client, dbx, world, fees):
    finalized(client, dbx, world, enroll=True)
    finalized(client, dbx, world, enroll=True)
    login_as(client, 'accounting')
    url = '/accounting/enrollment-finance/statements?course=%s' % world['title']
    base = _query_count(app, lambda: client.get(url))
    for _ in range(6):
        finalized(client, dbx, world, enroll=True)
    login_as(client, 'accounting')
    grown = _query_count(app, lambda: client.get(url))
    assert grown - base <= 8, 'per-student queries are back (%d -> %d)' % (base, grown)


def test_control_numbers_query_count_is_flat(app, client, dbx, world, fees):
    finalized(client, dbx, world, enroll=True)
    finalized(client, dbx, world, enroll=True)
    login_as(client, 'registrar')
    url = '/admin/enrollment-checkin/control-numbers'
    base = _query_count(app, lambda: client.get(url))
    for _ in range(6):
        finalized(client, dbx, world, enroll=True)
    login_as(client, 'registrar')
    grown = _query_count(app, lambda: client.get(url))
    assert grown - base <= 6, 'per-student queries are back (%d -> %d)' % (base, grown)
