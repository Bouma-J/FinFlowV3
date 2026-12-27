import re

import pyotp
import pytest
from django.core.cache import cache
from django.core import mail
from django.test import override_settings
from django.urls import reverse

from apps.accounts.models import User


@pytest.mark.django_db
def test_technical_admin_applies_individual_mfa_setting(client):
    cache.clear()
    password = "Test-FinFlow-MFA!"
    user = User.objects.create_superuser(username="mfa-admin-recette", password=password)
    login = reverse("admin:login")
    index = reverse("admin:index")
    credentials = {"username": user.username, "password": password, "next": index}
    assert client.post(login, credentials).status_code == 302
    assert client.get(index).status_code == 200

    user.mfa_required = True
    user.save(update_fields=["mfa_required"])
    assert client.get(index).status_code == 302
    pending = client.post(login, credentials)
    assert "associer votre application" in pending.content.decode()
    assert client.get(index).status_code == 302

    # Le titulaire a terminé son enrôlement depuis la connexion FinFlow.
    user.mfa_secret = pyotp.random_base32()
    user.mfa_enabled = True
    user.save(update_fields=["mfa_enabled", "mfa_secret_encrypted"])
    prompt = client.post(login, credentials)
    assert prompt.status_code == 200 and 'name="otp"' in prompt.content.decode()
    assert client.post(login, {**credentials, "otp": pyotp.TOTP(user.mfa_secret).now()}).status_code == 302
    assert client.get(index).status_code == 200


@pytest.mark.django_db
@override_settings(EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend")
def test_technical_admin_email_challenge_and_single_use(client):
    cache.clear()
    password = "Test-FinFlow-MFA!"
    user = User.objects.create_superuser(
        username="recette-admin-email", email="admin@example.test", password=password,
        mfa_method="EMAIL", mfa_enabled=True,
    )
    login, index = reverse("admin:login"), reverse("admin:index")
    credentials = {"username": user.username, "password": password, "next": index}
    client.post(login, {**credentials, "password": "incorrect"})
    assert not mail.outbox
    prompt = client.post(login, credentials)
    assert prompt.status_code == 200 and "code envoyé" in prompt.content.decode()
    assert client.get(index).status_code == 302
    assert len(mail.outbox) == 1 and mail.outbox[0].to == [user.email]
    code = re.search(r"\b[0-9]{6}\b", mail.outbox[0].body).group()
    client.post(login, credentials)
    assert len(mail.outbox) == 1
    assert client.post(login, {**credentials, "otp": code}).status_code == 302
    assert client.get(index).status_code == 200
    client.logout()
    assert client.post(login, {**credentials, "otp": code}).status_code == 200
    assert client.get(index).status_code == 302
