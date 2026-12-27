"""Tâches Celery — génération de contrats."""
import logging

from celery import shared_task
from django.core.exceptions import PermissionDenied

from apps.common.tenancy import tenant_context

logger = logging.getLogger("finflow")


@shared_task(bind=True, ignore_result=False, soft_time_limit=240, time_limit=300)
def generate_contract_task(
    self,
    application_id: str,
    template_id: str,
    user_id: str,
    extra_values: dict | None = None,
    tenant_id: str | None = None,
    surety_engagement_id: str | None = None,
    replaces: str | None = None,
    revision_reason: str = "",
    signatory_ids: list | None = None,
    surety_signatory_ids: list | None = None,
):
    """Génère un contrat hors requête HTTP."""
    from apps.accounts.models import User
    from apps.contracts.access import visible_contract_applications
    from apps.contracts.context import build_context
    from apps.contracts.models import ContractTemplate
    from apps.contracts.rendering import ContractRenderError, render_template
    from apps.contracts.versions import store_contract_version

    extra_values = extra_values or {}
    with tenant_context(tenant_id):
        try:
            user = User.objects.get(pk=user_id)
            if not user.has_perm("contracts.add_generatedcontract"):
                raise PermissionDenied("Le droit de générer le contrat est requis.")
            application = visible_contract_applications(user).select_related(
                "client", "client__agency", "product", "agency", "tenant"
            ).prefetch_related("client__phones").get(pk=application_id)
            template = ContractTemplate.all_tenants.get(pk=template_id, tenant_id=application.tenant_id)
            from apps.contracts.requirements import template_for_application
            template = template_for_application(application, template)
            from apps.contracts.services import assert_surety_generation

            assert_surety_generation(template, surety_engagement_id)
        except Exception:
            logger.exception("generate_contract_task : entité introuvable")
            raise

        primary_engagement = None
        if surety_engagement_id:
            from apps.sureties.models import SuretyEngagement

            try:
                primary_engagement = SuretyEngagement.all_tenants.select_related(
                    "surety"
                ).get(pk=surety_engagement_id, application=application, tenant_id=application.tenant_id)
            except SuretyEngagement.DoesNotExist:
                logger.exception(
                    "generate_contract_task : engagement %s introuvable",
                    surety_engagement_id,
                )
                raise

        if not template.applies_to_application(application, engagement=primary_engagement):
            from rest_framework.exceptions import ValidationError

            raise ValidationError({"template": "Ce modèle ne s’applique pas à l’emprunteur ou à la caution de cet acte."})

        context = build_context(
            application,
            extra_values,
            template=template,
            primary_engagement=primary_engagement,
            signatory_ids=signatory_ids,
            surety_signatory_ids=surety_signatory_ids,
        )
        try:
            rendered = render_template(template, context)
        except ContractRenderError:
            logger.exception("Échec rendu contrat app=%s", application_id)
            raise

        gc = store_contract_version(
            application, template, rendered, engagement=primary_engagement,
            context=context, extra_values=extra_values, user=user,
            replaces=replaces, reason=revision_reason,
        )
        return str(gc.id)
