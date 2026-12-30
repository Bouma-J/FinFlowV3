"""Rapprochements postérieurs à l'acquisition du bien, en devise d'origine."""
from decimal import Decimal

from django.contrib.contenttypes.models import ContentType
from django.db import IntegrityError, transaction
from django.db.models import Q, Sum
from django.utils import timezone
from rest_framework import serializers
from rest_framework.exceptions import PermissionDenied, ValidationError

from apps.documents.access import visible_documents
from apps.documents.models import Document
from .models import DationAsset, DationRequest, DationSettlement, Guarantee, GuaranteeMovement


class SettlementInput(serializers.Serializer):
    asset = serializers.UUIDField()
    kind = serializers.ChoiceField(choices=DationSettlement.Kind.choices)
    value_date = serializers.DateField()
    beneficiary_client = serializers.UUIDField(required=False, allow_null=True)
    currency = serializers.RegexField(r"^[A-Z]{3}$")
    amount = serializers.DecimalField(max_digits=18, decimal_places=2, min_value=Decimal("0.01"))
    costs = serializers.DecimalField(max_digits=18, decimal_places=2, min_value=0, default=Decimal("0"))
    reference = serializers.CharField(max_length=100)
    counterparty = serializers.CharField(max_length=180)
    justification = serializers.CharField(max_length=2000)
    evidence = serializers.UUIDField()
    basis = serializers.UUIDField()


class SettlementReading(serializers.ModelSerializer):
    asset_label = serializers.CharField(source="asset.description", read_only=True)
    net = serializers.SerializerMethodField()

    class Meta:
        model = DationSettlement
        fields = ("id", "kind", "asset", "asset_label", "status", "value_date", "currency", "amount", "costs", "net",
                  "reference", "counterparty", "justification", "evidence", "evidence_version", "basis", "basis_version",
                  "submitted_by", "reviewed_by", "reviewed_at", "review_note")

    def get_net(self, row):
        return format(row.amount - row.costs, ".2f") if row.kind == "SALE" else None


def asset_balances(dation, rows):
    balances = {}
    for asset in dation.assets.all():
        balances[asset.pk] = {"asset": str(asset.pk), "label": asset.description or str(asset.pk),
            "transferred": False, "book_value": None, "discharged": Decimal(0),
            "valuation": asset.value, "currency": asset.currency, "price": None, "costs": None, "net": None,
            "applied": Decimal(0), "refunded": Decimal(0), "retained": Decimal(0), "reserved": Decimal(0)}
    grouped = rows.exclude(status="REJECTED").values("asset_id", "kind", "status").annotate(
        gross=Sum("amount"), costs_sum=Sum("costs")).order_by()
    for movement in grouped:
        balance = balances[movement["asset_id"]]
        kind, amount = movement["kind"], movement["gross"]
        if kind in ("OPENING", "TRANSFER", "DISCHARGE"):
            if kind == "TRANSFER" and movement["status"] == "VERIFIED":
                balance.update(transferred=True, book_value=amount)
            elif kind == "DISCHARGE" and movement["status"] == "VERIFIED":
                balance["discharged"] += amount
            continue
        if kind == "SALE":
            if movement["status"] == "VERIFIED":
                balance.update(price=amount, costs=movement["costs_sum"], net=amount - movement["costs_sum"])
        elif movement["status"] == "PENDING":
            balance["reserved"] += amount
        else:
            bucket = {"CLAIM": "applied", "REFUND": "refunded", "RETAIN": "retained"}[kind]
            balance[bucket] += amount
    for balance in balances.values():
        balance["available"] = (max(Decimal(0), balance["net"] - sum(balance[key] for key in
            ("applied", "refunded", "retained", "reserved"))) if balance["net"] is not None else None)
    return [{key: format(value, ".2f") if isinstance(value, Decimal) else value for key, value in balance.items()}
            for balance in balances.values()]


