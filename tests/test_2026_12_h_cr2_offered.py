"""CR-2: a back subject taken in another program's class, from the registration form to the teacher's class list."""
import io
import re

import pytest

from conftest import login_as, login_student
from h_helpers import faculty_login, flashes, make_load, make_program, make_section, make_user, set_setting, uniq, use_term
from test_phase3_regform import _actor, create, grade, student_in, world          # noqa: F401


@pytest.fixture()
def w(app, dbx, world):
    """2nd semester is active. The failed 1st-semester subject A 101 is opened this semester only by another program (BPA-like)."""
    use_term(dbx, '2026-2027', '2nd Semester')
    code = world['code'] + 'A101'
    x = dict(world, code_a=code, other=make_program(dbx, uniq('OP')))
    x['bpa'] = make_section(dbx, x['other'], '1B', cap=2, semester=2)
    dbx.x("INSERT INTO courses (program_id, course_code, course_description, units, year, semester) VALUES (%s,%s,'x',3,1,1)", (world['pid'], code))
    x['teacher'] = make_user(dbx, 'faculty', name='Teacher Of Bpa')
    # the scheduler chose the 2nd semester although `courses` says 1st
    x['load'] = make_load(dbx, x['teacher'], world['code'] + ' A 101', x['other']['code'] + ' 1B', sy='2026-2027', semester=2, room='R9')
    x['home_teacher'] = make_user(dbx, 'faculty', name='Home Teacher')
    s = student_in(dbx, world, section='1A')
    dbx.x("UPDATE applicants SET enrollment_semester='2nd Semester', last_name='Crossover' WHERE applicant_id=%s", (s['applicant_id'],))
    grade(dbx, world, s, 'A 101', 'Failed', ay='2026-2027', sem='1st Semester', g=5)
    for c in ('A 102', 'PE 1'):
        grade(dbx, world, s, c, 'Passed', ay='2026-2027', sem='1st Semester', g=2)
    x['student'] = s
    yield x
    use_term(dbx, '2026-2027', '1st Semester')


def open_form(client, w):
    login_as(client, 'registrar', name='Reg One')
    fid = create(client, w['student'], w['t2'])
    return fid


def page(client, fid):
    return client.get('/admin/registration/forms/%d' % fid).get_data(as_text=True)


def add(client, w, fid, section, subject='A 101'):
    client.post('/admin/registration/forms/%d/add' % fid, data={'curriculum_subject_id': w['cs'][subject], 'section_id': section, 'acknowledge': '1'})
    return flashes(client)


def line(dbx, w, fid, c='A101'):
    return dbx.one("SELECT * FROM registration_form_subjects WHERE registration_form_id=%s AND code_key=%s", (fid, w['code'] + c))


