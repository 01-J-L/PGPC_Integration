# Report: Round 2026-12-E, change requests CR-1 to CR-4, the delete fix and the concurrency fixes

Branch `qa/2026-12-cr1-cr4`, from `main` (`b6b7d08`). The commits are listed in section 11.

> **What was and was not executed.** The workspace for this round had **no MySQL/MariaDB server** and
> **no copy of the production database**. The upload contains `full.sql`, which holds the schema only. So the
> safety steps of section 2 of the master prompt could not be done here: cloning, backup, migrating the clone,
> the baseline reconciliation, the duplicate audit on real data, and the role, term and concurrency runs against
> a live app. They are written as scripts and tests, and they are listed in section 10 for you to run on the
> clone **before** deploying. Every such case is marked **NOT RUN**, never PASS.
>
> **Executed here, all green apart from the 5 pre-existing failures:**
> - `python -m pytest tests_unit -q --ignore=tests_unit/test_perf_raw_db_pool.py` (that file cannot even be
>   collected, see BUG-E06): **345 passed, 5 failed**. Baseline before this round: 302 passed, 5 failed
>   and 1 collection error. All 5 failures and the error existed before this round; see BUG-E06/E07. The new file
>   `tests_unit/test_2026_12_e.py` has 43 tests and all of them pass.
> - Every template compiles (0 errors), and every new route is registered.
> - CR-4 receipt: HTML-to-PDF in Chrome vs. a PDF export of the `cath` sheet, field by field (section 3.4).
>
> **Written but NOT run here (each needs MySQL):** `tests/test_2026_12_e_change_requests.py` (19 scenarios),
> the full `tests/` suite, `scripts/reconcile_finance.py`, `scripts/audit_duplicates.py`, `scripts/migrate.py status`.

## 1. Summary

| Item | Result |
|---|---|
| CR-1 Max units | `programs.max_units` was **saved but never used** (BUG-E03). It is now used. Precedence: regform override → program → term → 26, and never below the regular load. The Registrar can override the limit on one form, with a reason and a log entry. Program and term values are validated. |
| CR-2 Regform Accounting block | An enrolled student's printed regform lists **every** valid down-payment O.R. with amount and date, plus the **balance from `summary()`**, the same function the SOA uses. SA students show "SA – no down payment required". Read-only and recomputed on every print. |
| CR-3a SA, no misc fee | Every **non-tuition** charge gets a `Waiver` credit (remark `SA - Misc Fee waived`). The charges themselves are untouched. Untagging the SA reverses the credits with contra entries. Forward-only; older assessments go through preview + Accounting apply. |
| CR-3b Irregular voucher | The voucher covers the tuition of normal subjects (advanced subjects count as normal). Back-subject tuition stays payable. There is **one** shared definition of a back subject (`registration/back_subjects.py`). The SOA and the regform show the regular/back split. Vouchers already returned can be previewed and adjusted by Accounting. |
| CR-4 Receipt | New template in the exact `cath` geometry (points/inches): Century Gothic, the workbook's leading spaces, an exact port of `SpellNumber`, MISC FEE / TUITION FEE label rule, calibration offset, test print, and admin-editable treasurer. |
| Delete fix | A student who **received money** can no longer be hard-deleted. **Archive** instead: the student is hidden and cannot log in, and payments and reports stay unchanged. Restore is available. |
| Concurrency | **BUG-E01 (Critical):** the same O.R. number could be saved by two cashiers at the same moment. Fixed with a primary-key guard table. **BUG-E02 (High):** a double submit of the application form could create two applications. Fixed with a row lock. |
| Flags | Every CR is behind a `system_settings` flag that defaults to ON, at Admin → `/admin/tools/feature-flags`. |
| Migrations | `0030` (sa_fee_waivers + `cr3_effective_from`), `0031` (archived_students), `0032` (receipt_number_guards). New tables plus `INSERT IGNORE` only; no ALTER, UPDATE or DELETE. |

**Your decisions (2026-12-06), applied:** program first for max units; every non-tuition line counts as Misc Fee
for an SA; advanced subjects are covered by the voucher; block the delete and archive instead.

## 2. Understanding summary (what the code does today, verified)

