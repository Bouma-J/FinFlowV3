from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("credits", "0057_cbs_settlement"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]
    operations = [
        migrations.CreateModel(
            name="CreditWriteReceipt",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("key", models.UUIDField()),
                ("digest", models.CharField(max_length=64)),
                ("object_id", models.UUIDField(null=True)),
                ("actor", models.ForeignKey(on_delete=models.CASCADE, to=settings.AUTH_USER_MODEL)),
                ("tenant", models.ForeignKey(on_delete=models.CASCADE, to="tenants.tenant")),
            ],
            options={"constraints": [models.UniqueConstraint(fields=["tenant", "actor", "key"], name="unique_credit_write_receipt")]},
        ),
    ]
