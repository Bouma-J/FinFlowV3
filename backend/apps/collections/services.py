"""Services de recouvrement : PAR, synchro impayés CBS, escalade, tableau de bord."""
from __future__ import annotations

import logging
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation

logger = logging.getLogger("finflow")

CBS_REPAYMENT_DENIED = (
    "Les encaissements sont enregistrés dans le CBS. "
    "Actualisez le dossier : le retard diminue ou le crédit passe soldé."
)

from django.db import transaction
from django.db.models import Count, Q
from django.utils import timezone

from apps.credits.models import Installment, Loan

from .dation_bridge import require_loan_financial_ops
from .models import (
    CollectionAction,
    CollectionActionType,
    CollectionCase,
    CollectionEscalationRule,
    CollectionStageHistory,
    CollectionTranche,
    LitigationFile,
    LoanRestructure,
    PaymentPromise,
    ConfirmedPromisePayment,
    PromiseAllocation,
    Repayment,
    WriteOff,
)

STAGE_RANK = {
    CollectionCase.Stage.AMICABLE: 0,
    CollectionCase.Stage.PRECONTENTIOUS: 1,
    CollectionCase.Stage.LITIGATION: 2,
    CollectionCase.Stage.CLOSED: -1,
}

DEFAULT_ESCALATION_RULES = (
    (31, CollectionCase.Stage.PRECONTENTIOUS, "Précontentieux dès 31 j"),
    (91, CollectionCase.Stage.LITIGATION, "Contentieux dès 91 j"),
)

DEFAULT_TRANCHES = (
    (1, "Gestionnaire", 1, 30, CollectionTranche.OwnerKind.GESTIONNAIRE),
    (2, "Service recouvrement", 31, 90, CollectionTranche.OwnerKind.COLLECTION),
    (3, "Juridique", 91, None, CollectionTranche.OwnerKind.LEGAL),
)

OWNER_KIND_STAGE = {
    CollectionTranche.OwnerKind.GESTIONNAIRE: CollectionCase.Stage.AMICABLE,
    CollectionTranche.OwnerKind.COLLECTION: CollectionCase.Stage.PRECONTENTIOUS,
    CollectionTranche.OwnerKind.LEGAL: CollectionCase.Stage.LITIGATION,
}


def classify_par(days_overdue):
    """Classe un prêt dans une catégorie de portefeuille à risque (PAR)."""
    if days_overdue <= 0:
        return CollectionCase.ParClass.HEALTHY
    if days_overdue <= 30:
        return CollectionCase.ParClass.PAR1
    if days_overdue <= 90:
        return CollectionCase.ParClass.PAR30
    if days_overdue <= 180:
        return CollectionCase.ParClass.PAR90
    return CollectionCase.ParClass.PAR180


def _loan_fully_settled(loan: Loan) -> bool:
    return not loan.installments.exclude(status=Installment.Status.PAID).exists()


def ensure_default_escalation_rules(tenant) -> int:
    """Crée les règles d'escalade par défaut si absentes."""
    created = 0
    # all_tenants : hors ContextVar tenant (ex. sync_role_packs).
    for days, stage, label in DEFAULT_ESCALATION_RULES:
        _, was_created = CollectionEscalationRule.all_tenants.get_or_create(
            tenant=tenant,
            min_days_overdue=days,
            defaults={
                "target_stage": stage,
                "label": label,
                "is_active": True,
            },
        )
        if was_created:
            created += 1
    return created


@transaction.atomic
def change_case_stage(
    case: CollectionCase,
    to_stage: str,
    *,
    user=None,
    reason: str = "",
    automatic: bool = False,
) -> CollectionCase:
    """Change le stade et enregistre l'historique."""
    from_stage = case.stage or ""
    if from_stage == to_stage:
        return case
    case.stage = to_stage
    case.stage_changed_at = timezone.now()
    case.save(update_fields=["stage", "stage_changed_at"])
    CollectionStageHistory.objects.create(
        tenant_id=case.tenant_id,
        case=case,
        from_stage=from_stage,
        to_stage=to_stage,
        reason=reason or ("Escalade automatique" if automatic else ""),
        automatic=automatic,
        changed_by=user if user and getattr(user, "is_authenticated", False) else None,
    )
    if (
        automatic
        and to_stage == CollectionCase.Stage.LITIGATION
        and (
            not case.next_action_date
            or case.next_action_type != CollectionActionType.LEGAL
        )
    ):
        set_next_action(
            case,
            action_date=timezone.localdate(),
            action_type=CollectionActionType.LEGAL,
            note="Escalade contentieux — ouvrir / suivre le dossier",
        )
    return case


def suggested_stage_for_days(tenant_id, days_overdue: int) -> str | None:
    """Retourne le stade cible le plus élevé applicable selon les règles actives."""
    ensure_default_escalation_rules_by_id(tenant_id)
    rules = (
        CollectionEscalationRule.objects.filter(
            tenant_id=tenant_id,
            is_active=True,
            min_days_overdue__lte=days_overdue,
        )
        .order_by("-min_days_overdue")
    )
    best = None
    best_rank = -1
    for rule in rules:
        rank = STAGE_RANK.get(rule.target_stage, -1)
        if rank > best_rank:
            best_rank = rank
            best = rule.target_stage
    return best


def ensure_default_escalation_rules_by_id(tenant_id) -> None:
    from apps.tenants.models import Tenant

    tenant = Tenant.objects.filter(pk=tenant_id).first()
    if tenant:
        ensure_default_escalation_rules(tenant)


def apply_escalation_rules(case: CollectionCase) -> CollectionCase:
    """Tranche (affectation) puis stade selon les règles d'escalade."""
    case = apply_tranche_transfer(case)
    if case.stage == CollectionCase.Stage.CLOSED:
        return case
    suggested = suggested_stage_for_days(case.tenant_id, case.days_overdue)
    if not suggested:
        return case
    if STAGE_RANK.get(suggested, -1) <= STAGE_RANK.get(case.stage, -1):
        return case
    return change_case_stage(
        case,
        suggested,
        automatic=True,
        reason=f"Escalade automatique — {case.days_overdue} j de retard",
    )


def ensure_default_tranches(tenant) -> int:
    """Crée les 3 tranches par défaut si la filiale n'en a aucune."""
    existing = CollectionTranche.all_tenants.filter(tenant=tenant).exists()
    if existing:
        return 0
    created = 0
    for position, name, min_days, max_days, owner in DEFAULT_TRANCHES:
        CollectionTranche.all_tenants.create(
            tenant=tenant,
            position=position,
            name=name,
            min_days_overdue=min_days,
            max_days_overdue=max_days,
            owner_kind=owner,
            is_active=True,
        )
        created += 1
    return created


def ensure_default_tranches_by_id(tenant_id) -> None:
    from apps.tenants.models import Tenant

    tenant = Tenant.objects.filter(pk=tenant_id).first()
    if tenant:
        ensure_default_tranches(tenant)


def resolve_tranche(tenant_id, days_overdue: int):
    """Tranche active correspondant au nombre de jours de retard."""
    if days_overdue <= 0:
        return None
    ensure_default_tranches_by_id(tenant_id)
    candidates = CollectionTranche.objects.filter(
        tenant_id=tenant_id,
        is_active=True,
        min_days_overdue__lte=days_overdue,
    ).order_by("-min_days_overdue")
    for tranche in candidates:
        if (
            tranche.max_days_overdue is not None
            and days_overdue > tranche.max_days_overdue
        ):
            continue
        return tranche
    return None


def _credit_officer(case: CollectionCase):
    app = getattr(case.loan, "application", None)
    if app is None:
        return None
    return getattr(app, "submitted_by", None) or getattr(app, "created_by", None)


def _assign_for_tranche(case: CollectionCase, tranche: CollectionTranche) -> list[str]:
    """Met à jour l'affectation selon le responsable de la tranche."""
    if tranche.owner_kind == CollectionTranche.OwnerKind.GESTIONNAIRE:
        officer = _credit_officer(case)
        if officer is not None and case.assigned_to_id != officer.pk:
            case.assigned_to = officer
            return ["assigned_to"]
        return []
    if case.assigned_to_id is not None:
        case.assigned_to = None
        return ["assigned_to"]
    return []


def apply_tranche_transfer(case: CollectionCase) -> CollectionCase:
    """
    Passe le dossier à la tranche correspondant au retard.

    Transfert uniquement vers le haut. À l'arrivée dans le service
    recouvrement ou le juridique, le dossier rejoint la file (non affecté).
    """
    if case.stage == CollectionCase.Stage.CLOSED:
        return case
    target = resolve_tranche(case.tenant_id, case.days_overdue)
    if target is None:
        return case
    current = case.tranche
    if current is not None and current.position >= target.position:
        return case
    target_stage = OWNER_KIND_STAGE.get(target.owner_kind)
    current_rank = STAGE_RANK.get(case.stage, -1)
    target_rank = STAGE_RANK.get(target_stage, -1)
    if current is None and current_rank > target_rank:
        return case

    update_fields = ["tranche"]
    case.tranche = target
    update_fields.extend(_assign_for_tranche(case, target))
    case.save(update_fields=update_fields)

    reason = (
        f"Transfert automatique — {target.name} "
        f"({case.days_overdue} j de retard)"
    )
    if target_stage and case.stage != target_stage:
        case = change_case_stage(
            case,
            target_stage,
            automatic=True,
            reason=reason,
        )
    else:
        CollectionStageHistory.objects.create(
            tenant_id=case.tenant_id,
            case=case,
            from_stage=case.stage or "",
            to_stage=case.stage or CollectionCase.Stage.AMICABLE,
            reason=reason,
            automatic=True,
        )
    try:
        from apps.notifications.services import notify_collection_tranche_transfer

        notify_collection_tranche_transfer(
            case, from_tranche=current, to_tranche=target
        )
    except Exception:  # noqa: BLE001 — l'alerte ne doit pas bloquer le transfert
        logger.exception("Alerte transfert de tranche en échec")
    return case


