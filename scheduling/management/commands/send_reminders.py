"""Email each player their matches for a given day (default: tomorrow).

Uses Django's email backend (console backend in dev, so emails print to the terminal).
Run daily from cron, e.g.:

    0 18 * * *  cd /path/to/app && .venv/bin/python manage.py send_reminders
"""

from __future__ import annotations

import datetime as dt
from collections import defaultdict
from typing import Any

from django.conf import settings
from django.core.mail import send_mass_mail
from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from accounts.models import User
from leagues.models import Competition
from scheduling.models import Match, MatchPlayer


class Command(BaseCommand):
    help = "Send match reminder emails for a day (default: tomorrow)."

    def add_arguments(self, parser) -> None:  # type: ignore[no-untyped-def]
        parser.add_argument("--date", help="Day to remind about (YYYY-MM-DD). Default: tomorrow.")
        parser.add_argument("--dry-run", action="store_true", help="Show who would be emailed without sending.")

    def handle(self, *args: Any, **options: Any) -> None:
        if options["date"]:
            try:
                day = dt.date.fromisoformat(options["date"])
            except ValueError as exc:
                raise CommandError("--date must be YYYY-MM-DD") from exc
        else:
            day = timezone.localdate() + dt.timedelta(days=1)

        slots = (
            MatchPlayer.objects.filter(
                match__round__session__date=day,
                match__status=Match.Status.SCHEDULED,
                match__round__session__competition__status__in=[
                    Competition.Status.SCHEDULED,
                    Competition.Status.IN_PROGRESS,
                ],
            )
            .select_related("player", "match__round__session__competition", "match__court", "match__team_a", "match__team_b")
            .prefetch_related("match__players__player")
            .order_by("match__round__start_time")
        )
        by_player: dict[User, list[MatchPlayer]] = defaultdict(list)
        for mp in slots:
            by_player[mp.player].append(mp)

        messages = []
        for player, items in by_player.items():
            lines = [f"Hi {player.first_name},", "", f"Your pickleball games on {day:%A, %B} {day.day}:", ""]
            for mp in items:
                m = mp.match
                comp = m.round.session.competition
                partners = [str(p.player) for p in m.players.all() if p.side == mp.side and p.player_id != player.pk]
                opponents = m.label_b if mp.side == "A" else m.label_a
                with_txt = f" with {', '.join(partners)}" if partners else ""
                lines.append(
                    f"• {m.round.start_time:%I:%M %p} · {m.court.name} · {comp.name} ({comp.venue_name}){with_txt} vs {opponents}"
                )
            lines += ["", "See you on the courts!"]
            messages.append(
                (f"Reminder: your games on {day:%a %b} {day.day}", "\n".join(lines), settings.DEFAULT_FROM_EMAIL, [player.email])
            )

        if options["dry_run"]:
            for subject, _, _, to in messages:
                self.stdout.write(f"Would email {to[0]}: {subject}")
        else:
            send_mass_mail(messages, fail_silently=False)
        self.stdout.write(self.style.SUCCESS(f"{len(messages)} reminder(s) {'prepared' if options['dry_run'] else 'sent'} for {day}."))
