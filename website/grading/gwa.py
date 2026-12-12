"""2026-12: the GWA consolidation of a term, as the colleges keep it (BSMA_CONSOLIDATION_GWA.xlsx).

One sheet per program and year level ("BSMA_1ST YEAR"), and one per program for its irregular students ("BSMA IRREG"):

    COLLEGE OF COMPUTING, BUSINESS, AND ADMINISTRATION
    Bachelor of Science in Management Accounting
    1ST SEMESTER A.Y 2026-2027
    No. | Name | Section | GE 101 | GE 102 | ... | GWA | STATUS
                  units  |   3    |   3    | ...
    1   | ABANILLA, JULLIUS J. | 1A | 2.00 | 2.50 | ... | 1.90 | 42

The grades are the final grade points of the teachers' class records of the term (grades + grade_terms). By default only
SUBMITTED classes count; with drafts=True the saved grades of classes still in draft count too.

    GWA     = sum(grade point x units) / sum(units), over the student's subjects of the term, only when every one of them
              has a grade (the school's file divides by a fixed total, so a missing grade gave a better GWA);
    STATUS  = the rank in the sheet: 1 = the lowest GWA, equal GWAs share a rank (as the file's formula counts), only
              for students with a complete GWA;
    DRP     = a dropped student (application status Dropped): DRP in every subject, no GWA, no rank.

A student is irregular when the registrar classified the finalized registration form of the term Irregular, or when a
class of the student is of another section than the student's own (back subject, subject of another program).
"""

from collections import defaultdict

from sqlalchemy import bindparam, text

from website import db

COLLEGES = {'CCBA': 'COLLEGE OF COMPUTING, BUSINESS, AND ADMINISTRATION', 'COC': 'COLLEGE OF CRIMINOLOGY'}
DROPPED = 'Dropped'
DRP = 'DRP'
IRREG = 'IRREG'


def _q(sql, expanding=(), **params):
    stmt = text(sql)
    if expanding:
        stmt = stmt.bindparams(*(bindparam(n, expanding=True) for n in expanding))
    return db.session.execute(stmt, params).mappings().all()


def college_of(program_code):
    from website.faculty.permissions import DEPARTMENT_PROGRAMS
    code = (program_code or '').upper()
    return next((COLLEGES.get(d, d) for d, codes in DEPARTMENT_PROGRAMS.items() if code in codes), '')


def term_title(term):
    sem = (term.semester or '').upper()
    return '%s A.Y %s' % (sem, term.year_name) if sem else 'A.Y %s' % term.year_name


def _year_word(year_level):
    """'1st Year' / 1 -> '1ST YEAR'."""
    y = str(year_level or '').strip()
    if y.isdigit():
        y = {'1': '1st', '2': '2nd', '3': '3rd'}.get(y, y + 'th') + ' Year'
    return y.upper()


def _name(r):
    middle = (r['middle_name'] or '').strip()
    return '%s, %s%s' % ((r['last_name'] or '').strip().upper(), (r['first_name'] or '').strip().upper(),
                         (' %s.' % middle[0].upper()) if middle else '')


def _units(v):
    return float(v) if v is not None else 3.0


