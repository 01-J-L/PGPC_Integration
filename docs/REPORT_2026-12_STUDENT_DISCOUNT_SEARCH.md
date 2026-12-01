# Student Discounts — search a student by name (2026-12)

## Request

On `/student/discount`, the **Add Student** form only accepted a student number. Staff must be
able to search for the student by **name** (as well as by ID) when assigning an organization
discount.

## What changed

* **Type-ahead search.** The single "Student ID" field is now a combobox: typing a first name,
  last name, "Last, First" or a student ID shows the matching **enrolled** students (name,
  student number, course, year level and current organization). Picking a result fills a hidden
  `applicant_id`, which is what the form submits.
* **Search endpoint.** `GET /student/discount/search?q=...` (Accounting / Cashier only) returns
  up to 15 enrolled students matching the query. It never exposes non-enrolled applicants.
* **Name works without picking a result.** If the form is submitted with typed text only, the
  assignment falls back to an exact ID match first and then a name match:
  * one match → the student is assigned;
  * several matches → nothing is changed; the page says which students matched and asks the
    user to pick the exact one from the search results;
  * none → a clear "No enrolled student found" message.
* **Organization check.** The submitted organization must be one of the configured discount
  rules; otherwise the form is refused with a message.

Only the Add Student form changed; the discount rules, the eligible-student list and the
apply-discount flow are untouched.

## Files

* `website/auth.py` — `search_students_for_discount` route; `add_student_to_org` now resolves the
  picked `applicant_id` / typed name / ID and refuses ambiguous names.
* `website/templates/student_discount.html` — searchable student field and its JavaScript
  (debounced fetch, keyboard support, Esc to close).
* `tests/test_student_discount_search.py` — 7 tests: search by name and ID, enrolled-only,
  assignment by picked result, assignment by unique typed name, ambiguous name refused,
  unauthenticated search, and the form markup.

## Verification

`python -m pytest tests -q` → 371 passed, 7 skipped, 1 xfailed; only the 10 pre-existing
`test_phase2_curriculum` DOCX-import failures remain (they fail on unmodified `HEAD` too).
