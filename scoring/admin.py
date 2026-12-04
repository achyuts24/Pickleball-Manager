from django.contrib import admin

from .models import ScoreAuditLog


@admin.register(ScoreAuditLog)
class ScoreAuditLogAdmin(admin.ModelAdmin):
    list_display = ("changed_at", "match", "action", "old_display", "new_display", "old_status", "new_status", "changed_by")
    list_filter = ("action", "new_status", "match__round__session__competition")
    search_fields = ("match__team_a__name", "match__team_b__name", "changed_by__email", "note")
    list_select_related = ("match", "changed_by", "match__team_a", "match__team_b")
    date_hierarchy = "changed_at"
    # The audit trail is append-only: viewable, never editable.
    readonly_fields = [f.name for f in ScoreAuditLog._meta.fields]

    def has_add_permission(self, request):  # type: ignore[no-untyped-def]
        return False

    def has_change_permission(self, request, obj=None):  # type: ignore[no-untyped-def]
        return False

    def has_delete_permission(self, request, obj=None):  # type: ignore[no-untyped-def]
        return False