def build(term, programs=None, drafts=False):
    """[sheet] of the term. programs: set of upper-case program codes to keep (None = all; empty = none).
    sheet = {'key', 'title', 'college', 'program', 'program_code', 'year', 'irregular', 'term',
             'subjects': [{'id', 'code', 'units'}], 'rows': [{'no', 'name', 'section', 'grades': {subject id: value},
             'gwa', 'rank', 'dropped', 'complete'}], 'drafts': drafts}"""
    if term is None or getattr(term, 'id', None) is None or (programs is not None and not programs):
        return []
    rows = _q("""
        SELECT gt.student_id, gt.subject_id, gt.faculty_id, gt.section_id AS class_section, g.final_grade_point,
               s.subject_code, s.units,
               (SELECT cs.status FROM faculty_assignments fa JOIN class_submissions cs
                       ON cs.faculty_assignment_id = fa.id AND cs.academic_term_id = gt.academic_term_id
                 WHERE fa.faculty_id = gt.faculty_id AND fa.subject_id = gt.subject_id
                   AND (gt.section_id IS NULL OR fa.section_id = gt.section_id)
                 ORDER BY cs.status = 'submitted' DESC LIMIT 1) AS class_status
          FROM grade_terms gt JOIN grades g ON g.id = gt.grade_id JOIN subjects s ON s.id = gt.subject_id
         WHERE gt.academic_term_id = :t""", t=term.id)
    if not rows:
        return []
    students = {r['student_id'] for r in rows}
    people = {r['applicant_id']: r for r in _q("""
        SELECT a.applicant_id, a.last_name, a.first_name, a.middle_name, a.application_status, a.section_id,
               f.classification, f.section_id AS form_section
          FROM applicants a
          LEFT JOIN registration_forms f ON f.applicant_id = a.applicant_id AND f.academic_term_id = :t AND f.status = 'finalized'
         WHERE a.applicant_id IN :ids""", expanding=('ids',), t=term.id, ids=list(students))}
    section_ids = {r['class_section'] for r in rows if r['class_section']} | {
        p['form_section'] or p['section_id'] for p in people.values() if p['form_section'] or p['section_id']}
    sections = {r['id']: r for r in _q("""
        SELECT s.id, s.section_name, s.year_level, p.program_code, p.title, sc.curriculum_version_id
          FROM sections s JOIN programs p ON p.program_id = s.program_id
          LEFT JOIN section_curricula sc ON sc.section_id = s.id
         WHERE s.id IN :ids""", expanding=('ids',), ids=list(section_ids) or [0])}
    # the curriculum's order and units of the subjects
    versions = {s['curriculum_version_id'] for s in sections.values() if s['curriculum_version_id']}
    order = {}
    if versions:
        for r in _q("""SELECT curriculum_version_id v, subject_id, sort_order, year_level, semester, subject_code, units
                         FROM curriculum_subjects WHERE curriculum_version_id IN :v AND subject_id IS NOT NULL""",
                    expanding=('v',), v=list(versions)):
            order[(r['v'], r['subject_id'])] = r

    by_student = defaultdict(list)
    for r in rows:
        by_student[r['student_id']].append(r)
    sheets = {}
    for sid, mine in by_student.items():
        p = people.get(sid)
        if p is None:
            continue
        home = sections.get(p['form_section'] or p['section_id'])
        irregular = (p['classification'] == 'Irregular' or home is None
                     or any(r['class_section'] and r['class_section'] != home['id'] for r in mine))
        place = home or sections.get(next((r['class_section'] for r in mine if r['class_section']), None))
        if place is None:
            continue
        code = (place['program_code'] or '').upper()
        if programs is not None and code not in programs:
            continue
        year = _year_word(place['year_level'])
        key = (code, IRREG) if irregular else (code, year)
        sheet = sheets.get(key)
        if sheet is None:
            sheet = sheets[key] = {'key': key, 'title': ('%s %s' % (code, IRREG)) if irregular else '%s_%s' % (code, year),
                                   'college': college_of(code), 'program': place['title'], 'program_code': code,
                                   'year': None if irregular else year, 'irregular': irregular, 'term': term_title(term),
                                   'subjects': {}, 'rows': [], 'drafts': drafts}
        version = (home or place)['curriculum_version_id']
        dropped = p['application_status'] == DROPPED
        grades, units = {}, {}
        for r in mine:
            cur = order.get((version, r['subject_id']))
            subj = sheet['subjects'].setdefault(r['subject_id'], {
                'id': r['subject_id'], 'code': (cur['subject_code'] if cur else r['subject_code']),
                'units': _units(cur['units'] if cur else r['units']),
                'sort': (cur['year_level'], cur['semester'], cur['sort_order'], '') if cur else (99, 9, 0, r['subject_code'] or '')})
            units[r['subject_id']] = subj['units']
            counts = r['class_status'] == 'submitted' or drafts
            grades[r['subject_id']] = DRP if dropped else (r['final_grade_point'] if counts else None)
        complete = not dropped and all(isinstance(v, (int, float)) for v in grades.values())
        total = sum(units[s] for s in grades)
        gwa = (sum(grades[s] * units[s] for s in grades) / total) if complete and total else None
        sheet['rows'].append({'name': _name(p), 'section': home['section_name'] if home else '', 'grades': grades,
                              'section_id': home['id'] if home else None,
                              'section_label': ('%s %s' % (home['program_code'], home['section_name'])) if home else '',
                              'year_level': _year_word(home['year_level']) if home else year,
                              'gwa': gwa, 'rank': None, 'dropped': dropped, 'complete': complete,
                              'sort': ((p['last_name'] or '').upper(), (p['first_name'] or '').upper(), sid)})
    out = []
    for key in sorted(sheets, key=lambda k: (k[0], k[1] == IRREG, k[1])):
        sheet = sheets[key]
        sheet['subjects'] = sorted(sheet['subjects'].values(), key=lambda s: (s['sort'], s['code']))
        sheet['rows'].sort(key=lambda r: r['sort'])
        ranked = [round(r['gwa'], 10) for r in sheet['rows'] if r['gwa'] is not None]
        for i, r in enumerate(sheet['rows'], 1):
            r['no'] = i
            if r['gwa'] is not None:
                r['rank'] = 1 + sum(1 for g in ranked if g < round(r['gwa'], 10))
        out.append(sheet)
    return out


