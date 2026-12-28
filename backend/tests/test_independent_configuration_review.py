import pytest
from django.contrib.auth.models import Permission
from rest_framework.test import APIClient

from apps.accounts.models import SensitiveChange, TenantRole, User
from apps.common.tenancy import tenant_context
from apps.corebanking.models import CoreBankingConnector


pytestmark = pytest.mark.django_db


def administrator(tenant, name):
    user = User.objects.create_superuser(username=name)
    api = APIClient()
    api.force_authenticate(user)
    api.credentials(HTTP_X_TENANT_ID=str(tenant.pk))
    return api


def test_role_assignment_routes_and_decision_are_independent(tenant_a, tenant_b):
    maker = administrator(tenant_a, "propose")
    checker = administrator(tenant_a, "vise")
    role_perm = Permission.objects.get(content_type__app_label="credits", codename="authorize_setup_creditapplication")
    proposed = maker.post("/api/v1/roles/", {"name":"Visa crédit", "permissions":[role_perm.pk]}, format="json")
    assert proposed.status_code == 202, proposed.data
    assert not TenantRole.objects.filter(tenant=tenant_a, name="Visa crédit").exists()
    route = f"/api/v1/sensitive-changes/{proposed.data['id']}/decide/"
    decision = {"approve":True, "reason":"Circuit validé par la direction des opérations"}
    assert maker.post(route, decision, format="json").status_code == 403
    checker.credentials(HTTP_X_TENANT_ID=str(tenant_b.pk))
    assert checker.post(route, decision, format="json").status_code == 404
    checker.credentials(HTTP_X_TENANT_ID=str(tenant_a.pk))
    assert checker.post(route, decision, format="json").status_code == 200
    assert checker.post(route, decision, format="json").status_code == 400
    role = TenantRole.objects.get(tenant=tenant_a, name="Visa crédit")
    assert SensitiveChange.objects.get(pk=proposed.data["id"]).target == str(role.pk)
    account = User.objects.create_user(username="beneficiaire", tenant=tenant_a, data_scope="TENANT")
    proposed = maker.patch(f"/api/v1/users/{account.pk}/", {"group_ids":[role.group_id]}, format="json")
    assert proposed.status_code == 202, proposed.data
    route = f"/api/v1/sensitive-changes/{proposed.data['id']}/decide/"
    assert not account.groups.exists()
    assert checker.post(route, {"approve":False, "reason":"Mandat à compléter"}, format="json").status_code == 200
    assert not account.groups.exists()
    assert SensitiveChange.objects.get(pk=proposed.data["id"]).sealed_request == ""


def test_cbs_proposal_hides_credentials_and_rejects_concurrent_edit(tenant_a):
    maker = administrator(tenant_a, "propose"); checker = administrator(tenant_a, "vise")
    with tenant_context(tenant_a.pk):
        connector = CoreBankingConnector.objects.create(name="Local", tenant=tenant_a, protocol="REST",
                                                        base_url="https://bank.example", is_active=True)
        route = f"/api/v1/cbs-connectors/{connector.pk}/"
        proposal = maker.patch(route, {"auth_config":{"password":"fictional-test-value"}}, format="json")
        assert proposal.status_code == 202, proposal.data
        item = SensitiveChange.objects.get(pk=proposal.data["id"])
        assert "fictional-test-value" not in str(item.summary) + item.sealed_request
        connector.timeout_seconds += 1
        connector.save(update_fields=["timeout_seconds"])
        decision = checker.post(f"/api/v1/sensitive-changes/{item.pk}/decide/",
                                {"approve":True, "reason":"Contrôle des paramètres"}, format="json")
        assert decision.status_code == 400
        connector.refresh_from_db()
        assert not connector.auth_config


def test_scheduled_rights_review_requires_the_same_inventory_and_two_people(tenant_a):
    from datetime import timedelta
    from django.utils import timezone

    maker = administrator(tenant_a, "prepare-revue")
    checker = administrator(tenant_a, "controle-revue")
    account = User.objects.create_user(username="pouvoir", tenant=tenant_a)
    account.user_permissions.add(Permission.objects.get(content_type__app_label="credits", codename="execute_setup_operations"))
    payload = {"next_review":str(timezone.localdate()+timedelta(days=90)), "reference":"REV-01"}
    def propose():
        res = maker.post("/api/v1/sensitive-changes/recertify/", payload, format="json")
        assert res.status_code == 201, res.data
        assert res.data["summary"]["comptes"][0]["id"] == str(account.pk)
        return f"/api/v1/sensitive-changes/{res.data['id']}/decide/"
    url = propose()
    decision = {"approve":True, "reason":"Vérifié"}
    assert maker.post(url, decision, format="json").status_code == 403
    account.is_active = False
    account.save(update_fields=["is_active"])
    assert checker.post(url, decision, format="json").status_code == 400
    assert checker.post(url, dict(decision, approve=False), format="json").status_code == 200
    assert checker.post(propose(), decision, format="json").status_code == 200
