# Report: Round 2026-12-D, admin tools and full QA

Branch `round-2026-12-D-admin-tools`, from `main` (`bb8f53a`). Five commits:

| Commit | Content |
|---|---|
| `c89c0c8` Baseline | Your uncommitted working-tree changes as received: the student-ID edit audit and the curriculum pages. Line endings were normalised to the repository's. `reset.txt` and the three untracked `scripts/reset_*` / `fix_public_administration.sql` files are **not** committed. |
| `db00332` | Migrations 0024-0028, the shared helpers and the backend of F2, F3, F4, F8, F10, F11 and F12. Also F7 auto-search. |
| `7a3dfbb` | Student forms: F1 (form settings), F9 (PSGC address), F5 (floating labels) and F6 (password match). SA and post-check-in badges. |
| `ecf057d` | Tests, QA tooling and docs, plus the fixes found in the self-review. |
| last | Line endings kept as in the repository. Content is unchanged. |

> **Read this first: what was and was not executed.** The workspace this round was built in has
> **no MySQL/MariaDB server**.
>
> **Executed here, all green:**
> - the DB-free unit suite (`tests_unit`: **258 passed**: 224 existing + 34 new);
> - every template compiles (0 errors);
> - a Chromium run of the student forms (`scripts/qa_browser_forms.py`: **80/80 checks passed** at 360, 768 and 1366 px).
>
> **Written but NOT run here, because each needs a database:**
> - the MySQL suite (`tests/`, including the new `tests/test_2026_12_d_admin_tools.py`);
> - the authorization sweep;
> - `rehearse_migrations.py`;
> - `check_garciano_parity.py`;
> - `smoke_pages.py` / `audit_data.py`.
>
> They must be run on your test machine and on a production copy before deploying (section 8).
> Until then the *Definition of done* is **not met**: this report marks those cases **NOT RUN**, never PASS.

## 1. Features and files

