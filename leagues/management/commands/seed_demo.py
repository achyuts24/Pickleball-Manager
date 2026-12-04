"""Create a demo league: 4 teams, 4 weeks, 16 games (5/4/4/3), with fake players and some scores.

    python manage.py seed_demo            # create (or refresh) the demo
    python manage.py seed_demo --reset    # delete the demo league first, then recreate it

Everyone's password is "pickleball123", or the DEMO_PASSWORD environment variable if it's set
(use that on a public website, since this default is published in the README). Week 1 is two weeks ago (all scores confirmed),
week 2 last week (a mix of confirmed, awaiting-confirmation and disputed), weeks 3–4 upcoming.
"""

from __future__ import annotations

import datetime as dt
import os
import random
from typing import Any

from django.contrib.auth.models import Group
from django.core.management.base import BaseCommand
from django.db import transaction
from django.utils import timezone

from accounts.models import User
from leagues import services as league_services
from leagues.models import Competition, Division, EventType
from scheduling import services as sched
from scheduling.models import Match
from scoring import services as scoring

DEMO_NAME = "Demo Winter Mixed League"
DEMO_SLUG = "demo-winter-mixed-league"
DEFAULT_PASSWORD = "pickleball123"


def demo_password() -> str:
    return os.environ.get("DEMO_PASSWORD") or DEFAULT_PASSWORD
PLAYERS = [
    # (first, last, gender) — men and women alternate so pairs are mixed
    ("Alex", "Adams", "M"), ("Bea", "Brooks", "F"),
    ("Carl", "Cruz", "M"), ("Dana", "Diaz", "F"),
    ("Eli", "Evans", "M"), ("Fay", "Fox", "F"),
    ("Gus", "Grant", "M"), ("Hana", "Hill", "F"),
]
TEAM_NAMES = ["Kitchen Kings", "Dink Dynasty", "Lob Stars", "Third-Shot Drop"]


def _random_score(rng: random.Random) -> tuple[int, int]:
    """A valid game-to-11, win-by-2 score with a random winner."""
    if rng.random() < 0.15:
        hi = rng.choice([12, 13])
        lo = hi - 2
    else:
        hi, lo = 11, rng.randint(2, 9)
    return (hi, lo) if rng.random() < 0.5 else (lo, hi)


