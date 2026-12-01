"""Senior High School strand: one list for every form, plus the "Others" rule (2026-12, B).

The strand is stored in applicants.senior_high_school_track_strand. For "Others" the TYPED
strand itself is stored (e.g. "Home Economics"), never the word "Others". Pure functions
(no database), unit-tested in tests_unit/test_strands.py.
"""

import re

OTHERS = 'OTHERS'
OTHER_MAX = 100
# (value stored, label shown). The same list is passed to every template (SHS_STRANDS).
STRANDS = (
    ('STEM', 'STEM (Science, Technology, Engineering, and Mathematics)'),
    ('ABM', 'ABM (Accountancy, Business, and Management)'),
    ('HUMSS', 'HUMSS (Humanities and Social Sciences)'),
    ('GAS', 'GAS (General Academic Strand)'),
    ('TVL', 'TVL (Technical-Vocational-Livelihood)'),
    ('SPORTS', 'Sports'),
    ('ARTS', 'Arts and Design'),
)
CODES = {code.upper(): code for code, _ in STRANDS}
# letters (any language), digits, spaces and . , - & / ( ) ' : no markup characters
_ALLOWED = re.compile(r"^[\w .,&/()'\-]+$", re.UNICODE)


def resolve_strand(selected, other_text=None):
    """(value to store, error message or None)."""
    sel = (selected or '').strip()
    if not sel:
        return None, 'Choose your Senior High School strand.'
    if sel.upper() == OTHERS:
        text = re.sub(r'\s+', ' ', (other_text or '')).strip()
        if not text:
            return None, 'Type your strand when you choose "Others".'
        if len(text) > OTHER_MAX:
            return None, 'The strand you typed is too long (at most %d characters).' % OTHER_MAX
        if not any(ch.isalnum() for ch in text):
            return None, 'Type the name of your strand (letters or numbers).'
        if not _ALLOWED.match(text):
            return None, "The strand may only contain letters, numbers, spaces and . , - & / ( ) '"
        if text.upper() in CODES:          # "Others: stem" is simply STEM
            return CODES[text.upper()], None
        return text, None
    if sel.upper() in CODES:
        return CODES[sel.upper()], None
    return None, 'Choose a strand from the list, or "Others" and type it.'


def strand_choice(stored):
    """(selected option, text for the Others box) for a stored value, to pre-fill the edit form."""
    v = (stored or '').strip()
    if not v:
        return '', ''
    if v.upper() in CODES:
        return CODES[v.upper()], ''
    return OTHERS, v
