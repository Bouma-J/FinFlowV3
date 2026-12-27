"""Accusé transactionnel de création du dossier et de dépôt des pièces."""
import hashlib
import json
import uuid

from django.core.files.uploadedfile import UploadedFile
from django.db import transaction
from rest_framework.exceptions import ValidationError
from rest_framework.generics import get_object_or_404
from rest_framework.response import Response

from apps.common.scoped import require_tenant_id
from .models import CreditWriteReceipt


def _value(value):
    if not isinstance(value, UploadedFile):
        return value
    digest = hashlib.sha256()
    position = value.tell()
    for chunk in value.chunks():
        digest.update(chunk)
    value.seek(position)
    return [value.name, digest.hexdigest()]


class CreditWriteReceiptMixin:
    def _record_write(self, write, request, *args, **kwargs):
        key = request.headers.get("Idempotency-Key")
        if not key:
            return write(request, *args, **kwargs)
        try:
            key = uuid.UUID(key)
        except ValueError:
            raise ValidationError("La clé de reprise de l’enregistrement est invalide.")
        data = request.data
        if hasattr(data, "lists"):
            data = {name: [_value(v) for v in values] for name, values in data.lists()}
        payload = [request.method, self.queryset.model._meta.label, kwargs.get("pk"), data]
        digest = hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()
        with transaction.atomic():
            receipt, created = CreditWriteReceipt.objects.get_or_create(
                tenant_id=require_tenant_id(), actor=request.user, key=key,
                defaults={"digest": digest},
            )
            if not created:
                if digest != receipt.digest:
                    raise ValidationError("Cette tentative a déjà enregistré des données différentes. Rouvrez le dossier pour les modifier.")
                instance = get_object_or_404(self.get_queryset(), pk=receipt.object_id)
                self.check_object_permissions(request, instance)
                return Response(self.get_serializer(instance).data)
            response = write(request, *args, **kwargs)
            receipt.object_id = response.data["id"]
            receipt.save(update_fields=["object_id"])
            return response

    def create(self, request, *args, **kwargs):
        return self._record_write(super().create, request, *args, **kwargs)

    def update(self, request, *args, **kwargs):
        return self._record_write(super().update, request, *args, **kwargs)
