import io

from django.contrib.contenttypes.models import ContentType
from django.db import transaction
from django.http import FileResponse
from django.db.models.deletion import ProtectedError
from django.shortcuts import get_object_or_404
from django.utils import timezone
from rest_framework import status, viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response

from apps.audit.models import AuditLog
from apps.common.list_filters import apply_gestionnaire, query_param
from apps.common.permissions import HasModelPermission, MustChangePasswordGate, is_configuration_administrator
from apps.common.scoped import get_for_tenant
from apps.common.tenancy import get_current_tenant_id
from apps.common.viewsets import (
    AgencyScopedViewSet,
    TenantContextMixin,
    TenantScopedReadOnlyViewSet,
    TenantScopedViewSet,
)
from apps.workflow.models import ApprovalTask, WorkflowInstance
from apps.workflow.services import WorkflowError

from .models import (
    AnalysisThreshold,
    CreditApplication,
    CreditDocument,
    CreditInstructionPolicy,
    FieldVisit,
    FinancialAnalysis,
    Loan,
)
from .serializers import (
    AnalysisThresholdSerializer,
    CreditApplicationListSerializer,
    CreditApplicationSerializer,
    CreditDocumentSerializer,
    CreditInstructionPolicySerializer,
    FieldVisitSerializer,
    FinancialAnalysisSerializer,
    LoanSerializer,
    SimulationSerializer,
)
from .services import (
    cancel_application,
    cancel_disbursement_request,
    cancel_submission,
    compute_amortization_schedule,
    disburse_application,
    request_disbursement,
    submit_application,
)


from .write_receipts import CreditWriteReceiptMixin


