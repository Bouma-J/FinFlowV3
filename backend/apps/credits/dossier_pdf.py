"""Export PDF d'un dossier de crédit, à la charte de la filiale.

Les pièces jointes sont inventoriées (libellé, nature, nom du fichier). Leurs fichiers
ne sont pas fusionnés dans le document.
"""
from __future__ import annotations

import io
from datetime import date
from decimal import Decimal, InvalidOperation
from functools import lru_cache
from pathlib import Path

from django.utils import timezone

from apps.notifications.email_brand import colors_for_tenant

from .dossier_pdf_layout import render_dossier

_FONT = "DossierSans"
_FONT_B = "DossierSans-Bold"


@lru_cache(maxsize=1)
def _register_fonts() -> tuple[str, str]:
    import reportlab
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont

    bundled = Path(reportlab.__file__).parent / "fonts"
    pairs = (
        (
            r"C:\Windows\Fonts\arial.ttf",
            r"C:\Windows\Fonts\arialbd.ttf",
        ),
        (
            "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
            "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
        ),
        (
            "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
            "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
        ),
        (bundled / "Vera.ttf", bundled / "VeraBd.ttf"),
    )
    for regular, bold in pairs:
        if Path(regular).is_file() and Path(bold).is_file():
            pdfmetrics.registerFont(TTFont(_FONT, str(regular)))
            pdfmetrics.registerFont(TTFont(_FONT_B, str(bold)))
            return _FONT, _FONT_B
    return "Helvetica", "Helvetica-Bold"


def _money(amount, currency: str) -> str:
    if amount in (None, ""):
        return "—"
    try:
        number = Decimal(str(amount))
    except Exception:
        return str(amount)
    if number == number.to_integral_value():
        text = f"{number:,.0f}"
    else:
        text = f"{number:,.2f}"
    formatted = text.replace(",", " ").replace(".", ",")
    return f"{formatted} {currency or ''}".strip()


def _institution_credit_rows(item, currency: str) -> list[tuple[str, str]]:
    rows = []
    for row in (item.analysis_details or {}).get("institution_credit_flows") or []:
        if not isinstance(row, dict):
            continue
        month = str(row.get("month") or "").strip()
        amount = row.get("amount")
        if not month or amount in (None, ""):
            continue
        rows.append((month, _money(amount, currency)))
    return rows


def _date(value) -> str:
    if not value:
        return "—"
    if hasattr(value, "tzinfo") and getattr(value, "tzinfo", None) is not None:
        value = timezone.localtime(value)
    if hasattr(value, "strftime"):
        if hasattr(value, "hour"):
            return value.strftime("%d/%m/%Y %H:%M")
        return value.strftime("%d/%m/%Y")
    return str(value)


def _yes(value) -> str:
    if value is None or value == "":
        return "—"
    return "Oui" if value else "Non"


def _text(value) -> str:
    text = "" if value is None else str(value).strip()
    return text or "—"


def _referential_label(application, code, model, choices) -> str:
    """Libellé CBS du code, sinon le libellé historique du parcours."""
    raw = "" if code is None else str(code).strip()
    if not raw:
        return "—"
    label = ""
    if getattr(application, "tenant_id", None):
        try:
            from apps.catalog.cbs_resolve import resolve_ref

            label = (resolve_ref(model, application.tenant_id, raw).get("label") or "").strip()
        except Exception:
            label = ""
    return label or dict(choices).get(raw) or raw


def _filled(value) -> bool:
    if value is None:
        return False
    if isinstance(value, str):
        return bool(value.strip())
    return True


def build_dossier_pdf(application, user) -> bytes:
    """Produit le PDF d'un dossier consultable par le lecteur dans la filiale active."""
    font, font_b = _register_fonts()
    brand = colors_for_tenant(application.tenant)
    payload = _collect(application, user)
    return render_dossier(payload, brand, font, font_b)


def _collect(application, user) -> dict:
    from django.contrib.contenttypes.models import ContentType
    from django.core.exceptions import PermissionDenied
    from django.db.models import UUIDField, Value

    from apps.audit.models import AuditLog
    from apps.catalog.models import Currency, LoanPeriodicity, RepaymentMethod
    from apps.contracts.access import can_read_contract_evidence
    from apps.contracts.models import GeneratedContract
    from apps.credits.models import FieldVisit, Periodicity, RepaymentMechanism
    from apps.workflow.models import ApprovalCondition, ApprovalTask
    from apps.workflow.services import latest_credit_cycle

    if not user or not user.has_perm("credits.view_creditapplication"):
        raise PermissionDenied("Le droit de consulter le dossier est requis.")
    client = application.client
    if client is not None and client.tenant_id != application.tenant_id:
        client = None
    # Comme ClientViewSet.retrieve, la lecture du KYC est ouverte à la filiale.
    client_visible = client is not None and user.has_perm("clients.view_client")
    financial_visible = user.has_perm("credits.view_financialanalysis")
    guarantees_visible = user.has_perm("guarantees.view_guarantee")
    sureties_visible = user.has_perm("sureties.view_suretyengagement")
    visits_visible = user.has_perm("credits.view_fieldvisit")
    contracts_visible = can_read_contract_evidence(user)
    conditions_visible = user.has_perm("workflow.view_approvalcondition")
    workflow_visible = user.has_perm("workflow.view_workflowinstance") or user.has_perm("workflow.view_approvaltask")
    currency = application.currency or "XOF"
    product = getattr(application, "product", None)
    agency = getattr(application, "agency", None)
    financing = getattr(application, "financing_object", None)

    milestones = [
        ("Créé le", _date(application.created_at)),
        ("Créé par", _person(application.created_by)),
        ("Soumis le", _date(application.submitted_at)),
        ("Soumis par", _person(application.submitted_by)),
        ("Décision", _date(application.decision_date)),
        ("Mis en place le", _date(application.disbursed_at)),
    ]

    fees = [
        (
            fee.label,
            f"{fee.value} %" if fee.mode == fee.Mode.PERCENT else _money(fee.value, currency),
        )
        for fee in application.extra_fees.all()
    ]

    client_rows = _client_rows(client) if client_visible else []
    profile_blocks = _profile_blocks(application, currency, client_visible=client_visible)
    if application.stock_photos.exists():
        photo_target = "applicant" if client is not None and getattr(client, "client_type", "") == "INDIVIDUAL" else "activity"
        profile_blocks[photo_target].append((
            "Photos du stock",
            str(application.stock_photos.count()),
        ))
    terms = _kept_rows([
        ("Montant demandé", _money(application.amount_requested, currency) if _filled(application.amount_requested) else ""),
        ("Montant proposé", _money(application.amount_proposed, currency) if _filled(application.amount_proposed) else ""),
        ("Montant accordé", _money(application.amount_approved, currency) if _filled(application.amount_approved) else ""),
        ("Devise", _referential_label(application, application.currency, Currency, ())),
        ("Taux d'intérêt", _rate(application.interest_rate) if _filled(application.interest_rate) else ""),
        ("Épargne obligatoire", f"{_rate(application.mandatory_savings_rate)} du capital à chaque échéance" if _filled(application.mandatory_savings_rate) else ""),
        ("Périodicité", _referential_label(application, application.periodicity, LoanPeriodicity, Periodicity.choices)),
        ("Durée", f"{application.duration_months} mois" if application.duration_months else ""),
        ("Première échéance", _date(application.first_due_date) if application.first_due_date else ""),
        ("Dernière échéance", _date(application.last_due_date) if application.last_due_date else ""),
        ("Mécanisme", _referential_label(application, application.repayment_mechanism, RepaymentMethod, RepaymentMechanism.choices)),
        ("Objet du financement", application.get_purpose_type_display() if application.purpose_type else ""),
        ("Objet de financement CBS", getattr(financing, "label", "") or ""),
        ("Niveau de risque", str(application.risk_level) if application.risk_level else ""),
        ("Frais de dossier", _rate(application.fees_rate) if _filled(application.fees_rate) else ""),
        ("Détails de la demande", application.purpose),
    ])
    analyses = _analyses(application, currency) if financial_visible else []
    guarantees, valuations = _guarantees(application, user, currency) if guarantees_visible else ([], [])
    sureties = _sureties(application, user, currency) if sureties_visible else []
    place_labels = dict(FieldVisit.Place.choices)
    visits = []
    visit_rows = application.field_visits.filter(tenant_id=application.tenant_id).select_related(
        "visited_by",
    ).prefetch_related("photos") if visits_visible else ()
    for visit in visit_rows:
        places = ", ".join(
            place_labels.get(code, code) for code in (visit.visited_places or [])
        )
        if visit.geo_coordinates:
            places = f"{places} ({visit.geo_coordinates})" if places else visit.geo_coordinates
        author = _person(visit.visited_by)
        if visit.visitor_role:
            author = f"{author} — {visit.visitor_role}"
        report = visit.report or "—"
        photo_count = len(visit.photos.all())
        if photo_count:
            report = f"{report} — {photo_count} photo{'s' if photo_count > 1 else ''}"
        if visit.minutes:
            report = f"{report} — PV joint"
        visits.append((
            _date(visit.visit_date),
            author,
            places or "—",
            visit.get_person_met_display() if visit.person_met else "—",
            visit.get_conclusion_display() if visit.conclusion else "—",
            report,
        ))
    documents = _documents(application, user)
    contract_rows = application.generated_contracts.filter(tenant_id=application.tenant_id).exclude(
        status=GeneratedContract.Status.CANCELLED
    ).select_related("created_by") if contracts_visible else ()
    contracts = [
        (
            item.template_name,
            item.get_status_display(),
            _date(item.created_at),
            _person(item.created_by),
            _date(item.signed_at) if item.signed_at else "—",
        )
        for item in contract_rows
    ]
    schedule = _schedule(application, currency)
    exposure = _exposure(application, user, currency)

    loan = getattr(application, "loan", None) if user.has_perm("credits.view_loan") else None
    loan_rows = []
    if loan is not None:
        loan_rows = [
            ("Statut du prêt", loan.get_status_display()),
            ("Capital", _money(loan.principal, currency)),
            ("Taux", _rate(loan.interest_rate)),
            ("Mise en place", _date(loan.disbursed_at)),
            ("Première échéance", _date(loan.first_due_date)),
            ("Référence CBS", loan.core_banking_reference or loan.cbs_contract_number or "—"),
        ]

    cbs_rows = [
        ("N° demande CBS", application.cbs_demande_number or "—"),
        ("Réf. demande CBS", application.cbs_demande_ref or "—"),
        ("N° contrat CBS", application.cbs_contract_number or "—"),
        ("Date d'opération CBS", _date(application.cbs_operation_date)),
    ]

    from apps.workflow.services import conditions_with_visible_evidence

    cycle = latest_credit_cycle(application) if conditions_visible else None
    condition_rows = ApprovalCondition.all_tenants.filter(
        tenant_id=application.tenant_id, application=application,
    ).annotate(latest_cycle_id=Value(cycle.pk if cycle else None, output_field=UUIDField())).select_related(
        "issued_by", "task__instance", "responsible", "evidence_document", "application",
    )
    condition_rows = conditions_with_visible_evidence(condition_rows, user) if conditions_visible else ()
    conditions = [
        (
            " · ".join(filter(None, [
                item.get_status_display(), item.get_stage_display(),
                "Ancien circuit" if not item.is_current_cycle else "",
            ])),
            "\n".join(filter(None, [
                item.description,
                "Pièce obligatoire" if item.evidence_required else "Pièce facultative",
                f"Justificatif attendu : {item.expected_evidence}" if item.expected_evidence else "",
                f"Pièce présentée : {item.evidence_document.name}" if item.evidence_visible else "",
                f"Version présentée : {item.evidence_version}" if item.evidence_visible and item.evidence_version else "",
            ])),
            "\n".join(filter(None, [
                f"Émetteur : {_person(item.issued_by)}",
                f"Responsable : {_person(item.responsible or application.submitted_by or application.created_by)}",
                f"Date limite : {_date(item.due_date)}" if item.due_date else "",
            ])),
        )
        for item in condition_rows
    ]

    tasks = ()
    if workflow_visible:
        tasks = ApprovalTask.all_tenants.filter(
            tenant_id=application.tenant_id, instance__tenant_id=application.tenant_id,
            instance__content_type=ContentType.objects.get_for_model(application.__class__),
            instance__object_id=application.pk,
        ).select_related("step", "acted_by").order_by(
            "instance__created_at", "instance_id", "step__order", "created_at", "pk",
        )
    decisions = [
        (
            task.step.name if task.step_id else "—",
            task.get_status_display(),
            task.get_opinion_display() if task.opinion else "—",
            _person(task.acted_by) if task.acted_by_id else "—",
            _date(task.acted_at),
            task.decision_comment or "—",
        )
        for task in tasks
    ]
    history = []
    creator = application.created_by
    history.append((_date(application.created_at), "Création", _person(creator), ""))
    logs = AuditLog.objects.filter(
        tenant_id=application.tenant_id,
        action=AuditLog.Action.WORKFLOW,
        model_label=application._meta.label,
        object_id=str(application.pk),
    ).select_related("user").order_by("timestamp")
    for log in logs:
        history.append((
            _date(log.timestamp),
            (log.changes or {}).get("event", "Circuit"),
            _person(log.user) if log.user_id else "—",
            (log.changes or {}).get("detail", "") or "",
        ))

    return {
        "filiale": getattr(application.tenant, "name", "") or "FIN_FLOW",
        "filiale_meta": " · ".join(
            part for part in (
                getattr(application.tenant, "address", ""),
                getattr(application.tenant, "phone", ""),
                getattr(application.tenant, "email", ""),
            ) if part
        ),
        "logo": _logo_bytes(application.tenant),
        "reference": application.reference or str(application.pk)[:8],
        "client_name": client.display_name if client else "—",
        "status": application.get_status_display(),
        "product_label": getattr(product, "label", "") or "—",
        "agency_label": f"{agency.code} — {agency.name}" if agency else "—",
        "generated_at": timezone.localtime(timezone.now()).strftime("%d/%m/%Y à %H:%M"),
        "terms": terms,
        "milestones": milestones,
        "fees": fees,
        "client_visible": client_visible,
        "financial_visible": financial_visible,
        "collateral_visible": guarantees_visible or sureties_visible,
        "guarantees_visible": guarantees_visible,
        "sureties_visible": sureties_visible,
        "visits_visible": visits_visible,
        "contracts_visible": contracts_visible,
        "workflow_visible": workflow_visible,
        "conditions_visible": conditions_visible,
        "client_rows": client_rows,
        "profile_blocks": profile_blocks,
        "analyses": analyses,
        "guarantees": guarantees,
        "valuations": valuations,
        "sureties": sureties,
        "visits": visits,
        "documents": documents,
        "contracts": contracts,
        "schedule": schedule,
        "exposure": exposure,
        "loan_rows": loan_rows,
        "cbs_rows": cbs_rows,
        "conditions": conditions,
        "decisions": decisions,
        "history": history,
    }


