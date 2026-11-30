"""Strict year-level section assignment (2026-11 audit, 4.2).

A student may only be placed in a section of their OWN program and year level:
a 3rd-year BSCS student goes to BSCS 3A (or 3B ...), never to 1A, 2A or 4A.

The section's year comes from `sections.year_level`; when the section name also
starts with a digit ("3A") both must agree - a section named 1A that is stored as
'3rd Year' is a data error and is refused instead of guessed.

Every placement path calls `check_section_for_student` on the server: enrollment
submission (manual and automatic), the registrar's level/section change, the
student's section change, check-in, the registration form's home section and the
bulk "equalize" distribution.
"""

import re


class SectionRuleError(Exception):
    pass


def year_number(value):
    """1..5 from '1st Year', 'First Year', '3', 'Third', 'Grade 2', ... else None."""
    if value is None:
        return None
    if isinstance(value, int):
        return value if 1 <= value <= 6 else None
    s = str(value).strip().lower()
    m = re.search(r'\d', s)
    if m:
        n = int(m.group(0))
        return n if 1 <= n <= 6 else None
    words = {'first': 1, 'second': 2, 'third': 3, 'fourth': 4, 'fifth': 5}
    for w, n in words.items():
        if w in s:
            return n
    return None


def section_year(section_name=None, year_level=None):
    """Year of a section, or raises SectionRuleError when name and year disagree."""
    by_level = year_number(year_level)
    m = re.match(r'\s*(\d)', str(section_name or ''))
    by_name = int(m.group(1)) if m else None
    if by_level and by_name and by_level != by_name:
        raise SectionRuleError("Section %s is recorded as %s; its name and year level disagree. "
                               "Correct the section before assigning students." % (section_name, year_level))
    return by_level or by_name


def check_section_for_student(section, student_year_level, student_program_id=None):
    """None when the placement is allowed, else the error message.

    section: mapping/object with section_name (or name), year_level, program_id, is_active."""
    if section is None:
        return 'The selected section does not exist.'
    get = (lambda k, d=None: section.get(k, d)) if isinstance(section, dict) else (lambda k, d=None: getattr(section, k, d))
    name = get('section_name') or get('name') or ''
    label = ('%s %s' % (get('program_code') or get('program_id') or '', name)).strip()
    if get('is_active') is not None and not get('is_active'):
        return 'Section %s is not active.' % label
    if student_program_id is not None and get('program_id') is not None and \
            str(get('program_id')).strip().lower() != str(student_program_id).strip().lower():
        return "Section %s belongs to another program." % label
    try:
        sec_year = section_year(name, get('year_level'))
    except SectionRuleError as e:
        return str(e)
    stu_year = year_number(student_year_level)
    if stu_year is None:
        return "The student's year level is not set; set it before assigning a section."
    if sec_year is None:
        return 'Section %s has no year level; set it on the section first.' % label
    if sec_year != stu_year:
        return ('A %s student cannot be placed in %s (a %s section). Choose a %s section.'
                % (ordinal(stu_year), label, ordinal(sec_year), ordinal(stu_year)))
    return None


def ordinal(n):
    return {1: '1st Year', 2: '2nd Year', 3: '3rd Year', 4: '4th Year', 5: '5th Year', 6: '6th Year'}.get(n, str(n))


# ---------------------------------------------------------------------------
# database helpers (mysql-connector dictionary cursor, as used by auth.py)
# ---------------------------------------------------------------------------

def load_section(cursor, section_id):
    cursor.execute("""SELECT s.id, s.section_name, s.year_level, s.program_id, s.is_active, s.max_students,
                             p.program_code
                      FROM sections s LEFT JOIN programs p ON p.program_id = s.program_id WHERE s.id = %s""",
                   (section_id,))
    row = cursor.fetchone()
    if row is not None and not isinstance(row, dict):
        keys = ('id', 'section_name', 'year_level', 'program_id', 'is_active', 'max_students', 'program_code')
        row = dict(zip(keys, row))
    return row


def program_id_for_title(cursor, title):
    cursor.execute("SELECT program_id FROM programs WHERE TRIM(title) = TRIM(%s)", (title or '',))
    row = cursor.fetchone()
    if not row:
        return None
    return row['program_id'] if isinstance(row, dict) else row[0]


def assert_section_allowed(cursor, section_id, student_year_level, program_title=None, program_id=None):
    """Raise SectionRuleError unless the placement follows the year-level rule."""
    try:
        sid = int(section_id)
    except (TypeError, ValueError):
        raise SectionRuleError('Choose a valid section.')
    sec = load_section(cursor, sid)
    pid = program_id if program_id is not None else (program_id_for_title(cursor, program_title) if program_title else None)
    err = check_section_for_student(sec, student_year_level, pid)
    if err:
        raise SectionRuleError(err)
    return sec


def same_year_sections(sections, student_year_level):
    """Only the sections a student of that year may join (for dropdowns / auto placement)."""
    want = year_number(student_year_level)
    out = []
    for s in sections:
        get = (lambda k, d=None: s.get(k, d)) if isinstance(s, dict) else (lambda k, d=None: getattr(s, k, d))
        try:
            y = section_year(get('section_name') or get('name'), get('year_level'))
        except SectionRuleError:
            continue
        if want is not None and y == want:
            out.append(s)
    return out
