"""Faculty load import / export (Summary of Faculty Loading .docx) and the faculty schedule page.

The sample sheets are built here with python-docx in the layout of the school's file. No e-mail is sent:
imported classes are drafts and publishing is not part of these tests."""
import io
import re
from datetime import time

import docx
import pytest

from h_helpers import faculty_login, flashes, make_user, uniq, use_term
from website.faculty import load_import as li

TERM = '2nd Sem. A.Y. 2026-2027'
URL = '/faculty/scheduling/import'


# ---------------------------------------------------------------------------
# reading the sheet (no database)
# ---------------------------------------------------------------------------

@pytest.mark.parametrize('text, start, end, tag', [
    ('7:30 – 10:30', time(7, 30), time(10, 30), None),
    ('10:30 – 1:30', time(10, 30), time(13, 30), None),
    ('12:00 – 1:30', time(12, 0), time(13, 30), None),
    ('1:30 – 4:30', time(13, 30), time(16, 30), None),
    ('5:00 – 7:00 (LEC)', time(17, 0), time(19, 0), 'LEC'),
    ('10:30 – 1:20(LAB)', time(10, 30), time(13, 20), 'LAB'),
    ('4:00 -5:00', time(16, 0), time(17, 0), None),
    ('8:00 AM - 11:00 AM', time(8, 0), time(11, 0), None),
])
def test_times_without_am_pm(text, start, end, tag):
    assert li.parse_time_range(text) == (start, end, tag)


def test_unreadable_values():
    assert li.parse_time_range('morning') is None
    assert li.parse_days('MON\nTUE') == ['Monday', 'Tuesday']
    assert li.parse_days('THU / SAT') == ['Thursday', 'Saturday']
    assert li.parse_days('SOMEDAY') is None


def test_one_row_with_two_meetings_pairs_line_by_line():
    kind, meetings, problem = li.meetings_of({
        'day': 'MON\nTUE', 'time': '7:30 – 10:30(LAB)\n1:00 – 3:00 (LEC)', 'code': 'DC102',
        'title': 'Web Development 2', 'units': '3', 'section': 'BSCS 2B', 'room': 'LAB 1\nLAB 2'})
    assert kind == 'class' and problem is None
    assert [(m['day'], m['start'], m['end'], m['tag'], m['room']) for m in meetings] == [
        ('Monday', '07:30', '10:30', 'LAB', 'LAB 1'), ('Tuesday', '13:00', '15:00', 'LEC', 'LAB 2')]

    kind, meetings, _ = li.meetings_of({'day': 'MON\nWED', 'time': '4:30 – 6:00\n5:00 – 6:30', 'code': 'CS325',
                                        'title': 'x', 'section': 'BSCS 3D', 'room': 'ROOM 5'})
    assert [m['room'] for m in meetings] == ['ROOM 5', 'ROOM 5']              # one room for both days

    kind, meetings, problem = li.meetings_of({'day': 'MON\nTUE\nWED', 'time': '7:30 – 8:00\n9:00 – 10:00',
                                              'code': 'X1', 'title': 'x', 'section': 'BSCS 1A'})
    assert problem and 'pair up' in problem


def test_rows_that_are_not_classes():
    assert li.meetings_of({'day': 'MON', 'time': '12:00 – 1:00', 'code': '', 'title': 'Consultation Hour'})[0] == 'consultation'
    kind, meetings, _ = li.meetings_of({'day': 'THU\nFRI', 'time': '', 'code': '', 'title': 'OIC Program Chair – BSMA',
                                        'units': '6'})
    assert kind == 'assignment' and meetings[0]['days'] == ['Thursday', 'Friday'] and meetings[0]['units'] == 6
    assert li.meetings_of({'title': 'TOTAL UNITS', 'units': '33'})[0] is None


def test_room_typos_and_names():
    rooms = ['Room 1', 'Room 2', 'CL 1']
    assert li.read_room('ROOM 2', rooms) == ('Room 2', True, None)
    assert li.read_room('3OOM 2', rooms)[:2] == ('Room 2', True)
    assert li.read_room('RPPM 4', rooms)[:2] == ('Room 4', False)
    assert li.read_room('LAB 3', rooms) == ('Lab 3', False, None)


