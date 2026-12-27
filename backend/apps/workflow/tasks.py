"""Tâches Celery — workflow (SLA)."""
import logging

from celery import shared_task
from django.utils import timezone

logger = logging.getLogger("finflow")


@shared_task(ignore_result=True, soft_time_limit=120, time_limit=180)
def flag_sla_breaches():
    """Repère les tâches d'approbation hors SLA et notifie (dédup 24 h)."""
    from django.db.models import Exists, OuterRef
    from apps.notifications.services import notify_sla_breach, recent_sla_alerts
    from apps.workflow.models import ApprovalTask

    now = timezone.now()
    overdue = (
        ApprovalTask.all_tenants.filter(
            status=ApprovalTask.Status.PENDING,
            instance__status="IN_PROGRESS",
            due_at__isnull=False,
            due_at__lt=now,
        )
        .select_related(
            "step",
            "step__required_group",
            "instance",
            "instance__tenant",
        )
        .exclude(tenant__notification_settings__enabled=False)
        .filter(~Exists(recent_sla_alerts(now).filter(approval_task_id=OuterRef("pk"))))
        .order_by("due_at", "pk")[:200]
    )
    notified = 0
    for task in overdue:
        try:
            log = notify_sla_breach(task)
            if log and log.status == log.Status.SENT:
                notified += 1
        except Exception:  # noqa: BLE001
            logger.exception("Échec notification SLA task=%s", task.id)
    logger.info("SLA : %s notifications envoyées", notified)
    return notified
