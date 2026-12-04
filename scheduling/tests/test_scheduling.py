"""Database tests: build and confirm a schedule, manual edits, pages and permissions."""

from __future__ import annotations

import datetime as dt
from collections import Counter

import pytest
from django.contrib.auth.models import Group
from django.test import Client
from django.urls import reverse

from leagues.models import Competition, Registration, Team
from leagues.services import ServiceError
from leagues.services import withdraw as withdraw_registration
from scheduling import services
from scheduling.models import Match

pytestmark = pytest.mark.django_db


def assert_no_double_booking(comp: Competition) -> None:
    by_time: dict[tuple, list[Match]] = {}
    for m in Match.objects.filter(round__session__competition=comp).select_related("round"):
        by_time.setdefault((m.round.session_id, m.round.start_time), []).append(m)
    for games in by_time.values():
        courts = [m.court_id for m in games]
        teams = [t for m in games for t in (m.team_a_id, m.team_b_id)]
        assert len(courts) == len(set(courts)), "court double-booked"
        assert len(teams) == len(set(teams)), "team double-booked"


# --- Building and saving a schedule ---------------------------------------------------------


def test_four_team_sixteen_game_league_split_5_4_4_3(league) -> None:  # type: ignore[no-untyped-def]
    comp = league()
    plan = services.build_plan(comp)
    assert len(plan["matches"]) == 16
    assert {n for _, n in plan["games_per_team"]} == {8}
    assert plan["warnings"] == []
    per_session = Counter(m["session_id"] for m in plan["matches"])
    assert [per_session[s.pk] for s in comp.sessions.order_by("number")] == [5, 4, 4, 3]

    assert not Match.objects.exists()  # the preview saves nothing
    assert services.confirm_plan(comp, plan) == 16
    comp.refresh_from_db()
    assert comp.status == Competition.Status.SCHEDULED
    assert_no_double_booking(comp)
    for m in Match.objects.all():
        assert m.players.count() == 4  # both players of both teams


def test_odd_number_of_teams(league) -> None:  # type: ignore[no-untyped-def]
    comp = league(n_teams=5, counts=(5, 5), rr_mode="SINGLE", total=None)
    plan = services.build_plan(comp)
    assert len(plan["matches"]) == 10
    assert {n for _, n in plan["games_per_team"]} == {4}
    assert any("sits out" in w for w in plan["warnings"])


def test_session_games_must_match_total(league) -> None:  # type: ignore[no-untyped-def]
    comp = league(n_teams=3, counts=(3, 3), rr_mode="SINGLE", total=None)  # 3 teams only need 3 games
    with pytest.raises(ServiceError, match="plan 6 games, but 3 teams need 3"):
        services.build_plan(comp)


def test_time_window_warning(league) -> None:  # type: ignore[no-untyped-def]
    # 6 games on 1 court, 20 minutes each = 2 hours, but the window is only 1 hour.
    comp = league(n_teams=4, counts=(6,), courts=1, rr_mode="SINGLE", total=None, fmt="TOURNAMENT",
                  end_time=dt.time(19, 0))
    plan = services.build_plan(comp)
    assert any("runs 60 minutes past" in w for w in plan["warnings"])


def test_needs_two_teams(make_competition) -> None:  # type: ignore[no-untyped-def]
    with pytest.raises(ServiceError, match="2 teams"):
        services.build_plan(make_competition())


def test_can_regenerate_until_first_score(league, organizer) -> None:  # type: ignore[no-untyped-def]
    comp = league()
    services.confirm_plan(comp, services.build_plan(comp))
    services.confirm_plan(comp, services.build_plan(comp))  # no scores yet: replacing is fine
    assert Match.objects.count() == 16

    m = Match.objects.first()
    m.status, m.score_a, m.score_b = Match.Status.CONFIRMED, 11, 5
    m.save()
    with pytest.raises(ServiceError, match="already been entered"):
        services.build_plan(comp)


# --- Manual edits -----------------------------------------------------------------------------


def test_move_match_conflicts(league) -> None:  # type: ignore[no-untyped-def]
    comp = league(courts=3)  # 4 teams -> 2 games per slot, so court 3 is always free
    services.confirm_plan(comp, services.build_plan(comp))
    from scheduling.models import Round

    full_round = next(r for r in Round.objects.filter(session__competition=comp) if r.matches.count() == 2)
    session = full_round.session
    in_round = list(full_round.matches.all())
    mover = Match.objects.filter(round__session=session).exclude(round=full_round).first()
    free_court = comp.courts.exclude(pk__in=[m.court_id for m in in_round]).first()

    with pytest.raises(ServiceError, match="already in use"):
        services.move_match(mover, session=session, start=full_round.start_time, court=in_round[0].court)
    with pytest.raises(ServiceError, match="already plays"):
        services.move_match(mover, session=session, start=full_round.start_time, court=free_court)


