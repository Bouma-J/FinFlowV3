import io
import json
from datetime import date

import pytest
from django.contrib.auth.models import Permission
from django.core.files.base import ContentFile
from openpyxl import Workbook, load_workbook
from rest_framework.test import APIClient

from apps.accounts.models import User
from apps.clients.mandates import selected_mandates, validate_mandates
from apps.clients.models import Client
from apps.common.tenancy import tenant_context
from apps.contracts.context import build_context
from apps.contracts.models import ContractTemplate, GeneratedContract
from apps.credits.models import CreditApplication
from rest_framework.exceptions import ValidationError


def mandate(name, mode="JOINT", reference="PV 15"):
    return {"name": name, "position": "Administrateur", "reference": reference,
            "valid_from": "2020-01-01", "valid_until": None, "mode": mode}


def test_mandates_reject_invalid_or_ambiguous_powers():
    rows = [mandate("Adama"), mandate("Marie")]
    with pytest.raises(ValidationError):
        validate_mandates([rows[0], rows[0]], [])
    with pytest.raises(ValidationError):
        validate_mandates([rows[0] | {"valid_until": "2019-01-01"}], [])
    previous = validate_mandates(rows, [])
    assert validate_mandates(previous, previous) == previous
    changed = validate_mandates([previous[0] | {"position": "Président"}, previous[1]], previous)
    assert changed[0]["id"] != previous[0]["id"]
    client = Client(client_type="PROFESSIONAL", signing_mandates=changed)
    for ids in ([previous[0]["id"]], [changed[0]["id"]], [changed[0]["id"]] * 2):
        with pytest.raises(ValidationError):
            selected_mandates(client, ids)
    client.signing_mandates = validate_mandates([*rows, mandate("Ancien") | {"valid_until": "2020-04-01"},
                                               mandate("Futur") | {"valid_from": "2099-01-01"},
                                               mandate("Délégué", "INDIVIDUAL"), mandate("Autre", reference="PV 16")], [])
    ids = [row["id"] for row in client.signing_mandates]
    assert selected_mandates(client, ids[:2]) == client.signing_mandates[:2]
    for selection in ([ids[0], ids[4]], [ids[0], ids[5]], [ids[0], ids[1], ids[4]]):
        with pytest.raises(ValidationError):
            selected_mandates(client, selection)
    individual = [mandate("Pierre", "INDIVIDUAL")]
    client.signing_mandates = validate_mandates(individual, [])
    keys = [client.signing_mandates[0]["id"]]
    assert selected_mandates(client, keys) == client.signing_mandates
    client.signing_mandates[0]["valid_until"] = "2020-01-02"
    with pytest.raises(ValidationError, match="date de génération"):
        selected_mandates(client, keys)
    client.signing_mandates[0].update(valid_from="2099-01-01", valid_until=None)
    with pytest.raises(ValidationError, match="date de génération"):
        selected_mandates(client, keys)


@pytest.mark.django_db
@pytest.mark.parametrize(("client_type", "scope", "other_scope"), [
    ("CORPORATE", "COMPANY", "GROUP"), ("PROFESSIONAL", "GROUP", "COMPANY"),
])
def test_corporate_kyc_to_contract(tenant_a, product_a, tmp_path, settings, client_type, scope, other_scope):
    settings.MEDIA_ROOT = tmp_path
    with tenant_context(tenant_a.pk):
        user = User.objects.create_user(username="contrats", tenant=tenant_a, data_scope="TENANT")
        user.user_permissions.add(*Permission.objects.filter(codename__in=[
            "view_client", "change_client", "view_creditapplication", "add_generatedcontract",
        ]))
        client = Client.objects.create(tenant=tenant_a, client_type=client_type, company_name="Exemple",
                                       address="Correspondance", ifu="IFU-42", manager_last_name="Gérant historique")
        app = CreditApplication.objects.create(tenant=tenant_a, product=product_a, client=client,
            reference="DOS-01", amount_requested=50000, duration_months=4, activity_start_date=date(2021, 4, 8),
            status="APPROVED")
        initial = build_context(app)
        assert initial["societe_siege"] == initial["societe_ninea"] == initial["societe_date_constitution"] == ""
        assert initial["representant"] == "Gérant historique"
        assert initial["signataires"] == []
        api = APIClient()
        api.force_authenticate(user)
        payload = {"head_office": "Siège KYC", "ninea": "NIN-12", "sigle": "EX", "postal_box": "BP 123",
                   "incorporation_date": "2018-11-04", "signing_mandates": json.dumps([mandate("Adama"), mandate("Marie")])}
        saved = api.patch(f"/api/v1/clients/{client.pk}/", payload, format="multipart")
        assert saved.status_code == 200, saved.data
        options = api.get("/api/v1/generated-contracts/signatories/", {"application": str(app.pk)})
        assert options.status_code == 200, options.data
        assert [row["name"] for row in options.data] == ["Adama", "Marie"]
        keys = [row["id"] for row in options.data]
        workbook = Workbook()
        fields = ["societe_siege", "societe_ninea", "societe_ifu", "societe_date_constitution",
                  "societe_date_debut_activite", "societe_sigle", "societe_boite_postale", "signataires_texte", "mode_signature"]
        workbook.active.append(["{{ " + key + " }}" for key in fields])
        stream = io.BytesIO()
        workbook.save(stream)
        tpl = ContractTemplate.objects.create(tenant=tenant_a, name="Acte", engine="XLSX", applies_to=other_scope,
                                              file=ContentFile(stream.getvalue(), name="acte.xlsx"))
        url = "/api/v1/generated-contracts/generate/?sync=1"
        data = {"template": str(tpl.pk), "application": str(app.pk), "signatory_ids": keys}
        assert api.post(url, data, format="json").status_code == 400
        tpl.applies_to = scope
        tpl.save(update_fields=["applies_to"])
        assert api.post(url, data | {"signatory_ids": keys[:1]}, format="json").status_code == 400
        result = api.post(url, data, format="json")
        assert result.status_code == 201, result.data
        contract = GeneratedContract.objects.get(pk=result.data["id"])
        assert contract.context_snapshot["signataires"][0]["reference_pouvoir"] == "PV 15"
        with contract.file.open("rb") as file:
            assert next(load_workbook(file, read_only=True).active.values) == (
                "Siège KYC", "NIN-12", "IFU-42", "04/11/2018", "08/04/2021", "EX", "BP 123", "Adama, Marie", "Conjointe",
            )
        client.refresh_from_db()
        client.client_type = "INDIVIDUAL"
        app.client = client
        context = build_context(app)
        assert context["societe_rccm"] == context["societe_ninea"] == context["societe_siege"] == ""
        assert context["gerant_nom"] == context["representant"] == ""
        assert context["signataires"] == []
