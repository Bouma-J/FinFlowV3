from django.apps import AppConfig


class CommonConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "apps.common"
    verbose_name = "Socle commun"

    def ready(self):
        _restrict_django_admin()


def _restrict_django_admin():
    """``is_staff`` ouvre les menus SPA filiale, pas /django-admin/.

    Django admin n'est pas scopé par filiale : un admin filiale qui y
    entrerait verrait et pourrait modifier les dossiers des autres
    filiales. On le réserve donc au superuser et au niveau Groupe.
    """
    from django.contrib import admin
    from django.contrib.auth.signals import user_logged_in, user_logged_out
    from apps.accounts.admin_login import (
        TechnicalAdminLoginForm, admin_session_allowed, close_admin_login, record_admin_login,
    )

    admin.site.login_form = TechnicalAdminLoginForm
    admin.site.login_template = "admin/finflow_login.html"
    admin.site.has_permission = admin_session_allowed
    user_logged_in.connect(record_admin_login, dispatch_uid="finflow.admin_mfa_session")
    user_logged_out.connect(close_admin_login, dispatch_uid="finflow.admin_idle_logout")
