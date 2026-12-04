"""AI assistant tests. Claude is replaced by a fake client, so there are no network calls or costs."""

from __future__ import annotations

import datetime as dt
import json
from types import SimpleNamespace

import pytest
from django.test import Client
from django.urls import reverse

from ai_assistant import services
from leagues.models import Competition, Division, EventType
from scheduling import services as sched
from scheduling.models import Match

pytestmark = pytest.mark.django_db

EXAMPLE = ("4 week intermediate mixed doubles league, 4 teams, 16 games total, 5 games week 1, "
           "play everyone at least twice, standings by total points")
# What Claude would send back for EXAMPLE.
EXAMPLE_REPLY = {
    "name": "Intermediate Mixed Doubles League",
    "division": "intermediate",
    "event_type": "mixed-doubles",
    "capacity": 4,
    "rr_mode": "CUSTOM",
    "custom_total_games": 16,
    "standings_method": "POINTS",
    "num_weeks": 4,
    "courts": 2,
    "session_games": [5],
    "notes": ["16 games means every pair meets at least twice."],
}


class FakeClaude:
    """Stands in for anthropic.Anthropic(): remembers what it was sent, returns a canned reply."""

    def __init__(self, reply: str, stop_reason: str = "end_turn") -> None:
        self.sent: list[dict] = []
        self.reply, self.stop_reason = reply, stop_reason
        self.messages = SimpleNamespace(create=self.create)

    def create(self, **kwargs):  # type: ignore[no-untyped-def]
        self.sent.append(kwargs)
        return SimpleNamespace(stop_reason=self.stop_reason,
                               content=[SimpleNamespace(type="text", text=self.reply)])


@pytest.fixture
def ai_on(settings):  # type: ignore[no-untyped-def]
    settings.AI_ENABLED = True
    settings.ANTHROPIC_API_KEY = "test-key"
    settings.ANTHROPIC_MODEL = "claude-sonnet-5-5"


@pytest.fixture
def fake_claude(monkeypatch):  # type: ignore[no-untyped-def]
    def install(reply: str, stop_reason: str = "end_turn") -> FakeClaude:
        fake = FakeClaude(reply, stop_reason)
        monkeypatch.setattr(services, "_client", lambda: fake)
        return fake
    return install


# --- On / off -----------------------------------------------------------------------------------


def test_hidden_when_turned_off(client: Client, organizer, make_competition, settings) -> None:  # type: ignore[no-untyped-def]
    settings.AI_ENABLED = False
    comp = make_competition()
    client.force_login(organizer)
    assert "Ask AI" not in client.get(reverse("leagues:wizard_basics")).content.decode()
    assert "Ask about this competition" not in client.get(reverse("leagues:manage", args=[comp.pk])).content.decode()
    assert client.post(reverse("ai_assistant:draft"), {"description": "x"}).status_code == 404


def test_shown_when_turned_on(client: Client, organizer, make_competition, ai_on) -> None:  # type: ignore[no-untyped-def]
    comp = make_competition()
    client.force_login(organizer)
    assert "Ask AI to fill this in" in client.get(reverse("leagues:wizard_basics")).content.decode()
    assert "Ask about this competition" in client.get(reverse("leagues:manage", args=[comp.pk])).content.decode()


# --- Description -> form values ----------------------------------------------------------------


def test_clean_draft_maps_the_example() -> None:
    draft = services.clean_draft(EXAMPLE_REPLY)
    assert draft["basics"]["division"] == Division.objects.get(slug="intermediate").pk
    assert draft["basics"]["event_type"] == EventType.objects.get(slug="mixed-doubles").pk
    assert draft["basics"]["capacity"] == 4 and draft["basics"]["standings_method"] == "POINTS"
    assert draft["dates"] == {"rr_mode": "CUSTOM", "custom_total_games": 16, "timeframe": "WEEKLY", "num_weeks": 4}
    assert draft["session_games"] == [5, 4, 4, 3]  # week 1 given; the other 11 games split evenly
    assert draft["courts"] == 2


def test_clean_draft_ignores_invalid_values() -> None:
    draft = services.clean_draft({"division": "pro", "capacity": 9999, "points_to_win": 7, "notes": []})
    assert draft["basics"] == {}


def test_draft_asks_for_json_matching_the_schema(ai_on, fake_claude) -> None:  # type: ignore[no-untyped-def]
    fake = fake_claude(json.dumps(EXAMPLE_REPLY))
    services.draft_competition(EXAMPLE)
    sent = fake.sent[0]
    assert sent["model"] == "claude-sonnet-5-5"
    assert sent["output_config"]["format"] == {"type": "json_schema", "schema": services.COMPETITION_SCHEMA}
    assert sent["messages"][0]["content"] == EXAMPLE


