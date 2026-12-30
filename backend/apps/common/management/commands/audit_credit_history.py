"""Inventaire de reprise par filiale et devise, sans lecture de fichiers ni appel au CBS."""

import json
import re
from collections import Counter

from django.core.management.base import BaseCommand, CommandError
from django.db import connection, transaction
from django.db.models import Exists, F, OuterRef, Q, Sum

from apps.collections.models import CollectionCase, LoanRestructure, WriteOff
from apps.corebanking.models import PortfolioImportLine
from apps.corebanking.settlement import confirmed_terms_match
from apps.credits.analysis_details import debt_service_metrics
from apps.credits.local_statement_models import LocalLoanStatement
from apps.credits.models import CreditApplication, FinancialAnalysis, Installment, Loan
from apps.guarantees.models import DationAsset, DationFee, DationRequest, Guarantee
from apps.tenants.models import Tenant


def issues(tenant):
    analyses = FinancialAnalysis.all_tenants.filter(tenant=tenant).values_list(
        "pk",
        "application_id",
        "application__currency",
        "analysis_details",
        "existing_debt_monthly",
        "ongoing_credit_balance",
        "active_loans_count",
    )
    for pk, app, iso, details, declared, balance, active_count in analyses.iterator():
        metrics = debt_service_metrics(details if isinstance(details, dict) else {}, declared, balance, active_count)
        if metrics.get("debt_details_complete") is False:
            yield "DETTE_SERVICE_INCONNU", iso, app, pk
        elif metrics.get("debt_service_reconciled") is False:
            yield "DETTE_SERVICE_NON_RAPPROCHE", iso, app, pk
        if metrics.get("external_service_unverified_rows"):
            yield "DETTE_SERVICE_SANS_JUSTIFICATIF", iso, app, pk

    apps = CreditApplication.all_tenants.filter(tenant=tenant)
    loans = Loan.all_tenants.filter(tenant=tenant)
    installments = Installment.all_tenants.filter(tenant=tenant)
    later_due_at_earlier_rank = installments.filter(
        loan_id=OuterRef("loan_id"), number__lt=OuterRef("number"), due_date__gt=OuterRef("due_date"),
    )
    lines = PortfolioImportLine.all_tenants.filter(
        tenant=tenant, loan_id=OuterRef("pk"), state__in=["CREATED", "UPDATED"]
    )
    imported = loans.filter(cbs_disbursement_status="IMPORTED")
    losses = WriteOff.all_tenants.filter(tenant=tenant)
    restructures = LoanRestructure.all_tenants.filter(tenant=tenant)
    guarantees = Guarantee.all_tenants.filter(
        tenant=tenant, status__in=["PENDING", "ACTIVE"]
    )
    dations = DationRequest.all_tenants.filter(tenant=tenant)
    statements = LocalLoanStatement.all_tenants.filter(tenant=tenant)
    funded = loans.filter(cbs_disbursement_status="CONFIRMED").values_list(
        "pk",
        "application_id",
        "application__currency",
        "application__cbs_settlement",
        "cbs_disbursement_payload",
    )
    for pk, app, iso, state, payload in funded.iterator():
        state = state if isinstance(state, dict) else {}
        evidence = state.get("reconciliations") or []
        manual = any(
            isinstance(row, dict)
            and row.get("funded")
            and row.get("schedule_verified")
            and row.get("net_received") is not None
            and row.get("fees_charged") is not None
            and row.get("document")
            and row.get("sha256")
            for row in evidence
        )
        automated = False
        if not manual and isinstance(payload, dict):
            try:
                automated = confirmed_terms_match(state, payload)
            except (KeyError, TypeError, ValueError):
                pass
        if not (manual or automated):
            yield "DECAISSEMENT_SANS_CONSTAT_FLUX", iso, app, pk
    # Each queryset has a single source row per finding. Only technical identifiers are returned.
    app_fields = ("currency", "pk", "pk")
    loan_fields = ("application__currency", "application_id", "pk")
    op_fields = ("loan__application__currency", "loan__application_id", "pk")
    dation_line_fields = ("dation__cbs_currency", "dation__application_id", "pk")
    checks = (
        (
            "ECHEANCE_MONTANTS_INCOHERENTS",
            installments.filter(
                Q(principal_due__lt=0) | Q(interest_due__lt=0) | Q(savings_due__lt=0)
                | ~Q(total_due=F("principal_due") + F("interest_due") + F("savings_due"))
            ),
            op_fields,
        ),
        ("ECHEANCE_DATE_INVERSEE", installments.filter(Exists(later_due_at_earlier_rank)), op_fields),
        (
            "PLAFOND_CBS_NON_QUALIFIE",
            apps.filter(client__cbs_credit_limit__isnull=False).filter(
                Q(client__cbs_limit_currency="")
                | Q(client__cbs_limit_as_of=None)
                | ~Q(client__cbs_limit_currency=F("currency"))
            ),
            app_fields,
        ),
        (
            "GARANTIE_DEVISE_INCONNUE_OU_DIFFERENTE",
            guarantees.filter(
                Q(valuation_currency="")
                | (
                    Q(application__isnull=False)
                    & ~Q(valuation_currency=F("application__currency"))
                )
            ),
            loan_fields,
        ),
        (
            "DATION_CREANCE_DEVISE",
            dations.filter(
                Q(cbs_currency="")
                | (
                    Q(application__isnull=False)
                    & ~Q(cbs_currency=F("application__currency"))
                )
            ),
            ("cbs_currency", "application_id", "pk"),
        ),
        (
            "DATION_ENCOURS_SIMULE",
            dations.filter(cbs_raw__simulated=True),
            ("cbs_currency", "application_id", "pk"),
        ),
        (
            "DATION_BIEN_DEVISE",
            DationAsset.all_tenants.filter(tenant=tenant).filter(
                Q(currency="")
                | ~Q(currency=F("dation__cbs_currency"))
                | (
                    Q(guarantee__isnull=False)
                    & ~Q(currency=F("guarantee__valuation_currency"))
                )
            ),
            dation_line_fields,
        ),
        (
            "DATION_FRAIS_DEVISE",
            DationFee.all_tenants.filter(tenant=tenant).filter(
                Q(currency="") | ~Q(currency=F("dation__cbs_currency"))
            ),
            dation_line_fields,
        ),
        ("REPRISE_SANS_LIGNE_RAPPROCHEE", imported.filter(~Exists(lines)), loan_fields),
        ("DECAISSEMENT_LOCAL_A_RAPPROCHER", loans.filter(cbs_disbursement_status="LOCAL", local_funding_posting__isnull=True), loan_fields),
        (
            "REPRISE_CAPITAL_ECHEANCIER",
            imported.annotate(
                schedule_capital=Sum("installments__principal_due")
            ).filter(
                Q(schedule_capital__isnull=True) | ~Q(schedule_capital=F("principal"))
            ),
            loan_fields,
        ),
        (
            "IMPAYES_SANS_OBSERVATION",
            CollectionCase.all_tenants.filter(
                tenant=tenant,
                overdue_amount__gt=0,
                loan__performance_observations__isnull=True,
            ).exclude(stage="CLOSED"),
            op_fields,
        ),
        (
            "RESTRUCTURATION_CAPITAL_SANS_PREUVE",
            restructures.exclude(status__in=["REJECTED", "CANCELLED"]).exclude(
                proposed_schedule__has_key="balance_evidence"
            ),
            op_fields,
        ),
        (
            "RESTRUCTURATION_EXECUTION_NON_RAPPROCHEE",
            restructures.filter(status__in=["APPLIED", "CONFIRMED"]).exclude(
                postings__kind="RESTRUCTURE"
            ),
            op_fields,
        ),
        (
            "PERTE_CAPITAL_SANS_PREUVE",
            losses.filter(status__in=["AUTHORIZED", "APPLIED", "BOOKED"]).exclude(
                balance_evidence__has_key="approved"
            ),
            op_fields,
        ),
        (
            "PERTE_ECRITURE_ABSENTE",
            losses.filter(status__in=["APPLIED", "BOOKED"]).exclude(
                postings__kind="LOSS"
            ),
            op_fields,
        ),
        (
            "RELEVE_LOCAL_VERSION_OU_DEVISE",
            statements.filter(
                Q(evidence__is_deleted=True)
                | ~Q(currency=F("loan__application__currency"))
                | ~Q(evidence_version=F("evidence__version"))
                | Q(evidence_sha256="")
                | ~Q(evidence_sha256=F("evidence__sha256"))
            ),
            op_fields,
        ),
    )
    for code, records, fields in checks:
        for currency, app, subject in (
            records.order_by("pk").values_list(*fields).iterator(chunk_size=1000)
        ):
            yield code, currency, app, subject


