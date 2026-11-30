# 2026-12 Accounting, down payment, enrollment and registrar override

Branch `accounting-enrollment-fixes`, based on `40d7b04` (Round 4).
Your uncommitted change to `website/templates/receipt_layout_tool.html` was left as an uncommitted change and is not part of these commits.

## 1. Root cause of the negative balance

`full.sql` has no data rows, so there were no real records to inspect. The bug was reproduced with test data on the real code paths, and each case below is now covered by a regression test:

| Situation | Before | After |
|---|---|---|
| ₱2,000 down payment, no official assessment yet | Remaining **−₱2,000.00** | Remaining ₱0.00 · Down payment held ₱2,000.00 |
| + ₱500 provisional charge (legacy fee step) | Remaining **−₱1,500.00** | Remaining ₱500.00 · DP held ₱2,000.00 |
| + ₱1,000 old payment not linked to any charge | Previous balance **−₱1,000.00**, remaining **−₱2,500.00** | Previous balance ₱0.00 · Unapplied credit ₱1,000.00 · Remaining ₱500.00 |

**Cause (`website/finance/service.py`, `summary()`):**
1. A held enrollment down payment was added to `payments` before the term had an assessment, so `remaining = 0 + 0 − DP`. The money had nothing to be deducted from yet.
2. Credits on other charges (overpayments, unlinked legacy payments) went into `previous_balance` as a negative number, so they were netted against the current term.
3. Nothing clamped the result. `statement.summarize()` had the same open-ended formula and showed negative "Credit Balance" amounts.
4. Finalizing the registration form generated the "official" assessment before enrollment. That was the step the down payment got applied to.

**Affected:** `finance.service.summary / check_policy / enrollment_requirement`, `finance.statement.summarize / payment_status / to_csv`, `finance.student_view`, `registration.service.finalize`, `checkin.service.check_in`, the templates `finance/_balance_table.html`, `update_payment.html`, `admin_enrollment_review.html`, `registration/form.html` (through the partial), `finance/index.html`, `finance/statements*.html`, `admin_view_statement.html`, `student_statement.html`, and the tables `payments`, `down_payments`, `enrollment_assessments`, `enrollment_assessment_items`, `assessments`.

## 2. Bugs identified

| # | Bug | Fix |
|---|---|---|
| B1 | The held down payment was deducted before any assessment existed, giving a negative remaining balance | Shown on its own line and not deducted until the assessment exists. It still counts for the enrollment policy (`enrollment_paid`) |
| B2 | Earlier-term credits made "Previous Balance" negative and were netted into the current term | `previous_balance` is only what is still owed (≥ 0). The credit goes to `unapplied_credit` |
| B3 | Remaining balance could be negative (term balance and Statement of Account) | `split_balance()`: remaining = max(net, 0), unapplied credit = max(−net, 0) |
| B4 | The official assessment was generated at registration-form finalize, before enrollment | It is generated at check-in (official enrollment). Finalize only previews the matching fee rules |
| B5 | Before enrollment, the enrolling term's charges could take any number of payments | Only the single down payment is accepted before enrollment. Previous-term charges stay payable |
| B6 | "Full payment" policy could no longer be met once assessment moved to enrollment (deadlock) | It can't be selected any more. A stored legacy value is explained on screen |
| B7 | Editing a fee rule silently rewrote amounts inside finalized assessments (no audit; `enrollment_assessments.total_assessment` drifted out of sync) | Finalized charges change only with an adjustment reason. Each change is audited and the item/total are kept in step |
| B8 | Deleting a fee rule hard-deleted unpaid charges | Deactivate/reactivate instead. Charges are never deleted |
| B9 | Fee amounts were not validated on the server (negative or non-numeric accepted) | Decimal validation, > 0 |
| B10 | Duplicate fee rules were possible | The same description + academic year + semester + course + year level + scope is refused |
| B11 | A new fee rule charged every student whose status was still "Enrolled", including students enrolled in an earlier term, and the charge was not linked to a term | Added only to the official assessment of students enrolled in the **active** term whose registration form matches (via `generate_for_form`, audited) |
| B12 | Cashiers could create, edit and delete fee rules | Accounting only (backend-enforced). Cashiers see the rules read-only |
| B13 | No academic-year assignment for fees (`target_year` was always "All") | Academic year is selectable and matched against the term's `year_name` |
| B14 | Accounting's Enrollment Assessments list only showed students with an assessment | Enrolling students with a registration form are listed too ("Not yet generated"), so Accounting can clear them and see their DP |
| B15 | The check-in snapshot recorded the pre-enrollment balance | It records the generated assessment, plus the pre-enrollment DP figures |
| B16 | (pre-existing test failure) `test_cashier_down_payment_in_the_browser` set up no Tuition Fee rule, so the server refused the DP (Round 3 ceiling) | Test setup fixed. The browser path itself was correct |

