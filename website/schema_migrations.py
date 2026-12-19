"""Versioned, idempotent schema migrations for an EXISTING PGPC database.

Why this exists
---------------
`db.create_all()` (run at start-up) only creates *missing tables*; it never
adds a column to a table that already exists. Flask-Migrate is listed in
requirements.txt but was never initialised, and the production database was
built from full.sql, so an Alembic baseline would first have to be stamped.
Until that is done, schema changes are shipped here: each migration is small,
additive, safe to re-run, and recorded in the `schema_migrations` table.

Use
---
    python scripts/migrate.py status          # what is applied / pending
    python scripts/migrate.py apply           # take a backup first (see docs)

The application never applies migrations by itself; at start-up it only logs
a warning when migrations are pending.
"""

import datetime

# A migration has either `steps`, a list of (check_sql, check_params, apply_sql)
# where `check_sql` returns a row when the step is ALREADY done, or `build`, a
# function that inspects the live schema and returns only the SQL still needed.
# Either way re-running a migration is a no-op.
_COLUMN_EXISTS = ("SELECT 1 FROM information_schema.COLUMNS "
                  "WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = %s AND COLUMN_NAME = %s")


def _add_column(table, column, ddl):
    return (_COLUMN_EXISTS, (table, column), f"ALTER TABLE `{table}` ADD COLUMN `{column}` {ddl}")


_BLOB_AT_LEAST_MEDIUM = ("SELECT 1 FROM information_schema.COLUMNS WHERE TABLE_SCHEMA = DATABASE() "
                         "AND TABLE_NAME = %s AND COLUMN_NAME = %s AND DATA_TYPE IN ('mediumblob', 'longblob')")

# Every uploaded-file column on `applicants` (uploads are capped at 5 MB in
# process_uploaded_file(); MEDIUMBLOB holds up to 16 MB).
DOCUMENT_BLOB_COLUMNS = [
    'photo', 'shs_diploma_file', 'shs_card_file', 'birth_certificate_file',
    'enrollment_good_moral_file', 'enrollment_psa_birth_file', 'enrollment_photos_2x2_file',
    'enrollment_entrance_fee_proof_file', 'enrollment_voters_id_file', 'enrollment_cbs_file',
    'enrollment_brgy_cert_file', 'pwd_id_file',
    'enrollment_shs_card_file', 'enrollment_shs_diploma_file',
]


def _widen_document_blobs(cur):
    """One ALTER for every still-narrow column, so the (large) applicants table
    is rebuilt once instead of once per column."""
    narrow = []
    for col in DOCUMENT_BLOB_COLUMNS:
        cur.execute(_COLUMN_EXISTS, ('applicants', col))
        exists = cur.fetchone()
        cur.execute(_BLOB_AT_LEAST_MEDIUM, ('applicants', col))
        if exists and not cur.fetchone():
            narrow.append(col)
    if not narrow:
        return []
    return ["ALTER TABLE `applicants` " + ", ".join(f"MODIFY `{c}` MEDIUMBLOB NULL" for c in narrow)]


_TABLE_EXISTS = ("SELECT 1 FROM information_schema.TABLES WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = %s")


def model_table_ddl(table_names):
    """CREATE TABLE statements generated from website/models.py, so the model
    stays the single source of truth for new tables."""
    from sqlalchemy.schema import CreateTable, CreateIndex
    from sqlalchemy.dialects import mysql
    from website import db
    from website import models  # noqa: F401  (registers every table)
    out = []
    for name in table_names:
        table = db.metadata.tables[name]
        ddl = str(CreateTable(table).compile(dialect=mysql.dialect())).strip()
        ddl = ddl.replace('CREATE TABLE', 'CREATE TABLE IF NOT EXISTS', 1)
        out.append((name, ddl, [str(CreateIndex(ix).compile(dialect=mysql.dialect())).strip() for ix in table.indexes]))
    return out


def _create_model_tables(table_names):
    def build(cur):
        # New tables reference programs.program_id / student_users.id; a FOREIGN
        # KEY on a VARCHAR needs the same charset+collation, so copy it from the
        # live programs table instead of trusting the server default.
        cur.execute("SELECT CHARACTER_SET_NAME, COLLATION_NAME FROM information_schema.COLUMNS "
                    "WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'programs' AND COLUMN_NAME = 'program_id'")
        row = cur.fetchone()
        options = (f" ENGINE=InnoDB DEFAULT CHARSET={row[0]} COLLATE={row[1]}" if row and row[0]
                   else " ENGINE=InnoDB")
        statements = []
        for name, ddl, index_ddl in model_table_ddl(table_names):
            cur.execute(_TABLE_EXISTS, (name,))
            if cur.fetchone():
                continue
            # Replace the model's table options with the live database's.
            statements.append(ddl[:ddl.rstrip().rfind(')') + 1] + options)
            statements.extend(index_ddl)
        return statements
    return build


# Default checklist (Phase 5). These mirror the process of the uploaded system:
# the registration form, the registrar's document review and Accounting. The Dean
# and President flags exist in student_enrollment_records but were removed from the
# review screen, so they are seeded inactive for an administrator to switch on.
CHECKLIST_SEED = [
    # code, label, description, kind, approver_roles, applies_to, required, active, sort
    ('regform', 'Registration form finalized',
     "Met automatically when the registrar finalizes this term's registration form.",
     'regform', 'registrar,admin', 'all', 1, 1, 10),
    ('documents', 'Enrollment documents reviewed',
     'The registrar has checked the uploaded documents on the Documents tab.',
     'manual', 'registrar,admin', 'all', 1, 1, 20),
    ('payment', 'Accounting / enrollment payment policy',
     "Met when the policy set on Enrollment Assessments is met. Under 'Accounting clearance', Accounting gives the clearance.",
     'payment', 'accounting,admin', 'all', 1, 1, 30),
    ('dean', 'Dean approval', 'Inactive by default (removed from the review screen of the uploaded system).',
     'manual', 'admin', 'all', 0, 0, 40),
    ('president', 'President approval', 'Inactive by default (removed from the review screen of the uploaded system).',
     'manual', 'admin', 'all', 0, 0, 50),
]

def _sql_literal(v):
    if isinstance(v, int):
        return str(v)
    return "'" + str(v).replace('\\', '\\\\').replace("'", "''") + "'"


def checklist_seed_sql():
    """INSERT IGNORE for the default checklist lines (used by migration 0006 and full.sql)."""
    rows = ',\n  '.join('(' + ', '.join(_sql_literal(v) for v in row) + ", 'migration 0006')" for row in CHECKLIST_SEED)
    return ("INSERT IGNORE INTO enrollment_checklist_requirements "
            "(code, label, description, kind, approver_roles, applies_to, is_required, is_active, sort_order, updated_by) "
            "VALUES\n  " + rows)


def _create_and_seed_checkin(cur):
    statements = _create_model_tables(['enrollment_checklist_requirements', 'enrollment_checklist_items',
                                       'enrollment_checkins', 'enrollment_audit_log'])(cur)
    return statements + [checklist_seed_sql()]


