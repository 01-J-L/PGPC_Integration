# PGPC Integrated Enrollment Management System — technical audit and fixes (2026-11)

Work was done directly on the uploaded project (`21 checking/PGPC_Integration`, branch state *changes1* plus the uncommitted files that were in the upload). The stack is unchanged (Flask, Flask-SQLAlchemy, raw mysql-connector in `auth.py`, Jinja2, Tailwind CDN, Flask-WTF CSRF). No feature was removed, no table or row is deleted, and every schema change is in one additive, re-runnable migration (`0012_audit_2026_integrity`).

## 0. How this was verified — read first

| What | Result |
|---|---|
| New DB-free unit suite `tests_unit/` (70 tests: money/statement arithmetic, collections, status rules, year-level sections, filters, regular/irregular classification, SQL backup validator and splitter, ZIP path safety and checksums, upload sniffing, draft rules, and **rendering of every new/changed page with sample data**) | **70 passed** |
| All Python files compile; heuristic undefined-name scan of every changed module | clean |
| The application starts; all **192 templates compile**; 342 routes register (no duplicates) | OK |
| Headless Chrome: homepage courses at 1440 / 820 / 390 px; section masterlist printed to PDF; printable receipt | 4 / 2 / 1 columns; masterlist = 1 A4 page; full institution name in all three |
| Existing MySQL suite `tests/` and the new MySQL integration tests `tests/test_audit_2026.py` (22 tests covering the reported items) | **Not run.** The workspace has no MySQL/MariaDB server and no network. Run them before deployment (section 9). |
| iPhone/iPad/Android on real devices | **Not tested on devices.** Tailwind is loaded from a CDN, which the offline workspace cannot reach, so staff pages could not be screenshotted. |

Nothing below is called "fixed" without code in place; items marked *integration test written* still need the MySQL run to be confirmed.

## 1. Bug audit report

