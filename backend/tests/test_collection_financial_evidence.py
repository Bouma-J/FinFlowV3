"""Recette de la preuve d’encours et des règlements imputés aux promesses."""
from datetime import timedelta
from decimal import Decimal
from unittest.mock import Mock

import pytest
from django.utils import timezone

from apps.collections import services as collections
from apps.collections.models import CollectionCase, PaymentPromise, WriteOff
from apps.collections.serializers import PaymentPromiseSerializer
from apps.common.tenancy import tenant_context
from apps.corebanking.models import CoreBankingConnector
from apps.corebanking.services import CoreBankingError, RestAdapter, get_client_outstanding
from apps.guarantees import process_services as dations
from apps.guarantees.models import DationRequest
from tests.test_restructure_writeoff_decision import _loan
from tests.setup_helpers import local_write_off_statement, loss_actors

pytestmark = pytest.mark.django_db


@pytest.fixture
def bank(tenant_a, monkeypatch):
    """Les services de l’application tournent intégralement, seul HTTP est doublé."""
    with tenant_context(tenant_a.pk):
        connector = CoreBankingConnector.objects.create(
            name="Recette banque", tenant=tenant_a, protocol="REST", base_url="https://cbs.invalid",
        )
    body = {"codeAdherent": "MEM-1", "encoursTotalClient": "100000", "currency": "XOF",
            "dateSituation": timezone.localdate().isoformat()}
    monkeypatch.setattr(RestAdapter, "_resolve_bearer_token", lambda self: "recette")
    post = Mock(side_effect=lambda *args, **kwargs: Mock(content=b"json", status_code=200, json=lambda: dict(body)))
    monkeypatch.setattr(RestAdapter, "_http_post", post)
    return connector, body, post


@pytest.mark.parametrize("invalid", [
    {"codeAdherent": "AUTRE"}, {"currency": "EUR"}, {"dateSituation": "2000-01-01"},
    {"encoursTotalClient": None, "limitCredit": 150000}, {"encoursTotalClient": "-1"},
    {"simulated": True}, {"encoursTotalClient": "NaN"},
])
def test_dation_rejects_unattested_bank_balance(tenant_a, bank, invalid):
    _, body, post = bank
    body.update(invalid)
    with tenant_context(tenant_a.pk), pytest.raises(CoreBankingError):
        get_client_outstanding(tenant_a.pk, "MEM-1", currency="XOF")
    post.assert_called_once()


def test_dation_uses_bank_at_opening_and_at_finalization(tenant_a, client_a, product_a, bank):
    connector, body, post = bank
    with tenant_context(tenant_a.pk):
        client_a.cbs_client_id = "MEM-1"
        client_a.save(update_fields=["cbs_client_id"])
        loan = _loan(tenant_a, product_a, client_a, ref="DATION", principal="100000")
        loan.core_banking_reference = "PR-DATION"
        loan.save(update_fields=["core_banking_reference"])
        body.update(refDemande=loan.core_banking_reference, encours="100000", encoursTotalClient="500000")
        request = dations.initiate_dation_request(client=client_a, user=None, application=loan.application,
            asset_description="Terrain", asset_value=100000, as_draft=True, require_full_coverage=True)
        assert request.cbs_total_outstanding == 100000
        request.status = DationRequest.Status.APPROVED
        request.save(update_fields=["status"])
        body["encours"] = "200000"
        dations.complete_dation_request(request)
        assert request.status == "BLOCKED" and not request.resulting_guarantee_id
        body["encours"] = "90000"
        dations.complete_dation_request(request)
        assert request.status == "COMPLETED" and request.resulting_guarantee_id and post.call_count == 3
        connector.mapping_rules = {"disbursement": {"mode": "LOCAL"}}
        connector.save(update_fields=["mapping_rules"])
        with pytest.raises(CoreBankingError):
            get_client_outstanding(tenant_a.pk, "MEM-1", currency="XOF")
        assert post.call_count == 3


