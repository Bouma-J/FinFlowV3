import uuid
from datetime import timedelta

from django.db import transaction
from django.http import FileResponse, Http404
from django.shortcuts import redirect
from django.utils import timezone
from rest_framework import status
from rest_framework.decorators import action
from rest_framework.exceptions import ValidationError
from rest_framework.response import Response

from apps.common.storage_urls import (
    file_download_url,
    generate_presigned_upload,
    is_s3_storage,
)
from apps.common.tenancy import get_current_tenant_id
from apps.common.viewsets import TenantScopedViewSet

from .list_filters import apply_document_list_filters
from .access import visible_documents
from .models import Document, DocumentCategory
from .serializers import DocumentCategorySerializer, DocumentSerializer


class DocumentCategoryViewSet(TenantScopedViewSet):
    queryset = DocumentCategory.objects.all()
    serializer_class = DocumentCategorySerializer
    filterset_fields = ["tracks_expiry", "is_active"]
    search_fields = ["code", "label"]


class DocumentViewSet(TenantScopedViewSet):
    queryset = Document.objects.select_related(
        "category", "uploaded_by", "content_type"
    ).all()
    serializer_class = DocumentSerializer
    action_perms = {
        "download": ["documents.view_document"],
        "upload_url": ["documents.add_document"],
        "expiring_soon": ["documents.view_document"],
        "restore": ["documents.change_document"],
        "renewals": ["documents.view_document"],
        "renewal": ["documents.change_document"],
        "renewal_candidates": ["documents.view_document"],
        "verify": ["documents.change_document"],
        "preservation_hold": ["documents.hold_document"],
    }
    filterset_fields = ["category", "content_type", "object_id", "category__code", "verification_status"]
    search_fields = [
        "name",
        "category__label",
        "category__code",
        "uploaded_by__first_name",
        "uploaded_by__last_name",
        "uploaded_by__username",
        "origin_key",
    ]
    ordering_fields = ["created_at", "name", "expiry_date", "size_bytes"]
    ordering = ["-created_at"]

    def get_queryset(self):
        qs = visible_documents(super().get_queryset(), get_current_tenant_id(), self.request.user)
        if getattr(self, "action", None) in (None, "list", "expiring_soon"):
            qs = apply_document_list_filters(qs, self.request)
        return qs

    @action(detail=False, methods=["get"])
    def renewals(self, request):
        from .models import DocumentRenewal
        from .renewals import can_follow
        rows = DocumentRenewal.objects.filter(document__in=self.get_queryset()).select_related("document", "owner")
        if request.query_params.get("status") == "completed":
            rows = rows.filter(completed_at__isnull=False)
        else:
            rows = rows.filter(completed_at__isnull=True)
        if request.query_params.get("mine") == "1":
            rows = rows.filter(owner=request.user)
        page = self.paginate_queryset(rows)
        data = [{
            "id": item.pk, "document": item.document_id, "name": item.document.name,
            "due_date": item.due_date, "mandatory": item.mandatory, "owner": item.owner_id,
            "owner_name": (item.owner.get_full_name() or item.owner.username) if item.owner else "",
            "acknowledged_at": item.acknowledged_at, "completed_at": item.completed_at,
            "can_claim": not item.completed_at and (not item.acknowledged_at or
                (item.owner_id != request.user.pk and not can_follow(item.document, item.owner))),
        } for item in (page if page is not None else rows)]
        return self.get_paginated_response(data) if page is not None else Response(data)

    @action(detail=False, methods=["get"], url_path=r"renewals/(?P<item_id>[0-9a-f-]{36})/candidates")
    def renewal_candidates(self, request, item_id=None):
        from django.shortcuts import get_object_or_404
        from .models import DocumentRenewal
        from .renewals import valid_replacement
        visible = self.get_queryset()
        item = get_object_or_404(DocumentRenewal.objects.filter(document__in=visible), pk=item_id)
        doc = item.document
        candidates = visible.filter(content_type_id=doc.content_type_id, object_id=doc.object_id,
                                    category_id=doc.category_id, verification_status="VERIFIED",
                                    expiry_date__gt=max(item.due_date, timezone.localdate())).order_by("-expiry_date")
        if not doc.object_id:
            candidates = candidates.filter(pk=doc.pk)
        return Response([{"id": d.pk, "name": d.name, "version": d.version, "expiry_date": d.expiry_date}
                         for d in candidates if valid_replacement(item, d)])

    @action(detail=False, methods=["post"], url_path=r"renewals/(?P<item_id>[0-9a-f-]{36})/handle")
    def renewal(self, request, item_id=None):
        from rest_framework import serializers
        from .renewals import handle_renewal
        replacement = request.data.get("replacement")
        if replacement is not None:
            replacement = serializers.UUIDField().run_validation(replacement)
        handle_renewal(self.get_queryset(), item_id, request.user, replacement)
        return Response({"detail": "Renouvellement mis à jour."})

    @transaction.atomic
    def perform_create(self, serializer):
        from .renewals import track_expiry
        if not get_current_tenant_id():
            raise ValidationError("Choisissez la filiale du document.")
        track_expiry(serializer.save(uploaded_by=self.request.user, tenant_id=get_current_tenant_id()))

    def _editable_evidence(self, pk):
        doc = Document.objects.select_for_update().get(pk=pk)
        from .preservation import preservation_reason
        reason = preservation_reason(doc)
        if reason:
            raise ValidationError(f"{reason} Déposez une nouvelle pièce pour la compléter.")
        return doc

    @action(detail=True, methods=["post"], url_path="preservation-hold")
    @transaction.atomic
    def preservation_hold(self, request, pk=None):
        from apps.audit.models import AuditLog
        doc = visible_documents(Document.including_deleted.select_for_update(of=("self",)),
                                get_current_tenant_id(), request.user).filter(pk=pk).first()
        if doc is None:
            raise Http404()
        reason = str(request.data.get("reason") or "").strip()
        state = request.data.get("held")
        if type(state) is not bool or not reason or len(reason) > 1000:
            raise ValidationError("Précisez l’action et un motif de 1 à 1 000 caractères.")
        if bool(doc.hold_reason) != state:
            doc.hold_reason = reason if state else ""
            doc.save(update_fields=["hold_reason", "updated_at"])
            AuditLog.objects.create(tenant_id=doc.tenant_id, user=request.user, action="UPDATE",
                model_label="documents.Document", object_id=str(doc.pk), changes={"preservation": "HOLD" if state else "RELEASE", "reason": reason})
        return Response({"held": bool(doc.hold_reason)})

    @transaction.atomic
    def perform_destroy(self, instance):
        # Soft-delete : rétention fichier + quota jusqu'à purge hard.
        doc = self._editable_evidence(instance.pk)
        if doc.origin_key.startswith("credits.CreditDocument:"):
            raise ValidationError("Retirez cette pièce depuis le dossier de crédit.")
        if doc.renewals.filter(completed_at__isnull=True).exists():
            raise ValidationError("Traitez le renouvellement ouvert avant de retirer cette pièce.")
        doc.soft_delete(user=self.request.user)

    @transaction.atomic
    def perform_update(self, serializer):
        serializer.instance = self._editable_evidence(serializer.instance.pk)
        if (serializer.instance.origin_key.startswith("credits.CreditDocument:") and
                {"file", "name", "category", "content_type", "object_id", "version"} & serializer.validated_data.keys()):
            raise ValidationError("Modifiez le fichier et son libellé depuis le dossier de crédit.")
        provenance = {}
        if "file" in serializer.validated_data:
            provenance["last_file_author"] = self.request.user
            if not serializer.instance.uploaded_by_id:
                provenance["uploaded_by"] = self.request.user
        from .renewals import track_expiry
        track_expiry(serializer.save(verification_status="PENDING", verified_by=None, verified_at=None, verification_comment="", **provenance))

    @action(detail=True, methods=["post"])
    def verify(self, request, pk=None):
        from django.db import transaction

        with transaction.atomic():
            doc = self.get_object()
            doc = self._editable_evidence(doc.pk)
            state = request.data.get("status")
            comment = str(request.data.get("comment") or "").strip()
            if state not in ("VERIFIED", "REJECTED") or not comment:
                raise ValidationError("Choisissez vérifié ou rejeté et précisez les contrôles effectués.")
            if state == "VERIFIED" and (not doc.file or (doc.expiry_date and doc.expiry_date < timezone.now().date())):
                raise ValidationError("Un document absent ou expiré ne peut être vérifié.")
            if state == "VERIFIED" and doc.content_type and doc.content_type.natural_key() == ("credits", "creditapplication"):
                from apps.credits.models import CreditApplication
                from apps.credits.instruction_policy import get_instruction_policy
                from .verification import independent_verifier

                application = CreditApplication.all_tenants.filter(pk=doc.object_id, tenant_id=doc.tenant_id).first()
                if not application:
                    raise ValidationError("Le dossier de cette pièce est introuvable.")
                policy = get_instruction_policy(doc.tenant_id, application=application)
                if policy.require_independent_document_verifier and not independent_verifier(doc, request.user.pk):
                    raise ValidationError("Un déposant identifié et un vérificateur distinct du déposant et du dernier remplaçant sont requis.")
            doc.verification_status = state
            doc.verified_by = request.user
            doc.verified_at = timezone.now()
            doc.verification_comment = comment
            doc.save()
            return Response(self.get_serializer(doc).data)

    @action(detail=True, methods=["post"])
    @transaction.atomic
    def restore(self, request, pk=None):
        """Restaure un document soft-deleted (droit change_document)."""
        doc = visible_documents(Document.including_deleted.select_for_update(of=("self",)).filter(pk=pk), get_current_tenant_id(), request.user).first()
        if doc is None:
            raise Http404()
        if not doc.is_deleted:
            return Response({"detail": "Document déjà actif."})
        if doc.origin_key.startswith("credits.CreditDocument:"):
            raise ValidationError("Cette version appartient à l’historique du dossier de crédit.")
        doc.restore(user=request.user)
        return Response(DocumentSerializer(doc, context={"request": request}).data)

    @action(detail=True, methods=["get"])
    def download(self, request, pk=None):
        """URL de téléchargement (présignée S3) ou redirection locale."""
        doc = self.get_object()
        if not doc.file:
            raise Http404("Aucun fichier.")
        url = file_download_url(doc.file, expires=3600)
        if not url:
            raise Http404("Aucun fichier.")
        if request.query_params.get("redirect") == "1":
            return redirect(url)
        return Response({"url": url, "name": doc.name, "expires_in": 3600})

    @action(detail=False, methods=["post"])
    def upload_url(self, request):
        """
        URL PUT présignée pour upload direct vers MinIO/S3.
        Corps : {filename, size, content_type?, category?}. La taille exacte est
        exigée et signée pour que S3/MinIO refuse un PUT d'une autre taille.
        """
        if not is_s3_storage():
            raise ValidationError(
                "L'upload présigné n'est disponible qu'avec STORAGE_BACKEND=s3."
            )
        filename = (request.data.get("filename") or "upload.bin").strip()
        size = request.data.get("size")
        try:
            if isinstance(size, bool) or size is None or str(size).strip() == "":
                raise ValueError
            size_int = int(size)
            if str(size_int) != str(size).strip() or size_int <= 0:
                raise ValueError
        except (TypeError, ValueError):
            raise ValidationError(
                {"size": "Indiquez la taille exacte du fichier en octets."}
            )
        from apps.common.upload_validation import assert_upload_meta

        filename = assert_upload_meta(filename=filename, size=size_int)
        from apps.common.scoped import require_tenant_id
        tenant_id = require_tenant_id()
        from apps.documents.quotas import assert_ged_quota
        from apps.tenants.models import Tenant

        tenant = Tenant.objects.get(pk=tenant_id)
        assert_ged_quota(tenant, size_int)
        content_type = (
            request.data.get("content_type") or "application/octet-stream"
        )
        from apps.common.files import safe_filename

        raw_category = (request.data.get("category") or "misc").strip()
        category = safe_filename(raw_category.replace("/", "_")) or "misc"
        key = f"documents/{tenant_id}/{category}/{uuid.uuid4().hex}_{filename}"
        payload = generate_presigned_upload(
            key=key, content_type=content_type, size_bytes=size_int, expires=900
        )
        if not payload:
            raise ValidationError("Impossible de générer l'URL présignée.")
        return Response(payload, status=status.HTTP_201_CREATED)

    @action(detail=False, methods=["get"])
    def expiring_soon(self, request):
        """Documents dont l'expiration approche (30 jours) ou est dépassée."""
        horizon = timezone.now().date() + timedelta(days=30)
        qs = self.get_queryset().filter(
            category__tracks_expiry=True,
            expiry_date__isnull=False,
            expiry_date__lte=horizon,
        ).order_by("expiry_date")
        page = self.paginate_queryset(qs)
        serializer = self.get_serializer(page or qs, many=True)
        if page is not None:
            return self.get_paginated_response(serializer.data)
        return Response(serializer.data)
