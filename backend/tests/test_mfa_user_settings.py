import pytest
from django.contrib.auth.models import Permission
from rest_framework.test import APIClient

from apps.accounts.models import User
from apps.accounts.services import create_tenant_role
from apps.audit.models import AuditLog
from apps.tenants.models import Agency


pytestmark = pytest.mark.django_db


def api_for(user):
    api = APIClient()
    api.force_authenticate(user)
    return api


def test_user_policy_is_administered_by_filiale(tenant_a, tenant_b):
    manager = User.objects.create_user(username="gestionnaire", tenant=tenant_a, data_scope="TENANT")
    manager.user_permissions.add(Permission.objects.get(content_type__app_label="accounts", codename="change_user"))
    role = create_tenant_role(tenant_a, "Administration")
    role.group.permissions.add(Permission.objects.get(content_type__app_label="accounts", codename="business_tenant_admin"))
    manager.groups.add(role.group)
    account = User.objects.create_user(username="collaboratrice", tenant=tenant_a, data_scope="TENANT")
    other = User.objects.create_user(username="autre-filiale", tenant=tenant_b, data_scope="TENANT")
    api = api_for(manager)

    assert api.patch(f"/api/v1/users/{other.pk}/", {"mfa_required": True}).status_code == 404
    url = f"/api/v1/users/{account.pk}/"
    assert api_for(account).patch(url, {"mfa_required": True}).status_code == 403
    response = api.patch(url, {"mfa_required": True, "mfa_enabled": True}, format="json")
    assert response.status_code == 200, response.data
    assert response.data["mfa_required"] and not response.data["mfa_enabled"]
    account.refresh_from_db()
    assert account.mfa_session_version == 1
    events = AuditLog.objects.filter(object_id=str(account.pk), user=manager, action="UPDATE")
    assert events.latest("timestamp").changes["after"]["mfa_required"] == "True"
    own_api = api_for(account)
    assert own_api.get("/api/v1/users/me/").data["mfa_required"]
    assert own_api.patch("/api/v1/users/me/", {"mfa_required": False}).data["mfa_required"]
    assert api.patch(url, {"mfa_required": False}).status_code == 200
    account.refresh_from_db()
    assert not account.mfa_required and account.mfa_session_version == 1


def test_full_profile_save_preserves_concurrent_mfa_settings(tenant_a):
    stale = User.objects.create_user(username="forme", tenant=tenant_a, data_scope="TENANT")
    current = User.objects.get(pk=stale.pk)
    current.mfa_required = True
    current.save(update_fields=["mfa_required"])
    current.mfa_session_version += 1
    current.mfa_enabled = True
    current.mfa_secret = "test-only"
    current.save(update_fields=["mfa_enabled", "mfa_secret_encrypted", "mfa_session_version"])
    stale.first_name = "Marie"
    stale.save()
    stale.refresh_from_db()
    assert stale.mfa_enabled and stale.mfa_required and stale.mfa_secret == "test-only"
    assert stale.mfa_session_version == 2
    stale.mfa_required = False
    stale.save()
    stale.refresh_from_db()
    assert stale.mfa_enabled and not stale.mfa_required
    assert stale.mfa_session_version == 2 and stale.mfa_secret == "test-only"


@pytest.mark.parametrize("as_admin", [False, True])
def test_policy_on_creation(tenant_a, as_admin):
    actor = User.objects.create_superuser(username="direction", email="direction@example.test")
    api = api_for(actor)
    agency = Agency.objects.create(tenant=tenant_a, code="CENTRE", name="Centre")
    path = "/api/v1/users/provision-filiale-admin/" if as_admin else "/api/v1/users/"
    payload = {
        "username": "conseil", "tenant": str(tenant_a.pk), "agency": str(agency.pk),
        "mfa_required": True, "password_delivery": "manual",
        "password": "Recette-Creation-31!", "password_confirm": "Recette-Creation-31!",
    }
    response = api.post(path, payload, format="json", HTTP_X_TENANT_ID=str(tenant_a.pk))
    assert response.status_code == 201, response.data
    new_user = User.objects.get(username="conseil")
    assert new_user.mfa_required and not new_user.mfa_enabled
    if as_admin:
        payload.pop("mfa_required")
        assert api.post(path, payload, format="json", HTTP_X_TENANT_ID=str(tenant_a.pk)).status_code == 200
        new_user.refresh_from_db()
        assert new_user.mfa_required


@pytest.mark.parametrize("old_method,new_method", [("EMAIL", "TOTP"), ("TOTP", "EMAIL")])
@pytest.mark.parametrize("required", [False, True])
def test_admin_switch_invalidates_sessions_and_requires_reenrollment(tenant_a, old_method, new_method, required):
    manager = User.objects.create_superuser(username="direction")
    user = User.objects.create_user(username="agent", tenant=tenant_a, data_scope="TENANT",
                                    email="agent@example.test", mfa_method=old_method, mfa_required=required)
    user.mfa_enabled = True
    if old_method == "TOTP":
        user.mfa_secret = "old-test-secret"
    user.save(update_fields=["mfa_enabled", "mfa_secret_encrypted"])
    stale_user = User.objects.get(pk=user.pk)
    url = f"/api/v1/users/{user.pk}/"
    api = api_for(manager)
    scope = {"HTTP_X_TENANT_ID": str(tenant_a.pk)}
    response = api.patch(url, {"mfa_method": new_method, "mfa_reenrollment_pending": False}, **scope)
    assert response.status_code == 200, response.data
    stale_user.last_name = "Diop"
    stale_user.save()
    user.refresh_from_db()
    assert user.mfa_method == new_method and user.mfa_required == required
    assert user.mfa_reenrollment_pending and not user.mfa_enabled and not user.mfa_secret_encrypted
    assert user.mfa_session_version == 1
    assert api.patch(url, {"mfa_method": new_method}, **scope).status_code == 200
    assert api.patch(url, {"mfa_method": old_method}, **scope).status_code == 200
    user.refresh_from_db()
    assert user.mfa_reenrollment_pending and user.mfa_session_version == 2


