# Report — Enrollment Flow Update + Full QA Pass (2026-12)

## Scope

Features A–H of the 2026-12 enrollment-flow prompt, built in phases (G → D/C → A/B → E → F → H → QA),
each phase gated by `tests_unit` and the related `tests/` files.

| | Feature | Main files |
|---|---|---|
| A | Admission form editable until "Enrolling"; program locked after evaluation; audit + admin notice | `enrollment_status.py`, `auth.py::edit_application_page`, `edit_application.html`, `pending_application.html`, `admin_view_application_layout.html` |
| B | SHS strand "Others" (typed strand stored), one list for three forms | `strands.py`, `_strand_field.html`, `new_student.html`, `admin_new_applicants.html`, `edit_application.html`, `auth.py` (3 save routes) |
| C | Force / Push / Revert to Enrolling needs year level + section (single and bulk, all or nothing) | `sections/placement.py`, `sections/routes.py`, `admin_base.html` (shared modal), `auth.py` (status + bulk routes) |
| D | Returned enrollment → "Eligible for Enrollment", reason shown to the student, seat released, regform reopened | `checkin/service.py::return_enrollment`, `auth.py::admin_enrollment_action`, `views.py`, `pending_application.html` |
| E | Section progression toggle (locked / choose) + pure rule; no silent placement | `sections/progression.py`, `auth.py::submit_re_enrollment`, `re_enrollment_form.html`, `admin_manage_school_year.html`, `admin_enrolling.html` |
| F | Sections → Arrange Students: shuffle, rank by grade, preview → apply → undo, batch log | `sections/arrange.py` (pure), `sections/arrange_service.py`, `templates/sections/arrange.html` |
| G | BUG: Accounting saw no students on Checklist Approvals | `checkin/service.py`, `checkin/routes.py`, `checkin/approvals.html`, `checkin/requirements.html`, `auth.py` (login, user add/edit), `models.py`, `scripts/diagnose_checklist.py` |
| H | Student "Clearance" page + ONE student sidebar partial with a pending badge | `student_clearance.py`, `student_clearance.html`, `_student_sidebar.html` (7 student pages) |

**End-to-end scenario** (`tests/test_zz_enrollment_flow_2026_12.py`, 13 numbered steps, real routes, admin /
registrar / accounting / cashier / students): Nina (new, strand "Others: Home Economics") applies, edits while
Pending, is evaluated, edits while Passed (program change ignored), submits, cannot edit any more; another student
cannot open her edit URL. Omar (new transferee, no grades) is refused Enrolling without a section, forced with
1st Year + 1A, returned by the registrar, sees the reason, re-submits. Bulk force with mixed programs and over
capacity are refused with nothing changed. Admin adds an Accounting line; Accounting sees both students and
approves; cashier takes the down payments; registrar finalizes, checks in (permanent ID + control number).
Clearance follows pending → approved → revoked (reason, no staff name) → re-approved. T1→T2 rollover: locked Quinn
2A→2A; choose Rhea sees only 2A/2B/2C, tampered 3A / other-program section refused. T2→T3: Quinn 2A→3A, Paolo
1A→2A, Rhea (2B, no 3B) flagged "Needs section" (never placed elsewhere), Sam chooses 3C (3A full). Shuffle of the
six 2nd-years (2/2/2) → undo restores exactly; rank by grade (Nina 1.25 in A, Omar last and flagged) → undo; a
second undo and an undo after a manual move are refused; closing T3 reverts as before.

## Bugs found and fixed