@pytest.mark.django_db(transaction=True)
def test_concurrent_dations_reserve_one_loan_once(tenant_a, client_a, product_a, bank):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier
    from django.db import close_old_connections, connection, connections
    if connection.vendor != "postgresql":
        pytest.skip("Vérifie les verrous de lignes PostgreSQL.")
    _, body, _ = bank
    with tenant_context(tenant_a.pk):
        client_a.cbs_client_id = "MEM-1"
        client_a.save(update_fields=["cbs_client_id"])
        loan = _loan(tenant_a, product_a, client_a, ref="DATION-RACE", principal="100000")
        loan.core_banking_reference = "PR-RACE"
        loan.save(update_fields=["core_banking_reference"])
        application = loan.application
        body.update(refDemande="PR-RACE", encours="100000")
    ready = Barrier(2)

    def open_proposal(index):
        close_old_connections()
        try:
            with tenant_context(tenant_a.pk):
                ready.wait(timeout=15)
                try:
                    dations.initiate_dation_request(client=client_a, user=None, application=application,
                        asset_description=f"Bien {index}", asset_value=20000)
                except dations.ProcessError as error:
                    return str(error)
                return "CREATED"
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=2) as workers:
        results = list(workers.map(open_proposal, range(2)))
    assert results.count("CREATED") == 1
    assert sum("réserve déjà" in result for result in results) == 1
    assert DationRequest.all_tenants.filter(application=application).count() == 1


def test_write_off_full_principal_checked_again_for_each_decision(tenant_a, client_a, product_a, bank):
    _, body, _ = bank
    with tenant_context(tenant_a.pk):
        loan = _loan(tenant_a, product_a, client_a, ref="PERTE", principal="100000")
        loan.core_banking_reference = "BANQUE-PERTE"
        loan.save(update_fields=["core_banking_reference"])
        case = CollectionCase.objects.create(tenant=tenant_a, loan=loan, days_overdue=15, overdue_amount=20000)
        body.update(refDemande="BANQUE-PERTE", capitalRestantDu="90000", days_overdue=15, overdue_amount="20000")
        maker, checker = loss_actors(loan)
        for amount in (20000, 100000):
            with pytest.raises(ValueError, match="totalité"):
                collections.propose_write_off(case, amount=amount, reason="Décision de recette")
        request = collections.propose_write_off(case, reason="Perte intégrale", user=maker)
        assert request.amount == 90000 and request.balance_evidence["requested"]["source"] == "CBS"
        body["capitalRestantDu"] = "80000"
        with pytest.raises(ValueError, match="changé"):
            collections.approve_write_off(request, user=checker)
        request.refresh_from_db()
        case.refresh_from_db()
        assert request.status == WriteOff.Status.PENDING and case.overdue_amount == 20000
        collections.cancel_write_off(request)
        replaced = collections.propose_write_off(case, reason="Nouvel arrêté", user=maker)
        done = collections.approve_write_off(replaced, user=checker)
        assert done.amount == 80000 and done.balance_evidence["approved"]["observation"]


def test_local_write_off_needs_current_verified_statement(tenant_a, client_a, product_a):
    with tenant_context(tenant_a.pk):
        loan = _loan(tenant_a, product_a, client_a, ref="PERTE-LOCALE")
        case = CollectionCase.objects.create(tenant=tenant_a, loan=loan, overdue_amount=2000)
        maker, checker = loss_actors(loan)
        statement = local_write_off_statement(loan)
        statement.as_of -= timedelta(days=1)
        statement.save(update_fields=["as_of"])
        with pytest.raises(ValueError, match="arrêté local du jour"):
            collections.propose_write_off(case, reason="Perte")
        statement.as_of = timezone.localdate()
        statement.save(update_fields=["as_of"])
        request = collections.propose_write_off(case, reason="Perte intégrale", user=maker)
        statement.evidence.verification_status = "REJECTED"
        statement.evidence.save(update_fields=["verification_status"])
        with pytest.raises(ValueError, match="pièce"):
            collections.approve_write_off(request, user=checker)


