from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest
from django.contrib.auth.models import Permission
from django.db import close_old_connections, connection
from django.utils import timezone

from apps.clients.compliance import kyc_evidence
from apps.clients.models import Client
from apps.clients.registry import required_control_errors
from apps.common.tenancy import tenant_context
from apps.documents.preservation import preservation_reason
from tests.test_client_creation_modes import LOOKUP, admin, agent, api_for, cbs_http, checker, connector
from tests.test_delivery_exposure import evidence, exposure_context

pytestmark = pytest.mark.django_db


def grant_registry(ctx):
    ctx.actor.user_permissions.add(*Permission.objects.filter(content_type__app_label="clients"),
                                   *Permission.objects.filter(content_type__app_label="documents"))


def record(ctx, client, kind, proof, **overrides):
    fields = dict(kind=kind, outcome="CONFIRMED", effective_on=str(timezone.localdate()), evidence=str(proof.pk),
                  source_reference="PV-001", detail="Vérification sur document d’origine.")
    if kind == "MEMBER":
        fields.update(solidarity_terms="Quote-part selon les statuts signés.", member_debts=[])
    return ctx.api.post(f"/api/v1/clients/{client.pk}/controls/", fields | overrides, format="json")


def test_controls_require_consent_proof_scope_and_preserve_evidence(exposure_context):
    ctx = exposure_context
    grant_registry(ctx)
    proof = evidence(ctx, sha256="f" * 64)
    app = str(ctx.app.pk)
    denied = record(ctx, ctx.client, "REPORT", proof, application=app)
    assert denied.status_code == 400 and "consentement" in str(denied.data)
    assert record(ctx, ctx.client, "CONSENT", proof).status_code == 201
    assert record(ctx, ctx.client, "CORRECTION", proof, application=app).status_code == 400
    assert record(ctx, ctx.client, "REPORT", proof, application=app).status_code == 201
    assert preservation_reason(proof)
    assert ctx.api.delete(f"/api/v1/documents/{proof.pk}/").status_code == 400
    controls = {"require_bic": True, "require_screening": True}
    today = timezone.localdate()
    assert len(required_control_errors(ctx.client, controls, today, ctx.app)) == 1
    assert record(ctx, ctx.client, "SCREENING", proof).status_code == 201
    assert required_control_errors(ctx.client, controls, today, ctx.app) == []
    ctx.config["kyc"].update(controls)
    rows = kyc_evidence(ctx.client, ctx.config, ctx.app)["controls"]
    assert {row["kind"] for row in rows} == {"CONSENT", "REPORT", "SCREENING"}
    assert all(row["version"] == 1 and row["sha256"] == "f" * 64 for row in rows)
    assert record(ctx, ctx.client, "CORRECTION", proof, application=app, outcome="REVIEW").status_code == 201
    assert any("rectification" in issue for issue in required_control_errors(ctx.client, controls, today, ctx.app))
    assert record(ctx, ctx.client, "CORRECTION", proof, application=app).status_code == 201
    assert required_control_errors(ctx.client, controls, today, ctx.app) == []
    assert record(ctx, ctx.client, "CONSENT", proof, outcome="WITHDRAWN").status_code == 201
    assert required_control_errors(ctx.client, controls, today, ctx.app)


def test_members_can_belong_to_two_groups_and_leave_one(exposure_context):
    ctx = exposure_context
    grant_registry(ctx)
    today = timezone.localdate()
    groups = [Client.objects.create(tenant=ctx.tenant, client_type="PROFESSIONAL", company_name=name)
              for name in ("Groupement A", "Groupement B")]
    for group in groups:
        proof = evidence(ctx, group, sha256="e" * 64)
        refusal = record(ctx, group, "MEMBER", proof, person=str(ctx.client.pk), solidarity_terms="")
        assert refusal.status_code == 400
        debt = {"lender": "Caisse A", "reference": "E-51", "monthly_payment": "2000.00", "currency": "XOF"}
        accepted = record(ctx, group, "MEMBER", proof, person=str(ctx.client.pk), member_debts=[debt])
        assert accepted.status_code == 201 and accepted.data["member_debts"] == [debt]
        assert not required_control_errors(group, {"require_relations": True}, today)
    from apps.credits.models import CreditApplication, FinancialAnalysis
    application = CreditApplication.objects.create(tenant=ctx.tenant, client=groups[0], product=ctx.product,
        amount_requested=50000, duration_months=12)
    FinancialAnalysis.objects.create(tenant=ctx.tenant, application=application, members_count=2)
    assert any("effectif" in error for error in required_control_errors(groups[0], {"require_relations": True}, today, application))
    history = ctx.api.get(f"/api/v1/clients/{ctx.client.pk}/controls/")
    assert {item["client_name"] for item in history.data["results"]} == {"Groupement A", "Groupement B"}
    assert record(ctx, groups[1], "MEMBER", proof, person=str(ctx.client.pk), outcome="WITHDRAWN").status_code == 201
    assert required_control_errors(groups[1], {"require_relations": True}, today)
    assert not required_control_errors(groups[0], {"require_relations": True}, today)
    corporation = Client.objects.create(tenant=ctx.tenant, client_type="CORPORATE", company_name="SARL")
    assert record(ctx, corporation, "OWNER", proof, person=str(ctx.client.pk)).status_code == 400
    own = evidence(ctx, corporation, sha256="d" * 64)
    assert record(ctx, corporation, "OWNER", own, person=str(ctx.client.pk)).status_code == 201
    assert not required_control_errors(corporation, {"require_relations": True}, today)


