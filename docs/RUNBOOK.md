# PGPC Integration: deployment and operations runbook (phases 1–9)

This runbook is for whoever deploys and runs the system: IT staff or the developer on duty. It covers:
- moving a server from the uploaded code to the phase 9 code;
- rolling back;
- the settings each office must check on the first day.

## 1. What changes in the database

Twelve migrations run in this order (0010-0012 were added after phase 9; 0012 by the 2026-11 audit, see `docs/AUDIT_2026-11_REPORT.md`). Every migration only adds something; no existing data is deleted.

| Migration | What it does | Notes |
|---|---|---|
| `0001_enrollment_shs_document_columns` | Adds 6 nullable columns to `applicants` for the enrollment copies of Form 138 and the diploma. | |
| `0002_document_columns_mediumblob` | Widens the 14 document/photo columns of `applicants` from BLOB (64 KB) to MEDIUMBLOB (16 MB). | **Rebuilds `applicants`.** Run it in a quiet period. On 157 MB of documents it took 2.1 s in the rehearsal. |
| `0003_curriculum_management` | Curriculum versions, subjects, prerequisites, student assignment, imports, audit. | |
| `0004_registration_forms` | Registration forms (REGFORM), their subject lines, change log. | |
| `0005_enrollment_finance` | Term assessments, payment verification, reversals, double-submit guard, finance audit. | `assessments` and `payments` are not altered. |
| `0006_enrollment_checkin` | Approval checklist (seeded with 5 lines), approvals, check-ins, enrollment audit log. | |
| `0007_control_numbers` | PGPC-YY-NNNN counters and the register of issued numbers. | |
| `0008_grade_visibility` | Grade releases and holds. Every term that already has grades is recorded as **released**. | Students keep seeing what they see today. |
| `0009_section_archives` | Section archive state. | |
| `0010_down_payments` | Enrollment down payments. | |
| `0011_fee_descriptions` | Fee description dropdown, seeded from the fee rules. | |
| `0012_audit_2026_integrity` | One valid down payment per student/term (guard table), payment revisions, form drafts (autosave), document history, unique O.R. number and payment-date indexes, existing students auto-set to *Passed* corrected to *Eligible for Enrollment* (audited). | The unique O.R. index is only created when no duplicate O.R. exists; `scripts/audit_data.py` (D20) lists duplicates to clean first. |

The application never migrates by itself. At start-up it only prints `[WARN] … pending migration(s)`.

## 2. Before the deployment day

1. **Rehearse on a copy** of the production database. You need free disk space about the size of the database. The source is only read.
   ```
   python scripts/rehearse_migrations.py --source <production_db> --rollback
   ```
   The result must be `RESULT: PASSED`.
   - The script copies the database into `<production_db>_rehearsal`.
   - It applies every migration with a timing for each.
   - It checks that no existing table lost a row or changed its ids.
   - It runs the data audit.
   - With `--rollback`, it rolls everything back and applies it again.
   - It then drops the copy (keep it with `--keep`).
2. Check the **fee rules** (the batch assessment screen: *Assessments* in the Accounting menu, *Batch Assessment* in the Cashier menu) for every program, year level and semester that will enroll. Term assessments are built only from these rules. A form with no matching rule gets a ₱0 assessment and a warning.
3. Prepare the **curriculum** for each program (Admin → Curriculum). Import the plan of study (.docx) or the registration forms (.xlsx), check them, activate the version and make it the default. A registration form cannot be created without an active curriculum.
4. Decide the first-day settings in section 5 with the offices.

## 3. Deployment (maintenance window)

> On a Linux VPS the steps below are automated by `scripts/deploy_vps.sh` (backups, rehearsal, migrate, restart, automatic code rollback): see `docs/DEPLOY_VPS.md`.

1. Announce the window and stop the application (all workers).
2. **Back up** the database and keep the file off the server:
   ```
   mysqldump --single-transaction --routines --events <db> > pgpc_before_phase9_YYYYMMDD.sql
   ```
   Check that the file is not empty, and that the last line reads `-- Dump completed`.
