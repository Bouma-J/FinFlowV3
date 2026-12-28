"""Créer depuis le formulaire KYC, avec ou sans consultation CBS de la filiale."""
from json import dumps
from unittest.mock import Mock

import pytest
from django.contrib.auth.models import Group, Permission
from django.core.files.uploadedfile import SimpleUploadedFile
from requests import Response
from rest_framework.test import APIClient

from apps.accounts.models import TenantRole, User
from apps.clients.models import Client
from apps.common.tenancy import tenant_context
from apps.corebanking.models import CoreBankingConnector, IntegrationLog


pytestmark = pytest.mark.django_db
CLIENTS = "/api/v1/clients/"
CONNECTORS = "/api/v1/cbs-connectors/"
OPTIONS = CLIENTS + "creation-options/"
PREVIEW = CLIENTS + "cbs-preview/"
IMPORT = CLIENTS + "cbs-import/"
LOOKUP = {"client_type": "INDIVIDUAL", "code_adherent": "ADH-7"}
CBS_URL = "https://cbs.example.test"


def api_for(tenant, username, *permissions, administrator=False):
    user = User.objects.create_user(username=username, tenant=tenant, data_scope="TENANT")
    if administrator:
        role = TenantRole.objects.create(tenant=tenant, name="Administration " + username, group=Group.objects.create(name=username))
        role.group.permissions.add(Permission.objects.get(content_type__app_label="accounts", codename="business_tenant_admin"))
        user.groups.add(role.group)
    for permission in permissions:
        app, code = permission.split(".")
        user.user_permissions.add(Permission.objects.get(content_type__app_label=app, codename=code))
    api = APIClient()
    api.force_authenticate(user)
    return api


@pytest.fixture
def agent(tenant_a):
    return api_for(tenant_a, "agent", "clients.add_client", "clients.view_client")


@pytest.fixture
def admin(tenant_a):
    return api_for(tenant_a, "admin", "corebanking.add_corebankingconnector",
                   "corebanking.change_corebankingconnector", "corebanking.view_corebankingconnector", administrator=True)


@pytest.fixture
def checker(tenant_a):
    return api_for(tenant_a, "visa-cbs", "accounts.approve_sensitivechange", "corebanking.add_corebankingconnector",
                   "corebanking.change_corebankingconnector", "corebanking.view_corebankingconnector", administrator=True)


def decided(response, checker):
    if response.status_code != 202:
        return response
    decision = checker.post(f"/api/v1/sensitive-changes/{response.data['id']}/decide/",
                            {"approve": True, "reason": "Visa de configuration de recette"}, format="json")
    assert decision.status_code == 200, decision.data
    return decision


@pytest.fixture
def connector(admin, checker, tenant_a):
    # Décaissement local, consultation d'identité par HTTP.
    response = admin.post(CONNECTORS, {
        "name": "CBS création", "base_url": CBS_URL, "protocol": "REST",
        "client_import_mode": "CBS", "timeout_seconds": 9,
        "mapping_rules": {"disbursement": {"mode": "LOCAL"}, "endpoints": {
            "authentification": "authentification", "adh_situation": "adherents/situation",
        }},
        "auth_config": {"username": "compte_test", "password": "fictif"},
    }, format="json")
    assert response.status_code == 202, response.data
    decided(response, checker)
    connector = CoreBankingConnector.all_tenants.get(tenant=tenant_a, name="CBS création")
    url = CONNECTORS + str(connector.pk) + "/"
    result = admin.get(url)
    assert result.status_code == 200 and result.data["client_import_mode"] == "CBS"
    assert "auth_config" not in result.data
    return url


