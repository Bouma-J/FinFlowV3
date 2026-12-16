"""Capacité réelle, restitution courante et historique sans mutation à la lecture."""
from datetime import date
from decimal import Decimal as D
from unittest.mock import patch

import pytest
from rest_framework.exceptions import ValidationError

from apps.configuration.rule_catalog import DEFAULT_GRID
from apps.credits.analysis_details import detail_metrics, product_line_figures, validate_details
from apps.credits.analytics import compute_metrics, compute_score
from apps.credits.models import AnalysisThreshold, CreditApplication, FinancialAnalysis
from apps.credits.scoring import compute_custom_score
from apps.credits.serializers import FinancialAnalysisSerializer
from apps.common.tenancy import tenant_context


def calculate(client_type="INDIVIDUAL", **kwargs):
    app = CreditApplication(periodicity="MONTHLY", dependents_count=0, duration_months=12)
    analysis = FinancialAnalysis(application=app, client_type=client_type, reference_period="MONTHLY", **kwargs)
    with patch("apps.credits.analytics.guarantee_coverage", return_value=None):
        return analysis, compute_metrics(analysis, AnalysisThreshold(), configuration={"schema_version": 1, "legacy": True})


def test_loss_never_creates_favourable_ratio_or_capacity_score():
    analysis, metrics = calculate(has_side_activity=True, activity_turnover=D("100000"), activity_expenses=D("160000"), new_installment=D("20000"))
    assert metrics["weighted_income"] == D("-60000")
    assert metrics["debt_ratio"] is None
    assert metrics["flags"]["debt_ratio_ok"] is False
    assert metrics["flags"]["debt_ratio_stress_ok"] is False
    _, breakdown = compute_score(analysis, metrics, AnalysisThreshold(), grid=DEFAULT_GRID)
    assert next(part for part in breakdown["components"] if part["key"] == "capacity")["score"] == 0
    grid = {"criteria": [{"metric": "debt_ratio", "weight": "100", "bad": "50", "good": "20", "direction": "LOW"}],
            "missing_data": "RENORMALIZE", "risk_cutoffs": ["80", "65", "50", "35"]}
    score, _ = compute_custom_score(analysis, metrics, grid)
    assert score == 0


def test_group_capacity_and_contributors_include_zero_and_new_credit():
    analysis, metrics = calculate("PROFESSIONAL", members_count=10, active_contributing_members=0,
        collective_contributions=D("100000"), collective_operating_expenses=D("90000"), new_installment=D("30000"))
    assert metrics["contribution_concentration"] == 0
    assert metrics["flags"]["contributors_ok"] is False
    assert metrics["flags"]["capacity_ok"] is False
    assert metrics["safety_margin"] == D("-20000")
    _, breakdown = compute_score(analysis, metrics, AnalysisThreshold(), grid=DEFAULT_GRID)
    assert breakdown["components"][0]["score"] == 0


def test_individual_residual_includes_new_credit_and_savings():
    analysis, _ = calculate(salary_income=D("200000"), food_expense=D("150000"), existing_debt_monthly=D("10000"), new_installment=D("30000"))
    analysis._financial_schedule = [{"savings": D("20000"), "principal": D("30000"), "interest": D("0"), "total": D("50000"), "due_date": date(2026, 1, 1)}]
    with patch("apps.credits.analytics.guarantee_coverage", return_value=None):
        metrics = compute_metrics(analysis, AnalysisThreshold(), configuration={"legacy": True})
    assert metrics["total_cash_effort"] == D("60000")
    assert metrics["residual_after_loan"] == D("-10000")
    assert metrics["flags"]["disposable_ok"] is False
    assert metrics["flags"]["capacity_ok"] is False


def test_missing_installment_does_not_become_zero_or_positive_capacity():
    _, metrics = calculate(salary_income=D("200000"), new_installment=None)
    assert metrics["installment"] is None
    assert metrics["debt_ratio"] is None
    assert metrics["residual_after_loan"] is None
    assert metrics["flags"]["capacity_ok"] is None


