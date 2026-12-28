from decimal import Decimal

from django.contrib.contenttypes.models import ContentType
from django.db import transaction
from django.db.models import F, Sum
from django.utils import timezone
from rest_framework import serializers

from apps.audit.events import log_workflow_event
from apps.collections.models import Repayment
from apps.collections.services import allocate_to_installments, loan_cbs_reference, refresh_loan_overdue
from apps.documents.access import visible_documents
from apps.documents.models import Document
from .models import Loan, LocalLoanStatement
from .local_statement_models import LocalStatementPosting


class ReceiptInput(serializers.Serializer):
    reference = serializers.CharField(max_length=100)
    amount = serializers.DecimalField(max_digits=18, decimal_places=2, min_value=Decimal("0.01"))
    payment_date = serializers.DateField()


class StatementInput(serializers.Serializer):
    reference = serializers.CharField(max_length=100)
    as_of = serializers.DateField()
    currency = serializers.CharField(max_length=3)
    principal_balance = serializers.DecimalField(max_digits=18, decimal_places=2, min_value=Decimal(0))
    total_balance = serializers.DecimalField(max_digits=18, decimal_places=2, min_value=Decimal(0))
    overdue_amount = serializers.DecimalField(max_digits=18, decimal_places=2, min_value=Decimal(0))
    oldest_due = serializers.DateField(allow_null=True, default=None)
    evidence = serializers.UUIDField()
    movements = ReceiptInput(many=True, default=list)


class StatementHistory(serializers.ModelSerializer):
    class Meta:
        model = LocalLoanStatement
        fields = ("reference", "as_of", "currency", "principal_balance", "total_balance", "overdue_amount", "movements")


def latest_statement(loan, *, on_date):
    return loan.local_statements.filter(as_of=on_date).first()


def statement_status(statement):
    return {
        "settled": statement.total_balance == 0,
        "days_overdue": (statement.as_of - statement.oldest_due).days if statement.oldest_due else 0,
        "overdue_amount": statement.overdue_amount, "outstanding": statement.total_balance,
        "observation_source": "LOCAL_STATEMENT", "currency": statement.currency,
    }


def first_due_outcome(loan, statement):
    first = loan.installments.order_by("due_date", "number").first()
    if not first or first.due_date != loan.first_due_date or first.total_due <= 0 or loan.restructures.filter(status="CONFIRMED").exists():
        return None
    if statement.oldest_due == first.due_date and first.due_date < statement.as_of and statement.overdue_amount:
        return True
    if first.amount_paid < first.total_due:
        return None
    paid = Decimal(0)
    receipts = loan.repayments.filter(statement_posting__isnull=False, payment_date__lte=statement.as_of)
    if receipts.aggregate(total=Sum("amount"))["total"] != loan.installments.aggregate(total=Sum("amount_paid"))["total"]:
        return None
    for day, amount in receipts.order_by("payment_date", "pk").values_list("payment_date", "amount"):
        paid += amount
        if paid >= first.total_due:
            return day > first.due_date
    return None


