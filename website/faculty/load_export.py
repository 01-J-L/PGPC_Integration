"""The "Summary of Faculty Loading" sheet of a teacher, built from the database.

Used by the Word export (python-docx), the print page (Save as PDF from the browser) and the
"Other assignments" list of the per-faculty schedule page. Units come from the section's curriculum,
hours from the meeting times; consultation hours, the advising class and assignments without a class
come from faculty_duties.
"""

import io
from collections import OrderedDict
from datetime import datetime

DAY_ORDER = ['Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday', 'Sunday']
DAY_ABBR = {d: d[:3].upper() for d in DAY_ORDER}
SIGN_KEYS = {'chair': 'loading_sign_chair', 'dean': 'loading_sign_dean', 'vpaa': 'loading_sign_vpaa'}


def clock(t):
    """7:30 / 1:30, as the sheets write it (no AM/PM)."""
    return '%d:%02d' % ((t.hour % 12) or 12, t.minute) if t else ''


def span(start, end):
    return '%s – %s' % (clock(start), clock(end)) if start and end else ''


def number(value):
    if value is None or value == '':
        return ''
    value = float(value)
    return str(int(value)) if value == int(value) else ('%.1f' % value)


def _days(text):
    days = [d for d in (text or '').split('/') if d]
    return sorted(days, key=lambda d: DAY_ORDER.index(d) if d in DAY_ORDER else 9)


def term_label(school_year, semester):
    return '%s A.Y. %s' % ({1: '1st Sem.', 2: '2nd Sem.', 3: 'Summer'}.get(int(semester), 'Sem. %s' % semester), school_year)


def duties_for(user_id, school_year, semester):
    """Rows for the 'Other assignments' list of the schedule page."""
    from website.models import FacultyDuty
    rows = []
    for d in (FacultyDuty.query.filter_by(user_id=user_id, school_year=school_year, semester=semester)
              .order_by(FacultyDuty.kind, FacultyDuty.id).all()):
        label = {'consultation': 'Consultation', 'advising': 'Advising', 'assignment': 'Assignment'}.get(d.kind, d.kind)
        when = ' / '.join(DAY_ABBR.get(x, x) for x in _days(d.days))
        if d.time_start and d.time_end:
            when = ('%s %s' % (when, span(d.time_start, d.time_end))).strip()
        rows.append({'label': label, 'title': d.title or '', 'when': when, 'section': d.section,
                     'units': number(d.units)})
    return rows


class _Units:
    """Units of a subject in a section's curriculum, then in the old subject list."""

    def __init__(self):
        from website.faculty import scheduling
        self.scheduling = scheduling
        self.sections = scheduling.sections_by_label()
        self.cache = {}

    def __call__(self, code, section_label):
        from website.curriculum.service import normalize_code
        from website.models import CurriculumSubject, Program
        key = (normalize_code(code), (section_label or '').upper())
        if key in self.cache:
            return self.cache[key]
        units, section = None, self.sections.get(key[1])
        program_id = section.program_id if section else None
        if program_id is None:
            words = key[1].split()
            program = Program.query.filter_by(program_code=words[0]).first() if words else None
            program_id = program.id if program else None
        if program_id is not None:
            version = self.scheduling.get_section_version(section, program_id)
            subject = (CurriculumSubject.query.filter_by(curriculum_version_id=version.id, code_key=key[0]).first()
                       if version is not None else None)
            if subject is not None and subject.units is not None:
                units = float(subject.units)
            else:
                course = self.scheduling.find_course(program_id, code)
                units = course.units if course is not None else None
        self.cache[key] = units
        return units


def workload(school_year, semester, user_ids=None, codes=None, assignments=True, units=None):
    """{user id: {'classes': n, 'units': x}} for a term: the totals of the Summary of Faculty Loading.

    Published classes only. A class (subject + section) counts once however many meetings (LEC / LAB) it has;
    its units come from the section's curriculum. `codes`: only classes of these program codes. `assignments`:
    add the units of assignments without a class (e.g. OIC Program Chair).
    """
    from website.faculty import scheduling
    from website.models import FacultyDuty, TeachingLoad
    units = units or _Units()
    codes = [c.upper() for c in codes] if codes is not None else None

    def wanted(label):
        label = (label or '').strip().upper()
        return codes is None or any(label == c or label.startswith(c + ' ') for c in codes)

    ids = scheduling.load_ids_for_semester(semester)
    q = TeachingLoad.query.filter(TeachingLoad.school_year == school_year, TeachingLoad.is_published == True,
                                  TeachingLoad.id.in_(ids or [0]))
    if user_ids is not None:
        q = q.filter(TeachingLoad.user_id.in_(list(user_ids) or [0]))
    classes = {}
    for load in q.all():
        if wanted(load.section):
            key = ((load.course_code or '').upper().replace(' ', ''), (load.section or '').upper())
            classes.setdefault(load.user_id, {}).setdefault(key, units(load.course_code, load.section) or 0)
    out = {uid: {'classes': len(c), 'units': float(sum(c.values()))} for uid, c in classes.items()}
    if assignments:
        dq = FacultyDuty.query.filter_by(school_year=school_year, semester=semester, kind=FacultyDuty.ASSIGNMENT)
        if user_ids is not None:
            dq = dq.filter(FacultyDuty.user_id.in_(list(user_ids) or [0]))
        for duty in dq.all():
            if duty.units:
                row = out.setdefault(duty.user_id, {'classes': 0, 'units': 0.0})
                row['units'] += float(duty.units)
    for row in out.values():
        row['units'] = int(row['units']) if row['units'].is_integer() else round(row['units'], 1)
    return out


