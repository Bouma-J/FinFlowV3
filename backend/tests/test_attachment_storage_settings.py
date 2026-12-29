from secrets import token_hex

import pytest
from django.core.files.base import ContentFile
from django.core.files.storage import FileSystemStorage
from rest_framework.test import APIClient

from apps.audit.models import AuditLog
from apps.configuration import attachment_storage
from apps.configuration.models import AttachmentStorageSettings


URL = "/api/v1/attachment-storage/"
pytestmark = pytest.mark.django_db


@pytest.fixture
def group_admin(django_user_model):
    user = django_user_model.objects.create_user(username="storage_admin", is_group_level=True, is_staff=True)
    api = APIClient()
    api.force_authenticate(user)
    return api, user


@pytest.fixture
def destinations(monkeypatch, tmp_path):
    stores = {key: FileSystemStorage(location=tmp_path / key) for key in ("server", "nas")}
    monkeypatch.setattr(attachment_storage, "destination_configured", stores.__contains__)
    monkeypatch.setattr(attachment_storage, "destination_storage", stores.__getitem__)
    monkeypatch.setattr(attachment_storage, "create_browser_marker",
                        lambda storage, key: storage.save(key, ContentFile(token_hex(32).encode())))
    for storage in stores.values():
        monkeypatch.setattr(storage, "presign", lambda operation, key, expires: f"https://minio.test/{key}",
                            raising=False)
    return stores


def read_probe(api, destination, storage):
    response = api.post(URL + "test/", {"destination": destination}, format="json")
    assert response.status_code == 200
    data = response.json()
    key = f"_finflow/probes/browser-{destination}.txt"
    assert data["read_url"] == f"https://minio.test/{key}"
    with storage.open(key) as marker:
        proof = marker.read().decode("ascii")
    assert len(proof) == 64
    assert data == {"success": True, "destination": destination, "read_url": data["read_url"],
                    "read_prefix": proof[:16]}
    return proof


def test_probe_and_change_storage_in_both_directions(group_admin, destinations, tmp_path):
    api, user = group_admin
    initial = api.get(URL).json()
    assert initial == {
        "active_destination": "server",
        "destinations": [{"key": "server", "configured": True}, {"key": "nas", "configured": True}],
    }
    for destination in ("nas", "server"):
        previous = AttachmentStorageSettings.current_destination()
        proof = read_probe(api, destination, destinations[destination])
        assert AttachmentStorageSettings.current_destination() == previous
        response = api.put(URL, {"destination": destination, "read_proof": proof}, format="json")
        assert response.status_code == 200
        assert response.json()["active_destination"] == destination
        assert api.get(URL).json()["active_destination"] == destination
        files = [path.name for path in (tmp_path / destination).rglob("*") if path.is_file()]
        assert files == [f"browser-{destination}.txt"]
        assert AuditLog.objects.get(
            user=user, tenant__isnull=True, model_label=AttachmentStorageSettings._meta.label,
            changes={"previous": previous, "destination": destination},
        ).action == AuditLog.Action.UPDATE


@pytest.mark.parametrize("profile", ["anonymous", "filiale", "group_readonly", "password_expired"])
def test_unprivileged_users_cannot_manage_or_probe_storage(profile, tenant_a, django_user_model, monkeypatch):
    def unexpected_access(_destination):
        pytest.fail("Aucune sonde ni lecture de configuration ne doit être exécutée")

    monkeypatch.setattr(attachment_storage, "destination_configured", unexpected_access)
    api = APIClient()
    if profile != "anonymous":
        user = django_user_model.objects.create_user(
            username=f"storage_{profile}", tenant=tenant_a if profile == "filiale" else None,
            is_staff=profile != "group_readonly", is_group_level=profile != "filiale",
            must_change_password=profile == "password_expired",
        )
        api.force_authenticate(user)
    for response in (api.get(URL), api.post(URL + "test/", {"destination": "nas"}, format="json"),
                     api.put(URL, {"destination": "nas"}, format="json")):
        assert response.status_code in {401, 403}
    assert not AttachmentStorageSettings.objects.exists()


def test_undeclared_destinations_and_unconfigured_nas(group_admin, monkeypatch):
    api, _ = group_admin
    monkeypatch.setattr(attachment_storage, "destination_configured", lambda destination: destination == "server")
    assert api.get(URL).json()["destinations"][-1] == {"key": "nas", "configured": False}
    for destination in ("//host/share", "nas"):
        assert api.put(URL, {"destination": destination, "read_proof": "0" * 64}, format="json").status_code == 400
        assert api.post(URL + "test/", {"destination": destination}, format="json").status_code == 400
    assert AttachmentStorageSettings.current_destination() == "server"


@pytest.mark.parametrize("failure", ["write", "read", "corrupt", "delete"])
def test_failed_activation_keeps_the_previous_destination(group_admin, destinations, monkeypatch, failure):
    api, _ = group_admin
    storage = destinations["nas"]
    proof = read_probe(api, "nas", storage)

    def offline(*args):
        raise OSError("Adresse privée du stockage")

    if failure == "corrupt":
        monkeypatch.setattr(storage, "open", lambda *args: ContentFile(b"incorrect"))
    else:
        method = {"write": "save", "read": "open", "delete": "delete"}[failure]
        monkeypatch.setattr(storage, method, offline)
    response = api.put(URL, {"destination": "nas", "read_proof": proof}, format="json")
    assert response.status_code == 503
    assert b"Adresse priv" not in response.content
    assert AttachmentStorageSettings.current_destination() == "server"
    assert not AuditLog.objects.filter(model_label=AttachmentStorageSettings._meta.label).exists()


def test_public_read_must_match_the_requested_bucket(group_admin, destinations):
    api, _ = group_admin
    server_proof = read_probe(api, "server", destinations["server"])
    nas_proof = read_probe(api, "nas", destinations["nas"])
    assert read_probe(api, "nas", destinations["nas"]) == nas_proof
    for payload in ({}, {"read_proof": nas_proof[:16]}, {"read_proof": server_proof}):
        assert api.put(URL, {"destination": "nas", **payload}, format="json").status_code == 400
    assert AttachmentStorageSettings.current_destination() == "server"
