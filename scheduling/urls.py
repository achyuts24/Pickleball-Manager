from django.urls import path

from . import views

app_name = "scheduling"

urlpatterns = [
    # Organizer
    path("organize/<int:pk>/schedule/", views.schedule, name="schedule"),
    path("organize/<int:pk>/schedule/generate/", views.generate, name="generate"),
    path("organize/<int:pk>/schedule/preview/", views.preview, name="preview"),
    path("organize/<int:pk>/schedule/confirm/", views.confirm, name="confirm"),
    path("organize/<int:pk>/schedule/discard/", views.discard, name="discard"),
    path("organize/<int:pk>/matches/<int:match_id>/edit/", views.match_edit, name="match_edit"),
    path("organize/<int:pk>/matches/<int:match_id>/delete/", views.match_delete, name="match_delete"),
    # Player
    path("my-schedule/", views.my_schedule, name="my_schedule"),
    # Public, read-only
    path("c/<slug:slug>/sessions/<int:number>/", views.session_grid, name="session_grid"),
]
