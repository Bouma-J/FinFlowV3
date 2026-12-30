from datetime import timedelta
from uuid import uuid4

import pytest
from django.contrib.auth.models import Permission
from django.contrib.contenttypes.models import ContentType
from django.utils import timezone

from apps.accounts.models import User
from apps.documents.models import Document
from apps.documents.preservation import preservation_reason
from apps.credits.models import Loan
from apps.collections.dation_bridge import financial_ops_block_for_loan
from apps.guarantees.models import DationAsset, DationRequest, DationSettlement, Guarantee, GuaranteeMovement
from tests.test_delivery_exposure import exposure_context
from tests.test_collection_financial_evidence import bank

pytestmark = pytest.mark.django_db


@pytest.fixture
def register(exposure_context):
    ctx = exposure_context
    for user in (ctx.actor, ctx.reviewer):
        user.user_permissions.add(*Permission.objects.filter(content_type__app_label__in=["documents", "guarantees"]))
    ctx.loan = Loan.objects.create(tenant=ctx.tenant, application=ctx.app, principal=130, duration_months=12,
        interest_rate=0, disbursed_at=timezone.localdate(), first_due_date=timezone.localdate() + timedelta(days=30))
    acquired = Guarantee.objects.create(tenant=ctx.tenant, client=ctx.client, application=ctx.app,
        reference="Acquisition", guarantee_type="DATION", status="AWAITING_TRANSFER", valuation_currency="XOF")
    ctx.dation = DationRequest.objects.create(tenant=ctx.tenant, agency=ctx.agency, client=ctx.client, application=ctx.app,
        resulting_guarantee=acquired, status="COMPLETED", residual_balance=30, surplus_amount=0,
        completed_at=timezone.now(), cbs_currency="XOF", cbs_total_outstanding=130)
    ctx.source = Guarantee.objects.create(tenant=ctx.tenant, client=ctx.client, application=ctx.app,
        reference="Bien-source", guarantee_type="MORTGAGE", status="AWAITING_TRANSFER", valuation_currency="XOF")
    ctx.asset = DationAsset.objects.create(tenant=ctx.tenant, dation=ctx.dation, value=100, description="Bien A",
        source="EXISTING_GUARANTEE", guarantee=ctx.source, currency="XOF")
    ctx.path = f"/api/v1/dation-requests/{ctx.dation.pk}/settlements/"
    return ctx


def document(ctx):
    return Document.objects.create(tenant=ctx.tenant, category=ctx.category, name="Pièce comptable", file="pieces/acte.pdf",
        content_type=ContentType.objects.get_for_model(ctx.dation), object_id=ctx.dation.pk,
        sha256=uuid4().hex * 2, verification_status="VERIFIED", verified_by=ctx.reviewer)


def payload(ctx, kind, value, **fields):
    return dict(asset=str(ctx.asset.pk), kind=kind, amount=str(value), currency="XOF", reference=uuid4().hex,
        beneficiary_client=str(ctx.client.pk) if kind == "REFUND" else None,
        counterparty="Contrepartie identifiée dans la pièce", justification="Acte et quittance rapprochés.",
        value_date=str(timezone.localdate()), evidence=str(document(ctx).pk), basis=str(document(ctx).pk)) | fields


def declare(ctx, fields):
    ctx.api.force_authenticate(ctx.actor)
    return ctx.api.post(ctx.path, fields, format="json")


def review(ctx, row, approve=True, reviewer=None):
    ctx.api.force_authenticate(reviewer or ctx.reviewer)
    return ctx.api.post(f"{ctx.path}{row['id']}/review/", {"approve": approve, "note": "Contrôle des actes et du mouvement effectué."}, format="json")


