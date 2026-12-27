from django import forms
from django.contrib import admin
from django.utils.html import format_html
from rest_framework.exceptions import ValidationError

from apps.common.storage_urls import file_download_url
from .access import visible_contract_applications
from .models import ContractTemplate, GeneratedContract
from .rendering import ContractRenderError, process_template


class ContractTemplateForm(forms.ModelForm):
    class Meta:
        model = ContractTemplate
        fields = "__all__"

    def clean(self):
        data = super().clean()
        for key in ("extra_fields", "required_variables"):
            if data.get(key) is None:
                data[key] = []
        file = data.get("file")
        if self.errors:
            return data
        reactivating = "is_active" in self.changed_data and data.get("is_active")
        if not file:
            if reactivating:
                self.add_error("file", "Veuillez joindre le fichier du modèle avant sa réactivation.")
            return data
        variable_fields = {"file", "tenant", "engine", "extra_fields", "required_variables", "applies_to"}
        if self.instance.pk and not reactivating and not variable_fields.intersection(self.changed_data):
            return data
        name = (file.name or "").lower()
        if not name.endswith((".docx", ".xlsx")):
            self.add_error("file", "Sélectionnez un modèle Word (.docx) ou Excel (.xlsx).")
            return data
        engine = "XLSX" if name.endswith(".xlsx") else "DOCX"
        data["engine"] = engine
        try:
            process_template(
                file, engine, getattr(data.get("tenant"), "pk", None),
                data["extra_fields"], data["required_variables"],
            )
        except ContractRenderError as exc:
            self.add_error("file", str(exc))
        except ValidationError as exc:
            for key, message in exc.detail.items():
                self.add_error(key, str(message))
        return data


@admin.register(ContractTemplate)
class ContractTemplateAdmin(admin.ModelAdmin):
    form = ContractTemplateForm
    list_display = (
        "name", "category", "engine", "applies_to",
        "is_required", "is_active", "ordering", "tenant",
    )
    list_filter = ("category", "engine", "applies_to", "is_required", "is_active")
    search_fields = ("name", "code", "description")


@admin.register(GeneratedContract)
class GeneratedContractAdmin(admin.ModelAdmin):
    list_display = (
        "template_name", "application", "status", "signed_at", "created_at", "tenant",
    )
    list_filter = ("status", "category")
    search_fields = ("template_name",)
    exclude = ("file", "signed_file")
    readonly_fields = ("document_link", "scan_link")

    def get_queryset(self, request):
        return super().get_queryset(request).filter(application__in=visible_contract_applications(request.user))

    def has_view_permission(self, request, obj=None):
        return request.user.has_perm("contracts.view_generatedcontract")

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False

    @admin.display(description="Document généré")
    def document_link(self, obj):
        url = file_download_url(obj.file)
        return format_html('<a href="{}">Télécharger</a>', url) if url else None

    @admin.display(description="Scan signé")
    def scan_link(self, obj):
        url = file_download_url(obj.signed_file)
        return format_html('<a href="{}">Télécharger</a>', url) if url else None
