-- =============================================================================
-- P202601619 - DELETE one student account and every row linked to it
-- (application, forms, assessments, payments, grades, check-ins, audits).
--
-- KEPT: staff users, CMS, programs, curricula, sections, academic terms,
-- fee rules, settings, and every other student.
--
-- DESTRUCTIVE. Take a fresh backup first and confirm it ends with
-- "-- Dump completed on ...":
--
--   cd /var/www/pgpc/PGPC_Integration
--   set -a; source .env; set +a
--   MYSQL_PWD="$DB_PASSWORD" mysqldump -u "$DB_USER" "$DB_NAME" \
--     --single-transaction --quick --skip-extended-insert \
--     --routines --triggers --events --no-tablespaces \
--     --max-allowed-packet=512M \
--     > ~/pgpc_before_delete_P202601619_$(date +%F_%H%M).sql
--   tail -n 3 ~/pgpc_before_delete_P202601619_*.sql
--
-- The first run below (REHEARSE with ROLLBACK) is the verification: it prints
-- the account, the linked rows and any payments before deleting anything.
--
-- REHEARSE: change COMMIT; to ROLLBACK; below and run once.
--
-- Run:
--   MYSQL_PWD="$DB_PASSWORD" mysql -u "$DB_USER" "$DB_NAME" \
--     --table < scripts/delete_student_P202601619.sql
-- =============================================================================

SET NAMES utf8mb4;

SET @student_no    = 'P202601619';
SET @student_email = '';          -- optional: fill in if the number is not found

-- The number can live in three places:
--   student_users.old_student_id       (the login number, once issued)
--   applicants.old_student_id/control_number (once a submitted application exists)
--   form_drafts.data                   (an admission form that was NEVER submitted)
SET @key = UPPER(TRIM(@student_no));

SET @student_user_id = (
    SELECT su.id
    FROM student_users su
    LEFT JOIN applicants a ON a.student_user_id = su.id
    WHERE (@key <> '' AND (UPPER(TRIM(su.old_student_id)) = @key
                        OR UPPER(TRIM(a.old_student_id))  = @key
                        OR UPPER(TRIM(a.control_number))  = @key))
       OR (@student_email <> '' AND su.email = @student_email)
    ORDER BY (UPPER(TRIM(su.old_student_id)) = @key) DESC, su.id DESC
    LIMIT 1
);

-- Fallback: admission form still a draft (number only inside form_drafts.data).
SET @student_user_id = IFNULL(@student_user_id, (
    SELECT fd.student_user_id
    FROM form_drafts fd
    WHERE @key <> ''
      AND fd.form_key IN ('admission', 'enrollment')
      AND UPPER(fd.data) LIKE CONCAT('%', @key, '%')
    ORDER BY fd.id DESC
    LIMIT 1
));

-- ------------------------------- PREVIEW -------------------------------------
SELECT '=== 1. STATUS ===' AS info;

SELECT @student_no AS student_no, @student_user_id AS student_user_id,
       CASE WHEN @student_user_id IS NULL
            THEN 'STOP: student not found - nothing will be deleted'
            WHEN (SELECT COUNT(*) FROM applicants
                   WHERE student_user_id = @student_user_id) = 0
            THEN 'FOUND (account only - no submitted application; draft will be deleted too)'
            ELSE 'FOUND - will be deleted'
       END AS status;

-- Only shows rows when the number was NOT found anywhere.
SELECT '=== 1b. NEWEST ACCOUNTS (only when the number was not found) ===' AS info;

SELECT su.id, su.email, su.old_student_id, su.student_type, su.is_verified,
       su.created_at,
       (SELECT COUNT(*) FROM applicants a WHERE a.student_user_id = su.id) AS applications,
       (SELECT COUNT(*) FROM form_drafts fd WHERE fd.student_user_id = su.id) AS drafts
FROM student_users su
WHERE @student_user_id IS NULL
ORDER BY (applications = 0) DESC, su.id DESC
LIMIT 40;

SELECT '=== 2. WHO WILL BE DELETED ===' AS info;

