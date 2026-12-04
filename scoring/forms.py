from __future__ import annotations

from typing import Any

from django import forms

from scheduling.models import Match

from .services import score_problems


def _score_field(label: str) -> forms.IntegerField:
    return forms.IntegerField(
        label=label,
        min_value=0,
        max_value=99,
        widget=forms.NumberInput(attrs={"inputmode": "numeric", "class": "form-control form-control-lg text-center"}),
    )


class ScoreForm(forms.Form):
    """Final score entry. Labels use the side names; validates against the competition's rules."""

    def __init__(self, *args: Any, match: Match, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.match = match
        self.fields["score_a"] = _score_field(match.side_label("A"))
        self.fields["score_b"] = _score_field(match.side_label("B"))
        if match.score_a is not None and not self.is_bound:
            self.initial = {"score_a": match.score_a, "score_b": match.score_b}

    def clean(self) -> dict[str, Any]:
        data = super().clean()
        comp = self.match.round.session.competition
        if "score_a" in data and "score_b" in data:
            for p in score_problems(data["score_a"], data["score_b"], comp.points_to_win, comp.win_by_two):
                self.add_error(None, p)
        return data


class DisputeForm(forms.Form):
    note = forms.CharField(
        max_length=255,
        required=False,
        label="What's wrong?",
        widget=forms.TextInput(attrs={"placeholder": "e.g. it was 11–9, not 11–7"}),
    )


class OrganizerScoreForm(forms.Form):
    RESULT_CHOICES = [("SCORE", "Enter score"), ("A", "Forfeit: side A wins"), ("B", "Forfeit: side B wins")]
    result = forms.ChoiceField(choices=RESULT_CHOICES, initial="SCORE")
    score_a = forms.IntegerField(min_value=0, max_value=99, required=False)
    score_b = forms.IntegerField(min_value=0, max_value=99, required=False)
    note = forms.CharField(max_length=255, required=False, help_text="Saved in the audit log.")

    def __init__(self, *args: Any, match: Match, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.match = match
        a, b = match.side_label("A"), match.side_label("B")
        self.fields["score_a"].label = a
        self.fields["score_b"].label = b
        self.fields["result"].choices = [("SCORE", "Enter score"), ("A", f"Forfeit: {a} wins"), ("B", f"Forfeit: {b} wins")]
        if not self.is_bound and match.score_a is not None:
            self.initial.update({"score_a": match.score_a, "score_b": match.score_b})

    def clean(self) -> dict[str, Any]:
        data = super().clean()
        if data.get("result") == "SCORE":
            comp = self.match.round.session.competition
            for p in score_problems(data.get("score_a"), data.get("score_b"), comp.points_to_win, comp.win_by_two):
                self.add_error(None, p)
        return data
