"""Automatic Assign on the section schedule grid: setup, preview and save as drafts, with no conflicts.

The manual add / edit / delete of the grid is covered by its own tests and is not used here."""
import pytest

from h_helpers import faculty_login, make_program, make_user, uniq, use_term
from website.faculty import scheduling

YEAR = '2026-2027'


@pytest.fixture
def world(app, dbx):
    use_term(dbx, YEAR, '2nd Semester')
    n = int(uniq('')) + 1
    code = 'AS' + ''.join(chr(65 + int(d)) for d in str(n))
    pid = 'as' + code.lower()
    dbx.x("INSERT INTO programs (program_id, title, program_code, program_name, total_units, max_units) VALUES (%s,%s,%s,%s,0,NULL)",
          (pid, 'AS ' + code, code, 'AS ' + code))
    cv = dbx.x("INSERT INTO curriculum_versions (program_id, name, effective_academic_year, status, is_default_for_new) "
               "VALUES (%s,'v1',%s,'active',1)", (pid, YEAR))
    for subj, official in (('CC104', 'CC 104'), ('GE107', 'GE 107'), ('NSTP2', 'NSTP 2'), ('CS121', 'CS 121')):
        dbx.x("INSERT INTO curriculum_subjects (curriculum_version_id, subject_code, code_key, description, units, year_level, semester) "
              "VALUES (%s,%s,%s,%s,3,1,2)", (cv, official, subj, 'Subject ' + subj))
    dbx.x("INSERT INTO sections (program_id, year_level, section_name, section_letter, max_students, is_active, semester, school_year) "
          "VALUES (%s,'1st Year','1A','A',40,1,2,%s)", (pid, YEAR))
    rooms = ['AS Room %d' % n, 'AS Lab %d' % n]
    for r in rooms:
        dbx.x("INSERT INTO room (room_name) VALUES (%s)", (r,))
    teachers = [make_user(dbx, 'faculty', program_id=pid, name='Ana %s Reyes' % code),
                make_user(dbx, 'faculty', name='Ben %s Cruz' % code)]
    admin = make_user(dbx, 'admin')
    base = '/faculty/section-grid/auto/prog%s/sec1A/sem2' % pid
    return {'code': code, 'pid': pid, 'cv': cv, 'rooms': rooms, 'teachers': teachers, 'label': '%s 1A' % code,
            'client': faculty_login(app, admin), 'base': base}


def manual_load(dbx, w, teacher, code, day, start, end, room, label=None, published=1):
    lid = dbx.x("INSERT INTO teaching_loads (user_id, course_code, course_description, section, day, time_start, time_end, room, "
                "school_year, is_published) VALUES (%s,%s,'x',%s,%s,%s,%s,%s,%s,%s)",
                (teacher['id'], code, label or w['label'], day, start, end, room, YEAR, published))
    dbx.x("INSERT INTO teaching_load_terms (teaching_load_id, semester, curriculum_version_id) VALUES (%s,2,%s)", (lid, w['cv']))
    return lid


def wizard(w, subjects, **settings):
    body = {'curriculum_id': w['cv'], 'days': ['Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday'],
            'start': '07:30', 'end': '17:00', 'lunch_start': '12:00', 'lunch_end': '13:00', 'max_hours': 8,
            'remember_fixed_days': True, 'subjects': subjects}
    body.update(settings)
    return body


def subject(w, code, teacher, lec=(1, 3), lab=(0, 0), fixed=''):
    return {'code': code, 'include': True, 'teacher_id': teacher['id'], 'fixed_day': fixed,
            'lec_meetings': lec[0], 'lec_hours': lec[1], 'lab_meetings': lab[0], 'lab_hours': lab[1],
            'lec_rooms': [w['rooms'][0]], 'lab_rooms': [w['rooms'][1]]}


def section_loads(dbx, w):
    return dbx.q("SELECT t.*, tt.semester, tt.curriculum_version_id FROM teaching_loads t "
                 "LEFT JOIN teaching_load_terms tt ON tt.teaching_load_id = t.id WHERE t.section=%s ORDER BY t.id", (w['label'],))


