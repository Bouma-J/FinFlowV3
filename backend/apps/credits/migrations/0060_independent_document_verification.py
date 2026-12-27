from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("credits", "0059_analysis_activity_expenses")]
    operations = [
        migrations.AddField(
            model_name="creditinstructionpolicy", name="require_independent_document_verifier",
            field=models.BooleanField(default=False, verbose_name="visa des pièces du dossier par une personne distincte du déposant et du dernier remplaçant"),
        ),
    ]
