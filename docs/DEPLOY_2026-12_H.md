# Deployment: round 2026-12-H

**When:** a weekday evening or a Sunday, outside enrollment days and cashier hours. Not in the week before a grade deadline.
**How long:** plan 30 minutes. The application itself is down for about 2 to 5 minutes. The six migrations took under one second on the sample, because they only create tables.

**Stop and call the developer if:**
- the rehearsal does not end with `RESULT: PASSED`, or shows a lost or changed row;
- `scripts/grade_term_report.py` shows numbers that the registrar cannot explain.

The examples use `/var/www/pgpc` and the service name `pgpc`. Change them if yours are different.

## 1. Days before: check on a copy (production is only read)

1. Put the release zip and the script on the server. This command changes nothing:
   ```
   bash deploy_vps.sh --check PGPC_round_2026-12-H.zip
   ```
2. Unpack the release in a **separate** folder and copy the server's `.env` into it. Then rehearse. It copies the database to `<db>_rehearsal`:
   ```
   python scripts/rehearse_migrations.py --source <db> --rollback --keep
   ```
   The last line must be `RESULT: PASSED`.
3. Look at the copy. All of these only read:
   ```
   DB_NAME=<db>_rehearsal python scripts/grade_term_report.py       # scores whose term is certain / not certain
   DB_NAME=<db>_rehearsal python scripts/subject_title_check.py     # same title, different code: for the registrar
   DB_NAME=<db>            python scripts/reconcile_finance.py > money_before.txt
   DB_NAME=<db>_rehearsal python scripts/reconcile_finance.py > money_after.txt
   ```
   `money_before.txt` and `money_after.txt` must have the same numbers.
4. Compare the seven important tables. The numbers must be the same for both databases:
   ```
   CHECKSUM TABLE applicants, payments, student_payments, grades, student_grades, registration_forms, users EXTENDED;
   ```
5. Check every dean and every teacher account: which deans have no department? A dean without one sees nothing after the update.
   ```
   SELECT username, full_name, department FROM users WHERE role = 'dean';
   ```
6. Delete the copy when you are done: `DROP DATABASE <db>_rehearsal;`

## 2. In the window

The script does steps 1 to 6 and puts the old code back by itself if something fails:
```
bash deploy_vps.sh PGPC_round_2026-12-H.zip
```

By hand:
1. Back up the database, and copy the file to another machine. Its last line must be `-- Dump completed`.
   ```
   mysqldump --single-transaction --routines --events <db> > pgpc_before_H.sql
   tar czf pgpc_code_before_H.tgz --exclude=venv /var/www/pgpc
   ```
2. Stop the application: `sudo systemctl stop pgpc`
3. Copy the new code over the old. Keep `.env`, the uploads and `venv`.
4. There is no new Python package. `pip install -r requirements.txt` changes nothing.
5. Migrate:
   ```
   python scripts/migrate.py status                  # 0033 to 0038 are pending
   python scripts/migrate.py apply --backup-done
   python scripts/migrate.py status                  # every line says [applied]
   ```
6. Start: `sudo systemctl start pgpc`. The log must not say `pending migration`.

**Never run `full.sql` on this server.** It is for new installations only.

## 3. Smoke check (10 minutes)

| Who | Open | Must see |
|---|---|---|
| Admin | Enrollment sign-in, then the faculty sign-in with the same account | Both open |
| Admin | Faculty → User Management | Only deans, chairs and teachers |
| Admin | Academic Term | The same term for both sides. If not, press *Use the enrollment term there too* |
| Registrar | Manage Sections → Equalize | A preview. **Do not apply** |
| Registrar | A dropped student | The *Undo* button |
| Cashier | Receipt settings → Calibration print | One page in the preview |
| Dean | Faculty dashboard | Only the own programs |
| Teacher | Grade Management | The classes and scores of this term |
| Student | Status page and statement | As before |

`python scripts/smoke_pages.py` opens every page with throwaway accounts and removes them. It writes for a moment, so use it inside the window or on the copy.

## 4. First day: switches, in this order

All switches are in **Admin → Feature Flags** unless the table says otherwise.

| Order | Who | What |
|---|---|---|
| 1 | Admin | Change the admin password |
| 2 | Admin | Set the department of each dean. Create the program chairs, each with one program |
| 3 | Admin | Academic Term: both sides show the same term. Fill in the start and end dates |
| 4 | Admin | Grade Submission → *Older scores without a term*: choose the term of each group with the registrar. Without this, teachers do not see those scores |
| 5 | Admin and registrar | Answer the question about the grade scale before any grade is submitted |
| 6 | Cashier | Receipt: paper size, calibration, one real receipt |
| 7 | Admin | **Student editing:** first set the three switches as wanted. With the flag still off they are in Form Settings, on the tabs. Then turn on **H CR-1**. *Upload Files* uses the old "enrolled students may upload" setting: if that was OFF, uploads are now off for **every** student |
| 8 | Admin | **Grade submission:** turn on **H CR-6**, then on Grade Submission set the deadline **first** and open the switch **second** |
| 9 | Admin, later | **Automatic term:** install the timer (below), then turn it on in Academic Term. It refuses if dates are missing or overlap |

Timer, only for step 9:
```
sudo cp deploy/pgpc-advance-term.service deploy/pgpc-advance-term.timer /etc/systemd/system/
sudo systemctl daemon-reload && sudo systemctl enable --now pgpc-advance-term.timer
systemctl list-timers pgpc-advance-term.timer
```
Check the folder, the `venv` path and the user in the `.service` file first.

## 5. If something is wrong

**One feature:** turn its flag off in Feature Flags. The old behaviour is back at the next page. Two exceptions:
- The access rules of CR-5 stay on.
- A class that was submitted stays locked; the administrator can return it.

**Everything, before people worked with it:**
1. `bash deploy_vps.sh --rollback`, or put `pgpc_code_before_H.tgz` back and restart.
2. The new tables may stay. The old code does not use them.
3. To remove them too, newest first:
   ```
   python scripts/migrate.py rollback 0038_section_assignment_snapshots --backup-done
   python scripts/migrate.py rollback 0037_grade_submission --backup-done
   python scripts/migrate.py rollback 0036_grading_formulas --backup-done
   python scripts/migrate.py rollback 0035_grade_terms --backup-done
   python scripts/migrate.py rollback 0034_academic_term_dates --backup-done
   python scripts/migrate.py rollback 0033_status_snapshots --backup-done
   ```
   Each one refuses when its tables hold data. Do not use `--force`.

**After people worked with it:** going back to the old code is safe for students and money, but the old code does not know terms: it shows scores of all terms together and can save over them. Call the developer before teachers encode again. Restore the database backup only if you accept losing everything entered since.
