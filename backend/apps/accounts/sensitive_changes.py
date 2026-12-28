"""Visa indépendant des changements qui affectent les pouvoirs financiers ou le routage CBS."""
from urllib.parse import urlsplit

from django.contrib.auth.models import Group, Permission
from django.db import transaction
from django.db.models import Q
from django.core.exceptions import ValidationError as ModelValidationError
from django.utils import timezone
from rest_framework import serializers
from rest_framework.decorators import action
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.response import Response

from apps.common.secret_crypto import decrypt_json_blob, encrypt_json_blob
from apps.common.tenancy import get_current_tenant_id
from apps.common.permissions import is_configuration_administrator
from apps.common.viewsets import TenantScopedReadOnlyViewSet
from apps.tenants.models import Tenant
from .models import SensitiveChange, TenantRole, User


SENSITIVE_PERMS = {"authorize_setup_creditapplication", "execute_setup_creditadmin", "execute_setup_operations",
                   "disburse_creditapplication", "approve_sensitivechange", "business_credit_admin",
                   "business_credit_decision", "business_operations", "business_tenant_admin",
                   "change_tenantrole", "change_corebankingconnector", "reconcile_financialposting",
                   "approve_portfolioclose", "approve_complaintpolicy", "verify_dationsettlement",
                   "change_loanrestructure", "change_writeoff", "authorize_writeoffrelease"}


def sensitive_ids():
    return set(Permission.objects.filter(content_type__app_label__in=("accounts", "credits", "corebanking",
                                         "collections", "reporting", "customer_care", "guarantees"),
                                         codename__in=SENSITIVE_PERMS).values_list("pk", flat=True))


def sensitive_access_inventory(tenant_id):
    ids = sensitive_ids()
    users = User.objects.filter(tenant_id=tenant_id).filter(
        Q(groups__permissions__in=ids) | Q(user_permissions__in=ids) | Q(is_superuser=True)
    ).distinct().order_by("pk").prefetch_related("groups__permissions", "user_permissions", "agencies")
    result = []
    for user in users:
        roles = {}
        for group in user.groups.all():
            powers = sorted(p.codename for p in group.permissions.all() if p.pk in ids)
            if powers:
                roles[group.name] = powers
        result.append({"compte":user.username, "id":str(user.pk), "actif":user.is_active, "superutilisateur":user.is_superuser,
                       "périmètre":user.data_scope, "agence":str(user.agency_id or ""),
                       "agences":sorted(str(a.pk) for a in user.agencies.all()), "rôles":roles,
                       "droits_directs":sorted(p.codename for p in user.user_permissions.all() if p.pk in ids)})
    return result


def sensitive_role_change(current, proposed):
    return bool((set(current) ^ set(proposed)) & sensitive_ids())


def role_permissions(role, validated):
    from .serializers import TenantRoleSerializer
    return sorted(p.pk for p in TenantRoleSerializer()._permissions(validated.get("group", {}),
                  validated.get("capabilities"), role.group if role else None))


def sensitive_assignment(existing, proposed):
    changed = set(existing) ^ set(proposed)
    return bool(changed) and Group.objects.filter(pk__in=changed, permissions__pk__in=sensitive_ids()).exists()


def live_routing_change(instance, attrs, tenant_id):
    from apps.corebanking.models import CoreBankingConnector
    old_active = instance and instance.is_active
    active = attrs.get("is_active", old_active if instance else True)
    if not old_active and not active:
        return False
    configured = bool(attrs.get("base_url") or (instance and instance.base_url))
    if active and not configured:
        configured = CoreBankingConnector.all_tenants.filter(tenant_id=tenant_id, is_active=True).exclude(base_url="").exists()
    return bool(configured and any(k != "name" and (not instance or getattr(instance, k) != v)
                                   for k, v in attrs.items()))


def _state(kind, instance, tenant_id, payload=None):
    if kind == "CONNECTOR":
        from apps.corebanking.models import CoreBankingConnector
        fields = ("name", "protocol", "base_url", "is_active", "client_import_mode", "auth_config",
                  "mapping_rules", "timeout_seconds", "max_retries", "certificate_reference")
        values = {k: getattr(instance, k) for k in fields} if instance else {}
        active = CoreBankingConnector.all_tenants.filter(tenant_id=tenant_id, is_active=True).order_by("pk")
        return {"connector": values, "active": [str(pk) for pk in active.values_list("pk", flat=True)]}
    if kind == "ASSIGNMENT":
        proposed = Group.objects.filter(pk__in=(payload or {}).get("group_ids", [])).prefetch_related("permissions")
        return {"groups": sorted(instance.groups.values_list("pk", flat=True)),
                "proposed_roles":{str(g.pk):sorted(p.pk for p in g.permissions.all()) for g in proposed},
                "is_active":instance.is_active, "agency":str(instance.agency_id or ""),
                "scope":instance.data_scope, "agencies":sorted(str(pk) for pk in instance.agencies.values_list("pk", flat=True))}
    return {"name": instance.name, "permissions": sorted(instance.group.permissions.values_list("pk", flat=True))} if instance else {}


