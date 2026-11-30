"""Bulk section capacity update for Manage Sections (2026-11 round 2, item 4.1).

Flow: the registrar filters (program, academic year, year level, semester), ticks
sections or "select all", types the new capacity and asks for a PREVIEW. The preview
lists every section with its old capacity, the new one and the students assigned
now. Sections whose assigned count is above the new capacity are flagged; the
update is refused until the registrar picks a resolution for them:

* ``skip``          leave those sections at their current capacity;
* ``raise_to_fit``  give those sections exactly the number of students they hold.

APPLY recomputes the same plan inside one transaction with the rows locked
(SELECT ... FOR UPDATE), so a student assigned between preview and apply cannot be
squeezed out. Every changed section is written to enrollment_audit_log with old and
new capacity and the user. Nothing is ever lowered below its assigned count silently.
"""
import json

MAX_CAPACITY = 500
RESOLUTIONS = ('skip', 'raise_to_fit')


class CapacityError(ValueError):
    pass


def parse_capacity(raw):
    """Positive whole number (1..MAX_CAPACITY); raises CapacityError."""
    if raw is None or isinstance(raw, bool):
        raise CapacityError("Enter the new capacity.")
    text = str(raw).strip()
    if not text.isdigit():
        raise CapacityError("Capacity must be a positive whole number.")
    value = int(text)
    if value < 1:
        raise CapacityError("Capacity must be at least 1.")
    if value > MAX_CAPACITY:
        raise CapacityError(f"Capacity cannot be more than {MAX_CAPACITY}.")
    return value


def parse_ids(raw):
    if not isinstance(raw, (list, tuple)) or not raw:
        raise CapacityError("Select at least one section.")
    try:
        ids = sorted({int(i) for i in raw})
    except (TypeError, ValueError):
        raise CapacityError("Invalid section selection.")
    if any(i <= 0 for i in ids):
        raise CapacityError("Invalid section selection.")
    return ids


def plan(rows, new_capacity, resolution=None):
    """Pure planning step. rows: dicts with id, label, max_students, assigned.

    Returns {'items': [...], 'changes': n, 'conflicts': n, 'blocked': bool}.
    Each item: id, label, old, new, assigned, action in
    ('update', 'unchanged', 'conflict', 'skip', 'raise_to_fit')."""
    if resolution not in (None, '') + RESOLUTIONS:
        raise CapacityError("Unknown resolution.")
    items, changes, conflicts = [], 0, 0
    for r in rows:
        old = int(r['max_students'] or 0)
        assigned = int(r['assigned'] or 0)
        target = new_capacity
        if assigned > new_capacity:
            conflicts += 1
            if resolution == 'skip':
                action, target = 'skip', old
            elif resolution == 'raise_to_fit':
                target = assigned
                action = 'raise_to_fit' if target != old else 'unchanged'
            else:
                action = 'conflict'
        else:
            action = 'update' if target != old else 'unchanged'
        if action in ('update', 'raise_to_fit'):
            changes += 1
        items.append({'id': r['id'], 'label': r.get('label') or str(r['id']), 'old': old, 'new': target,
                      'assigned': assigned, 'action': action})
    blocked = any(i['action'] == 'conflict' for i in items)
    return {'items': items, 'changes': 0 if blocked else changes, 'conflicts': conflicts, 'blocked': blocked}


_SECTION_SQL = (
    "SELECT s.id, s.section_name, s.year_level, s.school_year, s.semester, s.max_students, "
    "p.program_code, (SELECT COUNT(*) FROM applicants a WHERE a.section_id = s.id) AS assigned "
    "FROM sections s JOIN programs p ON p.program_id = s.program_id "
    "WHERE s.id IN ({ids}) ORDER BY p.program_code, s.year_level, s.section_name")


def _load(cursor, ids, lock=False):
    sql = _SECTION_SQL.format(ids=', '.join(['%s'] * len(ids)))
    if lock:
        sql += " FOR UPDATE"
    cursor.execute(sql, tuple(ids))
    rows = cursor.fetchall()
    for r in rows:
        r['label'] = f"{r['program_code']} {r['section_name']}".strip() + \
            (f" ({r['school_year']}, Sem {r['semester']})" if r.get('school_year') else '')
    return rows


def preview(cursor, ids, new_capacity, resolution=None):
    rows = _load(cursor, ids)
    if len(rows) != len(ids):
        raise CapacityError("Some selected sections no longer exist. Reload the page.")
    return plan(rows, new_capacity, resolution)


def apply(conn, ids, new_capacity, resolution, actor_name, actor_role):
    """Apply in one transaction. Returns the plan with 'updated' (count)."""
    cur = conn.cursor(dictionary=True)
    try:
        rows = _load(cur, ids, lock=True)
        if len(rows) != len(ids):
            raise CapacityError("Some selected sections no longer exist. Reload the page.")
        result = plan(rows, new_capacity, resolution)
        if result['blocked']:
            conn.rollback()
            return dict(result, updated=0)
        updated = 0
        for item in result['items']:
            if item['action'] not in ('update', 'raise_to_fit'):
                continue
            cur.execute("UPDATE sections SET max_students = %s WHERE id = %s AND max_students <=> %s",
                        (item['new'], item['id'], item['old']))
            if cur.rowcount != 1:
                raise CapacityError(f"{item['label']} changed while you were reviewing it. Preview again.")
            updated += 1
        cur.execute(
            "INSERT INTO enrollment_audit_log (action, details, performed_by, performed_role, performed_at) "
            "VALUES ('section_capacity_bulk', %s, %s, %s, NOW())",
            (json.dumps({'requested_capacity': new_capacity, 'resolution': resolution or None, 'updated': updated,
                         'sections': [{k: i[k] for k in ('id', 'label', 'old', 'new', 'assigned', 'action')}
                                      for i in result['items']]}, default=str),
             (actor_name or '')[:150], (actor_role or '')[:30]))
        conn.commit()
        return dict(result, updated=updated)
    except Exception:
        conn.rollback()
        raise
    finally:
        cur.close()
