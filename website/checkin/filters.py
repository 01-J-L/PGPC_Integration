"""Filters for the Enrollment Check-in queue and the Checklist Approval pages
(2026-11 audit, 2.4 / 3.3 / 3.5).

Every filter is optional and they combine with AND. The functions are pure (they work
on the row dicts the service already builds), so they are unit-tested without MySQL.
"""

import re

FILTER_KEYS = ('program', 'year_level', 'academic_year', 'semester', 'section', 'enrollment_status', 'checklist_status',
               'approval_status', 'student_type', 'q')
UNASSIGNED = 'none'
PAGE_SIZES = (10, 25, 50, 100)


def read_filters(args):
    """Filter values from request.args (unknown keys ignored, values trimmed)."""
    f = {k: (args.get(k) or '').strip() for k in FILTER_KEYS}
    # the old pages used ?state= for the checklist state and ?show= for approvals
    if not f['checklist_status'] and args.get('state'):
        f['checklist_status'] = args.get('state').strip()
    if not f['approval_status'] and args.get('show'):
        f['approval_status'] = 'pending' if args.get('show') == 'pending' else ''
    return f


def _norm(v):
    return re.sub(r'\s+', ' ', str(v or '')).strip().lower()


def _year(v):
    from website.sections.year_rules import year_number
    n = year_number(v)
    return str(n) if n else _norm(v)


def _sem(v):
    s = _norm(v)
    if 'summer' in s or 'midyear' in s:
        return '3'
    if s.startswith('2') or 'second' in s:
        return '2'
    if s.startswith('1') or 'first' in s:
        return '1'
    return s


def matches_text(applicant, q, control_number=None):
    q = _norm(q)
    if not q:
        return True
    get = (lambda k: applicant.get(k)) if isinstance(applicant, dict) else (lambda k: getattr(applicant, k, None))
    hay = [get('old_student_id'), get('control_number'), control_number, get('last_name'), get('first_name'),
           '%s, %s' % (get('last_name') or '', get('first_name') or ''),
           '%s %s' % (get('first_name') or '', get('last_name') or ''), get('email_address')]
    return any(q in _norm(h) for h in hay if h)


def row_matches(row, f, kind_of=None):
    """row: {'applicant', 'cl' (checklist), 'state' (optional), 'items' (optional)}."""
    a = row['applicant']
    get = (lambda k: a.get(k)) if isinstance(a, dict) else (lambda k: getattr(a, k, None))
    if f.get('program') and _norm(get('program_choice')) != _norm(f['program']):
        return False
    if f.get('year_level') and _year(get('enrollment_year_level')) != _year(f['year_level']):
        return False
    if f.get('academic_year') and _norm(get('academic_year')) != _norm(f['academic_year']):
        return False
    if f.get('semester') and _sem(get('enrollment_semester')) != _sem(f['semester']):
        return False
    if f.get('section'):
        sid = get('section_id')
        if f['section'] == UNASSIGNED:
            if sid:
                return False
        elif str(sid or '') != f['section']:
            return False
    if f.get('enrollment_status') and _norm(get('application_status')) != _norm(f['enrollment_status']):
        return False
    if f.get('checklist_status') and row.get('state') and row['state'] != f['checklist_status']:
        return False
    if f.get('student_type'):
        kind = (row.get('cl') or {}).get('kind') or (kind_of(a) if kind_of else None)
        if kind and kind != f['student_type']:
            return False
    if f.get('q') and not matches_text(a, f['q'], (row.get('cl') or {}).get('control_number')):
        return False
    return True


def filter_items(items, approval_status):
    """Checklist lines of one student by approval state ('' = all, 'pending', 'approved')."""
    if approval_status == 'pending':
        return [i for i in items if not i.get('met')]
    if approval_status == 'approved':
        return [i for i in items if i.get('met')]
    return list(items)


def page_window(total, page, per_page):
    """Page numbers for `total` rows without materialising them (SQL LIMIT/OFFSET).
    Returns paginate()'s dict with 'offset' and an empty 'rows'."""
    info = paginate(range(total), page, per_page)
    info['rows'] = []
    info['offset'] = info['first'] - 1 if total else 0
    return info


def paginate(rows, page, per_page):
    try:
        per_page = int(per_page)
    except (TypeError, ValueError):
        per_page = PAGE_SIZES[0]
    if per_page not in PAGE_SIZES:
        per_page = PAGE_SIZES[0]
    total = len(rows)
    pages = max(1, (total + per_page - 1) // per_page)
    try:
        page = int(page)
    except (TypeError, ValueError):
        page = 1
    page = min(max(page, 1), pages)
    start = (page - 1) * per_page
    return {'rows': list(rows[start:start + per_page]), 'page': page, 'pages': pages, 'per_page': per_page, 'total': total,
            'first': start + 1 if total else 0, 'last': min(start + per_page, total)}


def section_options(rows, f, label_of):
    """Round 2 (5.4): the Section dropdown. Each real section once (keyed by its id,
    never by its bare name, so "1A" of two programs are two entries and one section is
    never listed three times), only sections that students matching the chosen
    program / year level / academic year / semester actually belong to.
    label_of(applicant) -> "BSCS 1A" (or None). Returns [(id, label)] sorted by label."""
    scope = {k: f.get(k) for k in ('program', 'year_level', 'academic_year', 'semester') if f.get(k)}
    seen = {}
    for r in rows:
        a = r['applicant']
        get = (lambda k: a.get(k)) if isinstance(a, dict) else (lambda k: getattr(a, k, None))
        sid = get('section_id')
        if not sid or sid in seen:
            continue
        if scope and not row_matches({'applicant': a}, scope):
            continue
        label = label_of(a)
        if label:
            seen[sid] = label
    return sorted(((str(k), v) for k, v in seen.items()), key=lambda kv: (kv[1], kv[0]))


def options(rows):
    """Distinct values present in the unfiltered rows, for the dropdowns."""
    progs, ays = set(), set()
    for r in rows:
        a = r['applicant']
        get = (lambda k: a.get(k)) if isinstance(a, dict) else (lambda k: getattr(a, k, None))
        if get('program_choice'):
            progs.add(get('program_choice').strip())
        if get('academic_year'):
            ays.add(str(get('academic_year')).strip())
    return {'programs': sorted(progs), 'academic_years': sorted(ays, reverse=True),
            'year_levels': ['1st Year', '2nd Year', '3rd Year', '4th Year', '5th Year'],
            'semesters': ['1st Semester', '2nd Semester', 'Summer'],
            'enrollment_statuses': ['Enrolling', 'Enrolled'],
            'checklist_statuses': [('pending', 'Missing items'), ('ready', 'Ready for check-in'), ('checked_in', 'Checked in')],
            'approval_statuses': [('', 'All'), ('pending', 'Waiting for approval'), ('approved', 'Approved')],
            'student_types': [('new', 'New'), ('existing', 'Existing')]}
