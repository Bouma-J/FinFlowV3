import io

import pytest
from django.contrib.auth.models import Permission
from django.utils import timezone
from django.core.files.base import ContentFile
from django.core.files.uploadedfile import SimpleUploadedFile
from openpyxl import Workbook
from rest_framework.test import APIClient

from apps.accounts.models import User
from apps.common.tenancy import tenant_context
from apps.contracts.models import ContractCategory, ContractTemplate, GeneratedContract
from apps.credits.models import CreditApplication
from apps.sureties.models import Surety, SuretyEngagement


pytestmark = pytest.mark.django_db


@pytest.fixture
def approved_file(tenant_a, product_a, client_a, tmp_path, settings):
    settings.MEDIA_ROOT = tmp_path
    with tenant_context(tenant_a.pk):
        manager = User.objects.create_user(username="gestion_contrat", tenant=tenant_a, data_scope="TENANT")
        manager.user_permissions.add(*Permission.objects.filter(codename__in=[
            "view_creditapplication", "view_generatedcontract", "add_generatedcontract",
            "change_generatedcontract", "delete_generatedcontract",
        ]))
        app = CreditApplication.objects.create(
            tenant=tenant_a, product=product_a, client=client_a, reference="ACTE-REV",
            amount_requested=50000, duration_months=4, status=CreditApplication.Status.APPROVED,
        )
        wb = Workbook()
        wb.active["A1"] = "{{ dossier_reference }}"
        stream = io.BytesIO()
        wb.save(stream)
        tpl = ContractTemplate.objects.create(
            tenant=tenant_a, name="Acte de test", category=ContractCategory.LOAN,
            engine=ContractTemplate.Engine.XLSX, file=ContentFile(stream.getvalue(), name="test.xlsx"),
        )
        api = APIClient()
        api.force_authenticate(manager)
        yield app, tpl, api


def scan():
    return SimpleUploadedFile("signe.pdf", b"%PDF-1.4 exemple", content_type="application/pdf")


def test_delayed_deposit_uses_mandate_on_actual_signature_date(approved_file):
    from datetime import timedelta
    from apps.clients.mandates import validate_mandates
    app, template, api = approved_file
    today = timezone.localdate()
    signing_day = today - timedelta(days=3)
    client = app.client
    client.client_type = "CORPORATE"
    client.signing_mandates = validate_mandates([{"name":"Mandataire", "position":"Direction",
        "mode":"INDIVIDUAL", "reference":"PV-4", "valid_from":(today-timedelta(days=30)).isoformat(),
        "valid_until":signing_day.isoformat()}], [])
    client.save(update_fields=["client_type", "signing_mandates"])
    contract = GeneratedContract.objects.create(tenant_id=app.tenant_id, application=app, template=template,
        category=ContractCategory.LOAN, file="original.xlsx", status="GENERATED",
        context_snapshot={"signataires":[{"mandat_id":client.signing_mandates[0]["id"]}]})
    GeneratedContract.objects.filter(pk=contract.pk).update(created_at=timezone.now()-timedelta(days=5))
    route = f"/api/v1/generated-contracts/{contract.pk}/upload_signed/"
    assert api.post(route, {"signed_file":scan(), "signature_date":today.isoformat()}).status_code == 400
    recorded = api.post(route, {"signed_file":scan(), "signature_date":signing_day.isoformat()})
    assert recorded.status_code == 200, recorded.data
    contract.refresh_from_db()
    assert contract.signature_date == signing_day and timezone.localdate(contract.signed_at) == today


def test_signed_version_is_archived_with_scan_and_reason(approved_file):
    app, tpl, api = approved_file
    generate = "/api/v1/generated-contracts/generate/?sync=1"
    payload = {"application": str(app.pk), "template": str(tpl.pk)}
    first = api.post(generate, payload, format="json")
    assert first.status_code == 201, first.data
    url = f"/api/v1/generated-contracts/{first.data['id']}/"
    assert api.patch(url, {"notes": "Contrôlé"}, format="json").status_code == 200
    assert api.post(url + "upload_signed/", {"signed_file": scan()}).status_code == 400
    assert api.post(url + "upload_signed/", {"signed_file": scan(), "signature_date": "2099-01-01"}).status_code == 400
    assert api.post(url + "upload_signed/", {"signed_file": scan(), "signature_date": timezone.localdate().isoformat()}).status_code == 200
    original = GeneratedContract.objects.get(pk=first.data["id"])
    original_scan = original.signed_file.name
    original_date = original.signed_at
    assert api.post(generate, payload | {"replaces": first.data["id"]}, format="json").status_code == 400
    corrected = api.post(generate, payload | {
        "replaces": first.data["id"], "revision_reason": "Rectification de la mention du témoin",
    }, format="json")
    assert corrected.status_code == 201, corrected.data
    assert corrected.json()["replaces"] == first.data["id"]
    assert corrected.data["revision_reason"] == "Rectification de la mention du témoin"
    assert corrected.data["status"] == "GENERATED"
    assert api.post(url + "upload_signed/", {"signed_file": scan(), "signature_date": timezone.localdate().isoformat()}).status_code == 400
    assert api.delete(url).status_code == 400
    original.refresh_from_db()
    assert (original.status, original.signed_file.name, original.signed_at) == ("CANCELLED", original_scan, original_date)
    history = api.get(url).data
    download = api.get(history["signed_file"])
    assert download.status_code == 200
    assert b"".join(download.streaming_content) == b"%PDF-1.4 exemple"


