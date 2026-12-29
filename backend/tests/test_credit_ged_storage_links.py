from io import StringIO

import pytest
from django.contrib.contenttypes.models import ContentType
from django.core.files.base import ContentFile
from django.core.management import call_command
from django.http import Http404
from rest_framework.test import APIClient

from apps.accounts.models import User
from apps.collections.models import CollectionAction, CollectionCase
from apps.common.storage_urls import file_download_url
from apps.common.tenancy import tenant_context
from apps.contracts.downloads import serve_development_media
from apps.contracts.models import GeneratedContract
from apps.credits.models import CreditApplication, CreditDocument, Loan
from apps.documents.models import Document, DocumentCategory
from apps.documents.quotas import delete_unused_file_after_commit, save_document_file
from apps.guarantees.models import GuaranteeReleaseRequest, GuaranteeFormalizationRequest


pytestmark = pytest.mark.django_db


def test_ged_index_control_and_repair_are_scoped_to_the_selected_branch(tenant_a, tenant_b, client_a, product_a, tmp_path, settings):
    settings.MEDIA_ROOT = tmp_path
    with tenant_context(tenant_a.pk):
        app = CreditApplication.objects.create(client=client_a, product=product_a, amount_requested=20000, duration_months=3)
        piece = CreditDocument.objects.create(application=app, file=ContentFile(b"original", name="acte.pdf"))
    call_command("reconcile_credit_documents", tenant=tenant_b.code, apply=True)
    assert not Document.including_deleted.filter(file=piece.file.name).exists()
    inventory = StringIO()
    call_command("reconcile_credit_documents", tenant=tenant_a.code, stdout=inventory)
    assert "stockage : 1." in inventory.getvalue()
    call_command("reconcile_credit_documents", tenant=tenant_a.code, apply=True)
    assert Document.including_deleted.get(file=piece.file.name).object_id == app.pk
    inventory = StringIO()
    call_command("reconcile_credit_documents", tenant=tenant_a.code, stdout=inventory)
    assert "stockage : 0." in inventory.getvalue()


def test_reattaching_ged_file_preserves_contents_version_and_quota(
    tenant_a, client_a, product_a, tmp_path, settings, django_capture_on_commit_callbacks,
):
    settings.MEDIA_ROOT = tmp_path
    with tenant_context(tenant_a.pk):
        application = CreditApplication.objects.create(
            client=client_a, product=product_a, amount_requested=20000, duration_months=3,
        )
        category = DocumentCategory.objects.create(code="RECU", label="Reçu", tenant=tenant_a)
        doc = save_document_file(Document(
            tenant=tenant_a, name="Reçu", category=category, file=ContentFile(b"recu-original", name="recu.pdf"),
        ))
        digest = doc.sha256
        old_key = doc.file.name
        api = APIClient()
        api.force_authenticate(User.objects.create_superuser(username="gestion-ged", tenant=tenant_a))
        api.credentials(HTTP_X_TENANT_ID=str(tenant_a.pk))
        with django_capture_on_commit_callbacks(execute=True):
            response = api.patch(f"/api/v1/documents/{doc.pk}/", {
                "content_type": ContentType.objects.get_for_model(application).pk,
                "object_id": str(application.pk),
            }, format="json")
        assert response.status_code == 200, response.data
        doc.refresh_from_db()
        assert doc.file.name == f"{application.storage_directory}/ged/{doc.pk}/recu.pdf"
        assert not doc.file.storage.exists(old_key)
        with doc.file.open("rb") as file:
            assert file.read() == b"recu-original"
        assert (doc.sha256, doc.version) == (digest, 1)
        tenant_a.refresh_from_db()
        assert tenant_a.ged_used_bytes == doc.size_bytes