SELECT su.id AS student_user_id, su.email, su.old_student_id AS login_no,
       a.applicant_id, a.old_student_id AS applicant_no,
       a.last_name, a.first_name, a.middle_name,
       a.program_choice, a.application_status,
       a.enrollment_year_level, a.enrollment_semester,
       a.control_number, s.section_name
FROM student_users su
LEFT JOIN applicants a ON a.student_user_id = su.id
LEFT JOIN sections   s ON s.id = a.section_id
WHERE su.id = @student_user_id
ORDER BY a.applicant_id;

SELECT '=== 2b. DRAFT FORMS (never submitted) ===' AS info;

SELECT fd.id, fd.form_key, fd.applicant_id, fd.revision,
       CHAR_LENGTH(fd.data) AS data_bytes, fd.updated_at,
       CASE WHEN @key <> '' AND UPPER(fd.data) LIKE CONCAT('%', @key, '%')
            THEN 'contains the student number' ELSE '' END AS note
FROM form_drafts fd
WHERE fd.student_user_id = @student_user_id
ORDER BY fd.id;

SELECT '=== 3. MONEY / NUMBERS INVOLVED ===' AS info;

SELECT COUNT(*) AS payment_rows,
       COALESCE(SUM(amount_paid), 0) AS total_paid,
       SUM(CASE WHEN receipt_number IS NOT NULL AND receipt_number <> ''
                THEN 1 ELSE 0 END) AS rows_with_or_number,
       GROUP_CONCAT(receipt_number ORDER BY id) AS receipt_numbers
FROM payments
WHERE student_id IN (SELECT applicant_id FROM applicants
                      WHERE student_user_id = @student_user_id);

SELECT cn.id, cn.number, cn.source, cn.issued_at
FROM control_numbers cn
WHERE cn.student_user_id = @student_user_id
   OR cn.applicant_id IN (SELECT applicant_id FROM applicants
                           WHERE student_user_id = @student_user_id)
ORDER BY cn.id;

-- --------------------------- ID SETS (temp tables) ---------------------------
DROP TABLE IF EXISTS _pgpc_del_students;
DROP TABLE IF EXISTS _pgpc_del_applicants;
DROP TABLE IF EXISTS _pgpc_del_forms;
DROP TABLE IF EXISTS _pgpc_del_eas;
DROP TABLE IF EXISTS _pgpc_del_assessments;
DROP TABLE IF EXISTS _pgpc_del_payments;
DROP TABLE IF EXISTS _pgpc_del_skipped;

CREATE TABLE _pgpc_del_students    (id INT NOT NULL PRIMARY KEY);
CREATE TABLE _pgpc_del_applicants  (id INT NOT NULL PRIMARY KEY);
CREATE TABLE _pgpc_del_forms       (id INT NOT NULL PRIMARY KEY);
CREATE TABLE _pgpc_del_eas         (id INT NOT NULL PRIMARY KEY);
CREATE TABLE _pgpc_del_assessments (id INT NOT NULL PRIMARY KEY);
CREATE TABLE _pgpc_del_payments    (id INT NOT NULL PRIMARY KEY);
CREATE TABLE _pgpc_del_skipped     (table_name VARCHAR(64) NOT NULL PRIMARY KEY);

INSERT INTO _pgpc_del_students (id)
SELECT id FROM student_users WHERE id = @student_user_id;

INSERT INTO _pgpc_del_applicants (id)
SELECT applicant_id FROM applicants WHERE student_user_id = @student_user_id;

INSERT IGNORE INTO _pgpc_del_applicants (id)
SELECT applicant_id FROM registration_forms WHERE student_user_id = @student_user_id;

INSERT INTO _pgpc_del_forms (id)
SELECT id FROM registration_forms WHERE student_user_id = @student_user_id;

INSERT INTO _pgpc_del_eas (id)
SELECT id FROM enrollment_assessments
WHERE student_user_id = @student_user_id
   OR applicant_id IN (SELECT id FROM _pgpc_del_applicants)
   OR registration_form_id IN (SELECT id FROM _pgpc_del_forms);

INSERT INTO _pgpc_del_assessments (id)
SELECT id FROM assessments WHERE student_id IN (SELECT id FROM _pgpc_del_applicants);

INSERT INTO _pgpc_del_payments (id)
SELECT id FROM payments WHERE student_id IN (SELECT id FROM _pgpc_del_applicants);

