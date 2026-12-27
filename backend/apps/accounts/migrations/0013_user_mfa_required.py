from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("accounts", "0012_encrypt_mfa_secret")]

    operations = [
        migrations.AddField(
            model_name="user", name="mfa_required",
            field=models.BooleanField(default=False, verbose_name="MFA obligatoire"),
        ),
        migrations.AddField(
            model_name="user", name="mfa_session_version",
            field=models.PositiveIntegerField(default=0, editable=False),
        ),
    ]