class CreditApplicationViewSet(CreditWriteReceiptMixin, AgencyScopedViewSet):
    queryset = CreditApplication.objects.select_related(
        "client", "product", "agency", "loan", "loan__collection_case"
    ).all()
    serializer_class = CreditApplicationSerializer
    permission_classes = [IsAuthenticated, MustChangePasswordGate, HasModelPermission]
    enforce_model_permissions = True
    action_perms = {
        "simulate": ["credits.view_creditapplication"],
        "submit": ["credits.change_creditapplication"],
        "cancel_submission": ["credits.change_creditapplication"],
        "request_disburse": ["credits.initiate_disburse_creditapplication"],
        # Initiateur ou valideur (contrôle OR dans l'action).
        "cancel_disburse_request": [],
        "disburse": ["credits.disburse_creditapplication"],
        "reconcile_cbs": ["credits.authorize_setup_creditapplication", "documents.view_document"],
        "setup_review": ["credits.view_creditapplication"],
        "authorize_setup": ["credits.authorize_setup_creditapplication"],
        "record_offer_receipt": ["credits.change_creditapplication", "documents.view_document"],
        "offer_quote": ["credits.view_creditapplication"],
        "revoke_setup_authorization": ["credits.authorize_setup_creditapplication"],
        "request_setup_complements": ["credits.review_setup_creditapplication"],
        "reexamine": ["credits.change_creditapplication"],
        "timeline": ["credits.view_creditapplication"],
        "collateral_summary": ["credits.view_creditapplication"],
        "forecast_calendar": ["credits.view_creditapplication"],
        "schedule": ["credits.view_creditapplication"],
        "readiness": ["credits.view_creditapplication"],
        "configuration": ["credits.view_creditapplication"],
        "configuration_context": ["credits.view_creditapplication"],
        "cancel": ["credits.change_creditapplication"],
        "renewable_guarantees": ["credits.view_creditapplication", "guarantees.view_guarantee"],
        "renew_guarantee": [
            "credits.change_creditapplication",
            "guarantees.add_guarantee",
            "guarantees.view_guarantee",
        ],
        "cbs_situation": ["credits.view_creditapplication"],
        "exposure": ["credits.view_creditapplication", "credits.view_creditexposureobservation"],
        "export_pdf": ["credits.view_creditapplication"],
        "client_credits": ["credits.view_creditapplication"],
    }
    filterset_fields = [
        "status", "client", "product", "agency", "currency", "risk_level",
    ]
    search_fields = [
        "reference", "client__reference", "client__last_name",
        "client__first_name", "client__company_name",
    ]
    ordering_fields = ["created_at", "amount_requested", "status"]

    def get_queryset(self):
        qs = super().get_queryset()
        qs = apply_gestionnaire(qs, self.request, "created_by_id", "submitted_by_id")
        if self.action == "list":
            return qs.select_related(
                "client", "product", "agency", "created_by", "submitted_by"
            )
        return qs.select_related(
            "client", "product", "agency", "created_by", "submitted_by", "loan"
        ).prefetch_related("stock_photos", "documents", "extra_fees", "external_accounts")

    def get_serializer_class(self):
        if self.action == "list":
            return CreditApplicationListSerializer
        return CreditApplicationSerializer

    @staticmethod
    def _assert_is_creator(application, user, action_label):
        """N'autorise l'action qu'au créateur du dossier (ou à un administrateur)."""
        from apps.accounts.capabilities import is_tenant_administrator

        if getattr(user, "is_superuser", False) or is_tenant_administrator(user):
            return
        if application.created_by_id and application.created_by_id == user.id:
            return
        raise PermissionDenied(
            f"Seul le créateur du dossier peut {action_label}."
        )

    @staticmethod
    def _assert_is_submitter(application, user):
        """N'autorise l'annulation qu'à l'auteur de la soumission (ou un administrateur)."""
        from apps.accounts.capabilities import is_tenant_administrator

        if getattr(user, "is_superuser", False) or is_tenant_administrator(user):
            return
        submitter_id = application.submitted_by_id or application.created_by_id
        if submitter_id and submitter_id == user.id:
            return
        raise PermissionDenied(
            "Seul le profil ayant soumis le dossier peut annuler la soumission."
        )

    # Statuts autorisant la modification (hors circuit d'approbation).
    EDITABLE_STATUSES = (
        CreditApplication.Status.DRAFT,
        CreditApplication.Status.RETURNED,
    )

    def destroy(self, request, *args, **kwargs):
        application = self.get_object()
        try:
            with transaction.atomic():
                # Même ordre de verrouillage que le dépôt d'un acte signé.
                application = get_object_or_404(
                    CreditApplication.objects.select_for_update(), pk=application.pk
                )
                self._assert_is_creator(application, request.user, "le supprimer")
                if application.status != CreditApplication.Status.DRAFT:
                    raise ValidationError(
                        "Seul un dossier en brouillon (non soumis) peut être supprimé. "
                        "Annulez d'abord la soumission si nécessaire."
                    )
                # Les engagements de caution saisis dans le brouillon lui
                # appartiennent : ils sont supprimés en même temps que le dossier.
                application.surety_engagements.all().delete()
                application.delete()
        except ProtectedError as exc:
            from apps.contracts.models import GeneratedContract

            if any(isinstance(obj, GeneratedContract) for obj in exc.protected_objects):
                raise ValidationError(
                    "Ce dossier conserve un acte signé ou historisé. Sa suppression est impossible."
                ) from exc
            # Filet de sécurité : si un objet protégé subsiste (p. ex. un prêt),
            # on renvoie un message explicite plutôt qu'une erreur 500.
            labels = sorted(
                {
                    str(type(obj)._meta.verbose_name)
                    for obj in exc.protected_objects
                }
            )
            detail = ", ".join(labels) if labels else "des éléments liés"
            raise ValidationError(
                "Suppression impossible : ce dossier est encore rattaché à "
                f"{detail}. Ces éléments doivent être retirés au préalable."
            )
        return Response(status=status.HTTP_204_NO_CONTENT)

    def _assert_editable(self, application):
        if application.status not in self.EDITABLE_STATUSES:
            raise ValidationError(
                "Ce dossier ne peut plus être modifié dans son état actuel "
                f"(« {application.get_status_display()} »). Annulez d'abord la "
                "soumission pour le repasser en brouillon."
            )

    def update(self, request, *args, **kwargs):
        application = self.get_object()
        self._assert_editable(application)
        self._assert_is_creator(
            application, request.user, "modifier ce dossier"
        )
        return super().update(request, *args, **kwargs)

    def partial_update(self, request, *args, **kwargs):
        application = self.get_object()
        self._assert_editable(application)
        self._assert_is_creator(
            application, request.user, "modifier ce dossier"
        )
        return super().partial_update(request, *args, **kwargs)

    def perform_update(self, serializer):
        super().perform_update(serializer)
        from .analysis_validation import refresh_reference_analysis

        refresh_reference_analysis(serializer.instance)

    @action(detail=True, methods=["post"])
    def submit(self, request, pk=None):
        """Soumet le dossier et démarre le circuit d'approbation."""
        application = self.get_object()
        self._assert_is_creator(
            application, request.user, "le soumettre dans le circuit"
        )
        try:
            submit_application(application, request.user)
        except WorkflowError as exc:
            raise ValidationError(str(exc))
        return Response(self.get_serializer(application).data)

    @action(detail=True, methods=["post"])
    def cancel_submission(self, request, pk=None):
        """Annule la soumission et repasse le dossier en brouillon."""
        application = self.get_object()
        self._assert_is_submitter(application, request.user)
        try:
            cancel_submission(application, request.user)
        except WorkflowError as exc:
            raise ValidationError(str(exc))
        return Response(self.get_serializer(application).data)

    @action(detail=True, methods=["get"], url_path="collateral-summary")
    def collateral_summary(self, request, pk=None):
        """Synthèse garanties réelles + cautions (piliers séparés) pour l'analyse."""
        from .collateral import build_collateral_summary

        application = self.get_object()
        return Response(build_collateral_summary(application))

    @action(detail=True, methods=["get"])
    def schedule(self, request, pk=None):
        from .governance import plain
        from .simulation import dossier_schedule

        schedule = dossier_schedule(self.get_object())
        for row in schedule["rows"]:
            row.pop("status", None)
        return Response(plain(schedule))

    @action(detail=True, methods=["get"], url_path="forecast-calendar")
    def forecast_calendar(self, request, pk=None):
        """Simule le service mensuel avec les conditions et conventions de ce dossier."""
        from rest_framework import serializers
        from .analytics import monthly_contract_calendar

        application = self.get_object()
        profile = request.query_params.get("individual_profile", "")
        if profile not in {"", "SALARIE", "INDEPENDANT", "MIXTE"}:
            raise ValidationError("Profil particulier invalide.")
        analysis = FinancialAnalysis(application=application, individual_profile=profile)
        if request.query_params.get("analysis_id"):
            identifier = serializers.UUIDField().run_validation(request.query_params["analysis_id"])
            analysis.created_at = application.financial_analyses.filter(pk=identifier).values_list("created_at", flat=True).first()
            if analysis.created_at is None:
                raise ValidationError("Analyse introuvable dans ce dossier.")
        if request.query_params.get("analysis_date"):
            analysis.analysis_date = serializers.DateField().run_validation(request.query_params["analysis_date"])
        schedule = analysis._compute_loan_schedule()
        if not schedule:
            raise ValidationError("L'échéancier est incalculable. Vérifiez les conditions du dossier.")
        calendar = monthly_contract_calendar(schedule, analysis._financial_schedule_origin)
        return Response([{"month": month, "new_service": format(due, "f")} for month, due in calendar.items()])

    @action(detail=True, methods=["get"])
    def readiness(self, request, pk=None):
        """Checklist de readiness avant soumission (selon politique filiale)."""
        from .instruction_policy import build_readiness

        application = self.get_object()
        return Response(build_readiness(application))

    @action(detail=False, methods=["get"], url_path="client-credits")
    def client_credits(self, request):
        """Crédits déjà mis en place pour le client choisi, vérifiés au CBS."""
        from apps.clients.models import Client
        from apps.common.access import apply_data_scope

        from .client_credits import received_credits

        client_id = request.query_params.get("client")
        if not client_id:
            raise ValidationError({"client": "Choisissez un client."})
        client = get_for_tenant(Client, client_id, error_field="client")
        visible = apply_data_scope(
            Client.all_tenants.filter(pk=client.pk, tenant_id=client.tenant_id),
            request.user,
        )
        if not visible.exists():
            raise PermissionDenied("Ce client est hors de votre périmètre.")
        exclude = request.query_params.get("exclude") or None
        if exclude:
            get_for_tenant(CreditApplication, exclude, error_field="exclude")
        tenant_id = get_current_tenant_id() or client.tenant_id
        return Response(received_credits(
            client=client,
            tenant_id=tenant_id,
            exclude_application_id=exclude,
        ))

    @action(detail=True, methods=["get"])
    def exposure(self, request, pk=None):
        from apps.clients.models import Client
        from apps.common.access import apply_data_scope
        from .exposure import exposure_assessment
        application = self.get_object()
        result = exposure_assessment(application)
        visible = {str(pk) for pk in apply_data_scope(
            Client.all_tenants.filter(tenant_id=application.tenant_id), request.user,
        ).values_list("pk", flat=True)}
        restricted = any(row["client"] not in visible for row in result["members"])
        result["members"] = [row for row in result["members"] if row["client"] in visible]
        result["restricted"] = restricted
        if restricted:
            result["group_total"] = None
            result["note"] += " Certaines relations sont hors de votre périmètre ; le total du groupe et leurs détails sont réservés aux utilisateurs habilités. Les contrôles serveur portent sur l'ensemble du groupe."
        return Response(result)

    @action(detail=True, methods=["get"])
    def configuration(self, request, pk=None):
        from apps.configuration.catalog import ANALYSIS_FIELDS
        from apps.configuration.services import application_configuration
        from apps.corebanking.disbursement import requires_financing_object

        profile = request.query_params.get("individual_profile")
        if profile is not None and profile not in {"", "SALARIE", "INDEPENDANT", "MIXTE"}:
            raise ValidationError("Profil particulier invalide.")
        application = self.get_object()
        result = application_configuration(application, individual_profile=profile)
        result["financing_object_required"] = requires_financing_object(
            application.tenant_id
        )
        result["required_labels"] = {key: str(ANALYSIS_FIELDS[key].verbose_name)
                                     for key in result["analysis"]["required_fields"]}
        return Response(result)

    @action(detail=False, methods=["get"], url_path="configuration-context")
    def configuration_context(self, request):
        from django.core.exceptions import ValidationError as DjangoValidationError
        from apps.catalog.models import CreditProduct
        from apps.common.access import user_has_agency_access
        from apps.configuration.services import resolve_context
        from apps.corebanking.disbursement import requires_financing_object
        from apps.tenants.models import Agency

        tenant_id = get_current_tenant_id()
        if not tenant_id:
            raise ValidationError("Sélectionnez une filiale.")
        context = {key: request.query_params.get(key, "") or ""
                   for key in ("product", "agency", "client_type", "individual_profile")}
        if context["client_type"] not in {"", "INDIVIDUAL", "CORPORATE", "PROFESSIONAL"} or context["individual_profile"] not in {"", "SALARIE", "INDEPENDANT", "MIXTE"}:
            raise ValidationError("Profil de clientèle invalide.")
        if context["individual_profile"] and context["client_type"] != "INDIVIDUAL":
            raise ValidationError("Le profil particulier nécessite une personne physique.")
        for key, model in (("product", CreditProduct), ("agency", Agency)):
            if context[key]:
                try:
                    get_for_tenant(model, context[key])
                except (DjangoValidationError, ValueError) as exc:
                    raise ValidationError({key: "Référence invalide."}) from exc
        if context["agency"] and not user_has_agency_access(request.user, context["agency"]):
            raise PermissionDenied("Cette agence n'est pas dans votre périmètre.")
        result = resolve_context(tenant_id, context)
        result["financing_object_required"] = requires_financing_object(tenant_id)
        return Response(result)

    @action(detail=True, methods=["post"])
    def cancel(self, request, pk=None):
        """Annulation formelle du dossier (statut CANCELLED), si politique active."""
        application = self.get_object()
        self._assert_is_creator(
            application, request.user, "annuler ce dossier"
        )
        try:
            cancel_application(application, request.user)
        except WorkflowError as exc:
            raise ValidationError(str(exc))
        return Response(self.get_serializer(application).data)

    @action(detail=True, methods=["get"], url_path="export-pdf")
    def export_pdf(self, request, pk=None):
        """Télécharge le dossier de crédit en PDF, à la charte de la filiale."""
        application = self.get_object()
        from .dossier_pdf import build_dossier_pdf

        payload = build_dossier_pdf(application, request.user)
        reference = (application.reference or str(application.pk)[:8]).replace("/", "-")
        return FileResponse(
            io.BytesIO(payload),
            as_attachment=True,
            filename=f"dossier-{reference}.pdf",
            content_type="application/pdf",
        )

    @action(detail=True, methods=["get"])
    def timeline(self, request, pk=None):
        """Chronologie (piste d'audit) des évènements clés du dossier."""
        application = self.get_object()
        events = []

        # Création du dossier.
        creator = application.created_by
        events.append({
            "timestamp": application.created_at.isoformat(),
            "kind": "CREATION",
            "event": "CREATED",
            "actor": str(creator) if creator else None,
            "comment": "",
            "step": None,
        })

        # Évènements de workflow explicites (soumission, annulation, renvois…).
        wf_logs = AuditLog.objects.filter(
            action=AuditLog.Action.WORKFLOW,
            model_label=application._meta.label,
            object_id=str(application.pk),
        ).select_related("user")
        for log in wf_logs:
            events.append({
                "timestamp": log.timestamp.isoformat(),
                "kind": "WORKFLOW",
                "event": (log.changes or {}).get("event", "WORKFLOW"),
                "actor": str(log.user) if log.user else None,
                "comment": (log.changes or {}).get("detail", ""),
                "step": None,
            })

        # Décisions prises sur les étapes d'approbation.
        ct = ContentType.objects.get_for_model(CreditApplication)
        instance_ids = WorkflowInstance.all_tenants.filter(
            content_type=ct, object_id=application.pk
        ).values_list("id", flat=True)
        tasks = (
            ApprovalTask.all_tenants.filter(
                instance_id__in=list(instance_ids),
                acted_at__isnull=False,
            )
            .select_related("step", "acted_by")
            .order_by("acted_at")
        )
        for task in tasks:
            events.append({
                "timestamp": task.acted_at.isoformat(),
                "kind": "DECISION",
                "event": task.status,
                "actor": str(task.acted_by) if task.acted_by else None,
                "comment": task.decision_comment or "",
                "authority_exception": (task.decision_snapshot or {}).get("authority_exception"),
                "opinion_divergence": (task.decision_snapshot or {}).get("opinion_divergence"),
                "step": task.step.name if task.step_id else None,
                "opinion": task.opinion or None,
            })

        events.sort(key=lambda e: e["timestamp"])
        return Response({"results": events})

    @action(detail=True, methods=["post"], url_path="request-disburse")
    def request_disburse(self, request, pk=None):
        """Initie une demande de mise en place (validation opérations requise)."""
        application = self.get_object()
        try:
            request_disbursement(application, user=request.user)
        except WorkflowError as exc:
            raise ValidationError(str(exc))
        return Response(self.get_serializer(application).data)

    @action(detail=True, methods=["post"], url_path="cancel-disburse-request")
    def cancel_disburse_request(self, request, pk=None):
        """Annule une demande de mise en place en attente."""
        user = request.user
        if not (
            user.is_superuser
            or user.has_perm("credits.initiate_disburse_creditapplication")
            or user.has_perm("credits.disburse_creditapplication")
        ):
            raise PermissionDenied(
                "Droit insuffisant pour annuler une demande de mise en place."
            )
        application = self.get_object()
        try:
            cancel_disbursement_request(application, user=request.user)
        except WorkflowError as exc:
            raise ValidationError(str(exc))
        return Response(self.get_serializer(application).data)

    @action(detail=True, methods=["post"])
    def disburse(self, request, pk=None):
        """Valide et exécute la mise en place selon le paramétrage de la filiale.

        Réservé aux utilisateurs disposant du droit
        ``credits.disburse_creditapplication`` (Responsable des opérations,
        Administrateur filiale, etc.).

        Body optionnel :
        - ``core_banking_reference`` : surcharge manuelle de la réf. CBS
        """
        application = self.get_object()
        cbs_ref = (request.data.get("core_banking_reference") or "").strip()
        if request.data.get("skip_cbs"):
            raise ValidationError("Le canal est fixé par la filiale ; le contournement est interdit.")
        try:
            loan = disburse_application(application, user=request.user, expected_mode=request.data.get("expected_mode"), reference_override=cbs_ref)
        except WorkflowError as exc:
            raise ValidationError(str(exc))
        if isinstance(loan, CreditApplication):
            return Response({"application_id": str(loan.pk), "status": loan.status,
                             "detail": loan.cbs_settlement.get("reason") or loan.get_status_display()},
                            status=409 if loan.status == "CBS_DECLINED" else 202)
        return Response(LoanSerializer(loan).data)

    @action(detail=True, methods=["post"], url_path="reconcile-cbs")
    def reconcile_cbs(self, request, pk=None):
        from rest_framework import serializers
        from apps.corebanking.settlement import reconcile

        class ReconciliationSerializer(serializers.Serializer):
            document = serializers.UUIDField()
            funded = serializers.BooleanField()
            reference = serializers.CharField(max_length=100)
            operation_date = serializers.DateField()
            principal = serializers.DecimalField(max_digits=18, decimal_places=2, required=False)
            currency = serializers.CharField(max_length=10, required=False)
            first_due = serializers.DateField(required=False)
            maturity = serializers.DateField(required=False)
            net_received = serializers.DecimalField(max_digits=18, decimal_places=2, min_value=0, required=False)
            fees_charged = serializers.DecimalField(max_digits=18, decimal_places=2, min_value=0, required=False)
            schedule_verified = serializers.BooleanField(required=False)
            payments = serializers.IntegerField(min_value=1, required=False)
            bank_loan_reference = serializers.CharField(max_length=100, required=False, allow_blank=True)
            comment = serializers.CharField(max_length=2000)

        data = ReconciliationSerializer(data=request.data)
        data.is_valid(raise_exception=True)
        try:
            application = reconcile(self.get_object(), request.user, **data.validated_data)
        except (WorkflowError, ValueError) as exc:
            raise ValidationError(str(exc)) from exc
        return Response({"status": application.status, "detail": application.get_status_display()})

    @action(detail=True, methods=["get", "post"], url_path="setup-review")
    def setup_review(self, request, pk=None):
        from apps.contracts.access import credit_evidence_for_reader
        from django.db import transaction
        from .governance import snapshot, fingerprint, setup_checks, evidence_fingerprint
        from .setup_authorization import invalidate_authorization, policy_fingerprint, setup_state

        from apps.accounts.capabilities import CREDIT_ADMIN, is_tenant_administrator, user_has_capability
        if request.method == "POST" and not (
            request.user.has_perm("credits.review_setup_creditapplication")
            and (
                user_has_capability(request.user, CREDIT_ADMIN)
                or is_tenant_administrator(request.user)
            )
        ):
            raise PermissionDenied("Le contrôle final est réservé aux utilisateurs habilités de l'administration crédit.")

        with transaction.atomic():
            application = self.get_object()
            application = CreditApplication.objects.select_for_update().get(pk=application.pk)
            if request.method == "POST":
                if application.status not in ("APPROVED", "CONTRACT_GENERATED", "DISBURSEMENT_PENDING"):
                    raise ValidationError("Le dossier doit être approuvé avant le contrôle final.")
                from datetime import date
                number = str(request.data.get("insurance_policy_number") or "").strip()
                expiry = request.data.get("insurance_expiry_date")
                if len(number) > 100:
                    raise ValidationError("Le numéro de police est limité à 100 caractères.")
                if number:
                    application.insurance_policy_number = number
                if expiry:
                    try:
                        application.insurance_expiry_date = date.fromisoformat(str(expiry))
                    except ValueError:
                        raise ValidationError("La date de fin de couverture est invalide.")
            failures = setup_checks(application)
            from .services import _assert_disbursement_prerequisites
            try:
                _assert_disbursement_prerequisites(application, check_review=False)
            except WorkflowError as exc:
                failures.append(str(exc))
            if request.method == "POST":
                if application.status not in ("APPROVED", "CONTRACT_GENERATED", "DISBURSEMENT_PENDING"):
                    raise ValidationError("Le dossier doit être approuvé avant le contrôle final.")
                if failures:
                    raise ValidationError(failures)
                checks = request.data.get("checks") or {}
                if not isinstance(checks, dict) or not all(checks.get(key) is True for key in ("kyc", "contribution", "collateral", "terms", "insurance")):
                    raise ValidationError("Confirmez les contrôles KYC, apport, sûretés, conditions et assurance (ou leur absence d'applicabilité).")
                comment = str(request.data.get("comment") or "").strip()
                if not comment:
                    raise ValidationError("Décrivez les vérifications finales et leurs justificatifs.")
                application.save(update_fields=["insurance_policy_number", "insurance_expiry_date", "updated_at"])
                invalidate_authorization(application, "Nouveau contrôle final du dossier.", user=request.user)
                application.setup_review = {"status": "VALIDATED", "reviewed_by": str(request.user.pk), "reviewed_by_display": str(request.user), "reviewed_at": timezone.now().isoformat(), "checks": checks, "comment": comment, "fingerprint": fingerprint(application), "evidence_fingerprint": evidence_fingerprint(application), "policy_fingerprint": policy_fingerprint(application), "snapshot": snapshot(application)}
                from apps.catalog.cbs_mapping import cbs_mapping_snapshot
                application.setup_review["cbs_mapping"] = cbs_mapping_snapshot(application)
                application.save(update_fields=["setup_review", "setup_authorization", "updated_at"])
                from apps.audit.events import log_workflow_event

                log_workflow_event(application, "SETUP_REVIEWED", user=request.user, detail=comment)
            state = setup_state(application, request.user)
            state["can_transmit"] = state["can_transmit"] and not failures
            approval, review = credit_evidence_for_reader(application, request.user)
            return Response({
                "failures": failures, "review": review, "approval": approval,
                "approved_at": application.decision_date,
                "approval_captured_at": approval.get("captured_at"), **state,
            })

    @action(detail=True, methods=["get"], url_path="offer-quote")
    def offer_quote(self, request, pk=None):
        from rest_framework import serializers
        from .pricing import quote_pricing

        application = self.get_object()
        loan = getattr(application, "loan", None)
        if loan:
            saved = application.offer_receipts.filter(terms__as_of=loan.disbursed_at.isoformat()).order_by("-created_at").first()
            if saved and saved.terms.get("pricing"):
                terms = dict(saved.terms)
                quote = dict(terms.pop("pricing"), regulated_offer=terms)
                return Response({"quote":quote, "received_on":saved.received_on, "recorded":True})
        funding_on = serializers.DateField().run_validation(
            request.query_params.get("funding_on", timezone.localdate().isoformat()))
        quote = quote_pricing(application, as_of=funding_on)
        offer = quote.get("regulated_offer")
        receipt = application.offer_receipts.filter(fingerprint=offer["fingerprint"]).order_by("-created_at").first() if offer else None
        return Response({"quote": quote, "received_on": receipt.received_on if receipt else None})

    @action(detail=True, methods=["post"], url_path="offer-receipt")
    @transaction.atomic
    def record_offer_receipt(self, request, pk=None):
        from rest_framework import serializers
        from apps.documents.access import visible_documents
        from apps.documents.models import Document
        from apps.credits.models import CreditOfferReceipt
        from apps.documents.verification import independent_verifier
        from .pricing import quote_pricing

        class ReceiptData(serializers.Serializer):
            document = serializers.UUIDField()
            received_on = serializers.DateField()
            funding_on = serializers.DateField(default=timezone.localdate)
            fingerprint = serializers.CharField(max_length=64)

        entry = ReceiptData(data=request.data)
        entry.is_valid(raise_exception=True)
        data = entry.validated_data
        application = self.get_queryset().select_for_update(of=("self",)).get(pk=self.get_object().pk)
        if application.status not in {"APPROVED","CONTRACT_GENERATED","DISBURSEMENT_PENDING"}:
            raise ValidationError("Seule une offre approuvée en attente de mise en place peut être remise.")
        quote = quote_pricing(application, as_of=data["funding_on"])
        offer = quote.get("regulated_offer")
        if quote["failures"] or not offer or offer["fingerprint"] != data["fingerprint"]:
            raise ValidationError("Consultez l’offre actualisée et ses conditions avant d’enregistrer la remise.")
        if data["funding_on"] < timezone.localdate() or data["received_on"] > timezone.localdate() or (
            application.decision_date and data["received_on"] < application.decision_date
        ) or data["received_on"].isoformat() < offer["valid_from"]:
            raise ValidationError("Vérifiez la date réelle de remise, la décision et la date prévue de mise en place.")
        evidence = visible_documents(Document.objects.select_for_update(of=("self",)), application.tenant_id, request.user).filter(
            pk=data["document"], category__code="OFFRE_CREDIT", content_type=ContentType.objects.get_for_model(application),
            object_id=application.pk, verification_status="VERIFIED").first()
        if (not evidence or not evidence.file or not evidence.sha256 or not independent_verifier(evidence, evidence.verified_by_id)
                or evidence.verified_by_id == request.user.pk or evidence.expiry_date and evidence.expiry_date < data["funding_on"]):
            raise ValidationError("Joignez le récépissé ou l’offre signée de catégorie OFFRE_CREDIT, vérifiés par une autre personne.")
        receipt, created = CreditOfferReceipt.objects.get_or_create(tenant=application.tenant, application=application,
            document=evidence, version=evidence.version, fingerprint=offer["fingerprint"], defaults={
                "sha256":evidence.sha256,"terms":{**offer, "pricing":{k:v for k,v in quote.items() if k != "regulated_offer"}},
                "received_on":data["received_on"],"recorded_by":request.user})
        if not created and receipt.received_on != data["received_on"]:
            raise ValidationError("Le même justificatif de remise a déjà été enregistré à une autre date.")
        if created:
            from apps.audit.events import log_workflow_event
            log_workflow_event(application, "OFFER_RECEIVED", user=request.user,
                               detail=f"Remise le {receipt.received_on} · offre {receipt.fingerprint} · pièce {evidence.pk} v{evidence.version}")
        return Response({"id":str(receipt.pk), "received_on":receipt.received_on}, status=201 if created else 200)

    @action(detail=True, methods=["post"], url_path="authorize-setup")
    def authorize_setup(self, request, pk=None):
        from .setup_authorization import authorize_setup

        try:
            application = authorize_setup(self.get_object(), request.user, str(request.data.get("comment") or ""),
                                          schedule_token=request.data.get("schedule_token"))
        except WorkflowError as exc:
            raise ValidationError(str(exc))
        return Response(self.get_serializer(application).data)

    @action(detail=True, methods=["post"], url_path="request-setup-complements")
    def request_setup_complements(self, request, pk=None):
        from .setup_authorization import request_setup_complements

        try:
            application = request_setup_complements(self.get_object(), request.user, str(request.data.get("comment") or ""))
        except WorkflowError as exc:
            raise ValidationError(str(exc))
        return Response(self.get_serializer(application).data)

    @action(detail=True, methods=["post"], url_path="revoke-setup-authorization")
    def revoke_setup_authorization(self, request, pk=None):
        from .setup_authorization import revoke_setup

        try:
            application = revoke_setup(self.get_object(), request.user, str(request.data.get("reason") or ""))
        except WorkflowError as exc:
            raise ValidationError(str(exc))
        return Response(self.get_serializer(application).data)

    @action(detail=True, methods=["post"])
    def reexamine(self, request, pk=None):
        with transaction.atomic():
            application = self.get_object()
            application = CreditApplication.objects.select_for_update().get(pk=application.pk)
            if application.status not in ("APPROVED", "CONTRACT_GENERATED"):
                raise ValidationError("Seul un accord non encore mis en place peut être réexaminé. Annulez d'abord toute demande en attente.")
            reason = str(request.data.get("reason") or "").strip()
            if not reason:
                raise ValidationError("Un motif de réexamen est obligatoire.")
            from apps.audit.events import log_workflow_event
            log_workflow_event(application, "REEXAMINATION", detail=reason, user=request.user)
            application.generated_contracts.exclude(status="CANCELLED").update(status="CANCELLED")
            application.status = "RETURNED"
            application.amount_approved = None
            application.decision_date = None
            application.setup_review = {}
            application.setup_authorization = {}
            application.configuration_snapshot = {}
            application.approval_fingerprint = ""
            application.save()
            return Response(self.get_serializer(application).data)

    @action(detail=True, methods=["post"], url_path="cbs-situation")
    def cbs_situation(self, request, pk=None):
        """Consulte la situation crédit CBS (Perfect ``crd/situation``)."""
        import logging
        from decimal import Decimal

        from apps.corebanking.services import (
            CoreBankingError,
            get_loan_status,
            user_message_for_cbs_error,
        )

        logger = logging.getLogger("finflow")
        application = self.get_object()
        loan = getattr(application, "loan", None)
        loan_ref = ""
        for value in (
            application.cbs_demande_ref,
            getattr(loan, "cbs_demande_ref", None) if loan else None,
            application.cbs_contract_number,
            getattr(loan, "cbs_contract_number", None) if loan else None,
            getattr(loan, "core_banking_reference", None) if loan else None,
            application.reference,
        ):
            if value and str(value).strip():
                loan_ref = str(value).strip()
                break
        if not loan_ref:
            raise ValidationError(
                {
                    "detail": (
                        "Aucune référence de crédit n'est enregistrée sur ce "
                        "dossier. Un mise en place est requis avant de "
                        "consulter la situation."
                    )
                }
            )

        client = application.client
        try:
            result = get_loan_status(
                application.tenant_id,
                loan_ref,
                currency=application.currency or None,
                code_adherent=getattr(client, "cbs_client_id", None) or None,
                num_manuel=getattr(client, "cbs_account_number", None) or None,
                num_piece_identite=getattr(client, "national_id", None) or None,
            )
        except CoreBankingError as exc:
            logger.warning(
                "Échec consultation situation crédit CBS dossier=%s "
                "ref=%s : %s",
                application.reference,
                loan_ref,
                exc,
                exc_info=True,
            )
            raise ValidationError(
                {"detail": user_message_for_cbs_error(exc)}
            ) from exc
        except Exception as exc:  # noqa: BLE001 — filet UI non technique
            logger.exception(
                "Erreur inattendue consultation situation crédit CBS "
                "dossier=%s ref=%s",
                application.reference,
                loan_ref,
            )
            raise ValidationError(
                {"detail": user_message_for_cbs_error(exc)}
            ) from exc

        def _jsonable(value):
            if isinstance(value, Decimal):
                return str(value)
            if isinstance(value, dict):
                return {k: _jsonable(v) for k, v in value.items()}
            if isinstance(value, list):
                return [_jsonable(v) for v in value]
            return value

        return Response(_jsonable(result))

    @action(detail=True, methods=["get"], url_path="renewable-guarantees")
    def renewable_guarantees(self, request, pk=None):
        """Garanties du client détectées comme reconductibles sur ce dossier."""
        from apps.guarantees.renewal_services import renewable_guarantees_for_application
        from apps.guarantees.serializers import GuaranteeSerializer

        application = self.get_object()
        qs = renewable_guarantees_for_application(application, user=request.user)
        return Response({"results": GuaranteeSerializer(qs, many=True, context=self.get_serializer_context()).data})

    @action(detail=True, methods=["post"], url_path="renew-guarantee")
    def renew_guarantee(self, request, pk=None):
        """
        Reconduit une garantie antérieure sur ce dossier (nouvelle fiche liée).

        Body :
        - source_guarantee (uuid, obligatoire)
        - revaluate (bool)
        - valuation (objet optionnel : expertise_value, value_to_consider, …)
        - comment (str)
        """
        from apps.guarantees.models import Guarantee
        from apps.guarantees.renewal_services import RenewalError, renew_guarantee
        from apps.guarantees.serializers import GuaranteeSerializer

        application = self.get_object()
        source_id = request.data.get("source_guarantee")
        if not source_id:
            raise ValidationError({"source_guarantee": "Obligatoire."})
        source = get_for_tenant(
            Guarantee, source_id, error_field="source_guarantee"
        )

        from rest_framework.fields import BooleanField
        revaluate = BooleanField().run_validation(request.data.get("revaluate", False))
        valuation = request.data.get("valuation") or {}
        if not isinstance(valuation, dict):
            raise ValidationError({"valuation": "Objet attendu."})

        try:
            clone = renew_guarantee(
                source=source,
                application=application,
                user=request.user,
                revaluate=revaluate,
                valuation=valuation,
                comment=request.data.get("comment", ""),
            )
        except RenewalError as exc:
            raise ValidationError(str(exc)) from exc
        return Response(GuaranteeSerializer(clone).data, status=status.HTTP_201_CREATED)

    @action(detail=False, methods=["post"])
    def simulate(self, request):
        """Simulation d'un échéancier d'amortissement."""
        payload = SimulationSerializer(data=request.data)
        payload.is_valid(raise_exception=True)
        data = payload.validated_data
        from decimal import Decimal
        from .pricing import simulation_pricing
        pricing = simulation_pricing(data, request.user)
        if pricing.get("regulated_offer") and not data.get("first_due_date") and pricing["simulation_conventions"]["engine"] == "LEGACY":
            from .services import _add_periods, _next_business_day
            data["first_due_date"] = _next_business_day(_add_periods(data["simulation_date"], data["periodicity"], 1))
        try:
            schedule = compute_amortization_schedule(
                data["amount"], pricing["rates"]["interest_rate"], data["months"],
                periodicity=data.get("periodicity", "MONTHLY"),
                start_date=data.get("simulation_date"),
                first_due_date=data.get("first_due_date"),
                savings_rate=pricing["rates"]["mandatory_savings_rate"],
                mechanism=data.get("mechanism") or "DEGRESSIVE",
                tenant_id=getattr(request.user, "tenant_id", None)
                or request.headers.get("X-Tenant-Id"),
                conventions=pricing["simulation_conventions"],
            )
        except (ValueError, ArithmeticError) as exc:
            raise ValidationError({"simulation": str(exc)}) from exc
        total = sum(row["total"] for row in schedule)
        total_savings = sum(row["savings"] for row in schedule)
        total_institution = sum(row["institution_due"] for row in schedule)
        total_interest = total_institution - data["amount"]
        first = schedule[0] if schedule else None
        return Response({
            "pricing_quote": pricing,
            "simulation_conventions": pricing["simulation_conventions"],
            "total_fees": pricing["fees"]["total"] or "0",
            "total_cost_excluding_savings": total_interest + Decimal(pricing["fees"]["total"] or "0"),
            "total_client_outflow": total + Decimal(pricing["fees"]["total"] or "0"),
            "parameters": {"amount": data["amount"], "annual_rate": pricing["rates"]["interest_rate"],
                           "savings_rate": pricing["rates"]["mandatory_savings_rate"], "months": data["months"],
                           "periodicity": data["periodicity"], "mechanism": data["mechanism"],
                           "simulation_date": data.get("simulation_date") or timezone.localdate(),
                           "first_due_date": data.get("first_due_date"), "currency": pricing["currency"]},
            "installment": first["institution_due"] if first else 0,
            "monthly_payment": first["institution_due"] if first else 0,
            "client_total_first": first["total"] if first else 0,
            "total_repayment": total,
            "total_institution": total_institution,
            "total_interest": total_interest,
            "total_savings": total_savings,
            "schedule": schedule,
        })


