-- =============================================================================
-- P202400127 - Buendia, Lorraine Joy
-- 1) Change the applicant's address to San Miguel, Padre Garcia, Batangas.
-- 2) Re-price the current Reg Form's Tuition Fee at the Garciano (resident) rate.
--
-- The Tuition Fee is re-priced at the Garciano (resident) rate. Other
-- assessment lines are shown in the preview but are not rewritten.
--
-- REHEARSE FIRST: change the final COMMIT; to ROLLBACK; and run once.
--
-- On the VPS:
--   cd /var/www/pgpc/PGPC_Integration
--   set -a; source .env; set +a
--   MYSQL_PWD="$DB_PASSWORD" mysql -u "$DB_USER" "$DB_NAME" \
--     < scripts/set_resident_P202400127.sql
-- =============================================================================

SET NAMES utf8mb4;

SET @student_no      = 'P202400127';
SET @student_email   = 'lorrainebuendia21@gmail.com';
SET @street_barangay = 'San Miguel';
SET @municipality    = 'Padre Garcia';
SET @province        = 'Batangas';

-- Optional: put a registration_forms.id here to force a particular form.
SET @form_id_override = NULL;

-- ------------------------------- WHO -----------------------------------------
SET @student_user_id = (
    SELECT id FROM student_users
    WHERE old_student_id = @student_no OR email = @student_email
    ORDER BY (old_student_id = @student_no) DESC, id DESC
    LIMIT 1
);

-- Prefer the form of the ACTIVE term (works even if it is still a draft),
-- then the latest finalized form, then the latest form.
SET @form_id = COALESCE(
    @form_id_override,
    (SELECT f.id FROM registration_forms f
      JOIN academic_terms t ON t.id = f.academic_term_id
      WHERE f.student_user_id = @student_user_id AND t.is_active = 1
      ORDER BY f.id DESC LIMIT 1),
    (SELECT f.id FROM registration_forms f
      WHERE f.student_user_id = @student_user_id AND f.status = 'finalized'
      ORDER BY COALESCE(f.finalized_at, f.created_at) DESC, f.id DESC LIMIT 1),
    (SELECT f.id FROM registration_forms f
      WHERE f.student_user_id = @student_user_id
      ORDER BY f.id DESC LIMIT 1)
);

SET @applicant_id = COALESCE(
    (SELECT applicant_id FROM registration_forms WHERE id = @form_id),
    (SELECT applicant_id FROM applicants WHERE student_user_id = @student_user_id
      ORDER BY applicant_id DESC LIMIT 1)
);

SET @ea_id = (SELECT id FROM enrollment_assessments WHERE registration_form_id = @form_id LIMIT 1);

SET @year_name     = (SELECT t.year_name FROM registration_forms f JOIN academic_terms t ON t.id = f.academic_term_id WHERE f.id = @form_id);
SET @term_sem      = (SELECT t.semester  FROM registration_forms f JOIN academic_terms t ON t.id = f.academic_term_id WHERE f.id = @form_id);
SET @program_id    = (SELECT program_id FROM registration_forms WHERE id = @form_id);
SET @program_title = (SELECT title FROM programs WHERE program_id = @program_id);
SET @year_level    = (SELECT year_level FROM registration_forms WHERE id = @form_id);
SET @units         = (SELECT total_units FROM registration_forms WHERE id = @form_id);

SET @year_label = CASE @year_level
    WHEN 1 THEN '1st Year'
    WHEN 2 THEN '2nd Year'
    WHEN 3 THEN '3rd Year'
    WHEN 4 THEN '4th Year'
    WHEN 5 THEN '5th Year'
    ELSE NULL END;

-- --------------------------- RESIDENT TUITION RATE ---------------------------
-- Same specificity rule as finance.service.pick_tuition_rate:
-- program + year + semester beats program + year, etc., then highest id.
SET @rate_id = (
    SELECT r.id FROM tuition_unit_rates r
    WHERE r.is_active = 1
      AND r.residency = 'resident'
      AND (NULLIF(r.academic_year, '') IS NULL OR r.academic_year = @year_name)
      AND (NULLIF(r.semester, '')      IS NULL OR r.semester      = @term_sem)
      AND (NULLIF(r.program_id, '')    IS NULL OR r.program_id    = @program_id)
    ORDER BY (4 * (NULLIF(r.program_id, '') IS NOT NULL)
            + 2 * (NULLIF(r.academic_year, '') IS NOT NULL)
            +     (NULLIF(r.semester, '') IS NOT NULL)) DESC,
             r.id DESC
    LIMIT 1
);
SET @rate      = (SELECT rate_per_unit FROM tuition_unit_rates WHERE id = @rate_id);
SET @new_total = ROUND(@units * @rate, 2);

SET @units_text = CASE
    WHEN @units IS NULL THEN NULL
    WHEN @units = ROUND(@units) THEN CAST(CAST(@units AS UNSIGNED) AS CHAR)
    ELSE CAST(@units AS CHAR)
END;
SET @new_desc = CONCAT('Tuition Fee (', @units_text, ' units × ₱', FORMAT(@rate, 2), ')');

