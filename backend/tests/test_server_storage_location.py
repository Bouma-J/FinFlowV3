import json
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier
from uuid import uuid4

import pytest
from django.db import close_old_connections, connection, connections
from django.utils import timezone
from rest_framework.test import APIClient

from apps.audit.models import AuditLog
from apps.configuration.models import ServerStorageMove


URL = "/api/v1/attachment-storage/server-location/"
pytestmark = pytest.mark.django_db


@pytest.fixture
def host(settings, tmp_path):
    settings.FINFLOW_STORAGE_AGENT_DIR = tmp_path
    settings.STORAGE_BACKEND = "s3"
    (tmp_path / "requests").mkdir()
    (tmp_path / "results").mkdir()
    publish_inventory(tmp_path)
    return tmp_path


def publish_inventory(root, current="/ancien/minio", last_seen=None):
    disks = [{"id": "disque-2", "label": "Disque de données", "path": "/disque2",
              "free_bytes": 200000000, "available": True}]
    (root / "inventory.json").write_text(json.dumps({
        "updated_at": (last_seen or timezone.now()).isoformat(), "current_path": current, "disks": disks,
    }), encoding="utf-8")


@pytest.fixture
def admin(django_user_model):
    return django_user_model.objects.create_user(username="supervision", is_group_level=True, is_staff=True)


def client(user):
    api = APIClient()
    api.force_authenticate(user)
    return api


def payload():
    return {"request_id": str(uuid4()), "disk_id": "disque-2", "folder": "Pièces de crédit/Archives 2026"}


@pytest.mark.parametrize("outcome", ["succeeded", "failed"])
def test_move_retries_status_and_audit(host, admin, outcome, django_capture_on_commit_callbacks):
    api = client(admin)
    data = payload()
    state = api.get(URL)
    assert state.status_code == 200 and state.json()["current_path"] == "/ancien/minio"
    assert state.json()["available"] and state.json()["job"] is None
    request_file = host / "requests" / (data["request_id"] + ".json")
    with django_capture_on_commit_callbacks(execute=True):
        accepted = api.post(URL, data, format="json")
        assert not request_file.exists()
    assert accepted.status_code == 202 and accepted.json()["job"]["status"] == "queued"
    assert json.loads(request_file.read_text()) == {"id": data["request_id"], "disk_id": "disque-2", "folder": "Pièces de crédit/Archives 2026"}
    assert api.post(URL, data, format="json").status_code == 202
    assert api.post(URL, {**data, "folder": "autre"}, format="json").status_code == 409
    assert api.post(URL, payload(), format="json").status_code == 409
    assert len(list((host / "requests").iterdir())) == 1

    result_file = host / "results" / request_file.name
    def publish(status):
        result_file.write_text(json.dumps({"id": data["request_id"], "status": status, "message": status,
                                           "updated_at": timezone.now().isoformat()}))
    publish("running")
    assert api.get(URL).json()["job"]["status"] == "running"
    publish(outcome)
    request_file.unlink()
    expected = "/disque2/Pièces de crédit/Archives 2026" if outcome == "succeeded" else "/ancien/minio"
    publish_inventory(host, expected)
    state = api.get(URL).json()
    assert state["job"]["status"] == outcome and state["current_path"] == expected
    assert api.post(URL, data, format="json").json()["job"]["status"] == outcome
    assert not request_file.exists()
    assert list(AuditLog.objects.filter(object_id=data["request_id"], user=admin).order_by("timestamp")
                .values_list("changes__status", flat=True)) == ["queued", outcome]


def test_host_validation_and_publishing_failure(host, admin, django_capture_on_commit_callbacks):
    api = client(admin)
    data = payload()
    for folder in ("", "/absolu", "../sortie", ".interne", "double//niveau", "fin.", "fin ", "é" * 33, "a/b/c/d/e/f/g/h/i"):
        assert api.post(URL, {**data, "folder": folder}, format="json").status_code == 400
    assert api.post(URL, {**data, "disk_id": "indisponible"}, format="json").status_code == 400
    publish_inventory(host, "/disque2/Pièces de crédit/Archives 2026")
    assert api.post(URL, data, format="json").status_code == 409
    publish_inventory(host, last_seen=timezone.now() - timedelta(minutes=3))
    assert not api.get(URL).json()["available"]
    assert api.post(URL, data, format="json").status_code == 503
    assert not ServerStorageMove.objects.exists()
    publish_inventory(host)
    (host / "requests").rmdir()
    with django_capture_on_commit_callbacks(execute=True):
        api.post(URL, data, format="json")
    assert api.get(URL).json()["job"]["status"] == "failed"


def test_unpublished_operation_can_be_recovered_without_replaying_it(host, admin):
    api = client(admin)
    move = ServerStorageMove.objects.create(id=uuid4(), disk_id="disque-2", folder="ancien", requested_by=admin)
    ServerStorageMove.objects.update(updated_at=timezone.now() - timedelta(minutes=3))
    assert api.get(URL).json()["job"]["status"] == "failed"
    assert not list((host / "requests").iterdir())
    assert AuditLog.objects.filter(object_id=move.pk, changes__status="failed").exists()


@pytest.mark.parametrize("role", ["anonymous", "branch_admin", "group_reader", "expired"])
def test_group_administration_required(host, django_user_model, role):
    api = APIClient()
    if role != "anonymous":
        api = client(django_user_model.objects.create_user(username=role, is_group_level=role != "branch_admin",
                     is_staff=role != "group_reader", must_change_password=role == "expired"))
    assert api.get(URL).status_code in (401, 403)
    assert api.post(URL, payload(), format="json").status_code in (401, 403)
    assert not ServerStorageMove.objects.exists()
    assert not list((host / "requests").iterdir())


@pytest.mark.django_db(transaction=True)
def test_two_simultaneous_submissions_only_publish_one_postgres(host, admin, django_user_model):
    if connection.vendor != "postgresql":
        pytest.skip("Vérification concurrente sur PostgreSQL")
    barrier = Barrier(2)

    def submit():
        close_old_connections()
        try:
            api = client(django_user_model.objects.get(pk=admin.pk))
            barrier.wait(timeout=10)
            return api.post(URL, payload(), format="json").status_code
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = [pool.submit(submit) for _ in range(2)]
    assert sorted(result.result() for result in results) == [202, 409]
    assert ServerStorageMove.objects.count() == len(list((host / "requests").iterdir())) == 1