def _rate(value) -> str:
    if value in (None, ""):
        return "—"
    number = _optional_decimal(value)
    return f"{_quantity_text(number)} %" if number is not None else "—"


def _quantity_text(value) -> str:
    if value is None:
        return "—"
    if value == value.to_integral_value():
        return f"{int(value):,}".replace(",", " ")
    text = f"{value:,.4f}".rstrip("0").rstrip(".")
    return text.replace(",", " ").replace(".", ",")


def _optional_decimal(value):
    if value in (None, ""):
        return None
    try:
        number = Decimal(str(value))
    except Exception:
        return None
    return number if number.is_finite() else None


def _variation_text(current, previous) -> str:
    if current is None or previous is None or previous == 0:
        return "—"
    percent = ((current - previous) / abs(previous) * Decimal("100")).quantize(Decimal("0.1"))
    sign = "+" if percent > 0 else ""
    return f"{sign}{_quantity_text(percent)} %"


def _spread_text(current, previous, currency: str) -> str:
    if current is None or previous is None:
        return "—"
    return _money(current - previous, currency)


def _dated_period_tables(currency, periods, mode, reading, title, indicator_title, amount_header, total_label, average_label, monthly_label):
    period_labels = {"DAY": "Journalière", "WEEK": "Hebdomadaire", "MONTH": "Mensuelle", "SEMESTER": "Semestrielle"}
    appreciation_labels = {"FAIBLE": "Faible", "MOYENNE": "Moyenne", "BONNE": "Bonne"}
    if not isinstance(periods, list) or not periods:
        return []
    daily = mode == "DAY"

    def shown_day(value):
        text = str(value or "")
        try:
            return date.fromisoformat(text).strftime("%d/%m/%Y")
        except ValueError:
            return text or "—"

    period_rows = []
    for row in periods:
        if not isinstance(row, dict):
            continue
        amount = row.get("amount")
        shown_amount = "—" if amount in (None, "") else _money(amount, currency)
        note = appreciation_labels.get(str(row.get("appreciation") or ""), "—")
        if daily:
            period_rows.append((shown_day(row.get("date")), shown_amount, note))
        else:
            period_rows.append((shown_day(row.get("start")), shown_day(row.get("end")), shown_amount, note))
    if not period_rows:
        return []

    def shown(value, money=False):
        if value in (None, ""):
            return "—"
        return _money(value, currency) if money else str(value)

    def span(label, amount):
        if not label:
            return "—"
        parts = [shown_day(part.strip()) for part in str(label).split("–")]
        return f"{' – '.join(parts)} · {shown(amount, money=True)}"

    return [
        {
            "title": title,
            "headers": ["Date", amount_header, "Appréciation"] if daily else ["Début", "Fin", amount_header, "Appréciation"],
            "rows": period_rows,
            "widths": [40, 55, 45] if daily else [32, 32, 50, 40],
        },
        {
            "title": indicator_title,
            "headers": ["Indicateur", "Valeur"],
            "rows": [
                ("Période", period_labels.get(mode, "—")),
                ("Nombre de périodes", shown(reading["count"])),
                (total_label, shown(reading["total"], money=True)),
                (average_label, shown(reading["average"], money=True)),
                ("Jours couverts", shown(reading["days"])),
                (monthly_label, shown(reading["monthly"], money=True)),
                ("Période la plus élevée", span(reading["high_label"], reading["high_amount"])),
                ("Période la plus faible", span(reading["low_label"], reading["low_amount"])),
                ("Appréciation dominante", reading["appreciation"] or "—"),
            ],
            "widths": [90, 84],
        },
    ]


