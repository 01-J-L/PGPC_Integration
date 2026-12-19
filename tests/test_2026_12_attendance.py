"""Class attendance: a teacher records P / A / L / E per meeting of the own classes, with a template, import and export."""
import datetime
import io

import pytest
from openpyxl import load_workbook

from conftest import make_student
from h_helpers import faculty_login, flashes, make_load, make_program, make_section, make_subject, make_user, uniq, use_term

YEAR = '2026-2027'
D1, D2 = datetime.date(2026, 12, 1), datetime.date(2026, 12, 3)


def students_in(dbx, program, section, names):
    out = []
    for last in names:
        s = make_student(dbx, program, status='Enrolled')
        sid = uniq('ATT')
        dbx.x("UPDATE applicants SET section_id=%s, last_name=%s, first_name='Ana', middle_name=NULL, old_student_id=%s "
              "WHERE applicant_id=%s", (section, last, sid, s['applicant_id']))
        s.update(last=last, code=sid, name='%s, Ana' % last)
        out.append(s)
    return out


@pytest.fixture
def w(app, dbx):
    use_term(dbx, YEAR, '2nd Semester')
    program = make_program(dbx, uniq('AT'))
    x = {'program': program}
    x['sec_a'] = make_section(dbx, program, '3E', semester=2)
    x['sec_b'] = make_section(dbx, program, '3A', semester=2)
    x['code'], x['code2'] = uniq('CS'), uniq('TH')
    make_subject(dbx, program, x['code'])
    make_subject(dbx, program, x['code2'])
    x['teacher'], x['other'] = make_user(dbx, 'faculty', program_id=program['id']), make_user(dbx, 'faculty')
    make_load(dbx, x['teacher'], x['code'], program['code'] + ' 3E', sy=YEAR, semester=2)
    make_load(dbx, x['teacher'], x['code2'], program['code'] + ' 3A', sy=YEAR, semester=2)
    make_load(dbx, x['other'], x['code2'], program['code'] + ' 3E', sy=YEAR, semester=2)
    make_load(dbx, x['teacher'], uniq('DR'), program['code'] + ' 3E', sy=YEAR, semester=2, published=0)     # a draft: not a class
    x['students'] = students_in(dbx, program, x['sec_a'], ['Alpha', 'Bravo', 'Charlie'])
    x['students_b'] = students_in(dbx, program, x['sec_b'], ['Delta'])
    x['tc'], x['oc'] = faculty_login(app, x['teacher']), faculty_login(app, x['other'])
    x['tc'].get('/faculty/attendance')
    x['oc'].get('/faculty/attendance')
    sid = lambda code: dbx.one("SELECT id FROM subjects WHERE subject_code=%s", (code,))['id']
    fa = lambda user, code, sec: dbx.one("SELECT id FROM faculty_assignments WHERE faculty_id=%s AND subject_id=%s AND section_id=%s",
                                         (user['id'], sid(code), sec))['id']
    x['cls'], x['cls2'] = fa(x['teacher'], x['code'], x['sec_a']), fa(x['teacher'], x['code2'], x['sec_b'])
    x['other_cls'] = fa(x['other'], x['code2'], x['sec_a'])
    x['page'] = '/faculty/attendance?assignment_id=%d' % x['cls']
    return x


def base(w, cls=None):
    return '/faculty/attendance/%d' % (cls or w['cls'])


def add(w, day, cls=None):
    return w['tc'].post(base(w, cls) + '/date', data={'meeting_date': day.isoformat()})


def session_ids(dbx, w):
    return {r['meeting_date']: r['id'] for r in dbx.q("SELECT id, meeting_date FROM attendance_sessions WHERE faculty_assignment_id=%s",
                                                      (w['cls'],))}


def marks(dbx, w):
    return {(r['meeting_date'], r['student_id']): r['status'] for r in dbx.q(
        "SELECT s.meeting_date, m.student_id, m.status FROM attendance_marks m JOIN attendance_sessions s ON s.id=m.session_id "
        "WHERE s.faculty_assignment_id=%s", (w['cls'],))}


def book(response):
    assert response.status_code == 200, response.get_data(as_text=True)[:300]
    assert response.mimetype.endswith('spreadsheetml.sheet')
    return load_workbook(io.BytesIO(response.data))


def upload(w, wb, cls=None, client=None, name='att.xlsx'):
    out = io.BytesIO()
    wb.save(out)
    out.seek(0)
    return (client or w['tc']).post(base(w, cls) + '/import', data={'step': 'preview', 'file': (out, name)},
                                    content_type='multipart/form-data')


def test_lists_only_own_published_classes_and_their_students(w):
    page = w['tc'].get('/faculty/attendance').get_data(as_text=True)
    assert '-- Select Class --' in page
    assert '%s (%s - 3E)' % (w['code'], w['program']['code']) in page
    assert '%s (%s - 3A)' % (w['code2'], w['program']['code']) in page
    assert 'value="%d"' % w['other_cls'] not in page
    assert 'href="/faculty/attendance"' in page                         # the sidebar link
    page = w['tc'].get(w['page']).get_data(as_text=True)
    for s in w['students']:
        assert s['name'] in page and s['code'] in page
    assert 'Delta, Ana' not in page


