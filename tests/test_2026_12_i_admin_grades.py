"""Round 2026-12-I, 3.5a: the administrator corrects a class record from Student Records."""
import datetime
import json
import re
import threading

import pytest

from conftest import login_as
from h_helpers import faculty_login, flashes, make_load, make_user, use_term
from i_helpers import flag
from test_2026_12_h_cr6_cr8_grading import T2, formula_post, g, rows, save, state, submit, window          # noqa: F401
from website.grading.classes import MAX_OF, SCORE_FIELDS

EDIT = '/faculty/grading-admin/grade/%d/edit'


def form_of(client, gid):
    """The edit page as a browser would send it back."""
    r = client.get(EDIT % gid)
    assert r.status_code == 200, r.status_code
    html = r.get_data(as_text=True)
    f = html[html.index('id="editGrade"'):]
    d = dict(re.findall(r'name="(\w+)"[^>]*?value="([^"]*)"', f[:f.index('name="reason"')]))
    assert set(SCORE_FIELDS) <= set(d) and 'seen' in d
    d.pop('csrf_token', None)
    return d, html


def edit(client, gid, reason='wrong score encoded', **over):
    d, _ = form_of(client, gid)
    return post(client, gid, dict(d, reason=reason, **over))


def post(client, gid, data):
    r = client.post(EDIT % gid, data=data)
    if r.status_code == 302:
        return 302, flashes(client)
    return r.status_code, r.get_data(as_text=True)


def history(dbx, gid):
    return dbx.q("SELECT * FROM grade_edit_audit WHERE grade_id=%s ORDER BY id", (gid,))


@pytest.fixture()
def e(dbx, g):
    save(g)
    g['rows'] = rows(dbx, g)
    yield g
    dbx.x("DELETE FROM grade_edit_audit")
    dbx.x("DELETE FROM grade_windows")


def others(dbx, e):
    return [{k: v for k, v in r.items()} for r in rows(dbx, e)[1:]]


def test_edit_is_calculated_by_the_server_and_recorded(dbx, e):
    gid, rest = e['rows'][0]['id'], others(dbx, e)
    page = e['ac'].get('/faculty/grading-admin/student/%d/grades' % e['rows'][0]['student_id']).get_data(as_text=True)
    assert EDIT % gid in page and 'No correction has been made' in page
    code, msg = edit(e['ac'], gid, p_exam='98', final_grade='100', final_grade_point='1', prelim_grade='100')
    assert code == 302 and 'Saved. 1 record(s)' in msg
    now = rows(dbx, e)[0]
    assert now['p_exam'] == 98 and now['prelim_grade'] == round(16 + 18 + 8.5 + 49)          # what the browser sent as a result is ignored
    assert now['final_grade'] != 100 and others(dbx, e) == rest
    h = history(dbx, gid)
    assert len(h) == 1 and h[0]['reason'] == 'wrong score encoded' and h[0]['class_status'] == 'draft' and h[0]['cause'] == 'scores'
    assert h[0]['editor_id'] == e['admin']['id'] and h[0]['editor_role'] == 'admin' and h[0]['academic_term_id'] == e['t1']['id']
    a, b = json.loads(h[0]['before_json']), json.loads(h[0]['after_json'])
    assert (a['p_exam'], b['p_exam']) == (78, 98) and a['prelim_grade'] == 82 and b['prelim_grade'] == now['prelim_grade']
    page = e['ac'].get('/faculty/grading-admin/student/%d/grades' % now['student_id']).get_data(as_text=True)
    assert 'Prelim Exam: 78 → 98' in page and 'wrong score encoded' in page
    assert dbx.one("SELECT performed_role r FROM enrollment_audit_log WHERE action='grade_admin_edit' ORDER BY id DESC LIMIT 1")['r'] == 'admin'
    # the teacher sees the corrected score
    assert 'name="p_exam_%d" value="98"' % now['student_id'] in e['tc'].get('/faculty/grades/grade_management?assignment_id=%d' % e['class']).get_data(as_text=True)


@pytest.mark.parametrize('over,said', [({'reason': ''}, 'Give the reason'), ({'reason': 'abc'}, 'Give the reason'), ({'p_exam': '-1'}, 'negative'),
                                       ({'p_exam': '101'}, 'exceeds max'), ({'p_exam': 'abc'}, 'not a valid number'), ({'p_exam': 'nan'}, 'not a valid number'),
                                       ({'p_max_e': '1001', 'confirm_class': '1'}, 'whole number'), ({'p_max_e': '90'}, 'whole class'),
                                       ({'p_max_e': '50', 'p_exam': '1', 'confirm_class': '1'}, 'another student'), ({}, 'Nothing changed')])