def test_problems_become_friendly_errors(ai_on, fake_claude) -> None:  # type: ignore[no-untyped-def]
    fake_claude("", stop_reason="refusal")
    with pytest.raises(services.AIError, match="declined"):
        services.draft_competition("x")
    fake_claude("not json")
    with pytest.raises(services.AIError, match="expected format"):
        services.draft_competition("x")


def test_ai_prefills_the_wizard_but_saves_nothing(client: Client, organizer, ai_on, fake_claude) -> None:  # type: ignore[no-untyped-def]
    fake_claude(json.dumps(EXAMPLE_REPLY))
    client.force_login(organizer)
    client.post(reverse("ai_assistant:draft"), {"description": EXAMPLE})
    assert not Competition.objects.exists()  # the AI wrote nothing

    form = client.get(reverse("leagues:wizard_basics")).context["form"]
    assert form["capacity"].value() == 4 and form["standings_method"].value() == "POINTS"

    # The organizer reviews step 1, adds the venue, and saves it.
    data = {k: v for k, v in form.initial.items() if k in form.fields}
    data.update({"venue_name": "Riverside Park", "format": "LEAGUE", "points_to_win": 11, "win_by_two": "on"})
    client.post(reverse("leagues:wizard_basics"), data)
    comp = Competition.objects.get()

    dates_form = client.get(reverse("leagues:wizard_dates", args=[comp.pk])).context["form"]
    assert dates_form["custom_total_games"].value() == 16 and dates_form["num_weeks"].value() == 4
    start = dt.date.today() + dt.timedelta(days=21)
    client.post(reverse("leagues:wizard_dates", args=[comp.pk]), {
        "timeframe": "WEEKLY", "start_date": start.isoformat(), "num_weeks": "4", "session_start_time": "18:00",
        "rr_mode": "CUSTOM", "custom_total_games": "16", "game_length_minutes": "20",
    })
    assert client.get(reverse("leagues:wizard_courts", args=[comp.pk])).context["form"]["courts"].value() == "Court 1\nCourt 2"
    client.post(reverse("leagues:wizard_courts", args=[comp.pk]), {"courts": "Court 1\nCourt 2"})
    formset = client.get(reverse("leagues:wizard_sessions", args=[comp.pk])).context["formset"]
    assert [f["planned_games"].value() for f in formset.forms] == [5, 4, 4, 3]
    assert list(comp.sessions.values_list("planned_games", flat=True)) == [0, 0, 0, 0]  # still not saved


# --- Ask about this competition -------------------------------------------------------------------


@pytest.fixture
def played_league(league, organizer):  # type: ignore[no-untyped-def]
    from scoring import services as scoring

    comp = league()
    sched.confirm_plan(comp, sched.build_plan(comp))
    for m in Match.objects.filter(round__session__number=1):
        scoring.organizer_set_score(m, organizer, 11, 6)
    return comp


def test_summary_has_standings_and_matches(played_league) -> None:  # type: ignore[no-untyped-def]
    data = services.competition_summary(played_league)
    assert len(data["matches"]) == 16 and len(data["standings"]) == 4
    assert sum(1 for m in data["matches"] if m["score"]) == 5
    json.dumps(data)  # must turn into JSON


def test_ask_answers_and_changes_nothing(client: Client, played_league, organizer, ai_on, fake_claude) -> None:  # type: ignore[no-untyped-def]
    fake = fake_claude("Team A has the most wins (2).")
    before = list(Match.objects.order_by("pk").values_list("status", "score_a", "score_b"))
    client.force_login(organizer)
    resp = client.post(reverse("ai_assistant:ask", args=[played_league.pk]), {"question": "Who has the most wins?"},
                       follow=True)
    assert "Team A has the most wins" in resp.content.decode()
    assert "Who has the most wins?" in fake.sent[0]["messages"][0]["content"]
    assert list(Match.objects.order_by("pk").values_list("status", "score_a", "score_b")) == before


def test_ask_requires_competition_admin(client: Client, played_league, make_user, ai_on, fake_claude) -> None:  # type: ignore[no-untyped-def]
    fake_claude("nope")
    client.force_login(make_user())
    assert client.post(reverse("ai_assistant:ask", args=[played_league.pk]), {"question": "hi"}).status_code == 403


def test_question_length_limit(played_league, ai_on, fake_claude) -> None:  # type: ignore[no-untyped-def]
    fake_claude("x")
    with pytest.raises(services.AIError, match="under 500"):
        services.ask_about_competition(played_league, "x" * 501)