@pytest.fixture
def cbs_http(monkeypatch):
    def send(*, url, headers, timeout, verify, json=None, data=None):
        result = Response()
        assert timeout == 9 and verify is True
        if url == CBS_URL + "/authentification":
            assert data == {"username": "compte_test", "password": "fictif", "scope": "perfect"}
            result.status_code = 200
            result._content = b'{"accessToken": "test-token"}'
            return result
        assert url == CBS_URL + "/adherents/situation"
        assert headers["Authorization"] == "Bearer test-token"
        assert set(json) == {"codeAdherent"}
        # Pour ADH-9, le CBS renvoie délibérément le dossier d'ADH-7.
        if json["codeAdherent"] in {LOOKUP["code_adherent"], "ADH-9"}:
            result.status_code = 200
            raw = {
                "responseCode": 200, "codeAdherent": "ADH-7", "nomAdherent": "Diop Astou",
                "nom": "Diop", "prenoms": "Astou", "dateNaissance": "1994-10-10",
                "numPieceIdentite": "PIECE-7", "dateEtablissementPiece": "2021-01-01",
                "dateExpirationPiece": "2099-01-01", "ville": "Dakar", "adresse": "Médina",
                "telephone": "770000007", "estValide": True,
            }
        else:
            result.status_code = 404
            raw = {"responseCode": 404, "message": "Adhérent introuvable"}
        result._content = dumps(raw, ensure_ascii=False).encode("utf-8")
        return result

    call = Mock(side_effect=send)
    monkeypatch.setattr("requests.post", call)
    return call


def test_import_by_code_prefills_and_applies_local_kyc_before_creation(tenant_a, agent, connector, cbs_http, settings, tmp_path):
    settings.MEDIA_ROOT = tmp_path
    assert agent.get(OPTIONS).data == {"cbs_import_enabled": True, "cbs_mode": "CBS"}
    preview = agent.post(PREVIEW, LOOKUP, format="json")
    assert preview.status_code == 200, preview.data
    assert preview.data["form_initial"]["last_name"] == "Diop"
    assert preview.data["form_initial"]["address"] == "Médina"
    assert "raw" not in preview.data
    assert not Client.all_tenants.exists()

    response = agent.post(IMPORT, {
        **LOOKUP, "lookup_source": preview.data["lookup_source"],
        "kyc_fields": dumps({"address": "Parcelles", "email": "astou@example.test"}),
        "id_document_scan": SimpleUploadedFile("piece.pdf", b"%PDF-1.4 exemple", content_type="application/pdf"),
    }, format="multipart")
    assert response.status_code == 201, response.data
    client = Client.all_tenants.get()
    assert client.tenant_id == tenant_a.id
    assert (client.cbs_client_id, client.first_name, client.national_id) == ("ADH-7", "Astou", "PIECE-7")
    assert (client.address, client.email) == ("Parcelles", "astou@example.test")
    assert client.cbs_situation["raw"]["adresse"] == "Médina"
    with client.id_document_scan.open("rb") as document:
        assert document.read() == b"%PDF-1.4 exemple"
    assert client.cbs_est_valide is True and client.kyc_status == Client.KycStatus.PENDING
    assert cbs_http.call_count == 4  # authentification et consultation à chaque lecture
    duplicate = agent.post(IMPORT, LOOKUP, format="json")
    assert duplicate.status_code == 400 and Client.all_tenants.count() == 1


@pytest.mark.parametrize("changes", [
    {"kyc_status": "VALIDATED"}, {"cbs_client_id": "AUTRE"},
])
def test_import_keeps_cbs_identity_and_kyc_approval_under_server_control(agent, connector, cbs_http, changes):
    result = agent.post(IMPORT, {**LOOKUP, "kyc_fields": changes}, format="json")
    assert result.status_code == 400, result.data
    assert not Client.all_tenants.exists()


@pytest.mark.parametrize("enabled,profile", [(True, "INDIVIDUAL"), (False, "CORPORATE"), (False, "PROFESSIONAL")])
def test_manual_creation_without_cbs_code_or_traffic(agent, admin, checker, connector, cbs_http, enabled, profile):
    if not enabled:
        response = decided(admin.patch(connector, {"client_import_mode": "DISABLED"}, format="json"), checker)
        assert response.status_code == 200, response.data
    options = agent.get(OPTIONS)
    assert options.status_code == 200 and options.data["cbs_import_enabled"] is enabled
    data = {"last_name": "Diallo", "first_name": "Moussa"} if profile == "INDIVIDUAL" else {"company_name": "Société Exemple"}
    result = agent.post(CLIENTS, {"client_type": profile, **data}, format="multipart")
    assert result.status_code == 201, result.data
    client = Client.all_tenants.get()
    assert not client.cbs_client_id and client.cbs_synced_at is None
    assert client.kyc_status == Client.KycStatus.PENDING
    assert not IntegrationLog.all_tenants.exists()
    cbs_http.assert_not_called()