def certify_acquisition(ctx):
    assert financial_ops_block_for_loan(ctx.loan)[0]
    assert not GuaranteeMovement.objects.filter(guarantee=ctx.source).exists()
    assert declare(ctx, payload(ctx, "SALE", 150)).status_code == 400
    opening = declare(ctx, payload(ctx, "OPENING", 130))
    assert opening.status_code == 201 and review(ctx, opening.data).status_code == 200
    assert declare(ctx, payload(ctx, "SALE", 150)).status_code == 400
    title = declare(ctx, payload(ctx, "TRANSFER", 100))
    assert title.status_code == 201
    assert review(ctx, title.data, reviewer=ctx.actor).status_code == 403
    assert review(ctx, title.data).status_code == 200
    ctx.source.refresh_from_db()
    assert ctx.source.status == "REALIZED"
    assert GuaranteeMovement.objects.filter(guarantee=ctx.source, movement_type="REALIZATION").count() == 1
    assert financial_ops_block_for_loan(ctx.loan)[0]
    assert declare(ctx, payload(ctx, "SALE", 150)).status_code == 400
    discharge = declare(ctx, payload(ctx, "DISCHARGE", 100))
    assert discharge.status_code == 201 and review(ctx, discharge.data).status_code == 200
    ctx.dation.resulting_guarantee.refresh_from_db()
    assert ctx.dation.resulting_guarantee.status == "ACQUIRED"
    assert not financial_ops_block_for_loan(ctx.loan)[0]



def test_completed_dation_accepts_evidence_for_its_asset_with_filing_rights(register):
    from django.core.files.uploadedfile import SimpleUploadedFile
    ctx = register
    ctx.api.force_authenticate(ctx.actor)
    target = f"/api/v1/dation-requests/{ctx.dation.pk}/documents/"

    def attach():
        return ctx.api.post(target, {"name": "Titre de propriété", "category": "DAT_TITRE", "asset": str(ctx.asset.pk),
            "file": SimpleUploadedFile("transfert.pdf", b"%PDF-1.4\nObjet du transfert\n%%EOF", content_type="application/pdf")}, format="multipart")

    response = attach()
    assert response.status_code == 201, response.data
    proof = Document.all_tenants.get(pk=response.data["id"])
    assert proof.object_id == ctx.asset.pk and proof.verification_status != "VERIFIED"
    user = User.objects.create_user(username="dation-depot", tenant=ctx.tenant, agency=ctx.agency, data_scope="AGENCY")
    user.user_permissions.add(*Permission.objects.filter(content_type__app_label="guarantees"))
    ctx.api.force_authenticate(user)
    assert attach().status_code == 403


def test_sale_costs_partial_allocation_and_evidenced_refund(register):
    ctx = register
    certify_acquisition(ctx)
    assert declare(ctx, payload(ctx, "REFUND", 1)).status_code == 400
    sale = payload(ctx, "SALE", 150, costs="10")
    proposal = declare(ctx, sale)
    assert proposal.status_code == 201, proposal.data
    assert declare(ctx, payload(ctx, "SALE", 120)).status_code == 400
    assert review(ctx, proposal.data, reviewer=ctx.actor).status_code == 403
    confirmed = review(ctx, proposal.data)
    assert confirmed.status_code == 200 and confirmed.data["net"] == "140.00"
    assert review(ctx, proposal.data).status_code == 400
    balance = ctx.api.get(ctx.path).data["balances"][0]
    assert (balance["valuation"], balance["net"], balance["available"]) == ("100.00", "140.00", "140.00")
    assert declare(ctx, payload(ctx, "CLAIM", 31)).status_code == 400
    claim = declare(ctx, payload(ctx, "CLAIM", 30))
    assert claim.status_code == 201 and review(ctx, claim.data).status_code == 200
    assert financial_ops_block_for_loan(ctx.loan)[0]
    assert declare(ctx, payload(ctx, "REFUND", 40, beneficiary_client=str(uuid4()))).status_code == 400
    refund = payload(ctx, "REFUND", 40)
    first = declare(ctx, refund)
    assert first.status_code == 201 and review(ctx, first.data).status_code == 200
    assert declare(ctx, payload(ctx, "REFUND", 40, reference=refund["reference"].upper())).status_code == 400
    assert declare(ctx, payload(ctx, "REFUND", 40, evidence=refund["evidence"])).status_code == 400
    held = declare(ctx, payload(ctx, "RETAIN", 50))
    assert held.status_code == 201
    assert declare(ctx, payload(ctx, "RETAIN", 21)).status_code == 400
    assert review(ctx, held.data, approve=False).status_code == 200
    balance = ctx.api.get(ctx.path).data["balances"][0]
    assert (balance["applied"], balance["refunded"], balance["reserved"], balance["available"]) == ("30.00", "40.00", "0.00", "70.00")
    assert preservation_reason(Document.objects.get(pk=sale["basis"]))
    assert preservation_reason(Document.objects.get(pk=refund["evidence"]))
    assert ctx.api.delete(f"/api/v1/documents/{refund['evidence']}/").status_code == 400


