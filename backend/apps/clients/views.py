import mimetypes
import os
from django.core.exceptions import ValidationError as DjangoValidationError
from django.db import transaction

from django.http import FileResponse, HttpResponse
from rest_framework.decorators import action
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response
from rest_framework.exceptions import ValidationError, PermissionDenied

from apps.common.access import apply_data_scope
from apps.common.permissions import HasModelPermission, MustChangePasswordGate
from apps.common.storage_urls import (
    CLIENT_FILE_FIELDS,
    image_content_type,
    client_file_token_user,
)
from apps.common.tenancy import get_current_tenant_id
from apps.common.viewsets import AgencyScopedMixin, AgencyScopedViewSet

from .cbs_services import import_client_from_cbs, preview_client_from_cbs, preview_form_initial
from .models import Client
from .serializers import ClientListSerializer, ClientSerializer

FILE_FIELD_LABELS = {
    "photo": "photo du client",
    "id_document_scan": "scan de la pièce d'identité",
    "ifu_scan": "scan IFU",
    "rccm_scan": "scan RCCM",
    "manager_id_document_scan": "scan de la pièce du gérant",
}


def _unavailable_file_response(message: str, *, status: int = 404) -> HttpResponse:
    """Page HTML claire à la place du XML MinIO AccessDenied."""
    safe = (
        (message or "Document introuvable.")
        .replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
    )
    html = f"""<!DOCTYPE html>
<html lang="fr">
<head>
  <meta charset="utf-8"/>
  <meta name="viewport" content="width=device-width, initial-scale=1"/>
  <title>Document indisponible</title>
  <style>
    body {{ font-family: system-ui, sans-serif; margin: 0; padding: 2.5rem;
           background: #f4f6f5; color: #1c2b26; }}
    .box {{ max-width: 32rem; margin: 10vh auto; background: #fff;
            border: 1px solid #d7e0db; border-radius: 12px; padding: 1.5rem 1.75rem;
            box-shadow: 0 8px 24px rgba(28,43,38,.06); }}
    h1 {{ font-size: 1.15rem; margin: 0 0 .75rem; }}
    p {{ margin: 0; line-height: 1.5; color: #3d524a; }}
  </style>
</head>
<body>
  <div class="box">
    <h1>Document indisponible</h1>
    <p>{safe}</p>
  </div>
</body>
</html>"""
    return HttpResponse(html, status=status, content_type="text/html; charset=utf-8")


