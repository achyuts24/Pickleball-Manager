"""Business logic for competitions and registration.

Views call these functions; they never handle requests or templates, so they're easy to test.
A rule that's broken raises ServiceError with a message we can show the user.
"""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass

from django.db import transaction
from django.db.models import Q

from accounts.models import User

from .models import Competition, Court, EventType, Registration, Session, Team, TeamMembership

Status = Competition.Status
RegStatus = Registration.Status


class ServiceError(Exception):
    """A business-rule violation with a user-facing message."""


# --- Game counts ---------------------------------------------------------------------


def full_round_robin_games(teams: int) -> int:
    """Games needed for every pair of teams to meet once: n * (n - 1) / 2."""
    if teams < 2:
        return 0
    return teams * (teams - 1) // 2


def expected_total_games(comp: Competition) -> int:
    """Total games implied by the round-robin setting and the number of teams (capacity)."""
    if comp.rr_mode == Competition.RoundRobinMode.CUSTOM:
        return comp.custom_total_games or 0
    single = full_round_robin_games(comp.capacity)
    if comp.rr_mode == Competition.RoundRobinMode.DOUBLE:
        return single * 2
    return single


def suggest_split(total: int, sessions: int) -> list[int]:
    """Divide games as evenly as possible; earlier sessions get the extras. 16 over 3 -> [6, 5, 5]."""
    if sessions <= 0:
        return []
    base, extra = divmod(max(total, 0), sessions)
    return [base + 1 if i < extra else base for i in range(sessions)]


# --- Sessions and courts ----------------------------------------------------------------


@dataclass
class SessionSpec:
    date: dt.date
    name: str


def plan_session_dates(
    timeframe: str,
    start_date: dt.date,
    end_date: dt.date,
    custom_dates: list[dt.date] | None = None,
    sessions_per_day: int = 1,
) -> list[SessionSpec]:
    """Turn the wizard's timeframe choice into a list of sessions (date + name)."""
    if timeframe == "ONE_DAY":
        if sessions_per_day <= 1:
            return [SessionSpec(start_date, "Main draw")]
        return [SessionSpec(start_date, f"Session {i}") for i in range(1, sessions_per_day + 1)]

    if timeframe == "WEEKLY":
        specs = []
        day, week = start_date, 1
        while day <= end_date:
            specs.append(SessionSpec(day, f"Week {week}"))
            day += dt.timedelta(days=7)
            week += 1
        return specs

    # CUSTOM: one session per date the organizer typed in
    dates = sorted(set(custom_dates or []))
    return [SessionSpec(d, f"Day {i}") for i, d in enumerate(dates, start=1)]


@transaction.atomic
def sync_sessions(
    comp: Competition, specs: list[SessionSpec], start_time: dt.time, end_time: dt.time | None
) -> list[Session]:
    """Make the competition's sessions match `specs`. Existing sessions keep their game counts."""
    if not comp.is_editable_setup:
        raise ServiceError("Sessions can't be changed after the schedule is generated.")
    existing = {s.number: s for s in comp.sessions.all()}
    all_courts = list(comp.courts.all())
    result = []
    for number, spec in enumerate(specs, start=1):
        session = existing.pop(number, None)
        if session is None:
            session = Session.objects.create(
                competition=comp, number=number, name=spec.name, date=spec.date,
                start_time=start_time, end_time=end_time,
            )
            session.courts.set(all_courts)  # new sessions can use every court
        else:
            session.date = spec.date
            session.name = spec.name
            session.save()
        result.append(session)
    # Anything left over is no longer needed (e.g. 5 weeks shortened to 4).
    for leftover in existing.values():
        leftover.delete()
    return result


@transaction.atomic
def sync_courts(comp: Competition, names: list[str]) -> list[Court]:
    """Make the competition's courts match `names`. New courts are added to every session."""
    if not comp.is_editable_setup:
        raise ServiceError("Courts can't be changed after the schedule is generated.")
    existing = {c.name: c for c in comp.courts.all()}
    courts = []
    for order, name in enumerate(names):
        court = existing.pop(name, None)
        if court is None:
            court = Court.objects.create(competition=comp, name=name, order=order)
            for session in comp.sessions.all():
                session.courts.add(court)
        else:
            court.order = order
            court.save()
        courts.append(court)
    for leftover in existing.values():
        leftover.delete()
    return courts


