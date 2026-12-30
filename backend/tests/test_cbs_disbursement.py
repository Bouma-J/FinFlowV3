"""Décaissement crédit via Perfect POST …/crd/simple."""
from decimal import Decimal
from json import dumps
from unittest.mock import Mock, patch

import pytest
from django.test import override_settings
from requests import Response
from rest_framework.test import APIClient, APIRequestFactory

from apps.accounts.models import User
from apps.accounts.services import ensure_filiale_admin_role
from apps.audit.models import AuditLog
from apps.catalog.defaults import ensure_catalog_defaults
from apps.common.tenancy import tenant_context
from apps.corebanking.callback_views import CreditDisbursementCallbackView
from apps.corebanking.disbursement import (
    build_credit_disbursement_payload,
    submit_credit_to_cbs,
)
from apps.corebanking.models import CoreBankingConnector, IntegrationLog
from apps.corebanking.services import CoreBankingError
from apps.credits.models import CreditApplication, Installment, Loan
from apps.credits.services import WorkflowError, disburse_application
from apps.tenants.models import Agency
from tests.setup_helpers import configure_verified_cbs, prepare_setup

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def block_external_http(monkeypatch):
    def unexpected_call(*args, **kwargs):
        raise AssertionError("La recette du décaissement ne doit pas contacter de CBS distant.")

    monkeypatch.setattr("requests.sessions.Session.request", unexpected_call)


@pytest.fixture
def agency_a(tenant_a):
    with tenant_context(tenant_a.id):
        return Agency.objects.create(
            tenant=tenant_a,
            code="AG01",
            name="Agence 01",
            cbs_point_of_service_id="PS01",
        )


@pytest.fixture
def cbs_connector(tenant_a):
    ensure_catalog_defaults(tenant_a)
    with tenant_context(tenant_a.id):
        return CoreBankingConnector.objects.create(
            tenant=tenant_a,
            name="CBS Disburse Test",
            protocol=CoreBankingConnector.Protocol.REST,
            base_url="https://cbs.test.local/api",
            mapping_rules={
                "force_simulate": True,
                "disbursement": {
                    "mode": "LOCAL",
                    "callback_secret": "test-callback-secret",
                    "defaults": {
                        "idPointService": "PS01",
                        "idGestionnaire": "GEST01",
                        "idProduitRemb": "COMPTE-COURANT",
                    },
                },
                "simulate": {},
            },
            is_active=True,
        )


@pytest.fixture
def officer(tenant_a, agency_a):
    return User.objects.create(
        username="officer_cbs",
        tenant=tenant_a,
        agency=agency_a,
        cbs_id="GEST-OFFICER",
        employee_id="EMP-1",
    )


@pytest.fixture
def approved_app(tenant_a, product_a, client_a, agency_a, officer):
    with tenant_context(tenant_a.id):
        product_a.cbs_product_code = "CRED-CONSO"
        product_a.cbs_repayment_product_code = ""
        product_a.save(
            update_fields=["cbs_product_code", "cbs_repayment_product_code"]
        )
        client_a.cbs_client_id = "A0012345"
        client_a.save(update_fields=["cbs_client_id"])
        return CreditApplication.objects.create(
            tenant=tenant_a,
            reference="EXT-CRD-001",
            client=client_a,
            product=product_a,
            agency=agency_a,
            amount_requested=Decimal("500000"),
            amount_approved=Decimal("500000"),
            interest_rate=Decimal("7"),
            fees_rate=Decimal("1.5"),
            duration_months=12,
            periodicity="MONTHLY",
            repayment_mechanism="DEGRESSIVE",
            purpose_type="CONSUMPTION",
            currency="XOF",
            status=CreditApplication.Status.APPROVED,
            created_by=officer,
            submitted_by=officer,
        )


def test_build_payload_uses_catalog_and_user_cbs(approved_app, cbs_connector):
    with tenant_context(approved_app.tenant_id):
        with override_settings(PUBLIC_API_BASE_URL="https://finflow.test"):
            payload = build_credit_disbursement_payload(
                approved_app, connector=cbs_connector
            )
    assert payload["externalId"] == "EXT-CRD-001"
    assert payload["codeAdherent"] == "A0012345"
    assert payload["idPointService"] == "PS01"
    assert payload["idPeriodicite"] == "MENSUEL"
    assert payload["taux"] == 7.0
    assert payload["nombreEcheance"] == 12
    assert payload["idObjetFinancement"] == "CONSOMMATION"
    assert payload["idGestionnaire"] == "GEST-OFFICER"
    assert payload["idProduitCrd"] == "CRED-CONSO"
    assert payload["idProduitRemb"] == "COMPTE-COURANT"
    assert payload["montantDemande"] == 500000.0
    assert payload["codeDevise"] == "XOF"
    assert payload["callbackUrl"].endswith(
        f"/api/v1/cbs/callbacks/crd/{approved_app.pk}/"
    )


