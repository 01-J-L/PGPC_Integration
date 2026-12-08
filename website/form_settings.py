"""F1 (2026-12-D): on/off switches for the student Admission Form, Enrollment Form and uploads.

One registry (`REGISTRY`) lists every switchable field, section and upload with the behaviour the
forms had before this round (`required` = what the form required). `form_field_settings` rows
override it; a missing row means "as before", so an empty table (or a server where migration
0024 has not run yet) behaves exactly like the old forms.

Rules
-----
* A *core* field (name, date of birth, program, e-mail, mobile number, permanent address ...)
  cannot be hidden: the system needs it (student ID, login, Garciano tuition rate). It can still
  be made read-only on edit pages.
* A hidden field is never required, is not shown and its posted value is IGNORED by the server.
  When it maps to a NOT NULL column of `applicants`, a new application stores `not_null`
  (an empty string or 'N/A') so the INSERT cannot fail. Editing never overwrites a stored value
  of a hidden field, and staff screens keep showing stored values and files.
* `admission_form_editable` / `enrollment_form_editable` (system_settings, '1' = on): when off,
  a student sees an already-submitted form read-only and the server refuses the POST.
* `enrolled_documents_upload` (system_settings, '1' = on, default on): when off, a student whose
  application is already 'Enrolled' can no longer add or replace documents on My Documents.

2026-12-H (CR-1), flag `h1_student_edit_extended`: the three settings above become the switches **Edit Admission Form**,
**Edit Enrollment Form** and **Upload Files**. `student_can(action, application)` is the only place that decides; the
templates, the GET routes and the POST routes all ask it. ON = at every open stage, also Enrolling and Enrolled.
OFF = the button disappears, the old address redirects and a POST saves nothing. With the flag off `student_can` answers as before.

The settings are read per request (no cache), so a change takes effect immediately.
"""

import json
from datetime import datetime

from sqlalchemy import text

FORM_KEYS = ('admission', 'enrollment', 'uploads')
FORM_LABELS = {'admission': 'Admission Form', 'enrollment': 'Enrollment Form', 'uploads': 'File Uploads'}
DOCUMENTS_TAB = 'documents'
DOCUMENTS_TAB_LABEL = 'Document Uploads'
EDITABLE_KEYS = {'admission': 'admission_form_editable', 'enrollment': 'enrollment_form_editable'}
ENROLLED_UPLOAD_KEY = 'enrolled_documents_upload'
NA = 'N/A'


class Field:
    __slots__ = ('form', 'key', 'label', 'section', 'names', 'required', 'core', 'not_null', 'note')

    def __init__(self, form, key, label, section, names=None, required=False, core=False, not_null=None, note=None):
        self.form, self.key, self.label, self.section = form, key, label, section
        self.names = tuple(names or (key,))
        self.required, self.core, self.not_null, self.note = required, core, not_null, note


def _f(form, section, rows):
    return [Field(form, *r[:2], section, **(r[2] if len(r) > 2 else {})) for r in rows]


# --- Admission form (new_student.html / edit_application.html) -------------------------------
ADMISSION_SECTIONS = [('personal', 'Personal Information'), ('family', 'Family Background'),
                      ('education', 'Educational Background')]