def test_record_and_summary(w, dbx):
    add(w, D1)
    add(w, D2)
    assert 'Added the meeting' in flashes(w['tc'])
    ids = session_ids(dbx, w)
    a, b, c = (s['applicant_id'] for s in w['students'])
    data = {'m_%d_%d' % (ids[D1], a): 'P', 'm_%d_%d' % (ids[D1], b): 'A', 'm_%d_%d' % (ids[D1], c): 'E',
            'm_%d_%d' % (ids[D2], a): 'L', 'm_%d_%d' % (ids[D2], b): 'P', 'm_%d_%d' % (ids[D2], c): ''}
    w['tc'].post(base(w) + '/save', data=data)
    assert 'Attendance saved: 5 marked' in flashes(w['tc'])
    assert marks(dbx, w) == {(D1, a): 'P', (D1, b): 'A', (D1, c): 'E', (D2, a): 'L', (D2, b): 'P'}
    page = w['tc'].get(w['page']).get_data(as_text=True)
    row = page.split('data-student="%d"' % a)[1].split('</tr>')[0]
    assert 'data-sum="P">1<' in row and 'data-sum="L">1<' in row and '>100%<' in row
    row = page.split('data-student="%d"' % b)[1].split('</tr>')[0]
    assert 'data-sum="A">1<' in row and '>50%<' in row
    row = page.split('data-student="%d"' % c)[1].split('</tr>')[0]
    assert 'data-sum="E">1<' in row and '>—<' in row                   # excused only: no percentage
    # clearing a cell, a bad code
    w['tc'].post(base(w) + '/save', data={'m_%d_%d' % (ids[D1], a): '', 'm_%d_%d' % (ids[D1], b): 'X'})
    said = flashes(w['tc'])
    assert '1 cleared' in said and 'did not hold P, A, L or E' in said
    assert (D1, a) not in marks(dbx, w) and marks(dbx, w)[(D1, b)] == 'A'
    # removing a meeting removes its marks
    w['tc'].post(base(w) + '/date/%d/delete' % ids[D2])
    assert D2 not in session_ids(dbx, w) and not any(d == D2 for d, _ in marks(dbx, w))


def test_refusals(app, w, dbx):
    add(w, datetime.date.today() + datetime.timedelta(days=5))
    assert 'in the future' in flashes(w['tc'])
    assert not session_ids(dbx, w)
    for path in ('/date', '/save', '/template', '/export'):
        r = w['tc'].post(base(w, w['other_cls']) + path, data={'meeting_date': D1.isoformat()}) if path in ('/date', '/save') \
            else w['tc'].get(base(w, w['other_cls']) + path)
        assert r.status_code == 302 and 'not in your schedule' in flashes(w['tc']), path
    assert not dbx.q("SELECT 1 FROM attendance_sessions WHERE faculty_assignment_id=%s", (w['other_cls'],))
    other_session = add(w, D1, w['cls2']) and dbx.one("SELECT id FROM attendance_sessions WHERE faculty_assignment_id=%s", (w['cls2'],))['id']
    flashes(w['tc'])
    w['tc'].post(base(w) + '/date/%d/delete' % other_session)        # a meeting of another class through this class
    assert 'not on this class sheet' in flashes(w['tc'])
    admin = faculty_login(app, make_user(dbx, 'admin'))
    r = admin.get('/faculty/attendance')
    assert r.status_code == 302 and 'permission' in flashes(admin)


def test_template_has_the_students_and_dates(w, dbx):
    add(w, D1)
    wb = book(w['tc'].get(base(w) + '/template'))
    ws = wb['Attendance']
    assert w['code'] in ws['A2'].value and '%s 3E' % w['program']['code'] in ws['A3'].value
    assert [ws.cell(row=6, column=c).value for c in (1, 2, 3)] == ['No.', 'Student ID', 'Student Name']
    assert ws['D6'].value.date() == D1 and ws['E6'].value is None          # the saved date, then empty date columns
    assert [ws.cell(row=r, column=3).value for r in (7, 8, 9)] == [s['name'] for s in w['students']]
    assert [ws.cell(row=r, column=2).value for r in (7, 8, 9)] == [s['code'] for s in w['students']]
    assert ws.cell(row=7, column=4).value is None
    assert wb['_attendance'].sheet_state == 'veryHidden'
    assert ws.data_validations.dataValidation and '"P,A,L,E"' in ws.data_validations.dataValidation[0].formula1