| # | Problem (as reported) | Root cause found in the code | Module / files | Solution | Regression risk |
|---|---|---|---|---|---|
| 2.1 | Enrollment down payment duplicated | `record_down_payment` only had the per-form submission token. A refreshed page gets a **new** token, and the cashier page kept offering *Enrollment down payment* after one was recorded or already moved to the Tuition Fee, so a second one was accepted and later applied too. No database rule prevented it. | Accounting — `finance/service.py`, `auth.update_payment`, `update_payment.html`, `models.py` | One **valid** down payment per student and term: service check (`valid_down_payment`) + database guard table `down_payment_guards` (primary key student+term, inserted in a savepoint, removed when that payment is reversed). The option disappears once a down payment exists and the page says where it went. Re-finalizing is idempotent (unchanged, now covered by a test). | Low. A school that really takes two down payments for one term must record the second against a charge. |
| 2.2 | Total collection negative after revising a payment | Dashboard/report summed **every** `payments` row by `payment_date`: the reversal contra entry (negative, dated *today*) was counted on a different day from the original (dated earlier), and discounts/vouchers were counted as cash. Revising = reverse + re-enter, so "today" could go negative. | Accounting — `auth.cashier_dashboard`, `auth.generate_report`, `finance/service.py` | `VALID_COLLECTION_WHERE` / `collection_totals`: a collection is a positive, non-credit payment that is not reversed and not a reversal entry — it can never be negative and is never subtracted twice. New **Revise** action (`finance.revise_payment`): original kept and reversed, corrected amount recorded on the same charge (or as the same down payment, keeping the original payment date), `payment_revisions` stores previous amount, revised amount, reason, user, time; refuses a second revision of the same payment, same amount, zero amount or no reason. Verified subtotal shown on the dashboard. | Low. Daily totals now exclude reversed payments on their original day (that is the correction). |
| 2.3 | Down payment still payable after tuition was paid | Before the term assessment exists, `summary()` treated every charge as *previous balance* and every payment on it as an old-balance credit, so payments on the tuition charged at enrollment-form time did not count toward the down-payment/minimum policy. | Accounting — `finance/service.py` | Charges made for this enrollment before the official assessment (unlinked, created after the term/previous assessment) are **provisional**: shown separately, not "previous balance", and payments on them count for the term. They are adopted by the assessment when the form is finalized (existing logic). | Low; affects only students without a generated assessment. |
| 2.4 | Accounting approval checklist: no filters | Page only had search + pending/all. | Accounting — `checkin/routes.py`, `checkin/service.py`, new `checkin/filters.py`, `checkin/_filters.html`, `approvals.html` | Course/Program, Year Level, Academic Year, Semester, Approval Status, Student Type, Search; combined with AND; pagination (100/page, keeps the filters). | Low. Old `?show=` / `?state=` links still work. |
| 2.5 | Cannot add a receipt template image | `upload_receipt_bg` ran `UPDATE system_settings ... WHERE setting_key='receipt_background_file'`; that row is not seeded, so every upload was silently lost. Same pattern made **Save layout** a no-op on an empty layout table. No real image validation, `object-fit: fill` distorted the image, heading only "PGPC". | Accounting — `auth.py` (upload/remove/settings/layout routes), `branding.py`, `receipt_layout_tool.html`, `print_receipt_movable.html`, `_print_header.html` | Upsert settings; template image **and** college logo with preview before saving, replace, remove (with confirmation); PNG/JPG/JPEG only, content signature checked, 2 MB limit; stored under uploads with a unique name, old file deleted on replace; `object-fit: contain`; printable header with logo + **PADRE GARCIA POLYTECHNIC COLLEGE** (draggable, can be switched off for pre-printed forms); option to print the template image on plain paper; all changes in the finance audit log; layout save validated and upserted. | Low. Pre-printed-form users: the header prints by default — switch it off in *Printing* if the form already has it. |
| 2.6 | Unclear assessment vs. payment verification; unexplained balances | `submit_enrollment` / `submit_re_enrollment` charged every matching fee rule **when the student submitted the enrollment form** (before the registration form was valid/finalized). | Accounting/Enrollment — `auth.py`, `finance/service.py`, `_balance_table.html`, `finance/index.html` | Submit-time charging is **off** (setting `legacy_fees_on_enrollment_submit`, default off). Before finalization the student shows **Assessment Not Yet Generated**. The Enrollment Assessments page explains the 5 steps (form finalized → assessment → payment → independent verification → clearance/check-in). Self-verification was already refused and stays so. | Medium: offices used to seeing fees right after the student submits will now see them at finalization. Documented; reversible by setting. |
| 2.7 | "Release All" did not release everywhere | The term's *Release* only set the all-programs row; a **program override** that was withheld wins in `release_row`, so those students still saw "not yet released" on My Grades, dashboard and class card. Grades stored under another spelling of the semester (e.g. "1st Sem") were a separate, unreleased term. | Grades — `grades/visibility.py`, `grades/routes.py`, `grades/release.html` | **Release All** (with confirmation): releases the all-programs row and every program override of that academic year + semester, across spellings of the same semester; other terms untouched; individual holds and the unpaid-balance rule still apply; audit entry with who, when, terms and programs. All student pages already use the same visibility function. | Low. |
| 3.1 | Assigning an existing student to a curriculum makes them Irregular | `suggested_classification` called every earlier curriculum subject without a *passed* grade a back subject. Existing students whose grades were never encoded, or whose last term's grades are not posted yet (`in_progress`), therefore became Irregular; failed subjects outside the curriculum also counted. | Registrar — `registration/service.py` | Evidence-based: **Irregular** only for failed/incomplete/dropped curriculum subjects, a subject missing from a term the student *has* grades for, or a failed prerequisite of this term's load. Missing records or grades not yet posted → **Regular** with a note "verify the student's grades". Registrar can still change it (reason required, logged). | Medium (rule change). See assumption A2. |
| 3.2 | Changing Irregular → Regular disables Finalize | The rebuild dropped every section the registrar had chosen (`... has no section`), and prerequisites taken last term but not yet graded were hard errors. | Registrar — `registration/service.py`, `registration/routes.py`, `registration/form.html` | `rebuild_regular_load` keeps each subject's section when still valid (else block/home section); prerequisites *in progress* or *unrecorded* are warnings/confirmations, not blocks; the classification message says immediately whether the form is ready or lists exactly what to fix; "Rebuild regular load" button; specific "missing / not in this term's load" message. | Low–medium (see A2). |
| 3.3 | Enrollment Check-in: no filters | Only state tabs + search. | Registrar — same files as 2.4, `queue.html` | Course/Program, Year Level, Academic Year, Semester, Enrollment Status, Checklist Status, Student Type, Search; cheap filters applied before the checklist is computed; pagination. | Low. |
| 3.4 | Cannot edit/delete checklist items | Lines could only be saved (no delete; no indication of use). | Registrar — `checkin/service.py`, `checkin/routes.py`, `requirements.html` | Clear **Save changes**, **Delete** (custom line never used), **Archive/Restore** (used or built-in lines; approvals kept), confirmations, usage count, `updated_by`, audit entries `requirement_delete/archive/restore`. | Low. |
| 3.5 | Checklist Approval: filters | as 2.4 | as 2.4 | as 2.4 (+ Student Type New/Existing, pagination) | Low. |
| 3.6 | Existing student who presses Back becomes *Passed* | `submit_application` set **old** students without an inventory record to `'Passed'` (the new-student exam result). The enrollment form's *Cancel & Go Back* then sent them back to the application form with that status. | Registrar/Admission — `auth.submit_application`, `auth.admin_update_application_status`, `auth.admin_bulk_update_status`, `views.existing_or_not`, `enrollment_form.html`, new `enrollment_status.py` | Existing students start as **Eligible for Enrollment**. Server-side transition rules for single and bulk updates: *Passed/Failed/Approved/Scheduled* refused for existing students; *Eligible for Enrollment* refused for new applicants. Back returns to the dashboard and changes nothing (GET routes change no status). Duplicate applications blocked while *Eligible/Enrolling*. Migration corrects existing students auto-set to *Passed* (exam status empty), each in the audit log. | Low. |
| 4.1 | Masterlist printing | No masterlist existed. | Sections — `auth.print_section_masterlist`, `section_masterlist_print.html`, `admin_manage_sections.html` | A4 print with logo, full name, academic year, semester, course, year level, section, student no., name, sex, type, enrollment control no., status, signature line. | None. |
| 4.2 | Students placed in another year's section | Only the student's own section-change route compared year labels (as strings). Enrollment submission (manual section), the registrar's level/section change, check-in, the registration form home section, automatic placement (`'3rd Year' != 'Third Year'`), re-enrollment roll-over and *Equalize* did not check. | Sections — new `sections/year_rules.py`; `auth.py` (6 paths), `checkin/service.py`, `registration/service.py` + routes | One backend rule used everywhere: same program, active, year **by number**, and a section whose name contradicts its year (e.g. *1A* stored as 3rd Year) is refused; dropdowns only list valid sections; clear error messages. | Low. Mislabeled sections must be corrected (audit check D24). |
| 5 | Existing student document uploads | The application form (used by existing students too) required three documents in HTML and on the server. | Enrollment — `auth.submit_application`, `new_student.html`, `enrollment_form.html`, new `documents.py`, `student_documents.html`, `auth.student_documents`, `auth.admin_upload_enrollment_doc` | Required for new students, **Optional** for existing students, labelled on every form; *My Documents* page to upload missing documents later or replace them; staff can replace admission documents too; previous file kept in `document_history`. | Low. |
| 6.1 | Form data lost on refresh/Back | No draft storage. | Admission/Enrollment — new `form_drafts.py`, `static/js/form_autosave.js`, routes in `auth.py`, the three student forms | Server-side autosave (1.5 s debounce), *Saving… / Saved / Unable to save – retrying*, back-off retries, keepalive save on page hide, restore with banner + *Discard draft*; one draft per student and form (unique key); refused once the form is submitted/finalized; deleted in the submit transaction; passwords, tokens and files never stored; nothing in browser storage. | Low. |
| 6.2 | Courses: 4 columns | Courses were a Swiper carousel (max 3 visible). | `index.html` | CSS grid: 4 columns ≥1200 px, 3 on laptops, 2 on tablets/wide phones, 1 on small phones; equal card heights, 16:10 images. The missing `images/default_program_hero.jpg` (broken image for programs without a picture) was added. | Low (visual). |
| 7 | Backup/restore | SQL only; `mysqldump` run through a shell with environment values; restore piped any `.sql` into the `mysql` client (which also executes client commands such as `\!`), no validation, no pre-restore backup, no rollback, no files. | System — new `backup/sqltools.py`, `backup/service.py`, `auth.py`, `admin_backup_restore.html`, `admin_restore_result.html` | See `docs/BACKUP_RESTORE.md`. | Medium for very large databases (request time-out) — documented. |
| 8 | Statement of Account | Per-student page summed the cached `assessments.balance` and listed reversal entries as payments; no filters, no list, "PGPC" branding. | Accounting — new `finance/statement.py`, `finance/routes.py` (`/statements`), `finance/statements*.html`, `admin_view_statement.html` | Ledger-based statement: previous balance, current charges, discounts, valid payments (verified / unverified apart), adjustments (reversals), remaining; filters Date From/To, Academic Year, Semester, Course, Year Level, Payment Status; search by student no., control no. (incl. PGPC-YY-NNNN), name, O.R. no.; print (landscape A4) and CSV export with full name and logo; export/print audited. | Low. |
| 9.1 | Mobile / iOS | Inputs < 16 px (iOS zooms on focus), some print pages without viewport, cashier layout with **no menu at all on phones**. | `_responsive.html`, `_layout_enhancements.html`, layouts | iOS no-zoom inputs, viewport-fit/safe areas, scrollable tables, dialogs that fit, 44 px touch targets in staff menus, viewport meta on print pages; cashier pages use the finance layout (has the drawer). | Low; needs device check. |
| 9.2 | Sidebar jumps/resets | Each page reload reset the menu's own scroll container to the top and Tailwind (CDN, applied after first paint) animated the off-canvas transform, so the menu appeared to slide/move; finance layout had no active-page highlight. | `_sidebar_state.html`, the three staff layouts | Scroll position restored before paint (sessionStorage, per layout), no animation while loading, active page marked and kept in view, mobile drawer closes on link/Escape/backdrop and locks the page scroll. | Low. |
| 10 | Integrity/security (found during audit) | see section 7 | | | |