def _comparison_tables(item, currency: str) -> list[dict]:
    """États comparatifs calculés à l'export, sans traiter une case vide comme zéro."""
    from .analysis_details import ordered_statement_exercises, statement_months, statement_result

    tables = []
    details = item.analysis_details or {}
    exercises = ordered_statement_exercises(details) if item.is_corporate else []
    activity_comparison = item.is_individual and item.has_side_activity
    current_turnover = _optional_decimal(item.activity_turnover if activity_comparison else item.turnover)
    previous_turnover = _optional_decimal(item.turnover_prev)
    current_result = _optional_decimal(item.activity_net if activity_comparison else item.net_result)
    previous_result = _optional_decimal(item.net_result_prev)
    turnover_label = "Chiffre d'affaires de l'activité" if activity_comparison else "Chiffre d'affaires"
    result_label = "Résultat de l'activité" if activity_comparison else "Résultat net"
    statement = []
    if exercises:
        # Utiliser les lignes de l'état plutôt que les champs historiques
        # par défaut à zéro. Seuls deux exercices comparables ont une variation.
        figures = []
        for exercise in exercises:
            income = exercise.get("income") or {}
            sales = [_optional_decimal(income.get(key)) for key in ("sales_goods", "sales_manufactured", "sales_services", "accessory_products")]
            turnover = sum(value for value in sales if value is not None) if any(value is not None for value in sales) else None
            figures.append((exercise, turnover, statement_result(income), statement_months(exercise)))
        rows = []
        for index, (exercise, turnover, result, months) in enumerate(figures):
            sales_growth = result_growth = "—"
            if index + 1 < len(figures):
                prior, previous_sales, previous_net, prior_months = figures[index + 1]
                if months is not None and months == prior_months and prior["end_date"] < exercise["start_date"]:
                    sales_growth = _variation_text(turnover, previous_sales)
                    result_growth = _variation_text(result, previous_net)
            period = " au ".join(filter(None, [exercise.get("start_date"), exercise.get("end_date")]))
            rows.append((period, _money(turnover, currency), sales_growth, _money(result, currency), result_growth))
        tables.append({"title": "États financiers par exercice", "headers": ["Exercice", "Chiffre d’affaires", "Variation CA", "Résultat net", "Variation du résultat"],
                       "rows": rows, "widths": [43, 38, 26, 38, 29]})
    elif item.is_corporate or activity_comparison:
        for label, current, previous in [(turnover_label, current_turnover, previous_turnover), (result_label, current_result, previous_result)]:
            if not current and not previous:
                continue
            # Les deux champs historiques ont un défaut à zéro sans marque de
            # saisie. Sans autre montant antérieur, la comparaison est inconnue.
            if not previous_turnover and not previous_result:
                previous = None
            statement.append((label, _money(current, currency), _money(previous, currency),
                              _spread_text(current, previous, currency), _variation_text(current, previous)))
    if statement:
        tables.append({
            "title": "Compte de résultat — période en cours et période précédente",
            "headers": ["Rubrique", "Période en cours", "Période précédente", "Écart", "Variation"],
            "rows": statement,
            "widths": [40, 34, 38, 32, 30],
        })
    evidence = details.get("repayment_evidence") or []
    if evidence:
        tables.append({
            "title": "Justificatifs du financement et du remboursement",
            "headers": ["Flux ou hypothèse", "Montant", "Pièce ou observation", "Vérifié le", "Flux prévu le"],
            "rows": [(row.get("assumption") or "—", _money(_optional_decimal(row.get("amount")), currency),
                      row.get("source") or "—", row.get("observed_on") or "—", row.get("expected_on") or "—") for row in evidence],
            "widths": [38, 29, 49, 29, 29],
        })
    external = details.get("external_credits")
    from .analysis_details import external_monthly_service
    debt_rows = []
    if isinstance(external, list):
        for row in external:
            if isinstance(row, dict) and any(row.get(key) not in (None, "") for key in ("institution", "initial_amount", "outstanding", "monthly_payment")):
                debt_rows.append((
                    _text(row.get("institution")), {"ACTIVE": "En cours", "CLOSED": "Soldé"}.get(row.get("status"), "—"),
                    _text(row.get("final_due_date")), _money(row.get("outstanding"), currency), _money(external_monthly_service(row), currency),
                ))
    else:
        for row in details.get("debts") or []:
            if isinstance(row, dict) and any(row.get(key) not in (None, "") for key in ("lender", "outstanding", "monthly_payment")):
                debt_rows.append((_text(row.get("lender")), _text(row.get("status")), _text(row.get("maturity")),
                                  _money(row.get("outstanding"), currency), _money(row.get("monthly_payment"), currency)))
    if debt_rows:
        tables.append({"title": "Crédits externes déclarés", "headers": ["Prêteur", "Situation", "Échéance finale", "Capital restant", "Mensualité"],
                       "widths": [44, 27, 33, 35, 35], "rows": debt_rows})
    history = details.get("history") if isinstance(details.get("history"), list) else []
    history_rows, prior_turnover, prior_result = [], None, None
    for row in history:
        if not isinstance(row, dict):
            continue
        turnover = _optional_decimal(row.get("turnover"))
        result = _optional_decimal(row.get("net_result"))
        history_rows.append((
            str(row.get("period") or "—"), _money(turnover, currency), _variation_text(turnover, prior_turnover),
            _money(result, currency), _variation_text(result, prior_result), _money(_optional_decimal(row.get("equity")), currency),
        ))
        prior_turnover, prior_result = turnover, result
    if history_rows:
        tables.append({
            "title": "Historique — variation par rapport à la ligne précédente",
            "headers": ["Période", "Chiffre d'affaires", "Variation", "Résultat", "Variation", "Capitaux propres"],
            "rows": history_rows,
            "widths": [36, 32, 24, 30, 24, 28],
        })
    products = details.get("products") if isinstance(details.get("products"), list) else []
    product_rows = []
    from apps.credits.analysis_details import product_line_figures, product_nature
    nature_label = {"RESOLD": "Revendu", "MANUFACTURED": "Fabriqué", "SERVICE": "Service"}
    for row in products:
        if not isinstance(row, dict):
            continue
        if not (row.get("name") or row.get("sale_price") or row.get("unit_cost") or row.get("quantity") or row.get("quantity_produced") or row.get("material_cost") or row.get("nature") in {"MANUFACTURED", "SERVICE"}):
            continue
        figures = product_line_figures(row)
        nature = product_nature(row)
        sold = _optional_decimal(row.get("quantity"))
        produced = _optional_decimal(row.get("quantity_produced")) if nature == "MANUFACTURED" else None
        unit = figures["unit_cost"]
        unit_text = "Aucun" if nature == "SERVICE" and row.get("unit_cost") in (None, "") else _money(unit, currency)
        product_rows.append((
            nature_label.get(nature, "Revendu"),
            str(row.get("name") or "—"),
            str(row.get("unit") or "—"),
            _quantity_text(produced),
            _quantity_text(sold),
            unit_text,
            _money(_optional_decimal(row.get("sale_price")), currency),
            _money(figures["sales"], currency),
            _money(figures["margin"], currency),
        ))
    if product_rows:
        tables.append({
            "title": "Fiches produits — le chiffre d'affaires retenu est la quantité vendue",
            "headers": ["Nature", "Article", "Unité", "Produite", "Vendue", "Coût unit.", "Prix", "CA retenu", "Marge"],
            "rows": product_rows,
            "widths": [18, 28, 14, 16, 16, 20, 20, 22, 20],
        })
    stock_labels = (
        ("production_stock_materials", "Matières premières"),
        ("production_stock_wip", "En-cours"),
        ("production_stock_finished", "Produits finis"),
    )
    production_stocks = [(label, _money(_optional_decimal(details.get(key)), currency)) for key, label in stock_labels if details.get(key) not in (None, "")]
    if production_stocks:
        tables.append({
            "title": "Stocks de production à la date d'arrêté",
            "headers": ["Stock", "Valeur"],
            "rows": production_stocks,
            "widths": [110, 64],
        })
    identity_labels = (
        ("production_main_products", "Produits fabriqués"),
        ("production_process", "Procédé"),
        ("production_capacity", "Capacité installée"),
        ("production_utilization", "Capacité utilisée"),
        ("production_main_material", "Matière principale"),
        ("production_other_inputs", "Autres intrants"),
        ("production_workshop", "Atelier et équipement"),
        ("production_workforce", "Main-d'œuvre de production"),
        ("production_quality", "Qualité et rebuts"),
        ("production_comment", "Réserves"),
    )
    identity_rows = [(label, str(details.get(key))) for key, label in identity_labels if isinstance(details.get(key), str) and details.get(key).strip()]
    if identity_rows or details.get("manufactures") == "yes":
        if not identity_rows:
            identity_rows = [("Identité", "Production déclarée, fiche non renseignée")]
        tables.append({
            "title": "Identité de la production",
            "headers": ["Rubrique", "Élément"],
            "rows": identity_rows,
            "widths": [58, 116],
        })
    stocks = details.get("stocks") if isinstance(details.get("stocks"), list) else []
    stock_rows = []
    for row in stocks:
        if not isinstance(row, dict) or not (row.get("name") or row.get("quantity") or row.get("unit_cost")):
            continue
        quantity = _optional_decimal(row.get("quantity"))
        cost = _optional_decimal(row.get("unit_cost"))
        impairment = _optional_decimal(row.get("impaired_value"))
        gross = None if quantity is None or cost is None else quantity * cost
        net = None if gross is None or impairment is None else gross - impairment
        stock_rows.append((
            str(row.get("name") or "—"), "—" if quantity is None else f"{quantity:,.0f}".replace(",", " "),
            _money(cost, currency), _money(impairment, currency), _money(net, currency),
        ))
    if stock_rows:
        tables.append({
            "title": "Stock — valeur nette",
            "headers": ["Article", "Quantité", "Coût unitaire", "Dépréciation", "Valeur nette"],
            "rows": stock_rows,
            "widths": [48, 24, 34, 34, 34],
        })
    suppliers = details.get("suppliers") if isinstance(details.get("suppliers"), list) else []
    supplier_rows = []
    payment_modes = {"CASH": "Comptant", "CREDIT": "À crédit"}
    for row in suppliers:
        if not isinstance(row, dict):
            continue
        if not any(str(row.get(field) or "").strip() for field in ("name", "place", "product", "share", "amount", "payment_mode", "delay_days")):
            continue
        share = row.get("share")
        amount = row.get("amount")
        delay = row.get("delay_days")
        supplier_rows.append((
            str(row.get("name") or "—"),
            str(row.get("place") or "—"),
            str(row.get("product") or "—"),
            "—" if share in (None, "") else f"{share} %",
            "—" if amount in (None, "") else _money(amount, currency),
            payment_modes.get(str(row.get("payment_mode") or ""), "—"),
            "—" if delay in (None, "") else f"{delay} j",
        ))
    if supplier_rows:
        tables.append({
            "title": "Fournisseurs",
            "headers": ["Nom", "Lieu", "Produit", "Part", "Montant", "Paiement", "Délai"],
            "rows": supplier_rows,
            "widths": [32, 28, 28, 18, 28, 22, 18],
        })
    history = details.get("purchase_history") if isinstance(details.get("purchase_history"), list) else []
    period_mode = str(details.get("analysis_period_mode") or "") in {"WEEK", "MONTH"}
    history_rows = []
    for row in history:
        if not isinstance(row, dict):
            continue
        if period_mode:
            if not any(str(row.get(field) or "").strip() for field in ("start", "end", "amount")):
                continue
            amount = row.get("amount")
            history_rows.append((
                str(row.get("start") or "—"),
                str(row.get("end") or "—"),
                "—" if amount in (None, "") else _money(amount, currency),
            ))
            continue
        quantity = _optional_decimal(row.get("quantity"))
        price = _optional_decimal(row.get("unit_price"))
        amount = None if quantity is None or price is None else quantity * price
        if not any(str(row.get(field) or "").strip() for field in ("date", "product", "supplier", "quantity", "unit", "unit_price")):
            continue
        history_rows.append((
            str(row.get("date") or "—"),
            str(row.get("product") or "—"),
            str(row.get("supplier") or "—"),
            "—" if quantity is None else f"{quantity:,.2f}".replace(",", " ").replace(".", ","),
            str(row.get("unit") or "—"),
            "—" if price is None else _money(price, currency),
            "—" if amount is None else _money(amount, currency),
        ))
    if history_rows:
        period = " — ".join(part for part in (str(details.get("purchase_period_start") or ""), str(details.get("purchase_period_end") or "")) if part)
        tables.append({
            "title": f"Historique des achats{f' ({period})' if period else ''}",
            "headers": ["Début", "Fin", "Montant"] if period_mode else ["Date", "Produit", "Fournisseur", "Quantité", "Unité", "Prix", "Montant"],
            "rows": history_rows,
            "widths": [36, 36, 40] if period_mode else [24, 32, 32, 22, 16, 24, 24],
        })
        from apps.credits.analysis_details import purchase_history_indicators, purchase_monthly_total
        indicators = purchase_history_indicators(details)
        monthly_purchases = purchase_monthly_total(details)
        def shown(value, money=False):
            if value in (None, ""):
                return "—"
            return _money(value, currency) if money else str(value)
        last = "—"
        if indicators["last_date"]:
            last = f"{indicators['last_date']} · {shown(indicators['last_amount'], money=True)}"
        if period_mode:
            indicator_rows = [
                ("Achats de la période", shown(indicators["total"], money=True)),
                ("Nombre de périodes", shown(indicators["count"])),
                ("Montant moyen de la période", shown(indicators["average"], money=True)),
                *( [("Achats du mois", shown(monthly_purchases, money=True))] if monthly_purchases is not None else [] ),
                ("Dernière période", last),
            ]
        else:
            main = indicators["main_supplier"] or "—"
            if indicators["main_supplier"] and indicators["main_share"] is not None:
                main = f"{indicators['main_supplier']} · {indicators['main_share']} %"
            indicator_rows = [
                ("Achats de la période", shown(indicators["total"], money=True)),
                ("Nombre d'achats", shown(indicators["count"])),
                ("Achat moyen", shown(indicators["average"], money=True)),
                ("Approvisionnements par mois", shown(indicators["per_month"])),
                *( [("Achats du mois", shown(monthly_purchases, money=True))] if monthly_purchases is not None else [] ),
                ("Dernier achat de la période", last),
                ("Nombre de fournisseurs", shown(indicators["supplier_count"])),
                ("Principal fournisseur", main),
            ]
        tables.append({
            "title": "Indicateurs des achats",
            "headers": ["Indicateur", "Valeur"],
            "rows": indicator_rows,
            "widths": [90, 84],
        })
    payments = details.get("supplier_payments") if isinstance(details.get("supplier_payments"), list) else []
    payment_period = str(details.get("analysis_period_mode") or "") in {"WEEK", "MONTH"}
    payment_rows = []
    for row in payments:
        if not isinstance(row, dict):
            continue
        if payment_period:
            if not any(str(row.get(field) or "").strip() for field in ("start", "end", "period_amount")):
                continue
            amount = row.get("period_amount")
            payment_rows.append((
                str(row.get("start") or "—"),
                str(row.get("end") or "—"),
                "—" if amount in (None, "") else _money(amount, currency),
            ))
            continue
        if not any(str(row.get(field) or "").strip() for field in ("date", "supplier", "amount", "payment_mode")):
            continue
        amount = row.get("amount")
        payment_rows.append((
            str(row.get("date") or "—"),
            str(row.get("supplier") or "—"),
            "—" if amount in (None, "") else _money(amount, currency),
            {"CASH": "Espèces", "MOBILE": "Mobile Money", "TRANSFER": "Virement", "CHEQUE": "Chèque"}.get(str(row.get("payment_mode") or ""), "—"),
        ))
    if payment_rows:
        from apps.credits.analysis_details import supplier_payment_indicators
        paid = supplier_payment_indicators(details)
        def paid_shown(value, money=False):
            if value in (None, ""):
                return "—"
            return _money(value, currency) if money else str(value)
        last_payment = "—"
        if paid["last_date"]:
            last_payment = f"{paid['last_date']} · {paid_shown(paid['last_amount'], money=True)}"
        tables.append({
            "title": "Paiements fournisseurs",
            "headers": ["Début", "Fin", "Montant"] if payment_period else ["Date", "Fournisseur", "Montant", "Mode"],
            "rows": payment_rows,
            "widths": [36, 36, 40] if payment_period else [32, 60, 40, 42],
        })
        tables.append({
            "title": "Indicateurs des paiements",
            "headers": ["Indicateur", "Valeur"],
            "rows": [
                ("Total payé", paid_shown(paid["total"], money=True)),
                ("Nombre de périodes" if payment_period else "Nombre de paiements", paid_shown(paid["count"])),
                ("Montant moyen de la période" if payment_period else "Paiement moyen", paid_shown(paid["average"], money=True)),
                ("Dernière période" if payment_period else "Dernier paiement", last_payment),
            ],
            "widths": [90, 84],
        })
    from apps.credits.analysis_details import (
        collection_monthly_total, collection_period_indicators, sales_monthly_total, sales_period_indicators,
    )
    rhythm_labels = {"DAY": "Jour", "WEEK": "Semaine", "MONTH": "Mois"}
    periods = details.get("sales_periods")
    shared_period = str(details.get("analysis_period_mode") or "")
    period_mode = shared_period or str(details.get("sales_period_mode") or "")
    tables.extend(_dated_period_tables(
        currency, periods, period_mode, sales_period_indicators(details),
        "Chiffre d'affaires", "Indicateurs du chiffre d'affaires",
        "Chiffre d'affaires", "Chiffre d'affaires total", "CA moyen", "CA du mois",
    ))
    collections = details.get("collection_periods")
    collection_mode = shared_period or str(details.get("collection_period_mode") or "")
    tables.extend(_dated_period_tables(
        currency, collections, collection_mode, collection_period_indicators(details),
        "Encaissements", "Indicateurs des encaissements",
        "Montant encaissé", "Total encaissé", "Encaissement moyen", "Encaissé sur le mois",
    ))
    sales_rows = []
    sales_rhythm = str(details.get("sales_rhythm") or "")
    if not (isinstance(periods, list) and periods) and (sales_rhythm in rhythm_labels or details.get("sales_amount") not in (None, "")):
        sales_rows.append(("Rythme des ventes", rhythm_labels.get(sales_rhythm, "—")))
        sales_amount = details.get("sales_amount")
        sales_rows.append(("Montant des ventes", "—" if sales_amount in (None, "") else _money(sales_amount, currency)))
        sales_month = sales_monthly_total(details)
        sales_rows.append(("CA du mois", "—" if sales_month is None else _money(sales_month, currency)))
    collection_rhythm = str(details.get("collection_rhythm") or "")
    if not (isinstance(collections, list) and collections) and (collection_rhythm in rhythm_labels or details.get("collection_amount") not in (None, "")):
        sales_rows.append(("Rythme des encaissements", rhythm_labels.get(collection_rhythm, "—")))
        collected = details.get("collection_amount")
        sales_rows.append(("Montant encaissé", "—" if collected in (None, "") else _money(collected, currency)))
        collected_month = collection_monthly_total(details)
        sales_rows.append(("Encaissé sur le mois", "—" if collected_month is None else _money(collected_month, currency)))
    if sales_rows:
        tables.append({
            "title": "Ventes et encaissements",
            "headers": ["Indicateur", "Valeur"],
            "rows": sales_rows,
            "widths": [90, 84],
        })
    return tables