def test_name_matching_ignores_initials_titles_and_suffixes():
    class U:
        def __init__(self, n):
            self.full_name = n
    people = [U('Princess Joy Sebuc'), U('MARIA CRISTINA G. MAGNAYE'), U('ALVIN LEONARDO'), U('BRYANT PADILLA\t')]
    assert li.match_teacher('PRINCESS JOY M. SEBUC', people)[0] is people[0]
    assert li.match_teacher('MA. CRISTINA G. MAGNAYE', people)[0] is people[1]
    assert li.match_teacher('ALVIN LEONARDO, LPT', people)[0] is people[2]
    assert li.match_teacher('BRYANT PADILLA', people)[0] is people[3]
    assert li.match_teacher('NOBODY HERE', people)[0] is None


# ---------------------------------------------------------------------------
# upload -> preview -> confirm, against the test database
# ---------------------------------------------------------------------------

COLUMNS = ['DAY', 'TIME', 'CODE', 'COURSE TITLE', 'Units', 'Hours', 'COURSE/YR/SEC', 'Rm #']
KEYS = ['day', 'time', 'code', 'title', 'units', 'hours', 'section', 'room']


def sheet(pages, term=TERM):
    d = docx.Document()
    for name, advising, rows in pages:
        d.add_paragraph('SUMMARY OF FACULTY LOADING')
        d.add_paragraph(term)
        d.add_paragraph('NAME: %s\t\t\t\tADVISING CLASS: %s' % (name, advising))
        t = d.add_table(rows=1, cols=len(COLUMNS))
        for cell, text in zip(t.rows[0].cells, COLUMNS):
            cell.text = text
        for row in rows + [{'title': 'TOTAL', 'units': '9'}]:
            for cell, key in zip(t.add_row().cells, KEYS):
                cell.text = row.get(key, '')
        d.add_paragraph('Prepared by:')
    out = io.BytesIO()
    d.save(out)
    return out.getvalue()


@pytest.fixture()
def world(app, dbx):
    use_term(dbx, '2026-2027', '2nd Semester')
    n = int(uniq('')) + 1
    code = 'LI' + ''.join(chr(65 + int(d)) for d in str(n))     # letters only: names are matched without digits
    pid = 'li' + code.lower()
    dbx.x("INSERT INTO programs (program_id, title, program_code, program_name, total_units, max_units) VALUES (%s,%s,%s,%s,0,NULL)",
          (pid, 'LI ' + code, code, 'LI ' + code))
    cv = dbx.x("INSERT INTO curriculum_versions (program_id, name, effective_academic_year, status, is_default_for_new) "
               "VALUES (%s,'v1','2026-2027','active',1)", (pid,))
    for subj, year, units in (('AB101', 1, 3), ('AB102', 1, 3), ('AB201', 2, 2)):
        dbx.x("INSERT INTO curriculum_subjects (curriculum_version_id, subject_code, code_key, description, units, year_level, semester) "
              "VALUES (%s,%s,%s,%s,%s,%s,2)", (cv, subj[:2] + ' ' + subj[2:], subj, 'Subject ' + subj, units, year))
    dbx.x("INSERT INTO sections (program_id, year_level, section_name, section_letter, max_students, is_active, semester, school_year) "
          "VALUES (%s,'1st Year','1A','A',40,1,2,'2026-2027')", (pid,))
    rooms = {'a': 'Room %d' % (700 + n), 'b': 'Room %d' % (800 + n)}
    dbx.x("INSERT INTO room (room_name) VALUES (%s)", (rooms['a'],))
    teachers = [make_user(dbx, 'faculty', program_id=pid, name='Ana %s Reyes' % code),
                make_user(dbx, 'faculty', name='Ben %s Cruz' % code)]
    admin = make_user(dbx, 'admin')
    return {'code': code, 'pid': pid, 'cv': cv, 'rooms': rooms, 'teachers': teachers, 'admin': admin,
            'client': faculty_login(app, admin)}


def pages(w, conflict=True):
    c, ra, rb = w['code'], w['rooms']['a'], w['rooms']['b']
    ana = [{'day': 'MON\nTUE', 'time': '7:30 – 10:30 (LAB)\n1:00 – 3:00 (LEC)', 'code': 'AB101', 'title': 'whatever',
            'units': '3', 'hours': '5', 'section': '%s 1A' % c, 'room': '%s\n%s' % (ra.upper(), rb.upper())},
           {'day': 'WED', 'time': '10:30 – 1:30', 'code': 'AB201', 'title': 'x', 'units': '2', 'section': '%s 2B' % c,
            'room': ra.upper()},
           {'day': 'THU\nFRI', 'title': 'OIC Program Chair – %s' % c, 'units': '6'},
           {'day': 'MON', 'time': '12:00 – 1:00', 'title': 'Consultation Hour', 'section': '%s 1A' % c}]
    ben = [{'day': 'WED', 'time': '11:00 – 12:00' if conflict else '2:00 – 3:00', 'code': 'AB102', 'title': 'y',
            'units': '3', 'section': '%s 1A' % c, 'room': ra}]
    return [('ANA M. %s REYES' % c, '%s 1A' % c, ana), ('BEN %s CRUZ' % c, '-', ben)]