def test_build_payload_prefers_financing_object_cbs_id(
    approved_app, cbs_connector,
):
    from apps.catalog.models import FinancingObject

    with tenant_context(approved_app.tenant_id):
        FinancingObject.objects.create(
            code="CONSO",
            label="Crédit conso",
            cbs_code="30",
            purpose_type="CONSUMPTION",
            is_active=True,
        )
        payload = build_credit_disbursement_payload(
            approved_app, connector=cbs_connector
        )
    assert payload["idObjetFinancement"] == "30"



def test_submit_credit_local_success(approved_app, cbs_connector):
    with tenant_context(approved_app.tenant_id):
        result = submit_credit_to_cbs(approved_app, connector=cbs_connector)
    assert result["mode"] == "LOCAL"
    assert result["num_contrat"].startswith("CONTRAT-SIM-")
    assert result["num_demande"]
    assert IntegrationLog.all_tenants.filter(
        operation="SUBMIT_CREDIT", status=IntegrationLog.Status.SUCCESS
    ).exists()


def test_submit_credit_local_idempotent(approved_app, cbs_connector):
    with tenant_context(approved_app.tenant_id):
        first = submit_credit_to_cbs(approved_app, connector=cbs_connector)
        second = submit_credit_to_cbs(approved_app, connector=cbs_connector)
    assert first["log_id"] == second["log_id"]
    assert (
        IntegrationLog.all_tenants.filter(operation="SUBMIT_CREDIT").count()
        == 1
    )


def test_submit_credit_simulated_failure(approved_app, cbs_connector):
    cbs_connector.mapping_rules = {
        **cbs_connector.mapping_rules,
        "simulate": {"credit_submit_fail": True},
    }
    cbs_connector.save(update_fields=["mapping_rules"])
    with tenant_context(approved_app.tenant_id):
        with pytest.raises(CoreBankingError, match="Limite de crédit"):
            submit_credit_to_cbs(approved_app, connector=cbs_connector)


def test_disburse_application_pushes_cbs_then_creates_loan(
    approved_app, cbs_connector,
):
    with tenant_context(approved_app.tenant_id):
        with patch(
            "apps.contracts.services.missing_required_contracts",
            return_value=[],
        ), patch(
            "apps.workflow.services.has_pending_conditions",
            return_value=False,
        ):
            executor = prepare_setup(approved_app)
            loan = disburse_application(approved_app, user=executor)

    assert loan.cbs_contract_number.startswith("CONTRAT-SIM-")
    assert loan.cbs_external_id == "EXT-CRD-001"
    assert loan.cbs_disbursement_status == "SUBMITTED"
    assert loan.core_banking_reference == loan.cbs_contract_number
    approved_app.refresh_from_db()
    assert approved_app.status == CreditApplication.Status.DISBURSED
    assert approved_app.cbs_demande_number == loan.cbs_demande_number
    assert approved_app.cbs_demande_ref == loan.cbs_demande_ref
    assert approved_app.cbs_contract_number == loan.cbs_contract_number
    assert approved_app.cbs_operation_date is not None


def test_disburse_blocks_on_cbs_error(approved_app, cbs_connector):
    cbs_connector.mapping_rules = {
        **cbs_connector.mapping_rules,
        "simulate": {"credit_submit_fail": True},
    }
    cbs_connector.save(update_fields=["mapping_rules"])
    with tenant_context(approved_app.tenant_id):
        with patch(
            "apps.contracts.services.missing_required_contracts",
            return_value=[],
        ), patch(
            "apps.workflow.services.has_pending_conditions",
            return_value=False,
        ):
            executor = prepare_setup(approved_app)
            with pytest.raises(WorkflowError, match="Limite de crédit"):
                disburse_application(approved_app, user=executor)
    assert not Loan.all_tenants.filter(application=approved_app).exists()


def test_cbs_callback_updates_loan(approved_app, cbs_connector):
    with tenant_context(approved_app.tenant_id):
        with patch(
            "apps.contracts.services.missing_required_contracts",
            return_value=[],
        ), patch(
            "apps.workflow.services.has_pending_conditions",
            return_value=False,
        ):
            executor = prepare_setup(approved_app)
            loan = disburse_application(approved_app, user=executor)

    factory = APIRequestFactory()
    request = factory.post(
        f"/api/v1/cbs/callbacks/crd/{approved_app.pk}/",
        {
            "responseCode": 200,
            "numDemande": "DEM-FINAL",
            "refDemande": "REF-FINAL",
            "numContrat": "CONTRAT-FINAL",
            "context": "DEBLOQUE",
        },
        format="json",
        HTTP_X_CBS_CALLBACK_SECRET="test-callback-secret",
    )
    response = CreditDisbursementCallbackView.as_view()(
        request, application_id=approved_app.pk
    )
    assert response.status_code == 200
    loan.refresh_from_db()
    assert loan.cbs_contract_number == "CONTRAT-FINAL"
    assert loan.cbs_demande_number == "DEM-FINAL"
    assert loan.cbs_disbursement_status == "DEBLOQUE"
    approved_app.refresh_from_db()
    assert approved_app.cbs_contract_number == "CONTRAT-FINAL"
    assert approved_app.cbs_demande_number == "DEM-FINAL"
    assert approved_app.cbs_demande_ref == "REF-FINAL"