# --- Status --------------------------------------------------------------------------------

# Buttons the organizer can press. SCHEDULED and IN_PROGRESS are set automatically
# (when the schedule is confirmed / the first score is confirmed).
MANUAL_TRANSITIONS: dict[str, set[str]] = {
    Status.DRAFT: {Status.REGISTRATION_OPEN},
    Status.REGISTRATION_OPEN: {Status.DRAFT},
    Status.SCHEDULED: {Status.COMPLETED},
    Status.IN_PROGRESS: {Status.COMPLETED},
    Status.COMPLETED: set(),
}


def setup_problems(comp: Competition) -> list[str]:
    """What's missing before registration can open."""
    problems = []
    sessions = list(comp.sessions.prefetch_related("courts"))
    if not comp.start_date or not comp.end_date:
        problems.append("Set the competition dates.")
    if not sessions:
        problems.append("Add at least one session.")
    if not comp.courts.exists():
        problems.append("Add at least one court.")
    if any(not s.courts.all() for s in sessions):
        problems.append("Every session needs at least one court.")
    total = expected_total_games(comp)
    planned = sum(s.planned_games for s in sessions)
    if sessions and planned != total:
        problems.append(f"Games per session add up to {planned}, but the total is {total}.")
    return problems


def change_status(comp: Competition, new_status: str) -> None:
    if new_status not in MANUAL_TRANSITIONS.get(comp.status, set()):
        raise ServiceError(f"Can't move from {comp.get_status_display()} to {Status(new_status).label}.")
    if new_status == Status.REGISTRATION_OPEN:
        problems = setup_problems(comp)
        if problems:
            raise ServiceError("Finish setup first: " + " ".join(problems))
    comp.status = new_status
    comp.save()


@transaction.atomic
def duplicate_competition(comp: Competition, by: User) -> Competition:
    """Copy settings, courts and sessions (not registrations) into a new draft."""
    copy = Competition.objects.get(pk=comp.pk)
    copy.pk = None  # saving with no primary key inserts a new row
    copy.slug = ""
    copy.name = f"Copy of {comp.name}"[:120]
    copy.status = Status.DRAFT
    copy.created_by = by
    copy.save()
    copy.admins.set([*comp.admins.all(), by])

    new_courts = {}
    for court in comp.courts.all():
        new_courts[court.pk] = Court.objects.create(competition=copy, name=court.name, order=court.order)
    for s in comp.sessions.prefetch_related("courts"):
        new = Session.objects.create(
            competition=copy, number=s.number, name=s.name, date=s.date,
            start_time=s.start_time, end_time=s.end_time, planned_games=s.planned_games,
        )
        new.courts.set([new_courts[c.pk] for c in s.courts.all()])
    return copy


# --- Co-admins --------------------------------------------------------------------------------


def add_co_admin(comp: Competition, user: User) -> None:
    if not user.is_organizer:
        raise ServiceError(f"{user} isn't an organizer. Ask a site admin to add them to the Organizer group.")
    comp.admins.add(user)


def remove_co_admin(comp: Competition, user: User) -> None:
    if comp.admins.count() <= 1 and comp.admins.filter(pk=user.pk).exists():
        raise ServiceError("A competition needs at least one admin.")
    comp.admins.remove(user)


# --- Eligibility -------------------------------------------------------------------------------

Gender = User.Gender
Rule = EventType.GenderRule


def player_problems(user: User, comp: Competition) -> list[str]:
    """Reasons `user` can't play in `comp` (an empty list means they're eligible)."""
    problems = []
    if user.skill_level != comp.division.skill_level:
        problems.append(f"{user} is {user.get_skill_level_display()}, but this is the {comp.division} division.")
    rule = comp.event_type.gender_rule
    if rule == Rule.MEN and user.gender != Gender.MALE:
        problems.append(f"{comp.event_type} is for men only.")
    elif rule == Rule.WOMEN and user.gender != Gender.FEMALE:
        problems.append(f"{comp.event_type} is for women only.")
    elif rule == Rule.MIXED and user.gender not in (Gender.MALE, Gender.FEMALE):
        problems.append(f"{comp.event_type} needs one man and one woman per team.")
    return problems


