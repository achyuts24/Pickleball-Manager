from django.urls import path

from . import views

app_name = "scoring"

urlpatterns = [
    # Players / organizers
    path("matches/<int:match_id>/", views.match_detail, name="match_detail"),
    path("matches/<int:match_id>/score/", views.submit, name="submit"),
    path("matches/<int:match_id>/respond/", views.respond, name="respond"),
    path("matches/<int:match_id>/override/", views.override, name="override"),
    path("matches/<int:match_id>/reopen/", views.reopen, name="reopen"),
    path("organize/<int:pk>/scores/", views.scores, name="scores"),
    # Public spectator pages (read-only; any POST -> 405)
    path("c/<slug:slug>/", views.public_overview, name="public_overview"),
    path("c/<slug:slug>/qr.svg", views.public_qr, name="public_qr"),
    path("c/<slug:slug>/schedule/", views.public_schedule, name="public_schedule"),
    path("c/<slug:slug>/scores/", views.public_scores, name="public_scores"),
    path("c/<slug:slug>/standings/", views.public_standings, name="public_standings"),
    path("c/<slug:slug>/results/", views.public_results, name="public_results"),
]
