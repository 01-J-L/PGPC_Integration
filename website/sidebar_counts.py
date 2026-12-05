"""Sidebar counters for the staff layouts (2026-11 audit round 2, 2.2).

The counters used to come from a `stats` variable that only some routes passed (and
computed by loading EVERY application with all its columns), so they vanished on
Registration Forms, Enrollment Check-in, Control Numbers, Grade Release ... This module
is the single source: one aggregate query (plus a few small counts), injected into
every template by a context processor, cached for a few seconds per worker and dropped
after any staff POST so a change shows on the next page.
"""

import threading
import time

from flask import g, request, session
from sqlalchemy import text

STAFF_ROLES = ('admin', 'registrar', 'guidance', 'osa', 'secretary', 'president', 'cashier', 'accounting')
TTL_SECONDS = 15
ZERO = {k: 0 for k in ('pending', 'approved', 'scheduled', 'rejected', 'passed', 'failed', 'not_taken', 'enrolling',
                        'enrolled', 'dropped', 'not_enrolled', 'eligible_for_enrollment', 'total_applications',
                        'regforms_draft', 'regforms_finalized', 'checkin_waiting', 'control_numbers', 'grade_holds',
                        'registered_accounts', 'unread_messages')}

_cache = {}
_lock = threading.Lock()


# Same rules as auth._get_all_applications_and_stats (kept in step on purpose).
_SCHEDULED = ("(a.application_status = 'Scheduled' OR (a.application_status = 'Approved' AND a.permit_exam_date IS NOT NULL "
              "AND a.permit_exam_time IS NOT NULL AND COALESCE(a.permit_testing_room, '') <> '')) "
              "AND COALESCE(a.exam_status, '') <> 'Not Taken'")

APPLICATION_COUNTS_SQL = f"""
SELECT COUNT(*) AS total_applications,
       COALESCE(SUM(a.application_status = 'Pending'), 0) AS pending,
       COALESCE(SUM(a.application_status = 'Approved' AND NOT ({_SCHEDULED})), 0) AS approved,
       COALESCE(SUM({_SCHEDULED}), 0) AS scheduled,
       COALESCE(SUM(a.application_status = 'Rejected'), 0) AS rejected,
       COALESCE(SUM(a.application_status = 'Passed'), 0) AS passed,
       COALESCE(SUM(a.application_status = 'Failed'), 0) AS failed,
       COALESCE(SUM(a.exam_status = 'Not Taken'), 0) AS not_taken,
       COALESCE(SUM(a.application_status = 'Enrolling'), 0) AS enrolling,
       COALESCE(SUM(a.application_status = 'Enrolled'), 0) AS enrolled,
       COALESCE(SUM(a.application_status = 'Dropped'), 0) AS dropped,
       COALESCE(SUM(a.application_status = 'Not Enrolled'), 0) AS not_enrolled,
       COALESCE(SUM(a.application_status = 'Eligible for Enrollment'), 0) AS eligible_for_enrollment
FROM applicants a
"""


def _compute(role):
    from website import db
    out = dict(ZERO)
    row = db.session.execute(text(APPLICATION_COUNTS_SQL)).mappings().first()
    if row:
        out.update({k: int(v or 0) for k, v in row.items()})
    term_id = db.session.execute(text("SELECT id FROM academic_terms WHERE is_active = 1 LIMIT 1")).scalar()
    if term_id:
        forms = db.session.execute(text(
            "SELECT COALESCE(SUM(status = 'draft'), 0), COALESCE(SUM(status = 'finalized'), 0) "
            "FROM registration_forms WHERE academic_term_id = :t"), {'t': term_id}).first()
        out['regforms_draft'], out['regforms_finalized'] = int(forms[0] or 0), int(forms[1] or 0)
        # finalized form for the active term, still Enrolling, not checked in yet
        out['checkin_waiting'] = int(db.session.execute(text(
            "SELECT COUNT(DISTINCT f.student_user_id) FROM registration_forms f "
            "JOIN applicants a ON a.applicant_id = f.applicant_id AND a.application_status = 'Enrolling' "
            "LEFT JOIN enrollment_checkins c ON c.student_user_id = f.student_user_id "
            "     AND c.academic_term_id = f.academic_term_id AND c.active = 1 "
            "WHERE f.academic_term_id = :t AND f.status = 'finalized' AND c.id IS NULL"), {'t': term_id}).scalar() or 0)
        out['control_numbers'] = int(db.session.execute(text(
            "SELECT COUNT(*) FROM control_numbers WHERE academic_term_id = :t"), {'t': term_id}).scalar() or 0)
    out['grade_holds'] = int(db.session.execute(text(
        "SELECT COUNT(*) FROM grade_holds WHERE lifted_at IS NULL")).scalar() or 0)
    # Accounts created by students who never submitted a form (no applicant row)
    out['registered_accounts'] = int(db.session.execute(text(
        "SELECT COUNT(*) FROM student_users su WHERE NOT EXISTS "
        "(SELECT 1 FROM applicants a WHERE a.student_user_id = su.id)")).scalar() or 0)
    if role:
        try:
            with db.session.begin_nested():
                out['unread_messages'] = int(db.session.execute(text(
                    "SELECT COUNT(*) FROM application_messages WHERE sender_type = 'student' AND is_read = 0 "
                    "AND admin_role = :r AND deleted_at IS NULL"), {'r': role}).scalar() or 0)
        except Exception:               # before migration 0013 (no deleted_at column yet)
            out['unread_messages'] = int(db.session.execute(text(
                "SELECT COUNT(*) FROM application_messages WHERE sender_type = 'student' AND is_read = 0 "
                "AND admin_role = :r"), {'r': role}).scalar() or 0)
    return out


def get_counts():
    """Counters for the logged-in staff member's role ({} for everyone else)."""
    role = session.get('user_role')
    if role not in STAFF_ROLES:
        return {}
    if hasattr(g, '_sidebar_counts'):
        return g._sidebar_counts
    now = time.monotonic()
    with _lock:
        hit = _cache.get(role)
        if hit and now - hit[0] < TTL_SECONDS:
            g._sidebar_counts = hit[1]
            return hit[1]
    try:
        counts = _compute(role)
    except Exception as e:                      # counters must never break a page
        print(f"[WARN] sidebar counters unavailable: {e}")
        try:
            from website import db
            db.session.rollback()
        except Exception:
            pass
        counts = dict(ZERO)
    with _lock:
        _cache[role] = (now, counts)
    g._sidebar_counts = counts
    return counts


def invalidate():
    with _lock:
        _cache.clear()


def init_app(app):
    @app.context_processor
    def _inject_sidebar_counts():
        # lazy: computed only if the template actually reads a counter
        return {'sidebar_counts': _LazyCounts()}

    @app.after_request
    def _drop_counts_after_change(resp):
        if request.method in ('POST', 'PUT', 'PATCH', 'DELETE') and session.get('user_role') in STAFF_ROLES:
            invalidate()
        return resp


class _LazyCounts:
    """Mapping that queries the counters on first use."""

    def _data(self):
        return get_counts() or dict(ZERO)

    def __getattr__(self, name):
        if name.startswith('_'):
            raise AttributeError(name)
        return self._data().get(name, 0)

    def __getitem__(self, name):
        return self._data().get(name, 0)

    def get(self, name, default=0):
        return self._data().get(name, default)