ADMISSION = (
    _f('admission', 'personal', [
        ('program_choice', 'Program (Course)', {'required': True, 'core': True}),
        ('last_name', 'Last Name', {'required': True, 'core': True}),
        ('first_name', 'First Name', {'required': True, 'core': True}),
        ('middle_name', 'Middle Name'),
        ('date_of_birth', 'Date of Birth', {'required': True, 'core': True}),
        ('place_of_birth', 'Place of Birth', {'required': True}),
        ('sex', 'Sex', {'required': True, 'not_null': ''}),
        ('civil_status', 'Civil Status', {'required': True, 'not_null': NA}),
        ('mobile_number', 'Mobile No.', {'required': True, 'core': True}),
        ('email_address', 'Email Address', {'required': True, 'core': True}),
        ('permanent_address', 'Permanent Address (Street/Barangay, City/Municipality, Province)',
         {'names': ('permanent_address_street_barangay', 'permanent_address_city_municipality',
                    'permanent_address_province', 'addr_region', 'addr_province', 'addr_city', 'addr_barangay'),
          'required': True, 'core': True,
          'note': 'Decides Garciano / Non-Garciano tuition.'}),
        ('permanent_address_postal_code', 'Postal Code', {'required': True, 'not_null': ''}),
        ('religion', 'Religion', {'required': True, 'not_null': NA}),
        ('citizenship', 'Citizenship', {'required': True, 'not_null': NA}),
        ('cultural_minority_group', 'Cultural Minority Group', {'required': True}),
        ('physical_disability', 'Physical Disability (and PWD ID upload)', {'required': True}),
        ('average_family_income', 'Average Family Income', {'required': True, 'not_null': NA}),
    ])
    + _f('admission', 'family', [
        ('father', "Father's information", {'names': ('father_name', 'father_occupation', 'father_company_address',
                                                      'father_contact_number')}),
        ('mother', "Mother's information", {'names': ('mother_maiden_name', 'mother_occupation', 'mother_company_address',
                                                      'mother_contact_number')}),
        ('guardian_name', "Guardian's Name", {'required': True, 'not_null': NA}),
        ('guardian_occupation', "Guardian's Occupation", {'required': True, 'not_null': NA}),
        ('guardian_company_address', "Guardian's Address", {'required': True}),
        ('guardian_contact_number', "Guardian's Contact No.", {'required': True, 'not_null': ''}),
    ])
    + _f('admission', 'education', [
        ('senior_high_school', 'Senior High School', {'required': True}),
        ('senior_high_school_address', 'Senior High School Address', {'required': True}),
        ('senior_high_school_track_strand', 'Strand', {'names': ('senior_high_school_track_strand',
                                                                 'senior_high_school_track_strand_other'),
                                                       'required': True, 'not_null': NA}),
        ('shs_years', 'SHS Inclusive Years', {'names': ('senior_high_school_year_from', 'senior_high_school_year_to'),
                                              'required': True, 'not_null': ''}),
        ('tertiary', 'Tertiary (college) background', {'names': ('tertiary_school', 'tertiary_school_address',
                                                                 'tertiary_course', 'tertiary_year_from',
                                                                 'tertiary_year_to')}),
    ])
)

# --- Enrollment form: the inventory (personal data) part of enrollment_form.html -------------
ENROLLMENT_SECTIONS = [('inv_personal', 'I. Personal Information'), ('inv_education', 'II. Educational Background'),
                       ('inv_family', 'III. Family Background'), ('inv_other', 'IV. Others / Emergency Contact')]
ENROLLMENT = (
    _f('enrollment', 'inv_personal', [
        ('gender', 'Gender', {'required': True}), ('age', 'Age'), ('religion', 'Religion', {'required': True}),
        ('complete_address', 'Complete Address', {'required': True}),
        ('mobile_number', 'Mobile Number', {'required': True}), ('facebook_account', 'Facebook Account'),
        ('interest_hobbies', 'Interests / Hobbies'), ('health_condition', 'Health Condition'),
    ])
    + _f('enrollment', 'inv_education', [
        (lvl, label, {'names': (lvl + '_school', lvl + '_dates', lvl + '_awards')})
        for lvl, label in (('pre_elementary', 'Pre-elementary'), ('elementary', 'Elementary'),
                           ('secondary', 'Secondary'), ('vocational', 'Vocational'))
    ])
    + _f('enrollment', 'inv_family', [
        ('father_name', "Father's Name", {'required': True}), ('father_age', "Father's Age"),
        ('father_status', "Father's Status", {'required': True}), ('father_education', "Father's Education"),
        ('father_occupation', "Father's Occupation", {'required': True}), ('father_contact', "Father's Contact"),
        ('mother_name', "Mother's Name", {'required': True}), ('mother_age', "Mother's Age"),
        ('mother_status', "Mother's Status", {'required': True}), ('mother_education', "Mother's Education"),
        ('mother_occupation', "Mother's Occupation", {'required': True}), ('mother_contact', "Mother's Contact"),
        ('parents_marital_status', "Parents' Marital Status", {'required': True}),
        ('number_of_children', 'Number of Children', {'required': True}),
        ('number_of_brothers', 'Number of Brothers'), ('number_of_sisters', 'Number of Sisters'),
        ('guardian', 'Guardian', {'names': ('guardian_name', 'guardian_relationship', 'guardian_contact')}),
        ('family_income', 'Family Income', {'required': True}),
    ])
    + _f('enrollment', 'inv_other', [
        ('favorites', 'Favorite Colors / Sports / Foods', {'names': ('favorite_colors', 'favorite_sports', 'favorite_foods')}),
        ('family_description', 'Family Description'),
        ('emergency_contact', 'Emergency Contact (name, number, relationship)',
         {'names': ('emergency_contact_name', 'emergency_contact_number', 'emergency_contact_relationship'),
          'required': True}),
    ])
)