- **One payable account per term.** Payments are recorded on the Tuition Fee charge and overflow to the other fees
  (`allocate_group`). This is why CR-4 prints MISC FEE for a Garciano student: the voucher already covered the
  tuition, so the money really pays the other fees.
- **Garciano** = `garciano.is_garciano()` (PSGC address, else the typed city) through `finance.residency_of`. The
  voucher, the receipt label and the residency tuition all use it.
- **Max units** live in three places: `academic_terms.max_units` (INTEGER), `programs.max_units` (INTEGER,
  **DB default 26**) and `registration_forms.max_units` (NUMERIC(5,1), stored when the form is created).
  `registration/service.py` read **only the term**.
- **Cashier identity** on a payment is `payments.cashier_username` = the logged-in user's full name at the time.
  So the receipt shows the right collecting officer even after the staff account is deleted.
- **SA (2026-12-D)** waived only the down payment. **Voucher (2026-12-C)** = tuition − credits on it, one per term,
  token-guarded and row-locked.
- **Delete (2026-12-D)** archives the student to JSON, then hard-deletes everything, **payments included**.

## 3. Change requests

### 3.1 CR-1 Editable max units

**Design.** `configured_max_units(program, term)` gives (value, source). Precedence: program (when set and
> 0) → term → 26. `Context.max_units = max(configured, regular_load)`, as before. A form stores its limit at
creation, so changing a program or term **never rewrites existing forms**. `set_max_units()` overrides one
form. It is allowed while the form is a draft, including a finalized form reopened under the existing rules (also
after check-in). The roles are Registrar and Admin, checked on the server. A reason is required. The value must be
numeric, > 0, ≤ the upper bound (`regform_max_units_upper_bound`, default 60), a multiple of 0.5, and not below the
units on the form or the regular load. Each override writes `registration_form_changes` (action `max_units`) with
who, when, before, after, reason and the computed limit and source. A curriculum change keeps an override and
re-applies only the regular-load floor. Program and term screens validate whole units, 1..60. A blank program
uses the term's value (program changes are audited as `program_max_units`). The HTML input no longer stops at 50.

**Files:** `registration/service.py`, `registration/routes.py`, `templates/registration/form.html` (Limit box
shows the source and an *Edit* dialog), `auth.py` (`_unit_limit_from_form`, program save, term add/edit),
`templates/admin_program_form.html`. **Migration:** none. **Data impact:** none (only new forms).

> **Deploy check (important).** With "program first", every program that still has the DB default **26** beats a
> term set to **40** (`scripts/set_regform_max_units_40.sql` set the terms to 40;
> `set_program_max_units_40.sql` may or may not have been run). Run this read-only query first and fix the
> programs (set 40, or blank = use the term) **before** switching on: or keep `cr1_program_max_units` OFF:
> `SELECT p.program_id, p.title, p.max_units AS program_max, t.max_units AS active_term_max FROM programs p CROSS JOIN academic_terms t WHERE t.is_active = 1 AND (p.max_units IS NULL OR p.max_units <> t.max_units);`

**Verify:** registrar: open a draft regform → *Limit* box → *Edit* → 27.5 + reason → history shows it.
Manage Programs → set 30 → a **new** form gets 30, and an old form keeps its value.

### 3.2 CR-2 OR number, down payment and balance on the Accounting arm

**Design.** `finance.regform_accounting_block()` returns None unless the student is **checked in** for the term
and has a valid down payment or an SA tag. `valid_down_payments()` lists **all** non-reversed down payments (the old
arm used `LIMIT 1`). The balance is `summary()['remaining']`, the SOA's number: total − valid payments − credits,
plus previous balance, never negative. "(incl. prev. …)" is shown when a previous balance exists. Nothing is stored.
With the flag ON, the 2026-12-D arm (which also showed before enrollment) is replaced.

**Files:** `finance/service.py`, `registration/routes.py`, `templates/registration/print.html`.
**Verify:** print an enrolled student's regform → O.R., amount and date per down payment, then *Balance*. It equals
Statement of Account → Remaining.

### 3.3 CR-3 Student Assistant and voucher rules

