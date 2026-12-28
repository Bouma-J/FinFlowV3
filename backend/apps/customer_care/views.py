import csv
from datetime import date, timedelta
from zoneinfo import ZoneInfo

from dateutil.relativedelta import relativedelta
from django.db import transaction
from django.http import HttpResponse
from django.utils import timezone
from rest_framework import serializers
from rest_framework.decorators import action
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.response import Response

from apps.common.access import DataScope, apply_data_scope, effective_data_scope, get_user_agency_ids, user_has_agency_access
from apps.common.tenancy import get_current_tenant_id
from apps.common.viewsets import TenantScopedViewSet
from apps.credits.models import CreditApplication
from apps.tenants.models import Agency, Tenant
from .models import Complaint, ComplaintEvent, ComplaintPolicy


class PolicySerializer(serializers.ModelSerializer):
    class Meta:
        model = ComplaintPolicy
        fields = ["id", "reference", "effective_from", "framework", "receipt_days", "credit_days",
                  "payment_days", "response_from_receipt", "prepared_by", "approved_by", "approved_at"]
        read_only_fields = ["id", "prepared_by", "approved_by", "approved_at"]

    def validate(self, data):
        if data["framework"] == "UMOA_2027" and (
                data["effective_from"] < date(2027, 1, 1) or data["receipt_days"] > 7 or data["payment_days"] > 10
                or not data.get("response_from_receipt", True)):
            raise ValidationError("Vérifiez la date d’effet, le délai du récépissé, les paiements et l’origine du délai de réponse.")
        return data


class ComplaintPolicyViewSet(TenantScopedViewSet):
    queryset = ComplaintPolicy.objects.all()
    serializer_class = PolicySerializer
    http_method_names = ["get", "post", "head", "options"]
    action_perms = {"approve": ["customer_care.approve_complaintpolicy"],
                    "revise": ["customer_care.add_complaintpolicy", "customer_care.view_complaintpolicy"]}

    def initial(self, request, *args, **kwargs):
        super().initial(request, *args, **kwargs)
        if not get_current_tenant_id():
            raise ValidationError("Sélectionnez une filiale.")
        if not request.user.is_group_level and effective_data_scope(request.user) != DataScope.TENANT:
            raise PermissionDenied("La politique s'administre au niveau de la filiale.")

    @transaction.atomic
    def perform_create(self, serializer):
        tenant = Tenant.objects.select_for_update().get(pk=get_current_tenant_id())
        if ComplaintPolicy.objects.filter(effective_from=serializer.validated_data["effective_from"]).exists():
            raise ValidationError("Une politique existe déjà pour cette date.")
        serializer.save(tenant=tenant, prepared_by=self.request.user)

    @action(detail=True, methods=["post"])
    @transaction.atomic
    def approve(self, request, pk=None):
        row = self.get_queryset().select_for_update().get(pk=self.get_object().pk)
        if row.prepared_by_id == request.user.pk:
            raise PermissionDenied("Un autre utilisateur doit valider la politique.")
        if not row.approved_by_id:
            row.approved_by, row.approved_at = request.user, timezone.now()
            row.save(update_fields=["approved_by", "approved_at"])
        return Response(self.get_serializer(row).data)

    @action(detail=True, methods=["post"])
    @transaction.atomic
    def revise(self, request, pk=None):
        tenant = Tenant.objects.select_for_update().get(pk=get_current_tenant_id())
        row = self.get_queryset().select_for_update().get(pk=self.get_object().pk)
        if row.prepared_by_id != request.user.pk:
            raise PermissionDenied("Seul le préparateur peut corriger son projet de politique.")
        if row.approved_at:
            raise ValidationError("Publiez une nouvelle version à une autre date d’effet.")
        form = self.get_serializer(row, data=request.data)
        form.is_valid(raise_exception=True)
        if ComplaintPolicy.objects.filter(tenant=tenant, effective_from=form.validated_data["effective_from"]).exclude(pk=row.pk).exists():
            raise ValidationError("Une autre politique existe déjà pour cette date.")
        form.save()
        return Response(form.data)


class EventSerializer(serializers.ModelSerializer):
    class Meta:
        model = ComplaintEvent
        fields = ["kind", "occurred_at", "reference", "note", "actor", "created_at"]
        read_only_fields = ["actor", "created_at"]
        validators = []


