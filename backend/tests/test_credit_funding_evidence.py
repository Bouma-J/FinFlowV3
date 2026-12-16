from datetime import date
from decimal import Decimal
from types import SimpleNamespace

import pytest

from apps.common.tenancy import tenant_context
from apps.configuration.services import analysis_requirement_failures
from apps.credits.amounts import financing_summary
from apps.credits.analysis_details import detail_metrics, external_loan_count, validate_details
from apps.credits.instruction_policy import financing_purpose_error
from apps.credits.governance import freeze_approval, setup_checks
from apps.credits.eligibility import eligibility_values
from apps.credits.models import CreditApplication, FinancialAnalysis
from apps.credits.serializers import CreditApplicationSerializer, FinancialAnalysisSerializer


def test_shares_and_funding_gap_distinguish_unknown_from_verified_zero():
    app = CreditApplication(project_total_cost=10000000, amount_requested=8000000, amount_proposed=6000000,
                            verified_contribution=2000000, confirmed_cofinancing=0)
    plan = financing_summary(app, {"net_after_fees": "5900000"})
    assert plan == {"requested_share": 80, "proposed_share": 60, "approved_share": None,
                    "net_credit": 5900000, "funding_gap": 2100000}
    app.confirmed_cofinancing = None
    assert financing_summary(app, {"net_after_fees": "5900000"})["funding_gap"] is None
    app.purpose_type = "EQUIPMENT"
    assert "preuve" in financing_purpose_error(app)
    app.funding_evidence, app.funding_verified_on = "Relevé et attestation", date(2026, 6, 1)
    assert not financing_purpose_error(app)


def test_group_concentration_and_project_phases_keep_their_own_bases():
    rows = [{"milestone": "Fondations", "as_of": "2026-06-01", "cost_to_complete": "900",
             "available_cash": "500", "presales_collected": "300", "committed_undrawn": "250"},
            {"milestone": "Livraison", "cost_to_complete": "150"}]
    details = validate_details({"largest_contribution": "800", "group_arrears_amount": "50", "project_phases": rows})
    analysis = FinancialAnalysis(client_type="PROFESSIONAL", collective_contributions=Decimal("1000"),
                                 reference_period="QUARTERLY", analysis_details=details)
    metrics = detail_metrics(analysis)
    assert metrics["largest_contributor_share"] == 80
    assert metrics["largest_contribution_monthly"] == Decimal("800") / 3
    assert [row["funding_gap"] for row in metrics["project_phase_funding"]] == [150, None]


def test_evidence_table_when_required_needs_a_dated_source(monkeypatch):
    config = {"forms": {"analysis_fields": []}, "analysis": {"required_detail_tables": ["repayment_evidence"]}}
    monkeypatch.setattr("apps.configuration.services.application_configuration", lambda application: config)
    row = {"assumption": "Ventes de la récolte", "amount": "0"}
    analysis = SimpleNamespace(analysis_details={"repayment_evidence": [row]}, bank_statement_months=0)
    assert analysis_requirement_failures(None, analysis)
    row.update(source="Bon de livraison", observed_on="2026-06-01")
    assert analysis_requirement_failures(None, analysis) == []


@pytest.mark.django_db
def test_bureau_only_count_is_normalized_on_api_read_and_write(tenant_a, client_a, product_a):
    with tenant_context(tenant_a.id):
        app = CreditApplication.objects.create(tenant=tenant_a, client=client_a, product=product_a,
                                              amount_requested=500000, duration_months=12)
        data = {"external_credits": [{"bureau_checked": "yes", "bureau_date": "2026-06-01"}]}
        analysis = FinancialAnalysis.objects.create(tenant=tenant_a, application=app, client_type="INDIVIDUAL",
                                                    active_loans_count=1, analysis_details=data)
        assert FinancialAnalysisSerializer(analysis).data["active_loans_count"] == 0
        analysis.refresh_from_db()
        assert analysis.active_loans_count == 1
        serializer = FinancialAnalysisSerializer(analysis, data={"analysis_details": data, "active_loans_count": 5}, partial=True)
        assert serializer.is_valid(), serializer.errors
        assert serializer.save().active_loans_count == 0
        app.purpose_type, app.contract_type = "CONSUMPTION", "CDD"
        app.contract_end_date, app.last_due_date = date(2026, 7, 31), date(2026, 8, 15)
        analysis.pension_income = Decimal("250000")
        values = eligibility_values(app, analysis, None, date(2026, 6, 1))
        assert values["has_pension"] and values["fixed_term_covers_maturity"] is False
        assert values["purpose_type"] == "CONSUMPTION" and values["campaign_analysis"] is False
        assert external_loan_count({}, 4) == 4
        assert external_loan_count({"external_credits": [{"outstanding": "123.45"}, data["external_credits"][0]]}, 4) == 1
        assert external_loan_count({"external_credits": [{"institution": "Autre prêteur", "status": "CLOSED",
                                                         "monthly_payment": "200"}]}, 1) == 0


@pytest.mark.django_db
def test_funding_plan_roundtrip_and_revised_quota(tenant_a, client_a, product_a):
    with tenant_context(tenant_a.id):
        app = CreditApplication.objects.create(tenant=tenant_a, client=client_a, product=product_a,
                                              project_total_cost=1000000, amount_requested=800000, duration_months=12,
                                              purpose_type="EQUIPMENT")
        fields = {"verified_contribution": "100000", "confirmed_cofinancing": "0",
                  "funding_verified_on": "2025-06-01", "funding_evidence": "Relevé confirmé"}
        serializer = CreditApplicationSerializer(app, data=fields, partial=True)
        assert serializer.is_valid(), serializer.errors
        serializer.save()
        app.amount_proposed = Decimal("600000")
        app.save(update_fields=["amount_proposed"])
        app.refresh_from_db()
        assert app.financed_quota == Decimal("60")
        assert app.funding_evidence == fields["funding_evidence"]
        assert not financing_purpose_error(app)
        assert CreditApplicationSerializer(app).data["financing_summary"]["proposed_share"] == "60.00"
        serializer = CreditApplicationSerializer(app, data={"confirmed_cofinancing": None}, partial=True)
        assert serializer.is_valid(), serializer.errors
        assert CreditApplicationSerializer(serializer.save()).data["financing_summary"]["funding_gap"] is None
        freeze_approval(app)
        app.project_total_cost = Decimal("1150000")
        app.save(update_fields=["project_total_cost"])
        assert any("coût du projet" in message for message in setup_checks(app))