**(a) SA, no Misc Fee** (`finance/sa_waivers.py`, table `sa_fee_waivers`)
- Misc = every non-tuition charge of the term assessment (your decision). The waiver is the charge minus every
  credit already on it, so it never exceeds the charge and a second run adds nothing.
- It is a `payments` row (`Waiver`, `SA - Misc Fee waived`) plus a `sa_fee_waivers` row, audited as
  `sa_misc_waiver`. It is not a collection, because `VALID_COLLECTION_WHERE` excludes `Waiver`.
- **Automatic** only when the assessment was generated after `cr3_effective_from`, which migration 0030 sets.
  This happens when the term assessment is generated or regenerated for an SA, or when such a student is tagged.
- **Untag** → `reverse_all()`: a `Reversal` contra entry and a `payment_reversals` row per waiver, audited as
  `sa_misc_waiver_reversed`. The waiver row is kept as `reversed`.
- **Existing data:** Accounting → Student Assistants → *Existing data*
  (`/accounting/enrollment-finance/existing-data`) lists the current balance, new balance and difference per
  student. *Apply to ticked students* is for Accounting only and uses a row lock, so it is safe on a double click.

**(b) Irregular voucher**
- `registration/back_subjects.line_kind()` is the single rule: `source='back_subject'` **or** an earlier
  year/semester counts as back; a later one is advanced (normal). It is used by the voucher, `tuition_split()`
  (SOA and regform), and the irregular masterlist (`admin_tools/irregular.py` now calls it).
- `voucher_coverage()`: covered = normal units × **the rate stored on the assessment** (capped at the tuition).
  Voucher = min(tuition − credits, covered). A flat legacy tuition without a rate cannot be split: it is fully
  covered and flagged on the voucher page.
- "Only back subjects" gives voucher 0, with a clear message. A back subject added **after** the voucher stays
  payable automatically, because the voucher row is not changed. If a subject is removed, the existing rule
  refuses to lower the tuition below what is credited.
- Vouchers **already returned**: the *Existing data* page lists them (returned, rule amount, difference).
  Accounting's *Adjust* reverses the old voucher credit (kept) and records one at the rule's amount
  (`payment_revisions`, audit `voucher_adjust_irregular`). The original row is never edited.
- SOA: *Tuition – regular subjects (N units)* / *Tuition – back subjects (N units, not covered by the voucher)*.
  The printed regform has the same two sub-rows.

**Files:** `finance/service.py`, `finance/sa_waivers.py` (new), `finance/student_assistants.py`,
`finance/student_view.py`, `finance/routes.py`, `registration/back_subjects.py` (new), `admin_tools/irregular.py`,
templates `finance/cr3_existing_data.html` (new), `_student_soa_summary.html`, `return_voucher.html`,
`registration/print.html`, `finance/student_assistants.html`, `models.py` (`SaFeeWaiver`), migration 0030.

### 3.4 CR-4 Official receipt in the `cath` format

**Reference read from the workbook** (`openpyxl`; the VBA was extracted from `vbaProject.bin` with a small
read-only CFB/MS-OVBA decoder):
- Print area A1:G35, portrait, paper code 161, margins L 0.2756 / R 0.1181 / T 0.748 / B 0.748 in.
- Columns are stored in Calibri-11 characters (7 px) → A 6, B 45, C 55.5, D 43.5, E 39, F 5.25, G 51 pt =
  **3.406 in**.
- Rows: the given heights, **except rows 8, 17, 25 and 31, which have no explicit height and use the sheet default
  16.5 pt** (the prompt said 15). Total **512.25 pt (7.11 in)**. Page **3.8 × 8.611 in**.
- Fonts, sizes, bold, alignment and **leading spaces** are per cell, exactly as in the sheet. D32 *ISSUED BY:* is
  bold italic. The text spills like Excel does (single cells) and is clipped at merges.
- `SpellNumber` (Module3) is ported **exactly**, including its quirks. The prompt's "One Thousand Pesos and 00/100"
  is not what the macro prints:

  | Amount | Workbook prints |
  |---|---|
  | 1,000 | `One Thousand  Pesos Only` (double space) |
  | 1,000.50 | `One Thousand  & 50/100 Pesos Only` |
  | 0.05 | `No Pesos & 5/100 Pesos Only` |
  | 1 | `One Peso Pesos Only` |