| # | Feature | Main files |
|---|---|---|
| F1 | **Form Settings** (Admin; Registrar: Enrollment form and its uploads). Show/hide and required/optional for every field, section and upload. "Editable when editing" per field. Editing ON/OFF per form. The existing *admission open* switches are on the same page. The server reads the same settings: a hidden field is never required and a posted value is **ignored**; a hidden NOT NULL column gets `N/A` / `''`. *Core* fields (name, date of birth, program, e-mail, mobile, permanent address) cannot be hidden. | `website/form_settings.py`, `admin_tools/routes.py`, `templates/admin_tools/form_settings.html`, `_form_settings.html`, `static/js/form_settings.js`, `auth.py` (`submit_application`, `edit_application_page`, `submit_enrollment`), `new_student.html`, `edit_application.html`, `enrollment_form.html` |
| F2 | **Irregular Students Masterlist**: filters by term, program, year, home section, reg-form status and search. Print (A4 landscape, college header) and Excel. Live data. Dean read-only. | `admin_tools/irregular.py`, `templates/admin_tools/irregular_masterlist*.html` |
| F3 | **Edit Student** (all fields + Student ID, any status). The ID is written to `applicants.old_student_id` (every application of the student; `control_number` too when it mirrors the ID) and `student_users.old_student_id` in one transaction, under the same row lock the ID generator uses. It must be unique in both tables and needs a reason. Everything else keys students by integer ids, so all pages read the new value live. Logins use the e-mail. | `admin_tools/student_edit.py`, `edit_student.html`; buttons on the application view, the regform, the section masterlist and the irregular list |
| F4 | **Section transfer**. Enforces capacity (locked count), active / not archived, and the year/program rule (override with a reason). A reason is always required (also covers *permanent* sections). On a finalized form: block-following lines move (or all / none), schedules are re-read, and the move is logged as a regform change. | `admin_tools/section_transfer.py`, `transfer_section.html` |
| F5 | **Floating labels** on every student form. The CSS handles focus and typed values; the JS handles select, date, autofill, restored drafts and server values. The script turns `sr-only` / placeholder-only labels into real `<label for>`. Names are unchanged. | `static/css/floating_labels.css`, `static/js/floating_labels.js`, `base.html` |
| F6 | **Live password match** (create account, reset, change). It updates on every keystroke in either field, colours the border, blocks submit while the fields differ and shows the live length rule. The server check is unchanged. | `static/js/password_match.js` |
| F7 | **Search as you type**: 300 ms debounce, 2+ characters or empty, the previous request aborted, the URL updated, Enter still works. Pages: Statements, Pending Down Payments, Student Assistants, Discounts, Daily Collections, Enrollment Assessments and the Irregular list. Student Records already filtered as you type. | `static/js/auto_search.js` (+ `data-auto-search` hooks) |
| F8 | **Student Assistants** per term, tagged by Student ID. The required down payment is 0 (`source = student_assistant`). The payment policy is met. The Down Payment line shows *Waived (SA)*. The student is not in Pending DP. **Tuition and fees are still assessed.** "SA" badge on Accounting, Cashier, SOA, regform, check-in and enrollment review. Audited; untag keeps the history. | `finance/student_assistants.py`, `finance/service.py`, `finance/student_assistants.html`, `_student_badges.html` |
| F9 | **Region → Province → City/Municipality → Barangay** from the bundled PSGC JSON (85 files, 1.4 MB, no runtime download). NCR uses one "Metro Manila". The server re-validates every code. Typed text must be a real PSGC city. The old `permanent_address_*` columns are still written in the old format, and codes go to `applicant_addresses`. Old typed addresses are matched and pre-selected; when they can't be matched, the old value is shown. **One** Garciano helper replaces the 5 text tests. | `website/psgc.py`, `website/garciano.py`, `_psgc_address.html`, `static/js/psgc_address.js`, `static/psgc/`, `scripts/build_psgc_json.py`, `scripts/check_garciano_parity.py` |
| F10 | **Delete student** (admin/superadmin). Preview counts per table. Typed ID or name plus a reason; a second confirmation when there are payments, O.R. or control numbers. A JSON archive is written first, in the same transaction. The deletion follows the order of `scripts/delete_one_student.sql` (+ the new tables). Counters are never touched. | `admin_tools/delete_student.py`, `delete_student.html` |
| F11 | **Reopen after check-in** (Admin/Registrar, reason). Flags *REGFORM changed after check-in*. Payments, receipts, control number and check-in stay. Re-finalize re-assesses with the existing logic and records the difference (`regform_reassessment`) in `finance_audit_log`. | `registration/service.py`, `registration/routes.py`, `registration/form.html` |
| F12 | **Garciano / Non-Garciano** filter on the SOA list, print and CSV, and on Student Records + its Excel. It uses the single helper. | `finance/statement.py`, `finance/routes.py`, `_statement_filters.html`, `student_records.html`, `auth.py` |

Also fixed: `_generate_student_id` now **skips numbers already held** (a hand-typed ID can no longer be issued
again to a new student).

## 2. Migrations (new tables only)

`0024_form_field_settings`, `0025_student_assistants`, `0026_address_psgc`, `0027_deleted_student_archive`, `0028_regform_post_checkin_flag`.
No existing table gains a column (P1-03 respected); no existing row is changed. 0024 adds two `system_settings`
rows (`admission_form_editable`, `enrollment_form_editable` = `1`, INSERT IGNORE). Every new read checks
`website/schema_guard.py` first, so **before** the migrations the app runs with today's behaviour. Details and
rollback: `docs/RUNBOOK.md` §10b, `docs/DEPLOY_VPS.md` §4c.

## 3. Assumptions

1. **SA is per term and waives only the enrollment down payment.** Tuition and other fees are still assessed and shown on the SOA. A tagged SA also meets the payment line of the checklist under every policy, including *Accounting clearance*: the tag is Accounting's own decision.
2. **Core fields cannot be hidden**: name, date of birth, program, e-mail, mobile and permanent address. The system needs them for the student ID, the login, the Garciano rate and contact.
3. **Admission documents stay optional for existing students.** This is the 2026-11 rule. *Required* on SHS diploma, card and birth certificate means "required for new students".
4. The enrollment form's inventory field **Complete Address** stays free text. It is the inventory's own address line, pre-filled from the validated permanent address.
5. A **reason is always required** for a section transfer. This also covers the *permanent section* warning.
6. **Deleted student's own audit rows** are removed with the student, as `delete_one_student.sql` does. They are kept in the JSON archive, and the deletion itself is logged (`student_deleted`).
7. **PSGC edition**: the newest data reachable here was the open PSGC-derived dataset (April 2021). Update it with `scripts/build_psgc_json.py --psa <official xlsx>` (README in `static/psgc/`).

