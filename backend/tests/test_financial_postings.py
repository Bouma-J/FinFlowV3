from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from decimal import Decimal
from threading import Barrier

import pytest
from django.db import close_old_connections, connection
from django.utils import timezone

from apps.collections import services
from apps.collections.models import CollectionCase, CollectionFinancialPosting, LoanRestructure, WriteOff
from apps.common.tenancy import tenant_context
from apps.credits.models import Installment, Loan
from apps.reporting.services import portfolio_kpis
from tests.setup_helpers import local_write_off_statement, loss_actors, posting_fixture
from tests.test_restructure_writeoff_decision import _api, _loan

pytestmark = pytest.mark.django_db


@pytest.mark.parametrize("with_case", [True, False])
def test_restructure_execution_and_decisions(tenant_a, client_a, product_a, with_case):
    with tenant_context(tenant_a.id):
        loan = _loan(tenant_a, product_a, client_a, ref="RESTRUCTURE")
        loan.cbs_disbursement_status = "LOCAL"
        loan.save(update_fields=["cbs_disbursement_status"])
        if with_case:
            CollectionCase.objects.create(tenant=tenant_a, loan=loan, overdue_amount=4000)
        maker, checker = loss_actors(loan)
        def propose():
            return services.propose_restructure(loan, reason="Réaménagement du prêt", new_duration_months=6, user=maker)
        with pytest.raises(ValueError, match="arrêté local du jour"):
            propose()
        statement = local_write_off_statement(loan, Decimal(9000))
        draft = propose()
        assert bool(draft.case_id) == with_case
        assert services.reject_restructure(draft, user=checker, comment="À revoir").status == LoanRestructure.Status.REJECTED
        assert services.cancel_restructure(propose(), user=maker).status == LoanRestructure.Status.CANCELLED
        draft = propose()
        assert draft.outstanding_principal == 9000
        assert draft.proposed_schedule["conventions"]["engine"] == "LEGACY"
        statement.principal_balance = 8000
        statement.save(update_fields=["principal_balance"])
        with pytest.raises(ValueError, match="changé"):
            services.approve_restructure(draft, user=checker)
        services.cancel_restructure(draft, user=maker)
        draft = services.approve_restructure(propose(), user=checker)
        accountant, data = posting_fixture(loan)
        data["amount"] = "8000.00"
        url = f"/api/v1/loan-restructures/{draft.pk}/confirm/"
        api = _api(accountant, tenant_a)
        assert api.post(url, {**data, "terms_matched": False}, format="json").status_code == 400
        assert api.post(url, {**data, "currency": "EUR"}, format="json").status_code == 400
        assert _api(maker, tenant_a).post(url, data, format="json").status_code == 403
        for _ in range(2):
            result = api.post(url, data, format="json")
            assert result.status_code == 200, result.content
            assert result.data["status"] == "CONFIRMED"
            assert len(result.data["postings"]) == 1
        loan.refresh_from_db()
        assert loan.duration_months == 6 and loan.installments.count() == 6
        assert sum(loan.installments.values_list("principal_due", flat=True)) == 8000


def test_authorization_booking_recovery_and_reporting(tenant_a, client_a, product_a):
    with tenant_context(tenant_a.id):
        loan = _loan(tenant_a, product_a, client_a, ref="PERTE")
        case = CollectionCase.objects.create(tenant=tenant_a, loan=loan, overdue_amount=12000, days_overdue=45)
        maker, checker = loss_actors(loan)
        local_write_off_statement(loan)
        loss = services.approve_write_off(services.propose_write_off(case, user=maker, reason="Défaut"), user=checker)
        assert loss.status == WriteOff.Status.AUTHORIZED
        def report():
            return portfolio_kpis(Loan.objects.filter(pk=loan.pk), Installment.objects.filter(loan=loan))
        before = report()
        assert before["outstanding"] == 12000 and before["loss_register"][0]["authorized"] == 12000
        accountant, data = posting_fixture(loan)
        api = _api(accountant, tenant_a)
        post = f"/api/v1/write-offs/{loss.pk}/confirm/"
        recover = post.replace("confirm", "recover")
        invalid = api.post(post, {**data, "value_date": timezone.localdate() - timedelta(days=1)}, format="json")
        assert invalid.status_code == 400
        assert api.post(recover, data, format="json").status_code == 400
        for _ in range(2):
            response = api.post(post, data, format="json")
            assert response.status_code == 200, response.content
            assert response.data["status"] == "BOOKED" and len(response.data["postings"]) == 1
        _, movement = posting_fixture(loan, ref="ENCAISSEMENT")
        movement["amount"] = "2000.00"
        for _ in range(2):
            assert api.post(recover, movement, format="json").status_code == 200
        assert api.post(recover, {**movement, "reference": "AUTRE", "amount": "10001"}, format="json").status_code == 400
        current = report()
        assert current["outstanding"] == 0 and current["active_loans"] == 0
        assert current["loss_register"] == [{"currency": "XOF", "authorized": 0, "booked": 12000, "historical": 0,
                                            "recovered": 2000, "waived":0, "remaining":10000}]
        from apps.reporting.closes import close_inventory, close_summary
        rows = close_inventory(tenant_a.pk, "XOF", timezone.localdate(), None)
        close = close_summary(rows, Decimal(0))
        assert close["balanced"] and Decimal(close["booked_loss"]) == 12000 and Decimal(close["post_loss_recovery"]) == 2000
        assert [p["reference"] for p in rows[0]["loss_postings"]] == [data["reference"].upper(), "ENCAISSEMENT"]
        case.refresh_from_db()
        assert case.stage == "CLOSED" and case.days_overdue == 45
        dashboard = services.agent_dashboard(user=None, tenant_id=tenant_a.pk, scope="team")
        assert dashboard["closed_cases_this_month"] == dashboard["booked_losses_this_month"] == 1
        assert dashboard["settled_this_month"] == dashboard["locally_settled_this_month"] == 0