## 2. Root causes (summary)

1. Down payments were protected only by a single-use form token; no business or database rule for "one per enrollment".
2. Collections were a plain `SUM(payments.amount_paid)` by date, mixing reversal entries (dated today), reversed originals and credits.
3. The term balance treated every charge as "previous balance" until an assessment existed.
4. Fee rules were charged at enrollment-form submission, before a valid registration form.
5. Settings and layout rows were written with `UPDATE` only, for rows that are never seeded.
6. Program-specific release overrides silently took precedence over "release".
7. Classification treated *no record* and *grade not posted yet* as failure.
8. The Regular rebuild discarded the registrar's section choices.
9. Existing students received the new-student status *Passed* on application.
10. The year-level rule was implemented (as a string comparison) on one path out of eight.
11. Uploaded files were trusted by browser-supplied type and served with it.
12. Restore executed arbitrary SQL through the `mysql` client.

## 3. Modified and new files

**New:** `website/finance/statement.py`, `website/checkin/filters.py`, `website/sections/year_rules.py`, `website/backup/__init__.py`, `website/backup/sqltools.py`, `website/backup/service.py`, `website/branding.py`, `website/documents.py`, `website/enrollment_status.py`, `website/form_drafts.py`, `website/static/js/form_autosave.js`, `website/static/images/default_program_hero.jpg`, templates `_print_header.html`, `_responsive.html`, `_layout_enhancements.html`, `_sidebar_state.html`, `_pagination.html`, `checkin/_filters.html`, `finance/_statement_filters.html`, `finance/statements.html`, `finance/statements_print.html`, `section_masterlist_print.html`, `student_documents.html`, `admin_restore_result.html`; tests `tests/test_audit_2026.py`, `tests_unit/*` (conftest + 5 test files); docs `docs/AUDIT_2026-11_REPORT.md`, `docs/BACKUP_RESTORE.md`.

