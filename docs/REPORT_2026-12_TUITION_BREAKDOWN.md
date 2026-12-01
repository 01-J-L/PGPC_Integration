# Development Report — Tuition, Other Charges, Total Assessment and Student Statement of Account (2026-12)

## 1. Root cause

The ledger itself was already correct and centralized in `website/finance/service.py::summary()`:
charges come from Accounting's fee rules, payments are counted net of reversals, the down payment is
applied once to the Tuition Fee, the remaining balance is never negative, and finalized assessments are
protected from fee-rule edits. What was missing:

1. **No Tuition / Other Charges split anywhere.** `summary()` returned one `total_assessment`. The
   student statement showed a single lump, the Registration Form listed fees sorted with tuition last and
   no subtotal, so Tuition and "Other Charges" were not identifiable on any screen.
2. **"Other Charges" meant something else.** The student statement used the label *Other Charges* for
   provisional charges made *before* the official assessment, which would have conflicted with the new
   meaning (non-tuition assessment fees).
3. **No-active-term branch of `/my-statement` bypassed the finance module.** It computed the balance as
   `SUM(assessments.balance)` with `float`, which the finance module explicitly says must never be used
   (reversals, discounts and credits are not reflected in that cached column).

Bugs found while testing (pre-existing, now fixed):

4. **Negative peso amounts on the student page.** After a payment reversal, the contra entry appeared in
   the student's Payments table as `₱-5,000.00`, breaking the system's own "never a negative amount" rule.
5. **Sideways scrolling at tablet widths.** The payments table's visually hidden "Receipt" header
   (`sr-only`, `position:absolute`) escaped its scroll box and widened the page at 640–1023 px.
6. **Bootstrap overrides Tailwind spacing.** `base.html` loads Bootstrap 5, whose `p-1..5`, `px-*`,
   `gap-*` utilities are `!important`, so Tailwind classes with the same names got Bootstrap's values at
   every width (e.g. the statement card's `p-4 md:p-8` was always 24 px). The changed blocks now use class
   names Bootstrap does not define.
7. **A fee name clipped on the printed Reg Form** ("Maintenance & Energy Fe…"), also on the original sheet.

## 2. Files inspected

`website/finance/service.py`, `statement.py`, `student_view.py`, `routes.py`; `website/registration/service.py`,
`official_form.py`, `routes.py`; `website/views.py` (`/my-statement`, `/my-receipts`); `website/models.py`
(`EnrollmentAssessment`, `EnrollmentAssessmentItem`); `website/schema_migrations.py`; templates
`student_statement.html`, `_student_payments_table.html`, `finance/_balance_table.html`,
`finance/_payments_table.html`, `registration/form.html`, `registration/print.html`, `base.html`;
existing tests in `tests/` and `tests_unit/`.

## 3. Files modified / added

| File | Change |
|---|---|
| `website/finance/service.py` | `assessment_breakdown()`, `term_fee_items()`; `summary()` returns `tuition`, `other_charges`, `tuition_items`, `other_items` |
| `website/finance/student_view.py` | `enrolled_view()` new keys; `history_view()` / `for_history()`; reversal entries carry `display_amount` |
| `website/views.py` | no-active-term branch uses `student_view.for_history()` instead of float SQL |
| `website/registration/official_form.py` | `fee_breakdown()` |
| `website/registration/routes.py` | Reg Form reads official figures via `term_fee_items()` and passes `breakdown` |
| `website/templates/finance/_student_soa_summary.html` | **new** — the summary block |
| `website/templates/student_statement.html` | summary above Payments; history stage; mobile spacing; print support |
| `website/templates/_student_payments_table.html` | phone cards + tablet/desktop table; no negative amounts |
| `website/templates/registration/print.html` | Tuition / Other Assessment Fees / Other Charges / Total Assessment |
| `website/templates/registration/form.html` | registrar panel shows the same breakdown |
| `website/templates/finance/_balance_table.html` | Tuition and Other Charges lines under Total Assessment (cashier/accounting) |
| `website/auth.py`, `website/templates/update_payment.html` | cashier: one payable item per term (follow-up 4b) |
| `tests/test_2026_12_tuition_breakdown.py` | **new** — scenarios A–H, J (MySQL) |
| `tests/test_2026_12_statement_viewports.py` | **new** — scenario I in headless Chromium |
| `tests_unit/test_tuition_breakdown.py` | **new** — DB-free rules and rendering |
| `tests/test_audit_2026_r3.py`, `tests_unit/test_round3.py` | label assertion `Total Assessment Fees` → `Total Assessment` (as specified) |

## 4. Backend computation

```
Tuition          = SUM(charges of the term assessment whose description is a Tuition Fee)   (is_tuition)
Other Charges    = SUM(every other charge of the term assessment)
Total Assessment = Tuition + Other Charges          (== summary()['total_assessment'], same rows)
Remaining        = summary()['remaining']           (unchanged ledger rules; never negative)
```

* Tuition and Other Charges are computed inside `summary()` from the **same** `assessments` rows and
  amounts as `total_assessment`, so they cannot disagree. Each charge appears once
  (`enrollment_assessment_items.assessment_id` is unique).
* "Tuition" uses the system's existing rule `is_tuition()` (the one the down-payment logic already uses),
  so the down payment is still deducted from exactly the charge shown as Tuition.
* Total Payments = `summary()['payments']` (valid payments net of reversals; unverified payments count per
  the existing policy and are flagged on the page). Discounts, waivers, previous-term balance and unapplied
  credit stay separate lines.
* No new payment category, table, or payment section. All payments use the existing ledger.
* All arithmetic is `Decimal`; no calculation is done in templates or JavaScript.

## 4b. Follow-up: other assessment fees are added to the Tuition (one payable item)

Requested: when Accounting sets the Tuition Fee for a program, the additional assessment fees are added to it,
with **no separate payment section**; the Reg Form still shows Tuition and each fee separately with the
combined total.

* **One account per term.** The charges of a term assessment (Tuition Fee + other fees) are one balance.
  They stay separate ledger rows, so the Reg Form itemizes them and fee-rule history/adjustments keep working.
* **Cashier:** the payment dropdown shows ONE item per term - *"Tuition Fee (incl. other assessment fees) ·
  term (Bal: combined balance)"*. The payment is recorded under the Tuition Fee charge: one payment row, one
  O.R. number, one line on the student's Payments table. Limit = the whole term's balance.
* **Allocation** (`service.allocate_group`, used by `summary()`, `resync_assessment()`, the payment limit, the
  down payment, waivers and charge adjustments): money first fills the charge it is linked to; anything
  beyond flows to the term's other fees (Tuition first, then the other fees in Accounting's order); only
  money beyond the whole term is unapplied credit. Payments recorded earlier against a specific fee never
  exceeded that fee, so their allocation and every historical balance are unchanged.
