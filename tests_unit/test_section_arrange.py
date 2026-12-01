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