**Modified:** `website/__init__.py`, `website/auth.py`, `website/views.py`, `website/models.py`, `website/schema_migrations.py`, `website/finance/service.py`, `website/finance/routes.py`, `website/checkin/service.py`, `website/checkin/routes.py`, `website/registration/service.py`, `website/registration/routes.py`, `website/grades/visibility.py`, `website/grades/routes.py`, `scripts/audit_data.py`, `tests/test_phase3_regform.py` (one test now gives the student a failed grade to be Irregular — see A2), `docs/RUNBOOK.md`, and templates `accounting_base`, `admin_base`, `cashier_base`, `base`, `admin_backup_restore`, `admin_manage_sections`, `admin_view_statement`, `cashier_dashboard`, `checkin/approvals`, `checkin/queue`, `checkin/requirements`, `enrollment_form`, `finance/_balance_table`, `finance/_payments_table`, `finance/index`, `grades/release`, `index`, `new_student`, `pending_application`, `print_receipt`, `print_receipt_movable`, `printable_class_card`, `re_enrollment_form`, `receipt_layout_tool`, `registration/form`, `registration/print`, `update_payment`.

Line endings of the original files (CRLF) were preserved. `AUDIT_2026-11_changes.patch` (delivered alongside) contains only these changes.

## 4. Database migration `0012_audit_2026_integrity`

