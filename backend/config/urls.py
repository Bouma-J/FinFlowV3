"""Routage racine de l'API FIN_FLOW."""
from django.conf import settings
from django.contrib import admin
from django.urls import include, path, re_path
from drf_spectacular.views import (
    SpectacularAPIView,
    SpectacularSwaggerView,
)

from apps.accounts.auth_views import (
    LogoutView,
    MfaConfirmView,
    MfaDisableView,
    MfaSetupView,
    SessionActivityView,
    SessionLockView,
    ThrottledTokenObtainPairView,
    ThrottledTokenRefreshView,
)
from apps.common.async_tasks import AsyncTaskStatusView
from apps.accounts.admin_session_views import admin_reauthenticate, admin_session_confirmed, admin_session_state
from apps.common.health import HealthView, LivenessView, MetricsView, OpsStatusView

api_v1 = [
    path("auth/token/", ThrottledTokenObtainPairView.as_view(), name="token_obtain_pair"),
    path("auth/token/refresh/", ThrottledTokenRefreshView.as_view(), name="token_refresh"),
    path("auth/logout/", LogoutView.as_view(), name="token_logout"),
    path("auth/session/activity/", SessionActivityView.as_view(), name="session_activity"),
    path("auth/session/lock/", SessionLockView.as_view(), name="session_lock"),
    path("auth/mfa/setup/", MfaSetupView.as_view(), name="mfa_setup"),
    path("auth/mfa/confirm/", MfaConfirmView.as_view(), name="mfa_confirm"),
    path("auth/mfa/disable/", MfaDisableView.as_view(), name="mfa_disable"),
    path("health/", HealthView.as_view(), name="health"),
    path("health/live/", LivenessView.as_view(), name="health-live"),
    path("metrics/", MetricsView.as_view(), name="metrics"),
    path("ops/status/", OpsStatusView.as_view(), name="ops-status"),
    path(
        "async-tasks/<str:task_id>/",
        AsyncTaskStatusView.as_view(),
        name="async-task-status",
    ),
    path("", include("apps.tenants.urls")),
    path("", include("apps.accounts.urls")),
    path("", include("apps.catalog.urls")),
    path("", include("apps.clients.urls")),
    path("", include("apps.credits.urls")),
    path("", include("apps.workflow.urls")),
    path("", include("apps.documents.urls")),
    path("", include("apps.guarantees.urls")),
    path("", include("apps.sureties.urls")),
    path("", include("apps.contracts.urls")),
    path("", include("apps.corebanking.urls")),
    path("", include("apps.collections.urls")),
    path("", include("apps.customer_care.urls")),
    path("", include("apps.audit.urls")),
    path("", include("apps.reporting.urls")),
    path("", include("apps.notifications.urls")),
    path("", include("apps.configuration.urls")),
]

urlpatterns = [
    path("django-admin/session/state/", admin_session_state, name="admin_session_state"),
    path("django-admin/session/reconnect/", admin_reauthenticate, name="admin_reauthenticate"),
    path("django-admin/session/confirmed/", admin_session_confirmed, name="admin_session_confirmed"),
    # Hors du préfixe /admin/ réservé à la SPA React (sinon F5 → admin Django).
    path("django-admin/", admin.site.urls),
    path("api/v1/", include((api_v1, "api"), namespace="v1")),
]

# OpenAPI / Swagger : désactivés en prod sauf ENABLE_API_DOCS=1
if getattr(settings, "ENABLE_API_DOCS", False):
    urlpatterns += [
        path("api/schema/", SpectacularAPIView.as_view(), name="schema"),
        path(
            "api/docs/",
            SpectacularSwaggerView.as_view(url_name="schema"),
            name="swagger-ui",
        ),
    ]

# /media/ anonyme : uniquement en DEBUG (local). En prod → S3 présigné / proxy auth.
if (
    getattr(settings, "STORAGE_BACKEND", "local") != "s3"
    and settings.DEBUG
):
    from apps.contracts.downloads import serve_development_media

    urlpatterns += [
        re_path(
            r"^media/(?P<path>.*)$",
            serve_development_media,
            {"document_root": settings.MEDIA_ROOT},
        ),
    ]

if settings.DEBUG:
    try:
        import debug_toolbar

        urlpatterns += [path("__debug__/", include(debug_toolbar.urls))]
    except ImportError:
        pass
