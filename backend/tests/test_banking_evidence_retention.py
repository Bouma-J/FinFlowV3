import hashlib
from datetime import timedelta

import pytest
from django.core.files.base import ContentFile
from django.utils import timezone
from rest_framework.test import APIClient

from apps.accounts.models import User
from apps.audit.models import AuditLog
from apps.common.tenancy import tenant_context
from apps.documents.models import Document, DocumentCategory
from apps.documents.tasks import purge_soft_deleted_documents


pytestmark = pytest.mark.django_db


def test_legal_hold_and_family_retention_keep_original_readable(tenant_a, settings, tmp_path):
    settings.MEDIA_ROOT = tmp_path
    settings.GED_SOFT_DELETE_RETENTION_DAYS = 30
    registrar = User.objects.create_superuser(username="archiviste")
    api = APIClient()
    api.force_authenticate(registrar)
    api.credentials(HTTP_X_TENANT_ID=str(tenant_a.pk))
    now = timezone.now()
    content = b"Historique du reglement 01"
    with tenant_context(tenant_a.pk):
        category = DocumentCategory.objects.create(tenant=tenant_a, code="AR", label="Archivage", retention_days=90)
        held, expired, recent = [
            Document.objects.create(tenant=tenant_a, category=category, name=name,
                                    file=ContentFile(content, name=name+".pdf"), sha256=hashlib.sha256(content).hexdigest())
            for name in ("Litige", "Ancien", "Récent")]
        path = f"/api/v1/documents/{held.pk}/"
        api.force_authenticate(User.objects.create_user(username="lecteur", tenant=tenant_a))
        assert api.post(path+"preservation-hold/", {"held":True, "reason":"Litige"}, format="json").status_code == 403
        api.force_authenticate(registrar)
        assert api.post(path+"preservation-hold/", {"held":True, "reason":"Litige"}, format="json").status_code == 200
        assert api.delete(path).status_code == 400
        Document.including_deleted.filter(pk__in=[held.pk, expired.pk]).update(is_deleted=True, deleted_at=now-timedelta(days=120))
        Document.including_deleted.filter(pk=recent.pk).update(is_deleted=True, deleted_at=now-timedelta(days=45))
    assert purge_soft_deleted_documents.run() == 1
    assert not Document.including_deleted.filter(pk=expired.pk).exists()
    assert Document.including_deleted.filter(pk=recent.pk).exists()
    assert api.post(path+"restore/").status_code == 200
    with held.file.open("rb") as original:
        assert hashlib.sha256(original.read()).hexdigest() == held.sha256
    from apps.audit.tasks import purge_old_audit_logs
    settings.AUDIT_RETENTION_DAYS = 1
    AuditLog.objects.filter(tenant=tenant_a).update(timestamp=now-timedelta(days=10))
    purge_old_audit_logs.run()
    assert AuditLog.objects.filter(object_id=str(held.pk), changes__preservation="HOLD").exists()
    assert not AuditLog.objects.filter(object_id=str(expired.pk)).exists()
    assert api.post(path+"preservation-hold/", {"held":False, "reason":"Décision de clôture"}, format="json").status_code == 200
    decisions = AuditLog.objects.filter(object_id=str(held.pk), changes__has_key="preservation").order_by("timestamp")
    assert [row.changes["preservation"] for row in decisions] == ["HOLD", "RELEASE"]


def test_client_identity_is_minimized_in_new_and_historical_audit(tenant_a, client_a):
    with tenant_context(tenant_a.pk):
        client_a.first_name = "Identité confidentielle de recette"
        client_a.save(update_fields=["first_name"])
        latest = AuditLog.objects.filter(model_label="clients.Client", object_id=str(client_a.pk)).latest("timestamp")
        assert latest.changes == {"changed_fields":["first_name"]}
        assert latest.object_repr == str(client_a.pk)
        latest.object_repr = client_a.first_name
        latest.changes = {"first_name":client_a.first_name, "kyc_status":"VALIDATED"}
        assert latest.visible_changes == {"kyc_status":"VALIDATED"}
        assert latest.visible_object_repr == str(client_a.pk)
