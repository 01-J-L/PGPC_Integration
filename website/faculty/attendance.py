"""Class attendance (2026-12, migration 0050).

A teacher's class is the one Grade Management uses: a FacultyAssignment of the active term (website/grading/classes.py),
with the same student list (`classes.rosters`). Each meeting date of the class is an `attendance_sessions` row; each
student's mark at a meeting is an `attendance_marks` row: P(resent), A(bsent), L(ate) or E(xcused). No row = not recorded.

Attendance % = (Present + Late) / (Present + Absent + Late). Excused meetings and meetings without a mark do not count.

The Excel file (template and export) is one sheet, "Attendance": the students in rows, the meeting dates in the header row,
the codes in the cells. A hidden, signed sheet says which class and term the file belongs to, so a file of another class
is refused on import.
"""

import datetime
import json
import re

from website import db
from website.models import AttendanceMark, AttendanceSession

STATUSES = {'P': 'Present', 'A': 'Absent', 'L': 'Late', 'E': 'Excused'}
CODES = tuple(STATUSES)
_WORDS = {name.upper(): code for code, name in STATUSES.items()}

SHEET, META, FORMAT = 'Attendance', '_attendance', 'pgpc-attendance-1'
HEADER_ROW, FIRST_ROW, FIRST_DATE_COL = 6, 7, 4
BLANK_DATE_COLS = 10                         # empty date columns in the template, to type new meeting dates in
SUMMARY_HEADS = ('Present', 'Absent', 'Late', 'Excused', 'Attendance %')
MAX_DATES = 200


class AttendanceError(Exception):
    pass


# ---------------------------------------------------------------------------
# term and class
# ---------------------------------------------------------------------------

def term_key(term):
    """(school year, semester number) of an AcademicTerm (or the stand-in of classes.current_term), or (None, None)."""
    from website.terms import semester_number
    if term is None:
        return None, None
    return (term.year_name or '').strip() or None, semester_number(term.semester)


def student_code(student):
    return (student.old_student_id or student.control_number or '').strip()


def class_label(cls):
    s = cls.assignment.section
    return '%s (%s - %s)' % (cls.assignment.subject.subject_code, s.program.program_code if s.program else '', s.name)


# ---------------------------------------------------------------------------
# reading
# ---------------------------------------------------------------------------

def sessions(cls, year, sem):
    return (AttendanceSession.query.filter_by(faculty_assignment_id=cls.assignment.id, school_year=year, semester=sem)
            .order_by(AttendanceSession.meeting_date).all())


def marks(session_list):
    """{(session id, student id): code}"""
    ids = [s.id for s in session_list]
    if not ids:
        return {}
    return {(m.session_id, m.student_id): m.status for m in AttendanceMark.query.filter(AttendanceMark.session_id.in_(ids))}


def summarize(students, session_list, mark_map):
    """{student id: {'P': n, 'A': n, 'L': n, 'E': n, 'recorded': n, 'pct': float or None}}"""
    out = {}
    for st in students:
        row = {c: 0 for c in CODES}
        for s in session_list:
            code = mark_map.get((s.id, st.applicant_id))
            if code in row:
                row[code] += 1
        row['recorded'] = sum(row[c] for c in CODES)
        counted = row['P'] + row['A'] + row['L']
        row['pct'] = round((row['P'] + row['L']) * 100.0 / counted, 1) if counted else None
        out[st.applicant_id] = row
    return out


def pct_text(pct):
    return '' if pct is None else ('%g%%' % pct)


# ---------------------------------------------------------------------------
# parsing a code or a date
# ---------------------------------------------------------------------------

def parse_code(raw):
    """'' for an empty cell, the code for P/A/L/E (or the word), None for anything else."""
    text = '' if raw is None else str(raw).strip().upper()
    if not text:
        return ''
    if text in STATUSES:
        return text
    return _WORDS.get(text)


