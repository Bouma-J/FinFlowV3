"""Création des versions et dépôt du scan signé, communs au crédit et à la caution."""
from django.db import transaction
from django.utils import timezone
from rest_framework.exceptions import PermissionDenied, ValidationError

from apps.credits.models import CreditApplication
from apps.sureties.models import SuretyEngagement

from .models import ContractCategory, GeneratedContract
from .services import assert_surety_contract_current, refresh_contract_status


def assert_unsigned(contract):
    if contract.status != GeneratedContract.Status.GENERATED or contract.has_signature:
        raise ValidationError("Cet acte est signé ou annulé. Créez une nouvelle version pour le rectifier.")


def _active_versions(application, template, engagement):
    versions = application.generated_contracts.filter(
        tenant_id=application.tenant_id, surety_engagement=engagement,
    ).exclude(status=GeneratedContract.Status.CANCELLED)
    if engagement is None:
        versions = versions.filter(template=template)
    return versions.only("pk", "status", "signed_at", "signed_file").order_by("-created_at", "-pk")


def _check_revision(versions, user, replaces, reason):
    active = list(versions)
    current = active[0] if active else None
    if replaces and (current is None or str(current.pk) != str(replaces)):
        raise ValidationError("La version affichée a changé. Actualisez le dossier.")
    if any(version.has_signature for version in active):
        if not user.has_perm("contracts.change_generatedcontract"):
            raise PermissionDenied("La rectification d’un acte signé exige le droit de modification des contrats.")
        if not replaces or not reason.strip():
            raise ValidationError("Précisez la version à remplacer et le motif de rectification de l’acte signé.")
    return current


def validate_contract_revision(application, template, engagement, user, replaces, reason):
    _check_revision(_active_versions(application, template, engagement), user, replaces, reason)


@transaction.atomic
def store_contract_version(
    application, template, rendered, *, engagement, context, extra_values, user, replaces, reason,
):
    application = CreditApplication.objects.select_for_update().get(pk=application.pk)
    if engagement is not None:
        engagement = SuretyEngagement.objects.select_for_update().get(
            pk=engagement.pk, application=application, tenant_id=application.tenant_id,
        )
    versions = _active_versions(application, template, engagement).select_for_update()
    from .requirements import template_for_application, template_spec, version_key
    if engagement is None:
        digest = version_key(template_spec(template))
        effective = template_for_application(application, template)
        if digest != version_key(template_spec(effective)):
            raise ValidationError("La version du modèle applicable a changé. Reprenez la génération.")
        context = {**context, "template_revision": digest}
    current = _check_revision(versions, user, replaces, reason)
    context = {**context, "rendered_variables": rendered.used_variables}
    contract = GeneratedContract(
        tenant_id=application.tenant_id, application=application, template=template,
        template_name=template.name, category=template.category,
        surety_engagement=engagement, context_snapshot=context, extra_values=extra_values,
        created_by=user, updated_by=user, replaces=current, revision_reason=reason.strip(),
    )
    if engagement is not None:
        assert_surety_contract_current(contract, engagement)
    versions.update(status=GeneratedContract.Status.CANCELLED)
    contract.file.save(rendered.name, rendered, save=False)
    contract.save()
    refresh_contract_status(application, user)
    return contract


@transaction.atomic
def record_signature(contract, *, signed_file, signature_date, user, notes=None, contract_id=None):
    application = CreditApplication.objects.select_for_update().get(pk=contract.application_id)
    engagement = None
    if contract.surety_engagement_id:
        engagement = SuretyEngagement.objects.select_for_update().filter(
            pk=contract.surety_engagement_id, application=application, tenant_id=application.tenant_id,
        ).first()
        if engagement is None:
            raise ValidationError("L’engagement ne correspond plus au dossier.")
    contract = GeneratedContract.objects.select_for_update().filter(
        pk=contract.pk, application=application, tenant_id=application.tenant_id,
    ).first()
    if contract is None:
        raise ValidationError("Cet acte n’est plus disponible.")
    assert_unsigned(contract)
    if not timezone.localdate(contract.created_at) <= signature_date <= timezone.localdate():
        raise ValidationError("La date de signature doit être comprise entre la génération de cette version et la réception du scan.")
    from apps.clients.mandates import selected_mandates
    for party, prefix in ((application.client, ""), (engagement.surety if engagement else None, "caution_")):
        signers = (contract.context_snapshot or {}).get(prefix + "signataires") or []
        if not signers:
            continue
        keys = []
        for signer in signers:
            key = signer.get("mandat_id")
            if not key and party:
                matches = [row["id"] for row in party.signing_mandates
                           if row["name"] == signer.get("nom_complet") and row["reference"] == signer.get("reference_pouvoir")]
                key = matches[0] if len(matches) == 1 else None
            if not key:
                raise ValidationError("Le pouvoir figurant sur cette version doit être identifié avant de constater la signature.")
            keys.append(key)
        selected_mandates(party, keys, as_of=signature_date)
    if contract_id is not None and str(contract_id) != str(contract.pk):
        raise ValidationError("La version affichée a changé. Actualisez le dossier.")
    if contract.category == ContractCategory.SURETY or engagement is not None:
        if contract.category != ContractCategory.SURETY or not engagement or engagement.active_contract != contract:
            raise ValidationError("Sélectionnez le cautionnement actif de cet engagement.")
        assert_surety_contract_current(contract, engagement)
    contract.signed_file = signed_file
    contract.signed_at = timezone.now()
    contract.signature_date = signature_date
    contract.status = GeneratedContract.Status.SIGNED
    contract.updated_by = user
    if notes is not None:
        contract.notes = notes
    contract.save(update_fields=["signed_file", "signed_at", "signature_date", "status", "updated_by", "notes", "updated_at"])
    if engagement and engagement.signed_date != signature_date:
        engagement.signed_date = signature_date
        engagement.save(update_fields=["signed_date", "updated_at"])
    refresh_contract_status(application, user)
    return contract
