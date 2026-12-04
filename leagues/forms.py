from __future__ import annotations

import datetime as dt
from typing import Any

from django import forms
from django.forms import BaseModelFormSet, modelformset_factory

from accounts.models import User

from . import services
from .models import Competition, Court, Registration, Session

DATE = forms.DateInput(format="%Y-%m-%d", attrs={"type": "date"})
TIME = forms.TimeInput(format="%H:%M", attrs={"type": "time"})


# --- Wizard step 1: basics -------------------------------------------------------------


class CompetitionBasicsForm(forms.ModelForm):
    class Meta:
        model = Competition
        fields = [
            "name",
            "format",
            "division",
            "event_type",
            "venue_name",
            "venue_address",
            "capacity",
            "standings_method",
            "points_to_win",
            "win_by_two",
        ]
        labels = {"capacity": "Number of teams (max capacity)"}

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        # Event type changes would invalidate teams; lock it once anyone has registered.
        if self.instance.pk and self.instance.registrations.exists():
            self.fields["event_type"].disabled = True
            self.fields["event_type"].help_text = "Locked because players have registered."

    def clean(self) -> dict[str, Any]:
        data = super().clean()
        capacity = data.get("capacity")
        event_type = data.get("event_type")
        if capacity is not None and event_type is not None:
            if capacity < 2:
                self.add_error("capacity", "A competition needs at least 2 teams.")
            teams_formed = self.instance.teams.count() if self.instance.pk else 0
            if capacity < teams_formed:
                self.add_error("capacity", f"{teams_formed} teams are already formed; capacity can't be lower.")
        return data


# --- Wizard step 2: dates & games ----------------------------------------------------------


class DatesGamesForm(forms.ModelForm):
    TIMEFRAME_CHOICES = [
        ("ONE_DAY", "One day"),
        ("WEEKLY", "Weekly (same day each week)"),
        ("CUSTOM", "Custom dates"),
    ]

    timeframe = forms.ChoiceField(choices=TIMEFRAME_CHOICES, initial="WEEKLY")
    num_weeks = forms.IntegerField(
        required=False, min_value=1, max_value=52, help_text="Weekly only. Leave the end date blank to use this."
    )
    custom_dates = forms.CharField(
        required=False,
        widget=forms.Textarea(attrs={"rows": 3, "placeholder": "2027-01-06\n2027-01-13"}),
        help_text="Custom only. One date per line (YYYY-MM-DD).",
    )
    sessions_per_day = forms.IntegerField(
        required=False,
        min_value=1,
        max_value=10,
        initial=1,
        help_text="One day only. E.g. 2 for Pool Play + Afternoon.",
    )
    session_start_time = forms.TimeField(widget=TIME, initial=dt.time(18, 0))
    session_end_time = forms.TimeField(
        widget=TIME, required=False, help_text="Required for tournaments (the time window)."
    )

    class Meta:
        model = Competition
        fields = [
            "start_date",
            "end_date",
            "registration_opens",
            "registration_closes",
            "rr_mode",
            "custom_total_games",
            "game_length_minutes",
        ]
        widgets = {
            "start_date": DATE,
            "end_date": DATE,
            "registration_opens": DATE,
            "registration_closes": DATE,
        }
        help_texts = {"end_date": "For weekly leagues you can leave this blank and give the number of weeks."}

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.fields["start_date"].required = True
        self.fields["end_date"].required = False
        field_order = [
            "timeframe",
            "start_date",
            "end_date",
            "num_weeks",
            "custom_dates",
            "sessions_per_day",
            "session_start_time",
            "session_end_time",
            "registration_opens",
            "registration_closes",
            "rr_mode",
            "custom_total_games",
            "game_length_minutes",
        ]
        self.order_fields(field_order)
        comp: Competition = self.instance
        sessions = list(comp.sessions.all()) if comp.pk else []
        if sessions and not self.is_bound:
            self.initial.setdefault("session_start_time", sessions[0].start_time)
            self.initial.setdefault("session_end_time", sessions[0].end_time)
            dates = [s.date for s in sessions]
            if len(set(dates)) == 1:
                self.initial["timeframe"] = "ONE_DAY"
                self.initial["sessions_per_day"] = len(sessions)
            elif all((b - a).days == 7 for a, b in zip(dates, dates[1:])):
                self.initial["timeframe"] = "WEEKLY"
                self.initial["num_weeks"] = len(dates)
            else:
                self.initial["timeframe"] = "CUSTOM"
                self.initial["custom_dates"] = "\n".join(d.isoformat() for d in dates)
        elif comp.format == Competition.Format.TOURNAMENT and not self.is_bound:
            self.initial["timeframe"] = "ONE_DAY"
            self.initial["session_start_time"] = dt.time(9, 0)

    def clean_custom_dates(self) -> list[dt.date]:
        raw = self.cleaned_data.get("custom_dates") or ""
        dates: list[dt.date] = []
        for line in raw.replace(",", "\n").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                dates.append(dt.date.fromisoformat(line))
            except ValueError:
                raise forms.ValidationError(f"“{line}” isn't a valid date (use YYYY-MM-DD).")
        return dates

    def clean(self) -> dict[str, Any]:
        data = super().clean()
        timeframe = data.get("timeframe")
        start: dt.date | None = data.get("start_date")
        end: dt.date | None = data.get("end_date")
        if start is None:
            return data

        if timeframe == "ONE_DAY":
            if end and end != start:
                self.add_error("end_date", "A one-day event must start and end on the same day.")
            data["end_date"] = start
        elif timeframe == "WEEKLY":
            weeks = data.get("num_weeks")
            if end is None and weeks:
                data["end_date"] = start + dt.timedelta(weeks=weeks - 1)
            elif end is None:
                self.add_error("end_date", "Give an end date or the number of weeks.")
        elif timeframe == "CUSTOM":
            dates = data.get("custom_dates") or []
            if not dates:
                self.add_error("custom_dates", "Enter at least one date.")
            else:
                if end is None:
                    data["end_date"] = max(dates)
                outside = [d for d in dates if d < start or d > data["end_date"]]
                if outside:
                    self.add_error("custom_dates", "All dates must fall between the start and end dates.")

        end = data.get("end_date")
        if end and end < start:
            self.add_error("end_date", "End date must be on or after the start date.")

        opens, closes = data.get("registration_opens"), data.get("registration_closes")
        if opens and closes and closes < opens:
            self.add_error("registration_closes", "Registration must close after it opens.")
        if closes and closes > start:
            self.add_error("registration_closes", "Registration must close by the start date.")

        start_t, end_t = data.get("session_start_time"), data.get("session_end_time")
        if self.instance.format == Competition.Format.TOURNAMENT and not end_t:
            self.add_error("session_end_time", "Tournaments need a time window end.")
        if start_t and end_t and end_t <= start_t:
            self.add_error("session_end_time", "The window must end after it starts.")

        mode, custom = data.get("rr_mode"), data.get("custom_total_games")
        if mode == Competition.RoundRobinMode.CUSTOM and not custom:
            self.add_error("custom_total_games", "Enter the total number of games.")
        if mode != Competition.RoundRobinMode.CUSTOM:
            data["custom_total_games"] = None
        return data

    def session_specs(self) -> list[services.SessionSpec]:
        d = self.cleaned_data
        return services.plan_session_dates(
            d["timeframe"],
            d["start_date"],
            d["end_date"],
            custom_dates=d.get("custom_dates"),
            sessions_per_day=d.get("sessions_per_day") or 1,
        )