class CreditDocumentViewSet(CreditWriteReceiptMixin, TenantScopedViewSet):
    queryset = CreditDocument.objects.select_related("application").all()
    serializer_class = CreditDocumentSerializer
    permission_classes = [IsAuthenticated, MustChangePasswordGate, HasModelPermission]
    enforce_model_permissions = True
    filterset_fields = ["application"]

    def get_queryset(self):
        from apps.common.access import apply_related_data_scope

        qs = super().get_queryset()
        user = self.request.user
        if user and user.is_authenticated:
            qs = apply_related_data_scope(qs, user, "application__agency")
        return qs

    @transaction.atomic
    def perform_create(self, serializer):
        from rest_framework.exceptions import PermissionDenied, ValidationError

        from apps.common.access import apply_related_data_scope

        from .access import can_contribute
        from .models import CreditApplication

        application = serializer.validated_data.get("application")
        if application is None:
            raise ValidationError({"application": "Obligatoire."})
        scoped = apply_related_data_scope(
            CreditApplication.objects.filter(pk=application.pk),
            self.request.user,
            "agency",
        )
        application = scoped.select_for_update().first()
        if application is None:
            raise PermissionDenied("Dossier hors de votre périmètre.")
        if not can_contribute(application, self.request.user):
            raise PermissionDenied(
                "Ce dossier n'accepte plus de pièces (hors fenêtre de contribution)."
            )
        instance = serializer.save()
        from apps.documents.ged_bridge import index_saved_credit_document

        index_saved_credit_document(instance, user=self.request.user)

    @transaction.atomic
    def perform_destroy(self, instance):
        from rest_framework.exceptions import PermissionDenied

        from .access import can_contribute

        application = CreditApplication.all_tenants.select_for_update().get(pk=instance.application_id)
        instance = CreditDocument.all_tenants.select_for_update().get(pk=instance.pk)
        if not can_contribute(application, self.request.user):
            raise PermissionDenied(
                "Ce dossier n'accepte plus de suppression de pièces."
            )
        from apps.documents.ged_bridge import unmirror_credit_document_from_ged
        from apps.documents.quotas import delete_unused_file_after_commit

        unmirror_credit_document_from_ged(instance)
        file = instance.file
        super().perform_destroy(instance)
        delete_unused_file_after_commit(file)

    @transaction.atomic
    def perform_update(self, serializer):
        from rest_framework.exceptions import PermissionDenied

        from .access import can_contribute

        application = CreditApplication.all_tenants.select_for_update().get(pk=serializer.instance.application_id)
        instance = CreditDocument.all_tenants.select_for_update().get(pk=serializer.instance.pk)
        serializer.instance = instance
        if not can_contribute(application, self.request.user):
            raise PermissionDenied(
                "Ce dossier n'accepte plus de modification de pièces."
            )
        from apps.documents.ged_bridge import index_saved_credit_document
        from apps.documents.quotas import delete_unused_file_after_commit

        old_file = instance.file
        super().perform_update(serializer)
        index_saved_credit_document(instance, user=self.request.user, previous_file=old_file)
        if old_file.name != instance.file.name:
            delete_unused_file_after_commit(old_file)