def _tpe_rows(item, currency: str, metrics) -> list[tuple]:
    labels = {
        "tpe_monthly_sales": "CA mensuel retenu (méthode TPE)",
        "tpe_sales_gap": "Écart CA retenu − CA déclaré ramené au mois",
        "tpe_monthly_purchases": "Achats mensuels retenus",
        "tpe_purchases_invoices": "Achats mensuels selon les factures",
        "tpe_purchases_ledger": "Achats mensuels selon le cahier",
        "tpe_purchases_cost_rate": "Achats mensuels selon le taux de coût",
        "tpe_cash_theoretical": "Trésorerie théorique depuis le dernier achat",
        "tpe_cash_gap": "Écart de trésorerie constaté",
        "tpe_safety_available": "Capacité disponible après retenue de prudence",
    }
    rows = []
    for key, label in labels.items():
        if metrics.get(key) is not None:
            rows.append((label, _money(metrics[key], currency)))
    conclusion = {
        "COHERENT": "Cohérent",
        "TO_JUSTIFY": "À justifier",
        "INCOHERENT": "Incohérent",
    }.get(metrics.get("tpe_cash_conclusion") or "")
    if conclusion:
        rows.append(("Conclusion du contrôle de caisse", conclusion))
    if metrics.get("tpe_safety_coverage") is not None:
        rows.append(("Couverture de la nouvelle échéance après retenue", f"{metrics['tpe_safety_coverage']} ×"))
    from apps.credits.analysis_details import selected_purchase_methods
    method_labels = {
        "INVOICES": "Factures fournisseurs",
        "LEDGER": "Cahier d'achats",
        "COST_RATE": "Taux de coût issu de la marge",
        "OTHER": "Autre méthode",
    }
    application = getattr(item, "application", None)
    informal = (
        getattr(application, "tax_regime", "") == "INFORMAL"
        and not item.is_corporate
        and not item.is_groupement
        and (item.has_side_activity or item.individual_profile in {"INDEPENDANT", "MIXTE"})
    )
    document_methods = {"INVOICES", "LEDGER"} if informal else set()
    methods = [
        method_labels[code]
        for code in selected_purchase_methods(item.analysis_details or {})
        if code in method_labels and code not in document_methods
    ]
    if methods:
        rows.append(("Méthode d'achats" if len(methods) == 1 else "Méthodes d'achats", ", ".join(methods)))
    comment = _detail_text(item, "purchase_comment")
    if comment:
        rows.append(("Commentaire sur les achats", comment))
    return rows


