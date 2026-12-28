"""Tests engagements de caution — type, plafond, libération, appel."""
from decimal import Decimal

import pytest
from rest_framework.exceptions import ValidationError

from apps.common.tenancy import tenant_context
from apps.credits.models import CreditApplication
from apps.sureties.models import Surety, SuretyEngagement
from apps.sureties.services import call_engagement, release_engagement

pytestmark = pytest.mark.django_db


def _app(tenant, client_obj, product, *, ref="CR-SURETY-1"):
    return CreditApplication.objects.create(
        tenant=tenant,
        client=client_obj,
        product=product,
        reference=ref,
        amount_requested=Decimal("500000"),
        duration_months=12,
        risk_level=1,
    )


def test_available_ceiling_excludes_released(tenant_a, client_a, product_a):
    with tenant_context(tenant_a.id):
        surety = Surety.objects.create(
            tenant=tenant_a,
            surety_type=Surety.SuretyType.PHYSICAL,
            first_name="Awa",
            last_name="Diallo",
            commitment_ceiling=Decimal("10000000"),
        )
        app = _app(tenant_a, client_a, product_a)
        eng = SuretyEngagement.objects.create(
            tenant=tenant_a,
            surety=surety,
            application=app,
            amount=Decimal("4000000"),
            engagement_type=SuretyEngagement.EngagementType.SOLIDAIRE,
        )
        assert surety.available_ceiling == Decimal("6000000")
        release_engagement(eng, comment="Soldé")
        assert Surety.objects.get(pk=surety.pk).available_ceiling == Decimal(
            "10000000"
        )
        assert eng.status == SuretyEngagement.Status.RELEASED


def test_transfer_checks_the_new_suretys_full_exposure(tenant_a, client_a, product_a):
    from apps.accounts.models import User
    from rest_framework.test import APIClient

    with tenant_context(tenant_a.pk):
        app = _app(tenant_a, client_a, product_a)
        original = Surety.objects.create(tenant=tenant_a, name="Alpha", commitment_ceiling=1000)
        new = Surety.objects.create(tenant=tenant_a, name="Beta", commitment_ceiling=1000)
        engagement = SuretyEngagement.objects.create(tenant=tenant_a, application=app, surety=original, amount=500)
        SuretyEngagement.objects.create(tenant=tenant_a, application=app, surety=new, amount=700)
        user = User.objects.create_user(username="agent-caution", is_superuser=True, is_group_level=True)
        api = APIClient()
        api.force_authenticate(user)
        api.credentials(HTTP_X_TENANT_ID=str(tenant_a.pk))
        url = f"/api/v1/surety-engagements/{engagement.pk}/"
        assert api.patch(url, {"surety": str(new.pk)}, format="json").status_code == 400
        assert api.patch(url, {"surety": str(new.pk), "amount": "300"}, format="json").status_code == 200
        assert new.available_ceiling == 0


def test_call_keeps_committed_exposure(tenant_a, client_a, product_a):
    with tenant_context(tenant_a.id):
        surety = Surety.objects.create(
            tenant=tenant_a,
            surety_type=Surety.SuretyType.PHYSICAL,
            first_name="Ibra",
            last_name="Ndiaye",
            commitment_ceiling=Decimal("5000000"),
        )
        app = _app(tenant_a, client_a, product_a, ref="CR-SURETY-2")
        eng = SuretyEngagement.objects.create(
            tenant=tenant_a,
            surety=surety,
            application=app,
            amount=Decimal("2000000"),
            engagement_type=SuretyEngagement.EngagementType.SIMPLE,
        )
        call_engagement(eng, comment="Impayé")
        assert eng.status == SuretyEngagement.Status.CALLED
        assert Surety.objects.get(pk=surety.pk).available_ceiling == Decimal(
            "3000000"
        )
        with pytest.raises(ValidationError):
            call_engagement(eng)


def _branch_api(tenant, user):
    from rest_framework.test import APIClient

    api = APIClient()
    api.force_authenticate(user)
    api.credentials(HTTP_X_TENANT_ID=str(tenant.pk))
    return api


