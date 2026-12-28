from django.contrib import admin
from django import forms
from django.db import connection

from apps.tenants.models import Tenant
from apps.accounts.sensitive_changes import live_routing_change

from .models import CoreBankingConnector, IntegrationLog


class ConnectorAdminForm(forms.ModelForm):
    def clean(self):
        values = super().clean()
        tenant = values.get("tenant") or getattr(self.instance, "tenant", None)
        if tenant and connection.in_atomic_block:
            # L'administration Django conserve cette transaction jusqu'à la sauvegarde.
            Tenant.objects.select_for_update().get(pk=tenant.pk)
        changed = {k:values[k] for k in self.changed_data if k in values and k != "tenant"}
        obj = None if self.instance._state.adding else self.instance
        if tenant and live_routing_change(obj, changed, tenant.pk):
            raise forms.ValidationError("Soumettez cette modification dans les paramètres CBS de FinFlow pour visa.")
        return values


@admin.register(CoreBankingConnector)
class CoreBankingConnectorAdmin(admin.ModelAdmin):
    form = ConnectorAdminForm
    list_display = ["name", "protocol", "tenant", "is_active", "client_import_mode"]
    list_filter = ["protocol", "is_active", "tenant"]
    search_fields = ["name"]

    def get_readonly_fields(self, request, obj=None):
        return ("tenant",) if obj else ()

    def has_delete_permission(self, request, obj=None):
        return bool(obj and not (obj.is_active and obj.base_url) and super().has_delete_permission(request, obj))


@admin.register(IntegrationLog)
class IntegrationLogAdmin(admin.ModelAdmin):
    list_display = ["operation", "connector", "status", "attempts", "created_at", "tenant"]
    list_filter = ["status", "direction", "tenant"]
    search_fields = ["operation", "external_reference"]
