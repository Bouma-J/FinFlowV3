"""Tâches Celery — Core Banking (rejeux)."""
import logging

from celery import shared_task
from django.db import transaction

logger = logging.getLogger("finflow")


@transaction.atomic
def _record_portfolio_error(tenant_id, connector_id, error=None):
    from .models import CoreBankingConnector

    connector = CoreBankingConnector.all_tenants.select_for_update().filter(pk=connector_id, tenant_id=tenant_id).first()
    if connector is None:
        return
    rules = dict(connector.mapping_rules or {})
    if error is not None:
        rules["portfolio_import_error"] = str(error)[:240]
    elif "portfolio_import_error" in rules:
        del rules["portfolio_import_error"]
    else:
        return
    connector.mapping_rules = rules
    connector.save(update_fields=["mapping_rules", "updated_at"])


@shared_task(
    ignore_result=True,
    soft_time_limit=1800,
    time_limit=1860,
)
def import_cbs_portfolio_task(
    tenant_id: str, connector_id: str = "", loan_refs=None
):
    """Importe les crédits CBS existants et constitue les dossiers recouvrement."""
    from apps.common.tenancy import tenant_context
    from apps.corebanking.models import CoreBankingConnector
    from apps.corebanking.portfolio_import import import_cbs_portfolio

    try:
        with tenant_context(tenant_id):
            connector = None
            if connector_id:
                connector = CoreBankingConnector.objects.get(pk=connector_id)
            stats = import_cbs_portfolio(
                tenant_id, connector=connector, loan_refs=loan_refs
            )
            if connector is not None:
                _record_portfolio_error(tenant_id, connector_id)
    except Exception as exc:  # noqa: BLE001
        logger.exception(
            "Import portefeuille CBS filiale %s échoué", tenant_id
        )
        try:
            if connector_id:
                _record_portfolio_error(tenant_id, connector_id, exc)
        except Exception:  # noqa: BLE001
            logger.exception(
                "Impossible d'enregistrer l'échec d'import CBS filiale %s",
                tenant_id,
            )
        return {
            "errors": [
                {
                    "error": (
                        "Import CBS interrompu : connecteur indisponible "
                        "ou réponse invalide."
                    )
                }
            ]
        }
    logger.info("Import portefeuille CBS filiale %s : %s", tenant_id, stats)
    return stats


@shared_task(ignore_result=True, soft_time_limit=600, time_limit=660)
def retry_cbs_integrations(limit: int = 50):
    """Rejoue les opérations CBS marquées RETRY."""
    from apps.corebanking.models import IntegrationLog
    from apps.corebanking.services import resolve_active_connector, send_operation

    logs = list(
        IntegrationLog.all_tenants.filter(status=IntegrationLog.Status.RETRY)
        # Une recherche d'identité est rejouée par l'agent pour obtenir un résultat frais.
        .exclude(operation__in=["SUBMIT_CREDIT", "LOOKUP_ONBOARDING_CLIENT"])
        .select_related("connector")
        .order_by("created_at")[:limit]
    )
    done = 0
    for log in logs:
        try:
            connector = resolve_active_connector(log.tenant_id, expected=log.connector)
            send_operation(
                connector,
                log.operation,
                log.request_payload or {},
                log.idempotency_key or "",
            )
            done += 1
        except Exception:  # noqa: BLE001
            logger.exception("Échec retry CBS log=%s", log.id)
    logger.info("CBS retry : %s opérations rejouées", done)
    return done
