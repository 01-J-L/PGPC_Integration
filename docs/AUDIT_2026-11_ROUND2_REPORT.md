# PGPC Integrated Enrollment Management System — 2026-11 audit, round 2

Scope: the second change request (registrar, messages, sections, accounting, enrollment payment, account security, homepage). The stack is unchanged: Flask with MySQL, Jinja/Tailwind, and the existing modules. No module was rebuilt and no feature was removed. No record is deleted or rewritten by this round.

## 1. Results

| # | Item | Status |
|---|------|--------|
| 2.1 | Registration Form Assignment loads slowly | Fixed (root cause below), paginated |
| 2.2 | Registrar sidebar counters vanish on some pages | Fixed: one backend source, shown everywhere, 0 when empty |
| 2.3 | Registration Form official format | Print hardened for Letter paper. **Needs the official form**: see §6 |
| 2.4 | Section filter shows "1A 1A 1A" | Fixed at the query (sections by id + program), not with DISTINCT |
| 2.5 | Separate navigation entries; SOA not in Registrar menu | Done |
| 2.6 | PATHFit 1 / PATHFIT1 / PE duplicates | Fixed by curriculum identity; grades untouched; review script |
| 2.7 | Release All vs Student Hold | Per-student final status; holds always win; audited |
| 3.1 | Edit message within 15 minutes | Done (server-enforced, Edited badge, history kept) |
| 3.2 | Delete message | Done (confirmation, soft delete, audited, hidden everywhere) |
| 4.1 | Bulk section capacity | Done (filter, select, preview, conflict resolution, transaction, audit) |
| 5.1 | Accounting sidebar state/highlight | Shared menu partial, endpoint-based active state, collapse persisted |
| 5.2 | Receipt header/logo | Removed from output; O.R. number field added |
| 5.3 | SOA "P202601434 · P202601434" | Shown once (list, CSV) |
| 5.4 | Checklist Approvals filters | Section filter (unique, scoped) added to the existing filters |
| 6 | Enrollment payment workflow | Stage-based student view model built on the server |
| 7.1 | 8-character password | Visible rule + live check + server rule; login not blocked |
| 7.2 | Admission form logout | POST + CSRF, session cleared, no-store, back-button safe |
| 8.1 | Homepage courses on mobile | Swipe carousel with dots; tablet grid; desktop 4 columns |
| 8.2 | Announcements | Category, Important highlight, excerpt + detail page, validation |

## 2. Root causes and fixes

**2.1 Registration Form Assignment.** Every `Applicant` loaded by the ORM fetched all 14 document columns (MEDIUMBLOB, up to 5 MB each). The page then lazy-loaded `form.applicant`, `form.program` and `form.lines` for every row (3N+1 queries). Search ran in Python over every form, and `Offerings` was rebuilt several times per request.
- Fix: the document columns are `deferred` (loaded only when a document is opened).
- Fix: `index()` uses `load_only`, `contains_eager` and `joinedload`, runs search in SQL, uses a COUNT plus LIMIT/OFFSET (100 per page), and one GROUP BY for subject counts.
- Fix: `offerings_for()` caches per request.
- Files: `models.py`, `registration/routes.py`, `registration/service.py`, `templates/registration/index.html`.

**2.2 Counters.** Counters came from a `stats` variable that only some routes passed. It was computed by loading every application with `SELECT a.*`, and the Messages badge used a variable that was never defined.
- New `website/sidebar_counts.py` runs one aggregate query plus a few small counts.
- Results are cached 15 s per role and dropped after any staff POST.
- They are injected into every staff template.

**2.4 Section filter.** The dropdown listed bare `section_name` values of all programs, so every program's "1A" appeared, and rows were matched by name across programs. Options are now keyed by section id, labelled "BSCS 1A", and narrowed by program and year level. The grade-sheet export had the same fault and is fixed the same way.

**2.6 Subjects.** The legacy `subjects` table holds several spellings of one curriculum subject.
- `grades/subject_identity.py` treats the assigned curriculum as the source of truth.
- A subject is identified by the curriculum link or by its normalized code. Names are never used.
- Each grade shows the official code and title once per term. Grade rows are not changed.
- Hidden duplicates are listed by `scripts/subject_duplicates.py`, which only reports by default.

**2.7 Release vs hold.** The program status showed "Released" while held students stayed withheld. `final_status()` resolves the status per student (a hold wins), and the Grade Release page shows Released / Withheld / Student Hold counts per program. Release All writes those counts to the audit log.

