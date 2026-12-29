"""Échanges atomiques entre l'application et les services d'exploitation de l'hôte."""
import json
import os
import re
import tempfile
import unicodedata
from pathlib import Path

from rest_framework.exceptions import ValidationError


DISK_ID = re.compile(r"[a-zA-Z0-9_-]{1,64}\Z")
FOLDER_PART = re.compile(r"[\w-][\w .-]*\Z")


def relative_folder(value):
    parts = value.split("/")
    if (not unicodedata.is_normalized("NFC", value) or len(parts) > 8
            or not all(FOLDER_PART.fullmatch(part) and len(part.encode()) <= 64
                       and not part.endswith((" ", ".")) for part in parts)
            or len(value.encode()) > 240):
        raise ValidationError("Indiquez un chemin relatif de 1 à 8 noms (64 octets par nom, 240 octets au total).")
    return value


def read_object(path, limit=131072):
    try:
        with path.open("rb") as stream:
            raw = stream.read(limit + 1)
        if len(raw) > limit:
            return {}
        value = json.loads(raw)
    except (OSError, ValueError, UnicodeError):
        return {}
    return value if isinstance(value, dict) else {}


def publish_request(directory, request_id, payload):
    """Le lecteur ne peut jamais observer de JSON partiel ni de remplacement."""
    temp_path = None
    try:
        with tempfile.NamedTemporaryFile(dir=directory, prefix=".request-", delete=False) as stream:
            temp_path = Path(stream.name)
            stream.write(json.dumps(payload).encode("utf-8"))
            stream.flush()
            os.fsync(stream.fileno())
        try:
            os.link(temp_path, directory / f"{request_id}.json")
        except FileExistsError:
            pass
    finally:
        if temp_path:
            temp_path.unlink(missing_ok=True)
