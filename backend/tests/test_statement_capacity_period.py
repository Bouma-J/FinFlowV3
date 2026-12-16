from decimal import Decimal as D

import pytest

from apps.common.tenancy import tenant_context
from apps.credits.analysis_details import statement_months
from apps.credits.models import CreditApplication, FinancialAnalysis
from apps.credits.serializers import FinancialAnalysisSerializer


@pytest.mark.parametrize(("start", "end", "months"), [
    ("2024-01-01", "2024-12-31", D(12)),
    ("2025-01-15", "2025-07-14", D(6)),
    ("2024-02-01", "2024-02-14", D(14) / 29),
    ("2025-06-30", "2025-06-30", D(1) / 30),
    ("", "2025-06-30", None),
])
def test_statement_inclusive_calendar_duration(start, end, months):
    assert statement_months({"start_date": start, "end_date": end}) == months


def test_reconstituted_basis_and_balance_only_keep_declared_flow_duration():
    exercise = {"start_date": "2024-10-01", "end_date": "2025-03-31",
                "income": {"sales_goods": "12000"}, "balance": {"customer_advances": "400"}}
    analysis = FinancialAnalysis(client_type="CORPORATE", reference_period="ANNUAL",
                                 stock_value=D("1000"), other_current_debt=D("100"),
                                 analysis_details={"statement_basis": "RECONSTITUTED", "financial_statements": [exercise]})
    assert analysis.reference_periods_per_year == 1
    assert analysis.reference_statement_period is None
    assert analysis.bfr == 900
    analysis.analysis_details["statement_basis"] = "STATEMENTS"
    assert analysis.reference_periods_per_year == 2
    exercise["income"] = {}
    assert analysis.reference_periods_per_year == 1
    assert analysis.bfr == 500


@pytest.mark.django_db
@pytest.mark.parametrize(("previous_end", "previous_sales", "growth"), [
    ("2024-12-31", "12000000", None),
    ("2024-06-30", "4800000", 25.0),
])
def test_stored_and_current_statement_metrics(tenant_a, client_a, product_a, previous_end, previous_sales, growth):
    with tenant_context(tenant_a.id):
        client_a.client_type = "CORPORATE"
        client_a.save(update_fields=["client_type"])
        dossier = CreditApplication.objects.create(
            tenant=tenant_a, client=client_a, product=product_a, reference="FA-INTERIM",
            amount_requested=100000, duration_months=12,
        )
        analysis = FinancialAnalysis.objects.create(
            tenant=tenant_a, application=dossier, reference_period="ANNUAL", other_current_debt=D("15000"),
            analysis_details={"statement_basis": "STATEMENTS", "financial_statements": [
                {"id": "a" * 32, "start_date": "2024-01-01", "end_date": previous_end,
                 "income": {"sales_goods": previous_sales, "net_result_read": "480000"}},
                {"id": "b" * 32, "nature": "INTERIM", "start_date": "2025-01-01", "end_date": "2025-06-30",
                 "income": {"sales_goods": "6000000", "net_result_read": "600000"},
                 "balance": {"stock_goods": "100000", "customer_advances": "40000", "capital": "45000"}},
            ]},
        )
        analysis.refresh_from_db()
        assert analysis.repayment_capacity == 100000
        assert analysis.other_current_debt == 15000 and analysis.short_term_debt == 40000
        assert analysis.total_debts == 55000
        # An existing saved decision keeps its recorded figure when the API recalculates.
        FinancialAnalysis.all_tenants.filter(pk=analysis.pk).update(
            repayment_capacity=50000,
        )
        analysis.refresh_from_db()
        data = FinancialAnalysisSerializer(analysis).data
        metrics = data["metrics"]
        assert metrics["statement_period"]["months"] == 6
        assert metrics["statement_period"]["comparable"] is (growth is not None)
        assert metrics["turnover_growth"] == metrics["result_growth"] == growth
        assert metrics["monthly_cash_flow"] == data["repayment_capacity"] == 100000
        assert metrics["annual_cash_flow"] == 1200000
        assert metrics["current_liabilities"] == 55000
        assert metrics["working_capital"] == metrics["bfr"] == 45000
        assert metrics["treasury_net"] == 0
        assert data["recorded_indicators"]["repayment_capacity"] == 50000
        analysis.refresh_from_db()
        assert analysis.repayment_capacity == 50000 and analysis.other_current_debt == 15000
