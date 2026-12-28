import json
import re

from django.db import transaction
from functools import cached_property

from rest_framework import serializers

from apps.clients.serializers import PhonesInputField
from apps.common.storage_urls import file_download_url, presign_file_fields
from apps.contracts.access import visible_contract_applications
from apps.contracts.models import GeneratedContract

from .models import Surety, SuretyDocument, SuretyEngagement, SuretyPhone


class EmptyAsNullDecimal(serializers.DecimalField):
    def to_internal_value(self, data):
        if data in ("", None):
            return None
        return super().to_internal_value(data)


class SuretyEngagementSerializer(serializers.ModelSerializer):
    def validate_amount(self, value):
        if value <= 0:
            raise serializers.ValidationError("Le montant de l’engagement doit être strictement positif.")
        return value

    surety_display = serializers.CharField(
        source="surety.display_name", read_only=True
    )
    surety_activity = serializers.CharField(
        source="surety.activity", read_only=True
    )
    surety_type = serializers.CharField(
        source="surety.surety_type", read_only=True
    )
    surety_id_document_scan = serializers.FileField(
        source="surety.id_document_scan", read_only=True
    )
    surety_photo = serializers.ImageField(
        source="surety.photo", read_only=True
    )
    status_display = serializers.CharField(
        source="get_status_display", read_only=True
    )
    engagement_type_display = serializers.CharField(
        source="get_engagement_type_display", read_only=True
    )
    application_reference = serializers.CharField(
        source="application.reference", read_only=True, default=None
    )
    currency = serializers.CharField(source="application.currency", read_only=True)
    client_display = serializers.SerializerMethodField()
    contract_id = serializers.SerializerMethodField()
    contract_status = serializers.SerializerMethodField()
    contract_requires_rectification = serializers.SerializerMethodField()
    contract_status_display = serializers.SerializerMethodField()
    contract_file_url = serializers.SerializerMethodField()
    contract_signed_file_url = serializers.SerializerMethodField()
    contract_template_name = serializers.SerializerMethodField()
    contract_template_id = serializers.SerializerMethodField()

    class Meta:
        model = SuretyEngagement
        fields = [
            "id",
            "surety",
            "surety_display",
            "surety_activity",
            "surety_type",
            "surety_id_document_scan",
            "surety_photo",
            "application",
            "application_reference", "currency",
            "client_display",
            "amount",
            "engagement_type",
            "engagement_type_display",
            "signed_date",
            "status",
            "status_display",
            "notes",
            "released_at",
            "called_at",
            "contract_id",
            "contract_status",
            "contract_requires_rectification",
            "contract_status_display",
            "contract_file_url",
            "contract_signed_file_url",
            "contract_template_name",
            "contract_template_id",
            "created_at",
        ]
        read_only_fields = [
            "id",
            "status",
            "released_at",
            "called_at",
            "created_at",
        ]

    def get_client_display(self, obj) -> str:
        client = getattr(obj.application, "client", None)
        if not client:
            return ""
        return getattr(client, "display_name", str(client))

    @cached_property
    def _can_view_contract_files(self):
        user = getattr(self.context.get("request"), "user", None)
        return bool(user and user.has_perm("contracts.view_generatedcontract"))

    @cached_property
    def _visible_contracts(self):
        user = getattr(self.context.get("request"), "user", None)
        if not user or not any(user.has_perm(perm) for perm in (
            "contracts.view_generatedcontract", "contracts.add_generatedcontract",
            "contracts.change_generatedcontract",
        )):
            return GeneratedContract.objects.none()
        return GeneratedContract.objects.filter(
            application__in=visible_contract_applications(user)
        ).exclude(status=GeneratedContract.Status.CANCELLED)

    def get_contract_id(self, obj):
        return str(self._current_contract.pk) if self._current_contract else None

    def get_contract_status(self, obj):
        c = self._current_contract
        return c.status if c else None

    def get_contract_requires_rectification(self, obj):
        return self._requires_rectification

    def get_contract_status_display(self, obj):
        c = self._current_contract
        return c.get_status_display() if c else None

    def get_contract_file_url(self, obj):
        c = self._current_contract
        return file_download_url(c.file, request=self.context.get("request")) if self._can_view_contract_files and c and c.file else None

    def get_contract_signed_file_url(self, obj):
        c = self._current_contract
        return (
            file_download_url(c.signed_file, request=self.context.get("request"))
            if self._can_view_contract_files and c and c.signed_file
            else None
        )

    def get_contract_template_name(self, obj):
        c = self._current_contract
        return c.template_name if c else None

    def get_contract_template_id(self, obj):
        c = self._current_contract
        return str(c.template_id) if c and c.template_id else None

    def to_representation(self, instance):
        versions = list(
            self._visible_contracts.filter(
                tenant_id=instance.tenant_id, application_id=instance.application_id,
                surety_engagement=instance,
            )
            .only("id", "template_id", "template_name", "status", "file", "signed_file", "signed_at")
            .order_by("-created_at", "-pk")
        )
        self._current_contract = versions[0] if versions else None
        self._requires_rectification = any(c.has_signature for c in versions)
        data = super().to_representation(instance)
        surety = instance.surety
        data["surety_id_document_scan"] = (
            file_download_url(surety.id_document_scan)
            if surety and surety.id_document_scan
            else None
        )
        data["surety_photo"] = (
            file_download_url(surety.photo)
            if surety and surety.photo
            else None
        )
        return data


