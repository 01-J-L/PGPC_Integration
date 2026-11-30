# PGPC — Round 4 (2026-11-30): first live test run, authorization sweep, security hardening

## 1. What was actually run (not just read)
- A local MySQL 8.0.41 was available, so the **MySQL integration suite ran for the first time**. Rounds 1–3 had only written it. Every run used the throwaway database `pgpc_test`, which is dropped and rebuilt each time. The real database named in `.env` was **not touched**.
- **Baseline before any change:** 235 passed and **8 failed**.
- **After round 4:**

  | Suite | Result |
  |---|---|
  | `tests/` | **270 passed**, 6 skipped (Playwright is not installed; the separate sweep), 1 xfailed |
  | `tests/test_audit_r4_authz_sweep.py`, run on its own (`set PGPC_AUTHZ_SWEEP=1`) | **5 passed** |
  | `tests_unit/` | **131 passed** |

- **Proof that the new security tests catch the bugs:** against the pre-fix code, 22 of the 26 tests fail; with the fixes, all 26 pass.
- **Tools:**
  - bandit: 69 findings. All 53 SQL-construction (B608) sites were reviewed. Column names come from hard-coded allow-lists and every value is parameterized, so no injectable query was found.
  - pip-audit: 11 known CVEs before the upgrades, **0 after**.
  - Git-history secret scan.

## 2. The 8 failures in the never-run suite
| Test | Cause | Action |
|---|---|---|
| 2 CSRF tests | The `.env` setting `FLASK_PREFERRED_URL_SCHEME=https` leaked into the test client and turned on the strict HTTPS Referer check. This is not an app bug. | conftest forces http. A new test covers https with a same-origin Referer. |
| 2 grade-visibility tests | Grades are shown, but under the official curriculum code (`RF26 A 101`, a round-2 change). The tests looked for the legacy `RF26A101`. | `shows_subject()` helper. |
| Registration form print test | The round-3 official layout has no schedule column. | The schedule is now asserted on the registrar's form page, and TOTAL against the new markup. |
| `test_2_2` | `'-300'` matched the CSS class `gray-300`. | Money-format regex. |
| Message edit 404 vs 403 | **Real bug R4-02.** The test session held a student identity and a staff identity at the same time. | Fixed (see below). |
| `full.sql` drift | The fresh-install script lacked `section_curricula` and `teaching_load_terms`. | Both added (plus `auth_throttle`). The test now follows the documented procedure: `full.sql`, then migrate. |