- Date: cell B8 is `=TODAY()` formatted **mm/dd/yy**, and that is the default. The setting also offers
  MM/DD/YYYY and "August 05, 2025". The receipt prints the **payment date**, so a reprint is identical.

**Implementation.** `finance/receipt_cath.py` (geometry, SpellNumber, values) and
`templates/finance/receipt_cath.html`, which uses `@page { size: 3.8in 8.611in; margin: 0 }`, absolute boxes in
pt, Century Gothic with fallbacks, and a `translate(x mm, y mm)` calibration offset. `/cashier/print-receipt/<id>`
uses it when `cr4_receipt_cath_format` is ON; `?layout=movable` still opens the old designer layout.
`/cashier/print-receipt/test` prints the workbook sample. `/cashier/receipt-settings` holds the offset and date
format (cashier, accounting, admin) and the place, treasurer and title (**admin only**, audited). The label rule is
display only. Collecting officer = `payments.cashier_username` (who recorded it), uppercased. Payor = SURNAME
GIVEN NAMES + middle initial.

**Overlay evidence** (`docs/evidence/cr4/`, produced with `scripts/receipt_overlay.py`):
- Excel is not available here, so the `cath` sheet was exported with LibreOffice. Both renderers used the same
  substitute font for Century Gothic.
- **Y positions** of every field: within **±0.6 mm**.
- **X positions:**
  - Fields in column B: within **0.05 mm**.
  - Fields in columns D–G: 2–5 mm off in the plain LibreOffice export (`lo_compare.txt`), because LibreOffice
    sizes columns from Carlito's real digit width (5.55 pt per character) instead of Excel's whole 7-pixel digit
    (5.25 pt). This is confirmed by probing LibreOffice's column edges: B, C, D start at 5.8 / 53.4 / 112.0 pt,
    against Excel's 6 / 51 / 106.5 pt.
  - With the column widths forced to Excel's geometry (`cath_libreoffice_excel_column_geometry.pdf`), **every
    field is within 0.6 mm** (`excelgeom_compare.txt`, `overlay_excel_geometry.png`).
- **Final acceptance must use Excel's own PDF on the school PC.** Export the `cath` sheet to PDF from Excel, print
  the test receipt to PDF from Chrome at 100% with margins None, and run
  `python scripts/receipt_overlay.py excel.pdf html.pdf overlay.png`. It prints the dx/dy per field and flags
  anything over ±1 mm. Then fine-tune with the offset setting.

### 3.5 CR-5 General
All new actions are checked on the server: registrar/admin for max units; accounting for SA apply and voucher
adjust (admin may view); admin for archive, restore and flags; admin for the treasurer. Money actions use the
existing patterns: a `PaymentSubmission` token (voucher adjust), `SELECT … FOR UPDATE` on the applicant (SA
apply, voucher adjust), and disable-on-submit buttons as an extra layer.

## 4. Delete fix (master prompt 4.4)

**Confirmed by reading the code:** `delete_student.delete()` deletes `payments` rows. Past `collection_totals()`,
daily cash reports and cashier totals therefore drop after the money was remitted, and O.R. numbers leave
unexplained gaps.

**Chosen fix** (your decision; it is the only option that never changes a past total): a student with any
**money received** (cash, GCash, bank, check, reversed ones included, because they still appear in the
reversed-payments report and the O.R. run) cannot be hard-deleted. The delete page shows why and offers
**Archive**:
- archive row in `archived_students`, with typed confirmation and reason, audited;
- the student is hidden from the application lists (`_get_all_applications_and_stats`) and cannot log in;
- nothing is deleted;
- *Restore* at `/admin/tools/archived-students`.

A student with **no** money (only credits, or nothing) can still be deleted as before. Staff accounts:
receipts keep the cashier's name because it is stored on the payment row. Flag `delete_block_with_payments`
can switch this off.

**Not hidden yet** (follow-up if you want them hidden too): the registrar's regform list, check-in queue,
section masterlists and finance statements. These keep showing an archived student's term records, which
matches "payments and reports stay as they are".

## 5. Role test matrix

