"""Authentification JWT et vérification du second facteur du compte."""
from __future__ import annotations

from django.contrib.auth import authenticate, get_user_model
from django.db import transaction
from rest_framework import serializers
from rest_framework.exceptions import AuthenticationFailed
from rest_framework_simplejwt.serializers import TokenObtainPairSerializer, TokenRefreshSerializer
from rest_framework_simplejwt.tokens import RefreshToken

from .email_mfa import issue_email_code, verify_email_code
from .jwt_authentication import FinFlowJWTAuthentication
from .idle_sessions import new_login_session, session_deadline
from .mfa import set_enrolled, start_enrollment, verify_code
from .models import MfaMethod

User = get_user_model()


def session_tokens(user, *, mfa_verified):
    refresh = RefreshToken.for_user(user)
    session = new_login_session(user)
    refresh["sid"] = str(session.pk)
    refresh["mfa_version"] = user.mfa_session_version
    refresh["mfa_verified"] = mfa_verified
    return {
        "refresh": str(refresh), "access": str(refresh.access_token),
        **session_deadline(user.idle_timeout_minutes, session.expires_at),
    }


class SessionRefreshToken(RefreshToken):
    def verify(self):
        super().verify()
        FinFlowJWTAuthentication().get_user(self)


class FinFlowTokenRefreshSerializer(TokenRefreshSerializer):
    token_class = SessionRefreshToken


class FinFlowTokenObtainPairSerializer(TokenObtainPairSerializer):
    """Login JWT avec étape MFA optionnelle (champ ``otp``)."""

    otp = serializers.CharField(required=False, allow_blank=True, write_only=True)

    def validate(self, attrs):
        result = self._login(attrs)
        if result is None:
            # L'essai incorrect doit rester compté même si DRF refuse la connexion.
            raise AuthenticationFailed(
                detail={"code": "mfa_invalid", "detail": "Code MFA invalide ou expiré."},
                code="mfa_invalid",
            )
        return result

    @transaction.atomic
    def _login(self, attrs):
        username_field = self.username_field
        authenticate_kwargs = {
            username_field: attrs[username_field],
            "password": attrs["password"],
        }
        request = self.context.get("request")
        if request:
            authenticate_kwargs["request"] = request

        authenticated = authenticate(**authenticate_kwargs)
        self.user = None
        if authenticated is not None:
            self.user = User.objects.select_for_update().filter(
                pk=authenticated.pk, is_active=True, password=authenticated.password,
            ).first()
        if self.user is None:
            raise AuthenticationFailed(
                detail="Identifiants invalides.",
                code="authorization",
            )

        otp = (attrs.get("otp") or "").strip()
        if self.user.mfa_enabled or self.user.mfa_required or self.user.mfa_reenrollment_pending:
            if self.user.mfa_method == MfaMethod.EMAIL:
                if not otp:
                    return issue_email_code(self.user, purpose="login")
                verified = verify_email_code(self.user, otp, purpose="login")
            elif otp:
                verified = verify_code(self.user, otp)
            elif not self.user.mfa_enabled:
                return {"code": "mfa_enrollment_required", **start_enrollment(self.user)}
            else:
                raise AuthenticationFailed(
                    detail={
                        "code": "mfa_required",
                        "detail": "Code MFA requis.",
                    },
                    code="mfa_required",
                )
            if not verified:
                return None
            if not self.user.mfa_enabled:
                set_enrolled(self.user, True)

        return {
            **session_tokens(self.user, mfa_verified=self.user.mfa_enabled),
            "must_change_password": bool(self.user.must_change_password),
        }


class LogoutSerializer(serializers.Serializer):
    refresh = serializers.CharField()

    def save(self, **kwargs):
        try:
            token = RefreshToken(self.validated_data["refresh"])
            token.blacklist()
        except Exception as exc:  # noqa: BLE001
            raise serializers.ValidationError(
                {"refresh": "Jeton de rafraîchissement invalide."}
            ) from exc


class MfaSetupSerializer(serializers.Serializer):
    """Réponse d'enrôlement MFA (secret + URI otpauth)."""

    secret = serializers.CharField(read_only=True)
    provisioning_uri = serializers.CharField(read_only=True)


class MfaConfirmSerializer(serializers.Serializer):
    otp = serializers.CharField(min_length=6, max_length=8)


class MfaDisableSerializer(serializers.Serializer):
    otp = serializers.CharField(min_length=6, max_length=8, required=False, allow_blank=True)
    password = serializers.CharField(write_only=True)
