"""Comparaison des scores d'octroi avec la performance à ancienneté identique."""
from datetime import timedelta
from decimal import Decimal

from django.db.models import DateField, F, OuterRef, Prefetch, Q, Subquery
from django.db.models.functions import Cast

from apps.collections.models import CollectionFinancialPosting
from apps.credits.scoring import score_at_decision, score_number
from .models import LoanPerformanceObservation


HORIZONS = (90, 180, 365)


def score_cohorts(loan_qs, today):
    exact_day = Q(pk__in=[])
    for horizon in HORIZONS:
        exact_day |= Q(observed_on=Cast(F("loan__disbursed_at") + timedelta(days=horizon), output_field=DateField()))
    observations = LoanPerformanceObservation.objects.filter(exact_day, observed_on__lte=today).only(
        "loan_id", "observed_on", "days_overdue").order_by("observed_on", "-observed_at", "-pk")
    losses = CollectionFinancialPosting.all_tenants.filter(kind="LOSS", write_off__loan_id=OuterRef("pk"),
        tenant_id=OuterRef("tenant_id"), currency=OuterRef("application__currency"), value_date__lte=today).order_by("value_date")
    loans = loan_qs.filter(disbursed_at__lte=today).select_related("application__product").annotate(
        initial=F("application__approval_snapshot__score_review"), old_analysis_score=F("application__approval_snapshot__analysis__internal_score"),
        old_details=F("application__approval_snapshot__analysis__score_breakdown"),
        old_evaluation=F("application__approval_snapshot__rules_evaluation"),
        old_grid=F("application__approval_snapshot__application__configuration_snapshot__scoring"),
        old_thresholds=F("application__approval_snapshot__application__configuration_snapshot__thresholds"),
        first_loss=Subquery(losses.values("value_date")[:1]),
    ).only("pk", "disbursed_at", "application__product__id", "application__product__label", "application__currency").prefetch_related(
        Prefetch("performance_observations", queryset=observations, to_attr="milestones"))
    groups = {}
    for loan in loans.iterator(chunk_size=300):
        initial = loan.initial if isinstance(loan.initial, dict) else score_at_decision(
            {"internal_score": loan.old_analysis_score, "score_breakdown": loan.old_details}, loan.old_evaluation,
            {"scoring": loan.old_grid, "thresholds": loan.old_thresholds})
        outcomes = {}
        for obs in loan.milestones:
            outcomes.setdefault(obs.observed_on, obs.days_overdue)
        period = loan.disbursed_at.strftime("%Y-%m")
        app = loan.application
        score = score_number(initial.get("score"))
        coverage = score_number(initial.get("criterion_coverage_pct"))
        for horizon in HORIZONS:
            day = loan.disbursed_at + timedelta(days=horizon)
            key = (period, app.product_id, app.currency, initial.get("scale"), initial.get("level"), initial.get("exception"), horizon)
            if key not in groups:
                groups[key] = {"generation": period, "product": app.product.label, "product_id": str(app.product_id),
                    "currency": app.currency, "scale": key[3] or None, "level": key[4], "authority_exception": key[5], "days": horizon,
                    "loans": 0, "scored": 0, "mature": 0, "observed": 0, "late": 0, "losses": 0, "weights_known": 0,
                    "score_sum": Decimal(0), "coverage_sum": Decimal(0)}
            row = groups[key]
            row["loans"] += 1
            if score is not None:
                row["scored"] += 1
                row["score_sum"] += score
            if coverage is not None:
                row["weights_known"] += 1
                row["coverage_sum"] += coverage
            if day <= today:
                row["mature"] += 1
                if day in outcomes:
                    row["observed"] += 1
                    row["late"] += int(outcomes[day] > 30)
                if loan.first_loss and loan.disbursed_at <= loan.first_loss <= day:
                    row["losses"] += 1
    for row in groups.values():
        for total, count, average in (("score_sum", "scored", "mean_score"), ("coverage_sum", "weights_known", "mean_criterion_coverage")):
            value = row.pop(total)
            row[average] = str((value / row[count]).quantize(Decimal("0.01"))) if row[count] else None
    return sorted(groups.values(), key=lambda row: (row["generation"], row["product"], row["currency"], row["days"],
        row["level"] or 0, str(row["authority_exception"]), row["scale"] or ""))