def test_move_match_to_new_time_and_swap_sides(league) -> None:  # type: ignore[no-untyped-def]
    comp = league()
    services.confirm_plan(comp, services.build_plan(comp))
    session = comp.sessions.get(number=4)
    match = Match.objects.filter(round__session=session).first()
    services.move_match(match, session=session, start=dt.time(21, 0), court=comp.courts.first(),
                        team_a=match.team_b, team_b=match.team_a)
    match.refresh_from_db()
    assert match.round.start_time == dt.time(21, 0)
    side_a = set(match.players.filter(side="A").values_list("player_id", flat=True))
    assert side_a == set(match.team_a.members.values_list("pk", flat=True))


def test_played_match_cannot_change_teams_or_be_deleted(league) -> None:  # type: ignore[no-untyped-def]
    comp = league()
    services.confirm_plan(comp, services.build_plan(comp))
    m = Match.objects.first()
    m.status, m.score_a, m.score_b = Match.Status.CONFIRMED, 11, 3
    m.save()
    with pytest.raises(ServiceError):
        services.move_match(m, session=m.round.session, start=m.round.start_time, court=m.court,
                            team_a=m.team_b, team_b=m.team_a)
    with pytest.raises(ServiceError):
        services.delete_match(m)


def test_teams_locked_after_scheduling(league) -> None:  # type: ignore[no-untyped-def]
    comp = league()
    services.confirm_plan(comp, services.build_plan(comp))
    comp.refresh_from_db()
    with pytest.raises(ServiceError):
        withdraw_registration(Registration.objects.filter(competition=comp).first())


# --- Views and permissions -------------------------------------------------------------------


def test_generate_preview_confirm_views(client: Client, league, organizer) -> None:  # type: ignore[no-untyped-def]
    comp = league()
    client.force_login(organizer)
    resp = client.post(reverse("scheduling:generate", args=[comp.pk]))
    assert resp.url == reverse("scheduling:preview", args=[comp.pk])
    assert "Confirm" in client.get(reverse("scheduling:preview", args=[comp.pk])).content.decode()
    assert not Match.objects.exists()
    client.post(reverse("scheduling:confirm", args=[comp.pk]))
    assert Match.objects.count() == 16
    assert client.get(reverse("scheduling:schedule", args=[comp.pk])).status_code == 200


def test_confirm_without_preview_does_nothing(client: Client, league, organizer) -> None:  # type: ignore[no-untyped-def]
    comp = league()
    client.force_login(organizer)
    client.post(reverse("scheduling:confirm", args=[comp.pk]))
    assert not Match.objects.exists()


def test_schedule_pages_require_competition_admin(client: Client, league, make_user) -> None:  # type: ignore[no-untyped-def]
    comp = league()
    other_organizer = make_user("x-org@example.com")
    other_organizer.groups.add(Group.objects.get(name="Organizer"))
    client.force_login(other_organizer)
    assert client.get(reverse("scheduling:schedule", args=[comp.pk])).status_code == 403
    client.force_login(make_user())
    assert client.post(reverse("scheduling:generate", args=[comp.pk])).status_code == 403


def test_match_edit_view(client: Client, league, organizer) -> None:  # type: ignore[no-untyped-def]
    comp = league()
    services.confirm_plan(comp, services.build_plan(comp))
    m = Match.objects.filter(round__session__number=1).first()
    client.force_login(organizer)
    url = reverse("scheduling:match_edit", args=[comp.pk, m.pk])
    form = {"session": m.round.session_id, "start_time": "21:30", "court": m.court_id,
            "team_a": m.team_a_id, "team_b": m.team_a_id}
    assert "must be different" in client.post(url, form).content.decode()
    form["team_b"] = m.team_b_id
    assert client.post(url, form).status_code == 302
    m.refresh_from_db()
    assert m.round.start_time == dt.time(21, 30)


def test_my_schedule_shows_court_partner_and_opponents(client: Client, league) -> None:  # type: ignore[no-untyped-def]
    comp = league()
    services.confirm_plan(comp, services.build_plan(comp))
    me, partner = Team.objects.get(competition=comp, name="Team A").members.all()
    client.force_login(me)
    upcoming = client.get(reverse("scheduling:my_schedule")).context["upcoming"]
    assert len(upcoming) == 8
    assert upcoming[0]["partners"] == [partner]
    assert len(upcoming[0]["opponents"]) == 2
    assert upcoming[0]["court"].name.startswith("Court")


def test_session_grid_is_public_and_read_only(client: Client, league) -> None:  # type: ignore[no-untyped-def]
    comp = league()
    services.confirm_plan(comp, services.build_plan(comp))
    url = reverse("scheduling:session_grid", args=[comp.slug, 1])
    assert client.get(url).status_code == 200
    assert Client(enforce_csrf_checks=True).post(url).status_code == 405
    assert client.get(reverse("scheduling:session_grid", args=[comp.slug, 99])).status_code == 404
    comp.status = Competition.Status.DRAFT
    comp.save()
    assert client.get(url).status_code == 404
