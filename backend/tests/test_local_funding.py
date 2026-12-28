from datetime import timedelta
from decimal import Decimal

import pytest
from django.contrib.auth.models import Permission
from django.contrib.contenttypes.models import ContentType
from django.core.files.uploadedfile import SimpleUploadedFile
from rest_framework.test import APIClient

from apps.collections.models import CollectionFinancialPosting
from apps.common.tenancy import tenant_context
from apps.documents.models import Document, DocumentCategory
from apps.documents.preservation import preservation_reason
from apps.reporting.services import build_dashboard
from tests.test_restructure_writeoff_decision import _loan

pytestmark = pytest.mark.django_db


@pytest.fixture
def scenario(tenant_a, product_a, client_a, django_user_model, tmp_path, settings):
    settings.MEDIA_ROOT = tmp_path
    with tenant_context(tenant_a.pk):
        cmpt, executor, checker = [
            django_user_model.objects.create_user(
                username=name, tenant=tenant_a, data_scope="TENANT"
            )
            for name in ("comptable", "caissier", "verificateur")
        ]
        perms = Permission.objects.filter(
            codename__in=["view_loan", "reconcile_financialposting", "view_document"]
        )
        for actor in (cmpt, executor):
            actor.user_permissions.add(*perms)
        category, _ = DocumentCategory.objects.get_or_create(
            tenant=tenant_a, code="OFFRE_CREDIT", defaults={"label": "Offre"}
        )

        def dossier(name, legacy=False):
            loan = _loan(tenant_a, product_a, client_a, ref=name)
            loan.cbs_disbursement_status = "LOCAL"
            loan.save(update_fields=["cbs_disbursement_status"])
            app = loan.application
            app.setup_authorization = {"executed_by": str(executor.pk)}
            if not legacy:
                app.setup_authorization["local_funding_terms"] = {
                    "principal": "12000",
                    "net": "11900",
                    "fees": "100",
                    "currency": "XOF",
                }
            app.save(update_fields=["setup_authorization"])

            def proof(label):
                document = Document.objects.create(
                    tenant=tenant_a,
                    category=category,
                    name=label,
                    file=SimpleUploadedFile(
                        "justificatif.txt", (name + label).encode()
                    ),
                    uploaded_by=executor,
                    verified_by=checker,
                    verification_status="VERIFIED",
                    content_type=ContentType.objects.get_for_model(app),
                    object_id=app.pk,
                )
                document.compute_hash()
                document.save(update_fields=["sha256", "size_bytes"])
                return document

            docs = [
                proof(label) for label in ("MOUVEMENT", "GRAND-LIVRE", "CONDITIONS")
            ]
            data = dict(
                value_date=loan.disbursed_at.isoformat(),
                currency="XOF",
                principal="12000",
                net_received="11900",
                fees_charged="100",
                cash_source="CASH",
                cash_reference="MVT-01",
                ledger_reference="GL-2026-01",
                ledger_document=str(docs[1].pk),
                payment_document=str(docs[0].pk),
            )
            return loan, docs, data

        yield cmpt, executor, dossier


def api_for(actor):
    api = APIClient()
    api.force_authenticate(actor)
    return api


