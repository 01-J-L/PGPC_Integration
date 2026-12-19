"""2026-12-E: feature flags and small settings for the change requests CR-1 .. CR-4 and the delete fix.

Every flag is a row in `system_settings` ('1' = on, '0' = off). A missing row means the
DEFAULT below, which is ON for every change request (master prompt rule 2.6), so a flag can be
switched off from Admin -> Feature Flags without a deploy if a problem appears.

    feature_flags.enabled('cr1_program_max_units')
    feature_flags.setting('receipt_treasurer_name')

Reading a flag never raises: when the database cannot be read the default is returned (a
print page or a computation never fails because of a flag).
"""

from sqlalchemy import text

# key -> (default, label shown on the settings page)
FLAGS = {
    # Security review 2026-12-18 (H-4): OFF. The old student "change my section" POST has no page
    # and bypasses the registrar's section tools; switch on only if the college wants it back.
    'student_self_section_change': ('0', 'Security: an enrolled student may move themselves to another section '
                                         '(old endpoint without a page)'),
    'cr1_program_max_units': ('1', "CR-1: a program's Max Units is used for new registration forms "
                                   "(override -> program -> term -> 26)"),
    'cr1_regform_max_units_override': ('1', 'CR-1: the Registrar can override Max Units on one registration form'),
    'cr2_regform_accounting_block': ('1', 'CR-2: the printed regform shows O.R. no., down payment and balance'),
    'cr3a_sa_misc_waiver': ('1', 'CR-3a: Student Assistants are not charged the miscellaneous (non-tuition) fees'),
    'cr3b_irregular_voucher': ('1', 'CR-3b: the Garciano voucher of an irregular student covers normal subjects only'),
    'cr4_receipt_cath_format': ('1', 'CR-4: official receipts print in the PGPC_RECEIPT_WRITER (cath) format'),
    'delete_block_with_payments': ('1', 'Delete fix: a student with valid payments cannot be hard-deleted '
                                        '(archive instead)'),
    # 2026-12-H. Defaults from decisions D9 (off) and D10 (on) of the round-H prompt.
    'h1_student_edit_extended': ('0', 'H CR-1: the Edit/Upload switches also cover Enrolling and Enrolled students, '
                                      'and OFF hides the button completely'),
    'h2_offered_subjects': ('1', 'H CR-2: back subjects can be taken in any program that offers them this term'),
    'h3_equalize_shuffle': ('1', 'H CR-3: Equalize A-Z with preview and undo; Shuffle mixes the old sections'),
    'h4_undo_drop': ('1', 'H CR-4: Undo for Dropped and Not Enrolled'),
    'h5_admin_both_portals': ('1', 'H CR-5: the administrator signs in to the faculty portal with the same account'),
    'h6_grade_submission': ('0', 'H CR-6: grade submission window, deadline and extensions'),
    'h7_automatic_term': ('0', 'H CR-7: the Automatic term change switch may be used'),
    'h8_grading_formula': ('1', 'H CR-8: the grading formula can be edited (version 1 = the old fixed formula)'),
    'h9_receipt_paper': ('1', 'H CR-9: receipts use the paper width and height from Receipt Settings'),
    # 2026-12-I. ON: each one adds a screen or a check; nothing is sent, changed or recalculated until somebody uses it.
    'i1_registered_account_edit': ('1', 'I 3.1: staff can edit a registered account that has no submitted form'),
    'i2_sheet_like_screen': ('1', 'I 3.2: the Excel template and export look and calculate like the class record on the screen'),
    'i2_template_integrity': ('1', 'I 3.3: an imported class record is checked: were the formulas or percentages changed?'),
    'i3_faculty_term_follows_enrollment': ('1', 'I 3.4: the faculty side uses the active term of Enrollment and cannot change it'),
    'i4_admin_grade_edit': ('1', 'I 3.5a: the administrator can correct the scores of a student from Student Records (reason and history)'),
    'i5_faculty_formula_override': ('1', 'I 3.5b: a teacher can have an own grading formula (nobody has one until an administrator saves it)'),
    'i6_assignment_notifications': ('1', 'I 3.6: the switch "Notify teachers about their loads" may be used (Faculty, System Settings)'),
    'i7_roster_regular_first': ('1', 'I 3.7: class lists show the regular students first, then IRREGULAR'),
}

# key -> default
SETTINGS = {
    'regform_max_units_upper_bound': '60',
    'receipt_place': 'PADRE GARCIA',
    'receipt_officer_name': 'NICKY JANE A. SOLIS',
    'receipt_treasurer_name': 'RONNIE J. BOLAÑOS',
    'receipt_treasurer_title': 'MUNICIPAL TREASURER',
    'receipt_date_format': 'mm/dd/yy',          # the format of cell B8 of the cath sheet
    'receipt_offset_x_mm': '0',
    'receipt_offset_y_mm': '0',
    'receipt_paper_width_mm': '96.5',           # 2026-12-H (CR-9): size of the printer's form; 3.8 x 8.611 in as before
    'receipt_paper_height_mm': '218.7',
}

# what the cashier can choose for the receipt date (label, strftime)
RECEIPT_DATE_FORMATS = {
    'mm/dd/yy': ('12/06/26 (as the cath sheet prints it)', '%m/%d/%y'),
    'mm/dd/yyyy': ('12/06/2026 (the system format)', '%m/%d/%Y'),
    'month dd, yyyy': ('December 06, 2026 (as on the sample sheet)', '%B %d, %Y'),
}


def _read(key):
    try:
        from website import db
        return db.session.execute(text("SELECT setting_value FROM system_settings WHERE setting_key = :k"),
                                  {'k': key}).scalar()
    except Exception:
        return None


def enabled(flag):
    default = FLAGS[flag][0]
    value = _read(flag)
    return (default if value is None else str(value).strip()) == '1'


def enabled_many(*flags):
    """{flag: bool} for several flags with ONE query (a page that needs more than one)."""
    values = {}
    try:
        from website import db
        from sqlalchemy import bindparam
        values = dict(db.session.execute(text("SELECT setting_key, setting_value FROM system_settings WHERE setting_key IN :k")
                                         .bindparams(bindparam('k', expanding=True)), {'k': list(flags)}).fetchall())
    except Exception:
        pass
    return {f: str(values.get(f) if values.get(f) is not None else FLAGS[f][0]).strip() == '1' for f in flags}


def setting(key):
    value = _read(key)
    return SETTINGS[key] if value in (None, '') else value


def save(key, value):
    """Upsert one flag/setting (the caller commits and audits)."""
    if key not in FLAGS and key not in SETTINGS:
        raise KeyError(key)
    from website import db
    db.session.execute(text("INSERT INTO system_settings (setting_key, setting_value) VALUES (:k, :v) "
                            "ON DUPLICATE KEY UPDATE setting_value = VALUES(setting_value)"), {'k': key, 'v': str(value)})


def all_flags():
    return [{'key': k, 'label': label, 'default': d, 'on': enabled(k)} for k, (d, label) in FLAGS.items()]