def validate_tranche_specs(items: list[dict]) -> list[dict]:
    """Valide et normalise une liste de tranches (nombre et jours libres)."""
    from rest_framework.exceptions import ValidationError

    if not items:
        raise ValidationError(
            {"detail": "Définissez au moins une tranche de recouvrement."}
        )
    cleaned = []
    for raw in items:
        name = str(raw.get("name") or "").strip()
        if not name:
            raise ValidationError({"detail": "Chaque tranche doit avoir un libellé."})
        try:
            min_days = int(raw.get("min_days_overdue"))
        except (TypeError, ValueError):
            raise ValidationError(
                {"detail": "Le retard minimum doit être un nombre entier."}
            )
        if min_days < 1:
            raise ValidationError(
                {"detail": "Le retard minimum d'une tranche est d'au moins 1 jour."}
            )
        max_raw = raw.get("max_days_overdue")
        max_days = None if max_raw in (None, "", 0, "0") else int(max_raw)
        if max_days is not None and max_days < min_days:
            raise ValidationError(
                {
                    "detail": (
                        f"« {name} » : le plafond ({max_days} j) est inférieur "
                        f"au minimum ({min_days} j)."
                    )
                }
            )
        owner = str(raw.get("owner_kind") or CollectionTranche.OwnerKind.GESTIONNAIRE)
        if owner not in CollectionTranche.OwnerKind.values:
            raise ValidationError(
                {"detail": f"Responsable inconnu pour « {name} »."}
            )
        cleaned.append(
            {
                "name": name,
                "min_days_overdue": min_days,
                "max_days_overdue": max_days,
                "owner_kind": owner,
                "is_active": bool(raw.get("is_active", True)),
            }
        )
    cleaned.sort(key=lambda row: row["min_days_overdue"])
    for index, row in enumerate(cleaned):
        row["position"] = index + 1
        if index < len(cleaned) - 1:
            if row["max_days_overdue"] is None:
                raise ValidationError(
                    {
                        "detail": (
                            "Seule la dernière tranche peut être sans plafond "
                            "de jours."
                        )
                    }
                )
            nxt = cleaned[index + 1]["min_days_overdue"]
            if row["max_days_overdue"] + 1 != nxt:
                raise ValidationError(
                    {
                        "detail": (
                            "Les tranches doivent se succéder sans trou ni "
                            f"chevauchement ({row['max_days_overdue']} j puis "
                            f"{nxt} j)."
                        )
                    }
                )
    return cleaned


def replace_collection_tranches(*, tenant, items: list[dict]) -> list:
    """Remplace le paramétrage des tranches de la filiale."""
    specs = validate_tranche_specs(items)
    CollectionTranche.objects.filter(tenant=tenant).delete()
    created = [
        CollectionTranche.objects.create(tenant=tenant, **spec) for spec in specs
    ]
    open_cases = CollectionCase.objects.filter(tenant=tenant).exclude(
        stage=CollectionCase.Stage.CLOSED
    )
    for case in open_cases:
        target = resolve_tranche(case.tenant_id, case.days_overdue)
        if target is not None and case.tranche_id != target.id:
            case.tranche = target
            case.save(update_fields=["tranche"])
    return created


def loan_cbs_reference(loan: Loan) -> str:
    return (
        (getattr(loan, "core_banking_reference", None) or "").strip()
        or (getattr(loan, "cbs_demande_ref", None) or "").strip()
        or (getattr(loan, "cbs_contract_number", None) or "").strip()
        or (getattr(loan, "cbs_external_id", None) or "").strip()
    )


def fetch_cbs_overdue_for_loan(loan: Loan, as_of=None) -> dict:
    """Interroge le CBS (crd/situation) et calcule jours / montant de retard."""
    from apps.corebanking.services import CoreBankingError, get_loan_status

    if loan.cbs_disbursement_status == "LOCAL" and not loan_cbs_reference(loan):
        from apps.credits.local_statements import latest_statement, statement_status

        statement = latest_statement(loan, on_date=as_of or timezone.localdate())
        if statement is None:
            raise CoreBankingError("Situation locale inconnue à cette date. Rapprochez un relevé vérifié.")
        return statement_status(statement)

    ref = loan_cbs_reference(loan)
    if not ref:
        raise CoreBankingError(
            "Référence prêt CBS manquante : le retard ne peut pas être "
            "calculé depuis FinFlow."
        )
    app = getattr(loan, "application", None)
    client = getattr(app, "client", None) if app is not None else None
    status = get_loan_status(
        loan.tenant_id,
        ref,
        currency=app.currency,
        code_adherent=getattr(client, "cbs_client_id", None) or None,
        num_manuel=getattr(client, "cbs_account_number", None) or None,
        num_piece_identite=getattr(client, "national_id", None) or None,
    )
    if not status.get("overdue_status_known", True):
        raise CoreBankingError(
            "Le CBS n'a fourni ni échéancier exploitable ni indicateurs "
            "complets d'impayé ; le dossier de recouvrement n'a pas été modifié."
        )
    days = int(status.get("days_overdue") or 0)
    amount = Decimal(str(status.get("overdue_amount") or 0))
    return {
        "settled": bool(status.get("settled")) and days <= 0 and amount <= 0,
        "days_overdue": days,
        "overdue_amount": amount,
        "outstanding": status.get("outstanding"),
        "oldest_due": status.get("oldest_due"),
        "observation_source": status.get("observation_source"),
        "source_as_of": status.get("source_as_of"),
        "source_ref_confirmed": status.get("source_ref_confirmed"),
        "observed_at": status.get("observed_at"),
        "log_id": status.get("log_id"),
        "currency": status.get("currency"),
        "schedule": status.get("schedule"),
        "confirmed_payments": status.get("confirmed_payments", []),
    }


def _normalize_cbs_overdue_payload(cbs_status: dict) -> tuple[bool, int, Decimal]:
    days = int(cbs_status.get("days_overdue") or 0)
    amount = Decimal(str(cbs_status.get("overdue_amount") or 0))
    balance = cbs_status.get("outstanding")
    settled = (
        cbs_status.get("settled") is True and days == 0 and amount == 0
        and (balance is None or Decimal(str(balance)) == 0)
    )
    return settled, max(days, 0), max(amount, Decimal("0"))


