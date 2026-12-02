# Report — Round 2026-12-C: Tuition per Unit, Voucher, Down Payment Checklist, Print Fixes + Full Role QA

Branch `2026-12-unit-tuition-voucher`, from `main` (`aa09777`). 13 commits:
- one per change request (CR-1 and CR-2 together, since they share the migration and the generator);
- QA fixes found by the full run;
- QA tooling and tests;
- docs;
- your carried-over fix.

Left as you had them:
- `reset.txt` (uncommitted change) and the two untracked `scripts/delete_*.sql` files: not touched, not committed.
- `website/templates/receipt_layout_tool.html`: not touched.

One thing was committed for you: the uncommitted collation fix in `website/schema_migrations.py`. It is the first commit on the branch (`3fb4355`), so the new migrations could build on it.

## 1. Executive summary

| # | Before | After |
|---|---|---|
| CR-1 | Tuition was a flat fee rule per target group | **Tuition = Reg Form units × rate per unit**, Garciano / Non-Garciano, optionally per year, semester and program. The **Tuition per Unit** page has audited add, edit and deactivate. The charge stores units, rate and residency. |
| CR-2 | "Tuition Fee" was a built-in fee-rule description | A tuition fee rule is **refused** on create, edit and reactivate. Migration 0022 **deactivates** the active ones and audits each. History is untouched. |
| CR-3 | The voucher amount was typed (global input). It used `float` and `NOW()` (UTC), had no token, and went to "the charge with the highest balance". | The voucher is **computed = the full tuition** (minus credits already on it) and **applied to the Tuition Fee only**. The balance left is the other fees. A down payment already on the tuition moves to the other fees. It is audited, token-guarded and locked per student. |
| CR-4 | No down payment line in the checklist | **"Down Payment"** line, **automatic**: checked when this term's DP is recorded and reaches the minimum; unchecked on reversal; **Deferred** (never "Paid") under a deferral. O.R. no. and date are shown to the Registrar, every office and the student. |
| CR-5 | Business dates were the **UTC** date on the VPS | Business dates are **Manila** dates: `timeutil.today_ph()`, the process TZ and the MySQL session at +08:00. One display format, **MM/DD/YYYY**. |
| CR-6 | The DP receipt line ran into the Amount field | Short print label **"Enrollment DP – AY 2026-27 1st Sem"**. The field is boxed up to the Amount field and wraps to 2 lines. Checked on 4.5×8.5 in, A4 and Letter. |
| CR-7 | No previous section shown | **"Previous Section: BSCS 1-A (2025-2026 2nd Sem)"** on the student enrollment / re-enrollment forms and the staff review. New students show "None (new student)". |
| CR-8 | Irregular forms looked the same as regular ones | A red **IRREGULAR** mark in the Reg Form header (both copies) and on the registrar's screen |
| CR-9 | Masterlist printed a Control No. column | Column removed. Fixed widths still fit A4. |
| CR-10 | Edit-application buttons overlapped or ran off-screen on phones | They stack below 640 px, are at least 44 px tall and wrap their labels. Class names avoid the Bootstrap `!important` clash. Tested at 360, 390, 430, 768 and 1280 px. |

**Test results** (MariaDB 10.11; same machine, before = `main`, after = this branch):

| Suite | Before (`main`) | After |
|---|---|---|
| `pytest tests` (integration + browser) | 528 passed, 7 skipped, 1 xfailed, **6 errors** | **570 passed**, 0 failed, 0 errors, 5 skipped (the authz sweep, run separately), 1 xfailed (known Phase 1 subject-code issue) |
| `pytest tests_unit` | 224 passed | **224 passed** |
| Authorization sweep (`PGPC_AUTHZ_SWEEP=1`) | **1 failed**, 4 passed | **5 passed** |
| `scripts/rehearse_migrations.py --rollback` | n/a | **PASSED** (apply → rollback → re-apply) |
| `scripts/smoke_pages.py` | n/a | **118 checks OK, 0 failed** (all pages rendered) |

The 6 errors and the authz failure on `main` were **pre-existing** (§7, B7–B8). Both are fixed.

The +42 integration tests break down as:
- 34 new (29 in `test_2026_12_unit_tuition_voucher.py`, 5 browser tests in `test_2026_12_c_browser.py`);
- 6 browser tests that errored before;
- 2 statement viewport tests that used to skip on a machine without Playwright's own Chromium.

