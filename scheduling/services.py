"""Scheduling engine.

How a schedule is made, step by step:

1. ``team_matchups``  decides WHO plays WHOM, using the circle method (``circle_rounds``).
2. ``distribute``     splits those games across the sessions (e.g. 5/4/4/3 per week).
3. ``assign_slots``   gives each game a start time and a court so no team plays twice at once.
4. ``build_plan``     runs steps 1-3 and returns a preview (plain data, nothing saved).
5. ``confirm_plan``   saves the preview as Round/Match rows, inside one transaction.

Steps 1-3 are plain Python (no database), so they're easy to test on their own.
"""

from __future__ import annotations

import datetime as dt
from collections import Counter

from django.db import transaction

from leagues.models import Competition, Court, Session, Team
from leagues.services import ServiceError, full_round_robin_games

from .models import Match, MatchPlayer, Round

Pair = tuple[int, int]  # (team A id, team B id)


# =============================================================================
# 1. Who plays whom
# =============================================================================


def circle_rounds(teams: list[int]) -> list[list[Pair]]:
    """Round robin with the circle method: every pair of teams meets exactly once.

    Picture the teams sitting around a table: the first team stays put, everyone
    else moves one seat each round, and teams facing each other play. With an odd
    number of teams we add a "bye" seat (None); whoever faces it sits out that round.
    """
    seats: list[int | None] = list(teams)
    if len(seats) < 2:
        return []
    if len(seats) % 2 == 1:
        seats.append(None)  # bye
    n = len(seats)
    rounds = []
    for _ in range(n - 1):
        games = []
        for i in range(n // 2):
            a, b = seats[i], seats[n - 1 - i]
            if a is not None and b is not None:
                games.append((a, b))
        rounds.append(games)
        seats = [seats[0], seats[-1], *seats[1:-1]]  # rotate everyone except the first seat
    return rounds


def team_matchups(teams: list[int], total: int) -> tuple[list[Pair], list[str]]:
    """Pick `total` games so every team plays as close to the same number of games as possible.

    - First, as many full round robins as fit (sides are swapped on every second one).
    - Then whole rounds from the next round robin (each team plays once per round).
    - Any games still needed go to the teams that have played least, preferring
      pairs that have met least.

    Example: 4 teams, 16 games -> two full round robins (12 games) + 2 more rounds (4 games),
    so every team plays 8.
    """
    warnings: list[str] = []
    if len(teams) < 2 or total <= 0:
        return [], warnings

    games_played: Counter[int] = Counter()
    times_met: Counter[Pair] = Counter()
    result: list[Pair] = []

    def add(a: int, b: int, swap: bool) -> None:
        result.append((b, a) if swap else (a, b))
        games_played[a] += 1
        games_played[b] += 1
        times_met[tuple(sorted((a, b)))] += 1  # type: ignore[index]

    rounds = circle_rounds(teams)
    games_per_cycle = sum(len(r) for r in rounds)

    cycle = 0
    while total - len(result) >= games_per_cycle:  # full round robins
        for rnd in rounds:
            for a, b in rnd:
                add(a, b, swap=cycle % 2 == 1)
        cycle += 1

    for rnd in rounds:  # whole rounds of the next round robin
        if total - len(result) < len(rnd):
            break
        for a, b in rnd:
            add(a, b, swap=cycle % 2 == 1)

    all_pairs = [(a, b) for i, a in enumerate(teams) for b in teams[i + 1:]]
    while len(result) < total:  # the last few games
        a, b = min(
            all_pairs,
            key=lambda p: (max(games_played[p[0]], games_played[p[1]]),
                           games_played[p[0]] + games_played[p[1]],
                           times_met[p]),
        )
        add(a, b, swap=False)

    counts = [games_played[t] for t in teams]
    if max(counts) != min(counts):
        warnings.append(
            f"Teams can't all play the same number of games: {total} games need {2 * total} team spots, "
            f"which doesn't divide evenly by {len(teams)} teams. Some teams play {min(counts)}, "
            f"others {max(counts)}."
        )
    return result, warnings


# =============================================================================
# 2. Split games across sessions
# =============================================================================


def distribute(games: list[Pair], counts: list[int]) -> list[list[Pair]]:
    """Cut the game list into consecutive chunks: counts [5, 4, 4, 3] -> 5 games, then 4, 4, 3."""
    chunks = []
    start = 0
    for count in counts:
        chunks.append(games[start:start + count])
        start += count
    return chunks


# =============================================================================
# 3. Times and courts
# =============================================================================


def to_minutes(t: dt.time) -> int:
    return t.hour * 60 + t.minute


def from_minutes(minutes: int) -> dt.time:
    if minutes >= 24 * 60:
        raise ServiceError("The schedule would run past midnight. Add courts or move games to another session.")
    return dt.time(minutes // 60, minutes % 60)


def assign_slots(
    games: list[Pair], courts: list[int], start_minute: int, slot_minutes: int
) -> list[tuple[int, int, Pair]]:
    """Give each game a (start minute, court) so no team plays two games at the same time.

    Fill one time slot at a time: go through the games still waiting, and put a game
    on a free court if neither team is already playing in this slot.
    Returns [(start_minute, court_id, (team_a, team_b)), ...].
    """
    if not courts:
        raise ServiceError("A session has no courts.")
    waiting = list(games)
    placed = []
    minute = start_minute
    while waiting:
        if minute >= 24 * 60:
            raise ServiceError("The schedule would run past midnight. Add courts or move games to another session.")
        free_courts = list(courts)
        busy_teams: set[int] = set()
        still_waiting = []
        for a, b in waiting:
            if free_courts and a not in busy_teams and b not in busy_teams:
                placed.append((minute, free_courts.pop(0), (a, b)))
                busy_teams.update((a, b))
            else:
                still_waiting.append((a, b))
        waiting = still_waiting
        minute += slot_minutes
    return placed


# =============================================================================
# 4. Build a preview / 5. Save it
# =============================================================================


def schedule_total(comp: Competition, n_teams: int) -> int:
    """Total games for the teams actually formed."""
    if comp.rr_mode == Competition.RoundRobinMode.CUSTOM:
        return comp.custom_total_games or 0
    single = full_round_robin_games(n_teams)
    return single * 2 if comp.rr_mode == Competition.RoundRobinMode.DOUBLE else single


def has_scores(comp: Competition) -> bool:
    return Match.objects.filter(round__session__competition=comp).exclude(status=Match.Status.SCHEDULED).exists()


def build_plan(comp: Competition) -> dict:
    """Work out a full schedule and return it as plain data for the preview page.

    Nothing is written to the database here.
    """
    teams = list(comp.teams.order_by("pk"))
    if len(teams) < 2:
        raise ServiceError("At least 2 teams are needed to make a schedule.")
    sessions = list(comp.sessions.prefetch_related("courts").order_by("number"))
    if not sessions:
        raise ServiceError("Add sessions before generating a schedule.")
    if any(not s.courts.all() for s in sessions):
        raise ServiceError("Every session needs at least one court.")
    if has_scores(comp):
        raise ServiceError("Scores have already been entered, so the schedule can't be regenerated. "
                           "Edit individual matches instead.")

    total = schedule_total(comp, len(teams))
    counts = [s.planned_games for s in sessions]
    if sum(counts) != total:
        raise ServiceError(
            f"The sessions plan {sum(counts)} games, but {len(teams)} teams need {total}. "
            f"Update the games per session (Sessions step) so they add up to {total}."
        )

    team_ids = [t.pk for t in teams]
    names = {t.pk: t.name for t in teams}
    matchups, warnings = team_matchups(team_ids, total)
    if len(teams) % 2 == 1:
        warnings.append(f"With {len(teams)} teams (an odd number), one team sits out each round.")

    planned = []
    for session, games in zip(sessions, distribute(matchups, counts)):
        courts = [c.pk for c in session.courts.all()]
        placed = assign_slots(games, courts, to_minutes(session.start_time), comp.game_length_minutes)
        for minute, court, (a, b) in placed:
            planned.append({
                "session_id": session.pk,
                "start": from_minutes(minute).strftime("%H:%M"),
                "court_id": court,
                "team_a": a,
                "team_b": b,
            })
        # Warn if the last game ends after the session's time window.
        if session.end_time and placed:
            last_end = max(minute for minute, _, _ in placed) + comp.game_length_minutes
            over = last_end - to_minutes(session.end_time)
            if over > 0:
                warnings.append(
                    f"{session.name} runs {over} minutes past its {session.end_time:%I:%M %p} end time. "
                    f"Add a court or move some games to another session."
                )

    games_per_team: Counter[int] = Counter()
    for m in planned:
        games_per_team[m["team_a"]] += 1
        games_per_team[m["team_b"]] += 1

    return {
        "competition_id": comp.pk,
        "matches": planned,
        "warnings": warnings,
        "games_per_team": sorted([names[t], games_per_team[t]] for t in team_ids),
    }


@transaction.atomic
def confirm_plan(comp: Competition, plan: dict) -> int:
    """Save a previewed plan: one Round per start time, one Match per game. Returns games created."""
    if plan["competition_id"] != comp.pk:
        raise ServiceError("This preview belongs to another competition.")
    if has_scores(comp):
        raise ServiceError("Scores have already been entered, so the schedule can't be replaced.")

    # Replace any earlier (unplayed) schedule.
    Match.objects.filter(round__session__competition=comp).delete()
    Round.objects.filter(session__competition=comp).delete()

    sessions = {s.pk: s for s in comp.sessions.all()}
    members = {t.pk: list(t.members.all()) for t in comp.teams.prefetch_related("members")}
    for m in plan["matches"]:
        rnd, _ = Round.objects.get_or_create(
            session=sessions[m["session_id"]], start_time=dt.time.fromisoformat(m["start"])
        )
        match = Match.objects.create(round=rnd, court_id=m["court_id"], team_a_id=m["team_a"], team_b_id=m["team_b"])
        for player in members[m["team_a"]]:
            MatchPlayer.objects.create(match=match, player=player, side="A")
        for player in members[m["team_b"]]:
            MatchPlayer.objects.create(match=match, player=player, side="B")

    renumber_rounds(comp)
    if comp.status in (Competition.Status.DRAFT, Competition.Status.REGISTRATION_OPEN):
        comp.status = Competition.Status.SCHEDULED
        comp.save()
    return len(plan["matches"])


def renumber_rounds(comp: Competition) -> None:
    """Delete rounds with no matches left, and number the rest 1, 2, 3... by start time."""
    Round.objects.filter(session__competition=comp, matches__isnull=True).delete()
    for session in comp.sessions.all():
        for number, rnd in enumerate(session.rounds.order_by("start_time"), start=1):
            if rnd.number != number:
                rnd.number = number
                rnd.save()


# =============================================================================
# Manual edits
# =============================================================================


def match_conflicts(
    session: Session, start: dt.time, court: Court, team_ids: set[int], exclude_match_id: int | None = None
) -> list[str]:
    """Problems with putting a match at this session/time/court."""
    problems = []
    if not session.courts.filter(pk=court.pk).exists():
        problems.append(f"{court} isn't available in {session.name}.")
    same_time = Match.objects.filter(round__session=session, round__start_time=start).exclude(pk=exclude_match_id)
    for other in same_time.select_related("court", "team_a", "team_b"):
        if other.court_id == court.pk:
            problems.append(f"{court} is already in use at {start:%I:%M %p} ({other}).")
        if {other.team_a_id, other.team_b_id} & team_ids:
            problems.append(f"A team in this match already plays at {start:%I:%M %p} ({other}).")
    return problems


@transaction.atomic
def move_match(
    match: Match, *, session: Session, start: dt.time, court: Court,
    team_a: Team | None = None, team_b: Team | None = None,
) -> None:
    """Organizer edit: change a match's session, time, court and (if unplayed) teams."""
    team_a = team_a or match.team_a
    team_b = team_b or match.team_b
    teams_changed = (team_a.pk, team_b.pk) != (match.team_a_id, match.team_b_id)
    if team_a.pk == team_b.pk:
        raise ServiceError("A team can't play itself.")
    if teams_changed and match.is_played:
        raise ServiceError("Teams can't be changed on a match that already has a score.")
    problems = match_conflicts(session, start, court, {team_a.pk, team_b.pk}, exclude_match_id=match.pk)
    if problems:
        raise ServiceError(" ".join(problems))

    match.round, _ = Round.objects.get_or_create(session=session, start_time=start)
    match.court = court
    if teams_changed:
        match.team_a, match.team_b = team_a, team_b
        match.players.all().delete()
        for player in team_a.members.all():
            MatchPlayer.objects.create(match=match, player=player, side="A")
        for player in team_b.members.all():
            MatchPlayer.objects.create(match=match, player=player, side="B")
    match.save()
    renumber_rounds(session.competition)


@transaction.atomic
def delete_match(match: Match) -> None:
    if match.is_played:
        raise ServiceError("Played matches can't be deleted.")
    comp = match.round.session.competition
    match.delete()
    renumber_rounds(comp)


# =============================================================================
# Court x time grid
# =============================================================================


def session_grid(session: Session) -> tuple[list[Court], list[tuple[Round, list[Match | None]]]]:
    """Rows are time slots, columns are courts; each cell is a Match or None."""
    courts = list(session.courts.order_by("order", "name"))
    rounds = session.rounds.order_by("start_time").prefetch_related(
        "matches__team_a", "matches__team_b", "matches__players"
    )
    rows = []
    for rnd in rounds:
        by_court = {m.court_id: m for m in rnd.matches.all()}
        rows.append((rnd, [by_court.get(c.pk) for c in courts]))
    return courts, rows
