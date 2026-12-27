from datetime import timedelta

import pyotp
import pytest
from django.core.cache import cache
from django.test import Client
from django.urls import reverse
from django.utils import timezone
from rest_framework.test import APIClient
from rest_framework_simplejwt.tokens import AccessToken

from apps.accounts.models import LoginSession, User
from apps.tenants.models import Agency


pytestmark = pytest.mark.django_db
AUTH = "/api/v1/auth/"
ME = "/api/v1/users/me/"
PASSWORD = "FinFlow-Session-2026!"


@pytest.fixture
def account(tenant_a):
    cache.clear()
    return User.objects.create_user(
        username="session-recette", tenant=tenant_a, data_scope="TENANT", password=PASSWORD,
    )


def login(user):
    response = APIClient().post(AUTH + "token/", {"username": user.username, "password": PASSWORD})
    assert response.status_code == 200, response.data
    return response.data


def bearer(pair):
    client = APIClient()
    client.credentials(HTTP_AUTHORIZATION="Bearer " + pair["access"])
    return client


def assert_idle(response):
    assert response.status_code == 401 and response.data["errors"]["code"] == "session_idle_expired"


def test_only_explicit_activity_extends_the_session_and_refresh_keeps_its_identity(account, monkeypatch):
    now = timezone.now()
    monkeypatch.setattr(timezone, "now", lambda: now)
    first = login(account)
    api = bearer(first)
    assert first["idle_timeout_minutes"] == 2
    session = LoginSession.objects.get()
    assert session.expires_at == now + timedelta(minutes=2)
    now += timedelta(seconds=80)
    assert api.get(ME).data["idle_expires_at"]
    rotated = APIClient().post(AUTH + "token/refresh/", {"refresh": first["refresh"]})
    assert rotated.status_code == 200
    assert AccessToken(rotated.data["access"])["sid"] == str(session.pk)
    session.refresh_from_db()
    assert session.expires_at == now + timedelta(seconds=40)
    active = bearer(rotated.data)
    touch = active.post(AUTH + "session/activity/")
    assert touch.status_code == 200 and touch.data["idle_timeout_minutes"] == 2
    session.refresh_from_db()
    assert session.expires_at == now + timedelta(minutes=2)
    now += timedelta(minutes=2)
    assert_idle(active.get(ME))
    assert_idle(active.post(AUTH + "session/activity/"))
    assert_idle(APIClient().post(AUTH + "token/refresh/", {"refresh": rotated.data["refresh"]}))


@pytest.mark.parametrize("action", ["session/lock/", "logout/"])
def test_revoking_one_login_immediately_invalidates_its_access_and_refresh(account, action):
    first, second = login(account), login(account)
    api = bearer(first)
    response = api.post(AUTH + action, {"refresh": first["refresh"]} if action == "logout/" else {})
    assert response.status_code in (200, 204)
    assert_idle(api.get(ME))
    assert APIClient().post(AUTH + "token/refresh/", {"refresh": first["refresh"]}).status_code == 401
    assert bearer(second).get(ME).status_code == 200


def test_admin_policy_change_and_expired_session_cannot_be_revived(account, monkeypatch):
    now = timezone.now()
    monkeypatch.setattr(timezone, "now", lambda: now)
    manager = User.objects.create_superuser(username="session-admin")
    admin = APIClient()
    admin.force_authenticate(manager)
    url = f"/api/v1/users/{account.pk}/"
    tenant = {"HTTP_X_TENANT_ID": str(account.tenant_id)}
    session = bearer(login(account))
    assert session.patch(url, {"idle_timeout_minutes": 60}).status_code == 403
    assert session.patch(ME, {"idle_timeout_minutes": 60}).data["idle_timeout_minutes"] == 2
    for invalid in (0, 1441):
        assert admin.patch(url, {"idle_timeout_minutes": invalid}, **tenant).status_code == 400
    assert admin.patch(url, {"idle_timeout_minutes": 10}, **tenant).status_code == 200
    assert LoginSession.objects.get().expires_at == now + timedelta(minutes=10)
    now += timedelta(minutes=3)
    assert session.get(ME).data["idle_timeout_minutes"] == 10
    assert admin.patch(url, {"idle_timeout_minutes": 1}, **tenant).status_code == 200
    assert_idle(session.get(ME))
    assert admin.patch(url, {"idle_timeout_minutes": 10}, **tenant).status_code == 200
    assert_idle(session.get(ME))


