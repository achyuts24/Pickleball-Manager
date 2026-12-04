"""Shared pytest fixtures."""

from __future__ import annotations

import datetime as dt
from typing import Callable

import pytest
from django.contrib.auth.models import Group

from accounts.models import User
from leagues import services as league_services
from leagues.models import Competition, Division, EventType, Registration, Team, TeamMembership

PASSWORD = "Courtside!2026"


@pytest.fixture(autouse=True)
def _fast_password_hashing(settings) -> None:  # type: ignore[no-untyped-def]
    """Tests create many users; PBKDF2 is deliberately slow, so use a fast hasher in tests only."""
    settings.PASSWORD_HASHERS = ["django.contrib.auth.hashers.MD5PasswordHasher"]


@pytest.fixture
def make_user(db) -> Callable[..., User]:  # type: ignore[no-untyped-def]
    counter = {"n": 0}

    def _make(email: str | None = None, **extra) -> User:  # type: ignore[no-untyped-def]
        counter["n"] += 1
        extra.setdefault("first_name", f"Player{counter['n']}")
        extra.setdefault("last_name", f"Last{counter['n']}")
        extra.setdefault("gender", User.Gender.MALE)
        extra.setdefault("skill_level", User.SkillLevel.INTERMEDIATE)
        return User.objects.create_user(email=email or f"p{counter['n']}@example.com", password=PASSWORD, **extra)

    return _make


@pytest.fixture
def organizer(make_user) -> User:  # type: ignore[no-untyped-def]
    user = make_user("org@example.com", first_name="Olive", last_name="Organizer", gender="F")
    user.groups.add(Group.objects.get(name="Organizer"))
    return user


@pytest.fixture
def make_competition(db, organizer) -> Callable[..., Competition]:  # type: ignore[no-untyped-def]
    def _make(event: str = "mixed-doubles", division: str = "intermediate", **extra) -> Competition:  # type: ignore[no-untyped-def]
        today = dt.date.today()
        defaults = dict(
            name="Winter League",
            division=Division.objects.get(slug=division),
            event_type=EventType.objects.get(slug=event),
            venue_name="Community Courts",
            capacity=4,
            start_date=today + dt.timedelta(days=14),
            end_date=today + dt.timedelta(days=35),
            registration_opens=today - dt.timedelta(days=1),
            registration_closes=today + dt.timedelta(days=10),
            status=Competition.Status.REGISTRATION_OPEN,
            created_by=organizer,
        )
        defaults.update(extra)
        comp = Competition.objects.create(**defaults)
        comp.admins.add(organizer)
        return comp

    return _make


@pytest.fixture
def league(make_competition, make_user) -> Callable[..., Competition]:  # type: ignore[no-untyped-def]
    """Build a competition with N formed teams, weekly sessions with given game counts, and courts."""

    def _build(
        n_teams: int = 4,
        counts: tuple[int, ...] = (5, 4, 4, 3),
        courts: int = 2,
        rr_mode: str = "CUSTOM",
        total: int | None = 16,
        fmt: str = "LEAGUE",
        end_time: dt.time | None = None,
        start: dt.date | None = None,
    ) -> Competition:
        start = start or dt.date.today() + dt.timedelta(days=7)
        comp = make_competition(
            name=f"League {n_teams}",
            capacity=n_teams,
            rr_mode=rr_mode,
            custom_total_games=total,
            format=fmt,
            start_date=start,
            end_date=start + dt.timedelta(weeks=len(counts) - 1),
        )
        league_services.sync_courts(comp, [f"Court {i}" for i in range(1, courts + 1)])
        specs = league_services.plan_session_dates("WEEKLY", start, comp.end_date)
        for s, n in zip(league_services.sync_sessions(comp, specs, dt.time(18), end_time), counts):
            s.planned_games = n
            s.save()
        for i in range(n_teams):
            m, f = make_user(gender="M"), make_user(gender="F")
            team = Team.objects.create(competition=comp, name=f"Team {chr(65 + i)}")
            TeamMembership.objects.create(team=team, player=m)
            TeamMembership.objects.create(team=team, player=f)
            for p in (m, f):
                Registration.objects.create(
                    competition=comp, player=p, team=team, status=Registration.Status.APPROVED,
                    partner=f if p == m else m, partner_confirmed=True,
                )
        return comp

    return _build