class ClientViewSet(AgencyScopedViewSet):
    """
    Consultation (liste / détail) : tous les clients de la filiale.
    Écriture : reste limitée au périmètre data_scope (agence / propre).
    """

    queryset = Client.objects.select_related("agency", "kyc_reviewed_by").all()
    serializer_class = ClientSerializer
    enforce_model_permissions = True
    action_perms = {
        # Accès fichier : JWT + view_client, ou jeton signé court (?token=).
        "photo": ["clients.view_client"],
        "files": ["clients.view_client"],
        "controls": ["clients.view_client", "clients.validate_client_kyc", "documents.view_document"],
        "reconcile_cbs": ["clients.view_client", "clients.validate_client_kyc", "clients.change_client"],
        "resolve_reference": ["clients.view_client", "clients.validate_client_kyc", "clients.change_client"],
        "cbs_preview": ["clients.add_client"],
        "cbs_import": ["clients.add_client"],
        "creation_options": ["clients.add_client"],
    }
    action_any_perms = {"form_configuration": ["clients.view_client", "clients.add_client"]}
    filterset_fields = ["client_type", "kyc_status", "agency", "is_active", "city"]
    search_fields = [
        "reference", "first_name", "last_name", "company_name",
        "national_id", "rccm", "ifu", "phone", "email",
        "manager_last_name", "manager_first_name",
        "cbs_client_id", "cbs_account_number",
    ]
    ordering_fields = ["created_at", "last_name", "company_name"]

    @action(detail=False, methods=["get"], url_path="form-configuration")
    def form_configuration(self, request):
        from apps.common.access import user_has_agency_access
        from apps.configuration.services import resolve_context
        from apps.tenants.models import Agency
        tenant_id = get_current_tenant_id()
        if not tenant_id:
            raise ValidationError("Sélectionnez une filiale.")
        if request.query_params.get("application"):
            from .compliance import dossier_configuration
            if not request.user.has_perm("clients.view_client"):
                raise PermissionDenied("Le contexte d’un dossier existant nécessite le droit de consulter le client.")
            return Response(dossier_configuration(request, request.query_params.get("client"), request.query_params["application"]))
        client_type = request.query_params.get("client_type", "INDIVIDUAL")
        if client_type not in Client.ClientType.values:
            raise ValidationError("Type de client invalide.")
        agency_id = request.query_params.get("agency") or getattr(request.user, "agency_id", None)
        if agency_id:
            try:
                valid = Agency.objects.filter(pk=agency_id, tenant_id=tenant_id).exists()
            except (ValueError, DjangoValidationError):
                valid = False
            if not valid or not user_has_agency_access(request.user, agency_id):
                raise PermissionDenied("Agence hors de votre périmètre.")
        configuration = resolve_context(tenant_id, {"product": "", "agency": str(agency_id or ""),
                                                    "client_type": client_type, "individual_profile": ""}, resolve_conventions=False)
        if not request.user.has_perm("clients.view_client"):
            return Response({"kyc": configuration["kyc"], "references": configuration["references"],
                             "forms": {"client_fields": configuration["forms"]["client_fields"]}})
        return Response(configuration)

    # Consultation ouverte à toute la filiale (si droit view_client).
    TENANT_READ_ACTIONS = frozenset({"list", "retrieve"})

    def get_permissions(self):
        if self.action in ("photo", "files"):
            # Jeton signé (URLs <img>) : pas de JWT ; sinon auth + droit view.
            token = (self.request.query_params.get("token") or "").strip()
            if token:
                return [AllowAny()]
            return [
                IsAuthenticated(),
                MustChangePasswordGate(),
                HasModelPermission(),
            ]
        return super().get_permissions()

    def get_serializer_class(self):
        if self.action == "list":
            return ClientListSerializer
        return ClientSerializer

    def get_queryset(self):
        # TenantContextMixin uniquement (pas le filtre agence/propre).
        qs = super(AgencyScopedMixin, self).get_queryset()
        if self.action in ("update", "partial_update"):
            qs = qs.select_for_update(of=("self",))
        if self.action != "list":
            qs = qs.prefetch_related("phones")
        if self.action == "list":
            from django.db.models import Q
            from rest_framework.filters import SearchFilter
            scoped = apply_data_scope(qs, self.request.user)
            if self.request.query_params.get("in_scope") == "1" or any(
                self.request.query_params.get(key) for key in ("kyc_status", "city", "is_active")
            ):
                return scoped
            terms = SearchFilter().get_search_terms(self.request)
            if terms:
                directory = qs
                for term in terms:
                    directory = directory.filter(Q(reference__icontains=term) | Q(first_name__icontains=term)
                                                 | Q(last_name__icontains=term) | Q(company_name__icontains=term))
                return qs.filter(Q(pk__in=scoped.values("pk")) | Q(pk__in=directory.values("pk")))
        if getattr(self, "action", None) in self.TENANT_READ_ACTIONS:
            return qs
        user = self.request.user
        if user and user.is_authenticated:
            qs = apply_data_scope(
                qs, user, self.agency_field, self.owner_field
            )
        return qs

    @transaction.atomic
    def update(self, request, *args, **kwargs):
        return super().update(request, *args, **kwargs)

    def _serve_client_file(self, pk, field: str):
        label = FILE_FIELD_LABELS.get(field, "document")
        if field not in CLIENT_FILE_FIELDS:
            return _unavailable_file_response(
                "Ce type de document n'est pas pris en charge.",
                status=400,
            )

        token = (self.request.query_params.get("token") or "").strip()
        user = getattr(self.request, "user", None)
        authenticated = bool(user and user.is_authenticated)

        if token:
            from django.contrib.auth import get_user_model
            user_id = client_file_token_user(token, pk, field)
            holder = get_user_model().objects.filter(pk=user_id, is_active=True).first() if user_id else None
            if not holder or holder.must_change_password or not holder.has_perm("clients.view_client"):
                return _unavailable_file_response("Le lien ne donne plus accès à cette pièce.", status=403)
            scoped = Client.all_tenants.filter(pk=pk)
            if not holder.is_group_level:
                scoped = scoped.filter(tenant_id=holder.tenant_id)
            client = apply_data_scope(scoped, holder).first()
        elif authenticated:
            client = self.get_queryset().filter(pk=pk).first()
        else:
            return _unavailable_file_response(
                "Authentification requise pour accéder à ce document.",
                status=401,
            )

        if client is None:
            return _unavailable_file_response(
                "Client introuvable. Vérifiez le lien ou reconnectez-vous."
            )

        file_field = getattr(client, field, None)
        if not file_field or not getattr(file_field, "name", None):
            return _unavailable_file_response(
                f"Aucun fichier « {label} » n'est enregistré pour ce client."
            )

        try:
            handle = file_field.open("rb")
        except Exception:  # noqa: BLE001
            return _unavailable_file_response(
                f"Le fichier « {label} » est introuvable sur le serveur de "
                "stockage (accès refusé ou fichier manquant). "
                "Réimportez le document depuis la fiche client.",
                status=404,
            )

        filename = os.path.basename(file_field.name) or f"{field}.bin"
        if field == "photo":
            content_type = image_content_type(filename)
        else:
            content_type = (
                mimetypes.guess_type(filename)[0] or "application/octet-stream"
            )

        response = FileResponse(handle, content_type=content_type)
        response["Content-Disposition"] = f'inline; filename="{filename}"'
        response["Cache-Control"] = "private, no-store"
        return response

    @action(detail=True, methods=["get"], url_path="photo")
    def photo(self, request, pk=None):
        """Sert la photo du client pour affichage (<img> fiche client)."""
        return self._serve_client_file(pk, "photo")

    @action(
        detail=True,
        methods=["get"],
        url_path=r"files/(?P<field>[a-z_]+)",
    )
    def files(self, request, pk=None, field=None):
        """Sert un document client (scan pièce, IFU, RCCM…) via l'API."""
        return self._serve_client_file(pk, field or "")

    @action(detail=True, methods=["post"], url_path="reconcile-cbs")
    def reconcile_cbs(self, request, pk=None):
        from .cbs_services import reconcile_client_with_cbs
        target = reconcile_client_with_cbs(target=self.get_object(), user=request.user, data=request.data)
        return Response(self.get_serializer(target).data)

    @action(detail=True, methods=["post"], url_path="resolve-reference")
    @transaction.atomic
    def resolve_reference(self, request, pk=None):
        from apps.tenants.models import Tenant
        target = self.get_object()
        Tenant.objects.select_for_update().only("pk").get(pk=target.tenant_id)
        target = Client.all_tenants.select_for_update().get(pk=target.pk)
        if not target.reference_under_review:
            raise ValidationError("Ce client ne présente aucun conflit de matricule à résoudre.")
        if Client.all_tenants.filter(tenant_id=target.tenant_id, reference=target.reference).exclude(pk=target.pk).exists():
            target.reference = target._generate_reference()
        target.reference_under_review = False
        target.updated_by = request.user
        target.save(update_fields=["reference", "reference_under_review", "updated_at", "updated_by"])
        return Response(self.get_serializer(target).data)

    @action(detail=True, methods=["get", "post"], url_path="controls")
    @transaction.atomic
    def controls(self, request, pk=None):
        from .registry import ControlReading, create_control
        from .models import ClientControlEntry

        client = self.get_object()
        if request.method == "POST":
            if not request.user.has_perm("clients.change_client") or not request.user.has_perm("documents.view_document"):
                raise PermissionDenied("La modification du client et la lecture de la preuve GED sont requises.")
            client = Client.all_tenants.select_for_update().get(pk=client.pk)
            return Response(ControlReading(create_control(client, request.user, request.data)).data, status=201)
        from apps.credits.models import CreditApplication
        from django.db.models import Q
        apps = apply_data_scope(CreditApplication.all_tenants.filter(tenant_id=client.tenant_id), request.user)
        if not request.user.has_perm("credits.view_creditapplication"):
            apps = apps.none()
        entries = ClientControlEntry.all_tenants.filter(tenant_id=client.tenant_id).filter(
            Q(client=client) | Q(person=client, kind__in=["MEMBER", "OWNER"])
        ).select_related("person", "client").filter(Q(application__isnull=True) | Q(application__in=apps))
        people = apply_data_scope(Client.all_tenants.filter(tenant_id=client.tenant_id), request.user)
        entries = entries.filter(client__in=people).filter(Q(person__isnull=True) | Q(person__in=people))
        page = self.paginate_queryset(entries)
        return self.get_paginated_response(ControlReading(page, many=True).data)

    @action(detail=False, methods=["post"], url_path="cbs-preview")
    def cbs_preview(self, request):
        """Prévisualise un adhérent CBS (type physique / morale obligatoire)."""
        tenant_id = get_current_tenant_id()
        if tenant_id is None:
            return Response(
                {
                    "detail": (
                        "Aucune filiale sélectionnée. Choisissez une filiale "
                        "avant d'interroger le CBS."
                    )
                },
                status=400,
            )
        preview = preview_client_from_cbs(
            tenant_id=tenant_id, data=request.data or {}
        )
        # Ne pas renvoyer le raw volumineux à l'UI sauf besoin debug.
        initial = preview_form_initial(preview, tenant_id, request.user)
        payload = {k: v for k, v in preview.items() if k != "raw"}
        payload["form_initial"] = initial
        return Response(payload)

    @action(detail=False, methods=["get"], url_path="creation-options")
    def creation_options(self, request):
        """Renvoie le mode accessible pour cette filiale sans exposer le connecteur."""
        from apps.common.scoped import require_tenant_id
        from apps.corebanking.services import CoreBankingError, client_lookup_mode, resolve_active_connector

        tenant_id = require_tenant_id()
        try:
            mode = client_lookup_mode(resolve_active_connector(tenant_id))
        except CoreBankingError:
            mode = None
        return Response({"cbs_import_enabled": mode is not None, "cbs_mode": mode})

    @action(detail=False, methods=["post"], url_path="cbs-import")
    def cbs_import(self, request):
        """Crée un client à partir du CBS (type physique / morale déjà choisi)."""
        tenant_id = get_current_tenant_id()
        if tenant_id is None:
            return Response(
                {
                    "detail": (
                        "Aucune filiale sélectionnée. Choisissez une filiale "
                        "avant d'importer un client."
                    )
                },
                status=400,
            )
        client, preview = import_client_from_cbs(
            tenant_id=tenant_id,
            user=request.user,
            data=request.data or {},
            request=request,
        )
        data = ClientSerializer(client, context={"request": request}).data
        data["kyc_alert"] = bool(preview.get("kyc_alert"))
        data["cbs_est_valide"] = bool(preview.get("est_valide"))
        return Response(data, status=201)
