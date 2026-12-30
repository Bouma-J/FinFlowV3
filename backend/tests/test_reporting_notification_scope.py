from decimal import Decimal

import pytest
from django.contrib.auth.models import Permission
from rest_framework.test import APIClient

from apps.accounts.models import User
from apps.audit.models import AuditLog
from apps.audit.serializers import AuditLogSerializer
from apps.clients.models import Client
from apps.common.access import apply_data_scope, apply_related_data_scope
from apps.corebanking.models import CoreBankingConnector, IntegrationLog
from apps.credits.models import CreditApplication
from apps.guarantees.models import DationRequest
from apps.notifications.models import TenantNotificationSettings
from apps.reporting.services import build_dashboard, build_group_breakdown
from apps.reporting.snapshots import refresh_all_snapshots
from apps.tenants.models import Agency


pytestmark = pytest.mark.django_db


def api_for(user, *permissions):
    for app_label, codename in (item.split(".") for item in permissions):
        user.user_permissions.add(Permission.objects.get(content_type__app_label=app_label, codename=codename))
    api = APIClient()
    api.force_authenticate(User.objects.get(pk=user.pk))
    return api


def test_same_currency_reporting_and_closed_loan(tenant_a, client_a, product_a):
    for code, amount in (("XOF", 30000), ("EUR", 60)):
        CreditApplication.all_tenants.create(tenant=tenant_a, client=client_a, product=product_a,
            currency=code, status="CLOSED", reference=code, duration_months=6,
            amount_requested=amount, amount_approved=amount)
    data = build_dashboard(tenant_a.id)
    assert data["credits"]["summary"]["amount_requested"] is None
    assert data["credits"]["summary"]["disbursed_count"] == data["credits"]["funnel"]["disbursed"] == 2
    assert {row["currency"]: row["disbursed"] for row in data["credits"]["amounts_by_currency"]} == {
        "XOF": Decimal("30000"), "EUR": Decimal("60")}
    assert data["credits"]["monthly"][-1]["amount"] is None
    rows = build_group_breakdown({"tenant": tenant_a.pk}, dimension="country")
    assert {(row["currency"], row["amount_approved"]) for row in rows} == {("XOF", 30000), ("EUR", 60)}


def test_filters_and_snapshot_respect_reader_scope(tenant_a, tenant_b, client_a, product_a):
    agency = Agency.objects.create(tenant=tenant_a, code="A1", name="Agence A1")
    other = Agency.objects.create(tenant=tenant_a, code="A2", name="Agence A2")
    Client.all_tenants.filter(pk=client_a.pk).update(agency=other)
    reader = User.objects.create_user(username="reader-report", tenant=tenant_a, agency=agency, data_scope="AGENCY")
    assert build_dashboard(tenant_a.id, {"agency": other.pk}, user=reader)["clients"]["total"] == 0
    User.objects.filter(pk=reader.pk).update(data_scope="TENANT")
    refresh_all_snapshots()
    api = api_for(reader, "reporting.view_dashboard")
    cached = api.get("/api/v1/reporting/dashboard/").json()
    live = api.get("/api/v1/reporting/dashboard/", {"live": 1}).json()
    assert cached["_snapshot"]["kind"] == "dashboard"
    assert cached["after_sales"] == live["after_sales"]
    assert not any(cached["after_sales"]["access"].values())
    group = User.objects.create_user(username="reader-group", is_group_level=True)
    group_api = api_for(group, "reporting.view_dashboard")
    selected = group_api.get("/api/v1/reporting/group-consolidation/", {"tenant": str(tenant_b.pk)}).json()
    assert selected["clients"]["total"] == 0
    assert selected["_snapshot"]["kind"] == "dashboard"