class ComplaintSerializer(serializers.ModelSerializer):
    events = EventSerializer(many=True, read_only=True)
    application = serializers.UUIDField(source="application_id", required=False, allow_null=True)
    intake_agency = serializers.UUIDField(write_only=True, required=False)
    deadlines = serializers.SerializerMethodField()

    def get_deadlines(self, obj):
        zone = ZoneInfo(obj.tenant.timezone)
        today = timezone.now().astimezone(zone).date()
        history = list(obj.events.all())
        result = {}
        for key, kind, due in (("receipt", "RECEIPT", obj.receipt_due), ("response", "RESPONSE", obj.response_due)):
            event = next((e for e in history if e.kind == kind), None)
            actual = event.occurred_at.astimezone(zone).date() if event else today
            result[key] = None if due is None else {"delivered": event is not None, "late_days": max(0, (actual-due).days)}
        return result

    class Meta:
        model = Complaint
        fields = ["id", "application", "agency", "intake_agency", "claimant_reference", "service", "channel", "subject", "filed_at",
                  "receipt_due", "response_due", "policy", "created_by", "status", "created_at", "events", "deadlines"]
        read_only_fields = ["agency", "receipt_due", "response_due", "policy", "created_by", "status", "created_at"]


def due_date(policy, start, service):
    if service == "PAYMENT":
        return start + timedelta(days=policy.payment_days)
    month = start + relativedelta(months=1)
    if policy.credit_days is None:
        return month
    configured = start + timedelta(days=policy.credit_days)
    return min(month, configured) if policy.framework == "UMOA_2027" else configured


