# Report: round 2026-12-J (grading sheet)

Comes on top of round I and contains it. Nothing was run against production.

## 1. What changed

| Request | Now |
|---|---|
| 40-based sheet is the default | Quiz, activity, exam: score / perfect x 60 + 40. Recitation as typed. Weights 20/20/10/50 in all periods, standing 50/50, final 60/40, the scale of the sheet, rounding as in Excel. |
| Administrators can change it | Grading Formula page: new fields "Base" and rounding. A button fills in the school's default again. |
| Total, average, PG and point were empty in the export | The file had formulas without results, so Protected View and phones showed nothing. Results are now stored in the file; the formulas stay. |
| 3 quizzes on screen = 3 in the export | The export and the print show the quiz and activity columns the teacher shows. A column with scores is never left out. Unsaved scores are saved first, after a question. |
| Print class record printed the whole page | Own page: school header, class, term, perfect scores, repeated headings, IRREGULAR, signatures. Landscape. |

## 2. What happens to existing grades (migration 0041)

- The default is a new version, used from the **current term** onward.
- **Draft** classes of the current term are calculated again. Old and new results are kept in `formula_default_changes`.
- Scores, submitted classes, earlier terms and teachers with an own formula are not changed.
- **Results can go down too.** The old scale passed from 60; this one passes from 75 after the base of 40. In the test class 3 of 39 drafts went from 3.00 to 5.00 (all parts 60, 61 and 62). Tell the teachers before you run it.
- A student without any score shows 32 / 5.00, as in the sheet (empty = 40 in quiz, activity and exam).

## 3. Differences from the workbook

- **Error in the workbook:** from the second student down, the midterm GRADE POINT (column AJ) reads the prelim grade (column R), not the midterm grade (AI). The system uses the midterm grade.
- Finals has six activity columns in the workbook (Book Review + 5); the system has five.

## 4. Tests

| Suite | Passed | Failed | Skipped |
|---|---|---|---|
| `tests_unit` | 439 | 4 + 1 not loadable (the same as before round I) | 0 |
| `tests` (integration, browser) | 1066 | 0 | 7 |
| authorization sweep, every route | 6 | 0 | 0 |

- The workbook itself, filled with random scores and calculated by LibreOffice, gave the same as the server on all 59 rows, except the column AJ error above.
- Rehearsal on a copy of the backup (8,000 applicants): passed, rollback included. 0041 took 0.01 s; that backup has no grades.
- 0041 on a database with 40 graded students: only `grades` results and the new version changed; after the rollback every table had the same checksum as before.
- New code before 0041 is applied: the measured pages work, with the old formula.
- Speed, median of 40, round I -> now: grade sheet 54 -> 41 ms, export 59 -> 53 ms, same number of queries. No other measured page is slower by more than 3 ms.

**Not tested:** Microsoft Excel itself (LibreOffice was used), a real printer, your server.

## 5. Deployment

As in `REPORT_2026-12_I.md`, section 7, with this release. If round I is already live, only `0041_default_formula_40_based` is pending.

1. Back up the database.
2. Copy the code, then `python scripts/migrate.py apply --backup-done`, then restart.
3. Check: a teacher opens a class ("score / perfect x 60 + 40" above the sheet), exports it and prints the class record.

**Rolling back.** Roll back 0041 **before** putting the old code back, because the old code ignores the base:
`python scripts/migrate.py rollback 0041_default_formula_40_based --backup-done`.
It refuses when a class was submitted with the new formula, a newer version exists, or a draft was changed since. In that case do not go back to the old code; set the formula you want on the Grading Formula page.