class FinancialAnalysisViewSet(TenantScopedViewSet):
    action_perms = {
        "update": ["credits.change_financialanalysis"],
        "partial_update": ["credits.change_financialanalysis"],
        "destroy": ["credits.change_financialanalysis"],
    }
    queryset = (
        FinancialAnalysis.objects.select_related(
            "application", "application__client", "created_by"
        )
        .prefetch_related("documents")
        .order_by("created_at", "pk")
    )
    serializer_class = FinancialAnalysisSerializer
    permission_classes = [IsAuthenticated, MustChangePasswordGate, HasModelPermission]
    enforce_model_permissions = True
    filterset_fields = ["application", "client_type", "recommendation"]

    def get_queryset(self):
        from apps.common.access import apply_related_data_scope

        qs = super().get_queryset()
        user = self.request.user
        if user and user.is_authenticated:
            qs = apply_related_data_scope(qs, user, "application__agency")
        return qs

    def perform_create(self, serializer):
        from apps.accounts.utils import user_role_label
        from apps.common.tenancy import get_current_tenant_id

        from .access import can_add_financial_analysis

        if get_current_tenant_id() is None:
            raise ValidationError({
                "detail": "Aucune filiale sélectionnée. Choisissez une filiale "
                          "dans la barre supérieure avant de créer un "
                          "enregistrement."
            })
        application = serializer.validated_data.get("application")
        if application is not None and not can_add_financial_analysis(
            application, self.request.user
        ):
            raise PermissionDenied(
                "Vous n'êtes pas autorisé à ajouter une analyse sur ce dossier "
                "(dossier mis en place ou fenêtre de contribution fermée)."
            )
        serializer.save(
            created_by=self.request.user,
            updated_by=self.request.user,
            author_role=user_role_label(self.request.user),
        )

    def _assert_mutable(self, instance):
        from .access import can_edit_financial_analysis

        if can_edit_financial_analysis(instance, self.request.user):
            return
        if instance.created_by_id != self.request.user.id:
            raise PermissionDenied(
                "Seul l'auteur peut modifier ou supprimer cette analyse."
            )
        raise PermissionDenied(
            "Cette analyse ne peut plus être modifiée : le dossier est déjà "
            "soumis. Elle redevient modifiable s'il est retourné."
        )

    def perform_update(self, serializer):
        self._assert_mutable(serializer.instance)
        super().perform_update(serializer)

    def perform_destroy(self, instance):
        self._assert_mutable(instance)
        super().perform_destroy(instance)


