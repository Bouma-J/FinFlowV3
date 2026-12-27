"""Le document téléchargé respecte la personne engagée et l'autorisation KYC."""
from io import BytesIO

import pytest
from django.contrib.auth.models import Permission
from django.core.files.base import ContentFile
from django.utils import timezone
from docx import Document
from openpyxl import Workbook, load_workbook
from rest_framework.test import APIClient

from apps.accounts.models import User
from apps.clients.models import Client
from apps.common.tenancy import tenant_context
from apps.configuration.forms_catalog import validate_forms
from apps.configuration.models import ConfigurationProfile
from apps.configuration.services import freeze_configuration
from apps.contracts.context import build_context
from apps.contracts.kyc_variables import kyc_variable_catalog
from apps.contracts.models import ContractTemplate, GeneratedContract
from apps.credits.models import CreditApplication
from apps.sureties.models import Surety, SuretyEngagement

pytestmark = pytest.mark.django_db


@pytest.mark.parametrize("engine", ["DOCX", "XLSX"])
@pytest.mark.parametrize("borrower_type,surety_type,scope", [
    ("INDIVIDUAL", "MORAL", "INDIVIDUAL"),
    ("CORPORATE", "PHYSICAL", "COMPANY"),
    ("PROFESSIONAL", "PHYSICAL", "GROUP"),
])
def test_document_for_selected_borrower_and_guarantor(
    tenant_a, product_a, tmp_path, settings, engine, borrower_type, surety_type, scope,
):
    settings.MEDIA_ROOT = tmp_path
    with tenant_context(tenant_a.pk):
        api = APIClient()
        user = User.objects.create_user(username="essai", tenant=tenant_a, data_scope="TENANT")
        user.user_permissions.add(*Permission.objects.filter(codename__in=[
            "view_creditapplication", "view_contracttemplate", "view_generatedcontract",
            "add_generatedcontract", "view_suretyengagement",
        ]))
        api.force_authenticate(user)
        client = Client.objects.create(
            tenant=tenant_a, client_type=borrower_type, first_name="Awa", last_name="Test",
            company_name="Coopérative Exemple", address="Agence postale", head_office="Siège B",
            birth_city="Thiès", birth_country="Sénégal",
        )
        dossier = CreditApplication.objects.create(tenant=tenant_a, client=client, product=product_a,
            reference="CROISE", amount_requested=100000, duration_months=6)
        surety = Surety.objects.create(tenant=tenant_a, surety_type=surety_type,
            national_id="P-001", rccm="SN-C-01", company_name="Caution Exemple", last_name="Diallo")
        engagement = SuretyEngagement.objects.create(tenant=tenant_a, application=dossier, surety=surety, amount=1000)

        if borrower_type == "INDIVIDUAL":
            first_tag, first_value = "client_ville_naissance", "Thiès"
        else:
            first_tag, first_value = "societe_siege", "Siège B"
        second_tag, second_value = ("caution_rccm", "SN-C-01") if surety_type == "MORAL" else ("caution_piece_numero", "P-001")
        text = "{{ " + first_tag + " }} / {{ " + second_tag + " }}"
        stream = BytesIO()
        if engine == "DOCX":
            src = Document()
            src.add_paragraph(text)
        else:
            src = Workbook()
            src.active["A1"] = text
        src.save(stream)
        template = ContractTemplate.objects.create(
            tenant=tenant_a, name="Caution croisée", category="SURETY", engine=engine,
            applies_to=scope, surety_type=surety_type, required_variables=[first_tag, second_tag],
            file=ContentFile(stream.getvalue(), name="modele." + engine.lower()),
        )
        other = ContractTemplate.objects.create(
            tenant=tenant_a, name="Autre profil", category="SURETY", applies_to=scope,
            surety_type="PHYSICAL" if surety_type == "MORAL" else "MORAL",
        )
        url = f"/api/v1/surety-engagements/{engagement.pk}/"
        available = api.get(url + "contract_templates/")
        assert available.status_code == 200, available.data
        assert [row["id"] for row in available.data] == [str(template.pk)]
        assert api.post(url + "generate_contract/?sync=1", {"template": str(other.pk)}, format="json").status_code == 400
        result = api.post(url + "generate_contract/?sync=1", {"template": str(template.pk)}, format="json")
        assert result.status_code == 201, result.data
        contract = GeneratedContract.objects.get(pk=result.data["id"])
        download = api.get("/api/v1/generated-contracts/" + str(contract.pk) + "/download/")
        assert download.status_code == 200
        document = BytesIO(b"".join(download.streaming_content))
        rendered = Document(document).paragraphs[0].text if engine == "DOCX" else load_workbook(document).active["A1"].value
        assert rendered == first_value + " / " + second_value


def test_custom_field_and_labels_follow_dossier_configuration(tenant_a, tenant_b, client_a, product_a):
    fields = validate_forms({"client_fields": [
        {"id": "numero", "label": "Numéro local", "type": "text", "contract_variable": True},
        {"id": "note", "label": "Note interne", "type": "text"},
        {"id": "accord", "label": "Accord reçu", "type": "boolean", "contract_variable": True},
    ]})
    with tenant_context(tenant_a.pk):
        profile = ConfigurationProfile.objects.create(
            tenant=tenant_a, code="documents", name="KYC", status="PUBLISHED",
            client_type="INDIVIDUAL", effective_from=timezone.now(),
            overrides={"forms": fields, "references": {"id_document_type": [
                {"code": "CARTE_LOC", "label": "Carte locale", "active": False, "cbs_code": ""},
            ]}},
        )
        client_a.id_document_type = "CARTE_LOC"
        client_a.custom_fields = {"numero": "X17", "note": "Interne", "accord": False}
        client_a.save()
        dossier = CreditApplication.objects.create(tenant=tenant_a, client=client_a, product=product_a,
            reference="PERSO", amount_requested=100000, duration_months=6, client_account_number="COMPTE-DOSSIER")
        assert set(dict(kyc_variable_catalog(tenant_a.pk))) == {"kyc_client_numero", "kyc_client_accord"}
        assert not kyc_variable_catalog(tenant_b.pk)
        ctx = build_context(dossier)
        assert ctx["client_cni_type"] == "Carte locale"
        assert ctx["kyc_client_numero"] == "X17" and ctx["kyc_client_accord"] == "Non"
        assert "kyc_client_note" not in ctx
        assert ctx["client_compte"] == "COMPTE-DOSSIER" and ctx["client_compte_cbs"] == ""
        freeze_configuration(dossier)
        profile.overrides["forms"]["client_fields"][0].pop("contract_variable")
        profile.save(update_fields=["overrides"])
        updated = build_context(dossier)
        assert "kyc_client_numero" not in updated
        assert updated["kyc_client_accord"] == "Non"
