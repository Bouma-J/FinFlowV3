from django.contrib import admin
from django.contrib.auth.admin import UserAdmin as BaseUserAdmin
from django.contrib.auth.admin import GroupAdmin as BaseGroupAdmin
from django.contrib.auth.forms import UserChangeForm, UserCreationForm
from django.contrib.auth.models import Group
from django import forms
from apps.common.permissions import is_configuration_administrator

from .models import Delegation, MfaMethod, TenantRole, User
from .capabilities import CAPABILITIES, group_capabilities, validate_capability_combination
from .services import validate_account_roles
from .sensitive_changes import sensitive_assignment, sensitive_ids, sensitive_role_change


class UserRoleValidationMixin:
    def clean(self):
        data = super().clean()
        groups = data.get("groups", [])
        tenant = data.get("tenant", self.instance.tenant if self.instance else None)
        try:
            validate_account_roles(tenant.pk if tenant else None, groups)
        except ValueError as exc:
            raise forms.ValidationError(str(exc)) from exc
        if "groups" in data and sensitive_assignment(
            self.instance.groups.values_list("pk", flat=True) if self.instance and not self.instance._state.adding else [],
            [g.pk for g in groups],
        ):
            raise forms.ValidationError("Soumettez l’affectation de ces pouvoirs dans la gestion des utilisateurs FinFlow.")
        if "user_permissions" in data and sensitive_role_change(
            self.instance.user_permissions.values_list("pk", flat=True) if not self.instance._state.adding else [],
            [p.pk for p in data["user_permissions"]],
        ):
            raise forms.ValidationError("Les pouvoirs financiers sensibles doivent être attribués via un rôle visé.")
        return data


class AccountChangeForm(UserRoleValidationMixin, UserChangeForm):
    class Meta(UserChangeForm.Meta):
        model = User


class AccountCreationForm(UserRoleValidationMixin, UserCreationForm):
    class Meta(UserCreationForm.Meta):
        model = User


class BusinessGroupForm(forms.ModelForm):
    class Meta:
        model = Group
        fields = "__all__"

    def clean_permissions(self):
        permissions = self.cleaned_data["permissions"]
        codes = {
            p.codename.removeprefix("business_") for p in permissions
            if p.content_type.app_label == "accounts" and p.content_type.model == "user" and p.codename.startswith("business_") and p.codename.removeprefix("business_") in CAPABILITIES
        }
        try:
            validate_capability_combination(codes)
            if self.instance.pk:
                for user in self.instance.user_set.all():
                    combined = set(codes)
                    for other in user.groups.exclude(pk=self.instance.pk):
                        combined.update(group_capabilities(other))
                    validate_capability_combination(combined)
        except ValueError as exc:
            raise forms.ValidationError(str(exc)) from exc
        before = self.instance.permissions.values_list("pk", flat=True) if self.instance.pk else []
        if sensitive_role_change(before, [p.pk for p in permissions]):
            raise forms.ValidationError("Soumettez la modification des pouvoirs dans la gestion des rôles FinFlow.")
        return permissions


if admin.site.is_registered(Group):
    admin.site.unregister(Group)


@admin.register(Group)
class BusinessGroupAdmin(BaseGroupAdmin):
    form = BusinessGroupForm

    def has_delete_permission(self, request, obj=None):
        return bool(obj and not obj.permissions.filter(pk__in=sensitive_ids()).exists()
                    and super().has_delete_permission(request, obj))

    def get_readonly_fields(self, request, obj=None):
        # L'intitulé libre est TenantRole.name. Le nom du groupe technique
        # transverse est une identité d'amorçage, pas un libellé éditorial.
        if obj and obj.name == "__ff_group__credit_committee":
            return ["name"]
        return super().get_readonly_fields(request, obj)


@admin.register(TenantRole)
class TenantRoleAdmin(admin.ModelAdmin):
    list_display = ["name", "tenant", "group", "created_at"]
    list_filter = ["tenant"]
    readonly_fields = ["pack_code"]

    def has_delete_permission(self, request, obj=None):
        return bool(obj and not obj.group.permissions.filter(pk__in=sensitive_ids()).exists()
                    and super().has_delete_permission(request, obj))

    def has_add_permission(self, request):
        # Le service crée ensemble rôle et groupe, avec l'audit associé.
        return False

    def get_readonly_fields(self, request, obj=None):
        return ["pack_code", "tenant", "group"] if obj else ["pack_code"]

    def get_deleted_objects(self, objs, request):
        # La confirmation doit inclure les circuits qui protègent le groupe.
        return super().get_deleted_objects([obj.group for obj in objs], request)

    def delete_model(self, request, obj):
        obj.group.delete()

    def delete_queryset(self, request, queryset):
        Group.objects.filter(pk__in=queryset.values("group_id")).delete()


@admin.register(User)
class UserAdmin(BaseUserAdmin):
    form = AccountChangeForm
    add_form = AccountCreationForm
    readonly_fields = (*BaseUserAdmin.readonly_fields, "mfa_enabled", "mfa_reenrollment_pending")
    list_display = [
        "username", "email", "first_name", "last_name",
        "tenant", "is_group_level", "is_active",
    ]
    list_filter = ["is_group_level", "is_active", "tenant", "groups", "mfa_required", "mfa_method", "mfa_enabled"]
    add_fieldsets = BaseUserAdmin.add_fieldsets + (
        ("Authentification", {"fields": ("email", "mfa_required", "mfa_method", "idle_timeout_minutes")}),
    )
    fieldsets = BaseUserAdmin.fieldsets + (
        ("FIN_FLOW", {
            "fields": (
                "tenant", "agency", "is_group_level",
                "employee_id", "cbs_id", "phone", "mfa_required", "mfa_method", "mfa_enabled", "mfa_reenrollment_pending", "idle_timeout_minutes",
            )
        }),
    )

    def get_queryset(self, request):
        users = super().get_queryset(request)
        if request.method == "POST" and getattr(request.resolver_match, "url_name", None) == "accounts_user_change":
            # La méthode et l'adresse restent identiques entre le contrôle des droits et l'écriture.
            return users.select_for_update(of=("self",))
        return users

    def get_readonly_fields(self, request, obj=None):
        fields = super().get_readonly_fields(request, obj)
        actor = request.user
        outside_tenant = obj and not (actor.is_superuser or actor.is_group_level) and (
            obj.is_group_level or not actor.tenant_id or actor.tenant_id != obj.tenant_id
        )
        if outside_tenant or not is_configuration_administrator(actor):
            if obj and obj.mfa_method == MfaMethod.EMAIL:
                return (*fields, "mfa_required", "mfa_method", "email", "idle_timeout_minutes")
            return (*fields, "mfa_required", "mfa_method", "idle_timeout_minutes")
        return fields


@admin.register(Delegation)
class DelegationAdmin(admin.ModelAdmin):
    list_display = [
        "delegator", "delegate", "start_date", "end_date", "is_active",
    ]
    list_filter = ["is_active"]
