"""Import du portefeuille CBS existant (première connexion / relance)."""
from __future__ import annotations

import csv
import io
import logging
import re
from uuid import uuid4
import unicodedata
from datetime import date, datetime, time
from decimal import Decimal, InvalidOperation

from django.db import transaction
from django.db.models import F, Q, Value, TextField
from django.db.models.functions import Concat
from django.utils import timezone
from rest_framework.exceptions import ValidationError

from apps.catalog.models import CreditProduct, LoanPeriodicity, RepaymentMethod
from apps.clients.models import Client
from apps.common.tenancy import get_current_tenant_id, tenant_context
from apps.credits.models import CreditApplication, Installment, Loan, Periodicity, RepaymentMechanism
from apps.tenants.models import Agency, Tenant

from .models import CoreBankingConnector, PortfolioImportLine
from .services import (
    CoreBankingError,
    credit_snapshot_from_cbs_row,
    _parse_schedule_date, _is_paid_schedule_status, _normalize_status_token,
    _OPEN_INSTALLMENT_STATUSES, _datas_looks_like_schedule, _datas_looks_like_loans, _credit_rows_for_loan,
    get_loan_status,
    list_cbs_outstanding_credits,
    resolve_active_connector,
)

logger = logging.getLogger("finflow")

MAX_DOSSIER_REFS = 5000
_REF_HEADER_TOKENS = {
    "numero",
    "n",
    "no",
    "n°",
    "dossier",
    "reference",
    "ref",
    "refdemande",
    "ref_demande",
    "numdemande",
    "numcontrat",
    "contrat",
    "demande",
    "credit",
    "pret",
    "loan",
    "loan_ref",
}


def is_live_cbs_connector(connector: CoreBankingConnector | None) -> bool:
    if connector is None or not connector.is_active:
        return False
    rules = connector.mapping_rules or {}
    if rules.get("force_simulate"):
        return False
    mode = str((rules.get("disbursement") or {}).get("mode") or "").upper()
    if mode == "LOCAL":
        return False
    return bool((connector.base_url or "").strip())


def _blank(value) -> str:
    text = str(value or "").strip()
    if text.upper() in {"", "N/A", "NA", "EMPTY"}:
        return ""
    return text


def _normalize_header_token(value: str) -> str:
    raw = unicodedata.normalize("NFKD", (value or "").strip().lower())
    raw = "".join(ch for ch in raw if not unicodedata.combining(ch))
    return "".join(ch for ch in raw if ch.isalnum() or ch in {"_", "°"})


def _cell_ref(value) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return ""
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    if isinstance(value, int):
        return str(value)
    return _blank(value)


def _is_header_cell(value: str) -> bool:
    token = _normalize_header_token(value)
    if not token:
        return False
    if token in _REF_HEADER_TOKENS:
        return True
    return token in {"numerodedossier", "numerodedossiercbs", "numerodecontrat", "referencedossier"}


def _file_refs(values) -> list[str]:
    refs = []
    for raw in values:
        ref = _cell_ref(raw)
        if not ref or (not refs and _is_header_cell(ref)):
            continue
        refs.append(ref)
        if len(refs) > MAX_DOSSIER_REFS:
            raise ValueError(f"Le lot dépasse {MAX_DOSSIER_REFS} lignes. Scindez le fichier avant de le soumettre.")
    return refs


def parse_cbs_dossier_refs(file_obj) -> list[str]:
    """
    Lit un Excel / CSV / texte : un numéro de dossier CBS par ligne
    (1re colonne). La première ligne d'en-tête est ignorée.
    """
    name = (getattr(file_obj, "name", "") or "").lower()
    if hasattr(file_obj, "seek"):
        file_obj.seek(0)
    if name.endswith(".xlsx"):
        refs = _parse_xlsx_dossier_refs(file_obj)
    else:
        refs = _parse_text_dossier_refs(file_obj)
    if not refs:
        raise ValueError(
            "Aucun numéro de dossier trouvé dans le fichier. "
            "Mettez un numéro CBS par ligne (1re colonne)."
        )
    return refs