def test_cbs_callback_rejects_missing_secret(approved_app, cbs_connector):
    factory = APIRequestFactory()
    request = factory.post(
        f"/api/v1/cbs/callbacks/crd/{approved_app.pk}/",
        {"context": "HACK", "numContrat": "X"},
        format="json",
    )
    response = CreditDisbursementCallbackView.as_view()(
        request, application_id=approved_app.pk
    )
    assert response.status_code == 400
    assert "secret" in response.data["detail"].lower()


def test_cbs_callback_rejects_when_secret_not_configured(approved_app, cbs_connector):
    cbs_connector.mapping_rules = {
        **cbs_connector.mapping_rules,
        "disbursement": {
            **cbs_connector.mapping_rules.get("disbursement", {}),
            "callback_secret": "",
        },
    }
    cbs_connector.save(update_fields=["mapping_rules"])
    factory = APIRequestFactory()
    request = factory.post(
        f"/api/v1/cbs/callbacks/crd/{approved_app.pk}/",
        {"context": "HACK"},
        format="json",
        HTTP_X_CBS_CALLBACK_SECRET="anything",
    )
    response = CreditDisbursementCallbackView.as_view()(
        request, application_id=approved_app.pk
    )
    assert response.status_code == 400
    assert "callback_secret" in response.data["detail"].lower()


def authenticated(user):
    api = APIClient()
    api.force_authenticate(user)
    return api


@pytest.fixture
def connector_admin(tenant_a):
    user = User.objects.create_user(username="admin-mise-en-place", tenant=tenant_a, data_scope="TENANT")
    user.groups.add(ensure_filiale_admin_role(tenant_a))
    return authenticated(user)


def change_execution_mode(api, connector, mode):
    from django.contrib.auth.models import Permission
    url = f"/api/v1/cbs-connectors/{connector.pk}/"
    proposed = api.patch(
        url,
        {"mapping_rules": {"disbursement": {"execution_mode": mode}}},
        format="json",
    )
    if proposed.status_code != 202:
        return proposed
    checker, _ = User.objects.get_or_create(username="visa-mise-en-place", tenant=connector.tenant,
                                            defaults={"data_scope":"TENANT"})
    checker.groups.add(ensure_filiale_admin_role(connector.tenant))
    checker.user_permissions.add(Permission.objects.get(codename="approve_sensitivechange"))
    decision = authenticated(checker).post(f"/api/v1/sensitive-changes/{proposed.data['id']}/decide/",
                                            {"approve":True,"reason":"Visa du canal testé"}, format="json")
    assert decision.status_code == 200, decision.data
    return api.get(url)


@override_settings(ALLOW_SIMULATED_CBS_SETUP=False)
def test_configured_local_disbursement_from_manual_client(approved_app, cbs_connector, connector_admin, monkeypatch):
    client = approved_app.client
    client.cbs_client_id = ""
    client.save(update_fields=["cbs_client_id"])
    cbs_connector.client_import_mode = "CBS"
    cbs_connector.save(update_fields=["client_import_mode"])
    call = Mock(side_effect=AssertionError("Un décaissement local ne doit pas émettre de requête CBS."))
    monkeypatch.setattr("requests.sessions.Session.request", call)
    monkeypatch.setattr("apps.corebanking.services.SimulatedAdapter.send", call)

    base = f"/api/v1/credit-applications/{approved_app.pk}/"
    historical = connector_admin.get(base + "setup-review/")
    assert historical.status_code == 200, historical.data
    assert historical.data["disbursement_mode"] == "SIMULATED" and historical.data["can_transmit"] is False
    for field in ("failures", "authorization_failures"):
        assert any("simulateur de décaissement est désactivé" in failure for failure in historical.data[field])
    configured = change_execution_mode(connector_admin, cbs_connector, "LOCAL")
    assert configured.status_code == 200, configured.data
    assert configured.data["client_import_mode"] == "CBS"
    assert connector_admin.get("/api/v1/clients/creation-options/").data["cbs_import_enabled"] is True
    executor = prepare_setup(approved_app)
    api = authenticated(executor)
    assert api.get(base + "setup-review/").data["disbursement_mode"] == "LOCAL"
    forbidden = authenticated(approved_app.created_by).post(base + "disburse/", {}, format="json")
    assert forbidden.status_code == 403
    assert not Loan.all_tenants.exists()
    stale = api.post(base + "disburse/", {"expected_mode": "CBS"}, format="json")
    assert stale.status_code == 400
    forged = api.post(base + "disburse/", {"core_banking_reference": "CBS-IMPREVU"}, format="json")
    assert forged.status_code == 400
    assert not Loan.all_tenants.exists()
    result = api.post(base + "disburse/", {"expected_mode": "LOCAL"}, format="json")
    assert result.status_code == 200, result.data
    loan = Loan.all_tenants.get(application=approved_app)
    assert loan.cbs_disbursement_status == "LOCAL"
    assert not (loan.cbs_contract_number or loan.core_banking_reference or loan.cbs_demande_number or loan.cbs_external_id)
    assert not loan.cbs_disbursement_payload
    approved_app.refresh_from_db()
    terms = approved_app.setup_authorization["local_funding_terms"]
    assert Decimal(terms["principal"]) == loan.principal
    assert Decimal(terms["fees"]) == Decimal("7500")
    assert Decimal(terms["net"]) == Decimal("492500")
    assert terms["currency"] == approved_app.currency
    assert approved_app.status == CreditApplication.Status.DISBURSED
    installments = list(Installment.all_tenants.filter(loan=loan))
    assert len(installments) == 12
    assert sum(row.principal_due for row in installments) == loan.principal == approved_app.amount_approved
    again = api.post(base + "disburse/", {}, format="json")
    assert again.status_code == 200 and again.data["id"] == str(loan.pk)
    assert AuditLog.objects.filter(object_id=str(approved_app.pk), user=executor, changes__event="SETUP_LOCAL").count() == 1
    assert not IntegrationLog.all_tenants.filter(operation="SUBMIT_CREDIT").exists()
    callback = APIClient().post(
        f"/api/v1/cbs/callbacks/crd/{approved_app.pk}/",
        {"numContrat": "REFERENCE-CBS-IMPREVUE"}, format="json", HTTP_X_CBS_CALLBACK_SECRET="test-callback-secret",
    )
    assert callback.status_code == 400
    loan.refresh_from_db()
    assert loan.cbs_disbursement_status == "LOCAL" and not loan.cbs_contract_number
    call.assert_not_called()