def sheet_for(user, school_year, semester, units=None):
    """{'name', 'advising', 'rows': [...], 'total_units', 'total_hours'}: one page of the export."""
    from website.faculty import scheduling
    from website.models import FacultyDuty, TeachingLoad
    units = units or _Units()
    ids = scheduling.load_ids_for_semester(semester)
    loads = (TeachingLoad.query.filter(TeachingLoad.user_id == user.id, TeachingLoad.school_year == school_year,
                                       TeachingLoad.id.in_(ids or [0])).all())
    order = lambda l: (DAY_ORDER.index(l.day) if l.day in DAY_ORDER else 9, l.time_start)
    groups = OrderedDict()
    for load in sorted(loads, key=order):
        groups.setdefault(((load.course_code or '').upper().replace(' ', ''), (load.section or '').upper()), []).append(load)

    rows, total_units, total_hours = [], 0.0, 0.0
    for (_, section), meetings in groups.items():
        first = meetings[0]
        u = units(first.course_code, section)
        hours = sum((datetime.combine(datetime.min, m.time_end) - datetime.combine(datetime.min, m.time_start)).seconds
                    for m in meetings) / 3600.0
        rooms = [m.room or '' for m in meetings]
        rows.append({'kind': 'class', 'days': [DAY_ABBR.get(m.day, m.day) for m in meetings],
                     'times': [span(m.time_start, m.time_end) for m in meetings], 'code': first.course_code,
                     'title': first.course_description or '', 'units': number(u), 'hours': number(hours),
                     'section': first.section, 'rooms': rooms if len(set(rooms)) > 1 else rooms[:1],
                     'draft': any(not m.is_published for m in meetings)})
        total_units += u or 0
        total_hours += hours

    advising = ''
    for duty in (FacultyDuty.query.filter_by(user_id=user.id, school_year=school_year, semester=semester)
                 .order_by(FacultyDuty.id).all()):
        if duty.kind == FacultyDuty.ADVISING:
            advising = duty.section or ''
        elif duty.kind == FacultyDuty.ASSIGNMENT:
            rows.append({'kind': 'assignment', 'days': [DAY_ABBR.get(d, d) for d in _days(duty.days)],
                         'times': [span(duty.time_start, duty.time_end)] if duty.time_start else [], 'code': '',
                         'title': duty.title or '', 'units': number(duty.units), 'hours': '', 'section': duty.section or '',
                         'rooms': []})
            total_units += float(duty.units or 0)
        elif duty.kind == FacultyDuty.CONSULTATION:
            rows.append({'kind': 'consultation', 'days': [DAY_ABBR.get(d, d) for d in _days(duty.days)],
                         'times': [span(duty.time_start, duty.time_end)] if duty.time_start else [], 'code': '',
                         'title': duty.title or 'Consultation Hour', 'units': '', 'hours': '',
                         'section': duty.section or '', 'rooms': []})
    return {'user': user, 'name': (user.full_name or '').strip().upper(), 'advising': advising or '-',
            'rows': rows, 'total_units': number(total_units), 'total_hours': number(total_hours),
            'has_drafts': any(r.get('draft') for r in rows)}


# ---------------------------------------------------------------------------
# signatories (names kept in system_settings, editable on the export page)
# ---------------------------------------------------------------------------

def saved_signatories():
    from website.models import SystemSetting
    out = {}
    for name, key in SIGN_KEYS.items():
        row = SystemSetting.query.filter_by(key=key).first()
        out[name] = (row.value or '').strip() if row else ''
    return out


def save_signatories(values):
    from website import db
    from website.models import SystemSetting
    for name, key in SIGN_KEYS.items():
        value = (values.get(name) or '').strip()[:255]
        row = SystemSetting.query.filter_by(key=key).first()
        if row is None:
            db.session.add(SystemSetting(key=key, value=value))
        else:
            row.value = value
    db.session.commit()


def default_signatories():
    """Saved names first; else the active Program Chair and Dean accounts."""
    from website.models import User
    out = saved_signatories()
    if not out['chair']:
        chair = User.query.filter_by(role='program_chair', status='active').order_by(User.id).first()
        out['chair'] = (chair.full_name or '').strip().upper() if chair else ''
    if not out['dean']:
        dean = User.query.filter_by(role='dean', status='active').order_by(User.id).first()
        out['dean'] = (dean.full_name or '').strip().upper() if dean else ''
    return out


