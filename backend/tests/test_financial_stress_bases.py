from decimal import Decimal as D
from unittest.mock import patch

import pytest

from apps.common.tenancy import tenant_context
from apps.credits.analysis_details import validate_details
from apps.credits.analytics import compute_metrics
from apps.credits.models import AnalysisThreshold, CreditApplication, FinancialAnalysis
from apps.credits.serializers import FinancialAnalysisSerializer


def calculate(kind, details, *, drop="20", period="MONTHLY", **fields):
    application = CreditApplication(periodicity="MONTHLY", duration_months=12)
    analysis = FinancialAnalysis(
        application=application, client_type=kind, reference_period=period,
        analysis_details=validate_details(details), new_installment=D("100"), **fields,
    )
    with patch("apps.credits.analytics.guarantee_coverage", return_value=None):
        return compute_metrics(analysis, AnalysisThreshold(stress_pct=D(drop)), configuration={"legacy": True})


CAMPAIGN = {"campaign_open": "yes", "campaign_revenue": "14400", "campaign_charges": "8400"}
CREATION = {"activity_creation": "yes"}
FORECAST = {"projected_monthly_inflows": D("1200"), "projected_monthly_outflows": D("700")}
SHOCKS = {"purchase_stress_pct": "50", "receivable_delay_days": "6"}
BASES = {"stress_monthly_purchases": "200", "stress_monthly_credit_sales": "300"}


@pytest.mark.parametrize(("expenses", "income"), [(None, 250000), ("0", 320000), ("90000", 257000), ("110000", 240000)])
def test_extra_activity_uses_documented_costs_and_keeps_losses(expenses, income):
    row = {"label": "Commerce", "turnover": "100000", "expenses": expenses}
    metrics = calculate("INDIVIDUAL", {"extra_activities": [row]}, salary_income=D("250000"), informal_income_weight=D(70))
    assert metrics["weighted_income"] == income


@pytest.mark.parametrize("kind", ["INDIVIDUAL", "PROFESSIONAL", "CORPORATE"])
@pytest.mark.parametrize("details,fields", [(CAMPAIGN, {}), (CREATION, FORECAST)])
def test_seasonal_and_creation_stress_use_the_expenses_of_the_selected_activity(kind, details, fields):
    metrics = calculate(kind, {**details, **SHOCKS, **BASES}, has_side_activity=True, **fields)
    assert metrics["stress_assumptions"]["monthly_purchase_shock"] == D("100")
    assert metrics["stress_assumptions"]["collection_shock"] == D("60")
    assert metrics["stress_assumptions"]["missing_bases"] == []
    assert metrics["global_dscr"] == D("5")
    assert metrics["dscr_stress"] == D("1")
    assert metrics["stress_residual"] == 0


@pytest.mark.parametrize("details,fields", [(CAMPAIGN, {}), (CREATION, FORECAST)])
def test_total_charges_are_not_treated_as_purchases_and_cash_inflows_are_not_assumed_credit_sales(details, fields):
    # Historical enterprise sales and purchases belong to a different cash flow.
    missing = calculate("CORPORATE", {**details, **SHOCKS}, turnover=D("9000"), cogs=D("4000"), **fields)
    assert missing["stress_assumptions"]["missing_bases"] == ["purchases", "credit_sales"]
    assert missing["stress_assumptions"]["monthly_purchase_shock"] is None
    assert missing["flags"]["dscr_stress_ok"] is None
    assert missing["stress_residual"] is missing["dscr_stress"] is None
    assert missing["global_dscr"] == D("5")
    zero = calculate("CORPORATE", {
        **details, **SHOCKS, "stress_monthly_purchases": "0", "stress_monthly_credit_sales": "0",
    }, **fields)
    assert zero["stress_assumptions"]["missing_bases"] == []
    assert zero["dscr_stress"] == D("2.60")


