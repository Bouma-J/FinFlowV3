from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("contracts", "0004_alter_contracttemplate_is_required")]

    operations = [
        migrations.AddField(
            model_name="generatedcontract",
            name="replaces",
            field=models.ForeignKey(
                to="contracts.generatedcontract", on_delete=models.RESTRICT,
                related_name="revisions", null=True, blank=True,
                verbose_name="version précédente",
            ),
        ),
        migrations.AddField(
            model_name="generatedcontract",
            name="revision_reason",
            field=models.TextField(blank=True, verbose_name="motif de rectification"),
        ),
    ]