def test_corporate_dscr_adds_back_interest_and_removes_adjustments():
    analysis, metrics = calculate("CORPORATE", turnover=D("1200000"), cogs=D("500000"), op_salaries=D("100000"),
        financial_charges=D("100000"), existing_debt_monthly=D("200000"), new_installment=D("300000"),
        analysis_details={"income_tax_expense": "10000", "bfr_change": "20000", "maintenance_investment": "10000", "provision_expense": "10000", "exceptional_income": "50000"})
    assert analysis.net_result == D("530000")
    assert metrics["cash_before_debt"] == D("560000")
    assert metrics["global_dscr"] == D("1.12")
    assert metrics["repayment_capacity"] == D("360000")


def test_break_even_requires_reconciled_fixed_and_variable_costs():
    _, missing = calculate("CORPORATE", turnover=D("1000"), cogs=D("400"), op_salaries=D("300"), new_installment=D("10"))
    assert missing["break_even_turnover"] is None
    assert missing["break_even_estimate"] == D("500")
    _, known = calculate("CORPORATE", turnover=D("1000"), cogs=D("400"), op_salaries=D("300"), new_installment=D("10"),
        analysis_details={"fixed_operating_costs": "200", "variable_operating_costs": "100"})
    assert known["break_even_turnover"] == D("400")
    assert known["fixed_costs_reconciled"] is True


def test_negative_previous_result_growth_uses_absolute_base():
    _, metrics = calculate("CORPORATE", turnover=D("100"), cogs=D("300"), net_result_prev=D("-100"), new_installment=D("10"))
    assert metrics["result_growth"] == D("-100")


def test_cash_flow_sorts_months_and_carries_opening_balance():
    analysis = FinancialAnalysis(analysis_details={"opening_cash_balance": "0", "cashflow": [
        {"month": "2026-02", "inflows": "0", "outflows": "100000"}, {"month": "2026-01", "inflows": "500000", "outflows": "0"},
    ]})
    metrics = detail_metrics(analysis)
    assert metrics["forecast_rows"][0]["month"] == "2026-01"
    assert metrics["forecast_lowest_flow"] == D("-100000")
    assert metrics["forecast_lowest_balance"] == D("400000")
    assert metrics["forecast_negative_flow_months"] == 1
    assert metrics["forecast_cash_deficit_months"] == 0
    assert metrics["forecast_deficit_months"] == 0


@pytest.mark.parametrize("details", [
    {"cashflow": [{"month": "2026-01", "inflows": "100"}]},
    {"opening_cash_balance": "0", "cashflow": [{"month": "2026-01"}, {"month": "2026-03"}]},
    {"opening_cash_balance": "0", "cashflow": [{"inflows": "100"}]},
])
def test_missing_opening_or_month_never_fabricates_cumulative_cash(details):
    metrics = detail_metrics(FinancialAnalysis(analysis_details=details))
    assert metrics["forecast_lowest_balance"] is None
    assert metrics["forecast_cash_deficit_months"] is None


def test_detail_reconciliations_and_product_margin():
    analysis = FinancialAnalysis(client_type="CORPORATE", turnover=D("1000000"), stock_value=D("0"), ongoing_credit_balance=D("1000"), existing_debt_monthly=D("20"),
        analysis_details={"products": [{"quantity": "2", "sale_price": "50000", "unit_cost": "10000"}],
                          "stocks": [{"quantity": "1", "unit_cost": "1000"}], "debts": [{"outstanding": "500", "monthly_payment": "20"}]})
    metrics = detail_metrics(analysis)
    assert metrics["reconstituted_margin"] == D("80000")
    assert metrics["sales_reconciled"] is False
    assert metrics["stock_reconciled"] is False
    assert metrics["outstanding_reconciled"] is False
    assert metrics["debt_service_reconciled"] is True


def test_manufactured_line_keeps_unsold_production_out_of_sales():
    analysis = FinancialAnalysis(client_type="CORPORATE", turnover=D("160"), analysis_details={"products": [{
        "nature": "MANUFACTURED", "quantity_produced": "10", "quantity": "8",
        "material_cost": "50", "direct_labor": "30", "other_production_cost": "20",
        "sale_price": "20", "quantity_scrapped": "1",
    }]})
    metrics = detail_metrics(analysis)
    assert metrics["reconstituted_sales"] == D("160")
    assert metrics["reconstituted_cost"] == D("80")
    assert metrics["reconstituted_margin"] == D("80")
    assert metrics["product_details_complete"] is True
    assert metrics["sales_reconciled"] is True


