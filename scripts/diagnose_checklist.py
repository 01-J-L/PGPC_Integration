"""Read-only diagnosis: why does an office (default: Accounting) see no students on
Checklist Approvals (/admin/enrollment-checkin/approvals)?

    python scripts/diagnose_checklist.py                 # role 'accounting', 3 samples
    python scripts/diagnose_checklist.py --role cashier --samples 5

Every query is a SELECT; the session is rolled back at the end. Run it against
production (or a copy) and attach the output to the bug report.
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
    ap.add_argument('--role', default='accounting')
    ap.add_argument('--samples', type=int, default=3)
    args = ap.parse_args()

    from sqlalchemy import text
    from website import create_app, db
    from website.models import Applicant
    from website.checkin import service
    from website.finance import service as finance

    app = create_app()
    with app.app_context():
        try:
            role = args.role
            print('=' * 78)
            print('Checklist visibility diagnosis for role %r' % role)
            print('=' * 78)

            pol = finance.get_policy()
            print('\nEnrollment payment policy: %s (%s)' % (pol['mode'], pol['label']))

            term = service.active_term()
            print('Active term: %s' % ('%s %s (id %s)' % (term.year_name, term.semester, term.id) if term else 'NONE'))

            print('\nChecklist lines (all, including archived):')
            print('  %-14s %-38s %-8s %-24s %-9s %-6s %-4s %s' % (
                'code', 'label', 'kind', 'approver_roles (raw)', 'applies', 'active', 'req', 'order'))
            for r in service.requirements(include_inactive=True):
                print('  %-14s %-38s %-8s %-24r %-9s %-6s %-4s %s' % (
                    r.code, (r.label or '')[:38], r.kind, r.approver_roles, r.applies_to, int(bool(r.is_active)),
                    int(bool(r.is_required)), r.sort_order))
                note = service.line_notice(r, pol['mode'], role)
                if note:
                    print('      -> %s' % note)

            print('\nApplicants per status:')
            for st, n, no_acct in db.session.execute(text(
                    "SELECT application_status, COUNT(*), SUM(student_user_id IS NULL) FROM applicants "
                    "GROUP BY application_status ORDER BY COUNT(*) DESC")).fetchall():
                print('  %-28s %5d   (without a student account: %d)' % (st, n, int(no_acct or 0)))

            print('\nStaff accounts: users.role as stored -> session[\'user_role\'] after login:')
            for uid, uname, raw in db.session.execute(text(
                    "SELECT id, username, role FROM users WHERE COALESCE(`system`, 'admission') = 'admission' "
                    "ORDER BY role, id")).fetchall():
                flag = '' if raw == service.norm_role(raw) else '   <-- not lower-case/trimmed: locked out before the 2026-12 fix'
                print('  #%-4s %-24s %r -> %r%s' % (uid, uname, raw, service.norm_role(raw), flag))

            if term:
                apps = Applicant.query.filter(Applicant.application_status == 'Enrolling',
                                              Applicant.student_user_id.isnot(None)).limit(args.samples).all()
                print('\nSample Enrolling students (%d):' % len(apps))
                for a in apps:
                    cl = service.checklist(a, term.id, role)
                    print('  #%s %s, %s  kind=%s  status=%s' % (a.applicant_id, a.last_name, a.first_name, cl['kind'],
                                                             a.application_status))
                    for i in cl['items']:
                        print('      %-14s met=%-5s approvable=%-5s mine=%-5s can_act=%-5s %s' % (
                            i['req'].code, i['met'], i['approvable'], i['mine'], i['can_act'], i['detail'] or ''))
                print('\nRows on the approvals page for %r: %d (default filter: pending)' % (
                    role, len(service.approvals_for(role, term, filters={'approval_status': 'pending'}))))
                print('Rows with "Include not-yet-submitted": %d' % len(service.approvals_for(
                    role, term, filters={'approval_status': 'pending'}, include_eligible=True)))
            print('\nWhy the page could be empty:')
            for msg in service.approvals_empty_reasons(role, term) or ['(nothing found: lines and students are in place)']:
                print('  - %s' % msg)
        finally:
            db.session.rollback()


if __name__ == '__main__':
    main()