| Role | Change in this round | Automated coverage | Status |
|---|---|---|---|
| Admin / superadmin | flags page, archive / restore, treasurer settings, program & term max units | integration tests written | NOT RUN |
| Registrar | regform max-units override, regform print block | integration tests written | NOT RUN |
| Cashier | receipt print (cath), test print, calibration; cannot override max units / apply SA / adjust voucher | integration + unit (render) | unit PASS, integration NOT RUN |
| Accounting | SA tag/untag with waiver, existing-data preview, apply, voucher adjust | integration tests written | NOT RUN |
| Secretary, OSA, guidance, faculty | no change; the existing `test_audit_r4_authz_sweep.py` covers URL blocking | existing | NOT RUN |
| Student | SOA tuition split; archived student cannot log in; cannot reach new staff routes | integration tests written | NOT RUN |

The full per-role sweep (section 4.1) needs the app running on the clone:
`PGPC_AUTHZ_SWEEP=1 pytest tests/test_audit_r4_authz_sweep.py` and `scripts/smoke_pages.py` for each role.

## 6. Term change, reconciliation and concurrency (sections 4.3–4.5)

- **Term change before/after table:** NOT RUN (needs the clone). Code facts relevant to it: SA tags, waivers,
  vouchers (`voucher_returns` by school year + semester) and down payments are per term. A new term never inherits
  them. A form's max units is stored per form; a new term's forms use that term's (or program's) value.
- **Reconciliation:** `scripts/reconcile_finance.py` (read-only; `SET SESSION TRANSACTION READ ONLY`) checks
  R1 collections by day and cashier against `collection_totals()`, R2 SOA balance against the ledger, R3 voucher
  and waiver caps, and R4 O.R. duplicates and gaps (explained by reversals / `deleted_student_archive`).
  Before/after deletion: NOT RUN. With the delete fix, deleting a student with payments is refused, so the "after"
  totals cannot change.
- **Duplicate audit:** `scripts/audit_duplicates.py` (read-only) covers U1–U8: same person by name + birthdate,
  e-mail, student / control / O.R. numbers, per-term duplicates and two active terms. It never merges. NOT RUN.
- **Concurrency findings (by code reading):**

| Case | Finding | Status |
|---|---|---|
| Same O.R., two cashiers | SELECT-then-INSERT race (BUG-E01) | fixed: guard table (PK); test with two threads written |
| Payment double click | token consumed atomically (`payment_submissions` PK) | already safe |
| Voucher twice | token + applicant row lock + one `voucher_returns` per term | already safe; test added |
| SA tag twice | row lock on `(student, term)` + unique key | already safe |
| SA waiver apply twice | applicant row lock + recomputed plan (waives 0 the second time) | safe by design; test added |
| DP twice | `down_payment_guards` | already safe |
| Regform finalize / create twice | form row lock / unique `(student, term)` | already safe |
| Check-in twice | unique `(student, term, active)` | already safe |
| Application double submit | two SELECT checks, no lock (BUG-E02) | fixed: `SELECT … FOR UPDATE` on the student account |
| Account created twice | `student_users.email` UNIQUE | safe for the same e-mail; same person with two e-mails → audit U1 |
| Two terms activated at once | not changed this round | NOT RUN; audit U8 detects it |
| Student / control number sequence | `FOR UPDATE` on the sequence rows (Round 4) | already safe |

A UNIQUE index on `payments.receipt_number` was **not** added (rule 2.7). Run `audit_duplicates.py` U6 first; if it
is clean, the index can be added in a later migration and the guard table kept as a second layer.

## 7. Bug log