def bank_cash_flows(application):
    """Simulated signed bank statement for the approved operation."""
    current = CreditApplication.all_tenants.get(pk=application.pk)
    state = current.cbs_settlement
    plan = state["plan"]
    return {"montant": plan["principal"], "codeDevise": state["wire_currency"],
            "nombreEcheance": state["periods"], "dateOperation": state["start_date"],
            "montantNetVerse": state["charges"]["net"], "totalFraisPreleves": state["charges"]["fees"],
            "datas": [{"date": row["due_date"], "montantCapital": row["principal"], "montantInteret": row["interest"],
                       "montantEpargne": row.get("savings", "0"), "montantTotal": row["total"]}
                      for row in plan["schedule"]]}


@pytest.mark.parametrize("historical_mismatch", [False, True], ids=["contrat-conforme", "ancien-acte-divergent"])
def test_bullet_sends_the_term_and_books_one_payment(
    approved_app, cbs_connector, connector_admin, monkeypatch, historical_mismatch,
):
    approved_app.repayment_mechanism = "BULLET"
    approved_app.save(update_fields=["repayment_mechanism"])
    cbs_connector.auth_config = {"access_token": "jeton-test"}
    cbs_connector.save(update_fields=["auth_config"])
    configure_verified_cbs(approved_app, cbs_connector, approved_app.created_by)
    assert change_execution_mode(connector_admin, cbs_connector, "CBS").status_code == 200
    cbs_connector.refresh_from_db()
    cbs_connector.mapping_rules["disbursement"]["bullet_periods_confirmed"] = True
    cbs_connector.save(update_fields=["mapping_rules"])

    def bank_reply(*args, **kwargs):
        assert kwargs["json"]["nombreEcheance"] == approved_app.duration_months
        flows = bank_cash_flows(approved_app)
        assert len(flows["datas"]) == 1
        if historical_mismatch:
            # Reconstitue une transmission réservée avant le contrôle des actes :
            # le CBS confirme le plan conforme, mais l'ancien acte signé diffère.
            from apps.contracts.models import GeneratedContract
            GeneratedContract.all_tenants.create(
                tenant_id=approved_app.tenant_id, application=approved_app, template_name="Contrat historique",
                category="LOAN", status="SIGNED", file="historique.xlsx", signed_file="scan.pdf",
                context_snapshot={"total_interets": "0"},
            )
        reply = Response()
        reply.status_code = 200
        reply._content = dumps(dict(flows, context="DEBLOQUE", numContrat="UNIQUE")).encode()
        return reply

    monkeypatch.setattr("requests.post", bank_reply)
    executor = prepare_setup(approved_app)
    result = authenticated(executor).post(f"/api/v1/credit-applications/{approved_app.pk}/disburse/",
                                          {"expected_mode": "CBS"}, format="json")
    if historical_mismatch:
        approved_app.refresh_from_db()
        assert result.status_code == 202 and approved_app.status == "CBS_REVIEW"
        assert "Échéancier contractuel à rapprocher" in approved_app.cbs_settlement["reason"]
        assert not Loan.all_tenants.filter(application=approved_app).exists()
        return
    assert result.status_code == 200, result.data
    loan = Loan.all_tenants.get(application=approved_app)
    installment = Installment.all_tenants.get(loan=loan)
    assert loan.cbs_disbursement_status == "CONFIRMED"
    assert loan.first_due_date == installment.due_date and loan.principal == installment.principal_due


