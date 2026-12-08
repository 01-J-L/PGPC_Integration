"""2026-12-H (CR-1): a student corrects an already-submitted form.

Who may do it is decided in ONE place, `form_settings.student_can` (three switches: Admission Form, Enrollment Form,
Upload Files). This module holds the update-only save of the enrollment form: it writes the inventory columns and documents
and nothing else, so the status, program, year, semester, section, student number, registration form, assessment, fees,
check-in and clearance cannot change. Every edit is audited; from 'Enrolling' on with the values before and after.
"""

import json
from datetime import datetime

LATE_STATUSES = ('Enrolling', 'Enrolled')
CITY_LOCKED = ("Your tuition for this term was already assessed from your permanent address, so the city / municipality cannot be "
               "changed here. Contact the Registrar.")

# posted file field of the enrollment form -> key in documents.DOCUMENTS
ENROLLMENT_FILES = {
    'enrollment_shs_card_file_input': 'enrollment_card', 'enrollment_shs_diploma_file_input': 'enrollment_diploma',
    'enrollment_good_moral_file_input': 'enrollment_good_moral', 'enrollment_psa_birth_file_input': 'enrollment_psa',
    'enrollment_photos_2x2_file_input': 'enrollment_photos', 'enrollment_entrance_fee_proof_file_input': 'enrollment_fee',
    'enrollment_voters_id_file_input': 'enrollment_voters', 'enrollment_cbs_file_input': 'enrollment_cbs',
    'enrollment_brgy_cert_file_input': 'enrollment_brgy',
}
_INVENTORY = (
    'gender age religion complete_address mobile_number facebook_account interest_hobbies health_condition '
    'pre_elementary_school pre_elementary_dates pre_elementary_awards elementary_school elementary_dates elementary_awards '
    'secondary_school secondary_dates secondary_awards vocational_school vocational_dates vocational_awards '
    'father_name father_age father_status father_education father_occupation father_contact '
    'mother_name mother_age mother_status mother_education mother_occupation mother_contact '
    'parents_marital_status number_of_children number_of_brothers number_of_sisters guardian_name guardian_relationship '
    'guardian_contact family_income favorite_colors favorite_sports favorite_foods family_description '
    'emergency_contact_name emergency_contact_number emergency_contact_relationship').split()
INVENTORY_MAP = {'inventory_' + n: n for n in _INVENTORY}          # applicants column -> posted field
WHOLE_NUMBERS = ('inventory_age', 'inventory_father_age', 'inventory_mother_age', 'inventory_number_of_children',
                 'inventory_number_of_brothers', 'inventory_number_of_sisters')


class EditError(Exception):
    """Nothing was saved; the message is for the student."""


def text_of(value):
    return '' if value is None else str(value).strip()


def has_assessment(cursor, student_user_id, term_id):
    """The permanent address decided the tuition of this term already, so the city / municipality is locked."""
    if not student_user_id or not term_id:
        return False
    cursor.execute("SELECT 1 FROM enrollment_assessments WHERE student_user_id = %s AND academic_term_id = %s LIMIT 1",
                   (student_user_id, term_id))
    return bool(cursor.fetchall())


def refuse_files(files, allowed):
    """Files posted while 'Upload Files' is off: refuse the whole form, so the student knows nothing was saved."""
    if not allowed and any(f and f.filename for f in files.values()):
        raise EditError("Uploading files is turned off by the school, so nothing was saved. Save again without a file, or contact "
                        "the Registrar's Office.")


def audit(cursor, action, application, term_id, changes, files, extra=None):
    """changes: {field: [before, after]}. Values are kept only from 'Enrolling' on (the registrar must be able to see them);
    before that the field names are enough, as it was."""
    status = application['application_status']
    details = {'fields': list(changes) + list(files), 'status': status, 'after_enrolling': status in LATE_STATUSES}
    if status in LATE_STATUSES:
        details['changes'] = {k: [text_of(a)[:300], text_of(b)[:300]] for k, (a, b) in changes.items()}
    details.update(extra or {})
    cursor.execute("INSERT INTO enrollment_audit_log (action, student_user_id, applicant_id, academic_term_id, details, performed_by, "
                   "performed_role, performed_at) VALUES (%s, %s, %s, %s, %s, %s, 'student', NOW())",
                   (action, application['student_user_id'], application['applicant_id'], term_id, json.dumps(details, ensure_ascii=False),
                    ('%s %s' % (application.get('first_name') or '', application.get('last_name') or '')).strip()[:150]))


