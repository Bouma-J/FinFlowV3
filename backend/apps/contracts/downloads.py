"""Liens temporaires pour les actes privés lorsque les fichiers sont stockés localement."""
from pathlib import Path, PurePosixPath

from django.core import signing
from django.http import FileResponse, Http404
from django.urls import reverse
from django.views.decorators.http import require_safe
from django.views.static import serve

from .models import GeneratedContract


_SALT = "contracts.local-download"


def _local_file_url(record_id, field_name, key, expires):
    token = signing.dumps(
        [str(record_id), field_name, key, min(expires, 3600)],
        salt=_SALT,
    )
    return reverse("v1:local-contract-file", args=[token])


def local_contract_file_url(field, expires):
    return _local_file_url(field.instance.pk, field.field.name, field.name, expires)


def _is_contract_path(parts):
    segments = tuple(part.casefold() for part in parts)
    legacy = len(parts) >= 3 and segments[0] == "contracts" and segments[2] in {"generated", "signed"}
    classified = len(parts) >= 4 and segments[0] == "credits" and segments[3] == "contrats"
    return legacy or classified


def local_ged_contract_url(document, key, expires):
    # Une entrée GED déjà autorisée peut partager l'objet protégé du contrat.
    if not _is_contract_path(PurePosixPath(key).parts):
        return None
    return _local_file_url(document.pk, "ged", key, expires)


@require_safe
def download_local_contract(request, token):
    try:
        signer = signing.TimestampSigner(salt=_SALT)
        record_id, field_name, key, expires = signer.unsign_object(token, max_age=3600)
        signer.unsign(token, max_age=expires)
    except signing.BadSignature as exc:
        raise Http404 from exc
    if field_name == "ged":
        from apps.documents.models import Document
        record = Document.all_tenants.filter(pk=record_id).first()
        field = getattr(record, "file", None)
    elif field_name in {"file", "signed_file"}:
        record = GeneratedContract.all_tenants.filter(pk=record_id).first()
        field = getattr(record, field_name, None)
    else:
        raise Http404
    if not field or field.name != key:
        raise Http404
    try:
        response = FileResponse(field.open("rb"), as_attachment=True, filename=Path(key).name)
    except FileNotFoundError as exc:
        raise Http404 from exc
    response["Cache-Control"] = "private, no-store"
    return response


def serve_development_media(request, path, document_root):
    root = Path(document_root).resolve()
    try:
        parts = (root / path).resolve().relative_to(root).parts
    except (OSError, ValueError):
        raise Http404
    if _is_contract_path(parts):
        raise Http404
    return serve(request, path, document_root=document_root)
