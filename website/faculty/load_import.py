"""Import the "Summary of Faculty Loading" .docx into teaching loads.

The file has one page per teacher: "NAME: ... ADVISING CLASS: ..." followed by a table
DAY | TIME | CODE | COURSE TITLE | Units | (Hours) | COURSE/YR/SEC | Rm #.

Three steps, and nothing is saved before the last one:

1. read_docx()  - the file as plain data (no database). Kept, signed, in the preview page.
2. preview()    - matches every row to a teacher, subject, section and room and runs the same
                  teacher / section / room conflict checks as manual entry. Read-only.
3. apply()      - saves one preview in one transaction. Classes become DRAFT loads (published from
                  each section page with "Save & Notify Faculty", so nobody is e-mailed by an import);
                  consultation hours, the advising class and assignments without a class go to
                  faculty_duties. A teacher in the file loses the loads and duties he had in that term.

How the sheet is read:
* Times have no AM/PM. A start of 7-11 is morning, 12 is noon, 1-6 is afternoon; the end is the
  first reading after the start ("10:30 - 1:30" ends at 1:30 PM).
* One row can hold several meetings, one per line: "MON / TUE" with "7:30 - 10:30 (LAB) / 1:00 - 3:00 (LEC)"
  and "LAB 1 / ROOM 2". A single time or room applies to every day of the row.
* Columns are found by their header, so sheets with or without an Hours column both work.
"""

import difflib
import io
import re
from datetime import time

DAY_NAMES = ['Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday']
_DAY_TOKENS = {
    'M': 0, 'MON': 0, 'MONDAY': 0,
    'T': 1, 'TU': 1, 'TUE': 1, 'TUES': 1, 'TUESDAY': 1,
    'W': 2, 'WED': 2, 'WEDNESDAY': 2,
    'TH': 3, 'THU': 3, 'THUR': 3, 'THURS': 3, 'THURSDAY': 3,
    'F': 4, 'FRI': 4, 'FRIDAY': 4,
    'S': 5, 'SAT': 5, 'SATURDAY': 5,
}
_TITLES = {'DR', 'MR', 'MRS', 'MS', 'PROF', 'ENGR', 'ATTY', 'SIR', 'MAAM'}
ROOM_PREFIXES = ('ROOM', 'LAB', 'CL')


class ImportError_(Exception):
    """The file cannot be read at all (not a .docx, no load table)."""


# ---------------------------------------------------------------------------
# 1. the file as data
# ---------------------------------------------------------------------------

def _column(header):
    h = re.sub(r'[^A-Z/#&]', '', (header or '').upper())
    if h.startswith('DAY'):
        return 'day'
    if h.startswith('TIME'):
        return 'time'
    if h in ('CODE', 'COURSECODE', 'SUBJECTCODE', 'SUBJCODE'):
        return 'code'
    if 'TITLE' in h or 'DESCRIPTION' in h or h in ('SUBJECT', 'COURSE'):
        return 'title'
    if h.startswith('UNIT'):
        return 'units'
    if h.startswith('HOUR') or h.startswith('HRS'):
        return 'hours'
    if 'SEC' in h or h in ('COURSE/YR', 'YR&SEC', 'CLASS'):
        return 'section'
    if h.startswith('RM') or h.startswith('ROOM'):
        return 'room'
    return None


def _cell_text(cell):
    return '\n'.join(p.text for p in cell.paragraphs).replace('\xa0', ' ').strip()


def _term_of(text):
    m = re.search(r'(1st|2nd|3rd|first|second|third|summer)\s*sem\w*\.?.*?(\d{4})\s*[-–—]\s*(\d{4})', text, re.I)
    if not m:
        return None
    word = m.group(1).lower()
    semester = {'1st': 1, 'first': 1, '2nd': 2, 'second': 2, '3rd': 3, 'third': 3, 'summer': 3}[word]
    return {'semester': semester, 'school_year': '%s-%s' % (m.group(2), m.group(3)), 'text': m.group(0)}


def _name_line(text):
    m = re.match(r'\s*NAME\s*:\s*(.*?)\s*(?:ADVIS\w*\s*(?:CLASS)?\s*:\s*(.*))?$', text, re.I | re.S)
    if not m:
        return None
    name = re.sub(r'\s+', ' ', m.group(1) or '').strip()
    advising = re.sub(r'\s+', ' ', m.group(2) or '').strip()
    if advising in ('-', '--', 'N/A', 'NA', 'NONE'):
        advising = ''
    return name, advising.upper()