class Command(BaseCommand):
    help = "Create a sample league (4 teams, 4 weeks, 16 games) with fake players and some scores."

    def add_arguments(self, parser) -> None:  # type: ignore[no-untyped-def]
        parser.add_argument("--reset", action="store_true", help="Delete the existing demo league first.")

    @transaction.atomic
    def handle(self, *args: Any, **options: Any) -> None:
        existing = Competition.objects.filter(slug=DEMO_SLUG).first()
        if existing and not options["reset"]:
            self.stdout.write(self.style.WARNING(
                f"“{DEMO_NAME}” already exists. Use --reset to recreate it."))
            self._print_logins(existing)
            return
        if existing:
            existing.delete()
            self.stdout.write("Deleted the previous demo league.")

        organizer = self._user("organizer@demo.test", "Olivia", "Organizer", "F")
        organizer.groups.add(Group.objects.get(name="Organizer"))
        co_admin = self._user("coadmin@demo.test", "Cole", "Coadmin", "M")
        co_admin.groups.add(Group.objects.get(name="Organizer"))
        players = [self._user(f"{f.lower()}@demo.test", f, l, g) for f, l, g in PLAYERS]
        self._user("newbie@demo.test", "Nina", "Newbie", "F", skill="BEGINNER")  # shows the eligibility check

        today = timezone.localdate()
        start = today - dt.timedelta(days=14)
        comp = Competition.objects.create(
            name=DEMO_NAME,
            slug=DEMO_SLUG,
            format=Competition.Format.LEAGUE,
            division=Division.objects.get(slug="intermediate"),
            event_type=EventType.objects.get(slug="mixed-doubles"),
            venue_name="Riverside Park Courts",
            venue_address="100 River Rd",
            start_date=start,
            end_date=start + dt.timedelta(weeks=3),
            registration_opens=start - dt.timedelta(days=30),
            registration_closes=start - dt.timedelta(days=1),
            capacity=4,
            rr_mode=Competition.RoundRobinMode.CUSTOM,
            custom_total_games=16,
            game_length_minutes=20,
            standings_method=Competition.StandingsMethod.WIN_LOSS,
            points_to_win=11,
            win_by_two=True,
            status=Competition.Status.REGISTRATION_OPEN,
            created_by=organizer,
        )
        comp.admins.add(organizer, co_admin)
        league_services.sync_courts(comp, ["Court 1", "Court 2"])
        specs = league_services.plan_session_dates("WEEKLY", start, comp.end_date)
        for session, games in zip(league_services.sync_sessions(comp, specs, dt.time(18, 0), None), [5, 4, 4, 3]):
            session.planned_games = games
            session.save(update_fields=["planned_games"])

        # Four confirmed mixed pairs, renamed to friendly team names.
        for (m, f), name in zip(zip(players[::2], players[1::2]), TEAM_NAMES):
            reg = league_services.register(comp, m, partner=f, desired_games=8, override_by=organizer)
            team = league_services.approve_registration(reg)
            team.name = name  # type: ignore[union-attr]
            team.save(update_fields=["name"])  # type: ignore[union-attr]

        plan = sched.build_plan(comp)
        sched.confirm_plan(comp, plan)

        # Scores: week 1 all confirmed; week 2 mixed; weeks 3-4 upcoming.
        rng = random.Random(42)
        matches = Match.objects.filter(round__session__competition=comp).prefetch_related("players")
        for m in matches.filter(round__session__number=1):
            self._play(m, rng, confirm=True)
        week2 = list(matches.filter(round__session__number=2))
        for i, m in enumerate(week2):
            if i < 2:
                self._play(m, rng, confirm=True)
            elif i == 2:
                self._play(m, rng, confirm=False)  # awaiting the other team's confirmation
            else:
                self._play(m, rng, confirm=False)
                b_player = next(mp.player for mp in m.players.select_related("player") if mp.side == "B")
                scoring.dispute_score(m, b_player, "We think it was closer than that")

        comp.refresh_from_db()
        counted = Match.objects.filter(round__session__competition=comp, status__in=scoring.COUNTED).count()
        self.stdout.write(self.style.SUCCESS(
            f"Created “{comp.name}”: 4 teams, {matches.count()} matches (5/4/4/3), "
            f"{counted} confirmed, status {comp.get_status_display()}."))
        self._print_logins(comp)

    def _user(self, email: str, first: str, last: str, gender: str, skill: str = "INTERMEDIATE") -> User:
        user, _ = User.objects.update_or_create(
            email=email, defaults={"first_name": first, "last_name": last, "gender": gender, "skill_level": skill}
        )
        user.set_password(demo_password())
        user.save()
        return user

    def _play(self, m: Match, rng: random.Random, *, confirm: bool) -> None:
        a = next(mp.player for mp in m.players.select_related("player") if mp.side == "A")
        b = next(mp.player for mp in m.players.select_related("player") if mp.side == "B")
        score_a, score_b = _random_score(rng)
        scoring.submit_score(m, a, score_a, score_b)
        if confirm:
            scoring.confirm_score(m, b)

    def _print_logins(self, comp: Competition) -> None:
        self.stdout.write(
            f"\nDemo logins (password: {'set by DEMO_PASSWORD' if os.environ.get('DEMO_PASSWORD') else DEFAULT_PASSWORD})\n"
            "  organizer@demo.test   organizer (admin of the demo league)\n"
            "  coadmin@demo.test     co-admin organizer\n"
            "  alex@demo.test … hana@demo.test   players (Alex & Bea = Kitchen Kings, ...)\n"
            "  newbie@demo.test      beginner player (can't register for Intermediate)\n"
            f"\nPublic page:  /c/{comp.slug}/   ·   Standings: /c/{comp.slug}/standings/\n"
        )
