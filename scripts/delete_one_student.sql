-- =============================================================================
-- PGPC: delete ONE student account and every row linked to it
-- (applications, registration forms, assessments, payments, grades, audits...).
--
-- KEPT: users (User Management / staff), CMS, programs, curricula, sections,
-- academic terms, fee rules, settings, and every other student.
--
-- DESTRUCTIVE. Take a backup first:
--   mysqldump ... > ~/pgpc_before_student_delete_$(date +%F_%H%M).sql
--
-- 1) Run the file once: the SELECT below lists every student and its id.
-- 2) Either put the student's email in @student_email, or copy the id you
--    chose into @student_user_id.
-- 3) Run the file again: it previews that one student, then deletes it.
--    To rehearse only, replace COMMIT with ROLLBACK.
-- =============================================================================

SET @student_email = '';       -- <-- OPTION A: put the student's email here
SET @student_user_id = 0;      -- <-- OPTION B: put the chosen student_user_id here
SET @student_no = '';          -- <-- OPTION C: put the student number (old_student_id) here

-- When an email is set, resolve it to the one student_users row. An unknown
-- email leaves the id at 0, so the preview is empty and nothing is deleted.
SET @student_user_id = IFNULL(
    (SELECT id FROM student_users
      WHERE email = @student_email AND @student_email <> '' LIMIT 1),
    @student_user_id
);

-- Same for the student number: student_users.old_student_id is the login
-- number, applicants.old_student_id is the number on the application.
SET @student_user_id = IFNULL(
    (SELECT su.id FROM student_users su
      LEFT JOIN applicants a ON a.student_user_id = su.id
      WHERE @student_no <> ''
        AND (su.old_student_id = @student_no OR a.old_student_id = @student_no)
      ORDER BY (su.old_student_id = @student_no) DESC, su.id DESC LIMIT 1),
    @student_user_id
);

-- ------------------------ STEP 1: CHOOSE THE STUDENT -------------------------
-- Read-only list. Find the row to delete and copy student_user_id into
-- SET @student_user_id above.
SELECT su.id AS student_user_id, su.email,
       a.applicant_id, a.last_name, a.first_name,
       (SELECT COUNT(*) FROM registration_forms f WHERE f.student_user_id = su.id) AS regforms
FROM student_users su
LEFT JOIN applicants a ON a.student_user_id = su.id
ORDER BY su.id;

-- ------------------- STEP 2: PREVIEW OF THE CHOSEN ONE -----------------------
-- Empty when @student_user_id is still 0.
SELECT su.id AS chosen_student_user_id, su.email,
       a.applicant_id, a.last_name, a.first_name
FROM student_users su
LEFT JOIN applicants a ON a.student_user_id = su.id
WHERE su.id = @student_user_id;

DROP TABLE IF EXISTS _pgpc_del_students;
DROP TABLE IF EXISTS _pgpc_del_applicants;
DROP TABLE IF EXISTS _pgpc_del_forms;

CREATE TABLE _pgpc_del_students (id INT NOT NULL PRIMARY KEY);
CREATE TABLE _pgpc_del_applicants (id INT NOT NULL PRIMARY KEY);
CREATE TABLE _pgpc_del_forms (id INT NOT NULL PRIMARY KEY);

INSERT INTO _pgpc_del_students (id)
SELECT id FROM student_users WHERE id = @student_user_id;

INSERT INTO _pgpc_del_applicants (id)
SELECT applicant_id FROM applicants
WHERE student_user_id IN (SELECT id FROM _pgpc_del_students);

INSERT IGNORE INTO _pgpc_del_applicants (id)
SELECT applicant_id FROM registration_forms
WHERE student_user_id IN (SELECT id FROM _pgpc_del_students);

INSERT INTO _pgpc_del_forms (id)
SELECT id FROM registration_forms
WHERE student_user_id IN (SELECT id FROM _pgpc_del_students);

-- ------------------------------- DELETE -------------------------------------
START TRANSACTION;

DELETE FROM financial_exceptions
 WHERE student_user_id IN (SELECT id FROM _pgpc_del_students)
    OR applicant_id IN (SELECT id FROM _pgpc_del_applicants);

DELETE FROM payment_verifications
 WHERE payment_id IN (SELECT id FROM payments WHERE student_id IN (SELECT id FROM _pgpc_del_applicants));

DELETE FROM payment_submissions
 WHERE payment_id IN (SELECT id FROM payments WHERE student_id IN (SELECT id FROM _pgpc_del_applicants));

DELETE FROM payment_revisions
 WHERE original_payment_id IN (SELECT id FROM payments WHERE student_id IN (SELECT id FROM _pgpc_del_applicants))
    OR reversal_payment_id IN (SELECT id FROM payments WHERE student_id IN (SELECT id FROM _pgpc_del_applicants))
    OR new_payment_id      IN (SELECT id FROM payments WHERE student_id IN (SELECT id FROM _pgpc_del_applicants));

DELETE FROM payment_reversals
 WHERE payment_id          IN (SELECT id FROM payments WHERE student_id IN (SELECT id FROM _pgpc_del_applicants))
    OR reversal_payment_id IN (SELECT id FROM payments WHERE student_id IN (SELECT id FROM _pgpc_del_applicants));

DELETE FROM enrollment_overrides
 WHERE student_user_id IN (SELECT id FROM _pgpc_del_students)
    OR applicant_id IN (SELECT id FROM _pgpc_del_applicants);