-- The unit-based tuition line if it exists; otherwise an older flat tuition line.
SET @tuition_item_id = COALESCE(
    (SELECT i.id FROM enrollment_assessment_items i
      WHERE i.enrollment_assessment_id = @ea_id AND i.rate_per_unit IS NOT NULL
      ORDER BY i.id LIMIT 1),
    (SELECT i.id FROM enrollment_assessment_items i
      WHERE i.enrollment_assessment_id = @ea_id
        AND LOWER(i.description) LIKE '%tuition%'
      ORDER BY i.id LIMIT 1)
);

SET @old_street       = (SELECT permanent_address_street_barangay FROM applicants WHERE applicant_id = @applicant_id);
SET @old_municipality = (SELECT permanent_address_city_municipality FROM applicants WHERE applicant_id = @applicant_id);
SET @old_province     = (SELECT permanent_address_province FROM applicants WHERE applicant_id = @applicant_id);
SET @old_residency    = (SELECT residency FROM enrollment_assessments WHERE id = @ea_id);
SET @old_tuition      = (SELECT amount FROM enrollment_assessment_items WHERE id = @tuition_item_id);

-- ------------------------------- PREVIEW -------------------------------------
SELECT
    @student_user_id AS student_user_id,
    @applicant_id    AS applicant_id,
    @form_id         AS form_id,
    @ea_id           AS enrollment_assessment_id,
    @year_name       AS academic_year,
    @term_sem        AS semester,
    @program_id      AS program_id,
    @units           AS units,
    @rate_id         AS resident_rate_id,
    @rate            AS resident_rate_per_unit,
    @new_total       AS new_tuition_total,
    @tuition_item_id AS tuition_item_id,
    CASE
        WHEN @student_user_id IS NULL THEN 'STOP: student not found'
        WHEN @form_id         IS NULL THEN 'STOP: no registration form'
        WHEN @rate            IS NULL THEN 'STOP: no active resident rate for this term/program'
        WHEN @ea_id           IS NULL THEN 'OK: no assessment yet (address only; fees will use resident rate on generation)'
        WHEN @tuition_item_id IS NULL THEN 'WARN: no Tuition Fee line on the assessment'
        ELSE 'OK: ready to update'
    END AS status;

SELECT su.id, su.email, su.old_student_id,
       a.applicant_id, a.last_name, a.first_name,
       a.permanent_address_street_barangay,
       a.permanent_address_city_municipality,
       a.permanent_address_province,
       a.permanent_address_postal_code
FROM student_users su
JOIN applicants a ON a.student_user_id = su.id
WHERE su.id = @student_user_id;

SELECT f.id AS form_id, f.status, f.year_level, f.total_units,
       t.year_name, t.semester, p.title AS program, s.section_name
FROM registration_forms f
JOIN academic_terms t ON t.id = f.academic_term_id
LEFT JOIN programs p ON p.program_id = f.program_id
LEFT JOIN sections s ON s.id = f.section_id
WHERE f.id = @form_id;

SELECT ea.id AS enrollment_assessment_id, ea.residency, ea.total_units, ea.total_assessment
FROM enrollment_assessments ea
WHERE ea.id = @ea_id;

SELECT i.id AS item_id, i.description, i.amount, i.batch_id,
       i.units, i.rate_per_unit, i.residency, i.tuition_rate_id,
       a.total_amount, a.amount_paid, a.balance, a.status
FROM enrollment_assessment_items i
JOIN assessments a ON a.id = i.assessment_id
WHERE i.enrollment_assessment_id = @ea_id
ORDER BY i.id;

SELECT r.id, r.academic_year, r.semester, r.program_id, r.residency, r.rate_per_unit
FROM tuition_unit_rates r
WHERE r.is_active = 1
  AND r.residency IN ('resident', 'non_resident')
  AND (NULLIF(r.academic_year, '') IS NULL OR r.academic_year = @year_name)
  AND (NULLIF(r.semester, '')      IS NULL OR r.semester      = @term_sem)
  AND (NULLIF(r.program_id, '')    IS NULL OR r.program_id    = @program_id)
ORDER BY r.residency,
         (4 * (NULLIF(r.program_id, '') IS NOT NULL)
        + 2 * (NULLIF(r.academic_year, '') IS NOT NULL)
        +     (NULLIF(r.semester, '') IS NOT NULL)) DESC,
         r.id DESC;

SELECT p.id, p.receipt_number, p.amount_paid, p.assessment_id, p.payment_date, p.payment_method
FROM payments p
WHERE p.student_id = @applicant_id
ORDER BY p.id;

SELECT fe.id, fe.exception_type, fe.amount, fe.status, fe.academic_term_id,
       fe.assessment_id, fe.reason
FROM financial_exceptions fe
WHERE fe.applicant_id = @applicant_id
ORDER BY fe.id;

-- Current lines v the resident fee rules with the same description.
SELECT i.id AS item_id, i.description AS current_fee, i.amount AS current_amount,
       cur.scope AS current_scope,
       res.id AS resident_rule_id, res.amount AS resident_rule_amount