## 4. Migration rehearsal and row counts

**NOT RUN**: there is no database here. Command for your production copy:
```
python scripts/rehearse_migrations.py --source pgpc_db --rollback     # expect RESULT: PASSED
python scripts/check_garciano_parity.py                               # expect RESULT: PASSED
python scripts/audit_data.py                                          # no new high finding
```
What to expect:
- every existing table keeps its row count;
- `system_settings` grows by at most 2 (listed in `adds_rows`);
- five new tables appear.

The new test `test_migrations_rerun_is_a_noop` checks idempotency, and `test_app_pages_work_before_and_after_migrations_0024_0028` checks the app before and after the migrations.

## 5. QA table

Status:
- **PASS**: executed here and passed.
- **NOT RUN**: needs MySQL; the test is written (file / name given).
- **MANUAL**: a scripted walkthrough for the school's test server.

### 6.1 Regression
| ID | Steps | Expected | Actual | Status |
|---|---|---|---|---|
| R-1 | `pytest tests_unit -q` | all pass | 258 passed (224 old + 34 new) | PASS |
| R-2 | Compile every Jinja template | 0 errors | 0 errors | PASS |
| R-3 | `pytest tests -q` (MySQL) | all pass | — | NOT RUN |
| R-4 | `PGPC_AUTHZ_SWEEP=1 pytest tests/test_audit_r4_authz_sweep.py` (+ new `test_2026_12_d_routes_are_swept`) | pass | — | NOT RUN |
| R-5 | `tests/test_route_crawl.py`, `scripts/smoke_pages.py` (new GET pages for every role) | no 500 | — | NOT RUN |
| R-6 | App before/after 0024-0028 (`test_app_pages_work_before_and_after_migrations_0024_0028`) | 200 both | — | NOT RUN |
| R-7 | Unit: new migrations only CREATE / INSERT IGNORE; seed = today's behaviour | yes | yes | PASS |
| R-8 | Unit: nothing new mapped on `applicants` / `registration_forms` | none | none | PASS |

### 6.2 Role by role (new features)
| ID | Steps | Expected | Actual | Status |
|---|---|---|---|---|
| RO-1 | Anonymous / student / OSA / guidance / cashier GET and POST every new admin route (unit, no DB) | redirect, nothing changes | 302 for all | PASS |
| RO-2 | Same with real rows (`test_new_post_routes_change_nothing_without_the_role`) | no table changes | — | NOT RUN |
| RO-3 | Registrar posts the *Admission* tab of Form Settings | ignored; Enrollment tab works | — | NOT RUN (`test_f1_registrar_only_enrollment_form`) |
| RO-4 | Cashier tags an SA | refused | — | NOT RUN (`test_f8_...`) |
| RO-5 | Registrar deletes a student | refused | — | NOT RUN (`test_f10_...`) |
| RO-6 | Cashier / student reopen a regform | refused | — | NOT RUN (`test_f11_...`) |
| RO-7 | Dean opens Irregular list (read-only, no edit links); cashier refused | 200 / 302 | — | NOT RUN (`test_f2_...`) |
| RO-8 | CSRF missing on a new POST | refused | — | NOT RUN (`test_csrf_required_on_new_routes`); unit: no new view is CSRF-exempt: PASS |
| RO-9 | Each role: login, every sidebar page (admin, registrar, accounting, cashier, OSA, guidance, student) | all open | — | MANUAL (§8 day-one list) |