# --- Uploads (both forms and My Documents) ----------------------------------------------------
# `required` of an admission document means "required for NEW students" (existing students may
# upload them later, unchanged rule of the 2026-11 audit, Phase 5).
UPLOAD_SECTIONS = [('admission_docs', 'Admission Form uploads'), ('enrollment_docs', 'Enrollment Form uploads')]
UPLOADS = (
    _f('uploads', 'admission_docs', [
        ('photo', '2x2 Photo'),
        ('shs_diploma_file_input', 'SHS Diploma', {'required': True}),
        ('shs_card_file_input', 'SHS Card (Form 138)', {'required': True}),
        ('birth_certificate_file_input', 'Birth Certificate', {'required': True}),
        ('pwd_id_file_input', 'PWD ID / Medical Certificate', {'required': True,
                                                              'note': 'Asked only when the student answers Yes to physical disability.'}),
    ])
    + _f('uploads', 'enrollment_docs', [
        ('enrollment_shs_card_file_input', 'Enrollment: SHS Card (Form 138)'),
        ('enrollment_shs_diploma_file_input', 'Enrollment: SHS Diploma'),
        ('enrollment_good_moral_file_input', 'Good Moral Certificate'),
        ('enrollment_psa_birth_file_input', 'PSA Birth Certificate'),
        ('enrollment_photos_2x2_file_input', '2x2 Photos'),
        ('enrollment_entrance_fee_proof_file_input', 'Entrance Fee Proof'),
        ('enrollment_voters_id_file_input', "Voter's ID / Certificate"),
        ('enrollment_cbs_file_input', 'Verified CBS'),
        ('enrollment_brgy_cert_file_input', 'Barangay Certification'),
    ])
)

REGISTRY = {'admission': ADMISSION, 'enrollment': ENROLLMENT, 'uploads': UPLOADS}
SECTIONS = {'admission': ADMISSION_SECTIONS, 'enrollment': ENROLLMENT_SECTIONS, 'uploads': UPLOAD_SECTIONS}
SECTION_PREFIX = 'section:'


def fields(form_key):
    return REGISTRY.get(form_key, [])


def field(form_key, key):
    return next((f for f in fields(form_key) if f.key == key), None)


def seed_rows():
    """(form_key, field_key, visible, required, editable, sort) of the behaviour before this round
    (migration 0024 inserts them with INSERT IGNORE)."""
    out = []
    for form_key in FORM_KEYS:
        for i, (sec, _) in enumerate(SECTIONS[form_key]):
            out.append((form_key, SECTION_PREFIX + sec, 1, 0, 1, i * 100))
        for i, f in enumerate(fields(form_key)):
            out.append((form_key, f.key, 1, 1 if f.required else 0, 1, (i + 1) * 10))
    return out


# ---------------------------------------------------------------------------
# reading the switches
# ---------------------------------------------------------------------------

def _session():
    from website import db
    return db.session


