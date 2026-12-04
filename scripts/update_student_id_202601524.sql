-- =============================================================================
-- Student ID: 202601524  ->  P202601524
--
-- Changes ONLY the student currently carrying the exact ID 202601643.
-- The ID lives in TWO places (same rule as admin Edit Student):
--   student_users.old_student_id
--   applicants.old_student_id  (+ control_number when it mirrors the ID)
-- Everything else keys students by integer ids, so pages show the new ID live.
--
-- REHEARSE FIRST: change the final COMMIT; to ROLLBACK; and run once.
--
-- On the VPS (SSH):
--   cd /var/www/pgpc/PGPC_Integration
--   set -a; source .env; set +a
--   MYSQL_PWD="$DB_PASSWORD" mysql -u "$DB_USER" "$DB_NAME" \
--     < scripts/update_student_id_202601524.sql
--
-- Or paste this whole file into Hostinger's phpMyAdmin SQL tab.
-- =============================================================================

SET NAMES utf8mb4;

SET @old_student_no = '202601524';
SET @new_student_no = 'P202601524';
SET @reason         = 'Corrected Student ID format (missing P prefix)';

-- ------------------------------- WHO -----------------------------------------
-- Primary: the application carrying the ID (the value the app displays/edits).
SET @applicant_id = (
    SELECT applicant_id FROM applicants
    WHERE UPPER(TRIM(old_student_id)) = @old_student_no
    ORDER BY applicant_id DESC
    LIMIT 1
);
SET @applicant_suid = (
    SELECT student_user_id FROM applicants WHERE applicant_id = @applicant_id
);

-- Secondary: a legacy row that only has the ID in control_number.
SET @applicant_id = COALESCE(@applicant_id, (
    SELECT applicant_id FROM applicants
    WHERE UPPER(TRIM(control_number)) = @old_student_no
      AND (old_student_id IS NULL OR TRIM(old_student_id) = '')
    ORDER BY applicant_id DESC
    LIMIT 1
));
SET @applicant_suid = COALESCE(@applicant_suid, (
    SELECT student_user_id FROM applicants WHERE applicant_id = @applicant_id
));

-- Fallback: the ID exists only on the student account row.
SET @suid_from_users = (
    SELECT id FROM student_users
    WHERE UPPER(TRIM(old_student_id)) = @old_student_no
    ORDER BY id DESC
    LIMIT 1
);

SET @student_user_id = COALESCE(@applicant_suid, @suid_from_users);

-- If found via the account only, take its latest application that has no ID yet
-- (never overwrite an application that already carries a different ID).
SET @applicant_id = COALESCE(@applicant_id, (
    SELECT applicant_id FROM applicants
    WHERE student_user_id = COALESCE(@student_user_id, -1)
      AND (old_student_id IS NULL OR TRIM(old_student_id) = '')
    ORDER BY applicant_id DESC
    LIMIT 1
));

-- --------------------------- SAFETY CHECKS -----------------------------------
-- Other holders of the old ID (must be zero: "this student only").
SET @other_student_users = (
    SELECT COUNT(*) FROM student_users
    WHERE UPPER(TRIM(old_student_id)) = @old_student_no
      AND id <> COALESCE(@student_user_id, -1)
);
SET @other_applicants = (
    SELECT COUNT(*) FROM applicants
    WHERE (UPPER(TRIM(old_student_id)) = @old_student_no
        OR UPPER(TRIM(control_number)) = @old_student_no)
      AND student_user_id <> COALESCE(@student_user_id, -1)
);

-- Other holders of the NEW ID (uniqueness, same check as Edit Student).
SET @new_in_applicants = (
    SELECT COUNT(*) FROM applicants
    WHERE (UPPER(TRIM(old_student_id)) = @new_student_no
        OR UPPER(TRIM(control_number)) = @new_student_no)
      AND student_user_id <> COALESCE(@student_user_id, -1)
);
SET @new_in_student_users = (
    SELECT COUNT(*) FROM student_users
    WHERE UPPER(TRIM(old_student_id)) = @new_student_no
      AND id <> COALESCE(@student_user_id, -1)
);

