# Report: round 2026-12-H

Branch `round-2026-12-H`. Nothing was deployed and the production database was never touched. No copy of production was in the package, so the work was tested on throwaway `_test` databases and on a sample of school size (section 5).

## 1. Questions for the owner

**Please answer 1 and 2 before the first grades are submitted.**

1. **Which grade scale is right?** The two sides of the system disagree. I changed neither.

   | Score | Teacher screen (formula version 1) | Registrar's printed legend |
   |---|---|---|
   | 60 | 3.00, passing | 5.00, failed |
   | 75 | 2.25 | 3.00 |
   | 82 | 2.00 | 2.25 |

   If the registrar's legend is right, an administrator can type it in **Grading Formula** as version 2, starting from a chosen term.
2. **How should .5 be rounded?** Today 80.5 becomes 80 and 81.5 becomes 82 (Python rounds to the even number). Version 1 keeps this, so no grade changes. Do you want .5 always rounded up? That needs a small code change.
3. **Should submitted grades go to the registrar's record by themselves?** Today the teacher's class record and the registrar's `student_grades` are separate. I did not connect them, as the prompt asks.
4. **The admin password in the prompt must be changed.** It is also in the old Git history (commits of August to November 2026: `website/auth.py`, `full.sql`). It is not in any file or commit of this round. Change it right after the first sign-in and do not use it again anywhere.
5. **Deans without a department, and their programs.** A dean now sees only the programs of the department on the account: CCBA = BSCS, BSMA, BPA; COC = BSCRIM. A dean with no department sees nothing. Please check every dean account before the first day. Is the list of programs complete?
6. **Rooms.** I let a program chair use rooms but not add or delete them, because every program shares them. Is that right?
7. **Older class scores without a term.** The update links a score to a term only when the schedule leaves no doubt. The rest stay unchanged and hidden from teachers until an administrator chooses the term in **Grade Submission**. `scripts/grade_term_report.py` tells you how many there will be; run it on the copy first.
8. **Small loads and the minimum down payment.** If the tuition is below the minimum (for example 3 units × ₱300 = ₱900, minimum ₱1,000), the cashier may not accept more than ₱900 and the check-in asks for ₱1,000. The student is stuck until Accounting lowers the requirement for that student. This existed before. Should the minimum stop at the amount of the tuition?
9. **Two files are missing from the project:** the database pool module (`raw_db_pool`) and migration `0029_perf_indexes`. Old tests still look for them. Were they removed on purpose?
10. **The real paper size of the receipt** (form 161 on the cashier's PC). See CR-9.

Decisions D1 to D10 of the prompt were used as written. Two notes:
- Equalize also counts the students who stay in a section, so that the *sections* end up equal.
- After the term is closed, the faculty side stays on the last term until a new one is opened, so classes can continue.

## 2. Summary

| Request | Result | Flag, default |
|---|---|---|
| CR-1 Edit and upload switches | Done | `h1_student_edit_extended`, **OFF** |
| CR-2 Back subjects in other programs | Done | `h2_offered_subjects`, ON |
| CR-3 Equalize and Shuffle | Done | `h3_equalize_shuffle`, ON |
| CR-4 Undo Dropped / Not Enrolled | Done | `h4_undo_drop`, ON |
| CR-5 Faculty admin, program chair | Done | `h5_admin_both_portals`, ON. The access rules themselves cannot be switched off |
| CR-6 Grade submission | Done | `h6_grade_submission`, **OFF** |
| CR-7 Manual or automatic term | Done | `h7_automatic_term`, **OFF** (switched on the Academic Term page, which checks the dates) |
| CR-8 Grading formula | Done | `h8_grading_formula`, ON, same numbers as before |
| CR-9 Receipt paper size | Done in software; **the print on the LX-310 must be confirmed by the cashier** | `h9_receipt_paper`, ON |

Migrations 0033 to 0038 only create new tables and add seed rows there. No existing table is altered and no existing row is updated or deleted. Each has a rollback that refuses when its tables hold data.

## 3. What changed, and why it was wrong before

### CR-1. Switches for editing and uploads
- **Cause:** the rule was in five places. The status list stopped the admission form at *Enrolling*, the enrollment form stopped at *Enrolled*, and the upload switch looked only at *Enrolled*.
- **Also found:** the existing "students may edit" setting could not be turned off at all. A loop variable had the same name and overwrote it. Fixed.
- **Now:** `form_settings.student_can()` decides for the button, the sidebar link, the page and the save.
- Enrolling and Enrolled students correct the enrollment form on an update-only path (`website/student_edit.py`). It writes only the inventory columns and files.
- The city is locked once the term is assessed.
- From *Enrolling* on, every edit is stored with the value before and after, and the registrar sees "Edited by student on …".
- If *Upload Files* is off and a file is posted anyway, the whole form is refused, so the student knows nothing was saved.
- Files: `website/form_settings.py`, `website/student_edit.py`, `website/auth.py`, `website/views.py`, `website/admin_tools/routes.py`, student and admin templates.

### CR-2. Back subjects offered by another program
- **Cause:** the semester of a class came only from the old `courses` table. A 1st-semester subject opened in the 2nd semester was skipped.
- **Now:** the semester chosen in the schedule decides, and `courses` is only the fallback. Registration and grading use the same function.
- The teacher's class list follows the finalized registration form, so the student appears under the teacher who really handles the subject, and only there.
- `scripts/subject_title_check.py` lists subjects with the same title but different codes. It must be run on your data; the sample has no real subjects.
- Files: `website/faculty/scheduling.py`, `website/registration/service.py`, `website/grading/classes.py`, `registration/form.html`, `registration/print.html`.

### CR-3. Equalize and Shuffle
- **Cause:** Equalize filled 2A first, saved at once, changed only `applicants.section_id` and included dropped students. Shuffle had no rule about the old sections.
- **Now:** both use preview, apply and undo in *Arrange Students*. The registration form and schedule follow the student.
- Left out, with the reason shown: archived students, students with class scores this term, and students whose hand-placed subject would overlap the other section's schedule.
- Checked-in and finalized students move only when the box is ticked.
- Undo restores the section, the form and the "permanent" mark. It refuses as a whole if something changed since.
- Files: `website/sections/arrange.py`, `arrange_service.py`, `routes.py`, `admin_tools/section_transfer.py`, migration 0038.

### CR-4. Undo for Dropped and Not Enrolled
- **Cause:** none of the three drop paths stored the state before the drop.
- **Now:** all three ask for a reason and store a snapshot in the same transaction. Undo works for one student or a whole batch, and shows first what will be restored.
- Files: `website/admin_tools/status_undo.py`, `website/auth.py`, migration 0033.

### CR-5. Faculty portal, users and the program chair
- **Cause:** roles were checked with lists inside many routes, and several routes had no check.
- **Now:** one permission map for every faculty page (`website/faculty/permissions.py`). A page that is not in the map is refused for everybody.
- User Management belongs to the administrator and lists only deans, chairs and teachers. Accounts are deactivated. A real delete works only for an account without history, and `grades` are never deleted.
- Files: `website/faculty/permissions.py`, `accounts.py`, `main/routes.py`, `auth/routes.py`.

### CR-6. Grade submission
- **Cause:** there was no submitted state, and scores had no term.
- **Now:** side tables tie scores and perfect scores to a term (migration 0035), and the window, extensions and submissions are in migration 0037. The window is checked again at the moment of saving, behind a row lock.
- A blank score is now stored as blank and no longer as 0. It still counts as 0 in the formula, as before.
- A submitted class stays locked even if the feature is turned off later. An administrator can return it.
- Files: `website/grading/`, `website/faculty/main/grading_routes.py`.

### CR-7. Academic term
- **Cause:** two screens changed the term in two different ways.
- **Now:** one service (`website/terms.py`) for both screens and for `scripts/advance_term.py`. The systemd timer is in `deploy/`.
- If the two sides already disagree on your server, the Academic Term page shows it, with a button to align the faculty side.
- **Also fixed:** old end dates used to lock scheduling after a new term was opened.

### CR-8. Grading formula
- **Cause:** the formula was in one function and the scale was repeated in three more places.
- **Now:** one pure function (`website/grading/formula.py`) and stored versions (migration 0036). Screens, print, import, export and headers read the same version.

### CR-9. Receipt
- **Likely cause of the wrong size:** the page size was a calculated number, not the real paper. The workbook stores only the form number 161.
- **Now:** paper width and height are settings, next to the offset. The text positions never change with them.
- The calibration print has the paper outline, rulers and a box around every field.
- A long value gets a smaller font inside its own box and moves nothing else.
- The screen shows the printer steps and a red warning if Century Gothic is missing.
- **One limit:** the default paper is 96.5 mm wide, so a 100 mm horizontal ruler does not fit. It is then drawn as two lines, 0–50 and 50–100. From 105 mm on it is one line.

**Cashier's checklist (to be confirmed by the cashier):**
1. Measure a blank receipt in millimetres.
2. Read the size of form 161 in Windows: *Print server properties → Forms*.
3. Type that size in *Receipt settings* and save.
4. Print the calibration page and measure the rulers.
5. Print one receipt and hold it against one printed from Excel.

## 4. Tests

### 4.1 Complete runs

| Suite | Before (commit `a4589a0`) | After |
|---|---|---|
| Integration tests, real MariaDB 10.11 | 644 passed, 37 failed, 6 skipped, 1 known-wrong | **873 passed, 0 failed**, 6 skipped, 1 known-wrong |
| Unit tests | 367 passed, 5 failed, 1 file not loadable | 439 passed, **4 failed**, the same file not loadable |
| `scripts/authz_sweep_nodb.py` | not run | 3,500 requests, 414 addresses, 0 past a staff gate |
| `tests/test_audit_r4_authz_sweep.py` (the 6 skipped tests, run with their switch) | not run | 6 passed |
| `scripts/smoke_pages.py` on the migrated sample | all pages rendered | all pages rendered |

**The 4 remaining unit failures** are in `test_perf_indexes_migration.py`. They, and the file `test_perf_raw_db_pool.py` that cannot load, need the two missing project files (question 9).

**The 37 old failures:**
- Most tests described older behaviour. For example, they expected the old receipt layout, which still exists with `?layout=movable`. I corrected those tests and did not skip or delete any.
- Four were real bugs, now fixed (B1 to B4 in section 6).
- Five browser tests failed only because the style sheets come from the internet. They pass with local copies.

The 10 known curriculum-import failures of the older report did not appear in either run.

### 4.2 Acceptance checks

| Check | Result |
|---|---|
| **CR-1:** each switch ON and OFF at Pending, Passed, Eligible, Enrolling, Enrolled, and the four closed statuses: button, page and save agree | PASS |
| **CR-1:** after an Enrolled student edits, status, section, assessment, payments, form, check-in and clearance are identical | PASS |
| **CR-2:** failed subject taken in another program's class: form, print, units, voucher split, schedule and class list | PASS |
| **CR-2:** a subject without a class is never shown as offered | PASS |
| **CR-3:** 59 → 30/29, 60 → 30/30, 61 → 21/20/20, small section passes the rest on | PASS |
| **CR-3:** a second Equalize moves nobody; 100 shuffles always 30/29 with 40–60% moving | PASS |
| **CR-3:** masterlist, counters and forms agree after apply and after undo | PASS |
| **CR-4:** drop and undo of an Enrolled student with a partial payment; bulk, double click, full section, changed term | PASS |
| **CR-5:** one account in both portals; the permission table by real sign-in and direct POST; no enrollment account reachable | PASS |
| **CR-6:** OFF, no deadline, one minute before and after, extended for all, extended for one, returned, import while locked, two tabs | PASS |
| **CR-7:** both changes, manual and automatic, script run twice, missed date, two administrators at once | PASS |
| **CR-8:** 80/90/85/78 gives 82, 81, 82, 82, 82 and 2.00; every scale boundary and one point below | PASS |
| **CR-8:** recalculating every class with version 1 changes nothing | PASS on the sample (3,840 rows, 0 different). **NOT RUN on production data** |
| **CR-9:** PDF size equals the settings for four sizes, one page, rulers 100 mm in the PDF | PASS |
| **CR-9:** every field within ±1 mm of the workbook | PASS against the workbook printed by LibreOffice with Excel's column widths and a font with the same widths: largest difference 0.51 mm (`docs/evidence/cr9`). **NOT RUN against a PDF from Excel itself** |
| **CR-9:** print on the EPSON LX-310 | **NOT RUN: to be confirmed by the cashier** |

### 4.3 Other checks of section 6

| Check | Result |
|---|---|
| Complete student journey, six kinds of student, through two semesters and (for first-year students) the next school year | PASS, `tests/test_2026_12_h_journey.py`. Program, curriculum, schedule and earlier grades were put in the database directly |
| Enrollment side by role, faculty side by role | PASS in the automated suites |
| Changed screens in a real browser, phone 390 px and desktop 1280 px | PASS, `tests/test_2026_12_h_browser.py` |
| Two staff at once: arrange, undo drop, submit, term change | PASS: exactly one succeeds |
| Migration rehearsal with rollback | `RESULT: PASSED` on the sample. **NOT RUN on a production copy** |
| Row counts and checksums of the seven tables | Identical before and after, on the sample |
| `scripts/reconcile_finance.py` | Same answer before and after. It ends with FAIL in both, because the sample contains leftovers of test payments |
| `full.sql` builds the same database as the migrations | PASS, `tests/test_2026_12_h_full_sql.py` |
| Real e-mail | Not sent, by design |

## 5. Speed

Sample: 1,722 applicants, 144 classes, 3,840 class-record rows, 1,200 payments. One machine, old and new code in turn. Times are milliseconds.

| Page | Before | After | Queries before | Queries after |
|---|---|---|---|---|
| Student status page | 5.3 | 5.1 | 9 | 10 |
| Admin list, Enrolled | 860 | 838 | 19 | 10 |
| Manage Sections | 40 | 40 | 9 | 9 |
| Arrange Students, 80 students | 53 | 13 | 177 | 20 |
| Registration form | 44 | 47 | 70 | 72 |
| Payment page | 31 | 31 | 85 | 85 |
| Teacher dashboard | 31 | 12 | 56 | 19 |
| Teacher class record, 40 students | 18 | 19 | 19 | 24 |
| Teacher Excel export | 51 | 47 | 15 | 14 |

- No page that the prompt names is more than 10% slower, and none has a new query per student.
- My Payments went from 3.8 to 4.2 ms (one extra query for the switches). In percent this is 12%; in time it is half a millisecond.
- Times of pages under 10 ms moved by up to 30% between runs, also for pages I did not change. The table uses repeated runs.
- Load test, 5 users: 81 → 87 requests per second. 20 users: 36 → 42. No errors.
- **Slow before and still slow (not changed):** *Cashier → Student Records* makes about one query per student (1,235 here). The admin lists take about 0.8 s with 1,700 applicants because they send every row to the browser.

## 6. Bugs found

| # | Bug | Status |
|---|---|---|
| B1 | "Students may edit the submitted form" could not be turned OFF | Fixed, tested |
| B2 | *Manage Contact Content* failed on MariaDB (a MySQL-only collation) | Fixed, tested |
| B3 | Two staff saving a Student ID at the same moment: one got an error page | Fixed: a message, nothing saved |
| B4 | The two "existing data" buttons of Accounting sent a visitor who is not signed in to another page instead of the sign-in page (nothing was changed by it) | Fixed, tested |
| B5 | **Serious:** any teacher could open `/faculty/profile/<id>` and edit any account, including the admin's e-mail | Fixed, tested |
| B6 | Updating one exam status always answered "App not found" | Fixed, tested |
| B7 | The section schedule accepted any posted teacher id | Fixed |
| B8 | Old term dates locked scheduling after a new term was opened | Fixed, tested |
| B9 | The *Feature Flags* page had no menu entry | Fixed |
| B10 | *Arrange Students* read every program again, one by one | Fixed |
| B11 | The class record scrolled the whole page sideways | Fixed |
| B12 | Applicants with the same submission time could change order between pages | Fixed |
| B13 | Minimum down payment above the tuition of a small load | Reported, question 8 |
| B14 | `raw_db_pool` and migration 0029 are missing | Reported, question 9 |
| B15 | *Cashier → Student Records*: one query per student | Reported |

## 7. Not tested

- A copy of the production database: rehearsal, recalculation, checksums, uncertain terms and duplicate titles. The commands are in `DEPLOY_2026-12_H.md`.
- The LX-310 printer, Excel's own PDF, and Century Gothic on the cashier's PC.
- MySQL 8. The tests ran on MariaDB 10.11.
- The systemd timer on the real server. The script itself is tested.
- The Word and Excel files of teachers in real use. Import, export and template were tested with files made by the system.

## 8. Plan used

| Order | Tables | Flags | Main files |
|---|---|---|---|
| CR-5 | none | h5 | `faculty/permissions.py`, `faculty/accounts.py` |
| CR-4 | `status_snapshots` (0033) | h4 | `admin_tools/status_undo.py` |
| CR-7 | `academic_term_dates` (0034) | h7 | `terms.py`, `scripts/advance_term.py` |
| CR-6 and CR-8 | `grade_terms`, `class_term_settings` (0035), `grading_formulas` (0036), `grade_windows`, `grade_extensions`, `class_submissions` (0037) | h6, h8 | `grading/` |
| CR-2 | none | h2 | `registration/service.py`, `faculty/scheduling.py` |
| CR-3 | `section_assignment_snapshots` (0038) | h3 | `sections/arrange*.py` |
| CR-1 | none | h1 | `form_settings.py`, `student_edit.py` |
| CR-9 | none (two settings) | h9 | `finance/receipt_cath.py` |

The new code also works before the migrations have run: each feature then behaves as it did before, or says that a migration is missing.
