"""Tests for the scheduling engine's plain-Python steps (no database needed)."""

from __future__ import annotations

from collections import Counter
from itertools import combinations

import pytest

from leagues.services import ServiceError
from scheduling.services import assign_slots, circle_rounds, distribute, team_matchups


def games_per_team(games: list[tuple[int, int]]) -> Counter[int]:
    counts: Counter[int] = Counter()
    for a, b in games:
        counts[a] += 1
        counts[b] += 1
    return counts


def times_met(games: list[tuple[int, int]]) -> Counter[tuple[int, int]]:
    return Counter(tuple(sorted(g)) for g in games)  # type: ignore[misc]


# --- Circle method -------------------------------------------------------------------------


@pytest.mark.parametrize("n", [2, 3, 4, 5, 6, 7, 8])
def test_circle_every_pair_meets_once_and_no_team_twice_per_round(n: int) -> None:
    rounds = circle_rounds(list(range(n)))
    all_pairs = sorted(tuple(sorted(g)) for r in rounds for g in r)
    assert all_pairs == sorted(combinations(range(n), 2))
    for rnd in rounds:
        teams = [t for game in rnd for t in game]
        assert len(teams) == len(set(teams))


def test_odd_number_of_teams_gives_each_team_one_bye() -> None:
    rounds = circle_rounds([1, 2, 3, 4, 5])
    assert len(rounds) == 5
    sat_out = [({1, 2, 3, 4, 5} - {t for g in r for t in g}).pop() for r in rounds]
    assert sorted(sat_out) == [1, 2, 3, 4, 5]


# --- Who plays whom -------------------------------------------------------------------------


def test_four_teams_single_and_double_round_robin() -> None:
    single, warnings = team_matchups([1, 2, 3, 4], 6)
    assert set(games_per_team(single).values()) == {3} and warnings == []
    double, _ = team_matchups([1, 2, 3, 4], 12)
    assert set(times_met(double).values()) == {2}


def test_four_teams_sixteen_games() -> None:
    """The organizer's case: 4 teams, 16 games -> every team plays 8, every pair meets 2 or 3 times."""
    games, warnings = team_matchups([1, 2, 3, 4], 16)
    assert len(games) == 16
    assert set(games_per_team(games).values()) == {8}
    assert set(times_met(games).values()) <= {2, 3}
    assert warnings == []


def test_uneven_total_gives_a_warning() -> None:
    games, warnings = team_matchups([1, 2, 3, 4, 5], 12)  # 24 team spots / 5 teams
    counts = games_per_team(games)
    assert max(counts.values()) - min(counts.values()) == 1
    assert "doesn't divide evenly" in warnings[0]


def test_fewer_games_than_a_round_robin_has_no_repeats() -> None:
    games, _ = team_matchups(list(range(6)), 9)  # 3 full rounds of 6 teams
    assert set(games_per_team(games).values()) == {3}
    assert set(times_met(games).values()) == {1}


# --- Sessions, times and courts ---------------------------------------------------------------


def test_distribute_5_4_4_3() -> None:
    chunks = distribute([(i, i) for i in range(16)], [5, 4, 4, 3])
    assert [len(c) for c in chunks] == [5, 4, 4, 3]


@pytest.mark.parametrize("n_teams,total,courts", [(4, 16, 2), (4, 16, 1), (5, 10, 2), (8, 28, 3)])
def test_no_team_plays_twice_at_the_same_time(n_teams: int, total: int, courts: int) -> None:
    games, _ = team_matchups(list(range(n_teams)), total)
    placed = assign_slots(games, list(range(courts)), 18 * 60, 20)
    assert len(placed) == total
    by_time: dict[int, list] = {}
    for minute, court, game in placed:
        by_time.setdefault(minute, []).append((court, game))
    for slot in by_time.values():
        courts_used = [c for c, _ in slot]
        teams = [t for _, g in slot for t in g]
        assert len(courts_used) == len(set(courts_used)), "court used twice"
        assert len(teams) == len(set(teams)), "team double-booked"


def test_two_courts_four_teams_six_games_take_three_slots() -> None:
    games, _ = team_matchups([1, 2, 3, 4], 6)
    placed = assign_slots(games, [10, 11], 0, 20)
    assert sorted({minute for minute, _, _ in placed}) == [0, 20, 40]


def test_past_midnight_raises() -> None:
    games, _ = team_matchups([1, 2, 3, 4], 12)
    with pytest.raises(ServiceError, match="midnight"):
        assign_slots(games, [1], 23 * 60, 30)