FROM enrollment_assessment_items i
LEFT JOIN batch_assessments_log cur ON cur.id = i.batch_id
LEFT JOIN batch_assessments_log res ON res.id = (
    SELECT r.id FROM batch_assessments_log r
    WHERE COALESCE(r.is_active, 1) = 1
      AND LOWER(TRIM(r.description)) = LOWER(TRIM(i.description))
      AND COALESCE(NULLIF(r.scope, ''), 'All') IN ('All', 'garciano')
      AND (COALESCE(NULLIF(r.target_year, ''), 'All') = 'All' OR r.target_year = @year_name)
      AND (COALESCE(NULLIF(r.semester, ''), 'All')    = 'All' OR r.semester    = @term_sem)
      AND (COALESCE(NULLIF(r.course, ''), 'All')      = 'All' OR r.course      = @program_title)
      AND (COALESCE(NULLIF(r.year_level, ''), 'All')  = 'All' OR r.year_level  = @year_label)
    ORDER BY (4 * (COALESCE(NULLIF(r.course, ''), 'All') <> 'All')
            + 2 * (COALESCE(NULLIF(r.target_year, ''), 'All') <> 'All')
            +     (COALESCE(NULLIF(r.semester, ''), 'All') <> 'All')) DESC,
             r.id DESC
    LIMIT 1
)
WHERE i.enrollment_assessment_id = @ea_id
ORDER BY i.id;

-- ------------------------------- UPDATE --------------------------------------
START TRANSACTION;

UPDATE applicants
SET permanent_address_street_barangay = @street_barangay,
    permanent_address_city_municipality = @municipality,
    permanent_address_province = @province
WHERE student_user_id = @student_user_id;

UPDATE registration_forms
SET updated_at = NOW()
WHERE id = @form_id;

-- Change the residency flag only when a resident tuition rate is available,
-- so the assessment never says "resident" while keeping the non-resident price.
UPDATE enrollment_assessments
SET residency = 'resident',
    regenerated_at = NOW()
WHERE id = @ea_id
  AND @rate IS NOT NULL
  AND @new_total > 0;

-- Re-price the Tuition Fee line (and its ledger row).
UPDATE assessments a
JOIN enrollment_assessment_items i ON i.assessment_id = a.id
SET a.description = @new_desc,
    a.total_amount = @new_total,
    a.balance = GREATEST(0, @new_total - COALESCE(a.amount_paid, 0)),
    a.status = CASE
        WHEN COALESCE(a.amount_paid, 0) >= @new_total THEN 'paid'
        WHEN COALESCE(a.amount_paid, 0) > 0 THEN 'partial'
        ELSE 'unpaid'
    END,
    i.description = @new_desc,
    i.amount = @new_total,
    i.units = @units,
    i.rate_per_unit = @rate,
    i.residency = 'resident',
    i.tuition_rate_id = @rate_id
WHERE i.id = @tuition_item_id
  AND @rate IS NOT NULL
  AND @new_total > 0;

UPDATE enrollment_assessments ea
SET ea.total_assessment = (
    SELECT COALESCE(SUM(i.amount), 0)
    FROM enrollment_assessment_items i
    WHERE i.enrollment_assessment_id = ea.id
)
WHERE ea.id = @ea_id;

SET @new_residency = (SELECT residency FROM enrollment_assessments WHERE id = @ea_id);
SET @new_tuition   = (SELECT amount FROM enrollment_assessment_items WHERE id = @tuition_item_id);

INSERT INTO finance_audit_log
    (action, applicant_id, enrollment_assessment_id, details, performed_by, performed_role, performed_at)
SELECT
    'manual_residency_update',
    @applicant_id,
    @ea_id,
    JSON_OBJECT(
        'student_no', @student_no,
        'street_before', @old_street,
        'street_after', @street_barangay,
        'municipality_before', @old_municipality,
        'municipality_after', @municipality,
        'province_before', @old_province,
        'province_after', @province,
        'residency_before', @old_residency,
        'residency_after', @new_residency,
        'tuition_before', @old_tuition,
        'tuition_after', @new_tuition,
        'rate_per_unit', @rate,
        'tuition_rate_id', @rate_id,
        'units', @units,
        'reason', 'Student is a Padre Garcia resident'
    ),
    'VPS SQL', 'admin', NOW()
FROM DUAL
WHERE @student_user_id IS NOT NULL;

COMMIT;

-- ------------------------------- VERIFY --------------------------------------
SELECT su.old_student_id, su.email,
       a.permanent_address_street_barangay,
       a.permanent_address_city_municipality,
       a.permanent_address_province
FROM student_users su
JOIN applicants a ON a.student_user_id = su.id
WHERE su.id = @student_user_id;

SELECT ea.id, ea.residency, ea.total_assessment
FROM enrollment_assessments ea
WHERE ea.id = @ea_id;

SELECT i.description, i.amount, i.units, i.rate_per_unit, i.residency,
       a.total_amount, a.amount_paid, a.balance, a.status
FROM enrollment_assessment_items i
JOIN assessments a ON a.id = i.assessment_id
WHERE i.enrollment_assessment_id = @ea_id
ORDER BY i.id;
