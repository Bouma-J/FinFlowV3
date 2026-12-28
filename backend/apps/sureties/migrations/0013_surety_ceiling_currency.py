from django.db import migrations, models


def identify_xof_ceilings(apps, schema_editor):
    # The historical entry form explicitly labelled the ceiling XOF. Retain
    # that unit only when both branch and historical engagements agree.
    Surety = apps.get_model("sureties", "Surety")
    Engagement = apps.get_model("sureties", "SuretyEngagement")
    alias = schema_editor.connection.alias
    other_currencies = Engagement._base_manager.using(alias).exclude(
        application__currency="XOF"
    ).values("surety_id")
    Surety._base_manager.using(alias).filter(tenant__currency="XOF").exclude(
        pk__in=other_currencies
    ).update(ceiling_currency="XOF")


class Migration(migrations.Migration):
    dependencies = [("sureties", "0012_surety_signing_mandates")]
    operations = [
        migrations.AddField(
            "surety", "ceiling_currency",
            models.CharField("devise du plafond", max_length=3, blank=True, default=""),
        ),
        migrations.RunPython(identify_xof_ceilings, migrations.RunPython.noop),
    ]
