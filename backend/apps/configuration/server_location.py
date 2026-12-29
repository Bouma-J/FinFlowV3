"""Échange de demandes avec l'agent de stockage installé sur l'hôte MinIO."""
from datetime import timedelta
from functools import partial
from pathlib import Path, PurePosixPath

from django.conf import settings
from django.db import transaction
from django.utils import timezone
from django.utils.dateparse import parse_datetime
from rest_framework import serializers
from rest_framework.exceptions import APIException, ValidationError
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.audit.context import get_current_ip
from apps.audit.models import AuditLog
from .agent_files import DISK_ID, publish_request, read_object, relative_folder
from .attachment_storage import AttachmentStorageView
from .models import AttachmentStorageSettings, ServerStorageMove


FRESHNESS = timedelta(seconds=120)
ACTIVE = (ServerStorageMove.Status.QUEUED, ServerStorageMove.Status.RUNNING)


class MoveConflict(APIException):
    status_code = 409


class AgentUnavailable(APIException):
    status_code = 503
    default_detail = "Le service de gestion des disques ne répond pas. Actualisez l’inventaire avant de réessayer."


class MoveInput(serializers.Serializer):
    request_id = serializers.UUIDField()
    disk_id = serializers.RegexField(DISK_ID)
    folder = serializers.CharField(max_length=240, trim_whitespace=False)

    validate_folder = staticmethod(relative_folder)


def inventory(root):
    result = {"available": False, "disks": [], "current_path": None}
    if settings.STORAGE_BACKEND != "s3":
        return result
    data = read_object(root / "inventory.json")
    try:
        updated = parse_datetime(data["updated_at"])
        age = timezone.now() - updated
        disks = []
        for row in data["disks"]:
            if (not DISK_ID.fullmatch(row["id"]) or not isinstance(row["label"], str)
                    or not PurePosixPath(row["path"]).is_absolute() or type(row["available"]) is not bool
                    or (row["free_bytes"] is not None and type(row["free_bytes"]) is not int)):
                return result
            disks.append({key: row[key] for key in ("id", "label", "path", "available", "free_bytes")})
        current = data["current_path"]
        if current is not None and not isinstance(current, str):
            return result
    except (KeyError, TypeError, ValueError, OverflowError):
        return result
    return {"available": timedelta(seconds=-10) <= age <= FRESHNESS,
            "disks": disks, "current_path": current}


def record_move_event(move, action, ip_address=None, **detail):
    AuditLog.objects.create(
        action=action, model_label=move._meta.label, object_id=str(move.pk),
        object_repr="Déplacement du stockage MinIO du serveur", user_id=move.requested_by_id,
        ip_address=ip_address, changes={"disk_id": move.disk_id, "folder": move.folder,
                                       "status": move.status, **detail},
    )


def set_status(move, status, message):
    if move.status == status and move.message == message:
        return
    move.status, move.message = status, message
    move.save(update_fields=["status", "message", "updated_at"])
    if status not in ACTIVE:
        record_move_event(move, AuditLog.Action.UPDATE, message=message)


def reconcile(move, root, available):
    """Appelé sous verrou SQL. Une opération terminée ne peut jamais être rejouée."""
    if move is None or move.status not in ACTIVE:
        return
    result = read_object(root / "results" / f"{move.pk}.json")
    status = result.get("status")
    message = result.get("message")
    if (result.get("id") == str(move.pk) and status in ("running", "succeeded", "failed")
            and isinstance(message, str)):
        set_status(move, status, message[:600])
    elif (available and not result and timezone.now() - move.updated_at > FRESHNESS
          and not (root / "requests" / f"{move.pk}.json").exists()):
        # Le processus web peut avoir disparu entre le commit SQL et la publication.
        # Ne pas rejouer une demande ancienne lors de la restauration d'une base.
        set_status(move, "failed", "La demande est absente du service de stockage. Vérifiez le dossier actif avant de relancer.")


def publish(root, move_id):
    """Seules les demandes SQL engagées sont visibles de l'agent, en un seul lien atomique."""
    with transaction.atomic():
        move = ServerStorageMove.objects.select_for_update().get(pk=move_id)
        if move.status != "queued":
            return
        directory = root / "requests"
        payload = {"id": str(move.pk), "disk_id": move.disk_id, "folder": move.folder}
        try:
            publish_request(directory, move.pk, payload)
        except OSError:
            set_status(move, "failed", "Impossible de transmettre la demande au service de stockage.")


def move_data(move):
    if move is None:
        return None
    return {"id": str(move.pk), "disk_id": move.disk_id, "folder": move.folder, "status": move.status,
            "message": move.message, "updated_at": move.updated_at}


class ServerLocationView(APIView):
    permission_classes = AttachmentStorageView.permission_classes

    def get(self, request):
        root = Path(settings.FINFLOW_STORAGE_AGENT_DIR)
        state = inventory(root)
        with transaction.atomic():
            move = ServerStorageMove.objects.select_for_update().first()
            reconcile(move, root, state["available"])
            return Response({**state, "job": move_data(move)}, headers={"Cache-Control": "no-store"})

    def post(self, request):
        serializer = MoveInput(data=request.data)
        serializer.is_valid(raise_exception=True)
        values = serializer.validated_data
        root = Path(settings.FINFLOW_STORAGE_AGENT_DIR)
        with transaction.atomic():
            # Même verrou pour une installation neuve et pour une installation déjà configurée.
            AttachmentStorageSettings.objects.select_for_update().get_or_create(pk=1)
            state = inventory(root)
            previous = ServerStorageMove.objects.select_for_update().filter(pk=values["request_id"]).first()
            if previous:
                if previous.disk_id != values["disk_id"] or previous.folder != values["folder"]:
                    raise MoveConflict("Cet identifiant correspond à une autre demande.")
                reconcile(previous, root, state["available"])
                return Response({**state, "job": move_data(previous)}, status=202)
            if not state["available"]:
                raise AgentUnavailable()
            active = ServerStorageMove.objects.select_for_update().filter(status__in=ACTIVE).first()
            reconcile(active, root, True)
            if active and active.status in ACTIVE:
                raise MoveConflict("Un déplacement du stockage serveur est déjà en cours.")
            disk = next((d for d in state["disks"] if d["id"] == values["disk_id"] and d["available"]), None)
            if not disk:
                raise ValidationError({"disk_id": "Ce disque ne figure pas parmi les disques disponibles."})
            if str(PurePosixPath(disk["path"]) / values["folder"]) == state["current_path"]:
                raise MoveConflict("Ce dossier est déjà utilisé par MinIO.")
            move = ServerStorageMove.objects.create(
                id=values["request_id"], disk_id=disk["id"], folder=values["folder"], requested_by=request.user,
                message="Demande en attente de traitement par le serveur.",
            )
            record_move_event(move, AuditLog.Action.CREATE, ip_address=get_current_ip(), previous_path=state["current_path"])
            transaction.on_commit(partial(publish, root, move.pk))
        move.refresh_from_db()
        return Response({**state, "job": move_data(move)}, status=202)