def upload(client, data, **form):
    return client.post(URL, data=dict({'step': 'preview', 'load_file': (io.BytesIO(data), 'loads.docx')}, **form),
                       content_type='multipart/form-data')


def token_of(html):
    import re
    return re.search(r'name="token" value="([^"]+)"', html).group(1)


def loads_of(dbx, uid):
    return dbx.q("SELECT l.course_code, l.section, l.day, l.time_start, l.time_end, l.room, l.is_published, t.semester "
                 "FROM teaching_loads l LEFT JOIN teaching_load_terms t ON t.teaching_load_id=l.id "
                 "WHERE l.user_id=%s ORDER BY l.day, l.time_start", (uid,))


def test_preview_saves_nothing_and_shows_every_row(world, dbx):
    c = world['client']
    html = upload(c, sheet(pages(world))).get_data(as_text=True)
    ana, ben = world['teachers']
    assert 'Ana %s Reyes' % world['code'] in html and 'Ben %s Cruz' % world['code'] in html
    assert 'Section %s 2B will be created.' % world['code'] in html
    assert 'Room %s will be created.' % world['rooms']['b'] in html
    assert 'Conflict:' in html                                         # Ben's WED class overlaps Ana's in the same room
    assert loads_of(dbx, ana['id']) == [] and loads_of(dbx, ben['id']) == []
    assert dbx.one("SELECT COUNT(*) n FROM sections WHERE program_id=%s", (world['pid'],))['n'] == 1


def test_confirm_needs_both_ticks_then_saves_drafts_duties_sections_and_rooms(world, dbx):
    c = world['client']
    ana, ben = world['teachers']
    token = token_of(upload(c, sheet(pages(world))).get_data(as_text=True))

    r = c.post(URL, data={'step': 'confirm', 'token': token})
    assert r.status_code == 200 and loads_of(dbx, ana['id']) == []
    r = c.post(URL, data={'step': 'confirm', 'token': token, 'create_missing': '1'})
    assert loads_of(dbx, ana['id']) == []                               # the conflict still blocks

    r = c.post(URL, data={'step': 'confirm', 'token': token, 'create_missing': '1', 'allow_conflicts': '1'})
    assert r.status_code == 302, re.findall(r"[^<>]*(?:saved|could not|Error)[^<>]*", r.get_data(as_text=True))
    assert 'Imported 4 class meetings' in flashes(c)
    rows = loads_of(dbx, ana['id'])
    assert [(x['course_code'], x['section'], x['day'], str(x['time_start']), x['room'], x['is_published'], x['semester']) for x in rows] == [
        ('AB 101', '%s 1A' % world['code'], 'Monday', '7:30:00', world['rooms']['a'], 0, 2),
        ('AB 101', '%s 1A' % world['code'], 'Tuesday', '13:00:00', world['rooms']['b'], 0, 2),
        ('AB 201', '%s 2B' % world['code'], 'Wednesday', '10:30:00', world['rooms']['a'], 0, 2)]
    assert len(loads_of(dbx, ben['id'])) == 1
    duties = dbx.q("SELECT kind, title, days, time_start, section, units FROM faculty_duties WHERE user_id=%s ORDER BY kind", (ana['id'],))
    assert [(d['kind'], d['days'], d['section']) for d in duties] == [
        ('advising', None, '%s 1A' % world['code']), ('assignment', 'Thursday/Friday', None),
        ('consultation', 'Monday', '%s 1A' % world['code'])]
    assert float(duties[1]['units']) == 6
    assert dbx.one("SELECT year_level, semester FROM sections WHERE program_id=%s AND section_name='2B'", (world['pid'],)) == {
        'year_level': '2nd Year', 'semester': 2}
    assert dbx.one("SELECT COUNT(*) n FROM room WHERE room_name=%s", (world['rooms']['b'],))['n'] == 1


