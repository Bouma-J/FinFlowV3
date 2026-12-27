from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("sureties", "0011_surety_birth_city")]
    operations = [
        migrations.AddField("surety", "signing_mandates", models.JSONField("mandats de signature de la caution", default=list, blank=True)),
    ]