3. Deploy the code. Keep the existing `.env`; it holds the live secrets and is not part of the package.
4. Install the dependencies: `pip install -r requirements.txt`. **`python-docx` was missing from the uploaded `requirements.txt`**, so Word curriculum import would fail on a fresh server.
5. Migrate:
   ```
   python scripts/migrate.py status
   python scripts/migrate.py apply --backup-done
   python scripts/migrate.py status            # every line must say [applied]
   ```
   If a migration stops halfway (power cut, lost connection), run `apply` again: each step checks whether it is already done.
6. Check:
   ```
   python scripts/audit_data.py      # read-only; no "high" findings expected
   python scripts/smoke_pages.py     # logs in as throwaway accounts, renders every page, removes the accounts
   ```
   `smoke_pages.py` writes briefly (its accounts, and a throwaway program when the database has none). Run it inside the window.
7. Start the application. The start-up log must not contain `pending migration`.
8. Log in once with each role: registrar, cashier, accounting, admin, dean, a student. Open each person's home page.

## 4. Rolling back

**Preferred:** stop the application, restore the backup from step 3.2, and deploy the previous code. This is the only complete rollback once people have entered new data.

**Per migration**, newest first, only while nothing has been recorded in the new tables:
```
python scripts/migrate.py rollback 0009_section_archives --backup-done
... down to 0001
```
Each rollback refuses (`Refusing: these tables contain data …`) when it would delete records:
- 0001: uploaded enrollment documents exist;
- 0002: a document larger than 64 KB exists (narrowing would truncate it);
- 0003–0009: curricula, forms, assessments, check-ins, numbers, holds or archives exist.

Do not use `--force` unless you have exported those tables and know why.

> `full.sql` starts with `CREATE DATABASE pgpc_db; USE pgpc_db`. It is for **new installations only**. Never run it on a server where `pgpc_db` holds live data.

## 5. First-day settings

| Who | Where | Setting | Default |
|---|---|---|---|
| Accounting | Accounting → Enrollment Assessments → *Enrollment payment policy* | What the registrar needs from Accounting before check-in: Accounting clearance / full payment / any payment / minimum down payment. Also whether only *verified* payments count. | Accounting clearance, verified payments only |
| Admin | Admin → Enrollment Checklist | The checklist lines, who approves each one, required or optional, new or existing students. | Registration form finalized, documents reviewed, Accounting (required). Dean and President exist but are off. |
| Admin | Admin → Control Numbers → *Set the next number* | The first PGPC-YY-NNNN number of the school year (e.g. 1434 to continue a paper register). | 0001 |
| Admin | Admin → Control Numbers → *Issue their numbers* | Numbers for students checked in before this version (appears only when there are any). | — |
| Registrar | Admin → Grade Release | Release each term's grades when they are checked. New terms start **not released**. | Existing terms released |
| Admin | Admin → Grade Release → *Unpaid balance* | Withhold grades while the term's assessment has a balance. | Off |
| Registrar / Admin | Manage Sections / Section hub | Archive sections that are no longer used; only unused sections can be deleted. | — |

## 6. Who can do what

| Function | Registrar | Admin | Cashier | Accounting | Dean | Student |
|---|---|---|---|---|---|---|
| Curriculum versions, import, activate | ✓ | ✓ | | | | |
| Registration form: prepare, finalize, reopen | ✓ | ✓ | | | | view own (finalized) |
| Record payment; reverse own same-day unverified payment | | | ✓ | | | |
| Verify payments (not their own); reverse any (with reason); re-apply fees | | | | ✓ | | |
| Payment policy | | ✓ | | ✓ | | |
| Approve "documents reviewed" | ✓ | ✓ | | | | |
| Give / withdraw accounting clearance | | ✓ | | ✓ | | |
| Check in / undo check-in (with reason) | ✓ | ✓ | | | | |
| Checklist settings, control-number counter, backfill, unpaid-balance rule | | ✓ | | | | |
| Grade release / withhold, student holds | ✓ | ✓ | | | | sees released grades |
| Archive / restore / delete sections | ✓ | ✓ | | | ✓ (hub) | |

