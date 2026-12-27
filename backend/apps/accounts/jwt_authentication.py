"""Validation de la session JWT avec la configuration MFA actuelle du compte."""
from rest_framework_simplejwt.authentication import JWTAuthentication
from rest_framework_simplejwt.exceptions import AuthenticationFailed

from .idle_sessions import check_session


class FinFlowJWTAuthentication(JWTAuthentication):
    def get_user(self, validated_token):
        user = super().get_user(validated_token)
        if (
            validated_token.get("mfa_version", 0) != user.mfa_session_version
            or user.mfa_reenrollment_pending
            or user.mfa_required and not user.mfa_enabled
            or user.mfa_enabled and validated_token.get("mfa_verified") is not True
        ):
            raise AuthenticationFailed("Veuillez vous reconnecter.", code="mfa_session_expired")
        user.idle_expires_at = check_session(user, validated_token)
        return user