def pair_problems(a: User, b: User, comp: Competition) -> list[str]:
    """Reasons `a` and `b` can't be a team in `comp`."""
    if a.pk == b.pk:
        return ["A player can't partner themselves."]
    problems = player_problems(a, comp)
    for p in player_problems(b, comp):
        if p not in problems:
            problems.append(p)
    if comp.event_type.gender_rule == Rule.MIXED and {a.gender, b.gender} != {Gender.MALE, Gender.FEMALE}:
        problems.append("Mixed doubles teams need one man and one woman.")
    return problems


# --- Registration -------------------------------------------------------------------------------


def registration_is_open(comp: Competition, today: dt.date | None = None) -> bool:
    today = today or dt.date.today()
    if comp.status != Status.REGISTRATION_OPEN:
        return False
    if comp.registration_opens and today < comp.registration_opens:
        return False
    if comp.registration_closes and today > comp.registration_closes:
        return False
    return True


def is_full(comp: Competition) -> bool:
    return comp.teams.count() >= comp.capacity


def active_registration(comp: Competition, user: User) -> Registration | None:
    """The player's registration in this competition, ignoring withdrawn ones."""
    return comp.registrations.filter(player=user).exclude(status=RegStatus.WITHDRAWN).first()


@transaction.atomic
def register(
    comp: Competition,
    player: User,
    *,
    partner: User | None = None,
    needs_partner: bool = False,
    desired_games: int | None = None,
    override_by: User | None = None,
    today: dt.date | None = None,
) -> Registration:
    """Register a player, and invite their partner if they named one.

    `override_by` is an organizer adding the player themselves: they may skip the
    registration window and the eligibility rules, and the pair counts as confirmed.
    """
    if override_by is None and not registration_is_open(comp, today):
        raise ServiceError("Registration for this competition isn't open.")
    if active_registration(comp, player):
        raise ServiceError(f"{player} is already registered.")
    if partner is None and not needs_partner:
        raise ServiceError("Choose a partner or select “I need a partner”.")
    if partner is not None and active_registration(comp, partner):
        raise ServiceError(f"{partner} is already registered for this competition.")

    problems = pair_problems(player, partner, comp) if partner else player_problems(player, comp)
    if problems and override_by is None:
        raise ServiceError(" ".join(problems))
    override = bool(problems and override_by)
    status = RegStatus.WAITLIST if is_full(comp) else RegStatus.PENDING

    # update_or_create re-uses a withdrawn registration (only one row per player per competition).
    reg, _ = Registration.objects.update_or_create(
        competition=comp, player=player,
        defaults={
            "partner": partner, "partner_confirmed": bool(partner and override_by), "invited_by": None,
            "needs_partner": needs_partner, "desired_games": desired_games, "status": status, "team": None,
            "eligibility_override": override, "override_by": override_by if override else None,
        },
    )
    if partner is not None:
        # The partner gets their own registration, waiting for them to accept the invitation.
        Registration.objects.update_or_create(
            competition=comp, player=partner,
            defaults={
                "partner": player, "partner_confirmed": bool(override_by),
                "invited_by": None if override_by else player,
                "needs_partner": False, "desired_games": None, "status": status, "team": None,
                "eligibility_override": override, "override_by": override_by if override else None,
            },
        )
    return reg


@transaction.atomic
def respond_to_invitation(reg: Registration, accept: bool, desired_games: int | None = None) -> None:
    """The invited partner accepts or declines."""
    if not reg.is_pending_invitation:
        raise ServiceError("There's no pending invitation to respond to.")
    inviter_reg = Registration.objects.get(competition=reg.competition, player=reg.partner)
    if accept:
        reg.partner_confirmed = True
        reg.desired_games = desired_games
        reg.save()
        inviter_reg.partner_confirmed = True
        inviter_reg.save()
    else:
        reg.delete()
        inviter_reg.partner = None
        inviter_reg.partner_confirmed = False
        inviter_reg.needs_partner = True
        inviter_reg.save()


def _team_name(comp: Competition, a: User, b: User) -> str:
    """'Smith / Jones', with a number added if that name is taken."""
    base = f"{a.last_name or a.first_name} / {b.last_name or b.first_name}"[:70]
    name, n = base, 2
    while comp.teams.filter(name=name).exists():
        name = f"{base} ({n})"
        n += 1
    return name


