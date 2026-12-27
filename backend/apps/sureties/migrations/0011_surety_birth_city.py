from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("sureties", "0010_surety_capacity_fields")]

    operations = [
        migrations.AddField(
            model_name="surety", name="birth_city",
            field=models.CharField(blank=True, max_length=100, verbose_name="ville ou commune de naissance"),
        ),
    ]
