"""Constat d'un acte juridique et suivi du capital après radiation."""

from decimal import Decimal

from django.db import IntegrityError, transaction
from django.db.models import Sum
from django.utils import timezone
from rest_framework import serializers
from rest_framework.exceptions import PermissionDenied

from apps.audit.events import log_workflow_event
from apps.credits.models import Loan
from apps.documents.access import visible_documents
from apps.documents.models import Document
from apps.documents.verification import independent_verifier
from .financial_postings import available_evidence
from .models import CollectionFinancialPosting as Posting, WriteOff, WriteOffRelease


class ActInput(serializers.Serializer):
    reference = serializers.CharField(max_length=100)
    authority = serializers.CharField(max_length=200)
    amount = serializers.DecimalField(
        max_digits=18, decimal_places=2, min_value=Decimal(".01")
    )
    currency = serializers.RegexField(r"^[A-Z]{3}$")
    effect_on = serializers.DateField()
    evidence = serializers.UUIDField()


class ReviewInput(serializers.Serializer):
    release = serializers.UUIDField()
    approve = serializers.BooleanField()
    comment = serializers.CharField(max_length=255)


class ActSummary(serializers.ModelSerializer):
    class Meta:
        model = WriteOffRelease
        fields = [
            "id",
            "status",
            "reference",
            "authority",
            "amount",
            "currency",
            "effect_on",
            "submitted_by",
            "reviewed_by",
            "reviewed_at",
            "comment",
            "evidence",
            "evidence_version",
        ]
        read_only_fields = fields


def post_loss_balance(record):
    if record.status != WriteOff.Status.BOOKED:
        return None
    recovered = record.postings.filter(kind=Posting.Kind.RECOVERY).aggregate(
        total=Sum("amount")
    )["total"] or Decimal(0)
    waived = record.releases.filter(status=WriteOffRelease.Status.APPROVED).aggregate(
        total=Sum("amount")
    )["total"] or Decimal(0)
    return {
        "booked": record.amount,
        "recovered": recovered,
        "waived": waived,
        "remaining": record.amount - recovered - waived,
    }


def application_post_loss(loan):
    """Aucun montant juridique n'est déduit d'un simple classement en défaut."""
    if loan is None:
        return None
    records = list(loan.write_offs.filter(status=WriteOff.Status.BOOKED))
    if not records:
        return None
    balances = [post_loss_balance(record) for record in records]
    return {
        key: sum(row[key] for row in balances)
        for key in ("booked", "recovered", "waived", "remaining")
    }


def _locked_loss(record, user, permission):
    if (
        not user.is_active
        or not user.has_perm("collections." + permission)
        or not user.has_perm("documents.view_document")
    ):
        raise PermissionDenied(
            "L’habilitation juridique et l’accès aux pièces sont nécessaires."
        )
    Loan.objects.select_for_update().get(pk=record.loan_id)
    record = (
        WriteOff.objects.select_for_update(of=("self",))
        .select_related("loan__application")
        .get(pk=record.pk)
    )
    if record.status != WriteOff.Status.BOOKED:
        raise ValueError("L’écriture de radiation doit d’abord être rapprochée.")
    return record


def _check_balance(record, day, currency, amount):
    loss = record.postings.get(kind=Posting.Kind.LOSS)
    if currency != loss.currency or not loss.value_date <= day <= timezone.localdate():
        raise ValueError(
            "Vérifiez la devise et la date d’effet de l’acte par rapport à la radiation."
        )
    if not 0 < amount <= post_loss_balance(record)["remaining"]:
        raise ValueError(
            "La remise dépasse le capital radié restant dû ou son montant est nul."
        )