@pytest.mark.parametrize("cbs_reply", [
    {"responseCode": 200, "context": "DEBLOQUE", "numContrat": "CTR-RECETTE", "numDemande": "DEM-RECETTE"},
    {"status":"FUNDED", "numContrat":"CTR-INCOMPLET"},
    {"responseCode": 200, "numContrat": "CTR-RECETTE", "numDemande": "DEM-RECETTE"},
    {"responseCode": 200, "numDemande": "DEM-RECETTE"},
    {"responseCode": 422, "message": "Crédit refusé par le CBS"},
    {},
], ids=["fonds-confirmes", "fonds-sans-conditions", "contrat-seul", "demande-recue", "refuse", "sans-accuse"])
@override_settings(ALLOW_SIMULATED_CBS_SETUP=False)
def test_configured_cbs_disbursement_when_client_lookup_is_disabled(
    approved_app, cbs_connector, connector_admin, monkeypatch, cbs_reply,
):
    approved_app.amount_requested = approved_app.amount_approved + Decimal("100000")
    approved_app.save(update_fields=["amount_requested"])
    cbs_connector.client_import_mode = "DISABLED"
    cbs_connector.auth_config = {"access_token": "jeton-test"}
    cbs_connector.save(update_fields=["client_import_mode", "auth_config"])
    configure_verified_cbs(approved_app, cbs_connector, approved_app.created_by)
    configured = change_execution_mode(connector_admin, cbs_connector, "CBS")
    assert configured.status_code == 200, configured.data
    assert configured.data["mapping_rules"]["disbursement"]["mode"] == "LOCAL"
    assert connector_admin.get("/api/v1/clients/creation-options/").data["cbs_import_enabled"] is False
    response = Response()
    response.status_code = 200
    def bank_reply(*args, **kwargs):
        body = dict(cbs_reply)
        if body.get("context") == "DEBLOQUE":
            body.update(bank_cash_flows(approved_app))
        response._content = dumps(body).encode()
        return response
    post = Mock(side_effect=bank_reply)
    monkeypatch.setattr("requests.post", post)
    executor = prepare_setup(approved_app)
    status_before_execution = approved_app.status
    api = authenticated(executor)
    base = f"/api/v1/credit-applications/{approved_app.pk}/"
    assert api.get(base + "setup-review/").data["disbursement_mode"] == "CBS"
    result = api.post(base + "disburse/", {"expected_mode": "CBS"}, format="json")
    post.assert_called_once()
    assert post.call_args.kwargs["url"] == "https://cbs.test.local/api/gateway-perfect/crd/simple"
    assert post.call_args.kwargs["headers"]["Authorization"] == "Bearer jeton-test"
    payload = post.call_args.kwargs["json"]
    assert payload["codeAdherent"] == approved_app.client.cbs_client_id
    assert payload["montantDemande"] == approved_app.amount_approved
    approved_app.refresh_from_db()
    log = IntegrationLog.all_tenants.get(operation="SUBMIT_CREDIT", connector=cbs_connector)
    if cbs_reply.get("context") == "DEBLOQUE":
        assert result.status_code == 200, result.data
        loan = Loan.all_tenants.get(application=approved_app)
        assert loan.cbs_disbursement_status == "CONFIRMED"
        assert approved_app.status == "DISBURSED"
        assert api.post(base + "disburse/", {}, format="json").status_code == 200
        from apps.corebanking.disbursement import apply_cbs_callback
        before = list(Installment.all_tenants.filter(loan=loan).order_by("number").values_list("due_date", "total_due"))
        replacement = api.post(base + "disburse/", {"core_banking_reference": "AUTRE"}, format="json")
        assert replacement.status_code == 400
        loan.refresh_from_db()
        assert loan.core_banking_reference == "CTR-RECETTE"
        original_terms = loan.cbs_disbursement_payload
        apply_cbs_callback(approved_app.pk, {"status": "FUNDED", "numContrat": "CTR-RECETTE"},
                           secret="test-callback-secret")
        loan.refresh_from_db()
        assert loan.cbs_disbursement_payload == original_terms and original_terms["datas"]
        apply_cbs_callback(approved_app.pk, {"status": "FUNDED", "numContrat": "AUTRE",
                          "montant": "1234", "dateDerniereEcheance": "2036-10-20"}, secret="test-callback-secret")
        approved_app.refresh_from_db()
        loan.refresh_from_db()
        assert approved_app.status == loan.status == "CBS_REVIEW"
        assert approved_app.cbs_contract_number == loan.cbs_contract_number == "CTR-RECETTE"
        assert loan.principal == approved_app.amount_approved
        assert list(Installment.all_tenants.filter(loan=loan).order_by("number").values_list("due_date", "total_due")) == before
    else:
        expected = ("CBS_PENDING" if cbs_reply.get("numDemande") else
                    "CBS_DECLINED" if cbs_reply.get("responseCode") == 422 else "CBS_REVIEW")
        assert result.status_code == (409 if expected == "CBS_DECLINED" else 202), result.data
        assert approved_app.status == expected
        assert not Loan.all_tenants.exists() and not Installment.all_tenants.exists()
        assert api.post(base + "disburse/", {}, format="json").data["status"] == expected
        if cbs_reply.get("numDemande"):
            from apps.corebanking.disbursement import apply_cbs_callback
            confirmed = bool(cbs_reply.get("numContrat"))
            callback = {"numDemande": "DEM-RECETTE", "status": "FUNDED" if confirmed else "FAILED"}
            if confirmed:
                callback.update(bank_cash_flows(approved_app))
            for _ in range(2):
                apply_cbs_callback(approved_app.pk, callback, secret="test-callback-secret")
            approved_app.refresh_from_db()
            assert approved_app.status == ("DISBURSED" if confirmed else "CBS_DECLINED")
            assert Loan.all_tenants.filter(application=approved_app).count() == int(confirmed)
            assert Installment.all_tenants.exists() is confirmed
            if confirmed:
                apply_cbs_callback(approved_app.pk, {"status": "FAILED"}, secret="test-callback-secret")
                approved_app.refresh_from_db()
                assert approved_app.status == Loan.all_tenants.get(application=approved_app).status == "CBS_REVIEW"
    post.assert_called_once()


