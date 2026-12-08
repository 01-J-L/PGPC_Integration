"""Every automated suite with one command and one summary table (2026-12-I).

    export DB_NAME=pgpc_test            (the name must end in _test: the suites drop and rebuild it)
    python scripts/run_all_tests.py     [extra pytest arguments]

The database settings come from the environment or .env. No e-mail is sent. Exit code 0 = everything passed.
"""
import os
import re
import subprocess
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SUITES = (('unit (tests_unit)', ['tests_unit', '--continue-on-collection-errors'], {}),
          ('integration and browser (tests)', ['tests'], {}),
          ('authorization sweep (every route)', ['tests/test_audit_r4_authz_sweep.py'], {'PGPC_AUTHZ_SWEEP': '1'}))


def main():
    if not os.environ.get('DB_NAME', '').endswith('_test'):
        print("Set DB_NAME to a throwaway database whose name ends in _test.")
        return 2
    rows, failed, worst = [], [], 0
    for name, args, env in SUITES:
        print('== ' + name, flush=True)
        t = time.time()
        p = subprocess.run([sys.executable, '-m', 'pytest', '-q', '-p', 'no:cacheprovider', *args, *sys.argv[1:]], cwd=ROOT,
                           env=dict(os.environ, **env), capture_output=True, text=True)
        last = next((l for l in reversed(p.stdout.splitlines()) if re.search(r'\d+ (passed|failed|error)', l)), '')
        n = {k: int(v) for v, k in re.findall(r'(\d+) (passed|failed|skipped|xfailed|error)', last)}
        rows.append((name, n.get('passed', 0), n.get('failed', 0) + n.get('error', 0), n.get('skipped', 0) + n.get('xfailed', 0), time.time() - t))
        failed += [l for l in p.stdout.splitlines() if l.startswith(('FAILED ', 'ERROR '))]
        worst = max(worst, p.returncode)
        if not last:
            print(p.stdout[-3000:], p.stderr[-3000:])
    print('\n%-36s %7s %7s %8s %9s' % ('suite', 'passed', 'failed', 'skipped', 'seconds'))
    for r in rows:
        print('%-36s %7d %7d %8d %9.0f' % r)
    print('\n' + ('\n'.join(f[:200] for f in failed) if failed else 'No failure.'))
    return 1 if worst else 0


if __name__ == '__main__':
    sys.exit(main())