def test_local_write_off_reconciled_against_newer_capital(tenant_a, client_a, product_a):
    with tenant_context(tenant_a.pk):
        loan = _loan(tenant_a, product_a, client_a, ref="CAPITAL-CHANGED")
        case = CollectionCase.objects.create(tenant=tenant_a, loan=loan, overdue_amount=12000)
        maker, checker = loss_actors(loan)
        statement = local_write_off_statement(loan)
        loss = services.approve_write_off(services.propose_write_off(case, user=maker, reason="Radiation"), user=checker)
        statement.pk = None
        statement.reference = "NOUVEAU-SOLDE"
        statement.principal_balance = 11000
        statement.save(force_insert=True)
        accountant, data = posting_fixture(loan)
        result = _api(accountant, tenant_a).post(f"/api/v1/write-offs/{loss.pk}/confirm/", data, format="json")
        assert result.status_code == 400 and "capital différent" in str(result.data)
        loss.refresh_from_db()
        assert loss.status == WriteOff.Status.AUTHORIZED and not loss.postings.exists()


def test_bullet_restructure_displays_only_contractual_payment(tenant_a, client_a, product_a):
    with tenant_context(tenant_a.pk):
        loan = _loan(tenant_a, product_a, client_a, ref="BULLET-RST")
        loan.application.repayment_mechanism = "BULLET"
        loan.application.save(update_fields=["repayment_mechanism"])
        local_write_off_statement(loan)
        draft = services.propose_restructure(loan, reason="Remboursement à terme", new_duration_months=6)
        assert draft.proposed_schedule["count"] == 1
        assert draft.proposed_schedule["first_due_date"] == draft.proposed_schedule["last_due_date"]
        assert str(draft.first_due_date) == draft.proposed_schedule["rows"][0]["due_date"]
        assert draft.proposed_schedule["nominal_schedule_anchor"] < str(draft.first_due_date)


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("with_case", [False, True])
def test_concurrent_restructure_is_single(tenant_a, client_a, product_a, with_case):
    if connection.vendor != "postgresql":
        pytest.skip("Le verrou du prêt exige une base PostgreSQL.")
    with tenant_context(tenant_a.id):
        loan = _loan(tenant_a, product_a, client_a, ref="COURSE")
        if with_case:
            CollectionCase.objects.create(tenant=tenant_a, loan=loan, overdue_amount=2400)
        maker, _ = loss_actors(loan)
        local_write_off_statement(loan)
    barrier = Barrier(2)
    def submit():
        close_old_connections()
        try:
            with tenant_context(tenant_a.id):
                barrier.wait(timeout=20)
                try:
                    services.propose_restructure(loan, user=maker, reason="Demande", new_duration_months=9)
                except ValueError as exc:
                    assert "déjà" in str(exc)
                    return False
                return True
        finally:
            close_old_connections()
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: submit(), range(2)))
    with tenant_context(tenant_a.id):
        assert sorted(results) == [False, True]
        assert LoanRestructure.objects.filter(loan=loan, status="PENDING").count() == 1


