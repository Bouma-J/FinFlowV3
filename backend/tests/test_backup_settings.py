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
from apps.configuration.models import BackupRequest


URL = "/api/v1/backup-settings/"
pytestmark = pytest.mark.django_db


def write(path, **data):
    path.write_text(json.dumps(data), encoding="utf8")


def inventory(root, network=True):
    now = timezone.now().isoformat()
    write(root / "inventory.json", updated_at=now, destinations=[
        {"id": "serveur", "label": "Disque du serveur", "kind": "local", "path": "/mnt/local",
         "available": True, "free_bytes": 1000000},
        {"id": "nas", "label": "Agence", "kind": "network", "path": "/mnt/nas",
         "available": network, "free_bytes": 1000000 if network else None},
    ])


def report(root, config=None, history=None):
    now = timezone.now().isoformat()
    write(root / "state.json", updated_at=now, config=config, next_run_at=now if config else None,
          last_success_at=now if history else None, history=history or [])


@pytest.fixture
def host(settings, tmp_path):
    settings.FINFLOW_BACKUP_AGENT_DIR = tmp_path
    (tmp_path / "requests").mkdir()
    (tmp_path / "results").mkdir()
    inventory(tmp_path)
    report(tmp_path)
    return tmp_path


@pytest.fixture
def admin(django_user_model):
    return django_user_model.objects.create_user(username="sauvegardes", is_group_level=True, is_staff=True)


def client(user):
    api = APIClient()
    api.force_authenticate(user)
    return api


def schedule(destination="serveur", folder=""):
    return {"destination_id": destination, "folder": folder, "enabled": True, "frequency": "weekly",
            "time": "23:15", "weekday": 6, "timezone": "Africa/Dakar", "retention_days": 30}


@pytest.mark.parametrize(("target", "folder"), [("serveur", ""), ("nas", "FinFlow/Siège")])
def test_backup_operations_and_history(host, admin, target, folder, django_capture_on_commit_callbacks):
    api = client(admin)
    plan = schedule(target, folder)
    actions = [("post", "test/", "test", {"destination_id": target, "folder": folder}),
               ("put", "", "configure", plan), ("post", "run/", "run", {})]
    assert api.get(URL).json()["available"]
    for method, path, action, values in actions:
        identifier = str(uuid4())
        body = {"request_id": identifier, **values}
        req = host / "requests" / (identifier + ".json")
        result = host / "results" / req.name
        send = getattr(api, method)
        with django_capture_on_commit_callbacks(execute=True):
            response = send(URL + path, body, format="json")
            assert not req.exists()
        assert response.status_code == 202 and response.json()["job"]["action"] == action
        assert json.loads(req.read_bytes()) == {"id": identifier, "action": action,
            **({"config": values} if action == "configure" else values)}
        assert send(URL + path, body, format="json").status_code == 202
        assert send(URL + path, {**body, "request_id": str(uuid4())}, format="json").status_code == 409
        write(result, id=identifier, status="running", message="En cours")
        assert api.get(URL).json()["job"]["status"] == "running"
        req.unlink()
        write(result, id=identifier, status="succeeded", message="Terminé")
        if action == "configure":
            report(host, plan)
        if action == "run":
            report(host, plan, [{"id": identifier, "trigger": "manual", "status": "succeeded",
                                 "archive": "sauvegarde.tar.gz", "destination_id": target, "folder": folder,
                                 "internal_extra": "never returned"}])
        response = api.get(URL)
        assert response["Cache-Control"] == "no-store" and response.json()["job"]["status"] == "succeeded"
        assert send(URL + path, body, format="json").json()["job"]["status"] == "succeeded"
        assert not req.exists()
        assert list(AuditLog.objects.filter(object_id=identifier, user=admin).order_by("timestamp").values_list(
            "changes__status", flat=True)) == ["queued", "succeeded"]
        assert not AuditLog.objects.filter(object_id=identifier, changes__has_key="parameters").exists()
    state = api.get(URL).json()
    assert state["config"] == plan and state["next_run_at"] and state["last_success_at"]
    assert state["history"][0]["destination_id"] == target and "internal_extra" not in state["history"][0]


