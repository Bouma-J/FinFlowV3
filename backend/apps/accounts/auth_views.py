"""Vues d'authentification JWT, logout blacklist et MFA."""

from django.contrib.auth import get_user_model
from django.db import transaction
from django.utils.decorators import method_decorator
from django.views.decorators.cache import never_cache
from rest_framework import status
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView
from rest_framework_simplejwt.views import TokenObtainPairView, TokenRefreshView

from apps.common.cache_utils import invalidate_prefix
from apps.common.permissions import MustChangePasswordGate
from apps.common.throttling import LoginRateThrottle

from .auth_serializers import (
    FinFlowTokenObtainPairSerializer,
    FinFlowTokenRefreshSerializer,
    LogoutSerializer,
    MfaConfirmSerializer,
    MfaDisableSerializer,
    session_tokens,
)
from .email_mfa import issue_email_code, verify_email_code
from .idle_sessions import close_session, record_activity
from .mfa import set_enrolled, start_enrollment, verify_code
from .models import MfaMethod

User = get_user_model()


@method_decorator(never_cache, name="dispatch")
class ThrottledTokenObtainPairView(TokenObtainPairView):
    permission_classes = [AllowAny]
    authentication_classes = []
    throttle_classes = [LoginRateThrottle]
    serializer_class = FinFlowTokenObtainPairSerializer


@method_decorator(never_cache, name="dispatch")
class ThrottledTokenRefreshView(TokenRefreshView):
    permission_classes = [AllowAny]
    authentication_classes = []
    throttle_classes = [LoginRateThrottle]
    serializer_class = FinFlowTokenRefreshSerializer


@method_decorator(never_cache, name="dispatch")
class SessionActivityView(APIView):
    permission_classes = [IsAuthenticated]

    def post(self, request):
        return Response(record_activity(request.user, request.auth))


class SessionLockView(APIView):
    permission_classes = [IsAuthenticated]

    def post(self, request):
        close_session(request.user, request.auth)
        return Response(status=204)


class LogoutView(APIView):
    """Invalide le refresh token (blacklist)."""

    permission_classes = [IsAuthenticated, MustChangePasswordGate]

    def post(self, request):
        serializer = LogoutSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        serializer.save()
        close_session(request.user, request.auth)
        invalidate_prefix("me", request.user.id)
        return Response({"detail": "Déconnexion effectuée."})


@method_decorator(never_cache, name="dispatch")
class MfaSetupView(APIView):
    """Démarre l'enrôlement par la méthode configurée pour le compte."""

    permission_classes = [IsAuthenticated, MustChangePasswordGate]

    @transaction.atomic
    def post(self, request):
        user = User.objects.select_for_update().get(pk=request.user.pk)
        if user.mfa_enabled:
            return Response(
                {"detail": "Le MFA est déjà actif sur ce compte."},
                status=status.HTTP_409_CONFLICT,
            )
        if user.mfa_required or user.mfa_reenrollment_pending:
            return Response({"detail": "Reconnectez-vous pour configurer le MFA obligatoire."}, status=403)
        if user.mfa_method == MfaMethod.EMAIL:
            return Response(issue_email_code(user, purpose="setup"))
        return Response(start_enrollment(user))


@method_decorator(never_cache, name="dispatch")
class MfaConfirmView(APIView):
    """Confirme l'OTP et active le MFA."""

    permission_classes = [IsAuthenticated, MustChangePasswordGate]

    @transaction.atomic
    def post(self, request):
        serializer = MfaConfirmSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        user = User.objects.select_for_update().get(pk=request.user.pk)
        if user.mfa_enabled:
            return Response({"detail": "Le MFA est déjà actif."}, status=409)
        if user.mfa_required or user.mfa_reenrollment_pending:
            return Response({"detail": "Reconnectez-vous pour configurer le MFA obligatoire."}, status=403)
        if user.mfa_method != MfaMethod.EMAIL and not user.mfa_secret:
            return Response(
                {"detail": "Lancez d'abord l'enrôlement MFA."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        otp = serializer.validated_data["otp"]
        if user.mfa_method == MfaMethod.EMAIL:
            verified = verify_email_code(user, otp, purpose="setup")
        else:
            verified = verify_code(user, otp)
        if not verified:
            return Response(
                {"detail": "Code MFA invalide."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        set_enrolled(user, True)
        return Response({"mfa_enabled": True, **session_tokens(user, mfa_verified=True)})


@method_decorator(never_cache, name="dispatch")
class MfaDisableView(APIView):
    """Désactive le MFA après vérification mot de passe + OTP."""

    permission_classes = [IsAuthenticated, MustChangePasswordGate]

    @transaction.atomic
    def post(self, request):
        serializer = MfaDisableSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        user = User.objects.select_for_update().get(pk=request.user.pk)
        if user.mfa_required or user.mfa_reenrollment_pending:
            return Response({"detail": "Le MFA est obligatoire pour votre compte."}, status=403)
        if not user.check_password(serializer.validated_data["password"]):
            return Response(
                {"detail": "Mot de passe incorrect."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        if user.mfa_enabled:
            otp = serializer.validated_data.get("otp", "")
            if user.mfa_method == MfaMethod.EMAIL:
                if not otp:
                    return Response(issue_email_code(user, purpose="disable"))
                verified = verify_email_code(user, otp, purpose="disable")
            else:
                verified = verify_code(user, otp)
            if not verified:
                return Response({"detail": "Code MFA invalide ou expiré."}, status=400)
        set_enrolled(user, False)
        return Response({"mfa_enabled": False, **session_tokens(user, mfa_verified=False)})