## 3. Files modified

Code: `website/finance/service.py`, `website/finance/statement.py`, `website/finance/student_view.py`, `website/finance/routes.py`, `website/checkin/service.py`, `website/checkin/routes.py`, `website/registration/service.py`, `website/auth.py` (cashier payment page, fee-rule routes, legacy auto-fee filter, review page), `website/models.py`, `website/schema_migrations.py`, `full.sql`.

Templates: `finance/_balance_table.html`, `finance/_payments_table.html`, `finance/index.html`, `finance/statements.html`, `finance/statements_print.html`, `update_payment.html`, `admin_enrollment_review.html`, `admin_view_statement.html`, `student_statement.html`, `create_batch_assessment.html`, `checkin/queue.html`.

## 4. Database changes and migrations

| Migration | Change | Rollback guard |
|---|---|---|
| `0014_registrar_enrollment_override` | New table `enrollment_overrides` (check-in id UNIQUE, student, applicant, term, registrar account id/name/role, reason, incomplete lines as JSON, time). FKs `ON DELETE RESTRICT` | Refuses while override rows exist |
| `0015_fee_rule_status` | `batch_assessments_log` gets `is_active` (default 1), `updated_by`, `deactivated_by`, `deactivated_at`. Existing rules stay active | Refuses while a rule is deactivated |

No existing row is changed or deleted. `full.sql` has the new columns. Fresh installs also get the new table from `db.create_all()`.

Deploy:

```
mysqldump --single-transaction --routines <db> > backup_before_0014.sql
python scripts/migrate.py status
python scripts/migrate.py apply --backup-done
```

Rehearsed on the test DB: apply, then roll back 0015, then re-apply. The 0014 rollback was correctly refused while overrides existed.

## 5. New and updated features

**Balance display.** Every finance panel shows these lines:
- Total Assessment ("Assessment Not Yet Generated" before enrollment)
- Charges recorded for this enrollment (provisional)
- Previous Balance (unpaid charges of earlier terms)
- Discounts
- Total Payments
- **Remaining Balance (never negative)**
- **Enrollment Down Payment Received (held, not yet deducted)**
- **Unapplied Credit**

**New student flow.**
1. Accounting sets the minimum down payment.
2. The cashier takes **one** down payment. A second one is refused by the form, by the service, and by the `down_payment_guards` primary key.
3. Finalizing the registration form does not assess.
4. Check-in generates the official assessment and deducts the DP from the Tuition Fee **once**. Undo and redo of the check-in does not double-charge or double-apply.

**Existing student / term change.**
- Previous-term balances stay on their own charges and term and are shown as Previous Balance.
- A down payment belongs to its own term. An unused DP of an earlier term is never carried forward. It is shown as an unapplied credit so it is not lost from view.

**After enrollment.**
- Multiple partial payments per fee category, on different dates.
- Every payment row shows: fee category, academic year/semester, O.R., method, date, recorded by, and status (verification/reversal/revision).
- Reversal and revision as before (audited, nothing deleted). Receipts unchanged.

