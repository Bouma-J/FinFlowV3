"""Arrêté de l'encours brut actif, par filiale et devise."""
from decimal import Decimal
from zoneinfo import ZoneInfo

from django.db import transaction
from django.db.models import OuterRef, Q, Subquery
from django.utils import timezone
from rest_framework import serializers
from rest_framework.decorators import action
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.response import Response

from apps.accounts.models import DataScope
from apps.collections.models import CollectionFinancialPosting, LoanRestructure, WriteOff, WriteOffRelease
from apps.common.access import effective_data_scope
from apps.common.tenancy import get_current_tenant_id
from apps.common.viewsets import TenantScopedViewSet
from apps.credits.models import Loan
from apps.documents.access import visible_documents
from apps.documents.models import Document
from apps.tenants.models import Tenant
from .models import LoanPerformanceObservation, PortfolioClose


class CloseInput(serializers.Serializer):
    as_of = serializers.DateField()
    currency = serializers.RegexField(r"^[A-Z]{3}$")
    reason = serializers.CharField(max_length=255)
    ledger_reference = serializers.CharField(max_length=100)
    ledger_principal = serializers.DecimalField(max_digits=20, decimal_places=2, min_value=Decimal(0))
    evidence = serializers.UUIDField()
    previous_version = serializers.IntegerField(min_value=0)


class CloseDetails(serializers.ModelSerializer):
    class Meta:
        model = PortfolioClose
        fields = ["id", "as_of", "currency", "version", "reason", "ledger_reference", "ledger_principal",
                  "evidence", "evidence_version", "evidence_sha256", "prepared_by", "created_at",
                  "approved_by", "approved_at", "summary", "inventory"]
        read_only_fields = fields


class CloseList(CloseDetails):
    class Meta(CloseDetails.Meta):
        fields = [key for key in CloseDetails.Meta.fields if key != "inventory"]
        read_only_fields = fields


def close_inventory(tenant_id, currency, day, previous, *, today=None):
    today = today or timezone.localdate()
    if day != today and not previous:
        raise ValidationError("Le premier inventaire doit être capturé à sa date d’arrêté.")
    if day != today:
        # La situation juridique du prêt et son appartenance au stock à cette date ont été figées.
        rows = [{**row} for row in previous.inventory]
        loans = Loan.all_tenants.filter(tenant_id=tenant_id, pk__in=[row["loan"] for row in rows])
    else:
        loans = Loan.all_tenants.filter(tenant_id=tenant_id, application__currency=currency, disbursed_at__lte=day)
        rows = None
    observations = LoanPerformanceObservation.objects.filter(loan_id=OuterRef("pk"), observed_on=day).order_by("-observed_at", "-pk")
    data = loans.annotate(
        observed=Subquery(observations.values("source_log")[:1]),
        capital=Subquery(observations.values("principal_balance")[:1]),
        dpd=Subquery(observations.values("days_overdue")[:1]),
        statement=Subquery(observations.values("local_statement_id")[:1]),
    ).order_by("pk").values("pk", "status", "application__reference", "application__agency_id",
                            "application__client_id", "application__client__reference", "application__approval_snapshot__analysis__sector",
                            "cbs_disbursement_status", "observed", "capital", "dpd", "statement")
    if rows is None:
        from apps.credits.exposure_models import BorrowerGroup
        groups = {}
        for client_id, code in BorrowerGroup.all_tenants.filter(
                tenant_id=tenant_id, is_active=True, clients__isnull=False
        ).values_list("clients__pk", "code").order_by("code"):
            groups.setdefault(client_id, []).append(code)
        rows = []
        for row in data:
            rows.append({"loan": str(row["pk"]), "dossier": row["application__reference"],
                         "borrower":str(row["application__client_id"]), "client_reference":row["application__client__reference"],
                         "sector":row["application__approval_snapshot__analysis__sector"] or None,
                         "economic_groups":groups.get(row["application__client_id"], []),
                         "agency": str(row["application__agency_id"]) if row["application__agency_id"] else None,
                         "status": row["status"], "source": "LOCAL" if row["cbs_disbursement_status"] == "LOCAL" else "CBS"})
    by_id = {str(row["pk"]): row for row in data}
    pending = {}
    if day == today:
        for model, states, field, kind in (
                (WriteOff, [WriteOff.Status.AUTHORIZED, WriteOff.Status.APPLIED], "amount", "LOSS"),
                (LoanRestructure, [LoanRestructure.Status.APPROVED, LoanRestructure.Status.APPLIED], "outstanding_principal", "RESTRUCTURE")):
            for loan_id, pk, status, amount in model.objects.filter(
                    loan_id__in=by_id, status__in=states).order_by("pk").values_list("loan_id", "pk", "status", field):
                pending.setdefault(str(loan_id), []).append({"decision": str(pk), "kind": kind, "status": status, "amount": str(amount)})
    postings = CollectionFinancialPosting.objects.filter(
        Q(write_off__loan_id__in=by_id) | Q(restructure__loan_id__in=by_id),
        tenant_id=tenant_id, currency=currency, value_date__lte=day,
    ).values("write_off__loan_id", "restructure__loan_id", "write_off_id", "restructure_id", "kind", "reference", "source", "value_date", "amount", "evidence_id")
    by_loan = {}
    for posting in postings:
        restructure_loan = posting.pop("restructure__loan_id")
        loan_id = str(posting.pop("write_off__loan_id") or restructure_loan)
        restructure = posting.pop("restructure_id")
        posting["decision"] = posting.pop("write_off_id") or restructure
        by_loan.setdefault(loan_id, []).append({key: str(value) for key, value in posting.items()})
    acts_by_loan = {}
    for act in WriteOffRelease.objects.filter(tenant_id=tenant_id, write_off__loan_id__in=by_id,
            status=WriteOffRelease.Status.APPROVED, currency=currency, effect_on__lte=day).values(
            "write_off__loan_id", "reference", "effect_on", "amount", "evidence_id", "evidence_version", "evidence_sha256"):
        loan_id = str(act.pop("write_off__loan_id"))
        acts_by_loan.setdefault(loan_id, []).append({key:str(value) for key,value in act.items()})
    for item in rows:
        row = by_id.get(item["loan"])
        if row is None:
            raise ValidationError("Un prêt de l’inventaire historique est introuvable.")
        item.update(observation=str(row["observed"]) if row["observed"] else None,
                    principal=str(row["capital"]) if row["capital"] is not None else None, days_overdue=row["dpd"])
        if row["observed"]:
            item["source"] = "LOCAL" if row["statement"] else "CBS"
        loan_postings = by_loan.get(item["loan"], [])
        item["loss_postings"] = [p for p in loan_postings if p["kind"] != "RESTRUCTURE"]
        item["legal_releases"] = acts_by_loan.get(item["loan"], [])
        item["restructure_postings"] = [p for p in loan_postings if p["kind"] == "RESTRUCTURE"]
        outstanding = pending.get(item["loan"], []) if day == today else item.get("unconfirmed_decisions", [])
        posted = {entry["decision"] for entry in loan_postings}
        item["unconfirmed_decisions"] = [decision for decision in outstanding if decision["decision"] not in posted]
        if any(p["kind"] == CollectionFinancialPosting.Kind.LOSS for p in item["loss_postings"]):
            item["status"] = Loan.Status.DEFAULTED
    return rows


