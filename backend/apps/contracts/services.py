"""Logique métier : statut de contractualisation et blocage de la mise en place."""
from __future__ import annotations


def assert_surety_generation(template, engagement_id) -> None:
    """Un cautionnement se génère depuis l'engagement, pas depuis le dossier."""
    from rest_framework.exceptions import ValidationError

    from .models import ContractCategory

    if engagement_id and template.category != ContractCategory.SURETY:
        raise ValidationError({"surety_engagement": "Un engagement exige un modèle de cautionnement."})
    if (
        getattr(template, "category", "") == ContractCategory.SURETY
        and not engagement_id
    ):
        raise ValidationError(
            {
                "surety_engagement": (
                    "Générez le cautionnement depuis la fiche de la caution, "
                    "pas depuis le dossier."
                )
            }
        )


def required_templates_for(application):
    from .requirements import frozen_templates, live_required_templates
    frozen = frozen_templates(application)
    return list(frozen.values()) if frozen is not None else live_required_templates(application)


def missing_required_contracts(application) -> list[str]:
    """Retourne les intitulés des contrats obligatoires non encore générés."""
    from .models import GeneratedContract
    from apps.credits.instruction_policy import get_instruction_policy

    policy = get_instruction_policy(application.tenant_id, application=application)
    if not policy.require_credit_contracts:
        return []

    contracts = application.generated_contracts.exclude(
            status=GeneratedContract.Status.CANCELLED
        )
    if policy.require_credit_signed_contracts:
        contracts = contracts.filter(status=GeneratedContract.Status.SIGNED).exclude(signed_file="")
    generated = list(contracts.values_list("template_id", "pk", "context_snapshot"))
    legacy = set((application.approval_snapshot or {}).get("baseline_contracts", []))
    return [
        t.name
        for t in required_templates_for(application)
        if not any(template_id == t.pk and (
            not hasattr(t, "approved_digest") or context.get("template_revision") == t.approved_digest or str(pk) in legacy
        ) for template_id, pk, context in generated)
    ]


def surety_contract_matches(contract, engagement):
    from .context import fmt_money, surety_terms

    if contract.application_id != engagement.application_id or contract.surety_engagement_id != engagement.pk:
        return False
    context = contract.context_snapshot or {}
    if "surety_terms" in context:
        return context["surety_terms"] == surety_terms(engagement)
    # Les versions historiques contiennent les variables réellement rendues.
    return (
        context.get("caution_montant") == fmt_money(engagement.amount)
        and context.get("caution_nom_complet") == engagement.surety.display_name
        and context.get("caution_type_engagement_code") == engagement.engagement_type
    )


def assert_surety_contract_current(contract, engagement):
    from rest_framework.exceptions import ValidationError

    if not surety_contract_matches(contract, engagement):
        raise ValidationError("Le montant ou les conditions de la caution ont changé ou ne sont pas vérifiables. Régénérez le cautionnement.")


def missing_surety_signed_contracts(application) -> list[str]:
    """
    Engagements de caution actifs sans contrat de cautionnement signé.

    Un contrat lié à l'engagement (``surety_engagement``) en statut SIGNED
    est exigé. Les contrats SURETY « dossier » non liés à l'engagement ne
    suffisent pas (une caution = un acte).
    """
    from apps.sureties.models import SuretyEngagement

    from .models import GeneratedContract
    from apps.credits.instruction_policy import get_instruction_policy

    policy = get_instruction_policy(application.tenant_id, application=application)
    if not policy.require_surety_contracts:
        return []

    missing: list[str] = []
    engagements = (
        SuretyEngagement.objects.filter(
            application=application,
            status=SuretyEngagement.Status.ACTIVE,
        )
        .select_related("surety", "application")
        .prefetch_related("generated_contracts")
    )
    for eng in engagements:
        gc = eng.active_contract
        label = eng.surety.display_name if eng.surety_id else str(eng.pk)
        if gc is None:
            missing.append(f"Cautionnement — {label} (non généré)")
        elif policy.require_surety_signed_contracts and (gc.status != GeneratedContract.Status.SIGNED or not gc.signed_file):
            missing.append(f"Cautionnement — {label} (non signé)")
        elif not surety_contract_matches(gc, eng):
            missing.append(f"Cautionnement — {label} (montant, caution ou conditions à vérifier, nouvel acte requis)")
    return missing


def refresh_contract_status(application, user=None):
    """Passe le dossier en CONTRACT_GENERATED si tous les contrats requis sont là.

    N'intervient que sur un dossier approuvé (ou déjà en contractualisation),
    afin de ne pas court-circuiter le circuit d'approbation.
    """
    from apps.credits.models import CreditApplication

    from .models import GeneratedContract

    if application.status not in (
        CreditApplication.Status.APPROVED,
        CreditApplication.Status.CONTRACT_GENERATED,
    ):
        return

    has_any = application.generated_contracts.exclude(
        status=GeneratedContract.Status.CANCELLED
    ).exists()

    if has_any and not missing_required_contracts(application):
        if application.status != CreditApplication.Status.CONTRACT_GENERATED:
            application.status = CreditApplication.Status.CONTRACT_GENERATED
            application.save(update_fields=["status", "updated_at"])