_DATE_FORMATS = ('%Y-%m-%d', '%m/%d/%Y', '%m/%d/%y', '%d-%b-%Y', '%b %d, %Y', '%B %d, %Y', '%b %d %Y', '%Y/%m/%d')


def parse_date(raw):
    """A datetime.date, None for an empty cell; AttendanceError for text that is not a date."""
    if raw is None or (isinstance(raw, str) and not raw.strip()):
        return None
    if isinstance(raw, datetime.datetime):
        return raw.date()
    if isinstance(raw, datetime.date):
        return raw
    text = ' '.join(str(raw).split())
    for fmt in _DATE_FORMATS:
        try:
            return datetime.datetime.strptime(text, fmt).date()
        except ValueError:
            continue
    raise AttendanceError(text)


# ---------------------------------------------------------------------------
# writing from the page
# ---------------------------------------------------------------------------

def _now():
    from website.timeutil import now_ph
    return now_ph()


def add_date(cls, year, sem, day, actor):
    """The session of `day`, created when missing. (session, created)"""
    found = AttendanceSession.query.filter_by(faculty_assignment_id=cls.assignment.id, school_year=year, semester=sem,
                                              meeting_date=day).first()
    if found is not None:
        return found, False
    s = AttendanceSession(faculty_assignment_id=cls.assignment.id, school_year=year, semester=sem, meeting_date=day,
                          created_by=actor, created_at=_now())
    db.session.add(s)
    db.session.flush()
    return s, True


def set_marks(session_list, wanted, actor, clear_blank=True):
    """wanted: {(session id, student id): code or ''}. Writes only what changes. Returns (added, changed, cleared)."""
    have = {(m.session_id, m.student_id): m for m in AttendanceMark.query.filter(
        AttendanceMark.session_id.in_([s.id for s in session_list] or [0]))}
    added = changed = cleared = 0
    at = _now()
    for key, code in wanted.items():
        row = have.get(key)
        if not code:
            if row is not None and clear_blank:
                db.session.delete(row)
                cleared += 1
            continue
        if row is None:
            db.session.add(AttendanceMark(session_id=key[0], student_id=key[1], status=code, updated_by=actor, updated_at=at))
            added += 1
        elif row.status != code:
            row.status, row.updated_by, row.updated_at = code, actor, at
            changed += 1
    return added, changed, cleared


# ---------------------------------------------------------------------------
# Excel
# ---------------------------------------------------------------------------

def _signer():
    from flask import current_app
    from itsdangerous import Signer
    return Signer(current_app.config['SECRET_KEY'], salt='attendance-sheet')


def meta_of(cls, year, sem):
    fid, sid, sec = cls.key
    return {'format': FORMAT, 'assignment': cls.assignment.id, 'faculty': fid, 'subject': sid, 'section': sec,
            'school_year': year, 'semester': sem, 'class': class_label(cls)}


def _clean(text):
    from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE
    return ILLEGAL_CHARACTERS_RE.sub('', str(text or ''))