def test_setup_lists_the_subjects_and_marks_the_scheduled_ones(world, dbx):
    w = world
    manual_load(dbx, w, w['teachers'][0], 'CC 104', 'Monday', '07:30', '10:30', w['rooms'][0])
    manual_load(dbx, w, w['teachers'][1], 'GE 107', 'Monday', '07:30', '09:00', 'Elsewhere', label='%s 2B' % w['code'])
    data = w['client'].get(w['base'] + '/setup').get_json()
    assert data['ok'] and data['section'] == w['label'] and data['curriculum']['id'] == w['cv']
    rows = {s['key']: s for s in data['subjects']}
    assert set(rows) == {'CC104', 'GE107', 'NSTP2', 'CS121'}
    assert rows['CC104']['scheduled'] == 1 and rows['GE107']['scheduled'] == 0
    assert rows['GE107']['teacher_id'] == w['teachers'][1]['id']          # teaches it in another section
    assert w['rooms'][1] in data['lab_rooms'] and w['rooms'][0] in data['lecture_rooms']


def test_preview_then_save_adds_drafts_without_conflicts(app, world, dbx):
    w = world
    ana, ben = w['teachers']
    kept = manual_load(dbx, w, ana, 'CS 121', 'Monday', '07:30', '10:30', w['rooms'][0])
    # Ben teaches elsewhere all Tuesday and Wednesday morning, and the room is taken on Thursday
    manual_load(dbx, w, ben, 'ZZ 1', 'Tuesday', '07:30', '17:00', 'Other', label='%s 2B' % w['code'])
    manual_load(dbx, w, ben, 'ZZ 2', 'Wednesday', '07:30', '12:00', 'Other', label='%s 2B' % w['code'])
    manual_load(dbx, w, make_user(dbx, 'faculty'), 'ZZ 3', 'Thursday', '07:30', '17:00', w['rooms'][0], label='%s 3C' % w['code'])
    before = dbx.one("SELECT * FROM teaching_loads WHERE id=%s", (kept,))

    body = wizard(w, [subject(w, 'CC104', ana, lec=(2, 1.5), lab=(1, 3)),
                      subject(w, 'GE107', ben, lec=(2, 1.5)),
                      subject(w, 'NSTP2', ben, lec=(1, 3), fixed='Saturday')])
    preview = w['client'].post(w['base'] + '/preview', json=body).get_json()
    assert preview['ok'] and preview['complete'] and preview['meetings'] == 6 and not preview['unplaced']
    assert len(section_loads(dbx, w)) == 1                                 # nothing saved by a preview
    by_key = {p['key']: p for p in preview['placed']}
    assert by_key['NSTP2-lec-1']['day'] == 'Saturday'
    assert by_key['CC104-lab-1']['room'] == w['rooms'][1]
    assert all(p['day'] not in ('Tuesday',) for p in preview['placed'] if p['teacher_id'] == ben['id'])
    assert all(p['day'] != 'Thursday' or p['room'] != w['rooms'][0] for p in preview['placed'])

    body['placements'] = [{k: p[k] for k in ('key', 'day', 'start', 'end', 'room')} for p in preview['placed']]
    r = w['client'].post(w['base'] + '/apply', json=body)
    assert r.status_code == 200 and r.get_json()['saved'] == 6
    rows = section_loads(dbx, w)
    new = [x for x in rows if x['id'] != kept]
    assert len(new) == 6 and all(x['is_published'] == 0 for x in new)              # drafts
    assert all(x['semester'] == 2 and x['curriculum_version_id'] == w['cv'] for x in new)
    assert {x['course_code'] for x in new} == {'CC 104', 'GE 107', 'NSTP 2'}
    assert dbx.one("SELECT * FROM teaching_loads WHERE id=%s", (kept,)) == before   # the manual class is untouched
    with app.app_context():
        assert not [c for c in scheduling.find_conflicts(YEAR, 2)
                    if w['label'] in (c['a'].section, c['b'].section)]
    assert dbx.one("SELECT day FROM auto_schedule_fixed_days WHERE program_id=%s AND code_key='NSTP2'", (w['pid'],))['day'] == 'Saturday'
    setup = w['client'].get(w['base'] + '/setup').get_json()
    assert {s['key']: s['fixed_day'] for s in setup['subjects']}['NSTP2'] == 'Saturday'
    assert {s['key']: s['scheduled'] for s in setup['subjects']}['CC104'] == 3


