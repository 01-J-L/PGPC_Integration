"""2026-12 (F): Shuffle / Rank by grade distribution rules (pure)."""
from collections import Counter

import pytest

from website.sections import arrange as A


def secs(*rooms):
    return [{'id': 100 + i, 'letter': chr(65 + i), 'name': '2' + chr(65 + i), 'room': r} for i, r in enumerate(rooms)]


# --- shuffle -----------------------------------------------------------------

@pytest.mark.parametrize('n', [0, 1, 7, 30, 59, 60])
def test_shuffle_is_even_and_within_capacity(n):
    s = secs(20, 20, 20)
    out = A.shuffle_assign(range(1, n + 1), s, seed=42)
    counts = Counter(out.values())
    sizes = [counts.get(x['id'], 0) for x in s]
    assert sum(sizes) == n and max(sizes) - min(sizes) <= 1
    assert all(sizes[i] <= s[i]['room'] for i in range(3))
    assert sorted(out) == list(range(1, n + 1))


def test_shuffle_respects_a_small_section_and_spreads_the_rest_evenly():
    s = secs(2, 40, 40)
    counts = Counter(A.shuffle_assign(range(30), s, seed=1).values())
    assert counts[100] == 2 and abs(counts[101] - counts[102]) <= 1 and counts[101] + counts[102] == 28


def test_shuffle_is_deterministic_for_a_seed_and_differs_between_seeds():
    s = secs(10, 10, 10)
    a = A.shuffle_assign(range(25), s, seed=12345)
    assert a == A.shuffle_assign(range(25), s, seed=12345)
    assert a == A.shuffle_assign(list(reversed(range(25))), s, seed=12345)      # input order does not matter
    assert any(A.shuffle_assign(range(25), s, seed=x) != a for x in range(1, 6))


def test_not_enough_room_is_refused():
    with pytest.raises(A.ArrangeError, match='2 seat'):
        A.shuffle_assign(range(3), secs(1, 1), seed=1)
    with pytest.raises(A.ArrangeError):
        A.targets(1, [], A.EVEN)


# --- rank by grade -----------------------------------------------------------

def stu(i, last, first, gwa):
    return {'applicant_id': i, 'last_name': last, 'first_name': first, 'gwa': gwa}


def test_ranking_ph_scale_best_first_ties_by_name_missing_last():
    students = [stu(1, 'Cruz', 'Ana', 1.75), stu(2, 'Abad', 'Ben', 1.25), stu(3, 'Bato', 'Cy', 1.25),
                stu(4, 'Zamora', 'Omar', None), stu(5, 'Aquino', 'Lia', None), stu(6, 'Diaz', 'Ed', 2.0)]
    ordered, scale = A.rank_order(students)
    assert scale == 'ph'
    assert [s['applicant_id'] for s in ordered] == [2, 3, 1, 6, 5, 4]


def test_ranking_percentages_sort_descending():
    ordered, scale = A.rank_order([stu(1, 'A', 'a', 88), stu(2, 'B', 'b', 95), stu(3, 'C', 'c', None)])
    assert scale == 'percent' and [s['applicant_id'] for s in ordered] == [2, 1, 3]


def test_ranked_assign_fills_a_then_b_then_c_even_split():
    ids = list(range(1, 8))                           # 7 students over A, B, C -> 3, 2, 2
    out = A.ranked_assign(ids, secs(40, 40, 40), A.EVEN)
    assert [out[i] for i in ids] == [100, 100, 100, 101, 101, 102, 102]


def test_ranked_assign_fill_to_capacity_variant():
    ids = list(range(1, 8))
    out = A.ranked_assign(ids, secs(4, 40, 40), A.FILL)
    assert [out[i] for i in ids] == [100] * 4 + [101] * 3
    assert A.targets(7, secs(4, 40, 40), A.FILL) == {100: 4, 101: 3, 102: 0}


def test_section_counts_include_students_who_stay():
    s = secs(5, 5)
    assert A.section_counts({1: 100, 2: 101, 3: 101}, s, others={100: 2}) == {100: 3, 101: 2}


# --- 2026-12-H (CR-3): Equalize A-Z alternating and the even-mix Shuffle -----------------------

