"""Cohérence entre administration des comptes, filiales, délégations et versions."""
from datetime import timedelta
from types import SimpleNamespace

import pytest
from django.contrib.auth.models import Group
from django.utils import timezone
from rest_framework.test import APIClient

from apps.accounts.models import Delegation, TenantRole, User
from apps.accounts.serializers import UserCreateSerializer, UserSerializer
from apps.accounts.services import capability_permissions, create_tenant_role
from apps.configuration.models import ConfigurationProfile
from apps.configuration.services import active_profiles
from apps.credits.models import CreditApplication, FinancialAnalysis
from apps.tenants.models import Tenant
from apps.tenants.serializers import TenantSerializer
from apps.workflow.models import ApprovalStep, WorkflowDefinition


pytestmark = pytest.mark.django_db


@pytest.fixture
def administrator():
    actor = User.objects.create_user(username="review-admin", is_superuser=True, is_staff=True, is_group_level=True)
    api = APIClient()
    api.force_authenticate(actor)
    return actor, api


def test_group_account_assignment_has_same_scope_and_separation_on_create_and_edit(tenant_a, administrator):
    actor, _ = administrator
    context = {"request": SimpleNamespace(user=actor)}
    local = create_tenant_role(tenant_a, "Rôle agence").group
    operations = Group.objects.create(name="opérations groupe")
    operations.permissions.add(*capability_permissions({"operations"}))
    audit = Group.objects.create(name="audit groupe")
    audit.permissions.add(*capability_permissions({"audit"}))
    member = User.objects.create_user(username="group-member", is_group_level=True)
    for group_ids, valid in [([local.pk], False), ([operations.pk, audit.pk], False), ([audit.pk], True)]:
        create = UserCreateSerializer(data={
            "username": "nouveau-compte", "is_group_level": True, "group_ids": group_ids,
            "email": "nouveau@example.test",
        }, context=context)
        edit = UserSerializer(member, data={"group_ids": group_ids}, partial=True, context=context)
        assert create.is_valid() is valid, create.errors
        assert edit.is_valid() is valid, edit.errors


def test_role_referenced_in_workflow_preserves_both_role_and_group(tenant_a, administrator):
    _, api = administrator
    role = create_tenant_role(tenant_a, "Agent de crédit permanent")
    workflow = WorkflowDefinition.all_tenants.create(tenant=tenant_a, name="Validation", code="approval")
    ApprovalStep.all_tenants.create(tenant=tenant_a, definition=workflow, name="Décision", required_group=role.group)
    url = f"/api/v1/roles/{role.group_id}/"
    assert api.delete(url, HTTP_X_TENANT_ID=str(tenant_a.pk)).status_code == 400
    assert TenantRole.objects.filter(pk=role.pk, group_id=role.group_id).exists()
    workflow.delete()
    assert api.delete(url, HTTP_X_TENANT_ID=str(tenant_a.pk)).status_code == 204
    assert not Group.objects.filter(pk=role.group_id).exists()


def test_programmed_version_can_be_replaced_after_its_withdrawal(tenant_a, administrator):
    _, api = administrator
    now = timezone.now()
    tomorrow = now + timedelta(days=1)
    base = dict(tenant=tenant_a, code="FINANCEMENT", name="Financement", reason="Révision")
    ConfigurationProfile.all_tenants.create(**base, version=1, status="PUBLISHED", effective_from=now - timedelta(days=1))
    ConfigurationProfile.all_tenants.create(**base, version=2, status="RETIRED",
                                           effective_from=tomorrow, retired_at=now)
    assert not active_profiles(tenant_a.pk)
    next_version = ConfigurationProfile.all_tenants.create(**base, version=3, status="REVIEW")
    result = api.post(f"/api/v1/configuration-profiles/{next_version.pk}/publish/", HTTP_X_TENANT_ID=str(tenant_a.pk))
    assert result.status_code == 200, result.data
    assert [p.pk for p in active_profiles(tenant_a.pk, at=tomorrow + timedelta(days=1))] == [next_version.pk]


def test_future_preview_includes_scheduled_settings_and_independent_publication(tenant_a, administrator):
    actor, api = administrator
    start = timezone.now() + timedelta(days=5)
    ConfigurationProfile.all_tenants.create(
        code="socle", name="Groupe programmé", status="PUBLISHED", effective_from=start,
        overrides={"analysis": {"minimum_bank_statement_months": 7}},
    )
    plan = ConfigurationProfile.all_tenants.create(
        tenant=tenant_a, code="filiale", name="Révision future", effective_from=start + timedelta(days=2),
        status="REVIEW", created_by=actor, overrides={"analysis": {"minimum_bank_statement_months": 9}},
    )
    url = f"/api/v1/configuration-profiles/{plan.pk}/"
    headers = {"HTTP_X_TENANT_ID": str(tenant_a.pk)}
    assert api.get(url, **headers).data["requires_other_publisher"]
    result = api.post(url + "preview/", {}, format="json", **headers)
    assert result.status_code == 200, result.content
    assert result.data["before"]["analysis"]["minimum_bank_statement_months"] == 7
    assert result.data["after"]["analysis"]["minimum_bank_statement_months"] == 9


def test_branch_can_follow_a_scheduled_release_of_group_lock(tenant_a, administrator):
    _, api = administrator
    start = timezone.now() + timedelta(days=5)
    base = dict(code="socle", name="Socle", status="PUBLISHED",
                overrides={"analysis": {"minimum_bank_statement_months": 7}})
    ConfigurationProfile.all_tenants.create(**base, version=1, effective_from=start,
                                           locked_keys=["analysis.minimum_bank_statement_months"])
    ConfigurationProfile.all_tenants.create(**base, version=2, effective_from=start + timedelta(days=1))
    local = ConfigurationProfile.all_tenants.create(
        tenant=tenant_a, code="filiale", name="Révision", status="REVIEW", reason="Application prévue",
        effective_from=start + timedelta(days=2), overrides={"analysis": {"minimum_bank_statement_months": 9}},
    )
    result = api.post(f"/api/v1/configuration-profiles/{local.pk}/publish/", HTTP_X_TENANT_ID=str(tenant_a.pk))
    assert result.status_code == 200, result.data