class ComplaintViewSet(TenantScopedViewSet):
    queryset = Complaint.objects.select_related("tenant", "policy", "application").prefetch_related("events")
    serializer_class = ComplaintSerializer
    http_method_names = ["get", "post", "head", "options"]
    action_perms = {"record": ["customer_care.view_complaint"], "apply_policy": ["customer_care.respond_complaint", "customer_care.view_complaint"],
                    "export": ["customer_care.export_complaint","customer_care.view_complaint"]}

    def get_queryset(self):
        qs = apply_data_scope(super().get_queryset(), self.request.user)
        if self.action in ("list", "export") and self.request.query_params.get("status"):
            qs = qs.filter(status=self.request.query_params["status"])
        if self.action in ("list", "export") and self.request.query_params.get("dossier"):
            uid = serializers.UUIDField().run_validation(self.request.query_params["dossier"])
            qs = qs.filter(application_id=uid)
        return qs

    @transaction.atomic
    def perform_create(self, serializer):
        tenant_id = get_current_tenant_id()
        if not tenant_id:
            raise ValidationError("Sélectionnez une filiale.")
        user, data = self.request.user, serializer.validated_data
        tenant = Tenant.objects.get(pk=tenant_id)
        filed = data["filed_at"]
        if filed > timezone.now():
            raise ValidationError("La date de dépôt est future.")
        day = filed.astimezone(ZoneInfo(tenant.timezone)).date()
        requested_agency = data.pop("intake_agency", None)
        agency_id = user.agency_id if user.tenant_id == tenant.pk else None
        if data.get("application_id"):
            qs = apply_data_scope(CreditApplication.all_tenants.filter(tenant_id=tenant_id), user)
            app = qs.filter(pk=data["application_id"]).first() if user.has_perm("credits.view_creditapplication") else None
            if not app:
                raise ValidationError("Le dossier indiqué n’est pas accessible dans votre périmètre.")
            agency_id = app.agency_id
        elif requested_agency:
            if not user_has_agency_access(user, requested_agency) or not Agency.objects.filter(tenant=tenant, pk=requested_agency).exists():
                raise ValidationError("Choisissez une agence accessible dans cette filiale.")
            agency_id = requested_agency
        elif not agency_id and not user.is_group_level and effective_data_scope(user) == DataScope.AGENCY:
            choices = get_user_agency_ids(user)
            if len(choices) != 1:
                raise ValidationError("Renseignez une agence de dépôt de votre périmètre.")
            agency_id = choices[0]
        policy = ComplaintPolicy.objects.filter(tenant=tenant, approved_at__isnull=False, effective_from__lte=day).first()
        serializer.save(tenant=tenant, created_by=user, agency_id=agency_id, policy=policy,
                        receipt_due=day+timedelta(days=policy.receipt_days) if policy else None,
                        response_due=due_date(policy, day, data["service"]) if policy and not policy.response_from_receipt else None)

    @action(detail=True, methods=["post"], url_path="apply-policy")
    @transaction.atomic
    def apply_policy(self, request, pk=None):
        record = self.get_queryset().select_for_update(of=("self",)).get(pk=self.get_object().pk)
        if not record.policy_id:
            zone = ZoneInfo(record.tenant.timezone)
            day = record.filed_at.astimezone(zone).date()
            policy = ComplaintPolicy.objects.filter(tenant_id=record.tenant_id, approved_at__isnull=False, effective_from__lte=day).first()
            if not policy:
                raise ValidationError("Aucune politique validée ne couvre la date du dépôt.")
            record.policy = policy
            record.receipt_due = day + timedelta(days=policy.receipt_days)
            receipt = record.events.filter(kind="RECEIPT").first()
            start = receipt.occurred_at.astimezone(zone).date() if receipt and policy.response_from_receipt else day
            record.response_due = due_date(policy, start, record.service) if receipt or not policy.response_from_receipt else None
            record.save(update_fields=["policy", "receipt_due", "response_due", "updated_at"])
        return Response(self.get_serializer(record).data)

    @action(detail=True, methods=["post"])
    @transaction.atomic
    def record(self, request, pk=None):
        complaint = self.get_queryset().select_for_update(of=("self",)).get(pk=self.get_object().pk)
        serializer = EventSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        event = serializer.validated_data
        kind, stamp = event["kind"], event["occurred_at"]
        decide = kind in ("RESPONSE", "CLOSE")
        right = "respond_complaint" if decide else "add_complaint"
        if not request.user.has_perm("customer_care."+right):
            raise PermissionDenied("Habilitation insuffisante pour cette étape.")
        app = complaint.application
        if decide and request.user.pk in {complaint.created_by_id, getattr(app, "created_by_id", None), getattr(app, "submitted_by_id", None)}:
            raise PermissionDenied("Le traitement doit être indépendant de l’agent qui a reçu la plainte ou instruit le crédit.")
        ref = event["reference"].strip()
        exists = complaint.events.filter(kind=kind, reference=ref).first()
        if exists:
            if (exists.occurred_at, exists.note) != (stamp, event["note"]):
                raise ValidationError("Cette référence désigne déjà un événement différent.")
            return Response(self.get_serializer(complaint).data)
        last = complaint.events.order_by("-occurred_at", "-created_at").first()
        if not (last.occurred_at if last else complaint.filed_at) <= stamp <= timezone.now():
            raise ValidationError("Les dates doivent suivre la chronologie du dossier et précéder l’enregistrement.")
        allowed = {"RECEIPT": ("FILED", "APPEALED"), "RESPONSE": ("RECEIVED", "APPEALED"), "APPEAL": ("FILED","RECEIVED","ANSWERED","CLOSED"), "CLOSE": ("ANSWERED",)}
        if complaint.status not in allowed[kind]:
            raise ValidationError("Cette étape est incompatible avec l’état de la réclamation.")
        if kind == "RECEIPT":
            if complaint.events.filter(kind=kind).exists():
                raise ValidationError("Le récépissé a déjà été enregistré.")
            if complaint.policy and complaint.policy.response_from_receipt:
                complaint.response_due = due_date(complaint.policy, stamp.astimezone(ZoneInfo(complaint.tenant.timezone)).date(), complaint.service)
        if kind == "RESPONSE" and not complaint.events.filter(kind="RECEIPT").exists():
            raise ValidationError("Enregistrez la remise du récépissé avant la réponse.")
        ComplaintEvent.objects.create(tenant_id=complaint.tenant_id, complaint=complaint, actor=request.user, **event)
        if not (kind == "RECEIPT" and complaint.status == "APPEALED"):
            complaint.status = {"RECEIPT":"RECEIVED", "RESPONSE":"ANSWERED", "APPEAL":"APPEALED", "CLOSE":"CLOSED"}[kind]
        complaint.save(update_fields=["status", "response_due", "updated_at"])
        complaint._prefetched_objects_cache = {}
        return Response(self.get_serializer(complaint).data)

    @action(detail=False, methods=["get"])
    def export(self, request):
        response = HttpResponse(content_type="text/csv; charset=utf-8")
        response["Content-Disposition"] = 'attachment; filename="reclamations.csv"'
        response.write("\ufeff")
        writer = csv.writer(response, delimiter=";")
        writer.writerow(["Réclamation", "Dossier", "Référence réclamant", "Service", "Dépôt", "Objet", "Statut",
                         "Limite récépissé", "Limite réponse", "Étape", "Date", "Référence de remise", "Suite donnée"])
        for complaint in self.get_queryset().iterator(chunk_size=250):
            base = [complaint.pk, complaint.application_id, complaint.claimant_reference, complaint.service, complaint.filed_at,
                    complaint.subject, complaint.status, complaint.receipt_due, complaint.response_due]
            for event in list(complaint.events.all()) or [None]:
                values = base + ([event.kind, event.occurred_at, event.reference, event.note] if event else ["", "", "", ""])
                writer.writerow(["'"+v if isinstance(v,str) and v.lstrip().startswith(("=", "+", "-", "@")) else v for v in values])
        return response
