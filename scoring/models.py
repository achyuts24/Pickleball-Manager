from __future__ import annotations

from django.conf import settings
from django.db import models

from scheduling.models import Match


class ScoreAuditLog(models.Model):
    """Every score/status change on a match: who, when, old -> new."""

    class Action(models.TextChoices):
        SUBMIT = "SUBMIT", "Score submitted"
        CONFIRM = "CONFIRM", "Score confirmed"
        DISPUTE = "DISPUTE", "Score disputed"
        OVERRIDE = "OVERRIDE", "Organizer entered/overrode score"
        RESOLVE = "RESOLVE", "Organizer resolved dispute"
        FORFEIT = "FORFEIT", "Forfeit recorded"
        REOPEN = "REOPEN", "Score cleared / reopened"

    match = models.ForeignKey(Match, on_delete=models.CASCADE, related_name="audit_logs")
    changed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
        help_text="Empty for automatic changes.",
    )
    changed_at = models.DateTimeField(auto_now_add=True)
    action = models.CharField(max_length=12, choices=Action.choices)
    old_score_a = models.PositiveSmallIntegerField(null=True, blank=True)
    old_score_b = models.PositiveSmallIntegerField(null=True, blank=True)
    new_score_a = models.PositiveSmallIntegerField(null=True, blank=True)
    new_score_b = models.PositiveSmallIntegerField(null=True, blank=True)
    old_status = models.CharField(max_length=9, choices=Match.Status.choices)
    new_status = models.CharField(max_length=9, choices=Match.Status.choices)
    note = models.CharField(max_length=255, blank=True)

    class Meta:
        ordering = ["-changed_at", "-pk"]

    def __str__(self) -> str:
        return f"{self.get_action_display()} on match {self.match_id}"

    @staticmethod
    def _fmt(a: int | None, b: int | None) -> str:
        return "—" if a is None or b is None else f"{a}–{b}"

    @property
    def old_display(self) -> str:
        return self._fmt(self.old_score_a, self.old_score_b)

    @property
    def new_display(self) -> str:
        return self._fmt(self.new_score_a, self.new_score_b)