def _parse_xlsx_dossier_refs(file_obj) -> list[str]:
    from openpyxl import load_workbook

    workbook = load_workbook(file_obj, read_only=True, data_only=True)
    try:
        sheet = workbook.active
        return _file_refs(row[0] for row in sheet.iter_rows(min_col=1, max_col=1, values_only=True))
    finally:
        workbook.close()


def _parse_text_dossier_refs(file_obj) -> list[str]:
    raw = file_obj.read()
    if isinstance(raw, bytes):
        text = raw.decode("utf-8-sig", errors="replace")
    else:
        text = str(raw or "")
    sample = text.lstrip()
    delimiter = ";" if sample[:200].count(";") > sample[:200].count(",") else ","
    reader = csv.reader(io.StringIO(text), delimiter=delimiter)
    return _file_refs(row[0] for row in reader if row)


def _one(queryset, description):
    matches = list(queryset[:2])
    if len(matches) != 1:
        raise CoreBankingError(f"{description} : correspondance absente ou ambiguë.")
    return matches[0]


def _number(value, label, *, places=2, positive=False, maximum=Decimal("1e16")):
    try:
        amount = Decimal(str(value))
        if (not amount.is_finite() or amount < 0 or amount >= maximum or positive and not amount
                or amount != amount.quantize(Decimal(1).scaleb(-places))):
            raise ValueError
        return amount
    except (InvalidOperation, TypeError, ValueError):
        raise CoreBankingError(f"{label} absent ou invalide.") from None


def _source_value(rows, label, *keys, required=True, parse=str):
    values = []
    for row in rows:
        for key in keys:
            value = row.get(key)
            if value is not None and str(value).strip():
                normalized = parse(str(value).strip())
                if normalized is None:
                    raise CoreBankingError(f"{label} invalide.")
                values.append(normalized)
    if not values:
        if required:
            raise CoreBankingError(f"{label} absent de la source CBS.")
        return None
    if any(value != values[0] for value in values):
        raise CoreBankingError(f"{label} contradictoire dans les lignes CBS.")
    return values[0]


def _reference_code(model, choices, value):
    if value in choices.values:
        return value
    return _one(model.objects.filter(Q(code=value) | Q(cbs_code=value)), model._meta.verbose_name).code


def _installment_rows(schedule, principal, first_due, currency):
    if not schedule or not _datas_looks_like_schedule(schedule):
        raise CoreBankingError("Échéancier contractuel CBS absent ou non reconnu.")
    rows = []
    for index, raw in enumerate(schedule, 1):
        if not isinstance(raw, dict):
            raise CoreBankingError("Échéancier illisible.")
        row_currency = _source_value([raw], "Devise d’échéance", "currency", "devise", required=False)
        if row_currency and row_currency != currency:
            raise CoreBankingError("Devise d’échéance incompatible.")
        due = _parse_schedule_date(raw.get("date") or raw.get("dateEcheance") or raw.get("dueDate"))
        capital = _number(raw.get("montantCapital"), "Capital de l’échéance")
        interest = _number(raw.get("montantInteret"), "Intérêts de l’échéance")
        savings = _number(raw.get("montantEpargne", 0), "Épargne de l’échéance")
        total = _number(raw.get("montantTotal"), "Montant de l’échéance")
        if not due or total != capital + interest + savings or rows and due <= rows[-1]["due_date"]:
            raise CoreBankingError("Dates ou ventilation de l’échéancier incohérentes.")
        token = _normalize_status_token(str(raw.get("statut") or raw.get("status") or ""))
        paid_raw = _source_value([raw], "Montant réglé", "montantPaye", "amount_paid", required=False)
        if paid_raw is not None:
            paid = _number(paid_raw, "Montant réglé")
        elif _is_paid_schedule_status(token):
            paid = total
        elif token in _OPEN_INSTALLMENT_STATUSES:
            paid = Decimal("0")
        else:
            raise CoreBankingError("Montant réglé inconnu pour une échéance.")
        if paid > total or (_is_paid_schedule_status(token) and paid != total):
            raise CoreBankingError("Montant réglé incompatible avec l’échéance.")
        state = Installment.Status.PAID if paid == total else Installment.Status.PARTIAL if paid else Installment.Status.PENDING
        rows.append(dict(number=index, due_date=due, principal_due=capital, interest_due=interest,
                         savings_due=savings, total_due=total, amount_paid=paid, status=state))
    if rows[0]["due_date"] != first_due or sum(r["principal_due"] for r in rows) != principal:
        raise CoreBankingError("Échéancier partiel ou incompatible avec le contrat.")
    return rows


