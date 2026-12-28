"""Recette PostgreSQL de deux décaissements sur le même dossier."""
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from unittest.mock import Mock

import pytest
from django.db import connection, connections
from django.test import override_settings
from requests import Response
from rest_framework.test import APIClient

from apps.accounts.models import User
from apps.common.tenancy import tenant_context
from apps.credits.models import CreditApplication, Installment, Loan
from apps.credits.services import disburse_application
from tests.setup_helpers import configure_verified_cbs, prepare_setup
from tests.test_cbs_disbursement import (
    agency_a, approved_app, block_external_http, cbs_connector, connector_admin, change_execution_mode, officer,
)


@pytest.mark.django_db(transaction=True)
@override_settings(ALLOW_SIMULATED_CBS_SETUP=False)
def test_parallel_requests_transmit_once_and_book_once(approved_app, cbs_connector, connector_admin, monkeypatch):
    if not connection.features.has_select_for_update:
        pytest.skip("Recette transactionnelle sur PostgreSQL.")
    cbs_connector.auth_config = {"access_token": "recette"}
    cbs_connector.save(update_fields=["auth_config"])
    configure_verified_cbs(approved_app, cbs_connector, approved_app.created_by)
    assert change_execution_mode(connector_admin, cbs_connector, "CBS").status_code == 200
    executor = prepare_setup(approved_app)
    posted, release = Event(), Event()

    def gateway(*args, **kwargs):
        posted.set()
        assert release.wait(80), "Le second appel et le callback doivent aboutir avant la réponse du CBS."
        response = Response()
        response.status_code = 200
        response._content = b'{"responseCode":200,"context":"RECU","numDemande":"REC"}'
        return response

    post = Mock(side_effect=gateway)
    monkeypatch.setattr("requests.post", post)

    def execute():
        try:
            with tenant_context(approved_app.tenant_id):
                actor = User.objects.get(pk=executor.pk)
                app = CreditApplication.objects.get(pk=approved_app.pk)
                return disburse_application(app, user=actor, expected_mode="CBS").status
        finally:
            connections.close_all()

    def confirm():
        try:
            from tests.test_cbs_disbursement import bank_cash_flows
            response = APIClient().post(
                f"/api/v1/cbs/callbacks/crd/{approved_app.pk}/",
                {"status": "FUNDED", "numDemande": "REC", "numContrat": "C-REC", **bank_cash_flows(approved_app)},
                format="json", HTTP_X_CBS_CALLBACK_SECRET="test-callback-secret",
            )
            assert response.status_code == 200, response.data
            assert response.data["status"] == "DISBURSED" and response.data["loan_id"]
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(execute)
        try:
            if not posted.wait(40):
                if first.done():
                    first.result()
                pytest.fail("La première requête n'a pas atteint la passerelle simulée.")
            assert pool.submit(execute).result(timeout=30) == "CBS_PENDING"
            pool.submit(confirm).result(timeout=30)
        finally:
            release.set()
        assert first.result(timeout=40) == "ACTIVE"
    post.assert_called_once()
    assert Loan.all_tenants.filter(application=approved_app).count() == 1
    assert Installment.all_tenants.filter(loan__application=approved_app).count() == approved_app.duration_months