* **Down payment:** still applied to the Tuition Fee once. If it is larger than the Tuition Fee, the excess
  now pays the other fees (previously it became credit while the other fees stayed owed).
* Reversals and revisions recompute the whole term account.
* Two old tests encoded the previous per-fee rule and were updated with comments:
  `test_phase4_finance::test_payment_validations` (limit is now the term balance) and
  `test_2026_12_master::test_down_payment_beyond_the_tuition_fee_pays_the_other_assessment_fees` (renamed).
* New tests: scenario K (6 integration tests: one cashier option, one payment covers the fees, limit, full
  payment + reversal, down payment then one payment, earlier per-fee payments unchanged) and 3 unit tests.

Files: `website/finance/service.py`, `website/auth.py` (cashier payment page), `website/templates/update_payment.html`.

## 4c. Follow-up: Fee descriptions carry an editable amount

Requested: at `/cashier/batch-assessment`, the Fee descriptions list should record how much each
fee is, make that amount editable, and make editing the Tuition Fee of a program straightforward.

* **Database.** `fee_descriptions.amount` (whole pesos). Migration `0017_fee_description_amount`
  adds it and seeds every existing description with the amount of its most recent fee rule.
  No fee rule or official charge is changed by the migration.
* **Fee descriptions.** "Add" now takes the name **and** the amount. Each active description is
  listed with an editable amount (`Save`, audited as `fee_description_amount`). The amount is a
  pre-fill only: each fee rule keeps its own amount, so per-program Tuition Fees remain possible.
* **Add New Assessment.** Choosing a description fills the Amount field with its saved amount;
  the field stays editable for the rule being created. Editing a rule does the same when the
  description is changed.
