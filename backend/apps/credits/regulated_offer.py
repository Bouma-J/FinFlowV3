"""UMOA, prêts amortissables à un seul décaissement. Barème publié et daté par la filiale."""

from datetime import date
from decimal import Decimal, ROUND_HALF_UP
from math import exp, fsum, log1p
import unicodedata

from dateutil.relativedelta import relativedelta

from apps.tenants.models import Tenant
from .simulation import prepare_setup_schedule


def _calendar_months(start, day):
    months = (day.year - start.year) * 12 + day.month - start.month
    boundary = start + relativedelta(months=months)
    if boundary > day:
        months -= 1
        boundary = start + relativedelta(months=months)
    following = start + relativedelta(months=months + 1)
    return (
        Decimal(months) + Decimal((day - boundary).days) / (following - boundary).days
    )


def _unit(start, dates, frequency):
    months = {"MONTHLY": 1, "QUARTERLY": 3, "SEMIANNUAL": 6, "ANNUAL": 12}.get(
        frequency
    )
    previous = [start, *dates[:-1]]
    gaps = [(end - begin).days for begin, end in zip(previous, dates)]
    if not gaps or min(gaps) <= 0:
        raise ValueError("Les dates de remboursement doivent se suivre.")
    intervals = gaps[1:] or gaps
    if (
        months
        and len(dates) > 1
        and all(
            day == dates[0] + relativedelta(months=months * i)
            for i, day in enumerate(dates)
        )
    ):
        return (
            f"{months} mois",
            Decimal(12) / months,
            [_calendar_months(start, day) / months for day in dates],
        )
    regular_days = {"DAILY": 1, "WEEKLY": 7, "BIMONTHLY": 15}.get(frequency)
    if regular_days and all(g == regular_days for g in intervals):
        length = regular_days
    else:
        # En fréquence irrégulière l'article 4 retient l'intervalle le plus court, avec un plancher d'un mois.
        i = min(range(1 if len(gaps) > 1 else 0, len(gaps)), key=gaps.__getitem__)
        if dates[i] <= previous[i] + relativedelta(months=1):
            return (
                "1 mois civil",
                Decimal(12),
                [_calendar_months(start, day) for day in dates],
            )
        calendar_gap = _calendar_months(previous[i], dates[i])
        if calendar_gap == calendar_gap.to_integral_value():
            return (
                f"{calendar_gap} mois",
                (12 / calendar_gap).quantize(Decimal(".01"), rounding=ROUND_HALF_UP),
                [_calendar_months(start, day) / calendar_gap for day in dates],
            )
        length = gaps[i]
    year_days = (start + relativedelta(years=1) - start).days
    multiplier = (Decimal(year_days) / length).quantize(
        Decimal(".01"), rounding=ROUND_HALF_UP
    )
    return (
        f"{length} jours",
        multiplier,
        [Decimal((day - start).days) / length for day in dates],
    )


def actuarial_rate(net_for_rate, repayments, times, multiplier, cap):
    if (
        net_for_rate <= 0
        or not repayments
        or any(amount < 0 for amount in repayments)
        or not any(repayments)
    ):
        raise ValueError(
            "Les flux ne correspondent pas à un prêt à rendement unique et déterminable."
        )
    flows = [
        (float(t), float(amount)) for t, amount in zip(times, repayments) if amount
    ]
    target = float(net_for_rate)

    def pv(rate):
        factor = log1p(rate)
        return fsum(amount * exp(-t * factor) for t, amount in flows)

    if sum(repayments) < net_for_rate:
        raise ValueError("Flux nets atypiques, contrôle spécifique nécessaire.")
    low, high = 0.0, 1.0
    while pv(high) > target:
        high *= 2
        if high > 1e15:
            raise ValueError("Taux de période hors domaine de calcul.")
    for _ in range(68):
        mid = (low + high) / 2
        if pv(mid) > target:
            low = mid
        else:
            high = mid
    period_pct = Decimal(str((low + high) * 50))
    # Comparer les flux actualisés au plafond, avant l'arrondi d'affichage.
    rate_at_cap = 1 + cap / (100 * multiplier)
    at_cap = sum(a / rate_at_cap**t for a, t in zip(repayments, times))
    return period_pct, period_pct * multiplier, at_cap <= net_for_rate


