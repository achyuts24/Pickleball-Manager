"""Scoring workflow and standings.

Scoring:   a player submits a score -> the other team confirms (or disputes) -> an organizer
           resolves disputes. Every change is recorded in ScoreAuditLog (who, when, old -> new).
Standings: built from confirmed matches by ``compute_standings``, a plain function that's
           easy to test without a database.
"""

from __future__ import annotations

from dataclasses import dataclass

from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.utils import timezone

from accounts.models import User
from leagues.models import Competition, Session
from leagues.services import ServiceError
from scheduling.models import Match

from .models import ScoreAuditLog

Status = Match.Status
Action = ScoreAuditLog.Action
COUNTED = (Status.CONFIRMED, Status.FORFEIT)  # only these count toward standings


# =============================================================================
# Score rules
# =============================================================================


def score_problems(a: int | None, b: int | None, points_to_win: int, win_by_two: bool) -> list[str]:
    """Check a final score against the game rules. An empty list means it's valid."""
    if a is None or b is None:
        return ["Enter both scores."]
    if a < 0 or b < 0:
        return ["Scores can't be negative."]
    if a == b:
        return ["A game can't end in a tie."]
    winner, loser = max(a, b), min(a, b)
    if not win_by_two:
        if winner != points_to_win:
            return [f"Games end at exactly {points_to_win} points."]
        return []
    if winner < points_to_win:
        return [f"Games are played to {points_to_win}; the winner needs at least {points_to_win}."]
    if winner == points_to_win and winner - loser < 2:
        return [f"Win by 2: at {points_to_win}–{loser} the game isn't over yet."]
    if winner > points_to_win and winner - loser != 2:
        # e.g. to 11: 12-10 and 13-11 are possible, 13-10 is not (the game ended at 12-10)
        return [f"Past {points_to_win}, the game ends as soon as someone leads by 2, so {winner}–{loser} isn't possible."]
    return []


# =============================================================================
# Workflow
# =============================================================================


def player_side(match: Match, user: User) -> str | None:
    """'A' or 'B' if the user plays in this match, otherwise None."""
    if not user.is_authenticated:
        return None
    for mp in match.players.all():
        if mp.player_id == user.pk:
            return mp.side
    return None


def submitter_side(match: Match) -> str | None:
    """Which side submitted the current score."""
    if match.submitted_by is None:
        return None
    return player_side(match, match.submitted_by)


def log_change(match: Match, user: User | None, action: str, old: tuple, note: str = "") -> None:
    """Write one audit-log row. `old` is (score_a, score_b, status) before the change."""
    ScoreAuditLog.objects.create(
        match=match, changed_by=user, action=action,
        old_score_a=old[0], old_score_b=old[1], old_status=old[2],
        new_score_a=match.score_a, new_score_b=match.score_b, new_status=match.status,
        note=note[:255],
    )


def _mark_in_progress(match: Match) -> None:
    """The first confirmed score moves the competition from Scheduled to In progress."""
    comp = match.round.session.competition
    if comp.status == Competition.Status.SCHEDULED:
        comp.status = Competition.Status.IN_PROGRESS
        comp.save()


@transaction.atomic
def submit_score(match: Match, user: User, score_a: int, score_b: int) -> Match:
    """A player in the match reports the final score."""
    side = player_side(match, user)
    if side is None:
        raise PermissionDenied("Only players in this match can submit its score.")
    if match.status == Status.SUBMITTED and submitter_side(match) != side:
        raise ServiceError("The other team already submitted a score. Confirm or dispute it instead.")
    if match.status not in (Status.SCHEDULED, Status.SUBMITTED):
        raise ServiceError(f"This match is {match.get_status_display().lower()}; only an organizer can change it.")
    comp = match.round.session.competition
    problems = score_problems(score_a, score_b, comp.points_to_win, comp.win_by_two)
    if problems:
        raise ServiceError(" ".join(problems))

    old = (match.score_a, match.score_b, match.status)
    match.score_a, match.score_b = score_a, score_b
    match.status = Status.SUBMITTED
    match.submitted_by = user
    match.submitted_at = timezone.now()
    match.save()
    log_change(match, user, Action.SUBMIT, old)
    return match


def _check_opponent(match: Match, user: User) -> None:
    """Only a player on the OTHER side from the submitter may confirm or dispute."""
    side = player_side(match, user)
    if side is None:
        raise PermissionDenied("Only players in this match can respond to its score.")
    if match.status != Status.SUBMITTED:
        raise ServiceError("There's no submitted score waiting for a response.")
    if side == submitter_side(match):
        raise ServiceError("The other team has to confirm the score your team submitted.")


@transaction.atomic
def confirm_score(match: Match, user: User) -> Match:
    """The opposing team agrees with the submitted score."""
    _check_opponent(match, user)
    old = (match.score_a, match.score_b, match.status)
    match.status = Status.CONFIRMED
    match.confirmed_by = user
    match.confirmed_at = timezone.now()
    match.save()
    log_change(match, user, Action.CONFIRM, old)
    _mark_in_progress(match)
    return match


@transaction.atomic
def dispute_score(match: Match, user: User, note: str = "") -> Match:
    """The opposing team disagrees; an organizer has to resolve it."""
    _check_opponent(match, user)
    old = (match.score_a, match.score_b, match.status)
    match.status = Status.DISPUTED
    match.save()
    log_change(match, user, Action.DISPUTE, old, note or "Disputed by opponent")
    return match