The checks are on the server, and they also cover direct POSTs to every route. The phase 9 sweep (`tests/test_phase9_permissions.py`) calls all 39 POST routes and 14 pages of the new modules as an anonymous visitor, a student and an unrelated staff role.

## 7. Where to look when something is questioned

| Question | Table |
|---|---|
| Who approved, checked in, undid a check-in, issued a control number, released/withheld grades, placed/lifted a hold, archived/deleted a section? | `enrollment_audit_log` |
| Who generated an assessment, recorded/verified/reversed a payment, or changed the payment policy? | `finance_audit_log` |
| What did the checklist look like at check-in? | `enrollment_checkins.checklist_snapshot` (JSON) |
| Changes to a registration form | `registration_form_changes` |
| Curriculum changes | `curriculum_audit_log` |

## 8. Routine checks

- **Weekly**: `python scripts/audit_data.py` (read-only). Investigate any *high* finding.
- **Before each enrollment period**:
  - fee rules for the new term;
  - an active default curriculum per program;
  - the payment policy;
  - the checklist;
  - the control-number counter of the new school year.
- **After grade encoding**: release the term on *Grade Release*.


## 9. 2026-11 audit additions

- **Backups**: *System &rarr; Backup & Restore* now offers *SQL only* and *Complete (SQL + files)*. Restores are validated, need the administrator password and the word RESTORE, and take an automatic backup first. Details: `docs/BACKUP_RESTORE.md`.
- **Submit-time fees are off by default.** Fees are charged from the finalized registration form only. To bring back the old behaviour (charge the fee rules when the student submits the enrollment form) an administrator can set `system_settings.legacy_fees_on_enrollment_submit = '1'`; this is not recommended.
- **Unit tests without a database**: `python -m pytest tests_unit -q` (70 tests; 120 after round 2). The MySQL suite is unchanged: `DB_NAME=pgpc_test python -m pytest tests -q`.
- **Data checks**: `python scripts/audit_data.py --details` now also lists duplicate valid down payments (D19), duplicate O.R. numbers (D20), orphan reversal entries (D21), existing students on *Passed* (D22), students in a section of another year level (D23) and sections whose name and year level disagree (D24).

## 10. 2026-11 audit, round 2

**Deploy order** (maintenance window, same as section 3):

1. Take a complete backup (*System → Backup & Restore → Complete*) or `mysqldump --single-transaction --routines`.
2. Copy the new code.
3. `python scripts/migrate.py status` – migration **0013_round2_messages_indexes** is pending.
4. `python scripts/migrate.py apply --backup-done`. It only ADDS nullable columns and indexes (application_messages: sender_user_id, edited_at, deleted_at, deleted_by; announcements: category, is_important; seven indexes). No row is changed or deleted. On a large `applicants` table the two new indexes take a few seconds.
5. Restart the application (counters are cached for 15 s per worker; a restart clears them).
6. Optional, Registrar: `python scripts/subject_duplicates.py` lists duplicate subject spellings, unlinked curriculum subjects and duplicate grade rows. It changes nothing. `--link --backup-done` only fills `curriculum_subjects.subject_id` where it is empty and there is exactly one candidate (audited).

The application keeps working before step 4: message edit/delete answer "needs database migration 0013", and announcements show without category/highlight.

**Rollback**: `python scripts/migrate.py rollback 0013_round2_messages_indexes --backup-done`. It refuses while any message was edited or deleted (that history would be lost) – restore the backup instead in that case.

**What staff will notice**

