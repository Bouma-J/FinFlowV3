from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("contracts", "0006_preserve_contract_history")]

    operations = [
        migrations.AddField(
            model_name="contracttemplate",
            name="required_variables",
            field=models.JSONField(
                "variables obligatoires", default=list, blank=True,
                help_text="Balises à utiliser dans le modèle et à renseigner avant sa génération.",
            ),
        ),
    ]