def test_incomplete_manufactured_line_does_not_invent_a_cost():
    metrics = detail_metrics(FinancialAnalysis(analysis_details={"products": [{
        "nature": "MANUFACTURED", "quantity_produced": "10", "quantity": "8",
        "material_cost": "50", "sale_price": "20",
    }]}))
    assert metrics["reconstituted_sales"] == D("160")
    assert metrics["reconstituted_cost"] is None
    assert metrics["reconstituted_margin"] is None
    assert metrics["product_details_complete"] is False


def test_service_without_direct_cost_keeps_the_field_empty_and_the_margin():
    row = {"nature": "SERVICE", "quantity": "3", "sale_price": "1000"}
    stored = validate_details({"products": [row], "manufactures": "yes", "production_main_products": "Couture", "production_stock_finished": "0"})
    assert "unit_cost" not in stored["products"][0]
    figures = product_line_figures(stored["products"][0])
    assert figures["cost"] == D("0")
    assert figures["margin"] == D("3000")
    metrics = detail_metrics(FinancialAnalysis(analysis_details=stored))
    assert metrics["reconstituted_margin"] == D("3000")


def test_group_activity_stays_out_of_contributions_until_it_is_opened():
    closed = FinancialAnalysis(
        client_type="PROFESSIONAL",
        collective_contributions=D("80000"),
        collective_other_income=D("0"),
        collective_operating_expenses=D("10000"),
        collective_savings=D("90000"),
        group_activity_turnover=D("50000"),
        group_activity_expenses=D("20000"),
        analysis_details={"group_has_activity": "no"},
    )
    assert closed.uses_group_activity is False
    assert closed.collective_capacity == D("70000")
    opened = FinancialAnalysis(
        client_type="PROFESSIONAL",
        collective_contributions=D("80000"),
        collective_operating_expenses=D("10000"),
        collective_savings=D("90000"),
        group_activity_turnover=D("50000"),
        group_activity_expenses=D("20000"),
        analysis_details={"group_has_activity": "yes"},
    )
    assert opened.collective_capacity == D("100000")
    legacy = FinancialAnalysis(
        client_type="PROFESSIONAL",
        collective_contributions=D("80000"),
        collective_operating_expenses=D("10000"),
        group_activity_turnover=D("50000"),
        group_activity_expenses=D("20000"),
        analysis_details={},
    )
    assert legacy.uses_group_activity is True
    assert legacy.collective_capacity == D("100000")


def test_unknown_product_nature_is_rejected():
    with pytest.raises(ValidationError):
        validate_details({"products": [{"nature": "USINE", "quantity": "1", "sale_price": "1", "unit_cost": "1"}]})


def test_incomplete_details_never_create_zero_aggregates():
    metrics = detail_metrics(FinancialAnalysis(analysis_details={"products": [{"quantity": "1"}], "stocks": [{}], "debts": [{}]}))
    assert metrics["reconstituted_sales"] is None
    assert metrics["inventory_net_value"] is None
    assert metrics["detailed_debt_monthly"] is None
    assert metrics["debt_service_reconciled"] is False


def test_missing_income_under_stress_is_not_removed_from_score():
    analysis, _ = calculate(salary_income=D("100000"), new_installment=D("10000"))
    with patch("apps.credits.analytics.guarantee_coverage", return_value=None):
        metrics = compute_metrics(analysis, AnalysisThreshold(stress_pct=D("100")), configuration={"legacy": True})
    assert metrics["debt_ratio_stress"] is None
    assert metrics["flags"]["debt_ratio_stress_ok"] is False
    _, breakdown = compute_score(analysis, metrics, AnalysisThreshold(), grid=DEFAULT_GRID)
    assert next(part for part in breakdown["components"] if part["key"] == "debt")["score"] == 0


def test_missing_history_retains_no_score_until_repayment_observed():
    analysis, metrics = calculate(salary_income=D("100000"), new_installment=D("10000"))
    _, score = compute_score(analysis, metrics, AnalysisThreshold(), grid=DEFAULT_GRID)
    assert next(part for part in score["components"] if part["key"] == "history")["score"] is None
    analysis.prior_repayment_rate = D("98")
    _, score = compute_score(analysis, metrics, AnalysisThreshold(), grid=DEFAULT_GRID)
    assert next(part for part in score["components"] if part["key"] == "history")["score"] == 98