def read_docx(stream):
    """{'term': {...} or None, 'teachers': [{'name', 'advising', 'rows': [{col: text}], 'tables': n}]}"""
    try:
        import docx
        from docx.table import Table
        from docx.text.paragraph import Paragraph
        document = docx.Document(stream if hasattr(stream, 'read') else io.BytesIO(stream))
    except Exception:
        raise ImportError_('The file could not be opened. Upload the load sheet as a Word file (.docx).')

    term, terms_seen, teachers, current = None, set(), [], None
    for el in document.element.body.iterchildren():
        tag = el.tag.rsplit('}', 1)[-1]
        if tag == 'p':
            text = Paragraph(el, document).text
            found = _term_of(text)
            if found:
                terms_seen.add((found['semester'], found['school_year']))
                term = term or found
            named = _name_line(text)
            if named is not None:
                current = {'name': named[0], 'advising': named[1], 'rows': [], 'tables': 0}
                teachers.append(current)
        elif tag == 'tbl':
            table = Table(el, document)
            if not table.rows:
                continue
            columns = [_column(_cell_text(c)) for c in table.rows[0].cells]
            if 'time' not in columns or 'code' not in columns:
                continue                                   # a signature or layout table
            if current is None:
                current = {'name': '', 'advising': '', 'rows': [], 'tables': 0}
                teachers.append(current)
            current['tables'] += 1
            for row in table.rows[1:]:
                values = {}
                for col, cell in zip(columns, row.cells):
                    if col and col not in values:
                        values[col] = _cell_text(cell)
                if any(values.values()):
                    current['rows'].append(values)

    teachers = [t for t in teachers if t['rows'] and any(_is_content_row(r) for r in t['rows'])]
    if not teachers:
        raise ImportError_('No load table was found. The file needs tables with DAY, TIME and CODE columns under a "NAME:" line.')
    return {'term': term, 'mixed_terms': len(terms_seen) > 1, 'teachers': teachers}


def _is_content_row(row):
    title = (row.get('title') or '').strip().upper()
    if title.startswith('TOTAL') or (row.get('day') or '').strip().upper() == 'DAY':
        return False
    return any((row.get(k) or '').strip() for k in ('day', 'time', 'code', 'title'))


# ---------------------------------------------------------------------------
# rows -> meetings
# ---------------------------------------------------------------------------

def _lines(text, split_slash=False):
    parts = re.split(r'\n|\s/\s' if split_slash else r'\n', text or '')
    return [p.strip() for p in parts if p and p.strip()]


def parse_days(text):
    """['Monday', 'Tuesday'] or None when a word is not a day."""
    out = []
    for line in _lines(text, split_slash=True):
        for token in re.split(r'[\s,/&-]+', line.upper().replace('.', '')):
            if not token:
                continue
            if token not in _DAY_TOKENS:
                return None
            out.append(DAY_NAMES[_DAY_TOKENS[token]])
    return out


def _clock(h, m, suffix, after=None):
    if suffix:
        h = h % 12 + (12 if suffix.startswith('P') else 0)
        return time(h, m) if 0 <= h < 24 else None
    if after is None:                                       # a start: classes run from about 7 AM to 7 PM
        h = h if 7 <= h <= 12 else h + 12 if 1 <= h <= 6 else h
    else:                                                   # an end: the first reading after the start
        for candidate in ((h, h + 12) if h < 12 else (h,)):
            if candidate < 24 and time(candidate, m) > after:
                h = candidate
                break
        else:
            return None
    return time(h, m) if 0 <= h < 24 and 0 <= m < 60 else None


def parse_time_range(text):
    """(start, end, 'LEC'|'LAB'|None) or None."""
    if not text:
        return None
    tag = re.search(r'\b(LEC|LAB)\b', text, re.I)
    found = re.findall(r'(\d{1,2})\s*[:.]\s*(\d{2})\s*([AP])?\.?\s*M?\.?', text, re.I)
    if len(found) != 2:
        return None
    (h1, m1, s1), (h2, m2, s2) = found
    start = _clock(int(h1), int(m1), (s1 or '').upper())
    if start is None:
        return None
    end = _clock(int(h2), int(m2), (s2 or '').upper(), after=start)
    if end is None or end <= start:
        return None
    return start, end, tag.group(1).upper() if tag else None


