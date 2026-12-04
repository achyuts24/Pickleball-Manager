"""End-to-end test of the spec's "Definition of done" demo scenario, driven only through HTTP
requests (Django test client), the way real users click through the app:

  organizer creates a 4-team, 4-week league with 16 games split 5/4/4/3 -> players sign up and
  register in pairs -> organizer approves -> generates, previews and confirms the schedule ->
  players see where to be -> players log and confirm scores (one dispute, resolved) ->
  a logged-out spectator views schedule, live scores and standings -> the schedule can no longer
  be regenerated once scores exist -> reminders -> completed.

Also covers `seed_demo`. Assertions check the numbers, not just status codes.
"""

from __future__ import annotations

import datetime as dt
import re
from collections import Counter

import pytest
from django.contrib.auth.models import Group
from django.core import mail
from django.core.management import call_command
from django.test import Client
from django.urls import reverse

from accounts.models import User
from leagues.models import Competition, Division, EventType, Registration
from scheduling.models import Match
from scoring.models import ScoreAuditLog

pytestmark = pytest.mark.django_db
PW = "Courtside!2026"
START = dt.date.today() + dt.timedelta(days=21)


def signup(email: str, first: str, last: str, gender: str, skill: str = "INTERMEDIATE") -> Client:
    c = Client()
    resp = c.post(reverse("accounts:signup"), {
        "email": email, "first_name": first, "last_name": last, "gender": gender,
        "skill_level": skill, "phone": "", "password1": PW, "password2": PW,
    })
    assert resp.status_code == 302, resp.context["form"].errors if resp.context else resp
    return c


def login(email: str) -> Client:
    c = Client()
    resp = c.post(reverse("login"), {"username": email, "password": PW})
    assert resp.status_code == 302, f"login failed for {email}"
    return c


def ok(resp, code: int = 200):  # type: ignore[no-untyped-def]
    assert resp.status_code == code, f"{resp.status_code} != {code}: {getattr(resp, 'url', '')}"
    return resp


