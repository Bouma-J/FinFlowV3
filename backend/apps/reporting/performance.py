"""Cohortes des prêts, calculées sur des situations CBS et relevés locaux rapprochés."""
from decimal import Decimal, InvalidOperation

from django.db.models import OuterRef, Subquery
from django.utils import timezone

from apps.corebanking.services import (
    _datas_looks_like_schedule, _first_present, _is_paid_schedule_status,
    _normalize_status_token, _OPEN_INSTALLMENT_STATUSES, _parse_schedule_date,
)
from apps.credits.models import Loan
from .models import LoanPerformanceObservation


def _money(value):
    try:
        amount = Decimal(str(value))
    except (InvalidOperation, ValueError, TypeError):
        return None
    if amount.is_finite() and 0 <= amount < 10**16:
        return amount
    return None


def record_observation(loan, status):
    if status.get("observation_source") != "CBS" or not status.get("log_id") or not status.get("observed_at"):
        return
    if status.get("currency") != loan.application.currency:
        return
    observed = status["observed_at"]
    day = timezone.localdate(observed)
    first_late = None
    principal = None
    rows = status.get("schedule") or []
    imported = loan.cbs_disbursement_status == "IMPORTED"
    if not imported and status.get("oldest_due") == loan.first_due_date and day > loan.first_due_date:
        first_late = True
    if _datas_looks_like_schedule(rows):
        scheduled = Decimal("0")
        remaining = Decimal("0")
        complete = True
        dates = set()
        for row in rows:
            due = _parse_schedule_date(_first_present(row, "date", "dateEcheance", "dueDate", "date_echeance"))
            capital = _money(row.get("montantCapital"))
            token = _normalize_status_token(str(row.get("statut") or row.get("status") or ""))
            paid = _is_paid_schedule_status(token)
            if capital is None or not due or due in dates:
                complete = False
            else:
                dates.add(due)
                scheduled += capital
                if token in _OPEN_INSTALLMENT_STATUSES:
                    remaining += capital
                elif not paid:
                    # Paiement partiel sans ventilation fiable capital/intérêts.
                    complete = False
            if not imported and due == loan.first_due_date and paid:
                settled_on = _parse_schedule_date(_first_present(row, "dateSolde", "datePaiementIntegral"))
                if day <= due:
                    first_late = False
                elif settled_on is not None and settled_on <= day:
                    first_late = settled_on > due
        if complete and scheduled == loan.principal:
            principal = remaining
    elif len(rows) == 1:
        principal = _money(_first_present(rows[0], "capitalRestantDu", "capital_restant_du"))
    if status.get("settled") and not status.get("days_overdue") and status.get("outstanding") == 0:
        principal = Decimal("0")
    LoanPerformanceObservation.objects.get_or_create(source_log=status["log_id"], defaults={
        "loan": loan, "observed_on": day, "observed_at": observed,
        "days_overdue": status["days_overdue"], "principal_balance": principal,
        "first_payment_late": first_late,
    })


def _rate(value, denominator):
    if not denominator:
        return None
    return (Decimal(value) * 100 / denominator).quantize(Decimal("0.01"))


def portfolio_cohorts(loan_qs):
    today = timezone.localdate()
    history = LoanPerformanceObservation.objects.filter(loan_id=OuterRef("pk")).order_by("-observed_at", "-pk")
    current = history.filter(observed_on=today)
    loans = loan_qs.filter(disbursed_at__lte=today).annotate(
        observed_principal=Subquery(current.values("principal_balance")[:1]),
        observed_delay=Subquery(current.values("days_overdue")[:1]),
        late_first=Subquery(history.filter(observed_on__lte=today, first_payment_late__isnull=False)
                            .values("first_payment_late")[:1]),
    ).values("status", "first_due_date", "cbs_disbursement_status", "application__currency",
             "application__product_id", "application__product__label", "application__decision_date",
             "application__client__client_type", "application__approval_snapshot__analysis__individual_profile",
             "observed_principal", "observed_delay", "late_first")
    groups = {}
    for loan in loans.iterator():
        decision = loan["application__decision_date"]
        period = decision.strftime("%Y-%m") if decision else ""
        customer = loan["application__client__client_type"]
        profile = loan["application__approval_snapshot__analysis__individual_profile"] if customer == "INDIVIDUAL" else None
        profile = profile or customer
        key = period, loan["application__product_id"], profile, loan["application__currency"]
        if key not in groups:
            groups[key] = {
                "period": period, "product": loan["application__product__label"], "product_id": str(key[1]),
                "profile": profile, "currency": key[3], "loans": 0, "active": 0, "par_observed": 0,
                "principal": Decimal("0"), "principal_at_risk": Decimal("0"),
                "first_due": 0, "first_observed": 0, "first_late": 0, "first_due_unknown": 0,
            }
        group = groups[key]
        group["loans"] += 1
        if loan["status"] == Loan.Status.ACTIVE:
            group["active"] += 1
            if loan["observed_principal"] is not None and loan["observed_delay"] is not None:
                group["par_observed"] += 1
                group["principal"] += loan["observed_principal"]
                if loan["observed_delay"] > 30:
                    group["principal_at_risk"] += loan["observed_principal"]
        if loan["cbs_disbursement_status"] == "IMPORTED":
            group["first_due_unknown"] += 1
        elif loan["first_due_date"] < today:
            group["first_due"] += 1
            if loan["late_first"] is not None:
                group["first_observed"] += 1
                group["first_late"] += int(loan["late_first"])
    by_currency = {}
    counts_and_amounts = ("loans", "active", "par_observed", "principal", "principal_at_risk",
                          "first_due", "first_observed", "first_late", "first_due_unknown")
    for group in groups.values():
        currency = group["currency"]
        if currency not in by_currency:
            by_currency[currency] = {"currency": currency, **dict.fromkeys(counts_and_amounts, 0)}
        for field in counts_and_amounts:
            by_currency[currency][field] += group[field]
    for row in (*groups.values(), *by_currency.values()):
        row["par30_observed_pct"] = _rate(row["principal_at_risk"], row["principal"])
        row["first_late_observed_pct"] = _rate(row["first_late"], row["first_observed"])
    from .score_performance import score_cohorts
    return {
        "score_monitoring": score_cohorts(loan_qs, today),
        "as_of": today.isoformat(),
        "totals": [by_currency[currency] for currency in sorted(by_currency)],
        "rows": sorted(groups.values(), key=lambda g: (g["period"], g["product"], g["profile"], g["currency"]), reverse=True),
    }
