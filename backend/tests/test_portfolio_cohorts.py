from datetime import timedelta
from decimal import Decimal
from uuid import uuid4

import pytest
from django.utils import timezone

from apps.collections.services import refresh_loan_overdue
from apps.common.tenancy import tenant_context
from apps.credits.models import CreditApplication, Loan
from apps.reporting.models import LoanPerformanceObservation
from apps.reporting.performance import portfolio_cohorts, record_observation


pytestmark = pytest.mark.django_db


def make_loan(tenant, client, product, amount=100, **fields):
    today = timezone.localdate()
    app = CreditApplication.objects.create(tenant=tenant, client=client, product=product,
        reference=str(uuid4()), amount_requested=amount, duration_months=2, status="DISBURSED",
        decision_date=today - timedelta(days=70), currency="XOF",
        approval_snapshot={"analysis": {"individual_profile": "MIXTE"}})
    return Loan.objects.create(tenant=tenant, application=app, principal=amount, duration_months=2,
        interest_rate=0, disbursed_at=today - timedelta(days=65), first_due_date=today - timedelta(days=35), **fields)


def observation(loan, delay, principal, **overrides):
    return {"currency": "XOF", "observation_source": "CBS", "log_id": uuid4(),
            "days_overdue": delay, "overdue_amount": 1 if delay else 0,
            "oldest_due": loan.first_due_date if delay == 35 else None,
            "observed_at": timezone.now(), "schedule": [{"capitalRestantDu": principal}],
            **overrides}


def test_cohort_tracks_observed_capital_and_coverage(tenant_a, client_a, product_a):
    with tenant_context(tenant_a.pk):
        late = make_loan(tenant_a, client_a, product_a)
        borderline = make_loan(tenant_a, client_a, product_a)
        missing = make_loan(tenant_a, client_a, product_a, cbs_disbursement_status="IMPORTED")
        # Le montant global peut inclure d'autres éléments que le principal.
        unknown_balance = make_loan(tenant_a, client_a, product_a)
        record_observation(unknown_balance, observation(unknown_balance, 80, None, schedule=[{"encours": "300"}]))
        refresh_loan_overdue(late, cbs_status=observation(late, 35, "70"))
        payload = observation(borderline, 30, "30")
        record_observation(borderline, payload)
        record_observation(borderline, payload)
        record_observation(missing, observation(missing, 99, "30", observation_source="LOCAL"))
        assert LoanPerformanceObservation.objects.count() == 3
        group, = portfolio_cohorts(Loan.objects.all())["rows"]
        assert (group["active"], group["par_observed"]) == (4, 2)
        assert group["principal"] == 100 and group["principal_at_risk"] == 70
        assert group["par30_observed_pct"] == 70
        assert (group["first_late"], group["first_observed"], group["first_due"], group["first_due_unknown"]) == (1, 1, 3, 1)
        scoped, = portfolio_cohorts(Loan.objects.filter(pk=missing.pk))["rows"]
        assert scoped["loans"] == 1 and scoped["par30_observed_pct"] is None


def test_historical_first_payment_and_stale_observation(tenant_a, client_a, product_a):
    with tenant_context(tenant_a.pk):
        loan = make_loan(tenant_a, client_a, product_a)
        rows = [
            {"date": loan.first_due_date.isoformat(), "montantCapital": 50, "statut": "payé",
             "datePaiementIntegral": loan.first_due_date.isoformat()},
            {"date": timezone.localdate().isoformat(), "montantCapital": 50, "statut": "pending"},
        ]
        record_observation(loan, observation(loan, 0, None, schedule=rows,
                           observed_at=timezone.now() - timedelta(days=1)))
        obs = LoanPerformanceObservation.objects.get()
        assert obs.principal_balance == Decimal("50") and obs.first_payment_late is False
        group, = portfolio_cohorts(Loan.objects.all())["rows"]
        assert group["first_observed"] == 1 and group["first_late_observed_pct"] == 0
        assert group["par_observed"] == 0 and group["par30_observed_pct"] is None


def test_currency_totals_weight_exposure_and_never_combine_currencies(tenant_a, client_a, product_a):
    from apps.credits.models import Installment
    from apps.reporting.services import portfolio_kpis

    with tenant_context(tenant_a.pk):
        for currency, profile, amount, delay in (
            ("XOF", "SALARIE", 900, 0), ("XOF", "MIXTE", 100, 35), ("EUR", "MIXTE", 80, 31),
        ):
            loan = make_loan(tenant_a, client_a, product_a, amount=amount)
            app = loan.application
            app.currency = currency
            app.approval_snapshot = {"analysis": {"individual_profile": profile}}
            app.save(update_fields=["currency", "approval_snapshot"])
            record_observation(loan, observation(loan, delay, amount, currency=currency))
            Installment.objects.create(tenant=tenant_a, loan=loan, number=1, due_date=loan.first_due_date,
                principal_due=amount, interest_due=10, total_due=amount + 10, status="PENDING")
        result = portfolio_kpis(Loan.objects.all(), Installment.objects.all())
        assert result["outstanding"] is None and result["disbursed_total"] is None
        assert {r["currency"]: r["outstanding"] for r in result["balances_by_currency"]} == {"XOF": 1020, "EUR": 90}
        totals = {r["currency"]: r for r in result["cohorts"]["totals"]}
        assert totals["XOF"]["par30_observed_pct"] == 10
        assert totals["EUR"]["par30_observed_pct"] == 100
        assert (totals["XOF"]["principal_at_risk"], totals["XOF"]["principal"]) == (100, 1000)
