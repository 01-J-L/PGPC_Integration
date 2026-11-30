"""Messenger rules shared by the student and office chat screens (2026-11 round 2).

* A message may be EDITED for 15 minutes after it was sent, by its sender or by an
  administrator (role ``admin`` / superadmin). The window is checked on the server
  against the database clock, inside the same transaction as the update.
* A message is DELETED softly: ``deleted_at`` / ``deleted_by`` are set and the row is
  kept. Sender, administrator: any time.
* Every edit and delete writes the previous text to ``enrollment_audit_log``
  (action ``message_edit`` / ``message_delete``), so the original is never lost.
* Every list, thread, last-message preview and unread counter ignores deleted rows
  (``live_filter()``).

The columns come from migration 0013. Until it is applied the screens keep working
(``has_lifecycle_columns()`` is False): edit/delete answer "not available yet".
"""
import datetime
import json
import threading

from flask import session

EDIT_WINDOW_MINUTES = 15
OFFICE_ROLES = ('registrar', 'guidance', 'osa', 'admin')
STUDENT_DEPARTMENTS = ('registrar', 'guidance', 'osa')
MAX_LENGTH = 5000

_lock = threading.Lock()
_columns_ok = None


def has_lifecycle_columns(cursor):
    """True once migration 0013 added edited_at / deleted_at (cached per process)."""
    global _columns_ok
    if _columns_ok:
        return True
    cursor.execute("SELECT COUNT(*) AS n FROM information_schema.COLUMNS WHERE TABLE_SCHEMA = DATABASE() "
                   "AND TABLE_NAME = 'application_messages' AND COLUMN_NAME IN ('deleted_at', 'edited_at', 'sender_user_id')")
    row = cursor.fetchone()
    n = row['n'] if isinstance(row, dict) else row[0]
    with _lock:
        _columns_ok = (n == 3)
    return _columns_ok


def live_filter(cursor, alias=''):
    """SQL fragment that hides soft-deleted messages ('' before migration 0013)."""
    col = f"{alias}.deleted_at" if alias else "deleted_at"
    return f" AND {col} IS NULL" if has_lifecycle_columns(cursor) else ""


def clean_text(raw):
    """Server-side validation of a message body: (text, error)."""
    text = (raw or '').strip()
    if not text:
        return None, "Please type a message."
    if len(text) > MAX_LENGTH:
        return None, f"A message can have at most {MAX_LENGTH} characters."
    return text, None


def current_actor():
    """Who is acting, from the session: dict or None."""
    if session.get('student_id'):
        return {'kind': 'student', 'id': session['student_id'], 'role': 'student',
                'name': session.get('student_email'), 'is_admin': False}
    role = session.get('user_role')
    if role in OFFICE_ROLES or session.get('is_superadmin'):
        return {'kind': 'staff', 'id': session.get('user_id'), 'role': role,
                'name': session.get('user_name'),
                'is_admin': bool(session.get('is_superadmin')) or role == 'admin'}
    return None


def is_owner(msg, actor, applicant_student_user_id=None):
    """Did `actor` send `msg`? Rows written before migration 0013 have no
    sender_user_id; then the student owns the student messages of their own
    applicant record, and staff own office messages carrying their role and name."""
    if actor is None:
        return False
    if actor['kind'] == 'student':
        if msg['sender_type'] != 'student':
            return False
        if msg.get('sender_user_id') is not None:
            return int(msg['sender_user_id']) == int(actor['id'])
        return applicant_student_user_id is not None and int(applicant_student_user_id) == int(actor['id'])
    if msg['sender_type'] != 'admin':
        return False
    if msg.get('sender_user_id') is not None:
        return actor['id'] is not None and int(msg['sender_user_id']) == int(actor['id'])
    return msg.get('admin_role') == actor['role'] and (msg.get('sender_name') or '') == (actor['name'] or '')


def edit_decision(msg, actor, now, applicant_student_user_id=None):
    """(allowed, reason). Pure: `now` is the database clock."""
    if msg.get('deleted_at'):
        return False, "This message was deleted."
    if not (is_owner(msg, actor, applicant_student_user_id) or (actor and actor['is_admin'])):
        return False, "You can only edit your own messages."
    created = msg.get('created_at')
    if created is None or now - created > datetime.timedelta(minutes=EDIT_WINDOW_MINUTES):
        return False, f"Messages can only be edited within {EDIT_WINDOW_MINUTES} minutes after sending."
    if now < created - datetime.timedelta(minutes=1):      # clock skew guard
        return False, "This message cannot be edited."
    return True, None


