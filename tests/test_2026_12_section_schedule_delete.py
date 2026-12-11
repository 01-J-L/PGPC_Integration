"""Deleting a class from a section grid works even when some program has no program code (older data)."""
from h_helpers import faculty_login, make_program, make_user, uniq, use_term


def test_delete_with_a_program_without_code(app, dbx):
    use_term(dbx, '2026-2027', '2nd Semester')
    program = make_program(dbx)
    pid = uniq('nocode')
    dbx.x("INSERT INTO programs (program_id, title, program_code, program_name, total_units, max_units) VALUES (%s,'No code',NULL,NULL,0,NULL)",
          (pid,))
    teacher = make_user(dbx, 'faculty', program_id=program['id'])
    lid = dbx.x("INSERT INTO teaching_loads (user_id, course_code, course_description, section, day, time_start, time_end, room, "
                "school_year, is_published) VALUES (%s,'XX 101','x',%s,'Monday','07:30','09:00','Room 1','2026-2027',0)",
                (teacher['id'], '%s 1A' % program['code']))
    dbx.x("INSERT INTO teaching_load_terms (teaching_load_id, semester) VALUES (%s, 2)", (lid,))
    c = faculty_login(app, make_user(dbx, 'admin'))
    try:
        r = c.post('/faculty/section-schedule/delete/%d' % lid)
        assert r.status_code == 302
        assert r.headers['Location'].endswith('/faculty/section-grid/prog%s/sec1A/sem2' % program['id'])
        assert dbx.one("SELECT COUNT(*) n FROM teaching_loads WHERE id=%s", (lid,))['n'] == 0
    finally:
        dbx.x("DELETE FROM programs WHERE program_id=%s", (pid,))
