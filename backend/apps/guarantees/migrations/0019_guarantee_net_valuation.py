from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("guarantees", "0018_formalization_file_path_length")]

    operations = [
        migrations.AddField(
            model_name="guarantee", name="lien_valuation_basis",
            field=models.CharField(blank=True, choices=[
                ("GROSS", "Avant inscriptions antérieures"),
                ("NET", "Inscriptions antérieures déjà déduites"),
            ], max_length=5, verbose_name="base de la valeur à considérer"),
        ),
        migrations.AddField(
            model_name="guarantee", name="realization_costs",
            field=models.DecimalField(blank=True, decimal_places=2, max_digits=18, null=True,
                                      verbose_name="frais de réalisation estimés"),
        ),
    ]