def _upsert_loan_from_cbs(tenant, snapshot, status, *, connector, user=None, existing_only=False):
    ref = snapshot["loan_ref"]
    raw = status.get("raw") or {}
    source_rows = [snapshot.get("raw") or snapshot, raw]
    if _datas_looks_like_loans(raw.get("datas") or []) and not _datas_looks_like_schedule(raw["datas"]):
        source_rows.extend(_credit_rows_for_loan(raw, ref))
    ref_fields = ("refDemande", "numDemande", "numContrat", "numeroDemande", "numeroPret", "loan_ref")
    matching_refs = {str(r[k]).strip() for r in source_rows[1:] for k in ref_fields if r.get(k)}
    listed_refs = {str(snapshot[k]).strip() for k in ("loan_ref", "ref_demande", "num_demande", "num_contrat") if snapshot.get(k)}
    if not matching_refs.intersection(listed_refs):
        raise CoreBankingError("La situation CBS ne confirme pas la référence interrogée.")
    refs = listed_refs | matching_refs
    if any(len(key) > 100 for key in refs):
        raise CoreBankingError("Référence bancaire trop longue.")
    # Serialize identity resolution across concurrent imports and connector aliases.
    Tenant.objects.select_for_update().get(pk=tenant.pk)
    known = list(Loan.objects.filter(Q(core_banking_reference__in=refs) | Q(cbs_demande_ref__in=refs)
        | Q(cbs_contract_number__in=refs) | Q(cbs_demande_number__in=refs) | Q(cbs_external_id__in=refs)
    ).select_for_update(of=("self",)).select_related("application")[:2])
    if len(known) > 1:
        raise CoreBankingError("Plusieurs prêts correspondent aux références CBS.")
    existing = known[0] if known else None
    if existing_only and existing is None:
        return None, False
    code = _source_value(source_rows, "Code client", "codeAdherent", "code_adherent")
    client = _one(Client.objects.filter(cbs_client_id=code), "Client CBS")
    iso = _source_value(source_rows, "Devise du contrat", "currency", "devise", "codeDevise", parse=str.upper)
    if not re.fullmatch("[A-Z]{3}", iso):
        raise CoreBankingError("La devise d’origine doit être un code explicite à trois lettres.")
    if existing and (existing.application.client_id != client.id or existing.application.currency != iso):
        raise CoreBankingError("L’identité ou la devise d’un prêt déjà enregistré diffère du CBS.")
    if existing and (existing_only or existing.cbs_disbursement_status != "IMPORTED"):
        return existing, False

    point = _source_value(source_rows, "Point de service du prêt", "idPointService", "point_of_service")
    agency = _one(Agency.objects.filter(tenant=tenant, cbs_point_of_service_id=point), "Agence CBS")
    product_code = _source_value(source_rows, "Produit d’origine", "idProduitCrd", "product_code")
    products = CreditProduct.objects.filter(Q(cbs_credit_product__connector=connector, cbs_credit_product__cbs_code=product_code)
        | Q(cbs_credit_product__isnull=True, cbs_product_code=product_code), currency=iso)
    product = _one(products, "Produit et devise CBS")
    capital = _source_value(source_rows, "Capital initial", "principal", "montantCredit", "capitalInitial",
                            parse=lambda v: _number(v, "Capital initial", positive=True))
    rate = _source_value(source_rows, "Taux contractuel", "taux", "interest_rate",
                         parse=lambda v: _number(v, "Taux contractuel", places=3, maximum=1000))
    savings_rate = _source_value(source_rows, "Taux d’épargne", "mandatory_savings_rate", "tauxEpargneObligatoire",
                         parse=lambda v: _number(v, "Taux d’épargne", places=3, maximum=1000))
    months = int(_source_value(source_rows, "Durée en mois", "duration_months", "dureeMois",
                         parse=lambda v: _number(v, "Durée en mois", places=0, positive=True, maximum=32768)))
    start = _source_value(source_rows, "Date de mise en place", "dateDeblocage", "disbursed_at", parse=_parse_schedule_date)
    first = _source_value(source_rows, "Première échéance contractuelle", "datePremiereEcheance", "first_due_date", parse=_parse_schedule_date)
    if first <= start or start > timezone.localdate():
        raise CoreBankingError("Dates de mise en place et de première échéance incohérentes.")
    periodicity = _reference_code(LoanPeriodicity, Periodicity, _source_value(source_rows, "Périodicité", "periodicity", "idPeriodicite"))
    mechanism = _reference_code(RepaymentMethod, RepaymentMechanism, _source_value(source_rows, "Mécanisme", "repayment_mechanism", "idMecanisme"))
    rows = _installment_rows(status.get("schedule"), capital, first, iso)
    maturity = _source_value(source_rows, "Dernière échéance", "dateDerniereEcheance", "last_due_date",
                             required=False, parse=_parse_schedule_date)
    if maturity is not None and maturity != rows[-1]["due_date"]:
        raise CoreBankingError("Dernière échéance incompatible avec le contrat.")
    terms = dict(interest_rate=rate, mandatory_savings_rate=savings_rate, duration_months=months, first_due_date=first)
    contract_terms = dict(**terms, amount_approved=capital, agency=agency, product=product,
                          disbursed_at=timezone.make_aware(datetime.combine(start, time.min)),
                          currency=iso, periodicity=periodicity, repayment_mechanism=mechanism)
    created = existing is None
    if created:
        app = CreditApplication.objects.create(tenant=tenant, client=client, amount_requested=capital,
            status=CreditApplication.Status.DISBURSED, purpose="Prêt historique repris du CBS.",
            created_by=user, updated_by=user, **contract_terms)
        loan = Loan.objects.create(tenant=tenant, application=app, principal=capital, disbursed_at=start, **terms,
            core_banking_reference=status.get("num_contrat") or snapshot.get("num_contrat") or ref,
            cbs_external_id=ref, cbs_demande_number=status.get("num_demande") or snapshot.get("num_demande") or "",
            cbs_demande_ref=status.get("ref_demande") or ref,
            cbs_contract_number=status.get("num_contrat") or snapshot.get("num_contrat") or "",
            cbs_disbursement_status="IMPORTED", cbs_disbursement_payload={"source_log": status.get("log_id")})
    else:
        loan = existing
        if (loan.principal != capital or loan.disbursed_at != start or any(getattr(loan, k) != v for k,v in terms.items())
                or any(getattr(loan.application, k) != v for k,v in contract_terms.items())):
            raise CoreBankingError("Conditions historiques différentes. Rapprochement requis avant modification du prêt.")
    if rows:
        prior = list(loan.installments.order_by("number"))
        if prior and (len(prior) != len(rows) or any(any(getattr(inst,k) != v for k,v in row.items()
                if k not in {"amount_paid", "status"}) for inst,row in zip(prior,rows))):
            raise CoreBankingError("L’échéancier contractuel déjà enregistré diffère de la situation CBS.")
        for index, row in enumerate(rows):
            if not prior:
                Installment.objects.create(tenant=tenant, loan=loan, **row)
            else:
                inst = prior[index]
                if row["amount_paid"] < inst.amount_paid:
                    raise CoreBankingError("Un règlement antérieur a diminué. Vérifiez le mouvement de régularisation ou de contrepassation.")
                inst.amount_paid, inst.status = row["amount_paid"], row["status"]
                inst.save(update_fields=["amount_paid", "status"])
        CreditApplication.objects.filter(pk=loan.application_id).update(last_due_date=rows[-1]["due_date"])
    return loan, created


