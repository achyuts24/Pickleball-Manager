"""Standings calculation tests."""

from __future__ import annotations

import pytest

from scheduling import services as sched
from scheduling.models import Match
from scoring.services import Result, build_standings, compute_standings

TEAMS = {1: "Aces", 2: "Bangers", 3: "Dinks", 4: "Lobbers"}


def game(a: int, b: int, score_a: int, score_b: int) -> Result:
    return Result(a, b, score_a, score_b, "A" if score_a > score_b else "B")


def by_name(rows):  # type: ignore[no-untyped-def]
    return {r.name: r for r in rows}


def test_columns() -> None:
    rows = by_name(compute_standings(TEAMS, [game(1, 2, 11, 5), game(1, 3, 9, 11), game(2, 3, 11, 8)]))
    aces = rows["Aces"]
    assert (aces.gp, aces.w, aces.l, aces.pf, aces.pa, aces.diff) == (2, 1, 1, 20, 16, 4)
    assert aces.win_pct_display == "50%"
    assert rows["Lobbers"].gp == 0 and rows["Lobbers"].win_pct_display == "—"


def test_win_loss_order() -> None:
    results = [game(1, 2, 11, 3), game(1, 3, 11, 4), game(2, 3, 11, 9), game(4, 3, 11, 2), game(4, 1, 5, 11)]
    names = [r.name for r in compute_standings(TEAMS, results, "WIN_LOSS")]
    assert names[0] == "Aces" and names[-1] == "Dinks"


def test_total_points_method() -> None:
    # Aces win more games, but Bangers score more points.
    results = [game(1, 3, 11, 0), game(1, 4, 11, 0), game(2, 1, 9, 11), game(2, 3, 15, 13), game(2, 4, 13, 15)]
    assert compute_standings(TEAMS, results, "WIN_LOSS")[0].name == "Aces"
    assert compute_standings(TEAMS, results, "POINTS")[0].name == "Bangers"


def test_head_to_head_comes_before_point_differential() -> None:
    # Aces and Bangers are both 2-1. Bangers have the better differential, but Aces beat Bangers.
    results = [game(1, 2, 11, 9), game(1, 3, 11, 9), game(4, 1, 11, 0), game(2, 3, 11, 0), game(2, 4, 11, 0)]
    rows = compute_standings(TEAMS, results, "WIN_LOSS")
    names = [r.name for r in rows]
    assert by_name(rows)["Bangers"].diff > by_name(rows)["Aces"].diff
    assert names.index("Aces") < names.index("Bangers")


def test_point_differential_then_points_scored() -> None:
    # Three teams 1-1 that each beat one another: head-to-head can't separate them -> differential.
    three = {1: "Aces", 2: "Bangers", 3: "Dinks"}
    names = [r.name for r in compute_standings(three, [game(1, 2, 11, 2), game(2, 3, 11, 9), game(3, 1, 11, 9)])]
    assert names == ["Aces", "Dinks", "Bangers"]  # +7, 0, -7

    # Aces and Bangers: both 1-1, never played each other, both +0 -> points scored (28 vs 20).
    rows = compute_standings(TEAMS, [game(1, 3, 11, 9), game(4, 1, 11, 9), game(2, 3, 15, 13), game(4, 2, 15, 13)])
    names = [r.name for r in rows]
    assert names.index("Bangers") < names.index("Aces")


def test_identical_records_share_a_rank() -> None:
    rows = by_name(compute_standings({1: "Aces", 2: "Bangers", 3: "Dinks"}, [game(1, 3, 11, 5), game(2, 3, 11, 5)]))
    assert rows["Aces"].rank == rows["Bangers"].rank == 1
    assert rows["Dinks"].rank == 3


def test_forfeit_is_a_win_without_points() -> None:
    rows = by_name(compute_standings(TEAMS, [Result(1, 2, 0, 0, "A")]))
    assert rows["Aces"].w == 1 and rows["Aces"].pf == 0 and rows["Bangers"].l == 1


@pytest.mark.django_db
def test_only_confirmed_matches_count_and_week_filter(league) -> None:  # type: ignore[no-untyped-def]
    comp = league()
    sched.confirm_plan(comp, sched.build_plan(comp))
    week1 = comp.sessions.get(number=1)
    confirmed, submitted = Match.objects.filter(round__session=week1)[:2]
    confirmed.status, confirmed.score_a, confirmed.score_b = Match.Status.CONFIRMED, 11, 4
    confirmed.save()
    submitted.status, submitted.score_a, submitted.score_b = Match.Status.SUBMITTED, 11, 2  # not counted yet
    submitted.save()
    week2_game = Match.objects.filter(round__session__number=2).first()
    week2_game.status, week2_game.score_a, week2_game.score_b = Match.Status.CONFIRMED, 3, 11
    week2_game.save()

    assert sum(r.gp for r in build_standings(comp)) == 4  # 2 counted games x 2 teams
    week1_rows = build_standings(comp, week1)
    assert sum(r.gp for r in week1_rows) == 2 and len(week1_rows) == 4
