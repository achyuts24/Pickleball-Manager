from __future__ import annotations

from typing import Any

from django.conf import settings
from django.http import HttpRequest

from .decorators import is_organizer


def roles(request: HttpRequest) -> dict[str, Any]:
    """Expose role flags to every template (used by the nav bar)."""
    return {
        "user_is_organizer": is_organizer(request.user),
        "ai_enabled": settings.AI_ENABLED,
    }