# --- Wizard step 3: courts -------------------------------------------------------------------


class CourtsForm(forms.Form):
    courts = forms.CharField(
        widget=forms.Textarea(attrs={"rows": 4}),
        help_text="One court per line, in the order you want them listed.",
    )

    def clean_courts(self) -> list[str]:
        names = [n.strip()[:40] for n in self.cleaned_data["courts"].splitlines() if n.strip()]
        if not names:
            raise forms.ValidationError("Add at least one court.")
        lowered = [n.lower() for n in names]
        if len(set(lowered)) != len(lowered):
            raise forms.ValidationError("Court names must be unique.")
        return names


# --- Wizard step 4: sessions -----------------------------------------------------------------


class SessionForm(forms.ModelForm):
    class Meta:
        model = Session
        fields = ["name", "date", "start_time", "end_time", "planned_games", "courts"]
        widgets = {
            "date": DATE,
            "start_time": TIME,
            "end_time": TIME,
            "courts": forms.CheckboxSelectMultiple(attrs={"class": "form-check-input"}),
        }
        labels = {"planned_games": "Games"}

    def __init__(self, *args: Any, competition: Competition, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.competition = competition
        self.fields["courts"].queryset = Court.objects.filter(competition=competition)
        self.fields["courts"].required = True

    def clean(self) -> dict[str, Any]:
        data = super().clean()
        comp = self.competition
        start_t, end_t, day = data.get("start_time"), data.get("end_time"), data.get("date")
        if comp.format == Competition.Format.TOURNAMENT and not end_t:
            self.add_error("end_time", "Tournament sessions need a time window end.")
        if start_t and end_t and end_t <= start_t:
            self.add_error("end_time", "Must end after it starts.")
        if day and comp.start_date and comp.end_date and not (comp.start_date <= day <= comp.end_date):
            self.add_error("date", "Must be within the competition dates.")
        return data


class BaseSessionFormSet(BaseModelFormSet):
    def __init__(self, *args: Any, competition: Competition, **kwargs: Any) -> None:
        self.competition = competition
        kwargs.setdefault("queryset", competition.sessions.prefetch_related("courts"))
        kwargs["form_kwargs"] = {"competition": competition}
        super().__init__(*args, **kwargs)

    def clean(self) -> None:
        super().clean()
        if any(self.errors):
            return
        total = services.expected_total_games(self.competition)
        planned = sum(f.cleaned_data.get("planned_games") or 0 for f in self.forms)
        if planned != total:
            raise forms.ValidationError(
                f"Games per session add up to {planned}, but the competition has {total} games in total. "
                f"Adjust the numbers or use “Suggest split”."
            )


SessionFormSet = modelformset_factory(
    Session, form=SessionForm, formset=BaseSessionFormSet, extra=0, can_delete=False
)


# --- Co-admins ---------------------------------------------------------------------------------


class AddCoAdminForm(forms.Form):
    user = forms.ModelChoiceField(queryset=User.objects.none(), label="Organizer")

    def __init__(self, *args: Any, competition: Competition, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        from django.conf import settings
        from django.db.models import Q

        self.fields["user"].queryset = (
            User.objects.filter(Q(groups__name=settings.ORGANIZER_GROUP_NAME) | Q(is_superuser=True), is_active=True)
            .exclude(pk__in=competition.admins.values("pk"))
            .distinct()
        )


# --- Player registration -------------------------------------------------------------------------


class RegistrationForm(forms.Form):
    MODE_CHOICES = [
        ("PARTNER", "I have a partner"),
        ("NEED", "I need a partner (the organizer will pair me)"),
    ]
    mode = forms.ChoiceField(choices=MODE_CHOICES, widget=forms.RadioSelect, initial="PARTNER")
    partner_email = forms.EmailField(required=False, help_text="Your partner must already have an account.")
    desired_games = forms.IntegerField(
        required=False, min_value=1, max_value=200, help_text="Optional: how many games you'd like to play."
    )

    def __init__(self, *args: Any, competition: Competition, player: User, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.competition = competition
        self.player = player

    def clean(self) -> dict[str, Any]:
        data = super().clean()
        data["partner"] = None
        if data.get("mode") == "PARTNER":
            email = data.get("partner_email")
            if not email:
                self.add_error("partner_email", "Enter your partner's email.")
                return data
            partner = User.objects.filter(email__iexact=email, is_active=True).first()
            if partner is None:
                self.add_error("partner_email", "No player with that email. Ask them to sign up first.")
                return data
            data["partner"] = partner
            problems = services.pair_problems(self.player, partner, self.competition)
        else:
            problems = services.player_problems(self.player, self.competition)
        if problems:
            raise forms.ValidationError(problems)
        return data


class InvitationResponseForm(forms.Form):
    desired_games = forms.IntegerField(required=False, min_value=1, max_value=200)


class OrganizerAddRegistrationForm(forms.Form):
    player_email = forms.EmailField()
    partner_email = forms.EmailField(required=False, help_text="Leave blank if they need a partner.")
    desired_games = forms.IntegerField(required=False, min_value=1, max_value=200)
    override_eligibility = forms.BooleanField(
        required=False, help_text="Allow even if skill level or gender rules don't match."
    )

    def __init__(self, *args: Any, competition: Competition, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.competition = competition

    def _user(self, field: str) -> User | None:
        email = self.cleaned_data.get(field)
        if not email:
            return None
        user = User.objects.filter(email__iexact=email).first()
        if user is None:
            raise forms.ValidationError("No account with that email.")
        return user

    def clean_player_email(self) -> User | None:
        return self._user("player_email")

    def clean_partner_email(self) -> User | None:
        return self._user("partner_email")

    def clean(self) -> dict[str, Any]:
        data = super().clean()
        player, partner = data.get("player_email"), data.get("partner_email")
        if player is None:
            return data
        comp = self.competition
        problems = (
            services.pair_problems(player, partner, comp) if partner else services.player_problems(player, comp)
        )
        if problems and not data.get("override_eligibility"):
            raise forms.ValidationError(problems + ["Tick “override eligibility” to add them anyway."])
        return data


class PairPlayersForm(forms.Form):
    """Pair two "need a partner" registrations into a team. Validates team size + gender rule."""

    player_a = forms.ModelChoiceField(queryset=Registration.objects.none(), label="Player 1")
    player_b = forms.ModelChoiceField(queryset=Registration.objects.none(), label="Player 2")
    override_eligibility = forms.BooleanField(required=False)

    def __init__(self, *args: Any, competition: Competition, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.competition = competition
        pool = Registration.objects.filter(pk__in=[r.pk for r in services.unpaired_registrations(competition)])
        pool = pool.select_related("player")
        for name in ("player_a", "player_b"):
            self.fields[name].queryset = pool
            self.fields[name].label_from_instance = lambda r: (  # type: ignore[attr-defined]
                f"{r.player} ({r.player.get_gender_display()}, {r.get_status_display()})"
            )

    def clean(self) -> dict[str, Any]:
        data = super().clean()
        a, b = data.get("player_a"), data.get("player_b")
        if a is None or b is None:
            return data
        comp = self.competition
        if comp.event_type.team_size != 2:
            raise forms.ValidationError(f"{comp.event_type} teams need {comp.event_type.team_size} players.")
        if a.pk == b.pk:
            raise forms.ValidationError("Choose two different players.")
        problems = services.pair_problems(a.player, b.player, comp)
        if problems and not data.get("override_eligibility"):
            raise forms.ValidationError(problems)
        return data


class TeamRenameForm(forms.Form):
    name = forms.CharField(max_length=80)


class SkillLevelForm(forms.ModelForm):
    class Meta:
        model = User
        fields = ["skill_level"]