def _rows(form_key):
    """{field_key: row dict} from form_field_settings; {} when the table does not exist yet."""
    from website.schema_guard import table_exists
    if not table_exists('form_field_settings'):
        return {}
    res = _session().execute(text("SELECT field_key, is_visible, is_required, is_editable FROM form_field_settings "
                                  "WHERE form_key = :f"), {'f': form_key}).mappings().all()
    return {r['field_key']: r for r in res}


def effective(form_key):
    """{field_key: {'visible', 'required', 'editable', 'core', 'label', 'names', 'section'}} for one form.

    A section switched off hides its non-core fields. A hidden field is never required."""
    rows = _rows(form_key)
    out = {}
    for f in fields(form_key):
        r = rows.get(f.key)
        sec = rows.get(SECTION_PREFIX + f.section)
        visible = True if r is None else bool(r['is_visible'])
        if sec is not None and not sec['is_visible']:
            visible = False
        if f.core:
            visible = True
        required = f.required if r is None else bool(r['is_required'])
        editable = True if r is None else bool(r['is_editable'])
        out[f.key] = {'visible': visible, 'required': bool(visible and required), 'editable': editable,
                      'core': f.core, 'label': f.label, 'names': list(f.names), 'section': f.section}
    return out


def by_input_name(form_key, eff=None):
    """{input name: switches} - the same switches keyed by the HTML/POST field name."""
    eff = eff or effective(form_key)
    out = {}
    for key, s in eff.items():
        for n in s['names']:
            out[n] = s
    return out


def form_editable(form_key):
    """Is a student allowed to edit an already-submitted form? Default: yes (as before)."""
    key = EDITABLE_KEYS.get(form_key)
    if not key:
        return True
    row = _session().execute(text("SELECT setting_value FROM system_settings WHERE setting_key = :k"),
                             {'k': key}).fetchone()
    return row is None or str(row[0]).strip() != '0'


def enrolled_uploads_allowed():
    """May a student whose application is already 'Enrolled' still upload documents?
    Default: yes (the switch is on until an administrator turns it off)."""
    row = _session().execute(text("SELECT setting_value FROM system_settings WHERE setting_key = :k"),
                             {'k': ENROLLED_UPLOAD_KEY}).fetchone()
    return row is None or str(row[0]).strip() != '0'


def student_upload_allowed(application_status):
    """May a student at this application status add/replace a document on My Documents?"""
    from website import documents as docs
    if application_status in docs.STUDENT_UPLOAD_STATUSES:
        return True
    return application_status == 'Enrolled' and enrolled_uploads_allowed()


# ---------------------------------------------------------------------------
# 2026-12-H (CR-1): one decision for the three switches
# ---------------------------------------------------------------------------

EXTENDED_FLAG = 'h1_student_edit_extended'
SWITCHES = {'admission': ('admission_form_editable', 'Edit Admission Form',
                          'Students may correct an admission form they already submitted.'),
            'enrollment': ('enrollment_form_editable', 'Edit Enrollment Form',
                           'Students may correct the enrollment form (student inventory) they already submitted.'),
            'upload': (ENROLLED_UPLOAD_KEY, 'Upload Files',
                       'Students may add or replace files in My Documents, on the edit pages and the 2x2 photo. '
                       'Files already uploaded stay visible. The required uploads of a NEW application are not affected.')}
CLOSED_STATUSES = ('Rejected', 'Failed', 'Dropped', 'Not Enrolled')
OFF_MESSAGES = {
    'admission': "Editing of submitted admission forms is turned off by the school. Contact the Registrar's Office for changes.",
    'enrollment': "Editing of submitted enrollment forms is turned off by the school. Contact the Registrar's Office for changes.",
    'upload': "Uploading files is turned off by the school. Please see the Registrar's Office."}


def decide(status, switches):
    """Pure rule of the extended switches: {'admission', 'enrollment', 'upload'} for one application status."""
    status = (status or '').strip()
    is_open = bool(status) and status not in CLOSED_STATUSES
    return {'admission': is_open and switches['admission'],
            'enrollment': status in ('Enrolling', 'Enrolled') and switches['enrollment'],     # earlier there is nothing submitted to edit
            'upload': is_open and switches['upload']}


