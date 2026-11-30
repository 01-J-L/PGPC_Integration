# 2026-12 Master prompt: admission, enrollment, registrar, accounting & cashier

Branch `accounting-enrollment-fixes`. This round builds on the first 2026-12 round (`docs/AUDIT_2026-12_ACCOUNTING_ENROLLMENT_REPORT.md`):
- the negative balance fix
- the official assessment generated at enrollment
- one down payment per term
- the Registrar override
- fee management

Your uncommitted change to `website/templates/receipt_layout_tool.html` is left uncommitted and untouched.

## 1. Executive summary

All 20 acceptance criteria are covered and tested. Section 14 lists what was deliberately left out or only partly done.

| Before this round | After |
|---|---|
| Down payment remark `Enrollment down payment`; receipt showed "Tuition test" once applied | **`Enrollment Down Payment - 2026-2027 1st Semester`** from the enrollment's own term, the same on every page, history, receipt, statement and report |
| A down payment was refused when no Tuition Fee was set up | Accepted and kept as an **advance payment** ("Tuition Fee Not Yet Set"), applied once when a valid assessment exists |
| An assessment lower than the down payment netted the excess against other fees | **Per-charge allocation**: only the amount due is allocated; the excess is **unapplied credit** |
| One global minimum down payment | **Down payment requirements per term, program or student**, audited, locked after payment unless a reason is given |
| No financial exceptions | **Deferred payment, payment arrangement, waiver, adjustment**: none is a payment or a collection; each is audited and cancellable |
| Override could not cover an unpaid down payment | Registrar override can **defer** the payment requirement as a **separate** financial exception |
| No pending-payments view, cash count or full receipt | **Pending Down Payments**, **Student Financial Profile**, **Daily Collections & Reconciliation**, **Financial Reports**, **complete official receipt** with REPRINT marking; students view their own receipts |

Tests: **318 integration tests pass**, 131 unit tests pass, and the 5-test authorization sweep passes. Before this round it was 302, 131 and 5. A browser walk-through with CSRF on covered the whole flow (§12).

## 2. System architecture assessment

- **Stack:** Flask app factory (`website/__init__.py`) with blueprints:
  - `auth`: legacy, 11.6k lines; admissions, cashier pages, receipts
  - `views`: student pages
  - `finance`: accounting service + pages
  - `checkin`: approval checklist + official enrollment
  - `registration`: registration form/subjects
  - `curriculum`, `sections`, `grades`, `faculty`
- **Database:** MariaDB/MySQL, raw `mysql.connector` in legacy code and SQLAlchemy in the newer modules, sharing one transaction where needed. Schema changes ship as versioned, guarded migrations (`website/schema_migrations.py`, `scripts/migrate.py`).
- **Ledger:** `assessments` holds charges and `payments` holds money received plus credits (Discount/Voucher/Waiver) and reversal contra rows. Payment rows are never edited or deleted: corrections are reversals/revisions, charge corrections are audited adjustments.
  - Term link: `enrollment_assessments` + `enrollment_assessment_items` tie charges to a term.
  - Down payments: `down_payments` + `down_payment_guards` (PK = one per student and term).
- **Roles in use:** student, admin, registrar, secretary, guidance, osa, accounting, cashier, dean, president, faculty. There is **no separate "Admissions" role**. Admission review is done by registrar/secretary/guidance/osa on the existing pages (see §14).
- **Security baseline:** global `CSRFProtect` with a form/fetch shim, session hardening (Round 4), and role checks on every route. The authz sweep crawls every route as anonymous, student and an unrelated staff role.

## 3. Root cause analysis (this round)

1. **Inconsistent down payment description.** The cashier stored `Enrollment down payment` plus free text. Every other place printed `COALESCE(charge.description, remark)`, so once the DP moved onto the Tuition Fee the receipt and history said "Tuition Fee" and lost the term.
2. **No advance-payment state.** `check_down_payment_amount` raised an error when no Tuition Fee rule existed, so money a student brought could not be recorded at all.
3. **Excess netted across fees.** `summary()` computed one aggregate. A DP larger than the tuition silently paid other fees, and `apply_down_payments` moved the DP to *any* charge that could take it whole. That breaks "allocate to tuition; keep the excess as credit".
4. **Requirement not tied to the enrollment.** The minimum down payment was one global setting with no term, program or student, no history and no lock after payment.
5. **No way to record a financial exception.** The only way to enroll an unpaid student was to tick an approval, which mixes up approvals and money.

The first round's root causes (negative balance, assessment before enrollment, duplicate DP, term mixing, cashier fee edits) are in the earlier report.

## 4. Bugs identified and fixed (this round)

