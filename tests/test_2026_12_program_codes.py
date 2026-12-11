"""Programs saved by the enrollment program form had no program_code, so the faculty system (which finds programs,
sections and a dean's programs by code) skipped them. Migration 0043 fills the empty ones."""
from h_helpers import faculty_login, make_user, uniq
from website.schema_migrations import MIGRATIONS


def test_programs_without_a_code_get_one_and_show_in_the_faculty_system(app, dbx):
    pid = uniq('nc').lower()
    dbx.x("INSERT INTO programs (program_id, title, program_code, program_name, total_units) VALUES (%s,'No Code Program',NULL,NULL,0)",
          (pid,))
    kept = uniq('KC').lower()
    dbx.x("INSERT INTO programs (program_id, title, program_code, program_name, total_units) VALUES (%s,'Kept',%s,'Kept name',0)",
          (kept, 'KEEP' + kept[-3:].upper()))
    try:
        admin = faculty_login(app, make_user(dbx, 'admin'))
        assert pid.upper() not in admin.get('/faculty/manage-programs').get_data(as_text=True)

        migration = next(m for m in MIGRATIONS if m['id'] == '0043_program_codes')
        for sql in migration['build'](None):
            dbx.x(sql)

        assert dbx.one("SELECT program_code c, program_name n FROM programs WHERE program_id=%s", (pid,)) == {
            'c': pid.upper(), 'n': 'No Code Program'}
        assert dbx.one("SELECT program_code c, program_name n FROM programs WHERE program_id=%s", (kept,)) == {
            'c': 'KEEP' + kept[-3:].upper(), 'n': 'Kept name'}                       # a code that exists is kept
        assert pid.upper() in admin.get('/faculty/manage-programs').get_data(as_text=True)
    finally:
        dbx.x("DELETE FROM programs WHERE program_id IN (%s,%s)", (pid, kept))
