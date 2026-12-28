from datetime import timedelta
from decimal import Decimal

import pytest
from django.utils import timezone

from apps.common.tenancy import tenant_context
from apps.credits.analysis_validation import capacity_blocks_submission
from apps.credits.models import CreditApplication, FinancialAnalysis
from apps.credits.serializers import FinancialAnalysisSerializer
from apps.credits.analysis_details import external_service_summary


@pytest.mark.django_db
@pytest.mark.parametrize("kind,profile,basis", [
    ("INDIVIDUAL", "SALARIE", ""), ("INDIVIDUAL", "INDEPENDANT", ""),
    ("INDIVIDUAL", "MIXTE", ""), ("PROFESSIONAL", "", ""),
    ("CORPORATE", "", "STATEMENTS"), ("CORPORATE", "", "RECONSTITUTED"),
])
def test_incomplete_external_payment_blocks_capacity_until_documented(tenant_a, client_a, product_a, kind, profile, basis):
    with tenant_context(tenant_a.id):
        client_a.client_type = kind
        client_a.save(update_fields=["client_type"])
        app = CreditApplication.objects.create(tenant=tenant_a, client=client_a, product=product_a,
            amount_requested=Decimal("10000"), duration_months=12, first_due_date=timezone.localdate()+timedelta(days=30))
        analysis = FinancialAnalysis.objects.create(tenant=tenant_a, application=app, client_type=kind,
            individual_profile=profile, salary_income=Decimal("400000"), group_activity_turnover=Decimal("400000"),
            turnover=Decimal("400000"), members_count=10)
        details = {"external_credits": [{"institution":"Banque A", "status":"ACTIVE", "outstanding":"150000"}]}
        if basis:
            details["statement_basis"] = basis
        draft = FinancialAnalysisSerializer(analysis, data={"analysis_details":details, "existing_debt_monthly":"0"}, partial=True)
        assert draft.is_valid(), draft.errors
        analysis = draft.save()
        out = FinancialAnalysisSerializer(analysis).data
        assert out["repayment_capacity"] is None and out["internal_score"] is None
        assert out["metrics"]["flags"]["capacity_ok"] is None and out["existing_debt_monthly"] is None
        assert out["metrics"]["external_service_missing_rows"] == [1]
        assert capacity_blocks_submission(app, analysis)
        details["external_credits"][0].update(payment_frequency="WEEKLY", period_payment="1200")
        corrected = FinancialAnalysisSerializer(analysis, data={"analysis_details":details}, partial=True)
        assert corrected.is_valid(), corrected.errors
        analysis = corrected.save()
        assert analysis.existing_debt_monthly == Decimal("5200")
        assert FinancialAnalysisSerializer(analysis).data["metrics"]["debt_service_known"] is True
        assert "justificatif" in capacity_blocks_submission(app, analysis)
        details["external_credits"][0]["service_evidence"] = "Échéancier du prêteur nº 2026-4"
        corrected = FinancialAnalysisSerializer(analysis, data={"analysis_details":details}, partial=True)
        assert corrected.is_valid(), corrected.errors
        assert corrected.save().analysis_details["external_credits"][0]["service_evidence"]


def test_zero_service_closed_and_bureau_only_are_distinct():
    active = {"institution":"Banque A", "status":"ACTIVE", "monthly_payment":"0"}
    assert external_service_summary([active])[0] is None
    assert external_service_summary([{"status":"ACTIVE"}]) == (None, [1], {})
    assert external_service_summary([dict(active, status="CLOSED"), {"bureau_checked":"yes"}]) == (0, [], {})
    documented = dict(active, service_evidence="Échéancier du prêteur, versement au terme",
                       next_payment_amount="1200", next_payment_date="2027-08-10")
    assert external_service_summary([documented]) == (0, [], {"2027-08":Decimal("1200")})
    assert external_service_summary([dict(documented, next_payment_date="INCONNUE")])[0] is None
    assert external_service_summary([dict(documented, final_due_date="2027-07-01")])[0] is None


def test_legacy_debt_with_positive_balance_and_zero_payment_needs_reconciliation():
    from apps.credits.analysis_details import detail_metrics
    analysis = FinancialAnalysis(existing_debt_monthly=Decimal("0"), ongoing_credit_balance=Decimal("150000"),
        analysis_details={"external_credits":[], "debts":[{"outstanding":"150000", "monthly_payment":"0"}]})
    metrics = detail_metrics(analysis)
    assert metrics["detailed_debt_monthly"] is None and metrics["debt_service_reconciled"] is False


@pytest.mark.django_db
def test_deferred_external_due_requires_a_funded_month_by_month_plan(tenant_a, client_a, product_a):
    from dateutil.relativedelta import relativedelta
    from apps.credits.analytics import compute_metrics
    from apps.credits.models import AnalysisThreshold

    with tenant_context(tenant_a.pk):
        today = timezone.localdate()
        maturity = today + relativedelta(months=1)
        month = maturity.strftime("%Y-%m")
        app = CreditApplication.objects.create(tenant=tenant_a, client=client_a, product=product_a,
            amount_requested=10000, duration_months=1, first_due_date=maturity)
        analysis = FinancialAnalysis.objects.create(tenant=tenant_a, application=app, client_type="INDIVIDUAL",
            individual_profile="SALARIE", salary_income=500000, existing_debt_monthly=1000,
            analysis_date=today, analysis_details={
                "external_credits":[{"status":"ACTIVE", "institution":"A", "monthly_payment":"0",
                    "next_payment_date":maturity.isoformat(), "next_payment_amount":"150000", "service_evidence":"A-1"},
                    {"status":"ACTIVE", "institution":"B", "monthly_payment":"1000", "service_evidence":"B-2"}],
                "opening_cash_balance":"0", "cashflow":[{"month":month, "outflows":"0", "inflows":"75000",
                                                          "new_service":"0", "existing_service":"150000"}]})
        limits = AnalysisThreshold.for_application(app, individual_profile=analysis.individual_profile)
        def figures():
            analysis.save(update_fields=["analysis_details"])
            return compute_metrics(analysis, limits, recalculate_installment=True)
        m = figures()
        assert m["external_calendar_complete"] is False
        analysis.analysis_details["cashflow"] = [{"month":row["month"], "outflows":"0", "inflows":"0",
            "new_service":row["new_service"], "existing_service":"151000" if row["month"] == month else "1000"}
            for row in m["forecast_expected_schedule"]]
        m = figures()
        assert m["external_calendar_complete"] and m["external_calendar_funded"] is False
        assert "trésorerie suffisante" in capacity_blocks_submission(app, analysis)
        analysis.analysis_details["opening_cash_balance"] = "250000"
        assert figures()["external_calendar_funded"] is True
