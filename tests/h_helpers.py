"""Round 2026-12-H: shared arrange helpers. Faculty accounts sign in through the REAL login page."""
import itertools

from werkzeug.security import generate_password_hash

PASSWORD = 'Teacher123!'
_hash = generate_password_hash(PASSWORD)
_n = itertools.count(1)


def uniq(prefix):
    return '%s%d' % (prefix, next(_n))


def make_user(dbx, role, department=None, program_id=None, system='faculty', username=None, status='active', name=None):
    u = username or uniq('h_%s_' % role)
    uid = dbx.x("INSERT INTO users (username, email, password_hash, role, status, full_name, department, program_id, `system`, "
                "can_edit, expertise_type) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,1,%s)",
                (u, u + '@example.com', _hash, role, status, name or u.title(), department, program_id, system,
                 'PROFED' if program_id else 'GENED'))
    return {'id': uid, 'username': u, 'email': u + '@example.com', 'role': role}


def faculty_login(app, user, password=PASSWORD):
    c = app.test_client()
    # teachers sign in at /teachers-load/login; administrator, superadmin, dean and program chair at /teachers-load/admin
    page = '/teachers-load/admin' if user.get('role') in ('admin', 'superadmin', 'dean', 'program_chair') else '/teachers-load/login'
    r = c.post(page, data={'email': user['username'], 'password': password})
    assert r.status_code == 302, r.get_data(as_text=True)[:400]
    c.login_location = r.headers['Location']
    return c


def flashes(client):
    with client.session_transaction() as s:
        return ' | '.join(m for _, m in s.pop('_flashes', []))


def make_program(dbx, code=None):
    """A program with a real code (BSCS / BPA ... may already exist: reused)."""
    code = code or uniq('HP')
    row = dbx.one("SELECT program_id, title FROM programs WHERE program_code = %s", (code,))
    if row:
        return {'id': row['program_id'], 'title': row['title'], 'code': code}
    pid = 'h' + code.lower()
    dbx.x("INSERT INTO programs (program_id, title, program_code, program_name, total_units, max_units) VALUES (%s,%s,%s,%s,0,NULL)",
          (pid, 'H Program ' + code, code, 'H Program ' + code))
    return {'id': pid, 'title': 'H Program ' + code, 'code': code}


def make_section(dbx, program, name='1A', year='1st Year', cap=40, semester=1, sy='2026-2027'):
    return dbx.x("INSERT INTO sections (program_id, year_level, section_name, section_letter, max_students, is_active, semester, "
                 "school_year) VALUES (%s,%s,%s,%s,%s,1,%s,%s)", (program['id'], year, name, name[-1], cap, semester, sy))


def make_subject(dbx, program, code, title='Subject', units=3, year=1, semester=1):
    row = dbx.one("SELECT id FROM subjects WHERE subject_code = %s", (code,))
    return row['id'] if row else dbx.x(
        "INSERT INTO subjects (subject_code, subject_title, program_id, units, semester, year_level) VALUES (%s,%s,%s,%s,%s,%s)",
        (code, title, program['id'], units, semester, year))


def make_load(dbx, user, code, label, day='Monday', start='08:00', end='11:00', sy='2026-2027', semester=1, room='R1',
              published=1, term_row=True):
    lid = dbx.x("INSERT INTO teaching_loads (user_id, course_code, course_description, section, day, time_start, time_end, room, "
                "school_year, is_published) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
                (user['id'], code, code, label, day, start, end, room, sy, published))
    if term_row:
        dbx.x("INSERT INTO teaching_load_terms (teaching_load_id, semester) VALUES (%s,%s)", (lid, semester))
    return lid


def set_setting(dbx, key, value):
    dbx.x("INSERT INTO system_settings (setting_key, setting_value) VALUES (%s,%s) ON DUPLICATE KEY UPDATE setting_value = VALUES(setting_value)",
          (key, str(value)))


def use_term(dbx, year='2026-2027', semester='1st Semester'):
    """Make a term the active one on both sides (as the term service does). Returns its row."""
    row = dbx.one("SELECT * FROM academic_terms WHERE year_name=%s AND semester=%s", (year, semester))
    if not row:
        dbx.x("INSERT INTO academic_terms (year_name, semester, is_active, max_units) VALUES (%s,%s,0,26)", (year, semester))
        row = dbx.one("SELECT * FROM academic_terms WHERE year_name=%s AND semester=%s", (year, semester))
    dbx.x("UPDATE academic_terms SET is_active = (id = %s)", (row['id'],))
    set_setting(dbx, 'school_year', year)
    set_setting(dbx, 'current_semester', semester[0])
    for k in ('school_year_end', 'semester_end_date'):
        dbx.x("DELETE FROM system_settings WHERE setting_key = %s", (k,))
    return dbx.one("SELECT * FROM academic_terms WHERE id=%s", (row['id'],))


def footprint(dbx, s):
    """Every row an undo / a student edit must not change: status, section, money, O.R. list, numbers, forms, check-in."""
    a, u = s['applicant_id'], s['student_user_id']
    return {
        'applicant': dbx.one("SELECT application_status, decision_date, section_id, is_section_permanent, old_student_id, control_number, "
                             "original_enrollment_status, original_academic_term, program_choice, enrollment_year_level, "
                             "enrollment_semester, academic_year FROM applicants WHERE applicant_id=%s", (a,)),
        'payments': dbx.q("SELECT * FROM payments WHERE student_id=%s ORDER BY id", (a,)),
        'charges': dbx.q("SELECT * FROM assessments WHERE student_id=%s ORDER BY id", (a,)),
        'assessment': dbx.q("SELECT * FROM enrollment_assessments WHERE student_user_id=%s ORDER BY id", (u,)),
        'forms': dbx.q("SELECT * FROM registration_forms WHERE student_user_id=%s ORDER BY id", (u,)),
        'lines': dbx.q("SELECT l.* FROM registration_form_subjects l JOIN registration_forms f ON f.id=l.registration_form_id "
                       "WHERE f.student_user_id=%s ORDER BY l.id", (u,)),
        'checkins': dbx.q("SELECT * FROM enrollment_checkins WHERE student_user_id=%s ORDER BY id", (u,)),
        'numbers': dbx.q("SELECT * FROM control_numbers WHERE student_user_id=%s ORDER BY id", (u,)),
        'clearance': dbx.q("SELECT * FROM enrollment_checklist_items WHERE student_user_id=%s ORDER BY id", (u,)),
        'records': dbx.q("SELECT academic_term_id, year_level, enrollment_semester, enrollment_status, is_approved_by_accounting "
                         "FROM student_enrollment_records WHERE student_user_id=%s ORDER BY id", (u,)),
    }


def said(client, response):
    """What the server told the user: the waiting flash messages plus the ones already shown on a page that was rendered
    directly (some staff forms show the form again instead of redirecting). Only the message boxes, not the whole page."""
    import re
    with client.session_transaction() as s:
        waiting = [m for _, m in s.get('_flashes', [])]
    shown = re.findall(r'class="flash-message[^"]*"[^>]*>\s*<span>(.*?)</span>', response.get_data(as_text=True), re.S)
    return ' | '.join(waiting + shown)
