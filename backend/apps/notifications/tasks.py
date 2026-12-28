"""Tâches Celery pour l'envoi asynchrone des notifications."""
import logging

from celery import shared_task

from apps.common.tenancy import tenant_context

logger = logging.getLogger("finflow")


@shared_task(ignore_result=True, soft_time_limit=120, time_limit=180)
def send_step_opened_emails(instance_id: str, order: int):
    from apps.workflow.models import ApprovalTask, WorkflowInstance

    from .services import notify_step_opened

    try:
        instance = WorkflowInstance.all_tenants.select_related(
            "tenant", "definition"
        ).get(pk=instance_id)
    except WorkflowInstance.DoesNotExist:
        logger.warning("WorkflowInstance %s introuvable pour notification", instance_id)
        return

    # all_tenants : le worker Celery n'a pas de contexte tenant HTTP.
    tasks = ApprovalTask.all_tenants.filter(
        instance=instance,
        step__order=order,
        status=ApprovalTask.Status.PENDING,
    ).select_related("step", "step__required_group")
    if instance.status != WorkflowInstance.Status.IN_PROGRESS:
        return
    with tenant_context(instance.tenant_id):
        seen_steps = set()
        for task in tasks.order_by("step_id", "pk"):
            if task.step_id in seen_steps:
                continue
            seen_steps.add(task.step_id)
            notify_step_opened(instance, task.step, task=task)


@shared_task(ignore_result=True, soft_time_limit=120, time_limit=180)
def send_workflow_outcome_email(instance_id: str, outcome: str):
    from apps.workflow.models import WorkflowInstance

    from .services import notify_workflow_outcome

    try:
        instance = WorkflowInstance.all_tenants.select_related(
            "tenant", "definition"
        ).prefetch_related("tasks", "tasks__acted_by").get(pk=instance_id)
    except WorkflowInstance.DoesNotExist:
        logger.warning("WorkflowInstance %s introuvable pour notification", instance_id)
        return

    if instance.status == outcome:
        with tenant_context(instance.tenant_id):
            notify_workflow_outcome(instance, outcome)


@shared_task(ignore_result=True, soft_time_limit=120, time_limit=180)
def retry_workflow_notifications():
    """Régénérer les événements encore applicables avec les habilitations du jour."""
    from django.utils import timezone
    from apps.workflow.models import ApprovalTask, WorkflowInstance
    from .models import NotificationLog
    from .services import notify_step_opened, notify_workflow_outcome

    due = NotificationLog.all_tenants.filter(status="FAILED", retry_at__lte=timezone.now(), attempts__lt=3)
    for log in due.order_by("retry_at")[:100]:
        instance = WorkflowInstance.all_tenants.filter(pk=log.workflow_instance_id, tenant_id=log.tenant_id).first()
        with tenant_context(log.tenant_id):
            if instance and log.approval_task_id and instance.status == "IN_PROGRESS":
                task = ApprovalTask.all_tenants.filter(pk=log.approval_task_id, instance=instance, status="PENDING").first()
                if task:
                    notify_step_opened(instance, task.step, task=task)
            elif instance and log.event_key and log.event_key.startswith("outcome:"):
                outcome = log.event_key.split(":")[2]
                if instance.status == outcome:
                    notify_workflow_outcome(instance, outcome)
            # Arrêt si le recalcul a écarté cet envoi (étape terminée, préférence modifiée).
            due.filter(pk=log.pk, attempts=log.attempts).update(
                status="SKIPPED", retry_at=None, error_message="Envoi devenu inapplicable.",
            )
