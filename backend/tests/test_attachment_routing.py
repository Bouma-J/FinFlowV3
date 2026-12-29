import os
from io import StringIO
from uuid import uuid4

import pytest
import requests
from django.core.files.base import ContentFile
from django.core.files.storage import default_storage
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from rest_framework.test import APIClient

from apps.accounts.models import User
from apps.common.attachment_storage import destination_storage, split_reference
from apps.common.tenancy import tenant_context
from apps.configuration.models import AttachmentStorageSettings
from apps.contracts.models import GeneratedContract
from apps.credits.models import CreditApplication, CreditDocument, FinancialAnalysis, FinancialDocument
from apps.documents.models import Document


pytestmark = pytest.mark.django_db


def test_same_filename_on_both_stores_remains_independently_readable_and_deletable(settings):
    settings.STORAGE_BACKEND = "s3"
    settings.STORAGES = {
        "default": {"BACKEND": "apps.common.attachment_storage.AttachmentStorage"},
        **{f"attachments_{key}": {"BACKEND": "django.core.files.storage.InMemoryStorage"}
           for key in ("server", "nas")},
    }
    key = "credits/A/CR-2026-00001/demande/lettre.pdf"
    # Chemin enregistré par une version de FinFlow antérieure à ce réglage.
    legacy = destination_storage("server").save(key, ContentFile(b"original"))
    choice = AttachmentStorageSettings.objects.create(destination="nas")
    nas = default_storage.save(key, ContentFile(b"nouveau"))
    assert nas != legacy
    assert destination_storage("nas").exists(key)
    limited = default_storage.save("docs/" + "x" * 100 + ".pdf", ContentFile(b"x"), max_length=50)
    assert len(limited) <= 50 and limited.endswith(".pdf")
    choice.destination = "server"
    choice.save()
    for ref, expected in ((legacy, b"original"), (nas, b"nouveau")):
        assert default_storage.size(ref) == len(expected)
        with default_storage.open(ref) as content:
            assert content.read() == expected
    default_storage.delete(nas)
    assert default_storage.exists(legacy) and not default_storage.exists(nas)


def activate(api, destination):
    url = "/api/v1/attachment-storage/"
    probe = api.post(url + "test/", {"destination": destination}, format="json")
    assert probe.status_code == 200, probe.data
    marker = requests.get(probe.data["read_url"], timeout=10)
    marker.raise_for_status()
    assert marker.text.startswith(probe.data["read_prefix"])
    changed = api.put(url, {"destination": destination, "read_proof": marker.text}, format="json")
    assert changed.status_code == 200, changed.data
    assert api.get(url).data["active_destination"] == destination


@pytest.mark.skipif(os.environ.get("FINFLOW_STORAGE_INTEGRATION") != "1",
                    reason="Requiert deux magasins MinIO indépendants de recette.")
def test_minio_credit_ged_and_downloads_across_switches(tenant_a, client_a, product_a):
    api = APIClient()
    api.force_authenticate(User.objects.create_superuser("recette_stockage"))
    api.credentials(HTTP_X_TENANT_ID=str(tenant_a.pk))
    with tenant_context(tenant_a.pk):
        dossier = CreditApplication.objects.create(client=client_a, product=product_a,
                                                  amount_requested=40000, duration_months=4)
    result = []
    for destination, other in (("server", "nas"), ("nas", "server")):
        activate(api, destination)
        content = b"%PDF-1.4 " + destination.encode()
        response = api.post("/api/v1/credit-documents/", {
            "application": str(dossier.pk), "label": destination,
            "file": SimpleUploadedFile("preuve.pdf", content, content_type="application/pdf"),
        }, format="multipart", HTTP_IDEMPOTENCY_KEY=str(uuid4()))
        assert response.status_code == 201, response.data
        piece = CreditDocument.all_tenants.get(pk=response.data["id"])
        ged = Document.including_deleted.get(file=piece.file.name)
        store, key = split_reference(piece.file.name)
        assert store == destination
        assert key == f"{dossier.storage_directory}/pieces-jointes/{piece.pk}/preuve.pdf"
        assert destination_storage(store).exists(key) and not destination_storage(other).exists(key)
        result.append((piece, ged, content))

    analysis = FinancialAnalysis.all_tenants.create(tenant=tenant_a, application=dossier, is_draft=True)
    evidence = FinancialDocument.all_tenants.create(tenant=tenant_a, analysis=analysis,
                                                   file=ContentFile(b"bilan", name="bilan.pdf"))
    contract = GeneratedContract.all_tenants.create(tenant=tenant_a, application=dossier, template_name="Acte",
                                                   signed_file=ContentFile(b"signe", name="acte.pdf"))
    for field, rubrique in ((evidence.file, "analyse-financiere"), (contract.signed_file, "contrats/signes")):
        store, key = split_reference(field.name)
        assert store == "nas" and key.startswith(f"{dossier.storage_directory}/{rubrique}/")

    # Un fichier à reclasser sur le NAS doit y rester, même si un administrateur
    # sélectionne le serveur avant d'exécuter la reprise des anciens dossiers.
    old_key = default_storage.save(f"credits/{dossier.pk}/ancien.pdf", ContentFile(b"ancien releve"))
    imported = FinancialDocument.all_tenants.create(tenant=tenant_a, analysis=analysis, file=old_key)

    # Une URL PUT obtenue avant la bascule reste liée au magasin initial.
    direct = api.post("/api/v1/documents/upload_url/",
                      {"filename": "direct.pdf", "size": 4, "content_type": "application/pdf"}, format="json")
    assert direct.status_code == 201, direct.data
    activate(api, "server")
    uploaded = requests.put(direct.data["upload_url"], data=b"test", headers=direct.data["headers"], timeout=10)
    uploaded.raise_for_status()
    assert split_reference(direct.data["key"])[0] == "nas"
    with default_storage.open(direct.data["key"]) as stream:
        assert stream.read() == b"test"

    call_command("migrate_credit_files", tenant=tenant_a.code, apply=True, stdout=StringIO())
    imported.refresh_from_db()
    store, new_key = split_reference(imported.file.name)
    assert imported.file.name != old_key and store == "nas"
    assert new_key == f"{dossier.storage_directory}/analyse-financiere/{analysis.pk}/{imported.pk}/ancien.pdf"
    assert default_storage.exists(old_key) and not destination_storage("server").exists(new_key)
    assert requests.get(imported.file.url, timeout=10).content == b"ancien releve"
    case = api.get(f"/api/v1/credit-applications/{dossier.pk}/")
    assert case.status_code == 200, case.data
    case_links = {item["id"]: item["file"] for item in case.data["documents"]}
    for piece, ged, content in result:
        ged_link = api.get(f"/api/v1/documents/{ged.pk}/download/")
        assert ged_link.status_code == 200, ged_link.data
        for url in (case_links[str(piece.pk)], ged_link.data["url"]):
            download = requests.get(url, timeout=10)
            assert download.status_code == 200 and download.content == content
    for field, expected in ((evidence.file, b"bilan"), (contract.signed_file, b"signe")):
        assert requests.get(field.url, timeout=10).content == expected
