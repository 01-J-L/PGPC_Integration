# Report: round 2026-12-I

Branch `round-2026-12-I`. Nothing was run against production. Everything below was tested on throwaway MySQL 8.0.46 databases, and on a copy of the backup in the project (`scripts/backups/...194347.sql`, 8,000 applicants).

## 1. Summary

| Item | Status | Flag (default) | Migration |
|---|---|---|---|
| 3.1 Edit a registered account | Done | `i1_registered_account_edit` (ON) | none |
| 3.2 Template and export = screen | Done | `i2_sheet_like_screen` (ON) | none |
| 3.3 Manipulated template is detected | Done | `i2_template_integrity` (ON) | none |
| 3.4 Faculty term follows Enrollment, with Summer | Done | `i3_faculty_term_follows_enrollment` (ON) | none |
| 3.5a Admin corrects grades | Done | `i4_admin_grade_edit` (ON) | `0039_grade_edit_audit` |
| 3.5b Own formula per teacher | Done | `i5_faculty_formula_override` (ON, nobody has one) | `0040_grading_formula_overrides` |
| 3.6 Notify teachers about loads | Done | `i6_assignment_notifications` (ON), setting not set | none |
| 3.7 Regular students, then IRREGULAR | Done | `i7_roster_regular_first` (ON) | none |

3.2 had no flag in the request; it got its own, so the old Excel layout can be brought back alone.

## 2. Decisions for you

1. **Who is on a class list after a term change?** (existing behaviour, not changed) A student stays on the list of the home section until re-enrolled, with any status. If a teacher submits such a class, students without scores get 5.00. Recommended: list only students who are Enrolled or have a finalized form in the term. It changes class lists, so I did not do it without your word.
2. **3.6, the older e-mails.** The system already sent one e-mail per published class. Until an administrator chooses, that stays, and there is no notification in the system. ON replaces it with one notification and one e-mail per save. OFF stops all of them. "Default OFF" would have silently stopped e-mails your teachers get today.
3. **3.3, more than 5 quizzes.** Quiz 4-5 and Activity 4-5 are allowed. A sixth quiz has no column in `grades`; it needs a schema change. Tell me if you want it.

## 3. How each item behaves

**3.1** E-mail, type, Student ID and verified status. The sign-up rules apply. Refused when the account has submitted a form meanwhile. A changed e-mail cancels a waiting OTP and reset link. Staff can send the normal reset link; they never see a password.

**3.2** Same headings, order, colours, percentages and perfect scores as the screen, plus the Student ID column the import needs. Computed cells are real formulas built from the formula in force. RANK was a fixed "1" on the screen; both now show the real rank.

**3.3** The file holds a hidden, signed sheet. On import every protected cell is compared. The message names the first 10 cells and the count. TAMPERED (formula, percentage, scale or hidden sheet changed) is refused, or only warned about (System Settings). Wrong class or term is always refused. An older formula is reported as "out of date". Older templates still import. Results are never read from the file. Perfect scores the teacher changed in the file are imported; they were ignored before.

**3.4** The active row of `academic_terms` decides. While enrollment is closed, the last term stays. The faculty form is gone and its POST is refused. `scripts/check_terms.py` and a warning for the administrator list copies that do not agree.

**3.5a** Student Records, student, "Class records of this student", Edit. Reason required. Submitted classes and earlier terms need an extra tick and keep their status and formula. Final results are calculated, never typed. The registrar's `student_grades` and releases are not touched.

**3.5b** Grading Formula, "This formula is for". Order: own formula, general version, version 1. Only that teacher's draft classes are recalculated. A general change skips teachers with an own formula.

**3.7** Irregular = classified Irregular on the finalized form, or the home section is another one, or added by hand. For earlier terms only the form counts. Students are not told apart there when no form exists.

**Callers of the formula (3.5b).** With the teacher: `windows.version_of` (screen, save, export, import check, import, print, class record, admin edit), `windows.submit`, `windows._concerned` (impact and recalculation), `windows.save_override`, `routes.grading_point_for_records` (student records), `grading_routes.grading_formula`. On purpose without: `windows.save_formula` (the general formula itself), the general version stored with a submission, the audit text of a removal, and a record without a term. `test_every_caller_passes_the_teacher` fails when a new call appears.

## 4. Tests

One command: `DB_NAME=pgpc_test python scripts/run_all_tests.py`

| Suite | Before: passed / failed | After: passed / failed | Skipped | Time |
|---|---|---|---|---|
| `tests_unit` | 435 / 8 + 1 not loadable (no database); 439 / 4 + 1 with one | 439 / 4 + 1 not loadable | 0 | 6 s |
| `tests` (integration, browser) | 869 / 2 | 1049 / 0 | 7 | 695 s |
| authorization sweep, every route | 6 / 0 | 6 / 0 | 0 | 15 s |

"439 / 4 before" is the same untouched test files with a database present; the four extra failures without one need a connection.

**Failures that were there before and still are:** `test_perf_indexes_migration.py` (4) and `test_perf_raw_db_pool.py` (not loadable). They test a migration `0029_perf_indexes` and a module `raw_db_pool` that are not in this code base. Either the files were never committed, or the tests should go.

**The two `tests` failures before** were browser checks that need the Tailwind stylesheet from the internet. With it (the `PGPC_*` variables) they pass on the old and the new code. The final run used it.

Of the 7 "skipped", 6 are the sweep, which runs separately, and 1 is an expected failure from before.

**Grading parity.** 2,024 rows (built-in formula and six random ones; blanks, zero, perfect, decimals, more than 100 exact halves) were calculated by LibreOffice and by the server: no difference. For one class, screen = database = Excel = print = class record. Known display difference, unchanged: the printed report shows "-" for a 0 % period where the screen shows 5.00.

