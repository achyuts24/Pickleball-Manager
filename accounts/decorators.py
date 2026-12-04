"""Access-control helpers for organizer-only views.

`@organizer_required` / `OrganizerRequiredMixin` allow superusers and members of
the "Organizer" group. Anonymous users are sent to the login page; logged-in
users who are not organizers get a 403.
"""

from __future__ import annotations

from functools import wraps
from typing import Any, Callable

from django.contrib.auth.mixins import AccessMixin
from django.contrib.auth.views import redirect_to_login
from django.core.exceptions import PermissionDenied
from django.http import HttpRequest, HttpResponse

ViewFunc = Callable[..., HttpResponse]


def is_organizer(user: Any) -> bool:
    return bool(getattr(user, "is_authenticated", False) and user.is_organizer)


def organizer_required(view_func: ViewFunc) -> ViewFunc:
    """Allow only organizers (or superusers); 403 for other logged-in users."""

    @wraps(view_func)
    def _wrapped(request: HttpRequest, *args: Any, **kwargs: Any) -> HttpResponse:
        if not request.user.is_authenticated:
            return redirect_to_login(request.get_full_path())
        if not is_organizer(request.user):
            raise PermissionDenied("Organizer access required.")
        return view_func(request, *args, **kwargs)

    return _wrapped


class OrganizerRequiredMixin(AccessMixin):
    """Class-based equivalent of `@organizer_required`."""

    raise_exception = False  # anonymous -> login redirect

    def dispatch(self, request: HttpRequest, *args: Any, **kwargs: Any) -> HttpResponse:
        if not request.user.is_authenticated:
            return self.handle_no_permission()
        if not is_organizer(request.user):
            raise PermissionDenied("Organizer access required.")
        return super().dispatch(request, *args, **kwargs)  # type: ignore[misc]