| # | Bug | Root cause | Fix (files) | Regression test |
|---|---|---|---|---|
| 1 | **G — Accounting saw an empty Checklist Approvals page** while students were enrolling | **Confirmed (reproduced on the original code):** (a) the built-in *payment* line assigned to Accounting is approvable only under the "Accounting clearance" policy; under any other policy `approvals_for()` kept only `can_act` lines, so the line was dropped silently and the page said "Nothing is waiting for your approval"; (b) `users.role` typed as e.g. `'Accounting '` went into the session unchanged and every role check (`role in ADMISSION_ROLES`, `actor_role in req.roles`) failed; (c) students who had not yet submitted the enrollment form (`Eligible for Enrollment`) were never listed, so Accounting could not pre-clear anyone; (d) the empty page never said why. The other hypotheses (manual line + Enrolling student; sidebar link; `is_active`/`sort_order`) were checked and work — the first two G tests pass on the original code. **Which cause hit production must be read from `python scripts/diagnose_checklist.py` on the live database** (it prints the policy, every line with raw `approver_roles`/`applies_to`/active, the status counts, and the exact role string each staff login gets). | `checkin/service.py` (`norm_role`, `mine` vs `can_act`, read-only "Auto" lines, `include_eligible`, `approvals_empty_reasons`, `line_notice`), `models.py` (roles lower-case), `checkin/routes.py`, `checkin/approvals.html`, `checkin/_filters.html`, `checkin/requirements.html` (warning + applies-to/active summary), `auth.py` (login + user add/edit store/compare lower-case) | `tests/test_2026_12_accounting_checklist_visibility.py` — 6 of 8 tests fail on the original code (minimum-policy auto line, settings warning, capitalised role, pre-clear Eligible, applies-to empty state, no-line empty state) |
| 2 | **D — "Reject" kept the student in the queue** | `admin_enrollment_action` set the status back to `Enrolling`; the JS confirmation even said "Dropped / Not Enrolled" | `checkin/service.py::return_enrollment` (one transaction: status, reason, `enrollment_returns` row, seat released, regform reopened via `registration.service.reopen`, audit); route + JS text | `test_2026_12_enrollment_flow_cd.py::test_reject_returns_student_to_eligible_and_keeps_history` |
| 3 | Once D returns students to `Eligible`, a returned continuing student who re-submitted would **advance a second year level** (found while wiring D + E) | `_re_enrollment_plan` treated only `Enrolling` as "already placed in this term"; the form page had the same check | `auth.py::_re_enrollment_plan`, `views.py::enrollment_form_page` also accept `Eligible for Enrollment` with the active term's year/semester | `test_2026_12_enrollment_flow_e.py::test_returned_student_resubmits_without_advancing_again` |
| 4 | **E — progression silently put a student in "the first section with space"** when 2A → 3A did not exist | fallback `_assign_section_automatically` in `submit_re_enrollment` | `sections/progression.py` + `auth.py::_re_enrollment_section_plan`; the progression path no longer calls the fallback | `test_2026_12_enrollment_flow_e.py::test_locked_next_school_year_moves_up_and_missing_target_is_flagged` |
| 5 | **Race: two staff (or two students) could take the last seat of a section** | under REPEATABLE READ a plain `SELECT COUNT(*)` returns the transaction's snapshot (taken at its first read, before the other request committed), even after `SELECT … FOR UPDATE` on the section | every capacity decision now counts seats with a **locking read** (`LOCK IN SHARE MODE`) after locking the section rows: `placement.seat_counts(lock=True)`, `progression.sections_with_seats(lock=True)`, `arrange_service.scope(lock=True)` | `test_2026_12_enrollment_flow_qa.py::test_concurrent_force_enrolling_last_seat_one_wins` (failed before the fix: both got the seat), `…_choose_last_seat_at_re_enrollment_one_wins`, `…_shuffle_apply_one_wins` |
| 6 | There was **no "Edit Application" button** at all (the edit page was reachable only by URL) | — | button on the status page, shown by the same helper the route uses | `test_2026_12_enrollment_flow_ab.py::test_student_can_edit_until_enrolling` |
| 7 | The student edit route set every field missing from the POST to NULL | it looped over the full field list | only fields present in the POST are written (program never, once locked) | `test_2026_12_enrollment_flow_ab.py::test_program_is_locked_after_evaluation_and_change_is_ignored` |

## Assumptions and decisions

* **G — Eligible pre-clearance:** Accounting (and every office) can tick **Include not-yet-submitted** on
  Checklist Approvals to list `Eligible for Enrollment` students *with a student account* for the active term.
  Approvals are stored per student + term, so they are kept when the student later submits (tested).
* **G — role strings** are compared lower-case and trimmed everywhere; logins, new users and edited users store
  them lower-case. Existing rows are not rewritten (the login normalises them); the diagnose script flags them.
* **A — editable statuses:** `Pending, In Review, Approved, Scheduled, Passed, Eligible for Enrollment`.
  Program locked from `Approved` on. The audit row (`enrollment_audit_log`, action `student_edit_application`)
  lists changed field **names** only (files as `photo` / `shs_card_file`, never contents). The admin notice shows
  the latest edit made after `In Review`. The separate photo-update route keeps its existing rule (owner only,
  any status) — it is the profile photo.
