"""Montant de référence d'un dossier selon son statut."""
from __future__ import annotations

from decimal import Decimal, InvalidOperation


def _dec(value) -> Decimal | None:
    if value in (None, ""):
        return None
    try:
        return Decimal(str(value))
    except (InvalidOperation, TypeError):
        return None


# Statuts où le montant accordé est la source de vérité contractuelle.
APPROVED_STATUSES = frozenset({
    "APPROVED",
    "CONTRACT_GENERATED",
    "DISBURSEMENT_PENDING",
    "CBS_PENDING",
    "CBS_REVIEW",
    "CBS_DECLINED",
    "DISBURSED",
    "CLOSED",
})


def reference_amount(application) -> Decimal | None:
    """
    Montant de travail / contractuel unique pour frais, garanties, analyse,
    quotité et échéanciers.

    - Dès APPROVED (et suivants) : amount_approved, sinon proposed, sinon requested
    - Avant : amount_proposed, sinon amount_requested
    """
    status = getattr(application, "status", None)
    if status in APPROVED_STATUSES:
        return (
            _dec(getattr(application, "amount_approved", None))
            or _dec(getattr(application, "amount_proposed", None))
            or _dec(getattr(application, "amount_requested", None))
        )
    return (
        _dec(getattr(application, "amount_proposed", None))
        or _dec(getattr(application, "amount_requested", None))
    )


def reference_amount_label(application) -> str:
    """Libellé d'affichage du montant de référence."""
    status = getattr(application, "status", None)
    if status in APPROVED_STATUSES and getattr(application, "amount_approved", None):
        return "accordé"
    if getattr(application, "amount_proposed", None):
        return "proposé"
    return "demandé"


def financing_summary(application, fees):
    cost = _dec(application.project_total_cost)
    result = {}
    for name in ("requested", "proposed", "approved"):
        amount = _dec(getattr(application, f"amount_{name}"))
        result[f"{name}_share"] = (
            (amount * 100 / cost).quantize(Decimal("0.01"))
            if amount is not None and cost is not None and cost > 0 else None
        )
    net = _dec(fees.get("net_after_fees"))
    own = _dec(application.verified_contribution)
    other = _dec(application.confirmed_cofinancing)
    result["net_credit"] = net
    result["funding_gap"] = None if None in (cost, net, own, other) else max(Decimal("0"), cost - net - own - other)
    return result
