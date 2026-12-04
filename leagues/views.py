from __future__ import annotations

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.db.models import Count, Prefetch, Q
from django.http import HttpRequest, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.http import require_http_methods, require_POST

from accounts.decorators import organizer_required
from accounts.models import User

from . import services
from .forms import (
    AddCoAdminForm,
    CompetitionBasicsForm,
    CourtsForm,
    DatesGamesForm,
    InvitationResponseForm,
    OrganizerAddRegistrationForm,
    PairPlayersForm,
    RegistrationForm,
    SessionFormSet,
    SkillLevelForm,
    TeamRenameForm,
)
from .models import Competition, Registration, Team, TeamMembership

RegStatus = Registration.Status
WIZARD_STEPS = [
    ("basics", "Basics"),
    ("dates", "Dates & games"),
    ("courts", "Courts"),
    ("sessions", "Sessions"),
]


def get_admin_competition(request: HttpRequest, pk: int) -> Competition:
    """Object-level check: only this competition's admins (or superusers) may manage it."""
    comp = get_object_or_404(Competition.objects.select_related("division", "event_type"), pk=pk)
    if not comp.is_admin(request.user):  # type: ignore[arg-type]
        raise PermissionDenied("You're not an admin of this competition.")
    return comp


def _wizard_ctx(comp: Competition | None, step: str, **extra: object) -> dict[str, object]:
    return {"competition": comp, "steps": WIZARD_STEPS, "current_step": step, **extra}


AI_DRAFT_KEY = "ai_draft"


def _ai_draft(request: HttpRequest, comp: Competition | None) -> dict | None:
    """AI suggestions for this wizard run (session only). They become initial values, never saved data."""
    draft = request.session.get(AI_DRAFT_KEY)
    if not draft:
        return None
    if comp is None:
        return draft if draft.get("competition_id") is None else None
    return draft if draft.get("competition_id") == comp.pk else None


# =====================================================================================
# Organizer: dashboard & wizard
# =====================================================================================


@login_required
@organizer_required
def dashboard(request: HttpRequest) -> HttpResponse:
    comps = (
        Competition.objects.filter(admins=request.user)
        .select_related("division", "event_type")
        .annotate(
            n_teams=Count("teams", distinct=True),
            n_pending=Count("registrations", filter=Q(registrations__status=RegStatus.PENDING), distinct=True),
        )
        .order_by("-created_at")
    )
    return render(request, "leagues/organizer/dashboard.html", {"competitions": comps})


@login_required
@organizer_required
@require_http_methods(["GET", "POST"])
def wizard_basics(request: HttpRequest, pk: int | None = None) -> HttpResponse:
    comp = get_admin_competition(request, pk) if pk else None
    draft = _ai_draft(request, comp) if comp is None else None
    form = CompetitionBasicsForm(request.POST or None, instance=comp, initial=(draft or {}).get("basics"))
    if request.method == "POST" and form.is_valid():
        with transaction.atomic():
            is_new = comp is None
            comp = form.save(commit=False)
            if is_new:
                comp.created_by = request.user
            comp.save()
            if is_new:
                comp.admins.add(request.user)
        if is_new and draft:
            request.session[AI_DRAFT_KEY] = {**draft, "competition_id": comp.pk}
        messages.success(request, "Basics saved." if not is_new else f"Created “{comp.name}” as a draft.")
        return redirect("leagues:wizard_dates", pk=comp.pk)
    return render(
        request, "leagues/organizer/wizard_basics.html", _wizard_ctx(comp, "basics", form=form, ai_draft=draft)
    )


def _setup_locked(request: HttpRequest, comp: Competition) -> HttpResponse | None:
    if comp.is_editable_setup:
        return None
    messages.error(request, "Dates, courts and sessions are locked once the schedule is generated.")
    return redirect("leagues:manage", pk=comp.pk)


