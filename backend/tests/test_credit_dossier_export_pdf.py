"""Contenu réellement imprimé depuis le point d'entrée du dossier."""
import io
import re
import unicodedata
from datetime import date
from decimal import Decimal

import pytest
from django.contrib.auth.models import Permission
from django.core.files.base import ContentFile
from PIL import Image
from pypdf import PdfReader
from rest_framework.test import APIClient

from apps.accounts.models import User
from apps.common.tenancy import tenant_context
from apps.credits.analytics import compute_metrics
from apps.credits.models import AnalysisThreshold, CreditApplication, FinancialAnalysis, Installment, Loan


pytestmark = pytest.mark.django_db


def reader_for(tenant, *permissions):
    user = User.objects.create_user(username=f"lecture-{tenant.code}", tenant=tenant, data_scope="TENANT")
    user.user_permissions.add(*Permission.objects.filter(
        content_type__app_label="credits", codename__in=permissions,
    ))
    api = APIClient()
    api.force_authenticate(user)
    return api


def export_url(application):
    return f"/api/v1/credit-applications/{application.pk}/export-pdf/"


def download(api, application):
    response = api.get(export_url(application))
    assert response.status_code == 200
    assert response["Content-Type"] == "application/pdf"
    assert f"dossier-{application.reference}.pdf" in response["Content-Disposition"]
    return PdfReader(io.BytesIO(b"".join(response.streaming_content)))


def printed_text(pdf):
    text = " ".join(page.extract_text() for page in pdf.pages)
    text = unicodedata.normalize("NFKC", text).casefold()
    return re.sub(r"\s+", " ", text)


def cover_title_rgb(page):
    # ReportLab écrit les titres en un fragment et positionne leur couleur juste avant.
    color = None
    for operands, operator in page.get_contents().operations:
        if operator == b"rg":
            color = tuple(float(component) for component in operands)
        elif operator == b"Tj" and str(operands[0]).startswith("Dossier de cr"):
            return color
    pytest.fail("Le titre de couverture est absent.")


@pytest.fixture
def application(tenant_a, product_a, client_a):
    with tenant_context(tenant_a.pk):
        return CreditApplication.objects.create(
            tenant=tenant_a, product=product_a, client=client_a, reference="DEMO-PDF",
            amount_requested=Decimal("600000"), duration_months=6, interest_rate=Decimal("12"),
            first_due_date=date(2027, 2, 15),
        )


@pytest.fixture
def analyst(tenant_a):
    return reader_for(tenant_a, "view_creditapplication", "view_financialanalysis")


STATEMENT = {
    "id": "a" * 32, "label": "Exercice de référence", "start_date": "2025-01-01",
    "end_date": "2025-12-31", "nature": "CLOSED", "income": {"sales_goods": "6900000"},
    "balance": {}, "cashflow": {}, "notes": {}, "documents": {},
}


@pytest.mark.parametrize(("kind", "figures", "expected"), [
    ("INDIVIDUAL", {"individual_profile": "SALARIE", "salary_income": 371000}, "371 000"),
    ("INDIVIDUAL", {"individual_profile": "INDEPENDANT", "activity_turnover": 623000,
                    "activity_expenses": 78000}, "623 000"),
    ("INDIVIDUAL", {"individual_profile": "MIXTE", "salary_income": 271000,
                    "activity_turnover": 510000, "activity_expenses": 86000}, "271 000"),
    ("PROFESSIONAL", {"members_count": 16, "active_contributing_members": 15,
                      "collective_contributions": 357000}, "357 000"),
    ("CORPORATE", {"turnover": 1031000, "cogs": 348000,
                   "analysis_details": {"statement_basis": "RECONSTITUTED"}}, "1 031 000"),
    ("CORPORATE", {"reference_period": "ANNUAL",
                   "analysis_details": {"statement_basis": "STATEMENTS",
                                        "financial_statements": [STATEMENT]}}, "6 900 000"),
], ids=["salaire", "activite", "mixte", "groupement", "entreprise-reconstituee", "entreprise-etats"])
def test_each_analysis_path_is_printed(tenant_a, application, analyst, kind, figures, expected):
    with tenant_context(tenant_a.pk):
        client = application.client
        client.client_type = kind
        client.save(update_fields=["client_type"])
        analysis = FinancialAnalysis.objects.create(
            tenant=tenant_a, application=application, is_reference=True, strengths="Flux de recette vérifiés",
            recommended_conditions="Contrôle des encaissements", **figures,
        )
        analysis.refresh_from_db()
        metrics = compute_metrics(analysis, AnalysisThreshold.for_application(application),
                                  recalculate_installment=True)
    pdf = download(analyst, application)
    content = printed_text(pdf)
    assert f"{expected} xof" in content
    for key in ("repayment_capacity", "total_cash_effort", "safety_margin"):
        value = metrics[key]
        digits = 0 if value == value.to_integral_value() else 2
        assert f"{value:,.{digits}f} xof".replace(",", " ") in content
    assert "flux de recette vérifiés" in content
    assert "contrôle des encaissements" in content
    assert "échéancier prévisionnel" in content
    bookmarks = [item for item in pdf.outline if isinstance(item, dict)]
    titles = [item.title for item in bookmarks]
    assert titles[:2] == ["Synthèse du dossier", "Analyse financière"]
    assert titles[-1] == "Échéancier prévisionnel"
    pages = [pdf.get_destination_page_number(item) for item in bookmarks]
    assert pages == sorted(pages) and pages[0] == 0


