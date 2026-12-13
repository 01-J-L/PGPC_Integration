"""Create the legacy `subjects` rows a program curriculum needs.

    python scripts/sync_subjects_from_curriculum.py                       # preview, all programs
    python scripts/sync_subjects_from_curriculum.py --program bpa         # preview, one program
    python scripts/sync_subjects_from_curriculum.py --program bpa --apply # write

Grading (grade sheets, student grade screens) uses the legacy `subjects` table,
while Scheduling and Registration use `curriculum_subjects`. A program that was
set up only as a curriculum has no legacy rows, so its students see an empty
grade table. This script copies every curriculum subject into `subjects` when
the normalized code has no row yet, and fills `curriculum_subjects.subject_id`.

`subjects.subject_code` is UNIQUE globally, so a code another program already
owns (GE 109, PATHFIT 4, ...) is NOT duplicated; it is linked instead. The grade
screen resolves shared codes through the section curriculum, so both programs
see the same subject row.

Nothing is written unless --apply is given. Exit code 0 always.
"""
import argparse
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
os.chdir(ROOT)

from dotenv import load_dotenv  # noqa: E402

load_dotenv(os.path.join(ROOT, '.env'))


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument('--program', help='program_id (default: every program)')
    ap.add_argument('--apply', action='store_true', help='write the changes (default: preview only)')
    args = ap.parse_args()

    from website import create_app, db
    from website.curriculum.service import normalize_code
    from website.models import CurriculumSubject, CurriculumVersion, Program, Subject

    app = create_app()
    with app.app_context():
        try:
            versions = CurriculumVersion.query.filter(
                CurriculumVersion.status.in_(('active', 'archived')))
            if args.program:
                versions = versions.filter(CurriculumVersion.program_id == args.program)
            versions = versions.order_by(CurriculumVersion.program_id, CurriculumVersion.id).all()
            if not versions:
                print('no curriculum version found for %r.' % (args.program or 'any program'))
                return 0

            # normalized code -> Subject, like website.grading.classes.subject_ids
            existing = {}
            for subject in Subject.query.order_by(Subject.id):
                existing.setdefault(normalize_code(subject.subject_code), subject)
            programs = {p.id: p for p in Program.query.all()}

            totals = {}
            created = linked = shared = 0
            for version in versions:
                rows = CurriculumSubject.query.filter_by(curriculum_version_id=version.id)\
                    .order_by(CurriculumSubject.year_level, CurriculumSubject.semester,
                              CurriculumSubject.subject_code).all()
                label = version.program_id
                totals.setdefault(label, {'subjects': 0, 'new': 0, 'linked': 0, 'shared': 0})
                if label not in programs:
                    print('!! %s: curriculum %r points to a missing program' % (label, version.name))
                print('\n%s / %s (%s): %d curriculum subjects'
                      % (label, version.name, version.status, len(rows)))
                for row in rows:
                    totals[label]['subjects'] += 1
                    subject = existing.get(row.code_key)
                    if subject is not None:
                        if row.subject_id != subject.id:
                            totals[label]['linked'] += 1
                            linked += 1
                            print('  link  %-12s -> #%-5s %-10s %s'
                                  % (row.subject_code, subject.id, subject.program_id,
                                     'shared code' if subject.program_id != label else ''))
                            row.subject_id = subject.id
                        if subject.program_id != label:
                            totals[label]['shared'] += 1
                            shared += 1
                        continue
                    totals[label]['new'] += 1
                    created += 1
                    print('  add   %-12s %-55s y%s s%s %s unit(s)'
                          % (row.subject_code, (row.description or '')[:55],
                             row.year_level, row.semester, row.units))
                    subject = Subject(
                        subject_code=row.subject_code, subject_title=row.description,
                        program_id=label, units=row.units,
                        year_level=row.year_level, semester=row.semester)
                    db.session.add(subject)
                    db.session.flush()
                    existing[row.code_key] = subject
                    row.subject_id = subject.id

            print('\n' + '=' * 78)
            for label, t in sorted(totals.items()):
                print('%-8s %3d curriculum subjects: %3d new, %3d links filled, %3d shared codes'
                      % (label, t['subjects'], t['new'], t['linked'], t['shared']))
            print('%d new legacy subjects, %d links filled, %d shared codes used.'
                  % (created, linked, shared))
            if args.apply:
                db.session.commit()
                print('Saved.')
            else:
                db.session.rollback()
                print('Preview only. Run again with --apply to save.')
            return 0
        finally:
            db.session.rollback()


if __name__ == '__main__':
    sys.exit(main())