**3.x Messages.** `application_messages` had no sender id and no lifecycle columns.
- Migration 0013 adds the columns.
- `website/messaging.py` does the edit and delete. Each locks the row, checks ownership, thread visibility and the 15-minute window against the database clock, writes the previous text to `enrollment_audit_log`, then updates, all in one transaction.
- Every thread, preview and unread count filters `deleted_at IS NULL`.
- Message text is validated on the server (empty / 5000 characters), and the student's `dept` parameter is whitelisted.

**4.1 Capacity.** `website/sections/capacity.py` builds a pure plan with old, new and assigned counts for each section.
- Apply re-plans with the rows locked (`FOR UPDATE`) and updates with an optimistic check (`max_students <=> old`), writing one audit row per batch.
- If any section holds more students than the new capacity, apply returns 409 until the user picks **skip** or **raise_to_fit**.
- The single-section edit now has the same validation (it previously accepted any value, including below the enrolled count).

**5.x Accounting.**
- Menu: `_accounting_nav.html` is the only finance menu. Detail pages highlight their parent (payment update → Payments, report → Dashboard). Desktop collapse is saved in `localStorage` and applied before first paint.
- Receipt: the header block is gone from both the printed receipt and the designer; an O.R. number field is added (default position, movable).
- SOA: the control number is shown only when it differs from the student number.
- Approvals: a Section filter whose options come from the students in the chosen program, year and term, keyed by section id.

**6. Enrollment payment.** `website/finance/student_view.py` builds what a student may see:
- **Enrolling** (not checked in): required enrollment payment, amount paid, verification status, remaining. The tuition total and balance are not placed in the view model at all.
- **Enrolled**: Total Assessment, Less: Enrollment Payment, Less: Other Payments, Less: Discounts, and Remaining Balance.
- All figures come from `finance.service.summary()`, the same function Accounting's pages use.
- The down payment is already one of the summary's payments. It is shown as its own line and subtracted from "Other Payments", so it is never counted twice.
- Crediting the down payment to tuition uses the existing `apply_down_payments` path (unique guard, reversals, audit). No new money logic was added.
- `/my-statement` and the student dashboard use the view model.

**7.2 Logout.** The admission form had `<a href=/logout><button>` (invalid nesting), and the GET left the form in the browser cache, so Back showed it again.
- Logout now accepts POST with CSRF; GET still works, so other roles' links are unaffected. The faculty module keeps its own logout.
- Logout clears the whole session and answers 303 with `no-store` and `Clear-Site-Data: "cache"`. Students go to the student login.
- Every page for a signed-in user is sent `no-store`, and a page restored from the back/forward cache reloads.

**8.x Homepage.**
- Courses: a native scroll-snap carousel under 768 px, with dots that follow the swipe (no library, so it works on iOS Safari and Android). Tablets get a 2–3 column grid and desktops 4 columns.
- Announcements: category and Important flag; important items are listed first and outlined in red.
- Cards show a 180-character excerpt, and `/announcements/<id>` shows the full text as plain paragraphs (tags stripped).
- Editing no longer resets the publication date (`created_at = NOW()` was in the UPDATE).
- The announcement e-mail escapes the title and text.
- The missing `default_announcement.jpg` was added.

## 3. Database changes — migration `0013_round2_messages_indexes`

All changes are additive and the migration can be re-run safely:

- `application_messages`: `sender_user_id INT NULL`, `edited_at`, `deleted_at DATETIME NULL`, `deleted_by VARCHAR(150) NULL`.
- `announcements`: `category VARCHAR(50) NULL`, `is_important TINYINT(1) NOT NULL DEFAULT 0`.
- Indexes:
  - `applicants(application_status)` and `applicants(last_name, first_name)`;
  - `application_messages(applicant_id, admin_role, created_at)` and `application_messages(admin_role, sender_type, is_read)`;
  - `registration_forms(academic_term_id, status)`;
  - `sections(program_id, year_level, school_year, semester)`.
- Rollback refuses while any message was edited or deleted.
- The code runs before the migration (the features report that they need it).

No data correction runs automatically. `scripts/subject_duplicates.py --link --backup-done` is the only writer, and it only fills empty `curriculum_subjects.subject_id` values where there is exactly one candidate (audited).

## 4. Tests

| Suite | Result here |
|---|---|
| `tests_unit` (DB-free): 120 tests, including 50 new in `test_round2.py` / `test_round2_templates.py` | **120 passed** |
| Python compile of `website`, `scripts`, `tests`, `tests_unit` | OK |
| Undefined-name check of every changed module; Jinja parse of all templates | No findings |
| Route smoke test (Flask test client): new routes registered; POST logout → 303 + `no-store`, session empty; POST without CSRF rejected; edit while signed out → 401; capacity 0 → 400; capacity as cashier → 403; database down → 503, nothing changed | As expected |
| Headless Chrome, homepage at 390 / 820 / 1366 px | Carousel `scroll-snap x mandatory` with 5 dots that track the swipe; tablet 2 columns; desktop 4 columns |
| `tests/test_audit_2026_r2.py` (MySQL integration, 9 tests) | **Written, not run**: no MySQL server is available in this environment |