def test_refusals_save_nothing_and_keep_what_was_typed(dbx, e, over, said):
    before, gid = rows(dbx, e), e['rows'][0]['id']
    code, html = edit(e['ac'], gid, **over)
    assert code == 400 and said in html and rows(dbx, e) == before and history(dbx, gid) == []
    if over.get('p_exam') == '101':
        assert 'name="p_exam" value="101"' in html


def test_perfect_score_is_for_the_whole_class(dbx, e):
    gid = e['rows'][0]['id']
    code, msg = edit(e['ac'], gid, p_max_e='200', confirm_class='1')
    assert code == 302 and 'Saved. 3 record(s)' in msg
    assert {r['prelim_grade'] for r in rows(dbx, e)} == {round(16 + 18 + 8.5 + 19.5)}
    assert [h['cause'] for r in e['rows'] for h in history(dbx, r['id'])] == ['scores', 'perfect', 'perfect']
    s = json.loads(dbx.one("SELECT max_scores m FROM class_term_settings WHERE faculty_assignment_id=%s", (e['class'],))['m'])
    assert s['p_max_exam'] == 200


def test_submitted_class_needs_the_tick_and_stays_submitted(dbx, e):
    window(e, True, datetime.datetime(2050, 12, 18, 17, 0))
    assert 'was submitted' in submit(e)
    sub = dbx.one("SELECT * FROM class_submissions WHERE faculty_assignment_id=%s", (e['class'],))
    e['ac'].post('/faculty/grading-formula/save', data=formula_post(prelim_quiz=30, prelim_exam=40, term_id=e['t1']['id']))     # a later formula
    flashes(e['ac'])
    gid = e['rows'][0]['id']
    _, html = form_of(e['ac'], gid)
    assert 'id="locked-warning"' in html and 'This class was submitted' in html and 'formula version 1' in html
    released = dbx.q("SELECT * FROM grade_releases"), dbx.q("SELECT * FROM student_grades")
    code, html = edit(e['ac'], gid, p_exam='98')
    assert code == 400 and 'Tick the confirmation' in html and rows(dbx, e)[0]['p_exam'] == 78
    code, _ = edit(e['ac'], gid, p_exam='98', confirm_locked='1')
    assert code == 302
    assert rows(dbx, e)[0]['prelim_grade'] == round(16 + 18 + 8.5 + 49)                     # version 1, the one it was submitted with
    assert dbx.one("SELECT * FROM class_submissions WHERE faculty_assignment_id=%s", (e['class'],)) == sub
    assert history(dbx, gid)[0]['class_status'] == 'submitted'
    assert released == (dbx.q("SELECT * FROM grade_releases"), dbx.q("SELECT * FROM student_grades"))       # nothing is released or copied


def test_earlier_term(dbx, e):
    use_term(dbx, *T2)
    make_load(dbx, e['teacher'], e['code'], e['label'], sy=T2[0], semester=1)
    start = dbx.one("SELECT p_max_exam m FROM faculty_assignments WHERE id=%s", (e['class'],))['m']
    gid = e['rows'][0]['id']
    _, html = form_of(e['ac'], gid)
    assert 'This is an earlier term' in html
    assert edit(e['ac'], gid, p_exam='98')[0] == 400
    assert edit(e['ac'], gid, p_exam='98', p_max_e='120', confirm_class='1', confirm_locked='1')[0] == 302
    assert rows(dbx, e)[0]['p_exam'] == 98
    assert dbx.one("SELECT p_max_exam m FROM faculty_assignments WHERE id=%s", (e['class'],))['m'] == start        # the new term does not inherit it


def test_a_record_without_a_term_is_not_editable(dbx, e):
    dbx.x("DELETE FROM grade_terms WHERE grade_id=%s", (e['rows'][0]['id'],))
    r = e['ac'].get(EDIT % e['rows'][0]['id'])
    assert r.status_code == 302 and 'no academic term' in flashes(e['ac'])
    assert 'Assign the term first' in e['ac'].get('/faculty/grading-admin/student/%d/grades' % e['rows'][0]['student_id']).get_data(as_text=True)


def test_out_of_date_page_is_refused(dbx, e):
    gid = e['rows'][0]['id']
    d, _ = form_of(e['ac'], gid)
    save(e, scores={'exam': 60})
    code, html = post(e['ac'], gid, dict(d, p_exam='98', reason='correction'))
    assert code == 400 and 'since you opened the page' in html and rows(dbx, e)[0]['p_exam'] == 60