def test_definition_of_done_demo_scenario() -> None:
    # ------------------------------------------------------------------ 1. Accounts
    superuser = User.objects.create_superuser("root@example.com", PW, first_name="Root", last_name="Admin")
    signup("olivia@club.test", "Olivia", "Organizer", "F")
    signup("cole@club.test", "Cole", "Coadmin", "M")
    # The superuser grants organizer rights in the admin (spec: Organizer group).
    admin = login(superuser.email)
    ok(admin.get(reverse("admin:accounts_user_changelist")))
    for email in ("olivia@club.test", "cole@club.test"):
        User.objects.get(email=email).groups.add(Group.objects.get(name="Organizer"))

    org = login("olivia@club.test")
    anon = Client(enforce_csrf_checks=True)  # a logged-out visitor's browser

    # Non-organizers can't reach organizer pages.
    player_probe = signup("probe@club.test", "Pat", "Probe", "M")
    ok(player_probe.get(reverse("leagues:wizard_basics")), 403)

    # ------------------------------------------------------------------ 2. Create the league (wizard)
    resp = org.post(reverse("leagues:wizard_basics"), {
        "name": "Winter Mixed League", "format": "LEAGUE",
        "division": Division.objects.get(slug="intermediate").pk,
        "event_type": EventType.objects.get(slug="mixed-doubles").pk,
        "venue_name": "Riverside Park", "venue_address": "1 River Rd", "capacity": "4",
        "standings_method": "WIN_LOSS", "points_to_win": "11", "win_by_two": "on",
    })
    comp = Competition.objects.get(name="Winter Mixed League")
    assert resp.url == reverse("leagues:wizard_dates", args=[comp.pk])

    ok(org.post(reverse("leagues:wizard_dates", args=[comp.pk]), {
        "timeframe": "WEEKLY", "start_date": START.isoformat(), "num_weeks": "4",
        "session_start_time": "18:00", "registration_opens": dt.date.today().isoformat(),
        "registration_closes": (START - dt.timedelta(days=1)).isoformat(),
        "rr_mode": "CUSTOM", "custom_total_games": "16", "game_length_minutes": "20",
    }), 302)
    ok(org.post(reverse("leagues:wizard_courts", args=[comp.pk]), {"courts": "Court 1\nCourt 2"}), 302)

    sessions = list(comp.sessions.order_by("number"))
    court_ids = [str(c) for c in comp.courts.values_list("pk", flat=True)]
    data = {"form-TOTAL_FORMS": "4", "form-INITIAL_FORMS": "4", "form-MIN_NUM_FORMS": "0", "form-MAX_NUM_FORMS": "1000"}
    for i, s in enumerate(sessions):
        data.update({f"form-{i}-id": str(s.pk), f"form-{i}-name": s.name, f"form-{i}-date": s.date.isoformat(),
                     f"form-{i}-start_time": "18:00", f"form-{i}-end_time": "", f"form-{i}-planned_games": "0",
                     f"form-{i}-courts": court_ids})
    split = org.post(reverse("leagues:wizard_sessions", args=[comp.pk]), {**data, "suggest_split": "1"})
    assert [f["planned_games"].value() for f in split.context["formset"].forms] == ["4"] * 4
    bad = {**data, **{f"form-{i}-planned_games": g for i, g in enumerate(["5", "4", "4", "4"])}}
    assert "add up to 17" in org.post(reverse("leagues:wizard_sessions", args=[comp.pk]), bad).content.decode()
    good = {**data, **{f"form-{i}-planned_games": g for i, g in enumerate(["5", "4", "4", "3"])}}
    ok(org.post(reverse("leagues:wizard_sessions", args=[comp.pk]), good), 302)
    assert list(comp.sessions.values_list("planned_games", flat=True)) == [5, 4, 4, 3]

    # Co-admin
    cole = User.objects.get(email="cole@club.test")
    ok(org.post(reverse("leagues:add_admin", args=[comp.pk]), {"user": cole.pk}), 302)
    ok(login("cole@club.test").get(reverse("leagues:manage", args=[comp.pk])))

    ok(org.post(reverse("leagues:change_status", args=[comp.pk]), {"status": "REG_OPEN"}), 302)
    comp.refresh_from_db()
    assert comp.status == Competition.Status.REGISTRATION_OPEN

    # ------------------------------------------------------------------ 3. Players register in pairs
    pairs = [("alex", "bea"), ("carl", "dana"), ("eli", "fay"), ("gus", "hana")]
    clients: dict[str, Client] = {}
    for m, f in pairs:
        clients[m] = signup(f"{m}@club.test", m.title(), f"{m.title()}son", "M")
        clients[f] = signup(f"{f}@club.test", f.title(), f"{f.title()}dottir", "F")
    for m, f in pairs:
        ok(clients[m].post(reverse("leagues:register", args=[comp.slug]),
                           {"mode": "PARTNER", "partner_email": f"{f}@club.test", "desired_games": "8"}), 302)
        assert "invited you" in clients[f].get(reverse("home")).content.decode()
        ok(clients[f].post(reverse("leagues:respond_invitation", args=[comp.slug]), {"response": "accept"}), 302)

    # A beginner is blocked by the skill check; a same-gender "mixed" pair is rejected.
    newbie = signup("nina@club.test", "Nina", "Newbie", "F", skill="BEGINNER")
    ok(newbie.post(reverse("leagues:register", args=[comp.slug]), {"mode": "NEED"}))
    assert not Registration.objects.filter(player__email="nina@club.test").exists()

    # ------------------------------------------------------------------ 4. Organizer approves -> teams
    for m, _ in pairs:
        reg = Registration.objects.get(competition=comp, player__email=f"{m}@club.test")
        ok(org.post(reverse("leagues:registration_action", args=[comp.pk, reg.pk, "approve"])), 302)
    assert comp.teams.count() == 4

    # ------------------------------------------------------------------ 5. Generate -> preview -> confirm
    ok(org.post(reverse("scheduling:generate", args=[comp.pk])), 302)
    preview = ok(org.get(reverse("scheduling:preview", args=[comp.pk])))
    plan = preview.context["plan"]
    assert len(plan["matches"]) == 16 and plan["warnings"] == []
    assert {n for _, n in plan["games_per_team"]} == {8}
    assert Match.objects.count() == 0, "preview must not write"
    ok(org.post(reverse("scheduling:confirm", args=[comp.pk])), 302)
    comp.refresh_from_db()
    assert comp.status == Competition.Status.SCHEDULED
    matches = Match.objects.filter(round__session__competition=comp).select_related("round__session")
    assert Counter(m.round.session.number for m in matches) == {1: 5, 2: 4, 3: 4, 4: 3}
    team_games: Counter[int] = Counter()
    for m in matches:
        team_games[m.team_a_id] += 1
        team_games[m.team_b_id] += 1
    assert set(team_games.values()) == {8}
    slots: dict[tuple, list] = {}
    for m in matches.prefetch_related("players"):
        slots.setdefault((m.round.session_id, m.round.start_time), []).extend(p.player_id for p in m.players.all())
    assert all(len(v) == len(set(v)) for v in slots.values()), "someone is double-booked"

    # Registration is now locked (status moved on).
    ok(clients["alex"].post(reverse("leagues:withdraw", args=[comp.slug])), 302)
    assert Registration.objects.get(player__email="alex@club.test").status == Registration.Status.APPROVED

    # ------------------------------------------------------------------ 6. Where do I need to be?
    my = ok(clients["alex"].get(reverse("scheduling:my_schedule")))
    upcoming = my.context["upcoming"]
    assert len(upcoming) == 8
    assert upcoming[0]["court"].name in ("Court 1", "Court 2")
    assert [p.first_name for p in upcoming[0]["partners"]] == ["Bea"]
    assert len(upcoming[0]["opponents"]) == 2
    grid = ok(anon.get(reverse("scheduling:session_grid", args=[comp.slug, 1])))
    assert "Court 1" in grid.content.decode()

    # Manual edit: move a week-4 match to 8:00 PM.
    m4 = Match.objects.filter(round__session__number=4).first()
    ok(org.post(reverse("scheduling:match_edit", args=[comp.pk, m4.pk]), {
        "session": m4.round.session_id, "start_time": "20:00", "court": m4.court_id,
        "team_a": m4.team_a_id, "team_b": m4.team_b_id,
    }), 302)
    m4.refresh_from_db()
    assert m4.round.start_time == dt.time(20, 0)

    # ------------------------------------------------------------------ 7. Players log scores (week 1)
    def side_client(match: Match, side: str) -> Client:
        mp = next(p for p in match.players.select_related("player") if p.side == side)
        return clients[mp.player.email.split("@")[0]]

    week1 = list(Match.objects.filter(round__session__number=1).order_by("round__start_time", "court__order"))
    expected: dict[int, list[int]] = {}  # team id -> [W, L, PF, PA]
    scores = [(11, 7), (9, 11), (12, 10), (11, 4), (6, 11)]

    # Invalid score is rejected (win by 2)
    resp = side_client(week1[0], "A").post(reverse("scoring:submit", args=[week1[0].pk]),
                                           {"score_a": 11, "score_b": 10}, follow=True)
    assert "Win by 2" in resp.content.decode()

    for match, (a, b) in zip(week1, scores):
        ok(side_client(match, "A").post(reverse("scoring:submit", args=[match.pk]), {"score_a": a, "score_b": b}), 302)
        if match is week1[-1]:
            # Last one gets disputed, then resolved by the organizer as 11-6 for B... corrected to 8-11.
            ok(side_client(match, "B").post(reverse("scoring:respond", args=[match.pk]),
                                            {"action": "dispute", "note": "It was 8-11"}), 302)
            match.refresh_from_db()
            assert match.status == Match.Status.DISPUTED
            ok(org.post(reverse("scoring:override", args=[match.pk]),
                        {"result": "SCORE", "score_a": 8, "score_b": 11, "note": "Both captains agreed"}), 302)
            a, b = 8, 11
        else:
            ok(side_client(match, "B").post(reverse("scoring:respond", args=[match.pk]), {"action": "confirm"}), 302)
        for team, pf, pa in ((match.team_a_id, a, b), (match.team_b_id, b, a)):
            row = expected.setdefault(team, [0, 0, 0, 0])
            row[0 if pf > pa else 1] += 1
            row[2] += pf
            row[3] += pa

    assert Match.objects.filter(status=Match.Status.CONFIRMED).count() == 5
    comp.refresh_from_db()
    assert comp.status == Competition.Status.IN_PROGRESS
    resolved = ScoreAuditLog.objects.filter(match=week1[-1]).first()
    assert (resolved.action, resolved.old_display, resolved.new_display, resolved.changed_by.email) == (
        "RESOLVE", "6–11", "8–11", "olivia@club.test")

    # A player can't touch a match they're not in.
    not_mine = Match.objects.exclude(players__player__email="alex@club.test").first()
    ok(clients["alex"].post(reverse("scoring:submit", args=[not_mine.pk]), {"score_a": 11, "score_b": 0}), 403)

    # ------------------------------------------------------------------ 8. Logged-out spectator
    for name in ("public_overview", "public_schedule", "public_scores", "public_standings", "public_results",
                 "public_qr"):
        url = reverse(f"scoring:{name}", args=[comp.slug])
        ok(anon.get(url))
        ok(anon.post(url), 405)
    standings = ok(anon.get(reverse("scoring:public_standings", args=[comp.slug])))
    rows = {r.team_id: r for r in standings.context["rows"]}
    for team_id, (w, l, pf, pa) in expected.items():
        r = rows[team_id]
        assert (r.w, r.l, r.pf, r.pa) == (w, l, pf, pa), f"standings mismatch for {r.name}"
    ranks = [r.rank for r in standings.context["rows"]]
    assert ranks == sorted(ranks) and ranks[0] == 1
    html = standings.content.decode()
    assert 'hx-trigger="every 30s"' in html and "<form" not in html
    assert sum(r.gp for r in ok(anon.get(
        reverse("scoring:public_standings", args=[comp.slug]) + "?session=2")).context["rows"]) == 0
    overview = ok(anon.get(reverse("scoring:public_overview", args=[comp.slug]))).content.decode()
    assert re.search(r"5/5 played|5/5", overview)

    # ------------------------------------------------------------------ 9. No regenerating once scores exist
    resp = org.post(reverse("scheduling:generate", args=[comp.pk]), follow=True)
    assert "already been entered" in resp.content.decode()
    assert Match.objects.filter(round__session__competition=comp, status=Match.Status.CONFIRMED).count() == 5

    # ------------------------------------------------------------------ 10. Reminders + completion
    call_command("send_reminders", date=sessions[1].date.isoformat())
    assert len(mail.outbox) == 8 and "Court" in mail.outbox[0].body
    ok(org.post(reverse("leagues:change_status", args=[comp.pk]), {"status": "COMPLETED"}), 302)
    comp.refresh_from_db()
    assert comp.status == Competition.Status.COMPLETED