@login_required
@organizer_required
@require_http_methods(["GET", "POST"])
def wizard_dates(request: HttpRequest, pk: int) -> HttpResponse:
    comp = get_admin_competition(request, pk)
    if locked := _setup_locked(request, comp):
        return locked
    draft = _ai_draft(request, comp)
    initial = (draft or {}).get("dates") if not comp.sessions.exists() else None
    form = DatesGamesForm(request.POST or None, instance=comp, initial=initial)
    if request.method == "POST" and form.is_valid():
        with transaction.atomic():
            comp = form.save()
            services.sync_sessions(
                comp,
                form.session_specs(),
                form.cleaned_data["session_start_time"],
                form.cleaned_data.get("session_end_time"),
            )
        messages.success(request, f"Dates saved: {comp.sessions.count()} session(s), "
                                  f"{services.expected_total_games(comp)} games in total.")
        return redirect("leagues:wizard_courts", pk=comp.pk)
    return render(
        request,
        "leagues/organizer/wizard_dates.html",
        _wizard_ctx(comp, "dates", form=form, ai_draft=draft if initial else None,
                    full_rr=services.full_round_robin_games(comp.capacity)),
    )


@login_required
@organizer_required
@require_http_methods(["GET", "POST"])
def wizard_courts(request: HttpRequest, pk: int) -> HttpResponse:
    comp = get_admin_competition(request, pk)
    if locked := _setup_locked(request, comp):
        return locked
    existing = list(comp.courts.values_list("name", flat=True))
    draft = _ai_draft(request, comp)
    n_courts = (draft or {}).get("courts") or 4
    initial = "\n".join(existing) or "\n".join(f"Court {i}" for i in range(1, n_courts + 1))
    form = CourtsForm(request.POST or None, initial={"courts": initial})
    if request.method == "POST" and form.is_valid():
        services.sync_courts(comp, form.cleaned_data["courts"])
        messages.success(request, f"{len(form.cleaned_data['courts'])} court(s) saved.")
        return redirect("leagues:wizard_sessions", pk=comp.pk)
    return render(request, "leagues/organizer/wizard_courts.html", _wizard_ctx(comp, "courts", form=form))


@login_required
@organizer_required
@require_http_methods(["GET", "POST"])
def wizard_sessions(request: HttpRequest, pk: int) -> HttpResponse:
    comp = get_admin_competition(request, pk)
    if locked := _setup_locked(request, comp):
        return locked
    if not comp.sessions.exists():
        messages.error(request, "Set the dates first.")
        return redirect("leagues:wizard_dates", pk=comp.pk)
    total = services.expected_total_games(comp)

    if request.method == "POST" and "suggest_split" in request.POST:
        # Re-render with an even split filled in; nothing is saved.
        data = request.POST.copy()
        n = int(data.get("form-TOTAL_FORMS", 0))
        for i, games in enumerate(services.suggest_split(total, n)):
            data[f"form-{i}-planned_games"] = str(games)
        formset = SessionFormSet(data, competition=comp)
        messages.info(request, "Suggested an even split. Adjust any session, then Save.")
    elif request.method == "POST":
        formset = SessionFormSet(request.POST, competition=comp)
        if formset.is_valid():
            formset.save()
            if _ai_draft(request, comp):
                request.session.pop(AI_DRAFT_KEY, None)
            messages.success(request, "Sessions saved. Setup is complete.")
            return redirect("leagues:manage", pk=comp.pk)
    else:
        formset = SessionFormSet(competition=comp)
        games = ((_ai_draft(request, comp) or {}).get("session_games")) or []
        forms_ = formset.forms
        if games and len(games) == len(forms_) and all(not f.instance.planned_games for f in forms_):
            for f, g in zip(forms_, games):
                f.initial["planned_games"] = g
            messages.info(request, f"Games per session suggested by the AI: {'/'.join(map(str, games))}. Review, then Save.")
    return render(
        request,
        "leagues/organizer/wizard_sessions.html",
        _wizard_ctx(comp, "sessions", formset=formset, total=total),
    )


# =====================================================================================
# Organizer: manage page, status, duplicate, co-admins
# =====================================================================================