_SWITCH_SQL = text("SELECT setting_key, setting_value FROM system_settings WHERE setting_key IN (%s)"
                   % ', '.join("'%s'" % k for k in [EXTENDED_FLAG] + [v[0] for v in SWITCHES.values()]))          # fixed names only


def _switch_values():
    """(extended?, {action: on?}) with one query per request. A missing row means ON, as before; the flag is OFF by default."""
    from flask import g, has_request_context
    from website.feature_flags import FLAGS
    if has_request_context() and '_student_switches' in g:
        return g._student_switches
    rows = dict(_session().execute(_SWITCH_SQL).fetchall())
    flag = rows.get(EXTENDED_FLAG)
    extended = str(FLAGS[EXTENDED_FLAG][0] if flag is None else flag).strip() == '1'
    out = extended, {a: str(rows.get(v[0]) if rows.get(v[0]) is not None else '1').strip() != '0' for a, v in SWITCHES.items()}
    if has_request_context():
        g._student_switches = out
    return out


def student_permissions(application):
    """{'admission', 'enrollment', 'upload', 'extended'} for one application (dict or model), with one query."""
    status = application.get('application_status') if isinstance(application, dict) else getattr(application, 'application_status', None)
    extended, on = _switch_values()
    if extended:
        return dict(decide(status, on), extended=True)
    from website import documents as docs
    from website.enrollment_status import can_student_edit_application
    return {'admission': can_student_edit_application(status), 'enrollment': status == 'Enrolling',
            'upload': status in docs.STUDENT_UPLOAD_STATUSES or (status == 'Enrolled' and on['upload']), 'extended': False}


def student_can(action, application):
    """May the student do `action` ('admission', 'enrollment' or 'upload') with this application now?"""
    return student_permissions(application)[action]


def refusal(action, application):
    """Why not, for the student."""
    status = (application.get('application_status') or '').strip()
    if status in CLOSED_STATUSES:
        return "This application cannot be edited because its status is '%s'." % status
    if action == 'enrollment' and status not in ('Enrolling', 'Enrolled'):
        return 'This application is not ready for enrollment (Status: %s).' % status
    return OFF_MESSAGES[action]


def sidebar_links():
    """[(key, url, icon, label)] of the edit pages the signed-in student may open now (student sidebar). Empty with the flag off."""
    from flask import g, session, url_for
    if 'student_id' not in session:
        return []
    if not hasattr(g, '_student_edit_links'):
        g._student_edit_links = []
        extended, on = _switch_values()
        if extended:
            a = _session().execute(text("SELECT applicant_id, application_status FROM applicants WHERE student_user_id = :s "
                                        "ORDER BY submitted_at DESC LIMIT 1"), {'s': session['student_id']}).mappings().first()
            can = decide(a['application_status'], on) if a else {}
            if can.get('admission'):
                g._student_edit_links.append(('edit-admission', url_for('auth.edit_application_page', applicant_id=a['applicant_id']),
                                              'ri-edit-2-line', 'Edit Admission Form'))
            if can.get('enrollment'):
                g._student_edit_links.append(('edit-enrollment', url_for('views.enrollment_form_page', applicant_id=a['applicant_id']),
                                              'ri-file-edit-line', 'Edit Enrollment Form'))
    return g._student_edit_links


def switch_panel():
    """For Form Settings: [{'action','label','help','on','by','at'}] with who changed each switch last."""
    _, on = _switch_values()
    out = []
    for action, (key, label, help_) in SWITCHES.items():
        like = {'admission': ('%"form": "admission"%"editing": {%',), 'enrollment': ('%"form": "enrollment"%"editing": {%',),
                'upload': ('%"enrolled_uploads": {%',)}[action][0]
        last = _session().execute(text("SELECT performed_by, performed_role, performed_at FROM enrollment_audit_log WHERE action = 'form_settings' "
                                       "AND (details LIKE :new OR details LIKE :old) ORDER BY id DESC LIMIT 1"),
                                  {'new': '%%"switch": "%s"%%' % action, 'old': like}).first()
        out.append({'action': action, 'label': label, 'help': help_, 'on': on[action],
                    'by': last[0] if last else None, 'role': last[1] if last else None, 'at': last[2] if last else None})
    return out