def test_local_funding_initial_pending_then_evidence_by_independent_accountant(
    scenario,
):
    accountant, executor, dossier = scenario
    loan, docs, data = dossier("PRET-LOCAL")
    api = api_for(accountant)
    path = f"/api/v1/loans/{loan.pk}/local-funding/"
    assert api.get(path).data == {"state": "PENDING", "requires_terms_document": False}
    assert api.get("/api/v1/loans/?local_funding=pending").data["count"] == 1
    assert (
        api.get("/api/v1/loans/?local_funding=pending&currency=EUR").data["count"] == 0
    )
    assert (
        api.get("/api/v1/loans/?local_funding=pending&currency=XOF").data["count"] == 1
    )
    pending = build_dashboard(loan.tenant_id)["portfolio"]["balances_by_currency"][0]
    assert pending["local_funding_pending"] == 1 and pending[
        "local_pending_principal"
    ] == Decimal("12000")
    assert api_for(executor).post(path, data, format="json").status_code == 403
    for changed in (
        {"currency": "EUR"},
        {"value_date": str(loan.disbursed_at + timedelta(days=1))},
        {"net_received": "11800"},
        {"net_received": "11850", "fees_charged": "150"},
    ):
        assert api.post(path, {**data, **changed}, format="json").status_code == 400
    docs[0].verification_status = "PENDING"
    docs[0].save(update_fields=["verification_status"])
    assert api.post(path, data, format="json").status_code == 400
    docs[0].verification_status = "VERIFIED"
    docs[0].save(update_fields=["verification_status"])
    observed = api.post(path, data, format="json")
    assert observed.status_code == 201, observed.data
    assert api.post(path, data, format="json").status_code == 200
    assert (
        api.post(path, {**data, "ledger_reference": "GL-02"}, format="json").status_code
        == 400
    )
    result = api.get(path).data
    assert result["state"] == "RECONCILED"
    assert (result["cash_reference"], result["ledger_reference"]) == (
        "MVT-01",
        "GL-2026-01",
    )
    viewer = docs[0].verified_by
    viewer.user_permissions.add(Permission.objects.get(codename="view_loan"))
    read_only = api_for(viewer)
    assert read_only.get(path).data["state"] == "RECONCILED"
    assert "ledger_reference" not in read_only.get(path).data
    assert read_only.post(path, data, format="json").status_code == 403
    assert api.get("/api/v1/loans/?local_funding=pending").data["count"] == 0
    assert api.get("/api/v1/loans/?local_funding=reconciled").data["count"] == 1
    balances = build_dashboard(loan.tenant_id)["portfolio"]["balances_by_currency"][0]
    assert (
        balances["local_funding_reconciled"] == 1
        and balances["local_funding_pending"] == 0
    )
    assert CollectionFinancialPosting.objects.get().reference == "GL-2026-01"
    assert preservation_reason(docs[0]) and preservation_reason(docs[1])


def test_historical_signed_terms_and_double_use_rejected(scenario):
    accountant, _, dossier = scenario
    first, proof, data = dossier("ANTERIEUR", legacy=True)
    second, _, other = dossier("AUTRE-PRET")
    api = api_for(accountant)
    path = f"/api/v1/loans/{first.pk}/local-funding/"
    other_path = f"/api/v1/loans/{second.pk}/local-funding/"
    assert api.get(path).data["requires_terms_document"]
    assert api.post(path, data, format="json").status_code == 400
    assert (
        api.post(
            path, {**data, "terms_document": data["ledger_document"]}, format="json"
        ).status_code
        == 400
    )
    original_digest = proof[2].sha256
    proof[2].sha256 = proof[0].sha256
    proof[2].save(update_fields=["sha256"])
    assert (
        api.post(
            path, {**data, "terms_document": str(proof[2].pk)}, format="json"
        ).status_code
        == 400
    )
    proof[2].sha256 = original_digest
    proof[2].save(update_fields=["sha256"])
    result = api.post(path, {**data, "terms_document": str(proof[2].pk)}, format="json")
    assert result.status_code == 201, result.data
    assert preservation_reason(proof[2])
    assert (
        api.post(
            other_path, {**other, "cash_reference": "MVT-02"}, format="json"
        ).status_code
        == 400
    )
    assert (
        api.post(
            other_path, {**other, "ledger_reference": "GL-02"}, format="json"
        ).status_code
        == 400
    )
    assert (
        api.post(
            other_path,
            {
                **other,
                "cash_reference": "MVT-02",
                "ledger_reference": "GL-02",
                "payment_document": str(proof[0].pk),
            },
            format="json",
        ).status_code
        == 400
    )
    assert CollectionFinancialPosting.objects.count() == 1
