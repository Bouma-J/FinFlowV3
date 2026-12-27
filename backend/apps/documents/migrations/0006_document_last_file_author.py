from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("documents", "0005_document_verification_comment_and_more"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]
    operations = [
        migrations.AddField(
            model_name="document", name="last_file_author",
            field=models.ForeignKey(blank=True, null=True, on_delete=models.SET_NULL, related_name="+",
                                    to=settings.AUTH_USER_MODEL, verbose_name="auteur du dernier remplacement"),
        ),
    ]
