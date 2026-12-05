-- =============================================================================
-- CREATE one student login account (existing / old student)
--
--   email        : sherieaeydecepida@gmail.com
--   student no.  : P202601619
--   password     : 12345678      (stored as the app's pbkdf2:sha256 hash)
--   type         : old (existing student), verified (no OTP step)
--
-- Creates ONLY student_users. The application/admission form is created by the
-- student when they log in and submit it.
--
-- Run on the VPS:
--   cd /var/www/pgpc/PGPC_Integration
--   set -a; source .env; set +a
--   MYSQL_PWD="$DB_PASSWORD" mysql -u "$DB_USER" "$DB_NAME" \
--     --table < scripts/create_student_P202601619.sql
-- =============================================================================

SET NAMES utf8mb4;

SET @email        = 'sherieaeydecepida@gmail.com';
SET @student_no   = 'P202601619';
SET @student_type = 'old';
-- pbkdf2:sha256 hash of '12345678' (Werkzeug 3.1.9, 1,000,000 iterations)
SET @password_hash = 'pbkdf2:sha256:1000000$pmX3pwWGIaISkT9E$4122d45578408718af61bf63da76bca220c0f64dffa97ca651a73e0af8c3f727';

-- ------------------------------- PREVIEW -------------------------------------
SELECT @email AS email, @student_no AS student_no, @student_type AS student_type,
       (SELECT COUNT(*) FROM student_users
         WHERE LOWER(email) = LOWER(@email)) AS email_taken,
       (SELECT COUNT(*) FROM student_users
         WHERE UPPER(TRIM(old_student_id)) = UPPER(TRIM(@student_no))) AS number_taken,
       (SELECT COUNT(*) FROM applicants
         WHERE UPPER(TRIM(old_student_id)) = UPPER(TRIM(@student_no))
            OR UPPER(TRIM(control_number)) = UPPER(TRIM(@student_no))) AS number_on_application;

-- -------------------------------- INSERT -------------------------------------
-- Inserts nothing if the email or the student number is already taken.
START TRANSACTION;

INSERT INTO student_users
    (email, password, is_verified, student_type, old_student_id, created_at, updated_at)
SELECT @email, @password_hash, 1, @student_type, @student_no, NOW(), NOW()
FROM DUAL
WHERE NOT EXISTS (SELECT 1 FROM student_users
                   WHERE LOWER(email) = LOWER(@email))
  AND NOT EXISTS (SELECT 1 FROM student_users
                   WHERE UPPER(TRIM(old_student_id)) = UPPER(TRIM(@student_no)))
  AND NOT EXISTS (SELECT 1 FROM applicants
                   WHERE UPPER(TRIM(old_student_id)) = UPPER(TRIM(@student_no))
                      OR UPPER(TRIM(control_number)) = UPPER(TRIM(@student_no)));

SET @inserted = ROW_COUNT();

COMMIT;

-- ------------------------------- VERIFY --------------------------------------
SELECT @inserted AS rows_inserted;   -- 1 = created, 0 = email/number already taken

SELECT id, email, old_student_id, student_type, is_verified,
       LEFT(password, 24) AS password_prefix, created_at, updated_at
FROM student_users
WHERE LOWER(email) = LOWER(@email);

-- After this, log in at the student login page with:
--   sherieaeydecepida@gmail.com / 12345678