def test_currency_scope_dates_and_source_checks(register):
    ctx = register
    certify_acquisition(ctx)
    assert declare(ctx, payload(ctx, "SALE", 250, currency="EUR")).status_code == 400
    assert declare(ctx, payload(ctx, "SALE", 250, value_date=str(timezone.localdate() - timedelta(days=1)))).status_code == 400
    f = payload(ctx, "SALE", 250)
    assert declare(ctx, f | {"basis": f["evidence"]}).status_code == 400
    proof = document(ctx)
    proof.object_id = ctx.client.pk
    proof.save(update_fields=["object_id"])
    assert declare(ctx, f | {"basis": str(proof.pk)}).status_code == 400
    with_negative_net = declare(ctx, f | {"costs": "260"})
    assert with_negative_net.status_code == 201
    outsider = User.objects.create_user(username="sale-other", tenant=ctx.tenant, agency=ctx.other_agency, data_scope="AGENCY")
    outsider.user_permissions.add(*Permission.objects.filter(content_type__app_label__in=["guarantees", "documents"]))
    assert review(ctx, with_negative_net.data, reviewer=outsider).status_code == 404
    assert review(ctx, with_negative_net.data).data["net"] == "-10.00"
    assert declare(ctx, payload(ctx, "REFUND", 1)).status_code == 400
    assert DationSettlement.objects.filter(kind="SALE").count() == 1
    ctx.dation.cbs_total_outstanding = None
    ctx.dation.save(update_fields=["cbs_total_outstanding"])
    detail = ctx.api.get(f"/api/v1/dation-requests/{ctx.dation.pk}/")
    assert detail.status_code == 200
    assert detail.data["residual_balance"] is None and detail.data["surplus_amount"] is None
    assert detail.data["settlement"]["claim"] is None


def test_second_proposal_reserves_only_reconciled_residual_of_the_same_loan(register, bank):
    from apps.guarantees import process_services
    ctx = register
    _, response, _ = bank
    ctx.client.cbs_client_id = "MEM-1"
    ctx.client.save(update_fields=["cbs_client_id"])
    ctx.loan.core_banking_reference = "PR-A"
    ctx.loan.save(update_fields=["core_banking_reference"])

    def proposal(balance):
        response.update(refDemande="PR-A", encours=str(balance), encoursTotalClient="5000")
        return process_services.initiate_dation_request(client=ctx.client, user=ctx.actor, application=ctx.app,
            additional_assets=[{"description": "Terrain supplémentaire", "value": "20", "currency": "XOF"}])

    with pytest.raises(process_services.ProcessError, match="antérieure"):
        proposal(130)
    certify_acquisition(ctx)
    with pytest.raises(process_services.ProcessError, match="résiduel"):
        proposal(130)
    second = proposal(30)
    assert second.cbs_raw["loan_claim"]["prior_booked_debt"] == "100.00"
    with pytest.raises(process_services.ProcessError, match="réserve déjà"):
        proposal(30)
    assert declare(ctx, payload(ctx, "DISCHARGE", 1)).status_code == 400
    second.status = "APPROVED"
    second.save(update_fields=["status"])
    process_services.complete_dation_request(second)
    assert second.status == "COMPLETED"
    original_asset, original_dation, original_path = ctx.asset, ctx.dation, ctx.path
    ctx.dation, ctx.asset, ctx.path = second, second.assets.get(), f"/api/v1/dation-requests/{second.pk}/settlements/"
    transfer = declare(ctx, payload(ctx, "TRANSFER", 20))
    assert transfer.status_code == 201 and review(ctx, transfer.data).status_code == 200
    paid = declare(ctx, payload(ctx, "DISCHARGE", 20))
    assert paid.status_code == 201 and review(ctx, paid.data).status_code == 200
    ctx.dation, ctx.asset, ctx.path = original_dation, original_asset, original_path
    assert declare(ctx, payload(ctx, "DISCHARGE", 11)).status_code == 400
    remaining = declare(ctx, payload(ctx, "DISCHARGE", 10))
    assert remaining.status_code == 201 and review(ctx, remaining.data).status_code == 200
    assert financial_ops_block_for_loan(ctx.loan)[0]
    with pytest.raises(process_services.ProcessError, match="résiduel"):
        proposal(1)


