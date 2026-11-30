"""Duplicate subject report and SAFE linking (2026-11 audit round 2, 2.6).

    python scripts/subject_duplicates.py              # preview only (default)
    python scripts/subject_duplicates.py --link --backup-done

Preview lists:
  A. legacy `subjects` rows of one program whose codes are the same once spaces and
     letter case are ignored (e.g. "PATHFit 1" / "PATHFIT1");
  B. curriculum subjects not linked to a `subjects` row although exactly one row of the
     program has the same code;
  C. students with two grade rows of the same official subject in the same term
     (shown once on screen; never deleted here - review with the faculty).

--link only fills curriculum_subjects.subject_id for case B (exactly one candidate, never
an overwrite), in one transaction, and writes each change to curriculum_audit_log. No
grade, subject or curriculum row is deleted or merged.
"""

import json
import os
import sys
from collections import defaultdict

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from dotenv import load_dotenv  # noqa: E402

load_dotenv()


def norm(code):
    return ''.join((code or '').split()).upper()


def main(argv):
    import mysql.connector
    link = '--link' in argv
    if link and '--backup-done' not in argv:
        print('Take a database backup first, then re-run with --link --backup-done.')
        return 2
    conn = mysql.connector.connect(host=os.getenv('DB_HOST', 'localhost'), port=int(os.getenv('DB_PORT', '3306')),
                                   user=os.getenv('DB_USER'), password=os.getenv('DB_PASSWORD'),
                                   database=os.getenv('DB_NAME'))
    cur = conn.cursor(dictionary=True)
    cur.execute("SELECT id, program_id, subject_code, subject_title FROM subjects ORDER BY program_id, id")
    subjects = cur.fetchall()
    groups = defaultdict(list)
    for s in subjects:
        groups[(s['program_id'], norm(s['subject_code']))].append(s)
    dup = {k: v for k, v in groups.items() if len(v) > 1}
    print('A. Same subject code spelled differently (program, code): %d' % len(dup))
    for (prog, key), rows in sorted(dup.items()):
        print('   %-12s %-12s %s' % (prog, key, ' | '.join('#%d %s' % (r['id'], r['subject_code']) for r in rows)))

    cur.execute("""SELECT cs.id, cs.code_key, cs.subject_code, v.program_id FROM curriculum_subjects cs
                   JOIN curriculum_versions v ON v.id = cs.curriculum_version_id WHERE cs.subject_id IS NULL""")
    unlinked = cur.fetchall()
    to_link = []
    for r in unlinked:
        cands = groups.get((r['program_id'], r['code_key']), [])
        if len(cands) == 1:
            to_link.append((r, cands[0]))
    print('B. Curriculum subjects that can be linked safely: %d (of %d unlinked)' % (len(to_link), len(unlinked)))
    for r, c in to_link[:200]:
        print('   curriculum subject #%d %s -> subjects #%d %s' % (r['id'], r['subject_code'], c['id'], c['subject_code']))

    cur.execute("""SELECT sg.student_user_id, sg.academic_year, sg.semester, s.program_id, s.subject_code, sg.id
                   FROM student_grades sg JOIN subjects s ON s.id = sg.subject_id""")
    seen = defaultdict(list)
    for g in cur.fetchall():
        seen[(g['student_user_id'], (g['academic_year'] or '').strip(), (g['semester'] or '').strip(),
              norm(g['subject_code']))].append(g['id'])
    dgr = {k: v for k, v in seen.items() if len(v) > 1}
    print('C. Students with the same subject graded twice in one term: %d' % len(dgr))
    for k, ids in list(dgr.items())[:200]:
        print('   student %s %s %s %s: grade rows %s' % (k[0], k[1], k[2], k[3], ids))

    if link and to_link:
        try:
            for r, c in to_link:
                cur.execute("UPDATE curriculum_subjects SET subject_id = %s WHERE id = %s AND subject_id IS NULL",
                            (c['id'], r['id']))
                cur.execute("INSERT INTO curriculum_audit_log (entity, entity_id, action, details, performed_by, performed_role, "
                            "performed_at) VALUES ('curriculum_subject', %s, 'link_subject', %s, 'scripts/subject_duplicates.py', "
                            "'system', NOW())",
                            (r['id'], json.dumps({'subject_id': c['id'], 'code': c['subject_code']})))
            conn.commit()
            print('Linked %d curriculum subject(s).' % len(to_link))
        except Exception as e:
            conn.rollback()
            print('Nothing linked: %s' % e)
            return 1
    conn.close()
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
