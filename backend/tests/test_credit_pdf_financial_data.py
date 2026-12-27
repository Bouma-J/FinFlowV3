from datetime import date
from decimal import Decimal
from unittest.mock import patch

import pytest

from apps.common.tenancy import tenant_context
from apps.credits.analysis_details import detail_metrics
from apps.credits.analytics import compute_metrics
from apps.credits.dossier_pdf import _analyses, _comparison_tables
from apps.credits.dossier_pdf_finance import capacity_section, projection_blocks
from apps.credits.models import AnalysisThreshold, CreditApplication, FinancialAnalysis


@pytest.mark.parametrize(("mechanism", "expected_effort", "expected_margin"), [
    ("DEGRESSIVE", "440 XOF", "1 460 XOF"), ("IN_FINE", "110 XOF", "1 790 XOF"), ("BULLET", "110 XOF", "1 790 XOF"),
])
def test_capacity_highlights_exclude_existing_debt_from_new_effort(mechanism, expected_effort, expected_margin):
    application = CreditApplication(periodicity="QUARTERLY", duration_months=12, repayment_mechanism=mechanism)
    item = FinancialAnalysis(application=application, client_type="INDIVIDUAL", salary_income=Decimal(2000),
                             existing_debt_monthly=Decimal(100), new_installment=Decimal(1200))
    item._financial_schedule = [{"principal": Decimal(1200), "interest": Decimal(0), "savings": Decimal(120),
                                 "due_date": date(2027, 1, 1)}]
    with patch("apps.credits.analytics.guarantee_coverage", return_value=None):
        metrics = compute_metrics(item, AnalysisThreshold(), configuration={"legacy": True})
    section, highlights = capacity_section(item, metrics, "XOF")
    assert [value for _, value in highlights] == ["1 900 XOF", expected_effort, expected_margin]
    assert dict(section["rows"])["Service de la dette existante / mois"] == "100 XOF"
    assert any("Pic de paiement" in label and value == "1 320 XOF" for label, value in section["rows"])


def test_pdf_forecast_distinguishes_entered_zero_from_missing_budget():
    item = FinancialAnalysis(analysis_details={
        "opening_cash_balance": "0",
        "cashflow": [{"month": "2026-05", "inflows": "75", "outflows": "0", "new_service": "0"},
                     {"month": "2026-06", "outflows": "0"}],
    })
    section, tables = projection_blocks(item, detail_metrics(item), "XOF")
    assert dict(section["rows"])["Mois au budget incomplet"] == "2026-06"
    first, second = tables[0]["rows"]
    assert first == ("2026-05", "75 XOF", "0 XOF", "—", "—", "0 XOF", "—", "75 XOF")
    assert second[-1] == second[1] == second[5] == "—"


def test_pdf_statement_omits_variation_for_incomparable_exercises():
    item = FinancialAnalysis(client_type="CORPORATE", analysis_details={"financial_statements": [
        {"start_date": "2026-01-01", "end_date": "2026-06-30", "income": {"sales_goods": "0", "net_result_read": "-50"}},
        {"start_date": "2025-01-01", "end_date": "2025-12-31", "income": {"net_result_read": "90"}},
    ]})
    table = _comparison_tables(item, "XOF")[0]
    assert table["rows"][0][1:] == ("0 XOF", "—", "-50 XOF", "—")
    assert table["rows"][1][1] == "—"


@pytest.mark.django_db
def test_pdf_uses_committee_reference_and_keeps_recorded_capacity(tenant_a, product_a, client_a):
    with tenant_context(tenant_a.pk):
        application = CreditApplication.objects.create(
            tenant=tenant_a, client=client_a, product=product_a, reference="PDF-REF",
            amount_requested=180000, duration_months=6, first_due_date=date(2027, 2, 1),
        )
        reference = FinancialAnalysis.objects.create(
            tenant=tenant_a, application=application, salary_income=550000, is_reference=True,
            analysis_date=date(2026, 11, 1), recommendation="CONDITIONAL",
        )
        FinancialAnalysis.objects.create(tenant=tenant_a, application=application, salary_income=150000, is_draft=True)
        FinancialAnalysis.all_tenants.filter(pk=reference.pk).update(repayment_capacity=1000)
        result = _analyses(application, "XOF")
        assert [(entry["is_reference"], entry["is_draft"]) for entry in result] == [(True, False), (False, True)]
        assert result[0]["date"] == "01/11/2026"
        assert result[0]["highlights"][0][1] == "550 000 XOF"
        sections = {section["title"]: section for section in result[0]["sections"]}
        assert ("Capacité mensuelle avant nouveau crédit", "1 000 XOF", "550 000 XOF") in (
            sections["Indicateurs ayant évolué depuis l’enregistrement"]["tables"][0]["rows"]
        )
        reference.refresh_from_db()
        assert reference.repayment_capacity == 1000
        # Comportement historique du comité si la désignation explicite manque.
        FinancialAnalysis.all_tenants.filter(pk=reference.pk).update(is_reference=False)
        assert _analyses(application, "XOF")[0]["is_reference"] is True
