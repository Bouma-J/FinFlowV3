"""Classement des pièces physiques, migration et relecture depuis les parcours."""
import hashlib
from io import StringIO
from urllib.parse import unquote, urlsplit

import pytest
import requests
from django.contrib.contenttypes.models import ContentType
from django.core.files.base import ContentFile
from django.core.files.storage import default_storage
from django.core.management import call_command
from django.core.management.base import CommandError
from rest_framework.test import APIClient

from apps.accounts.models import User
from apps.common.tenancy import tenant_context
from apps.contracts.models import GeneratedContract
from apps.credits.models import CreditApplication, CreditDocument, FinancialAnalysis, FinancialDocument
from apps.documents.ged_bridge import mirror_credit_document_to_ged
from apps.documents.models import Document


pytestmark = pytest.mark.django_db


@pytest.fixture
def dossier(tenant_a, client_a, product_a, tmp_path, settings):
    settings.MEDIA_ROOT = tmp_path
    with tenant_context(tenant_a.pk):
        yield CreditApplication.objects.create(
            tenant=tenant_a, client=client_a, product=product_a,
            amount_requested=10000, duration_months=6,
        )


def run_migration(dossier, *, apply=False):
    output = StringIO()
    call_command("migrate_credit_files", tenant=dossier.tenant.code, apply=apply, stdout=output)
    return output.getvalue()


def read_bytes(key):
    with default_storage.open(key, "rb") as stored:
        return stored.read()


def check_download(api, url, field, content, settings):
    if settings.STORAGE_BACKEND == "s3":
        response = requests.get(url, timeout=10)
        assert response.status_code == 200
        assert response.content == content
    elif urlsplit(url).path.startswith("/api/"):
        response = api.get(url)
        assert response.status_code == 200
        assert b"".join(response.streaming_content) == content
    else:
        assert unquote(urlsplit(url).path) == unquote(urlsplit(field.url).path)
        assert read_bytes(field.name) == content


def test_new_uploads_classified_by_case_and_distinct_analysis_and_contract(dossier):
    root = f"credits/{dossier.tenant.code}/{dossier.reference}/"
    dossier.request_letter_scan.save("lettre.pdf", ContentFile(b"lettre"))
    assert dossier.request_letter_scan.name == root + "demande/lettre.pdf"
    for content in (b"first", b"second"):
        analysis = FinancialAnalysis.objects.create(tenant=dossier.tenant, application=dossier, is_draft=True)
        justification = FinancialDocument.objects.create(
            tenant=dossier.tenant, analysis=analysis, file=ContentFile(content, name="bilan.pdf"),
        )
        assert justification.file.name == root + f"analyse-financiere/{analysis.pk}/{justification.pk}/bilan.pdf"
        contract = GeneratedContract.objects.create(
            tenant=dossier.tenant, application=dossier, template_name="Acte",
            file=ContentFile(content, name="acte.pdf"), signed_file=ContentFile(content, name="signe.pdf"),
        )
        assert contract.file.name == root + f"contrats/generes/{contract.pk}/acte.pdf"
        assert contract.signed_file.name == root + f"contrats/signes/{contract.pk}/signe.pdf"


def test_duplicate_and_amended_reference_keep_cases_separate(dossier):
    previous = dossier.reference
    other = CreditApplication.objects.create(
        tenant=dossier.tenant, client=dossier.client, product=dossier.product, reference=previous,
        amount_requested=20000, duration_months=6, request_letter_scan=ContentFile(b"autre", name="demande-importee.pdf"),
    )
    dossier.reference = "REFERENCE-CORRIGEE"
    dossier.save(update_fields=["reference"])
    dossier.request_letter_scan.save("demande-importee.pdf", ContentFile(b"initial"))
    assert dossier.request_letter_scan.name == f"credits/{dossier.tenant.code}/{previous}/demande/demande-importee.pdf"
    assert other.storage_directory != dossier.storage_directory
    assert other.request_letter_scan.name.startswith(other.storage_directory + "/demande/")
    assert read_bytes(other.request_letter_scan.name) == b"autre"


