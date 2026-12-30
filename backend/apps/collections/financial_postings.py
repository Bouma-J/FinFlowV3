"""Rapprochement des décisions du recouvrement avec les mouvements comptabilisés."""
from datetime import date
from decimal import Decimal

from django.contrib.contenttypes.models import ContentType
from django.db import IntegrityError, transaction
from django.utils import timezone
from rest_framework.exceptions import PermissionDenied

from apps.credits.models import Installment, Loan
from apps.documents.access import visible_documents
from apps.documents.models import Document
from .dation_bridge import require_loan_financial_ops
from .models import CollectionFinancialPosting as Posting, LoanRestructure, WriteOff
from .services import _execute_write_off, financial_principal_evidence, schedule_evidence, validate_proposed_restructure


def available_evidence(record, user):
    return available_application_evidence(record.loan.application, user)


def available_application_evidence(application, user):
    qs = visible_documents(Document.objects.all(), application.tenant_id, user)
    return qs.filter(content_type=ContentType.objects.get_for_model(application),
                     object_id=application.pk, verification_status="VERIFIED",
                     verified_by__isnull=False).exclude(verified_by=user).exclude(file="").exclude(sha256="")


def _restructure_schedule(record, loan):
    preview = record.proposed_schedule or {}
    if (not preview.get("rows") or preview.get("previous_installments") != schedule_evidence(loan)):
        raise ValueError("L’échéancier a changé ou sa version manque. Reprenez la proposition.")
    if loan.cbs_disbursement_status == "LOCAL" and Decimal(financial_principal_evidence(loan)["principal"]) != record.outstanding_principal:
        raise ValueError("Le capital local a changé. Une nouvelle proposition est nécessaire.")
    validate_proposed_restructure(record)
    # La proposition garde la copie intégrale des échéances remplacées, y compris leurs paiements.
    loan.installments.all().delete()
    Installment.objects.bulk_create([
        Installment(tenant_id=loan.tenant_id, loan=loan, number=row["number"], due_date=date.fromisoformat(row["due_date"]),
                    principal_due=Decimal(row["principal"]), interest_due=Decimal(row["interest"]),
                    savings_due=Decimal(row["savings"]), total_due=Decimal(row["total"]),
                    status=Installment.Status.PAID if Decimal(row["total"]) == 0 else Installment.Status.PENDING)
        for row in preview["rows"]
    ])
    loan.interest_rate = record.new_rate
    loan.duration_months = record.new_duration_months
    loan.save(update_fields=["interest_rate", "duration_months"])