def test_offered_by_another_program_end_to_end(app, client, dbx, w):
    fid = open_form(client, w)
    html = page(client, fid)
    row = re.search(r'<tr class="avail-row[^>]*>(?:(?!</tr>).)*%s A 101(?:(?!</tr>).)*</tr>' % w['code'], html, re.S).group(0)
    assert 'data-offered="1"' in row and 'Offered this semester' in row and 'back subject' in row
    assert '%s 1B · MON 8:00a-11:00a R9 · Teacher Of Bpa · 0/2' % w['other']['code'] in row
    # offered subjects first, and a subject without a class is never shown as offered
    flags = re.findall(r'data-status="(\w+)" data-back="\d" data-offered="(\d)"', html)
    allowed = [o for st, o in flags if st != 'blocked']
    assert allowed == sorted(allowed, reverse=True)
    b201 = re.search(r'<tr class="avail-row[^>]*>(?:(?!</tr>).)*%s B 203(?:(?!</tr>).)*</tr>' % w['code'], html, re.S).group(0)
    assert 'data-offered="0"' in b201 and 'Not offered this semester' in b201

    assert 'cannot' not in add(client, w, fid, w['bpa'])
    ln = line(dbx, w, fid)
    assert (ln['section_id'], ln['source'], ln['schedule_text']) == (w['bpa'], 'back_subject', 'MON 8:00a-11:00a R9')
    # every other line needs a section before finalizing
    for l in dbx.q("SELECT id FROM registration_form_subjects WHERE registration_form_id=%s AND section_id IS NULL", (fid,)):
        client.post('/admin/registration/forms/%d/lines/%d/section' % (fid, l['id']), data={'section_id': w['sections']['1A']})
    client.post('/admin/registration/forms/%d/finalize' % fid)
    form = dbx.one("SELECT * FROM registration_forms WHERE id=%s", (fid,))
    assert form['status'] == 'finalized', flashes(client)
    total = dbx.one("SELECT SUM(units) u FROM registration_form_subjects WHERE registration_form_id=%s", (fid,))['u']
    assert form['total_units'] == total
    printed = client.get('/admin/registration/forms/%d/print' % fid).get_data(as_text=True)
    assert w['code'] + ' A 101' in printed and '<' in printed and 'TOTAL' in printed        # the official form has no schedule column
    login_student(client, w['student']['student_user_id'])
    mine = client.get('/my-registration/%d' % fid).get_data(as_text=True)
    assert w['other']['code'] + ' 1B' in mine and 'MON 8:00a-11:00a R9' in mine              # the student sees section and schedule
    login_as(client, 'registrar')
    # the voucher / tuition split still sees a back subject
    with app.app_context():
        from website import db
        from website.models import RegistrationForm
        from website.registration.back_subjects import split_form
        split = split_form(db.session.get(RegistrationForm, fid))
        assert split['back_units'] == 3 and split['back_codes'] == [w['code'] + ' A 101'] and split['normal_units'] == total - 3

    # the teacher of the OTHER program's class has the student: screen, export, template, print
    c = faculty_login(app, w['teacher'])
    html = c.get('/faculty/grades/grade_management').get_data(as_text=True)
    aid = dbx.one("SELECT id FROM faculty_assignments WHERE faculty_id=%s", (w['teacher']['id'],))['id']
    html = c.get('/faculty/grades/grade_management?assignment_id=%d' % aid).get_data(as_text=True)
    assert 'Crossover, Juan' in html
    from openpyxl import load_workbook
    for kind in ('export', 'template'):
        ws = load_workbook(io.BytesIO(c.get('/faculty/grades/grade_management/%s/%d' % (kind, aid)).data)).active
        assert 'Crossover, Juan' in [ws.cell(row=r, column=2).value for r in range(6, 12)], kind
    assert 'Crossover, Juan' in c.get('/faculty/grades/print_report/%d/prelim' % aid).get_data(as_text=True)
    # and can be graded there
    sid = w['student']['applicant_id']
    c.post('/faculty/grades/grade_management', data={'assignment_id': aid, 'student_id': sid, 'p_max_e': 100, 'p_exam_%d' % sid: 90})
    assert dbx.one("SELECT p_exam FROM grades WHERE student_id=%s AND faculty_id=%s", (sid, w['teacher']['id']))['p_exam'] == 90


def test_not_in_the_home_teachers_list_for_that_subject(app, client, dbx, w):
    """The home section also has an A 101 class: the student belongs to the class on the form only."""
    make_load(dbx, w['home_teacher'], w['code'] + 'A101', w['code'] + ' 1A', day='Friday', sy='2026-2027', semester=2)
    hc = faculty_login(app, w['home_teacher'])
    hc.get('/faculty/grades/grade_management')
    aid = dbx.one("SELECT id FROM faculty_assignments WHERE faculty_id=%s", (w['home_teacher']['id'],))['id']
    url = '/faculty/grades/grade_management?assignment_id=%d' % aid
    assert 'Crossover' in hc.get(url).get_data(as_text=True)                  # no finalized form yet: the home section, as before
    fid = open_form(client, w)
    html = page(client, fid)
    i, j = html.find(w['code'] + ' 1A · FRI'), html.find(w['other']['code'] + ' 1B · MON')
    assert 0 < i < j                                                          # the student's own program first
    add(client, w, fid, w['bpa'])
    dbx.x("UPDATE registration_forms SET status='finalized', finalized_at=NOW() WHERE id=%s", (fid,))
    assert 'Crossover' not in hc.get(url).get_data(as_text=True)
    tc = faculty_login(app, w['teacher'])
    tc.get('/faculty/grades/grade_management')
    other = dbx.one("SELECT id FROM faculty_assignments WHERE faculty_id=%s", (w['teacher']['id'],))['id']
    assert 'Crossover' in tc.get('/faculty/grades/grade_management?assignment_id=%d' % other).get_data(as_text=True)
    set_setting(dbx, 'h2_offered_subjects', '0')                              # flag off: the old list
    try:
        assert 'Crossover' in hc.get(url).get_data(as_text=True)
    finally:
        dbx.x("DELETE FROM system_settings WHERE setting_key='h2_offered_subjects'")


def test_full_section_is_refused(client, dbx, w):
    fid = open_form(client, w)
    dbx.x("UPDATE sections SET max_students=1 WHERE id=%s", (w['bpa'],))
    other = student_in(dbx, w, section='1A')
    grade(dbx, w, other, 'A 101', 'Failed', ay='2026-2027', sem='1st Semester', g=5)
    f2 = create(client, other, w['t2'])
    add(client, w, f2, w['bpa'])
    assert line(dbx, w, f2)['section_id'] == w['bpa']
    assert '1/1 (full)' in page(client, fid)
    msg = add(client, w, fid, w['bpa'])
    assert 'is full' in msg and '(1/1)' in msg and line(dbx, w, fid) is None


