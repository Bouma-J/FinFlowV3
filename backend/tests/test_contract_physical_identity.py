"""Identité KYC réellement disponible dans un contrat et reprise des imports CBS."""
from datetime import date
from importlib import import_module
from types import SimpleNamespace

import pytest
from django.apps import apps
from django.db import connection
from django.utils import timezone

from apps.clients.cbs_services import map_preview_to_client_fields
from apps.clients.models import Client
from apps.clients.serializers import ClientSerializer
from apps.common.tenancy import tenant_context
from apps.contracts.context import VARIABLE_CATALOG, build_context
from apps.corebanking.services import normalize_client_situation
from apps.credits.models import CreditApplication
from apps.sureties.models import Surety, SuretyEngagement
from apps.sureties.serializers import SuretySerializer

pytestmark = pytest.mark.django_db


def application(tenant, client, product):
    return CreditApplication.objects.create(
        tenant=tenant, client=client, product=product, reference="CR-KYC",
        amount_requested=500000, duration_months=12,
    )


@pytest.mark.parametrize("raw,country,city", [
    ({"lieuNaissance": "Bamako"}, "", ""),
    ({"lieuNaissance": "Mali"}, "", ""),
    ({"lieuNaissance": "Centre", "paysNaissance": "Mali", "communeNaissance": "Bamako"}, "Mali", "Bamako"),
])
def test_cbs_birth_mapping(tenant_a, product_a, raw, country, city):
    with tenant_context(tenant_a.pk):
        preview = normalize_client_situation(raw)
        fields = map_preview_to_client_fields(
            preview=preview, client_type="INDIVIDUAL", tenant_id=tenant_a.pk,
            user=None, agency=None, kyc_status="PENDING",
        )
        client = Client.objects.create(**fields)
        ctx = build_context(application(tenant_a, client, product_a))
        assert ctx["client_lieu_naissance"] == (city or raw["lieuNaissance"])
        assert ctx["client_ville_naissance"] == city
        assert ctx["client_pays_naissance"] == country
        assert ClientSerializer(client).data["cbs_birth_place"] == raw["lieuNaissance"]


def test_client_document_and_birth_city_from_kyc(tenant_a, product_a, client_a):
    with tenant_context(tenant_a.pk):
        serializer = ClientSerializer(client_a, partial=True, data={
            "birth_city": "Kita", "birth_country": "Mali", "cbs_birth_place": "Non modifiable",
            "id_document_type": "PASSPORT", "national_id": "P-147",
            "id_document_issue_date": "2021-08-10", "id_document_expiry_date": "2031-08-10",
        })
        serializer.is_valid(raise_exception=True)
        client = serializer.save()
        assert client.cbs_birth_place == ""
        ctx = build_context(application(tenant_a, client, product_a))
        assert ctx["client_lieu_naissance"] == ctx["client_ville_naissance"] == "Kita"
        assert ctx["client_pays_naissance"] == "Mali"
        assert ctx["client_piece_type"] == ctx["client_cni_type"] == "Passeport"
        assert ctx["client_piece_numero"] == ctx["client_cni"] == "P-147"
        assert ctx["client_piece_delivrance"] == ctx["client_cni_delivrance"] == "10/08/2021"
        assert ctx["client_piece_expiration"] == ctx["client_cni_expiration"] == "10/08/2031"


def test_historical_birth_place_only_reclassifies_documented_copies(tenant_a):
    with tenant_context(tenant_a.pk):
        def historical(reference, country, place, imported=True):
            return Client.objects.create(
                tenant=tenant_a, reference=reference, client_type="INDIVIDUAL",
                birth_country=country, cbs_synced_at=timezone.now() if imported else None,
                cbs_situation={"birth_place": place},
            )
        copied = historical("CBS-1", "Kita", "Kita")
        corrected = historical("CBS-2", "Mali", "Kita")
        explicit = historical("CBS-3", "Kita", "")
        explicit.cbs_situation = {"raw": {"lieuNaissance": "Kita", "communeNaissance": "Kita", "paysNaissance": "Mali"}}
        explicit.save(update_fields=["cbs_situation"])
        manual = historical("LOCAL", "Mali", "", imported=False)
        migrate = import_module("apps.clients.migrations.0014_client_birth_city").preserve_imported_birth_places
        migrate(apps, SimpleNamespace(connection=connection))
        for row in (copied, corrected, explicit, manual):
            row.refresh_from_db()
        assert (copied.birth_country, copied.birth_city, copied.cbs_birth_place) == ("", "", "Kita")
        assert (corrected.birth_country, corrected.cbs_birth_place) == ("Mali", "Kita")
        assert (explicit.birth_country, explicit.birth_city, explicit.cbs_birth_place) == ("Mali", "Kita", "Kita")
        assert (manual.birth_country, manual.cbs_birth_place) == ("Mali", "")