def test_channel_change_invalidates_existing_cbs_authorization(approved_app, cbs_connector, connector_admin):
    configure_verified_cbs(approved_app, cbs_connector, approved_app.created_by)
    assert change_execution_mode(connector_admin, cbs_connector, "CBS").status_code == 200
    executor = prepare_setup(approved_app)
    api = authenticated(executor)
    assert change_execution_mode(authenticated(approved_app.created_by), cbs_connector, "LOCAL").status_code == 403
    assert change_execution_mode(connector_admin, cbs_connector, "LOCAL").status_code == 200
    result = api.post(f"/api/v1/credit-applications/{approved_app.pk}/disburse/", {"expected_mode": "LOCAL"}, format="json")
    assert result.status_code == 400, result.data
    assert not Loan.all_tenants.exists() and not IntegrationLog.all_tenants.exists()


def test_explicit_local_remains_usable_without_connection_parameters(cbs_connector, connector_admin):
    cbs_connector.client_import_mode = "DISABLED"
    cbs_connector.base_url = ""
    cbs_connector.save(update_fields=["client_import_mode", "base_url"])
    local = change_execution_mode(connector_admin, cbs_connector, "LOCAL")
    assert local.status_code == 200, local.data
    for unusable_mode in ("CBS", "INCONNU"):
        rejected = change_execution_mode(connector_admin, cbs_connector, unusable_mode)
        assert rejected.status_code == 400, rejected.data
        cbs_connector.refresh_from_db()
        assert cbs_connector.mapping_rules["disbursement"]["execution_mode"] == "LOCAL"


def test_uncertain_cbs_attempt_prevents_duplicate_local_disbursement(approved_app, cbs_connector, connector_admin):
    assert change_execution_mode(connector_admin, cbs_connector, "LOCAL").status_code == 200
    executor = prepare_setup(approved_app)
    IntegrationLog.all_tenants.create(
        tenant_id=approved_app.tenant_id, connector=cbs_connector,
        operation="SUBMIT_CREDIT", direction=IntegrationLog.Direction.OUTBOUND,
        idempotency_key=f"disburse:{approved_app.pk}", status=IntegrationLog.Status.PENDING,
    )
    result = authenticated(executor).post(
        f"/api/v1/credit-applications/{approved_app.pk}/disburse/", {"expected_mode": "LOCAL"}, format="json",
    )
    assert result.status_code == 400, result.data
    assert not Loan.all_tenants.exists()


def test_connector_replaced_during_submission_stops_local_confirmation(approved_app, cbs_connector, monkeypatch):
    executor = prepare_setup(approved_app)

    def replace_route(application, *, connector):
        assert connector.pk == cbs_connector.pk
        connector.is_active = False
        connector.save(update_fields=["is_active"])
        CoreBankingConnector.all_tenants.create(tenant_id=application.tenant_id, name="Nouvelle destination", protocol="REST")
        return {"mode": "SIMULATED", "num_contrat": "TEST"}

    monkeypatch.setattr("apps.corebanking.disbursement.submit_credit_to_cbs", replace_route)
    with tenant_context(approved_app.tenant_id), pytest.raises(WorkflowError):
        disburse_application(approved_app, user=executor)
    assert not Loan.all_tenants.filter(application=approved_app).exists()


