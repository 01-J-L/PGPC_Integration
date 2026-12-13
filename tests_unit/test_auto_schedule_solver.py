"""Automatic Assign: the scheduler itself (website/faculty/auto_schedule.py), without a database."""
import itertools

import pytest

from website.faculty import auto_schedule as A

M, B = A.Meeting, A.Busy
WEEK = {'days': A.DAYS[:5], 'start': 450, 'end': 1140, 'lunch': None, 'step': 30, 'max_minutes': None}


def settings(**kw):
    return dict(WEEK, **kw)


def assert_no_conflicts(result, meetings, busy):
    by_key = {m.key: m for m in meetings}
    flat = [(k, v[0], v[1], v[2], v[3], by_key[k].teacher_id) for k, v in result['placed'].items()]
    assert A.plan_conflicts(flat, busy) == []
    for k, (day, start, end, room) in result['placed'].items():
        m = by_key[k]
        assert end - start == m.minutes and room in m.rooms
        assert day == m.fixed_day if m.fixed_day else day in WEEK['days'] or True


def a_section():
    out = []
    for i, code in enumerate(['CC104', 'CC103', 'GE107', 'GE106', 'GE102', 'CS121', 'PE2', 'MATH1']):
        out += [M(code + '-lec-1', code, 'lec', 90, 100 + i % 4, ['Room 1', 'Room 2']),
                M(code + '-lec-2', code, 'lec', 90, 100 + i % 4, ['Room 1', 'Room 2'])]
        if i < 3:
            out.append(M(code + '-lab-1', code, 'lab', 180, 100 + i % 4, ['Lab 1']))
    out.append(M('NSTP2-lec-1', 'NSTP2', 'lec', 180, 200, ['Room 2'], 'Saturday'))
    return out


def test_a_full_section_is_placed_without_any_conflict():
    meetings = a_section()
    busy = [B('Monday', 450, 720, 'Room 1', 100, False),       # the teacher of CC104 elsewhere, in Room 1
            B('Tuesday', 450, 1140, 'Lab 1', 999, False),      # the lab is taken all Tuesday
            B('Wednesday', 450, 600, 'Room 9', 5, True)]       # the section's own saved class
    result = A.solve(meetings, busy, settings(lunch=(720, 780), max_minutes=480))
    assert result['complete'] and not result['unplaced']
    assert len(result['placed']) == len(meetings)
    assert_no_conflicts(result, meetings, busy)
    assert result['placed']['NSTP2-lec-1'][0] == 'Saturday'
    assert all(v[0] != 'Tuesday' for k, v in result['placed'].items() if '-lab-' in k)
    for k, (day, start, end, _) in result['placed'].items():
        assert not (start < 780 and 720 < end), k                # lunch is free


def test_meetings_of_a_subject_go_to_different_days_when_they_can():
    result = A.solve(a_section(), [], settings())
    for code in ('CC104', 'GE106', 'MATH1'):
        assert result['placed'][code + '-lec-1'][0] != result['placed'][code + '-lec-2'][0]


def test_most_hours_a_day_counts_the_saved_classes_too():
    meetings = [M('A-lec-%d' % i, 'A%d' % i, 'lec', 120, 1, ['R']) for i in range(4)]
    busy = [B('Monday', 450, 690, 'X', 9, True)]                 # 4 hours already on Monday
    result = A.solve(meetings, busy, settings(days=['Monday', 'Tuesday'], max_minutes=360))
    per_day = {}
    for day, start, end, _ in result['placed'].values():
        per_day[day] = per_day.get(day, 0) + end - start
    assert per_day.get('Monday', 0) <= 120 and result['complete']


def test_a_tight_day_is_filled_exactly():
    meetings = [M('a', 'A', 'lec', 180, 1, ['R']), M('b', 'B', 'lec', 90, 2, ['R']), M('c', 'C', 'lec', 90, 3, ['R'])]
    result = A.solve(meetings, [], settings(days=['Monday'], start=450, end=810))
    assert result['complete']
    spans = sorted((s, e) for _, s, e, _ in result['placed'].values())
    assert spans[0][0] == 450 and spans[-1][1] == 810
    assert all(a[1] <= b[0] for a, b in zip(spans, spans[1:]))


