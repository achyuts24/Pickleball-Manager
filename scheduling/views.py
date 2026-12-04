from __future__ import annotations

import datetime as dt
from collections import defaultdict
from typing import Any

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db.models import Prefetch, Q
from django.http import Http404, HttpRequest, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_http_methods, require_POST, require_safe

from accounts.decorators import organizer_required
from leagues.models import Competition, Session, Team
from leagues.services import ServiceError
from leagues.views import get_admin_competition

from . import services
from .forms import MatchEditForm
from .models import Match, MatchPlayer


def _plan_key(pk: int) -> str:
    return f"schedule_plan_{pk}"


def _match_cell(m: Match, edit_url: str | None = None, user_id: int | None = None) -> dict[str, Any]:
    return {
        "mine": user_id is not None and any(mp.player_id == user_id for mp in m.players.all()),
        "a": m.side_label("A"),
        "b": m.side_label("B"),
        "status": m.get_status_display(),
        "played": m.is_played,
        "score": f"{m.score_a}–{m.score_b}" if m.score_a is not None and m.score_b is not None else "",
        "edit_url": edit_url,
    }


def _grid_from_db(
    session: Session, edit_for: Competition | None = None, user_id: int | None = None
) -> dict[str, Any]:
    courts, rows = services.session_grid(session)
    return {
        "session": session,
        "courts": courts,
        "rows": [
            (
                r.start_time,
                [
                    _match_cell(
                        m,
                        reverse("scheduling:match_edit", args=[edit_for.pk, m.pk]) if edit_for else None,
                        user_id,
                    )
                    if m
                    else None
                    for m in row
                ],
            )
            for r, row in rows
        ],
    }


def _preview_grids(comp: Competition, plan: dict) -> list[dict[str, Any]]:
    """Turn a preview plan into one court x time grid per session (same shape as the real grid)."""
    teams = {t.pk: t.name for t in Team.objects.filter(competition=comp)}
    # cells[session_id][start][court_id] = cell
    cells: dict[int, dict[str, dict[int, dict[str, Any]]]] = defaultdict(lambda: defaultdict(dict))
    for m in plan["matches"]:
        cells[m["session_id"]][m["start"]][m["court_id"]] = {
            "a": teams[m["team_a"]], "b": teams[m["team_b"]], "status": "New", "played": False,
        }
    grids = []
    for s in comp.sessions.prefetch_related("courts").order_by("number"):
        courts = list(s.courts.all())
        rows = [(dt.time.fromisoformat(t), [cells[s.pk][t].get(c.pk) for c in courts]) for t in sorted(cells[s.pk])]
        count = sum(1 for _, row in rows for cell in row if cell)
        grids.append({"session": s, "courts": courts, "rows": rows, "count": count})
    return grids


# =============================================================================
# Organizer
# =============================================================================


@login_required
@organizer_required
def schedule(request: HttpRequest, pk: int) -> HttpResponse:
    comp = get_admin_competition(request, pk)
    sessions = list(comp.sessions.prefetch_related("courts").order_by("number"))
    grids = [_grid_from_db(s, edit_for=comp) for s in sessions]
    n_matches = Match.objects.filter(round__session__competition=comp).count()
    return render(
        request,
        "scheduling/organizer/schedule.html",
        {
            "competition": comp,
            "grids": grids,
            "has_schedule": n_matches > 0,
            "n_matches": n_matches,
            "can_regenerate": not services.has_scores(comp),
            "has_preview": _plan_key(comp.pk) in request.session,
        },
    )


@login_required
@organizer_required
@require_POST
def generate(request: HttpRequest, pk: int) -> HttpResponse:
    """Build a schedule and keep it in the user's session for the preview page (nothing saved yet)."""
    comp = get_admin_competition(request, pk)
    try:
        plan = services.build_plan(comp)
    except ServiceError as exc:
        messages.error(request, str(exc))
        return redirect("scheduling:schedule", pk=comp.pk)
    request.session[_plan_key(comp.pk)] = plan
    return redirect("scheduling:preview", pk=comp.pk)


@login_required
@organizer_required
def preview(request: HttpRequest, pk: int) -> HttpResponse:
    comp = get_admin_competition(request, pk)
    plan = request.session.get(_plan_key(comp.pk))
    if not plan:
        messages.info(request, "Generate a schedule to preview it.")
        return redirect("scheduling:schedule", pk=comp.pk)
    return render(
        request,
        "scheduling/organizer/preview.html",
        {"competition": comp, "plan": plan, "grids": _preview_grids(comp, plan)},
    )


@login_required
@organizer_required
@require_POST
def confirm(request: HttpRequest, pk: int) -> HttpResponse:
    comp = get_admin_competition(request, pk)
    plan = request.session.get(_plan_key(comp.pk))
    if not plan:
        messages.error(request, "There's no preview to confirm. Generate the schedule first.")
        return redirect("scheduling:schedule", pk=comp.pk)
    try:
        created = services.confirm_plan(comp, plan)
    except ServiceError as exc:
        messages.error(request, str(exc))
        return redirect("scheduling:schedule", pk=comp.pk)
    request.session.pop(_plan_key(comp.pk), None)
    messages.success(request, f"Schedule saved: {created} games created.")
    return redirect("scheduling:schedule", pk=comp.pk)