def update_enrollment(conn, applicant_id, student_user_id, form, files, term_id, process_file, whole_number):
    """Save the inventory and documents of an Enrolling / Enrolled student. Returns the changed field names. Commits."""
    from website import documents, form_settings as fs
    cur = conn.cursor(dictionary=True)
    try:
        cur.execute("SELECT * FROM applicants WHERE applicant_id = %s AND student_user_id = %s FOR UPDATE", (applicant_id, student_user_id))
        app = cur.fetchone()
        if app is None:
            raise EditError('Application not found.')
        can = fs.student_permissions(app)
        if not can['enrollment']:
            raise EditError(fs.OFF_MESSAGES['enrollment'])
        refuse_files(files, can['upload'])
        eff, uploads = fs.by_input_name('enrollment'), fs.by_input_name('uploads')
        changes = {}
        for col, name in INVENTORY_MAP.items():
            if name not in form or not fs.accepts_edit(eff, name):
                continue                                      # not on the page, hidden or read-only: the stored value stays
            val = (form.get(name) or '').strip()
            if col in WHOLE_NUMBERS:
                val = whole_number(val)
            if not val and eff.get(name, {}).get('required') and text_of(app.get(col)):
                raise EditError('%s is required; nothing was saved.' % eff[name]['label'])
            if text_of(app.get(col)) != text_of(val):
                changes[col] = [app.get(col), val]
        new_files = []
        for name, key in ENROLLMENT_FILES.items():
            f = files.get(name)
            if not (f and f.filename) or not fs.is_visible(uploads, name):
                continue
            data, fname, mtype, err = process_file(f, documents.DOCUMENTS[key][1])
            if err or not data:
                raise EditError((err or 'The file is empty.') + ' Nothing was saved.')
            new_files.append((key, data, fname, mtype))
        if changes:
            cols = list(changes)
            cur.execute("UPDATE applicants SET %s, last_updated_at = %%s WHERE applicant_id = %%s" % ', '.join('`%s` = %%s' % c for c in cols),
                        tuple(changes[c][1] for c in cols) + (datetime.now(), applicant_id))
        for key, data, fname, mtype in new_files:
            documents.replace_document(cur, applicant_id, key, data, fname, mtype, 'student:%s' % student_user_id, 'student')
        done = [documents.DOCUMENTS[k][0] + '_file' for k, *_ in new_files]
        if changes or done:
            audit(cur, 'student_edit_enrollment', app, term_id, changes, done)
        conn.commit()
        return list(changes) + done
    except Exception:
        conn.rollback()
        raise
    finally:
        cur.close()


def latest_for_staff(cursor, applicant_id):
    """The student's latest edit after the evaluation, for 'Edited by student on ...', or None:
    {'at', 'fields', 'changes': [(label, before, after)], 'form', 'status'}."""
    cursor.execute("SELECT action, performed_at, details FROM enrollment_audit_log WHERE applicant_id = %s AND action IN "
                   "('student_edit_application', 'student_edit_enrollment', 'student_upload_document') ORDER BY id DESC LIMIT 20", (applicant_id,))
    for row in cursor.fetchall():
        try:
            d = json.loads(row['details'] or '{}')
        except ValueError:
            continue
        if d.get('after_evaluation') or d.get('after_enrolling'):
            return {'at': row['performed_at'], 'fields': d.get('fields') or [], 'status': d.get('status'),
                    'form': {'student_edit_enrollment': 'enrollment form', 'student_upload_document': 'documents'}.get(row['action'], 'admission form'),
                    'changes': [(k.replace('inventory_', '').replace('_', ' ').capitalize(), v[0], v[1]) for k, v in (d.get('changes') or {}).items()]}
    return None