class Command(BaseCommand):
    help = "Inventorie en lecture seule les données historiques de crédit à rapprocher. Sortie JSON par ligne."

    def add_arguments(self, parser):
        parser.add_argument(
            "--tenant",
            help="Code de filiale. Par défaut toutes les filiales de la base.",
        )
        parser.add_argument("--currency", help="Code ISO de trois lettres ou INCONNUE.")
        parser.add_argument(
            "--details",
            action="store_true",
            help="Ajouter l’UUID du dossier et de la ligne à rapprocher.",
        )

    def handle(self, *args, **options):
        selected = (options["currency"] or "").upper()
        if (
            selected
            and selected != "INCONNUE"
            and not re.fullmatch("[A-Z]{3}", selected)
        ):
            raise CommandError("Devise invalide.")
        nested = connection.in_atomic_block
        with transaction.atomic():
            if connection.vendor == "postgresql" and not nested:
                with connection.cursor() as cursor:
                    cursor.execute(
                        "SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"
                    )
            tenants = Tenant.objects.order_by("code")
            if options["tenant"]:
                tenants = tenants.filter(code=options["tenant"])
                if not tenants.exists():
                    raise CommandError("Filiale introuvable.")
            for tenant in tenants:
                counts = Counter()
                for code, iso, app, subject in issues(tenant):
                    currency = (
                        iso
                        if isinstance(iso, str) and re.fullmatch("[A-Z]{3}", iso)
                        else "INCONNUE"
                    )
                    if selected and selected != currency:
                        continue
                    counts[currency, code] += 1
                    if options["details"]:
                        self.write(
                            "ligne",
                            tenant.code,
                            currency,
                            code,
                            dossier=str(app) if app else None,
                            objet=str(subject),
                        )
                for (currency, code), count in sorted(counts.items()):
                    self.write("synthese", tenant.code, currency, code, nombre=count)
                self.write(
                    "fin_filiale",
                    tenant.code,
                    selected or None,
                    None,
                    signalements=sum(counts.values()),
                )

    def write(self, kind, tenant, currency, code, **extra):
        self.stdout.write(
            json.dumps(
                dict(
                    type=kind, filiale=tenant, devise=currency, controle=code, **extra
                ),
                ensure_ascii=False,
            )
        )