def test_technical_admin_observes_the_same_account_deadline(client):
    user = User.objects.create_superuser(username="session-tech")
    client.force_login(user)
    assert client.get(reverse("admin:index")).status_code == 200
    LoginSession.objects.filter(user=user).update(expires_at=timezone.now())
    assert client.get(reverse("admin:index")).status_code == 302
    assert client.get(reverse("admin_session_state")).status_code == 401


def test_admin_reauthentication_requires_the_configured_second_factor(client):
    cache.clear()
    user = User.objects.create_superuser(username="reprise-mfa", password=PASSWORD, mfa_required=True)
    user.mfa_secret = pyotp.random_base32()
    user.mfa_enabled = True
    user.save(update_fields=["mfa_secret_encrypted", "mfa_enabled"])
    credentials = {"username": user.username, "password": PASSWORD}
    view = reverse("admin_reauthenticate")
    assert client.post(view, credentials).status_code == 200
    assert client.get(reverse("admin_session_state")).status_code == 401
    success = client.post(view, {**credentials, "otp": pyotp.TOTP(user.mfa_secret).now()})
    assert success.status_code == 302 and success.url == reverse("admin_session_confirmed")
    assert client.get(reverse("admin_session_state")).status_code == 200


def test_admin_resume_checks_session_scope_and_refreshes_csrf():
    browser = Client(enforce_csrf_checks=True)
    user = User.objects.create_superuser(username="recette-admin", password=PASSWORD)
    browser.force_login(user)
    state = reverse("admin_session_state")
    original = browser.get(state).json()
    # Un autre compte dans le même navigateur ne peut pas prolonger l’ancienne session.
    user2 = User.objects.create_superuser(username="autre-admin", password=PASSWORD)
    reconnect = reverse("admin_reauthenticate")
    assert browser.post(reconnect, {"username": user2.username, "password": PASSWORD},
                        HTTP_X_CSRFTOKEN=original["csrf"]).status_code == 302
    other = browser.get(state).json()
    assert original["authority"] != other["authority"]
    assert browser.post(state, {"session": original["session"], "action": "activity"},
                        HTTP_X_CSRFTOKEN=other["csrf"]).status_code == 409
    assert browser.post(reconnect, {"username": user.username, "password": PASSWORD},
                        HTTP_X_CSRFTOKEN=other["csrf"]).status_code == 302
    current = browser.get(state).json()
    assert current["authority"] == original["authority"] and current["session"] != original["session"]
    assert browser.post(state, {"action": "activity", "session": current["session"]},
                        HTTP_X_CSRFTOKEN=original["csrf"]).status_code == 403
    assert browser.post(state, {"action": "activity", "session": current["session"]},
                        HTTP_X_CSRFTOKEN=current["csrf"]).status_code == 200
    user.data_scope = "TENANT"
    user.save(update_fields=["data_scope"])
    assert browser.get(state).json()["authority"] != current["authority"]


@pytest.mark.parametrize("provision", [False, True])
def test_timeout_can_be_set_on_creation_and_preserved_on_reprovision(tenant_a, provision):
    admin = APIClient()
    admin.force_authenticate(User.objects.create_superuser(username="direction"))
    agency = Agency.objects.create(tenant=tenant_a, code="P", name="Agence")
    payload = {
        "username": "session-administre", "tenant": str(tenant_a.pk), "agency": str(agency.pk),
        "password_delivery": "manual", "password": PASSWORD, "password_confirm": PASSWORD,
    }
    url = "/api/v1/users/provision-filiale-admin/" if provision else "/api/v1/users/"
    scope = {"HTTP_X_TENANT_ID": str(tenant_a.pk)}
    created = admin.post(url, {**payload, "idle_timeout_minutes": 35}, format="json", **scope)
    assert created.status_code == 201 and created.data["idle_timeout_minutes"] == 35
    if provision:
        updated = admin.post(url, payload, format="json", **scope)
        assert updated.status_code == 200 and updated.data["idle_timeout_minutes"] == 35