def test_notification_settings_read_paths_follow_same_permission_and_tenant(tenant_a, tenant_b):
    actor = User.objects.create_user(username="reader-notifications", tenant=tenant_a)
    base = "/api/v1/notification-settings/"
    reader = api_for(actor)
    assert reader.get(base).status_code == 403
    assert reader.get(base + "current/").status_code == 403
    assert not TenantNotificationSettings.objects.exists()
    own = TenantNotificationSettings.for_tenant(tenant_a)
    foreign = TenantNotificationSettings.for_tenant(tenant_b)
    reader = api_for(actor, "notifications.view_tenantnotificationsettings")
    assert [row["id"] for row in reader.get(base).json()["results"]] == [str(own.pk)]
    assert reader.get(f"{base}{foreign.pk}/").status_code == 404
    assert reader.get(f"{base}{own.pk}/").status_code == 200


def test_after_sales_without_application_and_cbs_per_country(tenant_a, tenant_b, client_a, product_a):
    group = User.objects.create_user(username="report-scope", is_group_level=True)
    api = api_for(group, "reporting.view_dashboard", "guarantees.view_dationrequest")
    CreditApplication.all_tenants.create(tenant=tenant_a, client=client_a, product=product_a,
        reference="DEMO", amount_requested=10000, duration_months=4)
    DationRequest.all_tenants.create(tenant=tenant_a, client=client_a, reference="DAT-CBS")
    for tenant in (tenant_a, tenant_b):
        connector = CoreBankingConnector.all_tenants.create(tenant=tenant, name="CBS")
        IntegrationLog.all_tenants.create(tenant=tenant, connector=connector, status="FAILED",
                                          direction="OUTBOUND", operation="EXAMPLE")
    url = "/api/v1/reporting/group-consolidation/"
    dashboard = api.get(url).json()
    assert "cbs" not in dashboard
    assert dashboard["credits"]["recent"] == []
    assert dashboard["after_sales"]["dation"]["open"] == 1
    api = api_for(group, "corebanking.view_integrationlog")
    filtered = api.get(url, {"country": tenant_a.country}).json()
    assert filtered["credits"]["summary"]["total"] == 1
    assert filtered["credits"]["recent"] == []
    assert filtered["cbs"]["failed"] == 1
    assert filtered["after_sales"]["dation"]["open"] == 1
    assert api.get(url, {"product": str(product_a.pk)}).json()["after_sales"]["dation"]["open"] == 0
    assert api.get(url, {"country": tenant_b.country}).json()["after_sales"]["dation"]["open"] == 0


def test_connector_audit_only_exposes_operational_metadata(tenant_a):
    connector = CoreBankingConnector.all_tenants.create(tenant=tenant_a, name="Démo",
        mapping_rules={"disbursement": {"execution_mode": "LOCAL", "callback_secret": "exemple"}})
    entry = AuditLog.objects.get(model_label=connector._meta.label, object_id=str(connector.pk))
    assert entry.changes["disbursement_execution_mode"] == "LOCAL"
    assert {"mapping_rules", "auth_config"}.isdisjoint(entry.changes)
    entry.changes = {"name": "Ancien connecteur", "mapping_rules": "valeur historique", "auth_config": "ancienne valeur"}
    assert AuditLogSerializer(entry).data["changes"] == {"name": "Ancien connecteur"}


def test_invalid_reporting_filters_give_field_errors():
    group = User.objects.create_user(username="report-filters", is_group_level=True)
    api = api_for(group, "reporting.view_dashboard")
    for url, params, field in (
        ("dashboard", {"agency": "inconnue"}, "agency"),
        ("group-consolidation", {"date_from": "2026-12-20", "date_to": "2026-12-19"}, "date_to"),
        ("group-consolidation", {"risk_level": "élevé"}, "risk_level"),
        ("group-breakdown", {"dimension": "inconnue"}, "dimension"),
    ):
        response = api.get(f"/api/v1/reporting/{url}/", params)
        assert response.status_code == 400
        assert field in response.json()["errors"]


