"""Authentification du site d’administration technique avec le MFA du compte."""
from django import forms
from django.contrib.admin.forms import AdminAuthenticationForm
from django.core.exceptions import ValidationError
from django.db import transaction
from rest_framework.exceptions import Throttled
from rest_framework_simplejwt.exceptions import AuthenticationFailed

from apps.common.throttling import LoginRateThrottle
from .email_mfa import EmailMfaUnavailable, issue_email_code, verify_email_code
from .idle_sessions import check_session, close_session, new_login_session, record_activity, session_deadline
from .mfa import verify_code
from .models import MfaMethod, User


def technical_admin_allowed(user):
    return user.is_active and user.is_staff and (user.is_superuser or user.is_group_level)


class TechnicalAdminLoginForm(AdminAuthenticationForm):
    otp = forms.RegexField(
        label="Code MFA à six chiffres", regex=r"^[0-9]{6}$", required=False,
        help_text="Avec le MFA par e-mail, envoyez d’abord vos identifiants en laissant ce champ vide.",
        widget=forms.TextInput(attrs={"autocomplete": "one-time-code", "inputmode": "numeric", "maxlength": 6}),
        error_messages={"invalid": "Saisissez les six chiffres du code."},
    )

    def confirm_login_allowed(self, user):
        super().confirm_login_allowed(user)
        if not technical_admin_allowed(user):
            raise self.get_invalid_login_error()
        if (user.mfa_required or user.mfa_reenrollment_pending) and not user.mfa_enabled:
            if user.mfa_method == MfaMethod.EMAIL:
                raise ValidationError("Ouvrez d’abord la connexion FinFlow pour confirmer votre adresse e-mail.")
            raise ValidationError("Ouvrez d’abord la connexion FinFlow pour associer votre application d’authentification.")
        if not user.mfa_enabled:
            return
        if "otp" in self.errors:
            return  # Le champ affiche déjà l’erreur de format.
        code = self.cleaned_data.get("otp")
        if not code and user.mfa_method != MfaMethod.EMAIL:
            raise ValidationError("Saisissez le code de votre application d’authentification.")
        if not LoginRateThrottle().allow_request(self.request, None):
            raise ValidationError("Trop de tentatives. Réessayez plus tard.")
        with transaction.atomic():
            account = User.objects.select_for_update().filter(
                pk=user.pk, is_active=True, mfa_enabled=True, password=user.password,
                mfa_session_version=user.mfa_session_version,
            ).first()
            if not account or not technical_admin_allowed(account):
                raise self.get_invalid_login_error()
            if not code:
                try:
                    challenge = issue_email_code(account, purpose="admin")
                except EmailMfaUnavailable:
                    raise ValidationError("L’envoi du code par e-mail est indisponible. Réessayez plus tard.") from None
                except Throttled:
                    raise ValidationError("Trop de tentatives. Réessayez plus tard.") from None
            elif account.mfa_method == MfaMethod.EMAIL:
                verified = verify_email_code(account, code, purpose="admin")
            else:
                verified = verify_code(account, code)
        # Valider l’envoi ou décompter l’essai avant de rendre la main au formulaire.
        if not code:
            raise ValidationError(
                "Saisissez à nouveau votre mot de passe et le code envoyé à %(destination)s.",
                params={"destination": challenge["destination"]},
            )
        if not verified:
            raise ValidationError("Code MFA invalide ou expiré.")
        self.request.admin_verified_mfa_version = user.mfa_session_version


def record_admin_login(sender, request, user, **kwargs):
    # Django peut renouveler la session lors de la connexion. Enregistrer la
    # preuve après ce renouvellement et uniquement pour la session concernée.
    if request is not None:
        request.session["admin_mfa_login_version"] = user.mfa_session_version
        request.session["admin_mfa_verified"] = getattr(request, "admin_verified_mfa_version", None)
        if technical_admin_allowed(user):
            request.session["admin_idle_session"] = str(new_login_session(user).pk)


def close_admin_login(sender, request, user, **kwargs):
    if request is not None and user and (session_id := request.session.get("admin_idle_session")):
        close_session(user, {"sid": session_id})


def admin_session_allowed(request, *, navigation=True):
    user = request.user
    if not user.is_authenticated or not technical_admin_allowed(user):
        return False
    if request.session.get("admin_mfa_login_version", 0) != user.mfa_session_version:
        return False
    if user.mfa_enabled or user.mfa_required or user.mfa_reenrollment_pending:
        if not user.mfa_enabled or request.session.get("admin_mfa_verified") != user.mfa_session_version:
            return False
    if not getattr(request, "_admin_idle_checked", False):
        session_id = request.session.get("admin_idle_session")
        if not session_id:
            return False
        try:
            if navigation and (request.method == "POST" or request.headers.get("Sec-Fetch-User") == "?1"):
                request.admin_idle_policy = record_activity(user, {"sid": session_id})
            else:
                deadline = check_session(user, {"sid": session_id})
                request.admin_idle_policy = session_deadline(user.idle_timeout_minutes, deadline)
        except AuthenticationFailed:
            return False
        request._admin_idle_checked = True
    return True
