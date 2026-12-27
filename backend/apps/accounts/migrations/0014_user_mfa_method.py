from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("accounts", "0013_user_mfa_required")]

    operations = [
        migrations.AddField(
            model_name="user", name="mfa_method",
            field=models.CharField(
                choices=[("TOTP", "Application d’authentification"), ("EMAIL", "E-mail")],
                default="TOTP", max_length=5, verbose_name="méthode MFA",
            ),
        ),
        migrations.AddField(
            model_name="user", name="mfa_reenrollment_pending",
            field=models.BooleanField(default=False, editable=False, verbose_name="nouvelle confirmation MFA requise"),
        ),
        migrations.AddConstraint(
            model_name="user",
            constraint=models.CheckConstraint(
                condition=models.Q(mfa_method="TOTP") | (models.Q(mfa_method="EMAIL") & ~models.Q(email="")),
                name="accounts_user_valid_mfa_delivery",
            ),
        ),
    ]