def test_a_slot_taken_after_the_preview_is_refused_and_nothing_is_saved(world, dbx):
    w = world
    ana = w['teachers'][0]
    body = wizard(w, [subject(w, 'GE107', ana, lec=(1, 3)), subject(w, 'CS121', ana, lec=(1, 3))])
    preview = w['client'].post(w['base'] + '/preview', json=body).get_json()
    first = preview['placed'][0]
    # someone else puts a class in the same room at the same time
    manual_load(dbx, w, make_user(dbx, 'faculty'), 'ZZ 9', first['day'], first['start'], first['end'], first['room'],
                label='%s 4D' % w['code'])
    body['placements'] = [{k: p[k] for k in ('key', 'day', 'start', 'end', 'room')} for p in preview['placed']]
    r = w['client'].post(w['base'] + '/apply', json=body)
    assert r.status_code == 409 and 'Run the preview again' in r.get_json()['error']
    assert section_loads(dbx, w) == []


def test_changed_placements_are_refused(world, dbx):
    w = world
    ana = w['teachers'][0]
    body = wizard(w, [subject(w, 'GE107', ana, lec=(1, 3))])
    p = w['client'].post(w['base'] + '/preview', json=body).get_json()['placed'][0]
    for change in ({'end': '23:00'}, {'room': w['rooms'][1]}, {'day': 'Sunday'}, {'key': 'CS121-lec-1'}):
        body['placements'] = [dict({k: p[k] for k in ('key', 'day', 'start', 'end', 'room')}, **change)]
        r = w['client'].post(w['base'] + '/apply', json=body)
        assert r.status_code == 400, change
    assert section_loads(dbx, w) == []


def test_a_subject_already_scheduled_is_not_offered(world, dbx):
    w = world
    manual_load(dbx, w, w['teachers'][0], 'GE 107', 'Friday', '07:30', '10:30', w['rooms'][0])
    r = w['client'].post(w['base'] + '/preview', json=wizard(w, [subject(w, 'GE107', w['teachers'][0])]))
    assert r.status_code == 400 and 'not an unscheduled subject' in r.get_json()['error']


def test_what_does_not_fit_is_explained(world, dbx):
    w = world
    ana = w['teachers'][0]
    for day in ('Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday'):
        manual_load(dbx, w, ana, 'ZZ', day, '07:30', '17:00', 'Other', label='%s 9Z' % w['code'])
    data = w['client'].post(w['base'] + '/preview', json=wizard(w, [subject(w, 'GE107', ana)])).get_json()
    assert data['ok'] and not data['complete'] and not data['placed']
    assert 'Ana %s Reyes is busy' % w['code'] in data['unplaced'][0]['reason']


def test_only_managers_of_the_program_may_use_it(app, world, dbx):
    w = world
    teacher = faculty_login(app, w['teachers'][0])
    body = wizard(w, [subject(w, 'GE107', w['teachers'][0])])
    body['placements'] = [{'key': 'GE107-lec-1', 'day': 'Monday', 'start': '07:30', 'end': '10:30', 'room': w['rooms'][0]}]
    assert teacher.post(w['base'] + '/apply', json=body).status_code in (302, 403)
    other_chair = faculty_login(app, make_user(dbx, 'program_chair', program_id=make_program(dbx)['id']))
    assert other_chair.post(w['base'] + '/apply', json=body).status_code in (302, 403)
    assert section_loads(dbx, w) == []