**Registrar override** (`POST /admin/enrollment-checkin/<id>/override`, panel on the enrollment review page).
- **Who can use it:** Registrar accounts only. Admin, accounting, cashier, faculty and students are refused, by the route and by the service.
- **What the Registrar sees:** the incomplete approvals.
- **Required input:** a reason of at least 10 characters and a confirmation tick, plus a browser confirm dialog.
- **What can be overridden:** office approval lines, and Accounting *clearance*.
- **What can never be overridden:**
  - the registration form
  - payment-policy lines computed from payments (financial requirement)
  - section, status and control-number checks
  - duplicate enrollment
- **Approval statuses:** left untouched.
- **What is recorded:** an `enrollment_overrides` row, an `_override` entry in the check-in snapshot, and an `enrollment_audit_log` row `check_in_override`. The review page and the queue show "Enrolled by Registrar override".

**Fee management** (Accounting).
- Create a rule: fee description from the list, amount, academic year, semester, program, year level, residency.
- Edit a rule. With an optional *adjustment reason* the edit also changes charges in finalized assessments, with an audit row per charge.
- Deactivate (reason required) or reactivate a rule.
- Duplicate rules are blocked.
- Per-charge **Adjust charge** (`/accounting/enrollment-finance/charges/<id>/adjust`): accounting only, reason required, never below the amount already paid, assessment item/total kept in step, before/after values in `finance_audit_log`.

## 6. New automated tests

`tests/test_2026_12_accounting_enrollment.py`: 26 tests.

**Balance and payments**
- the three root-cause cases
- excess payment → credit on every screen (cashier, accounting statements, admin SOA, student SOA)
- the new-student flow through the real routes: second DP refused; undo/redo check-in applies the DP once
- concurrency guard
- pre-enrollment lock vs payable previous balance
- multiple post-enrollment payments by category with fields, double submit, over-payment, reversal, receipts, full payment

**Academic terms**
- 1st → 2nd semester with previous balance and separate DPs
- new academic year with outstanding balance and an unused, dropped-term DP
- academic-year-specific fee rules

**Registrar override**
- happy path with untouched approvals, audit, review page and queue
- missing reason or confirmation
- the admin, accounting, cashier and dean roles are refused
- a student session is refused
- non-overridable blockers
- duplicate enrollment refused
- complete checklists use the normal check-in

**Fee management**
- validation, duplicates and roles
- deactivation keeps charges
- edit never silently changes finalized charges
- adjust rules and the adjust route
- a new rule goes onto enrolled students' assessments
- re-apply only after enrollment
- the "Full payment" policy cannot be chosen

Updated tests: the old ones that encoded "finalize generates the assessment" or a negative credit balance now assert the new behaviour. See section 8.

## 7. Test execution results

MariaDB 10.11 throwaway database `pgpc_test`, rebuilt from the pre-Phase-1 baseline plus all migrations.

| Suite | Before (baseline `40d7b04`) | After |
|---|---|---|
| `pytest tests` | 275 passed, **1 failed**, 5 skipped, 1 xfailed | **302 passed, 0 failed**, 5 skipped, 1 xfailed |
| `pytest tests_unit` (no DB) | 131 passed | 131 passed |
| `PGPC_AUTHZ_SWEEP=1 pytest tests/test_audit_r4_authz_sweep.py` (the 5 skips) | not run | 5 passed |
| Browser (Playwright, CSRF on), `tests/test_e2e_browser_csrf.py` | 5 passed, 1 failed | 6 passed |

The xfail is the known Phase 1 issue (globally unique `subjects.subject_code`), unrelated.

Pages were also checked in a real browser:
- the cashier balance before and after enrollment
- the override panel, a submitted override with CSRF on, and the override record
- the payment history with fee category and term

## 8. Failed tests and their resolutions

After the workflow change, 39 integration tests and 1 unit test failed; the fee-permission change (B12) later failed 1 more. All failures traced to the intended behaviour change, none to a defect:

