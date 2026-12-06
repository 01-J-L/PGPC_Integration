# Report: Round 2026-12-G, second QA pass on the round-E branch

Branch `qa/2026-12-cr1-cr4`, on top of round E (`48564a3`..`f305b2c`) and BUG-F01 (`0973dad`). Round E's report
(`docs/REPORT_2026-12_E_CHANGE_REQUESTS_QA.md`) is still the reference for CR-1 to CR-4, the delete fix and
the decisions you confirmed. This round is an independent review of that work plus the parts of the master
prompt that round E left open: term change, concurrency and authorization.

> **What was and was not executed.** As in round E, this workspace has **no MySQL/MariaDB server and no copy of
> the production database**. Nothing here touched any database.
>
> **Executed here:**
> - `pytest tests_unit` (without the uncollectable `test_perf_raw_db_pool.py`): **367 passed, 5 failed**. The 5
>   failures are the pre-existing BUG-E06/E07. The new file `tests_unit/test_2026_12_g.py` has 19 tests, and all
>   of them pass.
> - All 218 templates compile and 393 routes are registered.
> - A **DB-free authorization sweep**: 3,332 requests covering 392 URL rules × GET/POST × 7 sessions (anonymous,
>   student, cashier, OSA, guidance, secretary, faculty). With no database, a request that is *blocked* comes back
>   as a redirect or 401/403 before any query runs. A request that gets *through the role gate* shows up as
>   200 or 500 (500 = "connection refused"). That makes every gate visible without a server (section 3).
>
> **Written but NOT run** (they need MySQL): `tests/test_2026_12_g_races.py`, two-thread races that reproduce
> BUG-G04 and G05.

## 1. Summary

| Bug | Severity | One line |
|---|---|---|
| G01 | High | A stale tab could **close a term that was no longer active**. That reverted every student the newly opened term had moved. It could also re-open the active term. |
| G02 | Medium | The **active term could be deleted**, and deleting a term that has records showed a raw FK error. |
| G03 | High | Two accounts (two e-mails) could both be **verified for the same Old Student ID**. |
| G04 | **Critical** | **Two vouchers for one student and term** when two cashiers (or two tabs) press *Return voucher* together. The same flaw affected the SA waiver and the voucher adjustment. |
| G05 | **Critical** | An **organization discount could be applied twice** (double click), because it had no lock, no token and no unique key. |
| G06 | **Critical** | A cash payment saved while an admin was deleting the same (payment-free) student was **deleted with no archive copy**. |

No migration, no schema change, no change to any existing row. Every fix is a lock or a refusal on the way in.

### The root cause behind G04, G05 and G06 (applies to future code too)

MySQL's default isolation is **REPEATABLE READ**. A transaction's *plain* `SELECT`s all read the snapshot taken
at its **first** plain read. Taking a row lock with `SELECT … FOR UPDATE` later does **not** refresh that
snapshot. So the common pattern

```
read something  →  SELECT … FOR UPDATE (wait for the other request)  →  plain SELECT "already done?"  →  INSERT
```

re-checks against data from **before** the other request committed, and the check passes twice. Only a
*locking* read (`FOR UPDATE` / `LOCK IN SHARE MODE`) or a DB unique key sees the latest committed rows. Round C/E
code used the lock-then-plain-check pattern for the voucher, and round E used it for the SA waiver and voucher
adjustment. Round E's BUG-E02 fix is **not** affected: there the lock is the transaction's first statement, so the
snapshot is taken after it.

**Rule for new code:** after a row lock, every re-check that decides whether money may be credited or deleted
must be a locking read, or must be backed by a PRIMARY/UNIQUE key (as `down_payment_guards` and
`receipt_number_guards` are).

## 2. Bug log

