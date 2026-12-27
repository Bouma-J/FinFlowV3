import pyotp
import pytest
from django.core.cache import cache
from rest_framework.test import APIClient
from rest_framework_simplejwt.token_blacklist.models import OutstandingToken
from rest_framework_simplejwt.tokens import RefreshToken

from apps.accounts.models import User


pytestmark = pytest.mark.django_db
LOGIN = "/api/v1/auth/token/"
ME = "/api/v1/users/me/"
MFA = "/api/v1/auth/mfa/"
PASSWORD = "mot-de-passe-recette"


@pytest.fixture
def setup_account(tenant_a):
    cache.clear()
    return APIClient(), User.objects.create_user(username="agent", password=PASSWORD, tenant=tenant_a)


def login(api, **kwargs):
    return api.post(LOGIN, {"username": "agent", "password": PASSWORD, **kwargs}, format="json")


def get_me(api, tokens):
    return api.get(ME, HTTP_AUTHORIZATION="Bearer " + tokens["access"])


def refresh(api, tokens):
    return api.post(LOGIN + "refresh/", {"refresh": tokens["refresh"]}, format="json")


def test_required_enrollment_then_standard_challenge(setup_account):
    api, user = setup_account
    user.mfa_required = True
    user.must_change_password = True
    user.save(update_fields=["mfa_required", "must_change_password"])
    assert login(api, password="mauvais").status_code == 401
    user.refresh_from_db()
    assert not user.mfa_secret_encrypted
    setup = login(api)
    assert setup.status_code == 200
    assert set(setup.data) == {"code", "secret", "provisioning_uri"}
    assert setup.data["code"] == "mfa_enrollment_required" and "no-store" in setup["Cache-Control"]
    assert OutstandingToken.objects.filter(user=user).count() == 0
    assert login(api, otp="invalide").status_code == 401
    user.refresh_from_db()
    assert not user.mfa_enabled
    assert user.mfa_secret_encrypted != setup.data["secret"]
    otp = pyotp.TOTP(setup.data["secret"]).now()
    pair = login(api, otp=otp)
    assert pair.status_code == 200 and pair.data["must_change_password"]
    user.refresh_from_db()
    assert user.mfa_enabled and "secret" not in pair.data
    assert refresh(api, pair.data).status_code == 200
    challenge = login(api)
    assert challenge.status_code == 401 and challenge.data["errors"]["code"] == "mfa_required"
    assert "secret" not in challenge.data["errors"]


def test_legacy_and_current_sessions_follow_per_user_policy(setup_account):
    api, user = setup_account
    # Jetons antérieurs à la migration.
    legacy = RefreshToken.for_user(user)
    tokens = {"access": str(legacy.access_token), "refresh": str(legacy)}
    # Les anciens jetons n’identifient pas leur session d’inactivité.
    assert get_me(api, tokens).data["errors"]["code"] == "session_idle_expired"
    user.mfa_required = True
    user.save(update_fields=["mfa_required"])
    assert get_me(api, tokens).status_code == 401
    assert refresh(api, tokens).status_code == 401
    setup = login(api).data
    otp = pyotp.TOTP(setup["secret"]).now()
    pair = login(api, otp=otp).data
    assert get_me(api, pair).status_code == 200
    assert api.post(MFA + "disable/", {"otp": otp, "password": PASSWORD}, format="json",
                    HTTP_AUTHORIZATION="Bearer " + pair["access"]).status_code == 403
    user.refresh_from_db()
    user.mfa_required = False
    user.save(update_fields=["mfa_required"])
    assert login(api).status_code == 401
    assert get_me(api, tokens).status_code == 401
    assert refresh(api, tokens).status_code == 401


def test_unconfirmed_setup_is_cleared_on_policy_change(setup_account):
    api, user = setup_account
    original = login(api).data
    headers = {"HTTP_AUTHORIZATION": "Bearer " + original["access"]}
    assert api.post(MFA + "setup/", **headers).status_code == 200
    user.mfa_required = True
    user.save(update_fields=["mfa_required"])
    user.refresh_from_db()
    assert not user.mfa_secret_encrypted
    assert login(api).data["code"] == "mfa_enrollment_required"
    user.mfa_required = False
    user.save(update_fields=["mfa_required"])
    user.refresh_from_db()
    assert not user.mfa_secret_encrypted
    assert "access" in login(api).data


def test_optional_profile_returns_replacement_sessions(setup_account):
    api, user = setup_account
    original = login(api).data
    headers = {"HTTP_AUTHORIZATION": "Bearer " + original["access"]}
    setup = api.post(MFA + "setup/", **headers).data
    assert get_me(api, original).status_code == 200
    otp = pyotp.TOTP(setup["secret"]).now()
    activated = api.post(MFA + "confirm/", {"otp": otp}, format="json", **headers).data
    assert activated["mfa_enabled"] is True
    assert get_me(api, activated).status_code == 200
    assert get_me(api, original).status_code == 401
    assert refresh(api, original).status_code == 401
    headers = {"HTTP_AUTHORIZATION": "Bearer " + activated["access"]}
    assert api.post(MFA + "disable/", {"otp": otp, "password": "incorrect"}, format="json", **headers).status_code == 400
    disabled = api.post(MFA + "disable/", {"otp": otp, "password": PASSWORD}, format="json", **headers).data
    assert disabled["mfa_enabled"] is False
    assert get_me(api, disabled).status_code == 200
    assert get_me(api, activated).status_code == 401
    assert refresh(api, activated).status_code == 401
    assert get_me(api, original).status_code == 401
    user.refresh_from_db()
    assert not user.mfa_secret_encrypted
    assert login(api).status_code == 200