SET @ok = (
    @student_user_id IS NOT NULL
    AND @other_student_users = 0
    AND @other_applicants = 0
    AND @new_in_applicants = 0
    AND @new_in_student_users = 0
);

-- ------------------------------- PREVIEW -------------------------------------
SELECT
    @student_user_id     AS student_user_id,
    @applicant_id        AS applicant_id,
    @old_student_no      AS old_student_no,
    @new_student_no      AS new_student_no,
    @other_student_users AS other_holders_in_student_users,
    @other_applicants    AS other_holders_in_applicants,
    @new_in_applicants   AS new_id_used_in_applicants,
    @new_in_student_users AS new_id_used_in_student_users,
    CASE
        WHEN @student_user_id IS NULL    THEN 'STOP: no student with this ID'
        WHEN @other_student_users > 0
          OR @other_applicants > 0       THEN 'STOP: the old ID is held by more than one student'
        WHEN @new_in_applicants > 0
          OR @new_in_student_users > 0   THEN 'STOP: the new ID is already used by another student'
        ELSE 'OK: ready to update'
    END AS status;

SELECT su.id AS student_user_id, su.email, su.old_student_id, su.student_type
FROM student_users su
WHERE su.id = @student_user_id;

SELECT a.applicant_id, a.old_student_id, a.control_number,
       a.last_name, a.first_name, a.middle_name,
       a.application_status, a.enrollment_year_level, a.enrollment_semester, a.section_id
FROM applicants a
WHERE a.student_user_id = @student_user_id
ORDER BY a.applicant_id;

-- ------------------------------- UPDATE --------------------------------------
START TRANSACTION;

-- Same counter lock the ID generator / Edit Student take, so no concurrent
-- check-in can issue P202601524 while this runs.
INSERT IGNORE INTO system_settings (setting_key, setting_value)
VALUES ('last_sequence_number', '0');
SELECT setting_value FROM system_settings
WHERE setting_key = 'last_sequence_number'
FOR UPDATE;

-- Every application of this student that carried the old ID. If the ID was found
-- only on the account row, fill its newest application that had no ID yet.
UPDATE applicants
SET old_student_id = @new_student_no,
    last_updated_at = NOW()
WHERE @ok = 1
  AND student_user_id = @student_user_id
  AND (UPPER(TRIM(old_student_id)) = @old_student_no
       OR (applicant_id = @applicant_id
           AND (old_student_id IS NULL OR TRIM(old_student_id) = '')));

-- The permanent ID is mirrored into control_number when it is issued.
UPDATE applicants
SET control_number = @new_student_no
WHERE @ok = 1
  AND student_user_id = @student_user_id
  AND UPPER(TRIM(control_number)) = @old_student_no;

UPDATE student_users
SET old_student_id = @new_student_no,
    updated_at = NOW()
WHERE @ok = 1
  AND id = @student_user_id;

INSERT INTO enrollment_audit_log
    (action, student_user_id, applicant_id, academic_term_id, details,
     performed_by, performed_role, performed_at)
SELECT
    'student_id_change',
    @student_user_id,
    @applicant_id,
    NULL,
    JSON_OBJECT(
        'before', @old_student_no,
        'after', @new_student_no,
        'reason', @reason,
        'tables', JSON_ARRAY('applicants.old_student_id',
                             'applicants.control_number (when equal)',
                             'student_users.old_student_id')
    ),
    'VPS SQL', 'admin', NOW()
FROM DUAL
WHERE @ok = 1;

COMMIT;

-- ------------------------------- VERIFY --------------------------------------
SELECT su.id AS student_user_id, su.email, su.old_student_id
FROM student_users su
WHERE su.id = @student_user_id;

SELECT a.applicant_id, a.old_student_id, a.control_number,
       a.last_name, a.first_name, a.application_status
FROM applicants a
WHERE a.student_user_id = @student_user_id
ORDER BY a.applicant_id;
