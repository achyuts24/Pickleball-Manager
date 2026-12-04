"""View-level tests: permissions, the create wizard end-to-end, and the player registration flow."""

from __future__ import annotations

import datetime as dt

import pytest
from django.contrib.auth.models import Group
from django.test import Client
from django.urls import reverse

from leagues.models import Competition, Division, EventType, Registration

pytestmark = pytest.mark.django_db


# --- Permissions -----------------------------------------------------------------------


def test_create_requires_organizer(client: Client, make_user) -> None:  # type: ignore[no-untyped-def]
    url = reverse("leagues:wizard_basics")
    assert client.get(url).status_code == 302  # anonymous -> login
    client.force_login(make_user())
    assert client.get(url).status_code == 403


def test_organizer_cannot_manage_competition_they_dont_admin(client: Client, make_competition, make_user) -> None:  # type: ignore[no-untyped-def]
    comp = make_competition()
    other = make_user("other-org@example.com")
    other.groups.add(Group.objects.get(name="Organizer"))
    client.force_login(other)
    for name in ("manage", "wizard_basics_edit", "wizard_dates", "wizard_courts", "registrations"):
        assert client.get(reverse(f"leagues:{name}", args=[comp.pk])).status_code == 403, name
    resp = client.post(reverse("leagues:change_status", args=[comp.pk]), {"status": "DRAFT"})
    assert resp.status_code == 403


def test_co_admin_can_manage_after_being_added(client: Client, make_competition, organizer, make_user) -> None:  # type: ignore[no-untyped-def]
    comp = make_competition()
    co = make_user("co@example.com")
    co.groups.add(Group.objects.get(name="Organizer"))
    client.force_login(organizer)
    resp = client.post(reverse("leagues:add_admin", args=[comp.pk]), {"user": co.pk})
    assert resp.status_code == 302
    assert co in comp.admins.all()
    client.force_login(co)
    assert client.get(reverse("leagues:manage", args=[comp.pk])).status_code == 200


def test_co_admin_picker_excludes_non_organizers(client: Client, make_competition, organizer, make_user) -> None:  # type: ignore[no-untyped-def]
    comp = make_competition()
    player = make_user("plain@example.com")
    client.force_login(organizer)
    client.post(reverse("leagues:add_admin", args=[comp.pk]), {"user": player.pk})
    assert player not in comp.admins.all()


def test_superuser_can_manage_any_competition(client: Client, make_competition) -> None:  # type: ignore[no-untyped-def]
    from accounts.models import User

    comp = make_competition()
    su = User.objects.create_superuser("root@example.com", "x" * 12, first_name="R", last_name="T")
    client.force_login(su)
    assert client.get(reverse("leagues:manage", args=[comp.pk])).status_code == 200


def test_player_cannot_change_skill_levels(client: Client, make_user) -> None:  # type: ignore[no-untyped-def]
    target = make_user()
    client.force_login(make_user())
    resp = client.post(reverse("leagues:player_skill", args=[target.pk]), {"skill_level": "ADVANCED"})
    assert resp.status_code == 403


def test_organizer_changes_skill_level_safe_redirect(client: Client, organizer, make_user) -> None:  # type: ignore[no-untyped-def]
    target = make_user(skill_level="BEGINNER")
    client.force_login(organizer)
    resp = client.post(
        reverse("leagues:player_skill", args=[target.pk]),
        {"skill_level": "ADVANCED", "next": "https://evil.example.com/"},
    )
    target.refresh_from_db()
    assert target.skill_level == "ADVANCED"
    assert resp.url == reverse("leagues:dashboard")


def test_draft_hidden_from_players(client: Client, make_competition, make_user) -> None:  # type: ignore[no-untyped-def]
    comp = make_competition(status=Competition.Status.DRAFT)
    client.force_login(make_user())
    assert client.get(comp.get_absolute_url()).status_code == 403
    assert comp.name not in client.get(reverse("leagues:list")).content.decode()


# --- Wizard end-to-end: the demo league ------------------------------------------------------