- Registrar sidebar: separate *Registration Forms*, *Enrollment Check-in*, *Control Numbers*, *Grade Release* entries with counters on every page (0 is shown). *Statement of Account* is no longer in the Registrar menu (Accounting and administrators keep it).
- Section filters list each section once as "PROGRAM 1A" and only for the chosen program/year level.
- *Manage Sections → Update Capacity of Several Sections*: preview, then confirm. Sections that already hold more students than the new capacity must be resolved (leave as is / set to students held) before anything changes.
- Messages can be edited for 15 minutes and deleted (soft delete). The old text stays in `enrollment_audit_log` (actions `message_edit`, `message_delete`).
- Receipts no longer print the college header/logo; the O.R. number is a new field in the Receipt Designer (place it once and save).
- Students who are still *Enrolling* see only the enrollment payment (required / paid / verification / remaining). After check-in they see the full statement with "Less: Enrollment Payment".
- New passwords need 8 characters; existing shorter passwords still log in.

## 10b. Round 2026-12-D (admin tools) - migrations 0024-0028

| Migration | What it does | Notes |
|---|---|---|
| `0021_tuition_unit_rates` .. `0023_down_payment_checklist_line` | round 2026-12-C (see `docs/DEPLOY_VPS.md` 4b) | |
| `0024_form_field_settings` | Form Settings: show/hide, required/optional, editable switch of every admission / enrollment field, section and upload; seeded with today's behaviour. `system_settings.admission_form_editable` / `enrollment_form_editable` = `1`. | New table + INSERT IGNORE. Rollback refuses once an administrator changed a switch. |
| `0025_student_assistants` | Student Assistants per term (no enrollment down payment). | New table. |
| `0026_address_psgc` | PSGC address (region / province / city / barangay names and codes) per application. The old `permanent_address_*` columns are still written. | New table. |
| `0027_deleted_student_archive` | JSON archive of every row of a deleted student. | New table. |
| `0028_regform_post_checkin_flag` | "REGFORM changed after check-in" flag with units / assessment before and after. | New table. |

Rehearse: `python scripts/rehearse_migrations.py --source <prod_db> --rollback` (must end `RESULT: PASSED`), then
`python scripts/check_garciano_parity.py` on the same copy (must end `RESULT: PASSED`: no student changes
Garciano / Non-Garciano group). Apply: `python scripts/migrate.py apply --backup-done`.

Before the migrations the application still starts and every page works with today's behaviour
(the new tables are checked with `website/schema_guard.py` before they are read): Form Settings shows the
defaults, nobody is a Student Assistant, addresses use the typed text, and reopening a form after check-in
asks for migration 0028.

**Who can do what (new)**

| Function | Admin / superadmin | Registrar | Accounting | Cashier | Dean | OSA / Guidance | Student |
|---|---|---|---|---|---|---|---|
| Form Settings - Admission form, admission uploads | ✓ | | | | | | |
| Form Settings - Enrollment form, enrollment uploads | ✓ | ✓ | | | | | |
| Irregular Students Masterlist (screen, print, Excel) | ✓ | ✓ | | | view | | |
| Edit student information and Student ID | ✓ | ✓ | | | | | |
| Section transfer | ✓ | ✓ | | | | | |
| Reopen a finalized REGFORM (also after check-in) | ✓ | ✓ | | | | | |
| Tag / untag Student Assistant | ✓ | | ✓ | view | | | |
| Garciano / Non-Garciano filter (SOA, records) | ✓ | | ✓ | ✓ | | | |
| Delete a student | ✓ | | | | | | |

**Where to look (new)**

| Question | Table / action |
|---|---|
| Who changed a student's name, address, ... (old -> new)? | `enrollment_audit_log` action `student_info_edit` |
| Who changed a Student ID, why? | `enrollment_audit_log` action `student_id_change` |
| Who moved a student to another section? | `enrollment_audit_log` `section_transfer` and `registration_form_changes` `section_transfer` |
| Who changed the Form Settings? | `enrollment_audit_log` action `form_settings` |
| Who tagged / untagged a Student Assistant? | `finance_audit_log` `student_assistant_tag` / `student_assistant_untag` |
| REGFORM reopened after check-in, re-assessment difference | `regform_post_checkin_changes`, `registration_form_changes` `reopen_after_checkin`, `finance_audit_log` `regform_reassessment` |
| Who deleted a student, and what was deleted? | `deleted_student_archive` (JSON of every row) and `enrollment_audit_log` `student_deleted` |

