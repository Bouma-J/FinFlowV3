"""Classement privé des pièces rattachées à un dossier de crédit."""
import os
import re
from contextlib import contextmanager
from contextvars import ContextVar

from django.core.exceptions import ValidationError
from django.db import transaction

from apps.common.files import safe_filename


_CODE = re.compile(r"[A-Z0-9][A-Z0-9_-]*\Z")
_RESERVED = re.compile(r"(?:AUX|CON|NUL|PRN|COM[0-9]|LPT[0-9])\Z")
_RUBRIQUE = re.compile(r"[A-Za-z0-9_-]+(?:/[A-Za-z0-9_-]+)*\Z")
_preview = ContextVar("credit_storage_preview", default=False)


@contextmanager
def preview_credit_storage_paths():
    """Projeter les répertoires d'une simulation, y compris depuis la GED."""
    token = _preview.set(True)
    try:
        yield
    finally:
        _preview.reset(token)


def _segment(code, kind, identifier):
    if _CODE.fullmatch(code or "") and not _RESERVED.fullmatch(code):
        return code
    # Un ancien code libre peut contenir des séparateurs, ou ne différer que
    # par la casse sur un partage réseau. « ~ » est réservé à ces replis.
    label = re.sub(r"[^A-Za-z0-9_-]+", "-", code or "").strip("-_") or kind
    return f"{label}~{str(identifier).replace('-', '')}"


def initial_tenant_segment(tenant_code, tenant_id):
    return _segment(tenant_code, "filiale", tenant_id)


def initial_storage_directory(tenant_segment, reference, application_id):
    dossier = _segment(reference, "dossier", application_id)
    return f"credits/{tenant_segment}/{dossier}"


def distinct_directory(directory, identifier):
    suffix = f"~{str(identifier).replace('-', '')}"
    return directory if directory.endswith(suffix) else directory + suffix


def tenant_segment(tenant_id, code, *, reserve):
    from .models import CreditStorageNamespace

    spaces = CreditStorageNamespace.objects
    existing = spaces.filter(tenant_id=tenant_id).values_list("segment", flat=True).first()
    if existing:
        return existing
    candidate = initial_tenant_segment(code, tenant_id)
    if spaces.filter(segment=candidate).exists():
        candidate = distinct_directory(candidate, tenant_id)
    if reserve:
        spaces.create(tenant_id=tenant_id, segment=candidate)
    return candidate


def credit_storage_root(application):
    if application.storage_directory:
        return application.storage_directory
    if _preview.get():
        segment = tenant_segment(application.tenant_id, application.tenant.code, reserve=False)
        directory = initial_storage_directory(segment, application.reference, application.pk)
        return distinct_directory(directory, application.pk)
    # FieldFile peut écrire avant le premier INSERT. Inversement une insertion
    # en masse peut avoir contourné save() : figer son classement au premier dépôt.
    with transaction.atomic():
        application.assign_storage_directory(early=application._state.adding)
    return application.storage_directory


def credit_storage_path(application, rubrique, filename, *, tenant_id=None):
    if tenant_id is not None and str(tenant_id) != str(application.tenant_id):
        raise ValidationError("La pièce et le dossier de crédit doivent appartenir à la même filiale.")
    if not _RUBRIQUE.fullmatch(rubrique):
        raise ValidationError("La rubrique du document est invalide.")
    directory = f"{credit_storage_root(application)}/{rubrique}"
    name = safe_filename(filename)
    # Les FileField du dossier disposent de 255 caractères, chemin compris.
    base, extension = os.path.splitext(name)
    available = 255 - len(directory) - len(extension) - 1
    if available < 1:
        raise ValidationError("Le chemin de la pièce dépasse la longueur du stockage documentaire.")
    return f"{directory}/{base[:available]}{extension}"