| # | Bug | Fix |
|---|---|---|
| M1 | DP description inconsistent / lost after allocation | `down_payment_description(year, semester)` stored on the row and derived for every display (`payment_rows`, receipts, collections, reports, student SOA) |
| M2 | DP refused when tuition not configured | Accepted as an advance ("Tuition Fee Not Yet Set"), held until a valid assessment exists |
| M3 | DP excess paid other fees | Per-charge allocation: the DP goes to the Tuition Fee only; `allocated` = amount due; the excess goes to `unapplied_credit` (audited `allocated` / `unapplied_credit` in `apply_down_payment`) |
| M4 | "Total Payments" counted money a charge did not absorb | New `allocated_payments`. Remaining = Σ owed per charge (never negative) |
| M5 | Previous balance not identifiable by term | `previous_by_term`, shown on staff and student pages |
| M6 | Accounting's DP list had no description | Description and note shown |
| M7 | Enrollment-requirement box still shown after check-in | Hidden once enrolled |
| M8 | Receipt reprints indistinguishable, not logged | Every print logged (`receipt_print`); second and later prints show REPRINT; no payment is created |

## 5. Implemented enrollment workflow

**New student**
1. Account, application, program, documents (existing pages).
2. Admissions/Registrar review and checklist approvals (existing checklist).
3. Accounting sets the down payment requirement (term / program / student).
4. The student sees requirement, paid amount and status on `/my-statement`.
5. The cashier finds them under **Pending Down Payments** and records **one** DP. A second is refused (form, service, DB key). A receipt is issued.
6. Accounting verifies the payment (another staff member).
7. The Registrar checks the student in (or uses the override).
8. The official assessment is generated and the DP is allocated to the Tuition Fee **once**.
9. The student sees the full statement and receipts.

**Existing student**
- Same flow per term. The previous term's charges stay on their charges and term, and are shown as **Previous Balance by term**. They can be paid any time.
- The new term gets its own requirement and its own single DP. An earlier term's DP is never reused; an unused one shows as unapplied credit.
- The regform keeps the curriculum rules (failed prerequisite → irregular, dependants blocked).

## 6. Implemented Accounting & Cashier workflow

**Accounting**
- **Down Payment Requirements:** set per term, program or student.
- **Financial Exceptions:**
  - deferral and arrangement satisfy the payment policy, but are not payments
  - a waiver is a `Waiver` credit: not a payment, not a collection
  - an adjustment corrects the charge amount and is audited
  - an exception is closed as fulfilled or cancelled with a reason; a cancelled waiver gets a contra entry, so the amount is owed again
- **Fee rules** (round 1).
- **Enrollment Assessments** list, which now includes the DP column.
- **Statements**, **Financial Reports**.

**Cashier**
- **Pending Down Payments**
- **Student Financial Profile**, on the payment page, with all 14 required fields
- Record the down payment, tuition or other-fee payments: partial and multiple; over-payment of a charge is refused
- Payment history with fee category, term and status
- **Receipt** (full) and the pre-printed form
- Reversal and revision (existing, audited)
- **Daily Collections**, by method, category and cashier, with the day's reversals
- **Cash Reconciliation**: counted vs expected cash, variance; once per cashier per day; a cashier only reconciles their own day

**Reports** (Accounting and Cashier): collections today / 7 days / month / custom / semester / academic year, split by down payment, tuition and other fees, and by method. Also outstanding total; unpaid, partially paid, fully paid and not-yet-assessed students; deferred payments; waived charges; unapplied credits; reversed transactions. All come from the same ledger functions as the pages.

## 7. Database changes

| Migration | Change | Rollback guard |
|---|---|---|
| `0016_dp_requirements_exceptions_reconciliation` | New tables: `down_payment_requirements` (unique term + target), `financial_exceptions` (FKs to student, applicant, term, assessment, charge, credit payment, override), `cash_reconciliations` (unique day + cashier) | Refuses while any of the three has rows (verified) |

No existing table is altered; no row is changed or deleted. Waivers reuse `payments` (method `Waiver`) and `payment_reversals`. Receipt prints reuse `finance_audit_log`. Earlier migrations this month: 0014 (override), 0015 (fee rule status).

## 8. Modified files (this round)

- **Code:**
  - `website/finance/service.py`: allocation, descriptions, requirements, exceptions, collections, reconciliation, reports, receipts
  - `website/finance/routes.py`: 6 pages
  - `website/finance/student_view.py`
  - `website/checkin/service.py`, `website/checkin/routes.py`: override deferral
  - `website/auth.py`: receipt, financial profile, review page
  - `website/views.py`: student receipt
  - `website/registration/routes.py`
  - `website/models.py`: 3 models
  - `website/schema_migrations.py`
