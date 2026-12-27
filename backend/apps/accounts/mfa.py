"""Enrôlement TOTP sur le compte de l'utilisateur."""
import pyotp

from apps.common.cache_utils import invalidate_prefix


def start_enrollment(user):
    """Appeler sous verrou, uniquement pour un compte non encore enrôlé."""
    secret = pyotp.random_base32()
    user.mfa_secret = secret
    user.save(update_fields=["mfa_secret_encrypted"])
    return {
        "secret": secret,
        "provisioning_uri": pyotp.TOTP(secret).provisioning_uri(
            name=user.email or user.username, issuer_name="FIN_FLOW",
        ),
    }


def verify_code(user, code):
    secret = user.mfa_secret
    return bool(secret and code and pyotp.TOTP(secret).verify(code, valid_window=1))


def set_enrolled(user, enabled):
    """Appeler sous verrou après vérification des justificatifs."""
    user.mfa_enabled = enabled
    user.mfa_session_version += 1
    fields = ["mfa_enabled", "mfa_session_version"]
    if user.mfa_reenrollment_pending:
        user.mfa_reenrollment_pending = False
        fields.append("mfa_reenrollment_pending")
    if not enabled:
        user.mfa_secret = ""
        fields.append("mfa_secret_encrypted")
    user.save(update_fields=fields)
    invalidate_prefix("me", user.pk)
