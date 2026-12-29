"""Gestion des quotas GED par filiale."""
from __future__ import annotations

from django.apps import apps
from django.db import transaction
from django.db.models import F, FileField, Q, Sum
from django.db.models.functions import Greatest


@transaction.atomic
def recalculate_tenant_ged_usage(tenant_id) -> int:
    from apps.documents.models import Document
    from apps.tenants.models import Tenant

    Tenant.objects.select_for_update().get(pk=tenant_id)
    total = (
        Document.including_deleted.filter(tenant_id=tenant_id).aggregate(
            total=Sum("size_bytes")
        )["total"]
        or 0
    )
    Tenant.objects.filter(pk=tenant_id).update(ged_used_bytes=total)
    return int(total)


@transaction.atomic
def assert_ged_quota(tenant, additional_bytes: int) -> None:
    """Lève ValidationError si le quota serait dépassé (sous verrou ligne)."""
    from rest_framework import serializers
    from apps.tenants.models import Tenant

    if tenant is None:
        return
    locked = (
        Tenant.objects.select_for_update().filter(pk=tenant.pk).first()
    )
    if locked is None:
        return
    used = int(locked.ged_used_bytes or 0)
    quota = int(locked.ged_quota_bytes or 0)
    if quota <= 0 or additional_bytes <= 0:
        return
    if used + int(additional_bytes) > quota:
        raise serializers.ValidationError(
            f"Quota GED dépassé pour la filiale ({used} / {quota} octets). "
            "Augmentez le quota ou attendez la purge des pièces arrivées en fin de rétention."
        )


@transaction.atomic
def bump_ged_usage(tenant_id, delta: int) -> None:
    if not tenant_id or not delta:
        return
    from apps.tenants.models import Tenant

    Tenant.objects.filter(pk=tenant_id).update(
        ged_used_bytes=Greatest(F("ged_used_bytes") + int(delta), 0)
    )


@transaction.atomic
def save_document_file(document, *, previous_size=0):
    """Indexe les octets reçus et comptabilise leur variation sous le même verrou."""
    document.compute_hash()
    delta = document.size_bytes - previous_size
    assert_ged_quota(document.tenant, delta)
    document.file.seek(0)
    document.save()
    bump_ged_usage(document.tenant_id, delta)
    return document


def delete_unused_file_after_commit(file):
    """Libère un fichier GED uniquement après la dernière désindexation validée."""
    if not file:
        return
    storage, name = file.storage, file.name

    def remove_unused_file():
        # Une pièce GED et un acte métier peuvent pointer vers le même objet.
        # Le manager de base inclut les autres filiales et les versions retirées.
        searches = []
        for model in apps.get_models():
            fields = [field.name for field in model._meta.local_fields if isinstance(field, FileField)]
            if fields:
                matches = Q(**{fields[0]: name})
                for field_name in fields[1:]:
                    matches |= Q(**{field_name: name})
                searches.append(model._base_manager.filter(matches).order_by().values_list("pk"))
        if not searches[0].union(*searches[1:], all=True).exists():
            storage.delete(name)

    transaction.on_commit(remove_unused_file, robust=True)
