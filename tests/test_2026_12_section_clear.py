"""Clear section: delete all classes of a section's term at once from the section grid."""
import pytest

from h_helpers import faculty_login, flashes, make_program, make_user, uniq, use_term

YEAR = '2026-2027'
KEY = 'notify_faculty_on_assignment'


@pytest.fixture
def w(app, dbx, monkeypatch):
    from website.faculty import load_notices
    use_term(dbx, YEAR, '2nd Semester')
    program = make_program(dbx, uniq('CL'))
    dbx.x("INSERT INTO sections (program_id, year_level, section_name, section_letter, max_students, is_active, semester, school_year) "
          "VALUES (%s,'1st Year','1A','A',40,1,2,%s)", (program['id'], YEAR))
    x = {'program': program, 'label': '%s 1A' % program['code'], 'mail': [],
         't1': make_user(dbx, 'faculty'), 't2': make_user(dbx, 'faculty'), 'admin': make_user(dbx, 'admin')}
    x['c'] = faculty_login(app, x['admin'])
    x['grid'] = '/faculty/section-grid/prog%s/sec1A/sem2' % program['id']
    x['clear'] = '/faculty/section-grid/clear/prog%s/sec1A/sem2' % program['id']
    monkeypatch.setattr(load_notices, '_start', lambda app, mails: x['mail'].extend(mails))
    yield x
    dbx.x("DELETE FROM system_settings WHERE setting_key=%s", (KEY,))


def load(dbx, w, code, teacher, day, published, label=None, semester=2, year=YEAR):
    lid = dbx.x("INSERT INTO teaching_loads (user_id, course_code, course_description, section, day, time_start, time_end, room, "
                "school_year, is_published) VALUES (%s,%s,'x',%s,%s,'08:00','10:00','R',%s,%s)",
                (teacher['id'], code, label or w['label'], day, year, published))
    dbx.x("INSERT INTO teaching_load_terms (teaching_load_id, semester) VALUES (%s,%s)", (lid, semester))
    return lid


def ids(dbx):
    return {r['id'] for r in dbx.q("SELECT id FROM teaching_loads")}


def test_only_the_drafts(w, dbx):
    d1 = load(dbx, w, 'A1', w['t1'], 'Monday', 0)
    d2 = load(dbx, w, 'A2', w['t2'], 'Tuesday', 0)
    pub = load(dbx, w, 'A3', w['t1'], 'Wednesday', 1)
    other_section = load(dbx, w, 'A4', w['t1'], 'Monday', 0, label='%s 1B' % w['program']['code'])
    other_term = load(dbx, w, 'A5', w['t1'], 'Monday', 0, semester=1)
    page = w['c'].get(w['grid']).get_data(as_text=True)
    assert 'Clear section' in page and 'Only the drafts</span> (2 classes)' in page

    r = w['c'].post(w['clear'], data={'scope': 'drafts', 'confirm': 'yes'})
    assert r.status_code == 302 and r.headers['Location'].endswith('/sec1A/sem2')
    assert 'deleted 2 classes' in flashes(w['c'])
    left = ids(dbx)
    assert d1 not in left and d2 not in left
    assert {pub, other_section, other_term} <= left
    assert not dbx.q("SELECT 1 FROM teaching_load_terms WHERE teaching_load_id IN (%s,%s)", (d1, d2))


def test_every_class_tells_the_teachers_once(w, dbx):
    w['c'].post('/faculty/system-settings/notify-assignment', data={'notify': '1'})
    flashes(w['c'])
    load(dbx, w, 'B1', w['t1'], 'Monday', 1)
    load(dbx, w, 'B2', w['t1'], 'Tuesday', 1)
    load(dbx, w, 'B3', w['t2'], 'Monday', 0)
    before = dbx.one("SELECT COUNT(*) n FROM notifications")['n']
    w['c'].post(w['clear'], data={'scope': 'all', 'confirm': 'yes'})
    assert 'deleted 3 classes (2 already sent to faculty)' in flashes(w['c'])
    assert not dbx.q("SELECT 1 FROM teaching_loads WHERE section=%s", (w['label'],))
    notes = dbx.q("SELECT user_id, message FROM notifications ORDER BY id DESC LIMIT %s",
                  (dbx.one("SELECT COUNT(*) n FROM notifications")['n'] - before,))
    assert [n['user_id'] for n in notes] == [w['t1']['id']]          # the draft's teacher is not told; one notice for two classes
    assert 'B1' in notes[0]['message'] and 'B2' in notes[0]['message']


def test_nothing_without_the_confirmation(w, dbx):
    lid = load(dbx, w, 'C1', w['t1'], 'Monday', 0)
    w['c'].post(w['clear'], data={'scope': 'all'})
    assert 'Nothing was deleted' in flashes(w['c'])
    w['c'].post(w['clear'], data={'scope': 'everything', 'confirm': 'yes'})
    assert lid in ids(dbx)


def test_classes_of_an_automatic_assign_run_can_be_cleared(w, dbx):
    lid = load(dbx, w, 'D1', w['t1'], 'Monday', 0)
    run = dbx.x("INSERT INTO auto_schedule_runs (program_id, section, school_year, semester, settings, created_at) "
                "VALUES (%s,%s,%s,2,'{}',NOW())", (w['program']['id'], w['label'], YEAR))
    dbx.x("INSERT INTO auto_schedule_run_loads (run_id, teaching_load_id) VALUES (%s,%s)", (run, lid))
    w['c'].post(w['clear'], data={'scope': 'drafts', 'confirm': 'yes'})
    assert lid not in ids(dbx)
    assert not dbx.q("SELECT 1 FROM auto_schedule_run_loads WHERE run_id=%s", (run,))


def test_managers_of_the_program_only(app, w, dbx):
    lid = load(dbx, w, 'E1', w['t1'], 'Monday', 0)
    for user in (w['t1'], make_user(dbx, 'program_chair', program_id=make_program(dbx)['id'])):
        r = faculty_login(app, user).post(w['clear'], data={'scope': 'all', 'confirm': 'yes'})
        assert r.status_code in (302, 403)
    assert lid in ids(dbx)


def test_no_button_on_an_empty_section(w, dbx):
    assert 'Clear section' not in w['c'].get(w['grid']).get_data(as_text=True)
