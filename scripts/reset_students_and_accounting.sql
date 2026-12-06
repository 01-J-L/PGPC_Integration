-- =============================================================================
-- PGPC: reset STUDENT records and ACCOUNTING records only.
--
-- TRUNCATES (student side):
--   student accounts, applicants, application messages, documents/drafts,
--   registration forms, enrollment forms/check-ins/overrides/returns,
--   student curricula, grades, grade holds, control numbers,
--   section-assignment runs.
--
-- TRUNCATES (accounting side):
--   assessments, payments, payment verification/reversal/submission/revision
--   rows, down payments, financial exceptions, discounts applied, vouchers,
--   journal entries/lines, cash reconciliations, finance audit log.
--
-- KEEPS:
--   users (User Management) and system_users;
--   CMS (page content, news, announcements, faculty directory, FAQs, hero
--   slides, admission steps, programs/program content, student downloads,
--   receipt layout, settings);
--   academic_terms, programs, courses, subjects, prerequisites, sections,
--   section_curricula, curriculum_versions/subjects/prerequisites/audit;
--   faculty assignments, teaching loads, time slots, rooms, substitutions,
--   notifications;
--   accounting setup: chart_of_accounts, fee_descriptions,
--   batch_assessments_log (fee rules), organization_discounts,
--   down_payment_rules, tuition_unit_rates, enrollment checklist
--   requirements, grade releases.
--
-- down_payment_requirements: only the per-student rows are deleted; the
-- term/program requirements stay.
--
-- DESTRUCTIVE. Back up first. Run once with @confirm_reset = 0 to preview
-- (it stops with ERROR 1644, which is expected), then set it to 1 and run again.
-- =============================================================================

DROP TEMPORARY TABLE IF EXISTS _pgpc_reset_tables;
CREATE TEMPORARY TABLE _pgpc_reset_tables (table_name VARCHAR(64) NOT NULL PRIMARY KEY);

INSERT INTO _pgpc_reset_tables (table_name) VALUES
    -- student accounts and applications
    ('student_users'),
    ('applicants'),
    ('applicant_addresses'),
    ('application_messages'),
    ('document_history'),
    ('form_drafts'),
    ('archived_students'),
    ('deleted_student_archive'),
    -- registration / enrollment
    ('registration_forms'),
    ('registration_form_subjects'),
    ('registration_form_changes'),
    ('regform_post_checkin_changes'),
    ('enrollment_assessments'),
    ('enrollment_assessment_items'),
    ('enrollment_checklist_items'),
    ('enrollment_checkins'),
    ('enrollment_audit_log'),
    ('enrollment_overrides'),
    ('enrollment_returns'),
    ('student_enrollment_records'),
    ('student_curricula'),
    ('student_assessments'),
    ('student_payments'),
    ('student_assistants'),
    ('section_assignment_batches'),
    ('section_assignment_batch_items'),
    -- grades
    ('grades'),
    ('student_grades'),
    ('grade_holds'),
    -- control numbers
    ('control_numbers'),
    ('control_number_sequences'),
    ('receipt_number_guards'),
    -- accounting transactions
    ('assessments'),
    ('payments'),
    ('payment_verifications'),
    ('payment_reversals'),
    ('payment_submissions'),
    ('payment_revisions'),
    ('finance_audit_log'),
    ('down_payments'),
    ('down_payment_guards'),
    ('financial_exceptions'),
    ('student_discounts_applied'),
    ('sa_fee_waivers'),
    ('voucher_returns'),
    ('journal_entries'),
    ('journal_lines'),
    ('cash_reconciliations');

-- -----------------------------------------------------------------------------
-- 1. PREVIEW (changes nothing)
-- -----------------------------------------------------------------------------
SELECT r.table_name AS will_be_truncated,
       COALESCE(t.table_rows, 0) AS approx_rows
FROM _pgpc_reset_tables r
LEFT JOIN information_schema.tables t
       ON t.table_schema = DATABASE()
      AND t.table_name = r.table_name
      AND t.table_type = 'BASE TABLE'
ORDER BY r.table_name;

SELECT COUNT(*) AS student_scope_down_payment_requirements_to_delete
FROM down_payment_requirements
WHERE scope = 'student' OR student_user_id IS NOT NULL;

SELECT CONCAT(
    'KEPT: users, system_users, CMS, academic_terms, programs, courses, ',
    'subjects, sections, curriculum_*, faculty/scheduling, ',
    'fee rules, chart_of_accounts, settings'
) AS kept_tables;

-- -----------------------------------------------------------------------------
-- 2. CONFIRM: set to 1 only after reviewing the preview above.
-- -----------------------------------------------------------------------------
SET @confirm_reset = 0;

-- -----------------------------------------------------------------------------
-- 3. EXECUTE
-- -----------------------------------------------------------------------------
DROP PROCEDURE IF EXISTS pgpc_reset_students_accounting;