* **Tuition editing/updating.** The Fee Rules edit form now keeps the rule's current academic
  year, semester, residency, year level and course even when they are not in the dropdown (an old
  year, a renamed program), instead of silently saving "All". The course dropdown lists the live
  programs. If the chosen fee + target already exists, a note opens that rule's Edit form, so the
  existing rule is updated rather than a second Tuition Fee being created.
* **Nothing else changes.** A fee added after enrollment still joins the same term account (one
  cashier item under the Tuition Fee), and the Reg. Form still itemizes every fee with the
  combined total. Covered by the new scenario L in `tests/test_2026_12_tuition_breakdown.py`.

Files: `website/models.py`, `website/schema_migrations.py`, `website/finance/service.py`,
`website/finance/routes.py`, `website/auth.py`, `website/templates/create_batch_assessment.html`;
tests `tests/test_fee_description_amounts.py`, `tests/test_2026_12_tuition_breakdown.py`.

## 4d. Follow-up: down payment on the Assessments page

Requested: remove the separate "Enrollment Assessments" and "Down Payment Requirements" pages and
put the down payment where Accounting already works — a separate card on
`/cashier/batch-assessment` — with an editable minimum. It is required only for enrolling students;
once paid, the student can proceed to be enrolled, and in *Record Payment* an enrolling student
sees only the Down Payment.

* **Database.** New table `down_payment_rules` (migration `0018_down_payment_rules`): amount,
  academic year, semester, course, year level, active flag and audit fields. No existing row is
  changed; the legacy requirement rows are kept and still resolve when no new rule matches.
* **Assessments page.** A separate *Enrollment Down Payment* card: add a rule (amount + targets,
  "All" matches everyone), change the minimum inline with `Save`, deactivate/reactivate. Every
  change is in the finance audit log (`down_payment_rule_*`).
* **Resolution.** The most specific active rule wins (more target fields set; newest on a tie),
  then the legacy student/program/term requirement, then the payment policy minimum.
* **Enrollment.** A recorded down payment counts at once (no separate verification). The Cashier
  must collect at least the minimum, so paying it always satisfies the Registrar's payment line.
  Payments on the term's other fees stay locked until the student is checked in.
* **Record Payment.** An enrolling student's *Select Assessment* lists only
  `Enrollment down payment` (now showing the minimum); the amount is pre-filled with it.
* **Student Records.** On `/cashier/student-records`, an enrolling student's **Balance** now
  shows the down payment still to pay (the minimum set above), not a misleading ₱0.00 "Paid";
  once paid it reads ₱0.00 with "Enrollment down payment paid". Students who are already
  enrolled keep the normal assessment balance (also in the Excel export).
* **Menu.** "Enrollment Assessments" and "Down Payment Requirements" are removed from the
  Accounting menu. Their URLs still work for old bookmarks/reports; the data is untouched.

Files: `website/models.py`, `website/schema_migrations.py`, `website/finance/service.py`,
`website/auth.py`, `website/templates/create_batch_assessment.html`,
`website/templates/update_payment.html`, `website/templates/_accounting_nav.html`,
`website/templates/checkin/_checklist.html`, `website/templates/student_records.html`;
tests `tests/test_2026_12_down_payment_card.py`.

## 4e. Follow-up: Unpaid Assessments shows the Tuition only; discounts never exceed it

Requested: since the other assessment fees are already part of the Tuition, the cashier's
**Unpaid Assessments** list must show only the Tuition (with the fees included), and an
organization discount larger than the balance must clear the balance **without leaving an
excess credit**.

* **Unpaid Assessments.** The list is built from `service.payable_accounts()`: one card per term
  account (the Tuition Fee charge), showing the combined total, the combined balance and
  "Includes other assessment fees of ₱…". A term whose balance is fully paid is no longer listed.
  The balance summary keeps the Tuition / Other Charges / Total Assessment split and the itemized
  fees, and the Reg. Form is unchanged.
* **Discounts are capped.** `service.apply_organization_discount()` replaces the old raw-SQL
  update: the discount is a normal `payments` row (`payment_method='Discount'`) linked to the
  term account that owes the most, applied to the **whole term** (capped at the balance it
  clears). The excess is not recorded, so the statement never shows unapplied credit or a
  negative balance; the flash message tells the user how much of the discount was used.
* A second application of the same organization discount is still refused (one row in
  `student_discounts_applied`).