def test_forecast_new_service_compares_actual_calendar_months():
    analysis, _ = calculate(salary_income=D("100000"), new_installment=D("10000"),
        analysis_details={"opening_cash_balance": "0", "cashflow": [{"month": "2026-01", "new_service": "10000"}]})
    analysis._financial_schedule = [{"savings": D("1000"), "principal": D("10000"), "interest": D("0"), "total": D("11000"), "due_date": date(2026, 1, 15)}]
    with patch("apps.credits.analytics.guarantee_coverage", return_value=None):
        metrics = compute_metrics(analysis, AnalysisThreshold(), configuration={"legacy": True})
    assert metrics["forecast_rows"][0]["expected_new_service"] == D("11000")
    assert metrics["forecast_service_reconciled"] is False


def test_explicit_zero_detail_replaces_historical_assets():
    analysis = FinancialAnalysis(cash_available=D("10000"), fixed_assets=D("50000"),
        analysis_details={"cash_detail_mode": "DETAIL", "fixed_assets_detail_mode": "DETAIL"})
    assert analysis.effective_cash_available == 0
    assert analysis.effective_fixed_assets == 0


@pytest.mark.parametrize("basis", ["STATEMENTS", None])
def test_identical_statements_have_identical_results_and_cash_bridge(basis):
    income = {"sales_goods": "1000000", "purchases_goods": "400000",
              "variation_goods": "100000", "financial_income": "20000", "net_result_read": "520000"}
    details = {"financial_statements": [
        {"end_date": "2024-12-31", "income": income},
        {"end_date": "2025-12-31", "income": income, "cashflow": {"operating_bfr_change": "150"}},
    ]}
    if basis:
        details["statement_basis"] = basis
    analysis, metrics = calculate("CORPORATE", turnover=D("1000000"), cogs=D("400000"),
                                  new_installment=D("10000"), analysis_details=details)
    assert analysis.net_result == D("520000")
    assert metrics["statement_result_gap"] == 0
    assert metrics["result_growth"] is None
    assert metrics["statement_period"]["comparable"] is False
    assert metrics["cash_before_debt"] == D("519850")
    assert metrics["repayment_capacity"] == D("519850")
    assert "bfr_change" not in details


def test_campaign_capacity_stress_and_score_use_the_same_source():
    analysis, metrics = calculate(has_side_activity=True, new_installment=D("10000"),
        analysis_details={"campaign_open": "yes", "campaign_revenue": "1200000"})
    _, score = compute_score(analysis, metrics, AnalysisThreshold(), grid=DEFAULT_GRID)
    assert metrics["debt_ratio"] == D("10")
    assert min(part["score"] for part in score["components"] if part["key"] in {"capacity", "debt"}) > 0
    _, group = calculate("PROFESSIONAL", collective_contributions=D("20000"),
        group_activity_turnover=D("250000"), group_activity_expenses=D("100000"), new_installment=D("50000"),
        analysis_details={"campaign_open": "yes", "campaign_revenue": "240000", "campaign_charges": "120000"})
    assert group["global_dscr"] == D("0.60")
    assert group["debt_ratio_income"] == D("30000")
    assert group["flags"]["capacity_ok"] is group["flags"]["capacity_stress_ok"] is False


def test_individual_receivables_delay_only_affects_activity_with_credit_sales():
    common = dict(individual_profile="MIXTE", has_side_activity=True, salary_income=D("50000"),
                  activity_turnover=D("120000"), informal_income_weight=D("100"), new_installment=D("10000"))
    _, ordinary = calculate(**common)
    _, paid_cash = calculate(**common, analysis_details={"receivable_delay_days": "10"})
    _, delayed = calculate(**common, activity_receivables=D("80000"), analysis_details={"receivable_delay_days": "10"})
    assert paid_cash["stress_residual"] == ordinary["stress_residual"]
    assert delayed["stress_residual"] == paid_cash["stress_residual"] - D("40000")
    assert delayed["repayment_capacity"] == ordinary["repayment_capacity"]


