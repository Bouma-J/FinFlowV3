from datetime import timedelta
from decimal import Decimal

import pytest
from django.contrib.auth.models import Permission
from django.contrib.contenttypes.models import ContentType
from django.utils import timezone
from rest_framework.test import APIClient

from apps.accounts.models import User
from apps.collections.models import Repayment
from apps.common.tenancy import tenant_context
from apps.credits.models import CreditApplication, Installment, Loan
from apps.credits.client_credits import received_credits
from apps.documents.models import Document, DocumentCategory
from apps.reporting.models import LoanPerformanceObservation


@pytest.mark.django_db
@pytest.mark.parametrize("already_posted", [False, True], ids=["nouvel-encaissement", "encaissement-historique"])
def test_reconcile_local_receipts_and_follow_the_observed_balance(tenant_a, client_a, product_a, already_posted):
    today = timezone.localdate()
    with tenant_context(tenant_a.pk):
        app = CreditApplication.objects.create(
            tenant=tenant_a, client=client_a, product=product_a, amount_requested=10000,
            duration_months=1, risk_level=1, status="DISBURSED",
        )
        loan = Loan.objects.create(tenant=tenant_a, application=app, principal=10000, interest_rate=0,
            duration_months=1, disbursed_at=today-timedelta(days=40), first_due_date=today-timedelta(days=10),
            cbs_disbursement_status="LOCAL")
        row = Installment.objects.create(tenant=tenant_a, loan=loan, number=1, due_date=loan.first_due_date,
                                        principal_due=10000, interest_due=0, total_due=10000)
        checker = User.objects.create_user(username="controle-releve", tenant=tenant_a)
        operator = User.objects.create_user(username="caisse", tenant=tenant_a, data_scope="TENANT")
        reader = User.objects.create_user(username="lecteur-prets", tenant=tenant_a, data_scope="TENANT")
        for user in (operator, reader):
            user.user_permissions.add(Permission.objects.get(content_type__app_label="credits", codename="view_loan"))
        for label, codename in [("collections", "add_repayment"), ("documents", "view_document"),
                                ("documents", "change_document"), ("documents", "delete_document"),
                                ("credits", "view_creditapplication")]:
            operator.user_permissions.add(Permission.objects.get(content_type__app_label=label, codename=codename))
        category = DocumentCategory.objects.create(tenant=tenant_a, code="RELEVE", label="Relevé de caisse")
        doc = Document.objects.create(tenant=tenant_a, category=category, name="Relevé", file="releve.pdf",
             sha256="1"*64, content_type=ContentType.objects.get_for_model(app), object_id=app.pk,
             verification_status="VERIFIED", verified_by=checker)
        api = APIClient()
        route = f"/api/v1/loans/{loan.pk}/local-statement/"
        payload = dict(evidence=str(doc.pk), reference="AR-1", as_of=str(today), currency=app.currency,
                       principal_balance="8000", total_balance="8000", overdue_amount="8000",
                       oldest_due=str(loan.first_due_date), movements=[
                           {"reference":"M1", "amount":"2000", "payment_date":str(today)}])
        api.force_authenticate(reader)
        assert api.post(route, payload, format="json").status_code == 403
        api.force_authenticate(operator)
        assert api.get("/api/v1/loans/?local_observation=missing").data["count"] == 1
        assert api.post(route, dict(payload, currency="EUR"), format="json").status_code == 400
        doc.verified_by = operator
        doc.save(update_fields=["verified_by"])
        assert api.post(route, payload, format="json").status_code == 400
        doc.verified_by = checker
        doc.save(update_fields=["verified_by"])
        resp = api.post(route, payload, format="json")
        assert resp.status_code == 201, resp.data
        evidence_url = f"/api/v1/documents/{doc.pk}/"
        assert api.patch(evidence_url, {"name":"Version modifiée"}, format="json").status_code == 400
        assert api.delete(evidence_url).status_code == 400
        doc.refresh_from_db()
        assert not doc.is_deleted and doc.name == "Relevé" and doc.sha256 == "1"*64
        assert api.post(route, payload, format="json").status_code == 200
        assert api.get("/api/v1/loans/?local_observation=missing").data["count"] == 0
        assert api.post(route, dict(payload, total_balance="8200"), format="json").status_code == 400
        assert api.post(route, dict(payload, reference="SOLDE", principal_balance="0", total_balance="0",
                                    overdue_amount="0", oldest_due=None, movements=[]), format="json").status_code == 400
        assert Repayment.objects.filter(loan=loan).count() == 1
        row.refresh_from_db()
        assert row.amount_paid == 2000 and loan.collection_case.overdue_amount == 8000
        assert LoanPerformanceObservation.objects.get(loan=loan).principal_balance == 8000
        reader.user_permissions.add(Permission.objects.get(content_type__app_label="collections", codename="view_repayment"))
        api.force_authenticate(User.objects.get(pk=reader.pk))
        assert api.get(route).data["results"][0]["total_balance"] == "8000.00"
        api.force_authenticate(operator)
        summary = received_credits(client=client_a, tenant_id=tenant_a.pk)
        assert Decimal(summary["credits"][0]["local_statement"]["total_balance"]) == 8000
        assert summary["credits"][0]["cbs_outstanding"] is None
        full = dict(payload, reference="AR-2", principal_balance="0",total_balance="0",overdue_amount="0",
                    oldest_due=None, movements=[*payload["movements"],{"reference":"M2","amount":"8000","payment_date":str(today)}])
        overflow = dict(full, movements=[{"reference":"M3","amount":"8100","payment_date":str(today)}])
        assert api.post(route, overflow, format="json").status_code == 400
        assert not Repayment.objects.filter(reference="M3").exists()
        if already_posted:
            Repayment.objects.create(loan=loan, tenant=tenant_a, reference="M2", payment_date=today, amount=8000)
            row.amount_paid = row.total_due
            row.status = Installment.Status.PAID
            row.save(update_fields=["amount_paid", "status"])
        assert api.post(route, full, format="json").status_code == 201
        assert api.post(route, full, format="json").status_code == 200
        loan.refresh_from_db()
        row.refresh_from_db()
        assert loan.status == "CLOSED" and row.amount_paid == Decimal("10000")
        assert loan.performance_observations.order_by("-observed_at").first().first_payment_late is True
        assert Repayment.objects.filter(loan=loan, statement_posting__isnull=False).count() == 2
        app.status = "CBS_REVIEW"
        app.save(update_fields=["status"])
        summary = received_credits(client=client_a, tenant_id=tenant_a.pk)
        assert summary["received_count"] == 0 and summary["awaiting_reconciliation_count"] == 1