def test_the_grid_page_shows_the_button_and_still_adds_by_hand(world, dbx):
    w = world
    page = w['client'].get('/faculty/section-grid/prog%s/sec1A/sem2' % w['pid']).get_data(as_text=True)
    assert 'Automatic Assign' in page and 'open-auto-assign' in page
    r = w['client'].post('/faculty/section-grid/prog%s/sec1A/sem2' % w['pid'], data={
        'add_schedule_submit': '1', 'course': 'GE107', 'faculty': str(w['teachers'][0]['id']), 'room': w['rooms'][0],
        'day': 'Monday', 'time_start': '07:30', 'time_end': '09:00'})
    assert r.status_code == 302
    assert [x['course_code'] for x in section_loads(dbx, w)] == ['GE 107']


# ---------------------------------------------------------------------------
# phase 2: settings kept per section, and "Undo last Automatic Assign"
# ---------------------------------------------------------------------------

def run_and_save(w, subjects, **settings):
    body = wizard(w, subjects, **settings)
    body['lecture_rooms'], body['lab_rooms'] = [w['rooms'][0]], [w['rooms'][1]]
    preview = w['client'].post(w['base'] + '/preview', json=body).get_json()
    body['placements'] = [{k: p[k] for k in ('key', 'day', 'start', 'end', 'room')} for p in preview['placed']]
    r = w['client'].post(w['base'] + '/apply', json=body)
    assert r.status_code == 200, r.get_json()
    return r.get_json()


def test_a_saved_run_keeps_its_settings_for_next_time(world, dbx):
    w = world
    ana, ben = w['teachers']
    run_and_save(w, [subject(w, 'GE107', ben, lec=(2, 1.5)), dict(subject(w, 'CS121', ana), include=False)],
                 days=['Monday', 'Wednesday', 'Friday'], max_hours=6)
    setup = w['client'].get(w['base'] + '/setup').get_json()
    last = setup['last_settings']
    assert last['days'] == ['Monday', 'Wednesday', 'Friday'] and last['max_hours'] == 6
    assert last['lecture_rooms'] == [w['rooms'][0]] and 'placements' not in last
    rows = {r['code']: r for r in last['subjects']}
    assert rows['GE107']['teacher_id'] == ben['id'] and rows['GE107']['lec_meetings'] == 2
    assert rows['CS121']['include'] is False
    assert setup['last_run']['drafts'] == 2 and not setup['last_run']['undone']


def test_undo_removes_only_the_drafts_of_the_last_run(world, dbx):
    w = world
    ana, ben = w['teachers']
    by_hand = manual_load(dbx, w, ana, 'NSTP 2', 'Saturday', '07:30', '10:30', w['rooms'][0], published=0)
    saved = run_and_save(w, [subject(w, 'GE107', ben, lec=(2, 1.5)), subject(w, 'CC104', ana)])
    assert saved['saved'] == 3
    run_ids = [x['id'] for x in section_loads(dbx, w) if x['id'] != by_hand]
    dbx.x("UPDATE teaching_loads SET is_published=1 WHERE id=%s", (run_ids[0],))     # one already sent to faculty

    run = w['client'].get(w['base'] + '/setup').get_json()['last_run']
    assert (run['drafts'], run['published']) == (2, 1)
    assert w['client'].post(w['base'] + '/undo', json={'run_id': run['id'] + 999}).status_code == 409   # stale wizard
    r = w['client'].post(w['base'] + '/undo', json={'run_id': run['id']})
    assert r.status_code == 200 and (r.get_json()['removed'], r.get_json()['kept']) == (2, 1)

    left = {x['id'] for x in section_loads(dbx, w)}
    assert left == {by_hand, run_ids[0]}                       # the class added by hand and the published one stay
    assert dbx.one("SELECT COUNT(*) n FROM teaching_load_terms WHERE teaching_load_id IN (%s)" %
                   ','.join(str(i) for i in run_ids[1:]))['n'] == 0
    after = w['client'].get(w['base'] + '/setup').get_json()['last_run']
    assert after['undone'] and after['undone_at']
    assert w['client'].post(w['base'] + '/undo', json={'run_id': run['id']}).status_code == 409    # only once