Additive and re-runnable (`website/schema_migrations.py`):

- new tables `down_payment_guards`, `payment_revisions`, `form_drafts`, `document_history` (DDL generated from the models with the live charset/collation);
- one guard row for the earliest valid down payment of each student/term (existing duplicates are **not** changed — listed by audit check D19 for Accounting);
- `UNIQUE (payments.receipt_number)` **only if no duplicate O.R. exists** (empty strings become NULL first); otherwise skipped — clean D20 and re-run;
- index `payments(payment_date)`;
- existing students on *Passed* with an empty exam status → *Eligible for Enrollment*, one `enrollment_audit_log` row each (`status_correction`, `migration 0012`).

Rollback drops only the four new tables and refuses while revisions or document history exist.

## 5. Tests

- `tests_unit/` — 70 tests, no database: `python -m pytest tests_unit -q` → **70 passed** here.
- `tests/test_audit_2026.py` — 22 MySQL integration tests through the real routes: second down payment refused / option hidden / replace after reversal / re-finalize idempotent; revision trail and non-negative collections; dashboard/report exclude reversals; payments before the assessment count; submit creates no charge; receipt image upload/replace/remove and invalid file; layout save on empty table; Release All; existing student without grades is Regular; Irregular→Regular keeps sections and finalizes; checklist delete/archive; check-in and approval filters; status transitions (single + bulk); year-level enforcement; masterlist; optional documents + history + content check; safe document serving; autosave/restore/discard/refusal; restore confirmations; statements list/CSV/filters. **Written against the existing fixtures, not executed here.**
- Existing tests that the changes touch were reviewed: the phase-9 acceptance flow still holds (its charge-count assertion already allowed zero submit-time charges); one phase-3 test encoded the old "no grades = Irregular" rule and was updated.

## 6. Testing results

See section 0. Expected first-run issues on your MySQL are limited to fixture details in `tests/test_audit_2026.py`; please send me the output and I will correct them.

## 7. Security and data-integrity findings

