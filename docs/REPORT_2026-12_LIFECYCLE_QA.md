# QA Report — Enrollment, Term Rollover, Cashier and Accounting Lifecycle (2026-12)

## Scope

End-to-end test through the real routes (student portal, cashier, accounting, registrar
check-in, term management) across three terms. New test: `tests/test_zz_lifecycle_e2e.py` (21 steps).

| Term | Who | What was tested |
|---|---|---|
| T1 2026-2027 1st Sem | Ana (new, 1st Yr), Ben (existing, 1st Yr 2nd Sem → 2nd Yr, ₱1,000 unpaid from 2025-2026) | fee rules by Accounting, verified ₱3,000 down payment policy, regform, documents, check-in, permanent ID, section 1A→2A |
| T2 2026-2027 2nd Sem | Ana, Ben re-enroll; Carla (new transferee) | open term, re-enrollment, previous balance carried, per-student down payment requirement |
| T3 2027-2028 1st Sem | Ana → 2nd Yr, Ben → 3rd Yr; Dan, Eve (new freshmen) | new academic year, higher fees, fee-rule edit after finalization, history preserved |

Cashier/accounting checks at each term: ONE payable item per term (never per fee), partial and full payments
(Cash, GCash, Check, Bank Transfer), duplicate form submission, duplicate O.R. number, overpayment refused,
revision, reversal, accounting verification by a second staff member, receipt printing, Tuition-first
allocation, down payment deducted once, RegForm = Statement = Accounting summary, old RegForms keep their
original totals, no double-counted collections, students cannot open other students' receipts.

## Bugs found and fixed

| # | Bug | Root cause | Fix |
|---|---|---|---|
| 1 | A new student who applied in one school year and enrolled in the next stayed filed under the old year (lists, check-in filters and activity reports filter on `applicants.academic_year`) | `submit_enrollment` never set `academic_year` (re-enrollment does) | `website/auth.py` sets it to the active term; `website/checkin/service.py` also syncs it at check-in |
| 2 | "Term opened. 1 student(s) moved…" regardless of how many moved | flash used `cursor.rowcount` of the *academic_terms* update | `website/auth.py` keeps the count of the applicants update |
| 3 | The per-term enrollment record could store a stale year level/semester when the application changed after the regform was finalized | written from the ORM row loaded before the raw UPDATE | `website/checkin/service.py` writes the synced values |

Each fix has a regression test (steps 07, 16, 21) that fails on the original code and passes now.

## Results

| Suite | Before | After |
|---|---|---|
| `tests/` (MariaDB 10.11) | 336 passed | **357 passed**, 0 failed (7 skipped: authz sweep run separately, browser tests; 1 pre-existing xfail) |
| `tests/test_audit_r4_authz_sweep.py` (`PGPC_AUTHZ_SWEEP=1`) | 5 passed | **5 passed** |
| `tests_unit/` | 146 passed | **146 passed** |

## Notes (not changed)

* A down payment above the tuition is accepted while Accounting has no Tuition Fee rule for the student yet
  (kept as "Tuition Fee Not Yet Set" advance payment) — existing documented behaviour.
* Fee descriptions must be registered before fee rules can use them — existing rule.
* No database migration.
