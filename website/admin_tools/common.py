"""2026-12-D admin tools: shared helpers (roles, actor, errors, audit)."""

import json
from datetime import datetime

from flask import session

from website import db

ADMIN_ROLES = ('admin',)
STAFF_EDIT_ROLES = ('admin', 'registrar')           # F3 edit student, F4 transfer, F2 masterlist, F11 reopen
MASTERLIST_VIEW_ROLES = ('admin', 'registrar', 'dean')


class AdminToolError(Exception):
    def __init__(self, *messages):
        self.messages = [m for m in messages if m]
        super().__init__('; '.join(self.messages))


class Actor:
    def __init__(self, name, role, user_id=None):
        self.name = name or 'unknown'
        self.role = (role or '').strip().lower()
        self.user_id = user_id


def current_actor():
    role = 'superadmin' if session.get('is_superadmin') and session.get('user_role') not in STAFF_EDIT_ROLES \
        else session.get('user_role')
    return Actor(session.get('user_name'), role, session.get('user_id'))


def role_ok(roles):
    """Server-side role check. The superadmin may use every admin tool."""
    if session.get('is_superadmin'):
        return True
    return (session.get('user_role') or '').strip().lower() in roles


def audit(action, actor, details, applicant_id=None, student_user_id=None, term_id=None):
    from website.models import EnrollmentAuditLog
    db.session.add(EnrollmentAuditLog(
        action=action[:40], applicant_id=applicant_id, student_user_id=student_user_id, academic_term_id=term_id,
        details=json.dumps(details, default=str, ensure_ascii=False), performed_by=actor.name[:150],
        performed_role=(actor.role or '')[:30], performed_at=datetime.now()))


def active_term():
    from website.models import AcademicTerm
    return AcademicTerm.query.filter_by(is_active=True).first()
