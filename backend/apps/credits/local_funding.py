"""Rapprochement du versement initial local avec la caisse ou la banque et le grand livre."""

from decimal import Decimal

from django.db import IntegrityError, transaction
from django.utils import timezone
from rest_framework import serializers
from rest_framework.exceptions import PermissionDenied

from apps.audit.events import log_workflow_event
from apps.collections.models import CollectionFinancialPosting as Posting
from apps.collections.services import loan_cbs_reference
from apps.documents.verification import independent_verifier
from .models import Loan


class InitialFundingInput(serializers.Serializer):
    cash_source = serializers.ChoiceField(choices=["CASH", "BANK"])
    cash_reference = serializers.CharField(max_length=100)
    ledger_reference = serializers.CharField(max_length=100)
    value_date = serializers.DateField()
    currency = serializers.RegexField(r"^[A-Z]{3}$")
    principal = serializers.DecimalField(
        max_digits=18, decimal_places=2, min_value=Decimal(".01")
    )
    net_received = serializers.DecimalField(
        max_digits=18, decimal_places=2, min_value=Decimal(0)
    )
    fees_charged = serializers.DecimalField(
        max_digits=18, decimal_places=2, min_value=Decimal(0)
    )
    ledger_document = serializers.UUIDField()
    payment_document = serializers.UUIDField()
    terms_document = serializers.UUIDField(required=False)


def booking_terms(loan):
    frozen = (loan.application.setup_authorization or {}).get(
        "local_funding_terms"
    ) or {}
    if frozen.get("net") is not None and frozen.get("fees") is not None:
        return frozen
    fee_quote = (loan.application.approval_snapshot or {}).get("pricing_quote", {}).get(
        "fees"
    ) or {}
    if (
        fee_quote.get("net_after_fees") is not None
        and fee_quote.get("total") is not None
    ):
        return {
            "net": fee_quote["net_after_fees"],
            "fees": fee_quote["total"],
            "principal": fee_quote.get("base_amount"),
            "currency": loan.application.currency,
        }
    return None


def funds_status(loan, user):
    post = getattr(loan, "local_funding_posting", None)
    if not post:
        return {
            "state": "PENDING",
            "requires_terms_document": not bool(booking_terms(loan)),
        }
    result = {
        "state": "RECONCILED",
        "source": post.cash_source,
        "value_date": post.value_date,
        "currency": post.currency,
        "principal": post.amount,
        "net_received": post.local_details["net_received"],
        "fees_charged": post.local_details["fees_charged"],
    }
    if user.has_perm("collections.reconcile_financialposting") or user.has_perm(
        "collections.view_collectionfinancialposting"
    ):
        result.update(
            cash_reference=post.cash_reference, ledger_reference=post.reference
        )
    return result