def test_dossier_reader_needs_permission_and_filiale(tenant_a, tenant_b, application):
    denied = reader_for(tenant_a)
    outside = reader_for(tenant_b, "view_creditapplication", "view_financialanalysis")
    assert denied.get(export_url(application)).status_code == 403
    assert outside.get(export_url(application)).status_code == 404


def test_restricted_reader_has_no_financial_data_even_in_summary(tenant_a, application):
    with tenant_context(tenant_a.pk):
        client = application.client
        client.national_id = "DEMO-IDENTITE-CONFIDENTIELLE"
        client.birth_date = date(1995, 6, 21)
        client.spouse_last_name = "Conjointdeverification"
        client.save(update_fields=["national_id", "birth_date", "spouse_last_name"])
        FinancialAnalysis.objects.create(
            tenant=tenant_a, application=application, individual_profile="SALARIE",
            salary_income=891234, strengths="Appréciation confidentielle",
        )
    content = printed_text(download(reader_for(tenant_a, "view_creditapplication"), application))
    assert "dossier de crédit" in content and "échéancier prévisionnel" in content
    assert "891 234" not in content and "appréciation confidentielle" not in content
    assert "analyse financière" not in content and "avis financier de référence" not in content
    assert "21/06/1995" not in content and "demo-identite-confidentielle" not in content
    assert "conjointdeverification" not in content


def test_branded_and_unbranded_pdf(tenant_a, application, analyst, settings, tmp_path):
    settings.MEDIA_ROOT = tmp_path
    tenant_a.brand_primary = "#FEFCF1"
    tenant_a.brand_secondary = "#FFFFEF"
    tenant_a.brand_accent = "#FAFAF0"
    tenant_a.save()
    unbranded = download(analyst, application)
    assert "filiale a" in printed_text(unbranded)
    assert not any(page.images for page in unbranded.pages)
    assert max(cover_title_rgb(unbranded.pages[0])) < 0.2
    png = io.BytesIO()
    Image.new("RGB", (27, 17), "#124847").save(png, format="PNG")
    tenant_a.brand_primary = "#10282A"
    tenant_a.logo.save("recette.png", ContentFile(png.getvalue()))
    branded = download(analyst, application)
    assert any(page.images for page in branded.pages)
    assert min(cover_title_rgb(branded.pages[0])) > 0.9


def test_reference_in_summary_and_draft_in_financial_chapter(tenant_a, application, analyst):
    with tenant_context(tenant_a.pk):
        for is_draft, salary, advice in [(False, 475121, "FAVORABLE"), (True, 845699, "UNFAVORABLE")]:
            FinancialAnalysis.objects.create(
                tenant=tenant_a, application=application, individual_profile="SALARIE",
                salary_income=salary, recommendation=advice, is_reference=not is_draft, is_draft=is_draft,
            )
    pdf = download(analyst, application)
    summary = pdf.pages[0].extract_text().casefold()
    assert "favorable" in summary and "défavorable" not in summary
    assert "475 121" in summary and "845 699" not in summary
    analyses = [item.title for group in pdf.outline if isinstance(group, list) for item in group]
    assert analyses[0].startswith("Analyse de référence") and analyses[1].startswith("Brouillon")


def test_recorded_schedule_and_long_comments_survive_pagination(tenant_a, application, analyst):
    with tenant_context(tenant_a.pk):
        FinancialAnalysis.objects.create(
            tenant=tenant_a, application=application, individual_profile="SALARIE", salary_income=520000,
            comment="Début de la note. " + ("Suivi des garanties et des encaissements. " * 210) + "Fin de la note.",
        )
        loan = Loan.objects.create(
            tenant=tenant_a, application=application, principal=600000, interest_rate=12, duration_months=6,
            disbursed_at=date(2027, 1, 15), first_due_date=date(2027, 2, 15),
        )
        Installment.objects.create(
            tenant=tenant_a, loan=loan, number=1, due_date=date(2027, 2, 15),
            principal_due=100000, interest_due=6743, total_due=106743, status=Installment.Status.PAID,
        )
    content = printed_text(download(analyst, application))
    assert "début de la note" in content and "fin de la note" in content
    assert content.count("encaissements.") == 210
    assert "échéancier du prêt" in content and "échéancier prévisionnel" not in content
    assert "106 743" in content and "payée" in content