def test_manual_identity_reconciles_with_cbs_keeping_same_dossiers(tenant_a, connector, cbs_http, agent, client_a):
    client_a.national_id = "PIECE-7"
    client_a.save(update_fields=["national_id"])
    duplicate = agent.post("/api/v1/clients/cbs-import/", LOOKUP, format="json")
    assert duplicate.status_code == 400 and "identifiant officiel" in str(duplicate.data)
    url = f"/api/v1/clients/{client_a.pk}/reconcile-cbs/"
    assert agent.post(url, LOOKUP, format="json").status_code == 403
    verifier = api_for(tenant_a, "link", "clients.view_client", "clients.change_client", "clients.validate_client_kyc")
    assert verifier.post(url, LOOKUP | {"code_adherent": "ADH-9"}, format="json").status_code == 400
    response = verifier.post(url, LOOKUP, format="json")
    assert response.status_code == 200, response.data
    client_a.refresh_from_db()
    assert client_a.cbs_client_id == "ADH-7" and client_a.last_name == "Client" and client_a.reference == "CLIA"
    assert Client.all_tenants.filter(tenant=tenant_a).count() == 1


def test_directory_limits_identity_and_search_to_visible_fields(exposure_context):
    ctx = exposure_context
    outsider = api_for(ctx.tenant, "outsider", "clients.view_client", "clients.validate_client_kyc", "documents.view_document")
    from apps.accounts.models import User
    user = User.objects.get(username="outsider")
    user.agency, user.data_scope = ctx.other_agency, "AGENCY"
    user.save(update_fields=["agency", "data_scope"])
    outsider.force_authenticate(user)
    ctx.client.phone = "998877665544"
    ctx.client.save(update_fields=["phone"])
    url = f"/api/v1/clients/{ctx.client.pk}/"
    response = outsider.get(url)
    assert response.status_code == 200 and set(response.data) == {"id", "reference", "display_name", "client_type", "agency"}
    assert outsider.get(url + "controls/").status_code == 404
    assert outsider.get("/api/v1/clients/", {"search": ctx.client.phone}).data["count"] == 0
    assert outsider.get("/api/v1/clients/", {"search": ctx.client.reference}).data["count"] == 1


def test_historical_identity_conflict_requires_scoped_review(exposure_context):
    ctx = exposure_context
    grant_registry(ctx)
    duplicate = Client.all_tenants.create(tenant=ctx.tenant, first_name="Autre", last_name="Client")
    Client.all_tenants.filter(pk__in=[ctx.client.pk, duplicate.pk]).update(reference_under_review=True, reference="CONFLIT")
    ctx.client.refresh_from_db()
    assert required_control_errors(ctx.client, {}, timezone.localdate())
    result = ctx.api.post(f"/api/v1/clients/{ctx.client.pk}/resolve-reference/", {}, format="json")
    assert result.status_code == 200 and result.data["reference"] != "CONFLIT"
    result = ctx.api.post(f"/api/v1/clients/{duplicate.pk}/resolve-reference/", {}, format="json")
    assert result.status_code == 200 and result.data["reference"] == "CONFLIT"
    ctx.client.refresh_from_db()
    assert not required_control_errors(ctx.client, {}, timezone.localdate())


@pytest.mark.django_db(transaction=True)
def test_concurrent_manual_ids_are_distinct(tenant_a):
    if connection.vendor != "postgresql":
        pytest.skip("Verrouillage par ligne PostgreSQL")
    tenant_id = tenant_a.pk
    barrier = Barrier(2)
    def register():
        close_old_connections()
        try:
            with tenant_context(tenant_id):
                barrier.wait(timeout=10)
                return Client.objects.create(tenant_id=tenant_id, last_name="Essai").reference
        finally:
            close_old_connections()
    with ThreadPoolExecutor(max_workers=2) as workers:
        calls = [workers.submit(register) for _ in range(2)]
        assert len({call.result(timeout=20) for call in calls}) == 2
