from django.db import transaction
from django.db.models import Q
from django.db.models.deletion import ProtectedError
from django.http import FileResponse, Http404
from django.shortcuts import redirect
from rest_framework import status
from rest_framework.decorators import action
from rest_framework.exceptions import ValidationError
from rest_framework.generics import get_object_or_404
from rest_framework.response import Response

from apps.common.storage_urls import file_download_url, is_s3_storage
from apps.common.tenancy import get_current_tenant_id
from apps.common.viewsets import TenantScopedViewSet

from .access import visible_contract_applications
from .context import LOOP_HELP, VARIABLE_CATALOG, build_context
from .models import ContractCategory, ContractTemplate, GeneratedContract
from .rendering import ContractRenderError, inspect_contract, render_template
from .requirements import frozen_templates, template_for_application
from .serializers import (
    ContractTemplateSerializer,
    GeneratedContractSerializer,
    GenerateContractSerializer,
    SignedContractUploadSerializer,
)
from .tasks import generate_contract_task
from .versions import assert_unsigned, record_signature, store_contract_version, validate_contract_revision


def _get_application(user, application_id):
    from apps.common.scoped import require_tenant_id

    require_tenant_id()
    applications = visible_contract_applications(user).select_related(
        "client", "client__agency", "product", "agency", "tenant"
    ).prefetch_related("client__phones")
    return get_object_or_404(applications, pk=application_id)


class ContractTemplateViewSet(TenantScopedViewSet):
    queryset = ContractTemplate.objects.select_related("product").all()
    serializer_class = ContractTemplateSerializer
    action_perms = {
        "variables": ["contracts.view_contracttemplate"],
        "applicable": ["contracts.view_contracttemplate"],
    }
    filterset_fields = ["category", "applies_to", "is_active", "is_required"]
    search_fields = ["name", "code", "description"]

    def perform_destroy(self, instance):
        try:
            super().perform_destroy(instance)
        except ProtectedError:
            raise ValidationError("Ce modèle est utilisé dans un accord. Vous pouvez le désactiver pour les prochains dossiers.")

    @action(detail=False, methods=["get"])
    def variables(self, request):
        """Catalogue documenté des variables utilisables dans les modèles."""
        from .kyc_variables import kyc_variable_catalog

        groups = list(VARIABLE_CATALOG)
        fields = kyc_variable_catalog(get_current_tenant_id())
        if fields:
            groups.append({"group": "KYC personnalisé", "items": fields})
        return Response({"groups": groups, "loop_help": LOOP_HELP})

    @action(detail=False, methods=["get"])
    def applicable(self, request):
        """Modèles pertinents pour un dossier + statut de génération."""
        application_id = request.query_params.get("application")
        if not application_id:
            raise ValidationError({"application": "Paramètre requis."})
        application = _get_application(request.user, application_id)
        frozen = frozen_templates(application)
        legacy = set((application.approval_snapshot or {}).get("baseline_contracts", []))
        generated = {}
        signed_templates = set()
        if request.user.has_perm("contracts.view_generatedcontract"):
            active_contracts = application.generated_contracts.filter(
                tenant_id=application.tenant_id, surety_engagement__isnull=True
            ).exclude(
                status=GeneratedContract.Status.CANCELLED
            ).order_by("-created_at", "-pk").only("template_id", "status", "signed_at", "signed_file", "context_snapshot")
            for contract in active_contracts:
                generated.setdefault(contract.template_id, contract)
                if contract.has_signature:
                    signed_templates.add(contract.template_id)
        result = []
        for tpl in self.get_queryset().filter(Q(is_active=True) | Q(pk__in=frozen or {})):
            if frozen is not None:
                tpl = frozen.get(tpl.pk, tpl)
                tpl.is_required = tpl.pk in frozen
            if tpl.category == ContractCategory.SURETY:
                continue
            if not tpl.applies_to_application(application):
                continue
            contract = generated.get(tpl.id)
            result.append({
                "template": ContractTemplateSerializer(
                    tpl, context=self.get_serializer_context()
                ).data,
                "generated": contract is not None and (
                    not getattr(tpl, "approved_digest", "") or contract.context_snapshot.get("template_revision") == tpl.approved_digest
                    or str(contract.pk) in legacy
                ),
                "generated_contract_id": str(contract.pk) if contract else None,
                "generated_contract_status": contract.status if contract else None,
                "generated_contract_requires_rectification": tpl.id in signed_templates,
            })
        return Response(result)


