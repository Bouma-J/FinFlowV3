"""Recette transversale avec rôles de filiale, sur données synthétiques."""
from datetime import date
from decimal import Decimal
from unittest.mock import patch

import pytest
from rest_framework.test import APIClient

from apps.accounts.models import User
from apps.accounts.services import (
    CHARGE_AFFAIRE_ROLE_NAME, CHEF_AGENCE_ROLE_NAME, ensure_default_role_packs,
    get_or_create_tenant_role,
)
from apps.common.tenancy import tenant_context
from apps.corebanking.services import compute_cbs_overdue
from apps.collections.services import _normalize_cbs_overdue_payload
from apps.credits.models import CreditApplication, FinancialAnalysis, Loan
from apps.tenants.models import Agency
from apps.workflow.models import ApprovalStep, ApprovalTask, WorkflowDefinition
from tests.setup_helpers import configure_local_cbs, prepare_setup


@pytest.mark.django_db
@pytest.mark.parametrize("purpose", [
    "CONSUMPTION", "WORKING_CAPITAL", "TREASURY", "STOCK", "EQUIPMENT", "REAL_ESTATE", "OTHER",
])
@pytest.mark.parametrize(("kind", "figures"), [
    ("INDIVIDUAL", {"individual_profile": "SALARIE", "salary_income": "300000"}),
    ("INDIVIDUAL", {"individual_profile": "MIXTE", "salary_income": "200000",
                    "activity_turnover": "300000", "activity_expenses": "50000"}),
    ("INDIVIDUAL", {"individual_profile": "INDEPENDANT", "activity_turnover": "300000",
                    "activity_expenses": "50000"}),
    ("CORPORATE", {"turnover": "600000", "cogs": "100000"}),
    ("PROFESSIONAL", {"members_count": 10, "collective_contributions": "300000"}),
], ids=["salarie", "mixte", "independant", "entreprise", "groupement"])
def test_kyc_to_setup(tenant_a, product_a, kind, figures, purpose):
    with tenant_context(tenant_a.pk):
        agency = Agency.objects.create(tenant=tenant_a, code="REC", name="Recette")
        ensure_default_role_packs(tenant_a)
        agent, manager = [
            User.objects.create_user(username=name, tenant=tenant_a, agency=agency, data_scope="AGENCY")
            for name in ("agent_recette", "chef_recette")
        ]
        agent.groups.add(get_or_create_tenant_role(tenant_a, CHARGE_AFFAIRE_ROLE_NAME)[0])
        deciders = get_or_create_tenant_role(tenant_a, CHEF_AGENCE_ROLE_NAME)[0]
        manager.groups.add(deciders)
        circuit = WorkflowDefinition.objects.create(tenant=tenant_a, code="REC", version=1, is_active=True)
        ApprovalStep.objects.create(tenant=tenant_a, definition=circuit, name="Décision agence",
                                    order=1, required_group=deciders, step_kind="DECISIONAL", sla_hours=24)
        api = APIClient()
        api.force_authenticate(agent)
        identity = {"last_name": "Recette"} if kind == "INDIVIDUAL" else {"company_name": "Structure Recette"}
        client = api.post("/api/v1/clients/", {"client_type": kind, **identity,
                          "agency": str(agency.pk), "kyc_status": "PENDING"}, format="json")
        assert client.status_code == 201, client.content
        client_id = client.data["id"]
        listing = api.get("/api/v1/clients/", {"search": client.data["reference"]})
        assert listing.status_code == 200, listing.content
        assert str(client_id) in {str(row["id"]) for row in listing.data["results"]}
        draft = api.post("/api/v1/credit-applications/", {
            "client": client_id, "product": str(product_a.pk), "agency": str(agency.pk),
            "amount_requested": "100000", "duration_months": 12, "purpose_type": purpose,
        }, format="json")
        assert draft.status_code == 201, draft.content
        dossier = "/api/v1/credit-applications/" + str(draft.data["id"]) + "/"
        refused = api.post(dossier + "submit/", {}, format="json")
        assert refused.status_code == 400 and "KYC" in str(refused.data), refused.content
        validated = api.patch(f"/api/v1/clients/{client_id}/", {"kyc_status": "VALIDATED"}, format="json")
        assert validated.status_code == 200 and validated.data["kyc_validated_at"], validated.content
        details = {"receivable_delay_days": "0", "stock_risks": "Ventes au comptant, stock inventorié."}
        if purpose in {"EQUIPMENT", "REAL_ESTATE"}:
            projection = FinancialAnalysis(
                application=CreditApplication.objects.get(pk=draft.data["id"]), tenant=tenant_a,
                client_type=kind, **figures,
            )
            details["opening_cash_balance"] = "0"
            from apps.credits.analytics import monthly_contract_calendar
            schedule = projection._compute_loan_schedule()
            details["cashflow"] = [
                {"month": month, "inflows": "200000", "outflows": "50000",
                 "existing_service": "0", "new_service": str(due)}
                for month, due in monthly_contract_calendar(schedule, projection._financial_schedule_origin).items()
            ]
        analysis = api.post("/api/v1/financial-analyses/", {
            "application": draft.data["id"], "is_reference": True, "recommendation": "FAVORABLE", **figures,
            "projected_monthly_inflows": "200000", "projected_monthly_outflows": "50000",
            "analysis_details": details,
            "comment": "Épreuve de recette basée sur la capacité mensuelle documentée.",
        }, format="json")
        assert analysis.status_code == 201, analysis.content
        submitted = api.post(dossier + "submit/", {}, format="json")
        assert submitted.status_code == 200, submitted.content
        task = ApprovalTask.objects.get(instance__object_id=draft.data["id"])
        api.force_authenticate(manager)
        approved = api.post(f"/api/v1/approval-tasks/{task.pk}/decide/", {
            "decision": "APPROVED", "opinion": "FAVORABLE", "comment": "Décision de recette",
        }, format="json")
        assert approved.status_code == 200, approved.content
        app = CreditApplication.objects.get(pk=draft.data["id"])
        assert app.status == "APPROVED"
        configure_local_cbs(app)
        executor = prepare_setup(app)
        api.force_authenticate(executor)
        with patch("apps.corebanking.disbursement.submit_credit_to_cbs", return_value={
            "external_id": app.reference, "num_contrat": "REC-TEST", "raw": {"responseCode": 200},
        }) as cbs:
            disbursed = api.post(dossier + "disburse/", {}, format="json")
        assert disbursed.status_code == 200, disbursed.content
        cbs.assert_called_once()
        loan = Loan.objects.get(application=app)
        assert loan.status == "ACTIVE" and loan.principal == Decimal("100000")
        assert sum(item.principal_due for item in loan.installments.all()) == loan.principal