def hhmm(t):
    return t.strftime('%H:%M') if t else ''


def show_hm(value):
    """'14:30' -> '2:30 PM'."""
    try:
        h, m = (int(x) for x in value.split(':'))
        return show_time(time(h, m))
    except (AttributeError, ValueError):
        return value or ''


def show_time(t):
    return t.strftime('%I:%M %p').lstrip('0') if t else ''


def _units(text):
    m = re.search(r'\d+(?:\.\d+)?', text or '')
    return float(m.group()) if m else None


def meetings_of(row):
    """What one sheet row holds: (kind, [meeting dicts], problem or None).

    kind is 'class', 'consultation', 'assignment' or None (a total or empty row)."""
    if not _is_content_row(row):
        return None, [], None
    title = re.sub(r'\s+', ' ', row.get('title') or '').strip()
    code = re.sub(r'\s+', ' ', row.get('code') or '').strip().upper()
    section = re.sub(r'\s+', ' ', row.get('section') or '').strip().upper()
    units = _units(row.get('units'))
    days_text, time_text = row.get('day') or '', row.get('time') or ''
    kind = ('consultation' if 'CONSULT' in title.upper()
            else 'class' if code else 'assignment')

    days = parse_days(days_text)
    if days is None:
        return kind, [], 'The day "%s" could not be read.' % ' / '.join(_lines(days_text))
    times_raw = _lines(time_text)
    if kind == 'assignment' and not times_raw:
        return kind, [{'days': days, 'title': title, 'units': units, 'section': section}], None
    if not days:
        return kind, [], 'The row has no day.'
    times = [parse_time_range(t) for t in times_raw]
    if not times:
        return kind, [], 'The row has no time.'
    bad = [raw for raw, t in zip(times_raw, times) if t is None]
    if bad:
        return kind, [], 'The time "%s" could not be read.' % bad[0]
    rooms = _lines(row.get('room'), split_slash=True)

    n = max(len(days), len(times))
    if len(days) not in (1, n) or len(times) not in (1, n) or len(rooms) not in (0, 1, n):
        return kind, [], ('The %d days, %d times and %d rooms of this row do not pair up line by line.'
                          % (len(days), len(times), len(rooms)))
    out = []
    for i in range(n):
        day = days[i if len(days) > 1 else 0]
        start, end, tag = times[i if len(times) > 1 else 0]
        out.append({'day': day, 'start': hhmm(start), 'end': hhmm(end), 'tag': tag,
                    'room': rooms[i if len(rooms) > 1 else 0] if rooms else '',
                    'code': code, 'title': title, 'units': units, 'section': section})
    return kind, out, None


# ---------------------------------------------------------------------------
# names and rooms
# ---------------------------------------------------------------------------

def name_words(name):
    text = (name or '').upper().replace('Ñ', 'N').split(',')[0]
    words = re.sub(r'[^A-Z ]', ' ', text).split()
    words = ['MARIA' if w == 'MA' else w for w in words]
    return [w for w in words if len(w) > 1 and w not in _TITLES]


def match_teacher(name, teachers):
    """(user or None, note). Initials, titles and ", LPT" style suffixes are ignored."""
    words = name_words(name)
    if not words:
        return None, 'The sheet has no name.'
    exact = [u for u in teachers if name_words(u.full_name) == words]
    if len(exact) == 1:
        return exact[0], None
    if len(exact) > 1:
        return None, 'More than one account is named %s. Choose the teacher.' % name
    wanted = set(words)
    loose = [u for u in teachers
             if name_words(u.full_name) and name_words(u.full_name)[-1] == words[-1]
             and (set(name_words(u.full_name)) <= wanted or wanted <= set(name_words(u.full_name)))
             and len(set(name_words(u.full_name)) & wanted) >= 2]
    if len(loose) == 1:
        return loose[0], 'Matched to %s.' % loose[0].full_name.strip()
    if len(loose) > 1:
        return None, 'More than one account could be %s. Choose the teacher.' % name
    return None, 'No account is named %s. Choose the teacher, or create the account first.' % name


def room_key(name):
    return re.sub(r'[^A-Z0-9]', '', (name or '').upper())


