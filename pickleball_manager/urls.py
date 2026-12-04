from django.contrib import admin
from django.urls import include, path

from accounts import views as account_views

urlpatterns = [
    path("", account_views.home, name="home"),
    path("admin/", admin.site.urls),
    # Built-in auth views: login, logout (POST), password_change, password_reset...
    path("accounts/", include("django.contrib.auth.urls")),
    path("accounts/", include("accounts.urls")),
    path("", include("leagues.urls")),
    path("", include("scheduling.urls")),
    path("", include("scoring.urls")),
    path("", include("ai_assistant.urls")),
]