Files: `website/finance/service.py`, `website/auth.py`, `website/templates/update_payment.html`;
tests `tests/test_2026_12_org_discount.py`.

### 4e-2. Receipt / Reverse / Revise on Discount and Voucher credits

Enrolled students' payment rows had no actions when the row was a credit. The three
actions now apply to **every** recorded payment, enrolling or enrolled:

* **Receipt** opens the normal payment receipt; a credit prints as *Credit (not a payment)*.
* **Reverse** reverses the credit and restores the balance. Reversing an organization
  discount also drops the `student_discounts_applied` row, so the discount can be applied
  again; reversing a Garciano voucher drops the matching `voucher_returns` row, so the
  voucher can be returned again. Reversing a waiver cancels its `financial_exceptions`
  record (Accounting only).
* **Revise** reverses the original credit and records the corrected amount on the same term
  account (capped at the balance), keeping the organization / voucher link. A waiver is
  corrected through Financial Exceptions instead.
* The sidebar no longer lists **Daily Collections** or **Financial Exceptions**; their URLs
  still work for old bookmarks and reports.

Files: `website/finance/service.py`, `website/templates/finance/_payments_table.html`,
`website/templates/_accounting_nav.html`; tests `tests/test_2026_12_org_discount.py`,
`tests/test_2026_12_down_payment_card.py`, `tests/test_followup_ui.py`.

## 4f. Follow-up: Tuition is built in; fee descriptions can be deleted

Requested: the **Assessment Description** dropdown of *Add New Assessment* must always have
Tuition without Accounting creating it under *Fee descriptions*, because Padre Garcia and
non-Padre Garcia students have different tuition amounts. Fee descriptions also need a
**Delete** action, not only Hide/Show.

* **Built-in Tuition.** `Tuition Fee` is always the first choice of the Assessment
  Description dropdown (both Add and Edit), even when there is no `fee_descriptions` row.
  `check_fee_description()` accepts it without a row, so a rule can be saved immediately.
  Accounting sets one tuition rule per target group (Residency = Padre Garcia Only /
  Non-Padre Garcia Only, plus the usual program/term/level), so each group has its own amount.
* **One tuition per target.** Tuition rules are matched as the same fee regardless of old
  spellings ("tuition", "Tuition Fee"): a second tuition for the same target is refused, and
  the "existing rule" note on the page points at it.
* **No duplicate dropdown entry.** Other tuition-like fee descriptions are not listed in the
  dropdown next to the built-in one. Adding a tuition-like name under *Fee descriptions* is
  refused with an explanation; a legacy tuition row is marked **Built-in** and cannot be
  hidden (it can be deleted; the built-in option stays).
* **Delete.** Each fee description row now has **Delete** next to Hide/Show (Accounting only,
  audited as `fee_description_delete`). Only the dropdown entry is removed: existing fee rules
  and official assessments keep their description.
* **Other fees are not split.** A separate tuition per residency only changes the tuition
  charge. Every other matching assessment fee still applies to Garciano and non-Garciano
  students alike and is combined with that student's tuition in the same one term assessment,
  exactly as before (Tuition + Other Charges = Total Assessment).

Files: `website/finance/service.py`, `website/finance/routes.py`, `website/auth.py`,
`website/templates/create_batch_assessment.html`; tests `tests/test_2026_12_builtin_tuition.py`.

## 4g. Follow-up: Fee Rules can be deleted, not only deactivated

Requested: the **Fee Rules** table on *Assessments* needs a **Delete** action next to
Deactivate.

