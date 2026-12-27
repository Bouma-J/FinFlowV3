import uuid

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from rest_framework.test import APIClient

from apps.accounts.models import User
from apps.common.tenancy import tenant_context
from apps.contracts.services import missing_required_contracts
from apps.credits.dossier_pdf import _documents
from apps.credits.governance import freeze_approval, verified_checklist
from apps.credits.models import CreditApplication, CreditDocument
from apps.documents.models import Document
from tests.test_contract_versions import approved_file


pytestmark = pytest.mark.django_db


def pdf(text):
    return SimpleUploadedFile("agent.pdf", b"%PDF-1.4 " + text, content_type="application/pdf")


def test_retry_create_upload_and_versioned_replacement(tenant_a, client_a, product_a, tmp_path, settings):
    settings.MEDIA_ROOT = tmp_path
    with tenant_context(tenant_a.pk):
        actor = User.objects.create_superuser(username="controleur", tenant=tenant_a)
        api = APIClient()
        api.force_authenticate(actor)
        api.credentials(HTTP_X_TENANT_ID=str(tenant_a.pk))
        payload = {"client": str(client_a.pk), "product": str(product_a.pk), "amount_requested": 40000, "duration_months": 4}
        key = str(uuid.uuid4())
        first = api.post("/api/v1/credit-applications/", payload, format="multipart", HTTP_IDEMPOTENCY_KEY=key)
        assert first.status_code == 201, first.data
        second = api.post("/api/v1/credit-applications/", payload, format="multipart", HTTP_IDEMPOTENCY_KEY=key)
        assert second.status_code == 200 and second.data["id"] == first.data["id"]
        assert CreditApplication.objects.count() == 1
        app = CreditApplication.objects.get()
        upload_key = str(uuid.uuid4())
        def upload():
            return api.post("/api/v1/credit-documents/", {"application": str(app.pk), "label": "Attestation", "file": pdf(b"initial")},
                            format="multipart", HTTP_IDEMPOTENCY_KEY=upload_key)
        attached = upload()
        assert attached.status_code == 201, attached.data
        assert upload().data["id"] == attached.data["id"] and CreditDocument.objects.count() == 1
        doc = Document.objects.get()
        Document.objects.filter(pk=doc.pk).update(verification_status="VERIFIED")
        changed = api.patch(f"/api/v1/credit-documents/{attached.data['id']}/", {"file": pdf(b"remplacement")}, format="multipart")
        assert changed.status_code == 200, changed.data
        current = Document.objects.get()
        doc.refresh_from_db()
        assert doc.is_deleted and doc.verification_status == "VERIFIED" and doc.file.read().endswith(b"initial")
        assert current.file.name == CreditDocument.objects.get().file.name
        assert current.verification_status == "PENDING" and current.version == 2
        assert current.file.read().endswith(b"remplacement")


def test_ged_only_evidence_satisfies_pdf_and_checklist(approved_file):
    from apps.catalog.models import ChecklistItem
    from apps.documents.models import DocumentCategory
    from django.contrib.contenttypes.models import ContentType
    app, _, _ = approved_file
    viewer = User.objects.create_superuser(username="vue_justificatif", tenant=app.tenant)
    category = DocumentCategory.objects.create(tenant=app.tenant, code="ATT", label="Attestation")
    ChecklistItem.objects.create(tenant=app.tenant, product=app.product, label="Attestation", is_mandatory=True)
    Document.objects.create(tenant=app.tenant, name="Reçu", category=category, file=pdf(b"preuve"),
                            verification_status="VERIFIED", content_type=ContentType.objects.get_for_model(app), object_id=app.pk)
    assert verified_checklist(app) == []
    section = _documents(app, viewer)
    assert section["has_checklist"] and section["missing"] == []
    assert section["files"][0][:2] == ("Reçu", "Vérifiée")
    reader = User.objects.create_user(username="lecture_sans_ged", tenant=app.tenant)
    restricted = _documents(app, reader)
    assert restricted["files"] == [] and "droits" in restricted["missing"][0][1]


def test_required_contract_keeps_approved_version_after_catalogue_change(approved_file):
    app, template, api = approved_file
    template.is_required = True
    template.save()
    freeze_approval(app)
    template.name = "Nouveau modèle"
    template.file = "models/inexistant.xlsx"
    template.is_active = False
    template.save()
    assert missing_required_contracts(app) == ["Acte de test"]
    response = api.post("/api/v1/generated-contracts/generate/?sync=1", {
        "application": str(app.pk), "template": str(template.pk),
    }, format="json")
    assert response.status_code == 201, response.data
    assert response.data["template_name"] == "Acte de test"
    assert missing_required_contracts(app) == []


