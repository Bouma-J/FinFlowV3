from django.db import migrations, models


def birth_text(value):
    if not isinstance(value, str) or value.strip().upper() in {"", "N/A", "NA", "EMPTY"}:
        return ""
    return value.strip()


def preserve_imported_birth_places(apps, schema_editor):
    client_model = apps.get_model("clients", "Client")
    clients = client_model._base_manager.using(schema_editor.connection.alias).filter(
        client_type="INDIVIDUAL", cbs_synced_at__isnull=False
    )
    for client in clients.only("pk", "cbs_situation", "birth_city", "birth_country").iterator():
        snapshot = client.cbs_situation
        if not isinstance(snapshot, dict):
            continue
        raw = snapshot.get("raw")
        raw = raw if isinstance(raw, dict) else {}
        place = birth_text(snapshot.get("birth_place")) or birth_text(raw.get("lieuNaissance"))
        updates = {"cbs_birth_place": place} if place else {}
        city = birth_text(raw.get("villeNaissance")) or birth_text(raw.get("communeNaissance"))
        if not client.birth_city and city and len(city) <= 100:
            updates["birth_city"] = city
        # L'ancien import recopiait exactement ce texte dans le pays. Une
        # valeur différente a pu être vérifiée après l'import : la conserver.
        if place and client.birth_country == place:
            country = birth_text(raw.get("paysNaissance"))
            updates["birth_country"] = country if len(country) <= 100 else ""
        if updates:
            clients.filter(pk=client.pk, birth_country=client.birth_country, birth_city=client.birth_city).update(**updates)


class Migration(migrations.Migration):
    dependencies = [("clients", "0013_independent_kyc_review")]

    operations = [
        migrations.AddField(
            model_name="client", name="birth_city",
            field=models.CharField(blank=True, max_length=100, verbose_name="ville ou commune de naissance"),
        ),
        migrations.AddField(
            model_name="client", name="cbs_birth_place",
            field=models.TextField(blank=True, verbose_name="lieu de naissance déclaré par le CBS"),
        ),
        migrations.RunPython(preserve_imported_birth_places, migrations.RunPython.noop),
    ]