def priced_offer(application, configuration, quote, rule, start):
    country = (
        Tenant.objects.values_list("country", flat=True)
        .get(pk=application.tenant_id)
        .strip()
        .upper()
    )
    token = "".join(c for c in unicodedata.normalize("NFKD", country) if c.isalnum())
    country = {
        "BENIN": "BJ",
        "BURKINAFASO": "BF",
        "COTEDIVOIRE": "CI",
        "GUINEEBISSAU": "GW",
        "MALI": "ML",
        "NIGER": "NE",
        "SENEGAL": "SN",
        "TOGO": "TG",
    }.get(token, country)
    if country != rule["country"] or not date.fromisoformat(
        rule["from"]
    ) <= start <= date.fromisoformat(rule["until"]):
        raise ValueError("Pays ou date de l’offre hors de la qualification publiée.")
    plan = prepare_setup_schedule(
        application, start, quote=quote, configuration=configuration
    )
    fees = quote["fees"]
    excluded = set(rule.get("exempt_fee_codes", []))
    included = Decimal(0)
    lines = []
    for line in fees["lines"]:
        used = line["code"] not in excluded
        if used:
            included += Decimal(line["base_excluding_tax"])
        lines.append(
            {
                "label": line["label"],
                "gross": line["amount"],
                "included": line["base_excluding_tax"] if used else "0",
                "tax": line["tax_amount"],
                "reason": (
                    "Charge obligatoire hors taxes"
                    if used
                    else "Frais de transfert ou de tenue de compte qualifiés comme exclus"
                ),
            }
        )
    raw_premium = getattr(application, "insurance_premium", None)
    if getattr(application, "has_credit_insurance", False) and raw_premium is None:
        raise ValueError(
            "Le montant de la prime d’assurance souscrite doit être précisé, même lorsqu’elle est gratuite."
        )
    premium = Decimal(str(raw_premium or 0))
    if premium:
        candidates = [
            line
            for line in fees["lines"]
            if line["code"] == rule.get("insurance_fee_code")
        ]
        if len(candidates) != 1 or Decimal(candidates[0]["amount"]) != premium:
            raise ValueError(
                "Rapprochez la prime d’assurance avec une seule charge tarifaire incluse et de même montant."
            )
    schedule = plan["schedule"]
    savings = sum(Decimal(row["savings"]) for row in schedule)
    if savings and not rule.get("savings_at_maturity"):
        raise ValueError(
            "Les modalités datées de restitution de l’épargne obligatoire doivent être qualifiées."
        )
    repayments = [Decimal(row["total"]) for row in schedule]
    if savings:
        repayments[-1] -= savings
    dates = [row["due_date"] for row in schedule]
    unit, multiplier, exponents = _unit(start, dates, application.periodicity)
    cap = Decimal("14") if rule["licence"] == "BANK" else Decimal("24")
    base = Decimal(plan["principal"]) - included
    periodic, annual, ok = actuarial_rate(base, repayments, exponents, multiplier, cap)
    fmt = lambda v: str(v.quantize(Decimal(".0001"), rounding=ROUND_HALF_UP))
    offer = {
        "method": "UMOA-PROPORTIONNEL-2026-v1",
        "qualification": rule["qualification"],
        "country": country,
        "licence": rule["licence"],
        "valid_from": rule["from"],
        "valid_until": rule["until"],
        "as_of": start.isoformat(),
        "currency": quote["currency"],
        "unit": unit,
        "periods_per_year": str(multiplier),
        "annual_pct": fmt(annual),
        "period_pct": fmt(periodic),
        "nominal_pct": format(Decimal(quote["rates"]["interest_rate"]), ".3f"),
        "cap_pct": str(cap),
        "within_cap": ok,
        "gross": format(plan["principal"], ".2f"),
        "net_received": fees["net_after_fees"],
        "initial_for_rate": format(base, ".2f"),
        "fees": lines,
        "savings_return": format(savings, ".2f"),
        "flows": [
            {
                "date": row["due_date"].isoformat(),
                "outgoing": format(row["total"], ".2f"),
                "returned_savings": format(
                    savings if i == len(schedule) - 1 else 0, ".2f"
                ),
                "for_rate": format(amount, ".2f"),
            }
            for i, (row, amount) in enumerate(zip(schedule, repayments))
        ],
    }

    from hashlib import sha256
    import json

    offer["fingerprint"] = sha256(
        json.dumps(offer, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()
    return offer


def require_delivered_offer(application, *, funding_on=None):
    from django.db.models import F, Q
    from django.utils import timezone
    from apps.configuration.services import application_configuration
    from apps.workflow.services import WorkflowError
    from .pricing import quote_pricing

    config = application_configuration(application)
    if not config["pricing"]["tariff"].get("regulated_offer"):
        return
    funding_on = funding_on or timezone.localdate()
    quote = quote_pricing(application, configuration=config, as_of=funding_on)
    offer = quote.get("regulated_offer")
    if quote["failures"] or not offer:
        raise WorkflowError(
            " ".join(quote["failures"]) or "Offre réglementée incomplète."
        )
    valid = application.offer_receipts.filter(
        fingerprint=offer["fingerprint"],
        sha256=F("document__sha256"),
        version=F("document__version"),
        document__verification_status="VERIFIED",
        document__is_deleted=False,
        document__tenant_id=application.tenant_id,
    ).filter(Q(document__expiry_date=None) | Q(document__expiry_date__gte=funding_on))
    if not valid.exists():
        raise WorkflowError(
            "Joignez la preuve vérifiée de remise au client de l’offre applicable à la date de mise en place."
        )