def test_import_can_save_the_classes_right_away(world, dbx):
    c = world['client']
    ana, ben = world['teachers']
    html = upload(c, sheet(pages(world))).get_data(as_text=True)
    assert 'name="publish_now" value="1" checked' in html                # ticked by default
    r = c.post(URL, data={'step': 'confirm', 'token': token_of(html), 'create_missing': '1', 'allow_conflicts': '1',
                          'publish_now': '1'})
    assert r.status_code == 302 and 'saved and published 4 classes' in flashes(c)
    assert [x['is_published'] for x in loads_of(dbx, ana['id']) + loads_of(dbx, ben['id'])] == [1, 1, 1, 1]


def test_save_all_drafts_from_the_hub_and_one_teacher(world, dbx):
    c = world['client']
    ana, ben = world['teachers']
    token = token_of(upload(c, sheet(pages(world))).get_data(as_text=True))
    c.post(URL, data={'step': 'confirm', 'token': token, 'create_missing': '1', 'allow_conflicts': '1'})
    assert 'Save all drafts (' in c.get('/faculty/scheduling').get_data(as_text=True)   # other tests' drafts count too
    page = '/faculty/schedule-grid/%d/sem/2' % ben['id']
    assert 'Save &amp; Notify Faculty (1)' in c.get(page).get_data(as_text=True)
    r = c.post('/faculty/scheduling/save-drafts', data={'faculty_id': ben['id'], 'semester': 2, 'back': page})
    assert r.status_code == 302 and r.headers['Location'].endswith(page)
    assert [x['is_published'] for x in loads_of(dbx, ben['id'])] == [1]
    assert {x['is_published'] for x in loads_of(dbx, ana['id'])} == {0}
    r = c.post('/faculty/scheduling/save-drafts')
    assert 'saved and published' in flashes(c)
    assert {x['is_published'] for x in loads_of(dbx, ana['id'])} == {1}
    c.post('/faculty/scheduling/save-drafts')
    assert 'no draft classes' in flashes(c)


def test_reimport_replaces_instead_of_adding(world, dbx):
    c = world['client']
    ana = world['teachers'][0]
    for _ in range(2):
        token = token_of(upload(c, sheet(pages(world, conflict=False))).get_data(as_text=True))
        r = c.post(URL, data={'step': 'confirm', 'token': token, 'create_missing': '1'})
        assert r.status_code == 302
    assert len(loads_of(dbx, ana['id'])) == 3
    assert dbx.one("SELECT COUNT(*) n FROM faculty_duties WHERE user_id=%s", (ana['id'],))['n'] == 3


def test_unknown_teacher_and_subject_block_until_chosen(world, dbx):
    c = world['client']
    c_code = world['code']
    data = sheet([('SOMEBODY UNKNOWN', '-', [{'day': 'FRI', 'time': '7:30 – 9:00', 'code': 'AB101', 'title': 'x',
                                              'section': '%s 1A' % c_code, 'room': world['rooms']['a']}]),
                  ('BEN %s CRUZ' % c_code, '-', [{'day': 'FRI', 'time': '9:00 – 10:00', 'code': 'ZZ999', 'title': 'x',
                                                  'section': '%s 1A' % c_code, 'room': world['rooms']['a']}])])
    html = upload(c, data).get_data(as_text=True)
    assert 'No account is named SOMEBODY UNKNOWN' in html and 'ZZ999 is not a subject' in html
    token = token_of(html)
    r = c.post(URL, data={'step': 'confirm', 'token': token})
    assert r.status_code == 200 and 'Fix the rows marked as errors' in r.get_data(as_text=True)
    html = c.post(URL, data={'step': 'recheck', 'token': token, 'teacher_0': str(world['teachers'][0]['id'])}).get_data(as_text=True)
    assert 'Chosen by you.' in html


def test_wrong_term_and_tampered_token_are_refused(world, dbx):
    c = world['client']
    html = upload(c, sheet(pages(world), term='1st Sem. A.Y. 2025-2026')).get_data(as_text=True)
    assert 'but the active term is semester 2 of 2026-2027' in html
    r = c.post(URL, data={'step': 'confirm', 'token': 'forged', 'create_missing': '1', 'allow_conflicts': '1'})
    assert r.status_code == 200 and 'Upload the file again' in r.get_data(as_text=True)


