from django.contrib import admin
from django import forms
from django.db import connection

from apps.tenants.models import Tenant

from .models import CoreBankingConnector, IntegrationLog


class ConnectorAdminForm(forms.ModelForm):
    def clean(self):
        values = super().clean()
        tenant = values.get("tenant") or getattr(self.instance, "tenant", None)
        if tenant and connection.in_atomic_block:
            # L'administration Django conserve cette transaction jusqu'à la sauvegarde.
            Tenant.objects.select_for_update().get(pk=tenant.pk)
        return values


@admin.register(CoreBankingConnector)
class CoreBankingConnectorAdmin(admin.ModelAdmin):
    form = ConnectorAdminForm
    list_display = ["name", "protocol", "tenant", "is_active", "client_import_mode"]
    list_filter = ["protocol", "is_active", "tenant"]
    search_fields = ["name"]

    def get_readonly_fields(self, request, obj=None):
        return ("tenant",) if obj else ()


@admin.register(IntegrationLog)
class IntegrationLogAdmin(admin.ModelAdmin):
    list_display = ["operation", "connector", "status", "attempts", "created_at", "tenant"]
    list_filter = ["status", "direction", "tenant"]
    search_fields = ["operation", "external_reference"]