@transaction.atomic
def refresh_loan_overdue(loan: Loan, as_of=None, *, cbs_status=None):
    """
    Actualise les tranches et le PAR avec la situation bancaire du prêt
    ou l'arrêté de caisse rapproché pour un prêt en suivi local.
    """
    if loan.status in (Loan.Status.CBS_REVIEW, Loan.Status.DEFAULTED):
        return CollectionCase.objects.filter(loan=loan).first()
    as_of = as_of or date.today()
    from apps.corebanking.services import CoreBankingError
    try:
        if cbs_status is None:
            cbs_status = fetch_cbs_overdue_for_loan(loan, as_of=as_of)
        if cbs_status.get("currency") != loan.application.currency:
            raise CoreBankingError("La devise du solde est absente ou différente de celle du prêt.")
        if cbs_status.get("observation_source") == "CBS" and (
            cbs_status.get("source_as_of") != as_of.isoformat() or not cbs_status.get("source_ref_confirmed")
        ):
            raise CoreBankingError("Le prêt et la date de la situation doivent être confirmés par la banque.")
        if (cbs_status.get("overdue_status_known") is False or
                any(cbs_status.get(key) in (None, "") for key in ("days_overdue", "overdue_amount"))):
            raise CoreBankingError("Situation des impayés non confirmée par le CBS.")
    except CoreBankingError as exc:
        case = CollectionCase.objects.filter(loan=loan).first()
        if case:
            case.cbs_sync_error = str(exc)[:255]
            case.cbs_synced_at = timezone.now()
            case.save(update_fields=["cbs_sync_error", "cbs_synced_at"])
        return case

    # Un arrêté reçu pendant une radiation ne doit pas transformer le défaut en solde.
    loan.status = Loan.objects.select_for_update().values_list("status", flat=True).get(pk=loan.pk)
    if loan.status in (Loan.Status.CBS_REVIEW, Loan.Status.DEFAULTED):
        return CollectionCase.objects.filter(loan=loan).first()
    settled, days_overdue, overdue_amount = _normalize_cbs_overdue_payload(
        cbs_status
    )
    from apps.reporting.performance import record_observation
    existing = CollectionCase.objects.filter(loan=loan).first()
    if existing and cbs_status.get("observation_source") == "CBS" and cbs_status.get("log_id"):
        try:
            with transaction.atomic():
                for movement in cbs_status.get("confirmed_payments") or []:
                    _allocate_promise_payment(loan, "CBS", movement["reference"], movement["amount"],
                                              movement["date"], str(cbs_status["log_id"]))
        except ValueError as exc:
            existing.cbs_sync_error = str(exc)[:255]
            existing.cbs_synced_at = timezone.now()
            existing.save(update_fields=["cbs_sync_error", "cbs_synced_at"])
            return existing

    record_observation(loan, cbs_status)
    if settled or (days_overdue <= 0 and overdue_amount <= 0):
        case = existing
        if case:
            case.days_overdue = 0
            case.overdue_amount = 0
            case.par_class = CollectionCase.ParClass.HEALTHY
            case.cbs_synced_at = timezone.now()
            case.cbs_sync_error = ""
            case.save(
                update_fields=[
                    "days_overdue",
                    "overdue_amount",
                    "par_class",
                    "cbs_synced_at",
                    "cbs_sync_error",
                ]
            )
            source = cbs_status.get("observation_source")
            if (settled and loan.status == Loan.Status.ACTIVE and source in {"CBS", "LOCAL_STATEMENT"}
                    and cbs_status.get("outstanding") is not None and (source != "CBS" or cbs_status.get("log_id"))):
                case.settled_on = as_of
                case.settlement_source = source
                case.save(update_fields=["settled_on", "settlement_source"])
            if case.stage != CollectionCase.Stage.CLOSED:
                reasons = {
                    "CBS": ("Soldé au CBS", "Impayés régularisés au CBS"),
                    "LOCAL_STATEMENT": ("Prêt soldé sur arrêté local rapproché", "Impayés régularisés sur arrêté local rapproché"),
                }
                reason = reasons.get(source, ("Solde déclaré", "Impayés régularisés"))[0 if settled else 1]
                change_case_stage(case, CollectionCase.Stage.CLOSED, automatic=True, reason=reason)
        if settled and loan.status == Loan.Status.ACTIVE:
            loan.status = Loan.Status.CLOSED
            loan.save(update_fields=["status"])
        return CollectionCase.objects.filter(loan=loan).first()

    case, created = CollectionCase.objects.get_or_create(
        loan=loan, defaults={"tenant_id": loan.tenant_id}
    )
    case.days_overdue = max(days_overdue, 0)
    case.overdue_amount = max(overdue_amount, 0)
    case.par_class = classify_par(case.days_overdue)
    case.cbs_synced_at = timezone.now()
    case.cbs_sync_error = ""
    case.save(
        update_fields=[
            "days_overdue",
            "overdue_amount",
            "par_class",
            "cbs_synced_at",
            "cbs_sync_error",
        ]
    )
    if created:
        case.stage_changed_at = timezone.now()
        update_fields = ["stage_changed_at"]
        app = getattr(loan, "application", None)
        agent = None
        if app is not None:
            agent = getattr(app, "submitted_by", None) or getattr(
                app, "created_by", None
            )
        if agent is not None and case.assigned_to_id is None:
            case.assigned_to = agent
            update_fields.append("assigned_to")
        case.save(update_fields=update_fields)
        LoanRestructure.objects.filter(loan=loan, case__isnull=True).update(
            case=case
        )
        CollectionStageHistory.objects.create(
            tenant_id=case.tenant_id,
            case=case,
            from_stage="",
            to_stage=CollectionCase.Stage.AMICABLE,
            reason="Nouveau retard",
            automatic=True,
        )
        if not case.next_action_date:
            set_next_action(
                case,
                action_date=as_of,
                action_type=CollectionActionType.CALL,
                note="Premier contact",
            )
    elif case.stage == CollectionCase.Stage.CLOSED:
        change_case_stage(
            case,
            CollectionCase.Stage.AMICABLE,
            automatic=True,
            reason="Réouverture",
        )
        case.refresh_from_db()
        if not case.next_action_date:
            set_next_action(
                case,
                action_date=as_of,
                action_type=CollectionActionType.CALL,
                note="Réouverture — reprise de contact",
            )

    return apply_escalation_rules(case)


@transaction.atomic
def apply_repayment_to_schedule(repayment: Repayment, *, as_of=None, cbs_status=None):
    """Alloue un encaissement sur les échéances (FIFO) puis relit le retard CBS."""
    if repayment.loan.status == Loan.Status.CBS_REVIEW:
        raise ValueError("Le décaissement doit être rapproché avant tout encaissement.")
    as_of = as_of or repayment.payment_date or date.today()
    if repayment.amount > 0:
        allocate_to_installments(repayment)
        allocate_confirmed_repayment(repayment)
    return refresh_loan_overdue(repayment.loan, as_of=as_of, cbs_status=cbs_status)


def allocate_to_installments(repayment):
    """Imputer dans l'ordre du calendrier sous la transaction de l'appelant."""
    remaining = Decimal(repayment.amount)
    installments = (
        repayment.loan.installments.exclude(status=Installment.Status.PAID)
        .order_by("due_date", "number")
        .select_for_update()
    )

    for inst in installments:
        if remaining <= 0:
            break
        balance = Decimal(inst.total_due) - Decimal(inst.amount_paid)
        if balance <= 0:
            inst.status = Installment.Status.PAID
            inst.amount_paid = inst.total_due
            inst.save(update_fields=["status", "amount_paid"])
            continue
        pay = min(remaining, balance)
        inst.amount_paid = Decimal(inst.amount_paid) + pay
        remaining -= pay
        if inst.amount_paid >= inst.total_due:
            inst.amount_paid = inst.total_due
            inst.status = Installment.Status.PAID
        else:
            inst.status = Installment.Status.PARTIAL
        inst.save(update_fields=["status", "amount_paid"])

    return remaining


@transaction.atomic
def _allocate_promise_payment(loan, source, reference, amount, payment_date, evidence_reference):
    case = CollectionCase.objects.select_for_update().filter(loan=loan).first()
    if not case:
        return
    movement, created = ConfirmedPromisePayment.objects.get_or_create(
        tenant_id=loan.tenant_id, loan=loan, source=source, reference=reference,
        defaults={"amount": amount, "payment_date": payment_date, "evidence_reference": evidence_reference},
    )
    if not created:
        if movement.amount != amount or movement.payment_date != payment_date:
            raise ValueError("Le mouvement de règlement a changé. Un rapprochement est nécessaire.")
        return
    promises = case.promises.select_for_update().filter(
        status__in=[PaymentPromise.Status.PENDING, PaymentPromise.Status.REVIEW, PaymentPromise.Status.BROKEN],
        created_at__date__lte=payment_date, promised_date__gte=payment_date,
    ).order_by("promised_date", "created_at", "pk")
    remaining = amount
    for promise in promises:
        allocated = sum(promise.allocations.values_list("amount", flat=True), Decimal(0))
        applied = min(promise.amount - allocated, remaining)
        if applied <= 0:
            continue
        PromiseAllocation.objects.create(tenant_id=loan.tenant_id, promise=promise, payment=movement, amount=applied)
        if allocated + applied == promise.amount:
            promise.status = PaymentPromise.Status.KEPT
            promise.save(update_fields=["status"])
        remaining -= applied
        if remaining == 0:
            break


def allocate_confirmed_repayment(repayment):
    _allocate_promise_payment(repayment.loan, "LOCAL", str(repayment.pk), repayment.amount,
                              repayment.payment_date, repayment.reference or str(repayment.pk))


@transaction.atomic
def refresh_broken_promises(as_of=None, *, tenant_id=None) -> int:
    """Demande le rapprochement des promesses échues dont le paiement reste incomplet.

    Planifie une reprise de contact si aucune prochaine action future n'existe.
    """
    as_of = as_of or timezone.localdate()
    # all_tenants : appelé depuis Celery hors ContextVar tenant.
    qs = (
        PaymentPromise.all_tenants.filter(
            status=PaymentPromise.Status.PENDING,
            promised_date__lt=as_of,
        )
        .exclude(case__loan__status=Loan.Status.CBS_REVIEW)
        .select_related("case")
        .order_by("promised_date")
    )
    if tenant_id is not None:
        qs = qs.filter(tenant_id=tenant_id)
    count = 0
    for pk, case_id in qs.values_list("pk", "case_id"):
        case = CollectionCase.all_tenants.select_for_update().get(pk=case_id)
        changed = PaymentPromise.all_tenants.filter(pk=pk, status=PaymentPromise.Status.PENDING).update(
            status=PaymentPromise.Status.REVIEW, updated_at=timezone.now(),
        )
        if not changed:
            continue
        count += 1
        if case.stage == CollectionCase.Stage.CLOSED or (case.next_action_date and case.next_action_date >= as_of):
            continue
        set_next_action(
            case,
            action_date=as_of,
            action_type=CollectionActionType.CALL,
            note="Vérifier les règlements de la promesse échue",
        )
    return count


def record_repayment(
    *,
    loan: Loan,
    amount,
    payment_date=None,
    reference="",
    tenant_id=None,
    cbs_status=None,
    user=None,
) -> tuple[Repayment, CollectionCase | None]:
    """Legacy tests only — les encaissements opérationnels passent par le CBS."""
    amount = Decimal(str(amount))
    if amount <= 0:
        raise ValueError("Le montant de l'encaissement doit être positif.")
    payment_date = payment_date or date.today()
    extra = {}
    if user is not None:
        extra["created_by"] = user
        extra["updated_by"] = user
    repayment = Repayment.objects.create(
        tenant_id=tenant_id or loan.tenant_id,
        loan=loan,
        amount=amount,
        payment_date=payment_date,
        reference=reference or "",
        **extra,
    )
    case = apply_repayment_to_schedule(
        repayment, as_of=payment_date, cbs_status=cbs_status
    )
    return repayment, case


def set_next_action(
    case: CollectionCase,
    *,
    action_date=None,
    action_type: str = "",
    note: str = "",
) -> CollectionCase:
    case.next_action_date = action_date
    case.next_action_type = action_type or ""
    case.next_action_note = note or ""
    case.save(
        update_fields=["next_action_date", "next_action_type", "next_action_note"]
    )
    return case