def test_migration_preserves_ged_history_and_readable_case_links(dossier, tenant_b, settings):
    tenant = dossier.tenant
    old_root = f"credits/{tenant.pk}/{dossier.pk}"
    # Le fichier d'origine et son miroir GED pointent sur le même objet.
    old_piece = default_storage.save(f"{old_root}/preuve.pdf", ContentFile(b"verification"))
    piece = CreditDocument.objects.create(tenant=tenant, application=dossier, file=old_piece)
    mirror = mirror_credit_document_to_ged(piece)
    old_archive = default_storage.save(f"{old_root}/premiere.pdf", ContentFile(b"original archive"))
    archive = Document.including_deleted.create(
        tenant=tenant, category=mirror.category, name="Première version",
        content_type=ContentType.objects.get_for_model(dossier), object_id=dossier.pk,
        file=old_archive, origin_key=mirror.origin_key + ":v1", version=1, is_deleted=True,
        hold_reason="Archive", sha256=hashlib.sha256(b"original archive").hexdigest(),
    )
    analysis = FinancialAnalysis.objects.create(tenant=tenant, application=dossier)
    old_analysis = default_storage.save(f"credits/{tenant.pk}/ancienne-piece/bilan.pdf", ContentFile(b"bilan"))
    justification = FinancialDocument.objects.create(tenant=tenant, analysis=analysis, file=old_analysis)
    old_signature = default_storage.save(f"contracts/{tenant.pk}/signed/{dossier.pk}/acte.pdf", ContentFile(b"signature"))
    contract = GeneratedContract.objects.create(
        tenant=tenant, application=dossier, template_name="Acte", status="SIGNED", signed_file=old_signature,
    )
    root = f"credits/{tenant.code}/{dossier.reference}/"
    expected_piece = root + f"pieces-jointes/{piece.pk}/preuve.pdf"

    run_migration(dossier)
    assert not default_storage.exists(expected_piece)
    piece.refresh_from_db()
    assert piece.file.name == old_piece

    # Une copie achevée avant une interruption peut être réutilisée.
    assert default_storage.save(expected_piece, ContentFile(b"verification")) == expected_piece
    run_migration(dossier, apply=True)
    for item in (piece, mirror, justification, contract):
        item.refresh_from_db()
    archive = Document.including_deleted.get(pk=archive.pk)
    assert mirror.file.name == piece.file.name == expected_piece
    assert mirror.sha256 == hashlib.sha256(b"verification").hexdigest()
    assert archive.file.name.startswith(root) and archive.is_deleted and archive.hold_reason == "Archive"
    assert read_bytes(archive.file.name) == b"original archive"
    assert justification.file.name == root + f"analyse-financiere/{analysis.pk}/{justification.pk}/bilan.pdf"
    assert contract.signed_file.name == root + f"contrats/signes/{contract.pk}/acte.pdf"
    for source, data in ((old_piece, b"verification"), (old_archive, b"original archive"),
                         (old_analysis, b"bilan"), (old_signature, b"signature")):
        assert read_bytes(source) == data

    api = APIClient()
    api.force_authenticate(User.objects.create_superuser("recette_fichiers"))
    api.credentials(HTTP_X_TENANT_ID=str(tenant.pk))
    case = api.get(f"/api/v1/credit-applications/{dossier.pk}/")
    ged = api.get(f"/api/v1/documents/{mirror.pk}/download/")
    financial = api.get(f"/api/v1/financial-analyses/{analysis.pk}/")
    act = api.get(f"/api/v1/generated-contracts/{contract.pk}/")
    assert [r.status_code for r in (case, ged, financial, act)] == [200] * 4
    case_piece, = case.data["documents"]
    assert case_piece["id"] == str(piece.pk)
    check_download(api, case_piece["file"], piece.file, b"verification", settings)
    check_download(api, ged.data["url"], mirror.file, b"verification", settings)
    check_download(api, financial.data["documents"][0]["file"], justification.file, b"bilan", settings)
    check_download(api, act.data["signed_file"], contract.signed_file, b"signature", settings)
    assert api.get(f"/api/v1/documents/{archive.pk}/download/").status_code == 404
    api.credentials(HTTP_X_TENANT_ID=str(tenant_b.pk))
    assert api.get(f"/api/v1/documents/{mirror.pk}/download/").status_code == 404
    assert api.get(f"/api/v1/generated-contracts/{contract.pk}/").status_code == 404
    run_migration(dossier, apply=True)
    piece.refresh_from_db()
    assert piece.file.name == expected_piece