def people(names):
    return [{'applicant_id': i + 1, 'last_name': n, 'first_name': 'X', 'middle_name': ''} for i, n in enumerate(names)]


def sizes(assignment, s):
    c = Counter(assignment.values())
    return [c.get(x['id'], 0) for x in s]


@pytest.mark.parametrize('n,rooms,expected', [(59, (40, 40), [30, 29]), (60, (40, 40), [30, 30]), (61, (40, 40, 40), [21, 20, 20]),
                                              (59, (20, 40), [20, 39]), (50, (40, 5, 40), [23, 5, 22]), (0, (5, 5), [0, 0])])
def test_equalize_sizes(n, rooms, expected):
    s = secs(*rooms)
    assert sizes(A.equalize_assign(people(['N%03d' % i for i in range(n)]), s), s) == expected


def test_equalize_alternates_from_a_to_z():
    s = secs(40, 40)
    out = A.equalize_assign(people(['Aguilar', 'Acosta', 'Abella', 'Abad']), s)
    assert [out[i] for i in (4, 3, 2, 1)] == [100, 101, 100, 101]                  # Abad 2A, Abella 2B, Acosta 2A, Aguilar 2B
    s = secs(40, 40, 40)
    out = A.equalize_assign(people(['N%03d' % i for i in range(61)]), s)
    assert [out[i + 1] for i in range(61)] == [100 + i % 3 for i in range(61)]


def test_equalize_order_ignores_case_and_puts_enye_with_n():
    p = [{'applicant_id': i, 'last_name': l, 'first_name': f, 'middle_name': m} for i, l, f, m in [
        (1, 'NUÑEZ', 'Bea', ''), (2, 'nunag', 'Al', ''), (3, 'Nunez', 'Ana', ''), (4, 'Zara', 'Al', 'B'), (5, 'zara', 'AL', 'a'),
        (6, 'Cruz', 'Ana', None), (9, 'Cruz', 'Ana', ''), (7, ' Ñora', 'Al', '')]]
    assert [x['applicant_id'] for x in sorted(p, key=A.name_order)] == [6, 9, 7, 2, 3, 1, 5, 4]


def test_equalize_twice_changes_nobody():
    s = secs(30, 12, 40)
    p = people(['N%03d' % (i * 37 % 61) for i in range(61)])
    assert A.equalize_assign(p, s) == A.equalize_assign(list(reversed(p)), s)


def test_students_who_stay_count_for_the_section_size():
    s = secs(40, 40)
    s[0].update(staying=6, room=34)
    s[1].update(staying=1)
    assert sizes(A.equalize_assign(people(['N%02d' % i for i in range(20)]), s), s) == [8, 12]      # 14 and 13 in all


def test_100_shuffles_of_59_are_even_and_move_about_half():
    s = secs(40, 40)
    now = {i: 100 if i < 30 else 101 for i in range(59)}
    results = set()
    for seed in range(100):
        out = A.mix_assign(now, s, seed)
        assert sizes(out, s) == [30, 29]
        moved = sum(1 for i in now if out[i] != now[i])
        assert 0.40 <= moved / 59 <= 0.60
        for old in (100, 101):                                    # each new section gets an even share of each old one
            share = Counter(out[i] for i in now if now[i] == old)
            assert abs(share[100] - share[101]) <= 1
        results.add(tuple(sorted(out.items())))
    assert len(results) == 100


def test_shuffle_again_and_again_really_mixes_classmates():
    s, now = secs(40, 40, 40), {i: 100 + i // 20 for i in range(60)}
    for seed in range(30):
        out = A.mix_assign(now, s, seed)
        assert sizes(out, s) == [20, 20, 20]
        for old in (100, 101, 102):
            share = Counter(out[i] for i in now if now[i] == old)
            assert max(share.values()) - min(share.values()) <= 1
        now = out


def test_shuffle_places_new_students_and_respects_a_small_section():
    s = secs(10, 40)
    now = {i: (100 if i < 10 else 101 if i < 25 else None) for i in range(40)}
    out = A.mix_assign(now, s, 5)
    assert sizes(out, s) == [10, 30] and out == A.mix_assign(dict(reversed(list(now.items()))), s, 5)