def close_summary(rows, ledger):
    total, counts, pending = Decimal(0), {}, 0
    loss, recovered, waived = Decimal(0), Decimal(0), Decimal(0)
    unconfirmed = {"LOSS": 0, "RESTRUCTURE": 0}
    for row in rows:
        waived += sum(Decimal(act["amount"]) for act in row.get("legal_releases", []))
        for decision in row.get("unconfirmed_decisions", []):
            unconfirmed[decision["kind"]] += 1
        for posting in row.get("loss_postings", []):
            if posting["kind"] == CollectionFinancialPosting.Kind.LOSS:
                loss += Decimal(posting["amount"])
            elif posting["kind"] == CollectionFinancialPosting.Kind.RECOVERY:
                recovered += Decimal(posting["amount"])
        if row["status"] == "CBS_REVIEW":
            pending += 1
        if row["status"] != "ACTIVE":
            continue
        source = counts.setdefault(row["source"], {"loans": 0, "observed": 0, "principal": Decimal(0),
            "par_gt_30": Decimal(0), "par_gt_90": Decimal(0), "par_gt_180": Decimal(0)})
        source["loans"] += 1
        if row["principal"] is None or row["days_overdue"] is None:
            continue
        balance = Decimal(row["principal"])
        total += balance
        source["observed"] += 1
        source["principal"] += balance
        for threshold in (30, 90, 180):
            if row["days_overdue"] > threshold:
                source[f"par_gt_{threshold}"] += balance
    missing = sum(source["loans"] - source["observed"] for source in counts.values())
    sources = {key: {name: str(v) if isinstance(v, Decimal) else v for name, v in values.items()}
               for key, values in counts.items()}
    return {"observed_principal": str(total), "difference": str(total - ledger), "missing": missing,
            "concentrations":portfolio_concentrations(rows, total),
            "booked_loss": str(loss), "post_loss_recovery": str(recovered), "post_loss_waived": str(waived),
            "post_loss_remaining": str(loss-recovered-waived), "unconfirmed_decisions": unconfirmed,
            "pending_reconciliation": pending, "sources": sources,
            "balanced": not missing and not pending and total == ledger}