def test_multicurrency_limit_submission_and_reconciliation(tenant_a, client_a, product_a):
    from apps.accounts.models import User
    from apps.credits.collateral import build_collateral_summary
    from apps.credits.dossier_pdf import _sureties
    from apps.credits.instruction_policy import assert_coverage_for_approval
    from apps.workflow.services import WorkflowError

    with tenant_context(tenant_a.pk):
        user = User.objects.create_user(username="controle-caution", is_superuser=True, is_group_level=True, data_scope="TENANT")
        api = _branch_api(tenant_a, user)
        xof = _app(tenant_a, client_a, product_a)
        eur = _app(tenant_a, client_a, product_a, ref="CAU-EUR")
        eur.currency = "EUR"
        eur.save(update_fields=["currency"])
        surety = Surety.objects.create(tenant=tenant_a, name="Caution", commitment_ceiling=1000)
        base = "/api/v1/surety-engagements/"
        payload = {"surety": str(surety.pk), "application": str(xof.pk), "amount": "600"}
        assert api.post(base, payload, format="json").status_code == 201
        change_denomination = api.patch(f"/api/v1/credit-applications/{xof.pk}/", {"currency": "EUR"}, format="json")
        assert change_denomination.status_code == 400 and "currency" in change_denomination.data["errors"]
        xof.refresh_from_db()
        assert xof.currency == "XOF"
        payload.update(application=str(eur.pk), amount="100")
        assert api.post(base, payload, format="json").status_code == 400
        path = f"/api/v1/sureties/{surety.pk}/"
        assert api.patch(path, {"ceiling_currency": "EUR"}, format="json").status_code == 400
        assert api.patch(path, {"commitment_ceiling": 500}, format="json").status_code == 400
        assert api.patch(path, {"commitment_ceiling": 0}, format="json").status_code == 200
        second = api.post(base, payload, format="json")
        assert second.status_code == 201, second.data
        surety.refresh_from_db()
        assert surety.total_committed is None and surety.available_ceiling is None
        assert {c: Decimal(v) for c, v in api.get(path).data["committed_by_currency"].items()} == {"EUR": 100, "XOF": 600}

        # Simulate legacy data where the amount exists but its currency was not established.
        Surety.objects.filter(pk=surety.pk).update(commitment_ceiling=1000, ceiling_currency="")
        assert api.post(base, payload, format="json").status_code == 400
        with pytest.raises(WorkflowError, match="devise"):
            assert_coverage_for_approval(xof)
        readout = build_collateral_summary(xof)["sureties"][0]
        assert Decimal(readout["total_committed"]) == 600 and readout["available_ceiling"] is None
        pdf = _sureties(xof, user, "XOF")[0]
        assert "100 EUR" in pdf[3] and "600 XOF" in pdf[3] and pdf[4] == "À rapprocher"
        assert api.patch(path, {"ceiling_currency": "XOF"}, format="json").status_code == 400
        release_engagement(SuretyEngagement.objects.get(pk=second.data["id"]))
        assert api.patch(path, {"ceiling_currency": "XOF"}, format="json").status_code == 200
        surety.refresh_from_db()
        assert surety.available_ceiling == 400
        assert_coverage_for_approval(xof)
        assert api.patch(path, {"additional_ceilings": '{"EUR":"120"}'}, format="multipart").status_code == 200
        added = api.post(base, payload, format="json")
        assert added.status_code == 201
        assert api.post(base, dict(payload, amount="21"), format="json").status_code == 400
        assert api.patch(path, {"additional_ceilings": {"EUR": "99"}}, format="json").status_code == 400
        assert api.patch(path, {"additional_ceilings": {}}, format="json").status_code == 400
        data = api.get(path).data
        assert {key: Decimal(value) for key, value in data["available_by_currency"].items()} == {"XOF": 400, "EUR": 20}
        assert Decimal(build_collateral_summary(eur)["sureties"][0]["available_ceiling"]) == 20
        assert _sureties(eur, user, "EUR")[0][4] == "20 EUR"
        assert_coverage_for_approval(eur)


@pytest.mark.django_db(transaction=True)
def test_two_simultaneous_engagements_observe_one_ceiling(tenant_a, client_a, product_a):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    from django.db import connection, connections
    from apps.accounts.models import User

    if not connection.features.has_select_for_update:
        pytest.skip("Deux transactions PostgreSQL sont requises.")
    with tenant_context(tenant_a.pk):
        user = User.objects.create_user(username="plafond-concurrent", is_superuser=True, is_group_level=True)
        applications = [_app(tenant_a, client_a, product_a, ref=f"REC-{i}") for i in range(2)]
        surety = Surety.objects.create(tenant=tenant_a, name="Caution", commitment_ceiling=1200,
                                       ceiling_currency="EUR", additional_ceilings={"XOF": "1000"})
        ready = Barrier(2)

        def engage(application):
            try:
                with tenant_context(tenant_a.pk):
                    api = _branch_api(tenant_a, User.objects.get(pk=user.pk))
                    ready.wait(timeout=30)
                    return api.post("/api/v1/surety-engagements/", {
                        "application": str(application.pk), "surety": str(surety.pk), "amount": 600,
                    }, format="json").status_code
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as pool:
            statuses = list(pool.map(engage, applications))
        assert sorted(statuses) == [201, 400]
        assert surety.remaining_limits(surety.committed_by_currency()) == {"XOF": 400, "EUR": 1200}
        assert surety.engagements.count() == 1


def test_historical_ceiling_currency_only_assigned_when_evidence_agrees(tenant_a, client_a, product_a):
    from importlib import import_module
    from types import SimpleNamespace
    from django.apps import apps
    from django.db import connection

    with tenant_context(tenant_a.pk):
        xof = _app(tenant_a, client_a, product_a)
        eur = _app(tenant_a, client_a, product_a, ref="HIST-EUR")
        eur.currency = "EUR"
        eur.save(update_fields=["currency"])
        known = Surety.objects.create(tenant=tenant_a, name="XOF", commitment_ceiling=400)
        ambiguous = Surety.objects.create(tenant=tenant_a, name="mixte", commitment_ceiling=400)
        for surety, application in ((known, xof), (ambiguous, xof), (ambiguous, eur)):
            SuretyEngagement.objects.create(tenant=tenant_a, surety=surety, application=application, amount=100)
        Surety.objects.update(ceiling_currency="")
        migration = import_module("apps.sureties.migrations.0013_surety_ceiling_currency")
        migration.identify_xof_ceilings(apps, SimpleNamespace(connection=connection))
        known.refresh_from_db()
        ambiguous.refresh_from_db()
        assert known.ceiling_currency == "XOF" and known.available_ceiling == 300
        assert ambiguous.ceiling_currency == "" and ambiguous.available_ceiling is None
        assert ambiguous.commitment_ceiling == 400
