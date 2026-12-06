"""F2 (2026-12-D): Irregular Students Masterlist.

Every student whose registration form of the chosen term (default: the active term) is
classified Irregular - finalized or draft (filter). Always read LIVE from applicants / sections /
registration forms, so a name, Student ID or section change (F3, F4) shows at once.
"""

from decimal import Decimal

from sqlalchemy import text

from website import db
from website.curriculum.service import term_order  # noqa: F401
from website.registration.back_subjects import line_kind

STATUSES = (('', 'Draft and finalized'), ('finalized', 'Finalized'), ('draft', 'Draft'))
YEAR_LABELS = {1: '1st Year', 2: '2nd Year', 3: '3rd Year', 4: '4th Year', 5: '5th Year'}


def _q(sql, **p):
    return db.session.execute(text(sql), p)


def rows(term_id, program_id='', year_level='', section_id='', status='', search=''):
    if not term_id:
        return []
    sql = ("SELECT f.id AS form_id, f.status, f.classification_reason, f.total_units, f.year_level, f.semester, "
           "f.section_id, f.program_id, a.applicant_id, a.student_user_id, a.first_name, a.middle_name, a.last_name, "
           "a.old_student_id, a.control_number, p.program_code, p.title AS program_title, s.section_name "
           "FROM registration_forms f JOIN applicants a ON a.applicant_id = f.applicant_id "
           "LEFT JOIN programs p ON p.program_id = f.program_id LEFT JOIN sections s ON s.id = f.section_id "
           "WHERE f.academic_term_id = :t AND f.classification = 'Irregular' AND f.status <> 'cancelled'")
    params = {'t': int(term_id)}
    if program_id:
        sql += " AND f.program_id = :p"
        params['p'] = program_id
    if year_level:
        try:
            params['y'] = int(year_level)
            sql += " AND f.year_level = :y"
        except (TypeError, ValueError):
            pass
    if section_id:
        try:
            params['s'] = int(section_id)
            sql += " AND f.section_id = :s"
        except (TypeError, ValueError):
            pass
    if status in ('draft', 'finalized'):
        sql += " AND f.status = :st"
        params['st'] = status
    q = (search or '').strip()
    if q:
        sql += (" AND (a.old_student_id LIKE :q OR a.control_number LIKE :q OR a.last_name LIKE :q OR a.first_name LIKE :q "
                "OR CONCAT(a.last_name, ', ', a.first_name) LIKE :q OR CONCAT(a.first_name, ' ', a.last_name) LIKE :q)")
        params['q'] = '%' + q.replace('\\', '\\\\').replace('%', r'\%').replace('_', r'\_') + '%'
    sql += " ORDER BY p.program_code, f.year_level, a.last_name, a.first_name"
    forms = [dict(r) for r in _q(sql, **params).mappings()]
    if not forms:
        return []
    ids = [f['form_id'] for f in forms]
    lines = {}
    from sqlalchemy import bindparam
    stmt = text("SELECT l.registration_form_id, l.subject_code, l.description, l.units, l.year_level, l.semester, l.source, "
                "s.section_name, p.program_code FROM registration_form_subjects l LEFT JOIN sections s ON s.id = l.section_id "
                "LEFT JOIN programs p ON p.program_id = s.program_id WHERE l.registration_form_id IN :ids "
                "ORDER BY l.year_level, l.semester, l.id").bindparams(bindparam('ids', expanding=True))
    for ln in db.session.execute(stmt, {'ids': ids}).mappings():
        lines.setdefault(ln['registration_form_id'], []).append(dict(ln))
    out = []
    for f in forms:
        subs = []
        for ln in lines.get(f['form_id'], []):
            # 2026-12-E (CR-3b): the shared definition (also used by the voucher and the SOA)
            kind = line_kind(ln['source'], ln['year_level'], ln['semester'], f['year_level'], f['semester'])
            sec = ('%s %s' % (ln['program_code'] or '', ln['section_name'])).strip() if ln['section_name'] else 'No section'
            subs.append({'code': ln['subject_code'], 'units': ln['units'], 'section': sec, 'kind': kind,
                         'description': ln['description']})
        f['subjects'] = subs
        f['year_label'] = YEAR_LABELS.get(f['year_level'], str(f['year_level']))
        f['home_section'] = ('%s %s' % (f['program_code'] or '', f['section_name'])).strip() if f['section_name'] else ''
        f['student_number'] = f['old_student_id'] or f['control_number'] or ''
        f['full_name'] = ('%s, %s %s' % (f['last_name'], f['first_name'], f['middle_name'] or '')).strip()
        f['units'] = Decimal(str(f['total_units'] or 0))
        out.append(f)
    return out


def options(term_id):
    progs = [dict(r) for r in _q("SELECT program_id, program_code, title FROM programs ORDER BY program_code, title").mappings()]
    secs = [dict(r) for r in _q("SELECT s.id, s.section_name, s.year_level, p.program_code FROM sections s "
                                "LEFT JOIN programs p ON p.program_id = s.program_id ORDER BY p.program_code, s.year_level, "
                                "s.section_name").mappings()]
    terms = [dict(r) for r in _q("SELECT id, year_name, semester, is_active FROM academic_terms "
                                 "ORDER BY year_name DESC, semester DESC").mappings()]
    return {'programs': progs, 'sections': secs, 'terms': terms, 'years': YEAR_LABELS, 'statuses': STATUSES}


def to_xlsx(data, term_label, filters_label):
    """openpyxl workbook bytes with the same columns as the screen."""
    import io
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font
    wb = Workbook()
    ws = wb.active
    ws.title = 'Irregular Students'
    ws.append(['PADRE GARCIA POLYTECHNIC COLLEGE'])
    ws.append(['Irregular Students Masterlist - %s' % term_label])
    ws.append([filters_label])
    ws.append([])
    head = ['#', 'Student ID', 'Full Name', 'Program', 'Year Level', 'Home Section', 'Units', 'Subjects (section)',
            'Classification Reason', 'Reg Form']
    ws.append(head)
    for c in ws[5]:
        c.font = Font(bold=True)
    ws['A1'].font = Font(bold=True, size=13)
    for i, r in enumerate(data, 1):
        subs = '\n'.join('%s%s (%s)' % (s['code'], ' [BACK]' if s['kind'] == 'back' else (' [ADVANCED]' if s['kind'] == 'advanced' else ''),
                                       s['section']) for s in r['subjects'])
        ws.append([i, r['student_number'], r['full_name'], r['program_code'] or r['program_title'], r['year_label'],
                   r['home_section'], float(r['units']), subs, r['classification_reason'] or '', r['status'].title()])
        ws.cell(row=ws.max_row, column=8).alignment = Alignment(wrap_text=True, vertical='top')
    for col, w in zip('ABCDEFGHIJ', (5, 14, 32, 12, 10, 14, 7, 46, 46, 11)):
        ws.column_dimensions[col].width = w
    ws.append([])
    ws.append(['', 'Total irregular students: %d' % len(data)])
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()
