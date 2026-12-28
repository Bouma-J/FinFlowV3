import json
from django.db import transaction
from copy import copy

from django.core.exceptions import ValidationError as DjangoValidationError
from django.core.files.uploadedfile import UploadedFile
from django.utils import timezone

from rest_framework import serializers
from rest_framework.exceptions import PermissionDenied

from .models import Client, ClientPhone


class ClientPhoneSerializer(serializers.ModelSerializer):
    class Meta:
        model = ClientPhone
        fields = ["id", "number", "label"]


class PhonesInputField(serializers.Field):
    """
    Accepte une liste de numéros additionnels, transmise soit en JSON natif
    (application/json), soit sous forme de chaîne JSON (multipart/form-data).
    Chaque élément peut être une chaîne ("+225…") ou un objet
    {"number": "+225…", "label": "Mobile"}.
    """

    def to_representation(self, value):
        return value

    def to_internal_value(self, data):
        if isinstance(data, str):
            try:
                data = json.loads(data or "[]")
            except json.JSONDecodeError:
                raise serializers.ValidationError("Format JSON invalide.")
        if not isinstance(data, list):
            raise serializers.ValidationError("Une liste est attendue.")
        result = []
        for item in data:
            if isinstance(item, str):
                number = item.strip()
                label = ""
            elif isinstance(item, dict):
                number = str(item.get("number", "")).strip()
                label = str(item.get("label", "")).strip()
            else:
                continue
            if number:
                result.append({"number": number, "label": label})
        return result


def directory_only(client, request):
    from apps.common.access import effective_data_scope, DataScope, get_user_agency_ids

    user = getattr(request, "user", None)
    if not user or not user.is_authenticated:
        return True
    if user.is_group_level:
        return False
    if client.tenant_id != user.tenant_id:
        return True
    if not hasattr(request, "_client_directory_scope"):
        scope = effective_data_scope(user)
        request._client_directory_scope = (scope, set(get_user_agency_ids(user)) if scope == DataScope.AGENCY else set())
    scope, agencies = request._client_directory_scope
    if scope == DataScope.AGENCY:
        return client.agency_id not in agencies
    if scope == DataScope.OWN:
        return client.created_by_id != user.pk
    return scope != DataScope.TENANT


class ClientListSerializer(serializers.ModelSerializer):
    """Liste allégée — sans scans ni détails KYC complets."""

    display_name = serializers.CharField(read_only=True)

    def to_representation(self, instance):
        data = super().to_representation(instance)
        if directory_only(instance, self.context.get("request")):
            return {key: data[key] for key in ("id", "reference", "client_type", "display_name", "agency")}
        return data

    class Meta:
        model = Client
        fields = [
            "id", "reference", "client_type", "display_name", "agency",
            "phone", "email", "city", "kyc_status", "is_active",
            "cbs_client_id", "cbs_account_number",
            "cbs_point_of_service_name", "cbs_credit_limit", "cbs_limit_currency", "cbs_limit_as_of",
            "created_at",
        ]
        read_only_fields = fields