DELETE FROM enrollment_assessment_items
 WHERE enrollment_assessment_id IN (SELECT id FROM enrollment_assessments
                                     WHERE student_user_id IN (SELECT id FROM _pgpc_del_students))
    OR assessment_id IN (SELECT id FROM assessments
                          WHERE student_id IN (SELECT id FROM _pgpc_del_applicants));

DELETE FROM down_payments
 WHERE student_user_id IN (SELECT id FROM _pgpc_del_students)
    OR applicant_id IN (SELECT id FROM _pgpc_del_applicants);

DELETE FROM down_payment_guards
 WHERE student_user_id IN (SELECT id FROM _pgpc_del_students);

DELETE FROM registration_form_subjects
 WHERE registration_form_id IN (SELECT id FROM _pgpc_del_forms);

DELETE FROM regform_post_checkin_changes
 WHERE registration_form_id IN (SELECT id FROM _pgpc_del_forms)
    OR student_user_id IN (SELECT id FROM _pgpc_del_students);

DELETE FROM payments
 WHERE student_id IN (SELECT id FROM _pgpc_del_applicants);

DELETE FROM enrollment_checkins
 WHERE student_user_id IN (SELECT id FROM _pgpc_del_students)
    OR applicant_id IN (SELECT id FROM _pgpc_del_applicants)
    OR registration_form_id IN (SELECT id FROM _pgpc_del_forms);

DELETE FROM enrollment_assessments
 WHERE student_user_id IN (SELECT id FROM _pgpc_del_students)
    OR applicant_id IN (SELECT id FROM _pgpc_del_applicants)
    OR registration_form_id IN (SELECT id FROM _pgpc_del_forms);

DELETE FROM control_numbers
 WHERE student_user_id IN (SELECT id FROM _pgpc_del_students)
    OR applicant_id IN (SELECT id FROM _pgpc_del_applicants)
    OR registration_form_id IN (SELECT id FROM _pgpc_del_forms);

DELETE FROM voucher_returns
 WHERE student_id IN (SELECT id FROM _pgpc_del_applicants);

DELETE FROM student_discounts_applied
 WHERE student_id IN (SELECT id FROM _pgpc_del_applicants);

DELETE FROM section_assignment_batch_items
 WHERE applicant_id IN (SELECT id FROM _pgpc_del_applicants);

DELETE FROM registration_forms
 WHERE id IN (SELECT id FROM _pgpc_del_forms);

DELETE FROM grades
 WHERE student_id IN (SELECT id FROM _pgpc_del_applicants);

DELETE FROM form_drafts
 WHERE student_user_id IN (SELECT id FROM _pgpc_del_students)
    OR applicant_id IN (SELECT id FROM _pgpc_del_applicants);

DELETE FROM enrollment_returns
 WHERE student_user_id IN (SELECT id FROM _pgpc_del_students)
    OR applicant_id IN (SELECT id FROM _pgpc_del_applicants);

DELETE FROM document_history
 WHERE applicant_id IN (SELECT id FROM _pgpc_del_applicants);

DELETE FROM assessments
 WHERE student_id IN (SELECT id FROM _pgpc_del_applicants);

DELETE FROM application_messages
 WHERE applicant_id IN (SELECT id FROM _pgpc_del_applicants);

DELETE FROM applicant_addresses
 WHERE applicant_id IN (SELECT id FROM _pgpc_del_applicants);

DELETE FROM student_payments
 WHERE student_user_id IN (SELECT id FROM _pgpc_del_students);

DELETE FROM student_grades
 WHERE student_user_id IN (SELECT id FROM _pgpc_del_students);

DELETE FROM student_curricula
 WHERE student_user_id IN (SELECT id FROM _pgpc_del_students);

DELETE FROM applicants
 WHERE applicant_id IN (SELECT id FROM _pgpc_del_applicants);

DELETE FROM student_enrollment_records
 WHERE student_user_id IN (SELECT id FROM _pgpc_del_students);

DELETE FROM student_assessments
 WHERE student_user_id IN (SELECT id FROM _pgpc_del_students);

DELETE FROM grade_holds
 WHERE student_user_id IN (SELECT id FROM _pgpc_del_students);

DELETE FROM enrollment_checklist_items
 WHERE student_user_id IN (SELECT id FROM _pgpc_del_students);

DELETE FROM down_payment_requirements
 WHERE student_user_id IN (SELECT id FROM _pgpc_del_students);

DELETE FROM student_assistants
 WHERE student_user_id IN (SELECT id FROM _pgpc_del_students);

DELETE FROM student_users
 WHERE id IN (SELECT id FROM _pgpc_del_students);

DELETE FROM enrollment_audit_log
 WHERE student_user_id IN (SELECT id FROM _pgpc_del_students)
    OR applicant_id IN (SELECT id FROM _pgpc_del_applicants);

DELETE FROM finance_audit_log
 WHERE applicant_id IN (SELECT id FROM _pgpc_del_applicants);

DELETE FROM registration_form_changes
 WHERE registration_form_id IN (SELECT id FROM _pgpc_del_forms);

COMMIT;

DROP TABLE IF EXISTS _pgpc_del_students;
DROP TABLE IF EXISTS _pgpc_del_applicants;
DROP TABLE IF EXISTS _pgpc_del_forms;

-- ------------------------------- VERIFY -------------------------------------
SELECT COUNT(*) AS student_left FROM student_users WHERE id = @student_user_id;
SELECT COUNT(*) AS forms_left
FROM registration_forms f
LEFT JOIN student_users su ON su.id = f.student_user_id
WHERE su.id IS NULL;

