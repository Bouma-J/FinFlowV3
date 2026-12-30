"""Du document contractuel signé aux échéances réellement comptabilisées."""
from datetime import date, datetime, timezone as utc
from decimal import Decimal
from io import BytesIO, StringIO

import pytest
from django.core.files.base import ContentFile
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.utils import timezone
from docx import Document
from openpyxl import Workbook, load_workbook

from apps.common.tenancy import tenant_context
from apps.configuration.services import context_for, resolve_context
from apps.contracts.context import build_context, fmt_amount_words, fmt_date, fmt_money, fmt_rate
from apps.contracts.models import ContractTemplate, GeneratedContract
from apps.credits.models import Loan
from apps.credits.simulation import validate_setup_rows
from tests.setup_helpers import prepare_setup
from tests.test_cbs_disbursement import (
    agency_a, approved_app, authenticated, cbs_connector, change_execution_mode,
    connector_admin, officer,
)


pytestmark = pytest.mark.django_db
START = date(2026, 12, 29)


def test_written_amount_and_rate_keep_subunits():
    assert fmt_rate(Decimal("12.125")) == "12.125"
    assert fmt_amount_words(Decimal("125.05"), "EUR") == "cent vingt-cinq virgule zéro cinq EUR"


def make_template(application, engine):
    buf = BytesIO()
    if engine == "XLSX":
        book = Workbook()
        book.active.append(["{{ premiere_echeance }}", "{{ derniere_echeance }}", "{{ total_interets }}",
                            "{{ total_a_rembourser }}", "{{ date_mise_a_disposition }}"])
        book.save(buf)
    else:
        doc = Document()
        doc.add_paragraph("{% for ligne in echeancier %}{{ ligne.numero }}|{{ ligne.date }}|{{ ligne.capital }}|"
                          "{{ ligne.interet }}|{{ ligne.epargne }}|{{ ligne.total }}|{{ ligne.solde }}#{% endfor %}")
        doc.save(buf)
    return ContractTemplate.objects.create(
        tenant=application.tenant, name=f"Échéancier {engine}", engine=engine,
        category="LOAN", is_required=True, file=ContentFile(buf.getvalue(), name=f"echeancier.{engine.lower()}"),
    )


def issue(api, application, engine):
    tpl = make_template(application, engine)
    response = api.post("/api/v1/generated-contracts/generate/?sync=1", {
        "application": str(application.pk), "template": str(tpl.pk),
    }, format="json")
    assert response.status_code == 201, response.data
    contract = GeneratedContract.objects.get(pk=response.data["id"])
    upload = api.post(f"/api/v1/generated-contracts/{contract.pk}/upload_signed/", {
        "signed_file": SimpleUploadedFile("signe.pdf", b"%PDF-1.4 recette", content_type="application/pdf"),
        "signature_date": START.isoformat(),
    })
    assert upload.status_code == 200, upload.data
    return contract


