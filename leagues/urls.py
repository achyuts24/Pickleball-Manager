from django.urls import path

from . import views

app_name = "leagues"

urlpatterns = [
    # Player
    path("competitions/", views.competition_list, name="list"),
    path("competitions/<slug:slug>/", views.competition_detail, name="detail"),
    path("competitions/<slug:slug>/register/", views.register, name="register"),
    path("competitions/<slug:slug>/invitation/", views.respond_invitation, name="respond_invitation"),
    path("competitions/<slug:slug>/withdraw/", views.withdraw, name="withdraw"),
    # Organizer
    path("organize/", views.dashboard, name="dashboard"),
    path("organize/new/", views.wizard_basics, name="wizard_basics"),
    path("organize/<int:pk>/", views.manage, name="manage"),
    path("organize/<int:pk>/basics/", views.wizard_basics, name="wizard_basics_edit"),
    path("organize/<int:pk>/dates/", views.wizard_dates, name="wizard_dates"),
    path("organize/<int:pk>/courts/", views.wizard_courts, name="wizard_courts"),
    path("organize/<int:pk>/sessions/", views.wizard_sessions, name="wizard_sessions"),
    path("organize/<int:pk>/status/", views.change_status, name="change_status"),
    path("organize/<int:pk>/duplicate/", views.duplicate, name="duplicate"),
    path("organize/<int:pk>/admins/add/", views.add_admin, name="add_admin"),
    path("organize/<int:pk>/admins/<int:user_id>/remove/", views.remove_admin, name="remove_admin"),
    path("organize/<int:pk>/registrations/", views.registrations, name="registrations"),
    path("organize/<int:pk>/registrations/add/", views.registration_add, name="registration_add"),
    path(
        "organize/<int:pk>/registrations/<int:reg_id>/<str:action>/",
        views.registration_action,
        name="registration_action",
    ),
    path("organize/<int:pk>/teams/pair/", views.pair, name="pair"),
    path("organize/<int:pk>/teams/<int:team_id>/rename/", views.team_rename, name="team_rename"),
    path("organize/<int:pk>/teams/<int:team_id>/unpair/", views.team_unpair, name="team_unpair"),
    path("organize/players/<int:user_id>/skill/", views.player_skill, name="player_skill"),
]
