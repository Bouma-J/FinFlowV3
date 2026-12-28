from django.db import transaction
from django.db.models import Prefetch
from django.db.models.deletion import ProtectedError
from rest_framework import status
from rest_framework.decorators import action
from rest_framework.exceptions import ValidationError
from rest_framework.response import Response

from apps.common.access import apply_data_scope, apply_related_data_scope
from apps.common.list_filters import query_param
from apps.common.tenancy import get_current_tenant_id
from apps.common.viewsets import AgencyScopedViewSet
from apps.contracts.access import visible_contract_applications
from apps.contracts.serializers import (
    ContractRevisionSerializer,
    GeneratedContractSerializer,
    SignedContractUploadSerializer,
)

from .models import Surety, SuretyEngagement
from .serializers import (
    SuretyEngagementSerializer,
    SuretyListSerializer,
    SuretySerializer,
)
from .services import (
    active_surety_templates,
    call_engagement,
    generate_engagement_contract,
    release_engagement,
    upload_engagement_signed_contract,
)


class ProtectContractHistoryOnDelete:
    def perform_destroy(self, instance):
        try:
            super().perform_destroy(instance)
        except ProtectedError as exc:
            raise ValidationError(
                "Suppression impossible. Les actes signés ou historisés doivent rester rattachés à la caution."
            ) from exc


class SuretyViewSet(ProtectContractHistoryOnDelete, AgencyScopedViewSet):
    queryset = Surety.objects.select_related("agency").all()
    serializer_class = SuretySerializer
    filterset_fields = ["surety_type", "is_active", "agency"]
    search_fields = [
        "name", "first_name", "last_name", "identifier",
        "national_id", "phone", "email", "activity",
        "company_name", "ifu", "rccm",
        "manager_last_name", "manager_first_name",
    ]
    ordering_fields = ["created_at", "name", "last_name"]

    def get_serializer_class(self):
        if self.action == "list":
            return SuretyListSerializer
        return SuretySerializer

    def get_queryset(self):
        qs = super().get_queryset()
        engagements = SuretyEngagement.objects.filter(
            tenant_id=get_current_tenant_id(),
            application__in=visible_contract_applications(self.request.user),
        ).select_related("application__client", "surety")
        qs = qs.prefetch_related(
            Prefetch("engagements", queryset=engagements, to_attr="visible_engagements")
        )
        if self.action == "list":
            return qs
        return qs.prefetch_related("phones", "documents")


