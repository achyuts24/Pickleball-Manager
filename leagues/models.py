from __future__ import annotations

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models
from django.urls import reverse
from django.utils.text import slugify

from accounts.models import User


class Division(models.Model):
    """Skill division (seeded: Beginner, Intermediate, Advanced)."""

    name = models.CharField(max_length=50, unique=True)
    slug = models.SlugField(unique=True)
    skill_level = models.CharField(max_length=12, choices=User.SkillLevel.choices, unique=True)
    order = models.PositiveSmallIntegerField(default=0)

    class Meta:
        ordering = ["order"]

    def __str__(self) -> str:
        return self.name


class EventType(models.Model):
    """Seeded: Mixed Doubles, Men's Doubles, Women's Doubles. Every event is doubles (2 players per team)."""

    class GenderRule(models.TextChoices):
        MIXED = "MIXED", "One man + one woman"
        MEN = "MEN", "Men only"
        WOMEN = "WOMEN", "Women only"

    name = models.CharField(max_length=50, unique=True)
    slug = models.SlugField(unique=True)
    team_size = models.PositiveSmallIntegerField(default=2, help_text="Players per team.")
    gender_rule = models.CharField(max_length=5, choices=GenderRule.choices, default=GenderRule.MIXED)
    order = models.PositiveSmallIntegerField(default=0)

    class Meta:
        ordering = ["order"]

    def __str__(self) -> str:
        return self.name


class Competition(models.Model):
    class Format(models.TextChoices):
        LEAGUE = "LEAGUE", "League"
        TOURNAMENT = "TOURNAMENT", "Tournament"

    class RoundRobinMode(models.TextChoices):
        SINGLE = "SINGLE", "Play each other once"
        DOUBLE = "DOUBLE", "Play each other twice"
        CUSTOM = "CUSTOM", "Custom total games"

    class StandingsMethod(models.TextChoices):
        WIN_LOSS = "WIN_LOSS", "Win/loss record"
        POINTS = "POINTS", "Total points scored"

    class Status(models.TextChoices):
        DRAFT = "DRAFT", "Draft"
        REGISTRATION_OPEN = "REG_OPEN", "Registration open"
        SCHEDULED = "SCHEDULED", "Scheduled"
        IN_PROGRESS = "IN_PROGRESS", "In progress"
        COMPLETED = "COMPLETED", "Completed"

    POINTS_CHOICES = [(11, "11"), (15, "15"), (21, "21")]

    name = models.CharField(max_length=120)
    slug = models.SlugField(max_length=140, unique=True, blank=True)
    format = models.CharField(max_length=10, choices=Format.choices, default=Format.LEAGUE)
    division = models.ForeignKey(Division, on_delete=models.PROTECT, related_name="competitions")
    event_type = models.ForeignKey(EventType, on_delete=models.PROTECT, related_name="competitions")
    admins = models.ManyToManyField(
        settings.AUTH_USER_MODEL, related_name="administered_competitions", blank=True
    )
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, related_name="+"
    )

    venue_name = models.CharField(max_length=120)
    venue_address = models.CharField(max_length=255, blank=True)

    start_date = models.DateField(null=True, blank=True)
    end_date = models.DateField(null=True, blank=True)
    registration_opens = models.DateField(null=True, blank=True)
    registration_closes = models.DateField(null=True, blank=True)

    capacity = models.PositiveSmallIntegerField(help_text="Maximum number of teams.")
    rr_mode = models.CharField(
        "round-robin mode", max_length=6, choices=RoundRobinMode.choices, default=RoundRobinMode.SINGLE
    )
    custom_total_games = models.PositiveSmallIntegerField(null=True, blank=True)
    game_length_minutes = models.PositiveSmallIntegerField(default=20)

    standings_method = models.CharField(
        max_length=8, choices=StandingsMethod.choices, default=StandingsMethod.WIN_LOSS
    )
    points_to_win = models.PositiveSmallIntegerField(choices=POINTS_CHOICES, default=11)
    win_by_two = models.BooleanField(default=True)

    status = models.CharField(max_length=11, choices=Status.choices, default=Status.DRAFT)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-start_date", "name"]

    def __str__(self) -> str:
        return self.name

    def save(self, *args, **kwargs) -> None:  # type: ignore[no-untyped-def]
        if not self.slug:
            self.slug = self._unique_slug()
        super().save(*args, **kwargs)

    def _unique_slug(self) -> str:
        base = slugify(self.name)[:120] or "competition"
        slug, n = base, 2
        while Competition.objects.filter(slug=slug).exclude(pk=self.pk).exists():
            slug = f"{base}-{n}"
            n += 1
        return slug

    def clean(self) -> None:
        errors: dict[str, str] = {}
        if self.start_date and self.end_date and self.end_date < self.start_date:
            errors["end_date"] = "End date can't be before the start date."
        if (
            self.registration_opens
            and self.registration_closes
            and self.registration_closes < self.registration_opens
        ):
            errors["registration_closes"] = "Registration can't close before it opens."
        if self.rr_mode == self.RoundRobinMode.CUSTOM and not self.custom_total_games:
            errors["custom_total_games"] = "Enter the total number of games."
        if errors:
            raise ValidationError(errors)

    def get_absolute_url(self) -> str:
        return reverse("leagues:detail", kwargs={"slug": self.slug})

    def is_admin(self, user: User) -> bool:
        if not getattr(user, "is_authenticated", False):
            return False
        if user.is_superuser:
            return True
        return self.admins.filter(pk=user.pk).exists()

    @property
    def is_editable_setup(self) -> bool:
        """Dates/sessions/courts can be restructured only before scheduling."""
        return self.status in (self.Status.DRAFT, self.Status.REGISTRATION_OPEN)


