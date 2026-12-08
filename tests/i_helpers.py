"""Round 2026-12-I: shared arrange helpers (on top of h_helpers)."""
import re
from contextlib import contextmanager

from h_helpers import set_setting

FOLLOWS = 'i3_faculty_term_follows_enrollment'


def curriculum_subject(dbx, program, code):
    """A curriculum line for `code`, so a registration form can hold it."""
    cv = dbx.one("SELECT id FROM curriculum_versions WHERE program_id=%s ORDER BY id LIMIT 1", (program['id'],))
    cv = cv['id'] if cv else dbx.x("INSERT INTO curriculum_versions (program_id, name, effective_academic_year, status) "
                                   "VALUES (%s,'I test','2026-2027','active')", (program['id'],))
    row = dbx.one("SELECT id FROM curriculum_subjects WHERE curriculum_version_id=%s AND code_key=%s", (cv, code))
    return cv, row['id'] if row else dbx.x("INSERT INTO curriculum_subjects (curriculum_version_id, subject_code, code_key, description, "
                                           "units, year_level, semester) VALUES (%s,%s,%s,%s,3,1,1)", (cv, code, code, code))


def finalized_form(dbx, student, term, program, home, lines, kind='Regular', status='finalized'):
    """A registration form of the term. lines: [(subject code, section id)]."""
    fid = None
    for code, section in lines:
        cv, cs = curriculum_subject(dbx, program, code)
        if fid is None:
            fid = dbx.x("INSERT INTO registration_forms (student_user_id, applicant_id, academic_term_id, curriculum_version_id, program_id, "
                        "year_level, semester, classification, status, section_id, max_units) VALUES (%s,%s,%s,%s,%s,1,1,%s,%s,%s,26)",
                        (student['student_user_id'], student['applicant_id'], term['id'], cv, program['id'], kind, status, home))
        dbx.x("INSERT INTO registration_form_subjects (registration_form_id, curriculum_subject_id, subject_code, code_key, description, "
              "units, year_level, semester, section_id) VALUES (%s,%s,%s,%s,%s,3,1,1,%s)", (fid, cs, code, code, code, section))
    return fid


@contextmanager
def flag(dbx, key, value):
    old = dbx.one("SELECT setting_value v FROM system_settings WHERE setting_key=%s", (key,))
    set_setting(dbx, key, value)
    try:
        yield
    finally:
        if old is None:
            dbx.x("DELETE FROM system_settings WHERE setting_key=%s", (key,))
        else:
            set_setting(dbx, key, old['v'])


@contextmanager
def count_queries():
    """with count_queries() as n: ...; n[0] = statements sent through SQLAlchemy."""
    from sqlalchemy import event
    from sqlalchemy.engine import Engine
    n = [0]

    def hit(*a):
        n[0] += 1
    event.listen(Engine, 'before_cursor_execute', hit)
    try:
        yield n
    finally:
        event.remove(Engine, 'before_cursor_execute', hit)


def cells_in_order(html, names):
    """The order in which these texts first appear in a page."""
    text = re.sub(r'<script.*?</script>|<style.*?</style>', '', html, flags=re.S)
    return sorted((n for n in names if n in text), key=text.index)
