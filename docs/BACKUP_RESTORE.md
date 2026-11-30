# Backup and restore (2026-11)

Menu: **System &rarr; Backup & Restore** (administrator only).

## Two kinds of backup

| Option | File | Contains |
|---|---|---|
| 1. SQL database only | `backup_pgpc_YYYY-MM-DD_HH-MM.sql` | Every table with its indexes, foreign keys and rows. Student documents and photos are stored **in the database** (BLOB columns), so they are included. |
| 2. Complete | `backup_pgpc_complete_YYYY-MM-DD_HH-MM.zip` | `database.sql` (as option 1) + `files/` with every application-managed upload under `website/static/images/uploads` and `website/static/uploads` (receipt template and logo, program/slider/news images, downloads) at their original paths + `manifest.json` with a SHA-256 checksum of every entry. |

The SQL is produced by `mysqldump` (or `mariadb-dump`) when it is installed — set `MYSQLDUMP_PATH` if it is not on the PATH — and otherwise by a built-in Python dump. No shell is used; the database password is passed in the environment only.

Take a complete backup weekly and before every deployment, and keep copies off the server.

## Restoring

1. Choose the `.sql` or `.zip` file.
2. Enter **your administrator password**, type **RESTORE** and tick the confirmation box.
3. The system then:
   1. **checks the file**: only backup statements are accepted (table structure, data, views, triggers, `SET`); anything else (`DROP DATABASE`, `GRANT`, `CREATE USER`, `LOAD DATA`, `INTO OUTFILE`, `SET GLOBAL`, client commands such as `\!` or `source`, `INSERT ... SELECT`) is refused. The tables `applicants`, `payments`, `assessments` and `student_users` must be present. For a ZIP: no absolute paths, no `..`, no links, only `database.sql`, `manifest.json` and `files/<managed folder>/...`, size and compression-ratio limits, and every checksum must match the manifest;
   2. **saves the current system** as a complete backup in `instance/backups/pre_restore_<date>.zip`;
   3. restores the database statement by statement through the database driver;
   4. restores the files by swapping folders (the current folders are kept until the end);
   5. **if any step fails**, puts the folders back and reloads the automatic backup.
4. A result page lists every step. Every attempt (refused, failed, done) is appended to `instance/backups/backup_audit.log`, which survives the restore, and — after a successful restore — to `enrollment_audit_log` (`system_restore`).

## Manual recovery (if the automatic rollback also failed)

The result page names the automatic backup. On the server:

```
cd <project>
# database (MariaDB/MySQL client)
unzip -p instance/backups/pre_restore_<date>.zip database.sql | mysql -u <user> -p <database>
# files
unzip -o instance/backups/pre_restore_<date>.zip 'files/*' -d /tmp/pgpc_files
rsync -a --delete /tmp/pgpc_files/files/images/uploads/ website/static/images/uploads/
rsync -a --delete /tmp/pgpc_files/files/uploads/ website/static/uploads/
```

Folders named `*.pre_restore_<date>` next to the upload folders are copies of the files from before a restore that did not finish; they can be deleted once the system is checked.

## Notes and limits

- A restore replaces data entered after the backup was taken. Users logged in at that moment should log in again.
- Very large databases: the restore runs inside the web request. Behind a proxy with a short timeout (e.g. nginx `proxy_read_timeout 60s`), raise the timeout for `/admin/system/restore-data` or restore from the command line as above.
- Old automatic backups in `instance/backups/` are not deleted automatically; remove old ones periodically.
