"""Tâches Celery — audit (rétention)."""
import logging
from datetime import timedelta

from celery import shared_task
from django.conf import settings
from django.utils import timezone

logger = logging.getLogger("finflow")


@shared_task(ignore_result=True, soft_time_limit=600, time_limit=660)
def purge_old_audit_logs():
    """
    Supprime les entrées d'audit plus anciennes que AUDIT_RETENTION_DAYS.
    Par défaut 365 jours. Mettre 0 pour désactiver.
    """
    from apps.audit.models import AuditLog
    from apps.documents.models import Document
    from django.db.models import CharField, Exists, F, OuterRef, Q, Value
    from django.db.models.functions import Cast, Concat, Lower, Replace

    days = int(getattr(settings, "AUDIT_RETENTION_DAYS", 365))
    if days <= 0:
        logger.info("Purge audit désactivée (AUDIT_RETENTION_DAYS=%s)", days)
        return 0
    cutoff = timezone.now() - timedelta(days=days)
    def compact_uuid(field):
        return Replace(Cast(F(field), output_field=CharField()), Value("-"), Value(""))

    held = Document.including_deleted.filter(tenant_id=OuterRef("tenant_id")).exclude(hold_reason="").annotate(
        document_ref=compact_uuid("pk"), target_ref=compact_uuid("object_id"),
        target_label=Concat("content_type__app_label", Value("."), "content_type__model"),
    )
    old = AuditLog.objects.filter(timestamp__lt=cutoff).annotate(
        entry_ref=compact_uuid("object_id"), entry_label=Lower("model_label"),
    )
    on_document = Exists(held.filter(document_ref=OuterRef("entry_ref")))
    on_target = Exists(held.filter(target_ref=OuterRef("entry_ref"), target_label=OuterRef("entry_label")))
    old = old.annotate(held_document=on_document, held_target=on_target).exclude(
        Q(entry_label="documents.document", held_document=True) | Q(held_target=True)
    )
    deleted, _ = old.delete()
    logger.info("Audit : %s lignes purgées (avant %s)", deleted, cutoff.date())
    return deleted
