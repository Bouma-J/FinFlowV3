from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("credits", "0062_localstatementposting")]
    operations = [
        migrations.AlterField(
            model_name="financialanalysis", name="existing_debt_monthly",
            field=models.DecimalField("mensualités des crédits en cours (total consolidé)", max_digits=18,
                                      decimal_places=2, default=0, null=True, blank=True),
        ),
    ]
