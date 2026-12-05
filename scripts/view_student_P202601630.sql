-- =============================================================================
-- P202601630 - READ-ONLY VIEW (verify BEFORE deleting)
--
-- Nothing in this file changes data. It shows:
--   1. the student account and application
--   2. the registration forms + assessments
--   3. payments, receipts and control numbers (money warning)
--   4. a complete count of EVERY row in EVERY table that points at this
--      student, built from information_schema (works even for tables this
--      script does not know about).
--
-- Run on the VPS:
--   cd /var/www/pgpc/PGPC_Integration
--   set -a; source .env; set +a
--   MYSQL_PWD="$DB_PASSWORD" mysql -u "$DB_USER" "$DB_NAME" \
--     --table < scripts/view_student_P202601630.sql
-- =============================================================================

SET NAMES utf8mb4;
SET SESSION group_concat_max_len = 1048576;

SET @student_no    = 'P202601630';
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

-- Fallback: the admission form is still a draft, so the number was typed into
-- form_drafts.data (JSON) and no applicants row exists yet.
SET @student_user_id = IFNULL(@student_user_id, (
    SELECT fd.student_user_id
    FROM form_drafts fd
    WHERE @key <> ''
      AND fd.form_key IN ('admission', 'enrollment')
      AND UPPER(fd.data) LIKE CONCAT('%', @key, '%')
    ORDER BY fd.id DESC
    LIMIT 1
));

-- ------------------------------- 1. STATUS -----------------------------------
SELECT '=== 1. STATUS ===' AS info;

SELECT @student_no     AS student_no,
       @student_user_id AS student_user_id,
       CASE WHEN @student_user_id IS NULL
            THEN 'STOP: student number not found - check the number or fill @student_email'
            WHEN (SELECT COUNT(*) FROM applicants
                   WHERE student_user_id = @student_user_id) = 0
            THEN 'FOUND (account only - admission form not submitted; draft in form_drafts)'
            ELSE 'FOUND - read the sections below before deleting'
       END AS status;

-- Only shows rows when the number was NOT found anywhere: the newest accounts,
-- so you can spot the right one by email / creation date and fill @student_email.
SELECT '=== 1b. NEWEST ACCOUNTS (only when the number was not found) ===' AS info;

SELECT su.id, su.email, su.old_student_id, su.student_type, su.is_verified,
       su.created_at,
       (SELECT COUNT(*) FROM applicants a WHERE a.student_user_id = su.id) AS applications,
       (SELECT COUNT(*) FROM form_drafts fd WHERE fd.student_user_id = su.id) AS drafts
FROM student_users su
WHERE @student_user_id IS NULL
ORDER BY (applications = 0) DESC, su.id DESC
LIMIT 40;

SELECT '=== 2. ACCOUNT + APPLICATION ===' AS info;

SELECT su.id AS student_user_id, su.email, su.old_student_id AS login_no,
       su.student_type, su.is_verified, su.created_at AS account_created,
       a.applicant_id, a.old_student_id AS applicant_no,
       a.last_name, a.first_name, a.middle_name,
       a.program_choice, a.application_status,
       a.enrollment_year_level, a.enrollment_semester,
       a.control_number, a.section_id, s.section_name,
       a.permanent_address_street_barangay,
       a.permanent_address_city_municipality,
       a.permanent_address_province,
       a.permanent_address_postal_code
FROM student_users su
LEFT JOIN applicants a ON a.student_user_id = su.id
LEFT JOIN sections   s ON s.id = a.section_id
WHERE su.id = @student_user_id
ORDER BY a.applicant_id;

-- All applicants that share this login (normally just one).
SELECT a.applicant_id, a.old_student_id, a.last_name, a.first_name,
       a.program_choice, a.application_status, a.student_user_id
FROM applicants a
WHERE a.student_user_id = @student_user_id
   OR a.applicant_id IN (SELECT applicant_id FROM registration_forms
                          WHERE student_user_id = @student_user_id)
ORDER BY a.applicant_id;

SELECT '=== 2b. DRAFT FORMS (never submitted) ===' AS info;

SELECT fd.id, fd.form_key, fd.applicant_id, fd.revision,
       CHAR_LENGTH(fd.data) AS data_bytes, fd.updated_at,
       CASE WHEN @key <> '' AND UPPER(fd.data) LIKE CONCAT('%', @key, '%')
            THEN 'contains the student number' ELSE '' END AS note
FROM form_drafts fd
WHERE fd.student_user_id = @student_user_id
ORDER BY fd.id;

-- ------------------------- 3. FORMS + ASSESSMENTS ----------------------------
SELECT '=== 3. REGISTRATION FORMS + ASSESSMENTS ===' AS info;

SELECT f.id AS form_id, f.status AS form_status, f.year_level, f.total_units,
       f.classification, f.control_number AS form_control_no,
       t.year_name, t.semester, p.title AS program, s.section_name,
       f.created_at, f.finalized_at,
       ea.id AS enrollment_assessment_id, ea.residency,
       ea.total_units AS assessed_units, ea.total_assessment,
       (SELECT COUNT(*) FROM enrollment_assessment_items i
         WHERE i.enrollment_assessment_id = ea.id) AS assessment_items
FROM registration_forms f
LEFT JOIN academic_terms t ON t.id = f.academic_term_id
LEFT JOIN programs       p ON p.program_id = f.program_id
LEFT JOIN sections       s ON s.id = f.section_id
LEFT JOIN enrollment_assessments ea ON ea.registration_form_id = f.id
WHERE f.student_user_id = @student_user_id
ORDER BY f.id;

