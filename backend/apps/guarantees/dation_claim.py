"""Situation de la seule créance expressément visée par la dation."""
from decimal import Decimal

from django.db.models import Q, Sum
from django.db.models.functions import Trim
from django.utils import timezone

from apps.corebanking.services import (
    CoreBankingError, _CBS_LOAN_REFERENCE_FIELDS, _credit_rows_for_loan, _datas_looks_like_schedule,
    confirmed_bank_balance, get_loan_status,
)
from apps.credits.models import Loan


OPEN_DATION_STATES = ("DRAFT", "IN_APPROVAL", "RETURNED", "APPROVED", "BLOCKED")
DEBT_MOVEMENTS = ("DISCHARGE", "CLAIM")


def booked_debt(rows):
    return rows.filter(kind__in=DEBT_MOVEMENTS).aggregate(amount=Sum("amount"))["amount"] or Decimal(0)


def _prior_debt(loan, request, total, currency):
    from .models import DationRequest, DationSettlement
    prior = DationRequest.all_tenants.filter(tenant_id=loan.tenant_id, application_id=loan.application_id)
    if request is not None:
        prior = prior.exclude(pk=request.pk)
    if prior.filter(status__in=OPEN_DATION_STATES).exists():
        raise CoreBankingError("Une autre dation réserve déjà la créance de ce prêt. Rapprochez ou annulez cette proposition.")
    completed = prior.filter(status="COMPLETED").order_by("-completed_at", "-created_at")
    movements = DationSettlement.all_tenants.filter(tenant_id=loan.tenant_id, asset__dation__in=completed)
    if movements.filter(kind__in=DEBT_MOVEMENTS, status="PENDING").exists():
        raise CoreBankingError("Une imputation de dation sur ce prêt attend encore son visa.")
    booked = movements.filter(status="VERIFIED")
    total_booked = booked_debt(booked)
    for index, decision in enumerate(completed):
        proof = (decision.cbs_raw or {}).get("loan_claim") or {}
        if decision.cbs_currency != currency or (proof and proof.get("loan_id") != str(loan.pk)):
            raise CoreBankingError("Rapprochez l’identité et la devise du prêt dans les dations antérieures.")
        own = booked.filter(asset__dation=decision)
        if (not own.filter(kind="DISCHARGE").exists() or not decision.assets.exists() or
            own.filter(kind="TRANSFER").values("asset_id").distinct().count() != decision.assets.count()):
            raise CoreBankingError("Rapprochez les biens et l’extinction réelle de la dation antérieure.")
        if index == 0:
            opening = proof.get("total") if proof else own.filter(kind="OPENING").values_list("amount", flat=True).first()
            baseline = proof.get("prior_booked_debt", "0")
            if opening is None or total > Decimal(opening) - (total_booked - Decimal(baseline)):
                raise CoreBankingError("La créance bancaire excède le résiduel individuellement rapproché après les dations antérieures.")
    return total_booked


def dation_loan_claim(tenant_id, cbs_client_id, *, currency, application=None, client=None, request=None, reserve=True):
    from apps.collections.services import loan_cbs_reference
    from apps.credits.local_statements import latest_statement

    if not application or not client or application.tenant_id != tenant_id or application.client_id != client.pk:
        raise CoreBankingError("Choisissez le dossier d’un seul prêt du client. Une dation sans ventilation par prêt doit être rapprochée.")
    loans = Loan.all_tenants.filter(tenant_id=tenant_id, application=application)
    # Les écritures gardent ce verrou jusqu’à la fin de leur transaction métier.
    loan = (loans.select_for_update(of=("self",)) if reserve else loans).first()
    if not loan or loan.status not in ("ACTIVE", "DEFAULTED") or application.currency != currency:
        raise CoreBankingError("Un prêt actif ou en défaut dans la devise du dossier doit être identifié.")
    today = timezone.localdate()
    ref = loan_cbs_reference(loan)
    if loan.cbs_disbursement_status == "LOCAL" and not ref:
        statement = latest_statement(loan, on_date=today)
        if (not statement or not statement.verified_by_id or not statement.evidence_sha256
                or statement.currency != currency or statement.evidence.is_deleted
                or statement.evidence.verification_status != "VERIFIED"
                or statement.evidence.sha256 != statement.evidence_sha256 or statement.evidence.version != statement.evidence_version):
            raise CoreBankingError("Rapprochez un arrêté local vérifié et daté du jour pour ce prêt.")
        total = statement.total_balance
        origin = {"source": "LOCAL_STATEMENT", "reference": statement.reference, "observation": str(statement.pk)}
    else:
        if not ref or not cbs_client_id or cbs_client_id != client.cbs_client_id:
            raise CoreBankingError("Le prêt et le client doivent avoir une référence CBS confirmée.")
        other_loans = Loan.all_tenants.filter(tenant_id=tenant_id).exclude(pk=loan.pk).annotate(
            bank_ref=Trim("core_banking_reference"), demand_ref=Trim("cbs_demande_ref"),
            contract_ref=Trim("cbs_contract_number"), external_ref=Trim("cbs_external_id"),
        )
        aliases = Q(bank_ref__iexact=ref) | Q(demand_ref__iexact=ref) | Q(contract_ref__iexact=ref) | Q(external_ref__iexact=ref)
        if other_loans.filter(aliases).exists():
            raise CoreBankingError("La référence CBS identifie plusieurs prêts. Rapprochez les références.")
        status = get_loan_status(tenant_id, ref, currency=currency, code_adherent=cbs_client_id)
        raw = status.get("raw") or {}
        if status.get("observation_source") != "CBS" or raw.get("simulated") or not status.get("source_ref_confirmed"):
            raise CoreBankingError("La banque doit confirmer la référence unique du prêt visé.")
        row = raw
        rows = raw.get("datas")
        if isinstance(rows, list) and rows and not _datas_looks_like_schedule(rows):
            row = _credit_rows_for_loan(raw, ref)[0]
        codes = {str(item[key]).strip() for item in (raw, row) for key in ("codeAdherent", "code_adherent", "cbs_client_id") if item.get(key)}
        if codes != {cbs_client_id}:
            raise CoreBankingError("La situation du prêt ne confirme pas de façon univoque le matricule du client.")
        key = next((key for key in _CBS_LOAN_REFERENCE_FIELDS if str(row.get(key) or "").strip() == ref), "")
        total = confirmed_bank_balance(row, currency=currency, reference_key=key, reference=ref,
            amount_keys=("encours", "encoursCredit", "encoursPret", "total_balance", "totalOutstanding", "outstanding"))
        origin = {"source": "CBS", "reference": ref, "observation": status["log_id"]}
    if total <= 0:
        raise CoreBankingError("Ce prêt ne présente pas de créance positive à recevoir en dation.")
    prior_booked = _prior_debt(loan, request, total, currency)
    proof = {**origin, "prior_booked_debt": format(prior_booked, ".2f"), "loan_id": str(loan.pk), "client_id": str(client.pk), "currency": currency,
             "as_of": today.isoformat(), "total": format(total, ".2f")}
    return {"total_outstanding": total, "currency": currency, "raw": {"loan_claim": proof}, "breakdown": []}