* **B — strand rule:** "Others" text is trimmed, inner spaces collapsed, 1–100 characters, must contain a letter or
  digit, and may only use letters, digits, spaces and `. , - & / ( ) '` (so markup is refused, not just escaped).
  Typing a listed strand under Others stores the listed code. Old free-text values are pre-selected as Others.
* **C — seats:** a seat = an applicant in the section with status `Enrolling` or `Enrolled`.
  `sections.current_students` is recomputed from that count for every section a change touches. The expected
  year in the modal comes from `_re_enrollment_plan` for `Eligible` students, else the stored year, else 1st Year.
  A student already checked in for the active term is refused ("undo the check-in first").
* **D — regform:** a finalized registration form of the term is **reopened** on return (the automatic `regform`
  line then needs a new finalize). Checklist approvals are kept. The student sees the reason only while they are
  `Eligible` in that same term. `student_enrollment_records.enrollment_status` becomes `Eligible for Enrollment`.
* **E — default mode** is `locked`. A choose-mode student finding **no** section with seats is submitted without
  a section ("Needs section") rather than refused — same as a missing locked target. Same-term re-submissions keep
  the section (locked) or may switch to another valid one (choose).
* **F — grading scale:** `student_grades.grade` is the PH scale (1.00 best; faculty honors use `gwa <= 1.25`), so
  "rank by grade" sorts **ascending**; if any GWA is above 5 the data is treated as percentages and sorted
  descending (the preview states which scale was used). GWA = the grade module's own term computation
  (`auth._prepare_print_transcript`, unit-weighted, numeric grades > 0) of the most recent term **before** the
  active one. Students without grades go last (alphabetical) and are flagged "No grade".
* **F — who is arranged:** program + year level *for the active term* (`Enrolling` for this term, or `Eligible`
  whose next level is that year), with a student account, not checked in, and without a finalized regform unless
  "Include students with a finalized registration form" is ticked (then the form is reopened → block section →
  finalized again through `registration/service.py`; the assessment, generated at check-in, is untouched).
  A batch that re-finalized forms cannot be undone (the undo guard refuses finalized forms) — reopen them manually.
* **F — apply safety:** the preview carries a fingerprint (students, sections, capacities, latest batch, method,
  seed). Apply recomputes it with the rows locked and refuses if anything changed — this also makes a double click
  or a second staff member's apply fail cleanly ("changed since your preview").
* **H — Clearance** never shows staff names, approval notes or "by …" fragments. The sidebar badge counts required,
  active **office** (manual) lines not yet approved for the active term (one cheap query); automatic lines are not
  counted.

### Exceptions documented (Feature C §4)

Paths that still set `Enrolling` without the modal, by design:
* `admin_add_application_by_admin_action` for an *old* student creates a new application directly as `Enrolling`
  (no previous section to keep; the registrar assigns it on the registration form).
* `undo_check_in` returns a student to `Enrolling` and keeps the section that was checked in.
* Student self-service submissions (`submit_enrollment`, `submit_re_enrollment`) are not staff screens; new
  students keep the existing first-section-with-space placement (`_assign_section_automatically`), which is
  still also used by `check_in` when a student reaches check-in with no section at all.

### Kept as today (Feature E edge cases)

* 4th year → next school year: the year stays 4 (`_calculate_next_term` flags graduating); no new rule.
* Summer / midyear terms: the year from `_re_enrollment_plan` is used; the section rule applies to that year.
* Irregular students: whatever `_re_enrollment_plan` returns; only the section is planned.

## Migrations added

| Id | Change |
|---|---|
| `0019_enrollment_returns` | new table `enrollment_returns` (one row per returned enrollment) |
| `0020_section_assignment_batches` | new tables `section_assignment_batches`, `section_assignment_batch_items` |

New tables only (no column added to `applicants`, no existing row changed). Verified on a database rebuilt from
`tests/fixtures/baseline_full_pre_phase1.sql`: `migrate.py status` lists both as pending, `apply --backup-done`
creates them, a second `apply` prints "Nothing to apply". The new setting `section_progression_mode` lives in
`system_settings` (no migration; missing = `locked`).