@login_required
@organizer_required
def manage(request: HttpRequest, pk: int) -> HttpResponse:
    comp = get_admin_competition(request, pk)
    sessions = comp.sessions.prefetch_related("courts")
    ctx = {
        "competition": comp,
        "sessions": sessions,
        "courts": comp.courts.all(),
        "admins": comp.admins.all(),
        "total_games": services.expected_total_games(comp),
        "planned_games": sum(s.planned_games for s in sessions),
        "setup_problems": services.setup_problems(comp),
        "transitions": [
            (s, Competition.Status(s).label) for s in services.MANUAL_TRANSITIONS.get(comp.status, set())
        ],
        "teams_formed": comp.teams.count(),
        "reg_counts": dict(
            comp.registrations.values_list("status").annotate(n=Count("id")).values_list("status", "n")
        ),
        "add_admin_form": AddCoAdminForm(competition=comp),
    }
    return render(request, "leagues/organizer/manage.html", ctx)


@login_required
@organizer_required
@require_POST
def change_status(request: HttpRequest, pk: int) -> HttpResponse:
    comp = get_admin_competition(request, pk)
    try:
        services.change_status(comp, request.POST.get("status", ""))
        messages.success(request, f"Status is now {comp.get_status_display()}.")
    except services.ServiceError as exc:
        messages.error(request, str(exc))
    return redirect("leagues:manage", pk=comp.pk)


@login_required
@organizer_required
@require_POST
def duplicate(request: HttpRequest, pk: int) -> HttpResponse:
    comp = get_admin_competition(request, pk)
    copy = services.duplicate_competition(comp, request.user)  # type: ignore[arg-type]
    messages.success(request, f"Duplicated as “{copy.name}”. Review the basics (e.g. change the event type).")
    return redirect("leagues:wizard_basics_edit", pk=copy.pk)


@login_required
@organizer_required
@require_POST
def add_admin(request: HttpRequest, pk: int) -> HttpResponse:
    comp = get_admin_competition(request, pk)
    form = AddCoAdminForm(request.POST, competition=comp)
    if form.is_valid():
        try:
            services.add_co_admin(comp, form.cleaned_data["user"])
            messages.success(request, f"{form.cleaned_data['user']} is now a co-admin.")
        except services.ServiceError as exc:
            messages.error(request, str(exc))
    else:
        messages.error(request, "Choose an organizer to add.")
    return redirect("leagues:manage", pk=comp.pk)


@login_required
@organizer_required
@require_POST
def remove_admin(request: HttpRequest, pk: int, user_id: int) -> HttpResponse:
    comp = get_admin_competition(request, pk)
    user = get_object_or_404(User, pk=user_id)
    try:
        services.remove_co_admin(comp, user)
        messages.success(request, f"Removed {user} as an admin.")
    except services.ServiceError as exc:
        messages.error(request, str(exc))
        return redirect("leagues:manage", pk=comp.pk)
    if user == request.user and not request.user.is_superuser:
        return redirect("leagues:dashboard")
    return redirect("leagues:manage", pk=comp.pk)


# =====================================================================================
# Organizer: registrations & teams
# =====================================================================================


@login_required
@organizer_required
def registrations(request: HttpRequest, pk: int) -> HttpResponse:
    comp = get_admin_competition(request, pk)
    regs = comp.registrations.select_related("player", "partner", "team", "invited_by").order_by(
        "status", "created_at"
    )
    teams = comp.teams.prefetch_related(
        Prefetch("memberships", queryset=TeamMembership.objects.select_related("player"))
    )
    return render(
        request,
        "leagues/organizer/registrations.html",
        {
            "competition": comp,
            "registrations": regs,
            "teams": teams,
            "teams_formed": comp.teams.count(),
            "add_form": OrganizerAddRegistrationForm(competition=comp),
            "pair_form": PairPlayersForm(competition=comp),
        },
    )