def _validate_cash(dation, row):
    if dation.status != "COMPLETED" or not dation.completed_at or not dation.resulting_guarantee_id:
        raise ValidationError("Une acquisition de bien clôturée et documentée est requise.")
    if row.currency != row.asset.currency or row.currency != dation.cbs_currency or (
        dation.application_id and dation.application.currency != row.currency
    ):
        raise ValidationError("Le bien, le mouvement et la dation doivent être justifiés dans la même devise.")
    if row.value_date < timezone.localdate(dation.completed_at) or row.value_date > timezone.localdate():
        raise ValidationError("La date de valeur doit se situer entre l’acquisition et aujourd’hui.")
    rows = DationSettlement.all_tenants.filter(tenant_id=dation.tenant_id, asset__dation=dation, currency=row.currency)
    asset_rows = rows.filter(asset=row.asset).exclude(pk=row.pk)
    from apps.credits.models import Loan
    loan = Loan.all_tenants.select_for_update(of=("self",)).filter(tenant_id=dation.tenant_id, application_id=dation.application_id,
                                  application__client_id=dation.client_id).first()
    if not loan:
        raise ValidationError("Identifiez le prêt du client avant tout rapprochement de la dation.")
    source = (dation.cbs_raw or {}).get("loan_claim") or {}
    current = rows.exclude(pk=row.pk).exclude(status="REJECTED")
    if source and (source.get("loan_id") != str(loan.pk) or source.get("client_id") != str(dation.client_id)
                   or source.get("currency") != row.currency):
        raise ValidationError("La créance d’origine ne correspond plus au prêt de ce client.")
    if row.kind != "SALE" and row.costs:
        raise ValidationError("Les frais de cession sont saisis sur la vente concernée.")
    if row.kind == "OPENING":
        if source or current.filter(kind="OPENING").exists() or row.value_date != timezone.localdate(dation.completed_at):
            raise ValidationError("Le solde d’ouverture historique doit être unique et justifié à la date de décision.")
        return
    opening = current.filter(kind="OPENING", status="VERIFIED").first()
    if not source and not opening:
        raise ValidationError("Le solde historique du prêt doit d’abord être rapproché sur pièce individuelle.")
    claim = Decimal(source["total"]) if source else opening.amount
    if row.kind == "TRANSFER":
        if asset_rows.filter(kind="TRANSFER").exclude(status="REJECTED").exists():
            raise ValidationError("Une entrée d’actif est déjà enregistrée pour ce bien.")
        return
    transfer = asset_rows.filter(kind="TRANSFER", status="VERIFIED", value_date__lte=row.value_date).first()
    if not transfer:
        raise ValidationError("Faites viser le transfert de propriété et l’entrée comptable de ce bien.")
    if row.kind in ("DISCHARGE", "CLAIM"):
        from .dation_claim import DEBT_MOVEMENTS, OPEN_DATION_STATES, booked_debt
        siblings = DationRequest.all_tenants.filter(tenant_id=dation.tenant_id, application_id=loan.application_id)
        if siblings.filter(status__in=OPEN_DATION_STATES).exists():
            raise ValidationError("Une autre dation réserve le solde de ce prêt. Rapprochez la proposition avant une nouvelle imputation.")
        latest = siblings.filter(status="COMPLETED").order_by("-completed_at", "-created_at").first()
        latest_source = (latest.cbs_raw or {}).get("loan_claim") or {}
        if latest_source.get("prior_booked_debt") is not None:
            ledger = DationSettlement.all_tenants.filter(tenant_id=dation.tenant_id, asset__dation__in=siblings,
                kind__in=DEBT_MOVEMENTS).exclude(status="REJECTED").exclude(pk=row.pk)
            delta = booked_debt(ledger) - Decimal(latest_source["prior_booked_debt"])
            if delta < 0 or row.amount > Decimal(latest_source["total"]) - delta:
                raise ValidationError("Les imputations cumulées des dations dépassent le dernier résiduel rapproché du prêt.")
        elif siblings.filter(status="COMPLETED").exclude(pk=dation.pk).exists():
            raise ValidationError("Les dations historiques multiples de ce prêt nécessitent un rapprochement des imputations.")
    if row.kind == "DISCHARGE":
        reserved = current.filter(kind__in=["DISCHARGE", "CLAIM"]).aggregate(n=Sum("amount"))["n"] or 0
        if reserved + row.amount > claim:
            raise ValidationError("La dette déjà éteinte, imputée ou réservée dépasserait la créance initiale de ce prêt.")
        return
    discharged = current.filter(kind="DISCHARGE", status="VERIFIED", value_date__lte=row.value_date).aggregate(n=Sum("amount"))["n"] or 0
    if not discharged:
        raise ValidationError("Une extinction comptable de la créance de ce prêt doit être justifiée avant la cession.")
    if row.kind == "SALE":
        if asset_rows.filter(kind="SALE").exclude(status="REJECTED").exists():
            raise ValidationError("Une cession est déjà documentée pour ce bien.")
        return
    if row.costs:
        raise ValidationError("Les frais de cession sont saisis avec le prix encaissé.")
    sale = asset_rows.filter(kind="SALE", status="VERIFIED", value_date__lte=row.value_date).first()
    if not sale:
        raise ValidationError("Le prix encaissé doit être visé avant toute répartition.")
    # Une proposition en attente réserve le montant, y compris aux autres guichets.
    reserved = asset_rows.filter(kind__in=["CLAIM", "REFUND", "RETAIN"]).exclude(status="REJECTED").aggregate(n=Sum("amount"))["n"] or 0
    if row.amount > sale.amount - sale.costs - reserved:
        raise ValidationError("Le montant dépasse le produit net de cession restant à répartir.")
    if row.kind == "CLAIM":
        assigned = rows.filter(kind="CLAIM").exclude(status="REJECTED").exclude(pk=row.pk).aggregate(n=Sum("amount"))["n"] or 0
        extinction = current.filter(kind="DISCHARGE").aggregate(n=Sum("amount"))["n"] or 0
        if row.amount + assigned + extinction > claim:
            raise ValidationError("L’imputation dépasse la dette résiduelle documentée à la clôture de la dation.")


