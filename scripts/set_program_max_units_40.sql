START TRANSACTION;

UPDATE programs
SET max_units = 40
WHERE max_units IS NULL OR max_units <> 40;

COMMIT;

SELECT program_id, title, max_units
FROM programs
ORDER BY title;