@login_required
@organizer_required
@require_POST
def registration_action(request: HttpRequest, pk: int, reg_id: int, action: str) -> HttpResponse:
    comp = get_admin_competition(request, pk)
    reg = get_object_or_404(Registration.objects.select_related("player", "partner"), pk=reg_id, competition=comp)
    try:
        if action == "approve":
            team = services.approve_registration(reg)
            messages.success(request, f"Approved team {team}." if team else f"Approved {reg.player}.")
        elif action == "waitlist":
            services.set_waitlist(reg)
            messages.success(request, f"{reg.player} moved to the waitlist.")
        elif action == "remove":
            services.withdraw(reg)
            messages.success(request, f"{reg.player} was removed from the competition.")
        else:
            raise services.ServiceError("Unknown action.")
    except services.ServiceError as exc:
        messages.error(request, str(exc))
    return redirect("leagues:registrations", pk=comp.pk)


@login_required
@organizer_required
@require_POST
def registration_add(request: HttpRequest, pk: int) -> HttpResponse:
    comp = get_admin_competition(request, pk)
    form = OrganizerAddRegistrationForm(request.POST, competition=comp)
    if form.is_valid():
        d = form.cleaned_data
        try:
            services.register(
                comp,
                d["player_email"],
                partner=d.get("partner_email"),
                needs_partner=not d.get("partner_email"),
                desired_games=d.get("desired_games"),
                override_by=request.user,  # type: ignore[arg-type]
            )
            messages.success(request, f"Added {d['player_email']}. Approve the registration to confirm.")
        except services.ServiceError as exc:
            messages.error(request, str(exc))
    else:
        for errors in form.errors.values():
            for e in errors:
                messages.error(request, e)
    return redirect("leagues:registrations", pk=comp.pk)


@login_required
@organizer_required
@require_POST
def pair(request: HttpRequest, pk: int) -> HttpResponse:
    comp = get_admin_competition(request, pk)
    form = PairPlayersForm(request.POST, competition=comp)
    if form.is_valid():
        d = form.cleaned_data
        try:
            team = services.pair_players(comp, d["player_a"], d["player_b"], override=d["override_eligibility"])
            messages.success(request, f"Paired {team}.")
        except services.ServiceError as exc:
            messages.error(request, str(exc))
    else:
        for errors in form.errors.values():
            for e in errors:
                messages.error(request, e)
    return redirect("leagues:registrations", pk=comp.pk)


@login_required
@organizer_required
@require_POST
def team_rename(request: HttpRequest, pk: int, team_id: int) -> HttpResponse:
    comp = get_admin_competition(request, pk)
    team = get_object_or_404(Team, pk=team_id, competition=comp)
    form = TeamRenameForm(request.POST)
    if form.is_valid():
        name = form.cleaned_data["name"]
        if comp.teams.filter(name=name).exclude(pk=team.pk).exists():
            messages.error(request, "Another team already has that name.")
        else:
            team.name = name
            team.save(update_fields=["name"])
            messages.success(request, f"Renamed to {name}.")
    return redirect("leagues:registrations", pk=comp.pk)


@login_required
@organizer_required
@require_POST
def team_unpair(request: HttpRequest, pk: int, team_id: int) -> HttpResponse:
    comp = get_admin_competition(request, pk)
    if not comp.is_editable_setup:
        messages.error(request, "Teams can't be split after the schedule is generated.")
        return redirect("leagues:registrations", pk=comp.pk)
    team = get_object_or_404(Team, pk=team_id, competition=comp)
    services.unpair_team(team)
    messages.success(request, f"Split {team.name}; both players are back in the “need a partner” pool.")
    return redirect("leagues:registrations", pk=comp.pk)


@login_required
@organizer_required
@require_http_methods(["GET", "POST"])
def player_skill(request: HttpRequest, user_id: int) -> HttpResponse:
    """Organizers (only) can change a player's skill level."""
    player = get_object_or_404(User, pk=user_id)
    form = SkillLevelForm(request.POST or None, instance=player)
    if request.method == "POST" and form.is_valid():
        form.save()
        messages.success(request, f"{player}'s skill level is now {player.get_skill_level_display()}.")
        next_url = request.POST.get("next", "")
        if next_url and url_has_allowed_host_and_scheme(next_url, {request.get_host()}, request.is_secure()):
            return redirect(next_url)
        return redirect("leagues:dashboard")
    return render(
        request, "leagues/organizer/player_skill.html", {"form": form, "player": player, "next": request.GET.get("next", "")}
    )