def _person(user) -> str:
    if user is None:
        return "—"
    name = ""
    if hasattr(user, "get_full_name"):
        name = (user.get_full_name() or "").strip()
    return name or getattr(user, "email", None) or str(user)


def _client_rows(client) -> list[tuple[str, str]]:
    if client is None:
        return []
    address = " ".join(part for part in (client.address, client.city, client.country) if part)
    if client.client_type == client.ClientType.INDIVIDUAL:
        identifiers = [
            ("Type de pièce", client.get_id_document_type_display()),
            ("N° de pièce d'identité", client.national_id),
            ("Expiration de la pièce", _date(client.id_document_expiry_date)),
            ("Profession", client.profession),
        ]
    else:
        identifiers = [
            ("Forme juridique", client.get_legal_form_display()), ("Sigle", client.sigle),
            ("RCCM", client.rccm), ("IFU", client.ifu), ("NINEA", client.ninea),
        ]
    rows = _kept_rows([
        ("Emprunteur", client.display_name), ("Type de client", client.get_client_type_display()),
        ("Matricule", client.reference), ("Statut KYC", client.get_kyc_status_display()),
        ("Dernière validation KYC", _date(client.kyc_validated_at)),
        *identifiers,
        ("Téléphone", client.phone),
        ("E-mail", client.email),
        ("Adresse", address),
        ("Compte", client.cbs_account_number),
        ("Identifiant CBS", client.cbs_client_id),
    ])
    return rows


def _kept_rows(pairs) -> list[tuple[str, str]]:
    return [(label, _text(value)) for label, value in pairs if _filled(value)]


def _profile_blocks(application, currency: str, *, client_visible: bool) -> dict:
    client = application.client
    applicant_identity = []
    if client_visible and client is not None and getattr(client, "client_type", "") == "INDIVIDUAL":
        spouse = " ".join(
            part for part in (getattr(client, "spouse_last_name", ""), getattr(client, "spouse_first_name", "")) if part
        )
        applicant_identity = [
            ("Civilité", client.get_civility_display() if getattr(client, "civility", "") and hasattr(client, "get_civility_display") else ""),
            ("Nom", getattr(client, "last_name", "")),
            ("Prénom", getattr(client, "first_name", "")),
            ("Date de naissance", _date(client.birth_date) if getattr(client, "birth_date", None) else ""),
            ("Pays de naissance", getattr(client, "birth_country", "")),
            ("Ville ou commune de naissance", getattr(client, "birth_city", "")),
            ("Nationalité", getattr(client, "nationality", "")),
            ("Situation matrimoniale", client.get_marital_status_display() if getattr(client, "marital_status", "") and hasattr(client, "get_marital_status_display") else ""),
            ("Conjoint", spouse),
            ("Téléphone du conjoint", getattr(client, "spouse_phone", "")),
            ("Profession du conjoint", getattr(client, "spouse_profession", "")),
        ]
    financing = []
    if application.project_total_cost not in (None, "", 0, Decimal("0")):
        financing.append(("Coût total du projet", _money(application.project_total_cost, currency)))
    if application.personal_contribution not in (None, "", 0, Decimal("0")):
        financing.append(("Apport personnel", _money(application.personal_contribution, currency)))
    from .amounts import financing_summary
    from .pricing import quote_pricing
    quote = quote_pricing(application)
    plan = financing_summary(application, quote["fees"])
    receipts = application.offer_receipts.order_by("-created_at")
    loan = getattr(application, "loan", None)
    from apps.collections.legal_releases import application_post_loss
    post_loss = application_post_loss(loan)
    if post_loss:
        for key, label in (("booked","Capital radié comptabilisé"),("recovered","Capital encaissé après radiation"),
                           ("waived","Capital remis par acte juridique"),("remaining","Capital restant dû après radiation")):
            financing.append((label, _money(post_loss[key],currency)))
    receipt = (receipts.filter(terms__as_of=loan.disbursed_at.isoformat()) if loan else receipts).first()
    if loan and loan.cbs_disbursement_status == "LOCAL":
        posting = getattr(loan, "local_funding_posting", None)
        financing.append(("Versement initial local", "Rapproché avec le grand livre" if posting else "Mise en place enregistrée · rapprochement en attente"))
        if posting:
            financing.extend([("Date de valeur constatée", _date(posting.value_date)),
                              ("Net versé au client", _money(posting.local_details["net_received"],currency)),
                              ("Frais constatés", _money(posting.local_details["fees_charged"],currency))])
    offer = receipt.terms if receipt else quote.get("regulated_offer")
    if offer:
        if receipt:
            financing.append(("Dernière offre remise au client le", _date(receipt.received_on)))
        financing.extend([("Date de financement prévue dans l’offre", offer["as_of"]),
                          ("TEG annuel / taux de période", f"{offer['annual_pct']} % / {offer['period_pct']} %"),
                          ("Période / plafond légal", f"{offer['unit']} / {offer['cap_pct']} %"),
                          ("Taux nominal", f"{offer['nominal_pct']} %"),
                          ("Net versé selon l’offre", _money(offer["net_received"],currency)),
                          ("Qualification du barème", offer["qualification"])])
        for fee in offer["fees"]:
            financing.append((fee["label"], f"{_money(fee['gross'],currency)} · inclus au TEG {_money(fee['included'],currency)}"))
    for key, label in (("requested_share", "Part demandée du coût total"), ("proposed_share", "Part proposée du coût total"), ("approved_share", "Part accordée du coût total")):
        if plan[key] is not None:
            financing.append((label, _rate(plan[key])))
    for label, value in (("Crédit net après frais (indicatif)", plan["net_credit"]),
                         ("Apport propre vérifié", application.verified_contribution),
                         ("Autres financements confirmés", application.confirmed_cofinancing),
                         ("Besoin restant après crédit net et ressources confirmées", plan["funding_gap"])):
        if value is not None:
            financing.append((label, _money(value, currency)))
    if application.funding_evidence:
        financing.append(("Preuve des fonds", application.funding_evidence))
    if application.funding_verified_on:
        financing.append(("Fonds vérifiés le", _date(application.funding_verified_on)))
    individual = client is not None and getattr(client, "client_type", "") == "INDIVIDUAL"
    cycle = [] if individual else [
        ("Délai paiement clients", f"{application.avg_client_payment_days} j" if application.avg_client_payment_days is not None else ""),
        ("Délai paiement fournisseurs", f"{application.avg_supplier_payment_days} j" if application.avg_supplier_payment_days is not None else ""),
    ]
    commercial = [
        ("Début de l'activité", _date(application.activity_start_date) if application.activity_start_date else ""),
        ("Adresse de l'activité", application.exact_address),
        ("Clientèle", application.clientele),
        ("Régime fiscal", application.get_tax_regime_display() if application.tax_regime else ""),
        *cycle,
        ("Zone de chalandise", application.get_catchment_area_display() if application.catchment_area else ""),
    ]
    return {
        "activity": [] if individual else _kept_rows(commercial),
        "applicant": _kept_rows(applicant_identity + [
        ("Parcours", application.get_earning_path_display() if application.earning_path else ""),
        ("Régime matrimonial", application.get_marital_regime_display() if application.marital_regime else ""),
        ("Le conjoint a un revenu", _yes(application.spouse_has_income) if application.spouse_has_income is not None else ""),
        ("Enfants à charge", application.children_count if application.children_count is not None else ""),
        ("Personnes à charge", application.dependents_count if application.dependents_count is not None else ""),
        ("Logement", application.get_housing_status_display() if application.housing_status else ""),
        ("Ancienneté dans le logement (mois)", application.housing_seniority_months if application.housing_seniority_months is not None else ""),
        ("Profession", application.employment_profession),
        ("Poste occupé", application.job_title),
        ("Employeur", application.employer_name),
        ("Adresse de l'employeur", application.employer_address),
        ("Téléphone de l'employeur", application.employer_phone),
        ("Secteur de l'employeur", application.employer_sector),
        ("Type de contrat", application.get_contract_type_display() if application.contract_type else ""),
        ("Fin du contrat", _date(application.contract_end_date) if application.contract_type == "CDD" and application.contract_end_date else ""),
        ("Ancienneté dans l'emploi (mois)", application.job_seniority_months if application.job_seniority_months is not None else ""),
        ("Ancienneté professionnelle (mois)", application.career_seniority_months if application.career_seniority_months is not None else ""),
        ("Salaire domicilié", _yes(application.salary_domiciliation) if application.employer_name or application.contract_type or application.salary_domiciliation else ""),
        ("Activité", application.activity_name),
        ("Métier", application.activity_trade),
        ("Nature de l'activité", application.get_activity_nature_display() if application.activity_nature else ""),
        ("Offre principale", application.activity_offer),
        ("Secteur de l'activité", application.activity_sector),
        ("Mode d'exploitation", application.get_activity_operation_display() if application.activity_operation else ""),
        ("Approvisionnement", application.activity_supply),
        ("Local de l'activité", application.get_activity_premises_status_display() if application.activity_premises_status else ""),
        ("Autorisation d'exercer", application.get_activity_authorization_display() if application.activity_authorization else ""),
        ("Référence de l'autorisation", application.activity_authorization_ref),
        ("IFU de l'activité", "" if application.tax_regime == "INFORMAL" else application.activity_ifu),
        ("RCCM de l'activité", "" if application.tax_regime == "INFORMAL" else application.activity_rccm),
        ("NINEA", "" if application.tax_regime == "INFORMAL" else application.activity_ninea),
        ] + (commercial if individual else [])),
        "banking": _kept_rows([
            item
            for index, account in enumerate(application.external_accounts.all(), start=1)
            for item in (
                (f"{index}. Institution", account.institution_name),
                (f"{index}. Ouverture", _date(account.opened_on) if account.opened_on else ""),
                (f"{index}. Numéro de compte", account.account_number),
                (f"{index}. Mouvements créditeurs (3 mois)", account.credit_movement_count if account.credit_movement_count is not None else ""),
                (f"{index}. Volume créditeur", _money(account.credit_movement_volume, currency) if account.credit_movement_volume not in (None, "") else ""),
                (f"{index}. Relevé", "Joint" if account.statement else ""),
            )
        ]),
        "special": _kept_rows([
            ("Conditions particulières", application.special_conditions),
            ("Conditions suspensives", application.suspensive_conditions),
        ]),
        "compliance": _kept_rows(
            ([("Bénéficiaire effectif", application.beneficial_owner)] if getattr(client, "client_type", "") != "INDIVIDUAL" else [])
            + ([("Personne politiquement exposée", "Oui"), ("Explication", application.pep_details)] if application.is_pep else [])
        ),
        "financing": financing,
        "premises": application.get_premises_status_display() if application.premises_status else "",
    }


