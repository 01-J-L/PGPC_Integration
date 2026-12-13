"""A program chair schedules a section with the program's PROFED teachers and every GENED teacher only.

Manual section grid and Automatic Assign; admins keep every teacher."""
import pytest

from h_helpers import faculty_login, flashes, make_program, make_user
from test_2026_12_auto_schedule import manual_load, section_loads, subject, wizard, world  # noqa: F401


@pytest.fixture
def chair(app, world, dbx):
    w = world
    other = make_program(dbx)
    w['own'] = make_user(dbx, 'faculty', program_id=w['pid'], name='Own %s Prof' % w['code'])
    w['foreign'] = make_user(dbx, 'faculty', program_id=other['id'], name='Foreign %s Prof' % w['code'])
    w['gened'] = make_user(dbx, 'faculty', name='Gen %s Ed' % w['code'])                 # no program = GENED
    w['untyped'] = make_user(dbx, 'faculty', name='Untyped %s' % w['code'])
    dbx.x("UPDATE users SET expertise_type=NULL WHERE id=%s", (w['untyped']['id'],))
    w['chair'] = make_user(dbx, 'program_chair', program_id=w['pid'], name='Chair %s' % w['code'])
    w['cc'] = faculty_login(app, w['chair'])
    w['grid'] = '/faculty/section-grid/prog%s/sec1A/sem2' % w['pid']
    w['subj'] = []
    for n in (1, 2):                              # subject codes no other test uses
        code = 'C%s%d' % (w['code'], n)
        dbx.x("INSERT INTO curriculum_subjects (curriculum_version_id, subject_code, code_key, description, units, year_level, semester) "
              "VALUES (%s,%s,%s,'c',3,1,2)", (w['cv'], code, code))
        w['subj'].append(code)
    return w


def names(page_or_list, w):
    text = page_or_list if isinstance(page_or_list, str) else ' '.join(t['name'] for t in page_or_list)
    return {k for k in ('own', 'foreign', 'gened', 'untyped') if w[k]['username'].title() in text or
            {'own': 'Own %s Prof', 'foreign': 'Foreign %s Prof', 'gened': 'Gen %s Ed', 'untyped': 'Untyped %s'}[k] % w['code'] in text}


def test_the_chair_sees_the_program_profs_and_the_gened_teachers(chair):
    w = chair
    assert names(w['cc'].get(w['grid']).get_data(as_text=True), w) == {'own', 'gened'}
    assert names(w['cc'].get(w['base'] + '/setup').get_json()['teachers'], w) == {'own', 'gened'}
    # an administrator still sees everyone
    assert names(w['client'].get(w['grid']).get_data(as_text=True), w) == {'own', 'foreign', 'gened', 'untyped'}
    assert names(w['client'].get(w['base'] + '/setup').get_json()['teachers'], w) == {'own', 'foreign', 'gened', 'untyped'}


def add(w, teacher, code=None, day='Monday'):
    w['cc'].post(w['grid'], data={'add_schedule_submit': '1', 'course': code or w['subj'][0], 'faculty': str(teacher['id']),
                                  'room': w['rooms'][0], 'day': day, 'time_start': '07:30', 'time_end': '09:00'})
    return flashes(w['cc'])


def test_the_chair_cannot_add_a_teacher_of_another_program(chair, dbx):
    w = chair
    assert 'program chair can assign' in add(w, w['foreign'])
    assert 'program chair can assign' in add(w, w['untyped'])
    assert section_loads(dbx, w) == []
    assert 'Class added' in add(w, w['gened'])
    assert 'Class added' in add(w, w['own'], w['subj'][1], 'Tuesday')
    assert sorted(x['user_id'] for x in section_loads(dbx, w)) == sorted([w['gened']['id'], w['own']['id']])


def test_a_class_given_before_keeps_its_teacher_when_edited(chair, dbx):
    w = chair
    lid = manual_load(dbx, w, w['foreign'], 'CS 121', 'Tuesday', '07:30', '09:00', w['rooms'][0])
    page = w['cc'].get(w['grid']).get_data(as_text=True)
    assert 'data-teacher-name="Foreign %s Prof"' % w['code'] in page
    edit = {'update_schedule_submit': '1', 'schedule_id': lid, 'course': 'CS121', 'room': w['rooms'][0],
            'day': 'Tuesday', 'time_start': '09:00', 'time_end': '10:30'}
    w['cc'].post(w['grid'], data=dict(edit, faculty=str(w['foreign']['id'])))       # same teacher, new time
    row = dbx.one("SELECT user_id, time_start FROM teaching_loads WHERE id=%s", (lid,))
    assert row['user_id'] == w['foreign']['id'] and str(row['time_start']) == '9:00:00'
    w['cc'].post(w['grid'], data=dict(edit, faculty=str(w['untyped']['id'])))       # another outsider: refused
    assert 'program chair can assign' in flashes(w['cc'])
    assert dbx.one("SELECT user_id FROM teaching_loads WHERE id=%s", (lid,))['user_id'] == w['foreign']['id']


def test_automatic_assign_refuses_and_never_picks_an_outsider(chair, dbx):
    w = chair
    body = wizard(w, [subject(w, 'GE107', w['foreign'])])
    r = w['cc'].post(w['base'] + '/preview', json=body)
    assert r.status_code == 400 and 'choose a teacher from the list' in r.get_json()['error']
    # only the program's prof and GenEd teachers who taught it can be picked
    code = 'Q' + w['code']
    dbx.x("INSERT INTO curriculum_subjects (curriculum_version_id, subject_code, code_key, description, units, year_level, semester) "
          "VALUES (%s,%s,%s,'q',3,1,2)", (w['cv'], code, code))
    for t in (w['foreign'], w['foreign'], w['untyped'], w['own']):
        dbx.x("INSERT INTO teaching_loads (user_id, course_code, course_description, section, day, time_start, time_end, room, "
              "school_year, is_published) VALUES (%s,%s,'x','OLD','Monday','07:30','09:00','R','2024-2025',1)", (t['id'], code))
    rows = {s['key']: s for s in w['cc'].get(w['base'] + '/setup').get_json()['subjects']}
    assert rows[code]['pickable'] == 1
    preview = w['cc'].post(w['base'] + '/preview', json=wizard(w, [dict(subject(w, code, w['own']), teacher_id='auto')])).get_json()
    assert {p['teacher_id'] for p in preview['placed']} == {w['own']['id']}
