from django.contrib import admin

from .models import Match, MatchPlayer, Round


class MatchInline(admin.TabularInline):
    model = Match
    extra = 0
    fields = ("court", "team_a", "team_b", "status", "score_a", "score_b")
    show_change_link = True


@admin.register(Round)
class RoundAdmin(admin.ModelAdmin):
    list_display = ("__str__", "session", "number", "start_time")
    list_filter = ("session__competition", "session")
    search_fields = ("session__name", "session__competition__name")
    list_select_related = ("session", "session__competition")
    inlines = [MatchInline]


class MatchPlayerInline(admin.TabularInline):
    model = MatchPlayer
    extra = 0
    autocomplete_fields = ("player",)


@admin.register(Match)
class MatchAdmin(admin.ModelAdmin):
    list_display = ("__str__", "round", "court", "status", "score_a", "score_b")
    list_filter = ("status", "round__session__competition", "round__session")
    search_fields = ("team_a__name", "team_b__name", "players__player__email", "players__player__last_name")
    list_select_related = ("round", "round__session", "court", "team_a", "team_b")
    autocomplete_fields = ("team_a", "team_b", "submitted_by", "confirmed_by")
    inlines = [MatchPlayerInline]


@admin.register(MatchPlayer)
class MatchPlayerAdmin(admin.ModelAdmin):
    list_display = ("player", "match", "side")
    list_filter = ("side", "match__round__session__competition")
    search_fields = ("player__email", "player__last_name")
    list_select_related = ("player", "match")