@transaction.atomic
def reconcile_posting(record, kind, *, user, data):
    if not user or not user.is_active or not user.has_perm("collections.reconcile_financialposting"):
        raise PermissionDenied("Le rapprochement nécessite l’habilitation comptable.")
    loan = Loan.objects.select_for_update().get(pk=record.loan_id)
    record = type(record).objects.select_for_update().get(pk=record.pk)
    restruct = isinstance(record, LoanRestructure)
    if restruct != (kind == Posting.Kind.RESTRUCTURE):
        raise ValueError("Type de mouvement incompatible avec la décision.")
    amount, day = data["amount"], data["value_date"]
    source, reference = data["source"], data["reference"].strip().upper()
    if len(reference) > 100 or not reference:
        raise ValueError("La référence comptable doit contenir entre 1 et 100 caractères.")
    currency = data["currency"].strip().upper()
    existing = Posting.objects.filter(tenant_id=loan.tenant_id, source=source, reference=reference).first()
    if existing:
        if ((existing.restructure_id if restruct else existing.write_off_id) == record.pk and existing.kind == kind
                and existing.amount == amount and existing.value_date == day and existing.currency == currency
                and existing.evidence_id == data["evidence"]):
            return record
        raise ValueError("Cette référence comptable identifie déjà un autre mouvement.")
    require_loan_financial_ops(loan)
    if currency != loan.application.currency or amount <= 0:
        raise ValueError("Le montant doit être positif dans la devise du prêt.")
    if not record.decided_at or not timezone.localtime(record.decided_at).date() <= day <= timezone.localdate():
        raise ValueError("La date de valeur doit être comprise entre la décision et aujourd’hui.")
    if loan.cbs_disbursement_status == "LOCAL" and source == "CBS":
        raise ValueError("Pour un prêt local, rapprochez l’écriture du grand livre.")
    approver_id = record.applied_by_id if restruct else record.approved_by_id
    if kind != Posting.Kind.RECOVERY and user.pk == approver_id:
        raise PermissionDenied("La décision et son rapprochement doivent relever de deux acteurs distincts.")
    doc = available_evidence(record, user).select_for_update(of=("self",)).filter(pk=data["evidence"]).first()
    if not doc or (doc.expiry_date and doc.expiry_date < timezone.localdate()):
        raise ValueError("Choisissez une pièce du dossier vérifiée par une autre personne et encore valide.")
    if kind != Posting.Kind.RECOVERY:
        basis = ((record.proposed_schedule or {}).get("approved_evidence") if restruct else
                 (record.balance_evidence or {}).get("approved")) or {}
        if basis.get("source") == "LOCAL" and loan.local_statements.filter(pk=basis["observation"], evidence=doc).exists():
            raise ValueError("Joignez la preuve d’exécution de la décision. Cette pièce justifie son capital de départ.")
    if kind == Posting.Kind.RECOVERY:
        from .legal_releases import post_loss_balance
        if record.status != WriteOff.Status.BOOKED:
            raise ValueError("Rapprochez d’abord l’écriture de radiation.")
        if doc.category.code == "REMISE_CREANCE" or record.releases.filter(evidence_sha256=doc.sha256).exists():
            raise ValueError("La récupération exige une preuve de versement distincte de l’acte de remise.")
        booked = record.postings.get(kind=Posting.Kind.LOSS)
        if day < booked.value_date or amount > post_loss_balance(record)["remaining"]:
            raise ValueError("Vérifiez la date et le capital radié restant à récupérer.")
    else:
        expected = record.outstanding_principal if restruct else record.amount
        if amount != expected:
            raise ValueError("Le montant de l’écriture doit correspondre au capital autorisé.")
        if restruct:
            if record.status != LoanRestructure.Status.APPROVED or loan.status != Loan.Status.ACTIVE or day < record.effective_date:
                raise ValueError("Une restructuration approuvée et effective sur un prêt actif est nécessaire.")
            _restructure_schedule(record, loan)
            record.status = LoanRestructure.Status.CONFIRMED
        else:
            historical = record.status == WriteOff.Status.APPLIED and loan.status == Loan.Status.DEFAULTED
            if not historical and (record.status != WriteOff.Status.AUTHORIZED or loan.status != Loan.Status.ACTIVE):
                raise ValueError("Le passage en perte doit avoir reçu un accord avant comptabilisation.")
            if not historical and basis.get("source") == "LOCAL":
                # Un relevé nul peut déjà inclure l'écriture externe. Un solde positif différent
                # prouve qu'un règlement ou un ajustement a modifié le capital à radier.
                latest = loan.local_statements.filter(created_at__gt=record.decided_at, as_of__lte=day).first()
                if latest and latest.principal_balance not in (Decimal(0), expected):
                    raise ValueError("Le relevé local postérieur à la décision présente un capital différent. Revoyez l’autorisation.")
            record.status = WriteOff.Status.BOOKED
            if not historical:
                _execute_write_off(record.case, loan, record, user=user)
        record.save(update_fields=["status"])
    try:
        with transaction.atomic():
            Posting.objects.create(tenant_id=loan.tenant_id, kind=kind, source=source, reference=reference,
                                   restructure=record if restruct else None, write_off=None if restruct else record,
                                   currency=currency, amount=amount, value_date=day, reconciled_by=user,
                                   evidence=doc, evidence_version=doc.version, evidence_sha256=doc.sha256)
    except IntegrityError as exc:
        raise ValueError("Une écriture de ce type ou portant cette référence est déjà rapprochée.") from exc
    return record
