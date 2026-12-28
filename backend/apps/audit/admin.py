from django.contrib import admin

from .models import AuditLog


@admin.register(AuditLog)
class AuditLogAdmin(admin.ModelAdmin):
    list_display = ["timestamp", "action", "model_label", "visible_object_repr", "user", "tenant"]
    list_filter = ["action", "tenant", "model_label"]
    search_fields = ["object_repr", "object_id"]
    exclude = ("changes", "object_repr")
    readonly_fields = [f.name for f in AuditLog._meta.fields if f.name not in {"changes", "object_repr"}] + ["visible_object_repr", "journal_changes"]

    @admin.display(description="Changements")
    def journal_changes(self, obj):
        return obj.visible_changes

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False