```
BUG-G01 | High | Admin/Registrar, term change | Tab A shows term 1 active. Tab B opens term 2 (students moved to
  'Eligible for Enrollment'). Tab A presses Close on term 1 | refused, nothing changes | every 'Eligible' student
  reverted to 'Enrolled' while term 2 stays active; opening the active term again re-ran the move
  Root cause: auth.py admin_toggle_academic_term acted on the posted action without reading the term's current
  state | Fix: lock all term rows (SELECT ... FOR UPDATE), term_toggle_refusal() decides from the CURRENT state;
  a stale request rolls back with a message | Data impact: none | Tests: test_g01_* (5) | Fixed

BUG-G02 | Medium | Admin/Registrar | Delete the active term; delete a term that has regforms but no applicant with
  that academic_year | refused with a clear message | active term deleted (no active term left); raw "Cannot delete
  or update a parent row" | Root cause: admin_delete_academic_term only counted applicants by year_name | Fix:
  term_delete_refusal() blocks the active term; errno 1451 becomes a plain message (the RESTRICT FKs already stop
  the delete) | Data impact: none | Tests: test_g02_* (3) | Fixed

BUG-G03 | High | Student sign-up | Two tabs / two e-mails sign up with the same Old Student ID at the same time, or
  one verifies after the other's sign-up check | one verified account per ID | both verified
  Root cause: the ID is checked only at sign-up (plain SELECT, no lock, no unique key: unverified duplicates are
  legitimate); verify-otp never re-checked | Fix: at verification, GET_LOCK on the ID, refuse when another
  VERIFIED account holds it, RELEASE_LOCK in finally | Data impact: none (existing duplicates: audit U4a) |
  Tests: test_g03_* (3) | Fixed

BUG-G04 | Critical | Cashier/Accounting | Two cashiers (or two tabs, different tokens) press Return voucher for the
  same student together | one voucher | two voucher_returns rows + two Voucher credits
  Root cause: finance/service.py apply_voucher reads the term (plain read = snapshot) before the applicant
  FOR UPDATE; voucher_quote's "already returned" check is a plain read of that old snapshot; voucher_returns has no
  unique key. Same pattern: sa_waivers.apply (plan() plain reads -> SA misc fee waived twice from two Accounting
  tabs or tag + apply at once) and adjust_irregular_voucher (stale voucher rows)
  Fix: voucher_quote(locking=True) / irregular_voucher_check(locking=True) read the voucher return, tuition and
  credits with FOR UPDATE; sa_waivers.apply re-reads each charge and its credits with locking reads and waives only
  what is left | Data impact: none (existing doubles: audit U7 / reconcile R3) | Tests: test_g04_* (4 unit),
  tests/test_2026_12_g_races.py (NOT RUN) | Fixed

BUG-G05 | Critical | Cashier/Accounting | Double-click "Apply discount" | one discount | two Discount credits
  Root cause: auth.py apply_org_discount checks student_discounts_applied with a plain SELECT; no lock, no token,
  no unique key | Fix: apply_organization_discount locks the applicant row and checks with a locking read
  | Data impact: none (existing doubles: query in section 5) | Tests: test_g05_* (unit), race test (NOT RUN) | Fixed

BUG-G06 | Critical | Admin delete vs Cashier | Admin opens Delete for a student with no payments; a cashier records
  a cash payment for that student; admin confirms | delete refused | payment deleted, and missing from the archive
  Root cause: admin_tools/delete_student.py delete() decides and copies with plain reads (preview snapshot) but
  DELETEs with current reads | Fix: after the applicant lock, lock the student's payments and refuse if money was
  received; copy each table with SELECT ... FOR UPDATE so the archive equals what is deleted; archive()'s
  "already archived" check is a locking read | Data impact: none | Tests: test_g06_* (3) | Fixed
```

Pre-existing items still open from round E: **BUG-E06** (the upload lacks `website/raw_db_pool.py` and migration
`0029_perf_indexes`) and **BUG-E07** (`scripts/delete_one_student.sql` is behind the delete plan).

## 3. Authorization sweep (DB-free, section 4.1 of the master prompt)

- **Anonymous / student → staff routes:** nothing gets through except the login, password-reset and faculty
  self-registration pages under `/admin` and `/admin-load/`. A self-registered faculty account waits for the dean's
  approval before it can sign in.
- **Cross-role access that passes the route gate.** I checked each one in the code, and each is intentional:

