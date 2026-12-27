"""Liens temporaires pour les actes privés lorsque les fichiers sont stockés localement."""
from pathlib import Path

from django.core import signing
from django.http import FileResponse, Http404
from django.urls import reverse
from django.views.decorators.http import require_safe
from django.views.static import serve

from .models import GeneratedContract


_SALT = "contracts.local-download"


def local_contract_file_url(field, expires):
    token = signing.dumps(
        [str(field.instance.pk), field.field.name, field.name, min(expires, 3600)],
        salt=_SALT,
    )
    return reverse("v1:local-contract-file", args=[token])


@require_safe
def download_local_contract(request, token):
    try:
        signer = signing.TimestampSigner(salt=_SALT)
        contract_id, field_name, key, expires = signer.unsign_object(token, max_age=3600)
        signer.unsign(token, max_age=expires)
    except signing.BadSignature as exc:
        raise Http404 from exc
    if field_name not in {"file", "signed_file"}:
        raise Http404
    contract = GeneratedContract.all_tenants.filter(pk=contract_id).first()
    field = getattr(contract, field_name, None)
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
    if len(parts) >= 3 and parts[0].casefold() == "contracts" and parts[2].casefold() in {"generated", "signed"}:
        raise Http404
    return serve(request, path, document_root=document_root)