def agent_dashboard(*, user, tenant_id=None, scope: str = "mine") -> dict:
    """Indicateurs portefeuille agent (`mine`) ou filiale / équipe (`team`)."""
    from .access import mine_collection_cases, scoped_collection_cases

    today = timezone.localdate()
    month_start = today.replace(day=1)
    visible = CollectionCase.objects.exclude(loan__status=Loan.Status.CBS_REVIEW)
    if tenant_id:
        visible = visible.filter(tenant_id=tenant_id)
    if user:
        visible = scoped_collection_cases(visible, user)
    scope = (scope or "mine").lower()
    if scope != "team":
        scope = "mine"
        visible = mine_collection_cases(visible, user)
    portfolio_qs = visible.exclude(stage=CollectionCase.Stage.CLOSED)

    followups = portfolio_qs.filter(
        next_action_date__isnull=False,
        next_action_date__lte=today,
    ).count()
    pending_promises = PaymentPromise.objects.filter(
        case__in=portfolio_qs,
        status=PaymentPromise.Status.PENDING,
    ).count()
    broken_promises = PaymentPromise.objects.filter(
        case__in=portfolio_qs,
        status=PaymentPromise.Status.BROKEN,
        promised_date__gte=today - timedelta(days=30),
    ).count()

    month = (month_start, today)
    closed_cases_this_month = visible.filter(
        Q(stage_history__to_stage=CollectionCase.Stage.CLOSED, stage_history__created_at__date__range=month) |
        Q(stage=CollectionCase.Stage.CLOSED, stage_changed_at__date__range=month)
    ).distinct().count()
    from .models import CollectionFinancialPosting
    booked_losses_this_month = CollectionFinancialPosting.objects.filter(
        write_off__case__in=visible, kind=CollectionFinancialPosting.Kind.LOSS, value_date__range=month,
    ).count()
    settlements = visible.filter(loan__status=Loan.Status.CLOSED, settled_on__range=month)
    settled_this_month = settlements.aggregate(
        cbs=Count("pk", filter=Q(settlement_source="CBS")),
        local=Count("pk", filter=Q(settlement_source="LOCAL_STATEMENT")),
    )

    by_par = {
        row["par_class"]: row["n"]
        for row in portfolio_qs.values("par_class").annotate(n=Count("id"))
    }
    by_stage = {
        row["stage"]: row["n"]
        for row in portfolio_qs.values("stage").annotate(n=Count("id"))
    }

    due_cases = list(
        portfolio_qs.filter(next_action_date__isnull=False)
        .order_by("next_action_date")
        .select_related(
            "loan__application__client",
            "loan__application",
            "assigned_to",
        )[:10]
    )
    due_followups = []
    for c in due_cases:
        app = _loan_application(c)
        client = getattr(app, "client", None) if app else None
        due_followups.append({
            "id": str(c.id),
            "application_reference": (app.reference or "") if app else "",
            "client_name": client.display_name if client else "—",
            "next_action_date": c.next_action_date.isoformat() if c.next_action_date else None,
            "next_action_type": c.next_action_type,
            "next_action_note": c.next_action_note,
            "days_overdue": c.days_overdue,
            "overdue_amount": str(c.overdue_amount),
            "currency": app.currency if app else "",
            "par_class": c.par_class,
            "stage": c.stage,
            "assigned_to_name": (
                (c.assigned_to.get_full_name() or c.assigned_to.username)
                if c.assigned_to_id
                else None
            ),
        })

    unassigned_open = (
        portfolio_qs.filter(assigned_to__isnull=True).count()
        if scope == "team"
        else 0
    )

    return {
        "scope": scope,
        "assigned_open": portfolio_qs.count(),
        "unassigned_open": unassigned_open,
        "followups_due": followups,
        "pending_promises": pending_promises,
        "broken_promises_30d": broken_promises,
        "repayments_this_month_count": 0,
        "repayments_this_month_amount": "0",
        "settled_this_month": settled_this_month["cbs"],
        "locally_settled_this_month": settled_this_month["local"],
        "closed_cases_this_month": closed_cases_this_month,
        "booked_losses_this_month": booked_losses_this_month,
        "by_par_class": by_par,
        "by_stage": by_stage,
        "due_followups": due_followups,
        "as_of": today.isoformat(),
    }


def outstanding_principal(loan: Loan) -> Decimal:
    """Capital restant dû approximé (intérêt / épargne d'abord sur les paiements partiels)."""
    total = Decimal("0")
    for inst in loan.installments.exclude(status=Installment.Status.PAID):
        interest_and_savings = Decimal(inst.interest_due) + Decimal(inst.savings_due)
        principal_paid = max(
            Decimal("0"), Decimal(inst.amount_paid) - interest_and_savings
        )
        principal_left = max(
            Decimal("0"), Decimal(inst.principal_due) - principal_paid
        )
        total += principal_left
    return total


def estimated_on_book_principal(loan: Loan):
    if loan.status == Loan.Status.CLOSED:
        return Decimal(0)
    if loan.status == Loan.Status.DEFAULTED:
        return Decimal(0) if loan.write_offs.filter(status=WriteOff.Status.BOOKED).exists() else None
    if loan.status != Loan.Status.ACTIVE or not loan.installments.exists():
        return None
    return outstanding_principal(loan)


CBS_RESTRUCTURE_NOTE = "Après approbation, rapprochez l’avenant exécuté et l’écriture du CBS ou du grand livre."


def _json_schedule_preview(schedule, outstanding, new_rate, new_duration):
    rows = []
    for row in schedule:
        due = row["due_date"]
        rows.append({
            "number": row["number"],
            "due_date": due.isoformat() if hasattr(due, "isoformat") else str(due),
            "principal": str(row["principal"]),
            "interest": str(row["interest"]),
            "institution_due": str(row["institution_due"]),
            "savings": str(row.get("savings") or 0),
            "total": str(row["total"]),
            "balance": str(row.get("balance") or 0),
        })
    total = sum((Decimal(r["total"]) for r in rows), Decimal("0"))
    return {
        "outstanding_principal": str(outstanding),
        "new_duration_months": int(new_duration),
        "new_rate": str(new_rate),
        "rows": rows,
        "count": len(rows),
        "first_due_date": rows[0]["due_date"] if rows else None,
        "last_due_date": rows[-1]["due_date"] if rows else None,
        "total_repayment": str(total),
        "cbs_note": CBS_RESTRUCTURE_NOTE,
    }


def validate_proposed_restructure(record: LoanRestructure) -> None:
    from apps.credits.simulation import validate_setup_rows

    rows = (record.proposed_schedule or {}).get("rows") or []
    try:
        # Les propositions antérieures omettaient le sous-total dû à l’institution.
        normalized = [
            row if "institution_due" in row else {
                **row, "institution_due": Decimal(row["principal"]) + Decimal(row["interest"]),
            } for row in rows
        ]
        validate_setup_rows(record.outstanding_principal, record.effective_date, normalized)
    except (KeyError, TypeError, InvalidOperation, ValueError) as exc:
        raise ValueError(f"Échéancier de restructuration invalide. Reprenez la proposition. {exc}") from exc


def build_restructure_preview(
    loan: Loan,
    *,
    new_duration_months: int,
    new_rate=None,
    first_due_date=None,
    effective_date=None,
) -> dict:
    """Calcule l'échéancier proposé sans enregistrer ni muter le prêt."""
    from apps.credits.models import RepaymentMechanism
    from apps.credits.services import compute_amortization_schedule

    if loan.status != Loan.Status.ACTIVE:
        raise ValueError("Seuls les prêts actifs peuvent être restructurés.")
    new_duration_months = int(new_duration_months)
    if not 1 <= new_duration_months <= 360:
        raise ValueError("La durée doit être comprise entre 1 et 360 mois.")

    evidence = financial_principal_evidence(loan)
    outstanding = Decimal(evidence["principal"])

    effective_date = effective_date or timezone.localdate()
    if effective_date < max(loan.disbursed_at, date.fromisoformat(evidence["as_of"])):
        raise ValueError("La date d’effet doit suivre ou coïncider avec la situation de capital utilisée.")
    from apps.credits.services import _add_periods, _next_business_day
    from apps.credits.simulation import conventions_for_application, validate_setup_rows
    conventions = conventions_for_application(loan.application)
    if first_due_date is None:
        first_due_date = _add_periods(effective_date, loan.application.periodicity or "MONTHLY", 1)
        if conventions["engine"] == "LEGACY":
            first_due_date = _next_business_day(first_due_date)
    if first_due_date <= effective_date:
        raise ValueError("La première échéance doit suivre la date d’effet.")
    previous_rate = Decimal(loan.interest_rate)
    new_rate = Decimal(str(new_rate if new_rate is not None else previous_rate))
    if not new_rate.is_finite() or new_rate < 0:
        raise ValueError("Le taux de restructuration doit être positif ou nul.")

    app = loan.application
    mechanism = getattr(app, "repayment_mechanism", None) or RepaymentMechanism.DEGRESSIVE
    periodicity = getattr(app, "periodicity", None) or "MONTHLY"

    schedule = compute_amortization_schedule(
        principal=outstanding,
        annual_rate=new_rate,
        duration_months=new_duration_months,
        periodicity=periodicity,
        start_date=effective_date,
        first_due_date=first_due_date,
        savings_rate=loan.mandatory_savings_rate or 0,
        mechanism=mechanism, tenant_id=loan.tenant_id, conventions=conventions,
    )
    validate_setup_rows(outstanding, effective_date, schedule)

    preview = _json_schedule_preview(
        schedule, outstanding, new_rate, new_duration_months
    )
    preview["balance_evidence"] = evidence
    preview["conventions"] = conventions
    preview["currency"] = loan.application.currency
    preview["previous_duration_months"] = loan.duration_months
    preview["previous_rate"] = str(previous_rate)
    preview["effective_date"] = effective_date.isoformat()
    preview["nominal_schedule_anchor"] = first_due_date.isoformat()
    return preview