class SuretyPhoneSerializer(serializers.ModelSerializer):
    class Meta:
        model = SuretyPhone
        fields = ["id", "number", "label"]


class SuretyDocumentSerializer(serializers.ModelSerializer):
    class Meta:
        model = SuretyDocument
        fields = ["id", "title", "file", "created_at"]
        read_only_fields = ["id", "created_at"]

    def to_representation(self, instance):
        return presign_file_fields(
            super().to_representation(instance), instance, "file"
        )


class SuretyExposureSerializer(serializers.ModelSerializer):
    committed_by_currency = serializers.SerializerMethodField()
    available_by_currency = serializers.SerializerMethodField()

    def get_available_by_currency(self, obj):
        from apps.common.access import DataScope, effective_data_scope

        user = getattr(self.context.get("request"), "user", None)
        if not user or (not user.is_group_level and effective_data_scope(user) != DataScope.TENANT):
            return {}
        return {unit: str(value) for unit, value in obj.remaining_limits(obj.committed_by_currency()).items()}

    def get_committed_by_currency(self, obj):
        # Each line in this breakdown must belong to an engagement this reader can see.
        totals = {}
        for engagement in getattr(obj, "visible_engagements", ()):
            if engagement.status in ("ACTIVE", "CALLED"):
                currency = engagement.application.currency
                totals[currency] = totals.get(currency, 0) + engagement.amount
        return {key: str(value) for key, value in sorted(totals.items())}


class SuretyListSerializer(SuretyExposureSerializer):
    """Liste allégée — résumé des engagements ouverts (client / crédit / caution)."""

    display_name = serializers.CharField(read_only=True)
    total_committed = serializers.DecimalField(
        max_digits=18, decimal_places=2, read_only=True
    )
    available_ceiling = serializers.DecimalField(
        max_digits=18, decimal_places=2, read_only=True
    )
    client_display = serializers.SerializerMethodField()
    credit_amount = serializers.SerializerMethodField()
    credit_currency = serializers.SerializerMethodField()
    guaranteed_amount = serializers.SerializerMethodField()

    class Meta:
        model = Surety
        fields = [
            "id", "surety_type", "display_name", "agency", "phone", "city",
            "activity",
            "client_display", "credit_amount", "credit_currency",
            "guaranteed_amount",
            "commitment_ceiling", "ceiling_currency", "additional_ceilings", "available_by_currency", "committed_by_currency", "total_committed", "available_ceiling",
            "is_active", "created_at",
        ]
        read_only_fields = fields

    def _open_engagements(self, obj):
        open_statuses = {SuretyEngagement.Status.ACTIVE, SuretyEngagement.Status.CALLED}
        return [e for e in getattr(obj, "visible_engagements", ()) if e.status in open_statuses]

    def get_client_display(self, obj):
        engagements = self._open_engagements(obj)
        if not engagements:
            return ""
        names = []
        seen = set()
        for eng in engagements:
            client = getattr(eng.application, "client", None)
            if not client:
                continue
            label = (getattr(client, "display_name", None) or str(client)).strip()
            if not label or label in seen:
                continue
            seen.add(label)
            names.append(label)
        if not names:
            return ""
        if len(names) == 1:
            return names[0]
        return f"{names[0]} (+{len(names) - 1})"

    def get_credit_amount(self, obj):
        engagements = self._open_engagements(obj)
        if not engagements:
            return None
        app = engagements[0].application
        if app is None:
            return None
        for attr in ("amount_approved", "amount_proposed", "amount_requested"):
            value = getattr(app, attr, None)
            if value is not None:
                return value
        return None

    def get_credit_currency(self, obj):
        engagements = self._open_engagements(obj)
        if not engagements or engagements[0].application is None:
            return None
        return getattr(engagements[0].application, "currency", None) or None

    def get_guaranteed_amount(self, obj):
        engagements = self._open_engagements(obj)
        if not engagements:
            return None
        if len({e.application.currency for e in engagements}) > 1:
            return None
        return sum(e.amount for e in engagements)