class AnalysisThresholdViewSet(TenantScopedViewSet):
    """Seuils normatifs d'analyse, paramétrables par filiale."""

    queryset = AnalysisThreshold.objects.all()
    serializer_class = AnalysisThresholdSerializer
    action_perms = {
        "effective": ["credits.view_analysisthreshold"],
        "current": [],  # droits gérés dans l'action
    }

    def perform_destroy(self, instance):
        from apps.configuration.governance import assert_legacy_configuration_write_allowed
        assert_legacy_configuration_write_allowed()

    def _resolved(self, tenant_id):
        from apps.configuration.services import resolve_context
        th = AnalysisThreshold.for_tenant(tenant_id)
        values = resolve_context(tenant_id, {})["thresholds"]
        for key, value in values.items():
            setattr(th, key, AnalysisThreshold._meta.get_field(key).to_python(value))
        return th

    def _can_manage(self, user) -> bool:
        return is_configuration_administrator(user) and bool(
            user.is_superuser
            or (getattr(user, "is_group_level", False) and user.is_staff)
            or user.has_perm("credits.change_analysisthreshold")
        )

    @action(detail=False, methods=["get"])
    def effective(self, request):
        """Renvoie les seuils applicables (ceux de la filiale ou les défauts)."""
        tenant_id = get_current_tenant_id()
        th = self._resolved(tenant_id)
        return Response(AnalysisThresholdSerializer(th).data)

    @action(detail=False, methods=["get", "patch"])
    def current(self, request):
        """GET/PATCH des seuils de la filiale active (crée le record si besoin)."""
        tenant_id = get_current_tenant_id()
        if not tenant_id and getattr(request.user, "tenant_id", None):
            tenant_id = request.user.tenant_id
        if not tenant_id:
            return Response(
                {
                    "detail": (
                        "Sélectionnez une filiale pour paramétrer "
                        "les seuils d'analyse."
                    )
                },
                status=400,
            )
        th = self._resolved(tenant_id)

        if request.method == "GET":
            if not (
                request.user.has_perm("credits.view_analysisthreshold")
                or self._can_manage(request.user)
            ):
                return Response({"detail": "Droit insuffisant."}, status=403)
            return Response(AnalysisThresholdSerializer(th).data)

        if not self._can_manage(request.user):
            return Response({"detail": "Droit insuffisant."}, status=403)
        serializer = AnalysisThresholdSerializer(
            th, data=request.data, partial=True
        )
        serializer.is_valid(raise_exception=True)
        serializer.save()
        return Response(serializer.data)


