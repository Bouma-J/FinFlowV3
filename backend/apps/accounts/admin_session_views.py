"""Continuité des formulaires HTML de l’administration technique."""
import hashlib
import json

from django.contrib import admin
from django.contrib.auth.views import LoginView
from django.http import JsonResponse
from django.middleware.csrf import get_token
from django.shortcuts import render
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_protect
from django.views.decorators.http import require_http_methods
from rest_framework_simplejwt.exceptions import AuthenticationFailed

from .admin_login import TechnicalAdminLoginForm, admin_session_allowed
from .idle_sessions import record_activity


def admin_authority(user):
    scope = [
        str(user.pk), str(user.tenant_id), str(user.agency_id), user.data_scope,
        user.is_staff, user.is_superuser, user.is_group_level,
        sorted(str(pk) for pk in user.agencies.values_list("pk", flat=True)),
        sorted(user.groups.values_list("pk", flat=True)), sorted(user.get_all_permissions()),
    ]
    return hashlib.sha256(json.dumps(scope).encode()).hexdigest()


@never_cache
@require_http_methods(["GET", "POST"])
@csrf_protect
def admin_session_state(request):
    if not admin_session_allowed(request, navigation=False):
        return JsonResponse({}, status=401)
    user = request.user
    sid = request.session["admin_idle_session"]
    if request.method == "POST":
        if request.POST.get("session") != sid:
            return JsonResponse({}, status=409)
        if request.POST.get("action") != "activity":
            return JsonResponse({}, status=400)
        try:
            return JsonResponse(record_activity(user, {"sid": sid}))
        except AuthenticationFailed:
            return JsonResponse({}, status=401)
    return JsonResponse({
        "session": sid, "authority": admin_authority(user), "csrf": get_token(request),
        **request.admin_idle_policy,
    })


@never_cache
def admin_reauthenticate(request):
    # Même formulaire et même MFA, y compris si une autre connexion existe dans le navigateur.
    return LoginView.as_view(
        authentication_form=TechnicalAdminLoginForm, template_name=admin.site.login_template,
        extra_context={**admin.site.each_context(request), "title": "Reprendre votre session",
                       "app_path": request.path, "next": reverse("admin_session_confirmed")},
        next_page=reverse("admin_session_confirmed"),
    )(request)


@never_cache
def admin_session_confirmed(request):
    if not admin_session_allowed(request, navigation=False):
        return JsonResponse({}, status=401)
    return render(request, "admin/session_confirmed.html", {
        **admin.site.each_context(request), "title": "Connexion confirmée",
    })
