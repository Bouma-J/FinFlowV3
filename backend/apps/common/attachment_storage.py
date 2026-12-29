"""Route les nouvelles pièces et conserve la destination des liens existants."""
from functools import cached_property

from botocore.config import Config
from django.conf import settings
from django.core.exceptions import ImproperlyConfigured, SuspiciousFileOperation
from django.core.files.storage import Storage, storages
from storages.backends.s3 import S3Storage


# Marqueur interne des FileField. Aucune rubrique métier ne commence par "~nas/".
# Les références historiques, sans marqueur, désignent toujours le serveur.
NAS_MARKER = "~nas/"


def split_reference(name):
    name = str(name).replace("\\", "/")
    if name.startswith(NAS_MARKER):
        return "nas", name[len(NAS_MARKER):]
    return "server", name


def file_reference(destination, key):
    return NAS_MARKER + key if destination == "nas" else key


def destination_configured(destination):
    return (
        settings.STORAGE_BACKEND == "s3"
        and destination in ("server", "nas")
        and f"attachments_{destination}" in settings.STORAGES
    )


def destination_storage(destination):
    if not destination_configured(destination):
        raise ImproperlyConfigured("Destination des pièces jointes non configurée.")
    return storages[f"attachments_{destination}"]


def active_destination():
    from apps.configuration.models import AttachmentStorageSettings

    return AttachmentStorageSettings.current_destination()


class MinioStorage(S3Storage):
    """I/O sur le réseau interne, liens présignés pour l'adresse du navigateur."""

    def __init__(self, *, public_endpoint=None, **options):
        super().__init__(**options)
        public = public_endpoint or self.custom_domain or self.endpoint_url
        if public and "://" not in public:
            public = f"{self.url_protocol.rstrip(':')}://{public}"
        self.public_endpoint = public.rstrip("/") if public else None
        self.client_config = self.client_config.merge(
            Config(connect_timeout=3, read_timeout=30, retries={"total_max_attempts": 2})
        )

    @cached_property
    def signing_client(self):
        if self.public_endpoint == self.endpoint_url:
            return self.connection.meta.client
        return self._create_session().client(
            "s3", endpoint_url=self.public_endpoint, region_name=self.region_name,
            config=self.client_config, verify=self.verify,
        )

    def presign(self, operation, key, *, expires, **params):
        return self.signing_client.generate_presigned_url(
            operation, Params={"Bucket": self.bucket_name, "Key": key, **params},
            ExpiresIn=expires,
        )


def save_to_destination(destination, key, content, max_length=None):
    # Le marqueur compte dans la longueur du champ SQL, jamais dans la clé MinIO.
    if split_reference(key)[0] == "nas":
        raise SuspiciousFileOperation("Préfixe réservé aux références internes de stockage.")
    limit = max_length
    if max_length is not None and destination == "nas":
        limit -= len(NAS_MARKER)
        if limit <= 0:
            raise SuspiciousFileOperation("Nom de fichier trop long pour ce champ.")
    name = destination_storage(destination).save(key, content, max_length=limit)
    return file_reference(destination, name)


class AttachmentStorage(Storage):
    def save(self, name, content, max_length=None):
        # Une seule lecture du paramètre pour toute l'écriture, même si un autre
        # administrateur bascule le stockage pendant le transfert.
        return save_to_destination(active_destination(), name or content.name, content, max_length)

    def _open(self, name, mode="rb"):
        destination, key = split_reference(name)
        return destination_storage(destination).open(key, mode)

    def exists(self, name):
        destination, key = split_reference(name)
        return destination_storage(destination).exists(key)

    def size(self, name):
        destination, key = split_reference(name)
        return destination_storage(destination).size(key)

    def delete(self, name):
        destination, key = split_reference(name)
        return destination_storage(destination).delete(key)

    def get_modified_time(self, name):
        destination, key = split_reference(name)
        return destination_storage(destination).get_modified_time(key)

    def url(self, name, *, expire=3600):
        destination, key = split_reference(name)
        return destination_storage(destination).presign("get_object", key, expires=expire)
