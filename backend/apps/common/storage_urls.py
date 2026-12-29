"""URLs présignées / accès fichiers (S3 ou local)."""
from __future__ import annotations

from django.conf import settings
from django.core.signing import BadSignature, SignatureExpired, TimestampSigner

from .attachment_storage import active_destination, destination_storage, file_reference, split_reference


CLIENT_FILE_TOKEN_SALT = "finflow.client-file"
CLIENT_FILE_TOKEN_MAX_AGE = 3600  # 1 h — aligné Cache-Control historique


def is_s3_storage() -> bool:
    return getattr(settings, "STORAGE_BACKEND", "local") == "s3"


def sign_client_file_token(client_id, field: str, user_id) -> str:
    """Jeton court pour <img>/<a> sans JWT (stockage local / proxy API)."""
    signer = TimestampSigner(salt=CLIENT_FILE_TOKEN_SALT)
    return signer.sign(f"{client_id}:{field}:{user_id}")


def client_file_token_user(
    token: str | None,
    client_id,
    field: str,
    *,
    max_age: int = CLIENT_FILE_TOKEN_MAX_AGE,
) -> str | None:
    if not token:
        return None
    signer = TimestampSigner(salt=CLIENT_FILE_TOKEN_SALT)
    try:
        value = signer.unsign(token, max_age=max_age)
    except (BadSignature, SignatureExpired):
        return None
    subject, _, user_id = value.rpartition(":")
    return user_id if user_id and subject == f"{client_id}:{field}" else None


def presigned_get_url(key: str, *, expires: int = 3600) -> str | None:
    """Signe le lien public du magasin où cette pièce a été déposée."""
    if not is_s3_storage() or not key:
        return None
    destination, object_key = split_reference(key)
    return destination_storage(destination).presign("get_object", object_key, expires=expires)


def file_download_url(file_field, *, expires: int = 3600, request=None) -> str | None:
    """URL de téléchargement (présignée navigateur si S3, sinon storage.url)."""
    if not file_field or not getattr(file_field, "name", None):
        return None
    if is_s3_storage():
        url = presigned_get_url(file_field.name, expires=expires)
        if url:
            return url
    model = getattr(getattr(file_field, "instance", None), "_meta", None)
    if model and model.label_lower == "contracts.generatedcontract":
        from apps.contracts.downloads import local_contract_file_url
        path = local_contract_file_url(file_field, expires)
        return request.build_absolute_uri(path) if request is not None else path
    if model and model.label_lower == "documents.document" and not is_s3_storage():
        from apps.contracts.downloads import local_ged_contract_url
        path = local_ged_contract_url(file_field.instance, file_field.name, expires)
        if path:
            return request.build_absolute_uri(path) if request is not None else path
    storage = file_field.storage
    name = file_field.name
    try:
        return storage.url(name, expire=expires)
    except TypeError:
        return storage.url(name)


def presign_file_fields(data, instance, *fields, expires: int = 3600, request=None):
    """Remplace les URL django-storages (sans bucket) par des GET présignés."""
    for name in fields:
        field = getattr(instance, name, None)
        if field and getattr(field, "name", None):
            url = file_download_url(field, expires=expires, request=request)
            if url:
                data[name] = url
    return data


def tenant_logo_url(tenant, request=None) -> str | None:
    """
    URL publique du logo filiale, servie via l'API Django.

    Les logos restent proxifiés (petits, branding, cache navigateur simple).
    """
    if tenant is None or not getattr(tenant, "logo", None):
        return None
    if not tenant.logo.name:
        return None
    path = f"/api/v1/tenants/{tenant.pk}/logo/"
    if request is not None:
        return request.build_absolute_uri(path)
    return path


def client_photo_url(client, request=None) -> str | None:
    return client_file_url(client, "photo", request=request)


def client_file_url(client, field: str, request=None) -> str | None:
    """
    URL d'un fichier client.

    Sert les pièces via le proxy qui recontrôle les droits du porteur à chaque consultation.
    """
    if client is None:
        return None
    file_field = getattr(client, field, None)
    if not file_field or not getattr(file_field, "name", None):
        return None

    user = getattr(request, "user", None)
    if not user or not user.is_authenticated:
        return None
    token = sign_client_file_token(client.pk, field, user.pk)
    path = f"/api/v1/clients/{client.pk}/files/{field}/?token={token}"
    if request is not None:
        return request.build_absolute_uri(path)
    return path


CLIENT_FILE_FIELDS = (
    "photo",
    "id_document_scan",
    "ifu_scan",
    "rccm_scan",
    "manager_id_document_scan",
)


def image_content_type(filename: str) -> str:
    name = (filename or "").lower()
    if name.endswith((".jpg", ".jpeg")):
        return "image/jpeg"
    if name.endswith(".png"):
        return "image/png"
    if name.endswith(".webp"):
        return "image/webp"
    if name.endswith(".gif"):
        return "image/gif"
    # SVG volontairement exclu (XSS stocké)
    return "application/octet-stream"


def generate_presigned_upload(
    *,
    key: str,
    size_bytes: int,
    content_type: str = "application/octet-stream",
    expires: int = 900,
) -> dict | None:
    """
    Génère une URL PUT présignée pour un upload direct vers S3/MinIO.
    Retourne None si le stockage n'est pas S3.
    """
    if not is_s3_storage():
        return None

    destination = active_destination()
    url = destination_storage(destination).presign(
        "put_object", key, expires=expires, ContentLength=size_bytes, ContentType=content_type,
    )
    return {
        "upload_url": url,
        "key": file_reference(destination, key),
        "size_bytes": size_bytes,
        "headers": {"Content-Type": content_type},
        "expires_in": expires,
    }
