from __future__ import annotations

import segno
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.db.models import Count, Q
from django.http import Http404, HttpRequest, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST, require_safe

from accounts.decorators import organizer_required
from leagues.models import Competition
from leagues.services import ServiceError
from leagues.views import get_admin_competition
from scheduling.models import Match

from . import services
from .forms import DisputeForm, OrganizerScoreForm, ScoreForm

Status = Match.Status


def _matches():  # type: ignore[no-untyped-def]
    """Matches with everything the pages show, loaded in a few queries (avoids N+1)."""
    return Match.objects.select_related(
        "round__session__competition", "court", "team_a", "team_b", "submitted_by"
    ).prefetch_related("players__player")


def _get_match(match_id: int) -> Match:
    return get_object_or_404(_matches(), pk=match_id)


def _show_form_errors(request: HttpRequest, form) -> None:  # type: ignore[no-untyped-def]
    for errors in form.errors.values():
        for error in errors:
            messages.error(request, error)


# =============================================================================
# Match page + player actions
# =============================================================================


@login_required
def match_detail(request: HttpRequest, match_id: int) -> HttpResponse:
    match = _get_match(match_id)
    comp = match.round.session.competition
    if comp.status == Competition.Status.DRAFT and not comp.is_admin(request.user):
        raise Http404
    my_side = services.player_side(match, request.user)
    submitted_by_side = services.submitter_side(match)
    is_admin = comp.is_admin(request.user)
    # A player can submit (or correct their own team's) score; the other team can confirm/dispute.
    can_submit = my_side is not None and (
        match.status == Status.SCHEDULED or (match.status == Status.SUBMITTED and submitted_by_side == my_side)
    )
    can_respond = my_side is not None and match.status == Status.SUBMITTED and submitted_by_side != my_side
    return render(request, "scoring/match_detail.html", {
        "match": match,
        "competition": comp,
        "my_side": my_side,
        "is_admin": is_admin,
        "can_submit": can_submit,
        "can_respond": can_respond,
        "score_form": ScoreForm(match=match) if can_submit else None,
        "dispute_form": DisputeForm() if can_respond else None,
        "organizer_form": OrganizerScoreForm(match=match) if is_admin else None,
        "logs": match.audit_logs.select_related("changed_by") if (is_admin or my_side) else [],
    })


@login_required
@require_POST
def submit(request: HttpRequest, match_id: int) -> HttpResponse:
    match = _get_match(match_id)
    form = ScoreForm(request.POST, match=match)
    if not form.is_valid():
        _show_form_errors(request, form)
    else:
        try:
            services.submit_score(match, request.user, form.cleaned_data["score_a"], form.cleaned_data["score_b"])
            messages.success(request, "Score submitted. The other team needs to confirm it.")
        except ServiceError as exc:
            messages.error(request, str(exc))
    return redirect("scoring:match_detail", match_id=match.pk)


@login_required
@require_POST
def respond(request: HttpRequest, match_id: int) -> HttpResponse:
    """The other team confirms (action=confirm) or disputes (action=dispute) the score."""
    match = _get_match(match_id)
    try:
        if request.POST.get("action") == "dispute":
            services.dispute_score(match, request.user, request.POST.get("note", ""))
            messages.warning(request, "Score disputed. An organizer will sort it out.")
        else:
            services.confirm_score(match, request.user)
            messages.success(request, "Score confirmed. Thanks!")
    except ServiceError as exc:
        messages.error(request, str(exc))
    return redirect("scoring:match_detail", match_id=match.pk)


@login_required
@organizer_required
@require_POST
def override(request: HttpRequest, match_id: int) -> HttpResponse:
    """Organizer enters a score, resolves a dispute, or records a forfeit."""
    match = _get_match(match_id)
    if not match.round.session.competition.is_admin(request.user):
        raise PermissionDenied("You're not an admin of this competition.")
    form = OrganizerScoreForm(request.POST, match=match)
    if not form.is_valid():
        _show_form_errors(request, form)
    else:
        d = form.cleaned_data
        forfeit = d["result"] if d["result"] in ("A", "B") else ""
        try:
            services.organizer_set_score(
                match, request.user, d.get("score_a"), d.get("score_b"), forfeit_winner=forfeit, note=d.get("note", "")
            )
            messages.success(request, "Result saved.")
        except ServiceError as exc:
            messages.error(request, str(exc))
    return redirect("scoring:match_detail", match_id=match.pk)


@login_required
@organizer_required
@require_POST
def reopen(request: HttpRequest, match_id: int) -> HttpResponse:
    match = _get_match(match_id)
    if not match.round.session.competition.is_admin(request.user):
        raise PermissionDenied("You're not an admin of this competition.")
    services.reopen_match(match, request.user, request.POST.get("note", ""))
    messages.success(request, "Score cleared; the match is back to Scheduled.")
    return redirect("scoring:match_detail", match_id=match.pk)


