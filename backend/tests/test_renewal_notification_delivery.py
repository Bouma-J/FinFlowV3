from datetime import timedelta
from unittest.mock import patch

import pytest
from django.contrib.auth.models import Permission
from django.contrib.contenttypes.models import ContentType
from django.utils import timezone

from apps.catalog.models import ChecklistItem
from apps.common.tenancy import tenant_context
from apps.documents.models import Document, DocumentCategory, DocumentRenewal
from apps.documents.tasks import notify_expiring_documents
from apps.notifications.models import NotificationLog, TenantNotificationSettings
from apps.notifications.services import notify_step_opened, notify_workflow_outcome
from apps.notifications.tasks import retry_workflow_notifications
from apps.tenants.models import Agency
from apps.workflow.models import ApprovalStep, ApprovalTask, WorkflowDefinition, WorkflowInstance
from tests.test_ged_filters import _auth, _viewer
from tests.test_step_mail_agency_scope import _app, _chef

pytestmark = pytest.mark.django_db


@pytest.mark.parametrize("disable_role", [False, True])
def test_smtp_retry_rechecks_rights_and_does_not_repeat(tenant_a, product_a, client_a, disable_role):
    with tenant_context(tenant_a.pk):
        agency = Agency.objects.create(tenant=tenant_a, code="R", name="Recette")
        chef, group = _chef(tenant_a, "chef", "chef@example.test", agency)
        app = _app(tenant_a, client_a, product_a, agency, ref="SMTP")
        definition = WorkflowDefinition.objects.create(tenant=tenant_a, code="SMTP", version=1)
        step = ApprovalStep.objects.create(tenant=tenant_a, definition=definition, required_group=group, order=1)
        instance = WorkflowInstance.objects.create(tenant=tenant_a, definition=definition,
            content_type=ContentType.objects.get_for_model(app), object_id=app.pk, status="IN_PROGRESS")
        task = ApprovalTask.objects.create(tenant=tenant_a, instance=instance, step=step)
        with patch("apps.notifications.services.send_email_for_tenant", side_effect=ConnectionRefusedError()) as mail:
            log = notify_step_opened(instance, step, task)
            notify_step_opened(instance, step, task)
            assert mail.call_count == 1
        assert log.status == "FAILED" and log.attempts == 1 and log.retry_at
        if disable_role:
            chef.groups.clear()
        NotificationLog.objects.filter(pk=log.pk).update(retry_at=timezone.now()-timedelta(seconds=1))
        with patch("apps.notifications.services.send_email_for_tenant") as mail:
            retry_workflow_notifications()
            retry_workflow_notifications()
            notify_step_opened(instance, step, task)
            assert mail.call_count == (0 if disable_role else 1)
        log.refresh_from_db()
        assert (log.attempts, log.status, log.retry_at) == (2, "SKIPPED" if disable_role else "SENT", None)
        prefs = TenantNotificationSettings.for_tenant(tenant_a)
        prefs.notify_on_rejection = prefs.notify_on_return = False
        prefs.notify_on_completion = True
        prefs.save()
        assert notify_workflow_outcome(instance, "REJECTED") is None
        assert notify_workflow_outcome(instance, "RETURNED") is None