@pytest.mark.parametrize("role", ["anonymous", "branch_admin", "branch_superuser", "group_reader", "expired"])
def test_every_action_requires_group_administration(host, django_user_model, role):
    api = APIClient()
    if role != "anonymous":
        api = client(django_user_model.objects.create_user(
            username=role, is_group_level=role not in ("branch_admin", "branch_superuser"),
            is_staff=role != "group_reader", is_superuser=role == "branch_superuser",
            must_change_password=role == "expired"))
    body = {"request_id": str(uuid4()), **schedule()}
    assert api.get(URL).status_code in (401, 403)
    for method, path in [(api.put, ""), (api.post, "run/"), (api.post, "test/")]:
        assert method(URL + path, body, format="json").status_code in (401, 403)
    assert not BackupRequest.objects.exists()
    assert not list((host / "requests").iterdir())


def test_validation_and_unavailable_mount(host, admin):
    api = client(admin)
    body = {"request_id": str(uuid4()), **schedule()}
    assert api.post(URL + "run/", {"request_id": str(uuid4())}, format="json").status_code == 400
    for invalid in [
        {"destination_id": "foreign"}, {"destination_id": "/mnt/nas"}, {"folder": "/absolu"},
        {"folder": "../ancien"}, {"folder": "a//b"}, {"folder": "a/b/c/d/e/f/g/h/i"},
        {"retention_days": 0}, {"retention_days": 3651}, {"weekday": None}, {"weekday": 7},
        {"time": "19:75"}, {"frequency": "sometimes"}, {"timezone": "Nulle/Part"},
        {"request_id": "x"}, {"password": "x"},
    ]:
        assert api.put(URL, {**body, **invalid}, format="json").status_code == 400, invalid
    assert not BackupRequest.objects.exists()
    plan = schedule("nas")
    report(host, plan)
    inventory(host, network=False)
    assert api.post(URL + "run/", {"request_id": str(uuid4())}, format="json").status_code == 400
    assert api.put(URL, {**body, **plan}, format="json").status_code == 400
    response = api.put(URL, {**body, **plan, "enabled": False}, format="json")
    assert response.status_code == 202


def test_agent_heartbeat_and_failed_publication(host, admin, django_capture_on_commit_callbacks):
    api = client(admin)
    body = {"request_id": str(uuid4()), **schedule(), "frequency": "daily", "weekday": None}
    write(host / "state.json", updated_at=(timezone.now() - timedelta(minutes=4)).isoformat(),
          history=[], config=None)
    assert not api.get(URL).json()["available"]
    assert api.put(URL, body, format="json").status_code == 503
    write(host / "state.json", updated_at=timezone.now().isoformat(), history={}, config=None)
    assert api.put(URL, body, format="json").status_code == 503
    assert not BackupRequest.objects.exists()
    report(host)
    (host / "requests").rmdir()
    with django_capture_on_commit_callbacks(execute=True):
        assert api.put(URL, body, format="json").status_code == 202
    assert api.get(URL).json()["job"]["status"] == "failed"
    assert api.put(URL, {**body, "time": "02:30"}, format="json").status_code == 409


def test_restore_never_replays_a_lost_outbox_entry(host, admin):
    job = BackupRequest.objects.create(id=uuid4(), requested_by=admin, action="run")
    BackupRequest.objects.update(updated_at=timezone.now() - timedelta(hours=1))
    api = client(admin)
    assert api.get(URL).json()["job"]["status"] == "failed"
    assert api.post(URL + "run/", {"request_id": str(job.pk)}, format="json").json()["job"]["status"] == "failed"
    assert not list((host / "requests").iterdir())
    assert AuditLog.objects.filter(object_id=job.pk, changes__status="failed").exists()


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("retry", [True, False])
def test_concurrent_backup_requests(host, admin, django_user_model, retry):
    if connection.vendor != "postgresql":
        pytest.skip("Concurrence vérifiée sur PostgreSQL")
    barrier = Barrier(2)
    identifier = str(uuid4())

    def submit(request_id):
        close_old_connections()
        try:
            api = client(django_user_model.objects.get(pk=admin.pk))
            barrier.wait(timeout=10)
            return api.put(URL, {"request_id": request_id, **schedule()}, format="json").status_code
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(submit, value) for value in [identifier, identifier if retry else str(uuid4())]]
    assert sorted(f.result() for f in futures) == ([202, 202] if retry else [202, 409])
    assert len(list((host / "requests").iterdir())) == BackupRequest.objects.count() == 1