@pytest.mark.parametrize("operation", ["RESTRUCTURE", "LOSS"])
def test_dation_opened_after_proposal_freezes_approval_and_posting(tenant_a, product_a, client_a, operation):
    from apps.collections.financial_postings import reconcile_posting
    from apps.collections.serializers import PostingInputSerializer
    from apps.guarantees.process_services import cancel_dation_request, initiate_dation_request
    from rest_framework.exceptions import PermissionDenied

    with tenant_context(tenant_a.pk):
        loan = _loan(tenant_a, product_a, client_a, ref="PAUSE")
        case = CollectionCase.objects.create(tenant=tenant_a, loan=loan, overdue_amount=12000)
        local_write_off_statement(loan)
        maker, checker = loss_actors(loan)
        if operation == "LOSS":
            record = services.propose_write_off(case, user=maker, reason="Contentieux")
            approve = services.approve_write_off
            endpoint = "write-offs"
        else:
            record = services.propose_restructure(loan, user=maker, reason="Réaménagement", new_duration_months=6)
            approve = services.approve_restructure
            endpoint = "loan-restructures"
        def start_dation():
            return initiate_dation_request(client=client_a, application=loan.application, user=maker,
                                          asset_value=Decimal("5000"), asset_description="Terrain")
        first = start_dation()
        with pytest.raises(PermissionDenied, match=first.reference):
            approve(record, user=checker)
        record.refresh_from_db()
        assert record.status == "PENDING"
        cancel_dation_request(first, user=maker)
        record = approve(record, user=checker)
        second = start_dation()
        accountant, data = posting_fixture(loan)
        form = PostingInputSerializer(data=data)
        form.is_valid(raise_exception=True)
        with pytest.raises(PermissionDenied, match=second.reference):
            reconcile_posting(record, operation, user=accountant, data=form.validated_data)
        url = f"/api/v1/{endpoint}/{record.pk}/confirm/"
        api = _api(accountant, tenant_a)
        blocked = api.post(url, data, format="json")
        assert blocked.status_code == 403 and second.reference in str(blocked.data)
        assert not record.postings.exists()
        cancel_dation_request(second, user=maker)
        confirmed = api.post(url, data, format="json")
        assert confirmed.status_code == 200, confirmed.content
        assert confirmed.data["status"] == ("BOOKED" if operation == "LOSS" else "CONFIRMED")


def test_legacy_restructure_schedule_checked_at_approval_and_booking(tenant_a, product_a, client_a):
    with tenant_context(tenant_a.pk):
        loan = _loan(tenant_a, product_a, client_a, ref="HISTORICAL-PLAN")
        local_write_off_statement(loan)
        maker, checker = loss_actors(loan)
        record = services.propose_restructure(loan, user=maker, reason="Réaménagement", new_duration_months=6)
        rows = record.proposed_schedule["rows"]
        for row in rows:
            row.pop("institution_due")
        principal = rows[-1]["principal"]
        rows[-1]["principal"] = "-110.00"
        record.save(update_fields=["proposed_schedule"])
        with pytest.raises(ValueError, match="Échéancier de restructuration invalide"):
            services.approve_restructure(record, user=checker)
        rows[-1]["principal"] = principal
        record.save(update_fields=["proposed_schedule"])
        record = services.approve_restructure(record, user=checker)
        original = services.schedule_evidence(loan)
        record.proposed_schedule["rows"][-1]["due_date"] = rows[0]["due_date"]
        record.save(update_fields=["proposed_schedule"])
        accountant, data = posting_fixture(loan)
        response = _api(accountant, tenant_a).post(f"/api/v1/loan-restructures/{record.pk}/confirm/", data, format="json")
        assert response.status_code == 400 and "chronologie" in str(response.data)
        record.refresh_from_db()
        assert record.status == "APPROVED" and not record.postings.exists()
        assert services.schedule_evidence(loan) == original


def test_zero_interest_in_fine_restructure_only_last_installment_is_due(tenant_a, product_a, client_a):
    from apps.collections.serializers import CollectionCaseSerializer
    with tenant_context(tenant_a.pk):
        loan = _loan(tenant_a, product_a, client_a, ref="IN-FINE")
        case = CollectionCase.objects.create(tenant=tenant_a, loan=loan)
        loan.application.repayment_mechanism = "IN_FINE"
        loan.application.save(update_fields=["repayment_mechanism"])
        local_write_off_statement(loan)
        maker, checker = loss_actors(loan)
        proposal = services.propose_restructure(loan, user=maker, reason="Réaménagement", new_duration_months=3, new_rate=0)
        proposal = services.approve_restructure(proposal, user=checker)
        accountant, data = posting_fixture(loan)
        result = _api(accountant, tenant_a).post(f"/api/v1/loan-restructures/{proposal.pk}/confirm/", data, format="json")
        assert result.status_code == 200, result.content
        rows = list(loan.installments.order_by("number"))
        assert [(row.total_due, row.status) for row in rows] == [(0, "PAID"), (0, "PAID"), (loan.principal, "PENDING")]
        loan.installments.filter(total_due=0).update(status="PENDING")
        assert CollectionCaseSerializer().get_next_due_date(case) == rows[-1].due_date