def test_signed_evidence_is_sealed_on_both_upload_paths(approved_file):
    app, tpl, api = approved_file
    tpl.category = ContractCategory.SURETY
    tpl.save(update_fields=["category"])
    surety = Surety.objects.create(tenant=app.tenant, name="Caution du test")
    engagement = SuretyEngagement.objects.create(tenant=app.tenant, application=app, surety=surety, amount=20000)
    prefix = f"/api/v1/surety-engagements/{engagement.pk}/"
    creation = api.post(prefix + "generate_contract/?sync=1", {"template": str(tpl.pk)}, format="json")
    assert creation.status_code == 201, creation.data
    contract_id = creation.data["id"]
    generic = f"/api/v1/generated-contracts/{contract_id}/"
    assert api.post(generic + "upload_signed/", {"signed_file": scan(), "signature_date": timezone.localdate().isoformat()}).status_code == 200
    engagement.refresh_from_db()
    assert engagement.signed_date
    assert api.post(prefix + "upload_signed/", {"contract_id": contract_id, "signed_file": scan(), "signature_date": timezone.localdate().isoformat()}).status_code == 400
    assert api.patch(generic, {"notes": "Notes ultérieures"}, format="json").status_code == 400
    revision = api.post(prefix + "generate_contract/?sync=1", {
        "template": str(tpl.pk), "replaces": contract_id, "revision_reason": "Rectification des mentions",
    }, format="json")
    assert revision.status_code == 201, revision.data
    assert api.post(prefix + "upload_signed/", {"contract_id": contract_id, "signed_file": scan(), "signature_date": timezone.localdate().isoformat()}).status_code == 400
    assert api.post(prefix + "upload_signed/", {"contract_id": revision.data["id"], "signed_file": scan(), "signature_date": timezone.localdate().isoformat()}).status_code == 200


def test_change_permission_only_supports_notes_and_signature(approved_file):
    app, tpl, api = approved_file
    recorder = User.objects.create_user(username="depot_acte", tenant=app.tenant, data_scope="TENANT")
    recorder.user_permissions.add(*Permission.objects.filter(codename__in=["view_creditapplication", "change_generatedcontract"]))
    result = api.post("/api/v1/generated-contracts/generate/?sync=1", {
        "application": str(app.pk), "template": str(tpl.pk),
    }, format="json")
    assert result.status_code == 201
    url = f"/api/v1/generated-contracts/{result.data['id']}/"
    api.force_authenticate(recorder)
    assert api.patch(url, {"status": "SIGNED"}, format="json").status_code == 400
    assert api.patch(url, {"notes": "Reçu au guichet"}, format="json").status_code == 200
    signed = api.post(url + "upload_signed/", {"signed_file": scan(), "signature_date": timezone.localdate().isoformat()})
    assert signed.status_code == 200, signed.data
    assert signed.data["status"] == "SIGNED"
    assert signed.data["file"] is None and signed.data["signed_file"] is None


def test_worker_keeps_the_previous_signed_version(approved_file):
    from apps.contracts.tasks import generate_contract_task

    app, template, api = approved_file
    user = User.objects.get(username="gestion_contrat")
    args = (str(app.pk), str(template.pk), str(user.pk), {}, str(app.tenant_id))
    first_id = generate_contract_task.run(*args)
    sign_url = f"/api/v1/generated-contracts/{first_id}/upload_signed/"
    assert api.post(sign_url, {"signed_file": scan(), "signature_date": timezone.localdate().isoformat()}).status_code == 200
    second_id = generate_contract_task.run(*args, replaces=first_id, revision_reason="Nouvelle version contrôlée")
    second = GeneratedContract.objects.get(pk=second_id)
    assert str(second.replaces_id) == first_id
    assert second.replaces.signed_file and second.replaces.status == GeneratedContract.Status.CANCELLED
    assert second.status == GeneratedContract.Status.GENERATED


def test_required_variables_block_before_queue_and_worker_rechecks(approved_file, monkeypatch):
    from apps.contracts.rendering import ContractRenderError
    from apps.contracts.tasks import generate_contract_task

    app, template, api = approved_file
    template.required_variables = ["client_cni"]
    book = Workbook()
    book.active["A1"] = "{{ client_cni }}"
    stream = io.BytesIO()
    book.save(stream)
    template.file.save("identite.xlsx", ContentFile(stream.getvalue()), save=False)
    template.save()
    app.client.national_id = ""
    app.client.save(update_fields=["national_id"])

    monkeypatch.setattr(generate_contract_task, "delay", lambda *args: pytest.fail("Un dossier incomplet a été mis en file."))
    endpoint = "/api/v1/generated-contracts/generate/"
    payload = {"application": str(app.pk), "template": str(template.pk)}
    for suffix in ("", "?sync=1"):
        result = api.post(endpoint + suffix, payload, format="json")
        assert result.status_code == 400 and "client_cni" in str(result.data)
    user = User.objects.get(username="gestion_contrat")
    with pytest.raises(ContractRenderError, match="client_cni"):
        generate_contract_task.run(str(app.pk), str(template.pk), str(user.pk), {}, str(app.tenant_id))
    assert not app.generated_contracts.exists()

    result = api.post(endpoint + "?sync=1", {**payload, "extra_values": {"client_cni": "exemple"}}, format="json")
    assert result.status_code == 400 and "extra_values" in str(result.data)
