"""
Enregistrement automatique de la piste d'audit.

Tout modèle héritant de `TenantScopedModel` est audité automatiquement
(création / modification / suppression), sans code supplémentaire dans
les modules métier.
"""
from contextvars import ContextVar

from django.db.models.signals import post_delete, post_save, pre_delete, pre_save
from django.dispatch import receiver

from apps.common.models import TenantScopedModel

from .context import get_current_ip, get_current_user
from .models import AuditLog, CLIENT_AUDIT_FIELDS, CONTROL_AUDIT_FIELDS

# Filiales en cours de suppression dans le contexte courant. La suppression
# d'une filiale cascade sur ses données métier, dont chaque `post_delete`
# écrirait une entrée d'audit pointant sur une filiale qui n'existera plus au
# COMMIT (les contraintes FK de Postgres sont différées) : on détache donc ces
# entrées de la filiale au lieu de faire échouer toute la transaction.
_deleting_tenant_ids = ContextVar("finflow_deleting_tenant_ids", default=frozenset())


def _iter_audited_models():
    for model in TenantScopedModel.__subclasses__():
        # On ignore les classes encore abstraites.
        if not model._meta.abstract:
            yield model


def _serialize_instance(instance):
    data = {}
    if instance._meta.label_lower in CONTROL_AUDIT_FIELDS:
        allowed = CONTROL_AUDIT_FIELDS[instance._meta.label_lower]
        return {f.name: str(getattr(instance, f.attname)) for f in instance._meta.fields
                if f.name in allowed and getattr(instance, f.attname) is not None}
    if instance._meta.label_lower == "clients.client":
        changed = getattr(instance, "_changed_audit_fields", set())
        result = {f.name: str(getattr(instance, f.attname)) for f in instance._meta.fields
                  if f.name in CLIENT_AUDIT_FIELDS and f.name in changed and getattr(instance, f.attname) is not None}
        result["changed_fields"] = sorted(changed)
        return result
    excluded = {"created_at", "updated_at"}
    if instance._meta.label_lower == "corebanking.corebankingconnector":
        excluded.update(("auth_config", "mapping_rules"))
        from apps.corebanking.disbursement import execution_mode
        data["disbursement_execution_mode"] = execution_mode(instance)
    for field in instance._meta.fields:
        if field.name in excluded:
            continue
        value = getattr(instance, field.attname, None)
        data[field.name] = str(value) if value is not None else None
    return data


@receiver(pre_save, sender="clients.Client")
def changed_client_fields(sender, instance, update_fields=None, **kwargs):
    fields = [f for f in sender._meta.fields if f.name not in {"created_at", "updated_at"}
              and (not update_fields or f.name in update_fields or f.attname in update_fields)]
    previous = None if instance._state.adding else sender._base_manager.filter(pk=instance.pk).values(
        *(field.attname for field in fields)).first()
    instance._changed_audit_fields = {f.name for f in fields if previous is None or
                                      str(previous.get(f.attname)) != str(getattr(instance, f.attname))}


@receiver(pre_delete, sender="tenants.Tenant")
def tenant_deletion_started(sender, instance, **kwargs):
    """Marque la filiale comme condamnée avant la cascade de suppressions.

    Django émet tous les `pre_delete` de la collecte avant le premier
    `post_delete` : le marqueur est donc bien posé quand les entités filles
    sont auditées.
    """
    _deleting_tenant_ids.set(_deleting_tenant_ids.get() | {instance.pk})


@receiver(post_delete, sender="tenants.Tenant")
def tenant_deletion_finished(sender, instance, **kwargs):
    _deleting_tenant_ids.set(_deleting_tenant_ids.get() - {instance.pk})


@receiver(post_save)
def log_save(sender, instance, created, **kwargs):
    if not isinstance(instance, TenantScopedModel) or sender is AuditLog:
        return
    AuditLog.objects.create(
        tenant_id=getattr(instance, "tenant_id", None),
        user=get_current_user(),
        action=AuditLog.Action.CREATE if created else AuditLog.Action.UPDATE,
        model_label=instance._meta.label,
        object_id=str(instance.pk),
        object_repr=str(instance.pk) if (instance._meta.label_lower == "clients.client" or
                  instance._meta.label_lower in CONTROL_AUDIT_FIELDS) else str(instance)[:255],
        changes=_serialize_instance(instance),
        ip_address=get_current_ip(),
    )


@receiver(post_delete)
def log_delete(sender, instance, **kwargs):
    if not isinstance(instance, TenantScopedModel) or sender is AuditLog:
        return
    tenant_id = getattr(instance, "tenant_id", None)
    changes = {}
    if tenant_id is not None and tenant_id in _deleting_tenant_ids.get():
        # La filiale disparaît : on conserve son identifiant dans les données
        # de l'entrée, seule la clé étrangère est détachée.
        changes = {"tenant_id": str(tenant_id)}
        tenant_id = None
    AuditLog.objects.create(
        tenant_id=tenant_id,
        user=get_current_user(),
        action=AuditLog.Action.DELETE,
        model_label=instance._meta.label,
        object_id=str(instance.pk),
        object_repr=str(instance.pk) if (instance._meta.label_lower == "clients.client" or
                  instance._meta.label_lower in CONTROL_AUDIT_FIELDS) else str(instance)[:255],
        changes=changes,
        ip_address=get_current_ip(),
    )
