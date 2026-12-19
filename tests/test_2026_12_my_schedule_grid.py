"""My Schedule: the screen grid shows every class, also one that starts inside another day's longer class."""
from h_helpers import faculty_login, make_load, make_user, use_term


def test_every_class_is_on_the_screen_grid(app, dbx):
    use_term(dbx, '2026-2027', '2nd Semester')
    teacher = make_user(dbx, 'faculty')
    for code, label, day, start, end in (('GR1', 'BSCS 3E', 'Monday', '08:00', '11:00'),
                                         ('GR2', 'BSCS 3B', 'Monday', '13:00', '16:00'),
                                         ('GR3', 'BSCS 3E', 'Tuesday', '14:00', '17:00'),
                                         ('GR4', 'BSCS 3A', 'Wednesday', '07:30', '08:30')):
        make_load(dbx, teacher, code, label, day=day, start=start, end=end, semester=2, published=1)
    page = faculty_login(app, teacher).get('/faculty/my-schedule').get_data(as_text=True)
    for card in ('GR1 - BSCS 3E', 'GR2 - BSCS 3B', 'GR3 - BSCS 3E', 'GR4 - BSCS 3A'):
        assert card in page, card                      # the screen card; the print table writes code and section apart
    assert 'rowspan="' in page


TIMETABLE = (('GR1', 'BSCS 3E', 'Monday', '08:00', '11:00'), ('GR2', 'BSCS 3B', 'Monday', '13:00', '16:00'),
             ('GR3', 'BSCS 3E', 'Tuesday', '14:00', '17:00'), ('GR4', 'BSCS 3A', 'Wednesday', '07:30', '08:30'))


def test_view_schedule_of_a_teacher_shows_every_class(app, dbx):
    use_term(dbx, '2026-2027', '2nd Semester')
    teacher, admin = make_user(dbx, 'faculty'), make_user(dbx, 'admin')
    for code, label, day, start, end in TIMETABLE:
        make_load(dbx, teacher, code, label, day=day, start=start, end=end, semester=2, published=1)
    page = faculty_login(app, admin).get('/faculty/schedule-grid/%d/sem/2' % teacher['id']).get_data(as_text=True)
    for code, label, *_ in TIMETABLE:
        assert '%s - %s' % (code, label) in page, code


def test_room_schedule_shows_every_class(app, dbx):
    from h_helpers import uniq
    use_term(dbx, '2026-2027', '2nd Semester')
    room = uniq('RM')
    room_id = dbx.x("INSERT INTO room (room_name) VALUES (%s)", (room,))
    teacher, admin = make_user(dbx, 'faculty'), make_user(dbx, 'admin')
    for code, label, day, start, end in TIMETABLE:
        make_load(dbx, teacher, code, label, day=day, start=start, end=end, semester=2, published=1, room=room)
    page = faculty_login(app, admin).get('/faculty/room-schedule/%d' % room_id).get_data(as_text=True)
    screen = page.split('class="hidden print-only"')[0]
    for code, *_ in TIMETABLE:
        assert code in screen, code
    assert 'rowspan="' in screen
