-- =============================================================================
-- FIND a student number in the database - READ ONLY (nothing is changed)
--
-- The number may exist in any of these places:
--   student_users.old_student_id            (the login number)
--   applicants.old_student_id / control_number (a submitted application)
--   form_drafts.data                        (an admission form never submitted)
--
-- Run on the VPS:
--   cd /var/www/pgpc/PGPC_Integration
--   set -a; source .env; set +a
--   MYSQL_PWD="$DB_PASSWORD" mysql -u "$DB_USER" "$DB_NAME" \
--     --table < scripts/find_student_P202601619.sql
-- =============================================================================

SET NAMES utf8mb4;

SET @student_no = 'P202601619';
SET @key        = UPPER(TRIM(@student_no));

-- digits only, to catch variants such as 202601619 (without the P) or with spaces
SET @digits = REPLACE(REPLACE(REPLACE(@key, 'P', ''), '-', ''), ' ', '');

SELECT '=== 1. WHERE IT WAS FOUND ===' AS info;

SELECT
    (SELECT COUNT(*) FROM student_users WHERE UPPER(TRIM(old_student_id)) = @key) AS in_student_users,
    (SELECT COUNT(*) FROM applicants
      WHERE UPPER(TRIM(old_student_id)) = @key OR UPPER(TRIM(control_number)) = @key) AS in_applicants,
    (SELECT COUNT(*) FROM form_drafts
      WHERE @key <> '' AND UPPER(data) LIKE CONCAT('%', @key, '%')) AS in_form_drafts;

SELECT '=== 2. STUDENT ACCOUNTS (login) ===' AS info;

SELECT su.id AS student_user_id, su.email, su.old_student_id AS login_no,
       su.student_type, su.is_verified, su.created_at,
       (SELECT COUNT(*) FROM applicants a WHERE a.student_user_id = su.id) AS applications,
       (SELECT COUNT(*) FROM form_drafts fd WHERE fd.student_user_id = su.id) AS drafts,
       (SELECT COUNT(*) FROM registration_forms f WHERE f.student_user_id = su.id) AS regforms
FROM student_users su
WHERE UPPER(TRIM(su.old_student_id)) = @key
   OR su.id IN (SELECT a.student_user_id FROM applicants a
                 WHERE UPPER(TRIM(a.old_student_id)) = @key
                    OR UPPER(TRIM(a.control_number)) = @key)
   OR su.id IN (SELECT fd.student_user_id FROM form_drafts fd
                 WHERE @key <> '' AND UPPER(fd.data) LIKE CONCAT('%', @key, '%'))
ORDER BY su.id;

SELECT '=== 3. APPLICATIONS (submitted) ===' AS info;

SELECT a.applicant_id, a.student_user_id, a.old_student_id, a.control_number,
       a.last_name, a.first_name, a.middle_name,
       a.program_choice, a.application_status,
       a.enrollment_year_level, a.enrollment_semester,
       a.academic_year, a.submitted_at
FROM applicants a
WHERE UPPER(TRIM(a.old_student_id)) = @key
   OR UPPER(TRIM(a.control_number)) = @key
ORDER BY a.applicant_id;

SELECT '=== 4. DRAFT FORMS (never submitted) ===' AS info;

SELECT fd.id, fd.student_user_id, fd.form_key, fd.revision,
       fd.applicant_id, CHAR_LENGTH(fd.data) AS data_bytes, fd.updated_at
FROM form_drafts fd
WHERE @key <> '' AND UPPER(fd.data) LIKE CONCAT('%', @key, '%')
ORDER BY fd.id;

SELECT '=== 5. REGISTRATION FORMS / ASSESSMENTS ===' AS info;

SELECT f.id AS form_id, f.student_user_id, f.status AS form_status,
       f.year_level, f.total_units, t.year_name, t.semester,
       p.title AS program, s.section_name,
       ea.id AS enrollment_assessment_id, ea.residency, ea.total_assessment
FROM registration_forms f
LEFT JOIN academic_terms t ON t.id = f.academic_term_id
LEFT JOIN programs       p ON p.program_id = f.program_id
LEFT JOIN sections       s ON s.id = f.section_id
LEFT JOIN enrollment_assessments ea ON ea.registration_form_id = f.id
WHERE f.student_user_id IN (
        SELECT su.id FROM student_users su
         WHERE UPPER(TRIM(su.old_student_id)) = @key
            OR su.id IN (SELECT a.student_user_id FROM applicants a
                          WHERE UPPER(TRIM(a.old_student_id)) = @key
                             OR UPPER(TRIM(a.control_number)) = @key)
      )
ORDER BY f.id;

SELECT '=== 6. SIMILAR NUMBERS (same digits, different formatting) ===' AS info;

SELECT 'student_users' AS found_in, su.id, su.email,
       su.old_student_id AS number, su.created_at
FROM student_users su
WHERE su.old_student_id LIKE CONCAT('%', @digits, '%')
ORDER BY su.id;

SELECT 'applicants' AS found_in, a.applicant_id AS id, a.email_address AS email,
       COALESCE(a.old_student_id, a.control_number) AS number, a.submitted_at AS created_at
FROM applicants a
WHERE a.old_student_id   LIKE CONCAT('%', @digits, '%')
   OR a.control_number   LIKE CONCAT('%', @digits, '%')
ORDER BY a.applicant_id;

SELECT '=== END OF SEARCH - nothing was changed ===' AS info;