def schedule_evidence(loan):
    fields = ("number", "due_date", "principal_due", "interest_due", "savings_due", "total_due", "amount_paid", "status")
    return [{key: str(value) for key, value in row.items()}
            for row in loan.installments.order_by("number").values(*fields)]


def _assert_no_pending_financial(loan: Loan) -> None:
    if loan.status == Loan.Status.CBS_REVIEW:
        raise ValueError("Le décaissement doit être rapproché avant une opération financière.")
    require_loan_financial_ops(loan)
    if LoanRestructure.objects.filter(
        loan=loan, status__in=[LoanRestructure.Status.PENDING, LoanRestructure.Status.APPROVED]
    ).exists():
        raise ValueError("Une demande de restructuration est déjà en attente.")
    if WriteOff.objects.filter(loan=loan, status__in=[WriteOff.Status.PENDING, WriteOff.Status.AUTHORIZED]).exists():
        raise ValueError("Une demande de passage en perte est déjà en attente.")


def _require_other_decider(record, user) -> None:
    from rest_framework.exceptions import PermissionDenied

    initiator_id = getattr(record, "requested_by_id", None)
    if initiator_id and user and getattr(user, "pk", None) == initiator_id:
        raise PermissionDenied(
            "Vous ne pouvez pas statuer sur votre propre demande."
        )


def _log_restructure_action(case, *, result: str, comment: str, action_date) -> None:
    if case is None:
        return
    CollectionAction.objects.create(
        tenant_id=case.tenant_id,
        case=case,
        action_type=CollectionActionType.LETTER,
        action_date=action_date,
        result=result,
        comment=comment,
    )


@transaction.atomic
def propose_restructure(
    loan: Loan,
    *,
    new_duration_months: int,
    new_rate=None,
    first_due_date=None,
    effective_date=None,
    reason: str = "",
    origin: str = LoanRestructure.Origin.COLLECTION,
    request_kind: str = LoanRestructure.RequestKind.INTERNAL,
    case=None,
    user=None,
) -> LoanRestructure:
    """Enregistre une demande d'analyse. N'altère pas l'échéancier FinFlow."""
    loan = (
        Loan.objects.select_for_update(of=("self",))
        .select_related("application", "collection_case")
        .get(pk=loan.pk)
    )
    reason = (reason or "").strip()
    if not reason:
        raise ValueError("Le motif de la demande est obligatoire.")

    if case is None:
        live = getattr(loan, "collection_case", None)
        if live is not None and live.stage != CollectionCase.Stage.CLOSED:
            case = live
    elif case.loan_id != loan.pk or case.tenant_id != loan.tenant_id:
        raise ValueError("Le dossier de recouvrement doit correspondre au prêt et à sa filiale.")
    elif case.stage == CollectionCase.Stage.CLOSED:
        raise ValueError("Le dossier de recouvrement est clôturé.")

    _assert_no_pending_financial(loan)
    preview = build_restructure_preview(
        loan,
        new_duration_months=new_duration_months,
        new_rate=new_rate,
        first_due_date=first_due_date,
        effective_date=effective_date,
    )
    preview["previous_installments"] = schedule_evidence(loan)
    effective = date.fromisoformat(preview["effective_date"])
    first_due = date.fromisoformat(preview["first_due_date"])

    record = LoanRestructure.objects.create(
        tenant_id=loan.tenant_id,
        case=case,
        loan=loan,
        origin=origin or LoanRestructure.Origin.COLLECTION,
        request_kind=request_kind or LoanRestructure.RequestKind.INTERNAL,
        effective_date=effective,
        first_due_date=first_due,
        previous_duration_months=loan.duration_months,
        new_duration_months=int(new_duration_months),
        previous_rate=Decimal(loan.interest_rate),
        new_rate=Decimal(preview["new_rate"]),
        outstanding_principal=Decimal(preview["outstanding_principal"]),
        proposed_schedule=preview,
        reason=reason,
        status=LoanRestructure.Status.PENDING,
        requested_by=user if user and getattr(user, "is_authenticated", False) else None,
    )
    kind_label = (
        "demande client"
        if record.request_kind == LoanRestructure.RequestKind.CLIENT
        else "initiative interne"
    )
    _log_restructure_action(
        case,
        result="Demande de restructuration",
        comment=(
            f"{kind_label} — capital {record.outstanding_principal} — "
            f"durée {record.new_duration_months} mois — taux {record.new_rate}% "
            f"— {reason}. {CBS_RESTRUCTURE_NOTE}"
        ),
        action_date=effective,
    )
    return record


@transaction.atomic
def approve_restructure(record: LoanRestructure, *, user=None, comment: str = "") -> LoanRestructure:
    """Valide l'analyse. N'injecte rien au CBS et ne rebuild pas l'échéancier."""
    Loan.objects.select_for_update().get(pk=record.loan_id)
    record = (
        LoanRestructure.objects.select_for_update(of=("self",))
        .select_related("loan", "case")
        .get(pk=record.pk)
    )
    if record.status != LoanRestructure.Status.PENDING:
        raise ValueError("Cette demande n'est plus en attente.")
    require_loan_financial_ops(record.loan)
    _require_other_decider(record, user)
    validate_proposed_restructure(record)
    if not record.requested_by_id or not user or not user.is_authenticated or not user.is_active:
        raise ValueError("La demande et son visa nécessitent deux utilisateurs identifiés.")
    evidence = financial_principal_evidence(record.loan)
    original = (record.proposed_schedule or {}).get("balance_evidence") or {}
    if (record.outstanding_principal != Decimal(evidence["principal"]) or
            any(original.get(key) != evidence[key] for key in ("currency", "source")) or
            (evidence["source"] == "CBS" and original.get("reference") != evidence["reference"])):
        raise ValueError("La base du réaménagement a changé ou manque. Reprenez la proposition sur un arrêté vérifié.")
    record.proposed_schedule = {**record.proposed_schedule, "approved_evidence": evidence}
    record.status = LoanRestructure.Status.APPROVED
    record.applied_by = user if user and getattr(user, "is_authenticated", False) else None
    record.decided_at = timezone.now()
    record.decision_comment = (comment or "").strip()
    record.save(
        update_fields=["status", "applied_by", "decided_at", "decision_comment", "proposed_schedule"]
    )
    _log_restructure_action(
        record.case,
        result="Restructuration approuvée",
        comment=(
            f"Décision interne. {CBS_RESTRUCTURE_NOTE}"
            + (f" — {record.decision_comment}" if record.decision_comment else "")
        ),
        action_date=timezone.localdate(),
    )
    return record


@transaction.atomic
def reject_restructure(record: LoanRestructure, *, user=None, comment: str = "") -> LoanRestructure:
    record = LoanRestructure.objects.select_for_update(of=("self",)).select_related("case").get(
        pk=record.pk
    )
    if record.status != LoanRestructure.Status.PENDING:
        raise ValueError("Cette demande n'est plus en attente.")
    _require_other_decider(record, user)
    comment = (comment or "").strip()
    if not comment:
        raise ValueError("Le motif du rejet est obligatoire.")
    record.status = LoanRestructure.Status.REJECTED
    record.applied_by = user if user and getattr(user, "is_authenticated", False) else None
    record.decided_at = timezone.now()
    record.decision_comment = comment
    record.save(
        update_fields=["status", "applied_by", "decided_at", "decision_comment"]
    )
    _log_restructure_action(
        record.case,
        result="Restructuration rejetée",
        comment=comment,
        action_date=timezone.localdate(),
    )
    return record


def withdraw_before_posting(record, *, user, reason):
    from rest_framework.exceptions import PermissionDenied
    if not user or not user.is_active or not user.has_perm(f"collections.change_{record._meta.model_name}"):
        raise PermissionDenied("Le retrait d’une décision autorisée nécessite une habilitation de décision.")
    _require_other_decider(record, user)
    if not (reason or "").strip():
        raise ValueError("Indiquez le motif de retrait après vérification de la non-exécution.")
    field = "proposed_schedule" if isinstance(record, LoanRestructure) else "balance_evidence"
    detail = {"reason": reason.strip(), "by": str(user.pk), "at": timezone.now().isoformat()}
    setattr(record, field, {**(getattr(record, field) or {}), "withdrawal": detail})
    record.status = record.Status.CANCELLED
    record.save(update_fields=["status", field])
    return record


@transaction.atomic
def cancel_restructure(record: LoanRestructure, *, user=None, reason="") -> LoanRestructure:
    record = LoanRestructure.objects.select_for_update(of=("self",)).select_related("case").get(
        pk=record.pk
    )
    if record.status == LoanRestructure.Status.APPROVED:
        return withdraw_before_posting(record, user=user, reason=reason)
    if record.status != LoanRestructure.Status.PENDING:
        raise ValueError("Cette demande n'est plus en attente.")
    initiator_id = record.requested_by_id
    if (
        user
        and not getattr(user, "is_superuser", False)
        and initiator_id
        and user.pk != initiator_id
        and not user.has_perm("collections.change_loanrestructure")
    ):
        from rest_framework.exceptions import PermissionDenied

        raise PermissionDenied("Seul l'initiateur peut annuler cette demande.")
    record.status = LoanRestructure.Status.CANCELLED
    record.applied_by = user if user and getattr(user, "is_authenticated", False) else None
    record.decided_at = timezone.now()
    record.save(update_fields=["status", "applied_by", "decided_at"])
    _log_restructure_action(
        record.case,
        result="Restructuration annulée",
        comment="Demande retirée",
        action_date=timezone.localdate(),
    )
    return record