def test_zero_shock_keeps_same_income_when_another_activity_is_loss_making():
    metrics = calculate("INDIVIDUAL", {"extra_activities": [
        {"label": "Vente", "turnover": "120000", "expenses": "20000"},
        {"label": "Transport", "turnover": "30000", "expenses": "80000"},
    ]}, drop="0", salary_income=D("100000"), informal_income_weight=D("50"))
    assert metrics["weighted_income"] == D("100000")
    assert metrics["debt_ratio_stress"] == metrics["debt_ratio"] == D("0.10")
    assert metrics["stress_residual"] == metrics["safety_margin"] == D("99900")


@pytest.mark.parametrize("period,months", [("MONTHLY", 1), ("QUARTERLY", 3)])
def test_group_charges_and_delayed_sales_reduce_cash_without_raising_the_reported_gross_revenues(period, months):
    metrics = calculate("PROFESSIONAL", {"group_has_activity": "yes", **BASES, **SHOCKS}, period=period,
                        collective_contributions=D("1000") * months, collective_operating_expenses=D("200") * months,
                        group_activity_turnover=D("200") * months, group_activity_expenses=D("40") * months)
    assert metrics["safety_margin"] == D("860")
    assert metrics["monthly_collective_contributions"] == D("1000")
    assert metrics["stress_residual"] == D("460")
    assert metrics["debt_ratio_stress"] == D("11.11")


def test_historical_enterprise_margin_includes_purchases_delay_and_existing_debt():
    metrics = calculate("CORPORATE", {"period_purchases": "200", **SHOCKS}, turnover=D("1200"),
                        cogs=D("700"), existing_debt_monthly=D("40"))
    assert metrics["stress_assumptions"]["purchase_basis"] == "period_purchases"
    assert metrics["stress_assumptions"]["credit_sales_basis"] == "turnover_proxy"
    assert metrics["stress_assumptions"]["collection_shock"] == D("240")
    assert metrics["stress_residual"] == D("-220")


def test_group_campaign_bridge_includes_other_receipts_and_operating_costs():
    metrics = calculate("PROFESSIONAL", {"campaign_open": "yes", "campaign_revenue": "120000"},
                        collective_contributions=D("20000"), collective_other_income=D("30000"),
                        collective_operating_expenses=D("15000"))
    assert metrics["campaign_monthly_surplus"] == D("10000")
    assert metrics["monthly_collective_contributions"] == D("20000")
    assert metrics["monthly_collective_other_income"] == D("30000")
    assert metrics["monthly_collective_operating_expenses"] == D("15000")
    assert metrics["repayment_cash_flow"] == D("45000")


@pytest.mark.django_db
def test_reading_stress_after_saving_and_updating_the_forecast(tenant_a, client_a, product_a):
    with tenant_context(tenant_a.id):
        application = CreditApplication.objects.create(
            tenant=tenant_a, client=client_a, product=product_a, reference="STRESS-READ",
            amount_requested=100000, duration_months=12,
        )
        details = {**CREATION, **SHOCKS}
        form = FinancialAnalysisSerializer(data={
            "application": str(application.id), "individual_profile": "INDEPENDANT",
            "reference_period": "MONTHLY", "analysis_details": details, **FORECAST,
        })
        assert form.is_valid(), form.errors
        analysis = form.save()
        assert FinancialAnalysisSerializer(analysis).data["dscr_stress"] is None
        edit = FinancialAnalysisSerializer(analysis, data={"analysis_details": {**details, **BASES}}, partial=True)
        assert edit.is_valid(), edit.errors
        edit.save()
        analysis.refresh_from_db()
        shown = FinancialAnalysisSerializer(analysis).data
        assert shown["metrics"]["stress_assumptions"]["credit_sales_basis"] == "entered"
        assert shown["metrics"]["stress_cash_available"] == 100
        assert shown["dscr_stress"] == shown["metrics"]["dscr_stress"]