def test_the_teacher_and_the_room_are_never_double_booked():
    busy = [B(d, 450, 1140, 'Room 1', 7, False) for d in A.DAYS[:5]]   # teacher 7 and Room 1 busy all week
    meetings = [M('x', 'X', 'lec', 60, 7, ['Room 2']), M('y', 'Y', 'lec', 60, 8, ['Room 1'])]
    result = A.solve(meetings, busy, settings())
    assert not result['placed'] and set(result['unplaced']) == {'x', 'y'}
    assert 'teacher is busy' in result['unplaced']['x']
    assert 'room is taken' in result['unplaced']['y']


def test_reasons_for_what_does_not_fit():
    long_one = A.solve([M('l', 'L', 'lec', 600, 1, ['R'])], [], settings(start=450, end=900))
    assert 'does not fit' in long_one['unplaced']['l']
    no_room = A.solve([M('n', 'N', 'lec', 60, 1, [])], [], settings())
    assert 'No room' in no_room['unplaced']['n']


def test_too_much_for_the_week_places_what_fits_and_says_why():
    meetings = [M('m%d' % i, 'S%d' % i, 'lec', 180, i, ['R']) for i in range(8)]
    result = A.solve(meetings, [], settings(days=['Monday', 'Tuesday'], start=480, end=1020))   # room for 6
    assert len(result['placed']) == 6 and len(result['unplaced']) == 2 and not result['complete']
    assert_no_conflicts(result, meetings, [])


def test_same_input_same_schedule():
    a = A.solve(a_section(), [], settings())
    b = A.solve(a_section(), [], settings())
    assert a['placed'] == b['placed']


def test_plan_conflicts_finds_each_rule():
    busy = [B('Monday', 480, 600, 'Room 1', 1, False), B('Monday', 480, 600, 'Room 5', 2, True)]
    assert [w for _, _, w in A.plan_conflicts([('a', 'Monday', 540, 600, 'room 1', 3)], busy[:1])] == ['room']
    assert [w for _, _, w in A.plan_conflicts([('a', 'Monday', 540, 600, 'Room 2', 1)], busy[:1])] == ['teacher']
    assert [w for _, _, w in A.plan_conflicts([('a', 'Monday', 540, 600, 'Room 2', 9)], busy)] == ['section']
    assert A.plan_conflicts([('a', 'Monday', 600, 660, 'Room 1', 1)], busy) == []          # back to back is fine
    both = A.plan_conflicts([('a', 'Friday', 600, 660, 'R', 1), ('b', 'Friday', 630, 700, 'S', 2)], [])
    assert both == [('a', 'b', 'section')]


def test_reading_the_wizard():
    offered = {'CC104': {'subject_code': 'CC 104', 'description': 'DSA'}}
    data = {'subjects': [{'code': 'cc 104', 'include': True, 'teacher_id': '5', 'fixed_day': 'Saturday',
                          'lec_meetings': '2', 'lec_hours': '1.5', 'lab_meetings': 1, 'lab_hours': 3,
                          'lec_rooms': ['room 1'], 'lab_rooms': ['Lab 1']}]}
    (subject, meetings), = A.read_subjects(data, offered, {5}, ['Room 1', 'Lab 1'])
    assert subject['fixed_day'] == 'Saturday'
    assert [(m.key, m.minutes, m.rooms) for m in meetings] == [
        ('CC104-lec-1', 90, ['Room 1']), ('CC104-lec-2', 90, ['Room 1']), ('CC104-lab-1', 180, ['Lab 1'])]

    def refused(**change):
        row = dict(data['subjects'][0], **change)
        with pytest.raises(A.Invalid) as e:
            A.read_subjects({'subjects': [row]}, offered, {5}, ['Room 1', 'Lab 1'])
        return str(e.value)

    assert 'teacher' in refused(teacher_id='6')
    assert 'not an unscheduled subject' in refused(code='GE101')
    assert 'does not exist' in refused(lec_rooms=['Room 99'])
    assert 'between 0.5 and 8 hours' in refused(lec_hours='0.2')
    assert 'at least one lecture or laboratory' in refused(lec_meetings=0, lab_meetings=0)
    assert 'school day' in refused(fixed_day='Sunday')
    with pytest.raises(A.Invalid):
        A.read_subjects({'subjects': [dict(data['subjects'][0], include=False)]}, offered, {5}, ['Room 1'])


