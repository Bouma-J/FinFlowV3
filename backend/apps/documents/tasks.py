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
    from .renewals import refresh_renewals

    return refresh_renewals()



@shared_task(ignore_result=True, soft_time_limit=300, time_limit=360)
def purge_soft_deleted_documents():
    """
    Purge hard des documents soft-deleted au-delà de la rétention
    (GED_SOFT_DELETE_RETENTION_DAYS, défaut 90).
    """
    from apps.documents.models import Document
    from apps.documents.quotas import bump_ged_usage, delete_unused_file_after_commit

    from .preservation import preservation_reason
    from apps.common.tenancy import tenant_context
    days = int(getattr(settings, "GED_SOFT_DELETE_RETENTION_DAYS", 90))
    now = timezone.now()
    targets = Document.including_deleted.filter(is_deleted=True, hold_reason="").order_by(
        "deleted_at", "pk").values_list("pk", "deleted_at", "category__retention_days")
    purged = 0
    for doc_id, deleted_at, retention in targets.iterator():
        retention = days if retention is None else retention
        if not deleted_at or retention <= 0 or deleted_at >= now - timedelta(days=retention):
            continue
        try:
            with transaction.atomic():
                doc = Document.including_deleted.select_for_update().filter(
                    pk=doc_id, is_deleted=True, deleted_at=deleted_at
                ).first()
                if doc is None:
                    continue
                with tenant_context(doc.tenant_id):
                    if preservation_reason(doc):
                        continue
                current = doc.category.retention_days
                current = days if current is None else current
                if current <= 0 or doc.deleted_at >= now - timedelta(days=current):
                    continue
                delete_unused_file_after_commit(doc.file)
                tenant_id, size = doc.tenant_id, doc.size_bytes
                doc.delete()
                bump_ged_usage(tenant_id, -size)
        except Exception:  # noqa: BLE001
            logger.exception("Purge GED échouée id=%s", doc_id)
            continue
        purged += 1
        if purged == 500:
            break
    logger.info("GED purge soft-delete : %s document(s)", purged)
    return purged
