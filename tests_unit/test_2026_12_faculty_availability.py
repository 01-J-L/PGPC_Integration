"""Teacher availability (website/faculty/availability.py): the rules, without a database."""

from datetime import time

import pytest

from website.faculty import availability as AV


def test_nothing_set_means_any_time():
    assert AV.fits(None, 'Tuesday', 0, 24 * 60)
    assert AV.describe(None) == 'Any time'


def test_a_class_must_fit_inside_one_window():
    w = {'Monday': [(8 * 60, 12 * 60), (13 * 60, 17 * 60)]}
    assert AV.fits(w, 'Monday', 9 * 60, 11 * 60)
    assert AV.fits(w, 'Monday', 8 * 60, 12 * 60)                  # the whole window
    assert not AV.fits(w, 'Monday', 11 * 60, 13 * 60)            # over the gap between two windows
    assert not AV.fits(w, 'Tuesday', 9 * 60, 10 * 60)            # a day with no window is a day off
    assert AV.describe(w) == 'Mon 8:00a-12:00p, 1:00p-5:00p'


def test_blocked_spans_are_the_hours_outside_the_windows():
    spans = AV.blocked_spans({'Monday': [(13 * 60, 17 * 60), (8 * 60, 12 * 60)]})
    assert spans['Monday'] == [(0, 480), (720, 780), (1020, 1440)]
    assert spans['Saturday'] == [(0, 1440)]


def test_parse_checks_the_times():
    rows = AV.parse([('monday', '08:00', '12:00'), ('Monday', '', ''), ('Friday', '13:00', '15:30')])
    assert rows == [('Monday', time(8), time(12)), ('Friday', time(13), time(15, 30))]
    for bad, why in (([('Monday', '12:00', '08:00')], 'after the start'),
                     ([('Monday', '08:00', '12:00'), ('Monday', '11:00', '13:00')], 'overlap'),
                     ([('Sunday', '08:00', '09:00')], 'Unknown day'),
                     ([('Monday', '08:00', '')], 'both the start and the end')):
        with pytest.raises(AV.AvailabilityError) as e:
            AV.parse(bad)
        assert why in str(e.value)