def apply_restructure(
    case: CollectionCase,
    *,
    new_duration_months: int,
    new_rate=None,
    first_due_date=None,
    effective_date=None,
    reason: str = "",
    user=None,
) -> LoanRestructure:
    """Compat : enregistre une demande depuis un dossier de recouvrement."""
    return propose_restructure(
        case.loan,
        new_duration_months=new_duration_months,
        new_rate=new_rate,
        first_due_date=first_due_date,
        effective_date=effective_date,
        reason=reason or "Restructuration",
        origin=LoanRestructure.Origin.COLLECTION,
        request_kind=LoanRestructure.RequestKind.INTERNAL,
        case=case,
        user=user,
    )


def financial_principal_evidence(loan):
    from apps.corebanking.services import CoreBankingError, loan_balance_evidence
    if loan.status != Loan.Status.ACTIVE:
        raise ValueError("Seul un prêt actif peut faire l’objet de cette décision financière.")
    if loan.cbs_disbursement_status == "LOCAL" and not loan_cbs_reference(loan):
        from apps.credits.local_statements import latest_statement
        statement = latest_statement(loan, on_date=timezone.localdate())
        if not statement or statement.as_of != timezone.localdate() or statement.currency != loan.application.currency:
            raise ValueError("Rapprochez le capital du prêt avec un arrêté local du jour dans la devise du dossier.")
        doc = statement.evidence
        if (doc.is_deleted or doc.verification_status != "VERIFIED" or not doc.file
                or (doc.expiry_date and doc.expiry_date < timezone.localdate())
                or not doc.sha256 or doc.sha256 != statement.evidence_sha256 or doc.version != statement.evidence_version):
            raise ValueError("La pièce de l’arrêté local doit correspondre à sa version vérifiée.")
        evidence = {"source": "LOCAL", "observation": str(statement.pk), "reference": statement.reference,
                    "principal": str(statement.principal_balance), "currency": statement.currency,
                    "as_of": statement.as_of.isoformat()}
    else:
        try:
            evidence = loan_balance_evidence(loan, loan_cbs_reference(loan))
        except CoreBankingError as exc:
            raise ValueError(str(exc)) from exc
    if Decimal(evidence["principal"]) <= 0:
        raise ValueError("Le capital restant dû doit être strictement positif.")
    return evidence


@transaction.atomic
def propose_write_off(
    case: CollectionCase,
    *,
    amount=None,
    write_off_date=None,
    reason: str = "",
    user=None,
) -> WriteOff:
    loan = Loan.objects.select_for_update().get(pk=case.loan_id)
    if loan.status == Loan.Status.CLOSED:
        raise ValueError("Le prêt est déjà soldé.")
    if loan.status == Loan.Status.DEFAULTED:
        raise ValueError("Le prêt est déjà passé en perte.")
    reason = (reason or "").strip()
    if not reason:
        raise ValueError("Le motif du passage en perte est obligatoire.")
    _assert_no_pending_financial(loan)

    write_off_date = write_off_date or timezone.localdate()
    evidence = financial_principal_evidence(loan)
    principal = Decimal(evidence["principal"])
    if amount is not None and Decimal(str(amount)) != principal:
        raise ValueError("Le passage en perte intégral doit porter sur la totalité du capital restant dû confirmé.")
    if write_off_date != timezone.localdate():
        raise ValueError("La date du passage en perte doit correspondre à l’arrêté du jour.")

    record = WriteOff.objects.create(
        tenant_id=case.tenant_id,
        case=case,
        loan=loan,
        amount=principal,
        balance_evidence={"requested": evidence},
        write_off_date=write_off_date,
        reason=reason,
        status=WriteOff.Status.PENDING,
        requested_by=user if user and getattr(user, "is_authenticated", False) else None,
    )
    CollectionAction.objects.create(
        tenant_id=case.tenant_id,
        case=case,
        action_type=CollectionActionType.LEGAL,
        action_date=write_off_date,
        result="Demande de passage en perte",
        comment=f"Montant {principal} — {reason}",
    )
    return record


@transaction.atomic
def approve_write_off(record: WriteOff, *, user=None, comment: str = "") -> WriteOff:
    Loan.objects.select_for_update().get(pk=record.loan_id)
    record = (
        WriteOff.objects.select_for_update()
        .select_related("loan", "case")
        .get(pk=record.pk)
    )
    if record.status != WriteOff.Status.PENDING:
        raise ValueError("Cette demande n'est plus en attente.")
    require_loan_financial_ops(record.loan)
    if not record.requested_by_id or not user or not user.is_active or not user.is_authenticated:
        from rest_framework.exceptions import PermissionDenied
        raise PermissionDenied("La demande et son approbation doivent identifier deux intervenants actifs distincts.")
    _require_other_decider(record, user)
    evidence = financial_principal_evidence(record.loan)
    original = (record.balance_evidence or {}).get("requested") or {}
    if (record.amount != Decimal(evidence["principal"]) or original.get("currency") != evidence["currency"]
            or original.get("source") != evidence["source"]
            or (evidence["source"] == "CBS" and original.get("reference") != evidence["reference"])):
        raise ValueError("Le capital confirmé ou sa source a changé. Une nouvelle demande est nécessaire.")
    record.balance_evidence = {**record.balance_evidence, "approved": evidence}
    record.write_off_date = timezone.localdate()
    record.status = WriteOff.Status.AUTHORIZED
    record.approved_by = user if user and getattr(user, "is_authenticated", False) else None
    record.decided_at = timezone.now()
    record.decision_comment = (comment or "").strip()
    record.save(
        update_fields=["status", "approved_by", "decided_at", "decision_comment", "balance_evidence", "write_off_date"]
    )
    return record


@transaction.atomic
def reject_write_off(record: WriteOff, *, user=None, comment: str = "") -> WriteOff:
    record = WriteOff.objects.select_for_update().select_related("case").get(pk=record.pk)
    if record.status != WriteOff.Status.PENDING:
        raise ValueError("Cette demande n'est plus en attente.")
    _require_other_decider(record, user)
    comment = (comment or "").strip()
    if not comment:
        raise ValueError("Le motif du rejet est obligatoire.")
    record.status = WriteOff.Status.REJECTED
    record.approved_by = user if user and getattr(user, "is_authenticated", False) else None
    record.decided_at = timezone.now()
    record.decision_comment = comment
    record.save(
        update_fields=["status", "approved_by", "decided_at", "decision_comment"]
    )
    CollectionAction.objects.create(
        tenant_id=record.case.tenant_id,
        case=record.case,
        action_type=CollectionActionType.LEGAL,
        action_date=timezone.localdate(),
        result="Passage en perte rejeté",
        comment=comment,
    )
    return record


@transaction.atomic
def cancel_write_off(record: WriteOff, *, user=None, reason="") -> WriteOff:
    record = WriteOff.objects.select_for_update().select_related("case").get(pk=record.pk)
    if record.status == WriteOff.Status.AUTHORIZED:
        return withdraw_before_posting(record, user=user, reason=reason)
    if record.status != WriteOff.Status.PENDING:
        raise ValueError("Cette demande n'est plus en attente.")
    initiator_id = record.requested_by_id
    if (
        user
        and not getattr(user, "is_superuser", False)
        and initiator_id
        and user.pk != initiator_id
        and not user.has_perm("collections.change_writeoff")
    ):
        from rest_framework.exceptions import PermissionDenied

        raise PermissionDenied("Seul l'initiateur peut annuler cette demande.")
    record.status = WriteOff.Status.CANCELLED
    record.approved_by = user if user and getattr(user, "is_authenticated", False) else None
    record.decided_at = timezone.now()
    record.save(update_fields=["status", "approved_by", "decided_at"])
    return record


def _execute_write_off(case: CollectionCase, loan: Loan, record: WriteOff, *, user=None) -> None:
    evidence = (record.balance_evidence or {}).get("approved") or {}
    if (record.status != WriteOff.Status.BOOKED or not record.approved_by_id
            or record.approved_by_id == record.requested_by_id or not record.requested_by_id
            or evidence.get("principal") is None or Decimal(evidence["principal"]) != record.amount
            or evidence.get("currency") != loan.application.currency):
        raise ValueError("Le passage en perte nécessite une décision distincte sur le capital total confirmé.")
    if loan.status == Loan.Status.CLOSED:
        raise ValueError("Le prêt est déjà soldé.")
    if loan.status == Loan.Status.DEFAULTED:
        raise ValueError("Le prêt est déjà passé en perte.")

    loan.status = Loan.Status.DEFAULTED
    loan.save(update_fields=["status"])

    case.next_action_date = None
    case.next_action_type = ""
    case.next_action_note = ""
    case.save(
        update_fields=[
            "next_action_date",
            "next_action_type",
            "next_action_note",
        ]
    )
    if case.stage != CollectionCase.Stage.CLOSED:
        change_case_stage(
            case,
            CollectionCase.Stage.CLOSED,
            user=user,
            reason=f"Passage en perte comptabilisé — {record.reason}".rstrip(" —")[:255],
            automatic=False,
        )

    CollectionAction.objects.create(
        tenant_id=case.tenant_id,
        case=case,
        action_type=CollectionActionType.LEGAL,
        action_date=record.write_off_date,
        result="Passage en perte",
        comment=f"Montant {record.amount} — {record.reason}".strip(" —"),
    )