def write_workbook(cls, year, sem, term_label, students, session_list, mark_map, include_marks):
    """The template (include_marks=False: the saved dates, empty, plus blank date columns) or the export (the marks and
    each student's totals)."""
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
    from openpyxl.utils import get_column_letter
    from openpyxl.worksheet.datavalidation import DataValidation

    wb = Workbook()
    ws = wb.active
    ws.title = SHEET
    side = Side(style='thin', color='9CA3AF')
    border = Border(left=side, right=side, top=side, bottom=side)
    head_fill = PatternFill('solid', fgColor='DBEAFE')
    new_fill = PatternFill('solid', fgColor='FEF3C7')
    sum_fill = PatternFill('solid', fgColor='DCFCE7')
    center = Alignment(horizontal='center', vertical='center', wrap_text=True)

    subj = cls.assignment.subject
    ws['A1'] = 'CLASS ATTENDANCE'
    ws['A1'].font = Font(bold=True, size=14)
    ws['A2'] = _clean('Subject: %s - %s' % (subj.subject_code, subj.subject_title))
    sec = cls.assignment.section
    ws['A3'] = _clean('Section: %s %s   Term: %s' % (sec.program.program_code if sec.program else '', sec.name, term_label))
    ws['A4'] = ('Codes: P = Present, A = Absent, L = Late, E = Excused. Leave a cell empty when not recorded. '
                'Type a date (YYYY-MM-DD) in an empty yellow header cell to add a meeting.')
    ws['A4'].font = Font(italic=True, size=9, color='4B5563')

    dates = [s.meeting_date for s in session_list]
    extra = 0 if include_marks else BLANK_DATE_COLS
    heads = ['No.', 'Student ID', 'Student Name']
    for col, text in enumerate(heads, 1):
        c = ws.cell(row=HEADER_ROW, column=col, value=text)
        c.font, c.fill, c.border, c.alignment = Font(bold=True), head_fill, border, center
    for i in range(len(dates) + extra):
        c = ws.cell(row=HEADER_ROW, column=FIRST_DATE_COL + i, value=dates[i] if i < len(dates) else None)
        c.number_format = 'yyyy-mm-dd'
        c.font, c.border, c.alignment = Font(bold=True), border, center
        c.fill = head_fill if i < len(dates) else new_fill
        ws.column_dimensions[get_column_letter(FIRST_DATE_COL + i)].width = 12
    last_date_col = FIRST_DATE_COL + len(dates) + extra - 1
    summary = summarize(students, session_list, mark_map) if include_marks else {}
    if include_marks:
        for j, text in enumerate(SUMMARY_HEADS):
            c = ws.cell(row=HEADER_ROW, column=last_date_col + 1 + j, value=text)
            c.font, c.fill, c.border, c.alignment = Font(bold=True), sum_fill, border, center
            ws.column_dimensions[get_column_letter(last_date_col + 1 + j)].width = 12

    for n, st in enumerate(students, 1):
        r = FIRST_ROW + n - 1
        for col, value in ((1, n), (2, student_code(st)), (3, _clean(st.name))):
            c = ws.cell(row=r, column=col, value=value)
            c.border = border
        for i in range(len(dates) + extra):
            code = mark_map.get((session_list[i].id, st.applicant_id)) if include_marks and i < len(dates) else None
            c = ws.cell(row=r, column=FIRST_DATE_COL + i, value=code)
            c.border, c.alignment = border, center
        if include_marks:
            row = summary[st.applicant_id]
            for j, value in enumerate((row['P'], row['A'], row['L'], row['E'], pct_text(row['pct']))):
                c = ws.cell(row=r, column=last_date_col + 1 + j, value=value)
                c.border, c.alignment, c.fill = border, center, sum_fill
    ws.column_dimensions['A'].width = 6
    ws.column_dimensions['B'].width = 16
    ws.column_dimensions['C'].width = 34
    ws.freeze_panes = ws.cell(row=FIRST_ROW, column=FIRST_DATE_COL)

    if students and last_date_col >= FIRST_DATE_COL:
        dv = DataValidation(type='list', formula1='"P,A,L,E"', allow_blank=True, showErrorMessage=True,
                            errorTitle='Attendance code', error='Use P (Present), A (Absent), L (Late) or E (Excused).')
        dv.add('%s%d:%s%d' % (get_column_letter(FIRST_DATE_COL), FIRST_ROW, get_column_letter(last_date_col),
                              FIRST_ROW + len(students) - 1))
        ws.add_data_validation(dv)

    hidden = wb.create_sheet(META)
    hidden['A1'] = _signer().sign(json.dumps(meta_of(cls, year, sem), sort_keys=True).encode()).decode()
    hidden.sheet_state = 'veryHidden'
    return wb


def read_meta(wb):
    """The signed class of the file; None = no hidden sheet; False = it is there but was changed."""
    from itsdangerous import BadSignature
    if META not in wb.sheetnames:
        return None
    raw = wb[META]['A1'].value
    try:
        meta = json.loads(_signer().unsign(str(raw or '').encode()).decode())
        return meta if meta.get('format') == FORMAT else False
    except (BadSignature, ValueError, AttributeError):
        return False