-- --------------------------- 4. MONEY / NUMBERS ------------------------------
SELECT '=== 4. PAYMENTS, RECEIPTS, CONTROL NUMBERS ===' AS info;

SELECT COUNT(*) AS payment_rows,
       COALESCE(SUM(amount_paid), 0) AS total_paid,
       SUM(CASE WHEN receipt_number IS NOT NULL AND receipt_number <> ''
                THEN 1 ELSE 0 END) AS rows_with_or_number
FROM payments
WHERE student_id IN (SELECT applicant_id FROM applicants
                      WHERE student_user_id = @student_user_id);

SELECT p.id, p.receipt_number, p.amount_paid, p.payment_date,
       p.payment_method, p.assessment_id, p.remark, p.cashier_username, p.created_at
FROM payments p
WHERE p.student_id IN (SELECT applicant_id FROM applicants
                        WHERE student_user_id = @student_user_id)
ORDER BY p.id;

SELECT cn.id, cn.number, cn.academic_term_id, cn.registration_form_id,
       cn.source, cn.issued_at
FROM control_numbers cn
WHERE cn.student_user_id = @student_user_id
   OR cn.applicant_id IN (SELECT applicant_id FROM applicants
                           WHERE student_user_id = @student_user_id)
ORDER BY cn.id;

-- ---------------- 5. EVERY ROW THAT POINTS AT THIS STUDENT -------------------
-- Built at run time from information_schema, so it also lists tables this
-- script does not know about. A non-empty result is exactly what a delete
-- would remove (or, for an unexpected table, what would BLOCK the delete).
SELECT '=== 5. ROW COUNTS (all referencing tables) ===' AS info;

DROP TABLE IF EXISTS _pgpc_v_students;
DROP TABLE IF EXISTS _pgpc_v_applicants;
DROP TABLE IF EXISTS _pgpc_v_forms;
DROP TABLE IF EXISTS _pgpc_v_eas;
DROP TABLE IF EXISTS _pgpc_v_payments;

CREATE TABLE _pgpc_v_students   (id INT NOT NULL PRIMARY KEY);
CREATE TABLE _pgpc_v_applicants (id INT NOT NULL PRIMARY KEY);
CREATE TABLE _pgpc_v_forms      (id INT NOT NULL PRIMARY KEY);
CREATE TABLE _pgpc_v_eas        (id INT NOT NULL PRIMARY KEY);
CREATE TABLE _pgpc_v_payments   (id INT NOT NULL PRIMARY KEY);

INSERT INTO _pgpc_v_students (id)
SELECT id FROM student_users WHERE id = @student_user_id;

INSERT INTO _pgpc_v_applicants (id)
SELECT applicant_id FROM applicants WHERE student_user_id = @student_user_id;

INSERT IGNORE INTO _pgpc_v_applicants (id)
SELECT applicant_id FROM registration_forms WHERE student_user_id = @student_user_id;

INSERT INTO _pgpc_v_forms (id)
SELECT id FROM registration_forms WHERE student_user_id = @student_user_id;

INSERT INTO _pgpc_v_eas (id)
SELECT id FROM enrollment_assessments
WHERE student_user_id = @student_user_id
   OR applicant_id IN (SELECT id FROM _pgpc_v_applicants)
   OR registration_form_id IN (SELECT id FROM _pgpc_v_forms);

INSERT INTO _pgpc_v_payments (id)
SELECT id FROM payments WHERE student_id IN (SELECT id FROM _pgpc_v_applicants);

SET @su_ids   = (SELECT COALESCE(GROUP_CONCAT(id ORDER BY id), 'NULL') FROM _pgpc_v_students);
SET @ap_ids   = (SELECT COALESCE(GROUP_CONCAT(id ORDER BY id), 'NULL') FROM _pgpc_v_applicants);
SET @form_ids = (SELECT COALESCE(GROUP_CONCAT(id ORDER BY id), 'NULL') FROM _pgpc_v_forms);
SET @ea_ids   = (SELECT COALESCE(GROUP_CONCAT(id ORDER BY id), 'NULL') FROM _pgpc_v_eas);
SET @pay_ids  = (SELECT COALESCE(GROUP_CONCAT(id ORDER BY id), 'NULL') FROM _pgpc_v_payments);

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
      AND c.TABLE_NAME NOT IN ('_pgpc_v_students', '_pgpc_v_applicants',
                               '_pgpc_v_forms', '_pgpc_v_eas', '_pgpc_v_payments')
);

SET @dep_sql = CONCAT(
    'SELECT table_name, column_name, rows_found FROM (',
    IFNULL(@dep_parts, 'SELECT NULL AS table_name, NULL AS column_name, 0 AS rows_found'),
    ') AS dep WHERE rows_found > 0 ORDER BY table_name, column_name');

PREPARE _pgpc_dep FROM @dep_sql;
EXECUTE _pgpc_dep;
DEALLOCATE PREPARE _pgpc_dep;

DROP TABLE IF EXISTS _pgpc_v_students;
DROP TABLE IF EXISTS _pgpc_v_applicants;
DROP TABLE IF EXISTS _pgpc_v_forms;
DROP TABLE IF EXISTS _pgpc_v_eas;
DROP TABLE IF EXISTS _pgpc_v_payments;

SELECT '=== END OF VIEW - nothing was changed ===' AS info;
