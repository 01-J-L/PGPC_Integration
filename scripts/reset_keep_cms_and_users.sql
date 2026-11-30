-- =============================================================================
-- PGPC database reset: keep the website CMS + System User Management accounts
--
-- DESTRUCTIVE. Take a database backup first:
--   mysqldump -u "$DB_USER" -p --single-transaction --routines --events "$DB_NAME" \
--     > ~/pgpc_before_reset_$(date +%F_%H%M).sql
--
-- This script first LISTS every table it will truncate, then truncates all base
-- tables except the KEEP list below. Foreign-key checks are disabled only while
-- truncating, and restored afterwards.
--
-- To run:
--   1. Run once with @confirm_reset = 0 and review the preview list.
--   2. Change @confirm_reset to 1, run again.
--
-- The database user still needs TRUNCATE/DROP privileges on the database.
-- =============================================================================

-- CMS content, CMS/site settings, System User Management accounts, and the
-- migration ledger. Add/remove names here if your definition differs.
SET @keep_tables = CONCAT(
    'users,',                    -- System User Management accounts
    'system_users,',             -- legacy accounts (kept for safety)
    'schema_migrations,',        -- must stay, or migrations look pending again
    'page_content,',             -- CMS: page text/images
    'hero_slides,',              -- CMS: homepage slider
    'news_articles,',            -- CMS: news
    'faculty,',                  -- CMS: faculty/staff directory
    'faqs,',                     -- CMS: FAQs
    'announcements,',            -- CMS: announcements
    'admission_steps,',          -- CMS: How to Apply steps
    'programs,',                 -- CMS: programs
    'program_objectives,',       -- CMS: program objectives
    'program_careers,',          -- CMS: program careers
    'program_courses,',          -- CMS: program courses
    'status_requirements,',      -- CMS: admission status requirements
    'status_uploads,',           -- CMS: admission status files
    'social_media_links,',       -- CMS: social links
    'student_downloads,',        -- CMS: student resources
    'receipt_layout_settings,',  -- Receipt Designer layout
    'system_settings,',          -- site/system configuration
    'grading_settings'           -- grading configuration
);

-- -----------------------------------------------------------------------------
-- 1. PREVIEW: these are the tables that will be emptied.
-- -----------------------------------------------------------------------------
SELECT t.table_name AS will_be_truncated,
       t.table_rows AS approx_rows
FROM information_schema.tables t
WHERE t.table_schema = DATABASE()
  AND t.table_type = 'BASE TABLE'
  AND FIND_IN_SET(t.table_name, @keep_tables) = 0
  AND t.table_name NOT LIKE 'system_users_backup_%'
ORDER BY t.table_name;

SELECT CONCAT('Tables kept: ', REPLACE(@keep_tables, ',', ', ')) AS kept_tables;

-- -----------------------------------------------------------------------------
-- 2. CONFIRM: change this to 1 only after reviewing the preview above.
-- -----------------------------------------------------------------------------
SET @confirm_reset = 0;

-- -----------------------------------------------------------------------------
-- 3. EXECUTE
-- -----------------------------------------------------------------------------
DROP PROCEDURE IF EXISTS pgpc_reset_keep_cms_and_users;

DELIMITER $$
CREATE PROCEDURE pgpc_reset_keep_cms_and_users()
BEGIN
    DECLARE done INT DEFAULT 0;
    DECLARE tbl VARCHAR(64);

    DECLARE cur CURSOR FOR
        SELECT t.table_name
        FROM information_schema.tables t
        WHERE t.table_schema = DATABASE()
          AND t.table_type = 'BASE TABLE'
          AND FIND_IN_SET(t.table_name, @keep_tables) = 0
          AND t.table_name NOT LIKE 'system_users_backup_%';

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

        SET @truncate_sql = CONCAT('TRUNCATE TABLE `', REPLACE(tbl, '`', '``'), '`');
        PREPARE stmt FROM @truncate_sql;
        EXECUTE stmt;
        DEALLOCATE PREPARE stmt;
    END LOOP;
    CLOSE cur;

    SET FOREIGN_KEY_CHECKS = 1;
END$$
DELIMITER ;

CALL pgpc_reset_keep_cms_and_users();
DROP PROCEDURE IF EXISTS pgpc_reset_keep_cms_and_users;

-- -----------------------------------------------------------------------------
-- 4. VERIFY (exact row counts of the kept tables)
--    information_schema.table_rows is only an estimate, so count each table.
-- -----------------------------------------------------------------------------
DROP PROCEDURE IF EXISTS pgpc_count_kept_tables;

DELIMITER $$
CREATE PROCEDURE pgpc_count_kept_tables()
BEGIN
    DECLARE done INT DEFAULT 0;
    DECLARE tbl VARCHAR(64);

    DECLARE cur CURSOR FOR
        SELECT t.table_name
        FROM information_schema.tables t
        WHERE t.table_schema = DATABASE()
          AND t.table_type = 'BASE TABLE'
          AND (FIND_IN_SET(t.table_name, @keep_tables) > 0
               OR t.table_name LIKE 'system_users_backup_%')
        ORDER BY t.table_name;

    DECLARE CONTINUE HANDLER FOR NOT FOUND SET done = 1;

    DROP TEMPORARY TABLE IF EXISTS _pgpc_kept_counts;
    CREATE TEMPORARY TABLE _pgpc_kept_counts (table_name VARCHAR(64), rows_now BIGINT);

    OPEN cur;
    read_loop: LOOP
        FETCH cur INTO tbl;
        IF done THEN
            LEAVE read_loop;
        END IF;

        SET @count_sql = CONCAT('INSERT INTO _pgpc_kept_counts SELECT ''',
                                REPLACE(tbl, '''', ''''''), ''', COUNT(*) FROM `',
                                REPLACE(tbl, '`', '``'), '`');
        PREPARE stmt FROM @count_sql;
        EXECUTE stmt;
        DEALLOCATE PREPARE stmt;
    END LOOP;
    CLOSE cur;

    SELECT table_name, rows_now FROM _pgpc_kept_counts ORDER BY table_name;
    DROP TEMPORARY TABLE IF EXISTS _pgpc_kept_counts;
END$$
DELIMITER ;

CALL pgpc_count_kept_tables();
DROP PROCEDURE IF EXISTS pgpc_count_kept_tables;