def test_credit_linked_acts_and_collection_use_dossier_root(tenant_a, client_a, product_a):
    with tenant_context(tenant_a.pk):
        app = CreditApplication.objects.create(client=client_a, product=product_a, amount_requested=20000, duration_months=3)
    release = GuaranteeReleaseRequest(tenant=tenant_a, application=app)
    form = GuaranteeFormalizationRequest(tenant=tenant_a, application=app)
    case = CollectionCase(tenant=tenant_a, loan=Loan(tenant=tenant_a, application=app))
    action = CollectionAction(tenant=tenant_a, case=case)
    for obj, field, section in (
        (release, "acte_signed", "garanties-et-cautions/mainlevees"),
        (form, "registration_proof", "garanties-et-cautions/formalisations"),
        (action, "attachment", "recouvrement/actions"),
    ):
        path = obj._meta.get_field(field).generate_filename(obj, "piece.pdf").replace("\\", "/")
        assert path == f"{app.storage_directory}/{section}/{obj.pk}/piece.pdf"


def test_signed_contract_survives_shared_ged_cleanup_and_has_no_direct_media_route(
    tenant_a, client_a, product_a, settings, tmp_path, rf, django_capture_on_commit_callbacks,
):
    settings.MEDIA_ROOT = tmp_path
    with tenant_context(tenant_a.pk):
        app = CreditApplication.objects.create(client=client_a, product=product_a, amount_requested=20000, duration_months=3)
        contract = GeneratedContract.objects.create(tenant=tenant_a, application=app, template_name="Acte",
                                                   signed_file=ContentFile(b"signe", name="acte.pdf"))
        category = DocumentCategory.objects.create(code="ACTE", label="Acte", tenant=tenant_a)
        doc = Document.objects.create(tenant=tenant_a, name="Acte", category=category, file=contract.signed_file.name)
        if settings.STORAGE_BACKEND == "local":
            download = APIClient().get(file_download_url(doc.file))
            assert download.status_code == 200
            assert b"".join(download.streaming_content) == b"signe"
        with django_capture_on_commit_callbacks(execute=True):
            delete_unused_file_after_commit(doc.file)
            doc.delete()
        assert contract.signed_file.storage.exists(contract.signed_file.name)
        with pytest.raises(Http404):
            serve_development_media(rf.get("/media/"), contract.signed_file.name, tmp_path)


def test_removing_business_attachment_keeps_ged_original(
    tenant_a, client_a, product_a, settings, tmp_path, django_capture_on_commit_callbacks,
):
    settings.MEDIA_ROOT = tmp_path
    with tenant_context(tenant_a.pk):
        app = CreditApplication.objects.create(
            client=client_a, product=product_a, amount_requested=20000, duration_months=3,
            tax_regime="FORMAL", activity_ifu_scan=ContentFile(b"ifu", name="ifu.pdf"),
        )
        contract = GeneratedContract.objects.create(tenant=tenant_a, application=app, template_name="Acte",
                                                   file=ContentFile(b"contrat", name="acte.pdf"))
        cat = DocumentCategory.objects.create(code="HIST", label="Historique", tenant=tenant_a)
        scan = Document.objects.create(tenant=tenant_a, name="IFU", category=cat, file=app.activity_ifu_scan.name)
        acte = Document.objects.create(tenant=tenant_a, name="Acte", category=cat, file=contract.file.name)
        api = APIClient()
        api.force_authenticate(User.objects.create_superuser(username="gestion-test", tenant=tenant_a))
        api.credentials(HTTP_X_TENANT_ID=str(tenant_a.pk))
        with django_capture_on_commit_callbacks(execute=True):
            app.tax_regime = "INFORMAL"
            app.save(update_fields=["tax_regime"])
            response = api.delete(f"/api/v1/generated-contracts/{contract.pk}/")
        assert response.status_code == 204, response.data
        app.refresh_from_db()
        assert not app.activity_ifu_scan
        assert scan.file.read() == b"ifu" and acte.file.read() == b"contrat"
        if settings.STORAGE_BACKEND == "local":
            response = api.get(file_download_url(acte.file))
            assert response.status_code == 200
            assert b"".join(response.streaming_content) == b"contrat"