@transaction.atomic
def write_off_case(
    case: CollectionCase,
    *,
    amount=None,
    write_off_date=None,
    reason: str = "",
    user=None,
) -> WriteOff:
    """Entrée historique : soumettre au circuit commun de second regard."""
    return propose_write_off(
        case, amount=amount, write_off_date=write_off_date,
        reason=reason or "Passage en perte", user=user,
    )


LITIGATION_SCALAR_FIELDS = (
    "title",
    "action_type",
    "court_name",
    "court_registry",
    "case_reference",
    "chamber",
    "lawyer",
    "bailiff",
    "mandate_start",
    "mandate_end",
    "mandate_fee",
    "mandate_notes",
    "claimed_principal",
    "claimed_interest",
    "claimed_penalties",
    "claimed_costs",
    "claimed_total",
    "notice_date",
    "filing_date",
    "service_date",
    "first_hearing_date",
    "hearing_date",
    "hearing_time",
    "hearing_location",
    "judgment_date",
    "judgment_outcome",
    "judgment_amount",
    "judgment_enforceable",
    "judgment_served_at",
    "status",
    "notes",
)

LITIGATION_FK_FIELDS = ("law_firm_id", "lawyer_party_id", "bailiff_party_id")


def _mark_case_litigation(case: CollectionCase) -> None:
    if case.stage not in (
        CollectionCase.Stage.LITIGATION,
        CollectionCase.Stage.CLOSED,
    ):
        change_case_stage(
            case,
            CollectionCase.Stage.LITIGATION,
            automatic=False,
            reason="Ouverture dossier contentieux",
        )


def _apply_litigation_data(lit: LitigationFile, data: dict) -> LitigationFile:
    updated = []
    for name in LITIGATION_SCALAR_FIELDS:
        if name in data:
            setattr(lit, name, data[name])
            updated.append(name)
    for name in ("law_firm", "lawyer_party", "bailiff_party"):
        if name in data:
            setattr(lit, name, data[name])
            updated.append(name)
        key = f"{name}_id"
        if key in data:
            setattr(lit, key, data[key])
            updated.append(key)
    # Total réclamé auto si non fourni
    if "claimed_total" not in data:
        parts = [
            lit.claimed_principal,
            lit.claimed_interest,
            lit.claimed_penalties,
            lit.claimed_costs,
        ]
        if any(p is not None for p in parts):
            total = sum((p or Decimal("0")) for p in parts)
            lit.claimed_total = total
            updated.append("claimed_total")
    if updated:
        lit.save(update_fields=list(dict.fromkeys(updated + ["updated_at"])))
    guarantee_ids = data.get("related_guarantee_ids")
    if guarantee_ids is not None:
        _assert_related_guarantees(lit.case, guarantee_ids)
        lit.related_guarantees.set(guarantee_ids)
    return lit


def _assert_related_guarantees(case, guarantee_ids):
    from apps.guarantees.models import Guarantee

    ids = list(guarantee_ids or [])
    if not ids:
        return
    app = getattr(getattr(case, "loan", None), "application", None)
    client_id = getattr(app, "client_id", None)
    qs = Guarantee.objects.filter(pk__in=ids)
    if client_id:
        qs = qs.filter(client_id=client_id)
    found = {str(pk) for pk in qs.values_list("id", flat=True)}
    wanted = {str(pk) for pk in ids}
    if wanted - found:
        raise ValueError(
            "Une garantie liée n'appartient pas au client du dossier."
        )


@transaction.atomic
def create_litigation(case: CollectionCase, *, data: dict) -> LitigationFile:
    """Crée une nouvelle procédure contentieuse sur le dossier."""
    lit = LitigationFile.objects.create(
        tenant_id=case.tenant_id,
        case=case,
        title=data.get("title") or "",
        status=data.get("status") or LitigationFile.Status.PRE_LITIGATION,
    )
    _apply_litigation_data(lit, data)
    _mark_case_litigation(case)
    return lit


@transaction.atomic
def upsert_litigation(
    case: CollectionCase,
    *,
    data: dict,
    litigation_id=None,
) -> LitigationFile:
    """
    Met à jour une procédure existante (id) ou la plus récente,
    sinon en crée une nouvelle.
    """
    lit = None
    if litigation_id:
        lit = LitigationFile.objects.filter(case=case, pk=litigation_id).first()
        if lit is None:
            raise ValueError("Dossier contentieux introuvable.")
    if lit is None:
        lit = (
            case.litigations.exclude(
                status__in=[
                    LitigationFile.Status.CLOSED,
                    LitigationFile.Status.ABANDONED,
                    LitigationFile.Status.SETTLED,
                ]
            )
            .order_by("-created_at")
            .first()
        )
    if lit is None:
        return create_litigation(case, data=data)
    _apply_litigation_data(lit, data)
    _mark_case_litigation(case)
    return lit


def ensure_litigation_document_categories(tenant) -> int:
    """Crée les catégories GED contentieux si absentes."""
    from apps.documents.category_seed import ensure_document_categories

    return ensure_document_categories(
        tenant,
        (
            ("LIT_ASSIGNATION", "Assignation / requête"),
            ("LIT_CONCLUSIONS", "Conclusions / mémoire"),
            ("LIT_JUDGMENT", "Jugement / ordonnance"),
            ("LIT_PV_HUISSIER", "PV huissier / saisie"),
            ("LIT_MISE_EN_DEMEURE", "Mise en demeure"),
            ("LIT_PIECE_ADVERSE", "Pièce adverse"),
            ("LIT_FACTURE", "Facture honoraires / frais"),
            ("LIT_OTHER", "Autre pièce contentieux"),
        ),
    )


def litigation_documents(litigation: LitigationFile):
    from django.contrib.contenttypes.models import ContentType

    from apps.documents.models import Document

    ct = ContentType.objects.get_for_model(LitigationFile)
    return Document.objects.filter(content_type=ct, object_id=litigation.id)


def upcoming_hearings(
    *, tenant_id=None, within_days: int = 30, limit: int = 50, user=None
):
    """Agenda des prochaines audiences (périmètre visible de l'utilisateur)."""
    today = timezone.localdate()
    until = today + timedelta(days=within_days)
    qs = (
        LitigationFile.objects.exclude(
            status__in=[
                LitigationFile.Status.CLOSED,
                LitigationFile.Status.ABANDONED,
            ]
        )
        .filter(hearing_date__isnull=False, hearing_date__gte=today, hearing_date__lte=until)
        .select_related(
            "case__loan__application__client",
            "law_firm",
            "lawyer_party",
        )
        .order_by("hearing_date")
    )
    if tenant_id:
        qs = qs.filter(tenant_id=tenant_id)
    if user is not None:
        from .access import scoped_collection_cases

        visible = scoped_collection_cases(CollectionCase.objects.all(), user)
        qs = qs.filter(case__in=visible)
    rows = []
    for lit in qs[:limit]:
        app = _loan_application(lit.case)
        client = getattr(app, "client", None) if app else None
        rows.append({
            "id": str(lit.id),
            "case_id": str(lit.case_id),
            "title": lit.title or lit.case_reference or "",
            "case_reference": lit.case_reference,
            "application_reference": (app.reference or "") if app else "",
            "client_name": client.display_name if client else "—",
            "hearing_date": lit.hearing_date.isoformat() if lit.hearing_date else None,
            "hearing_time": lit.hearing_time.isoformat() if lit.hearing_time else None,
            "hearing_location": lit.hearing_location,
            "court_name": lit.court_name,
            "status": lit.status,
            "law_firm_name": lit.law_firm.name if lit.law_firm_id else "",
        })
    return rows