def set_switch(actor, action, on):
    """Save one of the three switches (audited). Returns True when it changed. Caller commits."""
    from website import db
    from website.models import EnrollmentAuditLog
    from flask import g, has_request_context
    if has_request_context():
        g.pop('_student_switches', None)
    key, label, _ = SWITCHES[action]
    db.session.execute(text("INSERT IGNORE INTO system_settings (setting_key, setting_value) VALUES (:k, '1')"), {'k': key})
    was = str(db.session.execute(text("SELECT setting_value FROM system_settings WHERE setting_key = :k FOR UPDATE"), {'k': key}).scalar()).strip() != '0'
    if was == bool(on):
        return False
    db.session.execute(text("UPDATE system_settings SET setting_value = :v WHERE setting_key = :k"), {'k': key, 'v': '1' if on else '0'})
    db.session.add(EnrollmentAuditLog(action='form_settings', details=json.dumps({'switch': action, 'label': label, 'before': was, 'after': bool(on)}),
                                      performed_by=actor.name, performed_role=actor.role, performed_at=datetime.now()))
    db.session.flush()
    return True


NEW_STUDENT_ONLY_UPLOADS = ('shs_diploma_file_input', 'shs_card_file_input', 'birth_certificate_file_input',
                            'pwd_id_file_input')


def client_payload(form_key, extra_forms=(), only=None):
    """JSON for static/js/form_settings.js: {name: {v, r, e, g, keep}} for every switchable input
    name of the form(s). `only`: limit to these input names (e.g. the uploads one page has).
    keep = the page itself decides 'required' (new vs existing student, PWD answer)."""
    data = {}
    for fk in (form_key,) + tuple(extra_forms):
        eff = effective(fk)
        for key, s in eff.items():
            for name in s['names']:
                if only is not None and name not in only:
                    continue
                keep = fk == 'uploads' and name in NEW_STUDENT_ONLY_UPLOADS and s['required']
                data[name] = {'v': s['visible'], 'r': s['required'], 'e': s['editable'], 'g': fk + ':' + key,
                              'keep': keep}
    return json.dumps(data)


# ---------------------------------------------------------------------------
# server-side use in the submit routes
# ---------------------------------------------------------------------------

def admission_value(eff_by_name, name, posted, column_not_null=None):
    """What a NEW application stores for one text field: the posted value, or - when the field is
    hidden - the safe default for a NOT NULL column (else None). Hidden fields ignore the POST."""
    s = eff_by_name.get(name)
    if s is None or s['visible']:
        return posted
    f = next((x for x in fields('admission') if name in x.names), None)
    if f is not None and f.not_null is not None:
        return f.not_null
    return None if column_not_null is None else column_not_null


def is_required(eff_by_name, name, default):
    s = eff_by_name.get(name)
    return default if s is None else s['required']


def is_visible(eff_by_name, name):
    s = eff_by_name.get(name)
    return True if s is None else s['visible']


def accepts_edit(eff_by_name, name):
    """May a student's EDIT of an existing form change this field? Not when hidden or locked."""
    s = eff_by_name.get(name)
    return True if s is None else (s['visible'] and s['editable'])


def upload_required(name, is_new_student, default):
    """Is this upload required? Hidden uploads never are; admission documents stay optional for
    existing students (rule of the 2026-11 audit)."""
    s = effective('uploads').get(name)
    if s is None:
        return default
    if not s['visible']:
        return False
    if name in ('shs_diploma_file_input', 'shs_card_file_input', 'birth_certificate_file_input'):
        return s['required'] and is_new_student
    return s['required']


# ---------------------------------------------------------------------------
# saving (admin page)
# ---------------------------------------------------------------------------