# ---------------------------------------------------------------------------
# Excel
# ---------------------------------------------------------------------------

def workbook(sheets, term, summary=''):
    """The consolidation as an openpyxl workbook, laid out like the colleges' file."""
    from openpyxl import Workbook
    from openpyxl.formatting.rule import CellIsRule
    from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
    from openpyxl.utils import get_column_letter
    from website.grading.sheet import _clean
    wb = Workbook()
    wb.remove(wb.active)
    bold, center = Font(name='Calibri', size=11, bold=True), Alignment(horizontal='center', vertical='center', wrap_text=True)
    thin = Side(style='thin', color='999999')
    box = Border(left=thin, right=thin, top=thin, bottom=thin)
    red = PatternFill('solid', fgColor='FFC7CE')
    if not sheets:
        ws = wb.create_sheet('GWA')
        ws['A1'] = 'No grades for %s.' % term_title(term)
        return wb
    used = set()
    for sheet in sheets:
        title = sheet['title'][:31]
        while title in used:
            title = title[:29] + '_' + str(len(used))
        used.add(title)
        ws = wb.create_sheet(title)
        subjects = sheet['subjects']
        n = len(subjects)
        last = get_column_letter(3 + n + 2)
        first_s, last_s = get_column_letter(4), get_column_letter(3 + n)
        gwa_col, status_col = 4 + n, 5 + n
        extra = [x for x in (summary or '').split(' · ') if x and not x.startswith('Program:') and x != 'Draft grades included']
        for r, value in enumerate((sheet['college'], sheet['program'],
                                   sheet['term'] + ''.join(' · ' + x for x in extra)
                                   + (' (draft grades included)' if sheet['drafts'] else '')), 1):
            ws.cell(row=r, column=1, value=_clean(value or '')).font = bold
            ws.cell(row=r, column=1).alignment = center
            ws.merge_cells('A%d:%s%d' % (r, last, r))
        heads = ['No.', 'Name', 'Section'] + [s['code'] for s in subjects] + ['GWA', 'STATUS']
        for c, h in enumerate(heads, 1):
            cell = ws.cell(row=4, column=c, value=_clean(h))
            cell.font, cell.alignment, cell.border = bold, center, box
        ws.cell(row=5, column=3, value='units').alignment = center
        for i, s in enumerate(subjects):
            cell = ws.cell(row=5, column=4 + i, value=s['units'] if s['units'] != int(s['units']) else int(s['units']))
            cell.alignment, cell.border = center, box
        for k, row in enumerate(sheet['rows']):
            r = 6 + k
            ws.cell(row=r, column=1, value=row['no']).alignment = center
            ws.cell(row=r, column=2, value=_clean(row['name']))
            ws.cell(row=r, column=3, value=_clean(row['section'])).alignment = center
            for i, s in enumerate(subjects):
                v = row['grades'].get(s['id'], '')
                cell = ws.cell(row=r, column=4 + i, value=None if v in ('', None) else v)
                cell.number_format, cell.alignment = '0.00', center
            if row['gwa'] is not None:
                # complete rows: the GWA as a formula over the student's own subjects (an empty cell = not taken)
                taken = [get_column_letter(4 + i) for i, s in enumerate(subjects) if s['id'] in row['grades']]
                if len(taken) == n:
                    f = '=SUMPRODUCT(%s%d:%s%d,%s$5:%s$5)/SUM(%s$5:%s$5)' % (first_s, r, last_s, r, first_s, last_s, first_s, last_s)
                else:
                    f = '=(%s)/(%s)' % ('+'.join('%s%d*%s$5' % (c, r, c) for c in taken), '+'.join('%s$5' % c for c in taken))
                ws.cell(row=r, column=gwa_col, value=f)
            ws.cell(row=r, column=gwa_col).number_format = '0.00'
            ws.cell(row=r, column=gwa_col).alignment = center
            ws.cell(row=r, column=status_col, value=row['rank']).alignment = center
            for c in range(1, status_col + 1):
                ws.cell(row=r, column=c).border = box
        end = 5 + max(len(sheet['rows']), 1)
        if n:
            ws.conditional_formatting.add('%s6:%s%d' % (first_s, get_column_letter(gwa_col), end),
                                          CellIsRule(operator='equal', formula=['5'], fill=red))
        ws.column_dimensions['A'].width = 5
        ws.column_dimensions['B'].width = 34
        ws.column_dimensions['C'].width = 9
        for c in range(4, status_col + 1):
            ws.column_dimensions[get_column_letter(c)].width = 10
        ws.freeze_panes = 'D6'
        ws.page_setup.orientation = 'landscape'
        ws.page_setup.fitToWidth, ws.page_setup.fitToHeight = 1, 0
        ws.sheet_properties.pageSetUpPr.fitToPage = True
        ws.print_title_rows = '4:5'
    return wb