def test_disabling_after_preview_blocks_import_and_further_lookups(agent, admin, checker, connector, cbs_http):
    assert agent.post(PREVIEW, LOOKUP, format="json").status_code == 200
    assert decided(admin.patch(connector, {"client_import_mode": "DISABLED"}, format="json"), checker).status_code == 200
    for url in (IMPORT, PREVIEW):
        result = agent.post(url, LOOKUP, format="json")
        assert result.status_code == 400, result.data
    assert cbs_http.call_count == 2
    assert not Client.all_tenants.exists()


@pytest.mark.parametrize("replace_connector", [False, True], ids=["mode-modifie", "connecteur-remplace"])
def test_changed_source_requires_another_preview(tenant_a, agent, admin, checker, connector, cbs_http, replace_connector):
    # Le mode de décaissement local hérité donne un aperçu de démonstration.
    assert decided(admin.patch(connector, {"client_import_mode": "INHERIT"}, format="json"), checker).status_code == 200
    preview = agent.post(PREVIEW, LOOKUP, format="json")
    assert preview.status_code == 200, preview.data
    source = preview.data["lookup_source"]
    assert isinstance(source, str) and source
    if replace_connector:
        assert decided(admin.patch(connector, {"is_active": False}, format="json"), checker).status_code == 200
        with tenant_context(tenant_a.id):
            CoreBankingConnector.objects.create(
                tenant=tenant_a, name="Second simulateur", protocol="REST", mapping_rules={"force_simulate": True},
            )
    else:
        assert decided(admin.patch(connector, {"client_import_mode": "CBS"}, format="json"), checker).status_code == 200
    result = agent.post(IMPORT, {**LOOKUP, "lookup_source": source}, format="json")
    assert result.status_code == 400, result.data
    assert not Client.all_tenants.exists()
    assert IntegrationLog.all_tenants.count() == 1
    cbs_http.assert_not_called()


def test_conflicting_connectors_block_routing_and_allow_manual_creation(tenant_a, agent, admin, checker, connector, cbs_http):
    from django.core.exceptions import ValidationError
    from apps.corebanking.services import CoreBankingError, resolve_active_connector

    assert admin.post(CONNECTORS, {"name": "Relève", "protocol": "REST"}, format="json").status_code == 400
    payload = {"name": "Relève", "protocol": "REST", "is_active": False}
    response = admin.post(CONNECTORS, payload, format="json")
    assert response.status_code == 201, response.data
    second = CoreBankingConnector.all_tenants.get(pk=response.data["id"])
    path = f"{CONNECTORS}{second.pk}/"
    assert admin.patch(path, {"is_active": True}, format="json").status_code == 400
    with pytest.raises(ValidationError, match="autre connecteur"):
        CoreBankingConnector.all_tenants.create(tenant=tenant_a, name="Concurrent", protocol="REST")
    # Snapshot historique, antérieur au contrôle des nouvelles écritures.
    CoreBankingConnector.all_tenants.filter(pk=second.pk).update(is_active=True)
    with pytest.raises(CoreBankingError, match="Plusieurs connecteurs"):
        resolve_active_connector(tenant_a.pk)
    assert admin.get(CONNECTORS).data["count"] == 2
    assert agent.get(OPTIONS).data == {"cbs_import_enabled": False, "cbs_mode": None}
    assert agent.post(PREVIEW, LOOKUP, format="json").status_code == 400
    manual = agent.post(CLIENTS, {"client_type": "INDIVIDUAL", "last_name": "Diallo", "first_name": "Fatou"}, format="json")
    assert manual.status_code == 201, manual.data
    assert decided(admin.patch(path, {"is_active": False}, format="json"), checker).status_code == 200
    assert agent.get(OPTIONS).data["cbs_import_enabled"]
    assert decided(admin.patch(connector, {"is_active": False}, format="json"), checker).status_code == 200
    assert decided(admin.patch(path, {"is_active": True}, format="json"), checker).status_code == 200
    assert resolve_active_connector(tenant_a.pk).pk == second.pk
    cbs_http.assert_not_called()


