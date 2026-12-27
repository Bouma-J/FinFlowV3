"""Périmètre métier des pièces rattachées par relation générique."""
from django.contrib.contenttypes.models import ContentType
from django.db.models import Q

from apps.common.access import DataScope, apply_data_scope, apply_related_data_scope, effective_data_scope, get_user_agency_ids
from .list_filters import RELATED_KINDS, RELATED_KIND_ALIASES


def visible_targets(model, tenant_id, user):
    from apps.collections.access import filter_qs_by_visible_case, scoped_collection_cases

    qs = model._default_manager.filter(tenant_id=tenant_id)
    label = model._meta.label_lower
    if label == "collections.collectioncase":
        return scoped_collection_cases(qs, user)
    if label == "collections.litigationfile":
        return filter_qs_by_visible_case(qs, user)
    if label == "credits.loan":
        return apply_related_data_scope(qs, user, "application__agency")
    if label == "guarantees.dationasset":
        return apply_related_data_scope(qs, user, "dation__agency")
    return apply_data_scope(qs, user)


def visible_documents(qs, tenant_id, user):
    if not tenant_id:
        return qs.none()
    qs = qs.filter(tenant_id=tenant_id)
    if user.is_group_level:
        return qs
    scope = effective_data_scope(user)
    linked = Q(pk__in=[])
    known = []
    types = set(RELATED_KINDS.values()) | set(RELATED_KIND_ALIASES)
    for app_label, name in types:
        content_type = ContentType.objects.get_by_natural_key(app_label, name)
        known.append(content_type.pk)
        targets = visible_targets(content_type.model_class(), tenant_id, user)
        linked |= Q(content_type=content_type, object_id__in=targets.order_by().values("pk"))
    other = ~Q(content_type_id__in=known)
    if scope != DataScope.TENANT:
        authors = Q(uploaded_by=user)
        if scope == DataScope.AGENCY:
            authors |= Q(uploaded_by__agency_id__in=get_user_agency_ids(user))
        other &= authors
    return qs.filter(linked | other)