def _nonzero_money_rows(item, currency: str, fields) -> list[tuple[str, str]]:
    rows = []
    for attr, label in fields:
        try:
            value = getattr(item, attr, None)
        except Exception:
            value = None
        if value in (None, "", 0, Decimal("0")):
            continue
        rows.append((label, _money(value, currency)))
    return rows


def _detail_text(item, key: str) -> str:
    value = (item.analysis_details or {}).get(key)
    return value.strip() if isinstance(value, str) else ""


def _balance_comparison_rows(item, currency: str) -> list[tuple[str, str]]:
    from apps.credits.analysis_details import activity_balance_reading, household_patrimony_total, net_patrimony

    details = item.analysis_details or {}
    current = {
        "stock": item.activity_stock_value, "receivables": item.activity_receivables,
        "cash": item.activity_cash_available, "fixed": item.activity_fixed_assets,
        "debt": item.activity_supplier_debt,
    }
    previous = {
        "stock": details.get("activity_stock_prev"), "receivables": details.get("activity_receivables_prev"),
        "cash": details.get("activity_cash_prev"), "fixed": details.get("activity_fixed_assets_prev"),
        "debt": details.get("activity_supplier_debt_prev"),
    }
    reading = activity_balance_reading(current, previous)
    rows = []
    if reading["assets_prev"] is not None or reading["bfr_prev"] is not None or reading["net_prev"] is not None:
        for label, key in (
            ("Actif N-1", "assets_prev"), ("Variation de l'actif", "assets_variation"),
            ("BFR N-1", "bfr_prev"), ("Variation du BFR", "bfr_variation"),
            ("Situation nette N", "net"), ("Situation nette N-1", "net_prev"),
        ):
            if reading[key] is not None:
                rows.append((label, _money(reading[key], currency)))
    household = household_patrimony_total(
        details, item.personal_savings, item.personal_real_estate_value,
        item.personal_vehicle_value, item.personal_productive_assets,
    )
    combined = net_patrimony(reading["net"], household)
    if household not in (None, Decimal("0")):
        rows.append(("Patrimoine du ménage", _money(household, currency)))
    if household not in (None, Decimal("0")) and combined is not None:
        rows.append(("Patrimoine net", _money(combined, currency)))
    comment = details.get("patrimony_comment")
    if isinstance(comment, str) and comment.strip():
        rows.append(("Autres détails du patrimoine", comment.strip()))
    return rows


def _operating_charge_rows(item, currency: str) -> list[tuple[str, str]]:
    labels = (
        ("activity_charge_place", "Loyer ou droit de place"),
        ("activity_charge_staff", "Personnel et aides"),
        ("activity_charge_transport", "Transport"),
        ("activity_charge_utilities", "Eau et électricité"),
        ("activity_charge_telecom", "Téléphone"),
        ("activity_charge_maintenance", "Entretien et réparations"),
        ("activity_charge_fees", "Taxes et redevances"),
        ("activity_charge_supplies", "Emballages et consommables"),
    )
    details = item.analysis_details or {}
    rows = []
    for key, label in labels:
        amount = details.get(key)
        if amount in (None, ""):
            continue
        rows.append((label, _money(amount, currency)))
    return rows + _extra_money_rows(item, currency, "activity_extra_charges")


def _extra_money_rows(item, currency: str, key: str) -> list[tuple[str, str]]:
    rows = []
    for line in (item.analysis_details or {}).get(key) or []:
        if not isinstance(line, dict):
            continue
        label = str(line.get("label") or "").strip()
        amount = line.get("amount")
        if not label or amount in (None, ""):
            continue
        rows.append((label, _money(amount, currency)))
    return rows


def _extra_activity_rows(item, currency: str, weight) -> list[tuple[str, str]]:
    weight = _optional_decimal(weight)
    rows = []
    for line in (item.analysis_details or {}).get("extra_activities") or []:
        if not isinstance(line, dict):
            continue
        label = str(line.get("label") or "").strip()
        turnover = line.get("turnover")
        expenses = line.get("expenses")
        if not label or (turnover in (None, "") and expenses in (None, "")):
            continue
        sales, costs = _optional_decimal(turnover), _optional_decimal(expenses)
        net = sales - costs if sales is not None and costs is not None else None
        retained = net if net is not None and net <= 0 else (
            net * weight / 100 if net is not None and weight is not None else None
        )
        rows.append((label, f"Recettes {_money(sales, currency)} · Charges {_money(costs, currency)} · "
                     f"Marge {_money(net, currency)} · Revenu retenu sur la période {_money(retained, currency)}"))
    return rows


def _dec_positive(value) -> bool:
    try:
        return Decimal(str(value)) > 0
    except Exception:
        return False


def _plain_days(raw) -> str:
    try:
        number = Decimal(str(raw))
        if number == number.to_integral_value():
            return str(int(number))
    except (InvalidOperation, TypeError, ValueError):
        pass
    return str(raw)


def _observed_payment_delays(application, item) -> list[tuple[str, str]]:
    """Cycle observé de l'activité. L'analyse prime ; le profil ne sert que tant qu'elle ne l'a pas repris."""
    client = getattr(application, "client", None)
    if getattr(client, "client_type", "") != "INDIVIDUAL":
        return []
    details = item.analysis_details or {}
    rows = []
    for key, attr, label in (
        ("observed_client_payment_days", "avg_client_payment_days", "Délai moyen paiement clients"),
        ("observed_supplier_payment_days", "avg_supplier_payment_days", "Délai moyen paiement fournisseurs"),
    ):
        if key in details:
            raw = details.get(key)
            text = "" if raw in (None, "") else f"{_plain_days(raw)} j"
        else:
            raw = getattr(application, attr, None)
            text = "" if raw is None else f"{raw} j"
        if text:
            rows.append((label, text))
    return rows


def _consulted_documents(application, item) -> str:
    if (
        getattr(application, "tax_regime", "") != "INFORMAL"
        or item.is_corporate
        or item.is_groupement
        or not (item.has_side_activity or item.individual_profile in {"INDEPENDANT", "MIXTE"})
    ):
        return ""
    from apps.credits.analysis_details import selected_purchase_methods

    details = item.analysis_details or {}
    labels = []
    if item.activity_records_available:
        labels.append("Cahier de caisse")
    if details.get("consulted_sales_book") == "yes":
        labels.append("Cahier de ventes")
    if details.get("consulted_sales_invoices") == "yes":
        labels.append("Factures de vente")
    if details.get("consulted_bank_statements") == "yes":
        labels.append("Relevés bancaires ou mobile money")
    if item.stock_count_verified:
        labels.append("Inventaire de stock")
    methods = set(selected_purchase_methods(details))
    if details.get("consulted_purchase_invoices") == "yes" or (
        details.get("consulted_purchase_invoices") != "" and "INVOICES" in methods
    ):
        labels.append("Factures fournisseurs")
    if details.get("consulted_purchase_ledger") == "yes" or (
        details.get("consulted_purchase_ledger") != "" and "LEDGER" in methods
    ):
        labels.append("Cahier d'achats")
    if item.cash_position_verified:
        labels.append("Caisse et banques")
    return ", ".join(labels)