@transaction.atomic
def organizer_set_score(
    match: Match, user: User, score_a: int | None = None, score_b: int | None = None,
    *, forfeit_winner: str = "", note: str = "",
) -> Match:
    """An organizer enters, overrides or resolves a score, or records a forfeit ('A' or 'B')."""
    comp = match.round.session.competition
    if not comp.is_admin(user):
        raise PermissionDenied("Only this competition's admins can change scores.")
    old = (match.score_a, match.score_b, match.status)

    if forfeit_winner:
        match.status = Status.FORFEIT
        match.forfeit_winner = forfeit_winner
        match.score_a = match.score_b = None
        action = Action.FORFEIT
    else:
        problems = score_problems(score_a, score_b, comp.points_to_win, comp.win_by_two)
        if problems:
            raise ServiceError(" ".join(problems))
        action = Action.RESOLVE if match.status == Status.DISPUTED else Action.OVERRIDE
        match.score_a, match.score_b = score_a, score_b
        match.status = Status.CONFIRMED
        match.forfeit_winner = ""

    match.confirmed_by = user
    match.confirmed_at = timezone.now()
    match.save()
    log_change(match, user, action, old, note)
    _mark_in_progress(match)
    return match


@transaction.atomic
def reopen_match(match: Match, user: User, note: str = "") -> Match:
    """An organizer clears a score and sets the match back to Scheduled."""
    if not match.round.session.competition.is_admin(user):
        raise PermissionDenied("Only this competition's admins can reopen matches.")
    old = (match.score_a, match.score_b, match.status)
    match.score_a = match.score_b = None
    match.status = Status.SCHEDULED
    match.forfeit_winner = ""
    match.submitted_by = match.confirmed_by = None
    match.submitted_at = match.confirmed_at = None
    match.save()
    log_change(match, user, Action.REOPEN, old, note)
    return match


# =============================================================================
# Standings
# =============================================================================


@dataclass
class Result:
    """One counted match."""

    team_a: int
    team_b: int
    score_a: int
    score_b: int
    winner: str  # "A" or "B"


@dataclass
class Row:
    """One line of the standings table."""

    team_id: int
    name: str
    gp: int = 0  # games played
    w: int = 0
    l: int = 0  # noqa: E741
    pf: int = 0  # points for
    pa: int = 0  # points against
    rank: int = 0
    h2h: float = 0.5  # head-to-head win % against the teams it's tied with

    @property
    def diff(self) -> int:
        return self.pf - self.pa

    @property
    def win_pct(self) -> float:
        return self.w / self.gp if self.gp else 0.0

    @property
    def win_pct_display(self) -> str:
        return f"{self.win_pct * 100:.0f}%" if self.gp else "—"


def head_to_head(team: int, tied_with: set[int], results: list[Result]) -> float:
    """Win % in games against the other tied teams (0.5 if they never played each other)."""
    wins = played = 0
    for r in results:
        if r.team_a == team and r.team_b in tied_with:
            played += 1
            wins += r.winner == "A"
        elif r.team_b == team and r.team_a in tied_with:
            played += 1
            wins += r.winner == "B"
    return wins / played if played else 0.5


def compute_standings(teams: dict[int, str], results: list[Result], method: str = "WIN_LOSS") -> list[Row]:
    """Build the standings table.

    Order: the organizer's method (win % then wins, or total points), then head-to-head among
    tied teams, then point differential, then points scored. Teams equal on everything share a rank.
    """
    rows = {team_id: Row(team_id, name) for team_id, name in teams.items()}
    for r in results:
        a, b = rows.get(r.team_a), rows.get(r.team_b)
        if a is None or b is None:
            continue
        for row, pf, pa, won in ((a, r.score_a, r.score_b, r.winner == "A"), (b, r.score_b, r.score_a, r.winner == "B")):
            row.gp += 1
            row.pf += pf
            row.pa += pa
            if won:
                row.w += 1
            else:
                row.l += 1

    def primary(row: Row) -> tuple:
        if method == Competition.StandingsMethod.POINTS:
            return (row.pf,)
        return (round(row.win_pct, 6), row.w)

    # Head-to-head only matters among teams tied on the primary measure.
    for row in rows.values():
        tied = {other.team_id for other in rows.values() if other.team_id != row.team_id and primary(other) == primary(row)}
        row.h2h = head_to_head(row.team_id, tied, results) if tied else 0.5

    def sort_key(row: Row) -> tuple:
        return (*primary(row), row.h2h, row.diff, row.pf)

    ordered = sorted(rows.values(), key=lambda row: (tuple(-x for x in sort_key(row)), row.name.lower()))
    for i, row in enumerate(ordered):
        same_as_previous = i > 0 and sort_key(row) == sort_key(ordered[i - 1])
        row.rank = ordered[i - 1].rank if same_as_previous else i + 1
    return ordered


def build_standings(comp: Competition, session: Session | None = None) -> list[Row]:
    """Standings from the database: all sessions, or just one."""
    matches = Match.objects.filter(round__session__competition=comp, status__in=COUNTED)
    if session is not None:
        matches = matches.filter(round__session=session)
    results = []
    for m in matches:
        if m.status == Status.FORFEIT:
            results.append(Result(m.team_a_id, m.team_b_id, 0, 0, m.forfeit_winner))  # a win, but no points
        elif m.score_a is not None and m.score_b is not None:
            results.append(Result(m.team_a_id, m.team_b_id, m.score_a, m.score_b, "A" if m.score_a > m.score_b else "B"))
    teams = dict(comp.teams.values_list("pk", "name"))
    return compute_standings(teams, results, comp.standings_method)
