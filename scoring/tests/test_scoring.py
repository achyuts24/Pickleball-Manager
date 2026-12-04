"""Score rules, submit/confirm/dispute workflow, audit log, permissions and spectator pages."""

from __future__ import annotations

import pytest
from django.contrib.auth.models import Group
from django.core import mail
from django.core.exceptions import PermissionDenied
from django.core.management import call_command
from django.test import Client
from django.urls import reverse

from leagues.models import Competition
from leagues.services import ServiceError
from scheduling import services as sched
from scheduling.models import Match
from scoring import services
from scoring.models import ScoreAuditLog

pytestmark = pytest.mark.django_db
Status = Match.Status


@pytest.fixture
def scheduled(league):  # type: ignore[no-untyped-def]
    comp = league()
    sched.confirm_plan(comp, sched.build_plan(comp))
    comp.refresh_from_db()
    return comp


@pytest.fixture
def match(scheduled):  # type: ignore[no-untyped-def]
    return Match.objects.filter(round__session__competition=scheduled).first()


def player(match: Match, side: str, which: int = 0):  # type: ignore[no-untyped-def]
    return [mp.player for mp in match.players.select_related("player") if mp.side == side][which]


# --- Score rules ----------------------------------------------------------------------------


@pytest.mark.parametrize(
    "a,b,to,win_by_two,ok",
    [
        (11, 9, 11, True, True),
        (11, 10, 11, True, False),   # must win by 2
        (12, 10, 11, True, True),    # extended game
        (13, 10, 11, True, False),   # would have ended at 12-10
        (10, 8, 11, True, False),    # nobody reached 11
        (11, 11, 11, True, False),   # tie
        (11, 10, 11, False, True),   # win by 1 allowed
        (21, 19, 21, True, True),
        (9, 11, 11, True, True),     # side B wins
    ],
)
def test_score_rules(a, b, to, win_by_two, ok) -> None:  # type: ignore[no-untyped-def]
    assert (services.score_problems(a, b, to, win_by_two) == []) is ok


# --- Workflow ----------------------------------------------------------------------------------


def test_submit_then_confirm(match) -> None:  # type: ignore[no-untyped-def]
    services.submit_score(match, player(match, "A"), 11, 7)
    assert match.status == Status.SUBMITTED
    with pytest.raises(ServiceError, match="other team has to confirm"):
        services.confirm_score(match, player(match, "A", 1))  # your own partner can't confirm
    services.confirm_score(match, player(match, "B"))
    match.refresh_from_db()
    assert match.status == Status.CONFIRMED
    comp = match.round.session.competition
    comp.refresh_from_db()
    assert comp.status == Competition.Status.IN_PROGRESS

    logs = list(ScoreAuditLog.objects.filter(match=match).order_by("pk"))
    assert [log.action for log in logs] == ["SUBMIT", "CONFIRM"]
    assert (logs[0].old_display, logs[0].new_display) == ("—", "11–7")


def test_dispute_then_organizer_resolves(match, organizer) -> None:  # type: ignore[no-untyped-def]
    services.submit_score(match, player(match, "A"), 11, 7)
    services.dispute_score(match, player(match, "B"), "It was 11-9")
    assert match.status == Status.DISPUTED
    with pytest.raises(ServiceError):
        services.submit_score(match, player(match, "A"), 11, 9)  # players can't change a disputed match
    services.organizer_set_score(match, organizer, 11, 9, note="Checked with both teams")
    log = ScoreAuditLog.objects.filter(match=match).first()  # newest first
    assert (log.action, log.old_display, log.new_display, log.changed_by) == ("RESOLVE", "11–7", "11–9", organizer)


def test_other_team_cannot_overwrite_submitted_score(match) -> None:  # type: ignore[no-untyped-def]
    services.submit_score(match, player(match, "A"), 11, 7)
    services.submit_score(match, player(match, "A", 1), 11, 8)  # same team may correct it
    with pytest.raises(ServiceError, match="already submitted"):
        services.submit_score(match, player(match, "B"), 7, 11)


def test_invalid_score_rejected_and_not_logged(match) -> None:  # type: ignore[no-untyped-def]
    with pytest.raises(ServiceError, match="Win by 2"):
        services.submit_score(match, player(match, "A"), 11, 10)
    assert not ScoreAuditLog.objects.exists()


def test_forfeit_and_reopen(match, organizer) -> None:  # type: ignore[no-untyped-def]
    services.organizer_set_score(match, organizer, forfeit_winner="B")
    assert match.status == Status.FORFEIT and match.winner_side == "B"
    services.reopen_match(match, organizer)
    assert match.status == Status.SCHEDULED and match.score_a is None


# --- Permissions ---------------------------------------------------------------------------------


def test_player_cannot_submit_for_someone_elses_match(match, make_user) -> None:  # type: ignore[no-untyped-def]
    with pytest.raises(PermissionDenied):
        services.submit_score(match, make_user(), 11, 5)