def save(actor, form_key, posted, editable=None):
    """Save the switches of one form from the settings page. `posted` is
    {field_key: {'visible': bool, 'required': bool, 'editable': bool}}. Audited (before/after) in
    enrollment_audit_log; core fields stay visible. Caller commits."""
    from website import db
    from website.models import EnrollmentAuditLog, FormFieldSetting
    if form_key not in FORM_KEYS:
        raise ValueError('Unknown form.')
    known = {f.key: f for f in fields(form_key)}
    known.update({SECTION_PREFIX + s: None for s, _ in SECTIONS[form_key]})
    before = {r.field_key: (r.is_visible, r.is_required, r.is_editable)
              for r in FormFieldSetting.query.filter_by(form_key=form_key).all()}
    changes = []
    for key, sw in posted.items():
        if key not in known:
            continue
        f = known[key]
        visible = True if (f is not None and f.core) else bool(sw.get('visible'))
        may_edit = bool(sw.get('editable', True))     # 2026-12-H: was named `editable` and overwrote the form's own switch below
        row = FormFieldSetting.query.filter_by(form_key=form_key, field_key=key).first()
        default = (True, bool(f.required) if f is not None else False, True)
        old = before.get(key, default)
        # A hidden field is never required (effective() ignores the flag) but the stored flag is
        # kept, so showing the field again restores exactly the earlier behaviour.
        required = (bool(sw.get('required')) if visible else bool(old[1])) and f is not None
        new = (visible, required, may_edit)
        if tuple(bool(x) for x in old) == new and row is not None:
            continue
        if row is None:
            row = FormFieldSetting(form_key=form_key, field_key=key, sort_order=0)
            db.session.add(row)
        row.is_visible, row.is_required, row.is_editable = new
        row.updated_by, row.updated_at = actor.name, datetime.now()
        if tuple(bool(x) for x in old) != new:
            changes.append({'field': key, 'before': dict(zip(('visible', 'required', 'editable'), map(bool, old))),
                            'after': dict(zip(('visible', 'required', 'editable'), new))})
    edit_change = None
    if editable is not None and form_key in EDITABLE_KEYS:
        was = form_editable(form_key)
        if bool(editable) != was:
            db.session.execute(text("INSERT INTO system_settings (setting_key, setting_value) VALUES (:k, :v) "
                                    "ON DUPLICATE KEY UPDATE setting_value = VALUES(setting_value)"),
                               {'k': EDITABLE_KEYS[form_key], 'v': '1' if editable else '0'})
            edit_change = {'before': was, 'after': bool(editable)}
    if changes or edit_change:
        db.session.add(EnrollmentAuditLog(action='form_settings', details=json.dumps(
            {'form': form_key, 'fields': changes, 'editing': edit_change}, ensure_ascii=False),
            performed_by=actor.name, performed_role=actor.role, performed_at=datetime.now()))
    db.session.flush()
    return changes, edit_change


def set_enrolled_uploads(actor, allowed):
    """Save the 'enrolled students may upload documents' switch. Returns the before/after
    change, or None when nothing changed. Audited like the other form settings; caller commits."""
    from website import db
    from website.models import EnrollmentAuditLog
    was = enrolled_uploads_allowed()
    allowed = bool(allowed)
    if allowed == was:
        return None
    db.session.execute(text("INSERT INTO system_settings (setting_key, setting_value) VALUES (:k, :v) "
                            "ON DUPLICATE KEY UPDATE setting_value = VALUES(setting_value)"),
                       {'k': ENROLLED_UPLOAD_KEY, 'v': '1' if allowed else '0'})
    db.session.add(EnrollmentAuditLog(action='form_settings', details=json.dumps(
        {'form': DOCUMENTS_TAB, 'enrolled_uploads': {'before': was, 'after': allowed}}, ensure_ascii=False),
        performed_by=actor.name, performed_role=actor.role, performed_at=datetime.now()))
    db.session.flush()
    return {'before': was, 'after': allowed}