class SuretySerializer(SuretyExposureSerializer):
    def validate_ceiling_currency(self, value):
        value = value.strip().upper()
        if not re.fullmatch("[A-Z]{3}", value):
            raise serializers.ValidationError("Renseignez un code devise de trois lettres.")
        if self.instance and self.instance.ceiling_currency == value:
            return value
        from apps.catalog.cbs_resolve import active_codes
        from apps.catalog.models import Currency
        from apps.common.tenancy import get_current_tenant_id

        codes = active_codes(Currency, get_current_tenant_id())
        if codes and value not in codes:
            raise serializers.ValidationError("Cette devise ne figure pas dans le référentiel actif de la filiale.")
        return value

    def validate_commitment_ceiling(self, value):
        if value < 0:
            raise serializers.ValidationError("Le plafond doit être positif ou nul.")
        return value

    def validate_signing_mandates(self, value):
        from apps.clients.mandates import validate_mandates

        return validate_mandates(value, self.instance.signing_mandates if self.instance else [])

    display_name = serializers.CharField(read_only=True)
    engagements = SuretyEngagementSerializer(
        many=True, read_only=True, source="visible_engagements", default=list,
    )
    phones = SuretyPhoneSerializer(many=True, read_only=True)
    documents = SuretyDocumentSerializer(many=True, read_only=True)
    additional_phones = PhonesInputField(write_only=True, required=False)
    total_committed = serializers.DecimalField(
        max_digits=18, decimal_places=2, read_only=True
    )
    available_ceiling = serializers.DecimalField(
        max_digits=18, decimal_places=2, read_only=True
    )
    monthly_charges = EmptyAsNullDecimal(
        max_digits=18, decimal_places=2, required=False, allow_null=True,
    )
    existing_monthly_payments = EmptyAsNullDecimal(
        max_digits=18, decimal_places=2, required=False, allow_null=True,
    )

    class Meta:
        model = Surety
        fields = [
            "id", "surety_type", "display_name", "name", "agency",
            # Identité physique
            "first_name", "last_name", "birth_date", "birth_country", "birth_city",
            "activity", "marital_status", "matrimonial_regime", "estimated_income",
            "monthly_charges", "existing_monthly_payments",
            # Pièce d'identité
            "id_document_type", "national_id", "id_document_issue_date",
            "id_document_expiry_date", "id_document_scan", "photo",
            # Entreprise
            "company_name", "legal_form", "ifu", "rccm", "signing_mandates",
            "ifu_scan", "rccm_scan", "city",
            # Gérant
            "manager_last_name", "manager_first_name", "manager_phone",
            "manager_email", "manager_address", "manager_id_document_type",
            "manager_id_document_number", "manager_id_document_issue_date",
            "manager_id_document_expiry_date", "manager_id_document_scan",
            "manager_position", "manager_birth_date", "manager_birth_country",
            "manager_birth_city",
            # Coordonnées
            "identifier", "phone", "email", "address",
            "phones", "additional_phones",
            # Documents libres
            "documents",
            # Engagement
            "commitment_ceiling", "ceiling_currency", "additional_ceilings", "available_by_currency", "committed_by_currency", "total_committed", "available_ceiling",
            "is_active", "engagements", "created_at",
        ]
        read_only_fields = ["id", "is_active", "created_at"]

    def validate(self, attrs):
        from apps.common.upload_validation import validate_attrs_uploads

        attrs = validate_attrs_uploads(attrs, self.context, check_quota=True)
        surety_type = attrs.get("surety_type") or getattr(
            self.instance, "surety_type", Surety.SuretyType.PHYSICAL
        )
        additional = attrs.get("additional_ceilings", getattr(self.instance, "additional_ceilings", {}))
        primary = attrs.get("ceiling_currency", getattr(self.instance, "ceiling_currency", ""))
        limit = attrs.get("commitment_ceiling", getattr(self.instance, "commitment_ceiling", 0))
        if additional and (not primary or not limit or primary in additional):
            raise serializers.ValidationError({"additional_ceilings": "Définissez un plafond principal et une devise distincte pour chaque plafond complémentaire."})
        if "additional_ceilings" in attrs:
            from .models import validate_currency_ceilings
            from django.core.exceptions import ValidationError as DjangoValidationError
            if not isinstance(additional, dict):
                raise serializers.ValidationError({"additional_ceilings": "Renseignez les plafonds par devise."})
            try:
                validate_currency_ceilings(additional)
            except DjangoValidationError as exc:
                raise serializers.ValidationError({"additional_ceilings": exc.messages}) from exc
            for unit in additional:
                if not self.instance or unit not in self.instance.additional_ceilings:
                    self.validate_ceiling_currency(unit)
            attrs["additional_ceilings"] = {unit: str(value) for unit, value in additional.items()}
        if surety_type == Surety.SuretyType.MORAL:
            company = attrs.get("company_name") or getattr(
                self.instance, "company_name", ""
            )
            name = attrs.get("name") or getattr(self.instance, "name", "")
            if not (company or name):
                raise serializers.ValidationError(
                    {"company_name": "La raison sociale de la caution est obligatoire."}
                )
        else:
            if attrs.get("signing_mandates", getattr(self.instance, "signing_mandates", [])):
                raise serializers.ValidationError({"signing_mandates": "Les mandats de la caution morale doivent être retirés pour une caution physique."})
            last_name = attrs.get("last_name") or getattr(
                self.instance, "last_name", ""
            )
            name = attrs.get("name") or getattr(self.instance, "name", "")
            if not (last_name or name):
                raise serializers.ValidationError(
                    {"last_name": "Le nom de la caution est obligatoire."}
                )
        if surety_type == Surety.SuretyType.MORAL:
            attrs["marital_status"] = ""
            attrs["matrimonial_regime"] = ""
        else:
            marital = attrs.get(
                "marital_status",
                getattr(self.instance, "marital_status", "") if self.instance else "",
            )
            if marital != "MARRIED":
                attrs["matrimonial_regime"] = ""
        return attrs

    def to_representation(self, instance):
        return presign_file_fields(
            super().to_representation(instance),
            instance,
            "id_document_scan",
            "photo",
            "ifu_scan",
            "rccm_scan",
            "manager_id_document_scan",
        )

    def _sync_phones(self, surety, phones):
        for entry in phones:
            SuretyPhone.objects.create(
                surety=surety, number=entry["number"], label=entry.get("label", "")
            )

    def _save_documents(self, surety):
        request = self.context.get("request")
        if not request:
            return

        raw_delete = request.data.get("delete_document_ids") or "[]"
        if isinstance(raw_delete, str):
            try:
                delete_ids = json.loads(raw_delete or "[]")
            except json.JSONDecodeError:
                delete_ids = []
        else:
            delete_ids = list(raw_delete) if raw_delete else []
        if delete_ids:
            surety.documents.filter(id__in=delete_ids).delete()

        titles = request.data.getlist("document_titles") if hasattr(
            request.data, "getlist"
        ) else request.data.get("document_titles") or []
        if isinstance(titles, str):
            try:
                titles = json.loads(titles or "[]")
            except json.JSONDecodeError:
                titles = [titles] if titles.strip() else []
        from apps.common.upload_validation import validate_uploaded_file

        files = request.FILES.getlist("documents")
        for idx, uploaded in enumerate(files):
            title = ""
            if idx < len(titles):
                title = str(titles[idx] or "").strip()
            if not title:
                title = getattr(uploaded, "name", None) or f"Document {idx + 1}"
            validate_uploaded_file(uploaded, tenant=surety.tenant, check_quota=True)
            SuretyDocument.objects.create(
                surety=surety,
                tenant_id=surety.tenant_id,
                title=title[:200],
                file=uploaded,
            )

    def create(self, validated_data):
        phones = validated_data.pop("additional_phones", None)
        surety = super().create(validated_data)
        if phones:
            self._sync_phones(surety, phones)
        self._save_documents(surety)
        return surety

    @transaction.atomic
    def update(self, instance, validated_data):
        instance = Surety.objects.select_for_update().get(pk=instance.pk)
        ceiling = validated_data.get("commitment_ceiling", instance.commitment_ceiling)
        currency = validated_data.get("ceiling_currency", instance.ceiling_currency)
        if (instance.commitment_ceiling and instance.ceiling_currency and currency != instance.ceiling_currency
                and "commitment_ceiling" not in validated_data):
            raise serializers.ValidationError({"commitment_ceiling": "Renseignez le plafond convenu dans la nouvelle devise."})
        additional = validated_data.get("additional_ceilings", instance.additional_ceilings)
        if (ceiling, currency, additional) != (instance.commitment_ceiling, instance.ceiling_currency, instance.additional_ceilings):
            if additional and (not ceiling or not currency or currency in additional):
                raise serializers.ValidationError({"additional_ceilings": "Les plafonds par devise doivent être distincts et positifs."})
            totals = instance.committed_by_currency()
            instance.commitment_ceiling, instance.ceiling_currency, instance.additional_ceilings = ceiling, currency, additional
            error = instance.exposure_error(totals)
            if error:
                raise serializers.ValidationError({"commitment_ceiling": error})
        phones = validated_data.pop("additional_phones", None)
        surety = super().update(instance, validated_data)
        if phones is not None:
            instance.phones.all().delete()
            self._sync_phones(surety, phones)
        self._save_documents(surety)
        return surety