def test_a_class_deleted_by_hand_drops_out_of_its_run(world, dbx):
    w = world
    run_and_save(w, [subject(w, 'GE107', w['teachers'][1], lec=(2, 1.5))])
    first = section_loads(dbx, w)[0]['id']
    r = w['client'].post('/faculty/section-schedule/delete/%d' % first)
    assert r.status_code == 302
    run = w['client'].get(w['base'] + '/setup').get_json()['last_run']
    assert run['drafts'] == 1
    assert w['client'].post(w['base'] + '/undo', json={'run_id': run['id']}).get_json()['removed'] == 1
    assert section_loads(dbx, w) == []


def test_undo_is_for_managers_of_the_program_only(app, world, dbx):
    w = world
    run_and_save(w, [subject(w, 'GE107', w['teachers'][1])])
    run = w['client'].get(w['base'] + '/setup').get_json()['last_run']
    teacher = faculty_login(app, w['teachers'][0])
    assert teacher.post(w['base'] + '/undo', json={'run_id': run['id']}).status_code in (302, 403)
    assert len(section_loads(dbx, w)) == 1


# ---------------------------------------------------------------------------
# phase 3: a whole year level in one run, and "Let the system pick" the teacher
# ---------------------------------------------------------------------------

def add_section(dbx, w, name, year_level='1st Year'):
    dbx.x("INSERT INTO sections (program_id, year_level, section_name, section_letter, max_students, is_active, semester, school_year) "
          "VALUES (%s,%s,%s,%s,40,1,2,%s)", (w['pid'], year_level, name, name[-1], YEAR))


def taught_before(dbx, w, teacher, code, times=1):
    for _ in range(times):
        dbx.x("INSERT INTO teaching_loads (user_id, course_code, course_description, section, day, time_start, time_end, room, "
              "school_year, is_published) VALUES (%s,%s,'x','OLD 1A','Monday','07:30','10:30','R','2024-2025',1)",
              (teacher['id'], code))


def auto(w, code, lec=(1, 3)):
    return dict(subject(w, code, w['teachers'][0], lec=lec), teacher_id='auto')


def own_subject(dbx, w, n):
    """A curriculum subject only this test uses: (code key, official code)."""
    key = 'P%s%d' % (w['code'], n)
    dbx.x("INSERT INTO curriculum_subjects (curriculum_version_id, subject_code, code_key, description, units, year_level, semester) "
          "VALUES (%s,%s,%s,'Picked subject',3,1,2)", (w['cv'], key, key))
    return key


def save(w, body):
    preview = w['client'].post(w['base'] + '/preview', json=body).get_json()
    assert preview['ok'], preview
    body['placements'] = [{k: p[k] for k in ('key', 'day', 'start', 'end', 'room', 'teacher_id')} for p in preview['placed']]
    return preview, w['client'].post(w['base'] + '/apply', json=body)


def test_setup_offers_the_other_sections_of_the_year_and_who_can_be_picked(world, dbx):
    w = world
    add_section(dbx, w, '1C'), add_section(dbx, w, '1B'), add_section(dbx, w, '2A', '2nd Year')
    p1, p2 = own_subject(dbx, w, 1), own_subject(dbx, w, 2)
    taught_before(dbx, w, w['teachers'][0], p1)
    manual_load(dbx, w, w['teachers'][1], p2, 'Friday', '07:30', '10:30', 'X' + w['code'], label='%s 1B' % w['code'])
    data = w['client'].get(w['base'] + '/setup').get_json()
    assert [o['name'] for o in data['other_sections']] == ['1B', '1C']
    assert {o['name']: o['scheduled'] for o in data['other_sections']} == {'1B': 1, '1C': 0}
    rows = {s['key']: s for s in data['subjects']}
    assert rows[p1]['pickable'] == 1                                         # Ana taught it in an earlier year
    assert rows[p2]['pickable'] == 1                                         # Ben teaches it in 1B this term