def test_existing_agreement_baseline_preserves_its_generated_act(approved_file):
    from importlib import import_module
    from django.apps import apps
    app, template, api = approved_file
    template.is_required = True
    template.save()
    response = api.post("/api/v1/generated-contracts/generate/?sync=1", {
        "application": str(app.pk), "template": str(template.pk),
    }, format="json")
    assert response.status_code == 201
    app.generated_contracts.update(context_snapshot={})
    migration = import_module("apps.contracts.migrations.0010_approved_template_revisions")
    migration.baseline(apps, None)
    app.refresh_from_db()
    assert app.approval_snapshot["contract_baseline_at"]
    template.is_active = False
    template.save()
    assert missing_required_contracts(app) == []
    app.generated_contracts.update(status="CANCELLED")
    assert missing_required_contracts(app) == ["Acte de test"]


def test_document_verification_uses_effective_policy_and_current_file_authors(approved_file):
    from django.contrib.contenttypes.models import ContentType
    from apps.credits.models import CreditInstructionPolicy
    from apps.documents.models import DocumentCategory
    from apps.documents.verification import required_verified_documents
    app, _, api = approved_file
    depositor, editor, checker = [
        User.objects.create_superuser(username=username, tenant=app.tenant)
        for username in ("deposant", "remplacant", "verificateur")
    ]
    api.credentials(HTTP_X_TENANT_ID=str(app.tenant_id))
    category = DocumentCategory.objects.create(tenant=app.tenant, code="SALAIRE", label="Attestation")
    doc = Document.objects.create(tenant=app.tenant, name="Reçu", category=category, file=pdf(b"preuve"),
                                  uploaded_by=depositor, content_type=ContentType.objects.get_for_model(app), object_id=app.pk)
    path = f"/api/v1/documents/{doc.pk}/"
    def verify(user):
        api.force_authenticate(user)
        return api.post(path + "verify/", {"status": "VERIFIED", "comment": "Contrôle du justificatif"}, format="json")

    assert verify(depositor).status_code == 200
    policy = CreditInstructionPolicy.objects.create(tenant=app.tenant, require_independent_document_verifier=True)
    assert not required_verified_documents(Document.objects.filter(pk=doc.pk), policy).exists()
    assert verify(depositor).status_code == 400
    api.force_authenticate(editor)
    assert api.patch(path, {"file": pdf(b"nouvelle")}, format="multipart").status_code == 200
    assert verify(editor).status_code == 400
    assert verify(depositor).status_code == 400
    assert verify(checker).status_code == 200
    assert required_verified_documents(Document.objects.filter(pk=doc.pk), policy).exists()
    Document.objects.filter(pk=doc.pk).update(uploaded_by=None)
    assert verify(checker).status_code == 400
    policy.require_independent_document_verifier = False
    policy.save()
    assert verify(checker).status_code == 200


def test_historical_mirror_is_only_changed_on_explicit_reconciliation(approved_file):
    from django.contrib.contenttypes.models import ContentType
    from django.core.management import call_command
    from apps.documents.ged_bridge import credit_document_origin_key
    from apps.documents.category_seed import ensure_core_document_categories
    from apps.documents.models import DocumentCategory
    app, _, _ = approved_file
    ensure_core_document_categories(app.tenant)
    credit_doc = CreditDocument.objects.create(tenant=app.tenant, application=app, label="Test", file=pdf(b"source"))
    mirror = Document.objects.create(
        tenant=app.tenant, category=DocumentCategory.objects.get(code="CREDIT_PIECE"), name="Test",
        object_id=app.pk, content_type=ContentType.objects.get_for_model(app), file=pdf(b"ancienne version"),
        verification_status="VERIFIED", origin_key=credit_document_origin_key(credit_doc),
    )
    call_command("reconcile_credit_documents")
    assert Document.objects.get().pk == mirror.pk
    call_command("reconcile_credit_documents", apply=True)
    current = Document.objects.get()
    assert current.pk != mirror.pk and current.file.name == credit_doc.file.name and current.verification_status == "PENDING"
    mirror.refresh_from_db()
    assert mirror.is_deleted and mirror.file.read().endswith(b"ancienne version")
    call_command("reconcile_credit_documents", apply=True)
    assert Document.objects.get().pk == current.pk


def test_independent_verifier_profile_is_frozen_at_submission(approved_file):
    from django.utils import timezone
    from apps.configuration.models import ConfigurationProfile
    from apps.configuration.services import freeze_configuration
    from apps.credits.instruction_policy import get_instruction_policy
    app, _, _ = approved_file
    app.status = "DRAFT"
    app.save(update_fields=["status"])
    assert not get_instruction_policy(app.tenant_id, application=app).require_independent_document_verifier
    profile = ConfigurationProfile.all_tenants.create(
        tenant=app.tenant, code="visa-produit", name="Visa du produit", version=1, status="PUBLISHED",
        effective_from=timezone.now(),
        product=app.product, overrides={"policy": {"require_independent_document_verifier": True}},
    )
    assert get_instruction_policy(app.tenant_id, application=app).require_independent_document_verifier
    freeze_configuration(app)
    app.status = "IN_APPROVAL"
    app.save(update_fields=["configuration_snapshot", "status"])
    profile.status = "RETIRED"
    profile.save()
    assert get_instruction_policy(app.tenant_id, application=app).require_independent_document_verifier