def notify_upcoming_hearings(*, within_days: int = 7) -> dict:
    """
    Alerte e-mail interne (agents assignés) pour audiences à J-within_days.
    Utilise le SMTP filiale ; journalise en NotificationLog.
    """
    from apps.notifications.mail import send_email_for_tenant
    from apps.notifications.models import NotificationLog, TenantNotificationSettings

    today = timezone.localdate()
    target = today + timedelta(days=within_days)
    # all_tenants : tâche Celery hors ContextVar tenant.
    qs = (
        LitigationFile.all_tenants.filter(hearing_date=target)
        .exclude(
            status__in=[
                LitigationFile.Status.CLOSED,
                LitigationFile.Status.ABANDONED,
            ]
        )
        .select_related(
            "tenant",
            "case__assigned_to",
            "case__loan__application__client",
        )
    )
    sent = skipped = failed = 0
    from apps.common.tenancy import tenant_context
    from django.conf import settings

    for lit in qs.iterator():
        with tenant_context(lit.tenant_id):
            prefs = TenantNotificationSettings.for_tenant(lit.tenant)
            agent = lit.case.assigned_to
            email = (getattr(agent, "email", None) or "").strip()
            if not email or not prefs or not prefs.enabled:
                skipped += 1
                continue
            ref = lit.case_reference or lit.title or ""
            loan = getattr(lit.case, "loan", None)
            app = getattr(loan, "application", None) if loan else None
            client = getattr(app, "client", None) if app else None
            if app is not None and (app.reference or "").strip():
                ref = app.reference.strip()
            name = ""
            if client is not None:
                name = f"{(client.last_name or '').strip()} {(client.first_name or '').strip()}".strip()
                name = name or (getattr(client, "display_name", None) or "")
            when = lit.hearing_date.strftime("%d/%m/%Y") if lit.hearing_date else "date non précisée"
            if lit.hearing_time:
                when = f"{when} à {lit.hearing_time.strftime('%H:%M')}"
            court = (lit.court_name or "").strip() or "juridiction non précisée"
            place = (lit.hearing_location or "").strip() or "lieu non précisé"
            base = (getattr(settings, "FRONTEND_BASE_URL", None) or "").rstrip("/")
            link = (
                f"{base}/recouvrement/{lit.case_id}/contentieux/{lit.id}"
                if base
                else ""
            )
            who = f" — {name}" if name else ""
            tail = f" — {ref}" if ref else ""
            subject = f"[FIN_FLOW] Audience le {when}{who}{tail}"[:255]
            text = (
                f"Audience prévue le {when}.\n"
                f"Juridiction : {court}\n"
                f"Lieu : {place}\n"
                f"Dossier : {ref or '—'}\n"
                f"Client : {name or '—'}\n"
            )
            if link:
                text += f"\nOuvrir le dossier : {link}\n"
            from apps.notifications.email_brand import branded_shell
            from django.utils.html import escape

            html = branded_shell(
                lit.tenant,
                (
                    f"<p>Audience prévue le <strong>{escape(when)}</strong>.</p>"
                    f"<p>Juridiction : {escape(court)}<br/>Lieu : {escape(place)}</p>"
                    f"<p>Dossier : {escape(ref or '—')}<br/>Client : {escape(name or '—')}</p>"
                    + (
                        f'<p><a href="{escape(link)}">Ouvrir le dossier contentieux</a></p>'
                        if link
                        else ""
                    )
                ),
            )
            try:
                send_email_for_tenant(
                    tenant=lit.tenant,
                    subject=subject,
                    text_body=text,
                    html_body=html,
                    recipients=[email],
                    prefs=prefs,
                )
                status = NotificationLog.Status.SENT
                sent += 1
                err = ""
            except Exception as exc:  # noqa: BLE001
                status = NotificationLog.Status.FAILED
                failed += 1
                err = str(exc)
            NotificationLog.objects.create(
                tenant_id=lit.tenant_id,
                kind=NotificationLog.Kind.COLLECTION_REMINDER,
                status=status,
                subject=subject,
                recipients=[email],
                body_preview=text[:500],
                error_message=err,
            )
    return {"sent": sent, "skipped": skipped, "failed": failed, "as_of": target.isoformat()}


def _loan_application(case):
    loan = getattr(case, "loan", None)
    return getattr(loan, "application", None) if loan else None


def _collection_reminder_body(case: CollectionCase) -> tuple[str, str, str]:
    from django.utils.html import escape

    from apps.notifications.email_brand import branded_shell
    from apps.notifications.services import _format_money

    app = _loan_application(case)
    client = getattr(app, "client", None) if app else None
    name = client.display_name if client else "Client"
    ref = (app.reference or str(app.id)) if app else str(case.id)
    tenant = getattr(case, "tenant", None)
    filiale = (getattr(tenant, "name", None) or "votre établissement").strip()
    phone = (getattr(tenant, "phone", None) or "").strip()
    currency = app.currency
    amount_label = _format_money(case.overdue_amount, currency)
    days = case.days_overdue
    agency = getattr(app, "agency", None) if app else None
    agency_name = (getattr(agency, "name", None) or "").strip()
    contact = f"Pour régulariser, contactez {filiale}"
    if agency_name:
        contact += f", agence {agency_name}"
    if phone:
        contact += f", au {phone}"
    contact += "."
    subject = f"Relance de paiement — {filiale} — {amount_label} — dossier {ref}"[:255]
    text = (
        f"Bonjour {name},\n\n"
        f"{filiale} vous rappelle un impayé de {amount_label} "
        f"sur le dossier {ref} ({days} jour(s) de retard).\n"
        f"Merci de régulariser votre situation dans les meilleurs délais.\n"
        f"{contact}\n\n"
        f"Cordialement,\nLe service recouvrement\n{filiale}\n"
    )
    html = branded_shell(
        tenant,
        (
            f"<p>Bonjour {escape(name)},</p>"
            f"<p><strong>{escape(filiale)}</strong> vous rappelle un impayé de "
            f"<strong>{escape(amount_label)}</strong> sur le dossier "
            f"<strong>{escape(ref)}</strong> ({days} jour(s) de retard).</p>"
            f"<p>Merci de régulariser votre situation dans les meilleurs délais.</p>"
            f"<p>{escape(contact)}</p>"
            f"<p>Cordialement,<br/>Le service recouvrement<br/>{escape(filiale)}</p>"
        ),
    )
    return subject, text, html


def send_collection_reminder(
    case: CollectionCase,
    *,
    channel: str = "EMAIL",
    force: bool = False,
    user=None,
) -> dict:
    """
    Envoie un courriel ou prépare la remise du SMS au prestataire de la filiale.
    Crée une CollectionAction et un NotificationLog.
    """
    from apps.notifications.mail import send_email_for_tenant
    from apps.notifications.models import NotificationLog, TenantNotificationSettings

    channel = (channel or "EMAIL").upper()
    if case.loan.status == Loan.Status.CBS_REVIEW:
        return {"status": "SKIPPED", "channel": channel, "reason": "Décaissement en attente de rapprochement"}
    if case.stage == CollectionCase.Stage.CLOSED:
        return {"status": "SKIPPED", "channel": channel, "reason": "Dossier clôturé"}

    if case.loan.cbs_disbursement_status == "LOCAL" and not loan_cbs_reference(case.loan):
        from apps.credits.local_statements import latest_statement
        statement = latest_statement(case.loan, on_date=timezone.localdate())
        if not statement or statement.overdue_amount <= 0 or statement.overdue_amount != case.overdue_amount:
            return {"status": "SKIPPED", "channel": channel, "reason": "Impayé local à rapprocher sur un arrêté du jour"}

    today = timezone.localdate()
    if channel == "SMS":
        from apps.notifications.sms import queue_reminder
        day = case.next_action_date if case.next_action_type == "SMS" and case.next_action_date and case.next_action_date <= today else today
        return queue_reminder(case, day=day, user=user)
    tenant = case.tenant
    prefs = TenantNotificationSettings.for_tenant(tenant)
    client = getattr(case.loan.application, "client", None)
    subject, text, html = _collection_reminder_body(case)

    if channel == "EMAIL":
        if not force and (not prefs.enabled or not prefs.notify_collection_email):
            return {"status": "SKIPPED", "reason": "Relances e-mail désactivées"}
        email = (getattr(client, "email", None) or "").strip()
        if not email:
            log = NotificationLog.objects.create(
                tenant_id=case.tenant_id,
                kind=NotificationLog.Kind.COLLECTION_REMINDER,
                status=NotificationLog.Status.SKIPPED,
                subject=subject,
                recipients=[],
                body_preview=text[:500],
                error_message="Client sans e-mail",
            )
            return {"status": "SKIPPED", "reason": "Client sans e-mail", "log_id": str(log.id)}
        try:
            send_email_for_tenant(
                tenant=tenant,
                subject=subject,
                text_body=text,
                html_body=html,
                recipients=[email],
                prefs=prefs,
            )
            status = NotificationLog.Status.SENT
            error = ""
        except Exception as exc:  # noqa: BLE001
            status = NotificationLog.Status.FAILED
            error = str(exc)
        log = NotificationLog.objects.create(
            tenant_id=case.tenant_id,
            kind=NotificationLog.Kind.COLLECTION_REMINDER,
            status=status,
            subject=subject,
            recipients=[email],
            body_preview=text[:500],
            error_message=error,
        )
        if status == NotificationLog.Status.SENT:
            CollectionAction.objects.create(
                tenant_id=case.tenant_id,
                case=case,
                action_type=CollectionActionType.EMAIL,
                action_date=today,
                result="Relance automatique",
                comment=subject,
            )
        return {"status": status, "log_id": str(log.id), "channel": "EMAIL"}

    return {"status": "SKIPPED", "reason": f"Canal inconnu: {channel}"}


def send_due_collection_reminders(*, as_of=None) -> dict:
    """Relances auto pour les prochaines actions EMAIL/SMS dues."""
    as_of = as_of or timezone.localdate()
    # all_tenants : tâche Celery hors ContextVar tenant.
    qs = (
        CollectionCase.all_tenants.exclude(stage=CollectionCase.Stage.CLOSED)
        .exclude(loan__status=Loan.Status.CBS_REVIEW)
        .filter(
            next_action_date__isnull=False,
            next_action_date__lte=as_of,
            next_action_type__in=[
                CollectionActionType.EMAIL,
                CollectionActionType.SMS,
            ],
        )
        .select_related(
            "tenant",
            "loan__application__client",
        )
    )
    stats = {"email_sent": 0, "sms_prepared": 0, "skipped": 0, "failed": 0}
    from apps.common.tenancy import tenant_context

    for case in qs.iterator():
        with tenant_context(case.tenant_id):
            result = send_collection_reminder(case, channel=case.next_action_type)
            status = result.get("status")
            if status == "SENT":
                stats["email_sent"] += 1
                set_next_action(case, action_date=None, action_type="", note="")
            elif case.next_action_type == "SMS" and result.get("dispatch_id") and not result.get("previous"):
                stats["sms_prepared"] += 1
                CollectionCase.objects.filter(pk=case.pk, next_action_date=case.next_action_date, next_action_type="SMS",
                                              next_action_note=case.next_action_note).update(next_action_date=None, next_action_type="", next_action_note="")
            elif status == "FAILED":
                stats["failed"] += 1
            else:
                stats["skipped"] += 1
    return stats
