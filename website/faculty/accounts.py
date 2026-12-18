"""2026-12-H (CR-5): accounts managed from the faculty portal (administrator only).

Only Dean, Program Chair and Teacher accounts of the faculty system exist here. `get_managed()` is
the single way a route turns an id from the URL into an account: enrollment staff, the
administrator and the superadmin answer 404.

Deactivate, do not delete: a deactivated account (users.status = 'inactive') cannot sign in and is
signed out on its next request, and everything it produced stays. A real delete is possible only
while the account has no grades, classes, schedule or payroll (substitution) records. Grades are
never deleted with an account. Callers commit.
"""

from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from website import db
from website.admin_tools.common import Actor, audit
from website.faculty import permissions as P
from website.models import User

MANAGED_ROLES = (P.TEACHER, P.CHAIR, P.DEAN)
ROLE_CHOICES = [(r, P.ROLE_LABELS[r]) for r in MANAGED_ROLES]
INACTIVE = 'inactive'
REASON_MIN = 5

# (label, table, columns): any row means the account has history
HISTORY = (
    ('grades', 'grades', ('faculty_id',)),
    ('classes', 'faculty_assignments', ('faculty_id',)),
    ('schedule', 'teaching_loads', ('user_id',)),
    ('payroll (substitution)', 'substitution_requests', ('original_teacher_id', 'substitute_teacher_id')),
)


class AccountError(Exception):
    pass


def managed_query():
    return User.query.filter(User.role.in_(MANAGED_ROLES), User.system == 'faculty')


def pending_query():
    # Two ways an account can await approval: registration left it 'pending',
    # or a legacy grading account was created without edit rights.
    return managed_query().filter(db.or_(User.status == 'pending', User.can_edit.is_(False)))


def get_managed(user_id, lock=False):
    q = managed_query().filter(User.id == user_id)
    return (q.with_for_update().populate_existing() if lock else q).first_or_404()


def actor_from(user):
    return Actor(user.full_name, user.role, user.id)


def _snapshot(u):
    return {'role': u.role, 'status': u.status, 'department': u.department, 'program_id': u.program_id,
            'username': u.username, 'dean_programs': held_program_ids(u.id)}


def held_program_ids(user_id):
    """Sorted ids of the programs a dean holds (dean_programs)."""
    from website.models import DeanProgram
    if user_id is None:
        return []
    return sorted(p for (p,) in db.session.query(DeanProgram.program_id).filter(DeanProgram.user_id == user_id).all())


def set_held_programs(user, programs):
    """Replace the programs a dean holds; an empty list for every other role."""
    from flask import g
    from website.models import DeanProgram
    DeanProgram.query.filter_by(user_id=user.id).delete()
    for program in programs:
        db.session.add(DeanProgram(user_id=user.id, program_id=program.id))
    db.session.flush()
    g.pop('_dean_programs', None)


def _audit(action, actor, user, before, reason=None, after=None):
    audit(action, actor, {'user_id': user.id, 'name': user.full_name, 'email': user.email, 'before': before,
                          'after': after if after is not None else _snapshot(user), 'reason': reason})


def _reason(value):
    value = (value or '').strip()
    if len(value) < REASON_MIN:
        raise AccountError('Give a reason (at least %d characters).' % REASON_MIN)
    return value


def history_of(user_id, lock=False):
    """['3 grades', '2 schedule', ...]: why the account cannot be deleted (empty = it can)."""
    out = []
    for label, table, cols in HISTORY:
        n = db.session.execute(text('SELECT COUNT(*) FROM `%s` WHERE %s%s' % (
            table, ' OR '.join('`%s` = :u' % c for c in cols), ' LOCK IN SHARE MODE' if lock else '')), {'u': user_id}).scalar()
        if n:
            out.append('%d %s' % (n, label))
    return out


def ids_with_history(user_ids):
    """Which of these accounts have history: one query per table, none per account."""
    ids = [int(i) for i in user_ids]
    found = set()
    if not ids:
        return found
    marks = ', '.join(str(i) for i in ids)
    for _, table, cols in HISTORY:
        for c in cols:
            found.update(r[0] for r in db.session.execute(text(
                'SELECT DISTINCT `%s` FROM `%s` WHERE `%s` IN (%s)' % (c, table, c, marks))))
    return found


def role_fields(role, department, program, held=None):
    """Validated (department, program_id) for a role: a dean needs the programs held (`held`, Program
    rows; or, as before, a department), a chair a program."""
    if role not in MANAGED_ROLES:
        raise AccountError('Choose Dean, Program Chair or Teacher.')
    department = (department or '').strip().upper() or None
    if role == P.DEAN:
        if held:
            return None, None                      # the programs are the scope; no department needed
        if department not in P.DEPARTMENT_PROGRAMS:
            raise AccountError('Choose the programs the dean holds.')
        return department, None
    if role == P.CHAIR and program is None:
        raise AccountError('Choose the program of the Program Chair.')
    return None, program.id if program is not None else None


def change_role(actor, user_id, role, department, program, reason, held=None):
    u = get_managed(user_id, lock=True)
    reason = _reason(reason)
    held = list(held or []) if role == P.DEAN else []
    dept, program_id = role_fields(role, department, program, held)
    before = _snapshot(u)
    u.role, u.department, u.program_id = role, dept, program_id
    set_held_programs(u, held)
    if role == P.CHAIR and not u.expertise_type:
        u.expertise_type = 'PROFED'
    if _snapshot(u) == before:
        raise AccountError('Nothing changed.')
    _audit('faculty_role_change', actor, u, before, reason)
    return u


