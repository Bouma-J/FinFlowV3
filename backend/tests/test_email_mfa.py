import re
from datetime import timedelta
from unittest.mock import patch

import pyotp
import pytest
from django.contrib.auth.hashers import check_password
from django.core import mail
from django.core.cache import cache
from django.utils import timezone
from rest_framework.test import APIClient
from rest_framework_simplejwt.token_blacklist.models import OutstandingToken

from apps.accounts.email_mfa import issue_email_code, verify_email_code
from apps.accounts.models import EmailMfaChallenge, User
from apps.notifications.models import TenantNotificationSettings


pytestmark = pytest.mark.django_db
LOGIN = "/api/v1/auth/token/"
MFA = "/api/v1/auth/mfa/"
PASSWORD = "mot-de-passe-recette"


@pytest.fixture
def account(tenant_a):
    cache.clear()
    return User.objects.create_user(
        username="agent-email", email="agent@example.org", tenant=tenant_a,
        password=PASSWORD, mfa_method="EMAIL", mfa_required=True,
    )


def login(api, **data):
    return api.post(LOGIN, {"username": "agent-email", "password": PASSWORD, **data}, format="json")


def received_code():
    return re.search(r"\b[0-9]{6}\b", mail.outbox[-1].body).group()


def test_required_login_delivery_activation_and_single_use(account):
    api = APIClient()
    prefs = TenantNotificationSettings.for_tenant(account.tenant)
    prefs.from_email = "controle@filiale.example"
    prefs.save(update_fields=["from_email"])
    assert login(api, password="incorrect").status_code == 401
    assert not mail.outbox
    result = login(api, email="other@example.org", mfa_method="TOTP")
    assert result.status_code == 200
    assert result.data == {
        "code": "mfa_email_required", "destination": "a***@example.org",
        "expires_in": 600, "resend_after": 60,
    }
    assert "no-store" in result["Cache-Control"]
    assert len(mail.outbox) == 1 and mail.outbox[0].to == [account.email]
    assert mail.outbox[0].from_email == f"NOREPLY {account.tenant.name} <controle@filiale.example>"
    code = received_code()
    challenge = EmailMfaChallenge.objects.get(user=account)
    assert challenge.code_hash != code and check_password(code, challenge.code_hash)
    assert not OutstandingToken.objects.filter(user=account).exists()
    assert login(api).data["code"] == "mfa_email_required" and len(mail.outbox) == 1
    assert login(api, otp="bad-code").status_code == 401
    challenge.refresh_from_db()
    assert challenge.attempts == 1
    result = login(api, otp=code)
    assert result.status_code == 200 and {"access", "refresh"} <= result.data.keys()
    account.refresh_from_db()
    assert account.mfa_enabled and not account.mfa_secret_encrypted
    assert not EmailMfaChallenge.objects.filter(user=account).exists()
    assert login(api, otp=code).status_code == 401
    assert login(api).data["code"] == "mfa_email_required" and len(mail.outbox) == 2


def test_resend_expiry_and_attempt_budget(account):
    api = APIClient()
    with patch("apps.accounts.email_mfa.secrets.randbelow", side_effect=[123456, 654321, 135790]):
        assert login(api).status_code == 200
        first = received_code()
        assert login(api, otp="abcdef").status_code == 401
        challenges = EmailMfaChallenge.objects.filter(user=account)
        challenges.update(sent_at=timezone.now() - timedelta(seconds=61))
        assert login(api).status_code == 200
        second = received_code()
        assert first != second and len(mail.outbox) == 2
        assert login(api, otp=first).status_code == 401
        for _ in range(3):
            assert login(api, otp="abcdef").status_code == 401
        assert challenges.get().attempts == 5
        assert login(api, otp=second).status_code == 401
        busy = login(api)
        assert busy.status_code == 429 and int(busy["Retry-After"]) > 0
        assert len(mail.outbox) == 2
        challenges.update(expires_at=timezone.now() - timedelta(seconds=1))
        assert login(api, otp=second).status_code == 401
        assert login(api).status_code == 200
        assert login(api, otp=received_code()).status_code == 200


def test_challenges_bound_to_operation_user_address_and_version(account, tenant_b):
    other = User.objects.create_user(
        username="another", email=account.email, tenant=tenant_b, mfa_method="EMAIL",
    )
    issue_email_code(account, purpose="admin")
    code = received_code()
    assert not verify_email_code(other, code, purpose="admin")
    assert not verify_email_code(account, code, purpose="login")
    account.email = "new@example.org"
    account.save(update_fields=["email"])
    assert not verify_email_code(account, code, purpose="admin")
    account.email = "agent@example.org"
    account.save(update_fields=["email"])
    assert not verify_email_code(account, code, purpose="admin")
    issue_email_code(account, purpose="admin")
    current_code = received_code()
    account.mfa_method = "TOTP"
    account.save(update_fields=["mfa_method"])
    assert not verify_email_code(account, current_code, purpose="admin")


