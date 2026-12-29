"""Administration Groupe des sauvegardes, dont l'échéancier reste actif sur l'hôte."""
from datetime import timedelta
from functools import partial
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from django.conf import settings
from django.db import IntegrityError, transaction
from django.utils import timezone
from django.utils.dateparse import parse_datetime
from rest_framework import serializers
from rest_framework.exceptions import APIException, ValidationError
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.audit.context import get_current_ip
from apps.audit.models import AuditLog
from apps.common.permissions import IsGroupAdministrator, MustChangePasswordGate
from .agent_files import DISK_ID, publish_request, read_object, relative_folder
from .models import BackupRequest


PENDING = ("queued", "running")
HISTORY_FIELDS = ("id", "status", "trigger", "destination_id", "folder", "started_at", "finished_at", "message", "archive")


class BackupConflict(APIException):
    status_code = 409


class BackupUnavailable(APIException):
    status_code = 503
    default_detail = "Le service de sauvegarde de l’instance est indisponible. Actualisez la page avant de réessayer."


class BackupGroupAdministrator(IsGroupAdministrator):
    def has_permission(self, request, view):
        return super().has_permission(request, view) and request.user.is_group_level


class Destination(serializers.Serializer):
    destination_id = serializers.RegexField(DISK_ID)
    folder = serializers.CharField(max_length=240, allow_blank=True, trim_whitespace=False)

    def validate_folder(self, value):
        return relative_folder(value) if value else ""


class Schedule(Destination):
    enabled = serializers.BooleanField(required=True)
    frequency = serializers.ChoiceField(choices=("daily", "weekly"))
    time = serializers.RegexField(r"^(?:[01][0-9]|2[0-3]):[0-5][0-9]\Z")
    weekday = serializers.IntegerField(min_value=0, max_value=6, allow_null=True)
    timezone = serializers.CharField(max_length=80)
    retention_days = serializers.IntegerField(min_value=1, max_value=3650)

    def validate_timezone(self, value):
        try:
            ZoneInfo(value)
        except (ZoneInfoNotFoundError, ValueError):
            raise ValidationError("Fuseau horaire inconnu.")
        return value

    def validate(self, attrs):
        if attrs["frequency"] == "weekly" and attrs["weekday"] is None:
            raise ValidationError({"weekday": "Choisissez le jour de la semaine."})
        return attrs


def recent(value):
    try:
        return timedelta(seconds=-15) <= timezone.now() - parse_datetime(value) <= timedelta(minutes=3)
    except (TypeError, ValueError, OverflowError):
        return False


def host_state(root):
    inventory = read_object(root / "inventory.json")
    report = read_object(root / "state.json", limit=1000000)
    destination_rows = inventory.get("destinations")
    history_rows = report.get("history")
    healthy = isinstance(destination_rows, list) and isinstance(history_rows, list) and "config" in report
    destinations = []
    for item in destination_rows if isinstance(destination_rows, list) else []:
        if (isinstance(item, dict) and isinstance(item.get("id"), str) and DISK_ID.fullmatch(item["id"])
                and isinstance(item.get("label"), str) and isinstance(item.get("path"), str)
                and item.get("kind") in ("local", "network") and type(item.get("available")) is bool
                and (item.get("free_bytes") is None or type(item.get("free_bytes")) is int)):
            destinations.append({k: item.get(k) for k in ("id", "label", "path", "kind", "available", "free_bytes")})
        else:
            healthy = False
    config = None
    if report.get("config") is not None:
        serializer = Schedule(data=report["config"])
        if serializer.is_valid():
            config = dict(serializer.validated_data)
        else:
            healthy = False
    history = [{k: row.get(k) for k in HISTORY_FIELDS}
               for row in (history_rows[:100] if isinstance(history_rows, list) else []) if isinstance(row, dict)]
    return {
        "available": healthy and recent(inventory.get("updated_at")) and recent(report.get("updated_at")),
        "destinations": destinations, "config": config, "history": history,
        "next_run_at": report.get("next_run_at"), "last_success_at": report.get("last_success_at"),
    }


def job_data(job):
    if job is None:
        return None
    return {"id": str(job.pk), "action": job.action, "status": job.status,
            "message": job.message, "updated_at": job.updated_at}


def accepted(state, job):
    return Response({**state, "job": job_data(job)}, status=202, headers={"Cache-Control": "no-store"})


def replay(job, action, parameters, root, state):
    if job.action != action or job.parameters != parameters:
        raise BackupConflict("Cet identifiant correspond à une autre demande.")
    reconcile(job, root, state["available"])
    return accepted(state, job)


def log_request(job, action, *, ip_address=None, **detail):
    AuditLog.objects.create(
        user_id=job.requested_by_id, action=action, model_label=job._meta.label,
        object_id=str(job.pk), object_repr="Sauvegardes de l’instance", ip_address=ip_address,
        changes={"action": job.action, "status": job.status, **detail},
    )


def set_status(job, status, message):
    if job.status == status and job.message == message:
        return
    job.status, job.message = status, message
    job.save(update_fields=("status", "message", "updated_at"))
    if status not in PENDING:
        log_request(job, AuditLog.Action.UPDATE, message=message)


