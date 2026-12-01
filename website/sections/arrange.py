"""Sections -> Arrange Students: the pure distribution rules (2026-12 enrollment flow, F).

No database access; unit-tested in tests_unit/test_section_arrange.py. The database side
(scope, preview, apply, undo) is website/sections/arrange_service.py.

* `targets`          how many of the batch each section receives ('even' or 'fill')
* `shuffle_assign`   random, even spread (random.Random(seed): the same seed gives the same result)
* `rank_order`       best grade first; PH scale (1.00 best) sorts ascending, percentages descending;
                     students without a grade last (alphabetical) and flagged; ties by last, first name
* `ranked_assign`    fills sections in letter order (A, then B, then C) up to each target
"""

import random

EVEN, FILL = 'even', 'fill'
TARGET_MODES = (EVEN, FILL)
SHUFFLE, GRADE_DESC = 'shuffle', 'grade_desc'
METHODS = (SHUFFLE, GRADE_DESC)
METHOD_LABELS = {SHUFFLE: 'Shuffle (random)', GRADE_DESC: 'Rank by grade (best first)'}


class ArrangeError(Exception):
    def __init__(self, *messages):
        self.messages = [m for m in messages if m]
        super().__init__('; '.join(self.messages))


def _order(sections):
    return sorted(sections, key=lambda s: (str(s.get('letter') or ''), str(s.get('name') or ''), s['id']))


def targets(n, sections, mode=EVEN):
    """{section_id: number of batch students}. sections: dicts with id, letter, name and
    `room` (seats available to the batch: capacity minus students who are not part of it).

    even: sizes differ by at most 1, earlier letters get the extra student; a section that has
          no room for its share passes the rest on to the others.
    fill: fill A to its room, then B, then C."""
    secs = _order(sections)
    if not secs:
        raise ArrangeError('There is no active section to place the students in.')
    room = {s['id']: max(0, int(s.get('room') or 0)) for s in secs}
    if n > sum(room.values()):
        raise ArrangeError('The sections have %d seat(s) for %d student(s). Add capacity or a section first.'
                           % (sum(room.values()), n))
    out = {s['id']: 0 for s in secs}
    if mode == FILL:
        left = n
        for s in secs:
            take = min(room[s['id']], left)
            out[s['id']], left = take, left - take
        return out
    if mode != EVEN:
        raise ArrangeError('Choose "even split" or "fill to capacity".')
    left = n
    open_ids = [s['id'] for s in secs]
    while left > 0:
        open_ids = [i for i in open_ids if out[i] < room[i]]
        share, extra = divmod(left, len(open_ids))
        given = 0
        for k, i in enumerate(open_ids):
            want = share + (1 if k < extra else 0)
            take = min(want, room[i] - out[i])
            out[i] += take
            given += take
        left -= given
        if given == 0:          # cannot happen when n <= total room; guard against a loop
            raise ArrangeError('The students do not fit in the sections.')
    return out


def shuffle_assign(student_ids, sections, seed, mode=EVEN):
    """{applicant_id: section_id}: the students in random order, dealt round-robin over the
    sections' targets so every section gets its even share."""
    ids = sorted(int(i) for i in student_ids)
    tgt = targets(len(ids), sections, mode)
    rng = random.Random(seed)
    rng.shuffle(ids)
    order = [s['id'] for s in _order(sections)]
    out, filled = {}, {i: 0 for i in order}
    k = 0
    for sid in ids:
        while filled[order[k % len(order)]] >= tgt[order[k % len(order)]]:
            k += 1
        sec = order[k % len(order)]
        out[sid] = sec
        filled[sec] += 1
        k += 1
    return out


def grading_scale(values):
    """'ph' (1.00 is best, 5.00 failing) or 'percent' (e.g. 75..100, higher is better)."""
    nums = [float(v) for v in values if v is not None]
    return 'percent' if nums and max(nums) > 5 else 'ph'


def rank_order(students):
    """students: dicts with applicant_id, last_name, first_name, gwa (None when no grade).
    Returns (ordered list, scale)."""
    scale = grading_scale(s.get('gwa') for s in students)
    name = lambda s: ((s.get('last_name') or '').strip().lower(), (s.get('first_name') or '').strip().lower(), s['applicant_id'])
    graded = [s for s in students if s.get('gwa') is not None]
    ungraded = [s for s in students if s.get('gwa') is None]
    sign = 1 if scale == 'ph' else -1
    graded.sort(key=lambda s: (sign * float(s['gwa']),) + name(s))
    ungraded.sort(key=name)
    return graded + ungraded, scale


def ranked_assign(ordered_ids, sections, mode=EVEN):
    """{applicant_id: section_id}: the first students to A until its target, then B, then C."""
    tgt = targets(len(ordered_ids), sections, mode)
    out, it = {}, iter(ordered_ids)
    for s in _order(sections):
        for _ in range(tgt[s['id']]):
            out[next(it)] = s['id']
    return out


def section_counts(assignment, sections, others=None):
    """{section_id: students after the change} (batch + `others` = students who stay)."""
    out = {s['id']: int((others or {}).get(s['id'], 0)) for s in sections}
    for sec in assignment.values():
        out[sec] = out.get(sec, 0) + 1
    return out