@pytest.mark.parametrize("profile", ["CORPORATE", "PROFESSIONAL"])
def test_legal_entity_never_uses_historical_personal_identity(tenant_a, product_a, profile):
    with tenant_context(tenant_a.pk):
        client = Client.objects.create(
            tenant=tenant_a, client_type=profile, company_name="Atelier", civility="MRS",
            first_name="Ancien", last_name="Nom", birth_date=date(1980, 1, 1),
            birth_city="Kita", birth_country="Mali", cbs_birth_place="Kita",
            id_document_type="PASSPORT", national_id="Ancienne pièce",
            id_document_issue_date=date(2010, 1, 2), id_document_expiry_date=date(2030, 1, 2),
            profession="Ancien emploi", nationality="Ancienne nationalité", marital_status="MARRIED",
            spouse_last_name="Ancien conjoint", father_first_name="Ancien père", mother_last_name="Ancienne mère",
            address="Adresse actuelle", city="Bamako", country="Mali", phone="12345",
            email="atelier@example.org", kyc_status="VALIDATED",
        )
        ctx = build_context(application(tenant_a, client, product_a))
        for key in (
            "client_civilite", "client_nom", "client_prenom", "client_date_naissance",
            "client_lieu_naissance", "client_pays_naissance", "client_ville_naissance",
            "client_cni", "client_cni_type", "client_cni_delivrance", "client_cni_expiration",
            "client_piece_numero", "client_piece_type", "client_piece_delivrance", "client_piece_expiration",
            "client_profession", "client_nationalite", "client_situation_matrimoniale",
            "client_conjoint_nom_complet", "client_pere_nom_complet", "client_mere_nom_complet",
        ):
            assert ctx[key] == "", key
        assert ctx["client_nom_complet"] == "Atelier"
        assert (ctx["client_adresse"], ctx["client_ville"], ctx["client_pays"]) == ("Adresse actuelle", "Bamako", "Mali")
        assert (ctx["client_email"], ctx["client_telephone"], ctx["client_kyc"]) == ("atelier@example.org", "12345", "Validé")


def test_surety_identity_by_profile_and_selected_engagement(tenant_a, client_a, product_a):
    with tenant_context(tenant_a.pk):
        dossier = application(tenant_a, client_a, product_a)
        individual = Surety.objects.create(
            tenant=tenant_a, first_name="Awa", last_name="Ba", national_id="P-14", id_document_type="PASSPORT",
            id_document_issue_date=date(2020, 8, 4), id_document_expiry_date=date(2030, 8, 4),
            marital_status="MARRIED", matrimonial_regime="SEPARATION",
            manager_id_document_number="Ancien gérant", rccm="Ancien RCCM",
        )
        serializer = SuretySerializer(individual, partial=True, data={"birth_city": "Thiès", "birth_country": "Sénégal"})
        serializer.is_valid(raise_exception=True)
        serializer.save()
        company = Surety.objects.create(
            tenant=tenant_a, surety_type="MORAL", company_name="Société A", rccm="SN-005",
            manager_id_document_number="G-001", national_id="Ancienne pièce",
        )
        for surety in (company, individual):
            selected = SuretyEngagement.objects.create(tenant=tenant_a, surety=surety, application=dossier, amount=1000)
        ctx = build_context(dossier, primary_engagement=selected)
        assert ctx["caution_piece_type"] == ctx["caution_cni_type"] == "Passeport"
        assert ctx["caution_piece_rccm"] == ctx["caution_piece_numero"] == ctx["caution_cni"] == "P-14"
        assert ctx["caution_piece_delivrance"] == "04/08/2020"
        assert ctx["caution_piece_expiration"] == "04/08/2030"
        assert ctx["caution_regime_matrimonial"] == "Séparation de biens"
        assert ctx["caution_situation_matrimoniale"] == "Marié(e)"
        assert ctx["caution_ville_naissance"] == "Thiès"
        assert ctx["caution_pays_naissance"] == "Sénégal"
        assert ctx["caution_gerant_piece_numero"] == ctx["caution_rccm"] == ""
        assert ctx["caution2_piece_rccm"] == ctx["caution2_rccm"] == "SN-005"
        assert ctx["caution2_gerant_piece_numero"] == "G-001"
        assert ctx["caution2_cni"] == ctx["caution2_regime_matrimonial"] == ""
        assert ctx["cautions"][0]["type_code"] == "PHYSICAL" and ctx["cautions"][1]["type_code"] == "MORAL"
        individual.national_id, individual.identifier, individual.rccm = "", "Pièce historique", ""
        individual.save()
        assert build_context(dossier, primary_engagement=selected)["caution_piece_rccm"] == "Pièce historique"
        catalog = [key for group in VARIABLE_CATALOG for key, _ in group["items"]]
        assert catalog.count("caution_piece_rccm") == 1
        assert {"client_ville_naissance", "caution_regime_matrimonial", "caution_piece_delivrance"} <= set(catalog)