@login_required
@organizer_required
@require_POST
def discard(request: HttpRequest, pk: int) -> HttpResponse:
    comp = get_admin_competition(request, pk)
    request.session.pop(_plan_key(comp.pk), None)
    messages.info(request, "Preview discarded. Nothing was changed.")
    return redirect("scheduling:schedule", pk=comp.pk)


@login_required
@organizer_required
@require_http_methods(["GET", "POST"])
def match_edit(request: HttpRequest, pk: int, match_id: int) -> HttpResponse:
    comp = get_admin_competition(request, pk)
    match = get_object_or_404(
        Match.objects.select_related("round__session", "court", "team_a", "team_b").prefetch_related(
            "players__player"
        ),
        pk=match_id,
        round__session__competition=comp,
    )
    form = MatchEditForm(request.POST or None, competition=comp, match=match)
    if request.method == "POST" and form.is_valid():
        d = form.cleaned_data
        try:
            services.move_match(
                match,
                session=d["session"],
                start=d["start_time"],
                court=d["court"],
                team_a=d.get("team_a"),
                team_b=d.get("team_b"),
            )
        except ServiceError as exc:
            form.add_error(None, str(exc))
        else:
            messages.success(request, f"Updated {match}.")
            return redirect("scheduling:schedule", pk=comp.pk)
    return render(request, "scheduling/organizer/match_edit.html", {"competition": comp, "match": match, "form": form})


@login_required
@organizer_required
@require_POST
def match_delete(request: HttpRequest, pk: int, match_id: int) -> HttpResponse:
    comp = get_admin_competition(request, pk)
    match = get_object_or_404(Match, pk=match_id, round__session__competition=comp)
    try:
        services.delete_match(match)
        messages.success(request, "Match deleted.")
    except ServiceError as exc:
        messages.error(request, str(exc))
    return redirect("scheduling:schedule", pk=comp.pk)


# =============================================================================
# Player: "Where do I need to be?"
# =============================================================================


@login_required
def my_schedule(request: HttpRequest) -> HttpResponse:
    today = timezone.localdate()
    slots = (
        MatchPlayer.objects.filter(player=request.user, match__round__session__date__gte=today)
        .select_related(
            "match__round__session__competition",
            "match__court",
            "match__team_a",
            "match__team_b",
        )
        .prefetch_related(Prefetch("match__players", queryset=MatchPlayer.objects.select_related("player")))
        .order_by("match__round__session__date", "match__round__start_time")
    )
    now = timezone.now()
    upcoming: list[dict[str, Any]] = []
    for mp in slots:
        m = mp.match
        comp = m.round.session.competition
        starts = m.round.starts_at
        if starts + dt.timedelta(minutes=comp.game_length_minutes) < now:
            continue
        mine = [p.player for p in m.players.all() if p.side == mp.side and p.player_id != request.user.pk]
        theirs = [p.player for p in m.players.all() if p.side != mp.side]
        opp_team = m.team_b if mp.side == "A" else m.team_a
        upcoming.append(
            {
                "match": m,
                "competition": comp,
                "session": m.round.session,
                "starts_at": starts,
                "court": m.court,
                "partners": mine,
                "opponents": theirs,
                "opponent_team": opp_team,
            }
        )
    # Games that need the player's attention: unscored past games, scores to confirm, disputes.
    S = Match.Status
    pending = (
        MatchPlayer.objects.filter(player=request.user)
        .filter(
            Q(match__status__in=[S.SUBMITTED, S.DISPUTED])
            | Q(match__status=S.SCHEDULED, match__round__session__date__lte=today)
        )
        .select_related("match__round__session__competition", "match__court", "match__team_a",
                        "match__team_b", "match__submitted_by")
        .prefetch_related(Prefetch("match__players", queryset=MatchPlayer.objects.select_related("player")))
        .order_by("match__round__session__date", "match__round__start_time")
    )
    actions: list[dict[str, Any]] = []
    for mp in pending:
        m = mp.match
        if m.status == S.SCHEDULED and m.round.starts_at > now:
            continue
        if m.status == S.SCHEDULED:
            label, style = "Enter score", "success"
        elif m.status == S.SUBMITTED:
            sub_side = next((p.side for p in m.players.all() if p.player_id == m.submitted_by_id), None)
            label, style = ("Waiting for opponent", "secondary") if sub_side == mp.side else ("Confirm score", "warning")
        else:
            label, style = "Disputed · organizer reviewing", "danger"
        actions.append({"match": m, "label": label, "style": style})
    return render(request, "scheduling/my_schedule.html", {"upcoming": upcoming, "actions": actions})


# =============================================================================
# Public (spectator-safe): session court grid. GET/HEAD only; anything else -> 405.
# =============================================================================


@csrf_exempt  # read-only GET/HEAD view: lets require_safe answer POST with 405, not CSRF's 403
@require_safe
def session_grid(request: HttpRequest, slug: str, number: int) -> HttpResponse:
    comp = get_object_or_404(Competition.objects.select_related("division", "event_type"), slug=slug)
    if comp.status == Competition.Status.DRAFT:
        raise Http404
    sessions = list(comp.sessions.order_by("number"))
    session = next((s for s in sessions if s.number == number), None)
    if session is None:
        raise Http404
    return render(
        request,
        "scheduling/session_grid.html",
        {
            "competition": comp,
            "grid": _grid_from_db(session, user_id=request.user.pk if request.user.is_authenticated else None),
            "sessions": sessions,
            "current": session,
        },
    )