class CreditInstructionPolicyViewSet(TenantContextMixin, viewsets.ViewSet):
    """
    Politique d'instruction crédit de la filiale active.

    - GET  /api/v1/credit-instruction-policy/current/
    - PATCH /api/v1/credit-instruction-policy/current/
    """

    permission_classes = [IsAuthenticated, MustChangePasswordGate]

    def _resolve_tenant_id(self, request):
        tenant_id = get_current_tenant_id()
        if not tenant_id and getattr(request.user, "tenant_id", None):
            tenant_id = request.user.tenant_id
        return tenant_id

    def _can_manage(self, user) -> bool:
        return is_configuration_administrator(user) and bool(
            user.is_superuser
            or (getattr(user, "is_group_level", False) and user.is_staff)
            or user.has_perm("credits.change_creditinstructionpolicy")
        )

    @action(detail=False, methods=["get", "patch"])
    def current(self, request):
        tenant_id = self._resolve_tenant_id(request)
        if not tenant_id:
            return Response(
                {
                    "detail": (
                        "Sélectionnez une filiale pour paramétrer "
                        "la politique d'instruction."
                    )
                },
                status=400,
            )
        from apps.configuration.services import resolve_context
        policy = CreditInstructionPolicy.for_tenant(tenant_id)
        for key, value in resolve_context(tenant_id, {})["policy"].items():
            setattr(policy, key, CreditInstructionPolicy._meta.get_field(key).to_python(value))

        if request.method == "GET":
            if not (
                request.user.has_perm("credits.view_creditinstructionpolicy")
                or self._can_manage(request.user)
            ):
                return Response({"detail": "Droit insuffisant."}, status=403)
            return Response(CreditInstructionPolicySerializer(policy).data)

        if not self._can_manage(request.user):
            return Response({"detail": "Droit insuffisant."}, status=403)

        serializer = CreditInstructionPolicySerializer(
            policy, data=request.data, partial=True
        )
        serializer.is_valid(raise_exception=True)
        serializer.save()
        return Response(serializer.data)


