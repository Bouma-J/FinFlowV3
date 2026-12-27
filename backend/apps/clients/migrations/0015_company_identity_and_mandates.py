from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("clients", "0014_client_birth_city")]
    operations = [
        migrations.AddField("client", "ninea", models.CharField("numéro NINEA", max_length=50, blank=True)),
        migrations.AddField("client", "incorporation_date", models.DateField("date de constitution", null=True, blank=True)),
        migrations.AddField("client", "signing_mandates", models.JSONField("mandats de signature", default=list, blank=True)),
    ]
