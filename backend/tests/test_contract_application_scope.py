import pytest
from django.contrib.auth.models import Permission
from rest_framework.test import APIClient

from apps.accounts.models import DataScope, User
from apps.common.tenancy import tenant_context
from apps.contracts.models import ContractTemplate, GeneratedContract
from apps.credits.models import CreditApplication
from apps.tenants.models import Agency


pytestmark = pytest.mark.django_db


@pytest.fixture
def contract_records(tenant_a, client_a, product_a):
    with tenant_context(tenant_a.pk):
        agency = Agency.objects.create(tenant=tenant_a, code="A1", name="Agence 1")
        other = Agency.objects.create(tenant=tenant_a, code="A2", name="Agence 2")
        reader = User.objects.create_user(username="lecteur_acte", tenant=tenant_a, agency=agency)
        reader.user_permissions.add(*Permission.objects.filter(codename__in=[
            "view_creditapplication", "view_generatedcontract", "view_contracttemplate",
        ]))
        template = ContractTemplate.objects.create(tenant=tenant_a, name="Acte")
        records = {}
        for reference, author, branch in (
            ("PERSONNEL", reader, agency), ("AGENCE", None, agency), ("FILIALE", None, other),
        ):
            application = CreditApplication.objects.create(
                tenant=tenant_a, reference=reference, client=client_a, product=product_a,
                created_by=author, agency=branch, amount_requested=10000, duration_months=12,
            )
            records[reference] = GeneratedContract.objects.create(
                tenant=tenant_a, application=application, template=template, template_name=template.name,
            )
    return reader, template, records


@pytest.mark.parametrize(("scope", "references"), [
    (DataScope.OWN, {"PERSONNEL"}),
    (DataScope.AGENCY, {"PERSONNEL", "AGENCE"}),
    (DataScope.TENANT, {"PERSONNEL", "AGENCE", "FILIALE"}),
])
def test_contract_listing_inherits_application_scope(contract_records, scope, references):
    reader, _, records = contract_records
    reader.data_scope = scope
    reader.save(update_fields=["data_scope"])
    api = APIClient()
    api.force_authenticate(reader)
    response = api.get("/api/v1/generated-contracts/")
    assert response.status_code == 200
    assert {row["id"] for row in response.data["results"]} == {
        str(records[reference].pk) for reference in references
    }


def test_group_contract_listing_uses_selected_tenant(contract_records, tenant_a, tenant_b):
    _, _, records = contract_records
    user = User.objects.create_superuser("groupe_actes")
    api = APIClient()
    api.force_authenticate(user)
    for selection, count in ((tenant_a, len(records)), (tenant_b, 0), (None, 0)):
        headers = {"HTTP_X_TENANT_ID": str(selection.pk)} if selection else {}
        response = api.get("/api/v1/generated-contracts/", **headers)
        assert response.status_code == 200
        assert response.data["count"] == count


def test_applicable_template_returns_current_contract_with_read_permission(contract_records, tenant_a):
    reader, template, records = contract_records
    previous = records["PERSONNEL"]
    with tenant_context(tenant_a.pk):
        revised = GeneratedContract.objects.create(
            tenant=tenant_a, application_id=previous.application_id, template=template,
            template_name=template.name, signed_file="signed/legacy.pdf",
        )
    api = APIClient()
    api.force_authenticate(reader)
    response = api.get("/api/v1/contract-templates/applicable/", {"application": previous.application_id})
    assert response.status_code == 200
    assert response.data[0]["generated_contract_id"] == str(revised.pk)
    assert response.data[0]["generated_contract_status"] == GeneratedContract.Status.GENERATED
    assert response.data[0]["generated_contract_requires_rectification"] is True

    reader.user_permissions.remove(Permission.objects.get(codename="view_generatedcontract"))
    api.force_authenticate(User.objects.get(pk=reader.pk))
    response = api.get("/api/v1/contract-templates/applicable/", {"application": previous.application_id})
    assert response.status_code == 200
    assert response.data[0]["generated_contract_id"] is None
    assert response.data[0]["generated_contract_status"] is None
    assert response.data[0]["generated_contract_requires_rectification"] is False


@pytest.mark.parametrize("can_read", [True, False])
def test_credit_responses_filter_contract_evidence_without_changing_stored_snapshot(
    contract_records, tenant_a, can_read,
):
    reader, _, records = contract_records
    application = records["PERSONNEL"].application
    contracts = [{"template_name": "Acte de test", "signed_file": "document.pdf"}]
    evidence = {"contracts": contracts, "documents": []}
    application.approval_snapshot = evidence
    application.setup_review = {"snapshot": evidence}
    application.save(update_fields=["approval_snapshot", "setup_review"])
    if not can_read:
        reader.user_permissions.remove(Permission.objects.get(codename="view_generatedcontract"))
    api = APIClient()
    api.force_authenticate(reader)
    url = f"/api/v1/credit-applications/{application.pk}/"
    expected = evidence if can_read else {"documents": []}
    for path, approval_key, review_key in (
        (url, "approval_snapshot", "setup_review"),
        (url + "setup-review/", "approval", "review"),
    ):
        response = api.get(path)
        assert response.status_code == 200
        assert response.data[approval_key] == expected
        assert response.data[review_key]["snapshot"] == expected
    with tenant_context(tenant_a.pk):
        application.refresh_from_db()
        assert application.approval_snapshot == evidence
        assert application.setup_review["snapshot"] == evidence