```
BUG-E01 | Critical | Cashier | Two cashiers save the same O.R. number for two students at the same moment | second refused | both saved
  Root cause: finance/service.py _payment_input: SELECT id FROM payments WHERE receipt_number=... then INSERT; the
  SELECT cannot see the other uncommitted insert and payments.receipt_number has no unique key | Fix: receipt_number_guards
  (PK) inserted in the same transaction (_claim_receipt_number) | Data impact: none | Test: test_bug_e01_... | Fixed
BUG-E02 | High | Student | Double-click / two tabs on Submit Application | one application | two applicants rows
  Root cause: auth.py submit_application: duplicate checks are plain SELECTs | Fix: SELECT ... FOR UPDATE on student_users
  row before the checks | Data impact: none (existing duplicates: audit U3) | Test: manual / load_test | Fixed
BUG-E03 | High | Registrar | Set program Max Units 40, create a regform | limit 40 | limit = term value
  Root cause: registration/service.py Context used academic_terms.max_units only | Fix: CR-1 precedence | Data: none | Tests: CR-1 | Fixed
BUG-E04 | Medium | Admin/Registrar | Program or term Max Units "abc" / blank / 26.5 | validation message | DB error / 500 or 0
  Root cause: auth.py program save, academic-term add/update wrote request.form values unchecked | Fix: _unit_limit_from_form | Fixed
BUG-E05 | Critical | Admin | Delete a student who paid | past totals unchanged | payments deleted, past collections drop
  Root cause: admin_tools/delete_student.py PLAN deletes payments | Fix: block + archive (section 4) | Data: none | Tests: delete_* | Fixed
BUG-E06 | Low | Tests | pytest tests_unit | green | 1 collection error + 4 failures
  Root cause: tests_unit/test_perf_raw_db_pool.py and test_perf_indexes_migration.py test website/raw_db_pool.py and
  migration 0029_perf_indexes, which are NOT in this code base (likely a perf commit missing from the upload) | Not fixed:
  0029 is left free; please check the upload | Open
BUG-E07 | Low | Tests | test_delete_plan_follows_the_sql_script_order | green | fails (pre-existing)
  Root cause: scripts/delete_one_student.sql in the working tree lacks the 2026-12-D tables the plan has | Not fixed (SQL
  script outside this scope) | Open
BUG-E08 | Medium | Registrar print | Student with 2 down payments, or not yet enrolled | all ORs, only when enrolled | first OR only,
  shown before enrollment | Root cause: valid_down_payment() LIMIT 1; arm not gated | Fix: CR-2 | Fixed
```

Section 4.6 items checked by reading the code:
- **Money:** all new money math uses `Decimal` and `money()`, never float. Half units multiply at the stored rate.
- **Dates:** new rows use `today_ph()` / `now_ph()` (Manila).
- **Names:** receipts keep Ñ and apostrophes (tested).
- **CSRF:** every new POST has the global CSRFProtect plus an explicit token field.
- **Not done:** pagination and performance of the existing-data page (it runs `summary()` once per SA; SA lists
  are small), and print tests in Chrome/Edge on the school printer.

## 8. Tests

- `tests_unit/test_2026_12_e.py` (43, **run here, pass**):
  - CR-1 precedence and validation;
  - back-subject rule and voucher coverage, including the master prompt's 18 + 3 unit example (₱5,400 covered,
    ₱900 payable);
  - SA waiver plan;
  - SpellNumber (10 cases) and receipt geometry;
  - labels and dates;
  - page rendering for the receipt, settings, existing data, delete/archive, and the regform block and split;
  - migrations.
- `tests/test_2026_12_e_change_requests.py` (19 scenarios, **NOT RUN**): every CR-1/2/3 case in the master prompt,
  including SA + Garciano + irregular, a back subject added after the voucher, a double "Return voucher",
  existing-data preview/apply/adjust, the receipt label rule and roles, archive/restore, and the two-thread O.R. race.
- Updated tests:
  - `test_phase3_regform.world` creates its program with `max_units NULL`, so the term limit applies as before.
  - `test_2026_12_d` migration-order test now looks the five migrations up instead of taking the last five.
  - The two hard-delete tests run with `delete_block_with_payments=0`, so the legacy mechanics stay covered.

## 9. Deployment and rollback

**Before the window (clone `pgpc_qa`):**
1. `mysqldump` backup; record the file name (docs/BACKUP_RESTORE.md).
2. `python scripts/migrate.py status` → `apply --backup-done` → `status` (0030, 0031 and 0032 applied).
3. `python -m pytest tests -q` and `python -m pytest tests_unit -q`.
4. `python scripts/audit_duplicates.py > dup_before.txt` and `python scripts/reconcile_finance.py --json > rec_before.json`.
5. Run the **max-units deploy check** (3.1) and fix the programs.
6. `scripts/receipt_overlay.py` with Excel's PDF; set the offset.

