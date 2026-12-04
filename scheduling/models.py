from __future__ import annotations

import datetime as dt

from django.conf import settings
from django.db import models
from django.db.models import F, Q
from django.utils import timezone

from leagues.models import Court, Session, Team


class Round(models.Model):
    """One time slot inside a session. Matches in the same round start together."""

    session = models.ForeignKey(Session, on_delete=models.CASCADE, related_name="rounds")
    number = models.PositiveSmallIntegerField(default=1)
    start_time = models.TimeField()

    class Meta:
        ordering = ["session__number", "start_time"]
        constraints = [
            models.UniqueConstraint(fields=["session", "start_time"], name="unique_round_start_per_session")
        ]

    def __str__(self) -> str:
        return f"{self.session.name} · Round {self.number} ({self.start_time:%H:%M})"

    @property
    def starts_at(self) -> dt.datetime:
        return timezone.make_aware(dt.datetime.combine(self.session.date, self.start_time))


class Match(models.Model):
    class Status(models.TextChoices):
        SCHEDULED = "SCHEDULED", "Scheduled"
        SUBMITTED = "SUBMITTED", "Score submitted"
        CONFIRMED = "CONFIRMED", "Confirmed"
        DISPUTED = "DISPUTED", "Disputed"
        FORFEIT = "FORFEIT", "Forfeit"

    class Side(models.TextChoices):
        A = "A", "Side A"
        B = "B", "Side B"

    round = models.ForeignKey(Round, on_delete=models.CASCADE, related_name="matches")
    court = models.ForeignKey(Court, on_delete=models.RESTRICT, related_name="matches")
    # MatchPlayer rows (below) list the individual players, used for "is this my match?" checks.
    team_a = models.ForeignKey(Team, on_delete=models.RESTRICT, null=True, blank=True, related_name="+")
    team_b = models.ForeignKey(Team, on_delete=models.RESTRICT, null=True, blank=True, related_name="+")
    status = models.CharField(max_length=9, choices=Status.choices, default=Status.SCHEDULED)
    score_a = models.PositiveSmallIntegerField(null=True, blank=True)
    score_b = models.PositiveSmallIntegerField(null=True, blank=True)
    forfeit_winner = models.CharField(max_length=1, choices=Side.choices, blank=True)
    submitted_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    submitted_at = models.DateTimeField(null=True, blank=True)
    confirmed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    confirmed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["round__session__number", "round__start_time", "court__order"]
        verbose_name_plural = "matches"
        constraints = [
            models.UniqueConstraint(fields=["round", "court"], name="one_match_per_court_per_round"),
            models.CheckConstraint(
                condition=Q(team_a__isnull=True) | Q(team_b__isnull=True) | ~Q(team_a=F("team_b")),
                name="match_teams_differ",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.side_label('A')} vs {self.side_label('B')}"

    def side_label(self, side: str) -> str:
        team = self.team_a if side == "A" else self.team_b
        if team is not None:
            return team.name
        names = [str(mp.player) for mp in self.players.all() if mp.side == side]
        return " & ".join(names) or "TBD"

    @property
    def label_a(self) -> str:
        return self.side_label("A")

    @property
    def label_b(self) -> str:
        return self.side_label("B")

    @property
    def winner_side(self) -> str:
        if self.status == self.Status.FORFEIT:
            return self.forfeit_winner
        if self.score_a is None or self.score_b is None:
            return ""
        return "A" if self.score_a > self.score_b else "B"

    @property
    def is_played(self) -> bool:
        """Anything beyond a plain scheduled match counts as played (kept on regenerate)."""
        return self.status != self.Status.SCHEDULED or self.score_a is not None or self.score_b is not None


class MatchPlayer(models.Model):
    """Who plays in a match, on which side. Filled for every format."""

    match = models.ForeignKey(Match, on_delete=models.CASCADE, related_name="players")
    player = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="match_slots")
    side = models.CharField(max_length=1, choices=Match.Side.choices)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["match", "player"], name="unique_player_per_match")]

    def __str__(self) -> str:
        return f"{self.player} ({self.side})"