What the new unit tests cover:
- **Messages:** the 15-minute rule, owner/admin/other user, legacy rows without a sender id, the audit written before the update, soft delete, and 503 before the migration.
- **Capacity:** the capacity parser, plan conflicts and resolutions, apply in one transaction with audit, and no change while blocked.
- **Enrollment payment:** the enrolling view carries no tuition figures; the enrolled view gives 20,000 − 3,000 = 17,000 with no double counting; a reversed down payment no longer counts.
- **Filters and counters:** SOA ids, section filter uniqueness and scope, page window, and the sidebar counter SQL executed on SQLite (zeros, scheduled / not-taken rules).
- **Other rules:** final grade status, subject de-duplication (curriculum link wins; "PE" is never merged by name), the password rule, announcement validation, and that migration 0013 is additive and idempotent.
- **Rendered pages:** the student statement in both stages, the chat window, both sidebars, Manage Sections, the approvals filter, the announcement page, logout, create account, and the print page size.

Run the integration suite before deploying: `DB_NAME=pgpc_test python -m pytest tests -q`.

## 5. Performance

These figures are from code analysis, not timed on production data.

- **Registration Forms page:** before, there were 3N+1 queries, every applicant loaded all 14 document BLOBs (a few MB each), and all forms were loaded at once. After, there are about 5 queries in total, 100 rows per page, and no BLOBs.
- **Sidebar counters:** before, every page that showed them loaded all applications with `SELECT a.*`. After, one aggregate query and four small counts, reused for 15 s.
- **Other ORM screens:** every screen that loads an `Applicant` stops fetching its documents.

Please time `/admin/registration/forms` before and after on the real database; the measurement belongs in this section.

## 6. Open items and assumptions

1. **2.3 official form.** There is no scan or template of the institutional REG FORM in the repository. I did not invent a layout. The existing form keeps its fields, labels, order and four signatures; printing is fixed to Letter portrait, and table rows and signatures no longer split across pages. **Please send a scan or PDF of the official form** (and the paper size the Registrar uses) so it can be matched exactly.
2. **Message edit by administrators.** "Owner or authorized admin" is read as the sender or a user with role `admin`/superadmin. Both are still limited to 15 minutes. Deletion has no time limit.
3. **Capacity uses the "Current Students" count shown on Manage Sections** (applicants assigned to the section). If policy should count only Enrolled students, change `_SECTION_SQL` in `sections/capacity.py`.
4. **Enrolling vs Enrolled** is decided by check-in for the active term, the same rule the registrar queue uses. In "full payment" policy mode the required enrollment payment is the full assessment, so the student sees that amount while enrolling (it is the requirement).
5. **Logout targets.** Students go to the student login and staff go to the home page, as before. Other pages' logout links still use GET and keep working; they can be moved to `_logout_form.html` gradually.
6. **Registrar SOA.** The menu entry is removed for registrars. The route itself is still permitted for the registrar role so nothing that links to it breaks. Remove `'registrar'` from `STATEMENT_ROLES` in `finance/routes.py` if registrars must not open it at all.

## 7. Security notes

- Every new POST goes through CSRFProtect, checks the role and validates input on the server.
- JSON endpoints return 401/403/404 without revealing other offices' threads.
- Edit and delete run in a transaction with a row lock, and the history is kept.
- The student payment view is filtered on the server, not hidden with CSS.
- Pages for signed-in users are not cached.
- No password is logged or displayed. The 8-character rule applies to new passwords only, including the admin reset, which previously allowed 6.

## 8. Modified files

- **New:**
  - `website/messaging.py`, `website/passwords.py`, `website/announcements.py`, `website/sidebar_counts.py`;
  - `website/sections/capacity.py`, `website/finance/student_view.py`, `website/grades/subject_identity.py`;
  - `scripts/subject_duplicates.py`;
  - `static/js/message_actions.js`, `static/js/section_filter.js`;
  - templates `_accounting_nav.html`, `_logout_form.html`, `_message_actions.html`, `_student_payments_table.html`, `announcement_detail.html`;
  - `static/images/default_announcement.jpg`;
  - tests `tests_unit/test_round2.py`, `tests_unit/test_round2_templates.py`, `tests/test_audit_2026_r2.py`.
- **Changed:** `auth.py`, `views.py`, `__init__.py`, `models.py`, `schema_migrations.py`, `checkin/{filters,routes,service}.py`, `finance/statement.py`, `grades/{routes,visibility}.py`, `registration/{routes,service}.py`, and 27 existing templates (see the patch).