def test_export_has_marks_and_totals(w, dbx):
    add(w, D1)
    ids = session_ids(dbx, w)
    a, b, _ = (s['applicant_id'] for s in w['students'])
    w['tc'].post(base(w) + '/save', data={'m_%d_%d' % (ids[D1], a): 'P', 'm_%d_%d' % (ids[D1], b): 'L'})
    ws = book(w['tc'].get(base(w) + '/export'))['Attendance']
    heads = [ws.cell(row=6, column=c).value for c in range(1, 10)]
    assert heads[4:9] == ['Present', 'Absent', 'Late', 'Excused', 'Attendance %']
    assert [ws.cell(row=7, column=c).value for c in range(4, 10)] == ['P', 1, 0, 0, 0, '100%']
    assert [ws.cell(row=8, column=c).value for c in range(4, 10)] == ['L', 0, 0, 1, 0, '100%']
    assert ws.cell(row=9, column=4).value is None and ws.cell(row=9, column=9).value in (None, '')


def test_import_preview_then_save(w, dbx):
    add(w, D1)
    ids = session_ids(dbx, w)
    a, b, c = (s['applicant_id'] for s in w['students'])
    w['tc'].post(base(w) + '/save', data={'m_%d_%d' % (ids[D1], a): 'A'})
    flashes(w['tc'])
    wb = book(w['tc'].get(base(w) + '/template'))
    ws = wb['Attendance']
    ws['E6'] = D2.isoformat()                              # a new meeting typed as text
    ws['F6'] = 'tomorrow-ish'                              # not a date
    ws['D7'], ws['E7'] = 'present', 'L'                    # Alpha: D1 changes A -> P
    ws['D8'], ws['E8'] = 'Q', 'A'                          # Bravo: a bad code
    ws['D9'] = 'e'                                         # Charlie
    ws['B10'], ws['C10'], ws['D10'] = 'NOPE-1', 'Stranger, Sam', 'P'      # not in the class
    r = upload(w, wb)
    page = r.get_data(as_text=True)
    assert r.status_code == 200 and 'Import preview' in page
    assert '3 of 4 student row(s) matched' in page
    assert '1 new: %s' % D2.isoformat() in page
    assert '3 mark(s) to add, 1 to change, 0 already saved' in page
    assert '&#34;Q&#34; is not P, A, L or E' in page or '"Q" is not P, A, L or E' in page
    assert 'Stranger, Sam' in page and 'is not a date' in page
    assert marks(dbx, w) == {(D1, a): 'A'}                 # nothing saved yet
    token = page.split('name="token" value="')[1].split('"')[0]
    w['tc'].post(base(w) + '/import', data={'step': 'confirm', 'token': token})
    assert '1 meeting date(s) added, 3 mark(s) added, 1 changed' in flashes(w['tc'])
    assert marks(dbx, w) == {(D1, a): 'P', (D2, a): 'L', (D2, b): 'A', (D1, c): 'E'}
    # the export imports back unchanged
    r = upload(w, book(w['tc'].get(base(w) + '/export')))
    assert '0 mark(s) to add, 0 to change, 4 already saved' in r.get_data(as_text=True)


def test_import_refuses_another_class_and_a_forged_preview(w, dbx):
    wb = book(w['tc'].get(base(w, w['cls2']) + '/template'))       # the teacher's OTHER class
    wb['Attendance']['D6'], wb['Attendance']['D7'] = D1, 'P'
    upload(w, wb)
    said = flashes(w['tc'])
    assert 'not of %s (%s - 3E)' % (w['code'], w['program']['code']) in said and 'Nothing was imported' in said
    wb = book(w['tc'].get(base(w) + '/template'))
    wb['_attendance']['A1'] = wb['_attendance']['A1'].value[:-3] + 'abc'
    upload(w, wb)
    assert 'was changed' in flashes(w['tc'])
    w['tc'].post(base(w) + '/import', data={'step': 'confirm', 'token': 'forged'})
    assert 'expired or was changed' in flashes(w['tc'])
    # a valid preview of class 2 cannot be saved into class 1
    wb = book(w['tc'].get(base(w, w['cls2']) + '/template'))
    wb['Attendance']['D6'], wb['Attendance']['D7'] = D1, 'P'
    page = upload(w, wb, cls=w['cls2']).get_data(as_text=True)
    token = page.split('name="token" value="')[1].split('"')[0]
    w['tc'].post(base(w) + '/import', data={'step': 'confirm', 'token': token})
    assert 'another class or term' in flashes(w['tc'])
    assert not dbx.q("SELECT 1 FROM attendance_sessions WHERE faculty_assignment_id IN (%s,%s)", (w['cls'], w['cls2']))
    upload(w, wb, name='notes.csv')
    assert 'Only .xlsx' in flashes(w['tc'])


def test_a_chair_records_the_own_classes(app, w, dbx):
    chair = make_user(dbx, 'program_chair', program_id=w['program']['id'])
    make_load(dbx, chair, w['code2'], w['program']['code'] + ' 3E', sy=YEAR, semester=2)
    cc = faculty_login(app, chair)
    page = cc.get('/faculty/attendance').get_data(as_text=True)
    assert '%s (%s - 3E)' % (w['code2'], w['program']['code']) in page
    assert '%s (%s - 3A)' % (w['code2'], w['program']['code']) not in page
    assert '>Attendance<' in page or 'Attendance\n' in page
    r = cc.get(base(w) + '/export')                            # the teacher's class: not the chair's
    assert r.status_code == 302 and 'not in your schedule' in flashes(cc)