def open_upload(stream):
    """The workbook (values only). Refuses a file that is too big before it is unpacked."""
    import zipfile
    from openpyxl import load_workbook
    from website.grading.sheet import MAX_FILE, MAX_UNPACKED
    stream.seek(0, 2)
    if stream.tell() > MAX_FILE:
        raise AttendanceError('The file is larger than 5 MB. Please use the downloaded template file.')
    stream.seek(0)
    try:
        with zipfile.ZipFile(stream) as z:
            if len(z.infolist()) > 500 or sum(i.file_size for i in z.infolist()) > MAX_UNPACKED:
                raise AttendanceError('The file is too large to open. Please use the downloaded template file.')
        stream.seek(0)
        return load_workbook(stream, data_only=True)
    except AttendanceError:
        raise
    except Exception:
        raise AttendanceError('The uploaded file could not be opened as an Excel workbook.')


def _norm_name(text):
    return re.sub(r'\s+', ' ', str(text or '')).strip().upper()


def read_upload(wb, cls, year, sem, students, today=None):
    """Check an uploaded attendance file against the class. AttendanceError when the file cannot be used at all (another
    class, changed, no header). Otherwise {'dates': [iso], 'entries': [[student id, iso, code]], 'errors': [...],
    'matched': n, 'rows': n}: the cells that are fine, and what was skipped and why."""
    meta = read_meta(wb)
    if meta is False:
        raise AttendanceError('The hidden part of this file was changed, so the system cannot tell which class it is for. '
                              'Nothing was imported. Download a fresh template.')
    ws = wb[SHEET] if SHEET in wb.sheetnames else wb.active
    if meta:
        if (meta.get('faculty'), meta.get('subject'), meta.get('section')) != tuple(cls.key) or \
                (meta.get('school_year'), meta.get('semester')) != (year, sem):
            raise AttendanceError('This file is the attendance of %s, not of %s (this class and term). Nothing was imported.'
                                  % (meta.get('class') or 'another class', class_label(cls)))
    else:
        top = ' '.join(_norm_name(ws.cell(row=r, column=1).value) for r in range(1, HEADER_ROW))
        sec = cls.assignment.section
        want_subject = _norm_name(cls.assignment.subject.subject_code)
        want_section = _norm_name('%s %s' % (sec.program.program_code if sec.program else '', sec.name))
        if 'SUBJECT: %s' % want_subject not in top or want_section not in top:
            raise AttendanceError('This file does not say it is the attendance of %s. Nothing was imported. '
                                  'Download the template of this class and fill it in.' % class_label(cls))
    heads = [ws.cell(row=HEADER_ROW, column=c).value for c in range(1, 4)]
    if [_norm_name(h) for h in heads] != ['NO.', 'STUDENT ID', 'STUDENT NAME']:
        raise AttendanceError('Row %d must hold the headers No., Student ID, Student Name. Please use the downloaded '
                              'template file.' % HEADER_ROW)

    from openpyxl.utils import get_column_letter
    from website.timeutil import today_ph
    today = today or today_ph()
    errors, date_cols, seen = [], {}, {}
    for col in range(FIRST_DATE_COL, min(ws.max_column, FIRST_DATE_COL + MAX_DATES) + 1):
        raw = ws.cell(row=HEADER_ROW, column=col).value
        if isinstance(raw, str) and raw.strip() in SUMMARY_HEADS:
            break                                       # the totals of an export: calculated, never imported
        letter = get_column_letter(col)
        try:
            day = parse_date(raw)
        except AttendanceError as e:
            errors.append('Column %s: the header "%s" is not a date (use YYYY-MM-DD) — column skipped.' % (letter, e))
            continue
        if day is None:
            continue
        if day > today:
            errors.append('Column %s: %s is in the future — column skipped.' % (letter, day.isoformat()))
            continue
        if day in seen:
            errors.append('Column %s: %s is already column %s — column skipped.' % (letter, day.isoformat(), seen[day]))
            continue
        seen[day] = letter
        date_cols[col] = day

    by_code, by_name = {}, {}
    for st in students:
        code = student_code(st).upper()
        if code:
            by_code[code] = None if code in by_code else st
        for key in (_norm_name(st.name), _norm_name('%s, %s' % (st.last_name or '', st.first_name or ''))):
            by_name[key] = None if key in by_name and by_name[key] is not st else st
    entries, done, rows, matched = [], set(), 0, 0
    for r in range(FIRST_ROW, min(ws.max_row, FIRST_ROW + 2000) + 1):
        sid_raw, name_raw = ws.cell(row=r, column=2).value, ws.cell(row=r, column=3).value
        code_text = '' if sid_raw is None else str(sid_raw).strip()
        name_text = '' if name_raw is None else ' '.join(str(name_raw).split())
        if not code_text and not name_text:
            continue
        rows += 1
        st = by_code.get(code_text.upper()) if code_text else None
        if st is None and (not code_text or code_text.upper() not in by_code):
            st = by_name.get(_norm_name(name_text)) if name_text else None
        if st is None:
            errors.append('Row %d: "%s" is not in this class list — row skipped.' % (r, name_text or code_text))
            continue
        if st.applicant_id in done:
            errors.append('Row %d: %s is listed twice — the second row was skipped.' % (r, st.name))
            continue
        done.add(st.applicant_id)
        matched += 1
        for col, day in date_cols.items():
            raw = ws.cell(row=r, column=col).value
            code = parse_code(raw)
            if code is None:
                errors.append('Row %d, %s (%s): "%s" is not P, A, L or E — cell skipped.'
                              % (r, st.name, day.isoformat(), str(raw).strip()))
            elif code:
                entries.append([st.applicant_id, day.isoformat(), code])
    if not date_cols:
        errors.append('No meeting date was found in row %d.' % HEADER_ROW)
    return {'dates': sorted(d.isoformat() for d in date_cols.values()), 'entries': entries, 'errors': errors,
            'matched': matched, 'rows': rows}