class FieldVisitViewSet(TenantScopedViewSet):
    queryset = FieldVisit.objects.select_related("application", "visited_by").prefetch_related("photos").all()
    serializer_class = FieldVisitSerializer
    permission_classes = [IsAuthenticated, MustChangePasswordGate, HasModelPermission]
    enforce_model_permissions = True
    filterset_fields = ["application", "visited_by"]

    def get_queryset(self):
        from apps.common.access import apply_related_data_scope

        qs = super().get_queryset()
        user = self.request.user
        if user and user.is_authenticated:
            qs = apply_related_data_scope(qs, user, "application__agency")
        return qs

    def perform_create(self, serializer):
        from .access import can_add_field_visit

        application = serializer.validated_data.get("application")
        if application is not None and not can_add_field_visit(
            application, self.request.user
        ):
            raise PermissionDenied(
                "Vous n'êtes pas autorisé à ajouter une visite sur ce dossier."
            )
        super().perform_create(serializer)

    def _assert_author(self, instance):
        from apps.accounts.capabilities import is_tenant_administrator

        user = self.request.user
        if not (
            user.is_superuser
            or is_tenant_administrator(user)
            or instance.visited_by_id == user.id
        ):
            raise PermissionDenied(
                "Seul l'auteur peut modifier ou supprimer cette visite."
            )

    def _assert_mutable(self, instance):
        from .access import can_mutate_contribution

        self._assert_author(instance)
        if not can_mutate_contribution(instance.application, self.request.user):
            raise PermissionDenied(
                "Cette visite ne peut plus être modifiée : la fenêtre de "
                "contribution est fermée."
            )

    def perform_update(self, serializer):
        self._assert_mutable(serializer.instance)
        super().perform_update(serializer)

    def perform_destroy(self, instance):
        self._assert_mutable(instance)
        super().perform_destroy(instance)


