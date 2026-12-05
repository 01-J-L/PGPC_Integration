-- =============================================================================
-- PGPC: delete student number 202601451 (also matches P202601451) and every
-- row linked to it (applications, regforms, assessments, payments, grades,
-- curricula, audits...).
--
-- KEPT: users (User Management / staff), CMS, programs, curricula, sections,
-- academic terms, fee rules, settings, and every other student.
--
-- DESTRUCTIVE. Take a backup first:
--   mysqldump ... > ~/pgpc_before_student_delete_$(date +%F_%H%M).sql
--
-- Review the PREVIEW output, then run again with the final COMMIT (or change
-- COMMIT to ROLLBACK to rehearse).
--
-- On the VPS (SSH):
--   cd /var/www/pgpc/PGPC_Integration
--   set -a; source .env; set +a
--   MYSQL_PWD="$DB_PASSWORD" mysql -u "$DB_USER" "$DB_NAME" \
--     < scripts/delete_student_202601451.sql
-- =============================================================================

SET NAMES utf8mb4;

SET @student_no          = '202601451';
SET @student_no_prefixed = 'P202601451';

-- ------------------------------- WHO -----------------------------------------
SET @student_user_id = (
    SELECT student_user_id FROM applicants
    WHERE UPPER(TRIM(old_student_id)) = @student_no
       OR UPPER(TRIM(control_number)) = @student_no
    ORDER BY applicant_id DESC
    LIMIT 1
);
SET @student_user_id = COALESCE(@student_user_id, (
    SELECT id FROM student_users
    WHERE UPPER(TRIM(old_student_id)) = @student_no
    ORDER BY id DESC
    LIMIT 1
));
SET @student_user_id = COALESCE(@student_user_id, (
    SELECT student_user_id FROM applicants
    WHERE UPPER(TRIM(old_student_id)) = @student_no_prefixed
       OR UPPER(TRIM(control_number)) = @student_no_prefixed
    ORDER BY applicant_id DESC
    LIMIT 1
));
SET @student_user_id = COALESCE(@student_user_id, (
    SELECT id FROM student_users
    WHERE UPPER(TRIM(old_student_id)) = @student_no_prefixed
    ORDER BY id DESC
    LIMIT 1
));

-- How many distinct students carry the number (either form)? Must be exactly 1.
SET @distinct_matches = (
    SELECT COUNT(*) FROM (
        SELECT student_user_id AS sid FROM applicants
        WHERE UPPER(TRIM(old_student_id)) IN (@student_no, @student_no_prefixed)
           OR UPPER(TRIM(control_number)) IN (@student_no, @student_no_prefixed)
        UNION
        SELECT id AS sid FROM student_users
        WHERE UPPER(TRIM(old_student_id)) IN (@student_no, @student_no_prefixed)
    ) matches
);

SET @student_user_id = IF(@distinct_matches = 1, @student_user_id, NULL);

-- ------------------------------- PREVIEW -------------------------------------
SELECT
    @student_user_id   AS student_user_id,
    @distinct_matches  AS distinct_students_with_number,
    CASE
        WHEN @distinct_matches = 0 THEN 'NOTHING TO DO: no student with this number'
        WHEN @distinct_matches > 1 THEN 'STOP: the number is held by more than one student'
        ELSE 'OK: ready to delete'
    END AS status;

SELECT su.id AS student_user_id, su.email, su.old_student_id, su.student_type,
       a.applicant_id, a.last_name, a.first_name, a.middle_name,
       a.program_choice, a.enrollment_year_level, a.application_status,
       (SELECT COUNT(*) FROM registration_forms f WHERE f.student_user_id = su.id) AS regforms
FROM student_users su
LEFT JOIN applicants a ON a.student_user_id = su.id
WHERE su.id = @student_user_id
ORDER BY a.applicant_id;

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
SELECT COUNT(*) AS student_left
FROM student_users WHERE id = @student_user_id;

SELECT COUNT(*) AS number_left_in_student_users
FROM student_users
WHERE UPPER(TRIM(old_student_id)) IN (@student_no, @student_no_prefixed);

SELECT COUNT(*) AS number_left_in_applicants
FROM applicants
WHERE UPPER(TRIM(old_student_id)) IN (@student_no, @student_no_prefixed)
   OR UPPER(TRIM(control_number)) IN (@student_no, @student_no_prefixed);

SELECT COUNT(*) AS orphan_forms
FROM registration_forms f
LEFT JOIN student_users su ON su.id = f.student_user_id
WHERE su.id IS NULL;