**Deploy** (as `docs/DEPLOY_VPS.md`): `bash ~/deploy_vps.sh --check <zip>` → fix warnings → `bash ~/deploy_vps.sh <zip>`
(backup of DB + code, then `python scripts/migrate.py apply --backup-done`, restart). Afterwards: run
`python scripts/diagnose_checklist.py` once and keep its output (confirms which G cause applied), set the
progression toggle on **Manage Academic Term**, and press Ctrl+F5 in the browser.

## Test results

| Suite | Before | After |
|---|---|---|
| `tests_unit/` | 146 passed | **224 passed** |
| `tests/` (MariaDB 10.11, `DB_NAME=pgpc_test`) | 390 passed, 7 skipped, 1 xfailed | **516 passed**, 7 skipped, 1 xfailed — **0 failed** |
| `scripts/smoke_pages.py` (extended) | — | all pages rendered, incl. 20 new enrollment-flow checks |

New test files: `tests_unit/test_enrollment_flow_rules.py`, `test_strands.py`, `test_section_progression.py`,
`test_section_arrange.py`, `test_student_clearance.py`; `tests/test_2026_12_accounting_checklist_visibility.py`,
`test_2026_12_enrollment_flow_ab.py`, `_cd.py`, `_e.py`, `test_2026_12_section_arrange.py`,
`test_2026_12_student_clearance.py`, `test_2026_12_enrollment_flow_qa.py` (role matrix for 9 roles incl.
anonymous, CSRF on every new POST, concurrency, double submit, archived section between preview and apply,
strand input, "Second Year", no active term), `test_zz_enrollment_flow_2026_12.py`; new pages added to
`tests/test_route_crawl.py`.

One existing assertion was updated for the new wording required by G step 4:
`test_followup_ui.py` now expects "No checklist line is assigned to Cashier".

## Manual browser checklist (desktop + 375 px mobile)

- [ ] Eligible list: row **Push to Enrolling** and bulk **Force to Enrolling** open the modal; year pre-selected; section list shows `2A — 37/40`; full sections disabled; confirm disabled until both chosen; mixed programs show the error.
- [ ] Dropped / Not Enrolled / Enrolled lists: **Revert to Enrolling** opens the same modal.
- [ ] Enrollment review: **Reject** text says the student returns to Eligible; student status page shows the amber "returned" box.
- [ ] Manage Academic Term: progression toggle (two radio cards) saves and shows the flash.
- [ ] Re-enrollment form: locked shows the section read-only; choose shows the dropdown; changing the program loads the new program's 1st-year sections; missing target shows "not available yet".
- [ ] Enrolling list: "Needs section" badge; Section filter "Needs section (unassigned)".
- [ ] Sections → Arrange Students: scope, left-out list, preview table (GWA / No grade), apply button disables after click, history with Undo only on the latest batch.
- [ ] Checklist Approvals as Accounting: "Include not-yet-submitted", read-only "Auto —" badges, empty-state reasons.
- [ ] Enrollment Checklist settings: amber warning on the payment line when the policy is not clearance.
- [ ] New application / admin add / edit application: strand "Others" shows and hides the text box (cleared when hidden).
- [ ] Student pages (Dashboard, Clearance, Statement, Payment history, Grades, Downloads, Messenger, Change password): same sidebar, right item highlighted, Clearance badge, mobile menu opens/closes.
- [ ] Clearance: summary, progress bar, badges, reasons, "what to do" lines.

## Known limitations / follow-ups

* Older screens (`_assign_section_automatically`, the student "change section" page, the bulk capacity page)
  still count **every** applicant whose `section_id` matches when checking capacity. They can only over-count
  (never over-fill); aligning them to the Enrolling/Enrolled seat rule is a follow-up.
* `sections.current_students` is a cache recomputed by the new code paths only; screens that read capacity keep
  computing it live.
* Under "Accounting clearance" **with** an Accounting down-payment rule, `finance.check_policy` decides the payment
  line from the payments, so an Accounting clearance click does not mark it met (pre-existing 2026-12 rule; out of
  scope, noted while diagnosing G).
* The Clearance badge counts office (manual) lines only; automatic lines show on the page itself.
* Browser checks above were not run in a real browser here (no browser in the build environment); the pages are
  covered by render tests, the route crawl and the smoke script.
