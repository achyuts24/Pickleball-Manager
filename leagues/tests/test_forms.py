from __future__ import annotations

import datetime as dt

import pytest

from leagues import services
from leagues.forms import (
    CompetitionBasicsForm,
    DatesGamesForm,
    PairPlayersForm,
    RegistrationForm,
    SessionFormSet,
)
from leagues.models import Competition, Division, EventType

pytestmark = pytest.mark.django_db


def dates_data(**overrides):  # type: ignore[no-untyped-def]
    data = {
        "timeframe": "WEEKLY",
        "start_date": "2027-01-06",
        "end_date": "",
        "num_weeks": "4",
        "custom_dates": "",
        "sessions_per_day": "1",
        "session_start_time": "18:00",
        "session_end_time": "",
        "registration_opens": "2026-12-01",
        "registration_closes": "2027-01-01",
        "rr_mode": "CUSTOM",
        "custom_total_games": "16",
        "game_length_minutes": "20",
    }
    data.update(overrides)
    return data


def test_end_date_must_be_after_start(make_competition) -> None:  # type: ignore[no-untyped-def]
    comp = make_competition(status=Competition.Status.DRAFT)
    form = DatesGamesForm(dates_data(end_date="2027-01-01"), instance=comp)
    assert not form.is_valid()
    assert "end_date" in form.errors


def test_weekly_num_weeks_computes_end_date(make_competition) -> None:  # type: ignore[no-untyped-def]
    comp = make_competition(status=Competition.Status.DRAFT)
    form = DatesGamesForm(dates_data(), instance=comp)
    assert form.is_valid(), form.errors
    assert form.cleaned_data["end_date"] == dt.date(2027, 1, 27)
    assert len(form.session_specs()) == 4


def test_custom_mode_requires_total(make_competition) -> None:  # type: ignore[no-untyped-def]
    comp = make_competition(status=Competition.Status.DRAFT)
    form = DatesGamesForm(dates_data(custom_total_games=""), instance=comp)
    assert not form.is_valid() and "custom_total_games" in form.errors


def test_registration_must_close_by_start(make_competition) -> None:  # type: ignore[no-untyped-def]
    comp = make_competition(status=Competition.Status.DRAFT)
    form = DatesGamesForm(dates_data(registration_closes="2027-02-01"), instance=comp)
    assert not form.is_valid() and "registration_closes" in form.errors


def test_tournament_requires_time_window(make_competition) -> None:  # type: ignore[no-untyped-def]
    comp = make_competition(status=Competition.Status.DRAFT, format="TOURNAMENT")
    form = DatesGamesForm(
        dates_data(timeframe="ONE_DAY", end_date="2027-01-06", session_end_time=""), instance=comp
    )
    assert not form.is_valid() and "session_end_time" in form.errors


def test_basics_capacity_minimum() -> None:
    form = CompetitionBasicsForm(
        {
            "name": "Tiny League",
            "format": "LEAGUE",
            "division": Division.objects.get(slug="beginner").pk,
            "event_type": EventType.objects.get(slug="mixed-doubles").pk,
            "venue_name": "Rec Center",
            "capacity": "1",
            "standings_method": "WIN_LOSS",
            "points_to_win": "11",
            "win_by_two": "on",
        }
    )
    assert not form.is_valid() and "capacity" in form.errors


def _session_formset_data(comp, games):  # type: ignore[no-untyped-def]
    sessions = list(comp.sessions.all())
    courts = list(comp.courts.values_list("pk", flat=True))
    data = {
        "form-TOTAL_FORMS": str(len(sessions)),
        "form-INITIAL_FORMS": str(len(sessions)),
        "form-MIN_NUM_FORMS": "0",
        "form-MAX_NUM_FORMS": "1000",
    }
    for i, (s, g) in enumerate(zip(sessions, games)):
        data.update(
            {
                f"form-{i}-id": str(s.pk),
                f"form-{i}-name": s.name,
                f"form-{i}-date": s.date.isoformat(),
                f"form-{i}-start_time": "18:00",
                f"form-{i}-end_time": "",
                f"form-{i}-planned_games": str(g),
                f"form-{i}-courts": [str(c) for c in courts],
            }
        )
    return data


@pytest.fixture
def league_16(make_competition):  # type: ignore[no-untyped-def]
    start = dt.date(2027, 1, 6)
    comp = make_competition(
        status=Competition.Status.DRAFT,
        rr_mode="CUSTOM",
        custom_total_games=16,
        start_date=start,
        end_date=start + dt.timedelta(weeks=3),
    )
    services.sync_courts(comp, ["Court 1", "Court 2"])
    services.sync_sessions(
        comp, services.plan_session_dates("WEEKLY", start, comp.end_date), dt.time(18), None
    )
    return comp


def test_session_games_must_add_up(league_16) -> None:  # type: ignore[no-untyped-def]
    from django.http import QueryDict

    def bound(games):  # type: ignore[no-untyped-def]
        qd = QueryDict(mutable=True)
        for k, v in _session_formset_data(league_16, games).items():
            qd.setlist(k, v) if isinstance(v, list) else qd.__setitem__(k, v)
        return SessionFormSet(qd, competition=league_16)

    bad = bound([5, 4, 4, 4])
    assert not bad.is_valid()
    assert "add up to 17" in str(bad.non_form_errors())
    good = bound([5, 4, 4, 3])
    assert good.is_valid(), (good.errors, good.non_form_errors())


def test_session_date_must_be_in_range(league_16) -> None:  # type: ignore[no-untyped-def]
    from django.http import QueryDict

    data = _session_formset_data(league_16, [4, 4, 4, 4])
    data["form-0-date"] = "2026-12-01"
    qd = QueryDict(mutable=True)
    for k, v in data.items():
        qd.setlist(k, v) if isinstance(v, list) else qd.__setitem__(k, v)
    fs = SessionFormSet(qd, competition=league_16)
    assert not fs.is_valid()
    assert "date" in fs.forms[0].errors


def test_registration_form_validates_partner(make_competition, make_user) -> None:  # type: ignore[no-untyped-def]
    comp = make_competition()
    me = make_user(gender="M")
    form = RegistrationForm({"mode": "PARTNER", "partner_email": "nobody@example.com"}, competition=comp, player=me)
    assert not form.is_valid() and "partner_email" in form.errors

    same_gender = make_user(gender="M", email="buddy@example.com")
    form = RegistrationForm({"mode": "PARTNER", "partner_email": same_gender.email}, competition=comp, player=me)
    assert not form.is_valid()

    f = make_user(gender="F", email="Partner@Example.com")
    form = RegistrationForm({"mode": "PARTNER", "partner_email": "partner@example.com"}, competition=comp, player=me)
    assert form.is_valid(), form.errors
    assert form.cleaned_data["partner"] == f


def test_pair_form_rejects_same_player_twice(make_competition, make_user) -> None:  # type: ignore[no-untyped-def]
    comp = make_competition()
    r1 = services.register(comp, make_user(gender="M"), needs_partner=True)
    form = PairPlayersForm({"player_a": r1.pk, "player_b": r1.pk}, competition=comp)
    assert not form.is_valid()
    assert "two different players" in str(form.errors)
