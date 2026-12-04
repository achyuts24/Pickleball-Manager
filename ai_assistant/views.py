from __future__ import annotations

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.http import Http404, HttpRequest, HttpResponse
from django.shortcuts import redirect
from django.views.decorators.http import require_POST

from accounts.decorators import organizer_required
from leagues.views import get_admin_competition

from . import services

SESSION_KEY = "ai_draft"  # where the AI's suggestions wait until the wizard uses them


@login_required
@organizer_required
@require_POST
def draft(request: HttpRequest) -> HttpResponse:
    """Turn a description into suggested wizard values. They're kept in the session, not saved."""
    if not services.ai_available():
        raise Http404
    description = request.POST.get("description", "")
    try:
        suggestion = services.draft_competition(description)
    except services.AIError as exc:
        messages.error(request, str(exc))
    else:
        request.session[SESSION_KEY] = {**suggestion, "competition_id": None, "description": description[:2000]}
        messages.success(request, "The AI filled in what it could. Review every field, then Save & continue.")
    return redirect("leagues:wizard_basics")


@login_required
@organizer_required
@require_POST
def clear_draft(request: HttpRequest) -> HttpResponse:
    request.session.pop(SESSION_KEY, None)
    messages.info(request, "AI suggestions cleared.")
    return redirect("leagues:wizard_basics")


@login_required
@organizer_required
@require_POST
def ask(request: HttpRequest, pk: int) -> HttpResponse:
    """Answer a question about one competition. The answer is shown as a message on the overview page."""
    if not services.ai_available():
        raise Http404
    comp = get_admin_competition(request, pk)
    question = request.POST.get("question", "")
    try:
        answer = services.ask_about_competition(comp, question)
        messages.info(request, f"Q: {question} — A: {answer}")
    except services.AIError as exc:
        messages.error(request, str(exc))
    return redirect("leagues:manage", pk=comp.pk)
