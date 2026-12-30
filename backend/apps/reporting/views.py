from django.conf import settings
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import extend_schema
from rest_framework import serializers
from rest_framework.permissions import IsAuthenticated
from rest_framework.exceptions import ValidationError
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.common.cache_utils import cache_key, cached_get
from apps.common.permissions import (
    HasDashboardPermission,
    IsGroupLevel,
    MustChangePasswordGate,
)

from .services import (FILTER_FIELDS, build_after_sales_hub, build_dashboard, build_group_breakdown,
                       _after_sales_module_access, workflow_kpis, cbs_kpis)
from .snapshots import get_fresh_snapshot, params_hash


class ReportingFilters(serializers.Serializer):
    tenant = serializers.UUIDField(required=False)
    agency = serializers.UUIDField(required=False)
    product = serializers.UUIDField(required=False)
    product_category = serializers.UUIDField(required=False)
    gestionnaire = serializers.UUIDField(required=False)
    owner = serializers.UUIDField(required=False)
    created_by = serializers.UUIDField(required=False)
    date_from = serializers.DateField(required=False)
    date_to = serializers.DateField(required=False)
    risk_level = serializers.IntegerField(required=False, min_value=1, max_value=5)
    dimension = serializers.ChoiceField(required=False, choices=tuple(FILTER_FIELDS))

    def validate(self, attrs):
        if "date_from" in attrs and "date_to" in attrs and attrs["date_from"] > attrs["date_to"]:
            raise ValidationError({"date_to": "La fin de période doit suivre ou égaler le début."})
        return attrs


def _validate_filters(params, tenant_id=None):
    values = {key: value for key, value in params.items() if value}
    if tenant_id and not values.get("tenant"):
        values["tenant"] = tenant_id
    ReportingFilters(data=values).is_valid(raise_exception=True)


def _want_live(request) -> bool:
    return str(request.query_params.get("live", "")).lower() in ("1", "true", "yes")


def _has_material_filters(params) -> bool:
    """Filtres hors tenant / dimension → forcer le calcul live."""
    skip = {"tenant", "dimension", "live", "page", "page_size"}
    return any(k not in skip and params.get(k) for k in params.keys())


def _dashboard(request, tenant_id):
    from apps.common.access import effective_data_scope
    from apps.collections.access import uses_special_collection_scope
    from apps.credits.models import CreditApplication

    user = request.user
    if not user.is_group_level and not tenant_id:
        raise ValidationError("Aucune filiale associée au compte.")
    params = request.query_params
    _validate_filters(params, tenant_id)
    full_scope = user.is_group_level or effective_data_scope(user) == "TENANT"
    if (not full_scope or _want_live(request) or _has_material_filters(params)
            or (not user.is_group_level and uses_special_collection_scope(user))
            or (params.get("tenant") and str(tenant_id) != params["tenant"])):
        return build_dashboard(tenant_id=tenant_id, params=params, user=user)

    scope = "TENANT" if tenant_id else "GROUP"
    def aggregate():
        return build_dashboard(tenant_id=tenant_id)

    data = get_fresh_snapshot(scope=scope, tenant_id=tenant_id, kind="dashboard", params={})
    if data is None:
        key = cache_key("dashboard:multicurrency-guarantees-v3", scope, tenant_id)
        data = cached_get(key, aggregate, timeout=getattr(settings, "DASHBOARD_CACHE_TTL", 45))
    # Les agrégats peuvent être partagés ; les files d'attente et habilitations sont propres au lecteur.
    applications = CreditApplication.all_tenants.all()
    if tenant_id:
        applications = applications.filter(tenant_id=tenant_id)
    access = _after_sales_module_access(user=user)
    result = {**data, "workflow": workflow_kpis(applications, user=user), "after_sales": {
        "access": access, **{k: v for k, v in data["after_sales"].items() if access.get(k)},
    }}
    if not user.has_perm("credits.view_creditapplication"):
        result["credits"] = {**data["credits"], "recent": []}
    if user.is_superuser or user.has_perm("corebanking.view_integrationlog"):
        result["cbs"] = cbs_kpis(tenant_id)
    return result


@extend_schema(responses=OpenApiTypes.OBJECT)
class OperationalDashboardView(APIView):
    """Tableau de bord opérationnel d'une filiale."""

    permission_classes = [
        IsAuthenticated,
        MustChangePasswordGate,
        HasDashboardPermission,
    ]

    def get(self, request):
        user = request.user
        if user.is_group_level:
            tenant_id = request.query_params.get("tenant") or request.headers.get("X-Tenant-Id")
        else:
            tenant_id = user.tenant_id

        return Response(_dashboard(request, tenant_id))


@extend_schema(responses=OpenApiTypes.OBJECT)
class GroupConsolidationView(APIView):
    """
    Consolidation Groupe multi-axes avec filtres combinables.

    Sans filtre (et hors ?live=1), sert le snapshot matérialisé si frais.
    """

    permission_classes = [
        IsAuthenticated,
        MustChangePasswordGate,
        IsGroupLevel,
        HasDashboardPermission,
    ]

    def get(self, request):
        return Response(_dashboard(request, request.query_params.get("tenant")))


@extend_schema(responses=OpenApiTypes.OBJECT)
class GroupBreakdownView(APIView):
    """Décomposition consolidée selon un axe (drill-down), ex. ?dimension=country."""

    permission_classes = [
        IsAuthenticated,
        MustChangePasswordGate,
        IsGroupLevel,
        HasDashboardPermission,
    ]

    def get(self, request):
        _validate_filters(request.query_params)
        dimension = request.query_params.get("dimension", "tenant")
        if not request.query_params.get("tenant") and not _want_live(request) and not _has_material_filters(request.query_params):
            snap = get_fresh_snapshot(
                scope="GROUP",
                tenant_id=None,
                kind=f"breakdown:{dimension}",
                params={},
            )
            if snap is not None:
                return Response(snap)

        key = cache_key(
            "breakdown:credit-decisions-v2",
            dimension,
            params_hash(request.query_params),
        )
        ttl = getattr(settings, "DASHBOARD_CACHE_TTL", 45)

        def _produce():
            return {
                "dimension": dimension,
                "rows": build_group_breakdown(
                    request.query_params, dimension=dimension
                ),
            }

        return Response(_produce() if _want_live(request) else cached_get(key, _produce, timeout=ttl))

@extend_schema(responses=OpenApiTypes.OBJECT)
class AfterSalesHubView(APIView):
    """Hub après-vente : volumes ouverts + files récentes (ML / dation / form. / recouvrement)."""

    permission_classes = [IsAuthenticated, MustChangePasswordGate]

    def get(self, request):
        from apps.common.tenancy import get_current_tenant_id
        from .services import _after_sales_module_access

        user = request.user
        access = _after_sales_module_access(user=user)
        if not any(access.values()):
            return Response({"detail": "Droit insuffisant."}, status=403)

        tenant_id = get_current_tenant_id()
        if not tenant_id and getattr(user, "is_group_level", False):
            tenant_id = request.query_params.get("tenant") or request.headers.get("X-Tenant-Id")
        if not tenant_id:
            tenant_id = getattr(user, "tenant_id", None)
        if not tenant_id:
            return Response(
                {"detail": "Sélectionnez une filiale pour le hub après-vente."},
                status=400,
            )
        _validate_filters({}, tenant_id)
        return Response(
            build_after_sales_hub(tenant_id=tenant_id, user=user)
        )