def _act(record, user, evidence_id):
    doc = (
        available_evidence(record, user)
        .select_for_update(of=("self",))
        .filter(pk=evidence_id, category__code="REMISE_CREANCE")
        .first()
    )
    if (
        not doc
        or not independent_verifier(doc, doc.verified_by_id)
        or (doc.expiry_date and doc.expiry_date < timezone.localdate())
    ):
        raise ValueError(
            "Choisissez un acte signé de remise du dossier, en cours de validité et vérifié indépendamment."
        )
    if record.postings.filter(evidence_sha256=doc.sha256).exists():
        raise ValueError(
            "Une pièce du registre comptable ne peut pas justifier la remise juridique."
        )
    return doc


@transaction.atomic
def submit_release(record, user, data):
    record = _locked_loss(record, user, "add_writeoffrelease")
    ref = data["reference"].strip().upper()
    if len(ref) > 100:
        raise ValueError("La référence normalisée de l’acte dépasse 100 caractères.")
    values = {
        "write_off_id": record.pk,
        "amount": data["amount"],
        "currency": data["currency"],
        "effect_on": data["effect_on"],
        "evidence_id": data["evidence"],
        "authority": data["authority"],
        "submitted_by_id": user.pk,
    }
    existing = WriteOffRelease.objects.filter(
        tenant_id=record.tenant_id, reference=ref
    ).first()
    if existing:
        if all(getattr(existing, key) == value for key, value in values.items()):
            return existing, False
        raise ValueError("Cette référence d’acte est déjà enregistrée dans la filiale.")
    _check_balance(record, data["effect_on"], data["currency"], data["amount"])
    doc = _act(record, user, data["evidence"])
    try:
        with transaction.atomic():
            entry = WriteOffRelease.objects.create(
                tenant_id=record.tenant_id,
                reference=ref,
                **values,
                evidence_version=doc.version,
                evidence_sha256=doc.sha256,
            )
    except IntegrityError as exc:
        raise ValueError("Cet acte ou sa référence est déjà enregistré.") from exc
    log_workflow_event(
        record.loan.application,
        "LEGAL_RELEASE_SUBMITTED",
        user=user,
        detail=str(entry.pk),
    )
    return entry, True


@transaction.atomic
def review_release(record, user, data):
    record = _locked_loss(record, user, "authorize_writeoffrelease")
    entry = record.releases.select_for_update().filter(pk=data["release"]).first()
    if not entry:
        raise ValueError("Cet acte n’appartient pas à cette radiation.")
    if not visible_documents(Document.objects.all(), record.tenant_id, user).filter(pk=entry.evidence_id).exists():
        raise PermissionDenied("La consultation de l’acte est nécessaire pour rendre un visa.")
    if entry.submitted_by_id == user.pk or user.pk in (
        entry.evidence.uploaded_by_id,
        entry.evidence.last_file_author_id,
    ):
        raise PermissionDenied(
            "Le visa juridique exige un décideur différent du déclarant et du déposant de l’acte."
        )
    status = (
        WriteOffRelease.Status.APPROVED
        if data["approve"]
        else WriteOffRelease.Status.REJECTED
    )
    if entry.status != WriteOffRelease.Status.PENDING:
        if (entry.reviewed_by_id, entry.status, entry.comment) == (
            user.pk,
            status,
            data["comment"],
        ):
            return entry
        raise ValueError("Une décision est déjà conservée pour cet acte.")
    if data["approve"]:
        doc = _act(record, user, entry.evidence_id)
        if (doc.version, doc.sha256) != (entry.evidence_version, entry.evidence_sha256):
            raise ValueError("La version de l’acte a changé depuis la déclaration.")
        _check_balance(record, entry.effect_on, entry.currency, entry.amount)
    entry.status, entry.reviewed_by, entry.reviewed_at = status, user, timezone.now()
    entry.comment = data["comment"]
    entry.save(
        update_fields=["status", "reviewed_by", "reviewed_at", "comment", "updated_at"]
    )
    log_workflow_event(
        record.loan.application,
        "LEGAL_RELEASE_" + status,
        user=user,
        detail=str(entry.pk),
    )
    return entry