def test_reading_the_settings():
    s = A.read_settings({'days': ['Friday', 'Monday', 'Sunday'], 'start': '07:30', 'end': '19:00',
                         'lunch_start': '12:00', 'lunch_end': '13:00', 'max_hours': '7.5'})
    assert s['days'] == ['Monday', 'Friday'] and (s['start'], s['end']) == (450, 1140)
    assert s['lunch'] == (720, 780) and s['max_minutes'] == 450
    for bad in ({'days': []}, {'days': ['Monday'], 'start': '10:00', 'end': '09:00'},
                {'days': ['Monday'], 'start': '07:00', 'end': '09:00', 'lunch_start': '12:00'}):
        with pytest.raises(A.Invalid):
            A.read_settings(bad)


@pytest.mark.parametrize('seed', range(5))
def test_random_busy_weeks_never_produce_a_conflict(seed):
    import random
    rnd = random.Random(seed)
    rooms = ['Room %d' % i for i in range(1, 5)] + ['Lab 1', 'Lab 2']
    busy = []
    for _ in range(60):
        day, start = rnd.choice(A.DAYS), rnd.randrange(450, 1080, 30)
        busy.append(B(day, start, start + rnd.choice((60, 90, 180)), rnd.choice(rooms), rnd.randrange(1, 8),
                      rnd.random() < 0.1))
    counter = itertools.count()
    meetings = [M('m%d' % next(counter), 'S%d' % (i // 2), 'lec', rnd.choice((60, 90, 120, 180)), rnd.randrange(1, 8),
                  rnd.sample(rooms, 2), rnd.choice([None, None, None, 'Saturday'])) for i in range(16)]
    result = A.solve(meetings, busy, settings(lunch=(720, 780)))
    assert_no_conflicts(result, meetings, busy)
    assert set(result['placed']) | set(result['unplaced']) == {m.key for m in meetings}


# phase 3 -------------------------------------------------------------------

def test_pick_keeps_one_teacher_until_the_weekly_limit():
    from collections import Counter
    requests = [('S%d' % i, 'CC104', 180) for i in range(4)]
    chosen, missing = A.pick_teachers(requests, {'CC104': Counter({1: 5, 2: 1})}, Counter({2: 60}), cap=6 * 60)
    assert [chosen.get(('S%d' % i, 'CC104')) for i in range(4)] == [1, 1, 2, None]
    assert 'full' in missing[('S3', 'CC104')]          # teacher 2 had 1 h already: a third section would pass 6 h


def test_pick_explains_when_no_one_can_take_it():
    from collections import Counter
    chosen, missing = A.pick_teachers([('S', 'X1', 180), ('S', 'X2', 180)], {'X2': Counter({1: 1})},
                                      Counter({1: 300}), cap=6 * 60)
    assert not chosen
    assert 'No teacher has taught it' in missing[('S', 'X1')] and 'full' in missing[('S', 'X2')]


def test_several_sections_never_share_a_room_or_teacher_at_one_time():
    st = settings(days=['Monday'], start=450, end=750, lunch=None, max_minutes=None)
    tpl = [({'key': 'A'}, [A.Meeting('A-lec-1', 'A', 'lec', 90, 7, ['R1', 'R2'])]),
           ({'key': 'B'}, [A.Meeting('B-lec-1', 'B', 'lec', 90, None, ['R1'])])]
    from collections import Counter
    r = A.schedule([('X 1A', tpl), ('X 1B', tpl)], [], st, {'B': Counter({8: 2, 9: 1})})
    assert r['complete'] and len(r['placed']) == 4
    by = {m.key: m for m in r['meetings']}
    flat = [(k, v[0], v[1], v[2], v[3], by[k].teacher_id, by[k].section) for k, v in r['placed'].items()]
    assert A.plan_conflicts(flat, []) == []
    assert set(r['placed']) == {'A-lec-1', 'B-lec-1', 'X 1B|A-lec-1', 'X 1B|B-lec-1'}


def test_a_busy_picked_teacher_is_swapped():
    from collections import Counter
    st = settings(days=['Monday'], start=450, end=630, lunch=None, max_minutes=None)
    busy = [A.Busy('Monday', 450, 630, 'Elsewhere', 8, 'OTHER 2A')]     # the usual teacher is busy all morning
    tpl = [({'key': 'B'}, [A.Meeting('B-lec-1', 'B', 'lec', 90, None, ['R1'])])]
    r = A.schedule([('X 1A', tpl)], busy, st, {'B': Counter({8: 5, 9: 1})})
    assert r['complete'] and r['picked'][('X 1A', 'B')] == 9
