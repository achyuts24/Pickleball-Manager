from __future__ import annotations

import datetime as dt

import pytest

from accounts.models import User
from leagues import services
from leagues.models import Competition, Division, EventType, Registration, Team

pytestmark = pytest.mark.django_db
RegStatus = Registration.Status


# --- Seeds ------------------------------------------------------------------------------


def test_seed_migration_created_divisions_and_event_types() -> None:
    assert list(Division.objects.values_list("name", flat=True)) == ["Beginner", "Intermediate", "Advanced"]
    assert list(EventType.objects.values_list("slug", flat=True)) == [
        "mixed-doubles",
        "mens-doubles",
        "womens-doubles",
    ]
    assert set(EventType.objects.values_list("team_size", flat=True)) == {2}


# --- Game counts & split ----------------------------------------------------------------


@pytest.mark.parametrize(
    "mode,custom,expected",
    [("SINGLE", None, 6), ("DOUBLE", None, 12), ("CUSTOM", 16, 16)],
)
def test_expected_total_games_four_teams(make_competition, mode, custom, expected) -> None:  # type: ignore[no-untyped-def]
    comp = make_competition(rr_mode=mode, custom_total_games=custom)
    assert services.expected_total_games(comp) == expected


def test_full_round_robin_games() -> None:
    assert services.full_round_robin_games(4) == 6
    assert services.full_round_robin_games(5) == 10
    assert services.full_round_robin_games(1) == 0


@pytest.mark.parametrize(
    "total,n,expected",
    [(16, 4, [4, 4, 4, 4]), (16, 3, [6, 5, 5]), (5, 4, [2, 1, 1, 1]), (0, 2, [0, 0]), (7, 0, [])],
)
def test_suggest_split(total, n, expected) -> None:  # type: ignore[no-untyped-def]
    assert services.suggest_split(total, n) == expected
    assert sum(services.suggest_split(total, n)) == (total if n else 0)


# --- Sessions & courts -------------------------------------------------------------------


def test_plan_weekly_sessions() -> None:
    start = dt.date(2027, 1, 6)
    specs = services.plan_session_dates("WEEKLY", start, dt.date(2027, 1, 27))
    assert [s.date for s in specs] == [start + dt.timedelta(weeks=i) for i in range(4)]
    assert [s.name for s in specs] == ["Week 1", "Week 2", "Week 3", "Week 4"]


def test_plan_one_day_multiple_sessions() -> None:
    d = dt.date(2027, 3, 1)
    specs = services.plan_session_dates("ONE_DAY", d, d, sessions_per_day=2)
    assert len(specs) == 2 and all(s.date == d for s in specs)


def test_sync_sessions_and_courts_keeps_edits(make_competition) -> None:  # type: ignore[no-untyped-def]
    comp = make_competition()
    services.sync_courts(comp, ["Court 1", "Court 2"])
    start = dt.date(2027, 1, 6)
    specs = services.plan_session_dates("WEEKLY", start, start + dt.timedelta(weeks=3))
    sessions = services.sync_sessions(comp, specs, dt.time(18), None)
    assert len(sessions) == 4
    assert all(s.courts.count() == 2 for s in sessions)
    sessions[0].planned_games = 5
    sessions[0].save()
    # shrink to 3 weeks: week 1 edit is kept, week 4 removed
    services.sync_sessions(comp, specs[:3], dt.time(18), None)
    assert comp.sessions.count() == 3
    assert comp.sessions.get(number=1).planned_games == 5
    # adding a court adds it to every session
    services.sync_courts(comp, ["Court 1", "Court 2", "Court 3"])
    assert all(s.courts.count() == 3 for s in comp.sessions.all())


def test_sync_sessions_locked_after_scheduling(make_competition) -> None:  # type: ignore[no-untyped-def]
    comp = make_competition(status=Competition.Status.SCHEDULED)
    with pytest.raises(services.ServiceError):
        services.sync_sessions(comp, [], dt.time(9), None)


# --- Status ------------------------------------------------------------------------------


def test_open_registration_requires_complete_setup(make_competition) -> None:  # type: ignore[no-untyped-def]
    comp = make_competition(status=Competition.Status.DRAFT)
    with pytest.raises(services.ServiceError, match="Finish setup"):
        services.change_status(comp, Competition.Status.REGISTRATION_OPEN)
    services.sync_courts(comp, ["Court 1"])
    specs = services.plan_session_dates("WEEKLY", comp.start_date, comp.start_date + dt.timedelta(weeks=1))
    for s, games in zip(services.sync_sessions(comp, specs, dt.time(18), None), [3, 3]):
        s.planned_games = games
        s.save()
    services.change_status(comp, Competition.Status.REGISTRATION_OPEN)  # 6 == single RR of 4 teams
    assert comp.status == Competition.Status.REGISTRATION_OPEN


