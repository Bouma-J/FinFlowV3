from pathlib import PurePosixPath

from django.core.files import File
from rest_framework import serializers

from apps.common.storage_urls import file_download_url, presign_file_fields

from .models import Document, DocumentCategory


class DocumentCategorySerializer(serializers.ModelSerializer):
    class Meta:
        model = DocumentCategory
        fields = ["id", "code", "label", "description", "tracks_expiry", "retention_days", "is_active"]
        read_only_fields = ["id"]


class DocumentSerializer(serializers.ModelSerializer):
    category_label = serializers.CharField(source="category.label", read_only=True)
    category_code = serializers.CharField(source="category.code", read_only=True)
    uploaded_by_name = serializers.SerializerMethodField()
    related_type = serializers.SerializerMethodField()
    related_kind = serializers.SerializerMethodField()
    related_label = serializers.SerializerMethodField()
    related_path = serializers.SerializerMethodField()
    file_url = serializers.SerializerMethodField()
    held = serializers.SerializerMethodField()

    def get_held(self, obj):
        return bool(obj.hold_reason)

    class Meta:
        model = Document
        fields = [
            "id",
            "category",
            "category_label",
            "category_code",
            "name",
            "file",
            "file_url",
            "mime_type",
            "size_bytes",
            "sha256",
            "version",
            "verification_status", "verified_by", "verified_at", "verification_comment",
            "issue_date",
            "expiry_date",
            "content_type",
            "object_id",
            "related_type",
            "related_kind",
            "related_label",
            "related_path",
            "uploaded_by",
            "last_file_author",
            "uploaded_by_name",
            "origin_key",
            "is_deleted",
            "held",
            "deleted_at",
            "created_at",
        ]
        read_only_fields = [
            "version",
            "verification_status", "verified_by", "verified_at", "verification_comment",
            "id",
            "mime_type",
            "size_bytes",
            "sha256",
            "uploaded_by",
            "last_file_author",
            "created_at",
            "origin_key",
            "is_deleted",
            "deleted_at",
            "category_code",
            "category_label",
            "uploaded_by_name",
            "related_type",
            "related_kind",
            "related_label",
            "related_path",
            "file_url",
        ]

    def get_uploaded_by_name(self, obj) -> str:
        user = obj.uploaded_by
        if not user:
            return ""
        return user.get_full_name() or user.get_username()

    def get_related_type(self, obj) -> str:
        ct = obj.content_type
        if not ct:
            return ""
        return f"{ct.app_label}.{ct.model}"

    def get_related_kind(self, obj) -> str:
        from .list_filters import related_kind_for

        ct = obj.content_type
        if not ct:
            return "OTHER"
        return related_kind_for(ct.app_label, ct.model)

    def get_related_label(self, obj) -> str:
        if self.get_related_kind(obj) == "OTHER":
            return ""
        related = obj.related_object
        if related is None:
            return ""
        for attr in ("reference", "display_name", "name"):
            val = getattr(related, attr, None)
            if val:
                return str(val)
        return str(related)

    def get_related_path(self, obj) -> str | None:
        """Chemin SPA vers l'objet lié (évite les deep links cassés côté front)."""
        ct = obj.content_type
        if not ct or not obj.object_id:
            return None
        oid = str(obj.object_id)
        key = f"{ct.app_label}.{ct.model}"
        if key == "credits.creditapplication":
            return f"/dossiers/{oid}"
        if key == "guarantees.guaranteereleaserequest":
            return f"/mains-levees/{oid}"
        if key == "guarantees.dationrequest":
            return f"/dations/{oid}"
        if key == "guarantees.dationasset":
            related = obj.related_object
            dation_id = getattr(related, "dation_id", None) if related else None
            if dation_id:
                return f"/dations/{dation_id}"
            return None
        if key == "guarantees.guaranteeformalizationrequest":
            return f"/formalisations/{oid}"
        if key == "guarantees.guarantee":
            return f"/garanties/{oid}"
        if key == "collections.litigationfile":
            related = obj.related_object
            case_id = getattr(related, "case_id", None) if related else None
            if case_id:
                return f"/recouvrement/{case_id}/contentieux/{oid}"
            return None
        if key == "collections.collectioncase":
            return f"/recouvrement/{oid}"
        if key == "clients.client":
            return f"/clients/{oid}"
        if key == "sureties.surety":
            return f"/cautions/{oid}"
        if key == "credits.loan":
            related = obj.related_object
            app_id = getattr(related, "application_id", None) if related else None
            if app_id:
                return f"/dossiers/{app_id}"
            return "/prets"
        return None

    def get_file_url(self, obj) -> str | None:
        return file_download_url(obj.file) if obj.file else None

    def to_representation(self, instance):
        return presign_file_fields(
            super().to_representation(instance), instance, "file"
        )

    def validate_file(self, value):
        from apps.common.upload_validation import validate_uploaded_file

        # Le quota porte sur la variation réelle et est vérifié dans la transaction d’écriture.
        return validate_uploaded_file(value, check_quota=False)

    def validate(self, attrs):
        from apps.common.tenancy import get_current_tenant_id
        from .access import visible_targets
        from .list_filters import related_kind_for

        tenant_id = get_current_tenant_id()
        category = attrs.get("category")
        if category and str(category.tenant_id) != str(tenant_id):
            raise serializers.ValidationError({"category": "Catégorie introuvable dans cette filiale."})
        if self.instance is None or "object_id" in attrs or "content_type" in attrs:
            ct = attrs.get("content_type", getattr(self.instance, "content_type", None))
            pk = attrs.get("object_id", getattr(self.instance, "object_id", None))
            if bool(ct) != bool(pk):
                raise serializers.ValidationError({"object_id": "Le type et l'objet de rattachement doivent être renseignés ensemble."})
            model = ct.model_class() if ct else None
            if ct:
                if model is None or related_kind_for(ct.app_label, ct.model) == "OTHER":
                    raise serializers.ValidationError({"content_type": "Ce type de rattachement GED n'est pas pris en charge."})
                if not visible_targets(model, tenant_id, self.context["request"].user).filter(pk=pk).exists():
                    raise serializers.ValidationError({"object_id": "Objet introuvable dans votre périmètre."})
        return attrs

    def create(self, validated_data):
        from .quotas import save_document_file

        upload = validated_data["file"]
        return save_document_file(Document(**validated_data, mime_type=getattr(upload, "content_type", "") or ""))

    def update(self, instance, validated_data):
        from .quotas import delete_unused_file_after_commit, save_document_file

        upload = validated_data.get("file")
        if upload is None:
            if instance.file and self._target_changed(instance, validated_data):
                return self._reclassify_attachment(instance, validated_data)
            return super().update(instance, validated_data)
        previous_size = instance.size_bytes
        previous_file = instance.file
        instance.version += 1
        for key, value in validated_data.items():
            setattr(instance, key, value)
        instance.mime_type = getattr(upload, "content_type", "") or ""
        saved = save_document_file(instance, previous_size=previous_size)
        delete_unused_file_after_commit(previous_file)
        return saved

    @staticmethod
    def _target_changed(instance, data):
        content_type = data.get("content_type", instance.content_type)
        return (getattr(content_type, "pk", None), data.get("object_id", instance.object_id)) != (
            instance.content_type_id, instance.object_id,
        )

    def _reclassify_attachment(self, instance, data):
        from .credit_storage import CREDIT_DOCUMENT_TARGETS
        from .quotas import delete_unused_file_after_commit

        old_target = instance.content_type
        new_target = data.get("content_type", old_target)
        if not any(ct and ".".join(ct.natural_key()) in CREDIT_DOCUMENT_TARGETS for ct in (old_target, new_target)):
            return super().update(instance, data)
        previous = instance.file
        filename = PurePosixPath(previous.name).name
        # Le contenu, son empreinte et la version GED restent identiques.
        try:
            source = previous.storage.open(previous.name, "rb")
        except FileNotFoundError as exc:
            raise serializers.ValidationError({"file": "Le fichier source est introuvable dans le stockage."}) from exc
        with source:
            saved = super().update(instance, {**data, "file": File(source, name=filename)})
        delete_unused_file_after_commit(previous)
        return saved