@transaction.atomic
def _mark_connector_import(connector: CoreBankingConnector, stats: dict) -> None:
    connector = CoreBankingConnector.all_tenants.select_for_update().get(pk=connector.pk)
    rules = dict(connector.mapping_rules or {})
    now = timezone.now().isoformat()
    rules.setdefault("portfolio_import_started_at", now)
    rules["portfolio_import_completed_at"] = now
    rules["portfolio_import_last_stats"] = stats
    connector.mapping_rules = rules
    connector.save(update_fields=["mapping_rules", "updated_at"])


def import_cbs_portfolio(
    tenant_id,
    *,
    connector=None,
    user=None,
    overdue_only=True,
    loan_refs=None,
) -> dict:
    """
    Récupère les crédits CBS, crée les prêts FinFlow manquants, puis ouvre
    les dossiers de recouvrement dans la tranche correspondant au retard CBS.

    Si ``loan_refs`` est fourni (fichier Excel / liste), chaque numéro est
    interrogé via ``crd/situation`` — sans appeler la liste des impayés.
    """
    from apps.collections.services import refresh_loan_overdue
    from apps.collections.models import CollectionCase

    tenant_id = str(tenant_id)
    explicit_refs = list(loan_refs or [])
    if len(explicit_refs) > MAX_DOSSIER_REFS:
        raise ValidationError(f"Le lot dépasse {MAX_DOSSIER_REFS} lignes.")
    with tenant_context(tenant_id):
        tenant = Tenant.objects.get(pk=tenant_id)
        list_log = None
        try:
            connector = resolve_active_connector(tenant_id, expected=connector)
            if explicit_refs:
                credits = [credit_snapshot_from_cbs_row({"refDemande": ref}) for ref in explicit_refs]
                overdue_only = False
            else:
                listed = list_cbs_outstanding_credits(tenant_id, overdue_only=overdue_only, connector=connector)
                credits = listed["credits"]
                list_log = listed.get("log_id")
        except CoreBankingError as exc:
            raise ValidationError({"detail": str(exc)}) from exc
        batch = uuid4()
        stats = {"batch": str(batch), "discovered": len(credits), "source": "file" if explicit_refs else "cbs_list",
                 "loans_created": 0, "loans_updated": 0, "cases_opened": 0, "duplicates": 0, "review": 0,
                 "skipped": 0, "errors": []}
        State = PortfolioImportLine.State
        entries = [PortfolioImportLine(tenant=tenant, connector=connector, batch=batch, position=i,
                                       reference=s.get("loan_ref") or "", list_log=list_log)
                   for i,s in enumerate(credits, 1)]
        PortfolioImportLine.objects.bulk_create(entries, batch_size=500)
        by_reference = {}
        conflicting = set()
        for snapshot in credits:
            ref = snapshot.get("loan_ref")
            if ref in by_reference and by_reference[ref] != snapshot:
                conflicting.add(ref)
            by_reference[ref] = snapshot
        seen = set()
        for entry, snapshot in zip(entries, credits):
            ref = entry.reference
            try:
                if not ref or ref in conflicting:
                    raise CoreBankingError("Référence absente ou lignes contradictoires pour cette référence.")
                if len(ref) > 100:
                    raise CoreBankingError("Référence bancaire trop longue.")
                if ref in seen:
                    entry.state = State.DUPLICATE
                    stats["duplicates"] += 1
                else:
                    seen.add(ref)
                    source = snapshot.get("raw") or {}
                    status = get_loan_status(tenant_id, ref, currency=source.get("currency") or source.get("devise"),
                        code_adherent=snapshot.get("code_adherent") or None,
                        num_manuel=snapshot.get("num_manuel") or None,
                        num_piece_identite=snapshot.get("num_piece_identite") or None, connector=connector)
                    entry.situation_log = status.get("log_id")
                    if status.get("overdue_status_known") is not True:
                        raise CoreBankingError("Situation des impayés non confirmée par le CBS.")
                    if not (status.get("raw") or {}).get("simulated") and (
                        status.get("source_as_of") != timezone.localdate().isoformat() or not status.get("source_ref_confirmed")
                    ):
                        raise CoreBankingError("La banque doit confirmer le prêt et la date d’arrêté du jour.")
                    skip_new = status.get("settled") or overdue_only and int(status.get("days_overdue") or 0) <= 0
                    with transaction.atomic():
                        loan, created = _upsert_loan_from_cbs(tenant, snapshot, status, connector=connector, user=user,
                                                            existing_only=skip_new)
                        if loan is None:
                            entry.state = State.SKIPPED
                            entry.detail = "Prêt soldé." if status.get("settled") else "Prêt sans retard."
                            stats["skipped"] += 1
                            entry.save()
                            continue
                        if status.get("currency") != loan.application.currency:
                            raise CoreBankingError("Devise de la situation absente ou incompatible avec le contrat.")
                        had_open_case = CollectionCase.objects.filter(loan=loan).exclude(stage="CLOSED").exists()
                        case = refresh_loan_overdue(loan, cbs_status=status)
                        if case and case.cbs_sync_error:
                            raise CoreBankingError(case.cbs_sync_error)
                        entry.loan = loan
                        entry.state = State.CREATED if created else State.UPDATED
                        entry.save()
                        PortfolioImportLine.objects.filter(connector=connector, reference=ref, state=State.REVIEW,
                                                           created_at__lte=entry.created_at).update(
                            state=State.RESOLVED, loan=loan, updated_at=timezone.now(),
                            detail=Concat(F("detail"), Value(f" · Rapproché au lot {batch}, ligne {entry.position}."), output_field=TextField()),
                        )
                    stats["loans_created" if created else "loans_updated"] += 1
                    if not had_open_case and case is not None and case.stage != case.Stage.CLOSED:
                        stats["cases_opened"] += 1
                    continue
            except Exception as exc:
                if not isinstance(exc, CoreBankingError):
                    logger.exception("Échec technique du lot %s ligne %s", batch, entry.position)
                entry.state = State.REVIEW
                entry.loan = None
                entry.detail = str(exc)[:500] if isinstance(exc, CoreBankingError) else "Échec du traitement. Consultez le journal technique."
                stats["review"] += 1
                if len(stats["errors"]) < 25:
                    stats["errors"].append({"ref": ref, "error": entry.detail})
            entry.save()
        _mark_connector_import(connector, stats)
        return stats