@transaction.atomic
def reconcile_statement(loan, user, fields):
    from apps.collections.services import allocate_confirmed_repayment
    from apps.reporting.models import LoanPerformanceObservation

    loan = Loan.objects.select_for_update().get(pk=loan.pk)
    if loan.cbs_disbursement_status != "LOCAL" or loan_cbs_reference(loan):
        raise serializers.ValidationError("Ce rapprochement est réservé aux prêts locaux sans référence de suivi CBS.")
    data = dict(fields)
    entries = data.pop("movements")
    doc_id = data.pop("evidence")
    day = data["as_of"]
    data["reference"] = data["reference"].strip().upper()
    data["currency"] = data["currency"].upper()
    entries.sort(key=lambda entry: (entry["payment_date"], entry["reference"].strip().upper()))
    movements = [{
        "reference": entry["reference"].strip().upper(),
        "amount": str(entry["amount"]),
        "payment_date": entry["payment_date"].isoformat(),
    } for entry in entries]
    if len(data["reference"]) > 100 or any(len(item["reference"]) > 100 for item in movements):
        raise serializers.ValidationError("Les références du relevé et des mouvements sont limitées à 100 caractères.")
    existing = loan.local_statements.filter(reference=data["reference"]).first()
    if existing:
        if (doc_id != existing.evidence_id or movements != existing.movements
                or any(getattr(existing, key) != value for key, value in data.items())):
            raise serializers.ValidationError("Cette référence identifie déjà un relevé différent.")
        return existing, False
    if loan.status != Loan.Status.ACTIVE:
        raise serializers.ValidationError("Seul un prêt actif peut recevoir un nouvel arrêté.")
    if (not loan.disbursed_at <= day <= timezone.localdate()
            or loan.local_statements.filter(as_of__gt=day).exists()):
        raise serializers.ValidationError("La date doit suivre le décaissement et le dernier arrêté, au plus tard aujourd’hui.")
    if (data["currency"] != loan.application.currency or data["principal_balance"] > loan.principal
            or data["principal_balance"] > data["total_balance"]
            or data["overdue_amount"] > data["total_balance"]):
        raise serializers.ValidationError("Vérifiez la devise et les soldes du relevé.")
    oldest = data["oldest_due"]
    if bool(oldest) != bool(data["overdue_amount"]) or (oldest and not loan.disbursed_at <= oldest < day):
        raise serializers.ValidationError("Indiquez la première échéance échue uniquement pour un impayé positif.")
    doc = visible_documents(Document.objects.select_for_update(of=("self",)), loan.tenant_id, user).filter(
        pk=doc_id, verification_status="VERIFIED", object_id=loan.application_id,
        content_type=ContentType.objects.get_for_model(loan.application),
    ).first()
    if (not doc or not doc.file or not doc.sha256 or doc.verified_by_id in (None, user.pk)
            or (doc.expiry_date and doc.expiry_date < timezone.localdate())):
        raise serializers.ValidationError("Choisissez une pièce valide du dossier vérifiée par un autre utilisateur.")
    if len({e["reference"] for e in movements}) != len(entries):
        raise serializers.ValidationError("Chaque mouvement doit avoir sa propre référence.")
    statement = LocalLoanStatement.objects.create(
        tenant_id=loan.tenant_id, loan=loan, evidence=doc, evidence_version=doc.version,
        evidence_sha256=doc.sha256, verified_by=user, movements=movements, **data,
    )
    posted = []
    for entry in entries:
        if not loan.disbursed_at <= entry["payment_date"] <= day:
            raise serializers.ValidationError("La date d’un mouvement doit être comprise entre le décaissement et l’arrêté.")
        ref = entry["reference"].strip().upper()
        matches = Repayment.objects.filter(loan=loan, reference__iexact=ref)
        receipt = matches.first()
        if receipt:
            if matches.count() != 1 or (receipt.amount, receipt.payment_date) != (entry["amount"], entry["payment_date"]):
                raise serializers.ValidationError("Un encaissement différent porte déjà cette référence.")
            if not hasattr(receipt, "statement_posting"):
                LocalStatementPosting.objects.create(statement=statement, repayment=receipt)
                posted.append(receipt)
            continue
        receipt = Repayment.objects.create(tenant_id=loan.tenant_id, loan=loan, created_by=user,
                                         amount=entry["amount"], payment_date=entry["payment_date"], reference=ref)
        if allocate_to_installments(receipt):
            raise serializers.ValidationError("Le paiement dépasse le solde imputable de l’échéancier.")
        LocalStatementPosting.objects.create(statement=statement, repayment=receipt)
        posted.append(receipt)
    open_rows = loan.installments.filter(total_due__gt=F("amount_paid")).exists()
    if statement.total_balance == 0 and open_rows:
        raise serializers.ValidationError("Pour solder le prêt, rapprochez aussi les versements couvrant les échéances encore ouvertes.")
    if not open_rows and (statement.principal_balance or statement.overdue_amount):
        raise serializers.ValidationError("L’arrêté indique un capital ou un impayé restant alors que toutes les échéances sont réglées.")
    status = statement_status(statement)
    refresh_loan_overdue(loan, as_of=day, cbs_status=status)
    for receipt in posted:
        try:
            allocate_confirmed_repayment(receipt)
        except ValueError as exc:
            raise serializers.ValidationError(str(exc)) from exc
    LoanPerformanceObservation.objects.create(
        loan=loan, source_log=statement.pk, local_statement=statement, observed_on=day, observed_at=statement.created_at,
        days_overdue=status["days_overdue"], principal_balance=statement.principal_balance,
        first_payment_late=first_due_outcome(loan, statement),
    )
    log_workflow_event(loan.application, "LOCAL_STATEMENT_RECONCILED", user=user,
                       detail=f"Relevé {statement.reference} au {day} · {len(posted)} mouvement(s) imputé(s).")
    return statement, True
