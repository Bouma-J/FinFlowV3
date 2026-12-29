"""Classement des documents GED dont l'objet appartient à un dossier de crédit."""
from django.core.exceptions import ValidationError

from apps.credits.storage_paths import credit_storage_path


# Les garanties et les pièces KYC peuvent servir à plusieurs crédits.
# Seules les relations qui désignent un dossier précis figurent ici.
CREDIT_DOCUMENT_TARGETS = {
    "credits.creditapplication": ("", "ged"),
    "credits.loan": ("application", "pret/ged"),
    "guarantees.dationrequest": ("application", "dations/ged"),
    "guarantees.dationasset": ("dation__application", "dations/biens"),
    "guarantees.guaranteeformalizationrequest": ("application", "garanties-et-cautions/formalisations/ged"),
    "guarantees.guaranteereleaserequest": ("application", "garanties-et-cautions/mainlevees/ged"),
    "collections.collectioncase": ("loan__application", "recouvrement/ged"),
    "collections.litigationfile": ("case__loan__application", "contentieux/ged"),
}


def credit_document_path(document, filename):
    if not document.content_type_id or not document.object_id:
        return None
    model = document.content_type.model_class()
    route = CREDIT_DOCUMENT_TARGETS.get(model._meta.label_lower) if model else None
    if route is None:
        return None
    relation, section = route
    objects = model.all_tenants
    if relation:
        objects = objects.select_related(relation)
    target = objects.filter(pk=document.object_id, tenant_id=document.tenant_id).first()
    if target is None:
        raise ValidationError("L’objet GED est introuvable dans la filiale du document.")
    for field in relation.split("__") if relation else ():
        target = getattr(target, field)
        if target is None:
            return None
        if str(target.tenant_id) != str(document.tenant_id):
            raise ValidationError("Le rattachement GED désigne une autre filiale.")
    return credit_storage_path(target, f"{section}/{document.pk}", filename)