def read_room(raw, existing_names):
    """(room name as stored or to be created, exists, note)."""
    raw = re.sub(r'\s+', ' ', raw or '').strip()
    if not raw:
        return '', True, None
    by_key = {room_key(n): n for n in existing_names}
    if room_key(raw) in by_key:
        return by_key[room_key(raw)], True, None
    note = None
    m = re.match(r'^([A-Z0-9]*?[A-Z][A-Z0-9]*)\s*-?\s*(\d+[A-Z]?)$', raw.upper())
    if m:
        prefix, number = m.group(1), m.group(2)
        known = set(ROOM_PREFIXES) | {re.sub(r'[^A-Z]', '', n.upper().rsplit(' ', 1)[0]) for n in existing_names if ' ' in n}
        known.discard('')
        if prefix not in known:
            close = difflib.get_close_matches(prefix, sorted(known), n=1, cutoff=0.5)
            if close:
                note = 'Read "%s" as %s %s.' % (raw, close[0].title() if close[0] in ('ROOM', 'LAB') else close[0], number)
                prefix = close[0]
        if room_key(prefix + number) in by_key:
            return by_key[room_key(prefix + number)], True, note
        label = prefix.title() if prefix in ('ROOM', 'LAB') else prefix
        return '%s %s' % (label, number), False, note
    return raw, False, note


# ---------------------------------------------------------------------------
# 2. preview (read-only)
# ---------------------------------------------------------------------------

def _overlaps(a, b):
    return a['day'] == b['day'] and a['start'] < b['end'] and b['start'] < a['end']


def _section_parts(label, programs):
    """(Program, section name, year) for "BSCS 3D"."""
    words = (label or '').upper().split()
    if len(words) < 2:
        return None, None, None
    program = programs.get(words[0])
    name = ' '.join(words[1:])
    year = int(name[0]) if name[:1].isdigit() else None
    return program, name, year


def _pick_curricula(parsed, programs, semester, choice):
    """The curriculum each (program, year) of the file is scheduled under.

    A program can run two plans at once (the new one for freshmen, the old one for the older batches), so the
    choice is made per year level: 1st years take the plan marked "default for new students", the other years the
    newest other active plan, unless the person picked one (`choice`: {"<program id>:<year>": version id}).
    The match count of every plan is shown next to it so a wrong pick is easy to spot.
    """
    from website.curriculum.service import normalize_code
    from website.faculty import scheduling
    from website.models import CurriculumSubject

    codes = {}
    for block in parsed.get('teachers', []):
        for raw in block['rows']:
            kind, meetings, problem = meetings_of(raw)
            if kind != 'class' or problem:
                continue
            program, _name, year = _section_parts(re.sub(r'\s+', ' ', raw.get('section') or '').strip(), programs)
            if program is not None and year:
                codes.setdefault((program.id, year), set()).add(normalize_code(raw.get('code') or ''))
    picks = {}
    for (pid, year), wanted in sorted(codes.items()):
        versions = scheduling.program_versions(pid)
        if not versions:
            continue
        scored = []
        for v in versions:
            have = {c.code_key for c in CurriculumSubject.query.filter(
                CurriculumSubject.curriculum_version_id == v.id, CurriculumSubject.year_level == year,
                CurriculumSubject.semester == semester, CurriculumSubject.code_key.in_(wanted)).all()}
            scored.append((len(have), v))
        # 1st years: the plan marked for new students. Older years: the newest other active plan (the plan
        # their batch started on); with only one plan, everyone uses it.
        default = next((v for v in versions if v.is_default_for_new), versions[0])
        older = next((v for v in versions if v.id != default.id and v.status == 'active'), default)
        rule = default if year == 1 else older
        chosen_id = choice.get('%s:%s' % (pid, year))
        version, matched = rule, next(n for n, v in scored if v.id == rule.id)
        for n, v in scored:
            if chosen_id and str(v.id) == str(chosen_id):
                version, matched = v, n
        program = next(p for p in programs.values() if p.id == pid)
        picks[(pid, year)] = {'key': '%s:%s' % (pid, year), 'program': program.program_code.upper(), 'year': year,
                              'version': version, 'matched': matched, 'total': len(wanted),
                              'options': [(v.id, v.name, n) for n, v in scored], 'changes': set()}
    return picks


def teacher_choices():
    from website.faculty import permissions
    from website.models import User
    return (User.query.filter(User.role.in_(permissions.TEACHING_ROLES), User.status == 'active',
                              User.system == 'faculty')
            .order_by(User.full_name).all())


