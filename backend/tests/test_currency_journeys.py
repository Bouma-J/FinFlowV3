"""Montants du recouvrement et des sûretés suivis dans leur devise d'origine."""
from decimal import Decimal

import pytest
from django.utils import timezone

from apps.collections.models import CollectionCase
from apps.collections.services import refresh_loan_overdue
from apps.common.tenancy import tenant_context
from apps.credits.collateral import build_collateral_summary
from apps.credits.instruction_policy import _coverage_ok
from apps.credits.models import AnalysisThreshold, CreditApplication, Loan
from apps.guarantees import process_services as dations
from apps.guarantees.models import Guarantee
from tests.test_collection_financial_evidence import bank
from tests.test_restructure_writeoff_decision import _loan

pytestmark = pytest.mark.django_db


def test_foreign_collateral_has_no_coverage_and_acquired_assets_are_excluded(tenant_a, client_a, product_a, bank):
    _, response, _ = bank
    response.update(currency="EUR", encoursTotalClient="10000")
    with tenant_context(tenant_a.pk):
        client_a.cbs_client_id = "MEM-1"
        client_a.save(update_fields=["cbs_client_id"])
        application = CreditApplication.objects.create(tenant=tenant_a, client=client_a, product=product_a,
            reference="FX", currency="EUR", duration_months=12, amount_requested=10000)
        loan = Loan.objects.create(tenant=tenant_a, application=application, principal=10000, duration_months=12,
            interest_rate=0, disbursed_at=timezone.localdate(), first_due_date=timezone.localdate(), core_banking_reference="PR-EUR")
        second = CreditApplication.objects.create(tenant=tenant_a, client=client_a, product=product_a,
            reference="FX-SECOND", currency="EUR", duration_months=12, amount_requested=75000)
        second_loan = Loan.objects.create(tenant=tenant_a, application=second, principal=75000, duration_months=12, interest_rate=0,
            disbursed_at=timezone.localdate(), first_due_date=timezone.localdate(), core_banking_reference="PR-SECOND")
        response.update(refDemande=loan.core_banking_reference, encours="10000", encoursTotalClient="85000")
        with pytest.raises(dations.ProcessError):
            dations.initiate_dation_request(client=client_a, user=None, additional_assets=[{"description":"Panier", "value":85000}])

        foreign = Guarantee.objects.create(tenant=tenant_a, client=client_a, application=application, reference="BIEN-XOF",
            guarantee_type="MORTGAGE", status="ACTIVE", valuation_currency="XOF", value_to_consider=Decimal("1000000"))
        summary = build_collateral_summary(application)
        assert summary["guarantee_coverage_pct"] is None and _coverage_ok(application) is False
        assert summary["guarantees_retained_total"] is None and foreign.ltv_ratio is None
        with pytest.raises(dations.ProcessError, match="EUR"):
            dations.initiate_dation_request(client=client_a, user=None, application=application, guarantee_ids=[foreign.pk])
        with pytest.raises(dations.ProcessError, match="EUR"):
            dations.initiate_dation_request(client=client_a, user=None, application=application,
                additional_assets=[{"description": "Bien additionnel", "value": 10000, "currency": "XOF"}])

        foreign.status = "RELEASED"
        foreign.save(update_fields=["status"])
        domestic = Guarantee.objects.create(tenant=tenant_a, client=client_a, application=application, reference="BIEN-EUR",
            guarantee_type="MORTGAGE", status="ACTIVE", valuation_currency="EUR", value_to_consider=Decimal("10000"))
        thresholds = AnalysisThreshold.for_application(application)
        thresholds.haircut_mortgage = Decimal("0")
        assert build_collateral_summary(application, thresholds)["guarantee_coverage_pct"] == "100.00"
        second_loan.cbs_contract_number = " pr-eur "
        second_loan.save(update_fields=["cbs_contract_number"])
        with pytest.raises(dations.ProcessError, match="plusieurs prêts"):
            dations.initiate_dation_request(client=client_a, user=None, application=application, guarantee_ids=[domestic.pk])
        second_loan.cbs_contract_number = ""
        second_loan.save(update_fields=["cbs_contract_number"])
        response["codeAdherent"] = "AUTRE-CLIENT"
        with pytest.raises(dations.ProcessError, match="matricule"):
            dations.initiate_dation_request(client=client_a, user=None, application=application, guarantee_ids=[domestic.pk])
        response["codeAdherent"] = client_a.cbs_client_id
        request = dations.initiate_dation_request(client=client_a, user=None, application=application,
            require_full_coverage=True, guarantee_ids=[domestic.pk])
        assert request.cbs_total_outstanding == 10000 and request.cbs_raw["loan_claim"]["loan_id"] == str(loan.pk)
        assert request.covers_claim() and request.assets.get().currency == "EUR"
        request.status = "APPROVED"
        request.save(update_fields=["status"])
        response.update(refDemande="PR-SECOND", encours="75000")
        dations.complete_dation_request(request)
        assert request.status == "BLOCKED" and not request.resulting_guarantee_id
        response.update(refDemande=loan.core_banking_reference, encours="10000")
        dations.complete_dation_request(request)
        assert request.cbs_total_outstanding == 10000
        assert request.resulting_guarantee.status == "AWAITING_TRANSFER"
        assert request.resulting_guarantee.valuation_currency == "EUR"
        assert build_collateral_summary(application)["guarantees"] == []


@pytest.mark.parametrize("fault", ["currency", "missing_currency", "dateSituation", "refDemande"])
def test_recovery_keeps_last_confirmed_balance(tenant_a, client_a, product_a, bank, fault):
    _, body, _ = bank
    with tenant_context(tenant_a.pk):
        loan = _loan(tenant_a, product_a, client_a, ref="FX-R")
        loan.application.currency = "EUR"
        loan.application.save(update_fields=["currency"])
        loan.core_banking_reference = "PRET-EUR"
        loan.save(update_fields=["core_banking_reference"])
        body.update(refDemande="PRET-EUR", currency="EUR", encours="1000", days_overdue=45, overdue_amount="800")
        case = refresh_loan_overdue(loan)
        assert case.overdue_amount == 800
        # L'erreur de synchronisation doit rester accessible au gestionnaire.
        body["overdue_amount"] = "900"
        if fault == "missing_currency":
            del body["currency"]
        else:
            body[fault] = {"currency": "XOF", "dateSituation": "2000-01-01", "refDemande": "AUTRE"}[fault]
        refreshed = refresh_loan_overdue(loan)
        assert refreshed.pk == case.pk and refreshed.overdue_amount == 800 and refreshed.cbs_sync_error
        assert CollectionCase.objects.filter(loan=loan).count() == 1