@pytest.mark.django_db(transaction=True)
def test_simultaneous_connector_activation_uses_one_destination(tenant_a):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier
    from django.core.exceptions import ValidationError
    from django.db import connection, connections

    if not connection.features.has_select_for_update:
        pytest.skip("Ce scénario nécessite le verrou de ligne utilisé par PostgreSQL en exploitation.")
    connectors = CoreBankingConnector.all_tenants
    targets = [connectors.create(tenant=tenant_a, name=name, protocol="REST", is_active=False).pk
               for name in ("Principal", "Relève")]
    start = Barrier(2)

    def activate(pk):
        try:
            target = connectors.get(pk=pk)
            target.is_active = True
            start.wait(timeout=10)
            target.save(update_fields=["is_active"])
            return True
        except ValidationError:
            return False
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=2) as workers:
        assert sorted(workers.map(activate, targets)) == [False, True]
    assert connectors.filter(tenant=tenant_a, is_active=True).count() == 1


def test_preview_rejects_different_code_returned_by_cbs(agent, connector, cbs_http):
    result = agent.post(PREVIEW, {**LOOKUP, "code_adherent": "ADH-9"}, format="json")
    assert result.status_code == 400, result.data
    assert "form_initial" not in result.data and "Diop" not in str(result.data)
    assert not Client.all_tenants.exists() and cbs_http.call_count == 2


def test_options_and_connector_follow_permissions_and_tenant(tenant_a, tenant_b, agent, connector, cbs_http):
    reader = api_for(tenant_a, "lecture", "clients.view_client")
    assert reader.get(OPTIONS).status_code == 403
    assert reader.post(PREVIEW, LOOKUP, format="json").status_code == 403
    assert reader.post(IMPORT, LOOKUP, format="json").status_code == 403
    assert agent.patch(connector, {"client_import_mode": "DISABLED"}, format="json").status_code == 403
    other = api_for(tenant_b, "autre-agence", "clients.add_client", "corebanking.change_corebankingconnector")
    # Un en-tête Groupe envoyé par un utilisateur de filiale ne change pas sa filiale.
    options = other.get(OPTIONS, HTTP_X_TENANT_ID=str(tenant_a.id))
    assert options.data == {"cbs_import_enabled": False, "cbs_mode": None}
    assert other.patch(connector, {"client_import_mode": "DISABLED"}, format="json").status_code == 404
    assert other.post(PREVIEW, LOOKUP, format="json").status_code == 400
    assert other.post(IMPORT, LOOKUP, format="json").status_code == 400
    assert not Client.all_tenants.exists()
    cbs_http.assert_not_called()


def test_unknown_code_leaves_manual_creation_available(agent, connector, cbs_http):
    unknown = {**LOOKUP, "code_adherent": "ABSENT"}
    for url in (PREVIEW, IMPORT):
        result = agent.post(url, unknown, format="json")
        assert result.status_code == 400 and "introuvable" in str(result.data).lower()
    assert not Client.all_tenants.exists()
    manual = agent.post(CLIENTS, {"client_type": "INDIVIDUAL", "last_name": "Ba"}, format="json")
    assert manual.status_code == 201, manual.data
    assert not Client.all_tenants.get().cbs_client_id and cbs_http.call_count == 4


def test_existing_simulated_connector_and_inactive_connector(tenant_a, agent, cbs_http):
    with tenant_context(tenant_a.id):
        legacy = CoreBankingConnector.objects.create(
            tenant=tenant_a, name="Recette", protocol="REST", mapping_rules={"force_simulate": True},
        )
    assert agent.get(OPTIONS).data == {"cbs_import_enabled": True, "cbs_mode": "LOCAL"}
    preview = agent.post(PREVIEW, LOOKUP, format="json")
    assert preview.status_code == 200, preview.data
    legacy.is_active = False
    legacy.save(update_fields=["is_active"])
    assert agent.get(OPTIONS).data == {"cbs_import_enabled": False, "cbs_mode": None}
    assert agent.post(IMPORT, LOOKUP, format="json").status_code == 400
    cbs_http.assert_not_called()


@pytest.mark.parametrize("changes,field", [
    ({"protocol": "BATCH"}, "protocol"),
    ({"base_url": "adresse sans protocole"}, "base_url"),
])
def test_live_lookup_configuration_requires_rest_endpoint(admin, checker, changes, field):
    response = admin.post(CONNECTORS, {
        "name": "Configuration incomplète", "base_url": CBS_URL,
        "protocol": "REST", "client_import_mode": "CBS", **changes,
    }, format="json")
    assert response.status_code == 400 and field in str(response.data)
    assert not CoreBankingConnector.all_tenants.exists()
