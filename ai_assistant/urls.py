from django.urls import path

from . import views

app_name = "ai_assistant"

urlpatterns = [
    path("ai/draft/", views.draft, name="draft"),
    path("ai/draft/clear/", views.clear_draft, name="clear_draft"),
    path("ai/ask/<int:pk>/", views.ask, name="ask"),
]
