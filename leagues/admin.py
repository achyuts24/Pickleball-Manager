from django.contrib import admin

from .models import Competition, Court, Division, EventType, Registration, Session, Team, TeamMembership


@admin.register(Division)
class DivisionAdmin(admin.ModelAdmin):
    list_display = ("name", "slug", "skill_level", "order")
    list_filter = ("skill_level",)
    search_fields = ("name", "slug")
    prepopulated_fields = {"slug": ("name",)}


@admin.register(EventType)
class EventTypeAdmin(admin.ModelAdmin):
    list_display = ("name", "slug", "team_size", "gender_rule", "order")
    list_filter = ("gender_rule",)
    search_fields = ("name", "slug")
    prepopulated_fields = {"slug": ("name",)}


class TeamInline(admin.TabularInline):
    model = Team
    extra = 0
    fields = ("name", "seed")
    show_change_link = True


class CourtInline(admin.TabularInline):
    model = Court
    extra = 0


class SessionInline(admin.TabularInline):
    model = Session
    extra = 0
    fields = ("number", "name", "date", "start_time", "end_time", "planned_games")
    show_change_link = True


@admin.register(Competition)
class CompetitionAdmin(admin.ModelAdmin):
    list_display = ("name", "format", "division", "event_type", "status", "start_date", "end_date", "capacity")
    list_filter = ("format", "status", "division", "event_type", "standings_method", "rr_mode")
    search_fields = ("name", "slug", "venue_name", "admins__email")
    prepopulated_fields = {"slug": ("name",)}
    filter_horizontal = ("admins",)
    list_select_related = ("division", "event_type")
    date_hierarchy = "start_date"
    inlines = [TeamInline, CourtInline, SessionInline]


@admin.register(Court)
class CourtAdmin(admin.ModelAdmin):
    list_display = ("name", "competition", "order")
    list_filter = ("competition",)
    search_fields = ("name", "competition__name")
    list_select_related = ("competition",)


@admin.register(Session)
class SessionAdmin(admin.ModelAdmin):
    list_display = ("name", "competition", "number", "date", "start_time", "end_time", "planned_games")
    list_filter = ("competition", "date")
    search_fields = ("name", "competition__name")
    filter_horizontal = ("courts",)
    list_select_related = ("competition",)


class TeamMembershipInline(admin.TabularInline):
    model = TeamMembership
    extra = 0
    autocomplete_fields = ("player",)


@admin.register(Team)
class TeamAdmin(admin.ModelAdmin):
    list_display = ("name", "competition", "seed")
    list_filter = ("competition",)
    search_fields = ("name", "competition__name", "members__email", "members__last_name")
    list_select_related = ("competition",)
    inlines = [TeamMembershipInline]


@admin.register(TeamMembership)
class TeamMembershipAdmin(admin.ModelAdmin):
    list_display = ("player", "team")
    list_filter = ("team__competition",)
    search_fields = ("player__email", "player__last_name", "team__name")
    list_select_related = ("player", "team")


@admin.register(Registration)
class RegistrationAdmin(admin.ModelAdmin):
    list_display = (
        "player",
        "competition",
        "partner",
        "partner_confirmed",
        "needs_partner",
        "desired_games",
        "status",
        "team",
        "eligibility_override",
        "created_at",
    )
    list_filter = ("status", "needs_partner", "partner_confirmed", "eligibility_override", "competition")
    search_fields = ("player__email", "player__last_name", "partner__email", "competition__name")
    list_select_related = ("player", "partner", "competition", "team")
    autocomplete_fields = ("player", "partner", "team", "invited_by", "override_by")