The last round's report said 318 / 131 / 5. Since then, the enrollment-flow round added tests: `main` itself has 528 integration and 224 unit tests.

## 2. Root causes

### CR-5 payment date (the reported bug)

**Reproduced.** The test `test_cr5_morning_payment_keeps_todays_date_everywhere` simulates 07:30 Manila time, which is 23:30 UTC on the previous day.

**Cause.** The Hostinger VPS runs in UTC, and every business date came from the server clock:
- `finance/service.py::_payment_input()` refused `payment_date > date.today()`. At 07:30 Manila, `date.today()` on the server is still **yesterday**, so a cashier who picked today got *"The payment date cannot be in the future"*.
- The payment form's date input defaulted to `datetime.date.today()`, which is also yesterday.
- Reversal, revision, waiver and discount rows were stored with `date.today()` / `CURRENT_DATE`. The legacy voucher used `NOW()`, the UTC date. So a correction made in the morning carried the previous day's date and landed in the wrong day's collections and reconciliation.
- The cashier's "recorded today" check compared `created_at` (MySQL `CURRENT_TIMESTAMP`, UTC) with `date.today()`.
- Formats were mixed: `%m/%d/%y` on the AF 51 receipt, `%Y-%m-%d` on the pre-printed receipt, `%B %d, %Y` on the full receipt and `%b %d, %Y` in lists.

**Not the cause.** The DATE vs DATETIME columns were fine: `payments.payment_date` is a DATE and stores exactly what is given.

**Fix.**
- `website/timeutil.py` provides `now_ph()`, `today_ph()` and `today_input()` (zoneinfo `Asia/Manila`), plus `fmt_date()` and the Jinja filter `ph_date` (MM/DD/YYYY).
- `create_app()` sets the process TZ (`APP_TIMEZONE`, default Asia/Manila) and every MySQL session to `time_zone='+08:00'`. That covers the SQLAlchemy engine and the raw connector in `auth.get_db_connection()`.
- Every business-date decision uses `today_ph()`.

The cashier's chosen date is what is stored and printed, as before.

### CR-1/CR-2

Tuition was the one fee whose amount depends on the student (units), but it was modelled as a flat rule. The fix makes it a computed charge with a stored derivation (units, rate, residency, rate id). The old rules are retired by migration, never deleted.

### CR-3

`submit_voucher` (legacy raw SQL) took a typed amount and wrote a `float`. It linked the credit to `ORDER BY balance DESC LIMIT 1` (any fee) and patched `assessments.balance` by hand, bypassing `resync_assessment`. It used `NOW()` and had no submission token. It is replaced by `finance.service.apply_voucher()`.

### CR-6

`print_receipt_movable.html` printed `fee_description (remark)` with `white-space: nowrap` and no width. For a down payment that is about 80 Courier characters starting at left 15%, so it ran across the Amount field at left 70% on the same row.

### CR-10

The step buttons sat in `flex justify-between`, used `whitespace-nowrap` with long labels ("Previous: Personal Information") and had `px-6`. At 360 px the two buttons are wider than the card, so one is pushed off-screen. Bootstrap's `!important` spacing utilities in `base.html` also overrode the Tailwind classes of the same name.

## 3. Files changed

64 files, +3,040 / −374 (including this report).

**Code**
- `website/timeutil.py` (new)
- `website/__init__.py`
- `website/finance/service.py`: unit tuition, rates, voucher, DP checklist state, print labels, Manila dates
- `website/finance/routes.py`: Tuition per Unit pages, `units` filter
- `website/finance/student_view.py`
- `website/checkin/service.py`: `down_payment` line kind
- `website/student_clearance.py`
- `website/registration/service.py` and `routes.py`
- `website/sections/progression.py`: `previous_section_note`
- `website/views.py`
- `website/auth.py`: voucher routes, receipt print label, review page, dates
- `website/models.py`: `TuitionUnitRate`, 4 item columns
- `website/schema_migrations.py`: 0021–0023

**Templates**
- New: `finance/tuition_rates.html`, `_previous_section_note.html`
- Changed: `return_voucher.html`, `create_batch_assessment.html`, `print_receipt_movable.html`, `print_receipt.html`, `finance/receipt.html`, `registration/print.html`, `registration/form.html`, `section_masterlist_print.html`, `edit_application.html`, `admin_admission_form.html`, `enrollment_form.html`, `re_enrollment_form.html`, `admin_enrollment_review.html`, `checkin/_checklist.html`, `checkin/approvals.html`, `student_clearance.html`, `finance/_student_soa_summary.html`, `finance/_balance_table.html`, `_accounting_nav.html`, `admin_base.html`
- Date filter applied in: `_student_payments_table.html`, `finance/_payments_table.html`, `finance/index.html`, `admin_view_statement.html`, `view_payment_history.html`, `student_payment_history.html`, `generate_report.html`, `activity_history.html`