def test_forecast_cannot_omit_balloon_payment_or_treat_blank_cost_as_zero():
    analysis, _ = calculate(new_installment=D("1200000"), analysis_details={"cashflow": [
        {"month": "2026-02", "inflows": "150000", "new_service": "0"}
    ]})
    analysis._financial_schedule_origin = date(2026, 1, 1)
    analysis._financial_schedule = [{"principal": D("1200000"), "interest": D("0"), "due_date": date(2027, 1, 1)}]
    with patch("apps.credits.analytics.guarantee_coverage", return_value=None):
        metrics = compute_metrics(analysis, AnalysisThreshold(), configuration={"legacy": True})
    assert metrics["forecast_complete"] is metrics["forecast_service_reconciled"] is False
    assert metrics["forecast_incomplete_months"] == ["2026-02"]
    assert metrics["forecast_rows"][0]["net_flow"] is None
    assert len(metrics["forecast_missing_months"]) == 11
    assert metrics["forecast_missing_months"][-1] == "2027-01"


@pytest.mark.parametrize("mechanism", ["BULLET", "IN_FINE"])
def test_terminal_capital_requires_monthly_capacity_and_funds_at_maturity(mechanism):
    analysis, _ = calculate(salary_income=D("140000"), new_installment=D("1200000"))
    analysis.application.repayment_mechanism = mechanism
    analysis._financial_schedule_origin = date(2025, 12, 1)
    analysis._financial_schedule = [{"principal": D("1200000"), "interest": D("0"), "due_date": date(2026, 12, 1)}]
    rows = [{"month": f"2026-{i:02d}", "inflows": "120000", "outflows": "20000",
             "new_service": "1200000" if i == 12 else "0"} for i in range(1, 13)]
    analysis.analysis_details = {"cashflow": rows, "opening_cash_balance": "0"}
    with patch("apps.credits.analytics.guarantee_coverage", return_value=None):
        metrics = compute_metrics(analysis, AnalysisThreshold(), configuration={"legacy": True})
        assert metrics["total_cash_effort"] == D("100000")
        assert metrics["peak_cash_payment"] == D("1200000")
        assert metrics["maturity_cash_payment"] == D("1200000")
        assert metrics["peak_cash_payment_date"] == metrics["maturity_payment_date"] == "2026-12-01"
        assert metrics["average_monthly_cash_payment"] == D("100000")
        assert metrics["forecast_calendar_funded"] is metrics["flags"]["capacity_ok"] is True
        rows[-1]["inflows"] = "119999"
        metrics = compute_metrics(analysis, AnalysisThreshold(), configuration={"legacy": True})
        assert metrics["forecast_calendar_funded"] is metrics["flags"]["capacity_ok"] is False


def test_peak_date_and_final_payment_use_the_dated_schedule_including_savings():
    analysis, _ = calculate(salary_income=D("250000"), new_installment=D("30000"))
    analysis._financial_schedule = [
        {"principal": D("30000"), "interest": D("1000"), "savings": D("5000"), "due_date": date(2026, 4, 1)},
        {"total": D("36000"), "due_date": date(2026, 5, 1)},
        {"total": D("28000"), "due_date": date(2026, 6, 1)},
    ]
    with patch("apps.credits.analytics.guarantee_coverage", return_value=None):
        metrics = compute_metrics(analysis, AnalysisThreshold(), configuration={"legacy": True})
    assert metrics["peak_cash_payment"] == D("36000")
    assert metrics["peak_cash_payment_date"] == "2026-04-01"
    assert metrics["maturity_cash_payment"] == D("28000")
    assert metrics["maturity_payment_date"] == "2026-06-01"


@pytest.mark.parametrize("details", [
    {"opening_cash_balance": "NaN"}, {"income_tax_expense": "-1"}, {"purchase_stress_pct": "101"},
    {"cash_detail_mode": "unknown"}, {"bfr_change": "Infinity"}, {"fixed_operating_costs": []},
])
def test_reject_invalid_supplements(details):
    with pytest.raises(ValidationError):
        validate_details(details)


def test_optional_signed_zero_values_remain_distinct_from_unknown():
    assert validate_details({"opening_cash_balance": "-100", "declared_equity": "0", "fixed_operating_costs": ""})["declared_equity"] == "0"