def test_promises_only_consume_confirmed_dated_movements_once(tenant_a, client_a, product_a, bank):
    _, body, _ = bank
    today = timezone.localdate()
    with tenant_context(tenant_a.pk):
        loan = _loan(tenant_a, product_a, client_a, ref="PROMESSE", principal="150000")
        loan.core_banking_reference = "PR-1"
        loan.save(update_fields=["core_banking_reference"])
        case = CollectionCase.objects.create(tenant=tenant_a, loan=loan, overdue_amount=150000)
        first, second = [PaymentPromise.objects.create(tenant=tenant_a, case=case,
            promised_date=today + timedelta(days=days), amount=amount) for amount, days in ((100000, 1), (8000, 2))]
        def payment(ref, amount):
            return {"reference": ref, "refDemande": "PR-1", "devise": "XOF", "dateValeur": today.isoformat(),
                    "montant": amount, "statut": "CONFIRME"}
        body.update(refDemande="PR-1", capitalRestantDu="100000", days_overdue=4, overdue_amount="90000",
                    reglementsConfirmes=[payment("V1", 60000)])
        collections.refresh_loan_overdue(loan)
        first.refresh_from_db()
        assert Decimal(PaymentPromiseSerializer(first).data["remaining_amount"]) == 40000
        collections.refresh_loan_overdue(loan)
        assert first.allocations.count() == 1
        body.update(overdue_amount="45000", reglementsConfirmes=[payment("V1", 60000), payment("V2", 44000)])
        collections.refresh_loan_overdue(loan)
        first.refresh_from_db()
        second.refresh_from_db()
        assert first.status == "KEPT" and second.status == "PENDING"
        assert Decimal(PaymentPromiseSerializer(second).data["remaining_amount"]) == 4000
        body.update(reglementsConfirmes=[], overdue_amount="5000")
        collections.refresh_loan_overdue(loan)
        assert second.allocations.count() == 1
        assert not PaymentPromiseSerializer(second, data={"status": "KEPT"}, partial=True).is_valid()
        body["reglementsConfirmes"] = [payment("NOUVEAU", 1000), payment("V1", 62000)]
        refreshed = collections.refresh_loan_overdue(loan)
        assert refreshed.cbs_sync_error and second.allocations.count() == 1


def test_historical_review_only_reports_unproven_records(tenant_a, client_a, product_a):
    from django.core.management import call_command
    from io import StringIO

    with tenant_context(tenant_a.pk):
        loan = _loan(tenant_a, product_a, client_a, ref="HISTO")
        case = CollectionCase.objects.create(tenant=tenant_a, loan=loan)
        record = WriteOff.objects.create(tenant=tenant_a, case=case, loan=loan,
            amount=1000, write_off_date=timezone.localdate(), reason="Perte ancienne", status="APPLIED")
        output = StringIO()
        call_command("audit_collection_evidence", tenant=tenant_a.code, details=True, stdout=output)
        assert str(record.pk) in output.getvalue() and "sans arrêté de validation conservé : 1" in output.getvalue()
        record.refresh_from_db()
        assert record.status == "APPLIED" and record.balance_evidence == {}


def test_branch_reviewer_sees_only_its_local_loans_awaiting_statements(tenant_a, client_a, product_a):
    from django.contrib.auth.models import Permission
    from rest_framework.test import APIClient
    from apps.accounts.models import User
    from apps.tenants.models import Agency

    with tenant_context(tenant_a.pk):
        first, other = [Agency.objects.create(tenant=tenant_a, code=code, name=code) for code in ("NORD", "SUD")]
        loans = []
        for agency in (first, other):
            loan = _loan(tenant_a, product_a, client_a, ref=f"LOCAL-{agency.code}")
            loan.cbs_disbursement_status = "LOCAL"
            loan.save(update_fields=["cbs_disbursement_status"])
            loan.application.agency = agency
            loan.application.save(update_fields=["agency"])
            loans.append(loan)
        reader = User.objects.create_user(username="lecture-agence", tenant=tenant_a,
                                          agency=first, data_scope="AGENCY")
        reader.user_permissions.add(Permission.objects.get(content_type__app_label="credits", codename="view_loan"))
        api = APIClient()
        api.force_authenticate(reader)
        response = api.get("/api/v1/loans/", {"local_observation": "missing"})
        assert response.status_code == 200 and [row["id"] for row in response.data["results"]] == [str(loans[0].pk)]