def test_profile_email_setup_and_disable_require_distinct_codes(account):
    account.mfa_required = False
    account.save(update_fields=["mfa_required"])
    api = APIClient()
    access = login(api).data["access"]
    api.credentials(HTTP_AUTHORIZATION=f"Bearer {access}")
    assert api.post(MFA + "setup/").data["code"] == "mfa_email_required"
    assert api.post(MFA + "confirm/", {"otp": "abcdef"}, format="json").status_code == 400
    confirmed = api.post(MFA + "confirm/", {"otp": received_code()}, format="json")
    assert confirmed.data["mfa_enabled"]
    assert api.get("/api/v1/users/me/").status_code == 401
    api.credentials(HTTP_AUTHORIZATION="Bearer " + confirmed.data["access"])
    assert api.post(MFA + "disable/", {"password": "wrong"}, format="json").status_code == 400
    assert len(mail.outbox) == 1
    assert login(api).data["code"] == "mfa_email_required"
    login_code = received_code()
    assert api.post(MFA + "disable/", {"password": PASSWORD, "otp": login_code}, format="json").status_code == 400
    assert api.post(MFA + "disable/", {"password": PASSWORD}, format="json").data["code"] == "mfa_email_required"
    disabled = api.post(MFA + "disable/", {"password": PASSWORD, "otp": received_code()}, format="json")
    assert disabled.status_code == 200 and not disabled.data["mfa_enabled"]
    assert api.get("/api/v1/users/me/").status_code == 401
    assert not verify_email_code(account, login_code, purpose="login")
    assert "access" in login(api).data


@pytest.mark.parametrize("first_method", ["TOTP", "EMAIL"])
def test_switch_preserves_optional_mfa_until_new_method_verified(account, first_method):
    api = APIClient()
    account.mfa_method = first_method
    account.save(update_fields=["mfa_method"])
    initial = login(api).data
    otp = received_code() if first_method == "EMAIL" else pyotp.TOTP(initial["secret"]).now()
    session = login(api, otp=otp).data
    account.refresh_from_db()
    account.mfa_required = False
    account.mfa_method = "TOTP" if first_method == "EMAIL" else "EMAIL"
    account.save(update_fields=["mfa_required", "mfa_method"])
    assert account.mfa_reenrollment_pending
    assert api.get("/api/v1/users/me/", HTTP_AUTHORIZATION="Bearer " + session["access"]).status_code == 401
    assert api.post(LOGIN + "refresh/", {"refresh": session["refresh"]}, format="json").status_code == 401
    challenge = login(api).data
    assert "access" not in challenge and "refresh" not in challenge
    otp = received_code() if account.mfa_method == "EMAIL" else pyotp.TOTP(challenge["secret"]).now()
    replacement = login(api, otp=otp).data
    assert api.get("/api/v1/users/me/", HTTP_AUTHORIZATION="Bearer " + replacement["access"]).status_code == 200
    account.refresh_from_db()
    assert account.mfa_enabled and not account.mfa_reenrollment_pending and not account.mfa_required


@pytest.mark.parametrize("backend", ["console", "dummy", "locmem", "filebased"])
def test_non_delivery_backends_refused_in_production(account, settings, backend, tmp_path, capsys):
    settings.EMAIL_BACKEND = f"django.core.mail.backends.{backend}.EmailBackend"
    settings.EMAIL_FILE_PATH = str(tmp_path)
    settings.MFA_ALLOW_TEST_MAIL_BACKENDS = False
    result = login(APIClient())
    assert result.status_code == 503 and "detail" in result.data["errors"]
    assert not list(tmp_path.iterdir())
    assert "Votre code" not in capsys.readouterr().out
    assert not EmailMfaChallenge.objects.filter(user=account).exists()
    assert not OutstandingToken.objects.filter(user=account).exists()


def test_tenant_transport_failure_never_issues_or_enables(account):
    prefs = TenantNotificationSettings.for_tenant(account.tenant)
    with patch("apps.accounts.email_mfa.get_connection_for_tenant", side_effect=OSError("indisponible")) as transport:
        result = login(APIClient())
        transport.assert_called_once_with(account.tenant, prefs=prefs)
    assert result.status_code == 503
    assert "indisponible" not in str(result.data)
    assert not mail.outbox
    assert not EmailMfaChallenge.objects.filter(user=account).exists()
    account.refresh_from_db()
    assert not account.mfa_enabled


def test_failed_resend_preserves_previous_code(account):
    api = APIClient()
    assert login(api).status_code == 200
    first = received_code()
    EmailMfaChallenge.objects.update(sent_at=timezone.now() - timedelta(seconds=61))
    with patch("apps.accounts.email_mfa.EmailMessage.send", return_value=0):
        assert login(api).status_code == 503
    assert len(mail.outbox) == 1
    assert login(api, otp=first).status_code == 200
