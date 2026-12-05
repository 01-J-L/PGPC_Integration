-- =============================================================================
-- P207501378 - remove the student's current curriculum assignment.
--
-- The assignment is ended (ended_at = NOW()), not deleted, so the app keeps the
-- history and the student falls back to the program's default curriculum.
--
-- Run on the VPS:
--   cd /var/www/pgpc/PGPC_Integration
--   set -a; source .env; set +a
--   MYSQL_PWD="$DB_PASSWORD" mysql -u "$DB_USER" "$DB_NAME" \
--     < scripts/unassign_curriculum_P207501378.sql
--
-- Rehearse: change the final COMMIT; to ROLLBACK; and run once.
-- =============================================================================

SET NAMES utf8mb4;

SET @student_no = 'P207501378';

SET @student_user_id = (
    SELECT id FROM student_users
    WHERE UPPER(TRIM(old_student_id)) = @student_no
    ORDER BY id DESC
    LIMIT 1
);
SET @student_user_id = COALESCE(@student_user_id, (
    SELECT student_user_id FROM applicants
    WHERE UPPER(TRIM(old_student_id)) = @student_no
    ORDER BY applicant_id DESC
    LIMIT 1
));

SET @applicant_id = (
    SELECT applicant_id FROM applicants
    WHERE student_user_id = COALESCE(@student_user_id, -1)
    ORDER BY applicant_id DESC
    LIMIT 1
);

SET @open_assignments = (
    SELECT COUNT(*) FROM student_curricula
    WHERE student_user_id = COALESCE(@student_user_id, -1)
      AND ended_at IS NULL
);

-- ------------------------------- PREVIEW -------------------------------------
SELECT
    @student_user_id AS student_user_id,
    @applicant_id    AS applicant_id,
    @open_assignments AS open_assignments,
    CASE
        WHEN @student_user_id IS NULL THEN 'STOP: student number not found'
        WHEN @open_assignments = 0     THEN 'NOTHING TO DO: no active curriculum assignment'
        ELSE 'OK: ready to unassign'
    END AS status;

SELECT su.id AS student_user_id, su.old_student_id, su.email,
       a.applicant_id, a.last_name, a.first_name, a.middle_name,
       a.program_choice, a.enrollment_year_level, a.enrollment_semester,
       a.application_status
FROM student_users su
LEFT JOIN applicants a ON a.student_user_id = su.id
WHERE su.id = @student_user_id
ORDER BY a.applicant_id;

SELECT sc.id AS assignment_id, sc.student_user_id, sc.curriculum_version_id,
       cv.name AS curriculum_name, p.program_code, p.title AS program_title,
       sc.assigned_by, sc.assigned_at, sc.ended_at, sc.reason
FROM student_curricula sc
LEFT JOIN curriculum_versions cv ON cv.id = sc.curriculum_version_id
LEFT JOIN programs p ON p.program_id = cv.program_id
WHERE sc.student_user_id = @student_user_id
ORDER BY sc.id;

-- ------------------------------- UPDATE --------------------------------------
START TRANSACTION;

UPDATE student_curricula
SET ended_at = NOW(),
    reason = LEFT(CONCAT('Unassigned via VPS SQL',
                         CASE WHEN reason IS NULL OR TRIM(reason) = '' THEN ''
                              ELSE CONCAT(' (was: ', reason, ')') END), 255)
WHERE student_user_id = @student_user_id
  AND ended_at IS NULL;

INSERT INTO enrollment_audit_log
    (action, student_user_id, applicant_id, academic_term_id, details,
     performed_by, performed_role, performed_at)
SELECT
    'curriculum_unassign',
    @student_user_id,
    @applicant_id,
    NULL,
    JSON_OBJECT(
        'student_no', @student_no,
        'open_assignments', @open_assignments
    ),
    'VPS SQL', 'admin', NOW()
FROM DUAL
WHERE @student_user_id IS NOT NULL
  AND @open_assignments > 0;

COMMIT;

-- ------------------------------- VERIFY --------------------------------------
SELECT sc.id AS assignment_id, sc.curriculum_version_id, cv.name AS curriculum_name,
       sc.assigned_by, sc.assigned_at, sc.ended_at, sc.reason
FROM student_curricula sc
LEFT JOIN curriculum_versions cv ON cv.id = sc.curriculum_version_id
WHERE sc.student_user_id = @student_user_id
ORDER BY sc.id;
