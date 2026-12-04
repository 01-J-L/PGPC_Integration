-- =============================================================================
-- perf phase 6: OPTIONAL extra indexes. NOT run by any script. Nothing here changes data.
--
-- These were chosen by reading the queries; they were NOT measured with EXPLAIN on your
-- data (no database copy was available). Before running them, check on the CLONE that
-- MySQL would use them (commands at the bottom), then:
--   1. run them OFF-PEAK (evening/weekend): adding an index re-reads the table;
--   2. take a backup first:  mysqldump --single-transaction -u USER -p DBNAME > before_indexes.sql
--   3. run ONE statement at a time:  mysql -u USER -p DBNAME < optional_indexes.sql
-- Already present (do not add again): PRIMARY keys, the indexes MySQL creates for every
-- FOREIGN KEY (e.g. assessments.student_id, applicants.student_user_id, applicants.section_id),
-- ix_applicants_status, ix_applicants_name, ix_payments_payment_date, uq_payments_receipt_number.
-- =============================================================================

-- 1) Admin lists filtered by school year (?sy=2026-2027), newest first.
--    Speeds up: _get_all_applications_and_stats(school_year=...) WHERE a.academic_year = %s
--               ORDER BY a.submitted_at DESC  (used by the 16 admin list pages).
--    Size: small (two short columns per applicant, roughly 50-100 bytes per row).
CREATE INDEX ix_applicants_year_submitted ON applicants (academic_year, submitted_at);
-- Rollback: DROP INDEX ix_applicants_year_submitted ON applicants;

-- 2) The automatic "Did Not Attend" update that runs when admin lists open.
--    Speeds up: _check_and_update_missed_exams()  WHERE application_status IN Scheduled/Approved
--               AND permit_exam_date < CURDATE() AND exam_status empty
--    (ix_applicants_status already narrows by status; this also narrows by exam date).
--    Size: small (status + date per applicant).
CREATE INDEX ix_applicants_status_examdate ON applicants (application_status, permit_exam_date);
-- Rollback: DROP INDEX ix_applicants_status_examdate ON applicants;

-- 3) Balance / paid totals shown on every admin list row (two sub-queries per applicant).
--    Speeds up: (SELECT SUM(balance) FROM assessments WHERE student_id = a.applicant_id) and
--               (SELECT SUM(amount_paid) ...): answered from the index alone, without reading
--               the assessment rows. The existing foreign-key index on student_id already helps;
--               this one is a smaller extra gain - add it only if EXPLAIN shows "Using where"
--               without "Using index" for these sub-queries.
--    Size: small (id + two decimals per assessment).
CREATE INDEX ix_assessments_student_totals ON assessments (student_id, balance, amount_paid);
-- Rollback: DROP INDEX ix_assessments_student_totals ON assessments;

-- NOT indexable: the join  TRIM(a.program_choice) = TRIM(p.title)  wraps both columns in a
-- function, so no index can be used. The programs table has only a few rows, so this costs
-- little; fixing it would mean changing the query (not done: behaviour must stay identical).

-- -----------------------------------------------------------------------------
-- 2026-12 finance/check-in list batching. The pages now filter a whole term in ONE query
-- (WHERE academic_term_id = ...). The term column is already indexed on these tables (the
-- foreign keys); these two composites also cover the status/active filter and the
-- student_user_id the page reads, so the lookup is answered from the index alone.
-- Add only if EXPLAIN shows the single-column term index still reading many rows.
-- -----------------------------------------------------------------------------

-- 4) Pending Down Payments / Control Numbers: the ACTIVE check-ins of a term.
CREATE INDEX ix_enrollment_checkins_term_active ON enrollment_checkins (academic_term_id, active, student_user_id);
-- Rollback: DROP INDEX ix_enrollment_checkins_term_active ON enrollment_checkins;

-- 5) Pending Down Payments / finance index: the HELD down payments of a term.
CREATE INDEX ix_down_payments_term_status ON down_payments (academic_term_id, status, student_user_id);
-- Rollback: DROP INDEX ix_down_payments_term_status ON down_payments;

-- -----------------------------------------------------------------------------
-- How to check on the CLONE before and after (look at the "key" and "rows" columns):
--   EXPLAIN SELECT a.applicant_id FROM applicants a WHERE a.academic_year = '2026-2027'
--           ORDER BY a.submitted_at DESC;
--   EXPLAIN SELECT applicant_id FROM applicants
--           WHERE (application_status = 'Scheduled' OR (application_status = 'Approved'
--                  AND permit_exam_date IS NOT NULL))
--             AND permit_exam_date < CURDATE() AND (exam_status IS NULL OR exam_status = '');
--   EXPLAIN SELECT SUM(balance) FROM assessments WHERE student_id = 1;
-- Index sizes after adding:
--   SELECT index_name, ROUND(stat_value * @@innodb_page_size / 1024 / 1024, 2) AS size_mb
--   FROM mysql.innodb_index_stats WHERE database_name = DATABASE()
--     AND table_name IN ('applicants', 'assessments') AND stat_name = 'size';
-- -----------------------------------------------------------------------------
