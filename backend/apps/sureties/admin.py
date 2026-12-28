from django.contrib import admin
from django.core.exceptions import ValidationError
from django.forms.models import BaseInlineFormSet

from .models import Surety, SuretyEngagement, SuretyPhone


class EngagementFormSet(BaseInlineFormSet):
    def clean(self):
        super().clean()
        if any(self.errors):
            return
        surety = self.instance
        if surety.additional_ceilings and (not surety.commitment_ceiling or not surety.ceiling_currency
                                          or surety.ceiling_currency in surety.additional_ceilings):
            raise ValidationError("Définissez un plafond principal et des plafonds complémentaires en devises distinctes.")
        if not surety.commitment_ceiling:
            return
        prior = Surety.all_tenants.select_for_update().filter(pk=surety.pk).first()
        totals = prior.committed_by_currency() if prior else {}
        limit_changed = not prior or (
            prior.commitment_ceiling, prior.ceiling_currency, prior.additional_ceilings
        ) != (surety.commitment_ceiling, surety.ceiling_currency, surety.additional_ceilings)
        increases = False
        for form in self.forms:
            if not form.has_changed() or not form.cleaned_data:
                continue
            old = SuretyEngagement.all_tenants.filter(pk=form.instance.pk).select_related("application").first()
            if old and old.status != "RELEASED":
                unit = old.application.currency
                totals[unit] = totals.get(unit, 0) - old.amount
            engagement = form.instance
            if not form.cleaned_data.get("DELETE") and engagement.status != "RELEASED":
                unit = engagement.application.currency
                totals[unit] = totals.get(unit, 0) + engagement.amount
                increases |= (not old or old.status == "RELEASED" or old.application_id != engagement.application_id
                              or old.amount < engagement.amount)
        if limit_changed or increases:
            error = surety.exposure_error({unit: value for unit, value in totals.items() if value})
            if error:
                raise ValidationError(error)


class EngagementInline(admin.TabularInline):
    formset = EngagementFormSet
    model = SuretyEngagement
    extra = 0


class SuretyPhoneInline(admin.TabularInline):
    model = SuretyPhone
    extra = 0
    fields = ["number", "label"]


@admin.register(Surety)
class SuretyAdmin(admin.ModelAdmin):
    list_display = ["name", "surety_type", "phone", "tenant", "is_active"]
    list_filter = ["surety_type", "is_active", "tenant"]
    search_fields = [
        "name", "first_name", "last_name", "identifier", "national_id",
        "company_name", "ifu", "rccm",
    ]
    inlines = [SuretyPhoneInline, EngagementInline]