def test_mfa_email_change_requires_authorized_admin_and_invalidates_challenges(tenant_a, tenant_b):
    user = User.objects.create_user(username="agent", tenant=tenant_a, data_scope="TENANT", email="old@example.test",
                                    mfa_method="EMAIL", mfa_enabled=True)
    own = api_for(user)
    own_url = "/api/v1/users/me/"
    assert own.get(own_url).data["mfa_method"] == "EMAIL"
    assert own.patch(own_url, {"email": "new@example.test"}).status_code == 400
    assert own.patch(own_url, {"email": "old@example.test", "first_name": "Awa"}).status_code == 200
    assert own.patch(own_url, {"mfa_method": "TOTP"}).data["mfa_method"] == "EMAIL"
    url = f"/api/v1/users/{user.pk}/"
    assert own.patch(url, {"mfa_method": "TOTP"}).status_code == 403
    admin = api_for(User.objects.create_superuser(username="direction"))
    assert admin.patch(url, {"mfa_method": "TOTP"}, HTTP_X_TENANT_ID=str(tenant_b.pk)).status_code == 404
    scope = {"HTTP_X_TENANT_ID": str(tenant_a.pk)}
    assert admin.patch(url, {"email": ""}, **scope).status_code == 400
    response = admin.patch(url, {"email": "new@example.test"}, **scope)
    assert response.status_code == 200, response.data
    user.refresh_from_db()
    assert user.email == "new@example.test" and user.mfa_session_version == 1
    assert user.mfa_reenrollment_pending and not user.mfa_enabled and not user.mfa_required
    assert own.patch(own_url, {"email": "old@example.test"}).status_code == 400


@pytest.mark.parametrize("as_admin", [True, False])
def test_email_method_creation_requires_valid_recipient(tenant_a, as_admin):
    api = api_for(User.objects.create_superuser(username="direction"))
    agency = Agency.objects.create(tenant=tenant_a, code="TEST", name="Agence")
    url = "/api/v1/users/provision-filiale-admin/" if as_admin else "/api/v1/users/"
    payload = {"username": "agent", "tenant": str(tenant_a.pk), "agency": str(agency.pk), "mfa_method": "EMAIL",
               "password_delivery": "manual", "password": "FinFlow-Testing-42!", "password_confirm": "FinFlow-Testing-42!"}
    scope = {"HTTP_X_TENANT_ID": str(tenant_a.pk)}
    for email in ("", "mal-formee"):
        invalid = api.post(url, {**payload, "email": email}, format="json", **scope)
        assert invalid.status_code == 400 and "email" in invalid.data["errors"]
    assert api.post(url, {**payload, "mfa_method": "SMS"}, format="json", **scope).status_code == 400
    response = api.post(url, {**payload, "email": "agent@example.test"}, format="json", **scope)
    assert response.status_code == 201 and response.data["mfa_method"] == "EMAIL", response.data
    if as_admin:
        payload.pop("mfa_method")
        response = api.post(url, payload, format="json", **scope)
        assert response.status_code == 200 and response.data["mfa_method"] == "EMAIL", response.data
    account = User.objects.get(username="agent")
    assert account.email == "agent@example.test" and not account.mfa_enabled and not account.mfa_reenrollment_pending


def test_django_admin_mfa_fields_follow_scope_and_configuration_rights(rf, tenant_a, tenant_b):
    from django.contrib.admin import site

    account = User.objects.create_user(username="agent", tenant=tenant_a, data_scope="TENANT",
                                       mfa_method="EMAIL", email="agent@example.test")
    request = rf.get("/")
    request.user = User.objects.create_user(username="local", tenant=tenant_a, data_scope="TENANT", is_staff=True)
    user_admin = site._registry[User]
    protected_fields = {"email", "mfa_required", "mfa_method"}
    assert protected_fields.issubset(user_admin.get_readonly_fields(request, account))
    role = create_tenant_role(tenant_a, "Gestion des utilisateurs")
    role.group.permissions.add(Permission.objects.get(content_type__app_label="accounts", codename="business_tenant_admin"))
    request.user.groups.add(role.group)
    request.user = User.objects.get(pk=request.user.pk)
    assert protected_fields.isdisjoint(user_admin.get_readonly_fields(request, account))
    foreign = User.objects.create_user(username="autre", tenant=tenant_b, data_scope="TENANT",
                                       mfa_method="EMAIL", email="autre@example.test")
    assert protected_fields.issubset(user_admin.get_readonly_fields(request, foreign))
