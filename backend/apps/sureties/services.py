"""Services métier — engagements de caution et contrats de cautionnement."""
from __future__ import annotations

from django.db import transaction
from django.utils import timezone
from rest_framework.exceptions import ValidationError

from apps.contracts.context import build_context
from apps.contracts.models import ContractCategory, ContractTemplate, GeneratedContract
from apps.contracts.rendering import ContractRenderError, render_template
from apps.contracts.versions import record_signature, store_contract_version

from .models import SuretyEngagement


@transaction.atomic
def release_engagement(
    engagement: SuretyEngagement, *, user=None, comment: str = ""
) -> SuretyEngagement:
    engagement.refresh_from_db(from_queryset=SuretyEngagement.all_tenants.select_for_update())
    if engagement.status == SuretyEngagement.Status.RELEASED:
        raise ValidationError("Cet engagement est déjà libéré.")
    engagement.status = SuretyEngagement.Status.RELEASED
    engagement.released_at = timezone.now()
    if comment:
        engagement.notes = (
            f"{engagement.notes}\n{comment}".strip()
            if engagement.notes
            else comment
        )
    engagement.save(update_fields=["status", "released_at", "notes", "updated_at"])
    return engagement


@transaction.atomic
def call_engagement(
    engagement: SuretyEngagement, *, user=None, comment: str = ""
) -> SuretyEngagement:
    engagement.refresh_from_db(from_queryset=SuretyEngagement.all_tenants.select_for_update())
    if engagement.status == SuretyEngagement.Status.RELEASED:
        raise ValidationError("Impossible d'appeler une caution déjà libérée.")
    if engagement.status == SuretyEngagement.Status.CALLED:
        raise ValidationError("Cet engagement est déjà en appel.")
    engagement.status = SuretyEngagement.Status.CALLED
    engagement.called_at = timezone.now()
    if comment:
        engagement.notes = (
            f"{engagement.notes}\n{comment}".strip()
            if engagement.notes
            else comment
        )
    engagement.save(update_fields=["status", "called_at", "notes", "updated_at"])
    return engagement


def active_surety_templates(engagement):
    application = engagement.application
    templates = ContractTemplate.objects.filter(
        tenant_id=application.tenant_id, category=ContractCategory.SURETY, is_active=True,
        surety_type__in=["ANY", engagement.surety.surety_type],
    ).order_by("ordering", "name", "pk")
    return [tpl for tpl in templates if tpl.applies_to_application(application, engagement=engagement)]


def _pick_surety_template(engagement, template_id: str | None = None) -> ContractTemplate:
    surety_tpls = active_surety_templates(engagement)
    if template_id:
        for tpl in surety_tpls:
            if str(tpl.pk) == str(template_id):
                return tpl
        raise ValidationError({"template": "Modèle de cautionnement introuvable ou inapplicable à cet engagement."})
    if not surety_tpls:
        raise ValidationError(
            "Aucun modèle de contrat de cautionnement (catégorie SURETY) "
            "actif pour ce dossier. Créez-en un dans Administration → Contrats."
        )
    return surety_tpls[0]


@transaction.atomic
def generate_engagement_contract(
    engagement: SuretyEngagement,
    *,
    user,
    template_id: str | None = None,
    extra_values: dict | None = None,
    replaces=None,
    revision_reason: str = "",
    signatory_ids=None,
    surety_signatory_ids=None,
) -> GeneratedContract:
    """Génère (ou régénère) le contrat de cautionnement lié à un engagement."""
    application = engagement.application
    template = _pick_surety_template(engagement, template_id)
    extra_values = extra_values or {}
    context = build_context(
        application,
        extra_values,
        template=template,
        primary_engagement=engagement,
        signatory_ids=signatory_ids,
        surety_signatory_ids=surety_signatory_ids,
    )

    try:
        rendered = render_template(template, context)
    except ContractRenderError as exc:
        raise ValidationError({"detail": str(exc)}) from exc

    return store_contract_version(
        application, template, rendered, engagement=engagement,
        context=context, extra_values=extra_values, user=user,
        replaces=replaces, reason=revision_reason,
    )


@transaction.atomic
def upload_engagement_signed_contract(
    engagement: SuretyEngagement,
    *,
    signed_file,
    signature_date,
    user,
    notes: str | None = None,
    contract_id=None,
) -> GeneratedContract:
    gc = engagement.active_contract
    if gc is None or gc.application_id != engagement.application_id or gc.tenant_id != engagement.tenant_id:
        raise ValidationError(
            "Générez d'abord le contrat de cautionnement avant de déposer "
            "le scan signé."
        )
    if contract_id is None and gc.replaces_id:
        raise ValidationError("Précisez la version du cautionnement à signer.")
    return record_signature(gc, signed_file=signed_file, signature_date=signature_date, user=user, notes=notes, contract_id=contract_id)