DELIMITER $$
CREATE PROCEDURE pgpc_reset_students_accounting()
BEGIN
    DECLARE done INT DEFAULT 0;
    DECLARE tbl VARCHAR(64);
    DECLARE tbl_exists INT DEFAULT 0;

    DECLARE cur CURSOR FOR
        SELECT table_name FROM _pgpc_reset_tables ORDER BY table_name;

    DECLARE CONTINUE HANDLER FOR NOT FOUND SET done = 1;
    DECLARE EXIT HANDLER FOR SQLEXCEPTION
    BEGIN
        SET FOREIGN_KEY_CHECKS = 1;
        RESIGNAL;
    END;

    IF COALESCE(@confirm_reset, 0) <> 1 THEN
        SIGNAL SQLSTATE '45000'
            SET MESSAGE_TEXT = 'Reset cancelled: set @confirm_reset = 1 after reviewing the preview list.';
    END IF;

    SET FOREIGN_KEY_CHECKS = 0;

    OPEN cur;
    read_loop: LOOP
        FETCH cur INTO tbl;
        IF done THEN
            LEAVE read_loop;
        END IF;

        SELECT COUNT(*) INTO tbl_exists
        FROM information_schema.tables
        WHERE table_schema = DATABASE()
          AND table_name = tbl
          AND table_type = 'BASE TABLE';

        IF tbl_exists > 0 THEN
            SET @truncate_sql = CONCAT('TRUNCATE TABLE `', REPLACE(tbl, '`', '``'), '`');
            PREPARE stmt FROM @truncate_sql;
            EXECUTE stmt;
            DEALLOCATE PREPARE stmt;
        END IF;
    END LOOP;
    CLOSE cur;

    -- Keep term/program down-payment requirements; remove only per-student rows.
    SELECT COUNT(*) INTO tbl_exists
    FROM information_schema.tables
    WHERE table_schema = DATABASE()
      AND table_name = 'down_payment_requirements'
      AND table_type = 'BASE TABLE';

    IF tbl_exists > 0 THEN
        DELETE FROM down_payment_requirements
        WHERE scope = 'student' OR student_user_id IS NOT NULL;
    END IF;

    SET FOREIGN_KEY_CHECKS = 1;
END$$
DELIMITER ;

CALL pgpc_reset_students_accounting();
DROP PROCEDURE IF EXISTS pgpc_reset_students_accounting;

-- -----------------------------------------------------------------------------
-- 4. VERIFY: reset tables must be empty; key kept tables must still have rows.
-- -----------------------------------------------------------------------------
DROP PROCEDURE IF EXISTS pgpc_count_reset_tables;

DELIMITER $$
CREATE PROCEDURE pgpc_count_reset_tables()
BEGIN
    DECLARE done INT DEFAULT 0;
    DECLARE tbl VARCHAR(64);
    DECLARE tbl_exists INT DEFAULT 0;

    DECLARE cur CURSOR FOR
        SELECT table_name FROM _pgpc_reset_tables ORDER BY table_name;

    DECLARE CONTINUE HANDLER FOR NOT FOUND SET done = 1;

    DROP TEMPORARY TABLE IF EXISTS _pgpc_reset_counts;
    CREATE TEMPORARY TABLE _pgpc_reset_counts (table_name VARCHAR(64), rows_now BIGINT);

    OPEN cur;
    read_loop: LOOP
        FETCH cur INTO tbl;
        IF done THEN
            LEAVE read_loop;
        END IF;

        SELECT COUNT(*) INTO tbl_exists
        FROM information_schema.tables
        WHERE table_schema = DATABASE()
          AND table_name = tbl
          AND table_type = 'BASE TABLE';

        IF tbl_exists > 0 THEN
            SET @count_sql = CONCAT(
                'INSERT INTO _pgpc_reset_counts SELECT ''',
                REPLACE(tbl, '''', ''''''), ''', COUNT(*) FROM `',
                REPLACE(tbl, '`', '``'), '`'
            );
            PREPARE stmt FROM @count_sql;
            EXECUTE stmt;
            DEALLOCATE PREPARE stmt;
        END IF;
    END LOOP;
    CLOSE cur;

    SELECT table_name, rows_now FROM _pgpc_reset_counts ORDER BY table_name;
    DROP TEMPORARY TABLE IF EXISTS _pgpc_reset_counts;
END$$
DELIMITER ;

CALL pgpc_count_reset_tables();
DROP PROCEDURE IF EXISTS pgpc_count_reset_tables;

SELECT 'users' AS kept_table, COUNT(*) AS rows_now FROM users
UNION ALL SELECT 'system_users', COUNT(*) FROM system_users
UNION ALL SELECT 'academic_terms', COUNT(*) FROM academic_terms
UNION ALL SELECT 'programs', COUNT(*) FROM programs
UNION ALL SELECT 'courses', COUNT(*) FROM courses
UNION ALL SELECT 'subjects', COUNT(*) FROM subjects
UNION ALL SELECT 'sections', COUNT(*) FROM sections
UNION ALL SELECT 'curriculum_versions', COUNT(*) FROM curriculum_versions
UNION ALL SELECT 'fee_descriptions', COUNT(*) FROM fee_descriptions
UNION ALL SELECT 'batch_assessments_log', COUNT(*) FROM batch_assessments_log
UNION ALL SELECT 'chart_of_accounts', COUNT(*) FROM chart_of_accounts
UNION ALL SELECT 'organization_discounts', COUNT(*) FROM organization_discounts
UNION ALL SELECT 'down_payment_rules', COUNT(*) FROM down_payment_rules
UNION ALL SELECT 'tuition_unit_rates', COUNT(*) FROM tuition_unit_rates
UNION ALL SELECT 'enrollment_checklist_requirements', COUNT(*) FROM enrollment_checklist_requirements
UNION ALL SELECT 'grade_releases', COUNT(*) FROM grade_releases
UNION ALL SELECT 'page_content', COUNT(*) FROM page_content;

DROP TEMPORARY TABLE IF EXISTS _pgpc_reset_tables;
