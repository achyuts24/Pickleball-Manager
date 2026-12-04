from __future__ import annotations

import pytest
from django.contrib.auth.models import Group
from django.core import mail
from django.http import HttpResponse
from django.test import Client, RequestFactory
from django.urls import reverse
from django.views import View

from accounts.decorators import OrganizerRequiredMixin, organizer_required
from accounts.models import User

pytestmark = pytest.mark.django_db

PASSWORD = "Courtside!2026"


def make_user(email: str = "pat@example.com", **extra) -> User:
    extra.setdefault("first_name", "Pat")
    extra.setdefault("last_name", "Player")
    extra.setdefault("gender", User.Gender.FEMALE)
    return User.objects.create_user(email=email, password=PASSWORD, **extra)


def make_organizer(email: str = "org@example.com") -> User:
    user = make_user(email, first_name="Olive")
    user.groups.add(Group.objects.get(name="Organizer"))
    return user


# --- User model -------------------------------------------------------------


def test_user_has_no_username_and_logs_in_by_email() -> None:
    user = make_user("Mixed.Case@Example.com")
    assert not hasattr(User, "username") or User.username is None
    assert user.email == "mixed.case@example.com"
    assert User.USERNAME_FIELD == "email"


def test_create_superuser() -> None:
    admin = User.objects.create_superuser("root@example.com", PASSWORD, first_name="R", last_name="T")
    assert admin.is_staff and admin.is_superuser and admin.is_organizer


def test_organizer_group_seeded_by_migration() -> None:
    assert Group.objects.filter(name="Organizer").exists()


def test_is_organizer_property() -> None:
    assert make_organizer().is_organizer
    assert not make_user().is_organizer


# --- Auth flows -------------------------------------------------------------


def test_signup_creates_user_and_logs_in(client: Client) -> None:
    resp = client.post(
        reverse("accounts:signup"),
        {
            "email": "new@example.com",
            "first_name": "New",
            "last_name": "Player",
            "gender": "M",
            "skill_level": "INTERMEDIATE",
            "phone": "",
            "password1": PASSWORD,
            "password2": PASSWORD,
        },
    )
    assert resp.status_code == 302
    user = User.objects.get(email="new@example.com")
    assert user.skill_level == "INTERMEDIATE"
    assert client.get(reverse("home")).context["user"] == user


def test_signup_rejects_duplicate_email_case_insensitive(client: Client) -> None:
    make_user("dup@example.com")
    resp = client.post(
        reverse("accounts:signup"),
        {
            "email": "DUP@example.com",
            "first_name": "A",
            "last_name": "B",
            "gender": "F",
            "skill_level": "BEGINNER",
            "password1": PASSWORD,
            "password2": PASSWORD,
        },
    )
    assert resp.status_code == 200
    assert "email" in resp.context["form"].errors


def test_login_with_email_case_insensitive(client: Client) -> None:
    make_user("login@example.com")
    resp = client.post(reverse("login"), {"username": "LOGIN@example.com", "password": PASSWORD})
    assert resp.status_code == 302
    assert resp.url == reverse("home")


def test_logout_requires_post(client: Client) -> None:
    make_user()
    client.login(username="pat@example.com", password=PASSWORD)
    assert client.get(reverse("logout")).status_code == 405
    resp = client.post(reverse("logout"))
    assert resp.status_code == 302
    assert "_auth_user_id" not in client.session


def test_password_reset_sends_email(client: Client) -> None:
    make_user("reset@example.com")
    resp = client.post(reverse("password_reset"), {"email": "reset@example.com"})
    assert resp.status_code == 302
    assert len(mail.outbox) == 1
    assert "reset" in mail.outbox[0].body.lower()


def test_profile_requires_login(client: Client) -> None:
    resp = client.get(reverse("accounts:profile"))
    assert resp.status_code == 302
    assert reverse("login") in resp.url


def test_player_cannot_change_own_skill_level(client: Client) -> None:
    user = make_user(skill_level="BEGINNER")
    client.force_login(user)
    client.post(
        reverse("accounts:profile"),
        {"first_name": "Pat", "last_name": "Player", "gender": "F", "skill_level": "ADVANCED"},
    )
    user.refresh_from_db()
    assert user.skill_level == "BEGINNER"


# --- organizer_required -----------------------------------------------------


def test_organizer_dashboard_anonymous_redirects_to_login(client: Client) -> None:
    resp = client.get(reverse("leagues:dashboard"))
    assert resp.status_code == 302
    assert reverse("login") in resp.url


def test_organizer_dashboard_non_organizer_gets_403(client: Client) -> None:
    client.force_login(make_user())
    assert client.get(reverse("leagues:dashboard")).status_code == 403


def test_organizer_dashboard_allows_organizer_and_superuser(client: Client) -> None:
    client.force_login(make_organizer())
    assert client.get(reverse("leagues:dashboard")).status_code == 200
    su = User.objects.create_superuser("su@example.com", PASSWORD, first_name="S", last_name="U")
    client.force_login(su)
    assert client.get(reverse("leagues:dashboard")).status_code == 200


class _OrgView(OrganizerRequiredMixin, View):
    def get(self, request):  # type: ignore[no-untyped-def]
        return HttpResponse("ok")


def test_organizer_mixin(rf: RequestFactory) -> None:
    from django.contrib.auth.models import AnonymousUser
    from django.core.exceptions import PermissionDenied

    request = rf.get("/x/")
    request.user = AnonymousUser()
    assert _OrgView.as_view()(request).status_code == 302

    request.user = make_user()
    with pytest.raises(PermissionDenied):
        _OrgView.as_view()(request)

    request.user = make_organizer()
    assert _OrgView.as_view()(request).status_code == 200


def test_decorator_function(rf: RequestFactory) -> None:
    from django.core.exceptions import PermissionDenied

    @organizer_required
    def view(request):  # type: ignore[no-untyped-def]
        return HttpResponse("ok")

    request = rf.get("/x/")
    request.user = make_user()
    with pytest.raises(PermissionDenied):
        view(request)
    request.user = make_organizer()
    assert view(request).status_code == 200


# --- Base template ----------------------------------------------------------


def test_nav_shows_post_logout_form_when_logged_in(client: Client) -> None:
    client.force_login(make_user())
    html = client.get(reverse("home")).content.decode()
    assert f'action="{reverse("logout")}"' in html
    assert 'method="post"' in html
