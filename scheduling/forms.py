from __future__ import annotations

from typing import Any

from django import forms

from leagues.forms import TIME
from leagues.models import Competition, Court, Session, Team

from .models import Match


class MatchEditForm(forms.Form):
    session = forms.ModelChoiceField(queryset=Session.objects.none())
    start_time = forms.TimeField(widget=TIME)
    court = forms.ModelChoiceField(queryset=Court.objects.none())
    team_a = forms.ModelChoiceField(queryset=Team.objects.none(), label="Team A")
    team_b = forms.ModelChoiceField(queryset=Team.objects.none(), label="Team B")

    def __init__(self, *args: Any, competition: Competition, match: Match, **kwargs: Any) -> None:
        kwargs.setdefault(
            "initial",
            {
                "session": match.round.session_id,
                "start_time": match.round.start_time,
                "court": match.court_id,
                "team_a": match.team_a_id,
                "team_b": match.team_b_id,
            },
        )
        super().__init__(*args, **kwargs)
        self.competition = competition
        self.match = match
        self.fields["session"].queryset = competition.sessions.all()
        self.fields["court"].queryset = competition.courts.all()
        teams = competition.teams.all()
        self.fields["team_a"].queryset = teams
        self.fields["team_b"].queryset = teams
        if match.is_played:
            self.fields["team_a"].disabled = True
            self.fields["team_b"].disabled = True
            self.fields["team_b"].help_text = "Teams are locked because this match has a score."

    def clean(self) -> dict[str, Any]:
        data = super().clean()
        a, b = data.get("team_a"), data.get("team_b")
        if a is not None and b is not None and a.pk == b.pk:
            raise forms.ValidationError("Team A and Team B must be different teams.")
        return data