**Data safety.** Rehearsal on the backup copy: `RESULT: PASSED`, with rollback and re-apply. 0039 took 0.02 s and 0040 0.03 s. `CHECKSUM TABLE` of grades, applicants, student_users, payments, academic_terms, system_settings, registration_forms, assessments and faculty_assignments is identical before and after. New code on a database without 0039/0040, with and without the empty tables: 134 pages per run, no 5xx, saving scores works.

**Not tested**
- Microsoft Excel and Google Sheets themselves. Open one exported file in Excel and compare a class before you announce it.
- Real e-mail delivery. Tests replace the sending.
- Your current production database. The backup in the project stops at migration 0023, has no grades and one schedule. The rehearsal in section 7 is therefore required.
- `migrate.py` and `deploy_vps.sh` on your server.

## 5. Bugs found

The first two were reproduced on the old code with the same steps.

| Severity | Bug | State |
|---|---|---|
| High | After a term or year change, the sections of the last term could neither be picked nor created again in the Section Schedule hub | Fixed (3.4) |
| High | My Analytics crashed for a teacher with a Summer subject | Fixed |
| High | See decision 1: students who did not re-enroll stay on class lists and can be submitted as 5.00 | Open, your decision |
| Medium | The printed grade report always said "1st Sem / 2024-2025" | Fixed |
| Medium | `rehearse_migrations.py` crashed on MySQL 8 (generated column) | Fixed |
| Medium | Publishing a section also published forgotten drafts of earlier years | Fixed |
| Medium | Two publish clicks at once could notify twice (found by reading, not reproduced) | Fixed |
| Medium | Quiz 4-5 and Activity 4-5 in use were hidden when the page opened again | Fixed |
| Medium | Cashier, Student Records: about 10,000 queries and 3.5 s with 8,000 applicants | Open, not part of this round |
| Low | RANK was always 1 | Fixed |
| Low | Notification times are shown in UTC (8 hours early) | Open |
| Low | Names that start with Ñ are sorted after Z | Open |

## 6. Performance

Same database and machine, old and new code in turn, 240 requests per page and version, class of 40. Median in ms (fastest in brackets). Identical code differs by up to 15 % between runs here.

| Page | Before | After | Queries |
|---|---|---|---|
| Grade sheet | 41.4 (37.3) | 42.9 (36.6) | 25 -> 26 |
| Excel export | 55.8 (49.2) | 48.2 (43.1) | 14 -> 18 |
| Teacher dashboard | 28.0 (24.3) | 27.1 (24.1) | 16 -> 15 |
| Grading dashboard | 33.8 (28.7) | 33.8 (28.8) | 20 -> 20 |
| My Schedule | 26.6 (24.5) | 25.4 (22.1) | 16 -> 11 |
| Faculty dashboard, admin | 31.3 (29.5) | 33.9 (28.4) | 23 -> 22 |
| Section schedule hub | 27.8 (26.3) | 30.0 (26.2) | 21 -> 21 |
| Grade submission | 37.3 (34.8) | 40.8 (34.2) | 32 -> 32 |
| Faculty settings | 28.6 (26.1) | 28.6 (24.9) | 25 -> 23 |
| Registered accounts | 42.6 (40.4) | 44.5 (41.8) | 8 -> 9 |
| **Student grade page, admin** | 25.9 (24.2) | **30.7 (25.2)** | 14 -> 16 |

The last page is over your 10 % limit by the median (+18 %, about 5 ms; fastest +4 %). It now also shows every class record and the edit history, for administrators only. I left it.

`perf_baseline.py`: no page of the enrollment side changed outside the noise. `load_test.py`, 10 and 25 users: 14.6 -> 14.2 and 7.8 -> 8.0 requests per second, no errors.

## 7. Deployment

Outside class hours. There is no new Python package and no index on an existing table.

1. Unpack the release in a separate folder with the server's `.env` and rehearse: `python scripts/rehearse_migrations.py --source <db> --rollback`. Continue only with `RESULT: PASSED`.
2. Back up the database and the code: `mysqldump --single-transaction --routines --events <db> > before_I.sql`.
3. Copy the code over the old one (keep `.env`, uploads, `venv`), or use `bash deploy_vps.sh PGPC_round_2026-12-I.zip`.
4. `python scripts/migrate.py status` (0039 and 0040 pending), then `python scripts/migrate.py apply --backup-done`.
5. Restart the service.
6. `python scripts/check_terms.py`. If it lists differences: Enrollment, Academic Term, "Use this term on the faculty side".
7. Enrollment, Academic Term: enter the dates of the current term. In the backup the semester ended on 2026-11-30, which locks scheduling. These dates can no longer be changed on the faculty side.
8. Smoke checks: a teacher opens a class, exports it and imports the same file; the administrator opens Grading Formula and a student's record; the registrar edits a test account.
9. Faculty, System Settings: choose ON or OFF for notices to teachers.

Tell teachers: files downloaded before the update still import; new ones look different.

**Rolling back.** One item: switch its flag OFF. All code: put the old code back and restart; the new tables do no harm. The migrations roll back only while their tables are empty.
- After switching `i5` OFF, draft classes keep their results until they are saved again; submitted classes are not affected.
- `FLASK_SECRET_KEY` signs the Excel files. If it changes, files downloaded before are reported as changed.

## 8. What I did not change

`grades` and every other existing table; general formula versions; submission rules; `student_grades` and releases; the student side; payments. Four older tests were adjusted where the behaviour changed on purpose: the cell positions of the new Excel layout, the faculty term form (now tested with the flag OFF), the warning text, and the lists of tables.
