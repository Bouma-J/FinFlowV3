"""Régressions du passage dossier → garanties/cautions → GED et après-vente."""
from datetime import date, timedelta
from decimal import Decimal

import pytest
from django.contrib.contenttypes.models import ContentType
from django.core.files.uploadedfile import SimpleUploadedFile
from rest_framework.test import APIClient

from apps.accounts.models import User
from apps.common.tenancy import tenant_context
from apps.credits.models import CreditApplication
from apps.documents.list_filters import _client_scope_q
from apps.documents.models import Document, DocumentCategory
from apps.documents.quotas import recalculate_tenant_ged_usage
from apps.guarantees.models import Guarantee
from apps.guarantees.renewal_services import renew_guarantee
from apps.sureties.models import Surety
from apps.tenants.models import Agency

pytestmark = pytest.mark.django_db


def admin_api(tenant):
    user = User.objects.create_user(username="admin-recette", tenant=tenant, is_superuser=True, data_scope="TENANT")
    api = APIClient()
    api.force_authenticate(user)
    return api, user


def test_ged_replacement_and_retention_share_one_counter(tenant_a, tmp_path, settings, django_capture_on_commit_callbacks):
    settings.MEDIA_ROOT = tmp_path
    api, _ = admin_api(tenant_a)
    category = DocumentCategory.all_tenants.create(tenant=tenant_a, code="DOS", label="Pièces")
    tenant_a.ged_quota_bytes = 16
    tenant_a.save(update_fields=["ged_quota_bytes"])

    def upload(body):
        return SimpleUploadedFile("test.pdf", body, content_type="application/pdf")

    response = api.post("/api/v1/documents/", {
        "category": str(category.pk), "name": "Pièce", "file": upload(b"%PDF-12345"),
    }, format="multipart")
    assert response.status_code == 201, response.content
    path = f"/api/v1/documents/{response.data['id']}/"
    old_file = Document.all_tenants.get(pk=response.data['id']).file
    with django_capture_on_commit_callbacks(execute=True):
        assert api.patch(path, {"file": upload(b"%PDF-1234567")}, format="multipart").status_code == 200
        assert old_file.storage.exists(old_file.name)
    assert not old_file.storage.exists(old_file.name)
    tenant_a.refresh_from_db()
    assert tenant_a.ged_used_bytes == 12
    assert api.patch(path, {"file": upload(b"%PDF-12345678901234")}, format="multipart").status_code == 400
    assert api.delete(path).status_code == 204
    assert recalculate_tenant_ged_usage(tenant_a.pk) == 12
    assert api.post(path + "restore/").status_code == 200
    assert recalculate_tenant_ged_usage(tenant_a.pk) == 12


def test_all_credit_documents_visible_in_client_filter(tenant_a, client_a, product_a):
    with tenant_context(tenant_a.pk):
        docs = [CreditApplication(tenant=tenant_a, client=client_a, product=product_a,
            reference=f"CR-{number}", amount_requested=10000, duration_months=5) for number in range(405)]
        CreditApplication.objects.bulk_create(docs)
        cat = DocumentCategory.objects.create(tenant=tenant_a, code="PI", label="Pièces")
        ct = ContentType.objects.get_for_model(CreditApplication)
        Document.objects.bulk_create([Document(tenant=tenant_a, category=cat, name="Pièce", content_type=ct, object_id=app.pk) for app in docs])
        assert Document.objects.filter(_client_scope_q(client_a.pk)).count() == len(docs)


def test_revaluation_and_renewal_preserve_value_and_owner(tenant_a, client_a, product_a):
    api, user = admin_api(tenant_a)
    with tenant_context(tenant_a.pk):
        surety = Surety.objects.create(tenant=tenant_a, name="Caution")
        first, second = [CreditApplication.objects.create(tenant=tenant_a, client=client_a,
            reference=ref, product=product_a, amount_requested=10000, duration_months=5) for ref in ("CR-A", "CR-B")]
        g = Guarantee.objects.create(tenant=tenant_a, client=client_a, application=first, reference="GAR-A",
            guarantee_type="MORTGAGE", status="ACTIVE", value_to_consider=4000, belongs_to_applicant=False, surety=surety)
        current = date.today()
        for path, day, amount in [
            (f"/api/v1/guarantees/{g.pk}/add_movement/", current, 6000),
            ("/api/v1/guarantee-movements/", current - timedelta(days=1), 3000),
        ]:
            result = api.post(path, {"movement_type": "REVALUATION", "guarantee": str(g.pk),
                              "movement_date": str(day), "value": amount}, format="json")
            assert result.status_code in (200, 201), result.content
        g.refresh_from_db()
        assert g.current_value == g.value_to_consider == Decimal(6000)
        assert g.last_valuation_date == current
        clone = renew_guarantee(source=g, application=second, user=user)
        assert clone.surety_id == surety.pk and not clone.belongs_to_applicant
        assert clone.current_value == Decimal(6000)