# Phase 7: keep today's behaviour on deploy. Students currently see every grade,
# so each term that already has grades starts out released.
GRADE_RELEASE_SEED_SQL = (
    "INSERT IGNORE INTO grade_releases (academic_year, semester, program_key, is_released, released_by, released_at, reason) "
    "SELECT DISTINCT TRIM(academic_year), TRIM(semester), '', 1, 'migration 0008', NOW(), "
    "'Grades already visible before grade release control existed' "
    "FROM student_grades WHERE TRIM(academic_year) <> '' AND TRIM(semester) <> ''")


def _create_and_seed_grade_releases(cur):
    return _create_model_tables(['grade_releases', 'grade_holds'])(cur) + [GRADE_RELEASE_SEED_SQL]


FEE_DESCRIPTION_SEED_SQL = (
    "INSERT IGNORE INTO fee_descriptions (name, is_active, created_by) "
    "SELECT DISTINCT TRIM(description), 1, 'migration 0011' FROM batch_assessments_log "
    "WHERE description IS NOT NULL AND TRIM(description) <> ''")


def _create_and_seed_fee_descriptions(cur):
    return _create_model_tables(['fee_descriptions'])(cur) + [FEE_DESCRIPTION_SEED_SQL]


# 2026-12: give each existing fee description the amount of its most recent fee rule, so the
# Amount field of the batch assessment form can pre-fill it. Only descriptions still at 0 are
# touched, so re-running the migration never overwrites an amount Accounting has edited.
FEE_DESCRIPTION_AMOUNT_SEED_SQL = (
    "UPDATE fee_descriptions fd SET fd.amount = COALESCE(("
    "SELECT r.amount FROM batch_assessments_log r "
    "WHERE LOWER(TRIM(r.description)) COLLATE utf8mb4_unicode_ci = "
    "LOWER(TRIM(fd.name)) COLLATE utf8mb4_unicode_ci AND r.amount > 0 "
    "ORDER BY r.created_at DESC, r.id DESC LIMIT 1), 0) "
    "WHERE fd.amount = 0")


def _seed_fee_description_amounts(cur):
    cur.execute(_COLUMN_EXISTS, ('fee_descriptions', 'amount'))
    if not cur.fetchone():                       # the column step did not run yet
        return []
    return [FEE_DESCRIPTION_AMOUNT_SEED_SQL]


_INDEX_EXISTS = ("SELECT 1 FROM information_schema.STATISTICS WHERE TABLE_SCHEMA = DATABASE() "
                 "AND TABLE_NAME = %s AND INDEX_NAME = %s")


def _audit_2026_build(cur):
    """2026-11 audit: new tables, safety indexes and the guarded data corrections.

    * down_payment_guards / payment_revisions / form_drafts / document_history (new tables);
    * one guard row for the EARLIEST valid down payment of each student and term, so the
      one-down-payment rule also covers existing data (duplicates already in the database
      are left untouched and listed by scripts/audit_data.py for Accounting to review);
    * UNIQUE index on payments.receipt_number - only when no duplicate O.R. exists yet;
    * index on payments.payment_date (collection reports);
    * existing students that the old code put on 'Passed' automatically (exam_status empty)
      become 'Eligible for Enrollment', each change written to enrollment_audit_log."""
    statements = _create_model_tables(['down_payment_guards', 'payment_revisions', 'form_drafts', 'document_history'])(cur)
    statements.append(
        "INSERT IGNORE INTO down_payment_guards (student_user_id, academic_term_id, payment_id, created_at) "
        "SELECT d.student_user_id, d.academic_term_id, MIN(d.payment_id), NOW() FROM down_payments d "
        "LEFT JOIN payment_reversals r ON r.payment_id = d.payment_id "
        "WHERE d.status <> 'reversed' AND r.id IS NULL GROUP BY d.student_user_id, d.academic_term_id")
    cur.execute(_INDEX_EXISTS, ('payments', 'uq_payments_receipt_number'))
    if not cur.fetchone():
        cur.execute("SELECT COUNT(*) FROM (SELECT receipt_number FROM payments WHERE receipt_number IS NOT NULL "
                    "AND receipt_number <> '' GROUP BY receipt_number HAVING COUNT(*) > 1) d")
        if (cur.fetchone() or [0])[0] == 0:
            statements.append("UPDATE payments SET receipt_number = NULL WHERE receipt_number = ''")
            statements.append("CREATE UNIQUE INDEX uq_payments_receipt_number ON payments (receipt_number)")
    cur.execute(_INDEX_EXISTS, ('payments', 'ix_payments_payment_date'))
    if not cur.fetchone():
        statements.append("CREATE INDEX ix_payments_payment_date ON payments (payment_date)")
    statements.append(
        "INSERT INTO enrollment_audit_log (action, student_user_id, applicant_id, details, performed_by, performed_role, performed_at) "
        "SELECT 'status_correction', a.student_user_id, a.applicant_id, "
        "'{\"before\": \"Passed\", \"after\": \"Eligible for Enrollment\", \"reason\": \"existing student auto-assigned Passed\"}', "
        "'migration 0012', 'system', NOW() FROM applicants a LEFT JOIN student_users su ON su.id = a.student_user_id "
        "WHERE a.application_status = 'Passed' AND (a.exam_status IS NULL OR a.exam_status = '') "
        "AND (a.enrollment_student_type = 'Existing' OR su.student_type = 'old')")
    statements.append(
        "UPDATE applicants a LEFT JOIN student_users su ON su.id = a.student_user_id "
        "SET a.application_status = 'Eligible for Enrollment' "
        "WHERE a.application_status = 'Passed' AND (a.exam_status IS NULL OR a.exam_status = '') "
        "AND (a.enrollment_student_type = 'Existing' OR su.student_type = 'old')")
    return statements


# 2026-11 round 2: indexes for the pages that were slow, and the message lifecycle columns.
_ROUND2_INDEXES = [
    ('applicants', 'ix_applicants_status', '(application_status)'),
    ('applicants', 'ix_applicants_name', '(last_name, first_name)'),
    ('application_messages', 'ix_messages_thread', '(applicant_id, admin_role, created_at)'),
    ('application_messages', 'ix_messages_unread', '(admin_role, sender_type, is_read)'),
    ('registration_forms', 'ix_regforms_term_status', '(academic_term_id, status)'),
    ('sections', 'ix_sections_program_year', '(program_id, year_level, school_year, semester)'),
]


def _round2_build(cur):
    """Message columns (nullable, no data change) and missing indexes."""
    statements = []
    for column, ddl in (('sender_user_id', 'INT NULL'), ('edited_at', 'DATETIME NULL'),
                        ('deleted_at', 'DATETIME NULL'), ('deleted_by', 'VARCHAR(150) NULL')):
        cur.execute(_COLUMN_EXISTS, ('application_messages', column))
        if not cur.fetchone():
            statements.append(f"ALTER TABLE `application_messages` ADD COLUMN `{column}` {ddl}")
    for column, ddl in (('category', "VARCHAR(50) NULL"), ('is_important', "TINYINT(1) NOT NULL DEFAULT 0")):
        cur.execute(_COLUMN_EXISTS, ('announcements', column))
        if not cur.fetchone():
            statements.append(f"ALTER TABLE `announcements` ADD COLUMN `{column}` {ddl}")
    for table, name, cols in _ROUND2_INDEXES:
        cur.execute(_INDEX_EXISTS, (table, name))
        if not cur.fetchone():
            statements.append(f"CREATE INDEX `{name}` ON `{table}` {cols}")
    return statements


