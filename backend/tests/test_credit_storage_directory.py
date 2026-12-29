from io import StringIO

import pytest
from django.core.files.base import ContentFile
from django.core.files.storage import default_storage
from django.core.management import call_command
from django.core.management.base import CommandError

from apps.catalog.models import CreditProduct
from apps.clients.models import Client
from apps.credits.models import CreditApplication, CreditDocument, CreditStorageNamespace
from apps.credits.storage_paths import credit_storage_path


def dossier(tenant, client, product, **values):
    return CreditApplication(tenant=tenant, client=client, product=product,
                             amount_requested=10000, duration_months=6, **values)


@pytest.mark.django_db
def test_file_saved_before_insert_keeps_its_directory_and_reserves_reference(tenant_a, client_a, product_a, settings, tmp_path):
    settings.MEDIA_ROOT = tmp_path
    first = dossier(tenant_a, client_a, product_a)
    first.request_letter_scan.save("lettre.pdf", ContentFile(b"demande"), save=False)
    root = first.storage_directory
    assert first.request_letter_scan.name == root + "/demande/lettre.pdf"
    second = dossier(tenant_a, client_a, product_a)
    second.save()
    first.save()
    first.refresh_from_db()
    assert second.reference != first.reference
    assert first.storage_directory == root
    assert credit_storage_path(first, "demande", "suite.pdf") == root + "/demande/suite.pdf"


@pytest.mark.django_db
def test_recycled_tenant_code_does_not_share_a_directory(tenant_a, tenant_b, client_a, product_a):
    first = dossier(tenant_a, client_a, product_a)
    first.save()
    tenant_a.code = "NOUVEAU"
    tenant_a.save(update_fields=["code"])
    tenant_b.code = "A"
    tenant_b.save(update_fields=["code"])
    client_b = Client.all_tenants.create(tenant=tenant_b, reference="B1", last_name="Client B")
    product_b = CreditProduct.all_tenants.create(tenant=tenant_b, code="P1", label="Prêt", amount_min=100,
                                                 amount_max=100000, interest_rate=8)
    second = dossier(tenant_b, client_b, product_b, reference="AUTRE-REFERENCE")
    second.save()
    third = dossier(tenant_a, client_a, product_a)
    third.save()
    assert first.storage_directory.split("/")[1] == third.storage_directory.split("/")[1] == "A"
    assert second.storage_directory.split("/")[1] == f"A~{tenant_b.pk.hex}"


@pytest.mark.django_db
def test_legacy_codes_and_long_evidence_names_fit_the_storage_field(tenant_a, client_a, product_a):
    tenant_a.code = "../" + "a" * 17
    tenant_a.save(update_fields=["code"])
    app = dossier(tenant_a, client_a, product_a, reference="..\\" + "b" * 27)
    app.save()
    analysis_id = "1" * 36
    document_id = "2" * 36
    path = credit_storage_path(app, f"analyse-financiere/{analysis_id}/{document_id}", "e" * 200 + ".xlsx")
    assert len(app.storage_directory.split("/")) == 3
    assert ".." not in path and "\\" not in path
    assert len(path) <= 255 and path.endswith(".xlsx")


@pytest.mark.django_db
@pytest.mark.parametrize("first_write", ["upload", "migration"])
def test_bulk_import_directory_is_reserved_once_and_dry_run_is_read_only(
    tenant_a, client_a, product_a, tmp_path, settings, first_write,
):
    settings.MEDIA_ROOT = tmp_path
    key = default_storage.save("credits/ancien/lettre.pdf", ContentFile(b"original"))
    initial_reference = "CR-IMPORT" if first_write == "upload" else ""
    app = dossier(tenant_a, client_a, product_a, reference=initial_reference, request_letter_scan=key)
    CreditApplication.all_tenants.bulk_create([app])
    call_command("migrate_credit_files", tenant=tenant_a.code, stdout=StringIO())
    app.refresh_from_db()
    assert app.storage_directory is None and app.request_letter_scan.name == key
    assert not CreditStorageNamespace.objects.filter(tenant=tenant_a).exists()
    if first_write == "migration":
        default_storage.delete(key)
        with pytest.raises(CommandError):
            call_command("migrate_credit_files", tenant=tenant_a.code, apply=True, stdout=StringIO(), stderr=StringIO())
        app.refresh_from_db()
        assert app.storage_directory is None and not CreditStorageNamespace.objects.filter(tenant=tenant_a).exists()
        assert default_storage.save(key, ContentFile(b"original")) == key
        call_command("migrate_credit_files", tenant=tenant_a.code, apply=True, stdout=StringIO())
    piece = CreditDocument.all_tenants.create(
        tenant=tenant_a, application=app, file=ContentFile(b"releve", name="releve.pdf"),
    )
    app.refresh_from_db()
    root = app.storage_directory
    assert root and piece.file.name.startswith(root + "/")
    assert app.reference == initial_reference
    if not initial_reference:
        app.save(update_fields=["duration_months"])
        assert app.reference.startswith("CR-") and app.storage_directory == root
    tenant_a.code = "AUTRE"
    tenant_a.save(update_fields=["code"])
    CreditApplication.all_tenants.filter(pk=app.pk).update(reference="NOUVELLE-REFERENCE")
    call_command("migrate_credit_files", tenant=tenant_a.code, apply=True, stdout=StringIO())
    replay = StringIO()
    call_command("migrate_credit_files", tenant=tenant_a.code, apply=True, stdout=replay)
    app.refresh_from_db()
    piece.refresh_from_db()
    assert "0 lien(s) reclassé(s)" in replay.getvalue()
    assert app.storage_directory == root and app.request_letter_scan.name.startswith(root + "/")
    assert piece.file.name.startswith(root + "/")
    with app.request_letter_scan.open("rb") as stored:
        assert stored.read() == b"original"