def test_export_docx_reads_back_and_print_page(app, world, dbx):
    c = world['client']
    ana = world['teachers'][0]
    token = token_of(upload(c, sheet(pages(world, conflict=False))).get_data(as_text=True))
    assert c.post(URL, data={'step': 'confirm', 'token': token, 'create_missing': '1'}).status_code == 302

    r = c.get('/faculty/scheduling/export/docx?faculty_id=%d' % ana['id'])
    assert r.status_code == 200 and r.mimetype.endswith('wordprocessingml.document')
    parsed = li.read_docx(io.BytesIO(r.data))
    assert parsed['term']['school_year'] == '2026-2027' and parsed['term']['semester'] == 2
    page = parsed['teachers'][0]
    assert page['advising'] == '%s 1A' % world['code']
    classes = [row for row in page['rows'] if row.get('code')]
    assert [(row['code'], row['units'], row['hours']) for row in classes] == [('AB 101', '3', '5'), ('AB 201', '2', '3')]
    assert any('OIC Program Chair' in row.get('title', '') for row in page['rows'])
    assert any(row.get('title') == 'TOTAL' and row.get('units') == '11' for row in page['rows'])  # 3 + 2 + 6

    # what was exported imports again to the same classes
    with app.test_request_context():
        again = li.preview(parsed, '2026-2027', 2)
        assert again['blocks'][0]['user'].id == ana['id'] and again['classes'] == 3

    html = c.get('/faculty/scheduling/export/print?faculty_id=%d' % ana['id']).get_data(as_text=True)
    assert 'SUMMARY OF FACULTY LOADING' in html and '2nd Sem. A.Y. 2026-2027' in html and 'Consultation Hour' in html

    r = c.post('/faculty/scheduling/export/docx', data={'chair': 'CHAIR NAME', 'dean': 'DEAN NAME', 'vpaa': 'VPAA NAME',
                                                        'remember': '1', 'faculty_id': str(ana['id'])})
    assert r.status_code == 200 and b'VPAA NAME' in _docx_text(r.data)
    assert dbx.one("SELECT setting_value v FROM system_settings WHERE setting_key='loading_sign_vpaa'")['v'] == 'VPAA NAME'


def _docx_text(data):
    d = docx.Document(io.BytesIO(data))
    return '\n'.join(cell.text for t in d.tables for row in t.rows for cell in row.cells).encode()


def test_faculty_schedule_page_can_edit_classes(world, dbx):
    c = world['client']
    ana = world['teachers'][0]
    html = c.get('/faculty/schedule-grid/%d/sem/2' % ana['id']).get_data(as_text=True)
    assert 'View only' not in html and 'Click a class to edit' in html and 'Export DOCX' in html
    before = dbx.one("SELECT COUNT(*) n FROM teaching_loads")['n']
    r = c.post('/faculty/schedule-grid/%d/sem/2' % ana['id'], data={'add_schedule_submit': '1', 'day': 'Monday',
                                                                     'time_start': '07:30', 'time_end': '09:00'})
    assert r.status_code == 405                      # changes are saved through the section page
    assert dbx.one("SELECT COUNT(*) n FROM teaching_loads")['n'] == before
    hub = c.get('/faculty/scheduling').get_data(as_text=True)
    assert 'Import Loads' in hub and 'View Schedule' in hub and 'Manage Schedule' not in hub


def test_teachers_cannot_import(app, world):
    teacher = faculty_login(app, world['teachers'][1])
    r = teacher.get(URL)
    assert r.status_code in (302, 403)