# ---------------------------------------------------------------------------
# Word
# ---------------------------------------------------------------------------

def build_docx(sheets, school_year, semester, signers):
    import docx
    from docx.enum.table import WD_TABLE_ALIGNMENT
    from docx.enum.text import WD_ALIGN_PARAGRAPH, WD_BREAK
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn
    from docx.shared import Emu, Inches, Pt

    document = docx.Document()
    section = document.sections[0]
    section.page_width, section.page_height = Inches(8.5), Inches(13)
    section.left_margin = section.right_margin = Inches(0.5)
    section.top_margin, section.bottom_margin = Inches(0.35), Inches(0.5)
    normal = document.styles['Normal']
    normal.font.name, normal.font.size = 'Arial', Pt(10)
    normal.paragraph_format.space_after = Pt(0)
    normal.paragraph_format.space_before = Pt(0)
    normal.element.rPr.rFonts.set(qn('w:eastAsia'), 'Arial')

    def para(text='', bold=False, size=11, align=None, after=0):
        p = document.add_paragraph()
        if text:
            run = p.add_run(text)
            run.bold, run.font.size = bold, Pt(size)
        if align:
            p.alignment = align
        p.paragraph_format.space_after = Pt(after)
        return p

    def cell_lines(cell, lines, bold=False, align=None, size=9):
        cell.text = ''
        p = cell.paragraphs[0]
        for i, line in enumerate(lines or ['']):
            run = p.add_run(line)
            run.bold, run.font.size = bold, Pt(size)
            if i < len(lines) - 1:
                run.add_break()
        if align:
            p.alignment = align

    def no_borders(table):
        borders = OxmlElement('w:tblBorders')
        for edge in ('top', 'left', 'bottom', 'right', 'insideH', 'insideV'):
            el = OxmlElement('w:%s' % edge)
            el.set(qn('w:val'), 'nil')
            borders.append(el)
        table._tbl.tblPr.append(borders)

    headers = ['DAY', 'TIME', 'CODE', 'COURSE TITLE', 'Units', 'Hours', 'COURSE/YR/SEC', 'Rm #']
    widths = [Inches(w) for w in (0.55, 1.25, 0.8, 2.15, 0.5, 0.5, 1.0, 0.75)]
    center = WD_ALIGN_PARAGRAPH.CENTER
    for n, sheet in enumerate(sheets):
        if n:
            document.paragraphs[-1].add_run().add_break(WD_BREAK.PAGE)
        para('SUMMARY OF FACULTY LOADING', bold=True, size=11, align=center)
        para(term_label(school_year, semester), size=10, align=center, after=10)
        p = para()
        for text, bold in (('NAME: ', True), (sheet['name'], True), ('\t\t\tADVISING CLASS: ', True), (sheet['advising'], True)):
            run = p.add_run(text)
            run.bold, run.font.size = bold, Pt(11)
        p.paragraph_format.space_after = Pt(6)

        table = document.add_table(rows=1, cols=len(headers))
        table.style = 'Table Grid'
        table.alignment = WD_TABLE_ALIGNMENT.CENTER
        for cell, text, width in zip(table.rows[0].cells, headers, widths):
            cell_lines(cell, [text], bold=True, align=center)
            cell.width = width
        for row in sheet['rows']:
            cells = table.add_row().cells
            values = [row['days'], row['times'], [row['code']], [row['title']], [row['units']], [row['hours']],
                      [row['section']], row['rooms']]
            for i, (cell, lines, width) in enumerate(zip(cells, values, widths)):
                cell_lines(cell, [x for x in lines if x is not None] or [''], align=center if i in (0, 4, 5, 6) else None)
                cell.width = width
        cells = table.add_row().cells
        for i, (cell, width) in enumerate(zip(cells, widths)):
            cell.width = width
        cell_lines(cells[3], ['TOTAL'], bold=True, align=WD_ALIGN_PARAGRAPH.RIGHT)
        cell_lines(cells[4], [sheet['total_units']], bold=True, align=center)
        cell_lines(cells[5], [sheet['total_hours']], bold=True, align=center)

        para(after=14)
        signs = document.add_table(rows=0, cols=2)
        no_borders(signs)
        blocks = [(('Prepared by:', signers.get('chair', ''), 'Program Chair'), ('CONFORME:', sheet['name'], "Instructor's Name")),
                  (('Recommending Approval:', signers.get('dean', ''), 'Dean'), None),
                  (('Approved by:', signers.get('vpaa', ''), 'VPAA'), None)]
        for left, right in blocks:
            for line in range(4):
                cells = signs.add_row().cells
                for cell, block in zip(cells, (left, right)):
                    if block is None:
                        continue
                    text = {0: block[0], 1: '', 2: block[1], 3: block[2]}[line]
                    cell_lines(cell, [text], bold=(line == 2), size=10)
            signs.add_row()

    out = io.BytesIO()
    document.save(out)
    return out.getvalue()