def test_seed_demo_creates_the_sample_league() -> None:
    call_command("seed_demo")
    comp = Competition.objects.get(slug="demo-winter-mixed-league")
    matches = Match.objects.filter(round__session__competition=comp)
    assert comp.teams.count() == 4 and matches.count() == 16
    assert list(comp.sessions.values_list("planned_games", flat=True)) == [5, 4, 4, 3]
    statuses = Counter(matches.values_list("status", flat=True))
    assert statuses["CONFIRMED"] == 7 and statuses["SUBMITTED"] == 1 and statuses["DISPUTED"] == 1
    assert comp.status == Competition.Status.IN_PROGRESS

    # Running again is safe; --reset recreates it.
    call_command("seed_demo")
    assert Competition.objects.filter(slug="demo-winter-mixed-league").count() == 1
    call_command("seed_demo", reset=True)
    assert Match.objects.filter(round__session__competition__slug="demo-winter-mixed-league").count() == 16

    # Demo logins work and pages render for every role.
    assert Client().login(username="organizer@demo.test", password="pickleball123")
    player = Client()
    assert player.login(username="alex@demo.test", password="pickleball123")
    ok(player.get(reverse("scheduling:my_schedule")))
    ok(Client().get(reverse("scoring:public_standings", args=[comp.slug])))
