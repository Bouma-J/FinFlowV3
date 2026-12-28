import uuid
from datetime import timedelta
from decimal import Decimal

import pytest
from django.contrib.auth.models import Permission
from django.utils import timezone

from apps.common.tenancy import tenant_context
from apps.documents.models import Document
from apps.reporting.models import LoanPerformanceObservation, PortfolioClose
from tests.setup_helpers import posting_fixture
from tests.test_restructure_writeoff_decision import _loan, _api

pytestmark = pytest.mark.django_db


def test_prepare_revise_and_approve_portfolio_close(tenant_a, product_a, client_a):
    url = "/api/v1/reporting/portfolio-closes/"
    with tenant_context(tenant_a.pk):
        loan = _loan(tenant_a, product_a, client_a, ref="ARRETE-1")
        from apps.credits.exposure_models import BorrowerGroup
        for code in ("G1", "G2"):
            BorrowerGroup.objects.create(tenant=tenant_a, name=code, code=code,
                                         reason="Lien économique déclaré").clients.add(client_a)
        preparer, proof = posting_fixture(loan)
        doc = Document.objects.get(pk=proof["evidence"])
        doc.content_type_id, doc.object_id = None, None
        doc.save(update_fields=["content_type", "object_id"])
        checker = doc.verified_by
        checker.data_scope = "TENANT"
        checker.save(update_fields=["data_scope"])
        for user in (preparer, checker):
            user.user_permissions.add(*Permission.objects.filter(codename__in=[
                "view_portfolioclose", "add_portfolioclose", "approve_portfolioclose", "view_document"]))
    api, other = _api(preparer, tenant_a), _api(checker, tenant_a)
    today = timezone.localdate()
    fields = {"currency": "XOF", "as_of": today, "previous_version": 0, "reason": "Arrêté du portefeuille",
              "ledger_reference": "GL-1", "ledger_principal": "12000", "evidence": str(doc.pk)}
    assert api.post(url, {**fields, "as_of": today-timedelta(days=1)}, format="json").status_code == 400
    missing = api.post(url, fields, format="json")
    assert missing.status_code == 201, missing.content
    assert missing.data["summary"]["missing"] == 1
    assert other.post(f"{url}{missing.data['id']}/approve/").status_code == 400
    with tenant_context(tenant_a.pk):
        LoanPerformanceObservation.objects.create(loan=loan, observed_on=today, observed_at=timezone.now(),
            source_log=uuid.uuid4(), principal_balance=12000, days_overdue=91)
    assert api.post(url, fields, format="json").status_code == 400
    fields.update(previous_version=1, reason="Réception de la situation CBS")
    second = api.post(url, fields, format="json")
    assert second.status_code == 201, second.content
    summary = second.data["summary"]
    assert summary["balanced"] and Decimal(summary["sources"]["CBS"]["par_gt_90"]) == 12000
    concentration = summary["concentrations"]
    assert concentration["largest_borrowers"][0]["share"] == "100.00"
    assert concentration["sectors"][0]["label"] == "NON_RENSEIGNE"
    assert [(r["label"], Decimal(r["principal"])) for r in concentration["economic_groups"]] == [("G1", 12000), ("G2", 12000)]
    assert Decimal(summary["observed_principal"]) == 12000
    approve_url = f"{url}{second.data['id']}/approve/"
    assert api.post(approve_url).status_code == 403
    approved = other.post(approve_url)
    assert approved.status_code == 200, approved.content
    assert approved.data["approved_by"] == checker.pk
    with tenant_context(tenant_a.pk):
        loan.performance_observations.update(principal_balance=5000)
        record = PortfolioClose.objects.get(pk=second.data["id"])
        assert Decimal(record.inventory[0]["principal"]) == 12000
        assert not PortfolioClose.objects.get(version=1).approved_at
