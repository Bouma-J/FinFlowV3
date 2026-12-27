from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("credits", "0058_credit_write_receipts")]
    operations = [
        migrations.AlterField(
            model_name="financialanalysis", name="activity_expenses",
            field=models.DecimalField("charges activité", max_digits=18, decimal_places=2, null=True, blank=True),
        ),
    ]
