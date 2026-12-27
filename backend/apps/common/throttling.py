"""Limitation de débit API (anti-abus)."""

from rest_framework.throttling import SimpleRateThrottle, UserRateThrottle


class LoginRateThrottle(UserRateThrottle):
    """Limite les connexions par IP ou par compte pour une session déjà identifiée."""

    scope = "login"


class BurstUserRateThrottle(SimpleRateThrottle):
    """Plafond court pour un utilisateur authentifié (rafales)."""

    scope = "user_burst"

    def get_cache_key(self, request, view):
        if not request.user or not request.user.is_authenticated:
            return None
        return self.cache_format % {
            "scope": self.scope,
            "ident": request.user.pk,
        }