def preview(parsed, school_year, semester, chosen=None, in_scope=None, curriculum_choice=None):
    """Everything the confirm step would save, with a status per row. Changes nothing."""
    from website import db
    from website.curriculum.service import normalize_code
    from website.faculty import scheduling
    from website.models import CurriculumSubject, FacultyDuty, Program, Room, TeachingLoad

    chosen = chosen or {}
    in_scope = in_scope or (lambda label: True)
    teachers = teacher_choices()
    by_id = {u.id: u for u in teachers}
    programs = {p.program_code.upper(): p for p in Program.query.all() if p.program_code}
    sections = scheduling.sections_by_label()
    room_names = [r.room_name for r in Room.query.all()]
    result = {'term_error': None, 'blocks': [], 'missing_sections': {}, 'missing_rooms': [],
              'errors': 0, 'conflicts': 0, 'warnings': 0, 'classes': 0, 'duties': 0, 'replaced': 0}

    term = parsed.get('term')
    if parsed.get('mixed_terms'):
        result['term_error'] = 'The file holds pages of different terms. Import one term at a time.'
    elif term and (term['school_year'] != school_year or term['semester'] != semester):
        result['term_error'] = ('The file is for %s, but the active term is semester %s of %s. Change the academic '
                                'term first, or import a file of the active term.' % (term['text'], semester, school_year))

    curricula = _pick_curricula(parsed, programs, semester, curriculum_choice or {})
    result['curricula'] = list(curricula.values())
    result['section_versions'] = {}         # label -> curriculum version id the import saves on the section

    subject_cache = {}

    def subject_for(program, section_obj, year, code):
        key = (program.id, section_obj.id if section_obj else None, year, normalize_code(code))
        if key not in subject_cache:
            pick = curricula.get((program.id, year))
            version = pick['version'] if pick else scheduling.get_section_version(section_obj, program.id)
            found = None
            if version is not None:
                found = CurriculumSubject.query.filter_by(curriculum_version_id=version.id,
                                                          code_key=normalize_code(code)).first()
            if found is not None:
                note = None
                if found.semester != semester or (year and found.year_level != year):
                    note = ('In the %s curriculum %s is a Year %s, Semester %s subject.'
                            % (program.program_code, found.subject_code, found.year_level, found.semester))
                subject_cache[key] = ({'code': found.subject_code, 'title': found.description,
                                       'units': float(found.units) if found.units is not None else None}, note, None)
            else:
                course = scheduling.find_course(program.id, code)
                if course is not None:
                    subject_cache[key] = ({'code': course.course_code, 'title': course.course_description,
                                           'units': course.units}, 'Found in the old subject list, not in the curriculum.', None)
                else:
                    subject_cache[key] = (None, None, '%s is not a subject of the %s curriculum.' % (code, program.program_code))
        return subject_cache[key]

    planned = []                          # every class meeting that would be saved, for the conflict checks
    for index, block in enumerate(parsed['teachers']):
        pick = chosen.get(str(index)) or chosen.get(index)
        if pick:
            user, note = by_id.get(int(pick)), 'Chosen by you.'
        else:
            user, note = match_teacher(block['name'], teachers)
        view = {'index': index, 'name': block['name'] or '(no name on the sheet)', 'advising': block['advising'],
                'user': user, 'match_note': note, 'rows': [], 'replaced': []}
        if user is None:
            result['errors'] += 1

        if block['advising']:
            program, sec_name, year = _section_parts(block['advising'], programs)
            row = {'kind': 'advising', 'title': 'Advising class', 'section': block['advising'], 'notes': [], 'info': [],
                   'conflicts': [], 'status': 'ok', 'days': [], 'meetings': []}
            if program is None:
                row['status'], row['notes'] = 'warn', ['The advising class %s is not a known section label; it is kept as written.'
                                                       % block['advising']]
            view['rows'].append(row)

        for raw in block['rows']:
            kind, meetings, problem = meetings_of(raw)
            if kind is None:
                continue
            row = {'kind': kind, 'raw': raw, 'notes': [], 'info': [], 'conflicts': [], 'status': 'ok', 'meetings': meetings,
                   'title': re.sub(r'\s+', ' ', raw.get('title') or '').strip(),
                   'code': (raw.get('code') or '').strip().upper(),
                   'section': re.sub(r'\s+', ' ', raw.get('section') or '').strip().upper(),
                   'units': _units(raw.get('units'))}
            if problem:
                row['status'], row['notes'] = 'error', [problem]
            elif kind == 'assignment':
                row['days'] = meetings[0]['days'] if meetings and 'days' in meetings[0] else sorted(
                    {m['day'] for m in meetings}, key=DAY_NAMES.index)
            elif kind == 'class':
                program, sec_name, year = _section_parts(row['section'], programs)
                if program is None:
                    row['status'] = 'error'
                    row['notes'].append('The section "%s" does not start with a program code.' % (row['section'] or ''))
                else:
                    label = '%s %s' % (program.program_code.upper(), sec_name)
                    row['section'] = label
                    section_obj = sections.get(label)
                    if section_obj is None:
                        result['missing_sections'][label] = {'program_id': program.id, 'name': sec_name, 'year': year}
                        row['info'].append('Section %s will be created.' % label)
                    if not in_scope(label):
                        row['status'] = 'error'
                        row['notes'].append('%s is outside the programs you manage.' % label)
                    pick = curricula.get((program.id, year))
                    if pick:
                        result['section_versions'][label] = pick['version'].id
                        if section_obj is not None:
                            saved = scheduling.get_section_version(section_obj, program.id)
                            if saved is None or saved.id != pick['version'].id:
                                pick['changes'].add(label)
                    subject, note, error = subject_for(program, section_obj, year, row['code'])
                    if error:
                        row['status'] = 'error'
                        row['notes'].append(error)
                    else:
                        row['subject'] = subject
                        if note:
                            row['notes'].append(note)
                    for m in meetings:
                        name, exists, room_note = read_room(m['room'], room_names)
                        m['room_name'] = name
                        if room_note:
                            row['notes'].append(room_note)
                        if name and not exists and name not in result['missing_rooms']:
                            result['missing_rooms'].append(name)
                        if name and not exists and ('Room %s will be created.' % name) not in row['info']:
                            row['info'].append('Room %s will be created.' % name)
                        if not name:
                            row['notes'].append('No room is given for %s.' % m['day'])
                        planned.append({'day': m['day'], 'start': m['start'], 'end': m['end'], 'user': user.id if user else None,
                                        'section': label, 'room': name, 'row': row, 'teacher': view['name'],
                                        'code': row['code']})
            view['rows'].append(row)

        # what the import replaces: every load and duty of this teacher in the term
        if user is not None:
            ids = scheduling.load_ids_for_semester(semester)
            old = (TeachingLoad.query.filter(TeachingLoad.user_id == user.id, TeachingLoad.school_year == school_year,
                                             TeachingLoad.id.in_(ids or [0]))
                   .order_by(TeachingLoad.day, TeachingLoad.time_start).all())
            view['replaced'] = old
            view['replaced_duties'] = FacultyDuty.query.filter_by(user_id=user.id, school_year=school_year,
                                                                  semester=semester).count()
            result['replaced'] += len(old)
            outside = [l.section for l in old if not in_scope(l.section)]
            if outside:
                view['scope_error'] = ('%s also teaches %s, outside the programs you manage, so the loads of this teacher '
                                       'cannot be replaced from your account.' % (user.full_name.strip(), ', '.join(sorted(set(outside)))))
                result['errors'] += 1
        result['blocks'].append(view)

    # the same teacher twice in one file
    seen = {}
    for view in result['blocks']:
        if view['user'] is not None:
            if view['user'].id in seen:
                view['scope_error'] = '%s has two pages in this file (%s and %s). Choose another teacher for one of them.' % (
                    view['user'].full_name.strip(), seen[view['user'].id], view['name'])
                result['errors'] += 1
            seen.setdefault(view['user'].id, view['name'])

    # conflicts: within the file, and with the loads that stay (other teachers' classes in this term)
    replaced_users = {v['user'].id for v in result['blocks'] if v['user'] is not None}
    ids = scheduling.load_ids_for_semester(semester)
    staying = (TeachingLoad.query.filter(TeachingLoad.school_year == school_year, TeachingLoad.id.in_(ids or [0]))
               .all())
    staying = [{'day': l.day, 'start': hhmm(l.time_start), 'end': hhmm(l.time_end), 'user': l.user_id,
                'section': (l.section or '').upper(), 'room': l.room or '', 'teacher': l.teacher.full_name.strip() if l.teacher else '',
                'code': l.course_code}
               for l in staying if l.user_id not in replaced_users]
    def clash_text(a, b):
        clash = []
        if a['user'] is not None and a['user'] == b['user']:
            clash.append('the teacher also has %s %s at %s-%s' % (b['code'], b['section'], show_hm(b['start']), show_hm(b['end'])))
        if a['section'] == b['section']:
            clash.append('%s also has %s with %s' % (a['section'], b['code'], b['teacher']))
        if a['room'] and room_key(a['room']) == room_key(b['room']):
            clash.append('%s is also used by %s (%s, %s, %s-%s)' % (a['room'], b['teacher'], b['code'], b['section'],
                                                                     show_hm(b['start']), show_hm(b['end'])))
        return ('%s %s-%s: %s.' % (a['day'], show_hm(a['start']), show_hm(a['end']), '; '.join(clash))) if clash else None

    for i, a in enumerate(planned):
        for b in planned[i + 1:] + staying:
            if not _overlaps(a, b):
                continue
            for x, y in ((a, b), (b, a)):
                if 'row' not in x:
                    continue                       # a class that stays: nothing to mark
                text = clash_text(x, y)
                if text and text not in x['row']['conflicts']:
                    x['row']['conflicts'].append(text)

    # consultation hours that overlap the teacher's own classes: a warning only
    for view in result['blocks']:
        mine = [p for p in planned if p['teacher'] == view['name']]
        for row in view['rows']:
            if row['kind'] == 'consultation' and row['status'] != 'error':
                for m in row['meetings']:
                    if any(_overlaps(m, p) for p in mine):
                        row['notes'].append('The consultation hour on %s overlaps a class.' % m['day'])

    for view in result['blocks']:
        for row in view['rows']:
            if row['status'] != 'error':
                row['status'] = 'conflict' if row['conflicts'] else 'warn' if row['notes'] else 'ok'
            if row['status'] == 'error':
                result['errors'] += 1
            elif row['status'] == 'conflict':
                result['conflicts'] += 1
            elif row['status'] == 'warn':
                result['warnings'] += 1
            if row['kind'] == 'class':
                result['classes'] += len(row['meetings'])
            elif row['kind'] in ('consultation', 'assignment', 'advising'):
                result['duties'] += max(1, len(row['meetings'])) if row['kind'] == 'consultation' else 1
    result['missing_sections'] = dict(sorted(result['missing_sections'].items()))
    result['missing_rooms'].sort()
    for pick in result['curricula']:
        pick['changes'] = sorted(pick['changes'])
    db.session.rollback()                  # the lookups above must leave nothing behind
    return result


