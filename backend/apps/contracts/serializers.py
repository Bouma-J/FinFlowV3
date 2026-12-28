import json

from rest_framework import serializers

from apps.common.storage_urls import presign_file_fields

from .models import ContractTemplate, GeneratedContract


class JSONOrStringField(serializers.JSONField):
    """JSONField tolérant : accepte aussi une chaîne JSON (envois multipart)."""

    def to_internal_value(self, data):
        if isinstance(data, str):
            if data.strip() == "":
                return []
            try:
                return json.loads(data)
            except ValueError:
                self.fail("invalid")
        return super().to_internal_value(data)


class ContractTemplateSerializer(serializers.ModelSerializer):
    extra_fields = JSONOrStringField(required=False)
    required_variables = JSONOrStringField(required=False)
    category_display = serializers.CharField(
        source="get_category_display", read_only=True
    )
    applies_to_display = serializers.CharField(
        source="get_applies_to_display", read_only=True
    )
    product_label = serializers.CharField(
        source="product.label", read_only=True
    )

    class Meta:
        model = ContractTemplate
        fields = [
            "id", "code", "name", "category", "category_display",
            "description", "engine", "file",
            "applies_to", "applies_to_display", "surety_type", "product", "product_label",
            "amount_min", "amount_max", "extra_fields", "required_variables",
            "is_required", "is_active", "ordering", "created_at",
        ]
        read_only_fields = ["id", "created_at"]

    def to_representation(self, instance):
        return presign_file_fields(
            super().to_representation(instance), instance, "file"
        )

    def validate_file(self, value):
        from apps.common.upload_validation import (
            resolve_tenant_from_context,
            validate_uploaded_file,
        )

        return validate_uploaded_file(
            value,
            tenant=resolve_tenant_from_context(self.context),
            check_quota=False,
            allowed_extensions=["docx", "xlsx"],
        )

    def validate(self, attrs):
        category = attrs.get("category", getattr(self.instance, "category", None))
        surety_type = attrs.get("surety_type", getattr(self.instance, "surety_type", "ANY"))
        if surety_type != "ANY" and category != "SURETY":
            raise serializers.ValidationError({"surety_type": "Le profil de la caution est réservé aux actes de cautionnement."})
        from apps.common.tenancy import get_current_tenant_id
        from .rendering import ContractRenderError, process_template
        from .variable_validation import automatic_variables, validate_declarations

        file = attrs.get("file")
        if file is not None:
            name = (file.name or "").lower()
            attrs["engine"] = (
                ContractTemplate.Engine.XLSX
                if name.endswith(".xlsx")
                else ContractTemplate.Engine.DOCX
            )
        tenant_id = getattr(self.instance, "tenant_id", None) or get_current_tenant_id()
        extras = attrs.get("extra_fields", getattr(self.instance, "extra_fields", []))
        required = attrs.get("required_variables", getattr(self.instance, "required_variables", []))
        reactivating = attrs.get("is_active") and self.instance is not None and not self.instance.is_active
        if file or reactivating or {"extra_fields", "required_variables", "engine", "applies_to"} & attrs.keys():
            source = file or getattr(self.instance, "file", None)
            if source:
                try:
                    engine = attrs.get("engine", getattr(self.instance, "engine", None))
                    process_template(source, engine, tenant_id, extras, required)
                except ContractRenderError as exc:
                    raise serializers.ValidationError({"file": str(exc)}) from exc
            else:
                if reactivating:
                    raise serializers.ValidationError({"file": "Veuillez joindre le fichier du modèle avant sa réactivation."})
                validate_declarations(extras, required, automatic_variables(tenant_id))
        return attrs


class GeneratedContractSerializer(serializers.ModelSerializer):
    status_display = serializers.CharField(
        source="get_status_display", read_only=True
    )
    created_by_name = serializers.CharField(
        source="created_by.get_full_name", read_only=True
    )

    class Meta:
        model = GeneratedContract
        fields = [
            "id", "application", "surety_engagement", "template", "template_name",
            "category", "file", "status", "status_display", "signed_file",
            "signed_at", "signature_date", "notes", "extra_values", "created_by_name", "created_at",
            "replaces", "revision_reason",
        ]
        read_only_fields = tuple(name for name in fields if name != "notes")

    def validate(self, attrs):
        if self.instance is not None and set(self.initial_data) != {"notes"}:
            raise serializers.ValidationError(
                "Seules les observations d’un acte en attente de signature peuvent être modifiées."
            )
        return attrs

    def to_representation(self, instance):
        data = super().to_representation(instance)
        user = getattr(self.context.get("request"), "user", None)
        if not user or not user.has_perm("contracts.view_generatedcontract"):
            data["file"] = data["signed_file"] = None
            return data
        return presign_file_fields(
            data,
            instance,
            "file",
            "signed_file",
            request=self.context.get("request"),
        )


class ContractRevisionSerializer(serializers.Serializer):
    signatory_ids = serializers.ListField(child=serializers.UUIDField(), required=False, max_length=100)
    surety_signatory_ids = serializers.ListField(child=serializers.UUIDField(), required=False, max_length=100)
    replaces = serializers.UUIDField(required=False, allow_null=True)
    revision_reason = serializers.CharField(required=False, allow_blank=True, default="", max_length=2000)


class GenerateContractSerializer(ContractRevisionSerializer):
    """Payload de génération d'un contrat pour un dossier."""

    application = serializers.UUIDField()
    template = serializers.UUIDField()
    extra_values = serializers.DictField(required=False, default=dict)
    surety_engagement = serializers.UUIDField(required=False, allow_null=True)


class SignedContractUploadSerializer(serializers.Serializer):
    signed_file = serializers.FileField()
    signature_date = serializers.DateField()
    notes = serializers.CharField(required=False, allow_blank=True)
    contract_id = serializers.UUIDField(required=False)

    def validate_signed_file(self, value):
        from apps.common.upload_validation import (
            resolve_tenant_from_context,
            validate_uploaded_file,
        )

        return validate_uploaded_file(
            value,
            tenant=resolve_tenant_from_context(self.context),
            check_quota=True,
            allowed_extensions=["pdf", "jpg", "jpeg", "png"],
        )
