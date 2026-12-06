"""2026-12-E: feature flags and small settings for the change requests CR-1 .. CR-4 and the delete fix.

Every flag is a row in `system_settings` ('1' = on, '0' = off). A missing row means the
DEFAULT below, which is ON for every change request (master prompt rule 2.6), so a flag can be
switched off from Admin -> System Settings without a deploy if a problem appears.

    feature_flags.enabled('cr1_program_max_units')
    feature_flags.setting('receipt_treasurer_name')

Reading a flag never raises: when the database cannot be read the default is returned (a
print page or a computation never fails because of a flag).
"""

from sqlalchemy import text

# key -> (default, label shown on the settings page)
FLAGS = {
    'cr1_program_max_units': ('1', "CR-1: a program's Max Units is used for new registration forms "
                                   "(override -> program -> term -> 26)"),
    'cr1_regform_max_units_override': ('1', 'CR-1: the Registrar can override Max Units on one registration form'),
    'cr2_regform_accounting_block': ('1', 'CR-2: the printed regform shows O.R. no., down payment and balance'),
    'cr3a_sa_misc_waiver': ('1', 'CR-3a: Student Assistants are not charged the miscellaneous (non-tuition) fees'),
    'cr3b_irregular_voucher': ('1', 'CR-3b: the Garciano voucher of an irregular student covers normal subjects only'),
    'cr4_receipt_cath_format': ('1', 'CR-4: official receipts print in the PGPC_RECEIPT_WRITER (cath) format'),
    'delete_block_with_payments': ('1', 'Delete fix: a student with valid payments cannot be hard-deleted '
                                        '(archive instead)'),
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