def test_a_year_level_in_one_run_with_picked_teachers(app, world, dbx):
    w = world
    ana, ben = w['teachers']
    add_section(dbx, w, '1B'), add_section(dbx, w, '1C')
    p1 = own_subject(dbx, w, 1)
    taught_before(dbx, w, ana, p1, times=3)
    taught_before(dbx, w, ben, p1)
    kept = manual_load(dbx, w, ben, 'GE 107', 'Friday', '07:30', '10:30', 'X' + w['code'], label='%s 1B' % w['code'])
    body = wizard(w, [auto(w, p1), subject(w, 'GE107', ben)], sections=['1B', '1C'], teacher_max_hours=6)
    preview, r = save(w, body)
    assert preview['complete'] and preview['sections'] == ['1A', '1B', '1C']
    assert preview['skipped'] == [{'section': '1B', 'subjects': ['GE 107']}]
    assert r.status_code == 200, r.get_json()
    assert r.get_json()['sections'] == {'1A': 2, '1B': 1, '1C': 2}
    loads = dbx.q("SELECT section, course_code, user_id, is_published FROM teaching_loads WHERE school_year=%s AND section LIKE %s "
                  "AND id <> %s", (YEAR, w['code'] + ' 1%', kept))
    assert len(loads) == 5 and not any(x['is_published'] for x in loads)
    cc = {x['section']: x['user_id'] for x in loads if x['course_code'] == p1}
    # Ana taught it most: she keeps it while she has room (6 h a week = 2 sections); Ben takes the third
    assert sorted(cc.values()) == sorted([ana['id'], ana['id'], ben['id']])
    with app.app_context():
        assert not [(c['a'].section, c['b'].section, c['reasons'], c['a'].room, c['b'].room) for c in scheduling.find_conflicts(YEAR, 2)
                    if c['a'].section.startswith(w['code'] + ' ') or c['b'].section.startswith(w['code'] + ' ')]
    runs = dbx.q("SELECT section FROM auto_schedule_runs WHERE program_id=%s ORDER BY section", (w['pid'],))
    assert [x['section'] for x in runs] == ['%s 1A' % w['code'], '%s 1B' % w['code'], '%s 1C' % w['code']]


def test_no_one_to_pick_is_explained_and_a_changed_teacher_is_refused(world, dbx):
    w = world
    ana, ben = w['teachers']
    p1, p2 = own_subject(dbx, w, 1), own_subject(dbx, w, 2)
    taught_before(dbx, w, ana, p1)
    body = wizard(w, [auto(w, p1), auto(w, p2)])
    preview = w['client'].post(w['base'] + '/preview', json=body).get_json()
    assert [u['subject_code'] for u in preview['unplaced']] == [p2]
    assert 'No teacher has taught it before' in preview['unplaced'][0]['reason']
    picked = [p for p in preview['placed'] if p['code'] == p1]
    assert picked and all(p['teacher_id'] == ana['id'] and p['picked'] for p in picked)
    body['placements'] = [dict({k: p[k] for k in ('key', 'day', 'start', 'end', 'room')}, teacher_id=ben['id'])
                          for p in preview['placed']]
    r = w['client'].post(w['base'] + '/apply', json=body)
    assert r.status_code == 400 and 'teachers' in r.get_json()['error']
    assert section_loads(dbx, w) == []


def test_only_sections_of_the_same_year(world, dbx):
    w = world
    add_section(dbx, w, '2A', '2nd Year')
    body = wizard(w, [subject(w, 'CC104', w['teachers'][0])], sections=['2A'])
    r = w['client'].post(w['base'] + '/preview', json=body)
    assert r.status_code == 400 and 'not a section of' in r.get_json()['error']