def test_schedule_conflict_is_refused(client, dbx, w):
    fid = open_form(client, w)
    make_load(dbx, w['home_teacher'], w['code'] + 'A104', w['code'] + ' 1A', day='Monday', start='10:00', end='12:00', sy='2026-2027', semester=2)
    ln = line(dbx, w, fid, 'A104')
    client.post('/admin/registration/forms/%d/lines/%d/section' % (fid, ln['id']), data={'section_id': w['sections']['1A']})
    flashes(client)
    msg = add(client, w, fid, w['bpa'])
    assert 'Schedule conflict' in msg and 'Monday' in msg and line(dbx, w, fid) is None


def test_other_semester_inactive_section_and_wrong_code_are_not_offered(client, dbx, w):
    fid = open_form(client, w)
    offered = lambda: re.search(r'data-offered="(\d)"[^>]*>\s*<td[^>]*>%s A 101' % w['code'], page(client, fid)).group(1) == '1'
    assert offered()
    dbx.x("UPDATE teaching_load_terms SET semester=1 WHERE teaching_load_id=%s", (w['load'],))
    assert not offered()
    assert 'does not offer' in add(client, w, fid, w['bpa'])                   # a direct POST too
    dbx.x("UPDATE teaching_load_terms SET semester=2 WHERE teaching_load_id=%s", (w['load'],))
    dbx.x("UPDATE sections SET is_active=0 WHERE id=%s", (w['bpa'],))
    assert not offered()
    dbx.x("UPDATE sections SET is_active=1 WHERE id=%s", (w['bpa'],))
    dbx.x("UPDATE teaching_loads SET course_code='TOTALLY1', course_description='Subject A 101' WHERE id=%s", (w['load'],))
    assert not offered()                                                      # the same title is not the same subject


def test_a_passed_subject_stays_refused(client, dbx, w):
    grade(dbx, w, w['student'], 'A 101', 'Passed', ay='2026-2027', sem='Summer', g=2)
    fid = open_form(client, w)
    client.post('/admin/registration/forms/%d/classification' % fid, data={'classification': 'Irregular', 'reason': 'to add a subject'})
    flashes(client)
    assert 'Already passed' in add(client, w, fid, w['bpa'])


def test_title_check_lists_candidates_only():
    import sys, os
    sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'scripts'))
    from subject_title_check import groups
    got = groups([('BSCS', 'GE 101', 'Understanding the Self', 3), ('BPA', 'GED1', 'Understanding the  self.', 3),
                  ('BPA', 'GE102', 'Ethics', 3), ('BSCS', 'GE 102', 'ETHICS', 3)])
    assert list(got) == ['UNDERSTANDING THE SELF'] and set(got['UNDERSTANDING THE SELF']) == {'GE101', 'GED1'}


def _row(client, w, fid):
    html = page(client, fid)
    return re.search(r'<tr class="avail-row[^>]*>(?:(?!</tr>).)*%s A 101(?:(?!</tr>).)*</tr>' % w['code'], html, re.S).group(0)


def test_other_program_class_is_listed_on_the_back_subject(client, w):
    fid = open_form(client, w)
    assert 'Also in other programs: %s 1B' % w['other']['code'] in _row(client, w, fid)


def test_same_code_but_another_subject_is_not_offered(app, client, dbx, w):
    """The curricula reuse codes ("CS 324" Graphics vs "CS324" Programming Languages): same code is not enough."""
    with app.app_context():
        from website import db
        from website.curriculum import service
        v = service.create_version(w['other']['id'], 'Other ' + w['code'], '2025-2026', _actor(), max_year_level=2)
        service.add_subject(v.id, _actor(), w['code'] + 'A101', 'Totally Different Subject', '3', 1, 1)
        db.session.commit()
        vid = v.id
        db.session.remove()
    fid = open_form(client, w)
    offered = lambda: 'data-offered="1"' in _row(client, w, fid)
    assert offered()
    # the class is scheduled for the other curriculum, where this code is another subject
    dbx.x("UPDATE teaching_load_terms SET curriculum_version_id=%s WHERE teaching_load_id=%s", (vid, w['load']))
    assert not offered() and 'Also in other programs' not in _row(client, w, fid)
    assert 'does not offer' in add(client, w, fid, w['bpa'])
    # no curriculum on the class: the typed title decides only when it is a KNOWN other subject of this code
    dbx.x("UPDATE teaching_load_terms SET curriculum_version_id=NULL WHERE teaching_load_id=%s", (w['load'],))
    dbx.x("UPDATE teaching_loads SET course_description='Totally different subject.' WHERE id=%s", (w['load'],))
    assert not offered()
    dbx.x("UPDATE teaching_loads SET course_description='Subj A101 (abbrev.)' WHERE id=%s", (w['load'],))
    assert offered()
    assert 'cannot' not in add(client, w, fid, w['bpa'])
    assert line(dbx, w, fid)['section_id'] == w['bpa']
