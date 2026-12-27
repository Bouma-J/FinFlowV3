import pytest
from django.contrib.admin.utils import NestedObjects
from django.contrib.auth.models import Permission
from django.db.models.deletion import ProtectedError
from rest_framework.test import APIClient

from apps.accounts.models import User
from apps.common.tenancy import tenant_context
from apps.contracts.models import ContractCategory, ContractTemplate, GeneratedContract
from apps.credits.models import CreditApplication
from apps.sureties.models import Surety, SuretyEngagement
from apps.tenants.models import Agency


pytestmark = pytest.mark.django_db


@pytest.fixture
def portfolio(tenant_a, client_a, product_a):
    with tenant_context(tenant_a.pk):
        agency = Agency.objects.create(tenant=tenant_a, code="A1", name="Agence 1")
        other = Agency.objects.create(tenant=tenant_a, code="A2", name="Agence 2")
        user = User.objects.create_user(username="agent", tenant=tenant_a, agency=agency)
        user.user_permissions.add(*Permission.objects.filter(codename__in=[
            "view_surety", "view_suretyengagement", "view_creditapplication",
        ]))
        surety = Surety.objects.create(tenant=tenant_a, name="Caution test", agency=agency)
        template = ContractTemplate.objects.create(
            tenant=tenant_a, name="Modèle local", category=ContractCategory.SURETY,
        )
        engagements = []
        for branch in [agency, other]:
            app = CreditApplication.objects.create(
                tenant=tenant_a, agency=branch, product=product_a, client=client_a,
                reference=branch.code, amount_requested=150000, duration_months=3,
            )
            eng = SuretyEngagement.objects.create(
                tenant=tenant_a, application=app, surety=surety, amount=50000,
            )
            engagements.append(eng)
            GeneratedContract.objects.create(
                tenant=tenant_a, application=app, surety_engagement=eng, template=template,
                template_name=template.name, category=template.category,
                file="test/caution.docx", signed_file="test/scan.pdf",
                status=GeneratedContract.Status.SIGNED,
            )
    return user, surety, template, engagements[0]


@pytest.mark.parametrize("permission,metadata,files", [
    (None, False, False),
    ("change_generatedcontract", True, False),
    ("add_generatedcontract", True, False),
    ("view_generatedcontract", True, True),
])
def test_engagement_contract_visibility_in_both_views(portfolio, permission, metadata, files):
    user, surety, template, engagement = portfolio
    if permission:
        user.user_permissions.add(Permission.objects.get(
            content_type__app_label="contracts", codename=permission,
        ))
    api = APIClient()
    api.force_authenticate(user)
    detail = api.get(f"/api/v1/sureties/{surety.pk}/")
    assert detail.status_code == 200
    rows = detail.data["engagements"]
    assert [row["id"] for row in rows] == [str(engagement.pk)]
    direct = api.get(f"/api/v1/surety-engagements/{engagement.pk}/")
    assert direct.status_code == 200
    for row in (rows[0], direct.data):
        assert row["contract_template_id"] == (str(template.pk) if metadata else None)
        assert row["contract_status"] == ("SIGNED" if metadata else None)
        assert row["contract_requires_rectification"] is metadata
        assert bool(row["contract_file_url"]) == files
        assert bool(row["contract_signed_file_url"]) == files


def test_surety_catalog_uses_selected_group_tenant(portfolio, tenant_a, tenant_b):
    _, _, template, engagement = portfolio
    with tenant_context(tenant_b.pk):
        ContractTemplate.objects.create(
            tenant=tenant_b, name="Autre catalogue", category=ContractCategory.SURETY,
        )
    group_admin = User.objects.create_superuser(username="admin-catalogue")
    api = APIClient()
    api.force_authenticate(group_admin)
    response = api.get(
        f"/api/v1/surety-engagements/{engagement.pk}/contract_templates/",
        HTTP_X_TENANT_ID=str(tenant_a.pk),
    )
    assert response.status_code == 200
    assert [item["id"] for item in response.data] == [str(template.pk)]


def test_older_active_scan_requires_rectification_without_changing_current_status(portfolio, tenant_a):
    user, _, template, eng = portfolio
    user.user_permissions.add(Permission.objects.get(
        content_type__app_label="contracts", codename="change_generatedcontract",
    ))
    with tenant_context(tenant_a.pk):
        legacy = GeneratedContract.objects.get(surety_engagement=eng)
        legacy.status = GeneratedContract.Status.GENERATED
        legacy.save(update_fields=["status"])
        current = GeneratedContract.objects.create(
            tenant=tenant_a, application=eng.application, surety_engagement=eng,
            template=template, template_name=template.name, category=template.category,
            file="test/nouveau.docx",
        )
    api = APIClient()
    api.force_authenticate(user)
    response = api.get(f"/api/v1/surety-engagements/{eng.pk}/")
    assert response.status_code == 200
    assert response.data["contract_id"] == str(current.pk)
    assert response.data["contract_status"] == "GENERATED"
    assert response.data["contract_requires_rectification"] is True
    assert response.data["contract_signed_file_url"] is None


@pytest.mark.parametrize("target", ["engagement", "surety", "application"])
def test_signed_contract_remains_attached_on_parent_deletion(portfolio, tenant_a, target):
    _, surety, _, eng = portfolio
    group_admin = User.objects.create_superuser(username="admin-suppressions")
    api = APIClient()
    api.force_authenticate(group_admin)
    urls = {
        "engagement": f"/api/v1/surety-engagements/{eng.pk}/",
        "surety": f"/api/v1/sureties/{surety.pk}/",
        "application": f"/api/v1/credit-applications/{eng.application_id}/",
    }
    response = api.delete(urls[target], HTTP_X_TENANT_ID=str(tenant_a.pk))
    assert response.status_code == 400
    with tenant_context(tenant_a.pk):
        signed = GeneratedContract.objects.get(surety_engagement=eng)
        assert signed.surety_engagement.surety_id == surety.pk
        assert signed.application_id == eng.application_id
        assert signed.signed_file.name == "test/scan.pdf"


def test_retain_legacy_and_cancelled_acts_but_allow_unsigned_draft_deletion(portfolio, tenant_a):
    _, _, _, eng = portfolio
    with tenant_context(tenant_a.pk):
        contract = GeneratedContract.objects.get(surety_engagement=eng)
        contract.status = GeneratedContract.Status.GENERATED
        contract.save(update_fields=["status"])
        with pytest.raises(ProtectedError):
            SuretyEngagement.objects.filter(pk=eng.pk).delete()
        contract.status = GeneratedContract.Status.CANCELLED
        contract.signed_file = ""
        contract.save(update_fields=["status", "signed_file"])
        preview = NestedObjects(using="default")
        preview.collect([eng.surety])
        assert contract in preview.protected
        with pytest.raises(ProtectedError):
            SuretyEngagement.objects.filter(pk=eng.pk).delete()
        contract.status = GeneratedContract.Status.GENERATED
        contract.save(update_fields=["status"])
        eng.delete()
        contract.refresh_from_db()
        assert contract.surety_engagement_id is None
        contract.application.delete()
        assert not GeneratedContract.objects.filter(pk=contract.pk).exists()