### 6.3 End-to-end flows
| ID | Steps | Expected | Status |
|---|---|---|---|
| E-1 | New freshman (regular) full flow | as before; appears on masterlist | NOT RUN (existing `test_phase9_acceptance`, `test_zz_lifecycle_e2e`; the admission route now goes through F1/F9) |
| E-2 | Continuing student re-enrollment | as before | NOT RUN (existing suites) |
| E-3 | Irregular student appears on Irregular list; regular does not; term filter | yes | NOT RUN (`test_f2_irregular_masterlist`) |
| E-4 | SA zero down payment → check-in OK; non-SA blocked; badge on 5 screens; untag audited | yes | NOT RUN (`test_f8_sa_enrolls_with_zero_down_payment_non_sa_blocked`) |
| E-5 | Garciano vs Non-Garciano rate and SOA filter; totals add up; print/CSV filtered | yes | NOT RUN (`test_f12_garciano_filter_totals_add_up`) |
| E-6 | Finalize → check-in → partial payment → reopen → drop subject → re-finalize: units 8→6, tuition ₱2,400→₱1,800, adjustment −₱600 audited, payments identical, flag resolved, history shows reopen + finalize | yes | NOT RUN (`test_f11_reopen_after_checkin_reassesses_and_keeps_payments`) |
| E-6b | Same flow + transfer section + edit name/ID → masterlist, regform print, SOA show new values | yes | NOT RUN (`test_f3_edit_name_and_id_everywhere`, `test_f4_transfer_on_a_finalized_form`) |
| E-7 | Delete with payments: preview warning, 2nd confirmation, archive, gone from SOA search, other student intact, counters untouched | yes | NOT RUN (`test_f10_delete_with_payments_...`) |
| E-7b | Forced error after deleting `payments` | every table count unchanged, no archive | NOT RUN (`test_f10_forced_error_mid_delete_changes_nothing`) |

### 6.4 Term changes
| ID | Steps | Expected | Status |
|---|---|---|---|
| T-1 | Change semester / school year in *Academic Term* | new term current; previous data viewable; Irregular list and SA page default to the new term (both default to `is_active`); SA tags of the old term do not apply | MANUAL |
| T-2 | Re-run E-1…E-7 in the new term and new school year | as above | MANUAL |

### 6.5 Forms (browser, `scripts/qa_browser_forms.py`, Chromium at 360 / 768 / 1366 px; no DB)
| ID | Check | Result |
|---|---|---|
| F5-1..7 ×3 | Fields wrapped; `sr-only` label made visible; select label raised; typed text: label on the border, not over the text; draft value raises the label; every label has `for`; 60 `name`s unchanged | PASS (21/21) |
| F6-1..7 ×3 | Mismatch while typing; match after the last key; editing the FIRST password re-checks; red border; submit blocked; same on reset and change pages; live length rule | PASS (27/27) |
| F9-1..5 ×3 | 17 regions load; Padre Garcia → 18 barangays; NCR → Metro Manila auto, 17 cities; old "Purok 2, Castillo, Padre Garcia, Batangas" pre-selected; street kept | PASS (15/15) |
| F7-1..7 | 1 char no request; typing filters with no click; URL keeps `q`; other filters kept; clearing restores all; a burst of keys = 1 request; no console errors | PASS (7/7) |
| F1-1..7 | Hidden field hidden + disabled + not required; others untouched; optional hides `*`; hidden section; upload made required; hidden upload; core field cannot be hidden | PASS (7/7) |
| JS ×3 | No JavaScript errors | PASS (3/3) |
| FO-1 | Server: hidden religion → stored `N/A`, posted value ignored; back ON → required again; hidden upload not required | NOT RUN (`test_f1_hidden_field_and_upload_then_back_on`) |
| FO-2 | Optional place of birth; editing OFF → read-only notice + POST refused; read-only field ignored | NOT RUN (`test_f1_optional_field_and_editing_switch`) |
| FO-3 | Misspelled municipality refused; dropdown address saved (codes + old columns); forged barangay refused | NOT RUN (`test_f9_misspelled_city_refused_and_dropdown_saved`); unit rules PASS |
| FO-4 | Firefox; real Edge; special characters / very long text / double submit / session timeout on every form | MANUAL (Edge uses Chromium; Firefox was not available here) |

### 6.6 Security and integrity
| ID | Check | Status |
|---|---|---|
| S-1 | Two staff set the same new Student ID at once → one wins, one refused | NOT RUN (`test_f3_concurrent_edits_cannot_take_one_id`) |
| S-2 | Duplicate ID, bad format, missing reason refused | NOT RUN (`test_f3_duplicate_id_and_missing_reason_are_refused`) |
| S-3 | Full section, wrong year (override + reason), archived section | NOT RUN (`test_f4_capacity_year_rule_and_archive`) |
| S-4 | No SQL built from user input (only fixed column names / bound values); Garciano SQL contains no `%s` (unit) | PASS (review + unit) |
| S-5 | XSS: edited name rendered escaped on the masterlist (unit) and the SOA (integration) | PASS (unit) / NOT RUN |
| S-6 | Delete rollback on error; transfer conflict rollback; re-finalize error never 500 | NOT RUN / review |
| S-7 | A hand-typed ID is never generated again (unit with a fake cursor) | PASS |