class SuretyEngagementViewSet(ProtectContractHistoryOnDelete, AgencyScopedViewSet):
    queryset = SuretyEngagement.objects.select_related(
        "surety", "application", "application__client"
    )
    serializer_class = SuretyEngagementSerializer
    filterset_fields = ["surety", "application", "status", "engagement_type"]
    agency_field = ""
    owner_field = ""
    action_perms = {
        "release": ["sureties.change_suretyengagement"],
        "call": ["sureties.change_suretyengagement"],
        "generate_contract": ["contracts.add_generatedcontract"],
        "upload_signed": ["contracts.change_generatedcontract"],
        "contract_templates": ["contracts.view_contracttemplate"],
    }

    def get_queryset(self):
        qs = super(AgencyScopedViewSet, self).get_queryset()
        user = self.request.user
        if self.action in {"generate_contract", "upload_signed", "contract_templates"}:
            qs = qs.filter(application__in=visible_contract_applications(user))
        else:
            qs = apply_related_data_scope(qs, user, "application__agency")
        client = query_param(self.request, "client")
        if client:
            qs = qs.filter(application__client_id=client)
        return qs

    def _assert_application_allows_collateral(self, application):
        from apps.credits.access import can_attach_collateral

        if application is None:
            return
        qs = type(application).objects.filter(pk=application.pk, tenant_id=get_current_tenant_id())
        if not apply_data_scope(qs, self.request.user).exists():
            raise ValidationError({"application": "Dossier introuvable dans votre périmètre."})
        if not can_attach_collateral(application, self.request.user):
            raise ValidationError(
                "Impossible de rattacher ou modifier une caution sur un "
                f"dossier « {application.get_status_display()} »."
            )

    def _check_ceiling(self, surety, amount, application, engagement_id=None, *, new_exposure=True):
        qs = Surety.objects.select_for_update().filter(pk=surety.pk, tenant_id=get_current_tenant_id())
        locked = apply_data_scope(qs, self.request.user).first()
        if locked is None:
            raise ValidationError({"surety": "Caution introuvable dans votre périmètre."})
        if not locked.is_active and new_exposure:
            raise ValidationError({"surety": "Une caution inactive ne peut pas prendre de nouvel engagement."})
        if new_exposure and locked.commitment_ceiling:
            totals = locked.committed_by_currency(excluding=engagement_id)
            totals[application.currency] = totals.get(application.currency, 0) + amount
            error = locked.exposure_error(totals, currency=application.currency)
            if error:
                raise ValidationError({"amount": error})

    @transaction.atomic
    def perform_create(self, serializer):
        amount = serializer.validated_data["amount"]
        application = serializer.validated_data["application"]
        application.refresh_from_db(from_queryset=type(application).objects.select_for_update())
        self._assert_application_allows_collateral(application)
        self._check_ceiling(serializer.validated_data["surety"], amount, application)
        serializer.save()

    @transaction.atomic
    def perform_update(self, serializer):
        serializer.instance = SuretyEngagement.objects.select_for_update().get(pk=serializer.instance.pk)
        application = serializer.validated_data.get(
            "application", serializer.instance.application
        )
        application.refresh_from_db(from_queryset=type(application).objects.select_for_update())
        self._assert_application_allows_collateral(application)
        amount = serializer.validated_data.get(
            "amount", serializer.instance.amount
        )
        surety = serializer.validated_data.get(
            "surety", serializer.instance.surety
        )
        previous = serializer.instance
        if previous.application_id != application.pk:
            self._assert_application_allows_collateral(previous.application)
        if previous.status != SuretyEngagement.Status.RELEASED:
            self._check_ceiling(
                surety, amount, application, previous.pk,
                new_exposure=(surety.pk != previous.surety_id or amount > previous.amount or application.pk != previous.application_id),
            )
        elif (amount, surety.pk, application.pk) != (previous.amount, previous.surety_id, previous.application_id):
            raise ValidationError("Un engagement libéré conserve son montant, sa caution et son dossier.")
        if (amount != previous.amount or surety.pk != previous.surety_id
            or application.pk != previous.application_id
            or serializer.validated_data.get("engagement_type", previous.engagement_type) != previous.engagement_type):
            from apps.contracts.models import GeneratedContract
            previous.generated_contracts.exclude(status=GeneratedContract.Status.CANCELLED).update(
                status=GeneratedContract.Status.CANCELLED
            )
            serializer.validated_data["signed_date"] = None
        super().perform_update(serializer)

    @action(detail=True, methods=["post"])
    def release(self, request, pk=None):
        engagement = self.get_object()
        comment = (request.data.get("comment") or "").strip()
        updated = release_engagement(
            engagement, user=request.user, comment=comment
        )
        return Response(self.get_serializer(updated).data)

    @action(detail=True, methods=["post"])
    def call(self, request, pk=None):
        engagement = self.get_object()
        comment = (request.data.get("comment") or "").strip()
        updated = call_engagement(
            engagement, user=request.user, comment=comment
        )
        return Response(self.get_serializer(updated).data)

    @action(detail=True, methods=["get"])
    def contract_templates(self, request, pk=None):
        """Modèles SURETY applicables au dossier de l'engagement."""
        from apps.contracts.serializers import ContractTemplateSerializer

        engagement = self.get_object()
        return Response(ContractTemplateSerializer(
            active_surety_templates(engagement), many=True, context=self.get_serializer_context()
        ).data)

    @action(detail=True, methods=["post"])
    def generate_contract(self, request, pk=None):
        engagement = self.get_object()
        revision = ContractRevisionSerializer(data=request.data)
        revision.is_valid(raise_exception=True)
        replaces = revision.validated_data.get("replaces")
        reason = revision.validated_data["revision_reason"]
        signatory_ids = [str(key) for key in revision.validated_data.get("signatory_ids", [])]
        surety_signatory_ids = [str(key) for key in revision.validated_data.get("surety_signatory_ids", [])]
        template_id = request.data.get("template")
        extra_values = request.data.get("extra_values", {})
        if isinstance(extra_values, str):
            import json

            try:
                extra_values = json.loads(extra_values)
            except json.JSONDecodeError as exc:
                raise ValidationError({"extra_values": "Les valeurs manuelles doivent former un objet JSON valide."}) from exc
        if not isinstance(extra_values, dict):
            raise ValidationError({"extra_values": "Fournissez les valeurs manuelles sous forme d’objet."})

        sync = str(request.query_params.get("sync", "")).lower() in (
            "1",
            "true",
            "yes",
        )
        if not sync:
            from apps.contracts.context import build_context
            from apps.contracts.rendering import inspect_contract
            from apps.contracts.tasks import generate_contract_task
            from apps.contracts.versions import validate_contract_revision
            from apps.sureties.services import _pick_surety_template

            template = _pick_surety_template(
                engagement,
                str(template_id) if template_id else None,
            )
            validate_contract_revision(engagement.application, template, engagement, request.user, replaces, reason)
            context = build_context(
                engagement.application, extra_values, template=template, primary_engagement=engagement,
                signatory_ids=signatory_ids,
                surety_signatory_ids=surety_signatory_ids,
            )
            inspect_contract(template, context)
            task = generate_contract_task.delay(
                str(engagement.application_id),
                str(template.id),
                str(request.user.id),
                extra_values,
                str(engagement.tenant_id or engagement.application.tenant_id),
                str(engagement.id),
                str(replaces) if replaces else None,
                reason,
                signatory_ids=signatory_ids,
                surety_signatory_ids=surety_signatory_ids,
            )
            from apps.common.scoped import track_async_task

            track_async_task(task.id, request.user.id)
            return Response(
                {
                    "task_id": task.id,
                    "status": "queued",
                    "detail": "Génération du contrat de caution en file d'attente.",
                },
                status=status.HTTP_202_ACCEPTED,
            )

        gc = generate_engagement_contract(
            engagement,
            user=request.user,
            template_id=str(template_id) if template_id else None,
            extra_values=extra_values,
            replaces=replaces,
            revision_reason=reason,
            signatory_ids=signatory_ids,
            surety_signatory_ids=surety_signatory_ids,
        )
        return Response(
            GeneratedContractSerializer(
                gc, context=self.get_serializer_context()
            ).data,
            status=status.HTTP_201_CREATED,
        )

    @action(detail=True, methods=["post"])
    def upload_signed(self, request, pk=None):
        engagement = self.get_object()
        serializer = SignedContractUploadSerializer(data=request.data, context=self.get_serializer_context())
        serializer.is_valid(raise_exception=True)
        gc = upload_engagement_signed_contract(
            engagement,
            user=request.user,
            **serializer.validated_data,
        )
        return Response(
            GeneratedContractSerializer(
                gc, context=self.get_serializer_context()
            ).data
        )
