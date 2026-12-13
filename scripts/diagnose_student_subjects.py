"""Read-only diagnosis: why does Faculty -> Student Records -> Grades show
"No grade records found for this period" for a student on one database but not another?

    python scripts/diagnose_student_subjects.py --student 1173
    python scripts/diagnose_student_subjects.py --student 1173 --year 1 --semester 1

The grades screen (faculty_main.grading_view_student_grades) lists the rows of the
LEGACY `subjects` table for the student's section program + the selected year and
semester. It does not read the curriculum, the schedule, or the registration form.
This script prints each step of that lookup so the missing piece is obvious.

Every query is a SELECT; the session is rolled back at the end.
"""

import argparse
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
os.chdir(ROOT)

from dotenv import load_dotenv  # noqa: E402

load_dotenv(os.path.join(ROOT, '.env'))


def rule(title):
    print('\n' + '=' * 78)
    print(title)
    print('=' * 78)


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument('--student', type=int, default=1173, help='applicants.applicant_id (default 1173)')
    ap.add_argument('--year', type=int, default=1)
    ap.add_argument('--semester', type=int, default=1)
    args = ap.parse_args()

    from sqlalchemy import text
    from website import create_app, db
    from website.grading.classes import normalize_code

    app = create_app()
    with app.app_context():
        try:
            rule('1. Student -> section -> program (the first step of the grades screen)')
            row = db.session.execute(text("""
                SELECT a.applicant_id, a.old_student_id, a.last_name, a.first_name, a.program_choice,
                       a.section_id,
                       s.program_id AS section_program_id, s.section_name,
                       s.year_level AS section_year, s.semester AS section_semester,
                       p.program_code, p.title, p.program_name
                FROM applicants a
                LEFT JOIN sections s ON s.id = a.section_id
                LEFT JOIN programs p ON p.program_id = s.program_id
                WHERE a.applicant_id = :sid
            """), {'sid': args.student}).mappings().first()
            if row is None:
                print('applicant %d not found.' % args.student)
                return 1
            for k, v in row.items():
                print('  %-22s %r' % (k, v))

            # Same fallback as routes.grading_student_program_id()
            program_id = row['section_program_id']
            if not program_id and row['program_choice']:
                prog = db.session.execute(text("""
                    SELECT program_id FROM programs WHERE TRIM(title) = :t
                """), {'t': row['program_choice'].strip()}).scalar()
                program_id = prog
                print('  no section -> program matched by title: %r' % program_id)

            if not program_id:
                print('\n!! The screen resolves NO program for this student, so it queries')
                print('   subjects WHERE program_id IS NULL and always shows an empty table.')
                return 1
            print('\n  -> program_id used by the grades screen: %r' % program_id)

            rule('2. Does that program/term have rows in the legacy `subjects` table?')
            target = db.session.execute(text("""
                SELECT id, subject_code, subject_title, units, year_level, semester
                FROM subjects WHERE program_id = :pid
                ORDER BY year_level, semester, subject_code
            """), {'pid': program_id}).mappings().all()
            hit = [s for s in target
                   if s['year_level'] == args.year and s['semester'] == args.semester]
            print('  subjects for program %r, all terms: %d' % (program_id, len(target)))
            print('  subjects for year=%s semester=%s: %d  <-- what the page lists'
                  % (args.year, args.semester, len(hit)))
            for s in hit:
                print('    #%-6s %-12s %s' % (s['id'], s['subject_code'], s['subject_title']))

            rule('3. Subject rows in every program / term (spot a wrong or NULL year/semester)')
            counts = db.session.execute(text("""
                SELECT program_id, year_level, semester, COUNT(*) AS n
                FROM subjects GROUP BY program_id, year_level, semester
                ORDER BY program_id, year_level, semester
            """)).mappings().all()
            if not counts:
                print('  the subjects table is EMPTY on this database.')
            for c in counts:
                print('  program=%-10r year=%-4r semester=%-4r rows=%s'
                      % (c['program_id'], c['year_level'], c['semester'], c['n']))

            rule('4. Student\'s current registration form (the actual enrolled subjects)')
            form = db.session.execute(text("""
                SELECT rf.id, rf.status, rf.year_level, rf.semester, rf.program_id,
                       rf.curriculum_version_id, t.year_name, t.semester AS term_semester
                FROM registration_forms rf
                LEFT JOIN academic_terms t ON t.id = rf.academic_term_id
                WHERE rf.applicant_id = :sid
                ORDER BY rf.status = 'finalized' DESC, rf.id DESC
                LIMIT 1
            """), {'sid': args.student}).mappings().first()
            if form is None:
                print('  no registration form for this student.')
            else:
                print('  form #%s status=%s program=%r year=%s sem=%s term=%s/%s curriculum=%s'
                      % (form['id'], form['status'], form['program_id'], form['year_level'],
                         form['semester'], form['year_name'], form['term_semester'],
                         form['curriculum_version_id']))
                lines = db.session.execute(text("""
                    SELECT subject_code, description, units, year_level, semester
                    FROM registration_form_subjects WHERE registration_form_id = :fid
                    ORDER BY id
                """), {'fid': form['id']}).mappings().all()
                codes = {normalize_code(l['subject_code']) for l in lines}
                have = db.session.execute(text("""
                    SELECT subject_code FROM subjects
                """)).scalars().all()
                legacy = {normalize_code(c) for c in have}
                for l in lines:
                    mark = 'legacy subject exists' if normalize_code(l['subject_code']) in legacy else 'NO legacy subject row'
                    print('    %-12s %-50s %s unit(s)  y%s s%s  -> %s'
                          % (l['subject_code'], (l['description'] or '')[:50], l['units'],
                             l['year_level'], l['semester'], mark))
                if not codes:
                    print('    the form has no subject lines.')

            rule('5. Section curriculum (what scheduling uses; the grades screen does NOT)')
            cur = db.session.execute(text("""
                SELECT sc.curriculum_version_id, v.name, v.status
                FROM section_curricula sc
                JOIN curriculum_versions v ON v.id = sc.curriculum_version_id
                WHERE sc.section_id = :sec
            """), {'sec': row['section_id']}).mappings().first()
            if cur is None:
                print('  this section has no curriculum version linked.')
            else:
                print('  curriculum #%s %r (%s)' % (cur['curriculum_version_id'], cur['name'], cur['status']))
                cs = db.session.execute(text("""
                    SELECT subject_code, description, units, subject_id
                    FROM curriculum_subjects
                    WHERE curriculum_version_id = :vid AND year_level = :y AND semester = :s
                    ORDER BY sort_order, subject_code
                """), {'vid': cur['curriculum_version_id'], 'y': args.year, 's': args.semester}).mappings().all()
                print('  curriculum subjects for year=%s semester=%s: %d' % (args.year, args.semester, len(cs)))
                for c in cs:
                    mark = ('linked to subject #%s' % c['subject_id']) if c['subject_id'] else 'NOT linked to a legacy subject'
                    print('    %-12s %-50s -> %s' % (c['subject_code'], (c['description'] or '')[:50], mark))

            print('\nDone. Nothing was changed.')
            return 0
        finally:
            db.session.rollback()


if __name__ == '__main__':
    sys.exit(main())
