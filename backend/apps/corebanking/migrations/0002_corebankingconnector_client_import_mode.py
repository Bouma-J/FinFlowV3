from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("corebanking", "0001_initial")]

    operations = [
        migrations.AddField(
            model_name="corebankingconnector",
            name="client_import_mode",
            field=models.CharField(
                choices=[("INHERIT", "Suivre le mode du connecteur"),
                         ("CBS", "Rechercher les clients dans le CBS"),
                         ("DISABLED", "Saisie manuelle uniquement")],
                default="INHERIT", max_length=10, verbose_name="récupération des clients",
            ),
        ),
    ]