def test_bullet_confirmed_period_convention_keeps_single_maturity(approved_app, cbs_connector, connector_admin):
    from datetime import date
    from apps.credits.simulation import prepare_setup_schedule

    with tenant_context(approved_app.tenant_id):
        approved_app.repayment_mechanism = "BULLET"
        approved_app.save(update_fields=["repayment_mechanism"])
        configure_verified_cbs(approved_app, cbs_connector, approved_app.created_by)
        assert change_execution_mode(connector_admin, cbs_connector, "CBS").status_code == 200
        cbs_connector.refresh_from_db()
        with pytest.raises(CoreBankingError, match="in fine"):
            build_credit_disbursement_payload(approved_app, connector=cbs_connector)
        cbs_connector.mapping_rules["disbursement"]["bullet_periods_confirmed"] = True
        cbs_connector.save(update_fields=["mapping_rules"])
        payload = build_credit_disbursement_payload(approved_app, connector=cbs_connector)
        schedule = prepare_setup_schedule(approved_app, date(2026, 1, 1))["schedule"]
        assert payload["nombreEcheance"] == 12
        assert len(schedule) == 1 and schedule[0]["due_date"] == date(2027, 1, 2)


@pytest.mark.parametrize("engine", ["LEGACY", "CONFIGURED"])
@pytest.mark.parametrize("offset", [0, -19])
def test_past_first_payment_is_rejected_for_each_engine(approved_app, engine, offset):
    from datetime import date, timedelta
    from apps.configuration.services import resolve_context
    from apps.credits.simulation import prepare_setup_schedule

    day = date(2026, 12, 20)
    with tenant_context(approved_app.tenant_id):
        config = resolve_context(approved_app.tenant_id, {"product": str(approved_app.product_id)})
        config["simulation"]["conventions"]["engine"] = engine
        approved_app.configuration_snapshot = config
        approved_app.first_due_date = day + timedelta(days=offset)
        with pytest.raises(ValueError, match="première échéance"):
            prepare_setup_schedule(approved_app, day)


def test_uncertain_cbs_can_be_reconciled_only_with_independent_verified_evidence(
    approved_app, cbs_connector, connector_admin, monkeypatch, tmp_path, settings,
):
    from datetime import date
    from django.contrib.contenttypes.models import ContentType
    from django.core.files.uploadedfile import SimpleUploadedFile
    from apps.documents.models import Document, DocumentCategory

    settings.MEDIA_ROOT = tmp_path
    configure_verified_cbs(approved_app, cbs_connector, approved_app.created_by)
    assert change_execution_mode(connector_admin, cbs_connector, "CBS").status_code == 200
    executor = prepare_setup(approved_app)
    response = Response()
    response.status_code = 200
    response._content = b"{}"
    cbs_connector.auth_config = {"access_token": "test"}
    cbs_connector.save(update_fields=["auth_config"])
    post = Mock(return_value=response)
    monkeypatch.setattr("requests.post", post)
    base = f"/api/v1/credit-applications/{approved_app.pk}/"
    execution = authenticated(executor).post(base + "disburse/", {"expected_mode": "CBS"}, format="json")
    assert execution.data["status"] == "CBS_REVIEW"
    approved_app.refresh_from_db()
    reviewer = User.objects.get(pk=approved_app.setup_authorization["authorized_by"])
    with tenant_context(approved_app.tenant_id):
        category = DocumentCategory.objects.create(tenant=approved_app.tenant, code="RELEVE", label="Relevé bancaire")
        doc = Document.objects.create(
            tenant=approved_app.tenant, category=category, name="Mouvement bancaire",
            file=SimpleUploadedFile("mouvement.txt", b"confirmation de recette"),
            uploaded_by=approved_app.created_by,
            content_type=ContentType.objects.get_for_model(approved_app), object_id=approved_app.pk,
        )
        fields = {"funded": True, "reference": "BANQUE-1", "operation_date": date.today(),
                  "comment": "Écriture vérifiée sur le relevé.", "document": str(doc.pk)}
        assert authenticated(executor).post(base + "reconcile-cbs/", fields, format="json").status_code == 403
        api = authenticated(reviewer)
        assert api.post(base + "reconcile-cbs/", fields, format="json").status_code == 400
        doc.verification_status = "VERIFIED"
        doc.verified_by = executor
        doc.compute_hash()
        doc.save(update_fields=["sha256", "size_bytes"])
        doc.save(update_fields=["verification_status", "verified_by"])
        terms = approved_app.setup_authorization["schedule"]
        charges = approved_app.cbs_settlement["charges"]
        fields.update(principal=str(approved_app.amount_approved), currency=approved_app.currency, bank_loan_reference="PRET-CBS-001",
                      fees_charged=charges["fees"], net_received=charges["net"], schedule_verified=True,
                      first_due=terms["first"], maturity=terms["last"], payments=terms["payments"])
        for mismatch in ({"schedule_verified":False}, {"net_received":"1"}, {"fees_charged":"123.45"}, {"principal": "1"}, {"payments": 1}, {"currency": "EUR"}, {"maturity": fields["first_due"]}):
            assert api.post(base + "reconcile-cbs/", {**fields, **mismatch}, format="json").status_code == 400
            assert not Loan.objects.filter(application=approved_app).exists()
        result = api.post(base + "reconcile-cbs/", fields, format="json")
        assert result.status_code == 200, result.data
        assert result.data["status"] == "DISBURSED"
        assert Loan.objects.filter(application=approved_app, status="ACTIVE").count() == 1
        assert api.post(base + "reconcile-cbs/", fields, format="json").status_code == 400
    post.assert_called_once()