# ---------------------------------------------------------------------------
# 2026-12-C: per-unit tuition, tuition removed from the fee rules, Down Payment checklist line
# ---------------------------------------------------------------------------

_TUITION_RULE_WHERE = ("COALESCE(is_active, 1) = 1 AND LOWER(COALESCE(description, '')) LIKE '%tuition%'")
_MIGRATION_0022 = 'migration 0022'


def _deactivate_tuition_fee_rules(cur):
    """CR-2: every ACTIVE fee rule whose description is a Tuition Fee is DEACTIVATED (never
    deleted), with one finance_audit_log row each. Charges already generated from those rules,
    their payments, receipts and statements are not touched. Re-running finds nothing to do."""
    import json
    cur.execute("SELECT id, description, amount, target_year, semester, course, year_level, scope "
                "FROM batch_assessments_log WHERE " + _TUITION_RULE_WHERE + " ORDER BY id")
    rows = cur.fetchall()
    out = []
    for r in rows:
        rid = int(r[0])
        details = {'id': rid, 'description': r[1], 'amount': str(r[2]), 'target_year': r[3], 'semester': r[4],
                   'course': r[5], 'year_level': r[6], 'scope': r[7],
                   'reason': 'Tuition is computed from units x rate per unit (Tuition per Unit); '
                             'flat tuition fee rules are retired.'}
        out.append("UPDATE batch_assessments_log SET is_active = 0, deactivated_by = %s, deactivated_at = NOW(), "
                   "updated_by = %s WHERE id = %d AND COALESCE(is_active, 1) = 1"
                   % (_sql_literal(_MIGRATION_0022), _sql_literal(_MIGRATION_0022), rid))
        out.append("INSERT INTO finance_audit_log (action, details, performed_by, performed_role, performed_at) "
                   "VALUES ('fee_rule_deactivate', %s, %s, 'system', NOW())"
                   % (_sql_literal(json.dumps(details, ensure_ascii=False)), _sql_literal(_MIGRATION_0022)))
    return out


DOWN_PAYMENT_LINE = ('down_payment', 'Down Payment',
                     "Checked automatically when the Cashier records this term's enrollment down payment "
                     "(at least the required minimum). Un-checked when it is reversed. A deferral shows as Deferred.",
                     'down_payment', 'cashier', 'all', 0, 1, 25)


def down_payment_line_sql():
    return ("INSERT IGNORE INTO enrollment_checklist_requirements "
            "(code, label, description, kind, approver_roles, applies_to, is_required, is_active, sort_order, updated_by) "
            "VALUES (" + ', '.join(_sql_literal(v) for v in DOWN_PAYMENT_LINE) + ", 'migration 0023')")



# ---------------------------------------------------------------------------
# 2026-12-D admin tools (0024-0028): new tables only, nothing existing is altered
# ---------------------------------------------------------------------------

_MIGRATION_0024 = 'migration 0024'


def _create_and_seed_form_settings(cur):
    """F1: form_field_settings + one row per switch with TODAY's behaviour (INSERT IGNORE), and the
    two 'editing allowed' switches set to on ('1') only when they do not exist yet."""
    from website.form_settings import seed_rows, EDITABLE_KEYS
    out = _create_model_tables(['form_field_settings'])(cur)
    rows = ',\n  '.join('(%s, %s, %d, %d, %d, %d, %s)' % (_sql_literal(f), _sql_literal(k), v, r, e, o,
                                                         _sql_literal(_MIGRATION_0024))
                        for f, k, v, r, e, o in seed_rows())
    out.append("INSERT IGNORE INTO form_field_settings (form_key, field_key, is_visible, is_required, is_editable, "
               "sort_order, updated_by) VALUES\n  " + rows)
    for key in EDITABLE_KEYS.values():
        out.append("INSERT IGNORE INTO system_settings (setting_key, setting_value) VALUES (%s, '1')" % _sql_literal(key))
    return out


def _create_and_link_grade_terms(cur):
    from website.grading.linking import statements
    return _create_model_tables(['grade_terms', 'class_term_settings'])(cur) + statements(cur)


def formula_seed_sql():
    """Version 1 of the grading formula (also in full.sql)."""
    import json
    from website.grading.formula import V1, normalized
    return ("INSERT IGNORE INTO grading_formulas (version_no, effective_term_id, definition, reason, created_by) VALUES "
            "(1, NULL, %s, 'The formula that was written in the program before 2026-12-H', 'migration 0036')"
            % _sql_literal(json.dumps(normalized(V1))))


def _create_and_seed_formulas(cur):
    return _create_model_tables(['grading_formulas'])(cur) + [formula_seed_sql()]


