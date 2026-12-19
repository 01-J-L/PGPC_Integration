"""Password rule for NEW passwords (2026-11 round 2, item 7.1).

Applied when a password is created or changed (account creation, reset, change,
admin reset). Login never applies it, so accounts with an older, shorter password
can still sign in; they meet the rule the next time they change it.

Security review 2026-12-18 (L-7): passwords such as "12345678" were in use. A new
password may no longer be only digits (a birth date or a phone number is guessed
first), one repeated character, or one of the most common passwords.
"""
MIN_LENGTH = 8
RULE_TEXT = 'Password must contain at least 8 characters.'
COMMON_TEXT = 'This password is too easy to guess. Use a mix of letters and numbers (for example a short phrase).'

# The most used passwords of 8+ characters (public breach lists), compared in lower case.
COMMON = frozenset("""
password password1 password12 password123 password1234 passw0rd p@ssw0rd p@ssword
qwertyui qwertyuiop qwerty123 qwerty1234 1qaz2wsx qazwsxedc zaq12wsx asdfghjkl asdfasdf
iloveyou iloveyou1 iloveyou2 abcd1234 abc12345 abcdefgh abcdefg1 a1b2c3d4 aa123456
welcome1 welcome123 letmein1 sunshine princess1 football baseball superman batman123
trustno1 dragon123 monkey123 starwars whatever computer internet changeme changeme1
admin123 admin1234 administrator student1 student123 teacher1 teacher123 pgpc2026 pgpc1234
padregarcia batangas1 philippines pilipinas mahalkita iloveu143 loveyou143
""".split())


class NewPassword:
    """WTForms validator with the same rule (faculty registration, reset and add-user forms)."""

    def __call__(self, form, field):
        from wtforms.validators import ValidationError
        problem = password_error(field.data)
        if problem:
            raise ValidationError(problem)


def password_error(password):
    """None when the password is acceptable, else the message to show."""
    if password is None or len(password) < MIN_LENGTH:
        return RULE_TEXT
    if not password.strip():
        return 'Password cannot be only spaces.'
    p = password.strip()
    if p.isdigit():
        return 'Password cannot be only numbers. Add letters too.'
    if len(set(p.lower())) == 1 or p.lower() in COMMON:
        return COMMON_TEXT
    return None
