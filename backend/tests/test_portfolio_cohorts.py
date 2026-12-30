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


def test_initial_score_uses_exact_maturity_documented_weights_and_exception(tenant_a, client_a, product_a):
    from apps.credits.scoring import score_at_decision
    from apps.reporting.score_performance import score_cohorts

    today = timezone.localdate()
    start = today - timedelta(days=100)
    details = {"risk_cutoffs": [80, 65, 50, 35],
               "components": [{"score": 80, "weight": 60}, {"score": None, "weight": 40, "missing": True}]}
    grid = {"weighting": "abc"}
    initial = score_at_decision({}, {"score": "77.50", "score_breakdown": details}, {"scoring": {"grid": grid}})
    assert initial["level"] == 2 and initial["criterion_coverage_pct"] == "60.00"
    with tenant_context(tenant_a.pk):
        exceptional = make_loan(tenant_a, client_a, product_a)
        missing = make_loan(tenant_a, client_a, product_a)
        ordinary = make_loan(tenant_a, client_a, product_a)
        imported = make_loan(tenant_a, client_a, product_a, cbs_disbursement_status="IMPORTED")
        Loan.all_tenants.filter(pk__in=[exceptional.pk, missing.pk, ordinary.pk, imported.pk]).update(disbursed_at=start)
        for loan in (exceptional, missing, ordinary):
            loan.application.approval_snapshot = {"score_review": initial | {"exception": loan != ordinary}}
            loan.application.save(update_fields=["approval_snapshot"])
        for offset, delay in [(90, 41), (91, 0)]:
            LoanPerformanceObservation.objects.create(loan=exceptional, source_log=uuid4(), observed_at=timezone.now(),
                observed_on=start + timedelta(days=offset), days_overdue=delay, principal_balance=50)
        LoanPerformanceObservation.objects.create(loan=ordinary, source_log=uuid4(), observed_at=timezone.now(),
            observed_on=start + timedelta(days=90), days_overdue=30, principal_balance=50)
        rows = score_cohorts(Loan.objects.all(), today)
        row, = [r for r in rows if r["authority_exception"] is True and r["days"] == 90]
        assert (row["loans"], row["mature"], row["observed"], row["late"]) == (2, 2, 1, 1)
        assert row["mean_score"] == "77.50" and row["mean_criterion_coverage"] == "60.00"
        assert all(r["mature"] == 0 and r["observed"] == 0 for r in rows if r["days"] > 90)
        unknown, = [r for r in rows if r["level"] is None and r["days"] == 90]
        assert unknown["authority_exception"] is None and unknown["scored"] == 0
        normal, = [r for r in rows if r["authority_exception"] is False and r["days"] == 90]
        assert (normal["observed"], normal["late"]) == (1, 0)


def make_loan(tenant, client, product, amount=100, **fields):
    today = timezone.localdate()
    app = CreditApplication.objects.create(tenant=tenant, client=client, product=product,
        reference=uuid4().hex[:30], amount_requested=amount, duration_months=2, status="DISBURSED",
        decision_date=today - timedelta(days=70), currency="XOF",
        approval_snapshot={"analysis": {"individual_profile": "MIXTE"}})
    return Loan.objects.create(tenant=tenant, application=app, principal=amount, duration_months=2,
        interest_rate=0, disbursed_at=today - timedelta(days=65), first_due_date=today - timedelta(days=35), **fields)


def observation(loan, delay, principal, **overrides):
    return {"currency": "XOF", "source_as_of": timezone.localdate().isoformat(), "source_ref_confirmed": True, "observation_source": "CBS", "log_id": uuid4(),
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


def test_dashboard_separates_arrears_from_exposed_principal_and_confirmed_settlements(tenant_a, client_a, product_a):
    from apps.collections.services import agent_dashboard
    from apps.reporting.services import build_dashboard
    from tests.setup_helpers import local_write_off_statement

    with tenant_context(tenant_a.pk):
        loan = make_loan(tenant_a, client_a, product_a, amount=1000)
        refresh_loan_overdue(loan, cbs_status=observation(loan, 35, "900", overdue_amount="100"))
        data = build_dashboard(tenant_a.pk)
        assert data["risk"]["total_overdue"] == 100
        cohort, = data["portfolio"]["cohorts"]["totals"]
        assert cohort["principal_at_risk"] == 900

        def dashboard():
            return agent_dashboard(user=None, tenant_id=tenant_a.pk, scope="team")

        case = refresh_loan_overdue(loan, cbs_status=observation(loan, 0, "900", settled=False))
        assert case.stage == "CLOSED" and loan.status == "ACTIVE"
        assert dashboard()["closed_cases_this_month"] == 1 and dashboard()["settled_this_month"] == 0
        confirmed = observation(loan, 0, "0", settled=True, outstanding=Decimal(0))
        for _ in range(2):
            refresh_loan_overdue(loan, cbs_status=confirmed)
        assert dashboard()["settled_this_month"] == 1
        local = make_loan(tenant_a, client_a, product_a)
        refresh_loan_overdue(local, cbs_status={"currency": "XOF", "days_overdue": 2, "overdue_amount": 10})
        local_write_off_statement(local, Decimal(0))
        refresh_loan_overdue(local)
        totals = dashboard()
        assert totals["settled_this_month"] == totals["locally_settled_this_month"] == 1
        assert totals["closed_cases_this_month"] == 2


def test_backfill_of_legacy_closures_requires_matching_evidence(tenant_a, client_a, product_a):
    from importlib import import_module
    from django.apps import apps
    from django.db import connection
    from apps.collections.models import CollectionCase, CollectionStageHistory
    from tests.setup_helpers import local_write_off_statement

    with tenant_context(tenant_a.pk):
        cases = {}
        for source in ("CBS", "LOCAL_STATEMENT", "undocumented"):
            loan = make_loan(tenant_a, client_a, product_a, status=Loan.Status.CLOSED)
            cases[source] = case = CollectionCase.objects.create(tenant=tenant_a, loan=loan, stage="CLOSED")
            CollectionStageHistory.objects.create(tenant=tenant_a, case=case, automatic=True,
                from_stage="AMICABLE", to_stage="CLOSED", reason="Relevé local rapproché" if source == "LOCAL_STATEMENT" else "Soldé au CBS")
            if source == "LOCAL_STATEMENT":
                local_write_off_statement(loan, Decimal(0))
            if source == "CBS":
                record_observation(loan, observation(loan, 0, "0", settled=True, outstanding=Decimal(0)))
        migrate = import_module("apps.collections.migrations.0019_confirmed_loan_settlement")
        migrate.restore_confirmed_settlements(apps, connection.schema_editor())
        for source, case in cases.items():
            case.refresh_from_db()
            if source == "undocumented":
                assert not case.settlement_source and case.settled_on is None
            else:
                assert case.settlement_source == source and case.settled_on == timezone.localdate()