## 6. Bugs found and fixed during this round

| # | Where | Bug | Fix |
|---|---|---|---|
| B1 | admission submit (new code) | The PSGC address was resolved **after** the required-field check, so every submission through the dropdowns would have been refused ("Permanent address … is required") | resolved before the field loop |
| B2 | delete (new code) | Unused list parameters were bound to each `DELETE` (SQLAlchemy refuses) | only the parameters a statement uses are bound |
| B3 | Form Settings (new code) | A POST lacking a field's switch hid it (a partial / tampered post could hide the whole form) | absent switches are left unchanged |
| B4 | password match (browser check F6-4) | the border colour was overridden by the page's `!important` input style | set with `!important` |
| B5 | badges (unit run) | a badge needed the DB and broke DB-less rendering | badges are fail-safe |
| B6 | existing `_generate_student_id` | after a manual ID edit the generator could issue the same number again | skips numbers already held |
| B7 | repository | files from Windows committed with CRLF | kept LF as in the repo |

## 7. Open issues

| Severity | Issue | Action |
|---|---|---|
| **High** | The MySQL suite, the authz sweep, the migration rehearsal, the Garciano parity check, `smoke_pages.py` and `audit_data.py` were **not run** (no database here). | Run §8 steps 1-3 on the test machine before deploying; send the output. |
| **High (security, pre-existing)** | `reset.txt` (in git since `15268f9`) and your uncommitted copy hold the production DB password in plain text. | Change the MySQL password; delete the file from the repo; keep it out of git. |
| Medium | PSGC data is the 2021 open edition, not the latest PSA quarter (new barangays since 2021 are missing). | `scripts/build_psgc_json.py --psa <official file>` |
| Medium | When re-assessment after a reopen would push the tuition **below what is already paid**, the existing rule refuses the recompute. The flag is then resolved with a warning: Accounting must reverse or revise the payment and re-apply fees. | Watch the flash / `unit_tuition_recompute_refused` in the finance log |
| Low | Archive of a student with many large documents can exceed `max_allowed_packet` → the delete is refused (nothing deleted). | Raise `max_allowed_packet` if it happens |
| Low | Firefox not tested in a browser here (Chromium only). Firefox uses the `:autofill` fallback. | §6.5 FO-4 manual check |

## 8. Deployment checklist (school server)

1. **Test machine** (MySQL, `DB_NAME=pgpc_test`):
   `python -m pytest tests -q`, `PGPC_AUTHZ_SWEEP=1 python -m pytest tests/test_audit_r4_authz_sweep.py -q`,
   `python -m pytest tests_unit -q`, optional `python scripts/qa_browser_forms.py`. All must pass.
2. **Production copy**: `python scripts/rehearse_migrations.py --source pgpc_db --rollback` (RESULT: PASSED),
   then on the migrated copy `python scripts/check_garciano_parity.py` (RESULT: PASSED) and `python scripts/audit_data.py`.
3. **Window**: backup (`mysqldump --single-transaction --routines`), deploy (`deploy_vps.sh`, §4c of
   DEPLOY_VPS), `python scripts/migrate.py apply --backup-done`, `migrate.py status` (all applied),
   `python scripts/smoke_pages.py`.
4. **Day one, each office** (Ctrl+F5 first):
   - Admin: *Form Settings* (nothing differs from the old forms), *Irregular Students*, open one student → *Edit student*.
   - Registrar: open a finalized regform: *Transfer section* and *Reopen* (after check-in) are available.
   - Accounting: *Student Assistants*: tag this term's SAs; *Statement of Account*: Residency filter; type in Search (no button needed).
   - Cashier: *Payments*: Residency filter; SA badge on an SA's payment page.
   - Student: account creation shows "Passwords match"; the admission form has the address lists and labels that float.

Commands used here:
`python -m pytest tests_unit -q` → **258 passed**.
`python scripts/qa_browser_forms.py` → **TOTAL 80, FAIL 0**.