@transaction.atomic
def reconcile_funding(loan, user, data):
    if not user.has_perm("collections.reconcile_financialposting") or not user.has_perm(
        "documents.view_document"
    ):
        raise PermissionDenied(
            "Le rapprochement exige les droits de comptabilité et de consultation documentaire."
        )
    loan = (
        Loan.objects.select_for_update(of=("self",))
        .select_related("application")
        .get(pk=loan.pk)
    )
    app = loan.application
    if loan.cbs_disbursement_status != "LOCAL" or loan_cbs_reference(loan):
        raise serializers.ValidationError(
            "Ce prêt ne relève pas de la mise en place locale."
        )
    executor = (app.setup_authorization or {}).get("executed_by")
    if not executor:
        raise serializers.ValidationError(
            "L’exécutant du versement doit pouvoir être identifié dans la mise en place."
        )
    if str(user.pk) == str(executor):
        raise PermissionDenied(
            "Le rapprochement exige une autre personne que l’exécutant."
        )
    ledger, movement = (
        data[key].strip().upper() for key in ("ledger_reference", "cash_reference")
    )
    if len(ledger) > 100 or len(movement) > 100:
        raise serializers.ValidationError(
            "Les références normalisées doivent tenir dans 100 caractères."
        )
    day, gross, net, fees = (
        data[key] for key in ("value_date", "principal", "net_received", "fees_charged")
    )
    if (
        day != loan.disbursed_at
        or day > timezone.localdate()
        or gross != loan.principal
        or data["currency"] != app.currency
        or net + fees != gross
    ):
        raise serializers.ValidationError(
            "Vérifiez la date de valeur, la devise, le capital et l’égalité entre capital, net versé et frais."
        )
    current = Posting.objects.filter(local_loan=loan).first()
    if current:
        if (
            current.cash_source == data["cash_source"]
            and current.reference == ledger
            and current.cash_reference == movement
            and current.evidence_id == data["ledger_document"]
            and current.payment_evidence_id == data["payment_document"]
            and current.terms_evidence_id == data.get("terms_document")
            and current.amount == gross
            and current.currency == data["currency"]
            and current.value_date == day
            and Decimal(current.local_details["net_received"]) == net
        ):
            return current, False
        raise serializers.ValidationError(
            "Le versement initial de ce prêt est déjà rapproché."
        )
    expected = booking_terms(loan)
    if expected:
        if (
            Decimal(str(expected["net"])) != net
            or Decimal(str(expected["fees"])) != fees
            or expected.get("currency") != app.currency
            or expected.get("principal") is None
            or Decimal(str(expected["principal"])) != gross
        ):
            raise serializers.ValidationError(
                "Le net ou les frais constatés diffèrent des conditions conservées."
            )
    elif not data.get("terms_document") or data["terms_document"] in (
        data["payment_document"],
        data["ledger_document"],
    ):
        raise serializers.ValidationError(
            "Les conditions historiques manquent. Joignez en plus les conditions signées pour vérifier le net et les frais."
        )
    doc_ids = {data["ledger_document"], data["payment_document"]}
    if data.get("terms_document"):
        doc_ids.add(data["terms_document"])
    from apps.collections.financial_postings import available_application_evidence

    docs = (
        available_application_evidence(app, user)
        .select_for_update(of=("self",))
        .filter(pk__in=doc_ids)
        .order_by("pk")
    )
    proofs = {doc.pk: doc for doc in docs}
    if set(proofs) != doc_ids or any(
        not d.file
        or not d.sha256
        or d.verified_by_id == user.pk
        or not independent_verifier(d, d.verified_by_id)
        or d.expiry_date
        and d.expiry_date < timezone.localdate()
        for d in proofs.values()
    ):
        raise serializers.ValidationError(
            "Le mouvement, l’écriture et les conditions éventuelles exigent des pièces du dossier vérifiées indépendamment."
        )
    ledger_doc, cash_doc = (
        proofs[data[k]] for k in ("ledger_document", "payment_document")
    )
    terms_doc = proofs.get(data.get("terms_document"))
    if terms_doc and terms_doc.category.code != "OFFRE_CREDIT":
        raise serializers.ValidationError(
            "Classez les conditions historiques signées dans la catégorie OFFRE_CREDIT."
        )
    if not expected and terms_doc.sha256 in (ledger_doc.sha256, cash_doc.sha256):
        raise serializers.ValidationError(
            "Le fichier des conditions signées doit être distinct des justificatifs de versement."
        )
    details = {
        "net_received": str(net),
        "fees_charged": str(fees),
        "payment_version": cash_doc.version,
        "payment_sha256": cash_doc.sha256,
        "terms_basis": "FROZEN" if expected else "SIGNED_ARCHIVE",
        "executor": str(executor),
        "terms_version": terms_doc.version if terms_doc else None,
        "terms_sha256": terms_doc.sha256 if terms_doc else None,
    }
    try:
        with transaction.atomic():
            posting = Posting.objects.create(
                tenant_id=app.tenant_id,
                local_loan=loan,
                kind="LOCAL_FUNDING",
                cash_source=data["cash_source"],
                cash_reference=movement,
                source="LEDGER",
                reference=ledger,
                value_date=day,
                currency=app.currency,
                amount=gross,
                local_details=details,
                evidence=ledger_doc,
                evidence_version=ledger_doc.version,
                evidence_sha256=ledger_doc.sha256,
                payment_evidence=cash_doc,
                terms_evidence=terms_doc,
                reconciled_by=user,
            )
    except IntegrityError as exc:
        raise serializers.ValidationError(
            "Le mouvement de caisse/banque ou la référence du grand livre a déjà été rapproché."
        ) from exc
    log_workflow_event(
        app,
        "LOCAL_FUNDS_RECONCILED",
        user=user,
        detail=f"Versement initial local rapproché · {posting.pk}.",
    )
    return posting, True
