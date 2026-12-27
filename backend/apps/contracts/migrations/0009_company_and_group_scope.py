from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("contracts", "0008_contracttemplate_surety_type")]
    operations = [
        migrations.AlterField("contracttemplate", "applies_to", models.CharField(
            "s'applique à", max_length=15, default="ANY", choices=[
                ("ANY", "Tous les clients"), ("INDIVIDUAL", "Particuliers uniquement"),
                ("CORPORATE", "Entreprises et groupements"), ("COMPANY", "Personnes morales uniquement"),
                ("GROUP", "Groupements uniquement"),
            ],
        )),
    ]
