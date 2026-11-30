# PGPC — Round 3 (2026-11-30): enrollment QA, official REG. FORM, down-payment limit, course carousel

Scope: the end-to-end enrollment of NEW and EXISTING students (enrolling → payment → curriculum → checklist → registration form → approvals → enrolled), plus the three requests of this round. Same stack, no data migration, nothing deleted.

## 1. QA findings (bugs found while tracing the enrollment flow) and fixes

| # | Where | Bug (found by tracing the code path) | Effect for the user | Fix |
|---|-------|--------------------------------------|---------------------|-----|
| Q1 | Check-in (`checkin/service.check_in`) | The registration form's home section was validated against the **application's** year level, not the finalized form's. | When the level on the application was changed after the form was made (or never updated for a continuing student), the checklist showed **"Ready for check-in"** but *Check in & Enroll* was refused ("home section is not valid"). **This is the "checklist done but cannot enroll" report.** | The finalized form decides the year level and program. The application is synced to it at check-in, and the sync is audited (`level_synced_from_regform`). |
| Q2 | Registration form creation | A continuing student still carries last term's section (e.g. 1A while now 2nd Year), and it became the new form's home section with no year check. Finalize accepted it. | Same symptom: the form finalized, but the check-in refused it. | `create_form` ignores a section of another year or program. `validate_for_finalize` now refuses a wrong-year or inactive home section. |
| Q3 | Checklist vs check-in | Several reasons could stop the check-in without ever appearing in the checklist: wrong-year or inactive home section, missing year level, a term name the control number cannot be made from, or a status that cannot be checked in. | A "Ready" student failed only after the click. The bulk *Enrolled* action reported a generic error. | New `checkin_blockers()` is added to the checklist, so the blockers are listed and the button stays disabled with the reason shown under it. `check_in` uses the same list. |
| Q4 | Check-in routes | An unexpected error (finance or control number) on the queue page was an unhandled 500 with no rollback. In the bulk action it stopped the whole batch. | Server error page; the remaining students were not processed. | Each check-in is caught and rolled back with a readable message; the bulk action continues with the next student. |
| Q5 | Checklist (`student_kind`) | A student whose first enrollment stored "New" stayed "new" forever. | Continuing students were asked again for the **"new students only"** lines (PSA, SHS card …) every semester. | A student checked in during an earlier term counts as **existing**, and re-enrollment stores "Existing". |
| Q6 | Re-enrollment (`submit_re_enrollment`) | Submitting the form again advanced the year level again (1st Yr 2nd Sem → 2nd Yr → 3rd Yr). | Wrong year level, so the wrong curriculum load and sections. | The decision is now made in `_re_enrollment_plan`: a re-submit for the same term keeps the level. The form page shows the saved level. |
| Q7 | Re-enrollment | A missing stored level or semester saved an **empty** year level and cleared the section. | The registration form could not be created ("year level not set") and the check-in was refused. | The current level and section are kept. |
| Q8 | Re-enrollment | A disabled program field (not submitted) in a 1st semester was treated as a program shift to *no program*. | The student was moved to an empty program at 1st Year. | A missing program means the same program. |
| Q9 | Re-enrollment | The route had no status gate and no "already enrolled" guard; the page had them, the POST did not. | A direct POST could reset an officially enrolled student to *Enrolling* and change the section. | Same gate as the page, plus a refusal when the student is already checked in for the term. |
| Q10 | Review page | The disabled *Check in & Enroll* button gave its reason only in a tooltip, which does not show on touch screens. | "Why can't I enroll?" with no visible answer. | The reason is printed under the button (blockers, or "not the active term"). |

## 2. Requests of this round