def test_due_mandatory_document_claim_proof_and_scope(tenant_a, tenant_b, product_a, client_a):
    today = timezone.localdate()
    with tenant_context(tenant_a.pk):
        owner = _viewer(tenant_a)
        owner.user_permissions.add(Permission.objects.get(content_type__app_label="documents", codename="change_document"))
        owner.email = "agent@example.test"
        owner.save()
        agency = Agency.objects.create(tenant=tenant_a, code="R", name="Recette")
        app = _app(tenant_a, client_a, product_a, agency, ref="GED")
        ChecklistItem.objects.create(tenant=tenant_a, product=product_a, label="Autorisation", is_mandatory=True)
        category = DocumentCategory.objects.create(tenant=tenant_a, code="CREDIT", label="Pièce", tracks_expiry=False)
        common = dict(tenant=tenant_a, uploaded_by=owner, content_type=ContentType.objects.get_for_model(app),
                      object_id=app.pk, category=category, name="Autorisation", file="test.pdf")
        doc = Document.objects.create(**common, expiry_date=today+timedelta(days=4), sha256="1"*64)
        proof = Document.objects.create(**common, expiry_date=today+timedelta(days=365), sha256="2"*64)
        prefs = TenantNotificationSettings.for_tenant(tenant_a)
        prefs.document_reminder_days = 2
        prefs.save()
        assert notify_expiring_documents() == 0
        prefs.document_reminder_days = 7
        prefs.save()
        with patch("apps.notifications.services.send_email_for_tenant") as mail:
            assert notify_expiring_documents() == notify_expiring_documents() == 1
            assert mail.call_count == 1
        item = DocumentRenewal.objects.get(document=doc)
        root = "/api/v1/documents/renewals/"
        api, headers = _auth(owner, tenant_a)
        assert api.get(root, **headers).data["results"][0]["mandatory"]
        action = f"{root}{item.pk}/handle/"
        reader, read_headers = _auth(_viewer(tenant_a, username="lecture-renouvellements"), tenant_a)
        assert reader.post(action, {}, format="json", **read_headers).status_code == 403
        assert api.post(action, {}, format="json", **headers).status_code == 200
        assert api.post(action, {"replacement":proof.pk}, format="json", **headers).status_code == 400
        Document.objects.filter(pk=proof.pk).update(verification_status="VERIFIED", verified_by=owner)
        assert api.get(f"{root}{item.pk}/candidates/", **headers).data[0]["id"] == proof.pk
        assert api.post(action, {"replacement":proof.pk}, format="json", **headers).status_code == 200
        assert api.get(root, **headers).data["count"] == 0
        assert api.get(root, {"status":"completed"}, **headers).data["count"] == 1
    with tenant_context(tenant_b.pk):
        stranger, other = _auth(_viewer(tenant_b, username="autre"), tenant_b)
        assert stranger.get(root, {"status":"completed"}, **other).data["count"] == 0


def test_delegation_directory_pagination_and_decision_scope(tenant_a, product_a):
    from apps.accounts.models import Delegation, User
    agency = Agency.objects.create(tenant=tenant_a, code="S", name="Agence source")
    with tenant_context(tenant_a.pk):
        admin = User.objects.create(username="admin-recette", tenant=tenant_a, is_superuser=True)
        api, headers = _auth(admin, tenant_a)
        users = User.objects.bulk_create([User(username=f"p{i:03d}", tenant=tenant_a) for i in range(205)])
        second = api.get("/api/v1/users/", {"page":2, "page_size":200, "search":"p", "is_active":True}, **headers)
        assert second.status_code == 200, second.content
        assert str(users[-1].pk) in {str(row["id"]) for row in second.data["results"]}
        match = api.get("/api/v1/users/", {"search": "p204", "is_active":True}, **headers)
        assert match.data["count"] == 1
        product_a.currency = "EUR"
        product_a.save(update_fields=["currency"])
        grant = Delegation.objects.create(delegator=users[0], delegate=users[-1], product=product_a,
            agency=agency, max_amount=1500, approval_required=True,
            start_date=timezone.localdate(), end_date=timezone.localdate()+timedelta(days=1))
        result = api.get(f"/api/v1/delegations/{grant.pk}/", **headers)
        assert result.status_code == 200
        assert (result.data["agency_name"], result.data["product_label"], result.data["limit_currency"]) == (
            agency.name, product_a.label, "EUR")
        assert api.post(f"/api/v1/delegations/{grant.pk}/approve/", **headers).status_code == 200


@pytest.mark.parametrize(("failure", "expected_attempts"), [
    (ConnectionRefusedError(), 3), (TimeoutError("remise incertaine"), 1),
])
def test_smtp_bounded_retries_and_uncertain_delivery(tenant_a, failure, expected_attempts):
    from apps.notifications.services import _send_email
    with tenant_context(tenant_a.pk), patch("apps.notifications.services.send_email_for_tenant",
                                            side_effect=failure) as sender:
        for _ in range(5):
            log = _send_email(tenant=tenant_a, prefs=TenantNotificationSettings.for_tenant(tenant_a),
                              kind="STEP", subject="Recette", recipients=["validateur@example.test"],
                              text_body="Rappel", html_body="<p>Rappel</p>", event_key="step:recette")
            if log.retry_at:
                NotificationLog.objects.filter(pk=log.pk).update(retry_at=timezone.now()-timedelta(seconds=1))
        assert sender.call_count == expected_attempts
        assert log.attempts == expected_attempts and log.status == "FAILED" and log.retry_at is None
