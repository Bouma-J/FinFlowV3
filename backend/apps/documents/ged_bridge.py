"""Indexation de la pièce dossier et de ses versions dans la GED."""
import os

from django.contrib.contenttypes.models import ContentType
from django.db import transaction
from rest_framework.exceptions import ValidationError

from apps.documents.models import Document, DocumentCategory
from apps.documents.quotas import assert_ged_quota, bump_ged_usage, delete_unused_file_after_commit


def credit_document_origin_key(credit_doc):
    return f"credits.CreditDocument:{credit_doc.pk}"


def archive_mirror(document):
    from .preservation import preservation_reason
    reason = preservation_reason(document)
    if reason:
        raise ValidationError(f"{reason} Déposez une nouvelle pièce.")
    document.origin_key = f"{document.origin_key}:v{document.version}"
    document.save(update_fields=["origin_key"])
    document.soft_delete()


@transaction.atomic
def mirror_credit_document_to_ged(credit_doc, *, user=None):
    from apps.credits.models import CreditApplication, CreditDocument
    from apps.documents.category_seed import ensure_core_document_categories

    credit_doc = CreditDocument.all_tenants.select_for_update().get(pk=credit_doc.pk)
    tenant = credit_doc.application.tenant
    origin = credit_document_origin_key(credit_doc)
    existing = Document.including_deleted.select_for_update().filter(tenant=tenant, origin_key=origin).first()
    name = (credit_doc.label or "").strip() or os.path.basename(credit_doc.file.name)
    if existing and not existing.is_deleted and existing.file.name == credit_doc.file.name and existing.name == name:
        return existing

    ensure_core_document_categories(tenant)
    category = DocumentCategory.all_tenants.get(tenant=tenant, code="CREDIT_PIECE")
    doc = Document(
        tenant=tenant, category=category, name=name, origin_key=origin, uploaded_by=user,
        content_type=ContentType.objects.get_for_model(CreditApplication), object_id=credit_doc.application_id,
        file=credit_doc.file.name,
    )
    # Les deux accès référencent la même clé de stockage. Une ancienne entrée
    # conserve ses octets et son historique jusqu'au terme de la rétention GED.
    try:
        doc.compute_hash()
    finally:
        doc.file.close()
    if not existing:
        existing = Document.all_tenants.select_for_update().filter(
            tenant=tenant, category=category, name=name, content_type=doc.content_type,
            object_id=doc.object_id, origin_key="", sha256=doc.sha256,
        ).first()
    if existing:
        if existing.sha256 == doc.sha256 and existing.name == name and not existing.is_deleted:
            old_file = existing.file
            existing.file = doc.file.name
            existing.origin_key = origin
            existing.save(update_fields=["file", "origin_key", "updated_at"])
            if old_file.name != existing.file.name:
                delete_unused_file_after_commit(old_file)
            return existing
        doc.version = existing.version + 1
        doc.uploaded_by_id = existing.uploaded_by_id or doc.uploaded_by_id
        doc.last_file_author = user
        archive_mirror(existing)
    assert_ged_quota(tenant, doc.size_bytes)
    doc.save()
    if existing and existing.pk != doc.pk:
        # La pièce remplacée passe en historique. Conserver sa tâche et son échéance
        # sur la version consultable, même si elle attend encore sa date ou son visa.
        existing.renewals.filter(completed_at__isnull=True).update(document=doc)
    bump_ged_usage(tenant.pk, doc.size_bytes)
    return doc


@transaction.atomic
def unmirror_credit_document_from_ged(credit_doc):
    current = Document.including_deleted.select_for_update().filter(
        tenant_id=credit_doc.tenant_id, origin_key=credit_document_origin_key(credit_doc),
    ).first()
    if current:
        if current.renewals.filter(completed_at__isnull=True).exists():
            raise ValidationError("Traitez le renouvellement ouvert avant de retirer cette pièce.")
        archive_mirror(current)


def index_saved_credit_document(instance, *, user, previous_file=None):
    """Le stockage de fichiers ne participe pas au rollback de la base."""
    try:
        return mirror_credit_document_to_ged(instance, user=user)
    except Exception:
        if instance.file and instance.file.name != getattr(previous_file, "name", None):
            instance.file.storage.delete(instance.file.name)
        raise
