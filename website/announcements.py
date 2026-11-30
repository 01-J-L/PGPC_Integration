"""Announcements (2026-11 round 2, item 8.2): category, "important" flag, detail page.

The two columns come from migration 0013 (``category``, ``is_important``). Until it is
applied everything keeps working without them (``has_extra_columns()`` is False):
the category shows as "Announcement" and nothing is highlighted.
"""
import re
import threading
from html import unescape

CATEGORIES = ('Announcement', 'Enrollment', 'Academic', 'Event', 'Advisory', 'Scholarship', 'Holiday')
DEFAULT_CATEGORY = 'Announcement'
TITLE_MAX = 255
CONTENT_MAX = 20000
EXCERPT_LEN = 180

_lock = threading.Lock()
_columns_ok = None


def has_extra_columns(cursor):
    global _columns_ok
    if _columns_ok:
        return True
    cursor.execute("SELECT COUNT(*) AS n FROM information_schema.COLUMNS WHERE TABLE_SCHEMA = DATABASE() "
                   "AND TABLE_NAME = 'announcements' AND COLUMN_NAME IN ('category', 'is_important')")
    row = cursor.fetchone()
    n = row['n'] if isinstance(row, dict) else row[0]
    with _lock:
        _columns_ok = (n == 2)
    return _columns_ok


def clean_form(form):
    """Server-side validation. Returns (data, errors)."""
    errors = []
    title = re.sub(r'\s+', ' ', (form.get('title') or '')).strip()
    content = (form.get('content') or '').strip()
    category = (form.get('category') or DEFAULT_CATEGORY).strip()
    if not title:
        errors.append('Enter a title.')
    elif len(title) > TITLE_MAX:
        errors.append(f'The title can have at most {TITLE_MAX} characters.')
    if not content:
        errors.append('Enter the announcement text.')
    elif len(content) > CONTENT_MAX:
        errors.append(f'The text can have at most {CONTENT_MAX} characters.')
    if category not in CATEGORIES:
        errors.append('Choose a category from the list.')
    return {'title': title, 'content': content, 'category': category,
            'is_important': form.get('is_important') in ('1', 'on', 'true'),
            'is_active': 'is_active' in form}, errors


def plain_text(content):
    """Text without tags (the admin text may hold simple HTML)."""
    return re.sub(r'\s+', ' ', unescape(re.sub(r'<[^>]+>', ' ', content or ''))).strip()


def excerpt(content, length=EXCERPT_LEN):
    text = plain_text(content)
    if len(text) <= length:
        return text, False
    cut = text[:length].rsplit(' ', 1)[0].rstrip(',.;:')
    return cut + '…', True


def decorate(row):
    """Add display fields to an announcements row (dict)."""
    row = dict(row)
    row['category'] = row.get('category') or DEFAULT_CATEGORY
    row['is_important'] = bool(row.get('is_important'))
    row['excerpt'], row['truncated'] = excerpt(row.get('content'))
    return row


def public_list_sql(cursor):
    extra = ", category, is_important" if has_extra_columns(cursor) else ""
    order = "is_important DESC, created_at DESC" if extra else "created_at DESC"
    return (f"SELECT id, title, content, created_at, updated_at, image_filename{extra} FROM announcements "
            f"WHERE is_active = TRUE ORDER BY {order}")