def request_change(kind, instance, data, user, summary):
    tenant_id = get_current_tenant_id()
    if not tenant_id:
        raise ValidationError("Sélectionnez la filiale concernée.")
    payload = dict(data)
    state = _state(kind, instance, tenant_id, payload)
    change = SensitiveChange.objects.create(tenant_id=tenant_id, kind=kind, target=str(instance.pk) if instance else "",
        subject=(str(getattr(instance, "name", "") or getattr(instance, "username", "") or payload.get("name") or "Création"))[:180],
        summary=summary, requested_by=user, sealed_request=encrypt_json_blob({"before":state, "data":payload}))
    return Response({"id":str(change.pk), "status":"PENDING", "detail":"Modification soumise à un visa indépendant."}, status=202)


def _public_endpoint(value):
    try:
        url = urlsplit(str(value or ""))
        authority = url.hostname or ""
        if url.port:
            authority += f":{url.port}"
        return f"{url.scheme}://{authority}{url.path}" if url.scheme else url.path
    except ValueError:
        raise ValidationError("L’adresse du connecteur est invalide.")


def _routing_description(attrs):
    summary = {k:attrs[k] for k in ("name", "is_active", "protocol", "client_import_mode",
                                    "timeout_seconds", "max_retries", "certificate_reference") if k in attrs}
    if "base_url" in attrs:
        summary["destination"] = _public_endpoint(attrs["base_url"])
    if "auth_config" in attrs:
        summary["authentification"] = "Modification des paramètres d’authentification"
    if "mapping_rules" in attrs:
        summary["sections_modifiées"] = sorted(attrs["mapping_rules"])
        rules = attrs["mapping_rules"].get("disbursement") or {}
        summary["mise_en_place"] = {k:rules[k] for k in (
            "execution_mode", "mode", "method", "bullet_periods_confirmed", "periodicity_map", "purpose_map",
        ) if k in rules}
        endpoints = attrs["mapping_rules"].get("endpoints")
        if isinstance(endpoints, dict):
            summary["opérations_CBS"] = {key:_public_endpoint(path) for key,path in endpoints.items() if isinstance(path, str)}
    return summary


def connector_summary(connector, attrs):
    before = {k:getattr(connector, k) for k in attrs} if connector else {}
    return {"avant":_routing_description(before), "modifications":_routing_description(attrs)}


class IndependentReviewMixin:
    """Validate incoming role/connector changes through the normal serializer before review."""

    @transaction.atomic
    def create(self, request, *args, **kwargs):
        tenant_id = get_current_tenant_id()
        if tenant_id:
            Tenant.objects.select_for_update().get(pk=tenant_id)
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        proposal = self.propose_change(None, serializer.validated_data)
        if proposal is not None:
            return proposal
        self.perform_create(serializer)
        return Response(serializer.data, status=201, headers=self.get_success_headers(serializer.data))

    @transaction.atomic
    def update(self, request, *args, **kwargs):
        tenant_id = get_current_tenant_id()
        if tenant_id:
            Tenant.objects.select_for_update().get(pk=tenant_id)
        obj = self.get_object()
        serializer = self.get_serializer(obj, data=request.data, partial=kwargs.get("partial", False))
        serializer.is_valid(raise_exception=True)
        proposal = self.propose_change(obj, serializer.validated_data)
        if proposal is not None:
            return proposal
        self.perform_update(serializer)
        if getattr(obj, "_prefetched_objects_cache", None):
            obj._prefetched_objects_cache = {}
        return Response(serializer.data)


class SensitiveChangeSerializer(serializers.ModelSerializer):
    maker_name = serializers.CharField(source="requested_by.username", read_only=True)
    class Meta:
        model = SensitiveChange
        fields = ("id", "kind", "target", "subject", "summary", "requested_by", "maker_name", "reviewed_by",
                  "requested_at", "decided_at", "status", "reason")
        read_only_fields = fields