# ---------------------------------------------------------------------------
# 3. save
# ---------------------------------------------------------------------------

def _year_level(year):
    return {1: '1st Year', 2: '2nd Year', 3: '3rd Year', 4: '4th Year', 5: '5th Year'}.get(year)


def apply(result, school_year, semester, create_missing=False, allow_conflicts=False):
    """Save a preview without errors. Returns counts. One transaction: all of it or nothing."""
    from datetime import datetime
    from website import db
    from website.faculty import scheduling
    from website.models import FacultyDuty, Room, Section, TeachingLoad

    if result['term_error'] or result['errors']:
        raise ImportError_('Fix the rows marked as errors first. Nothing was saved.')
    if result['conflicts'] and not allow_conflicts:
        raise ImportError_('Some classes conflict with others. Fix them in the file, or tick "Import the conflicting '
                           'classes too". Nothing was saved.')
    if (result['missing_sections'] or result['missing_rooms']) and not create_missing:
        raise ImportError_('Some sections or rooms do not exist yet. Tick "Create the missing sections and rooms" '
                           'or add them first. Nothing was saved.')
    t = lambda s: datetime.strptime(s, '%H:%M').time() if s else None
    counts = {'loads': 0, 'duties': 0, 'removed': 0, 'sections': 0, 'rooms': 0, 'teachers': 0, 'curricula': 0,
              'load_ids': []}
    try:
        for name in result['missing_rooms']:
            if Room.query.filter(db.func.upper(Room.room_name) == name.upper()).first() is None:
                db.session.add(Room(room_name=name))
                counts['rooms'] += 1
        for label, info in result['missing_sections'].items():
            if info['year'] is None:
                raise ImportError_('The year of section %s cannot be read from its name. Nothing was saved.' % label)
            db.session.add(Section(program_id=info['program_id'], year_level=_year_level(info['year']),
                                   name=info['name'], section_letter=info['name'][-1:], is_active=True,
                                   semester=semester, school_year=school_year))
            counts['sections'] += 1
        db.session.flush()
        sections = scheduling.sections_by_label()
        from flask_login import current_user
        from website.models import SectionCurriculum
        who = getattr(current_user, 'full_name', None) or getattr(current_user, 'username', None)
        for label, version_id in result.get('section_versions', {}).items():
            section_obj = sections.get(label)
            if section_obj is None:
                continue
            link = db.session.get(SectionCurriculum, section_obj.id)
            if link is None:
                db.session.add(SectionCurriculum(section_id=section_obj.id, curriculum_version_id=version_id, updated_by=who))
                counts['curricula'] += 1
            elif link.curriculum_version_id != version_id:
                link.curriculum_version_id, link.updated_by = version_id, who
                counts['curricula'] += 1
        db.session.flush()

        ids = scheduling.load_ids_for_semester(semester)
        for view in result['blocks']:
            user = view['user']
            counts['teachers'] += 1
            for old in (TeachingLoad.query.filter(TeachingLoad.user_id == user.id, TeachingLoad.school_year == school_year,
                                                  TeachingLoad.id.in_(ids or [0])).all()):
                db.session.delete(old)
                counts['removed'] += 1
            FacultyDuty.query.filter_by(user_id=user.id, school_year=school_year, semester=semester).delete()
            db.session.flush()

            for row in view['rows']:
                if row['kind'] == 'advising':
                    db.session.add(FacultyDuty(user_id=user.id, school_year=school_year, semester=semester,
                                               kind=FacultyDuty.ADVISING, title='Advising class', section=row['section']))
                    counts['duties'] += 1
                elif row['kind'] == 'assignment':
                    m = row['meetings'][0] if row['meetings'] else {}
                    days = m.get('days') or sorted({x['day'] for x in row['meetings']}, key=DAY_NAMES.index)
                    db.session.add(FacultyDuty(user_id=user.id, school_year=school_year, semester=semester,
                                               kind=FacultyDuty.ASSIGNMENT, title=row['title'][:200], days='/'.join(days) or None,
                                               time_start=t(m.get('start')), time_end=t(m.get('end')),
                                               section=row['section'] or None, units=row['units']))
                    counts['duties'] += 1
                elif row['kind'] == 'consultation':
                    for m in row['meetings']:
                        db.session.add(FacultyDuty(user_id=user.id, school_year=school_year, semester=semester,
                                                   kind=FacultyDuty.CONSULTATION, title='Consultation Hour', days=m['day'],
                                                   time_start=t(m['start']), time_end=t(m['end']),
                                                   section=row['section'] or None))
                        counts['duties'] += 1
                elif row['kind'] == 'class':
                    section_obj = sections.get(row['section'])
                    program_id = section_obj.program_id
                    version = scheduling.get_section_version(section_obj, program_id)
                    resolved = scheduling.resolve_subject(version, row['code'], program_id)
                    if resolved is None:
                        raise ImportError_('%s could not be found any more. Nothing was saved.' % row['code'])
                    for m in row['meetings']:
                        load = TeachingLoad(user_id=user.id, section=row['section'], course_code=resolved['code'],
                                            course_description=resolved['description'], day=m['day'],
                                            time_start=t(m['start']), time_end=t(m['end']), room=m['room_name'] or None,
                                            school_year=school_year, is_published=False)
                        db.session.add(load)
                        db.session.flush()
                        scheduling.set_load_term(load, semester, version)
                        counts['loads'] += 1
                        counts['load_ids'].append(load.id)
        db.session.commit()
    except Exception:
        db.session.rollback()
        raise
    return counts


# ---------------------------------------------------------------------------
# the parsed file travels in the preview page, signed so it cannot be changed there
# ---------------------------------------------------------------------------

def _serializer():
    from flask import current_app
    from itsdangerous import URLSafeSerializer
    return URLSafeSerializer(current_app.secret_key, salt='faculty-load-import')


def sign(parsed):
    return _serializer().dumps(parsed)


def unsign(token):
    from itsdangerous import BadSignature
    try:
        return _serializer().loads(token or '')
    except BadSignature:
        raise ImportError_('The preview expired or was changed. Upload the file again.')