def test_teacher_saves_while_the_admin_edits(app, dbx, e):
    """Twelve rounds of both at the same moment: every record is the teacher's or the administrator's, never a mix."""
    gid, sid = e['rows'][0]['id'], e['rows'][0]['student_id']
    out = []
    for i in range(12):
        d, _ = form_of(e['ac'], gid)
        gate = threading.Barrier(2)

        def admin():
            gate.wait()
            out.append(post(e['ac'], gid, dict(d, p_exam='98', m_exam='98', f_exam='98', reason='correction'))[0])

        def teacher():
            gate.wait()
            save(e, scores={'exam': 40 + i})
        ts = [threading.Thread(target=f) for f in (admin, teacher)]
        [t.start() for t in ts]
        [t.join() for t in ts]
        r = rows(dbx, e)[0]
        assert (r['p_exam'], r['m_exam'], r['f_exam']) in ((98, 98, 98), (40 + i,) * 3)
        from website.grading import formula as F
        want = round(r['p_exam'] * .5 + (r['p_q1'] or 0) * .2 + (r['p_recit'] or 0) * .2 + (r['p_act1'] or 0) * .1)
        assert r['prelim_grade'] == want
    assert set(out) <= {302, 400} and len(history(dbx, gid)) == out.count(302)


@pytest.mark.parametrize('role', ['dean', 'program_chair', 'faculty'])
def test_everybody_else_gets_403(app, dbx, e, role):
    gid, before = e['rows'][0]['id'], rows(dbx, e)
    c = faculty_login(app, make_user(dbx, role, department='CCBA', program_id=e['program']['id']))
    assert c.get(EDIT % gid).status_code == 403
    assert c.post(EDIT % gid, data={'p_exam': '100', 'reason': 'I want to'}).status_code == 403
    if role == 'program_chair':                                # may view the records, without any edit link
        html = c.get('/faculty/grading-admin/student/%d/grades' % e['rows'][0]['student_id']).get_data(as_text=True)
        assert '/edit' not in html and 'id="edit-history"' not in html
    assert rows(dbx, e) == before


def test_visitors_staff_and_students_are_refused(app, dbx, e):
    gid, before = e['rows'][0]['id'], rows(dbx, e)
    for role in (None, 'registrar', 'cashier', 'accounting', 'guidance', 'osa'):
        c = app.test_client()
        if role:
            login_as(c, role)
        assert c.post(EDIT % gid, data={'p_exam': '100', 'reason': 'I want to'}).status_code in (302, 401, 403)
    assert rows(dbx, e) == before and e['ac'].get(EDIT % 99999999).status_code == 404


def test_csrf_flag_and_missing_migration(app, dbx, e, csrf_app):
    gid, before = e['rows'][0]['id'], rows(dbx, e)
    csrf_app.config['WTF_CSRF_ENABLED'] = False
    d, _ = form_of(e['ac'], gid)
    csrf_app.config['WTF_CSRF_ENABLED'] = True
    e['ac'].post(EDIT % gid, data=dict(d, p_exam='98', reason='no token'))
    csrf_app.config['WTF_CSRF_ENABLED'] = False
    assert rows(dbx, e) == before
    student = '/faculty/grading-admin/student/%d/grades' % e['rows'][0]['student_id']
    with flag(dbx, 'i4_admin_grade_edit', '0'):
        assert 'switched off' in post(e['ac'], gid, dict(d, p_exam='98', reason='flag is off'))[1]
        assert EDIT % gid not in e['ac'].get(student).get_data(as_text=True)
    from website import schema_guard
    schema_guard._cache['migration:0039_grade_edit_audit'] = (False, 9e18)
    try:
        assert e['ac'].get(student).status_code == 200 and '0039' in post(e['ac'], gid, dict(d, p_exam='98', reason='not migrated'))[1]
    finally:
        schema_guard.forget('migration:0039_grade_edit_audit')
    assert rows(dbx, e) == before


def test_reason_is_escaped(dbx, e):
    edit(e['ac'], e['rows'][0]['id'], p_exam='70', reason='<script>alert(1)</script>')
    html = e['ac'].get('/faculty/grading-admin/student/%d/grades' % e['rows'][0]['student_id']).get_data(as_text=True)
    assert '<script>alert(1)' not in html and '&lt;script&gt;alert(1)' in html