class SensitiveChangeViewSet(TenantScopedReadOnlyViewSet):
    queryset = SensitiveChange.objects.all()
    serializer_class = SensitiveChangeSerializer
    action_perms = {"decide": ["accounts.approve_sensitivechange"],
                    "recertify":["accounts.add_sensitivechange", "accounts.view_user", "accounts.view_tenantrole"]}
    filterset_fields = ["kind", "status"]

    def get_queryset(self):
        q = self.queryset.select_related("requested_by").filter(tenant_id=get_current_tenant_id())
        if not self.request.user.has_perms(["accounts.view_user", "accounts.view_tenantrole"]):
            q = q.exclude(kind="ACCESS_REVIEW")
        return q

    @action(detail=False, methods=["post"])
    @transaction.atomic
    def recertify(self, request):
        tenant_id = get_current_tenant_id()
        if not tenant_id or not is_configuration_administrator(request.user):
            raise PermissionDenied("La préparation de la revue exige un administrateur de la filiale.")
        Tenant.objects.select_for_update().get(pk=tenant_id)
        if self.get_queryset().filter(kind="ACCESS_REVIEW", status="PENDING").exists():
            raise ValidationError("Une revue d’habilitations attend déjà son visa.")
        next_review = serializers.DateField().run_validation(request.data.get("next_review"))
        reference = str(request.data.get("reference") or "").strip()
        if next_review <= timezone.localdate() or not reference or len(reference) > 180:
            raise ValidationError("Indiquez la référence de la revue et une prochaine date future.")
        change = SensitiveChange.objects.create(tenant_id=tenant_id, kind="ACCESS_REVIEW", requested_by=request.user,
            subject="Revue des pouvoirs financiers de la filiale", sealed_request="", summary={
                "référence":reference, "prochaine_revue":next_review.isoformat(), "comptes":sensitive_access_inventory(tenant_id)})
        return Response(self.get_serializer(change).data, status=201)

    @action(detail=True, methods=["post"])
    @transaction.atomic
    def decide(self, request, pk=None):
        from apps.corebanking.models import CoreBankingConnector
        from apps.corebanking.portfolio_import import enqueue_initial_portfolio_import, is_live_cbs_connector
        from apps.corebanking.serializers import CoreBankingConnectorSerializer
        from .serializers import TenantRoleSerializer, UserSerializer

        tenant_id = get_current_tenant_id()
        if not tenant_id:
            raise ValidationError("Sélectionnez la filiale concernée.")
        Tenant.objects.select_for_update().get(pk=tenant_id)
        change = self.get_queryset().select_for_update(of=("self",)).get(pk=self.get_object().pk)
        if change.requested_by_id == request.user.pk or (change.kind == "ASSIGNMENT" and change.target == str(request.user.pk)):
            raise PermissionDenied("Le visa exige une personne indépendante du demandeur et du bénéficiaire.")
        if change.status != "PENDING":
            raise ValidationError("Cette demande a déjà été traitée.")
        approved = request.data.get("approve")
        reason = str(request.data.get("reason") or "").strip()
        if type(approved) is not bool or not reason or len(reason) > 1000:
            raise ValidationError("Précisez la décision et un motif de 1 à 1 000 caractères.")
        if approved and change.kind == "ACCESS_REVIEW":
            if not request.user.has_perms(["accounts.view_user", "accounts.view_tenantrole"]):
                raise PermissionDenied("La revue exige la consultation des comptes et des rôles.")
            if (change.summary.get("comptes") != sensitive_access_inventory(tenant_id)
                    or change.summary["prochaine_revue"] <= timezone.localdate().isoformat()):
                raise ValidationError("Le périmètre ou la date de revue a changé. Refusez cette proposition puis actualisez-la.")
        elif approved:
            model, serializer_type = {"ROLE":(TenantRole, TenantRoleSerializer), "CONNECTOR":(CoreBankingConnector, CoreBankingConnectorSerializer),
                                      "ASSIGNMENT":(User, UserSerializer)}[change.kind]
            perm = f"{model._meta.app_label}.{'change' if change.target else 'add'}_{model._meta.model_name}"
            maker = change.requested_by
            if (not request.user.has_perm(perm) or not maker.is_active or not maker.has_perm(perm)
                    or not (maker.is_group_level or str(maker.tenant_id) == str(tenant_id))):
                raise PermissionDenied("Le demandeur et le valideur doivent conserver le droit de modification correspondant.")
            if not all(is_configuration_administrator(u) for u in (maker, request.user)):
                raise PermissionDenied("Le visa des paramètres exige la fonction d’administration.")
            manager = getattr(model, "all_tenants", model.objects)
            obj = manager.select_for_update().filter(tenant_id=tenant_id, pk=change.target).first() if change.target else None
            secured = decrypt_json_blob(change.sealed_request)
            if change.kind == "ROLE" and obj and obj.group.user_set.filter(pk=request.user.pk).exists():
                raise PermissionDenied("Le rôle modifié est attribué au valideur. Un autre visa est requis.")
            if (change.target and obj is None) or not secured or secured.get("before") != _state(change.kind, obj, tenant_id, secured.get("data")):
                raise ValidationError("La situation a changé depuis la demande. Déposez une nouvelle proposition.")
            serializer = serializer_type(obj, data=secured["data"], partial=bool(obj), context={"request":request})
            serializer.is_valid(raise_exception=True)
            was_live = bool(obj and change.kind == "CONNECTOR" and is_live_cbs_connector(obj))
            try:
                entity = serializer.save(tenant_id=tenant_id) if change.kind == "CONNECTOR" and obj is None else serializer.save()
            except ModelValidationError as exc:
                raise ValidationError(getattr(exc, "message_dict", exc.messages)) from exc
            if not change.target:
                change.target = str(entity.pk)
            if change.kind == "CONNECTOR" and not was_live and is_live_cbs_connector(entity):
                transaction.on_commit(lambda: enqueue_initial_portfolio_import(entity))
        change.status = "APPROVED" if approved else "REJECTED"
        change.reviewed_by, change.decided_at, change.reason, change.sealed_request = request.user, timezone.now(), reason, ""
        change.save(update_fields=["status","reviewed_by","decided_at","reason","sealed_request","target"])
        return Response(self.get_serializer(change).data)
