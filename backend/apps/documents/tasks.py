"""Tâches Celery — GED (alertes expiration + purge soft-delete)."""
import logging
from datetime import timedelta

from celery import shared_task
from django.conf import settings
from django.db import transaction
from django.utils import timezone

logger = logging.getLogger("finflow")


@shared_task(ignore_result=True, soft_time_limit=120, time_limit=180)
def notify_expiring_documents():
    """Journalise les documents expirant sous 30 jours (hook alertes)."""
    from apps.documents.models import Document

    horizon = timezone.now().date() + timedelta(days=30)
    qs = Document.all_tenants.filter(
        category__tracks_expiry=True,
        expiry_date__isnull=False,
        expiry_date__lte=horizon,
    )
    count = qs.count()
    logger.info("GED : %s document(s) à échéance ≤ 30 j", count)
    return count


@shared_task(ignore_result=True, soft_time_limit=300, time_limit=360)
def purge_soft_deleted_documents():
    """
    Purge hard des documents soft-deleted au-delà de la rétention
    (GED_SOFT_DELETE_RETENTION_DAYS, défaut 90).
    """
    from apps.documents.models import Document
    from apps.documents.quotas import bump_ged_usage, delete_unused_file_after_commit

    days = int(getattr(settings, "GED_SOFT_DELETE_RETENTION_DAYS", 90) or 90)
    cutoff = timezone.now() - timedelta(days=days)
    targets = list(
        Document.including_deleted.filter(
            is_deleted=True, deleted_at__lt=cutoff
        ).order_by("deleted_at").values_list("pk", flat=True)[:500]
    )
    purged = 0
    for doc_id in targets:
        try:
            with transaction.atomic():
                doc = Document.including_deleted.select_for_update().filter(
                    pk=doc_id, is_deleted=True, deleted_at__lt=cutoff
                ).first()
                if doc is None:
                    continue
                delete_unused_file_after_commit(doc.file)
                tenant_id, size = doc.tenant_id, doc.size_bytes
                doc.delete()
                bump_ged_usage(tenant_id, -size)
        except Exception:  # noqa: BLE001
            logger.exception("Purge GED échouée id=%s", doc_id)
            continue
        purged += 1
    logger.info("GED purge soft-delete : %s document(s)", purged)
    return purged
