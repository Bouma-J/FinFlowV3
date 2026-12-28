from django.contrib import admin

from .models import Document, DocumentCategory


@admin.register(DocumentCategory)
class DocumentCategoryAdmin(admin.ModelAdmin):
    list_display = ["code", "label", "tracks_expiry", "tenant", "is_active"]
    list_filter = ["tracks_expiry", "is_active", "tenant"]


@admin.register(Document)
class DocumentAdmin(admin.ModelAdmin):
    list_display = ["name", "category", "version", "expiry_date", "tenant"]
    list_filter = ["category", "tenant"]
    search_fields = ["name"]
    readonly_fields = ["hold_reason"]

    def has_change_permission(self, request, obj=None):
        from apps.common.tenancy import tenant_context
        from .preservation import preservation_reason
        if not super().has_change_permission(request, obj):
            return False
        if obj is None:
            return True
        with tenant_context(obj.tenant_id):
            return not preservation_reason(obj)

    def has_delete_permission(self, request, obj=None):
        # Le retrait et la conservation des fichiers passent par la GED.
        return False
