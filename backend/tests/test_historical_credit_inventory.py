import json
from datetime import date, timedelta
from io import StringIO

import pytest
from django.core.management import call_command
from django.db import connection
from django.test.utils import CaptureQueriesContext

from apps.collections.models import CollectionCase, LoanRestructure, WriteOff
from apps.common.tenancy import tenant_context
from apps.credits.models import FinancialAnalysis, Installment
from apps.guarantees.models import DationAsset, DationRequest, Guarantee
from tests.test_restructure_writeoff_decision import _loan


def inventory(*options):
    output = StringIO()
    call_command("audit_credit_history", *options, stdout=output)
    return [json.loads(line) for line in output.getvalue().splitlines()]


@pytest.mark.django_db
def test_inventory_identifies_invalid_saved_installments_without_rewriting_them(tenant_a, product_a, client_a):
    with tenant_context(tenant_a.pk):
        loan = _loan(tenant_a, product_a, client_a, ref="RANG-HISTORIQUE")
        first = loan.installments.order_by("number").first()
        rank = loan.installments.order_by("-number").first().number + 1
        bad = Installment.objects.create(
            tenant=tenant_a, loan=loan, number=rank, due_date=first.due_date - timedelta(days=1),
            principal_due=-110, interest_due=0, savings_due=0, total_due=-110,
        )
        records = inventory("--tenant", tenant_a.code, "--details")
        assert {row["controle"] for row in records if row.get("objet") == str(bad.pk)} == {
            "ECHEANCE_MONTANTS_INCOHERENTS", "ECHEANCE_DATE_INVERSEE",
        }
        bad.refresh_from_db()
        assert bad.principal_due == -110


@pytest.mark.django_db
def test_post_migration_inventory_read_only_and_scope(
    tenant_a, tenant_b, client_a, product_a
):
    with tenant_context(tenant_a.pk):
        loan = _loan(tenant_a, product_a, client_a, ref="REFERENCE-PRIVEE")
        loan.cbs_disbursement_status = "IMPORTED"
        loan.save(update_fields=["cbs_disbursement_status"])
        app = loan.application
        app.currency = "EUR"
        app.save(update_fields=["currency"])
        analysis = FinancialAnalysis.objects.create(tenant=tenant_a, application=app)
        historical = {
            "external_credits": [
                {
                    "institution": "DONNEE CONFIDENTIELLE",
                    "status": "ACTIVE",
                    "outstanding": "150000",
                }
            ]
        }
        FinancialAnalysis.objects.filter(pk=analysis.pk).update(
            analysis_details=historical, existing_debt_monthly=0
        )
        Guarantee.objects.create(
            tenant=tenant_a,
            application=app,
            client=client_a,
            guarantee_type="PLEDGE",
            status="ACTIVE",
            valuation_currency="XOF",
            expertise_value=1000000,
        )
        case = CollectionCase.objects.create(
            tenant=tenant_a, loan=loan, overdue_amount=800
        )
        WriteOff.objects.create(
            tenant=tenant_a,
            case=case,
            loan=loan,
            amount=12000,
            write_off_date=date.today(),
            status="APPLIED",
            reason="secret",
        )
        LoanRestructure.objects.create(
            tenant=tenant_a,
            loan=loan,
            case=case,
            status="APPLIED",
            effective_date=date.today(),
            previous_duration_months=12,
            new_duration_months=24,
            previous_rate=12,
            new_rate=8,
            outstanding_principal=12000,
        )
        dation = DationRequest.objects.create(
            tenant=tenant_a,
            client=client_a,
            application=app,
            cbs_currency="EUR",
            cbs_raw={"simulated": True},
        )
        DationAsset.objects.create(
            tenant=tenant_a, dation=dation, currency="XOF", value=1000
        )
        with CaptureQueriesContext(connection) as trace:
            report = inventory(
                "--tenant", tenant_a.code, "--currency", "EUR", "--details"
            )
        assert not any(
            q["sql"]
            .lstrip()
            .upper()
            .startswith(("INSERT", "UPDATE", "DELETE", "TRUNCATE"))
            for q in trace
        )
        details = [row for row in report if row["type"] == "ligne"]
        observed = {row["controle"] for row in details}
        assert {
            "DETTE_SERVICE_INCONNU",
            "GARANTIE_DEVISE_INCONNUE_OU_DIFFERENTE",
            "DATION_BIEN_DEVISE",
            "DATION_ENCOURS_SIMULE",
            "REPRISE_SANS_LIGNE_RAPPROCHEE",
            "PERTE_ECRITURE_ABSENTE",
            "RESTRUCTURATION_CAPITAL_SANS_PREUVE",
            "RESTRUCTURATION_EXECUTION_NON_RAPPROCHEE",
            "IMPAYES_SANS_OBSERVATION",
        } <= observed
        assert "REPRISE_CAPITAL_ECHEANCIER" not in observed
        assert {row["dossier"] for row in details} == {str(app.pk)}
        assert all(
            row["devise"] == "EUR" and row["filiale"] == tenant_a.code for row in report
        )
        assert (
            "CONFIDENTIELLE" not in str(report)
            and "PRIVEE" not in str(report)
            and "secret" not in str(report)
        )
        assert inventory("--tenant", tenant_b.code)[-1]["signalements"] == 0
        assert (
            inventory("--tenant", tenant_a.code, "--currency", "USD")[-1][
                "signalements"
            ]
            == 0
        )
        summary = inventory("--tenant", tenant_a.code)
        assert all("dossier" not in row and "objet" not in row for row in summary)

        # Les anciens tableaux et une dette active sans identifiant suivent le
        # même calcul à l'inventaire de reprise et à la décision du comité.
        for recorded in (
            {"external_credits": [{"status": "ACTIVE"}]},
            {"external_credits": [], "debts": [{"outstanding": "150000", "monthly_payment": "0"}]},
            {"external_credits": []},
        ):
            FinancialAnalysis.objects.filter(pk=analysis.pk).update(
                analysis_details=recorded, existing_debt_monthly=0, ongoing_credit_balance=150000,
            )
            result = inventory("--tenant", tenant_a.code, "--currency", "EUR", "--details")
            assert any(item.get("controle") == "DETTE_SERVICE_INCONNU"
                       and item.get("objet") == str(analysis.pk) for item in result)