def delete_decision(msg, actor, applicant_student_user_id=None):
    if msg.get('deleted_at'):
        return False, "This message was already deleted."
    if not (is_owner(msg, actor, applicant_student_user_id) or (actor and actor['is_admin'])):
        return False, "You can only delete your own messages."
    return True, None


def can_edit_now(msg, actor, now, applicant_student_user_id=None):
    """For templates: show the Edit button?"""
    return edit_decision(msg, actor, now, applicant_student_user_id)[0]


def _load_for_update(cursor, message_id):
    cursor.execute("SELECT m.*, a.student_user_id AS applicant_student_user_id, NOW() AS db_now "
                   "FROM application_messages m JOIN applicants a ON a.applicant_id = m.applicant_id "
                   "WHERE m.id = %s FOR UPDATE", (message_id,))
    return cursor.fetchone()


def _thread_visible(msg, actor):
    """The actor may see this thread at all (office threads are private per role)."""
    if actor['kind'] == 'student':
        return int(msg['applicant_student_user_id']) == int(actor['id'])
    return actor['is_admin'] or msg.get('admin_role') == actor['role']


def _audit(cursor, action, msg, actor, details):
    cursor.execute(
        "INSERT INTO enrollment_audit_log (action, student_user_id, applicant_id, details, performed_by, "
        "performed_role, performed_at) VALUES (%s, %s, %s, %s, %s, %s, NOW())",
        (action, msg['applicant_student_user_id'], msg['applicant_id'], json.dumps(details, default=str),
         (actor['name'] or str(actor['id']))[:150], actor['role'][:30]))


def edit_message(conn, message_id, new_text, actor):
    """Edit inside one transaction. Returns (ok, message, http_status)."""
    text, err = clean_text(new_text)
    if err:
        return False, err, 400
    if actor is None:
        return False, "Please log in again.", 401
    cur = conn.cursor(dictionary=True)
    try:
        if not has_lifecycle_columns(cur):
            return False, "Editing messages needs database migration 0013.", 503
        conn.commit()                       # end the metadata read; FOR UPDATE opens the transaction
        msg = _load_for_update(cur, message_id)
        if not msg or not _thread_visible(msg, actor):
            conn.rollback()
            return False, "Message not found.", 404
        ok, reason = edit_decision(msg, actor, msg['db_now'], msg['applicant_student_user_id'])
        if not ok:
            conn.rollback()
            return False, reason, 403
        if text == msg['message_text']:
            conn.rollback()
            return True, "No change.", 200
        _audit(cur, 'message_edit', msg, actor, {
            'message_id': msg['id'], 'thread': msg['admin_role'], 'sender_type': msg['sender_type'],
            'before': msg['message_text'], 'after': text, 'sent_at': msg['created_at']})
        cur.execute("UPDATE application_messages SET message_text = %s, edited_at = NOW() WHERE id = %s",
                    (text, message_id))
        conn.commit()
        return True, "Message edited.", 200
    except Exception:
        conn.rollback()
        raise
    finally:
        cur.close()


def delete_message(conn, message_id, actor):
    """Soft delete inside one transaction. Returns (ok, message, http_status)."""
    if actor is None:
        return False, "Please log in again.", 401
    cur = conn.cursor(dictionary=True)
    try:
        if not has_lifecycle_columns(cur):
            return False, "Deleting messages needs database migration 0013.", 503
        conn.commit()                       # end the metadata read; FOR UPDATE opens the transaction
        msg = _load_for_update(cur, message_id)
        if not msg or not _thread_visible(msg, actor):
            conn.rollback()
            return False, "Message not found.", 404
        ok, reason = delete_decision(msg, actor, msg['applicant_student_user_id'])
        if not ok:
            conn.rollback()
            return False, reason, 403
        _audit(cur, 'message_delete', msg, actor, {
            'message_id': msg['id'], 'thread': msg['admin_role'], 'sender_type': msg['sender_type'],
            'text': msg['message_text'], 'sent_at': msg['created_at']})
        cur.execute("UPDATE application_messages SET deleted_at = NOW(), deleted_by = %s WHERE id = %s",
                    ((actor['name'] or str(actor['id']))[:150], message_id))
        conn.commit()
        return True, "Message deleted.", 200
    except Exception:
        conn.rollback()
        raise
    finally:
        cur.close()


def db_now(cursor):
    cursor.execute("SELECT NOW() AS now")
    row = cursor.fetchone()
    return row['now'] if isinstance(row, dict) else row[0]