# =============================================================================
# Organizer: scores overview
# =============================================================================


@login_required
@organizer_required
def scores(request: HttpRequest, pk: int) -> HttpResponse:
    comp = get_admin_competition(request, pk)
    matches = list(
        _matches().filter(round__session__competition=comp).order_by("round__session__number", "round__start_time")
    )
    attention = [m for m in matches if m.status in (Status.DISPUTED, Status.SUBMITTED)]
    return render(request, "scoring/organizer/scores.html", {
        "competition": comp, "matches": matches, "attention": attention,
    })


# =============================================================================
# Public spectator pages: no login, read-only.
#
# @require_safe allows only GET/HEAD, so a POST gets 405 (Method Not Allowed).
# @csrf_exempt is needed for that: otherwise Django's CSRF check would reject the
# POST first with 403. It's safe here because these views never change anything.
# =============================================================================


def _public_competition(slug: str) -> Competition:
    comp = get_object_or_404(Competition, slug=slug)
    if comp.status == Competition.Status.DRAFT:
        raise Http404
    return comp


@csrf_exempt
@require_safe
def public_overview(request: HttpRequest, slug: str) -> HttpResponse:
    comp = _public_competition(slug)
    sessions = comp.sessions.annotate(
        n_matches=Count("rounds__matches"),
        n_done=Count("rounds__matches", filter=Q(rounds__matches__status__in=services.COUNTED)),
    ).order_by("number")
    share_url = request.build_absolute_uri(reverse("scoring:public_overview", args=[comp.slug]))
    return render(request, "scoring/public/overview.html", {
        "competition": comp, "sessions": sessions, "share_url": share_url,
        "leaders": services.build_standings(comp)[:3],
    })


@csrf_exempt
@require_safe
def public_qr(request: HttpRequest, slug: str) -> HttpResponse:
    """A QR code (SVG image) that links to the competition's public page."""
    comp = _public_competition(slug)
    url = request.build_absolute_uri(reverse("scoring:public_overview", args=[comp.slug]))
    svg = segno.make(url).svg_inline(scale=8, border=2, dark="#14532d")
    response = HttpResponse(svg, content_type="image/svg+xml")
    if request.GET.get("download"):
        response["Content-Disposition"] = f'attachment; filename="{comp.slug}-qr.svg"'
    return response


@csrf_exempt
@require_safe
def public_schedule(request: HttpRequest, slug: str) -> HttpResponse:
    comp = _public_competition(slug)
    matches = _matches().filter(round__session__competition=comp).order_by(
        "round__session__number", "round__start_time", "court__order"
    )
    by_session: dict = {}
    for m in matches:
        by_session.setdefault(m.round.session, []).append(m)
    return render(request, "scoring/public/schedule.html", {"competition": comp, "by_session": by_session})


@csrf_exempt
@require_safe
def public_scores(request: HttpRequest, slug: str) -> HttpResponse:
    """Live scores for today's session (or the next one, or the last one)."""
    comp = _public_competition(slug)
    today = timezone.localdate()
    sessions = list(comp.sessions.order_by("date", "number"))
    current = next((s for s in sessions if s.date == today), None)
    if current is None:
        current = next((s for s in sessions if s.date > today), sessions[-1] if sessions else None)
    matches = _matches().filter(round__session=current).order_by("round__start_time", "court__order") if current else []
    context = {"competition": comp, "session": current, "matches": matches, "now": timezone.localtime()}
    # HTMX asks for just the list every 30 seconds; a normal visit gets the full page.
    if request.headers.get("HX-Request"):
        return render(request, "scoring/public/_scores_list.html", context)
    return render(request, "scoring/public/scores.html", context)


@csrf_exempt
@require_safe
def public_standings(request: HttpRequest, slug: str) -> HttpResponse:
    comp = _public_competition(slug)
    sessions = list(comp.sessions.order_by("number"))
    selected = next((s for s in sessions if str(s.number) == request.GET.get("session")), None)
    context = {
        "competition": comp,
        "rows": services.build_standings(comp, selected),
        "sessions": sessions,
        "selected": selected,
        "updated": timezone.localtime(),
    }
    # HTMX asks for just the table every 30 seconds; a normal visit gets the full page.
    if request.headers.get("HX-Request"):
        return render(request, "scoring/public/_standings_table.html", context)
    return render(request, "scoring/public/standings.html", context)


@csrf_exempt
@require_safe
def public_results(request: HttpRequest, slug: str) -> HttpResponse:
    """Confirmed results grouped by session."""
    comp = _public_competition(slug)
    matches = _matches().filter(round__session__competition=comp, status__in=services.COUNTED).order_by(
        "round__session__number", "round__start_time"
    )
    by_session: dict = {}
    for m in matches:
        by_session.setdefault(m.round.session, []).append(m)
    return render(request, "scoring/public/results.html", {"competition": comp, "by_session": by_session})
