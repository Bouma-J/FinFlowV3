from functools import partial

from django.db import migrations, models

from apps.credits.models import activity_registration_file_path
from apps.credits.storage_paths import distinct_directory, initial_storage_directory, initial_tenant_segment


def assign_directories(apps, schema_editor):
    application = apps.get_model("credits", "CreditApplication")
    tenants = apps.get_model("tenants", "Tenant").objects.using(schema_editor.connection.alias)
    spaces = apps.get_model("credits", "CreditStorageNamespace").objects.using(schema_editor.connection.alias)
    records = application._base_manager.using(schema_editor.connection.alias)
    segments = {pk: initial_tenant_segment(code, pk) for pk, code in tenants.values_list("pk", "code")}
    spaces.bulk_create([spaces.model(tenant_id=pk, segment=value) for pk, value in segments.items()])
    seen = set()
    updates = []
    rows = records.order_by("tenant_id", "created_at", "pk").values_list(
        "pk", "tenant_id", "reference",
    )
    for pk, tenant_id, reference in rows.iterator(chunk_size=1000):
        directory = initial_storage_directory(segments[tenant_id], reference, pk)
        if directory in seen:
            directory = distinct_directory(directory, pk)
        seen.add(directory)
        updates.append(application(pk=pk, storage_directory=directory))
        if len(updates) == 1000:
            records.bulk_update(updates, ["storage_directory"])
            updates.clear()
    if updates:
        records.bulk_update(updates, ["storage_directory"])


class Migration(migrations.Migration):
    dependencies = [("credits", "0064_creditofferreceipt")]

    operations = [
        migrations.CreateModel(
            name="CreditStorageNamespace",
            fields=[
                ("tenant", models.OneToOneField(on_delete=models.CASCADE, primary_key=True, serialize=False, to="tenants.tenant")),
                ("segment", models.CharField(editable=False, max_length=64, unique=True)),
                ("pending_reference", models.CharField(blank=True, editable=False, max_length=30)),
            ],
        ),
        migrations.AddField(
            model_name="creditapplication", name="storage_directory",
            field=models.CharField(editable=False, max_length=160, null=True, unique=True,
                                   verbose_name="répertoire documentaire"),
        ),
        migrations.RunPython(assign_directories, migrations.RunPython.noop),
    ] + [
        migrations.AlterField(
            model_name="creditapplication", name=f"activity_{kind}_scan",
            field=models.FileField(f"fichier {kind.upper()}", blank=True, max_length=255,
                                   upload_to=partial(activity_registration_file_path, kind)),
        )
        for kind in ("ifu", "ninea", "rccm")
    ]