def test_player_cannot_edit_another_match_via_the_page(client: Client, scheduled) -> None:  # type: ignore[no-untyped-def]
    mine = Match.objects.filter(round__session__competition=scheduled).first()
    me = player(mine, "A")
    other = Match.objects.filter(round__session__competition=scheduled).exclude(players__player=me).first()
    client.force_login(me)
    assert client.post(reverse("scoring:submit", args=[other.pk]), {"score_a": 11, "score_b": 2}).status_code == 403
    other.refresh_from_db()
    assert other.status == Status.SCHEDULED


def test_non_organizer_gets_403_on_override(client: Client, match) -> None:  # type: ignore[no-untyped-def]
    client.force_login(player(match, "A"))
    resp = client.post(reverse("scoring:override", args=[match.pk]), {"result": "SCORE", "score_a": 11, "score_b": 0})
    assert resp.status_code == 403


def test_organizer_of_another_competition_gets_403(client: Client, match, make_user) -> None:  # type: ignore[no-untyped-def]
    other = make_user("other@example.com")
    other.groups.add(Group.objects.get(name="Organizer"))
    client.force_login(other)
    resp = client.post(reverse("scoring:override", args=[match.pk]), {"result": "SCORE", "score_a": 11, "score_b": 0})
    assert resp.status_code == 403


def test_anonymous_user_is_sent_to_login(client: Client, match) -> None:  # type: ignore[no-untyped-def]
    resp = client.post(reverse("scoring:submit", args=[match.pk]), {"score_a": 11, "score_b": 2})
    assert resp.status_code == 302 and reverse("login") in resp.url


# --- Pages ------------------------------------------------------------------------------------------


def test_full_flow_through_the_pages(client: Client, match, organizer) -> None:  # type: ignore[no-untyped-def]
    client.force_login(player(match, "A"))
    url = reverse("scoring:match_detail", args=[match.pk])
    assert client.get(url).status_code == 200
    resp = client.post(reverse("scoring:submit", args=[match.pk]), {"score_a": 11, "score_b": 10}, follow=True)
    assert "Win by 2" in resp.content.decode()  # error shown as a message
    client.post(reverse("scoring:submit", args=[match.pk]), {"score_a": 11, "score_b": 6})

    client.force_login(player(match, "B"))
    assert "Confirm score" in client.get(reverse("scheduling:my_schedule")).content.decode()
    client.post(reverse("scoring:respond", args=[match.pk]), {"action": "dispute", "note": "nope"})

    client.force_login(organizer)
    assert "Disputed" in client.get(reverse("scoring:scores", args=[match.round.session.competition_id])).content.decode()
    client.post(reverse("scoring:override", args=[match.pk]), {"result": "SCORE", "score_a": 11, "score_b": 8})
    match.refresh_from_db()
    assert (match.status, match.score_b) == (Status.CONFIRMED, 8)


PUBLIC_PAGES = ["public_overview", "public_schedule", "public_scores", "public_standings", "public_results", "public_qr"]


@pytest.mark.parametrize("name", PUBLIC_PAGES)
def test_spectator_pages_need_no_login_and_reject_post(scheduled, name: str) -> None:
    url = reverse(f"scoring:{name}", args=[scheduled.slug])
    browser = Client(enforce_csrf_checks=True)  # behaves like a real browser
    assert browser.get(url).status_code == 200
    assert browser.post(url).status_code == 405


def test_spectator_pages_have_no_forms(client: Client, scheduled) -> None:
    for name in PUBLIC_PAGES[:-1]:
        assert "<form" not in client.get(reverse(f"scoring:{name}", args=[scheduled.slug])).content.decode()


def test_spectator_pages_hidden_for_drafts(client: Client, scheduled) -> None:
    scheduled.status = Competition.Status.DRAFT
    scheduled.save()
    assert client.get(reverse("scoring:public_standings", args=[scheduled.slug])).status_code == 404


def test_standings_auto_refresh(client: Client, scheduled, organizer) -> None:
    m = Match.objects.filter(round__session__competition=scheduled).first()
    services.organizer_set_score(m, organizer, 11, 4)
    url = reverse("scoring:public_standings", args=[scheduled.slug])
    assert 'hx-trigger="every 30s"' in client.get(url).content.decode()
    table_only = client.get(url, HTTP_HX_REQUEST="true").content.decode()  # what HTMX fetches
    assert "<table" in table_only and "<html" not in table_only and m.team_a.name in table_only


def test_qr_code_is_an_svg(client: Client, scheduled) -> None:
    resp = client.get(reverse("scoring:public_qr", args=[scheduled.slug]))
    assert resp["Content-Type"] == "image/svg+xml" and resp.content.lstrip().startswith(b"<svg")


def test_send_reminders(scheduled) -> None:
    call_command("send_reminders", date=scheduled.sessions.get(number=1).date.isoformat())
    assert len(mail.outbox) == 8  # all 8 players play in week 1
    assert "Court" in mail.outbox[0].body