MIGRATIONS = [
    {
        'id': '0001_enrollment_shs_document_columns',
        'description': ("P1-03: enrollment copies of Form 138 (SHS card) and SHS diploma. "
                        "The registrar upload and document viewer already wrote/read these "
                        "columns, which did not exist, so both actions crashed."),
        'steps': [
            _add_column('applicants', 'enrollment_shs_card_file', 'MEDIUMBLOB NULL'),
            _add_column('applicants', 'enrollment_shs_card_filename', 'VARCHAR(255) NULL'),
            _add_column('applicants', 'enrollment_shs_card_mimetype', 'VARCHAR(100) NULL'),
            _add_column('applicants', 'enrollment_shs_diploma_file', 'MEDIUMBLOB NULL'),
            _add_column('applicants', 'enrollment_shs_diploma_filename', 'VARCHAR(255) NULL'),
            _add_column('applicants', 'enrollment_shs_diploma_mimetype', 'VARCHAR(100) NULL'),
        ],
        # Phase 9: dropping the columns would delete uploaded copies; refuse while any exist.
        'rollback_guard': "SELECT COUNT(*) FROM applicants WHERE enrollment_shs_card_file IS NOT NULL "
                          "OR enrollment_shs_diploma_file IS NOT NULL",
        'rollback': [
            "ALTER TABLE `applicants` DROP COLUMN `enrollment_shs_card_file`, "
            "DROP COLUMN `enrollment_shs_card_filename`, DROP COLUMN `enrollment_shs_card_mimetype`, "
            "DROP COLUMN `enrollment_shs_diploma_file`, DROP COLUMN `enrollment_shs_diploma_filename`, "
            "DROP COLUMN `enrollment_shs_diploma_mimetype`",
        ],
    },
    {
        'id': '0002_document_columns_mediumblob',
        'description': ("P1-12: document/photo columns were BLOB (64 KB max) while uploads allow 5 MB, "
                        "so normal scans failed with 'Data too long'. Widen to MEDIUMBLOB (no data change). "
                        "Rebuilds the applicants table: run in a quiet period."),
        'build': _widen_document_blobs,
        # Narrowing back would TRUNCATE any file larger than 64 KB when the server is not in
        # strict mode (strict mode makes it fail instead). Phase 9: refuse while one exists;
        # restore from the backup instead in that case.
        'rollback_guard': "SELECT COUNT(*) FROM applicants WHERE " + " OR ".join(
            f"LENGTH(`{c}`) > 65535" for c in DOCUMENT_BLOB_COLUMNS),
        'rollback': ["ALTER TABLE `applicants` " + ", ".join(
            f"MODIFY `{c}` BLOB NULL" for c in DOCUMENT_BLOB_COLUMNS)],
    },
    {
        'id': '0003_curriculum_management',
        'description': ("Phase 2: versioned curricula (curriculum_versions, curriculum_subjects, "
                        "curriculum_prerequisites), student curriculum assignment (student_curricula), "
                        "staged reference imports (curriculum_import_batches) and curriculum_audit_log. "
                        "New tables only; no existing table is changed."),
        'build': _create_model_tables(['curriculum_versions', 'curriculum_subjects', 'curriculum_prerequisites',
                                       'student_curricula', 'curriculum_import_batches', 'curriculum_audit_log']),
        # Refuse to drop tables that already hold curriculum data (use --force after exporting).
        'rollback_guard': "SELECT (SELECT COUNT(*) FROM curriculum_versions) + (SELECT COUNT(*) FROM student_curricula)",
        'rollback': [
            "DROP TABLE IF EXISTS `curriculum_audit_log`",
            "DROP TABLE IF EXISTS `curriculum_import_batches`",
            "DROP TABLE IF EXISTS `student_curricula`",
            "DROP TABLE IF EXISTS `curriculum_prerequisites`",
            "DROP TABLE IF EXISTS `curriculum_subjects`",
            "DROP TABLE IF EXISTS `curriculum_versions`",
        ],
    },
    {
        'id': '0004_registration_forms',
        'description': ("Phase 3: per-term registration forms (registration_forms), their subject lines with "
                        "section/schedule snapshots (registration_form_subjects) and the registrar change log "
                        "(registration_form_changes). New tables only."),
        'build': _create_model_tables(['registration_forms', 'registration_form_subjects', 'registration_form_changes']),
        'rollback_guard': "SELECT COUNT(*) FROM registration_forms",
        'rollback': [
            "DROP TABLE IF EXISTS `registration_form_changes`",
            "DROP TABLE IF EXISTS `registration_form_subjects`",
            "DROP TABLE IF EXISTS `registration_forms`",
        ],
    },
    {
        'id': '0005_enrollment_finance',
        'description': ("Phase 4: enrollment assessments per registration form and their charge links, payment "
                        "verification, payment reversals (no deletes), payment double-submit guard and the finance "
                        "audit log. New tables only; assessments/payments are not altered."),
        'build': _create_model_tables(['enrollment_assessments', 'enrollment_assessment_items', 'payment_verifications',
                                       'payment_reversals', 'payment_submissions', 'finance_audit_log']),
        'rollback_guard': "SELECT (SELECT COUNT(*) FROM enrollment_assessments) + (SELECT COUNT(*) FROM payment_reversals) "
                          "+ (SELECT COUNT(*) FROM payment_verifications)",
        'rollback': [
            "DROP TABLE IF EXISTS `finance_audit_log`",
            "DROP TABLE IF EXISTS `payment_submissions`",
            "DROP TABLE IF EXISTS `payment_reversals`",
            "DROP TABLE IF EXISTS `payment_verifications`",
            "DROP TABLE IF EXISTS `enrollment_assessment_items`",
            "DROP TABLE IF EXISTS `enrollment_assessments`",
        ],
    },
    {
        'id': '0006_enrollment_checkin',
        'description': ("Phase 5: configurable enrollment approval checklist, per-student checklist approvals, "
                        "registrar check-in records (undo keeps history) and the enrollment audit log. "
                        "New tables only; seeds the default checklist lines."),
        'build': _create_and_seed_checkin,
        'rollback_guard': "SELECT (SELECT COUNT(*) FROM enrollment_checkins) + (SELECT COUNT(*) FROM enrollment_checklist_items)",
        'rollback': [
            "DROP TABLE IF EXISTS `enrollment_audit_log`",
            "DROP TABLE IF EXISTS `enrollment_checkins`",
            "DROP TABLE IF EXISTS `enrollment_checklist_items`",
            "DROP TABLE IF EXISTS `enrollment_checklist_requirements`",
        ],
    },
    {
        'id': '0007_control_numbers',
        'description': ("Phase 6: PGPC-YY-NNNN enrollment control numbers: one locked counter per school-year code "
                        "(control_number_sequences) and the register of issued numbers (control_numbers, unique, "
                        "never reused). New tables only."),
        'build': _create_model_tables(['control_number_sequences', 'control_numbers']),
        'rollback_guard': "SELECT (SELECT COUNT(*) FROM control_numbers) + (SELECT COUNT(*) FROM control_number_sequences)",
        'rollback': [
            "DROP TABLE IF EXISTS `control_numbers`",
            "DROP TABLE IF EXISTS `control_number_sequences`",
        ],
    },
    {
        'id': '0008_grade_visibility',
        'description': ("Phase 7: grade visibility. grade_releases (release per term, optional per-program override) "
                        "and grade_holds (per-student holds, lifting keeps the row). Every term that already has grades "
                        "is recorded as RELEASED so students keep seeing what they see today. New tables only."),
        'build': _create_and_seed_grade_releases,
        'rollback_guard': "SELECT (SELECT COUNT(*) FROM grade_holds) + "
                          "(SELECT COUNT(*) FROM grade_releases WHERE released_by <> 'migration 0008' OR released_by IS NULL)",
        'rollback': [
            "DROP TABLE IF EXISTS `grade_holds`",
            "DROP TABLE IF EXISTS `grade_releases`",
        ],
    },
    {
        'id': '0009_section_archives',
        'description': ("Phase 8: section_archives (archive instead of deleting a section that has students, "
                        "schedules, class records or registration forms). New table only; sections is not altered "
                        "(the existing foreign keys to sections are already ON DELETE RESTRICT)."),
        'build': _create_model_tables(['section_archives']),
        'rollback_guard': "SELECT COUNT(*) FROM section_archives",
        'rollback': ["DROP TABLE IF EXISTS `section_archives`"],
    },
    {
        'id': '0010_down_payments',
        'description': ("Enrollment down payments: payments taken before the term's fees exist, applied to the "
                        "Tuition Fee charge when it exists (and at the latest at check-in). New table only."),
        'build': _create_model_tables(['down_payments']),
        'rollback_guard': "SELECT COUNT(*) FROM down_payments",
        'rollback': ["DROP TABLE IF EXISTS `down_payments`"],
    },
    {
        'id': '0011_fee_descriptions',
        'description': ("Fee descriptions for the batch assessment dropdown, maintained by Accounting. "
                        "Seeded with every description the fee rules already use. New table only."),
        'build': _create_and_seed_fee_descriptions,
        'rollback_guard': "SELECT COUNT(*) FROM fee_descriptions WHERE created_by <> 'migration 0011'",
        'rollback': ["DROP TABLE IF EXISTS `fee_descriptions`"],
    },
    {
        'id': '0012_audit_2026_integrity',
        'description': ("2026-11 audit: one valid enrollment down payment per student/term (down_payment_guards), "
                        "payment revisions with previous/revised amount (payment_revisions), server-side form "
                        "autosave (form_drafts), replaced-document history (document_history), unique O.R. number "
                        "and payment-date indexes, and existing students auto-set to 'Passed' corrected to "
                        "'Eligible for Enrollment' (audited). New tables + indexes; no row is deleted."),
        'build': _audit_2026_build,
        'rollback_guard': "SELECT (SELECT COUNT(*) FROM payment_revisions) + (SELECT COUNT(*) FROM document_history)",
        'rollback': [
            "DROP TABLE IF EXISTS `document_history`",
            "DROP TABLE IF EXISTS `form_drafts`",
            "DROP TABLE IF EXISTS `payment_revisions`",
            "DROP TABLE IF EXISTS `down_payment_guards`",
        ],
    },
    {
        'id': '0013_round2_messages_indexes',
        'description': ("2026-11 round 2: application_messages gets sender_user_id, edited_at, deleted_at, "
                        "deleted_by (15-minute edit, soft delete; history in enrollment_audit_log), "
                        "announcements.category / is_important, and the "
                        "indexes behind the registrar lists, sidebar counters and section filters. "
                        "Nullable columns + indexes only; no row is changed or deleted."),
        'build': _round2_build,
        'rollback_guard': "SELECT COUNT(*) FROM application_messages WHERE edited_at IS NOT NULL OR deleted_at IS NOT NULL",
        'rollback': [
            "ALTER TABLE `application_messages` DROP COLUMN `deleted_by`, DROP COLUMN `deleted_at`, "
            "DROP COLUMN `edited_at`, DROP COLUMN `sender_user_id`",
            "ALTER TABLE `announcements` DROP COLUMN `is_important`, DROP COLUMN `category`",
        ] + [f"DROP INDEX `{n}` ON `{t}`" for t, n, _ in _ROUND2_INDEXES],
    },
    {
        'id': '0014_registrar_enrollment_override',
        'description': ("2026-12: enrollment_overrides - a Registrar's authorized check-in of a student whose "
                        "approval checklist is incomplete (account id, time, reason, the incomplete lines). "
                        "New table only; no existing row is changed."),
        'build': _create_model_tables(['enrollment_overrides']),
        'rollback_guard': "SELECT COUNT(*) FROM enrollment_overrides",
        'rollback': ["DROP TABLE IF EXISTS `enrollment_overrides`"],
    },
    {
        'id': '0015_fee_rule_status',
        'description': ("2026-12: Accounting fee management - fee rules (batch_assessments_log) can be deactivated "
                        "instead of deleted (is_active, deactivated_by/at) and record who changed them (updated_by). "
                        "Existing rules stay active. Nullable/defaulted columns only; no row is changed or deleted."),
        'steps': [
            _add_column('batch_assessments_log', 'is_active', "TINYINT(1) NOT NULL DEFAULT 1"),
            _add_column('batch_assessments_log', 'updated_by', "VARCHAR(150) NULL"),
            _add_column('batch_assessments_log', 'deactivated_by', "VARCHAR(150) NULL"),
            _add_column('batch_assessments_log', 'deactivated_at', "DATETIME NULL"),
        ],
        'rollback_guard': "SELECT COUNT(*) FROM batch_assessments_log WHERE is_active = 0",
        'rollback': ["ALTER TABLE `batch_assessments_log` DROP COLUMN `deactivated_at`, DROP COLUMN `deactivated_by`, "
                     "DROP COLUMN `updated_by`, DROP COLUMN `is_active`"],
    },
    {
        'id': '0016_dp_requirements_exceptions_reconciliation',
        'description': ("2026-12 master prompt: down_payment_requirements (per term / program / student), "
                        "financial_exceptions (deferred payment, payment arrangement, waiver, adjustment) and "
                        "cash_reconciliations (cashier day count). New tables only; no existing row is changed."),
        'build': _create_model_tables(['down_payment_requirements', 'financial_exceptions', 'cash_reconciliations']),
        'rollback_guard': ("SELECT (SELECT COUNT(*) FROM down_payment_requirements) + (SELECT COUNT(*) FROM financial_exceptions) "
                           "+ (SELECT COUNT(*) FROM cash_reconciliations)"),
        'rollback': ["DROP TABLE IF EXISTS `cash_reconciliations`", "DROP TABLE IF EXISTS `financial_exceptions`",
                     "DROP TABLE IF EXISTS `down_payment_requirements`"],
    },
    {
        'id': '0017_fee_description_amount',
        'description': ("2026-12: fee_descriptions.amount - the saved amount of each fee description, shown in and "
                        "used to pre-fill the Amount field of the batch assessment form. Existing descriptions are "
                        "seeded with the amount of their most recent fee rule. Defaulted column only; no "
                        "existing row is deleted."),
        'steps': [_add_column('fee_descriptions', 'amount', "DECIMAL(12,2) NOT NULL DEFAULT 0.00")],
        'build': _seed_fee_description_amounts,
        'rollback_guard': "SELECT COUNT(*) FROM fee_descriptions WHERE amount <> 0",
        'rollback': ["ALTER TABLE `fee_descriptions` DROP COLUMN `amount`"],
    },
    {
        'id': '0018_down_payment_rules',
        'description': ("2026-12: down_payment_rules - the minimum enrollment down payment Accounting sets "
                        "on the Assessments page, targeted by academic year / semester / program / year level. "
                        "Paying it lets the Registrar enroll the student. New table only; no existing row is changed."),
        'build': _create_model_tables(['down_payment_rules']),
        'rollback_guard': "SELECT COUNT(*) FROM down_payment_rules",
        'rollback': ["DROP TABLE IF EXISTS `down_payment_rules`"],
    },
    {
        'id': '0019_enrollment_returns',
        'description': ("2026-12 enrollment flow (D): enrollment_returns - one row each time the Registrar returns "
                        "a submitted enrollment (reason, what was submitted, who, when). The student goes back to "
                        "'Eligible for Enrollment'. New table only; no existing row is changed."),
        'build': _create_model_tables(['enrollment_returns']),
        'rollback_guard': "SELECT COUNT(*) FROM enrollment_returns",
        'rollback': ["DROP TABLE IF EXISTS `enrollment_returns`"],
    },
    {
        'id': '0020_section_assignment_batches',
        'description': ("2026-12 enrollment flow (F): section_assignment_batches / _items - the log of each "
                        "Shuffle or Rank-by-grade run (old and new section per student) so it can be undone. "
                        "New tables only; no existing row is changed."),
        'build': _create_model_tables(['section_assignment_batches', 'section_assignment_batch_items']),
        'rollback_guard': "SELECT COUNT(*) FROM section_assignment_batches",
        'rollback': ["DROP TABLE IF EXISTS `section_assignment_batch_items`",
                     "DROP TABLE IF EXISTS `section_assignment_batches`"],
    },
    {
        'id': '0021_tuition_unit_rates',
        'description': ("2026-12-C (CR-1): tuition_unit_rates - Accounting's tuition rate per unit (Garciano / "
                        "Non-Garciano, optionally per academic year, semester and program). "
                        "enrollment_assessment_items gets units, rate_per_unit, residency and tuition_rate_id "
                        "(NULL on every existing row). New table and nullable columns only."),
        'steps': [
            _add_column('enrollment_assessment_items', 'units', "DECIMAL(5,1) NULL"),
            _add_column('enrollment_assessment_items', 'rate_per_unit', "DECIMAL(12,2) NULL"),
            _add_column('enrollment_assessment_items', 'residency', "VARCHAR(20) NULL"),
            _add_column('enrollment_assessment_items', 'tuition_rate_id', "INT NULL"),
        ],
        'build': _create_model_tables(['tuition_unit_rates']),
        'rollback_guard': ("SELECT (SELECT COUNT(*) FROM tuition_unit_rates) + "
                           "(SELECT COUNT(*) FROM enrollment_assessment_items WHERE rate_per_unit IS NOT NULL)"),
        'rollback': ["DROP TABLE IF EXISTS `tuition_unit_rates`",
                     "ALTER TABLE `enrollment_assessment_items` DROP COLUMN `tuition_rate_id`, DROP COLUMN `residency`, "
                     "DROP COLUMN `rate_per_unit`, DROP COLUMN `units`"],
    },
    {
        'id': '0022_deactivate_tuition_fee_rules',
        'description': ("2026-12-C (CR-2): tuition is no longer a fee rule. Every ACTIVE fee rule whose description "
                        "contains 'tuition' is deactivated (not deleted) and audited in finance_audit_log. Existing "
                        "charges, payments, receipts and statements are unchanged."),
        'build': _deactivate_tuition_fee_rules,
        'adds_rows': ['finance_audit_log'],          # one audit row per rule (rehearse_migrations.py)
        'rollback_guard': "SELECT 0",
        'rollback': ["UPDATE batch_assessments_log SET is_active = 1, deactivated_by = NULL, deactivated_at = NULL "
                     "WHERE deactivated_by = 'migration 0022'"],
    },
    {
        'id': '0023_down_payment_checklist_line',
        'description': ("2026-12-C (CR-4): the 'Down Payment' line of the enrollment checklist (kind down_payment), "
                        "checked automatically from the term's down payment. Seeded active and informational "
                        "(not required); an administrator can make it required. INSERT IGNORE only."),
        'build': lambda cur: [down_payment_line_sql()],
        'adds_rows': ['enrollment_checklist_requirements'],
        'rollback_guard': ("SELECT COUNT(*) FROM enrollment_checklist_items i JOIN enrollment_checklist_requirements r "
                           "ON r.id = i.requirement_id WHERE r.code = 'down_payment'"),
        'rollback': ["DELETE FROM enrollment_checklist_requirements WHERE code = 'down_payment'"],
    },
    {
        'id': '0024_form_field_settings',
        'description': ("2026-12-D (F1): form_field_settings - show/hide, required/optional and editable switch of every "
                        "field, section and upload of the student Admission and Enrollment forms, seeded with the "
                        "current behaviour; system_settings admission_form_editable / enrollment_form_editable = '1'. "
                        "New table + INSERT IGNORE only; no existing row is changed."),
        'build': _create_and_seed_form_settings,
        'adds_rows': ['system_settings'],
        'rollback_guard': "SELECT COUNT(*) FROM form_field_settings WHERE updated_by <> 'migration 0024'",
        'rollback': ["DROP TABLE IF EXISTS `form_field_settings`",
                     "DELETE FROM system_settings WHERE setting_key IN ('admission_form_editable', 'enrollment_form_editable') "
                     "AND setting_value = '1'"],
    },
    {
        'id': '0025_student_assistants',
        'description': ("2026-12-D (F8): student_assistants - Accounting tags a student as Student Assistant for one "
                        "academic term; the term's enrollment down payment is waived (tuition and fees are still "
                        "assessed). New table only."),
        'build': _create_model_tables(['student_assistants']),
        'rollback_guard': "SELECT COUNT(*) FROM student_assistants",
        'rollback': ["DROP TABLE IF EXISTS `student_assistants`"],
    },
    {
        'id': '0026_address_psgc',
        'description': ("2026-12-D (F9): applicant_addresses - region / province / city-municipality / barangay names "
                        "and PSGC codes picked from the address dropdowns. The permanent_address_* columns of "
                        "applicants keep being written in their old format. New table only."),
        'build': _create_model_tables(['applicant_addresses']),
        'rollback_guard': "SELECT COUNT(*) FROM applicant_addresses",
        'rollback': ["DROP TABLE IF EXISTS `applicant_addresses`"],
    },
    {
        'id': '0027_deleted_student_archive',
        'description': ("2026-12-D (F10): deleted_student_archive - JSON copy of every row of a student deleted by an "
                        "administrator (who, why, when, row counts). New table only."),
        'build': _create_model_tables(['deleted_student_archive']),
        'rollback_guard': "SELECT COUNT(*) FROM deleted_student_archive",
        'rollback': ["DROP TABLE IF EXISTS `deleted_student_archive`"],
    },
    {
        'id': '0028_regform_post_checkin_flag',
        'description': ("2026-12-D (F11): regform_post_checkin_changes - a finalized registration form reopened after "
                        "check-in (flag 'REGFORM changed after check-in' until re-finalized and re-assessed, with the "
                        "units and assessment before/after). New table only."),
        'build': _create_model_tables(['regform_post_checkin_changes']),
        'rollback_guard': "SELECT COUNT(*) FROM regform_post_checkin_changes",
        'rollback': ["DROP TABLE IF EXISTS `regform_post_checkin_changes`"],
    },
    # 2026-12-E. Numbered 0030 on purpose: tests_unit/test_perf_indexes_migration.py refers to a
    # '0029_perf_indexes' migration that is not in this code base; 0029 is left free for it.
    {
        'id': '0030_sa_fee_waivers_and_cr_effective_date',
        'description': ("2026-12-E (CR-3): sa_fee_waivers - the Waiver credits that keep a Student Assistant from paying "
                        "the miscellaneous fees of a term (new table), and system_settings cr3_effective_from = the time "
                        "this migration runs: the new SA / voucher rules apply automatically only to assessments "
                        "generated after it (older ones: preview + Accounting apply). New table + INSERT IGNORE only."),
        'build': lambda cur: _create_model_tables(['sa_fee_waivers'])(cur) + [
            "INSERT IGNORE INTO system_settings (setting_key, setting_value) "
            "VALUES ('cr3_effective_from', DATE_FORMAT(CONVERT_TZ(UTC_TIMESTAMP(), '+00:00', '+08:00'), '%Y-%m-%d %H:%i:%s'))"],
        'adds_rows': ['system_settings'],
        'rollback_guard': "SELECT COUNT(*) FROM sa_fee_waivers",
        'rollback': ["DROP TABLE IF EXISTS `sa_fee_waivers`",
                     "DELETE FROM system_settings WHERE setting_key = 'cr3_effective_from'"],
    },
    {
        'id': '0031_archived_students',
        'description': ("2026-12-E (delete fix): archived_students - a student with payments is archived (hidden, "
                        "cannot log in) instead of hard-deleted, so past collections never change. New table only."),
        'build': _create_model_tables(['archived_students']),
        'rollback_guard': "SELECT COUNT(*) FROM archived_students",
        'rollback': ["DROP TABLE IF EXISTS `archived_students`"],
    },
    {
        'id': '0032_receipt_number_guards',
        'description': ("2026-12-E (BUG-E01): receipt_number_guards - one row per O.R. number recorded from now on "
                        "(primary key), so two cashiers can no longer save the same O.R. number at the same moment. "
                        "Existing payments are not changed. New table only."),
        'build': _create_model_tables(['receipt_number_guards']),
        'rollback_guard': "SELECT 0",
        'rollback': ["DROP TABLE IF EXISTS `receipt_number_guards`"],
    },
    # --- round 2026-12-H: new tables and INSERT IGNORE only -------------------------------------
    {
        'id': '0033_status_snapshots',
        'description': ("2026-12-H (CR-4): status_snapshots - the state of a student right before staff set 'Dropped' or "
                        "'Not Enrolled', so the change can be undone exactly. New table only."),
        'build': _create_model_tables(['status_snapshots']),
        'rollback_guard': "SELECT COUNT(*) FROM status_snapshots",
        'rollback': ["DROP TABLE IF EXISTS `status_snapshots`"],
    },
    {
        'id': '0034_academic_term_dates',
        'description': ("2026-12-H (CR-7): academic_term_dates - start and end date of each academic term, used by the "
                        "optional automatic term change (OFF until an administrator turns it on). New table only."),
        'build': _create_model_tables(['academic_term_dates']),
        'rollback_guard': "SELECT COUNT(*) FROM academic_term_dates",
        'rollback': ["DROP TABLE IF EXISTS `academic_term_dates`"],
    },
    {
        'id': '0035_grade_terms',
        'description': ("2026-12-H (CR-6): grade_terms and class_term_settings - the academic term of a class-record row and of a "
                        "class's perfect scores. Existing rows are linked only where the schedule leaves exactly one possible term "
                        "(website/grading/linking.py); the others are left as they are. New tables and INSERT IGNORE only; `grades` "
                        "and `faculty_assignments` are not changed."),
        'build': _create_and_link_grade_terms,
        'rollback_guard': ("SELECT (SELECT COUNT(*) FROM grade_terms WHERE linked_by <> 'migration 0035') + "
                           "(SELECT COUNT(*) FROM class_term_settings WHERE updated_by <> 'migration 0035')"),
        'rollback': ["DROP TABLE IF EXISTS `class_term_settings`", "DROP TABLE IF EXISTS `grade_terms`"],
    },
    {
        'id': '0036_grading_formulas',
        'description': ("2026-12-H (CR-8): grading_formulas - versions of the grading formula, seeded with version 1 = the formula "
                        "that was written in the program (same numbers, same rounding). New table + INSERT IGNORE only."),
        'build': _create_and_seed_formulas,
        'rollback_guard': "SELECT COUNT(*) FROM grading_formulas WHERE version_no > 1",
        'rollback': ["DROP TABLE IF EXISTS `grading_formulas`"],
    },
    {
        'id': '0037_grade_submission',
        'description': ("2026-12-H (CR-6): grade_windows, grade_extensions, class_submissions - the grade submission switch, "
                        "deadline, extensions and the state of each class. Not used until an administrator turns the feature on. "
                        "New tables only."),
        'build': _create_model_tables(['grade_windows', 'grade_extensions', 'class_submissions']),
        'rollback_guard': ("SELECT (SELECT COUNT(*) FROM grade_windows) + (SELECT COUNT(*) FROM grade_extensions) + "
                           "(SELECT COUNT(*) FROM class_submissions)"),
        'rollback': ["DROP TABLE IF EXISTS `class_submissions`", "DROP TABLE IF EXISTS `grade_extensions`",
                     "DROP TABLE IF EXISTS `grade_windows`"],
    },
    {
        'id': '0038_section_assignment_snapshots',
        'description': ("2026-12-H (CR-3): section_assignment_snapshots - the registration form and the 'permanent section' mark of "
                        "each student right before an Equalize / Shuffle / Rank, so Undo restores them exactly. New table only."),
        'build': _create_model_tables(['section_assignment_snapshots']),
        'rollback_guard': "SELECT COUNT(*) FROM section_assignment_snapshots",
        'rollback': ["DROP TABLE IF EXISTS `section_assignment_snapshots`"],
    },
    # --- round 2026-12-I: new tables only -------------------------------------------------------
    {
        'id': '0039_grade_edit_audit',
        'description': ("2026-12-I (3.5a): grade_edit_audit - who changed a student's class record from Student Records, why, and the "
                        "scores before and after. New table only; `grades` is not changed."),
        'build': _create_model_tables(['grade_edit_audit']),
        'rollback_guard': "SELECT COUNT(*) FROM grade_edit_audit",
        'rollback': ["DROP TABLE IF EXISTS `grade_edit_audit`"],
    },
    {
        'id': '0040_grading_formula_overrides',
        'description': ("2026-12-I (3.5b): grading_formula_overrides - an optional grading formula for one teacher, from a term onward - and "
                        "submission_formula_overrides - the own formula a class was submitted with. Empty until an administrator saves "
                        "one, so no grade changes. New tables only."),
        'build': _create_model_tables(['grading_formula_overrides', 'submission_formula_overrides']),
        'rollback_guard': "SELECT (SELECT COUNT(*) FROM grading_formula_overrides) + (SELECT COUNT(*) FROM submission_formula_overrides)",
        'rollback': ["DROP TABLE IF EXISTS `submission_formula_overrides`", "DROP TABLE IF EXISTS `grading_formula_overrides`"],
    },
    {
        'id': '0041_faculty_duties',
        'description': ("faculty_duties - a teacher's consultation hours, advising class and assignments without a class (e.g. OIC "
                        "Program Chair), as imported from or exported to the Summary of Faculty Loading. New table only."),
        'build': _create_model_tables(['faculty_duties']),
        'rollback_guard': "SELECT COUNT(*) FROM faculty_duties",
        'rollback': ["DROP TABLE IF EXISTS `faculty_duties`"],
    },
    {
        'id': '0042_dean_programs',
        'description': ("dean_programs - the programs each dean holds, chosen in User Management (e.g. one dean holds BSCS "
                        "and BSMA, another BSCRIM and BPA). New table only; deans without rows keep their department."),
        'build': _create_model_tables(['dean_programs']),
        'rollback_guard': "SELECT COUNT(*) FROM dean_programs",
        'rollback': ["DROP TABLE IF EXISTS `dean_programs`"],
    },
    {
        'id': '0043_program_codes',
        'description': ("programs.program_code / program_name - fill the ones left empty by the enrollment program form "
                        "with the upper-case program id (bpa -> BPA) and the title. The faculty system finds programs, "
                        "sections ('BPA 1A') and a dean's programs by this code. Empty values only; nothing is overwritten."),
        'build': lambda cur: [
            "UPDATE programs SET program_code = UPPER(program_id) WHERE program_code IS NULL OR TRIM(program_code) = ''",
            "UPDATE programs SET program_name = title WHERE program_name IS NULL OR TRIM(program_name) = ''",
        ],
        'rollback': [],                    # the filled codes are kept: sections and loads may already use them
    },
    {
        'id': '0044_lab_grading',
        'description': ("Lecture / Laboratory grading sheets: subject_grading_types (Lecture only or with Laboratory, per curriculum "
                        "subject; no row = Lecture), grade_lab_scores (Laboratory Exercises 1-3 and Practical Exam of each period of a "
                        "class-record row) and submission_grading_types (the sheet a class was submitted with). New tables only; "
                        "`grades`, `curriculum_subjects` and the formula versions are not changed, so no grade changes."),
        'build': _create_model_tables(['subject_grading_types', 'grade_lab_scores', 'submission_grading_types']),
        'rollback_guard': ("SELECT (SELECT COUNT(*) FROM subject_grading_types) + (SELECT COUNT(*) FROM grade_lab_scores) + "
                           "(SELECT COUNT(*) FROM submission_grading_types)"),
        'rollback': ["DROP TABLE IF EXISTS `submission_grading_types`", "DROP TABLE IF EXISTS `grade_lab_scores`",
                     "DROP TABLE IF EXISTS `subject_grading_types`"],
    },
    {
        'id': '0045_grade_extra_scores',
        'description': ("School grading sheets: grade_extra_scores (the 6th Finals activity of GRADING SHEET LECTURE ONLY, Book Review "
                        "+ Activity 1-5; `grades` has five). New table only; no grade changes."),
        'build': _create_model_tables(['grade_extra_scores']),
        'rollback_guard': "SELECT COUNT(*) FROM grade_extra_scores WHERE f_act6 IS NOT NULL",
        'rollback': ["DROP TABLE IF EXISTS `grade_extra_scores`"],
    },
    {
        'id': '0046_auto_schedule_fixed_days',
        'description': ("Automatic Assign on the section schedule: auto_schedule_fixed_days - the day the administrator fixed "
                        "for a subject of a program (e.g. NSTP on Saturday). New table only; no class is changed."),
        'build': _create_model_tables(['auto_schedule_fixed_days']),
        'rollback_guard': "SELECT COUNT(*) FROM auto_schedule_fixed_days",
        'rollback': ["DROP TABLE IF EXISTS `auto_schedule_fixed_days`"],
    },
    {
        'id': '0047_auto_schedule_runs',
        'description': ("Automatic Assign phase 2: auto_schedule_runs (the wizard settings of each saved run, to run it again, and "
                        "when it was undone) and auto_schedule_run_loads (the classes a run created, for \"Undo last Automatic "
                        "Assign\"). New tables only; no class is changed."),
        'build': _create_model_tables(['auto_schedule_runs', 'auto_schedule_run_loads']),
        'rollback_guard': "SELECT COUNT(*) FROM auto_schedule_runs",
        'rollback': ["DROP TABLE IF EXISTS `auto_schedule_run_loads`", "DROP TABLE IF EXISTS `auto_schedule_runs`"],
    },
    {
        'id': '0048_voucher_numbers',
        'description': ("Garciano voucher number: voucher_numbers - the number OSA assigns to a student's printed voucher for "
                        "a term, and who in Accounting verified it against the printed voucher. New table only; "
                        "voucher_returns and the voucher credit are not changed."),
        'build': _create_model_tables(['voucher_numbers']),
        'rollback_guard': "SELECT COUNT(*) FROM voucher_numbers",
        'rollback': ["DROP TABLE IF EXISTS `voucher_numbers`"],
    },
    {
        'id': '0049_faculty_availability',
        'description': ("Teacher availability: faculty_availability - the days and hours a teacher can teach in a term, set by "
                        "the administrator, a dean or a program chair. New table only; a teacher without rows stays available "
                        "at any time and no class is changed."),
        'build': _create_model_tables(['faculty_availability']),
        'rollback_guard': "SELECT COUNT(*) FROM faculty_availability",
        'rollback': ["DROP TABLE IF EXISTS `faculty_availability`"],
    },
    {
        'id': '0050_class_attendance',
        'description': ("Class attendance: attendance_sessions (a meeting date of a teacher's class in a term) and attendance_marks "
                        "(Present, Absent, Late or Excused of each student at a meeting). New tables only; grades and the "
                        "schedule are not changed."),
        'build': _create_model_tables(['attendance_sessions', 'attendance_marks']),
        'rollback_guard': "SELECT COUNT(*) FROM attendance_marks",
        'rollback': ["DROP TABLE IF EXISTS `attendance_marks`", "DROP TABLE IF EXISTS `attendance_sessions`"],
    },
]

