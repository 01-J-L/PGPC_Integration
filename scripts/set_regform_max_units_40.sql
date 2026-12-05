START TRANSACTION;

UPDATE academic_terms
SET max_units = 40
WHERE max_units IS NULL OR max_units <> 40;

UPDATE registration_forms
SET max_units = 40
WHERE max_units <> 40;

COMMIT;

SELECT id, year_name, semester, is_active, max_units
FROM academic_terms
ORDER BY year_name, semester;

SELECT status, COUNT(*) AS forms, MIN(max_units) AS min_limit, MAX(max_units) AS max_limit
FROM registration_forms
GROUP BY status;

SELECT id, student_user_id, academic_term_id, status, total_units, max_units
FROM registration_forms
WHERE total_units > 40
ORDER BY id;