@pytest.mark.django_db
def test_api_current_indicators_are_coherent_and_get_does_not_save(tenant_a, client_a, product_a):
    with tenant_context(tenant_a.id):
        app = CreditApplication.objects.create(tenant=tenant_a, client=client_a, product=product_a, reference="READOUT", amount_requested=100000, duration_months=12)
        analysis = FinancialAnalysis.objects.create(tenant=tenant_a, application=app, salary_income=D("200000"))
        FinancialAnalysis.objects.filter(pk=analysis.pk).update(debt_ratio=D("5"), new_installment=D("10000"))
        analysis.refresh_from_db()
        with patch.object(FinancialAnalysis, "_compute_new_installment", return_value=D("100000")):
            data = FinancialAnalysisSerializer(analysis).data
        assert data["debt_ratio"] == 50
        assert data["metrics"]["debt_ratio"] == data["debt_ratio"]
        assert data["new_installment"] == 100000
        assert data["recorded_indicators"]["debt_ratio"] == 5
        analysis.refresh_from_db()
        assert analysis.debt_ratio == D("5")


@pytest.mark.django_db
def test_reference_selection_is_applied_with_only_one_reference(tenant_a, client_a, product_a):
    with tenant_context(tenant_a.id):
        app = CreditApplication.objects.create(tenant=tenant_a, client=client_a, product=product_a, reference="REF-CHOICE", amount_requested=100000, duration_months=12)
        first = FinancialAnalysis.objects.create(tenant=tenant_a, application=app, salary_income=100000)
        serializer = FinancialAnalysisSerializer(data={"application": str(app.id), "salary_income": "200000", "is_reference": True})
        assert serializer.is_valid(), serializer.errors
        second = serializer.save(tenant=tenant_a)
        first.refresh_from_db()
        assert second.is_reference and not first.is_reference
        assert app.financial_analyses.filter(is_reference=True).count() == 1


def test_minimal_cash_reading_does_not_change_capacity():
    opened, metrics = calculate(
        salary_income=D("100000"), new_installment=D("10000"),
        analysis_details={
            "minimal_cash_open": "yes", "minimal_cash_opening": "100",
            "minimal_cash_inflows": "50", "minimal_cash_outflows": "20", "minimal_cash_closing": "140",
        },
    )
    assert metrics["minimal_cash_surplus"] == D("30.00")
    assert metrics["minimal_cash_theoretical_closing"] == D("130.00")
    assert metrics["minimal_cash_gap"] == D("10.00")
    assert metrics["repayment_capacity"] == D("100000.00")
    assert metrics["debt_ratio"] == calculate(salary_income=D("100000"), new_installment=D("10000"))[1]["debt_ratio"]
    _, closed = calculate(
        salary_income=D("100000"), new_installment=D("10000"),
        analysis_details={"minimal_cash_open": "no", "minimal_cash_inflows": "50", "minimal_cash_outflows": "20"},
    )
    assert "minimal_cash_surplus" not in closed
    _, empty = calculate(salary_income=D("100000"), new_installment=D("10000"), analysis_details={"minimal_cash_open": "yes"})
    assert "minimal_cash_surplus" not in empty
    assert opened.client_type == "INDIVIDUAL"


