"""Choix de la destination des pièces jointes, commun à toutes les filiales."""
import logging
import re
from secrets import compare_digest, token_hex
from uuid import uuid4

from botocore.exceptions import ClientError
from django.core.files.base import ContentFile
from django.db import transaction
from rest_framework import serializers, status
from rest_framework.exceptions import APIException, ValidationError
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.audit.context import get_current_ip
from apps.audit.models import AuditLog
from apps.common.attachment_storage import destination_configured, destination_storage
from apps.common.permissions import IsGroupAdministrator, MustChangePasswordGate
from .models import AttachmentStorageSettings

logger = logging.getLogger("finflow")
Destination = AttachmentStorageSettings.Destination


class DestinationInput(serializers.Serializer):
    destination = serializers.ChoiceField(choices=Destination.choices)


class ActivateDestinationInput(DestinationInput):
    read_proof = serializers.RegexField(r"^[0-9a-f]{64}$", min_length=64, max_length=64)


class StorageProbeFailed(APIException):
    status_code = status.HTTP_503_SERVICE_UNAVAILABLE
    default_detail = (
        "Le dépôt, la relecture et la suppression du fichier d’essai n’ont pas pu être confirmés. "
        "Vérifiez la disponibilité et les droits du stockage MinIO."
    )


def configuration_state():
    return {
        "active_destination": AttachmentStorageSettings.current_destination(),
        "destinations": [{"key": key, "configured": destination_configured(key)} for key in Destination.values],
    }


def validated_destination(request, input_class):
    serializer = input_class(data=request.data)
    serializer.is_valid(raise_exception=True)
    destination = serializer.validated_data["destination"]
    if not destination_configured(destination):
        raise ValidationError({"detail": "Cette destination MinIO n’est pas configurée sur le serveur."})
    return serializer.validated_data


def create_browser_marker(storage, key):
    # Deux administrateurs peuvent tester le même profil en parallèle. Un seul écrit le témoin.
    try:
        storage.connection.meta.client.put_object(
            Bucket=storage.bucket_name, Key=key, Body=token_hex(32).encode("ascii"),
            ContentType="text/plain", CacheControl="no-store", IfNoneMatch="*",
        )
    except ClientError as exc:
        if exc.response.get("ResponseMetadata", {}).get("HTTPStatusCode") != 412:
            raise


def probe_destination(destination):
    key = f"_finflow/probes/{uuid4().hex}.bin"
    content = uuid4().bytes
    try:
        storage = destination_storage(destination)
        try:
            key = storage.save(key, ContentFile(content))
            with storage.open(key, "rb") as saved:
                if saved.read(len(content) + 1) != content:
                    raise OSError("Contenu relu différent")
        finally:
            storage.delete(key)
        if storage.exists(key):
            raise OSError("Suppression du témoin non confirmée")
        # Un témoin fixe par destination permet au navigateur de vérifier sa propre route
        # réseau sans accumuler de fichiers lorsqu'un test est interrompu.
        marker_key = f"_finflow/probes/browser-{destination}.txt"
        if not storage.exists(marker_key):
            create_browser_marker(storage, marker_key)
        with storage.open(marker_key, "rb") as saved:
            marker = saved.read(65).decode("ascii")
        if not re.fullmatch(r"[0-9a-f]{64}", marker):
            raise OSError("Témoin de lecture publique invalide")
        url = storage.presign("get_object", marker_key, expires=120)
    except Exception as exc:
        logger.warning("Sonde de stockage %s en échec (%s)", destination, type(exc).__name__)
        raise StorageProbeFailed() from exc
    return url, marker


class AttachmentStorageView(APIView):
    permission_classes = [IsAuthenticated, MustChangePasswordGate, IsGroupAdministrator]

    def get(self, request):
        return Response(configuration_state())

    def put(self, request):
        values = validated_destination(request, ActivateDestinationInput)
        destination = values["destination"]
        _, marker = probe_destination(destination)
        if not compare_digest(marker, values["read_proof"]):
            raise ValidationError({"detail": "La preuve de relecture du fichier MinIO ne correspond pas à cette destination."})
        with transaction.atomic():
            setting, _ = AttachmentStorageSettings.objects.select_for_update().get_or_create(pk=1)
            previous = setting.destination
            if previous != destination:
                setting.destination = destination
                setting.save(update_fields=["destination"])
                AuditLog.objects.create(
                    action=AuditLog.Action.UPDATE, model_label=setting._meta.label, object_id=str(setting.pk),
                    object_repr="Emplacement des pièces jointes", user=request.user, ip_address=get_current_ip(),
                    changes={"previous": previous, "destination": destination},
                )
            return Response(configuration_state())


class AttachmentStorageTestView(APIView):
    permission_classes = AttachmentStorageView.permission_classes

    def post(self, request):
        destination = validated_destination(request, DestinationInput)["destination"]
        url, marker = probe_destination(destination)
        return Response({"destination": destination, "success": True, "read_url": url, "read_prefix": marker[:16]},
                        headers={"Cache-Control": "no-store"})