def test_ged_and_processes_follow_agency_list_scope(tenant_a, client_a, product_a):
    from apps.guarantees.models import GuaranteeReleaseRequest
    api, user = admin_api(tenant_a)
    with tenant_context(tenant_a.pk):
        category = DocumentCategory.objects.create(tenant=tenant_a, code="DOS", label="Pièces")
        ct = ContentType.objects.get_for_model(GuaranteeReleaseRequest)
        pairs = []
        for code in ("A1", "A2"):
            agency = Agency.objects.create(tenant=tenant_a, name=code, code=code)
            g = Guarantee.objects.create(tenant=tenant_a, client=client_a, guarantee_type="MORTGAGE", agency=agency)
            release = GuaranteeReleaseRequest.objects.create(tenant=tenant_a, guarantee=g, agency=agency, reference=code)
            doc = Document.objects.create(tenant=tenant_a, category=category, content_type=ct, object_id=release.pk, name=code)
            pairs.append((agency, release, doc))
        user.agency, user.data_scope = pairs[0][0], "AGENCY"
        user.save()
        for path, index in [("documents", 2), ("guarantee-releases", 1)]:
            response = api.get(f"/api/v1/{path}/")
            assert response.status_code == 200, response.content
            assert [r["id"] for r in response.data["results"]] == [str(pairs[0][index].pk)]
        visible_doc = pairs[0][2]
        unsupported = ContentType.objects.get_for_model(Agency)
        response = api.patch(f"/api/v1/documents/{visible_doc.pk}/", {
            "content_type": unsupported.pk, "object_id": str(user.agency_id),
        }, format="json")
        assert response.status_code == 400 and "content_type" in response.data["errors"]


def test_dation_checks_final_balance_and_requires_approval(tenant_a, client_a, monkeypatch):
    from apps.guarantees.models import DationAsset, DationRequest
    from apps.guarantees import process_services

    def outstanding(*args, **kwargs):
        return {"total_outstanding": Decimal("100"), "currency": "XOF", "raw": {}}

    monkeypatch.setattr(process_services, "assert_client_outstanding_for_dation", outstanding)
    api, user = admin_api(tenant_a)
    with tenant_context(tenant_a.pk):
        agency = Agency.objects.create(tenant=tenant_a, name="Agence", code="AG")
        client_a.agency, client_a.cbs_client_id = agency, "CLIENT-LOCAL"
        client_a.save(update_fields=["agency", "cbs_client_id"])
        draft = process_services.initiate_dation_request(client=client_a, user=user, asset_description="Bien",
            asset_value=150, as_draft=True, require_full_coverage=True)
        assert draft.agency_id == agency.pk
        with pytest.raises(process_services.ProcessError, match="approuvée"):
            process_services.complete_dation_request(draft)
        res = api.post(f"/api/v1/dation-requests/{draft.pk}/update-draft/", {"require_full_coverage": "false"})
        assert res.status_code == 200, res.content
        draft.refresh_from_db()
        assert draft.require_full_coverage is False
        draft.status, draft.require_full_coverage = DationRequest.Status.APPROVED, True
        draft.save()
        monkeypatch.setattr(process_services, "assert_client_outstanding_for_dation", lambda *a, **k:
            {"total_outstanding": Decimal("160"), "currency": "XOF", "raw": {}})
        process_services.complete_dation_request(draft)
        assert draft.status == DationRequest.Status.BLOCKED
        assert draft.cbs_total_outstanding == 160 and not draft.resulting_guarantee_id
        assert DationAsset.objects.filter(dation=draft).count() == 1


def test_unlimited_surety_keeps_exposure_and_rejects_zero(tenant_a, client_a, product_a):
    api, _ = admin_api(tenant_a)
    with tenant_context(tenant_a.pk):
        app = CreditApplication.objects.create(tenant=tenant_a, client=client_a, product=product_a,
            amount_requested=10000, duration_months=5)
        surety = Surety.objects.create(tenant=tenant_a, name="Caution")
        payload = {"application": str(app.pk), "surety": str(surety.pk), "amount": 0}
        assert api.post("/api/v1/surety-engagements/", payload, format="json").status_code == 400
        payload["amount"] = 500
        result = api.post("/api/v1/surety-engagements/", payload, format="json")
        assert result.status_code == 201, result.content
        assert surety.total_committed == Decimal(500) and surety.available_ceiling is None
        surety.is_active = False
        surety.save()
        assert api.post("/api/v1/surety-engagements/", payload, format="json").status_code == 400