@pytest.mark.parametrize("count", [1, 2])
def test_detail_vision(count):
    rows = [{"numeroPret": ref, "encours": balance, "impaye": 0, "nbreJrsRetard": 0}
            for ref, balance in [("P1", 350000), ("P2", 100000)][:count]]
    result = compute_cbs_overdue({"datas": rows}, loan_ref="P1")
    assert (result["outstanding"], result["overdue_amount"], result["days_overdue"]) == (350000, 0, 0)


def test_installment_impayee():
    result = compute_cbs_overdue({"datas": [{"statut": "Impayée", "montantTotal": 7500,
                                             "date": "2026-11-01"}]}, as_of=date(2026, 11, 11))
    assert (result["settled"], result["overdue_amount"], result["days_overdue"]) == (False, 7500, 10)


def test_empty_situation_cannot_confirm_settlement():
    assert not compute_cbs_overdue({"datas": []})["settled"]


def test_current_loan_is_open():
    settled, _, _ = _normalize_cbs_overdue_payload({
        "settled": False, "outstanding": 350000, "overdue_amount": 0, "days_overdue": 0,
    })
    assert not settled


@pytest.mark.django_db
@pytest.mark.parametrize("outcome", ["REJECTED", "RETURNED"])
def test_negative_decision(tenant_a, client_a, product_a, outcome):
    from django.contrib.auth.models import Group
    from apps.credits.services import submit_application
    from apps.workflow.services import process_decision, WorkflowError
    from tests.test_workflow import _ready_application

    with tenant_context(tenant_a.pk):
        role = Group.objects.create(name="Validateur recette")
        author = User.objects.create_user(username="auteur", tenant=tenant_a)
        decider = User.objects.create_user(username="decision", tenant=tenant_a)
        decider.groups.add(role)
        circuit = WorkflowDefinition.objects.create(tenant=tenant_a, code="REEXAMEN", version=1, is_active=True)
        ApprovalStep.objects.create(tenant=tenant_a, definition=circuit, order=1,
                                    name="Examen", step_kind="DECISIONAL", required_group=role, allow_return=True)
        app = _ready_application(tenant_a, client_a, product_a, reference="DEC", submitter=author)
        submit_application(app, author)
        task = ApprovalTask.objects.get(instance__object_id=app.pk)
        from apps.catalog.models import RejectReason
        reason = None
        if outcome == "REJECTED":
            reason = RejectReason.objects.create(tenant=tenant_a, code="JUSTIF", label="Justificatif insuffisant")
        process_decision(task, decider, outcome, comment="Complément de justificatif requis.", reject_reason=reason)
        app.refresh_from_db()
        assert app.status == outcome
        assert not Loan.objects.filter(application=app).exists()
        if outcome == "REJECTED":
            with pytest.raises(WorkflowError):
                submit_application(app, author)
        else:
            submit_application(app, author)
            app.refresh_from_db()
            assert app.status == "IN_APPROVAL"
            assert ApprovalTask.objects.filter(instance__object_id=app.pk, status="PENDING").count() == 1