-- Runs one DELETE only when its table exists on this server (some tables were
-- added by later migrations). Missing tables are recorded, never fatal.
DROP PROCEDURE IF EXISTS _pgpc_del_exec;

DELIMITER $$
CREATE PROCEDURE _pgpc_del_exec(IN p_table VARCHAR(64), IN p_where TEXT)
BEGIN
    IF EXISTS (SELECT 1 FROM information_schema.TABLES
                WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = p_table) THEN
        SET @pgpc_sql = CONCAT('DELETE FROM `', p_table, '` WHERE ', p_where);
        PREPARE pgpc_st FROM @pgpc_sql;
        EXECUTE pgpc_st;
        DEALLOCATE PREPARE pgpc_st;
    ELSE
        INSERT IGNORE INTO _pgpc_del_skipped (table_name) VALUES (p_table);
    END IF;
END$$
DELIMITER ;

-- ------------------------------- DELETE --------------------------------------
-- Order = website/admin_tools/delete_student.py PLAN (the app's own delete).
SELECT '=== 4. DELETING ===' AS info;

START TRANSACTION;

CALL _pgpc_del_exec('financial_exceptions',
    'student_user_id IN (SELECT id FROM _pgpc_del_students) OR applicant_id IN (SELECT id FROM _pgpc_del_applicants)');

CALL _pgpc_del_exec('payment_verifications',
    'payment_id IN (SELECT id FROM _pgpc_del_payments)');

CALL _pgpc_del_exec('payment_submissions',
    'payment_id IN (SELECT id FROM _pgpc_del_payments)');

CALL _pgpc_del_exec('payment_revisions',
    'original_payment_id IN (SELECT id FROM _pgpc_del_payments) OR reversal_payment_id IN (SELECT id FROM _pgpc_del_payments) OR new_payment_id IN (SELECT id FROM _pgpc_del_payments)');

CALL _pgpc_del_exec('payment_reversals',
    'payment_id IN (SELECT id FROM _pgpc_del_payments) OR reversal_payment_id IN (SELECT id FROM _pgpc_del_payments)');

CALL _pgpc_del_exec('enrollment_overrides',
    'student_user_id IN (SELECT id FROM _pgpc_del_students) OR applicant_id IN (SELECT id FROM _pgpc_del_applicants)');

CALL _pgpc_del_exec('enrollment_assessment_items',
    'enrollment_assessment_id IN (SELECT id FROM _pgpc_del_eas) OR assessment_id IN (SELECT id FROM _pgpc_del_assessments)');

CALL _pgpc_del_exec('down_payments',
    'student_user_id IN (SELECT id FROM _pgpc_del_students) OR applicant_id IN (SELECT id FROM _pgpc_del_applicants)');

CALL _pgpc_del_exec('down_payment_guards',
    'student_user_id IN (SELECT id FROM _pgpc_del_students)');

CALL _pgpc_del_exec('registration_form_subjects',
    'registration_form_id IN (SELECT id FROM _pgpc_del_forms)');

CALL _pgpc_del_exec('regform_post_checkin_changes',
    'registration_form_id IN (SELECT id FROM _pgpc_del_forms) OR student_user_id IN (SELECT id FROM _pgpc_del_students)');

CALL _pgpc_del_exec('payments',
    'student_id IN (SELECT id FROM _pgpc_del_applicants)');

CALL _pgpc_del_exec('enrollment_checkins',
    'student_user_id IN (SELECT id FROM _pgpc_del_students) OR applicant_id IN (SELECT id FROM _pgpc_del_applicants) OR registration_form_id IN (SELECT id FROM _pgpc_del_forms)');

CALL _pgpc_del_exec('enrollment_assessments',
    'student_user_id IN (SELECT id FROM _pgpc_del_students) OR applicant_id IN (SELECT id FROM _pgpc_del_applicants) OR registration_form_id IN (SELECT id FROM _pgpc_del_forms)');

CALL _pgpc_del_exec('control_numbers',
    'student_user_id IN (SELECT id FROM _pgpc_del_students) OR applicant_id IN (SELECT id FROM _pgpc_del_applicants) OR registration_form_id IN (SELECT id FROM _pgpc_del_forms)');

CALL _pgpc_del_exec('voucher_returns',
    'student_id IN (SELECT id FROM _pgpc_del_applicants)');

CALL _pgpc_del_exec('student_discounts_applied',
    'student_id IN (SELECT id FROM _pgpc_del_applicants)');

CALL _pgpc_del_exec('section_assignment_batch_items',
    'applicant_id IN (SELECT id FROM _pgpc_del_applicants)');

CALL _pgpc_del_exec('registration_forms',
    'id IN (SELECT id FROM _pgpc_del_forms)');

CALL _pgpc_del_exec('grades',
    'student_id IN (SELECT id FROM _pgpc_del_applicants)');

CALL _pgpc_del_exec('form_drafts',
    'student_user_id IN (SELECT id FROM _pgpc_del_students) OR applicant_id IN (SELECT id FROM _pgpc_del_applicants)');

CALL _pgpc_del_exec('enrollment_returns',
    'student_user_id IN (SELECT id FROM _pgpc_del_students) OR applicant_id IN (SELECT id FROM _pgpc_del_applicants)');

CALL _pgpc_del_exec('document_history',
    'applicant_id IN (SELECT id FROM _pgpc_del_applicants)');

CALL _pgpc_del_exec('assessments',
    'student_id IN (SELECT id FROM _pgpc_del_applicants)');

CALL _pgpc_del_exec('application_messages',
    'applicant_id IN (SELECT id FROM _pgpc_del_applicants)');

CALL _pgpc_del_exec('applicant_addresses',
    'applicant_id IN (SELECT id FROM _pgpc_del_applicants)');

CALL _pgpc_del_exec('student_payments',
    'student_user_id IN (SELECT id FROM _pgpc_del_students)');

CALL _pgpc_del_exec('student_grades',
    'student_user_id IN (SELECT id FROM _pgpc_del_students)');

CALL _pgpc_del_exec('student_curricula',
    'student_user_id IN (SELECT id FROM _pgpc_del_students)');

CALL _pgpc_del_exec('applicants',
    'applicant_id IN (SELECT id FROM _pgpc_del_applicants)');

CALL _pgpc_del_exec('student_enrollment_records',
    'student_user_id IN (SELECT id FROM _pgpc_del_students)');

CALL _pgpc_del_exec('student_assessments',
    'student_user_id IN (SELECT id FROM _pgpc_del_students)');

CALL _pgpc_del_exec('grade_holds',
    'student_user_id IN (SELECT id FROM _pgpc_del_students)');

CALL _pgpc_del_exec('enrollment_checklist_items',
    'student_user_id IN (SELECT id FROM _pgpc_del_students)');

CALL _pgpc_del_exec('down_payment_requirements',
    'student_user_id IN (SELECT id FROM _pgpc_del_students)');

CALL _pgpc_del_exec('student_assistants',
    'student_user_id IN (SELECT id FROM _pgpc_del_students)');

CALL _pgpc_del_exec('student_users',
    'id IN (SELECT id FROM _pgpc_del_students)');

CALL _pgpc_del_exec('enrollment_audit_log',
    'student_user_id IN (SELECT id FROM _pgpc_del_students) OR applicant_id IN (SELECT id FROM _pgpc_del_applicants)');

CALL _pgpc_del_exec('finance_audit_log',
    'applicant_id IN (SELECT id FROM _pgpc_del_applicants)');

CALL _pgpc_del_exec('registration_form_changes',
    'registration_form_id IN (SELECT id FROM _pgpc_del_forms)');

COMMIT;

DROP PROCEDURE IF EXISTS _pgpc_del_exec;

-- ------------------------------- VERIFY --------------------------------------
SELECT '=== 5. VERIFY (expect 0) ===' AS info;

SELECT COUNT(*) AS student_users_left
FROM student_users WHERE id IN (SELECT id FROM _pgpc_del_students);

SELECT COUNT(*) AS applicants_left
FROM applicants WHERE applicant_id IN (SELECT id FROM _pgpc_del_applicants);

SELECT COUNT(*) AS registration_forms_left
FROM registration_forms WHERE id IN (SELECT id FROM _pgpc_del_forms);

SELECT COUNT(*) AS enrollment_assessments_left
FROM enrollment_assessments WHERE id IN (SELECT id FROM _pgpc_del_eas);

SELECT COUNT(*) AS assessments_left
FROM assessments WHERE id IN (SELECT id FROM _pgpc_del_assessments);

SELECT COUNT(*) AS payments_left
FROM payments WHERE id IN (SELECT id FROM _pgpc_del_payments);

-- Same information_schema sweep as the view script: any row still pointing at
-- the deleted ids appears here. "deleted_student_archive" may legitimately keep
-- an older archive copy; everything else should be empty.
SELECT '=== 6. LEFTOVER REFERENCES (expect empty) ===' AS info;

SET @su_ids   = (SELECT COALESCE(GROUP_CONCAT(id ORDER BY id), 'NULL') FROM _pgpc_del_students);
SET @ap_ids   = (SELECT COALESCE(GROUP_CONCAT(id ORDER BY id), 'NULL') FROM _pgpc_del_applicants);
SET @form_ids = (SELECT COALESCE(GROUP_CONCAT(id ORDER BY id), 'NULL') FROM _pgpc_del_forms);
SET @ea_ids   = (SELECT COALESCE(GROUP_CONCAT(id ORDER BY id), 'NULL') FROM _pgpc_del_eas);
SET @pay_ids  = (SELECT COALESCE(GROUP_CONCAT(id ORDER BY id), 'NULL') FROM _pgpc_del_payments);

SET @dep_parts = (
    SELECT GROUP_CONCAT(
             CONCAT('SELECT ', QUOTE(c.TABLE_NAME), ' AS table_name, ',
                    QUOTE(c.COLUMN_NAME), ' AS column_name, COUNT(*) AS rows_found',
                    ' FROM `', c.TABLE_NAME, '` WHERE `', c.COLUMN_NAME, '` IN (',
                    CASE c.COLUMN_NAME
                        WHEN 'student_user_id'          THEN @su_ids
                        WHEN 'applicant_id'             THEN @ap_ids
                        WHEN 'student_id'               THEN @ap_ids
                        WHEN 'registration_form_id'     THEN @form_ids
                        WHEN 'enrollment_assessment_id' THEN @ea_ids
                        WHEN 'payment_id'               THEN @pay_ids
                    END,
                    ')')
             ORDER BY c.TABLE_NAME, c.COLUMN_NAME SEPARATOR ' UNION ALL ')
    FROM information_schema.COLUMNS c
    WHERE c.TABLE_SCHEMA = DATABASE()
      AND c.COLUMN_NAME IN ('student_user_id', 'applicant_id', 'student_id',
                            'registration_form_id', 'enrollment_assessment_id',
                            'payment_id')
      AND c.TABLE_NAME NOT IN ('_pgpc_del_students', '_pgpc_del_applicants',
                               '_pgpc_del_forms', '_pgpc_del_eas',
                               '_pgpc_del_assessments', '_pgpc_del_payments',
                               '_pgpc_del_skipped')
);

SET @dep_sql = CONCAT(
    'SELECT table_name, column_name, rows_found FROM (',
    IFNULL(@dep_parts, 'SELECT NULL AS table_name, NULL AS column_name, 0 AS rows_found'),
    ') AS dep WHERE rows_found > 0 ORDER BY table_name, column_name');

PREPARE _pgpc_dep FROM @dep_sql;
EXECUTE _pgpc_dep;
DEALLOCATE PREPARE _pgpc_dep;

SELECT '=== 7. TABLES SKIPPED (not present on this server) ===' AS info;
SELECT table_name FROM _pgpc_del_skipped ORDER BY table_name;

DROP TABLE IF EXISTS _pgpc_del_students;
DROP TABLE IF EXISTS _pgpc_del_applicants;
DROP TABLE IF EXISTS _pgpc_del_forms;
DROP TABLE IF EXISTS _pgpc_del_eas;
DROP TABLE IF EXISTS _pgpc_del_assessments;
DROP TABLE IF EXISTS _pgpc_del_payments;
DROP TABLE IF EXISTS _pgpc_del_skipped;

SELECT '=== END ===' AS info;
