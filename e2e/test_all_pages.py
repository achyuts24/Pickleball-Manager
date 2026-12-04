"""Whole-site checks on the demo data:

1. Every template compiles.
2. Every URL in the project enforces the right access: public pages open for anyone,
   private pages send logged-out visitors to the login page, and organizer pages give
   ordinary players a 403.
3. A crawler clicks through every internal link as a spectator, a player, the organizer
   and a superuser (including the admin), and no page may return a server error (5xx).
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from django.contrib.auth.models import Group
from django.core.management import call_command
from django.template.loader import get_template
from django.test import Client
from django.urls import URLPattern, URLResolver, get_resolver, reverse

from accounts.models import User
from leagues.models import Competition, Registration
from scheduling.models import Match

pytestmark = pytest.mark.django_db

# URL names anyone may open without logging in.
PUBLIC = {
    "home", "login", "signup", "password_reset", "password_reset_done", "password_reset_complete",
    "public_overview", "public_qr", "public_schedule", "public_scores", "public_standings", "public_results",
    "session_grid",
}
# URL names only organizers (Organizer group) may use.
ORGANIZER_ONLY_PREFIXES = ("leagues:dashboard", "leagues:wizard", "leagues:manage", "leagues:change_status",
                           "leagues:duplicate", "leagues:add_admin", "leagues:remove_admin", "leagues:registration",
                           "leagues:pair", "leagues:team_", "leagues:player_skill", "scheduling:schedule",
                           "scheduling:generate", "scheduling:preview", "scheduling:confirm", "scheduling:discard",
                           "scheduling:match_", "scoring:scores", "scoring:override", "scoring:reopen", "ai_assistant:")


@pytest.fixture
def demo(db):  # type: ignore[no-untyped-def]
    call_command("seed_demo")
    comp = Competition.objects.get(slug="demo-winter-mixed-league")
    admin = User.objects.create_superuser("root@example.com", "Admin-Pass-2026", first_name="Root", last_name="Admin")
    return comp, admin


def all_url_names() -> list[tuple[str, URLPattern]]:
    found = []

    def walk(patterns, namespace=""):  # type: ignore[no-untyped-def]
        for p in patterns:
            if isinstance(p, URLResolver):
                if p.namespace == "admin":
                    continue  # the admin is covered by the crawler
                walk(p.url_patterns, f"{p.namespace}:" if p.namespace else namespace)
            elif isinstance(p, URLPattern) and p.name:
                found.append((namespace + p.name, p))

    walk(get_resolver().url_patterns)
    return found


def url_for(name: str, pattern: URLPattern, comp: Competition) -> str | None:
    """Fill in a URL pattern's parameters with real demo objects."""
    params = set(pattern.pattern.converters) or set(re.findall(r"<(?:\w+:)?(\w+)>", str(pattern.pattern)))
    if {"uidb64", "token"} & params:
        return None  # password-reset links need a real emailed token
    match = Match.objects.filter(round__session__competition=comp).first()
    values = {
        "pk": comp.pk, "slug": comp.slug, "match_id": match.pk, "number": 1, "action": "approve",
        "reg_id": Registration.objects.filter(competition=comp).first().pk,
        "team_id": comp.teams.first().pk, "user_id": User.objects.filter(email="alex@demo.test").get().pk,
    }
    return reverse(name, kwargs={p: values[p] for p in params})


def test_every_template_compiles() -> None:
    for path in Path("templates").rglob("*.html"):
        get_template(str(path.relative_to("templates")))


def test_every_url_enforces_access(demo) -> None:  # type: ignore[no-untyped-def]
    comp, _ = demo
    anonymous = Client()
    player = Client()
    player.force_login(User.objects.get(email="alex@demo.test"))  # a player, not an organizer
    checked = 0
    for name, pattern in all_url_names():
        url = url_for(name, pattern, comp)
        if url is None or name == "logout":
            continue
        short = name.split(":")[-1]
        anon_status = anonymous.get(url).status_code
        if short in PUBLIC:
            assert anon_status == 200, f"{name} should be public, got {anon_status}"
        else:
            assert anon_status == 302, f"{name} should require login, got {anon_status}"
            if name.startswith(ORGANIZER_ONLY_PREFIXES):
                status = player.get(url).status_code
                assert status in (403, 405), f"{name} should be organizer-only, player got {status}"
        checked += 1
    assert checked > 40  # sanity check: we really walked the URL list


def crawl(client: Client, start: str, limit: int = 500) -> dict[str, int]:
    """Visit every internal link reachable from `start`. Returns {url: status}."""
    seen: dict[str, int] = {}
    queue = [start]
    while queue and len(seen) < limit:
        url = queue.pop(0)
        if url in seen:
            continue
        response = client.get(url)
        seen[url] = response.status_code
        if response.status_code == 200 and "text/html" in response.get("Content-Type", ""):
            for link in re.findall(r'href="(/[^"#]*)"', response.content.decode()):
                link = link.replace("&amp;", "&")
                skip = ("/accounts/logout", "/static/", "download=", "/admin/logout", "/delete/")
                if not link.startswith(skip) and link not in seen:
                    queue.append(link)
    return seen


@pytest.mark.parametrize("who", ["spectator", "player", "organizer", "superuser"])
def test_no_page_has_a_server_error(demo, who: str) -> None:  # type: ignore[no-untyped-def]
    comp, admin = demo
    client = Client()
    start = "/"
    if who == "player":
        client.force_login(User.objects.get(email="alex@demo.test"))
    elif who == "organizer":
        client.force_login(User.objects.get(email="organizer@demo.test"))
    elif who == "superuser":
        admin.groups.add(Group.objects.get(name="Organizer"))
        client.force_login(admin)
        start = "/admin/"
    elif who == "spectator":
        start = f"/c/{comp.slug}/"

    pages = crawl(client, start)
    errors = {url: s for url, s in pages.items() if s >= 500}
    assert not errors, f"server errors: {errors}"
    assert len(pages) > 10, f"crawler only reached {len(pages)} pages"
