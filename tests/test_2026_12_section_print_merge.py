"""The printed section schedule: one column per day, one box per class with its own time and teacher."""
from datetime import time
from types import SimpleNamespace as NS

from website.faculty.main.routes import _print_day_rows


def meeting(day, start, end, code='CS323', user_id=1, room='Room 3'):
    return NS(day=day, time_start=time(*start), time_end=time(*end), course_code=code, user_id=user_id, room=room)


def test_each_day_lists_its_classes_in_order_and_back_to_back_meetings_are_one_box():
    rows = _print_day_rows([
        meeting('Monday', (13, 0), (14, 0), 'THESIS 1', 2), meeting('Monday', (14, 0), (16, 0), 'THESIS 1', 2),
        meeting('Monday', (8, 0), (9, 30), 'GEE103', 3),
        meeting('Tuesday', (14, 30), (17, 30), 'CS324', 4),
    ], ['Monday', 'Tuesday', 'Wednesday'])
    assert [[c and (c['s'].course_code, c['time']) for c in r] for r in rows] == [
        [('GEE103', '8:00 - 9:30 AM'), ('CS324', '2:30 - 5:30 PM'), None],
        [('THESIS 1', '1:00 - 4:00 PM'), None, None]]


def test_different_room_or_a_break_stay_separate_and_no_classes_means_no_rows():
    rows = _print_day_rows([meeting('Monday', (7, 30), (8, 30)), meeting('Monday', (8, 30), (9, 30), room='Lab 3'),
                            meeting('Monday', (10, 0), (11, 0))], ['Monday'])
    assert [r[0]['time'] for r in rows] == ['7:30 - 8:30 AM', '8:30 - 9:30 AM', '10:00 - 11:00 AM']
    assert _print_day_rows([], ['Monday']) == []