**Day one checks**: Admin opens *Form Settings* (nothing should differ from the old forms); Accounting tags
the term's Student Assistants; Registrar opens *Irregular Students*; every office presses Ctrl+F5 once.

## 10c. Round 2026-12-H - migrations 0033-0038

Deployment: `docs/DEPLOY_2026-12_H.md`. Report: `docs/REPORT_2026-12_H.md`. Guides for staff: `docs/guides_2026-12_H/`.

| Migration | What it does |
|---|---|
| `0033_status_snapshots` | State of a student before Dropped / Not Enrolled, for Undo. |
| `0034_academic_term_dates` | Start and end date of each term. |
| `0035_grade_terms` | The term of class scores and perfect scores. Links old rows only where the schedule leaves no doubt. |
| `0036_grading_formulas` | Versions of the grading formula; version 1 is the old formula. |
| `0037_grade_submission` | Submission window, extensions, submitted classes. |
| `0038_section_assignment_snapshots` | Registration form and "permanent" mark before Equalize / Shuffle, for Undo. |

| Question | Where to look |
|---|---|
| Who dropped a student, why, who undid it? | `status_snapshots`; `enrollment_audit_log` `status_close`, `status_undo` |
| What did a student change after Enrolling? | `enrollment_audit_log` `student_edit_application`, `student_edit_enrollment`, `student_upload_document` (before and after) |
| Who changed a student switch or a feature flag? | `enrollment_audit_log` `form_settings`, `feature_flag` |
| Who arranged the sections? | `section_assignment_batches`, `_items`, `_snapshots`; `registration_form_changes` `section_transfer` |
| Did the automatic term change run? | `journalctl -u pgpc-advance-term`; Academic Term page |

## 10d. Round 2026-12-I - migrations 0039-0040

Report and deployment steps: `docs/REPORT_2026-12_I.md`.

| Migration | What it does |
|---|---|
| `0039_grade_edit_audit` | Who corrected a class record from Student Records, why, before and after. |
| `0040_grading_formula_overrides` | Own grading formula of one teacher, and the one a class was submitted with. |

| Question | Where to look |
|---|---|
| Who changed a grade from Student Records? | The student's grade page, Edit history; `grade_edit_audit`; `enrollment_audit_log` `grade_admin_edit` |
| Who gave a teacher an own formula? | Grading Formula page, choose the teacher; `enrollment_audit_log` `grading_formula_teacher` |
| Did a teacher import a manipulated file? | `enrollment_audit_log` `grade_import_check` |
| Who edited a registered account? | `enrollment_audit_log` `account_edit`, `account_reset_link` |
| Do the copies of the academic term agree? | `python scripts/check_terms.py` (`--repair` copies the active term again; moves no student) |
| Run every test | `DB_NAME=pgpc_test python scripts/run_all_tests.py` |

## 10e. Round 2026-12-J - migration 0041

Report and deployment steps: `docs/REPORT_2026-12_J.md`.

| Migration | What it does |
|---|---|
| `0041_default_formula_40_based` | The school's 40-based formula becomes the default from the current term. Recalculates draft results of that term. |

| Question | Where to look |
|---|---|
| What was a draft result before 0041? | `formula_default_changes` (old and new results per `grade_id`) |
| Going back to older code? | Roll back 0041 first: older code ignores the base |

## 11. 2026-11 audit, round 3 (no migration)

- Copy the new code and restart. No database change.
- Registration forms print on **8.5 × 13 in (long bond)** paper, portrait, scale 100%. Student's and Registrar's copies are on one sheet; the Payment / Test Permit back page is the second page (add `?permit=0` to the print link to leave it out).
- Accounting must have a **Tuition Fee** rule for each program / year / semester / residency: the cashier cannot take an enrollment down payment above it (or when none exists).
- If a student cannot be checked in, the review page now prints the reason under *Check in & Enroll*.