def test_unknown_stored_data_scope_restricts_direct_and_related_rows(tenant_a, client_a, product_a):
    reader = User.objects.create_user(username="old-scope", tenant=tenant_a, data_scope="ARCHIVE")
    CreditApplication.all_tenants.create(tenant=tenant_a, client=client_a, product=product_a,
        reference="DEMO-SCOPE", amount_requested=10000, duration_months=4)
    assert not apply_data_scope(Client.all_tenants.filter(tenant=tenant_a), reader).exists()
    assert not apply_related_data_scope(CreditApplication.all_tenants.filter(tenant=tenant_a), reader,
                                        "client__agency").exists()


@pytest.mark.parametrize("status", ["APPROVED", "CBS_PENDING", "CBS_REVIEW", "CBS_DECLINED", "DISBURSED"])
def test_reporting_preserves_decision_during_bank_processing(tenant_a, client_a, product_a, status):
    for currency, principal in (("XOF", 20000), ("EUR", 400)):
        CreditApplication.all_tenants.create(tenant=tenant_a, product=product_a, client=client_a,
            reference=f"REF-{currency}", currency=currency, amount_requested=principal * 2,
            amount_approved=principal, status=status, duration_months=6)
        CreditApplication.all_tenants.create(tenant=tenant_a, product=product_a, client=client_a,
            reference=f"REJET-{currency}", currency=currency, amount_requested=principal,
            status="REJECTED", duration_months=6)
    data = build_dashboard(tenant_a.pk)["credits"]
    assert data["funnel"]["approval_rate_pct"] == 50
    assert data["summary"]["approved_count"] == data["funnel"]["approved"] == 2
    assert data["funnel"]["disbursed"] == data["summary"]["disbursed_count"] == (2 if status == "DISBURSED" else 0)
    for bank_state in ("cbs_pending", "cbs_review", "cbs_declined"):
        assert data["funnel"][bank_state] == (2 if bank_state == status.lower() else 0)
    assert {row["currency"]: row["approved"] for row in data["amounts_by_currency"]} == {"XOF": 20000, "EUR": 400}
    rows = build_group_breakdown({"tenant": tenant_a.pk}, dimension="country")
    assert {(row["currency"], row["amount_approved"]) for row in rows} == {("XOF", 20000), ("EUR", 400)}


def test_guarantee_values_by_currency_live_and_snapshot(tenant_a, client_a):
    from apps.guarantees.models import Guarantee
    from apps.reporting.models import ReportingSnapshot

    for code, amount, status in (("EUR", "100.25", "ACTIVE"), ("XOF", "100000", "ACTIVE"),
                                 ("EUR", "75", "RELEASED"), ("", "500", "ACTIVE")):
        Guarantee.all_tenants.create(tenant=tenant_a, client=client_a, guarantee_type="OTHER",
                                     valuation_currency=code, current_value=amount, status=status)
    refresh_all_snapshots()
    reader = User.objects.create_user(username="gar-report", is_group_level=True)
    api = api_for(reader, "reporting.view_dashboard", "guarantees.view_guarantee")
    endpoint = "/api/v1/reporting/group-consolidation/"
    for params in ({}, {"live": 1}):
        response = api.get(endpoint, {**params, "tenant": str(tenant_a.pk)})
        assert response.status_code == 200
        data = response.json()["guarantees"]
        assert data["count"] == 4 and data["active_count"] == 3
        assert data["active_value"] is None and data["total_current_value"] is None
        rows = {row["currency"]: row for row in data["by_currency"]}
        assert Decimal(str(rows["EUR"]["active_value"])) == Decimal("100.25")
        assert Decimal(str(rows["EUR"]["total_value"])) == Decimal("175.25")
        assert Decimal(str(rows["XOF"]["active_value"])) == 100000
        assert rows[""]["active_count"] == 1 and rows[""]["total_value"] is None
    # Un ancien instantané présentant un total sans devise doit être recalculé.
    snapshot = ReportingSnapshot.objects.get(tenant=tenant_a, kind="dashboard")
    del snapshot.payload["guarantees"]["by_currency"]
    snapshot.save(update_fields=["payload"])
    response = api.get(endpoint, {"tenant": str(tenant_a.pk)}).json()
    assert "_snapshot" not in response and len(response["guarantees"]["by_currency"]) == 3
