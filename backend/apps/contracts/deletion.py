"""Préservation des pièces signées et des versions lors des suppressions en cascade."""
from django.db import models
from django.db.models import Q
from django.db.models.deletion import ProtectedError
from django.db.models.signals import pre_delete


def _check_contract_history(contracts):
    history = list(
        contracts.filter(
            ~Q(status="GENERATED") | ~Q(signed_file="") | Q(signed_at__isnull=False)
            | Q(replaces__isnull=False) | Q(revisions__isnull=False)
        )
        .select_related(None)
        .only("id", "template_name", "application_id")
        .distinct()
    )
    if history:
        raise ProtectedError(
            "Un acte signé, annulé ou versionné doit rester rattaché à son dossier et à sa caution.",
            history,
        )


def preserve_contract_history(collector, field, contracts, using):
    # Le collecteur est aussi utilisé dans la confirmation de suppression de Django admin.
    _check_contract_history(contracts)
    if field.null:
        models.SET_NULL(collector, field, contracts, using)
    else:
        models.CASCADE(collector, field, contracts, using)


def _check_locked_deletion(sender, instance, using, **kwargs):
    from .models import GeneratedContract

    # pre_delete s'exécute dans la transaction effective, après la collecte.
    # La signature verrouille les mêmes lignes et peut avoir eu lieu entre les deux.
    locked = sender._base_manager.using(using).select_for_update().filter(pk=instance.pk)
    if not locked.exists():
        return
    contracts = GeneratedContract.all_tenants.using(using)
    if sender is GeneratedContract:
        contracts = contracts.filter(pk=instance.pk)
    else:
        contracts = contracts.filter(surety_engagement_id=instance.pk)
    _check_contract_history(contracts)


def connect_contract_deletion_checks():
    from apps.sureties.models import SuretyEngagement
    from .models import GeneratedContract

    for model in (SuretyEngagement, GeneratedContract):
        pre_delete.connect(_check_locked_deletion, sender=model)
