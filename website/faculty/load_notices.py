"""2026-12-I (3.6): tell a teacher about a class that was assigned, changed or removed.

The switch is the `system_settings` row `notify_faculty_on_assignment` (Faculty, System Settings; administrator only):

* no row   nobody has chosen yet: exactly as before this release (one e-mail per class when a schedule is published,
           a published class is edited, or a class is deleted from the teacher's grid). No in-app notice.
* '1'      ON: ONE in-app notification per teacher and per save / publish, and one e-mail copy of it.
* '0'      OFF: no notice of any kind, also not the older e-mails.

Use: collect the changes of one request in `Notices`, call `store()` before the commit (one bulk insert, so the notice and
the schedule are saved together or not at all) and `deliver()` after it. A draft class is nobody's class yet: only published
classes count. Nothing is sent when nothing changed, to the person who made the change, or to an account that is not active.
E-mail runs in the background after the commit: it can neither slow down nor break the save.
"""

import threading
from collections import defaultdict
from datetime import datetime

from website import db
from website.faculty.models import Notification, SystemSetting, User

FLAG = 'i6_assignment_notifications'
KEY = 'notify_faculty_on_assignment'
BEFORE, ON, OFF = 'before', 'on', 'off'
MAX_LINES = 15
TITLES = (('assigned', 'You were assigned %s:'), ('changed', '%s of your schedule changed:'), ('removed', '%s removed from your schedule:'))


def mode():
    from website import feature_flags
    if not feature_flags.enabled(FLAG):
        return BEFORE
    row = db.session.get(SystemSetting, KEY)
    value = (row.value or '').strip() if row is not None else ''
    return {'1': ON, '0': OFF}.get(value, BEFORE)


def snapshot(load, semester=None):
    """What the teacher is told about a class, taken before it changes."""
    return {'user_id': load.user_id, 'published': bool(load.is_published), 'code': load.course_code,
            'title': load.course_description or '', 'section': load.section, 'day': load.day, 'start': load.time_start,
            'end': load.time_end, 'room': load.room or '', 'year': load.school_year, 'semester': semester}


def describe(s):
    title = ' ' + s['title'] if s['title'] and s['title'] != s['code'] else ''
    at = '%s %s-%s' % (s['day'], s['start'].strftime('%I:%M %p').lstrip('0'), s['end'].strftime('%I:%M %p').lstrip('0'))
    return '%s - %s%s (%s%s)' % (s['section'], s['code'], title, at, ', ' + s['room'] if s['room'] else '')


def term_text(s):
    from website.terms import SEMESTER_LABELS
    return ' '.join(x for x in (SEMESTER_LABELS.get(s['semester']), s['year']) if x)


def compare(before, after):
    """[(user id, kind, class)] of one class. before / after: snapshot() or None (new / deleted). Pure."""
    old = before if before and before['published'] else None
    new = after if after and after['published'] else None
    if old and new and old['user_id'] == new['user_id']:
        same = all(old[k] == new[k] for k in ('code', 'section', 'day', 'start', 'end', 'room'))
        return [] if same else [(new['user_id'], 'changed', new)]
    return ([(old['user_id'], 'removed', old)] if old else []) + ([(new['user_id'], 'assigned', new)] if new else [])


def message(changes):
    """One text for everything that happened to one teacher. changes: [(kind, class)]."""
    out, left = [], MAX_LINES
    for kind, title in TITLES:
        rows = [s for k, s in changes if k == kind]
        if not rows:
            continue
        n = len(rows)
        what = {'assigned': '%d load%s' % (n, '' if n == 1 else 's'), 'changed': '%d class%s' % (n, '' if n == 1 else 'es'),
                'removed': '1 class was' if n == 1 else '%d classes were' % n}[kind]
        out.append(title % what + ' ' + '; '.join(describe(s) for s in rows[:left])
                   + ('; and %d more' % (n - left) if n > left else '') + '.')
        left = max(1, left - n)
    terms = sorted({term_text(s) for _, s in changes} - {''})
    return ' '.join(out) + (' Term: %s.' % ', '.join(terms) if terms else '')


class Notices:
    def __init__(self, actor_id):
        self.actor_id, self.by_user, self.mail, self.mode = actor_id, defaultdict(list), [], mode()

    def add(self, before, after):
        for user_id, kind, s in compare(before, after):
            self.by_user[user_id].append((kind, s))

    def store(self):
        """Before the commit: one notification per teacher, in one insert."""
        if self.mode != ON:
            return 0
        ids = [u for u in self.by_user if u != self.actor_id]
        if not ids:
            return 0
        people = User.query.filter(User.id.in_(ids), User.status == 'active').all()
        rows = [{'user_id': u.id, 'message': message(self.by_user[u.id]), 'is_read': False, 'timestamp': datetime.utcnow()}
                for u in people]
        if rows:
            db.session.execute(db.insert(Notification), rows)
            self.mail = [(u.email, u.full_name, r['message']) for u, r in zip(people, rows) if u.email]
        return len(rows)

    def deliver(self):
        """After the commit: the e-mail copies, in the background."""
        if self.mail:
            from flask import current_app
            _start(current_app._get_current_object(), self.mail)
            self.mail = []


def _start(app, mails):
    threading.Thread(target=send_all, args=(app, mails), daemon=True).start()


def send_all(app, mails):
    """website/mailer.py skips the reserved test domains and returns False when sending is not set up."""
    from html import escape
    from website.mailer import log_message, public_url, send_email
    with app.app_context():
        try:
            link = public_url('faculty_main.my_schedule')
        except Exception:
            link = ''
        for address, name, body in mails:
            try:
                send_email('Your teaching load', [address], text_body='Dear %s,\n\n%s\n\n%s' % (name, body, link),
                           html_body='<p>Dear %s,</p><p>%s</p>%s' % (
                               escape(name or ''), escape(body), '<p><a href="%s">View my schedule</a></p>' % escape(link) if link else ''))
            except Exception as e:
                log_message('teaching load notice to user e-mail failed: %s' % e.__class__.__name__)


def save_setting(actor, on):
    """The administrator's switch. The caller commits. Returns False when it already had that value."""
    from website.admin_tools.common import audit
    row = db.session.get(SystemSetting, KEY, with_for_update=True)
    before, after = (row.value if row is not None else None), '1' if on else '0'
    if before == after:
        return False
    if row is None:
        db.session.add(SystemSetting(key=KEY, value=after))
    else:
        row.value = after
    audit('notify_assignment', actor, {'before': before, 'after': after})
    return True