* **Delete** removes the rule from `batch_assessments_log` for good (Accounting only,
  audited as `fee_rule_delete` with the rule's description, amount and target). It no longer
  appears in the table and never applies to a new assessment.
* **Used rules are protected.** A rule already applied to at least one official charge is
  financial history: Delete refuses it and explains to **Deactivate** instead. Deactivating
  keeps the rule and its existing charges; deleting a never-applied rule is safe.
* **Deactivate/Reactivate unchanged.** They still use the same route; the form now sends
  `action=deactivate|activate|delete` and the reason prompt is kept for deactivation.

Files: `website/finance/service.py` (`delete_fee_rule`), `website/auth.py`
(`delete_batch_assessment`), `website/templates/create_batch_assessment.html`; tests
`tests/test_2026_12_fee_rule_delete.py`.

## 5. Database changes

No change for the original tuition/registration-form fix; the follow-ups add migration
`0017_fee_description_amount` (4c) and `0018_down_payment_rules` (4d). Existing records are read as
they are.

## 6. Registration Form

Printed sheet and student copy (`/my-registration/<id>`) now show: **Tuition** (bold) → *Other Assessment
Fees:* each fee with its own description and amount → **Other Charges** subtotal → footer **Total
Assessment**. Figures come from the official assessment in the ledger (draft forms preview Accounting's
matching rules, marked provisional as before). Verified in Chrome with the Registrar's 15-fee sheet: the fee
column (274 px) still fits beside the 9-subject column (276 px) and prints on one 8.5×13 in page.

## 7. Student Statement of Account (`/my-statement`)

Above the Payments table:

```
TUITION                ₱15,000.00
OTHER CHARGES           ₱2,000.00   ▸ View other charges (3 fees)
- - - - - - - - - - - - - - - - - -
TOTAL ASSESSMENT       ₱17,000.00
TOTAL PAYMENTS         (₱5,000.00)  (+ down payment line when there is one)
- - - - - - - - - - - - - - - - - -
REMAINING BALANCE      ₱12,000.00
```

Previous balance (by term), discounts, waivers, "waiting for verification" note and unapplied credit appear
only when non-zero. The enrolling stage is unchanged on purpose: the official assessment does not exist
before check-in, so no tuition figure is shown then (existing business rule and tests).

## 8. Mobile responsiveness

* Summary rows: label wraps on word boundaries, amount never wraps (`tabular-nums`, `whitespace-nowrap`).
* Payments: < 640 px one card per payment (date, O.R. no., method, status badge, amount, 44 px receipt
  link); ≥ 640 px a table in its own scroll box.
* Hero balance fits a 320 px phone even at six figures; action buttons wrap; print shows the itemized fees.

## 9. Automated tests

| Suite | Before | After |
|---|---|---|
| `tests/` (MySQL/MariaDB integration) | 312 passed | **344 passed**, 0 failed (5 skipped = authz sweep, run separately; 1 pre-existing xfail) |
| `tests/test_audit_r4_authz_sweep.py` (`PGPC_AUTHZ_SWEEP=1`) | — | **5 passed** |
| `tests_unit/` (DB-free) | 131 passed | **146 passed**, 0 failed |

New scenario coverage: A tuition only · B with additional charges · C fully paid · D partial payments ·
E down payment counted once, applied to tuition, not re-applied on regenerate · F finalized assessment keeps
₱15,000 after the fee changes to ₱18,000, new assessment uses ₱18,000, authorized adjustment is audited,
inactive fee excluded · G Reg Form tuition/each fee/total = official assessment (registrar, student, draft) ·
H statement = Accounting figures, summary above Payments, students see only their own statement ·
I 320/375/390/430/768/1024/1280 px in Chromium (no sideways scroll, no overlap/clipping, no mid-word
breaks, cards vs table) · J reversed, revised, unverified, discounts, previous-term balance, unapplied
credit, duplicate prevention, two semesters, different academic years, no-active-term view.

Run:

```
set DB_NAME=pgpc_test          (export on Linux)
python -m pytest tests -q
python -m pytest tests_unit -q
```

The viewport test uses Playwright (`pip install playwright && playwright install chromium`) and the live
Tailwind/Bootstrap CDNs; offline, set `PGPC_TAILWIND_CSS` / `PGPC_BOOTSTRAP_CSS` / `PGPC_CHROME`. It skips
itself if no browser is available.

## 10. Results: **Passed**

## 11. Remaining notes

* Tuition is identified by the word "tuition" in the fee description (the existing system-wide rule). A
  tuition fee named without that word would be counted under Other Charges.
* A reversed payment's original row still offers a "Receipt" link (unchanged existing behaviour).
* Font/icon CDNs could not be loaded in the test sandbox; they do not affect layout.

## 12. Historical financial records

Protected. No migration, no deleted or rewritten rows. Editing a fee rule does not change charges inside a
finalized assessment unless Accounting gives an adjustment reason, which is written to `finance_audit_log`
with before/after amounts (verified in scenario F). Deactivated fees stay on old assessments and are skipped
for new ones.