def file_name(term, programs=None):
    who = '_'.join(sorted(programs)) if programs else 'ALL'
    return ('GWA_CONSOLIDATION_%s_%s_%s.xlsx' % (who, term.year_name, term.semester)).replace(' ', '_')


# ---------------------------------------------------------------------------
# the page and the export (both portals)
# ---------------------------------------------------------------------------

def page_data(args, scope, default_term):
    """(context for _gwa_tables.html, the sheets). scope: None = every program, else the program codes the user holds."""
    from website.models import AcademicTerm, Program
    from website.terms import order_key
    terms = sorted(AcademicTerm.query.all(), key=lambda t: order_key(t.year_name, t.semester) or (0, 0), reverse=True)
    tid = args.get('term_id', type=int)
    term = next((t for t in terms if t.id == tid), None) or (
        default_term if getattr(default_term, 'id', None) else next((t for t in terms if t.is_active), terms[0] if terms else None))
    codes = sorted({(c or '').upper() for (c,) in db.session.query(Program.program_code).all() if c})
    allowed = codes if scope is None else [c for c in codes if c in scope]
    wanted = (args.get('program') or '').strip().upper()
    if len(allowed) == 1:
        wanted = allowed[0]
    if wanted not in allowed:
        wanted = ''
    programs = {wanted} if wanted else (None if scope is None else set(allowed))
    drafts = args.get('drafts') == '1'
    sheets = build(term, programs, drafts)
    years, sections = options(sheets)
    f = {'program': wanted, 'drafts': drafts, 'year': (args.get('year') or '').strip().upper(),
         'section': args.get('section', type=int), 'kind': (args.get('kind') or '').strip().lower()}
    if f['year'] not in years:
        f['year'] = ''
    if f['section'] not in {sid for sid, _ in sections}:
        f['section'] = None
    if f['kind'] not in ('regular', 'irregular'):
        f['kind'] = ''
    sheets = narrow(sheets, f['year'], f['section'], f['kind'])
    ctx = {'sheets': sheets, 'term': term, 'terms': terms, 'programs': allowed, 'limited': scope is not None,
           'years': years, 'sections': sections, 'f': f, 'summary': summary(f, sections)}
    return ctx, programs


YEAR_ORDER = ('1ST YEAR', '2ND YEAR', '3RD YEAR', '4TH YEAR', '5TH YEAR')


def options(sheets):
    """(years, [(section id, 'BSMA 1A')]) found in the sheets: what the Year and Section filters offer."""
    years = {r['year_level'] for s in sheets for r in s['rows'] if r['year_level']}
    sections = {r['section_id']: r['section_label'] for s in sheets for r in s['rows'] if r['section_id']}
    order = lambda y: (YEAR_ORDER.index(y) if y in YEAR_ORDER else 99, y)
    return sorted(years, key=order), sorted(sections.items(), key=lambda kv: kv[1])


def narrow(sheets, year='', section=None, kind=''):
    """The sheets with only the rows of a year level / section / regular or irregular students. The rank stays the rank in
    the whole sheet (the program and year level, or the program's irregular students); the row numbers start again at 1."""
    out = []
    for s in sheets:
        if (kind == 'regular' and s['irregular']) or (kind == 'irregular' and not s['irregular']):
            continue
        rows = [r for r in s['rows'] if (not year or r['year_level'] == year) and (not section or r['section_id'] == section)]
        if not rows:
            continue
        if len(rows) != len(s['rows']):
            rows = [dict(r, no=i) for i, r in enumerate(rows, 1)]
            used = {sid for r in rows for sid in r['grades']}
            s = dict(s, rows=rows, subjects=[x for x in s['subjects'] if x['id'] in used])
        out.append(s)
    return out


def summary(f, sections):
    """'Program: BSMA · Year: 1ST YEAR · Section: BSMA 1A · Irregular students': what the printout and the file show."""
    parts = []
    if f.get('program'):
        parts.append('Program: %s' % f['program'])
    if f.get('year'):
        parts.append('Year: %s' % f['year'])
    if f.get('section'):
        parts.append('Section: %s' % dict(sections).get(f['section'], ''))
    if f.get('kind'):
        parts.append('Regular students' if f['kind'] == 'regular' else 'Irregular students')
    if f.get('drafts'):
        parts.append('Draft grades included')
    return ' · '.join(parts)


def export_response(sheets, term, programs, summary=''):
    import io
    from flask import send_file
    out = io.BytesIO()
    workbook(sheets, term, summary).save(out)
    out.seek(0)
    return send_file(out, as_attachment=True, download_name=file_name(term, programs) if term else 'GWA_CONSOLIDATION.xlsx',
                     mimetype='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')
