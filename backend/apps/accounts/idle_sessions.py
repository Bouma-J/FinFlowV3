"""Expiration serveur de chaque connexion, indépendante de la rotation des JWT."""
from datetime import timedelta

from django.db import transaction
from django.utils import timezone
from rest_framework_simplejwt.exceptions import AuthenticationFailed

from .models import LoginSession, User


def idle_expired():
    return AuthenticationFailed(
        "Votre session a expiré après une période d’inactivité. Veuillez vous reconnecter.",
        code="session_idle_expired",
    )


def remaining_ms(deadline):
    return max(0, int((deadline - timezone.now()).total_seconds() * 1000))


def session_deadline(minutes, deadline):
    return {
        "idle_timeout_minutes": minutes, "idle_expires_at": deadline.isoformat(),
        "idle_remaining_ms": remaining_ms(deadline),
    }


@transaction.atomic
def new_login_session(user):
    minutes = User.objects.select_for_update().values_list("idle_timeout_minutes", flat=True).get(pk=user.pk)
    now = timezone.now()
    LoginSession.objects.filter(user=user, expires_at__lte=now).delete()
    return LoginSession.objects.create(
        user=user, last_activity_at=now, expires_at=now + timedelta(minutes=minutes),
    )


def check_session(user, token):
    # Les anciens jetons sans identifiant commun doivent repasser par la connexion.
    session_id = token.get("sid")
    if not session_id:
        raise idle_expired()
    deadline = LoginSession.objects.filter(
        pk=session_id, user=user, expires_at__gt=timezone.now(),
    ).values_list("expires_at", flat=True).first()
    if deadline is None:
        raise idle_expired()
    return deadline


@transaction.atomic
def record_activity(user, token):
    # Même ordre de verrouillage qu’une modification du délai par l’administrateur.
    minutes = User.objects.select_for_update().filter(pk=user.pk, is_active=True).values_list(
        "idle_timeout_minutes", flat=True,
    ).first()
    if minutes is None:
        raise idle_expired()
    now = timezone.now()
    deadline = now + timedelta(minutes=minutes)
    updated = LoginSession.objects.filter(
        pk=token["sid"], user=user, expires_at__gt=now,
    ).update(last_activity_at=now, expires_at=deadline)
    if not updated:
        raise idle_expired()
    return session_deadline(minutes, deadline)


def close_session(user, token):
    LoginSession.objects.filter(pk=token["sid"], user=user).delete()
