"""Codes de vérification envoyés à l'adresse enregistrée sur le compte."""
import math
import secrets
from datetime import timedelta

from django.conf import settings
from django.contrib.auth.hashers import check_password, make_password
from django.core.exceptions import ValidationError
from django.core.mail import EmailMessage
from django.core.mail.backends.console import EmailBackend as ConsoleBackend
from django.core.mail.backends.dummy import EmailBackend as DummyBackend
from django.core.mail.backends.filebased import EmailBackend as FileBackend
from django.core.mail.backends.locmem import EmailBackend as MemoryBackend
from django.core.validators import validate_email
from django.db import transaction
from django.utils import timezone
from rest_framework.exceptions import APIException, Throttled

from apps.notifications.mail import get_connection_for_tenant, resolve_from_email
from apps.notifications.models import TenantNotificationSettings

from .models import EmailMfaChallenge, MfaMethod, User

LIFETIME = timedelta(minutes=10)
RESEND_DELAY = timedelta(seconds=60)
MAX_ATTEMPTS = 5
OPERATIONS = {
    "login": "votre connexion à FinFlow",
    "admin": "votre connexion à l’administration FinFlow",
    "setup": "l’activation de votre authentification par e-mail",
    "disable": "la désactivation de votre authentification multifacteur",
}


class EmailMfaUnavailable(APIException):
    status_code = 503
    default_code = "mfa_email_unavailable"
    default_detail = "Le code n’a pas pu être envoyé. Réessayez ou contactez votre administrateur."


def _send(user, destination, purpose, code):
    try:
        tenant = user.tenant
        prefs = TenantNotificationSettings.for_tenant(tenant) if tenant else None
        connection = get_connection_for_tenant(tenant, prefs=prefs)
        if isinstance(connection, (FileBackend, MemoryBackend)):
            if not getattr(settings, "MFA_ALLOW_TEST_MAIL_BACKENDS", False):
                raise EmailMfaUnavailable()
        elif isinstance(connection, (ConsoleBackend, DummyBackend)):
            raise EmailMfaUnavailable()
        message = EmailMessage(
            subject="Votre code de vérification FinFlow",
            body=(
                f"Votre code pour {OPERATIONS[purpose]} est {code}.\n"
                "Il est valable 10 minutes et utilisable une seule fois. "
                "Ne le communiquez à personne.\n"
                "Si vous n’êtes pas à l’origine de cette demande, contactez votre administrateur."
            ),
            from_email=resolve_from_email(prefs, tenant=tenant),
            to=[destination],
            connection=connection,
        )
        if message.send(fail_silently=False) != 1:
            raise EmailMfaUnavailable()
    except Exception:
        # Les erreurs de transport peuvent contenir le message ou le destinataire.
        raise EmailMfaUnavailable() from None


def _matches_account(challenge, user):
    return (
        challenge is not None
        and challenge.session_version == user.mfa_session_version
        and challenge.destination == user.email
    )


def _seconds(delta):
    return max(0, math.ceil(delta.total_seconds()))


def _challenge_response(challenge, now):
    local, domain = challenge.destination.rsplit("@", 1)
    return {
        "code": "mfa_email_required",
        "destination": f"{local[:1]}***@{domain}",
        "expires_in": _seconds(challenge.expires_at - now),
        "resend_after": _seconds(challenge.sent_at + RESEND_DELAY - now),
    }


@transaction.atomic
def issue_email_code(user, *, purpose):
    if purpose not in OPERATIONS:
        raise ValueError("Opération MFA inconnue.")
    user = User.objects.select_for_update().get(pk=user.pk)
    if user.mfa_method != MfaMethod.EMAIL or not user.is_active:
        raise EmailMfaUnavailable()
    try:
        validate_email(user.email)
    except ValidationError:
        raise EmailMfaUnavailable() from None

    now = timezone.now()
    challenge = EmailMfaChallenge.objects.filter(user=user, purpose=purpose).first()
    active = _matches_account(challenge, user) and now < challenge.expires_at
    if active:
        if challenge.attempts >= MAX_ATTEMPTS:
            raise Throttled(
                wait=_seconds(challenge.expires_at - now),
                detail="Trop de codes incorrects. Attendez avant de demander un nouveau code.",
            )
        if now < challenge.sent_at + RESEND_DELAY:
            return _challenge_response(challenge, now)

    code = f"{secrets.randbelow(1_000_000):06d}"
    if challenge is None:
        challenge = EmailMfaChallenge(user=user, purpose=purpose)
    if not active:
        challenge.attempts = 0
    challenge.destination = user.email
    challenge.session_version = user.mfa_session_version
    challenge.code_hash = make_password(code)
    challenge.sent_at = now
    challenge.expires_at = now + LIFETIME
    challenge.save()
    # Le verrou empêche qu'un second envoi remplace le code pendant sa remise au SMTP.
    # Si la remise échoue, la transaction restaure le code précédent.
    _send(user, challenge.destination, purpose, code)
    return _challenge_response(challenge, timezone.now())


@transaction.atomic
def verify_email_code(user, code, *, purpose):
    user = User.objects.select_for_update().get(pk=user.pk)
    if user.mfa_method != MfaMethod.EMAIL or not user.is_active:
        return False
    challenge = EmailMfaChallenge.objects.filter(user=user, purpose=purpose).first()
    if (
        not _matches_account(challenge, user)
        or challenge.expires_at <= timezone.now()
        or challenge.attempts >= MAX_ATTEMPTS
    ):
        return False
    if isinstance(code, str) and len(code) == 6 and code.isascii() and code.isdigit():
        if check_password(code, challenge.code_hash):
            challenge.delete()
            return True
    challenge.attempts += 1
    challenge.save(update_fields=["attempts"])
    return False