def portfolio_concentrations(rows, total):
    borrowers, sectors, groups = {}, {}, {}
    unknown = Decimal(0)
    for row in rows:
        if row["status"] != "ACTIVE" or row["principal"] is None or row["days_overdue"] is None:
            continue
        amount = Decimal(row["principal"])
        sector = row.get("sector") or "NON_RENSEIGNE"
        sectors[sector] = sectors.get(sector, Decimal(0)) + amount
        if row.get("borrower"):
            key = (row["borrower"], row.get("client_reference") or row["borrower"])
            borrowers[key] = borrowers.get(key, Decimal(0)) + amount
        else:
            unknown += amount
        for group in row.get("economic_groups", []):
            groups[group] = groups.get(group, Decimal(0)) + amount

    def breakdown(amounts):
        return [{"label":key[-1] if isinstance(key, tuple) else key, "principal":str(amount),
                 "share":str((100 * amount / total).quantize(Decimal(".01"))) if total else None}
                for key, amount in sorted(amounts.items(), key=lambda pair:(-pair[1], pair[0]))]

    return {"sectors":breakdown(sectors), "largest_borrowers":breakdown(borrowers)[:10],
            "economic_groups":breakdown(groups), "unidentified_borrower_principal":str(unknown)}


class PortfolioCloseViewSet(TenantScopedViewSet):
    queryset = PortfolioClose.objects.all()
    serializer_class = CloseDetails
    http_method_names = ["get", "post", "head", "options"]
    action_perms = {"create": ["reporting.add_portfolioclose", "documents.view_document"],
                    "approve": ["reporting.approve_portfolioclose", "documents.view_document"],
                    "evidence_options": ["reporting.add_portfolioclose", "documents.view_document"]}

    def get_serializer_class(self):
        return CloseList if self.action == "list" else CloseDetails

    def initial(self, request, *args, **kwargs):
        super().initial(request, *args, **kwargs)
        if not get_current_tenant_id() or effective_data_scope(request.user) != DataScope.TENANT and not request.user.is_group_level:
            raise PermissionDenied("Un arrêté nécessite un périmètre filiale complet.")

    def proof_queryset(self):
        return visible_documents(Document.objects.all(), get_current_tenant_id(), self.request.user).filter(
            content_type__isnull=True, object_id__isnull=True, verification_status="VERIFIED", verified_by__isnull=False,
        ).exclude(file="").exclude(sha256="")

    @action(detail=False, methods=["get"], url_path="evidence")
    def evidence_options(self, request):
        return self.get_paginated_response(self.paginate_queryset(self.proof_queryset().values("id", "name", "version")))

    @transaction.atomic
    def create(self, request, *args, **kwargs):
        form = CloseInput(data=request.data)
        form.is_valid(raise_exception=True)
        data = dict(form.validated_data)
        tenant_id = get_current_tenant_id()
        tenant = Tenant.objects.select_for_update().get(pk=tenant_id)
        today = timezone.now().astimezone(ZoneInfo(tenant.timezone)).date()
        latest = self.get_queryset().filter(as_of=data["as_of"], currency=data["currency"]).order_by("-version").first()
        expected = data.pop("previous_version")
        if expected != (latest.version if latest else 0):
            raise ValidationError("L’arrêté a changé. Rechargez sa dernière version.")
        if data["as_of"] > today:
            raise ValidationError("La date d’arrêté est future.")
        doc = self.proof_queryset().select_for_update(of=("self",)).filter(pk=data.pop("evidence")).first()
        if not doc or (doc.expiry_date and doc.expiry_date < today) or doc.verified_by_id == request.user.pk:
            raise ValidationError("Choisissez une balance de filiale en GED vérifiée par un tiers.")
        rows = close_inventory(tenant_id, data["currency"], data["as_of"], latest, today=today)
        close = PortfolioClose.objects.create(tenant_id=tenant_id, prepared_by=request.user, evidence=doc,
            evidence_sha256=doc.sha256, evidence_version=doc.version, inventory=rows,
            summary=close_summary(rows, data["ledger_principal"]), version=expected + 1, **data)
        return Response(CloseDetails(close).data, status=201)

    @action(detail=True, methods=["post"])
    @transaction.atomic
    def approve(self, request, pk=None):
        tenant = Tenant.objects.select_for_update().get(pk=get_current_tenant_id())
        close = self.get_object()
        if close.prepared_by_id == request.user.pk:
            raise PermissionDenied("Un autre intervenant doit viser l’arrêté.")
        if self.get_queryset().filter(as_of=close.as_of, currency=close.currency, version__gt=close.version).exists():
            raise ValidationError("Une version plus récente a été préparée.")
        if not close.summary.get("balanced"):
            raise ValidationError("Rapprochez le capital, les situations absentes et les opérations en attente.")
        doc = self.proof_queryset().select_for_update(of=("self",)).filter(pk=close.evidence_id, sha256=close.evidence_sha256,
                                                                          version=close.evidence_version).first()
        if not doc:
            raise ValidationError("La balance de référence doit correspondre à sa version vérifiée.")
        if not close.approved_at:
            today = timezone.now().astimezone(ZoneInfo(tenant.timezone)).date()
            current = close_inventory(tenant.pk, close.currency, close.as_of, close, today=today)
            if current != close.inventory:
                raise ValidationError("L’inventaire ou ses sources ont changé depuis la préparation. Préparez une nouvelle version.")
            close.approved_by, close.approved_at = request.user, timezone.now()
            close.save(update_fields=["approved_by", "approved_at"])
        return Response(CloseDetails(close).data)