- **New templates:** `finance/dp_requirements.html`, `finance/exceptions.html`, `finance/pending_down_payments.html`, `finance/collections.html`, `finance/reports.html`, `finance/receipt.html`.
- **Changed templates:** `finance/_balance_table.html`, `finance/_payments_table.html`, `finance/index.html`, `_accounting_nav.html`, `_student_payments_table.html`, `student_statement.html`, `update_payment.html`, `admin_enrollment_review.html`.
- **Tests:** `tests/test_2026_12_master.py` (new, 16 tests). Updated: `tests/test_down_payments.py`, `tests/test_audit_2026_r2.py`, `tests/test_audit_r4_authz_sweep.py`, `tests_unit/test_round2.py`, `tests_unit/test_round2_templates.py`, `tests_unit/test_round3.py`.

## 9. New features

See §5–§6. Also:
- The balance panel now follows the before/after lists of phase 9.
- The override panel shows the payment status and the deferral option.
- New sidebar entries: Pending Down Payments, Daily Collections, Financial Reports, Down Payment Requirements, Financial Exceptions.

## 10. Security improvements

- **Money actions are backend-enforced by role:**
  - Down payment requirements, exceptions and adjustments: accounting only.
  - Deferral by a Registrar: only through the override, with reason and confirmation.
  - Reconciliation: cashier (own day) or accounting.
  - Receipts: cashier or accounting. A student sees only **their own** receipts (another student's id redirects; tested).
- **Nothing that is not money counts as money:**
  - A deferral is not a payment, and a waiver is not a collection.
  - Collections exclude reversals, contra rows and every credit method.
  - Reprints create no transaction.
- **Audit trail.** Entries are written for: requirement create/update (with before/after, reason, paid count) and (de)activation; exception create/close; down payment allocation (allocated / excess); charge adjustment; reconciliation; every receipt print; override (enrollment audit log) linked to its deferral.
- **Validation:** all amounts go through Decimal `money()`. Dates are checked; reasons have minimum lengths; uniqueness is held by DB keys (one requirement per target, one reconciliation per cashier and day, one DP per term).
- **Earlier rounds still hold:** CSRF on every POST (browser-tested), row locks on charges, applicants and exceptions, the one-DP guard key, and the authz sweep over all routes including the new ones.
- **Secrets:** the uploaded zip contained `.env` with live credentials (see the earlier report). The returned zip omits it.

## 11. Automated test results

MariaDB 10.11 test database rebuilt from the pre-Phase-1 baseline plus all 16 migrations.

| Suite | Result |
|---|---|
| `pytest tests` | **318 passed**, 0 failed, 5 skipped (authz sweep, run separately), 1 xfailed (known Phase 1 subject-code issue) |
| `pytest tests_unit` | **131 passed** |
| `PGPC_AUTHZ_SWEEP=1 pytest tests/test_audit_r4_authz_sweep.py` | **5 passed** |
| Playwright browser tests (in `tests/`) | 6 passed |

`tests/test_2026_12_master.py` covers:

**Down payment description and allocation**
- same description on 7 screens: cashier, accounting, collections, full and pre-printed receipt, student statement, student receipt
- tuition not set → advance kept → rule added → allocated once
- assessment lower than the DP → excess credit, other fee still owed

**The prompt's worked examples**
- the phase 7 example: 13,500 assessment, 8,000 paid, 5,500 remaining
- the phase 9 example: 15,000 + 1,000 − 500 − 5,000 = 10,500

**Requirements and pending payments**
- requirement resolution, permissions, edit-after-payment reason, audit, page
- pending list and the 14-field financial profile

**Financial exceptions**
- deferral (roles, reason, duplicate, policy, cancel)
- waiver (not a collection, report, cancel restores)
- adjustment via the page, and cashier refusal

**Enrollment**
- override with deferral: separate exception linked to the override, not paid, nothing approved
- enrollment without DP refused, then allowed, then duplicate refused

**Collections, receipts, reports**
- collections by category, reversals, reconciliation variance, one per day, own-day only
- receipt fields, reprint, no new transaction, student own receipt only
- reports: all sections, status groups, every period, student blocked

**Academic term change**
- 2nd semester with a failed prerequisite: irregular, A 103 excluded, terms kept apart, previous balance by term, both DP descriptions

## 12. End-to-end test results

**Browser walk-through.** Playwright, real login forms, CSRF on, `tests` app on a live server:
1. Accounting sets a ₱2,000 term requirement and the minimum policy through the forms.
2. The cashier sees the student under Pending Down Payments and records the DP through the payment form. The option disappears afterwards.
3. The balance panel shows: Assessment Not Yet Generated, requirement ₱2,000, paid ₱2,000, Advance Payment Recorded, Remaining ₱0.00. No negative amount.
4. The full receipt shows the college name and logo, the O.R., `Enrollment Down Payment - 2026-2027 1st Semester`, the fee category, "Deductible from Tuition Fee." and REPRINT (the pre-printed form had printed it first).
5. The Registrar enrolls through the override (documents pending).
6. Assessment ₱13,500. The DP is applied to the Tuition Fee. A ₱3,000 tuition payment leaves **₱8,500** remaining; allocated payments are ₱5,000.
7. The cashier reconciles ₱5,000 counted: variance ₱0.00.
8. Reports show ₱2,000 down payment and ₱3,000 tuition collected, with 1 student partially paid.

**Through the Flask client.** The acceptance test (`tests/test_phase9_acceptance.py`) runs from account creation and application to enrollment.

## 13. Failed tests and resolutions (this round)

| Test | Cause | Resolution |
|---|---|---|
| `test_down_payments` remark/receipt (2) | Asserted the old `Enrollment down payment` text | Assert the required `Enrollment Down Payment - 2026-2027 1st Semester` and the deduction note |
| `test_down_payments` cashier page | The history now says "Applied to Tuition Fee → Tuition test" | Assertion updated |
| `test_audit_2026_r2` test 6, `tests_unit` template test | Asserted the word "Total Assessment" never appears before enrollment | Phase 9 requires "Total Assessment: Assessment Not Yet Generated". The tests now assert that wording **and** that no tuition amount or charge leaks |
| `tests_unit/test_round2` label | `Less: Enrollment Payment` → `Less: Enrollment Down Payment …` | Updated |
| `tests_unit/test_round3` | Asserted a DP is refused when no tuition is set | Phase 5 rule 6 requires accepting it as an advance; updated |
| `tests_unit` balance table | The template required `unapplied_credit` in the dict | Template made tolerant |
| Authz sweep | `/my-receipts/<id>` returned 200 to the seeded student (their own payment) | Added to the student allow-list. Access to another student's receipt is refused and tested |
| New tests (3, first run) | Accounting list lacked the DP description (real gap, fixed); requirements persisted across tests sharing a term (cleanup fixture); detached ORM object in the test | Fixed |

## 14. Remaining issues and limitations

- **Admissions role:** no separate "Admissions" role was created. Application review stays with the existing registrar/secretary/guidance/osa pages and permissions. Adding a role touches over 100 route checks and should be a decision of yours.
- **Scholarships:** discounts and vouchers stay on the existing Discount/Voucher pages. Scholarships are recorded as **waivers** (financial exceptions). There is no separate scholarship catalogue.
- **Payment allocation storage:** allocation uses `payments.assessment_id` (one charge per payment) plus per-charge computation. There is no separate allocation table, so one payment cannot be split across two charges. A DP larger than the tuition keeps the excess as credit, as required. Applying that credit to another fee or term needs an explicit transfer, which does not exist yet (deliberately: never automatic).
- **Student re-enrollment term:** students re-enroll for the **active** term (existing flow). They do not pick an arbitrary academic year/semester themselves; the Registrar and Accounting work with any term.
- **Old reports:** the old cashier "Generate Report" page is unchanged and still counts its own way. The new Financial Reports page is the reconciled one.
- **Receipts:** the pre-printed movable layout is unchanged except for the description (your uncommitted designer change was not touched). The new full receipt carries the logo and the complete field set.
- **Styling offline:** Tailwind is loaded from a CDN, so the screenshots from the offline test machine are unstyled. Production styling is unaffected.
- **No production data inspected:** `full.sql` contains no data.

## 15. Deployment and migration instructions

1. Back up:
   ```
   mysqldump --single-transaction --routines <db> > backup_before_0014_0016.sql
   ```
2. Deploy the code on the branch `accounting-enrollment-fixes`. Keep your existing `.env`.
3. Check what is pending:
   ```
   python scripts/migrate.py status
   ```
   Expect `0014`, `0015` and `0016` pending if round 1 was not deployed yet.
4. Apply:
   ```
   python scripts/migrate.py apply --backup-done
   ```
5. Restart gunicorn.
6. Accounting:
   - add the Tuition Fee and other fee rules with academic year/semester (**Assessments**)
   - set the term's down payment under **Down Payment Requirements**
   - choose **Minimum down payment** under **Enrollment Assessments → policy**
7. Verify the test flow on one test student before opening enrollment.
8. Rollback, if needed:
   ```
   python scripts/migrate.py rollback 0016_dp_requirements_exceptions_reconciliation --backup-done
   ```
   It refuses while requirements, exceptions or reconciliations exist; export them first.