## 3. Findings (confirmed = reproduced by a test that failed before the fix)
| ID | Severity | Finding | Fix | Retest |
|---|---|---|---|---|
| R4-01 | **High** | Faculty self-registration is public. An account that verified its own e-mail (`pending`, "awaiting dean approval") **could sign in** to the faculty/grading portal: login only refused `unverified`, and `is_approved` always returned True. | Login refuses `unverified`/`pending`. `user_loader` signs such accounts out on their next request. | ✅ confirmed + fixed |
| R4-02 | **High** | No login cleared the session. On a shared PC, a student signing in after a registrar kept `user_role=registrar`. | `security.start_authenticated_session()` on every login: student, staff, superadmin, faculty and both bootstrap paths. | ✅ |
| R4-03 | Medium | Unlimited password guesses on all 4 login pages. | Database-backed lockout: 5 failures per account, then 15 min. A per-IP limit applies only when the IP is real (`TRUST_PROXY_HOPS`), so students behind nginx are not locked out together. Returns 429. Keys are hashes. | ✅ |
| R4-04 | Medium | 6-digit OTP with unlimited guesses (student and faculty). The faculty OTP used `random.randint`. | Five wrong codes void the code. `secrets` generator, constant-time compare, resend cap of 5 per hour. | ✅ |
| R4-05 | Low | forgot-password ("Email … not registered"), resend-OTP and the faculty resend revealed which addresses exist. When mail failed, the **reset link (a live token) was printed to the log**. | Generic answers, 5 reset mails per hour per address, link no longer logged. Login checks the password before the "not verified" message. | ✅ |
| R4-06 | Low | Flashed messages (containing the typed e-mail and exception text) rendered with `\|safe` on the reset pages. Grading dashboards put JSON in `<script>` via `\|safe`, so `</script>` could break out. | `\|safe` removed; `<` escaped as `<`. The fallback status e-mails now escape the applicant name. | ✅ |
| R4-07 | Low | Faculty reset links stayed reusable for their full 30 minutes. | Token bound to a password-hash fingerprint, so a link works once. | ✅ |
| R4-08 | Medium | No security headers. | nosniff, SAMEORIGIN, Referrer-Policy `strict-origin-when-cross-origin`, Permissions-Policy, a conservative CSP (`frame-ancestors`, `object-src`, `base-uri`, `form-action`), and HSTS when cookies are Secure. Session cookie age is capped at 12 h; the remember-me cookie is hardened. A stricter `no-referrer` policy was **not** used, because it would break CSRF checks over HTTPS. | ✅ |
| R4-09 | Medium | Vulnerable dependencies: Flask 3.1.2, Werkzeug 3.1.3, python-dotenv 1.2.1. | Upgraded to 3.1.3, 3.1.9 and 1.2.2; gunicorn pinned to 23.0.0. Full regression passed. | ✅ pip-audit clean |
| R4-10 | Medium | `wsgi.py` started the Werkzeug debugger (remote code execution) on 0.0.0.0. | Debugger only with `FLASK_DEBUG`, binds to 127.0.0.1. `APP_ENV=production` plus debug refuses to start. | ✅ code review |
| R4-11 | **High (exposure)** | The **repository is PUBLIC**. Commit `e2d810e` had a hard-coded default for `ADMIN_INITIAL_PASSWORD` in `auth.py`, and `full.sql` repeated it in a comment. Any admin bootstrapped without setting the variable got a publicly known password. | Removed from the current tree. **Still in Git history.** | ⚠️ action required (§5) |
| R4-12 | Low | Login and other error pages flashed raw exception text. | Generic messages on all auth paths. Other admin pages still do this (not changed in this round). | partial |
| — | Info | Student-number generation under 12 concurrent transactions produced **unique, gap-free numbers**, and `applicants.control_number` has a UNIQUE index. | New race test. | ✅ pass |
| — | Info | A 14-case IDOR probe (student A against student B's photo, documents, forms, messages, enrollment, voucher) was **refused in every case**. | — | ✅ pass |
| — | Policy | The **secretary** role can edit programs (title, units) and print section masterlists. This is granted on purpose in about 20 guards, but the login comment says "no access to student data". Students are linked to their program **by title**, so renaming a program detaches them. | Not changed. Needs a decision. | open |

## 4. Changed files
- **New:**
  - `website/security.py`
  - `.env.example` (sanitized)
  - `tests/test_audit_r4_security.py` (26 tests)
  - `tests/test_audit_r4_authz_sweep.py` (every route as anonymous, student and OSA)
  - `tests/test_audit_r4_student_id_race.py`
- **Changed:**
  - `website/__init__.py`, `auth.py`, `models.py` (new `AuthThrottle` model, created automatically by `create_all`; faculty OTP and token changes), `faculty/auth/routes.py`
  - 4 templates
  - `wsgi.py`, `requirements.txt`, `full.sql`, the fixture SQL
  - 6 existing tests (only stale assertions were changed)
- **Database:** one new table, `auth_throttle`, created automatically at start-up. No data changed. No migration needed.

## 5. Required before or at deploy
1. **Rotate the `admin` and superadmin passwords** if the password could ever have been the old default (R4-11). Remove `ADMIN_INITIAL_PASSWORD` from the production `.env`. Rewriting the public Git history is optional and needs your authorization.
2. **Faculty that will be locked out:** pending accounts could sign in until now, so some real teachers may never have been approved. Before deploying, run `SELECT id, full_name, email FROM users WHERE COALESCE(`system`,'faculty')='faculty' AND status='pending';` and have the dean approve the real teachers.
3. **Add to `.env`:** `SESSION_COOKIE_SECURE=True`, `TRUST_PROXY_HOPS=1` (behind nginx), `APP_ENV=production`, and a `FLASK_SECRET_KEY` of at least 32 characters.
4. On the server: `pip install -r requirements.txt`, then restart gunicorn.

## 6. Not done / BLOCKED (honest status)
- **Not tested:**
  - A live browser session. Playwright is not installed, and the in-app browser was not used in this round.
  - Mobile layouts.
  - The data-integrity audit of the real database. I did not read it without your permission.
- **BLOCKED:**
  - HTTPS, nginx and HSTS on the real server.
  - Provider spending caps (Gmail SMTP is the only metered service seen).
  - OWASP ZAP.
  - Least-privilege DB account: `.env` uses a root-like account. A dedicated MySQL user is recommended.
- **Still open:**
  - Logout still accepts GET (low risk; kept for old links).
  - Flask cookie sessions cannot be revoked on the server after logout (they are capped at 12 h).
  - Raw exception text is still flashed on non-auth admin pages.
  - The secretary-role policy (§3).
  - 5 status-email templates are missing; the escaped fallback text is sent instead.
  - The academic year/semester transition scenarios A–G and the accounting flows rely on the existing suite (now passing). No new transition tests were written in this round.

## 7. Counts
- **Routes:** 345 routes swept (≈199 GET and ≈150 POST URLs) for each caller type.
- **Tests:** 401 automated tests passed and 0 failed (270 + 5 + 131 − 5 skipped duplicates).
- **Vulnerabilities:** 12 found (R4-01 to R4-12). 10 fixed and retested, 1 partial (R4-12), 1 requiring your action (R4-11).
- **Functional bugs:** 3 found (`full.sql` drift, unescaped fallback e-mail, missing templates). 2 fixed; the templates are still missing.