**Window:**
1. Backup.
2. Deploy the code (`deploy_vps.sh`).
3. `python scripts/migrate.py apply --backup-done`. 0030 stamps `cr3_effective_from` = now.
4. Restart gunicorn.
5. `python scripts/smoke_pages.py`.
6. `python scripts/reconcile_finance.py` must print RESULT: OK.
7. Admin → Feature flags: all ON (switch any off if a problem shows).

**Rollback:**
- **First line:** switch the flag off. This needs no deploy and loses no data.
- **Code rollback:** redeploy `b6b7d08`. The three new tables are simply ignored by the old code. SA waiver rows
  remain valid `Waiver` credits; reverse them through the payment history if the old rule is wanted.
- **Schema rollback**, only after the code rollback:
  `python scripts/migrate.py rollback 0032_receipt_number_guards --backup-done`, then 0031 and 0030. The rollback
  guards refuse to drop tables that hold rows unless `--force` is used.

## 10. NOT RUN here (please run on the clone)

- the full `tests/` suite, including the new file;
- `reconcile_finance.py` before/after a delete attempt;
- `audit_duplicates.py`;
- the per-role URL sweep;
- the term-change before/after table (activate the next term, switch back);
- concurrency scripts against a running server (two-thread O.R. test is in the suite);
- printing in Chrome and Edge on the real form;
- the Excel-PDF overlay.

## 11. Decisions to confirm before deploy

1. **Max units:** fix programs still at 26 (deploy check 3.1), or keep `cr1_program_max_units` OFF until then.
2. **Misc Fee for SA** = every non-tuition line (confirmed). Should an SA's down payment already paid toward misc
   fees become an unapplied credit (current behavior) or be refunded?
3. **Advanced subjects** = covered (confirmed).
4. **Receipt date format:** default **mm/dd/yy** as in the `cath` sheet. Alternatives: MM/DD/YYYY, "August 05, 2025".
5. **Collecting officer** = the cashier who recorded the payment (`cashier_username`), not whoever reprints.
   **Payor** = SURNAME GIVEN NAMES + middle initial (the sample has no middle name).
6. **Already-returned vouchers and existing SAs:** nothing changes until Accounting presses Apply/Adjust on
   *Existing data*.
7. **Delete fix:** block + archive (confirmed). Should archived students also disappear from regform lists,
   check-in and masterlists (section 4)?
8. **Organization discount on an irregular voucher:** the voucher is min(tuition − credits, covered tuition), so a
   discount first reduces the back-subject part the student would pay.
9. **BUG-E06:** the upload seems to be missing `website/raw_db_pool.py` and migration `0029_perf_indexes`. Please
   check before merging.

## 12. Follow-up (2026-12-06, after review of the uploaded working tree)

- **Not merged.** The uploaded checkout was `main` (`b6b7d08`) with copies of this round's *new* files only; the
  edits to existing files and migrations 0030-0032 exist only on this branch, so none of the CRs were active
  (`pytest tests_unit` on that tree: 31 failed). Merge with `git merge --ff-only qa/2026-12-cr1-cr4`.
- Re-run on this branch: `pytest tests_unit` **348 passed, 5 failed** (the 5 pre-existing failures of BUG-E06/E07).

```
BUG-F01 | Medium | Cashier/Accounting | Revise a cash payment's amount | the corrected payment carries its O.R. no. |
  saved with no O.R. no. (receipt prints blank O.R., O.R. run has a gap)
  Root cause: templates/finance/_payments_table.html Revise dialog never asked for an O.R.; auth.py revise_payment route
  called finance.revise_payment(...) without receipt_number (the service already accepted it) | Fix: optional prompt
  "O.R. no. of the corrected payment" for cash/GCash/bank/check (not for credits), passed through; the existing
  _payment_input duplicate check + receipt_number_guards apply, so re-using the original O.R. is refused |
  Data impact: none (existing revisions unchanged) | Tests: tests_unit/test_2026_12_f.py (3) | Fixed
```

Decision to confirm: a revised payment gets a **new** O.R. (the original stays with the reversed payment), and
re-using the original O.R. number is refused. If the school re-uses the same O.R. for a correction, say so.