@pytest.mark.parametrize("stale", [False, True], ids=["visa-courant", "preuve-modifiee"])
def test_migration_preserves_only_current_setup_then_disburses(dossier, stale):
    from apps.credits.setup_authorization import review_is_current, authorization_failures
    from apps.credits.models import Loan
    from tests.setup_helpers import configure_local_cbs, prepare_setup

    dossier.status = "APPROVED"
    dossier.amount_approved = dossier.amount_requested
    dossier.save(update_fields=["status", "amount_approved"])
    connector = configure_local_cbs(dossier)
    connector.mapping_rules["disbursement"]["execution_mode"] = "LOCAL"
    connector.save(update_fields=["mapping_rules"])
    key = default_storage.save(f"historique/{dossier.pk}/preuve.pdf", ContentFile(b"preuve signee"))
    piece = CreditDocument.objects.create(tenant=dossier.tenant, application=dossier, file=key, label="Original")
    executor = prepare_setup(dossier)
    original_visa = dossier.setup_authorization.copy()
    assert review_is_current(dossier) and not authorization_failures(dossier)
    if stale:
        CreditDocument.objects.filter(pk=piece.pk).update(label="Nouvelle affectation")
    with tenant_context(None):
        run_migration(dossier, apply=True)
        replay = run_migration(dossier, apply=True)
    assert (f"Contrôle final à renouveler : {dossier.reference}" in replay) == stale
    dossier.refresh_from_db()
    piece.refresh_from_db()
    assert piece.file.name != key and read_bytes(piece.file.name) == b"preuve signee"
    assert review_is_current(dossier) == (not stale)
    assert bool(authorization_failures(dossier)) == stale
    old_hash = original_visa.pop("evidence_fingerprint")
    visa = dossier.setup_authorization.copy()
    assert (visa.pop("evidence_fingerprint") == old_hash) == stale
    assert original_visa == visa
    api = APIClient()
    api.force_authenticate(executor)
    state = api.get(f"/api/v1/credit-applications/{dossier.pk}/setup-review/")
    assert state.status_code == 200 and state.data["review_evidence_changed"] == stale
    result = api.post(f"/api/v1/credit-applications/{dossier.pk}/disburse/", {}, format="json")
    assert result.status_code == (400 if stale else 200), result.content
    assert Loan.all_tenants.filter(application=dossier).exists() == (not stale)


def test_migration_refuses_unreadable_source_and_keeps_reference(dossier):
    missing = f"credits/{dossier.tenant_id}/{dossier.pk}/introuvable.pdf"
    piece = CreditDocument.objects.create(tenant=dossier.tenant, application=dossier, file=missing)
    with pytest.raises(CommandError):
        run_migration(dossier, apply=True)
    piece.refresh_from_db()
    assert piece.file.name == missing