_LEDGER_DDL = """
CREATE TABLE IF NOT EXISTS schema_migrations (
    id VARCHAR(100) NOT NULL PRIMARY KEY,
    description VARCHAR(500),
    applied_at DATETIME NOT NULL
) DEFAULT CHARSET=utf8mb4
"""


def _ensure_ledger(cur):
    cur.execute(_LEDGER_DDL)


def applied_ids(conn):
    cur = conn.cursor()
    _ensure_ledger(cur)
    cur.execute("SELECT id FROM schema_migrations")
    ids = {r[0] for r in cur.fetchall()}
    cur.close()
    return ids


def pending(conn):
    done = applied_ids(conn)
    return [m for m in MIGRATIONS if m['id'] not in done]


def apply_all(conn, log=print):
    """Apply every pending migration. DDL auto-commits in MySQL, so each step is
    checked before it runs; a re-run after a failure resumes where it stopped."""
    applied = []
    for m in pending(conn):
        cur = conn.cursor()
        for check_sql, params, apply_sql in m.get('steps', []):
            cur.execute(check_sql, params)
            if cur.fetchone():
                log(f"  [skip] {apply_sql}")
                continue
            log(f"  [run ] {apply_sql}")
            cur.execute(apply_sql)
        if 'build' in m:
            # `build(cur)` inspects the live schema and returns only what is still needed.
            statements = m['build'](cur)
            if not statements:
                log("  [skip] nothing left to change")
            for sql in statements:
                log(f"  [run ] {sql}")
                cur.execute(sql)
        cur.execute("INSERT INTO schema_migrations (id, description, applied_at) VALUES (%s, %s, %s)",
                    (m['id'], m['description'][:500], datetime.datetime.now()))
        conn.commit()
        cur.close()
        applied.append(m['id'])
        log(f"[OK] {m['id']}")
    return applied
