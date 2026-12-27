from django import template

from apps.accounts.admin_session_views import admin_authority

register = template.Library()
register.simple_tag(admin_authority)