**Scripts**
- `add_test_students.py --qa`
- `smoke_pages.py` (round C pages)
- `rehearse_migrations.py` (`adds_rows`)

**Docs**
- This report
- `DEPLOY_VPS.md` §4b
- `.env.example` (`APP_TIMEZONE`, `DB_TIME_ZONE`)

**Tests**
- New: `tests/test_2026_12_unit_tuition_voucher.py` (29), `tests/test_2026_12_c_browser.py` (5)
- Updated: the tests that encoded superseded rules (§7)

## 4. Migrations

| Id | Change | Data | Rollback |
|---|---|---|---|
| `0021_tuition_unit_rates` | New `tuition_unit_rates` table: `academic_year`, `semester`, `program_id` (NULL = all), `residency` ENUM, `rate_per_unit` DECIMAL(12,2) CHECK > 0, `is_active`, created/updated by/at. A generated `active_key` is UNIQUE, so there is one **active** rate per combination. Plus `units`, `rate_per_unit`, `residency`, `tuition_rate_id` on `enrollment_assessment_items` (nullable). | none | Guard: refuses while rates or unit-tuition items exist |
| `0022_deactivate_tuition_fee_rules` | Every active fee rule whose description contains "tuition" is set inactive (`deactivated_by = 'migration 0022'`), with one `finance_audit_log` row each | `batch_assessments_log.is_active` only | Reactivates exactly those rules |
| `0023_down_payment_checklist_line` | `INSERT IGNORE` of the "Down Payment" line (kind `down_payment`, role cashier, active, not required) | 1 row | Guard: refuses once items exist |

**Rehearsal** on a copy of a pre-release database. Baseline + 0001–0020, with a live-like active "Tuition Fee" rule that had already charged a student who paid ₱5,000:
- apply, roll back and re-apply all pass, with every existing row kept;
- the data audit reports 0 high findings.

**Real apply** with `migrate.py apply --backup-done`, then a second run printed "Nothing to apply". After it:
- the legacy charge (₱15,000, paid ₱5,000) and its O.R. are unchanged;
- the rule is inactive and audited.

**`rehearse_migrations.py` change.** It failed on *any* row-count change in a non-empty table, including a migration's own seed or audit rows. A migration may now declare `adds_rows`. For those tables the rehearsal checks that **every pre-existing row id is still there** and reports the additions.

The how-to for the VPS (and the time-zone note) is in `docs/DEPLOY_VPS.md` §4b.

## 5. Assumptions (safest reading, written down as asked)

