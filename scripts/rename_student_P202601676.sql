-- =============================================================================
-- P202601676 - Tomatong, Christian  ->  Tomarong, Christian
--
-- Run on the VPS:
--   cd /var/www/pgpc/PGPC_Integration
--   set -a; source .env; set +a
--   MYSQL_PWD="$DB_PASSWORD" mysql -u "$DB_USER" "$DB_NAME" \
--     < scripts/rename_student_P202601676.sql
--
-- Rehearse: change the final COMMIT; to ROLLBACK; and run once.
-- =============================================================================

SET NAMES utf8mb4;

SET @student_no     = 'P202601676';
SET @old_last_name  = 'Tomatong';
SET @new_last_name  = 'Tomarong';

SET @student_user_id = (
    SELECT id FROM student_users
    WHERE old_student_id = @student_no
    ORDER BY id DESC
    LIMIT 1
);

SET @applicant_id = (
    SELECT applicant_id FROM applicants
    WHERE student_user_id = @student_user_id
    ORDER BY applicant_id DESC
    LIMIT 1
);

-- ------------------------------- PREVIEW -------------------------------------
SELECT
    @student_user_id AS student_user_id,
    @applicant_id    AS applicant_id,
    CASE
        WHEN @student_user_id IS NULL THEN 'STOP: student number not found'
        WHEN @applicant_id IS NULL THEN 'STOP: no applicant record'
        ELSE 'OK: ready to update'
    END AS status;

SELECT su.id AS student_user_id, su.old_student_id, su.email,
       a.applicant_id, a.last_name, a.first_name, a.middle_name,
       a.application_status, a.enrollment_year_level, a.enrollment_semester,
       a.section_id
FROM student_users su
LEFT JOIN applicants a ON a.student_user_id = su.id
WHERE su.id = @student_user_id
ORDER BY a.applicant_id;

-- ------------------------------- UPDATE --------------------------------------
START TRANSACTION;

UPDATE applicants
SET last_name = @new_last_name,
    last_updated_at = NOW()
WHERE student_user_id = @student_user_id
  AND UPPER(TRIM(last_name)) = UPPER(@old_last_name);

INSERT INTO enrollment_audit_log
    (action, student_user_id, applicant_id, academic_term_id, details,
     performed_by, performed_role, performed_at)
SELECT
    'student_name_update',
    @student_user_id,
    @applicant_id,
    NULL,
    JSON_OBJECT(
        'student_no', @student_no,
        'field', 'last_name',
        'before', @old_last_name,
        'after', @new_last_name
    ),
    'VPS SQL', 'admin', NOW()
FROM DUAL
WHERE @student_user_id IS NOT NULL;

COMMIT;

-- ------------------------------- VERIFY --------------------------------------
SELECT su.id AS student_user_id, su.old_student_id, su.email,
       a.applicant_id, a.last_name, a.first_name, a.middle_name,
       a.application_status, a.enrollment_year_level, a.enrollment_semester,
       a.section_id
FROM student_users su
JOIN applicants a ON a.student_user_id = su.id
WHERE su.id = @student_user_id
ORDER BY a.applicant_id;