def deactivate(actor, user_id, reason):
    u = get_managed(user_id, lock=True)
    reason = _reason(reason)
    if u.status == INACTIVE:
        raise AccountError('%s is already deactivated.' % u.full_name)
    before = _snapshot(u)
    u.status = INACTIVE
    _audit('faculty_deactivate', actor, u, before, reason)
    return u


def may_reset_password(target, user=None):
    """The administrator resets any managed account; a dean resets teachers and program chairs of
    the own programs, and GenEd teachers. Nobody resets their own password here."""
    from flask_login import current_user
    user = current_user if user is None else user
    if target is None or target.id == getattr(user, 'id', None) or not P.can('users.reset_password', user):
        return False
    if P.role_of(user) in P.ADMIN_ROLES:
        return True
    if target.role not in (P.TEACHER, P.CHAIR):
        return False
    if target.role == P.TEACHER and (target.expertise_type or '').upper() in ('GENED', 'MINOR'):
        return True
    code = (target.program.program_code or '').upper() if target.program else ''
    return bool(code) and code in (P.program_scope(user) or set())


def reset_password(actor, user_id, password, confirm, reason):
    """Set a new password typed by the administrator or dean; the reason is audited, never the password."""
    from website.passwords import password_error
    u = get_managed(user_id, lock=True)
    if not may_reset_password(u):
        raise AccountError('You cannot reset the password of %s.' % u.full_name)
    reason = _reason(reason)
    problem = password_error(password)
    if problem:
        raise AccountError(problem)
    if password != confirm:
        raise AccountError('The two passwords do not match.')
    u.set_password(password)
    _audit('faculty_password_reset', actor, u, _snapshot(u), reason)
    return u


def _generated_password(length=10):
    """A random password that is easy to read in an e-mail (no 0/O, 1/l/I) and meets passwords.password_error."""
    import secrets
    alphabet = 'ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnpqrstuvwxyz23456789'
    return ''.join(secrets.choice(alphabet) for _ in range(length))


def email_new_password(actor, user_id, reason, sign_in_url=None):
    """2026-12: reset to a generated password and e-mail it to the account's own address. Same rule as reset_password
    (who may do it). The password is never shown to the administrator nor audited. If the e-mail cannot be sent an
    AccountError is raised: the caller rolls back, so the old password keeps working. The caller commits."""
    from website.mailer import send_email
    u = get_managed(user_id, lock=True)
    if not may_reset_password(u):
        raise AccountError('You cannot reset the password of %s.' % u.full_name)
    reason = _reason(reason)
    email = (u.email or '').strip()
    if not email or '@' not in email:
        raise AccountError('%s has no e-mail address. Add one in their profile first.' % u.full_name)
    password = _generated_password()
    u.set_password(password)
    db.session.flush()
    body = ('Dear %s,\n\nYour password for the PGPC Faculty System was reset by the %s.\n\n'
            'Sign-in e-mail: %s\nNew password: %s\n\n%s'
            'Please sign in and change this password from your profile.\n'
            'If you did not ask for this, contact the administrator.\n'
            % (u.full_name, 'administrator' if P.role_of() in P.ADMIN_ROLES else 'dean', email, password,
               ('Sign in here: %s\n\n' % sign_in_url) if sign_in_url else ''))
    if not send_email('Your new password - PGPC Faculty System', [email], text_body=body):
        raise AccountError('The e-mail to %s could not be sent, so the password was NOT changed. Check the mail '
                           'settings and try again.' % email)
    _audit('faculty_password_emailed', actor, u, _snapshot(u), reason)
    return u


def reactivate(actor, user_id):
    u = get_managed(user_id, lock=True)
    if u.status != INACTIVE:
        raise AccountError('%s is not deactivated.' % u.full_name)
    before = _snapshot(u)
    u.status = 'active'
    _audit('faculty_reactivate', actor, u, before)
    return u


def approve(actor, user_id):
    u = get_managed(user_id, lock=True)
    if u.status != 'pending' and u.can_edit:
        raise AccountError('%s is not waiting for approval.' % u.full_name)
    before = _snapshot(u)
    u.status, u.can_edit = 'active', True
    _audit('faculty_approve', actor, u, before)
    return u


def delete(actor, user_id):
    """Only an account without any history. Never touches `grades`."""
    u = get_managed(user_id, lock=True)
    history = history_of(u.id, lock=True)
    if history:
        raise AccountError('%s cannot be deleted: the account has %s. Deactivate it instead; the records stay.'
                           % (u.full_name, ', '.join(history)))
    name = u.full_name
    _audit('faculty_delete', actor, u, _snapshot(u), after={})
    db.session.execute(text('DELETE FROM notifications WHERE user_id = :u'), {'u': u.id})
    db.session.flush()
    try:
        db.session.execute(text('DELETE FROM users WHERE id = :u'), {'u': u.id})
    except IntegrityError:
        raise AccountError('%s cannot be deleted because other records still use the account. Deactivate it instead.' % name)
    db.session.expunge(u)
    return name


def bootstrap_admin(username, password, initial_password):
    """First deployment only: no 'admin' account exists and the password equals ADMIN_INITIAL_PASSWORD of the
    server's .env. The same account the enrollment sign-in creates (auth.admin_login); only the hash is stored."""
    if username != 'admin' or not initial_password or password != initial_password:
        return None
    if User.query.filter_by(username='admin').first() is not None:
        return None
    u = User(username='admin', email='admin@pgpc.local', role='admin', status='active', system='admission',
             full_name='System Administrator', can_edit=True)
    u.set_password(initial_password)
    db.session.add(u)
    db.session.commit()
    return u