def test_invalid_transition(make_competition) -> None:  # type: ignore[no-untyped-def]
    comp = make_competition(status=Competition.Status.DRAFT)
    with pytest.raises(services.ServiceError):
        services.change_status(comp, Competition.Status.COMPLETED)


def test_duplicate_competition(make_competition, organizer) -> None:  # type: ignore[no-untyped-def]
    comp = make_competition(event="mens-doubles")
    services.sync_courts(comp, ["A", "B"])
    services.sync_sessions(comp, services.plan_session_dates("ONE_DAY", comp.start_date, comp.start_date), dt.time(9), None)
    copy = services.duplicate_competition(comp, organizer)
    assert copy.pk != comp.pk and copy.slug != comp.slug
    assert copy.status == Competition.Status.DRAFT
    assert copy.courts.count() == 2 and copy.sessions.get().courts.count() == 2
    assert organizer in copy.admins.all()


# --- Co-admins ---------------------------------------------------------------------------


def test_co_admin_must_be_organizer(make_competition, make_user) -> None:  # type: ignore[no-untyped-def]
    comp = make_competition()
    with pytest.raises(services.ServiceError, match="isn't an organizer"):
        services.add_co_admin(comp, make_user())


def test_cannot_remove_last_admin(make_competition, organizer) -> None:  # type: ignore[no-untyped-def]
    comp = make_competition()
    with pytest.raises(services.ServiceError):
        services.remove_co_admin(comp, organizer)


# --- Eligibility -------------------------------------------------------------------------


def test_skill_level_must_match_division(make_competition, make_user) -> None:  # type: ignore[no-untyped-def]
    comp = make_competition(division="advanced")
    assert services.player_problems(make_user(skill_level="ADVANCED"), comp) == []
    assert "division" in services.player_problems(make_user(skill_level="BEGINNER"), comp)[0]


def test_mixed_doubles_needs_one_man_one_woman(make_competition, make_user) -> None:  # type: ignore[no-untyped-def]
    comp = make_competition(event="mixed-doubles")
    m, f, m2 = make_user(gender="M"), make_user(gender="F"), make_user(gender="M")
    assert services.pair_problems(m, f, comp) == []
    assert services.pair_problems(m, m2, comp)
    assert services.pair_problems(m, m, comp) == ["A player can't partner themselves."]


def test_gender_doubles_rules(make_competition, make_user) -> None:  # type: ignore[no-untyped-def]
    mens = make_competition(event="mens-doubles", name="Mens")
    womens = make_competition(event="womens-doubles", name="Womens")
    m, f = make_user(gender="M"), make_user(gender="F")
    assert services.player_problems(m, mens) == []
    assert services.player_problems(f, mens)
    assert services.player_problems(f, womens) == []
    assert services.player_problems(m, womens)


def test_other_gender_needs_organizer_override(make_competition, make_user) -> None:  # type: ignore[no-untyped-def]
    x = make_user(gender="X")
    assert services.player_problems(x, make_competition(event="mixed-doubles", name="M"))


# --- Registration flow --------------------------------------------------------------------


def test_pair_registration_invite_accept_approve_creates_team(make_competition, make_user) -> None:  # type: ignore[no-untyped-def]
    comp = make_competition()
    m, f = make_user(gender="M"), make_user(gender="F")
    reg = services.register(comp, m, partner=f, desired_games=10)
    invite = Registration.objects.get(competition=comp, player=f)
    assert invite.is_pending_invitation and invite.invited_by == m

    with pytest.raises(services.ServiceError, match="hasn't accepted"):
        services.approve_registration(reg)

    services.respond_to_invitation(invite, accept=True, desired_games=8)
    reg.refresh_from_db()
    team = services.approve_registration(reg)
    assert isinstance(team, Team)
    assert set(team.members.all()) == {m, f}
    assert set(Registration.objects.filter(competition=comp).values_list("status", flat=True)) == {RegStatus.APPROVED}


def test_declined_invitation_puts_inviter_in_partner_pool(make_competition, make_user) -> None:  # type: ignore[no-untyped-def]
    comp = make_competition()
    m, f = make_user(gender="M"), make_user(gender="F")
    reg = services.register(comp, m, partner=f)
    services.respond_to_invitation(Registration.objects.get(player=f), accept=False)
    reg.refresh_from_db()
    assert reg.partner is None and reg.needs_partner
    assert not Registration.objects.filter(player=f).exists()