@pytest.mark.parametrize("engine,mechanism,frequency,principal,months,first,count", [
    ("LEGACY", "DEGRESSIVE", "WEEKLY", "10000", 24, date(2027, 1, 5), 104),
    ("LEGACY", "DEGRESSIVE", "DAILY", "200000", 1, date(2027, 1, 2), 30),
    ("LEGACY", "IN_FINE", "MONTHLY", "12000", 3, date(2027, 1, 29), 3),
    *[("CONFIGURED", mechanism, "MONTHLY", "100000", 6, date(2027, 1, 29), 1 if mechanism == "BULLET" else 6)
      for mechanism in ("DEGRESSIVE", "CONSTANT", "IN_FINE", "BULLET")],
])
def test_signed_documents_match_every_saved_payment(
    engine, mechanism, frequency, principal, months, first, count,
    approved_app, cbs_connector, connector_admin, monkeypatch, tmp_path, settings,
):
    monkeypatch.setattr(timezone, "now", lambda: datetime(2026, 12, 29, 12, tzinfo=utc.utc))
    settings.MEDIA_ROOT = tmp_path
    app = approved_app
    assert change_execution_mode(connector_admin, cbs_connector, "LOCAL").status_code == 200
    with tenant_context(app.tenant_id):
        app.amount_requested = app.amount_approved = Decimal(principal)
        app.interest_rate = Decimal(0 if engine == "LEGACY" and mechanism == "IN_FINE" else 12)
        app.duration_months, app.periodicity, app.repayment_mechanism = months, frequency, mechanism
        app.first_due_date = first
        if engine == "CONFIGURED":
            config = resolve_context(app.tenant_id, context_for(app))
            config["simulation"]["conventions"].update(engine=engine, day_count="ACT360", amount_step="0.01")
            app.configuration_snapshot = config
        app.save()
        word = issue(connector_admin, app, "DOCX")
        excel = issue(connector_admin, app, "XLSX")
        schedule_url = f"/api/v1/credit-applications/{app.pk}/schedule/"
        preview = connector_admin.get(schedule_url)
        assert preview.status_code == 200, preview.data
        assert [fmt_date(date.fromisoformat(row["due_date"])) for row in preview.data["rows"]] == [
            row["date"] for row in word.context_snapshot["echeancier"]
        ]
        if mechanism == "BULLET":
            reference = word.context_snapshot.copy()
            # Une version ancienne signée affiche la première date nominale au
            # lieu de l'échéance unique. La revue exige une nouvelle version.
            old = dict(reference, premiere_echeance=fmt_date(first))
            old.pop("setup_schedule")
            old.pop("rendered_variables")
            GeneratedContract.objects.filter(pk=word.pk).update(context_snapshot=old)
            review = connector_admin.post(f"/api/v1/credit-applications/{app.pk}/setup-review/", {}, format="json")
            assert review.status_code == 400 and "rectifier" in str(review.data)
            assert not Loan.objects.filter(application=app).exists()
            replacement = connector_admin.post("/api/v1/generated-contracts/generate/?sync=1", {
                "application": str(app.pk), "template": str(word.template_id), "replaces": str(word.pk),
                "revision_reason": "Alignement de la date unique d'échéance après revue",
            }, format="json")
            assert replacement.status_code == 201, replacement.data
            word.refresh_from_db()
            assert word.status == "CANCELLED" and word.signed_file
            word = GeneratedContract.objects.get(pk=replacement.data["id"])
            signed = connector_admin.post(f"/api/v1/generated-contracts/{word.pk}/upload_signed/", {
                "signed_file": SimpleUploadedFile("signe.pdf", b"%PDF-1.4 recette", content_type="application/pdf"),
                "signature_date": START.isoformat(),
            })
            assert signed.status_code == 200, signed.data
        executor = prepare_setup(app)
        assert word.context_snapshot["setup_schedule"] == excel.context_snapshot["setup_schedule"] == app.setup_authorization["schedule"]
        response = authenticated(executor).post(f"/api/v1/credit-applications/{app.pk}/disburse/",
                                                {"expected_mode": "LOCAL"}, format="json")
        assert response.status_code == 200, response.data
        loan = Loan.objects.get(application=app)
        installments = list(loan.installments.order_by("number"))
        assert len(installments) == count
        dates = [item.due_date for item in installments]
        assert dates == sorted(dates)
        assert dates[0] == loan.first_due_date
        assert sum(item.principal_due for item in installments) == loan.principal == Decimal(principal)
        interest = sum(item.interest_due for item in installments)
        if engine == "CONFIGURED" and mechanism in ("BULLET", "DEGRESSIVE"):
            assert interest == Decimal("6066.67" if mechanism == "BULLET" else "3563.00")
        if frequency == "DAILY":
            assert dates[-2:] == [date(2027, 2, 1)] * 2
            assert app.last_due_date == dates[-1]
        if frequency == "WEEKLY":
            assert all(row.principal_due > 0 for row in installments)
        if engine == "LEGACY" and mechanism == "IN_FINE":
            from apps.reporting.services import portfolio_kpis
            assert all(row.total_due == 0 and row.status == "PAID" for row in installments[:-1])
            assert installments[-1].total_due == loan.principal and installments[-1].status == "PENDING"
            loan.installments.filter(total_due=0).update(status="OVERDUE")
            indicators = portfolio_kpis(Loan.objects.filter(pk=loan.pk), loan.installments.all())
            assert indicators["overdue_installments"] == 0 and indicators["outstanding"] == loan.principal
        expected_rows, balance = [], loan.principal
        for item in installments:
            assert min(item.principal_due, item.interest_due, item.savings_due) >= 0
            balance -= item.principal_due
            assert balance >= 0 and item.total_due == item.principal_due + item.interest_due + item.savings_due
            expected_rows.append("|".join([str(item.number), fmt_date(item.due_date), fmt_money(item.principal_due),
                fmt_money(item.interest_due), fmt_money(item.savings_due), fmt_money(item.total_due), fmt_money(balance)]))
        assert balance == 0
        with word.file.open("rb") as stream:
            actual_rows = Document(stream).paragraphs[0].text.rstrip("#").split("#")
        assert actual_rows == expected_rows
        with excel.file.open("rb") as stream:
            values = next(load_workbook(stream).active.values)
        assert values == (fmt_date(dates[0]), fmt_date(dates[-1]), fmt_money(interest),
                          fmt_money(sum(item.total_due for item in installments)), fmt_date(START))
        app.refresh_from_db()
        assert build_context(app)["echeancier"] == word.context_snapshot["echeancier"]
        # Un ancien scan divergent reste intact et le rapprochement cite son dossier.
        if mechanism == "BULLET":
            from tests.test_credit_dossier_export_pdf import download, printed_text
            printed = printed_text(download(connector_admin, app))
            assert fmt_date(first) not in printed and fmt_date(dates[0]) in printed
            previous = word.context_snapshot.copy()
            previous.pop("setup_schedule")
            previous.pop("rendered_variables")
            previous["total_interets"] = "5 980"
            word.context_snapshot = previous
            word.save(update_fields=["context_snapshot"])
            output = StringIO()
            call_command("review_signed_credit_schedules", tenant=app.tenant.code, stdout=output)
            assert app.reference in output.getvalue() and "1 à rapprocher" in output.getvalue()
            word.refresh_from_db()
            assert word.status == "SIGNED" and word.context_snapshot == previous


@pytest.mark.parametrize("changed", [
    {"principal": "-1.00"}, {"interest": "NaN"}, {"savings": "-0.01"}, {"institution_due": "11"},
    {"total": "11"}, {"principal": "9.00", "institution_due": "9.00", "total": "9.00", "balance": "1"},
    {"due_date": START}, {"number": 2},
])
def test_invalid_reserved_rows_cannot_be_booked(changed):
    row = {"number": 1, "due_date": date(2027, 1, 1), "principal": "10", "interest": "0", "savings": "0",
           "institution_due": "10", "total": "10", "balance": "0"}
    with pytest.raises(ValueError):
        validate_setup_rows(Decimal(10), START, [dict(row, **changed)])