def test_campaign_surplus_replaces_the_ordinary_activity_in_capacity_and_debt_ratio():
    closed, ordinary = calculate(
        has_side_activity=True, salary_income=D("100000"), activity_turnover=D("500000"),
        activity_expenses=D("100000"), new_installment=D("10000"),
        analysis_details={"campaign_open": "no", "campaign_revenue": "1200000", "campaign_charges": "240000",
                          "campaign_input_stock": "5000", "campaign_harvest_stock": "8000"},
    )
    opened, retained = calculate(
        has_side_activity=True, salary_income=D("100000"), activity_turnover=D("500000"),
        activity_expenses=D("100000"), new_installment=D("10000"),
        analysis_details={"campaign_open": "yes", "campaign_revenue": "1200000", "campaign_charges": "240000",
                          "campaign_input_stock": "5000", "campaign_harvest_stock": "8000"},
    )
    assert ordinary["repayment_capacity"] == D("380000.00")
    assert ordinary["repayment_capacity_basis"] == "household_income"
    assert "campaign_monthly_surplus" not in ordinary
    assert retained["campaign_surplus"] == D("960000.00")
    assert retained["campaign_monthly_surplus"] == D("80000.00")
    assert retained["repayment_capacity"] == D("180000.00")
    assert retained["repayment_capacity_basis"] == "campaign"
    assert retained["weighted_income"] == D("180000.00")
    assert retained["debt_ratio"] == (D("10000") / D("180000") * D("100")).quantize(D("0.01"))
    assert retained["debt_ratio"] != ordinary["debt_ratio"]
    empty, untouched = calculate(
        has_side_activity=True, salary_income=D("100000"), activity_turnover=D("500000"),
        activity_expenses=D("100000"), new_installment=D("10000"),
        analysis_details={"campaign_open": "yes"},
    )
    assert untouched["repayment_capacity"] == ordinary["repayment_capacity"]
    assert "campaign_monthly_surplus" not in untouched
    salary, ignored = calculate(
        salary_income=D("100000"), new_installment=D("10000"),
        analysis_details={"campaign_open": "yes", "campaign_revenue": "1200000"},
    )
    assert ignored["repayment_capacity"] == D("100000.00")
    assert "campaign_monthly_surplus" not in ignored
    assert closed.uses_campaign is False and opened.uses_campaign is True and empty.uses_campaign is True
    assert salary.uses_campaign is False


def test_group_campaign_replaces_activity_margin_and_keeps_contributions():
    plain, ordinary = calculate(
        "PROFESSIONAL", collective_contributions=D("80000"), collective_operating_expenses=D("10000"),
        group_activity_turnover=D("50000"), group_activity_expenses=D("20000"), collective_savings=D("90000"),
        new_installment=D("10000"),
    )
    opened, retained = calculate(
        "PROFESSIONAL", collective_contributions=D("80000"), collective_operating_expenses=D("10000"),
        group_activity_turnover=D("50000"), group_activity_expenses=D("20000"), collective_savings=D("90000"),
        new_installment=D("10000"),
        analysis_details={"campaign_open": "yes", "campaign_revenue": "120000"},
    )
    assert ordinary["repayment_capacity"] == D("100000.00")
    assert ordinary["repayment_capacity_basis"] == "group_capacity"
    assert retained["repayment_capacity"] == D("80000.00")
    assert retained["campaign_monthly_surplus"] == D("10000.00")
    assert retained["debt_ratio"] == D("12.50")
    assert retained["global_dscr"] == D("8")
    assert retained["collective_income"] == ordinary["collective_income"]
    assert plain.uses_campaign is False


def test_corporate_campaign_and_creation_use_their_retained_cash_for_dscr():
    historic, base = calculate(
        "CORPORATE", turnover=D("1200000"), new_installment=D("10000"),
    )
    campaign, seasonal = calculate(
        "CORPORATE", turnover=D("1200000"), new_installment=D("10000"),
        analysis_details={"campaign_open": "yes", "campaign_revenue": "2400000"},
    )
    assert base["repayment_cash_flow"] == D("1200000.00")
    assert base["repayment_capacity"] == D("1200000.00")
    assert base["repayment_capacity_basis"] == "company_cash_flow"
    assert seasonal["repayment_cash_flow"] == D("200000.00")
    assert seasonal["repayment_capacity"] == D("200000.00")
    assert seasonal["global_dscr"] == D("20")
    assert seasonal["solvency_ratio"] == base["solvency_ratio"]
    created, forecast = calculate(
        "CORPORATE", turnover=D("0"), new_installment=D("10000"),
        projected_monthly_inflows=D("200000"), projected_monthly_outflows=D("50000"),
        analysis_details={"activity_creation": "yes"},
    )
    assert forecast["repayment_capacity_basis"] == "creation_forecast"
    assert forecast["repayment_capacity"] == D("150000.00")
    assert forecast["dscr_basis"] == "forecast"
    assert forecast["forecast_monthly_surplus"] == D("150000.00")
    assert forecast["global_dscr"] == D("15.00")
    assert forecast["solvency_ratio"] == base["solvency_ratio"]
    assert created.uses_creation is True and campaign.uses_campaign is True