def test_register_blocked_when_closed_or_ineligible_or_duplicate(make_competition, make_user) -> None:  # type: ignore[no-untyped-def]
    closed = make_competition(status=Competition.Status.DRAFT, name="Closed")
    with pytest.raises(services.ServiceError, match="isn't open"):
        services.register(closed, make_user(), needs_partner=True)

    comp = make_competition()
    with pytest.raises(services.ServiceError, match="division"):
        services.register(comp, make_user(skill_level="BEGINNER"), needs_partner=True)

    p = make_user()
    services.register(comp, p, needs_partner=True)
    with pytest.raises(services.ServiceError, match="already registered"):
        services.register(comp, p, needs_partner=True)


def test_registration_window_dates(make_competition) -> None:  # type: ignore[no-untyped-def]
    comp = make_competition()
    assert services.registration_is_open(comp)
    assert not services.registration_is_open(comp, today=comp.registration_closes + dt.timedelta(days=1))
    assert not services.registration_is_open(comp, today=comp.registration_opens - dt.timedelta(days=1))


def test_organizer_override_registers_ineligible_pair(make_competition, make_user, organizer) -> None:  # type: ignore[no-untyped-def]
    comp = make_competition(status=Competition.Status.DRAFT)  # organizers can add even when closed
    a, b = make_user(gender="M", skill_level="BEGINNER"), make_user(gender="M")
    reg = services.register(comp, a, partner=b, override_by=organizer)
    assert reg.eligibility_override and reg.override_by == organizer
    assert reg.partner_confirmed  # organizer-added pairs are pre-confirmed
    assert services.approve_registration(reg) is not None


def test_pair_players_and_unpair(make_competition, make_user) -> None:  # type: ignore[no-untyped-def]
    comp = make_competition()
    m, f = make_user(gender="M"), make_user(gender="F")
    rm = services.register(comp, m, needs_partner=True)
    rf = services.register(comp, f, needs_partner=True)
    assert {r.pk for r in services.unpaired_registrations(comp)} == {rm.pk, rf.pk}
    team = services.pair_players(comp, rm, rf)
    rm.refresh_from_db()
    assert rm.team == team and rm.partner == f and rm.status == RegStatus.APPROVED
    services.unpair_team(team)
    rm.refresh_from_db()
    assert rm.team is None and rm.needs_partner and not Team.objects.filter(pk=team.pk).exists()


def test_pair_players_rejects_bad_mixed_pair(make_competition, make_user) -> None:  # type: ignore[no-untyped-def]
    comp = make_competition()
    r1 = services.register(comp, make_user(gender="M"), needs_partner=True)
    r2 = services.register(comp, make_user(gender="M"), needs_partner=True)
    with pytest.raises(services.ServiceError, match="one man and one woman"):
        services.pair_players(comp, r1, r2)


def test_capacity_waitlists_new_registrations(make_competition, make_user, organizer) -> None:  # type: ignore[no-untyped-def]
    comp = make_competition(capacity=2)
    for _ in range(2):  # two full teams
        reg = services.register(comp, make_user(gender="M"), partner=make_user(gender="F"), override_by=organizer)
        services.approve_registration(reg)
    late = services.register(comp, make_user(gender="M"), partner=make_user(gender="F"), override_by=organizer)
    assert late.status == RegStatus.WAITLIST
    with pytest.raises(services.ServiceError, match="full"):
        services.approve_registration(late)


def test_withdraw_frees_partner(make_competition, make_user) -> None:  # type: ignore[no-untyped-def]
    comp = make_competition()
    m, f = make_user(gender="M"), make_user(gender="F")
    reg = services.register(comp, m, partner=f)
    services.respond_to_invitation(Registration.objects.get(player=f), accept=True)
    services.approve_registration(reg)
    reg.refresh_from_db()
    services.withdraw(reg)
    reg.refresh_from_db()
    other = Registration.objects.get(player=f)
    assert reg.status == RegStatus.WITHDRAWN
    assert other.needs_partner and other.partner is None and other.team is None
    assert comp.teams.count() == 0
    # withdrawn player can register again
    again = services.register(comp, m, needs_partner=True)
    assert again.pk == reg.pk and again.status == RegStatus.PENDING


def test_player_with_withdrawn_status_counts_as_not_registered(make_competition, make_user) -> None:  # type: ignore[no-untyped-def]
    comp = make_competition()
    p = make_user()
    reg = services.register(comp, p, needs_partner=True)
    services.withdraw(reg)
    assert services.active_registration(comp, p) is None


def test_user_skill_default(make_user) -> None:  # type: ignore[no-untyped-def]
    assert make_user().skill_level == User.SkillLevel.INTERMEDIATE