class LoanViewSet(TenantScopedReadOnlyViewSet):
    queryset = Loan.objects.select_related(
        "application", "application__client", "collection_case"
    ).prefetch_related("installments").all()
    serializer_class = LoanSerializer
    action_method_perms = {"local_statement": {
        "GET": ["credits.view_loan", "collections.view_repayment"],
        "POST": ["credits.view_loan", "collections.add_repayment", "documents.view_document"],
    }, "local_funding":{
        "GET":["credits.view_loan"],
        "POST":["credits.view_loan","collections.reconcile_financialposting","documents.view_document"],
    }}
    action_perms = {
        "preview_restructure": ["collections.add_loanrestructure"],
        "restructure": ["collections.add_loanrestructure"],
    }
    filterset_fields = ["status", "application"]
    search_fields = [
        "application__reference",
        "core_banking_reference",
        "cbs_contract_number",
        "application__client__last_name",
        "application__client__first_name",
        "application__client__company_name",
    ]
    ordering_fields = ["disbursed_at", "principal", "status", "created_at"]
    ordering = ["-disbursed_at"]

    def get_serializer_class(self):
        if self.action == "list":
            from .serializers import LoanListSerializer

            return LoanListSerializer
        return LoanSerializer

    def get_queryset(self):
        from apps.common.access import apply_related_data_scope

        qs = super().get_queryset()
        user = self.request.user
        if user and user.is_authenticated:
            qs = apply_related_data_scope(qs, user, "application__agency")
        qs = apply_gestionnaire(
            qs,
            self.request,
            "application__created_by_id",
            "application__submitted_by_id",
        )
        product = query_param(self.request, "product")
        if product:
            qs = qs.filter(application__product_id=product)
        agency = query_param(self.request, "agency")
        if agency:
            qs = qs.filter(application__agency_id=agency)
        client = query_param(self.request, "client")
        if client:
            qs = qs.filter(application__client_id=client)
        after = query_param(self.request, "disbursed_after")
        if after:
            qs = qs.filter(disbursed_at__gte=after)
        before = query_param(self.request, "disbursed_before")
        if before:
            qs = qs.filter(disbursed_at__lte=before)
        if self.action == "list":
            from django.db.models import OuterRef, Subquery
            from .local_statement_models import LocalLoanStatement

            currency = query_param(self.request, "currency")
            if currency:
                qs = qs.filter(application__currency=currency.upper())
            latest = LocalLoanStatement.objects.filter(loan_id=OuterRef("pk"))
            qs = qs.annotate(last_local_statement_on=Subquery(latest.values("as_of")[:1]))
            from django.db.models import Exists
            from apps.collections.models import CollectionFinancialPosting
            qs = qs.annotate(local_funding_verified=Exists(CollectionFinancialPosting.objects.filter(local_loan_id=OuterRef("pk"))))
            funding_filter = query_param(self.request, "local_funding")
            if funding_filter in {"pending","reconciled"}:
                qs = qs.filter(cbs_disbursement_status="LOCAL", local_funding_verified=funding_filter=="reconciled")
            if query_param(self.request, "local_observation") == "missing":
                from django.db.models import Q
                qs = qs.filter(cbs_disbursement_status="LOCAL", status=Loan.Status.ACTIVE,
                               core_banking_reference="", cbs_contract_number="", cbs_demande_ref="", cbs_external_id="").filter(
                    Q(last_local_statement_on__isnull=True) | Q(last_local_statement_on__lt=timezone.localdate()))
            return qs.select_related(
                "application", "application__client"
            ).prefetch_related(None)
        return qs.prefetch_related(
            "installments",
            "restructures",
            "restructures__requested_by",
            "restructures__applied_by",
            "write_offs",
            "write_offs__requested_by",
            "write_offs__approved_by",
            "application__dation_requests",
        )

    @action(detail=True, methods=["get","post"], url_path="local-funding")
    def local_funding(self, request, pk=None):
        from .local_funding import InitialFundingInput, funds_status, reconcile_funding
        loan = self.get_object()
        if loan.cbs_disbursement_status != "LOCAL":
            raise ValidationError("Ce prêt n’a pas été mis en place localement.")
        if request.method == "GET":
            return Response(funds_status(loan, request.user))
        data = InitialFundingInput(data=request.data)
        data.is_valid(raise_exception=True)
        posting, created = reconcile_funding(loan,request.user,data.validated_data)
        return Response({"id":str(posting.pk),"state":"RECONCILED"},status=201 if created else 200)

    @action(detail=True, methods=["get", "post"], url_path="local-statement")
    def local_statement(self, request, pk=None):
        from .local_statements import StatementHistory, StatementInput, reconcile_statement
        loan = self.get_object()
        if request.method == "GET":
            rows = self.paginate_queryset(loan.local_statements.all())
            return self.get_paginated_response(StatementHistory(rows, many=True).data)
        serializer = StatementInput(data=request.data)
        serializer.is_valid(raise_exception=True)
        statement, created = reconcile_statement(loan, request.user, serializer.validated_data)
        return Response({"id": str(statement.pk), "reference": statement.reference, "as_of": statement.as_of},
                        status=status.HTTP_201_CREATED if created else status.HTTP_200_OK)

    @action(detail=True, methods=["post"], url_path="preview-restructure")
    def preview_restructure(self, request, pk=None):
        from apps.collections.serializers import CaseRestructureSerializer
        from apps.collections.services import build_restructure_preview

        loan = self.get_object()
        from apps.collections.dation_bridge import require_loan_financial_ops

        require_loan_financial_ops(loan, user=request.user)
        serializer = CaseRestructureSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = dict(serializer.validated_data)
        data.pop("request_kind", None)
        data.pop("reason", None)
        try:
            preview = build_restructure_preview(loan, **data)
        except ValueError as exc:
            raise ValidationError({"detail": str(exc)}) from exc
        return Response(preview)

    @action(detail=True, methods=["post"], url_path="restructure")
    def restructure(self, request, pk=None):
        from apps.collections.dation_bridge import require_loan_financial_ops
        from apps.collections.models import LoanRestructure
        from apps.collections.serializers import CaseRestructureSerializer
        from apps.collections.services import propose_restructure

        loan = self.get_object()
        require_loan_financial_ops(loan, user=request.user)
        serializer = CaseRestructureSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = dict(serializer.validated_data)
        request_kind = data.pop(
            "request_kind", LoanRestructure.RequestKind.CLIENT
        )
        try:
            propose_restructure(
                loan,
                user=request.user,
                origin=LoanRestructure.Origin.LOAN,
                request_kind=request_kind,
                **data,
            )
        except ValueError as exc:
            raise ValidationError({"detail": str(exc)}) from exc
        loan.refresh_from_db()
        return Response(LoanSerializer(loan, context={"request": request}).data)