class GeneratedContractViewSet(TenantScopedViewSet):
    queryset = GeneratedContract.objects.select_related(
        "application", "template", "created_by"
    ).all()
    serializer_class = GeneratedContractSerializer
    action_perms = {
        "generate": ["contracts.add_generatedcontract"],
        "signatories": ["contracts.add_generatedcontract"],
        "upload_signed": ["contracts.change_generatedcontract"],
        "download": ["contracts.view_generatedcontract"],
    }
    filterset_fields = ["application", "status", "template"]
    http_method_names = ["get", "post", "patch", "delete", "head", "options"]

    def get_queryset(self):
        return super().get_queryset().filter(
            application__in=visible_contract_applications(self.request.user)
        )

    def create(self, request, *args, **kwargs):
        raise ValidationError(
            "Utilisez l'action « generate » pour produire un contrat."
        )

    @transaction.atomic
    def perform_update(self, serializer):
        contract = GeneratedContract.objects.select_for_update().get(pk=serializer.instance.pk)
        assert_unsigned(contract)
        contract.notes = serializer.validated_data["notes"]
        contract.updated_by = self.request.user
        contract.save(update_fields=["notes", "updated_by", "updated_at"])
        serializer.instance = contract

    @transaction.atomic
    def perform_destroy(self, instance):
        instance = GeneratedContract.objects.select_for_update().get(pk=instance.pk)
        assert_unsigned(instance)
        if instance.replaces_id or instance.revisions.exists():
            raise ValidationError("Cette version appartient à l’historique d’une rectification.")
        files = []
        for field_name in ("file", "signed_file"):
            f = getattr(instance, field_name, None)
            if f and getattr(f, "name", None):
                files.append((f.storage, f.name))
        super().perform_destroy(instance)
        for storage, name in files:
            transaction.on_commit(lambda storage=storage, name=name: storage.delete(name), robust=True)

    @action(detail=False, methods=["get"])
    def signatories(self, request):
        """Pouvoirs de l'emprunteur que l'utilisateur peut choisir pour l'acte."""
        application_id = request.query_params.get("application")
        if not application_id:
            raise ValidationError({"application": "Paramètre requis."})
        from apps.clients.mandates import current_mandates

        application = _get_application(request.user, application_id)
        engagement_id = request.query_params.get("surety_engagement")
        if engagement_id:
            from apps.sureties.models import SuretyEngagement

            engagement = get_object_or_404(SuretyEngagement.objects.select_related("surety"), pk=engagement_id,
                                           application=application, tenant_id=application.tenant_id)
            return Response(current_mandates(engagement.surety))
        return Response(current_mandates(application.client))

    @action(detail=False, methods=["post"])
    def generate(self, request):
        """Génère un contrat pour un dossier à partir d'un modèle."""
        payload = GenerateContractSerializer(data=request.data)
        payload.is_valid(raise_exception=True)
        data = payload.validated_data

        application = _get_application(request.user, data["application"])
        try:
            template = ContractTemplate.all_tenants.get(
                id=data["template"], tenant_id=application.tenant_id
            )
        except ContractTemplate.DoesNotExist:
            raise Http404("Modèle introuvable.")

        template = template_for_application(application, template)
        extra_values = data.get("extra_values") or {}
        primary_engagement = None
        engagement_id = data.get("surety_engagement")
        from .services import assert_surety_generation

        assert_surety_generation(template, engagement_id)
        signatory_ids = [str(key) for key in data.get("signatory_ids", [])]
        surety_signatory_ids = [str(key) for key in data.get("surety_signatory_ids", [])]
        if engagement_id:
            from apps.sureties.models import SuretyEngagement

            try:
                primary_engagement = SuretyEngagement.objects.select_related(
                    "surety"
                ).get(id=engagement_id, application=application, tenant_id=application.tenant_id)
            except SuretyEngagement.DoesNotExist:
                raise ValidationError(
                    {"surety_engagement": "Engagement introuvable pour ce dossier."}
                )

        if not template.applies_to_application(application, engagement=primary_engagement):
            raise ValidationError({"template": "Ce modèle ne s’applique pas à l’emprunteur ou à la caution de cet acte."})

        replaces = data.get("replaces")
        reason = data["revision_reason"]
        validate_contract_revision(application, template, primary_engagement, request.user, replaces, reason)
        async_mode = str(request.query_params.get("async", "1")).lower() not in (
            "0",
            "false",
            "no",
            "sync",
        )
        # ?sync=1 force le rendu dans la requête HTTP (debug / petits volumes)
        if str(request.query_params.get("sync", "")).lower() in (
            "1",
            "true",
            "yes",
        ):
            async_mode = False
        context = build_context(
            application, extra_values, template=template, primary_engagement=primary_engagement,
            signatory_ids=signatory_ids,
            surety_signatory_ids=surety_signatory_ids,
        )
        if async_mode:
            from apps.common.scoped import track_async_task

            inspect_contract(template, context)
            task = generate_contract_task.delay(
                str(application.id),
                str(template.id),
                str(request.user.id),
                extra_values,
                str(get_current_tenant_id() or application.tenant_id or ""),
                str(engagement_id) if engagement_id else None,
                str(replaces) if replaces else None,
                reason,
                signatory_ids=signatory_ids,
                surety_signatory_ids=surety_signatory_ids,
            )
            track_async_task(task.id, request.user.id)
            return Response(
                {
                    "task_id": task.id,
                    "status": "queued",
                    "detail": "Génération du contrat en file d'attente.",
                },
                status=status.HTTP_202_ACCEPTED,
            )

        try:
            rendered = render_template(template, context)
        except ContractRenderError as exc:
            raise ValidationError({"detail": str(exc)})

        gc = store_contract_version(
            application, template, rendered, engagement=primary_engagement,
            context=context, extra_values=extra_values, user=request.user,
            replaces=replaces, reason=reason,
        )

        serializer = self.get_serializer(gc)
        return Response(serializer.data, status=status.HTTP_201_CREATED)

    @action(detail=True, methods=["get"])
    def download(self, request, pk=None):
        gc = self.get_object()
        if not gc.file:
            raise Http404("Aucun fichier.")
        if is_s3_storage() or request.query_params.get("presign") == "1":
            url = file_download_url(gc.file, expires=3600, request=request)
            if url and request.query_params.get("redirect") == "1":
                return redirect(url)
            if url:
                return Response({
                    "url": url,
                    "filename": gc.file.name.split("/")[-1],
                    "expires_in": 3600,
                })
        gc.file.open("rb")
        return FileResponse(
            gc.file, as_attachment=True, filename=gc.file.name.split("/")[-1]
        )

    @action(detail=True, methods=["post"])
    def upload_signed(self, request, pk=None):
        gc = self.get_object()
        serializer = SignedContractUploadSerializer(data=request.data, context=self.get_serializer_context())
        serializer.is_valid(raise_exception=True)
        gc = record_signature(gc, user=request.user, **serializer.validated_data)
        return Response(self.get_serializer(gc).data)