def _create_team(comp: Competition, a_reg: Registration, b_reg: Registration) -> Team:
    team = Team.objects.create(competition=comp, name=_team_name(comp, a_reg.player, b_reg.player))
    TeamMembership.objects.create(team=team, player=a_reg.player)
    TeamMembership.objects.create(team=team, player=b_reg.player)
    for mine, theirs in ((a_reg, b_reg), (b_reg, a_reg)):
        mine.team = team
        mine.partner = theirs.player
        mine.partner_confirmed = True
        mine.needs_partner = False
        mine.status = RegStatus.APPROVED
        mine.save()
    return team


@transaction.atomic
def approve_registration(reg: Registration) -> Team | None:
    """Approve a registration. For a confirmed pair this also creates their Team."""
    reg.refresh_from_db()  # make sure we see the partner's latest answer
    comp = reg.competition
    if reg.status == RegStatus.APPROVED:
        raise ServiceError(f"{reg.player} is already approved.")
    if reg.status == RegStatus.WITHDRAWN:
        raise ServiceError(f"{reg.player} has withdrawn.")

    if reg.partner_id is None:
        # Needs a partner: approved into the pool, and the organizer pairs them later.
        reg.status = RegStatus.APPROVED
        reg.save()
        return None

    if not reg.partner_confirmed:
        raise ServiceError(f"{reg.partner} hasn't accepted the partner invitation yet.")
    if is_full(comp):
        raise ServiceError("The competition is full. Waitlist this team or raise the capacity.")
    partner_reg = Registration.objects.get(competition=comp, player_id=reg.partner_id)
    return _create_team(comp, reg, partner_reg)


@transaction.atomic
def pair_players(comp: Competition, a_reg: Registration, b_reg: Registration, *, override: bool = False) -> Team:
    """The organizer pairs two players who registered as "need a partner"."""
    for r in (a_reg, b_reg):
        if r.competition_id != comp.pk:
            raise ServiceError("Both players must be registered for this competition.")
        if r.team_id is not None:
            raise ServiceError(f"{r.player} is already on a team.")
        if r.status == RegStatus.WITHDRAWN:
            raise ServiceError(f"{r.player} has withdrawn.")
    problems = pair_problems(a_reg.player, b_reg.player, comp)
    if problems and not override:
        raise ServiceError(" ".join(problems))
    if is_full(comp):
        raise ServiceError("The competition is full.")
    return _create_team(comp, a_reg, b_reg)


@transaction.atomic
def unpair_team(team: Team) -> None:
    """Split a team; both players go back to the approved "need a partner" pool."""
    team.registrations.update(team=None, partner=None, partner_confirmed=False, needs_partner=True)
    team.delete()


@transaction.atomic
def set_waitlist(reg: Registration) -> None:
    if reg.team:
        unpair_team(reg.team)
        reg.refresh_from_db()
    reg.status = RegStatus.WAITLIST
    reg.save()


@transaction.atomic
def withdraw(reg: Registration) -> None:
    """Withdraw a registration and free the partner."""
    comp = reg.competition
    if not comp.is_editable_setup:
        raise ServiceError("You can't withdraw after the schedule is set. Contact the organizer.")
    if reg.team:
        unpair_team(reg.team)
        reg.refresh_from_db()
    if reg.partner_id:
        other = comp.registrations.filter(player_id=reg.partner_id).first()
        if other is not None and other.is_pending_invitation:
            other.delete()  # they never accepted, so just remove the invitation
        elif other is not None:
            other.partner = None
            other.partner_confirmed = False
            other.needs_partner = True
            other.save()
    reg.partner = None
    reg.partner_confirmed = False
    reg.status = RegStatus.WITHDRAWN
    reg.save()


def unpaired_registrations(comp: Competition) -> list[Registration]:
    """Players without a team who can be paired by the organizer."""
    return list(
        comp.registrations.filter(team__isnull=True)
        .filter(Q(partner__isnull=True) | Q(needs_partner=True))
        .exclude(status=RegStatus.WITHDRAWN)
        .select_related("player")
    )