| Group | Count | Resolution |
|---|---|---|
| Tests that needed an assessment and got it from `finalize` (`test_phase4_finance` 19, `test_audit_2026` 2.2 ×2 and 8, `test_phase7` 1) | 23 | Helper `finalized()` now also enrolls the student and generates the assessment, as check-in does (`enroll_and_assess`). Check-in tests use `enroll=False`. Three phase-4 tests were adjusted (adoption, previous balance, policy modes) |
| Down-payment tests asserting "applied at finalize" (`test_down_payments` 6, `test_audit_2026` 2.1 ×2 and 2.3) | 9 | Now assert *held at finalize, applied once at enrollment*, plus no negative balance. 2.3 now asserts that a provisional charge takes no separate payment before enrollment |
| Check-in and checklist tests (`test_phase5_checkin` 3, `test_followup_ui` 1) | 4 | Charges are created at check-in. The payment-policy line is met by the DP instead of a charge payment. A second DP is refused and corrected through an audited revision |
| Acceptance flow (`test_phase9`) | 1 | Rewritten to the required flow: minimum DP, one DP, second refused, verify, check-in assesses and deducts once, three post-enrollment payments by category, fully paid |
| Browser tests (`test_e2e_browser_csrf`) | 2 | One was already failing before (B16). The other paid a charge of a still-*Enrolling* student; the student is now enrolled first |
| `tests_unit` credit balance | 1 | Asserted the bug (−₱100). Now asserts remaining 0 and unapplied credit ₱100 |
| Cashier fee page (`test_fee_descriptions`) | 1 | Cashier is now read-only for fee rules (B12); the test asserts the read-only page and the backend refusal |

## 9. Security findings

1. **`.env` with live secrets was inside the uploaded zip** (database password, mail password, Flask/grading secret keys, admin initial password). It is git-ignored, but the zip carried it. If that zip was shared, rotate those values. The returned zip leaves `.env` out, so keep your existing one.
2. Fee rules could be changed by cashiers and edited/deleted without audit (B7, B8, B12). Now accounting-only, audited, and non-destructive.
3. Server-side amount validation was missing for fee rules (B9). All new money input goes through `money()` (Decimal, finite, 2 dp).
4. The override is registrar-only at both route and service level and CSRF-protected (global `CSRFProtect` plus the form shim). It cannot bypass identity, status, duplicate-enrollment, section, control-number or financial checks. The authz sweep covers the new routes.
5. The new JS prompts don't interpolate free text (a fee description in an inline handler could have broken out of the string).
6. Payment and enrollment changes run in one DB transaction. Row locks (`FOR UPDATE`) are on applicants, charges and fee rules. The `down_payment_guards` PK is the race guard.

## 10. Remaining limitations

- **"Full payment before enrollment"** can no longer be selected; it contradicts "assessment at enrollment". A stored value is shown with an explanation.
- **Fee rule created mid-term:** it is added only to the official assessments of students enrolled in the active term. Students enrolled with the registration-form checklist line switched off (legacy path, no assessment) are not charged automatically.
- **Earlier-term credits** are shown as unapplied credit but are not applied automatically. There is no "transfer credit to another term" process yet. That is deliberate: a transfer needs its own authorized procedure.
- **Payments page selection:** the cashier picks a specific charge (fee category). There is no single "pay the whole balance" allocator.
- **Receipts:** the receipt layout is unchanged; your uncommitted `receipt_layout_tool.html` edit was left as is.
- **`scripts/migrate.py rollback`** of a migration that is not applied fails with a traceback (pre-existing behaviour) instead of a message.
- **No real data:** `full.sql` contains no data rows, so production records were not inspected. Before deploying, run `scripts/audit_data.py` on a copy of production, and check the Enrollment Assessments page for students who already have a negative/credit position. They will now show ₱0.00 plus an Unapplied Credit.
