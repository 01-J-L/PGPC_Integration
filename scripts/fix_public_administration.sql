-- =============================================================================
-- PGPC: fix the misspelled program name in student data
--   'Bachelor of Public Administrator'  ->  'Bachelor of Public Administration'
--
-- Safe to run more than once (it only touches rows that still have the typo).
-- Take a backup first:
--   mysqldump --single-transaction -u <user> -p <db_name> > ~/pgpc_backup_$(date +%F_%H%M%S).sql
-- Then run:
--   mysql -u <user> -p <db_name> < scripts/fix_public_administration.sql
-- =============================================================================

SET NAMES utf8mb4;

SET @wrong_program = 'Bachelor of Public Administrator';
SET @right_program = 'Bachelor of Public Administration';

-- ---------------------------- BEFORE (preview) ------------------------------
SELECT 'students to fix' AS check_name, COUNT(*) AS n
FROM applicants
WHERE TRIM(program_choice) = @wrong_program;

SELECT 'programs to fix' AS check_name, COUNT(*) AS n
FROM programs
WHERE TRIM(title) = @wrong_program OR TRIM(program_name) = @wrong_program;

SELECT applicant_id, old_student_id, last_name, first_name, program_choice
FROM applicants
WHERE TRIM(program_choice) = @wrong_program
ORDER BY applicant_id;

-- ------------------------------- THE FIX ------------------------------------
START TRANSACTION;

-- 1) Student records (the actual fix requested)
UPDATE applicants
SET program_choice = @right_program
WHERE TRIM(program_choice) = @wrong_program;

-- 2) Program catalog (keeps program_choice joins/dropdowns working)
UPDATE programs
SET title = @right_program
WHERE TRIM(title) = @wrong_program;

UPDATE programs
SET program_name = @right_program
WHERE TRIM(program_name) = @wrong_program;

-- 3) Finance rules / logs that target a program by its title
UPDATE batch_assessments_log
SET course = @right_program
WHERE TRIM(course) = @wrong_program;

UPDATE down_payment_rules
SET course = @right_program
WHERE TRIM(course) = @wrong_program;

-- 4) Student download visibility and enrollment return history
UPDATE student_downloads
SET target_program = @right_program
WHERE TRIM(target_program) = @wrong_program;

UPDATE enrollment_returns
SET program_choice = @right_program
WHERE TRIM(program_choice) = @wrong_program;

COMMIT;

-- ---------------------------- AFTER (verification) ---------------------------
SELECT 'students still wrong' AS check_name, COUNT(*) AS n
FROM applicants
WHERE TRIM(program_choice) = @wrong_program;

SELECT 'students now correct' AS check_name, COUNT(*) AS n
FROM applicants
WHERE TRIM(program_choice) = @right_program;

SELECT 'programs now correct' AS check_name, COUNT(*) AS n
FROM programs
WHERE TRIM(title) = @right_program OR TRIM(program_name) = @right_program;

SELECT applicant_id, old_student_id, last_name, first_name, program_choice
FROM applicants
WHERE TRIM(program_choice) = @right_program
ORDER BY applicant_id;
