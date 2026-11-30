"""Password rule for NEW passwords (2026-11 round 2, item 7.1).

Applied when a password is created or changed (account creation, reset, change,
admin reset). Login never applies it, so accounts with an older, shorter password
can still sign in; they meet the rule the next time they change it.
"""
MIN_LENGTH = 8
RULE_TEXT = 'Password must contain at least 8 characters.'


def password_error(password):
    """None when the password is acceptable, else the message to show."""
    if password is None or len(password) < MIN_LENGTH:
        return RULE_TEXT
    if not password.strip():
        return 'Password cannot be only spaces.'
    return None