def test_local_claim_uses_the_verified_statement_for_only_the_chosen_loan(register):
    from apps.credits.local_statement_models import LocalLoanStatement
    from apps.guarantees import process_services
    ctx = register
    ctx.dation.status = "CANCELLED"
    ctx.dation.save(update_fields=["status"])
    ctx.loan.cbs_disbursement_status = "LOCAL"
    ctx.loan.save(update_fields=["cbs_disbursement_status"])
    ctx.client.cbs_client_id = ""
    ctx.client.save(update_fields=["cbs_client_id"])
    proof = document(ctx)
    proof.content_type = ContentType.objects.get_for_model(ctx.app)
    proof.object_id = ctx.app.pk
    proof.save(update_fields=["content_type", "object_id"])
    snapshot = LocalLoanStatement.objects.create(tenant=ctx.tenant, loan=ctx.loan, reference="ARRETE-LOCAL",
        as_of=timezone.localdate(), currency="XOF", principal_balance=92, total_balance=97, overdue_amount=0,
        verified_by=ctx.reviewer, evidence=proof, evidence_sha256=proof.sha256, evidence_version=proof.version)
    url = "/api/v1/dation-requests/preview-cbs/"
    response = ctx.api.get(url, {"client": str(ctx.client.pk), "application": str(ctx.app.pk)})
    assert response.status_code == 200, response.data
    draft = process_services.initiate_dation_request(client=ctx.client, user=ctx.actor, application=ctx.app,
        additional_assets=[{"description": "Terrain B", "value": "100", "currency": "XOF"}])
    assert draft.cbs_total_outstanding == 97 and draft.cbs_raw["loan_claim"]["source"] == "LOCAL_STATEMENT"
    assert draft.cbs_raw["loan_claim"]["observation"] == str(snapshot.pk)
    draft.status = "APPROVED"
    draft.save(update_fields=["status"])
    snapshot.as_of -= timedelta(days=1)
    snapshot.save(update_fields=["as_of"])
    process_services.complete_dation_request(draft)
    assert draft.status == "BLOCKED" and not draft.resulting_guarantee_id


@pytest.mark.django_db(transaction=True)
def test_concurrent_allocations_can_only_reserve_the_available_proceeds(register):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier
    from django.db import close_old_connections, connection
    from rest_framework.exceptions import ValidationError
    from apps.common.tenancy import tenant_context
    from apps.guarantees.settlements import submit_settlement

    if connection.vendor != "postgresql":
        pytest.skip("Verrou de ligne sur la dation")
    ctx = register
    certify_acquisition(ctx)
    sale = declare(ctx, payload(ctx, "SALE", 100))
    assert sale.status_code == 201 and review(ctx, sale.data).status_code == 200
    fields = [payload(ctx, "REFUND", 80), payload(ctx, "RETAIN", 70)]
    barrier = Barrier(2)
    def attempt(posting):
        close_old_connections()
        try:
            with tenant_context(ctx.tenant.pk):
                actor = User.objects.get(pk=ctx.actor.pk)
                barrier.wait(timeout=10)
                try:
                    submit_settlement(ctx.dation, actor, posting)
                    return True
                except ValidationError as error:
                    assert "produit net" in str(error)
                    return False
        finally:
            close_old_connections()
    with ThreadPoolExecutor(max_workers=2) as executor:
        calls = [executor.submit(attempt, field) for field in fields]
        assert sorted(call.result(timeout=20) for call in calls) == [False, True]
    assert DationSettlement.all_tenants.filter(status="PENDING", asset=ctx.asset).count() == 1
