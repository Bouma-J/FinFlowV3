from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("contracts", "0007_contracttemplate_required_variables")]
    operations = [
        migrations.AddField(
            model_name="contracttemplate", name="surety_type",
            field=models.CharField(
                choices=[("ANY", "Toutes les cautions"), ("PHYSICAL", "Personne physique"), ("MORAL", "Personne morale")],
                default="ANY", max_length=10, verbose_name="profil de la caution",
            ),
        ),
    ]
