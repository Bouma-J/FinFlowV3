import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("documents", "0005_document_verification_comment_and_more"),
        ("workflow", "0011_calendar_permissions"),
    ]

    operations = [
        migrations.AddField(
            model_name="approvaltask",
            name="committee_minutes",
            field=models.OneToOneField(
                blank=True, null=True, on_delete=django.db.models.deletion.PROTECT,
                related_name="committee_task", to="documents.document",
                verbose_name="procès-verbal de la séance",
            ),
        ),
    ]