| Role | Reaches | Why it is fine |
|---|---|---|
| Cashier | `/accounting/enrollment-finance/*` (view), receipt tools | `VIEW_ROLES`; every change is checked again in the service (`_require_accounting`) |
| Secretary | CMS pages (content, news, FAQs, slider, programs, faculty list) | the secretary's dashboard |
| OSA / guidance | enrolled list, messenger, grade card, student statement | explicit `allowed_roles` lists |
| Cashier, OSA, guidance, secretary | check-in item approve/revoke | each office approves its own checklist items (checked per item in `checkin.service`) |

- The sweep script is `scripts/authz_sweep_nodb.py`. Re-run it after any route change. On the clone, the full
  sweep with real data is still `PGPC_AUTHZ_SWEEP=1 pytest tests/test_audit_r4_authz_sweep.py`.

## 4. Term change (section 4.3), code facts

| Action | Before this round | Now |
|---|---|---|
| Open a term | moves every `Enrolled` applicant to `Eligible for Enrollment`, deactivates all terms, activates this one | same, but only if this term is inactive *at that moment*; all term rows are locked first |
| Open the active term again (stale page) | re-ran the move | refused, nothing changes |
| Close a term that is no longer active (stale page) | reverted every `Eligible` student to `Enrolled` while another term stayed active | refused, nothing changes |
| Two admins open two terms at once | serialized by the full-table UPDATE; the last one won | serialized by the row lock; the second sees the new state |
| Delete the active term | allowed | refused |
| Delete a term with forms, assessments or check-ins | blocked by RESTRICT FKs with a raw error | blocked with a plain message |

SA tags, waivers, vouchers, down payments and max units stay per term, as round E describes. The before/after
table with real students still needs the clone (open term 2, switch back, compare `reconcile_finance.py`
outputs).

## 5. Deployment and rollback

There is **no new migration**. Round E's steps (section 9 of that report) apply unchanged, plus:

1. On the clone: `python -m pytest tests/test_2026_12_g_races.py -q` (both tests must pass) together with the full
   `tests/` suite.
2. Read-only check for doubles that G04/G05 may already have created in production:

```sql
-- vouchers returned twice for one student and term
SELECT student_id, school_year, semester, COUNT(*) n FROM voucher_returns
GROUP BY student_id, school_year, semester HAVING n > 1;
-- the same organization discount applied twice to one student
SELECT student_id, org_discount_id, COUNT(*) n FROM student_discounts_applied
GROUP BY student_id, org_discount_id HAVING n > 1;
-- one Old Student ID on several verified accounts
SELECT old_student_id, COUNT(*) n FROM student_users
WHERE is_verified = 1 AND old_student_id IS NOT NULL AND old_student_id <> '' GROUP BY old_student_id HAVING n > 1;
```

   Report anything found to Accounting or the Registrar. **Do not delete or merge** (rule 2.7). A wrong extra credit
   is corrected with *Reverse* in the payment history, which writes a contra entry.

**Rollback:** redeploy `0973dad` (round E + F01). Nothing in the database depends on this round.

## 6. Decisions / questions for you

1. **Sign-up with an Old Student ID already held by an unverified account (pre-existing).** Sign-up silently
   *deletes* that unverified account when the e-mail differs. So someone typing your ID while you are waiting for
   your OTP removes your pending account. Keep this, or refuse and point to the Registrar instead?
2. **Same student, two applicant rows.** The voucher and the org discount are "one per applicant row", not one per
   student account. Tighten to one per student account (`student_user_id`)?
3. Carried over from round E, still open: should archived students also disappear from the regform list,
   check-in and masterlists? Should an SA's down payment already paid toward misc fees stay as unapplied credit or
   be refunded? And the missing perf files (BUG-E06).

## 7. Commits in this round

- `BUG-G01..G03`: term open/close and delete guards; one verified account per Old Student ID
- `BUG-G04/G05`: money re-checks after a row lock use locking reads
- `BUG-G06`: delete re-checks money and copies rows with locking reads
- `QA`: round-G report, race tests, DB-free authorization sweep script