def _analyses(application, currency: str) -> list[dict]:
    from django.db.models import Prefetch

    from .dossier_pdf_finance import analysis_profile, decision_blocks
    from .models import FinancialAnalysis, FinancialDocument

    analyses = []
    reference = FinancialAnalysis.reference_for(application)
    items = application.financial_analyses.filter(tenant_id=application.tenant_id).select_related("created_by").prefetch_related(
        Prefetch("documents", queryset=FinancialDocument.objects.filter(tenant_id=application.tenant_id)),
    ).order_by("-created_at", "-pk")
    for item in items:
        is_reference = reference is not None and reference.pk == item.pk
        profile = analysis_profile(item)
        # Comme la fiche de consultation, relire l'exercice de référence même
        # pour les dossiers historiques. Cette instance n'est jamais enregistrée.
        item.apply_statement_inputs()
        metrics, highlights, decisions = decision_blocks(item, currency)
        details = item.analysis_details or {}
        analysis_date = _date(item.analysis_date or item.created_at)
        author = _person(item.created_by) if item.created_by_id else ""
        recommendation = item.get_recommendation_display() if item.recommendation else ""
        sections = [{
            "title": "Fondements de l’analyse",
            "rows": _kept_rows([
                ("Période de référence", item.get_reference_period_display()),
                ("Source principale de remboursement", item.primary_repayment_source),
                ("Fiabilité des informations", item.get_information_quality_display()),
                ("Date d’arrêté des données", _date(item.financial_statement_date) if item.financial_statement_date else None),
                ("Mois de relevés examinés", item.bank_statement_months),
                ("Contrôles effectués", ", ".join(label for label, done in [
                    ("Pièces financières", item.financial_documents_verified), ("Visite terrain", item.field_visit_confirmed),
                    ("Inventaire des stocks", item.stock_count_verified), ("Caisse et banques", item.cash_position_verified),
                ] if done)),
                ("Documents consultés", _consulted_documents(application, item)),
                ("Observations sur les vérifications", item.verification_comment),
                ("Contexte", _detail_text(item, "analysis_context_comment")),
            ]),
        }]
        period = metrics.get("statement_period")
        if period:
            sections[0]["rows"] = [(label, value) for label, value in sections[0]["rows"] if label != "Période de référence"]
            period_dates = " au ".join(value for value in (period.get("start"), period.get("end")) if value)
            sections[0]["rows"].insert(0, ("Exercice retenu pour les calculs", period_dates))
        sections.extend(decisions)
        if item.is_corporate:
            flow_rows = _institution_credit_rows(item, currency)
            if flow_rows:
                sections.append({
                    "title": "Mouvements créditeurs du compte dans l'institution",
                    "rows": flow_rows,
                })
        if not item.is_corporate and not item.is_groupement:
            sections.extend([
                {"title": "Revenus du ménage", "rows": _nonzero_money_rows(item, currency, [
                    ("salary_income", "Salaire net"),
                    ("spouse_income", "Revenus du conjoint"),
                    ("rental_income", "Loyers / rentes"),
                    ("pension_income", "Pension"),
                    ("variable_income", "Primes / revenus variables"),
                    ("other_activity_income", "Revenus d'activité hors bloc dédié"),
                    ("other_income", "Autres revenus"),
                ]) + _extra_money_rows(item, currency, "extra_income") + _kept_rows([
                    ("Justificatifs des revenus", _detail_text(item, "household_income_evidence")),
                ])},
                {"title": "Charges du ménage", "rows": _nonzero_money_rows(item, currency, [
                    ("rent_expense", "Logement"),
                    ("food_expense", "Alimentation"),
                    ("utilities_expense", "Eau / électricité / téléphone"),
                    ("transport_expense", "Transport"),
                    ("education_expense", "Scolarité"),
                    ("health_expense", "Santé"),
                    ("tontine_expense", "Tontines"),
                    ("social_contributions", "Cotisations / assurances"),
                    ("family_support_expense", "Soutien familial"),
                    ("other_monthly_obligations", "Autres obligations sur la période"),
                ]) + _extra_money_rows(item, currency, "extra_charges")},
                {"title": "Emploi et stabilité", "rows": _kept_rows([
                    ("Employeur", item.employer_name),
                    ("Secteur", item.employer_sector),
                    ("Type d'emploi", item.get_employment_type_display() if item.employment_type else ""),
                    ("Ancienneté (mois)", item.employment_seniority_months if item.employment_seniority_months is not None else ""),
                    ("Retenues déjà prélevées", _money(item.salary_deductions, currency) if _dec_positive(item.salary_deductions) else ""),
                    ("Salaire domicilié / traçable", "Oui" if item.salary_paid_through_bank else ""),
                    ("Salaire vérifié", "Oui" if item.salary_verified else ""),
                    ("Perspectives de l'emploi", _detail_text(item, "employment_outlook")),
                ]) if item.individual_profile != "INDEPENDANT" else []},
                {"title": "Patrimoine du ménage", "rows": _nonzero_money_rows(item, currency, [
                    ("personal_savings", "Épargne disponible"),
                    ("personal_real_estate_value", "Immobilier"),
                    ("personal_vehicle_value", "Véhicules"),
                    ("personal_productive_assets", "Actifs productifs du ménage"),
                ]) + _kept_rows([
                    ("Propriété des actifs", _detail_text(item, "asset_ownership")),
                    ("Qualité des créances", _detail_text(item, "receivables_quality")),
                ])},
            ])
        elif item.is_groupement:
            sections.append({"title": "Groupement", "rows": _nonzero_money_rows(item, currency, [
                ("collective_contributions", "Cotisations"),
                ("collective_other_income", "Autres recettes"),
                ("collective_operating_expenses", "Fonctionnement"),
                ("collective_savings", "Épargne"),
            ]) + (_nonzero_money_rows(item, currency, [
                ("group_activity_turnover", "CA commun"), ("group_activity_expenses", "Charges de l’activité commune"),
            ]) if item.uses_group_activity else []) + _kept_rows([
                ("Membres", item.members_count), ("Cotisants actifs", item.active_contributing_members),
                ("Membres en retard", item.members_with_arrears), ("Engagement solidaire", _yes(item.solidarity_commitment)),
                ("Commentaire", item.group_comment),
                ("Composition du bureau", _detail_text(item, "group_bureau")),
                ("Rythme des réunions", _detail_text(item, "group_meeting_rhythm")),
                ("Règlement intérieur vérifié", "Oui" if (item.analysis_details or {}).get("group_rules_verified") == "yes" else ""),
            ])})
        else:
            sections.append({"title": "Compte de résultat et bilan", "rows": _nonzero_money_rows(item, currency, [
                ("turnover", "Chiffre d'affaires"),
                ("gross_margin", "Marge brute"),
                ("ebe", "EBE"),
                ("net_result", "Résultat"),
                ("cash_flow", "Capacité d'autofinancement reconstituée"),
                ("total_assets", "Total actif"),
                ("total_debts", "Total dettes"),
                ("equity", "Fonds propres"),
                ("ongoing_credit_balance", "Encours financier"),
            ]) + [(label, _money(metrics[key], currency)) for label, key in [
                ("Fonds de roulement", "working_capital"), ("Besoin en fonds de roulement", "bfr"),
                ("Trésorerie nette", "treasury_net"), ("Écart entre résultat calculé et résultat lu sur l’état", "statement_result_gap"),
                ("Seuil de rentabilité", "break_even_turnover"),
            ] if metrics.get(key) is not None]})
        if item.is_individual and (item.has_side_activity or item.individual_profile in {"INDEPENDANT", "MIXTE"}):
            sections.append({"title": "Activité", "rows": _nonzero_money_rows(item, currency, [
                ("activity_turnover", "Recettes d'activité"),
                ("activity_expenses", "Charges d'activité"),
                ("activity_purchases", "Dont achats"),
            ]) + _operating_charge_rows(item, currency) + _nonzero_money_rows(item, currency, [
                ("activity_stock_value", "Stock"),
                ("activity_receivables", "Créances clients"),
                ("activity_cash_available", "Trésorerie de l'activité"),
                ("activity_fixed_assets", "Actifs productifs de l'activité"),
            ]) + _balance_comparison_rows(item, currency) + _kept_rows([
                ("Période d'analyse", " · ".join(part for part in (
                    " – ".join(part for part in (
                        str((item.analysis_details or {}).get("analysis_period_start") or ""),
                        str((item.analysis_details or {}).get("analysis_period_end") or ""),
                    ) if part),
                    {"DAY": "Jour", "WEEK": "Semaine", "MONTH": "Mois", "SEMESTER": "Semestre"}.get(str((item.analysis_details or {}).get("analysis_period_mode") or ""), ""),
                ) if part)),
                ("Activité", item.activity_name),
                ("Commentaire", item.activity_comment),
            ]) + _observed_payment_delays(application, item) + _extra_activity_rows(item, currency, metrics.get("income_weight"))})
        if item.has_activity_path:
            sections.append({"title": "Reconstitution et contrôle de l’activité", "rows": _tpe_rows(item, currency, metrics) + _kept_rows([
                ("Modèle économique", details.get("business_model")), ("Saisonnalité", details.get("seasonality")),
                ("Vérification des ventes", details.get("sales_verification")), ("Risques sur le stock", details.get("stock_risks")),
            ])})
        if item.uses_campaign or item.uses_creation:
            project = []
            if item.uses_campaign:
                project.extend([
                    ("Campagne", details.get("campaign_name")), ("Durée de mensualisation du surplus (mois)", metrics.get("campaign_duration_months")),
                    ("Calendrier", details.get("campaign_calendar")), ("Débouchés", details.get("campaign_sales")),
                ])
            if item.uses_creation:
                project.extend([
                    ("Activité créée", details.get("creation_activity")), ("Montée en charge", details.get("creation_ramp")),
                    ("Hypothèses de création", details.get("creation_assumptions")),
                ])
            sections.append({"title": "Projet et hypothèses d’exploitation", "rows": _kept_rows(project)})
        documents = [
            (doc.label or "Fichier", _file_name(doc.file))
            for doc in item.documents.all()
        ]
        sections.append({"title": "Avis de l’analyste et suivi", "rows": _kept_rows([
            ("Points forts", item.strengths), ("Points de vigilance", item.weaknesses),
            ("Conditions proposées", item.recommended_conditions), ("Avis de l'analyste", item.comment),
            ("Plan de financement", details.get("financing_plan")), ("Comportement bancaire", details.get("banking_behavior")),
            ("Écarts avec le bureau de crédit", details.get("bureau_discrepancies")), ("Suivi proposé", details.get("monitoring_plan")),
        ]) + documents})
        analyses.append({
            "title": f"Analyse du {analysis_date}",
            "is_reference": is_reference, "is_draft": item.is_draft, "date": analysis_date,
            "author": author, "profile": profile, "recommendation": recommendation, "highlights": highlights,
            "sections": [block for block in sections if block["rows"] or block.get("tables")],
            "tables": _comparison_tables(item, currency),
        })
    return sorted(analyses, key=lambda item: not item["is_reference"])