@pytest.mark.parametrize("channel", ["LOCAL", "CBS"])
def test_execution_calendar_requires_new_authorization_after_postponement(
    approved_app, cbs_connector, connector_admin, channel, monkeypatch,
):
    from datetime import date, timedelta
    from apps.credits.setup_authorization import authorize_setup, setup_state

    if channel == "CBS":
        configure_verified_cbs(approved_app, cbs_connector, approved_app.created_by)
    assert change_execution_mode(connector_admin, cbs_connector, channel).status_code == 200
    executor = prepare_setup(approved_app)
    original = approved_app.setup_authorization["schedule"]
    tomorrow = date.fromisoformat(original["start"]) + timedelta(days=1)
    monkeypatch.setattr("django.utils.timezone.localdate", lambda *args, **kwargs: tomorrow)
    with tenant_context(approved_app.tenant_id):
        displayed = setup_state(approved_app, executor)
        assert not displayed["can_transmit"] and not displayed["authorization_valid"]
        assert displayed["schedule"]["start"] == tomorrow.isoformat()
        assert displayed["schedule"]["payments"] == 12
        assert displayed["schedule"]["last"] > displayed["schedule"]["first"]
        with pytest.raises(WorkflowError, match="calendrier|échéancier"):
            disburse_application(approved_app, user=executor)
        assert not Loan.objects.exists() and not IntegrationLog.objects.filter(operation="SUBMIT_CREDIT").exists()
        reviewer = User.objects.get(pk=approved_app.setup_authorization["authorized_by"])
        with pytest.raises(WorkflowError, match="affiché"):
            authorize_setup(approved_app, reviewer, "Vérifier les nouvelles dates", schedule_token=original["token"])
        refreshed = authorize_setup(approved_app, reviewer, "Dates reportées validées", schedule_token=displayed["schedule"]["token"])
        assert refreshed.setup_authorization["schedule"] == displayed["schedule"]
        assert setup_state(refreshed, executor)["can_transmit"]


def test_rollout_quarantines_only_unconfirmed_real_loans(approved_app, cbs_connector):
    from importlib import import_module
    from django.apps import apps

    migrate = import_module("apps.credits.migrations.0057_cbs_settlement").quarantine_unconfirmed
    with tenant_context(approved_app.tenant_id):
        executor = prepare_setup(approved_app)
        loan = disburse_application(approved_app, user=executor)
        count = loan.installments.count()
        # Un crédit de simulation reste dans son environnement de recette.
        migrate(apps, None)
        loan.refresh_from_db()
        assert loan.status == Loan.Status.ACTIVE
        approved_app.refresh_from_db()
        approved_app.setup_authorization["executed_mode"] = "CBS"
        approved_app.save(update_fields=["setup_authorization"])
        loan.cbs_disbursement_status = "FAILED"
        loan.cbs_disbursement_payload = {"numDemande": "DEMANDE", "status": "FAILED"}
        loan.save(update_fields=["cbs_disbursement_status", "cbs_disbursement_payload"])
        migrate(apps, None)
        migrate(apps, None)
        approved_app.refresh_from_db()
        loan.refresh_from_db()
        assert loan.status == approved_app.status == "CBS_REVIEW"
        assert loan.installments.count() == count and count > 0


def test_wire_amount_changed_after_reservation_is_never_transmitted(approved_app, cbs_connector, connector_admin, monkeypatch):
    from apps.corebanking import disbursement

    configure_verified_cbs(approved_app, cbs_connector, approved_app.created_by)
    assert change_execution_mode(connector_admin, cbs_connector, "CBS").status_code == 200
    executor = prepare_setup(approved_app)
    submit = disbursement.submit_credit_to_cbs

    def modify_between_reservation_and_dispatch(app, *, connector):
        CreditApplication.all_tenants.filter(pk=app.pk).update(amount_approved=Decimal("400000"))
        return submit(app, connector=connector)

    monkeypatch.setattr(disbursement, "submit_credit_to_cbs", modify_between_reservation_and_dispatch)
    network = Mock(side_effect=AssertionError("Le montant réservé a changé."))
    monkeypatch.setattr("requests.post", network)
    result = authenticated(executor).post(
        f"/api/v1/credit-applications/{approved_app.pk}/disburse/", {"expected_mode": "CBS"}, format="json",
    )
    assert result.status_code == 202 and result.data["status"] == "CBS_REVIEW"
    assert not IntegrationLog.all_tenants.filter(operation="SUBMIT_CREDIT").exists()
    assert not Loan.all_tenants.filter(application=approved_app).exists()
    network.assert_not_called()