1. **Rate precedence.** Score = 4·program + 2·academic year + 1·semester; the highest active rate for the student's residency wins. So program+year+sem > program+year > program+sem > program only > year+sem > year > sem > global. This satisfies "program + term > term only > global"; program-only beats term-only.
2. **Tuition description.** "Tuition Fee (21 units × ₱300.00)". `is_tuition()` still matches it, so the down-payment, SOA and Reg Form rules apply unchanged.
3. **Finalized assessments.** A rate change never touches an assessment that already has a tuition charge.
   - If the **units** change and the assessment is generated again (undo check-in → reopen → finalize → check in, or Accounting's Re-apply fees), the tuition is recomputed at the **rate stored on the charge**, audited (`unit_tuition_recompute`).
   - It is **refused** if the new amount would be below what is already paid or credited on it (`unit_tuition_recompute_refused`), the same rule as `adjust_charge`.
4. **No rate configured.** No tuition charge is created (never ₱0).
   - Check-in is **not** blocked. Blocking would stop every enrollment the moment Accounting forgets one residency.
   - Instead, red warnings go to the Registrar (Reg Form screen, finalize message, check-in flash, printed form) and to Accounting (Tuition per Unit lists those students). The down payment stays held as an advance.
   - One button, **"Apply tuition to these students"**, adds it later (audited; the DP is applied once). If you prefer a hard block at check-in, it is a one-line preflight addition.
5. **Down payment ceiling before a Reg Form exists.** It is the regular curriculum load of the student's year/semester × rate. Without a rate or curriculum there is no ceiling, and the payment is kept as an advance (existing behaviour).
6. **Legacy fallback.** Old assessments keep their flat-rule tuition, and no unit tuition is ever added beside them. If no rate exists while a flat tuition rule is still active (only possible before migration 0022), that rule is used as before. After 0022 no active tuition rule can exist: create, edit and reactivate are refused.
7. **Voucher amount = tuition − credits already on the Tuition Fee charge** (discount, voucher and waiver, net of reversals), as written in CR-3.
   - Consequence: an organization discount is recorded on the term account's payable charge, which is the Tuition Fee, so it **reduces the voucher** instead of the other fees.
   - **Your decision:** if the discount should reduce the miscellaneous fees instead, change `voucher_quote()` to subtract only voucher and waiver credits (one line).
8. **Voucher eligibility unchanged.** Garciano = permanent address contains "Padre Garcia". The page lists Enrolled Garciano students. One voucher per student and term (`voucher_returns`, school year + semester). The voucher is dated today (Manila). It is not a collection.
9. **Voucher after the student paid more than the other fees.** The money beyond the whole term is shown as **Unapplied Credit** for Accounting to refund or transfer. It is never negative and never silently moved.
10. **Down Payment line.** It is **informational (not required)** by default, because the existing payment-policy line already enforces the minimum and making it required would block every enrollment under "Accounting clearance". An admin can tick *Required* on Enrollment Checklist.
    - It is assigned to the **Cashier** (the office that records it). Every office sees it read-only.
    - A deferral counts as met but shows **Deferred**, with who and why for staff. Students see "Deferred (authorized financial exception)" with no staff name.
11. **Display date format.** MM/DD/YYYY on receipts and lists. The official receipt form (AF 51) previously printed MM/DD/YY.
12. **Reversal / revision / waiver dates.** These are the day the correction is made (Manila). A revision's corrected payment keeps the original payment date (unchanged rule).
13. **Previous section.** Taken from the finalized Reg Form of the latest term before the current one in which the student was checked in; otherwise the continuing student's section on record. Label: "BSCS 1-A (2025-2026 2nd Sem)".
14. **Reg Form.** Only **IRREGULAR** is printed; regular forms print nothing extra, so the official layout stays as on the reference sheets. The optional per-subject mark was not done.
15. **Pre-printed receipt.** It prints the short label. The "(Deductible from Tuition Fee.)" remark is no longer printed there; it stays on the full receipt and the screens. The tuition prints as "Tuition Fee" (no units) on that form.
16. **Tuition per Unit access.** Accounting and admin edit; the cashier sees it read-only; other roles are redirected.

## 6. QA results

### 6.1 Role matrix

Evidence comes from these sources:
- route crawler (every GET as every role: no 500s)
- authz sweep (every route as anonymous / student / unrelated office: no 200 or write)
- phase-9 POST sweep
- `smoke_pages.py` (118 checks)
- the new and updated tests

| Role | Tested | Result |
|---|---|---|
| **Admin** | Users, programs, sections, school year page, admission, content, backup page, reports (crawler + smoke). Tuition per Unit edit. Term switching (lifecycle E2E opens T2 and T3). | Pass |
| **Accounting** | Tuition per Unit: add, edit with reason, deactivate, change history, validation (0, negative, 3 decimals, text), duplicate refused. Fee rules refuse tuition. Assessments, voucher (auto amount), discounts, down payment requirements, financial exceptions (deferral), statements, reports, collections. | Pass |
| **Cashier** | DP recorded; payment with a chosen date (07:30 Manila case); receipt print (short DP label, no overlap); reprint; reversal; collections and reconciliation. Cannot add, edit or deactivate rates (refused and audited unchanged); cannot create fee rules. | Pass |
| **OSA / Guidance / Secretary** | Checklist Approvals with their own lines and the read-only Down Payment badge (O.R. no., date). Masterlist print (secretary): no Control No. POST without permission refused (sweep). | Pass |
| **Registrar** | Reg Form regular and irregular (IRREGULAR mark), units, finalize warnings, check-in → unit tuition; override with deferral; review page with the checklist DP line and previous section. | Pass |
| **Student** | Login form (browser); edit application at 360–1280 px; enrollment form previous-section note; Clearance page DP line (Paid / Deferred); statement of account (voucher line, no negative amounts); receipts; payment history. Cannot open another student's receipt. | Pass |

### 6.2 End-to-end flow (student → enrolled)

Every step is asserted with real routes in `tests/test_zz_lifecycle_e2e.py` (21 steps, three terms, two academic years), `tests/test_zz_enrollment_flow_2026_12.py` (13 steps) and the new files:
1. Register / apply (desktop and mobile widths).
2. Office approvals.
3. Reg Form regular and irregular, finalize.
4. Check-in: tuition = units × rate (correct residency) + other fees.
5. DP recorded: checklist Down Payment auto-checked; receipt prints cleanly.
6. Voucher: tuition covered, balance = other fees (₱9,500 → ₱3,200; with a ₱1,000 DP → ₱2,200).
7. Enrolled: section, control number, masterlist.
8. Payments to zero: SOA, receipts, collections and reports agree to the centavo (`test_20_collections_are_not_double_counted`).
9. DP reversal: line un-checks, balances recompute, nothing negative.

### 6.3 Academic term changes

| Check | Result |
|---|---|
| 1st → 2nd Sem same year; 2nd Sem → 1st Sem next year (lifecycle E2E) | Pass |
| New academic year uses its own rate (₱1,250 → ₱1,400/unit); old assessments unchanged even after the old year's rate was raised to ₱9,999/unit | Pass |
| A DP or voucher of the old term never counts for the new term (one per term) | Pass (`test_cr4_a_previous_term_down_payment_never_counts`, lifecycle) |
| Previous section = the section of the term just finished | Pass (`test_cr7_*`) |
| Continuing students re-enroll and advance (1A → 2A → 3A) | Pass (lifecycle, enrollment flow) |
| Term-filtered SOA / reports; all-terms totals balance | Pass |
| Switching back to an older active term (2025-2026 2nd Sem active over 2026-2027 data): no 500 | Pass (`smoke_pages.py`, 118 checks, all roles) |

### 6.4 Mobile and print (headless Chrome, CSRF on, `tests/test_2026_12_c_browser.py`)

**Admission edit (CR-10).** At 360, 390, 430, 768 and 1280 px, on every step: each button is inside the viewport and at least 44 px tall, the buttons do not overlap, and there is no sideways scroll.

**No sideways scroll at 360 / 768 / 1280 px:**
- statement of account
- Clearance (checklist)
- enrollment form
- cashier payment page
- Checklist Approvals
- voucher table

**Print previews:**
- DP receipt, pre-printed 4.5×8.5 in: the description box ends before the Amount field and the text is not clipped.
- Full receipt, A4 and Letter: no cell overflows.
- Reg Form, 8.5×13 in: IRREGULAR sits inside its header cell.
- Masterlist, A4: the table fits.

Screenshots and PDFs were saved with `PGPC_SCREENSHOT_DIR`. They were produced offline with locally built Tailwind 3.4.16 and Bootstrap 5.3.0, because the CDNs are unreachable from the test machine.

**Double submit.** The voucher form (same token) records one row; the payment form token guard is unchanged and tested.

**Money.** Every new amount is `Decimal`; the legacy voucher `float` is gone. No negative peso amount appears on any page checked.

## 7. Bugs found during testing and how they were fixed

| # | Bug | Fix |
|---|---|---|
| B1 | The new Down Payment line was assigned to Accounting and kept Accounting's "waiting for approval" list from ever emptying (it cannot act on it) | Line assigned to the Cashier; the others see a read-only badge |
| B2 | Before the Reg Form exists there are no units, so the DP ceiling disappeared (a DP above the tuition was accepted) | Ceiling = regular curriculum load × rate (`estimated_unit_tuition`) |
| B3 | Anonymous / student POSTs to Tuition per Unit redirected to the page itself (phase-9 sweep) | Login page for non-staff; flash for staff without the right |
| B4 | An `any(...)` URL converter broke the permission sweep's URL builder | Plain converter, validated in the view |
| B5 | Voucher page: the action button hid behind a sideways scroll at 768 px after the new column | Compact padding; Student ID under the name below `lg` |
| B6 | The Reg Form printed "Tuition Fee 0.00" when no rate was set | A dash and a red note |
| B7 | **Pre-existing on `main`:** the authz sweep failed: `student_clearance.clearance` and `auth.student_shift_sections` (2026-12 enrollment flow) were never allow-listed | Allow-listed after checking both read the student from the session only |
| B8 | **Pre-existing on `main`:** 6 browser tests errored ("Sync API inside the asyncio loop"). The viewport test started Playwright and never stopped it when the browser could not launch. | `p.stop()` before skipping |
| B9 | `rehearse_migrations.py` failed on a migration's intended seed or audit rows | `adds_rows` declaration with an id-subset check |
| B10 | Voucher reversal matched the `voucher_returns` row by amount only | Matches the credit's own term first |

**Tests updated because they encoded superseded rules** (each change is commented in the file):
- `test_2026_12_builtin_tuition.py`: 4 tests. The "built-in tuition fee rule" of 4f is replaced by CR-2.
- `test_2026_12_tuition_breakdown.py::test_F`: a tuition rule can no longer be edited; a rate change is used instead.
- `test_2026_12_master.py`: tuition not set → rate + apply.
- `test_2026_12_accounting_enrollment.py`: 2 tests now use a non-tuition fee.
- `test_down_payments.py`: pre-printed short label.
- `test_phase5_checkin.py`, `test_followup_ui.py`: the new checklist line.
- `test_zz_lifecycle_e2e.py`: tuition per unit, a rate per academic year (2nd-year tuition now equals 1st-year at the same units).
- `tests_unit/test_templates_render.py`: date format.

## 8. Known limitations / left for later

- **Old timestamps.** Rows written before this release on a UTC server keep their UTC `created_at` / `performed_at`. Payment dates typed by the cashier were always right.
- **No automatic tuition for already-enrolled students.** Creating a rate does not touch them; Accounting uses "Apply tuition to these students" (deliberate, audited).
- **Optional subject mark.** Marking subjects outside the regular load on the Reg Form was not done.
- **Pre-printed receipt layout.** If the saved layout puts Description and Amount on *different* rows, the description box extends to the paper edge (still clipped inside the paper).
- **Voucher and organization discount interaction.** Decision for you; see assumption 7.
- **Not checked here.**
  - Production data: `full.sql` has no rows. Run `scripts/audit_data.py` and the rehearsal on a copy first; `deploy_vps.sh` does both.
  - Physical printers: previews are Chrome PDFs.
  - Real phones: Chrome device widths only.
- **Secrets.** The uploaded zip again contained `.env` with live secrets. It is not included in the returned zip; rotate them if that zip was shared.

## 9. How to use — Accounting

1. **Set the tuition per unit.** Menu **Tuition per Unit** → *Add a rate*:
   - choose **Garciano** or **Non-Garciano**;
   - enter the **rate per unit** (e.g. 300);
   - optionally limit it to an academic year, semester or program ("All" = every one).

   Add one rate per residency. The most specific active rate applies to each student. Editing a rate asks for a reason and is logged with the old → new value, who and when.
2. **Other fees** (miscellaneous, laboratory, energy…) stay on **Assessments** as before. Tuition is no longer offered there.
3. **What the student is charged at enrollment.** *Tuition Fee (21 units × ₱300.00)* = ₱6,300 + the other fees = Total Assessment. If a rate is missing, the Registrar is warned and the student appears in red on Tuition per Unit; press **Apply tuition to these students** after adding the rate.
4. **Vouchers.** Menu **Vouchers** shows each Garciano student's voucher amount, computed as the full tuition (units × rate). Press **Return**. The tuition becomes ₱0 and the balance is only the other fees. A down payment already paid is moved onto those other fees automatically, so the student never loses it. Reverse a voucher like any payment; the tuition becomes owed again.
5. **What the student sees.**
   - **Statement of Account:** Tuition, Other Charges, Total Assessment, *Voucher – Tuition Fee (full)* on its own line, Total Payments and Remaining Balance.
   - **Clearance page:** the Down Payment line, Paid with O.R. no. and date (or Deferred).
   - **Receipts:** dated MM/DD/YYYY.

## 10. Commands

```
export DB_NAME=pgpc_test                         # (set on Windows)
python -m pytest tests -q
python -m pytest tests_unit -q
PGPC_AUTHZ_SWEEP=1 python -m pytest tests/test_audit_r4_authz_sweep.py -q
python scripts/rehearse_migrations.py --source <copy of production> --rollback
python scripts/smoke_pages.py
```

Browser tests (optional, offline machines):
- `PGPC_CHROME=/path/to/chrome`
- `PGPC_TAILWIND_CSS=…`, `PGPC_BOOTSTRAP_CSS=…`
- `PGPC_SCREENSHOT_DIR=…` for the PNG/PDF evidence