def _documents(dation, row, user):
    eligible = Q(content_type=ContentType.objects.get_for_model(dation), object_id=dation.pk)
    eligible |= Q(content_type=ContentType.objects.get_for_model(row.asset), object_id=row.asset_id)
    if dation.application_id:
        eligible |= Q(content_type=ContentType.objects.get_for_model(dation.application), object_id=dation.application_id)
    docs = visible_documents(Document.all_tenants.select_for_update(of=("self",)), dation.tenant_id, user).filter(
        eligible, pk__in=(row.evidence_id, row.basis_id), verification_status="VERIFIED", verified_by__isnull=False
    ).exclude(sha256="").exclude(file="").in_bulk()
    if len(docs) != 2:
        raise ValidationError("Choisissez un justificatif de mouvement et un acte distincts, vérifiés dans le périmètre de ce dossier.")
    if docs[row.evidence_id].sha256 == docs[row.basis_id].sha256:
        raise ValidationError("L’acte et le justificatif de mouvement doivent documenter deux pièces distinctes.")
    return docs


@transaction.atomic
def submit_settlement(dation, user, payload):
    form = SettlementInput(data=payload)
    form.is_valid(raise_exception=True)
    fields = dict(form.validated_data)
    dation = DationRequest.all_tenants.select_for_update().get(pk=dation.pk)
    asset = DationAsset.all_tenants.filter(pk=fields.pop("asset"), tenant_id=dation.tenant_id, dation=dation).first()
    if not asset:
        raise ValidationError("Le bien doit appartenir à cette dation.")
    beneficiary_id = fields.pop("beneficiary_client", None)
    if fields["kind"] == "REFUND":
        if beneficiary_id != dation.client_id:
            raise ValidationError("La restitution doit identifier le client bénéficiaire de la dation.")
        fields["counterparty"] = dation.client.display_name
    elif beneficiary_id:
        raise ValidationError("Le bénéficiaire client concerne uniquement la restitution.")
    row = DationSettlement(tenant_id=dation.tenant_id, asset=asset, submitted_by=user,
        evidence_id=fields.pop("evidence"), basis_id=fields.pop("basis"), **fields)
    row.reference = row.reference.strip().upper()
    _validate_cash(dation, row)
    docs = _documents(dation, row, user)
    for key in ("evidence", "basis"):
        doc = docs[getattr(row, key + "_id")]
        setattr(row, key + "_sha256", doc.sha256)
        setattr(row, key + "_version", doc.version)
    try:
        with transaction.atomic():
            row.save()
    except IntegrityError as error:
        raise ValidationError("Le bien, la référence ou le justificatif de mouvement a déjà été enregistré.") from error
    return row


@transaction.atomic
def review_settlement(dation, user, row_id, payload):
    dation = DationRequest.all_tenants.select_for_update().get(pk=dation.pk)
    row = DationSettlement.all_tenants.select_for_update(of=("self",)).select_related("asset").filter(
        pk=row_id, asset__dation=dation, tenant_id=dation.tenant_id).first()
    if not row or row.status != "PENDING":
        raise ValidationError("Mouvement introuvable ou déjà traité.")
    if row.submitted_by_id == user.pk:
        raise PermissionDenied("Le visa nécessite une personne distincte du déclarant.")
    approve, note = payload.get("approve"), str(payload.get("note") or "").strip()
    if type(approve) is not bool or not note or len(note) > 2000:
        raise ValidationError("Une décision et un motif de 1 à 2 000 caractères sont requis.")
    if approve:
        _validate_cash(dation, row)
        docs = _documents(dation, row, user)
        for key in ("evidence", "basis"):
            doc = docs[getattr(row, key + "_id")]
            if doc.sha256 != getattr(row, key + "_sha256") or doc.version != getattr(row, key + "_version"):
                raise ValidationError("Une version de preuve a changé depuis la proposition.")
    row.status = "VERIFIED" if approve else "REJECTED"
    row.review_note, row.reviewed_by, row.reviewed_at = note, user, timezone.now()
    row.save(update_fields=["status", "review_note", "reviewed_by", "reviewed_at", "updated_at"])
    if approve and row.kind == "TRANSFER":
        if row.asset.guarantee_id:
            guarantee = Guarantee.all_tenants.select_for_update().get(pk=row.asset.guarantee_id, tenant_id=dation.tenant_id)
            if guarantee.status == Guarantee.Status.AWAITING_TRANSFER:
                GuaranteeMovement.objects.create(tenant_id=dation.tenant_id, guarantee=guarantee, movement_type="REALIZATION",
                    movement_date=row.value_date, value=row.amount, comment=f"Transfert rapproché de la dation {dation.reference} · {row.reference}")
                guarantee.status = Guarantee.Status.REALIZED
                guarantee.save(update_fields=["status", "updated_at"])
        # Les deux prédicats doivent viser le même mouvement de la même ligne.
        verified_assets = DationSettlement.all_tenants.filter(asset__dation=dation, kind="TRANSFER", status="VERIFIED").values("asset_id")
        if not dation.assets.exclude(pk__in=verified_assets).exists():
            Guarantee.all_tenants.filter(pk=dation.resulting_guarantee_id, guarantee_type="DATION").update(status="ACQUIRED")
    return row