def reconcile(job, root, online):
    if job is None or job.status not in PENDING:
        return
    result = read_object(root / "results" / f"{job.pk}.json")
    if (result.get("id") == str(job.pk) and result.get("status") in ("running", "succeeded", "failed")
            and isinstance(result.get("message"), str)):
        set_status(job, result["status"], result["message"][:600])
    elif (online and not result and timezone.now() - job.updated_at > timedelta(minutes=3)
          and not (root / "requests" / f"{job.pk}.json").exists()):
        # La base peut avoir été restaurée entre la validation SQL et la publication.
        # Une ancienne commande ne doit jamais relancer une sauvegarde ou une rétention.
        set_status(job, "failed", "La demande n’a pas été retrouvée par le service de sauvegarde.")


def send_to_host(root, job_id):
    with transaction.atomic():
        job = BackupRequest.objects.select_for_update().get(pk=job_id)
        if job.status != "queued":
            return
        payload = {"id": str(job.pk), "action": job.action}
        if job.action == "configure":
            payload["config"] = job.parameters
        else:
            payload.update(job.parameters)
        try:
            publish_request(root / "requests", job.pk, payload)
        except OSError:
            set_status(job, "failed", "La demande n’a pas pu être transmise au service de sauvegarde.")


def validate_destination(action, parameters, state):
    if not state["available"]:
        raise BackupUnavailable()
    config = state["config"]
    if action == "run" and config is None:
        raise ValidationError({"detail": "Enregistrez une destination avant de lancer une sauvegarde."})
    target = config if action == "run" else parameters
    # L'admin doit pouvoir suspendre les prochains départs si le NAS est hors ligne.
    if (action == "configure" and not target["enabled"] and config
            and all(target[k] == config[k] for k in ("destination_id", "folder"))):
        return
    if not any(d["id"] == target["destination_id"] and d["available"] for d in state["destinations"]):
        raise ValidationError({"destination_id": "Choisissez une destination de sauvegarde disponible."})


class BackupSettingsView(APIView):
    permission_classes = [IsAuthenticated, MustChangePasswordGate, BackupGroupAdministrator]

    def get(self, request):
        root = Path(settings.FINFLOW_BACKUP_AGENT_DIR)
        state = host_state(root)
        with transaction.atomic():
            job = BackupRequest.objects.select_for_update().first()
            reconcile(job, root, state["available"])
        return Response({**state, "job": job_data(job)}, headers={"Cache-Control": "no-store"})

    def put(self, request):
        return self.submit(request, "configure", Schedule)

    def submit(self, request, action, serializer_type=None):
        if not isinstance(request.data, dict):
            raise ValidationError({"detail": "Objet JSON attendu."})
        job_id = serializers.UUIDField().run_validation(request.data.get("request_id"))
        parameters = {}
        fields = {k: request.data[k] for k in request.data if k != "request_id"}
        serializer = serializer_type(data=fields) if serializer_type else None
        if set(fields) - (set(serializer.fields) if serializer is not None else set()):
            raise ValidationError({"detail": "Paramètre de sauvegarde inconnu."})
        if serializer is not None:
            serializer.is_valid(raise_exception=True)
            parameters = dict(serializer.validated_data)
        root = Path(settings.FINFLOW_BACKUP_AGENT_DIR)
        state = host_state(root)
        try:
            with transaction.atomic():
                previous = BackupRequest.objects.select_for_update().filter(pk=job_id).first()
                if previous:
                    return replay(previous, action, parameters, root, state)
                validate_destination(action, parameters, state)
                active = BackupRequest.objects.select_for_update().filter(status__in=PENDING).first()
                if active and active.pk == job_id:
                    return replay(active, action, parameters, root, state)
                reconcile(active, root, state["available"])
                if active and active.status in PENDING:
                    raise BackupConflict("Une demande de sauvegarde est déjà en cours de traitement.")
                job = BackupRequest.objects.create(id=job_id, action=action, parameters=parameters,
                                                   requested_by=request.user, message="Demande transmise au serveur.")
                # Le journal Groupe peut être lu par les auditeurs. Les paramètres
                # exacts restent sur la demande protégée identifiée par object_id.
                log_request(job, AuditLog.Action.CREATE, ip_address=get_current_ip())
                transaction.on_commit(partial(send_to_host, root, job.pk))
        except IntegrityError:
            with transaction.atomic():
                previous = BackupRequest.objects.select_for_update().filter(pk=job_id).first()
                if previous:
                    return replay(previous, action, parameters, root, state)
                if BackupRequest.objects.filter(status__in=PENDING).exists():
                    raise BackupConflict("Une autre demande a été enregistrée. Actualisez son état avant de réessayer.")
            raise
        job.refresh_from_db()
        return accepted(state, job)


class BackupTestView(BackupSettingsView):
    http_method_names = ["post", "options"]

    def post(self, request):
        return self.submit(request, "test", Destination)


class BackupRunView(BackupSettingsView):
    http_method_names = ["post", "options"]

    def post(self, request):
        return self.submit(request, "run")