def test_wizard_creates_4_team_4_week_16_game_league(client: Client, organizer) -> None:  # type: ignore[no-untyped-def]
    client.force_login(organizer)
    start = dt.date.today() + dt.timedelta(days=21)

    resp = client.post(
        reverse("leagues:wizard_basics"),
        {
            "name": "Winter Mixed League",
            "format": "LEAGUE",
            "division": Division.objects.get(slug="intermediate").pk,
            "event_type": EventType.objects.get(slug="mixed-doubles").pk,
            "venue_name": "Riverside Park",
            "venue_address": "",
            "capacity": "4",
            "standings_method": "POINTS",
            "points_to_win": "11",
            "win_by_two": "on",
        },
    )
    comp = Competition.objects.get(name="Winter Mixed League")
    assert resp.url == reverse("leagues:wizard_dates", args=[comp.pk])
    assert comp.status == Competition.Status.DRAFT
    assert organizer in comp.admins.all()

    resp = client.post(
        reverse("leagues:wizard_dates", args=[comp.pk]),
        {
            "timeframe": "WEEKLY",
            "start_date": start.isoformat(),
            "end_date": "",
            "num_weeks": "4",
            "session_start_time": "18:00",
            "registration_opens": dt.date.today().isoformat(),
            "registration_closes": (start - dt.timedelta(days=1)).isoformat(),
            "rr_mode": "CUSTOM",
            "custom_total_games": "16",
            "game_length_minutes": "20",
        },
    )
    assert resp.status_code == 302, resp.context["form"].errors
    assert comp.sessions.count() == 4

    resp = client.post(reverse("leagues:wizard_courts", args=[comp.pk]), {"courts": "Court 1\nCourt 2"})
    assert resp.status_code == 302
    assert comp.courts.count() == 2

    sessions = list(comp.sessions.all())
    courts = [str(c) for c in comp.courts.values_list("pk", flat=True)]
    base = {
        "form-TOTAL_FORMS": "4",
        "form-INITIAL_FORMS": "4",
        "form-MIN_NUM_FORMS": "0",
        "form-MAX_NUM_FORMS": "1000",
    }
    for i, s in enumerate(sessions):
        base.update(
            {
                f"form-{i}-id": str(s.pk),
                f"form-{i}-name": s.name,
                f"form-{i}-date": s.date.isoformat(),
                f"form-{i}-start_time": "18:00",
                f"form-{i}-end_time": "",
                f"form-{i}-planned_games": "0",
                f"form-{i}-courts": courts,
            }
        )

    # "Suggest split" fills 4/4/4/4 without saving
    resp = client.post(reverse("leagues:wizard_sessions", args=[comp.pk]), {**base, "suggest_split": "1"})
    assert resp.status_code == 200
    assert [f["planned_games"].value() for f in resp.context["formset"].forms] == ["4", "4", "4", "4"]
    assert sum(comp.sessions.values_list("planned_games", flat=True)) == 0

    # Override to 5/4/4/3 and save
    for i, games in enumerate([5, 4, 4, 3]):
        base[f"form-{i}-planned_games"] = str(games)
    resp = client.post(reverse("leagues:wizard_sessions", args=[comp.pk]), base)
    assert resp.status_code == 302
    assert list(comp.sessions.values_list("planned_games", flat=True)) == [5, 4, 4, 3]

    resp = client.post(reverse("leagues:change_status", args=[comp.pk]), {"status": "REG_OPEN"})
    comp.refresh_from_db()
    assert comp.status == Competition.Status.REGISTRATION_OPEN


# --- Player registration flow ------------------------------------------------------------------


def test_player_registers_with_partner_and_partner_accepts(client: Client, make_competition, make_user, organizer) -> None:  # type: ignore[no-untyped-def]
    comp = make_competition()
    m = make_user("m@example.com", gender="M")
    f = make_user("f@example.com", gender="F")

    client.force_login(m)
    resp = client.post(
        reverse("leagues:register", args=[comp.slug]),
        {"mode": "PARTNER", "partner_email": "f@example.com", "desired_games": "8"},
    )
    assert resp.status_code == 302

    client.force_login(f)
    assert "invited you" in client.get(reverse("home")).content.decode()
    client.post(reverse("leagues:respond_invitation", args=[comp.slug]), {"response": "accept"})

    client.force_login(organizer)
    reg = Registration.objects.get(competition=comp, player=m)
    client.post(reverse("leagues:registration_action", args=[comp.pk, reg.pk, "approve"]))
    assert comp.teams.count() == 1


def test_ineligible_player_sees_reason_and_cannot_register(client: Client, make_competition, make_user) -> None:  # type: ignore[no-untyped-def]
    comp = make_competition(division="advanced")
    client.force_login(make_user(skill_level="BEGINNER"))
    html = client.get(comp.get_absolute_url()).content.decode()
    assert "can&#x27;t register" in html or "can't register" in html
    resp = client.post(reverse("leagues:register", args=[comp.slug]), {"mode": "NEED"})
    assert resp.status_code == 200  # form re-rendered with errors
    assert not Registration.objects.exists()


def test_withdraw_is_post_only(client: Client, make_competition, make_user) -> None:  # type: ignore[no-untyped-def]
    comp = make_competition()
    p = make_user()
    client.force_login(p)
    client.post(reverse("leagues:register", args=[comp.slug]), {"mode": "NEED"})
    assert client.get(reverse("leagues:withdraw", args=[comp.slug])).status_code == 405
    client.post(reverse("leagues:withdraw", args=[comp.slug]))
    assert Registration.objects.get(player=p).status == Registration.Status.WITHDRAWN


def test_organizer_pages_render(client: Client, make_competition, organizer, make_user) -> None:  # type: ignore[no-untyped-def]
    comp = make_competition()
    client.force_login(make_user("needy@example.com", gender="F"))
    client.post(reverse("leagues:register", args=[comp.slug]), {"mode": "NEED"})
    client.force_login(organizer)
    for url in (
        reverse("leagues:dashboard"),
        reverse("leagues:manage", args=[comp.pk]),
        reverse("leagues:registrations", args=[comp.pk]),
        reverse("leagues:wizard_basics_edit", args=[comp.pk]),
        reverse("leagues:wizard_dates", args=[comp.pk]),
        reverse("leagues:wizard_courts", args=[comp.pk]),
        comp.get_absolute_url(),
        reverse("leagues:list"),
    ):
        assert client.get(url).status_code == 200, url