def _guarantees(application, user, currency: str):
    from apps.common.access import apply_data_scope
    from .collateral import collateral_valuation, haircut_key_for_guarantee
    from .models import AnalysisThreshold

    guarantees = apply_data_scope(application.guarantees.filter(tenant_id=application.tenant_id), user)
    rows = []
    valuations = []
    thresholds = AnalysisThreshold.for_application(application)
    for item in guarantees.select_related("client", "surety").order_by("created_at", "pk"):
        if item.belongs_to_applicant:
            owner = item.client.display_name if item.client_id else "—"
        elif item.surety_id:
            owner = item.surety.display_name
        else:
            owner = item.owners or "—"
        unit = item.valuation_currency or "devise à confirmer"
        same_unit = item.valuation_currency == currency
        rows.append((
            item.reference or "—",
            item.get_guarantee_type_display(),
            item.get_status_display(),
            _money(item.current_value if item.current_value is not None else item.expertise_value, unit),
            owner,
            item.description or item.address or "—",
        ))
        _, prior, costs, retained, issue = collateral_valuation(item, thresholds)
        haircut = getattr(thresholds, haircut_key_for_guarantee(item), None)
        valuations.append((
            item.reference or "—", _money(item.current_value, unit),
            f"{haircut} %" if haircut is not None else "—",
            _money(prior, unit) if item.prior_lien_amount is not None else "—",
            _money(costs, unit) if item.realization_costs is not None else "—",
            _money(retained if item.status == "ACTIVE" else 0, unit) if same_unit and item.current_value is not None else "—",
            issue or ("Devise incompatible ou inconnue" if not same_unit else "Hors couverture" if item.status != "ACTIVE" else ""),
        ))
    return rows, valuations


def _sureties(application, user, currency: str) -> list[tuple]:
    from apps.common.access import DataScope, apply_related_data_scope, effective_data_scope
    from apps.sureties.models import SuretyEngagement

    rows = []
    show_total = user.has_perm("sureties.view_surety") and effective_data_scope(user) == DataScope.TENANT
    engagements = SuretyEngagement.objects.filter(application=application, tenant_id=application.tenant_id).select_related("surety")
    engagements = apply_related_data_scope(engagements, user, "application__agency")
    for item in engagements:
        name = item.surety.display_name if item.surety_id else "—"
        committed = available = "—"
        if show_total and item.surety_id:
            totals = item.surety.committed_by_currency()
            committed = " · ".join(_money(value, unit) for unit, value in sorted(totals.items())) or _money(0, currency)
            ceiling = item.surety.commitment_ceiling
            if ceiling:
                error = item.surety.exposure_error(totals, currency=currency)
                available = "À rapprocher" if error else _money(item.surety.ceiling_limits()[currency] - totals.get(currency, 0), currency)
        rows.append((
            name,
            _money(item.amount, currency),
            item.get_status_display(),
            committed, available,
        ))
    return rows


def _documents(application, user) -> dict:
    from apps.catalog.models import ChecklistItem
    from apps.documents.access import visible_documents
    from apps.documents.ged_bridge import credit_document_origin_key
    from .governance import checklist_document_status, checklist_documents, checklist_labels
    from .instruction_policy import get_instruction_policy

    can_read_ged = user.has_perm("documents.view_document")
    can_read_files = user.has_perm("credits.view_creditdocument")
    ged = visible_documents(checklist_documents(application), application.tenant_id, user) if can_read_ged else ()
    policy = get_instruction_policy(application.tenant_id, application=application)
    expected = [str(row.get("label") or "").strip() for row in application.document_checklist or [] if isinstance(row, dict)]
    expected.extend(ChecklistItem.objects.filter(product=application.product, is_mandatory=True).values_list("label", flat=True))
    joined = set()
    verified = set()
    mirrored = set()
    files = []
    for doc in ged:
        labels = checklist_labels(doc)
        joined.update(labels)
        state = checklist_document_status(doc, policy)
        if state == "Vérifiée":
            verified.update(labels)
        mirrored.add(doc.origin_key)
        files.append((doc.name, state, _file_name(doc.file)))
    for doc in application.documents.all() if can_read_files else ():
        if doc.file and credit_document_origin_key(doc) not in mirrored:
            joined.add(doc.label.strip().casefold())
            files.append((doc.label or "Pièce", "Document", _file_name(doc.file)))
    missing = []
    for label in dict.fromkeys(filter(None, expected)):
        key = label.strip().casefold()
        if key not in joined:
            missing.append((label, "Non jointe" if can_read_ged and can_read_files else "Présence non vérifiable avec vos droits"))
        elif policy.require_verified_documents and key not in verified:
            missing.append((label, "Vérification requise"))
    if application.request_letter_scan and can_read_files:
        files.append(("Lettre de demande", "Scan", _file_name(application.request_letter_scan)))
    if can_read_files and application.tax_regime != "INFORMAL":
        for field, label in (
            (application.activity_ifu_scan, "IFU"),
            (application.activity_rccm_scan, "RCCM"),
            (application.activity_ninea_scan, "NINEA"),
        ):
            if field:
                files.append((label, "Scan", _file_name(field)))
    for photo in application.stock_photos.all() if can_read_files else ():
        files.append((photo.caption or "Photo", "Photo", _file_name(photo.image)))
    return {"missing": missing, "files": files, "has_checklist": any(expected)}


def _file_name(field) -> str:
    name = getattr(field, "name", "") or ""
    return name.replace("\\", "/").split("/")[-1] or "fichier"


def _schedule(application, currency: str) -> dict:
    from .simulation import dossier_schedule

    schedule = dossier_schedule(application)
    recorded = schedule["recorded"]
    rows = [
        (
            str(item["number"]), _date(item["due_date"]), _money(item["principal"], currency),
            _money(item["interest"], currency), _money(item["savings"], currency), _money(item["total"], currency),
            item["status"] if recorded else _money(item["balance"], currency),
        )
        for item in schedule["rows"]
    ]
    note = schedule["note"]
    if schedule["origin"]:
        note = f"{note} Date d’effet du calcul : {_date(schedule['origin'])}.".strip()
    return {"title": "Échéancier du prêt" if recorded else "Échéancier prévisionnel",
            "rows": rows, "note": note, "last": "Statut" if recorded else "Reste dû"}


def _exposure(application, user, currency: str) -> dict | None:
    if user is None or not user.has_perm("credits.view_creditexposureobservation"):
        return None
    from apps.clients.models import Client
    from apps.common.access import apply_data_scope
    from apps.credits.exposure import exposure_assessment

    try:
        result = exposure_assessment(application)
    except Exception:
        return {"rows": [], "note": "Les engagements n'ont pas pu être consolidés.", "failures": []}
    members = result.get("members") or []
    member_ids = [member["client"] for member in members]
    visible = apply_data_scope(
        Client.all_tenants.filter(tenant_id=application.tenant_id, pk__in=member_ids), user,
    )
    names = {str(client.pk): client.display_name for client in visible}
    restricted = any(pk not in names for pk in member_ids)
    currency = result.get("currency") or currency
    rows = []
    for row in members:
        if row["client"] not in names:
            continue
        rows.append((
            names[row["client"]],
            _money(row.get("external_total"), currency),
            _money(row.get("pending_total"), currency),
            _money(row.get("total"), currency),
            " ; ".join(row.get("issues") or []) or "—",
        ))
    note = result.get("note") or ""
    if restricted:
        note += " Certaines relations sont hors de votre périmètre. Le total du groupe et ses alertes consolidées sont réservés aux lecteurs habilités."
    return {
        "rows": rows,
        "note": note.strip(),
        "failures": [] if restricted else result.get("failures") or [],
        "client_total": result.get("client_total") if str(application.client_id) in names else None,
        "group_total": None if restricted else result.get("group_total"),
        "currency": currency,
    }


def _logo_bytes(tenant) -> bytes | None:
    logo = getattr(tenant, "logo", None)
    if logo is None or not getattr(logo, "name", ""):
        return None
    try:
        logo.open("rb")
        raw = logo.read()
    except Exception:
        return None
    finally:
        try:
            logo.close()
        except Exception:
            pass
    try:
        from PIL import Image

        with Image.open(io.BytesIO(raw)) as source:
            source.thumbnail((1200, 500), Image.Resampling.LANCZOS)
            image = source.convert("RGBA")
        out = io.BytesIO()
        image.save(out, format="PNG")
        return out.getvalue()
    except Exception:
        return None