def test_each_year_level_uses_the_curriculum_that_fits_and_saves_it_on_the_sections(world, dbx):
    """Freshmen follow the plan for new students, the older batches the other plan: the choice is made per year level."""
    c, pid = world['client'], world['pid']
    dbx.x("UPDATE curriculum_versions SET is_default_for_new=0 WHERE id=%s", (world['cv'],))
    dbx.x("UPDATE curriculum_subjects SET year_level=3 WHERE curriculum_version_id=%s AND code_key IN ('AB101','AB102')", (world['cv'],))
    new = dbx.x("INSERT INTO curriculum_versions (program_id, name, effective_academic_year, status, is_default_for_new) "
                "VALUES (%s,'freshmen plan','2026-2027','active',1)", (pid,))
    for subj in ('AB101', 'AB102'):
        dbx.x("INSERT INTO curriculum_subjects (curriculum_version_id, subject_code, code_key, description, units, year_level, semester) "
              "VALUES (%s,%s,%s,%s,3,1,2)", (new, subj[:2] + ' ' + subj[2:], subj, 'New ' + subj))
    sec1a = dbx.one("SELECT id FROM sections WHERE program_id=%s AND section_name='1A'", (pid,))['id']
    dbx.x("INSERT INTO section_curricula (section_id, curriculum_version_id) VALUES (%s,%s)", (sec1a, world['cv']))

    html = upload(c, sheet(pages(world, conflict=False))).get_data(as_text=True)
    assert 'freshmen plan (2/2 subjects match)' in html
    assert 'Changes the saved curriculum of %s 1A.' % world['code'] in html
    assert 'is a Year 3' not in html
    token = token_of(html)

    override = c.post(URL, data={'step': 'recheck', 'token': token, 'curriculum_%s_1' % pid: str(world['cv'])}).get_data(as_text=True)
    assert 'is a Year 3, Semester 2 subject' in override                 # the person's pick wins over the best fit

    r = c.post(URL, data={'step': 'confirm', 'token': token, 'create_missing': '1'})
    assert r.status_code == 302
    links = {x['section_name']: x['curriculum_version_id'] for x in dbx.q(
        "SELECT s.section_name, sc.curriculum_version_id FROM section_curricula sc JOIN sections s ON s.id=sc.section_id "
        "WHERE s.program_id=%s", (pid,))}
    assert links == {'1A': new, '2B': world['cv']}
    rows = loads_of(dbx, world['teachers'][0]['id'])
    desc = {x['course_code'] for x in rows}
    assert desc == {'AB 101', 'AB 201'}
    assert dbx.one("SELECT course_description d FROM teaching_loads WHERE user_id=%s AND section=%s LIMIT 1",
                   (world['teachers'][0]['id'], '%s 1A' % world['code']))['d'] == 'New AB101'


def test_analytics_units_match_the_load_sheet(app, world, dbx):
    """A class with a LEC and a LAB meeting counts its units once, units come from the curriculum (not the old
    course list), and assignments without a class (OIC Program Chair, 6 units) count too: 3 + 2 + 6 = 11."""
    import json
    c, ana = world['client'], world['teachers'][0]
    token = token_of(upload(c, sheet(pages(world, conflict=False))).get_data(as_text=True))
    assert c.post(URL, data={'step': 'confirm', 'token': token, 'create_missing': '1'}).status_code == 302
    dbx.x("UPDATE teaching_loads SET is_published=1 WHERE user_id=%s", (ana['id'],))

    html = c.get('/faculty/analytics').get_data(as_text=True)
    data = json.loads(re.search(r'<script id="chart-data" type="application/json">(.*?)</script>', html, re.S).group(1))
    assert dict(zip(data['faculty_labels'], data['faculty_unit_counts']))['Ana %s Reyes' % world['code']] == 11

    sy = c.get('/faculty/school-year-analytics?school_year=2026-2027').get_data(as_text=True)
    row = re.sub(r'\s+', ' ', re.sub(r'<[^>]+>', ' ', sy))
    assert 'Ana %s Reyes 0 11 0 11' % world['code'] in row

    me = faculty_login(app, ana)
    mine = re.sub(r'\s+', ' ', re.sub(r'<[^>]+>', ' ', me.get('/faculty/my-analytics').get_data(as_text=True)))
    assert '2nd Semester 11 / 30 Units 2 classes' in mine


def test_conflicts_saved_by_an_import_are_flagged_on_the_section_and_scheduling_pages(world, dbx):
    c, code = world['client'], world['code']
    token = token_of(upload(c, sheet(pages(world))).get_data(as_text=True))       # Ben's WED class clashes with Ana's room
    assert c.post(URL, data={'step': 'confirm', 'token': token, 'create_missing': '1', 'allow_conflicts': '1'}).status_code == 302

    hub = c.get('/faculty/scheduling').get_data(as_text=True)
    assert 'schedule conflict' in hub and 'same %s' % world['rooms']['a'] in hub
    page = c.get('/faculty/section-grid/prog%s/sec1A/sem2' % world['pid']).get_data(as_text=True)
    assert '1 schedule conflict in this section' in page
    assert page.count('>Conflict</span>') == 1                                       # Ben's 1A class card
    assert '/faculty/section-grid/prog%s/sec2B/sem2' % world['pid'] in page          # link to the other section

    # moving the class to another room clears it
    dbx.x("UPDATE teaching_loads SET room=%s WHERE user_id=%s", (world['rooms']['b'], world['teachers'][1]['id']))
    assert 'schedule conflict' not in c.get('/faculty/section-grid/prog%s/sec1A/sem2' % world['pid']).get_data(as_text=True)