def test_migration_preserves_independent_ged_record_after_contract_deletion(
    dossier, settings, django_capture_on_commit_callbacks,
):
    from apps.documents.models import DocumentCategory

    content = b"contrat non signe conserve en GED"
    key = default_storage.save(f"contracts/{dossier.tenant_id}/generated/{dossier.pk}/projet.pdf", ContentFile(content))
    contract = GeneratedContract.objects.create(tenant=dossier.tenant, application=dossier, template_name="Projet", file=key)
    category = DocumentCategory.objects.create(tenant=dossier.tenant, code="PROJET", label="Projet")
    doc = Document.objects.create(
        tenant=dossier.tenant, category=category, name="Exemplaire GED",
        content_type=ContentType.objects.get_for_model(dossier), object_id=dossier.pk, file=key,
        sha256=hashlib.sha256(content).hexdigest(),
    )
    run_migration(dossier, apply=True)
    contract.refresh_from_db()
    doc.refresh_from_db()
    assert contract.file.name != doc.file.name
    assert doc.file.name == f"{dossier.storage_directory}/ged/{doc.pk}/projet.pdf"
    api = APIClient()
    api.force_authenticate(User.objects.create_superuser("recette_archive_contrat"))
    api.credentials(HTTP_X_TENANT_ID=str(dossier.tenant_id))
    with django_capture_on_commit_callbacks(execute=True):
        assert api.delete(f"/api/v1/generated-contracts/{contract.pk}/").status_code == 204
    response = api.get(f"/api/v1/documents/{doc.pk}/download/")
    assert response.status_code == 200
    check_download(api, response.data["url"], doc.file, content, settings)


@pytest.mark.parametrize("reference", ["CR-2026-00987", ""])
def test_migration_freezes_directory_for_bulk_import_only_on_apply(dossier, reference):
    from apps.credits.models import CreditStorageNamespace

    # État d'un import en masse : aucun appel à CreditApplication.save().
    CreditApplication.all_tenants.filter(pk=dossier.pk).update(reference=reference, storage_directory=None)
    CreditStorageNamespace.objects.filter(tenant=dossier.tenant).delete()
    old = default_storage.save(f"credits/{dossier.tenant_id}/{dossier.pk}/justificatif.pdf", ContentFile(b"import"))
    piece = CreditDocument.objects.create(tenant=dossier.tenant, application=dossier, file=old)
    run_migration(dossier)
    dossier.refresh_from_db()
    assert dossier.storage_directory is None and dossier.reference == reference
    assert not CreditStorageNamespace.objects.filter(tenant=dossier.tenant).exists()
    piece.refresh_from_db()
    assert piece.file.name == old

    run_migration(dossier, apply=True)
    dossier.refresh_from_db()
    piece.refresh_from_db()
    assert dossier.reference == reference
    assert dossier.storage_directory.startswith(f"credits/{dossier.tenant.code}/{reference or 'dossier~'}")
    assert piece.file.name.startswith(dossier.storage_directory + "/pieces-jointes/")
    assert read_bytes(piece.file.name) == b"import"


def test_migration_checks_archived_hash_before_switching_any_case_link(dossier, tenant_b):
    source = default_storage.save(f"credits/{dossier.pk}/verifie.pdf", ContentFile(b"document initial"))
    piece = CreditDocument.objects.create(tenant=dossier.tenant, application=dossier, file=source)
    mirror = mirror_credit_document_to_ged(piece)
    Document.including_deleted.filter(pk=mirror.pk).update(sha256=hashlib.sha256(b"autre contenu").hexdigest())
    call_command("migrate_credit_files", tenant=tenant_b.code, apply=True, stdout=StringIO())
    with pytest.raises(CommandError):
        run_migration(dossier, apply=True)
    piece.refresh_from_db()
    mirror.refresh_from_db()
    assert piece.file.name == mirror.file.name == source
    assert read_bytes(source) == b"document initial"


def test_migration_does_not_replace_a_different_object(dossier):
    old = default_storage.save(f"credits/{dossier.pk}/operation.pdf", ContentFile(b"source"))
    piece = CreditDocument.objects.create(tenant=dossier.tenant, application=dossier, file=old)
    target = f"credits/{dossier.tenant.code}/{dossier.reference}/pieces-jointes/{piece.pk}/operation.pdf"
    assert default_storage.save(target, ContentFile(b"un autre original")) == target
    with pytest.raises(CommandError):
        run_migration(dossier, apply=True)
    piece.refresh_from_db()
    assert piece.file.name == old
    assert read_bytes(old) == b"source"
    assert read_bytes(target) == b"un autre original"