# =====================================================================================
# Player: browse, register, invitations, withdraw
# =====================================================================================


@login_required
def competition_list(request: HttpRequest) -> HttpResponse:
    comps = (
        Competition.objects.exclude(status=Competition.Status.DRAFT)
        .select_related("division", "event_type")
        .order_by("start_date")
    )
    mine = set(
        Registration.objects.filter(player=request.user)
        .exclude(status=RegStatus.WITHDRAWN)
        .values_list("competition_id", flat=True)
    )
    return render(request, "leagues/competition_list.html", {"competitions": comps, "mine": mine})


@login_required
def competition_detail(request: HttpRequest, slug: str) -> HttpResponse:
    comp = get_object_or_404(Competition.objects.select_related("division", "event_type"), slug=slug)
    is_admin = comp.is_admin(request.user)  # type: ignore[arg-type]
    if comp.status == Competition.Status.DRAFT and not is_admin:
        raise PermissionDenied("This competition isn't published yet.")
    my_reg = (
        Registration.objects.filter(competition=comp, player=request.user)
        .select_related("partner", "team", "invited_by")
        .first()
    )
    if my_reg and my_reg.status == RegStatus.WITHDRAWN:
        my_reg = None
    ctx = {
        "competition": comp,
        "sessions": comp.sessions.prefetch_related("courts"),
        "my_reg": my_reg,
        "is_admin": is_admin,
        "reg_open": services.registration_is_open(comp),
        "is_full": services.is_full(comp),
        "eligibility_problems": services.player_problems(request.user, comp),  # type: ignore[arg-type]
        "invite_form": InvitationResponseForm(),
        "total_games": services.expected_total_games(comp),
    }
    return render(request, "leagues/competition_detail.html", ctx)


@login_required
@require_http_methods(["GET", "POST"])
def register(request: HttpRequest, slug: str) -> HttpResponse:
    comp = get_object_or_404(Competition.objects.select_related("division", "event_type"), slug=slug)
    if not services.registration_is_open(comp):
        messages.error(request, "Registration for this competition isn't open.")
        return redirect(comp)
    form = RegistrationForm(request.POST or None, competition=comp, player=request.user)
    if request.method == "POST" and form.is_valid():
        d = form.cleaned_data
        try:
            reg = services.register(
                comp,
                request.user,  # type: ignore[arg-type]
                partner=d.get("partner"),
                needs_partner=d.get("mode") == "NEED",
                desired_games=d.get("desired_games"),
            )
        except services.ServiceError as exc:
            messages.error(request, str(exc))
        else:
            if reg.status == RegStatus.WAITLIST:
                messages.warning(request, "The competition is full, so you're on the waitlist.")
            elif reg.partner:
                messages.success(request, f"Registered! {reg.partner} needs to accept your partner invitation.")
            else:
                messages.success(request, "Registered! The organizer will review your registration.")
            return redirect(comp)
    return render(request, "leagues/register.html", {"competition": comp, "form": form})


@login_required
@require_POST
def respond_invitation(request: HttpRequest, slug: str) -> HttpResponse:
    comp = get_object_or_404(Competition, slug=slug)
    reg = get_object_or_404(Registration, competition=comp, player=request.user)
    form = InvitationResponseForm(request.POST)
    accept = request.POST.get("response") == "accept"
    if form.is_valid():
        try:
            services.respond_to_invitation(reg, accept, form.cleaned_data.get("desired_games"))
            messages.success(request, "You're registered as a team!" if accept else "Invitation declined.")
        except services.ServiceError as exc:
            messages.error(request, str(exc))
    return redirect(comp if accept else reverse("leagues:list"))


@login_required
@require_POST
def withdraw(request: HttpRequest, slug: str) -> HttpResponse:
    comp = get_object_or_404(Competition, slug=slug)
    reg = get_object_or_404(Registration, competition=comp, player=request.user)
    try:
        services.withdraw(reg)
        messages.success(request, "You've withdrawn from this competition.")
    except services.ServiceError as exc:
        messages.error(request, str(exc))
    return redirect(comp)