def test_preview_counts_legacy_final_analysis_and_ignores_newer_draft(tenant_a, client_a, product_a, administrator):
    _, api = administrator
    dossier = CreditApplication.all_tenants.create(tenant=tenant_a, reference="AUDIT-PERIMETRE", product=product_a,
                                                 client=client_a, currency="XOF", amount_requested=10000, duration_months=6)
    FinancialAnalysis.all_tenants.bulk_create([
        FinancialAnalysis(tenant=tenant_a, application=dossier, individual_profile="SALARIE", is_reference=False),
        FinancialAnalysis(tenant=tenant_a, application=dossier, individual_profile="INDEPENDANT", is_draft=True, is_reference=False),
    ])
    profile = ConfigurationProfile.all_tenants.create(tenant=tenant_a, code="salaries", name="Salariés",
                                                     individual_profile="SALARIE", client_type="INDIVIDUAL")
    result = api.post(f"/api/v1/configuration-profiles/{profile.pk}/preview/", {}, format="json",
                      HTTP_X_TENANT_ID=str(tenant_a.pk))
    assert result.status_code == 200, result.data
    assert result.data["impact"]["editable_matching"] == 1


def test_revoked_delegation_cannot_be_approved(tenant_a, administrator):
    _, api = administrator
    start = timezone.now().date()
    grant = Delegation.objects.create(
        delegator=User.objects.create_user(username="initiateur", tenant=tenant_a),
        delegate=User.objects.create_user(username="remplacant", tenant=tenant_a),
        start_date=start, end_date=start, is_active=False, approval_required=True,
    )
    url = f"/api/v1/delegations/{grant.pk}/"
    headers = {"HTTP_X_TENANT_ID": str(tenant_a.pk)}
    assert api.get(url, **headers).data["status"] == "REVOKED"
    assert api.post(url + "approve/", **headers).status_code == 400
    grant.refresh_from_db()
    assert not grant.approved_by_id


def test_invalid_organization_settings_and_contact_are_rejected(tenant_a, administrator):
    actor, api = administrator
    form = TenantSerializer(tenant_a, data={"currency": "12!", "timezone": "Inconnu/Inconnu",
                                           "officers": [{"title": "x" * 500, "last_name": "Diallo"}]}, partial=True)
    assert not form.is_valid() and set(form.errors) == {"currency", "timezone", "officers"}
    form = TenantSerializer(tenant_a, data={"currency": "xof", "timezone": "Africa/Dakar"}, partial=True)
    assert form.is_valid(), form.errors
    assert form.save().currency == "XOF"
    assert api.patch("/api/v1/users/me/", {"email": "invalide"}, format="json").status_code == 400
    actor.refresh_from_db()
    assert actor.email != "invalide"


def test_bootstrap_failure_rolls_back_new_branch(administrator, monkeypatch):
    from apps.audit.context import get_current_user
    from apps.common.tenancy import get_current_tenant_id, is_group_context

    _, api = administrator
    previous_context = (get_current_tenant_id(), is_group_context(), get_current_user())

    def unavailable(tenant):
        raise RuntimeError("Initialisation interrompue")

    monkeypatch.setattr("apps.tenants.views.bootstrap_tenant", unavailable)
    with pytest.raises(RuntimeError, match="Initialisation interrompue"):
        api.post("/api/v1/tenants/", {"name": "Filiale temporaire", "code": "TMP", "country": "SN"}, format="json")
    assert not Tenant.objects.filter(code="TMP").exists()
    assert (get_current_tenant_id(), is_group_context(), get_current_user()) == previous_context


def test_mfa_status_follows_confirmed_enrollment(administrator):
    import pyotp

    actor, api = administrator
    assert UserSerializer().fields["mfa_enabled"].read_only
    actor.set_password("mot-de-passe-recette")
    actor.save(update_fields=["password"])
    setup = api.post("/api/v1/auth/mfa/setup/")
    assert setup.status_code == 200
    generator = pyotp.TOTP(setup.data["secret"])
    assert api.post("/api/v1/auth/mfa/confirm/", {"otp": generator.now()}, format="json").status_code == 200
    actor.refresh_from_db()
    assert actor.mfa_enabled
    assert api.post("/api/v1/auth/mfa/setup/").status_code == 409
    response = api.post("/api/v1/auth/mfa/disable/", {"password": "mot-de-passe-recette", "otp": generator.now()}, format="json")
    assert response.status_code == 200
    actor.refresh_from_db()
    assert not actor.mfa_enabled


def test_deleting_unused_branch_removes_its_role_groups_only(tenant_b, administrator):
    _, api = administrator
    created = api.post("/api/v1/tenants/", {"code": "NEW", "name": "Nouvelle agence", "country": "SN"}, format="json")
    assert created.status_code == 201, created.data
    tenant_id = created.data["id"]
    groups = list(TenantRole.objects.filter(tenant_id=tenant_id).values_list("group_id", flat=True))
    assert groups
    other_group = create_tenant_role(tenant_b, "Administration B").group_id
    result = api.delete(f"/api/v1/tenants/{tenant_id}/")
    assert result.status_code == 204, result.data
    assert not Group.objects.filter(pk__in=groups).exists()
    assert Group.objects.filter(pk=other_group).exists()