**Registration form = the official format.** The page now reproduces the Registrar's `REG. FORM BY PROGRAM` workbooks; all 12 sheets of all programs share one layout:
- **Paper:** 8.5 × 13 in (long bond).
- **Copies:** Student's Copy and Registrar's Copy on one sheet, with a dashed cut line between them.
- **Header:** the official blue band and both seals, taken from the workbook, with the header text exactly as on the sheet.
- **Title area:** CERTIFICATE OF REGISTRATION, then RESIDENT / NON-RESIDENT (from the student's residency).
- **Student details:** Student No., Name, Course (full degree name), Year & Section, Date, A.Y., and Level ("First Year-2nd sem").
- **Fee columns:** Assessment Fees and Amount sit beside the subjects, smallest amount first and Tuition Fee last, as on the sheet. With the sheet's own fees the total is ₱11,700.00, the same as the workbook.
- **Signatures and note:** the four signature blocks and the prerequisite note.
- **Back page:** PAYMENT / TEST PERMIT, printed twice.
- **What the fees show:** the term assessment. On a draft, the matching fee rules are shown and marked *provisional*.
- **Printing options:** `?permit=0` prints without the back page.
- **Code:** the fixed texts are in `website/registration/official_form.py`.

**Enrollment down payment ≤ Tuition Fee.** `record_down_payment` now checks the amount against `tuition_ceiling()`:
- **Ceiling:** once the assessment exists, it is the unpaid Tuition Fee charge. Before that, it is the Tuition Fee rule matching the student's program, year, semester and residency.
- **Refusals:** the amount is refused when it is above the ceiling, and also when no Tuition Fee is set up yet, because otherwise the rule could not be enforced.
- **Cashier page:** the down-payment option shows the ceiling, and the amount field is capped (empty, not pre-filled).
- **Revisions:** corrections of a held down payment go through the same check.

**Courses on the homepage are a carousel on every screen.**
- **Cards per view:** 1 on phones (swipe), 2 on tablets, 3 on small laptops, 4 on desktops.
- **Controls:** prev/next arrows (tablet and up), page dots, and keyboard arrows.
- **Implementation:** native scroll-snap, with no library.
- **Check:** verified in headless Chrome at 390, 820, 1024 and 1366 px. The visible cards were 1, 2, 3 and 4, the dots 7, 4, 3 and 2, and the arrows and dots move one page.

## 3. Tests

| Suite | Result |
|---|---|
| `tests_unit` (no database): **131 passed**, 11 new in `test_round3.py` | ✅ run here |
| Compile, undefined-name check, Jinja parse of every template | ✅ |
| REG. FORM printed to PDF by headless Chrome | ✅ 2 pages, 612 × 936 pt (8.5 × 13 in), compared visually with the workbook rendered by LibreOffice |
| Course carousel at 4 widths (Playwright) | ✅ |
| `tests/test_audit_2026_r3.py` (MySQL, 5 scenarios) and the updated `tests/test_down_payments.py` | ⚠️ written, **not run here**: no MySQL server is available in this environment |

`tests_unit/test_round3.py` covers:
- the sheet's fee order and the ₱11,700.00 total;
- every label of the printed form, and the draft/provisional variant;
- the check-in preflight messages;
- the year-level decision at check-in;
- continuing students counted as existing;
- the down-payment ceiling, including resident vs non-resident tuition;
- the re-enrollment plan (no double progression, no empty level, no accidental shift).

I could not run a live end-to-end session in this environment, because the system needs MySQL. Instead, the QA traced every step in the code: account → application → exam → *Passed* / *Eligible* → enrollment or re-enrollment form → curriculum → regform → finalize/assessment → cashier → verification → checklist approvals → check-in → *Enrolled*. Each bug found has a test. Before deploying, run `DB_NAME=pgpc_test python -m pytest tests -q`.

One existing test changed on purpose: `test_down_payment_too_big_for_any_charge_stays_as_credit` asserted the old behaviour (₱3,500 accepted against a ₱3,000.50 tuition). It is replaced by `test_down_payment_above_the_tuition_fee_is_refused`.

## 4. Assumptions and open points

1. **The number in the form's top-right corner.** All sample sheets show "PGPC-24-003" there, in the same PGPC-YY-NNN(N) pattern the system uses for enrollment control numbers, so the student's control number is printed in that spot. It is blank until the check-in issues one. If that spot is meant to be a fixed document code, change `f.control_number` in `registration/print.html`.
2. **Two spellings on the official sheet were corrected:** "Assesed by" → "Assessed by", and "pre-requsite … will not given credit" → "pre-requisite … will not be given credit". Everything else is verbatim.
3. **Back page terms.** The sample sheets have two back-page versions, with and without PRELIM; the newer one (with PRELIM) is used.
4. **Existing down payments.** Down payments already recorded above the tuition are not changed (financial records are never rewritten). This query lists them for Accounting to review:
   `SELECT d.payment_id, d.student_user_id, d.amount, d.status FROM down_payments d LEFT JOIN payment_reversals r ON r.payment_id = d.payment_id WHERE r.id IS NULL AND (d.status = 'held' OR d.amount > (SELECT a.total_amount FROM assessments a WHERE a.id = d.applied_assessment_id));` (held ones are compared by hand with the Tuition Fee).
5. **Tuition Fee must be set up first.** A down payment is refused until Accounting has a Tuition Fee rule for the student's program, year, semester and residency.

## 5. Files

- **New:**
  - `website/registration/official_form.py`;
  - `website/static/images/regform/` (band, PGPC seal, Padre Garcia seal — taken from the supplied workbook);
  - `tests_unit/test_round3.py`, `tests/test_audit_2026_r3.py`.
- **Changed:**
  - `website/auth.py`, `views.py`;
  - `checkin/service.py`, `checkin/routes.py`;
  - `finance/service.py`;
  - `registration/routes.py`, `registration/service.py`;
  - templates `registration/print.html`, `admin_enrollment_review.html`, `update_payment.html`, `index.html`;
  - tests `tests/test_down_payments.py`, `tests_unit/test_templates_render.py`, `tests_unit/test_round2_templates.py`.
- **Database:** no migration in this round.