def compare(cls, year, sem, entries):
    """What saving `entries` would do: {'new_dates': [iso], 'added': n, 'changed': n, 'same': n}."""
    have_sessions = {s.meeting_date.isoformat(): s for s in sessions(cls, year, sem)}
    have = marks(list(have_sessions.values()))
    out = {'new_dates': sorted({d for _, d, _ in entries if d not in have_sessions}), 'added': 0, 'changed': 0, 'same': 0}
    for sid, day, code in entries:
        s = have_sessions.get(day)
        old = have.get((s.id, sid)) if s is not None else None
        out['added' if old is None else ('same' if old == code else 'changed')] += 1
    return out


def apply_import(cls, year, sem, entries, actor):
    """Save checked entries: creates the missing meeting dates; empty cells were left out, so they change nothing.
    Returns (dates created, marks added, marks changed). The caller commits."""
    days = sorted({d for _, d, _ in entries})
    by_day, created = {}, 0
    for d in days:
        s, new = add_date(cls, year, sem, datetime.date.fromisoformat(d), actor)
        by_day[d] = s
        created += new
    added, changed, _ = set_marks(list(by_day.values()), {(by_day[d].id, sid): code for sid, d, code in entries}, actor,
                                  clear_blank=False)
    return created, added, changed


# ---------------------------------------------------------------------------
# the preview token (the checked file between preview and save)
# ---------------------------------------------------------------------------

def _serializer():
    from flask import current_app
    from itsdangerous import URLSafeTimedSerializer
    return URLSafeTimedSerializer(current_app.secret_key, salt='attendance-import')


def sign(data):
    return _serializer().dumps(data)


def unsign(token, max_age=3600):
    from itsdangerous import BadSignature
    try:
        return _serializer().loads(token or '', max_age=max_age)
    except BadSignature:
        raise AttendanceError('The preview expired or was changed. Upload the file again.')