class Court(models.Model):
    competition = models.ForeignKey(Competition, on_delete=models.CASCADE, related_name="courts")
    name = models.CharField(max_length=40)
    order = models.PositiveSmallIntegerField(default=0)

    class Meta:
        ordering = ["order", "name"]
        constraints = [
            models.UniqueConstraint(fields=["competition", "name"], name="unique_court_name_per_competition")
        ]

    def __str__(self) -> str:
        return self.name


class Session(models.Model):
    """A league week/date, or a tournament section with a time window."""

    competition = models.ForeignKey(Competition, on_delete=models.CASCADE, related_name="sessions")
    number = models.PositiveSmallIntegerField()
    name = models.CharField(max_length=60)
    date = models.DateField()
    start_time = models.TimeField()
    end_time = models.TimeField(null=True, blank=True, help_text="Time window end (required for tournaments).")
    planned_games = models.PositiveSmallIntegerField(default=0)
    courts = models.ManyToManyField(Court, related_name="sessions", blank=True)

    class Meta:
        ordering = ["number"]
        constraints = [
            models.UniqueConstraint(fields=["competition", "number"], name="unique_session_number")
        ]

    def __str__(self) -> str:
        return f"{self.name} ({self.date:%b} {self.date.day})"


class Team(models.Model):
    competition = models.ForeignKey(Competition, on_delete=models.CASCADE, related_name="teams")
    name = models.CharField(max_length=80)
    seed = models.PositiveSmallIntegerField(null=True, blank=True)
    members = models.ManyToManyField(
        settings.AUTH_USER_MODEL, through="TeamMembership", related_name="teams"
    )

    class Meta:
        ordering = ["seed", "name"]
        constraints = [
            models.UniqueConstraint(fields=["competition", "name"], name="unique_team_name_per_competition")
        ]

    def __str__(self) -> str:
        return self.name


class TeamMembership(models.Model):
    team = models.ForeignKey(Team, on_delete=models.CASCADE, related_name="memberships")
    player = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="team_memberships")

    class Meta:
        constraints = [models.UniqueConstraint(fields=["team", "player"], name="unique_team_member")]

    def __str__(self) -> str:
        return f"{self.player} in {self.team}"


class Registration(models.Model):
    class Status(models.TextChoices):
        PENDING = "PENDING", "Pending approval"
        APPROVED = "APPROVED", "Approved"
        WAITLIST = "WAITLIST", "Waitlisted"
        WITHDRAWN = "WITHDRAWN", "Withdrawn"

    competition = models.ForeignKey(Competition, on_delete=models.CASCADE, related_name="registrations")
    player = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="registrations")
    partner = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    partner_confirmed = models.BooleanField(default=False)
    invited_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
        help_text="Set when this registration was created by a partner's invitation.",
    )
    needs_partner = models.BooleanField(default=False)
    desired_games = models.PositiveSmallIntegerField(null=True, blank=True)
    status = models.CharField(max_length=9, choices=Status.choices, default=Status.PENDING)
    team = models.ForeignKey(Team, on_delete=models.SET_NULL, null=True, blank=True, related_name="registrations")
    eligibility_override = models.BooleanField(default=False)
    override_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["created_at"]
        constraints = [
            models.UniqueConstraint(fields=["competition", "player"], name="unique_registration_per_player")
        ]

    def __str__(self) -> str:
        return f"{self.player} → {self.competition}"

    @property
    def is_pending_invitation(self) -> bool:
        return self.invited_by_id is not None and not self.partner_confirmed and self.partner_id is not None