| Finding | Severity | Status |
|---|---|---|
| Uploaded documents stored with the **browser-sent** Content-Type and served inline with it: an HTML/JS file renamed `.png` would be delivered as `text/html` (stored XSS against staff viewing documents). | High | Fixed: content signature check on upload (PDF/JPEG/PNG/WEBP, extension must match), allow-listed type on download, `X-Content-Type-Options: nosniff`, sandbox CSP, unknown types forced to download. |
| Restore piped any uploaded `.sql` into the `mysql` client (client commands such as `\! <shell>` would run on the server; `GRANT`, `DROP DATABASE` accepted); backup used `shell=True`. | High | Fixed: allow-listed statements executed through the driver, password re-entry, typed confirmation, pre-restore backup, rollback, audit file. |
| ZIP restore must not write outside the upload folders. | High | Implemented with path normalisation, link and size/ratio checks, checksum manifest (unit-tested). |
| No database rule against duplicate down payments / duplicate O.R. numbers. | Medium | Guard table; unique O.R. index when data allows. |
| Status changes accepted any target status for any student. | Medium | Server-side transition rules (single and bulk). |
| Receipt settings saved by `UPDATE` only (silent data loss). | Medium | Upsert. |
| CSRF: every new POST form is covered by the existing global CSRFProtect + `_csrf.html` shim (fetch calls send the header). | — | Verified in templates. |
| Secrets: `.env` with real credentials is inside the uploaded folder (it is git-ignored). | Info | Not changed; keep it out of shared archives. The delivered archive excludes `.env`. |
| Historical financial records | — | Never updated or deleted: corrections are reversal/revision rows; migration only adds tables, indexes, guard rows and audited status corrections. |

## 8. Assumptions (institutional policy — please confirm)

- **A1** Collections count valid payments by payment date; the verified subtotal is shown next to them (verification is not required for a payment to be a collection).
- **A2** A subject with **no record at all** in a term where the student has no grades is treated as *unknown* (Regular + "verify" note; its dependants need registrar confirmation) rather than *failed*. A subject missing from a term that has grades is a back subject.
- **A3** An existing student whose inventory is already on file still goes straight to *Enrolling* when applying (previous behaviour kept); only the *Passed* branch changed.
- **A4** One enrollment down payment per student and term.
- **A5** Submit-time fee charging is off by default (setting `legacy_fees_on_enrollment_submit = '1'` restores it).
- **A6** *Release All* lifts program-specific withholds **of that term only**; student holds remain.
- **A7** For existing students all documents are optional; for new students the three admission documents stay required.

## 9. Deployment

1. Take a **complete backup** from the current system (or `mysqldump` + copy of `website/static/images/uploads` and `website/static/uploads`).
2. Deploy the code (no new Python packages; `requirements.txt` unchanged). Make sure `instance/` is writable by the app user (automatic pre-restore backups).
3. On a copy first: `python scripts/rehearse_migrations.py --source <prod_db> --rollback` → `RESULT: PASSED`.
4. `python scripts/migrate.py status`, then `python scripts/migrate.py apply --backup-done`.
5. `python scripts/audit_data.py --details` — review D19–D24 with Accounting/Registrar (duplicates are reported, not auto-fixed).
6. Tests: `DB_NAME=pgpc_test python -m pytest tests -q` and `python -m pytest tests_unit -q`.
7. Restart gunicorn. Smoke: cashier dashboard, a payment + revise, Statement of Account (filters, print, CSV), receipt designer (upload logo), Grade Release → Release All, Enrollment Check-in and Checklist Approvals filters, a registration form Irregular → Regular → Finalize, section masterlist, student application/enrollment form refresh (draft restored), My Documents, Backup → download both options.
8. Optional: `MYSQLDUMP_PATH` if `mysqldump` is not on the PATH (otherwise the built-in dump is used).

## 10. Remaining issues

- MySQL integration tests and real-device mobile testing still to be run (section 0).
- The receipt designer's drag-and-drop is mouse-only (desktop tool); editing on tablets is not supported.
- Duplicate down payments / O.R. numbers already in the data are reported, not corrected — Accounting decides.
- A revised down payment that was already moved to the Tuition Fee is re-recorded on that charge (not as a new down payment).
- Restore runs inside the web request; very large databases may need the command-line procedure (`docs/BACKUP_RESTORE.md`).
- The Statement of Account list computes balances per student in Python and shows at most 2,000 students per query (use filters).
- `print_receipt.html` and `cashier_base.html` are no longer used by any route; kept for safety.