class ClientSerializer(serializers.ModelSerializer):
    display_name = serializers.CharField(read_only=True)
    phones = ClientPhoneSerializer(many=True, read_only=True)
    additional_phones = PhonesInputField(write_only=True, required=False)
    configuration_application = serializers.UUIDField(write_only=True, required=False)
    independent_review = serializers.BooleanField(write_only=True, required=False)
    kyc_reviewer = serializers.SerializerMethodField()

    def get_kyc_reviewer(self, client):
        reviewer = client.kyc_reviewed_by
        return (reviewer.get_full_name() or reviewer.username) if reviewer else None

    def validate_signing_mandates(self, value):
        from .mandates import validate_mandates

        return validate_mandates(value, self.instance.signing_mandates if self.instance else [])

    def get_fields(self):
        fields = super().get_fields()
        for key in ("civility", "marital_status", "id_document_type", "manager_id_document_type", "legal_form"):
            fields[key] = serializers.CharField(required=False, allow_blank=True, max_length=Client._meta.get_field(key).max_length)
        return fields

    class Meta:
        model = Client
        fields = [
            "id", "reference", "client_type", "display_name", "agency",
            # Personne physique
            "civility", "first_name", "last_name", "birth_date",
            "birth_country", "birth_city", "cbs_birth_place", "country", "marital_status", "nationality",
            "profession",
            "id_document_type", "national_id", "id_document_issue_date",
            "id_document_expiry_date", "id_document_scan", "photo",
            # Conjoint
            "spouse_last_name", "spouse_first_name", "spouse_phone",
            "spouse_profession",
            # Parents
            "father_last_name", "father_first_name",
            "mother_last_name", "mother_first_name",
            # Personne morale
            "company_name", "sigle", "legal_form", "ifu", "ninea", "rccm",
            "incorporation_date", "signing_mandates",
            "ifu_scan", "rccm_scan",
            "manager_last_name", "manager_first_name", "manager_phone",
            "manager_email", "manager_address", "manager_id_document_type",
            "manager_id_document_number", "manager_id_document_issue_date",
            "manager_id_document_expiry_date", "manager_id_document_scan",
            "manager_position", "manager_birth_date", "manager_birth_country",
            "manager_birth_city",
            # Coordonnées communes
            "phone", "email", "address", "city", "postal_box", "head_office",
            "phones", "additional_phones",
            # Core Banking (mapping 1:1 situation adhérent)
            "cbs_client_id", "cbs_account_number", "cbs_full_name",
            "cbs_order_number", "cbs_profession_id", "cbs_nationality_id",
            "cbs_sector_id", "cbs_client_type_id", "cbs_zone_id",
            "cbs_savings_product_id", "cbs_signature_count", "cbs_distance",
            "cbs_registration_date", "cbs_creation_date", "cbs_credit_limit", "cbs_limit_currency", "cbs_limit_as_of",
            "cbs_est_valide", "cbs_point_of_service_id",
            "cbs_point_of_service_name", "cbs_external_id",
            "cbs_context", "cbs_message", "cbs_synced_at", "cbs_situation",
            # KYC / statut
            "reference_under_review",
            "kyc_status", "kyc_validated_at", "kyc_reviewer", "independent_review", "is_active", "custom_fields", "configuration_application",
            "created_at", "updated_at",
        ]
        read_only_fields = [
            "id", "reference", "reference_under_review", "is_active", "created_at", "updated_at", "kyc_validated_at",
            "cbs_client_id", "cbs_account_number", "cbs_full_name", "cbs_order_number", "cbs_profession_id",
            "cbs_nationality_id", "cbs_sector_id", "cbs_client_type_id",
            "cbs_zone_id", "cbs_savings_product_id", "cbs_signature_count",
            "cbs_distance", "cbs_registration_date", "cbs_creation_date",
            "cbs_credit_limit", "cbs_limit_currency", "cbs_limit_as_of", "cbs_est_valide",
            "cbs_point_of_service_id", "cbs_point_of_service_name",
            "cbs_external_id", "cbs_context", "cbs_message",
            "cbs_synced_at", "cbs_situation", "cbs_birth_place",
        ]

    def to_representation(self, instance):
        if self.context.get("request") and directory_only(instance, self.context["request"]):
            return ClientListSerializer(instance, context=self.context).data
        data = super().to_representation(instance)
        # Remplace les URLs MinIO brutes (AccessDenied navigateur) par le proxy API.
        from apps.common.storage_urls import CLIENT_FILE_FIELDS, client_file_url

        request = self.context.get("request")
        for field in CLIENT_FILE_FIELDS:
            data[field] = client_file_url(instance, field, request=request)
        return data

    def validate(self, attrs):
        from apps.common.upload_validation import validate_attrs_uploads

        if {"cbs_client_id", "cbs_account_number"} & self.initial_data.keys():
            raise serializers.ValidationError("Utilisez le rapprochement CBS pour enregistrer une identité bancaire confirmée.")
        attrs = validate_attrs_uploads(attrs, self.context, check_quota=True)
        client_type = attrs.get("client_type") or getattr(
            self.instance, "client_type", None
        )
        if client_type in (
            Client.ClientType.CORPORATE,
            Client.ClientType.PROFESSIONAL,
        ):
            if not attrs.get("company_name", getattr(self.instance, "company_name", "")):
                raise serializers.ValidationError(
                    {
                        "company_name": (
                            "Obligatoire pour une personne morale ou un groupement."
                        )
                    }
                )
        else:
            if attrs.get("signing_mandates") or (self.instance and self.instance.signing_mandates and "signing_mandates" not in attrs):
                raise serializers.ValidationError({"signing_mandates": "Les mandats d’entreprise ou de groupement doivent être retirés pour une personne physique."})
            has_name = attrs.get("last_name", getattr(self.instance, "last_name", ""))
            if not has_name:
                raise serializers.ValidationError(
                    {"last_name": "Obligatoire pour une personne physique."}
                )
        from apps.common.tenancy import get_current_tenant_id
        from apps.configuration.forms_catalog import validate_custom_values
        from .compliance import client_configuration, dossier_configuration

        configuration_application = attrs.pop("configuration_application", None)
        request_review = attrs.pop("independent_review", False)
        candidate = copy(self.instance) if self.instance else Client(tenant_id=get_current_tenant_id())
        for key, value in attrs.items():
            if key != "additional_phones":
                setattr(candidate, key, value)
        if not candidate.agency_id:
            candidate.agency = getattr(getattr(self.context.get("request"), "user", None), "agency", None)
        config = dossier_configuration(self.context.get("request"), getattr(self.instance, "pk", None), configuration_application) if configuration_application else client_configuration(candidate)
        for key in ("civility", "marital_status", "id_document_type", "manager_id_document_type", "legal_form"):
            if key not in attrs or not attrs[key] or self.instance and attrs[key] == getattr(self.instance, key):
                continue
            reference = "id_document_type" if key == "manager_id_document_type" else key
            if attrs[key] not in {entry["code"] for entry in config["references"][reference] if entry["active"]}:
                raise serializers.ValidationError({key: "Code inconnu ou désactivé dans les référentiels applicables."})
        if "custom_fields" in attrs:
            try:
                attrs["custom_fields"] = validate_custom_values(config["forms"]["client_fields"], attrs["custom_fields"],
                    previous=getattr(self.instance, "custom_fields", {}) or {})
            except DjangoValidationError as exc:
                raise serializers.ValidationError({"custom_fields": exc.messages}) from exc
            candidate.custom_fields = attrs["custom_fields"]
        self._validate_kyc(attrs, candidate, config, request_review)
        return attrs

    def _validate_kyc(self, attrs, candidate, config, request_review):
        from .compliance import kyc_failures, prepared_kyc_fields

        previous = self.instance
        user = getattr(self.context.get("request"), "user", None)
        evidence_changed = previous is None or any(
            isinstance(value, UploadedFile) or value != getattr(previous, key)
            for key, value in attrs.items() if key not in {"kyc_status", "additional_phones"}
        )
        if previous is not None and "additional_phones" in attrs and not evidence_changed:
            old = sorted(previous.phones.values_list("number", "label"))
            new = sorted((phone["number"], phone.get("label", "")) for phone in attrs["additional_phones"])
            evidence_changed = old != new
        validating = attrs.get("kyc_status") == "VALIDATED"
        if evidence_changed:
            for field, value in prepared_kyc_fields(candidate, user).items():
                setattr(candidate, field, value)
                attrs[field] = value
        strict = config["kyc"].get("independent_review", False)
        giving_visa = request_review or (strict and validating)
        if giving_visa:
            if not user or not user.has_perm("clients.validate_client_kyc"):
                raise PermissionDenied("Le droit de visa KYC indépendant est requis.")
            if evidence_changed or not previous.kyc_prepared_by_id or user.pk in (previous.kyc_prepared_by_id, previous.created_by_id):
                raise serializers.ValidationError({"kyc_status": "Le visa doit être donné par une personne distincte de celle qui a créé ou préparé la fiche, après enregistrement des pièces."})
            attrs["kyc_status"] = candidate.kyc_status = "VALIDATED"
            attrs["kyc_reviewed_by"] = candidate.kyc_reviewed_by = user
        elif candidate.kyc_status == "VALIDATED" and strict and not candidate.kyc_reviewed_by_id:
            attrs["kyc_status"] = candidate.kyc_status = "PENDING"
        if candidate.kyc_status == "VALIDATED":
            legacy_validation = validating and not candidate.kyc_reviewed_by_id
            if giving_visa or legacy_validation or not previous or previous.kyc_status != "VALIDATED":
                candidate.kyc_validated_at = timezone.localdate()
                attrs["kyc_validated_at"] = candidate.kyc_validated_at
            failures = kyc_failures(candidate, configuration=config)
            if failures:
                raise serializers.ValidationError({"kyc_status": failures})
        else:
            attrs["kyc_reviewed_by"] = None
            attrs["kyc_validated_at"] = None

    def _sync_phones(self, client, phones):
        for entry in phones:
            ClientPhone.objects.create(
                client=client, number=entry["number"], label=entry.get("label", "")
            )

    @transaction.atomic
    def create(self, validated_data):
        from apps.common.tenancy import get_current_tenant_id
        from apps.tenants.models import Tenant
        from .cbs_services import ensure_distinct_identity
        tenant_id = getattr(validated_data.get("tenant"), "pk", None) or get_current_tenant_id()
        Tenant.objects.select_for_update().only("pk").get(pk=tenant_id)
        ensure_distinct_identity(tenant_id, validated_data)
        phones = validated_data.pop("additional_phones", None)
        client = super().create(validated_data)
        if phones:
            self._sync_phones(client, phones)
        return client

    @transaction.atomic
    def update(self, instance, validated_data):
        from apps.tenants.models import Tenant
        from .cbs_services import ensure_distinct_identity
        if any(key in validated_data and validated_data[key] != getattr(instance, key) for key in ("national_id", "rccm", "ifu", "client_type")):
            Tenant.objects.select_for_update().only("pk").get(pk=instance.tenant_id)
            fields = {key: validated_data.get(key, getattr(instance, key)) for key in ("national_id", "rccm", "ifu", "client_type")}
            ensure_distinct_identity(instance.tenant_id, fields, exclude_pk=instance.pk)
        phones = validated_data.pop("additional_phones", None)
        client = super().update(instance, validated_data)
        if phones is not None:
            instance.phones.all().delete()
            self._sync_phones(client, phones)
        return client