def loan_refs_from_upload(file_obj) -> list[str]:
    """Valide le fichier puis extrait les numéros de dossier CBS."""
    from rest_framework.exceptions import ValidationError

    from apps.common.upload_validation import validate_uploaded_file

    if file_obj is None:
        raise ValidationError("Joignez un fichier Excel (.xlsx) ou texte (.csv / .txt).")
    validate_uploaded_file(
        file_obj,
        check_quota=False,
        allowed_extensions=["xlsx", "csv", "txt"],
        max_mb=5,
    )
    try:
        return parse_cbs_dossier_refs(file_obj)
    except ValueError as exc:
        raise ValidationError(str(exc)) from exc


def enqueue_initial_portfolio_import(
    connector: CoreBankingConnector, *, force: bool = False
):
    """Déclenche l'import une fois, à la première connexion CBS réelle."""
    with transaction.atomic():
        connector = CoreBankingConnector.all_tenants.select_for_update().get(pk=connector.pk)
        if not force and not is_live_cbs_connector(connector):
            return None
        rules = dict(connector.mapping_rules or {})
        if not force and rules.get("portfolio_import_started_at"):
            return None
        rules["portfolio_import_started_at"] = timezone.now().isoformat()
        connector.mapping_rules = rules
        connector.save(update_fields=["mapping_rules", "updated_at"])
    from .tasks import import_cbs_portfolio_task

    tenant_id = str(connector.tenant_id or get_current_tenant_id())
    return import_cbs_portfolio_task.delay(tenant_id, str(connector.id))
