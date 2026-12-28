"""Exhaustivité de l'analyse de référence avant soumission du dossier."""
from decimal import Decimal

from apps.workflow.services import WorkflowError


def _dec(value):
    try:
        return Decimal(str(value or 0))
    except Exception:
        return Decimal("0")


def assert_analysis_ready_for_submission(application):
    """
    Bloque la soumission si l'analyse de référence est incomplète.

    - Recommandation obligatoire
    - Sections minimales selon le type de client
    - Produit exigeant une garantie : au moins une garantie ACTIVE ou caution
    """
    from apps.guarantees.models import Guarantee
    from apps.sureties.models import SuretyEngagement

    from .models import FinancialAnalysis

    reference = FinancialAnalysis.reference_for(application)
    if reference is None:
        raise WorkflowError(
            "Une analyse financière de référence est obligatoire avant soumission."
        )

    from apps.configuration.services import analysis_requirement_failures

    failures = analysis_requirement_failures(application, reference)
    if failures:
        raise WorkflowError(" ".join(failures))

    if not reference.recommendation:
        raise WorkflowError(
            "L'analyse de référence doit porter une recommandation "
            "(favorable, sous conditions ou défavorable) avant soumission."
        )

    if (
        reference.recommendation
        == FinancialAnalysis.Recommendation.CONDITIONAL
        and not (reference.recommended_conditions or "").strip()
    ):
        raise WorkflowError(
            "Pour une recommandation sous conditions, précisez les conditions "
            "dans l'analyse de référence."
        )

    ctype = getattr(application.client, "client_type", "") or reference.client_type

    creation = reference.uses_creation
    campaign_instead = _campaign_replaces_turnover(reference)
    if ctype == "INDIVIDUAL":
        from .analysis_details import incomplete_activity
        issue = incomplete_activity(reference.analysis_details)
        if issue:
            raise WorkflowError(issue)
        if _dec(reference.activity_turnover) > 0 and reference.activity_expenses is None and not (creation or campaign_instead):
            raise WorkflowError("Renseignez les charges de l’activité, y compris zéro, avant de soumettre le dossier.")
    if reference.uses_campaign and any(
        (reference.analysis_details or {}).get(key) in (None, "") for key in ("campaign_revenue", "campaign_charges")
    ):
        raise WorkflowError("Campagne : renseignez les recettes et les charges prévues, y compris zéro.")
    if ctype == "CORPORATE":
        if _dec(reference.turnover) <= 0 and not creation and not campaign_instead:
            raise WorkflowError(
                "Analyse entreprise incomplète : indiquez le chiffre d'affaires ou les recettes de campagne."
            )
    elif ctype == "PROFESSIONAL":
        if not reference.members_count:
            raise WorkflowError(
                "Analyse groupement incomplète : indiquez le nombre de membres."
            )
        if not creation and not campaign_instead and _dec(reference.collective_contributions) <= 0 and _dec(
            reference.group_activity_turnover
        ) <= 0:
            raise WorkflowError(
                "Analyse groupement incomplète : renseignez les cotisations "
                "ou les recettes de l'activité commune ou de la campagne."
            )
    else:
        profile = getattr(reference, "individual_profile", "") or ""
        has_salary = (
            _dec(reference.salary_income) > 0 or _dec(reference.net_salary) > 0
            or _dec(reference.pension_income) > 0
        )
        has_activity_ca = _dec(reference.activity_turnover) > 0 or _extra_activity_turnover(reference) > 0
        if not profile:
            if has_salary and (reference.has_side_activity or has_activity_ca):
                profile = FinancialAnalysis.IndividualProfile.MIXTE
            elif reference.has_side_activity or has_activity_ca:
                profile = FinancialAnalysis.IndividualProfile.INDEPENDANT
            else:
                profile = FinancialAnalysis.IndividualProfile.SALARIE

        if profile in (
            FinancialAnalysis.IndividualProfile.SALARIE,
            FinancialAnalysis.IndividualProfile.MIXTE,
        ):
            if not has_salary:
                raise WorkflowError(
                    "Analyse salarié incomplète : indiquez les revenus de salaire net ou de pension du demandeur."
                )
        if profile in (
            FinancialAnalysis.IndividualProfile.INDEPENDANT,
            FinancialAnalysis.IndividualProfile.MIXTE,
        ):
            if not has_activity_ca and not creation and not campaign_instead:
                raise WorkflowError(
                    "Analyse indépendant incomplète : indiquez le chiffre d'affaires "
                    "/ recettes de l'activité génératrice de revenus, ou les recettes de la campagne."
                )
        elif reference.has_side_activity and not has_activity_ca and not creation and not campaign_instead:
            raise WorkflowError(
                "Activité génératrice de revenus : indiquez le chiffre d'affaires "
                "/ recettes."
            )

        if reference.total_income <= 0 and not creation and not campaign_instead:
            if has_activity_ca:
                raise WorkflowError("Les recettes sont documentées, mais le revenu net du ménage après charges d’activité est nul ou déficitaire.")
            raise WorkflowError(
                "Analyse personne physique incomplète : les revenus du ménage "
                "(ou de l'activité) doivent être renseignés."
            )

    if creation and _dec(reference.projected_monthly_inflows) == 0 and _dec(reference.projected_monthly_outflows) == 0:
        raise WorkflowError(
            "Activité en création : la prévision de trésorerie porte le DSCR. "
            "Renseignez les encaissements ou les sorties. Le chiffre d'affaires passé n'est pas exigé."
        )

    from .analysis_details import detail_metrics, informal_service_without_goods

    detailed = detail_metrics(reference)
    statement_gap = detailed.get("statement_result_gap")
    if statement_gap is not None and abs(statement_gap) > Decimal("0.01"):
        raise WorkflowError(
            "Rapprochez le résultat net lu sur le dernier état avec le résultat recalculé avant soumission."
        )
    goods_closed = informal_service_without_goods(application, reference.analysis_details)
    if detailed.get("debt_service_reconciled", True) is None or reference.existing_debt_monthly is None:
        raise WorkflowError("Justifiez le service des dettes existantes. Une échéance inconnue rend la capacité indéterminée. Pour un différé, précisez le justificatif et la prochaine échéance.")
    if detailed.get("debt_service_reconciled") is False:
        raise WorkflowError(
            "Rapprochez les mensualités des engagements détaillés avec le total consolidé avant soumission."
        )
    if not goods_closed and detailed.get("tpe_cash_conclusion") in {"TO_JUSTIFY", "INCOHERENT"} and not str(
        (reference.analysis_details or {}).get("cash_check_comment") or ""
    ).strip():
        raise WorkflowError(
            "Le contrôle de trésorerie depuis le dernier achat présente un écart : "
            "expliquez-le dans le commentaire du contrôle avant soumission."
        )
    if detailed.get("forecast_deficit_months", 0) > 0 and not reference.recommended_conditions.strip():
        raise WorkflowError(
            "Le plan de trésorerie présente des mois déficitaires : précisez les mesures ou conditions proposées."
        )
    purpose_failures = _purpose_test_failures(application, reference, detailed)
    if purpose_failures:
        raise WorkflowError(" ".join(purpose_failures))
    from .analysis_details import sales_period_indicators

    dated_sales = (
        isinstance(reference.analysis_details, dict)
        and "sales_periods" in reference.analysis_details
        and sales_period_indicators(reference.analysis_details).get("monthly") is not None
    )
    gap = None if dated_sales else detailed.get("minimal_cash_gap")
    if gap is not None and gap != 0 and not _detail_text(reference, "minimal_cash_comment"):
        raise WorkflowError(
            "Le document de trésorerie minimale présente un écart entre la clôture lue et la clôture calculée : "
            "expliquez-le dans son commentaire."
        )
    product = application.product
    if product and getattr(product, "requires_guarantee", False):
        has_g = application.guarantees.filter(
            valuation_currency=application.currency,
            status__in=(Guarantee.Status.ACTIVE, Guarantee.Status.PENDING)
        ).exists()
        has_s = SuretyEngagement.objects.filter(
            application=application,
            status=SuretyEngagement.Status.ACTIVE,
        ).exists()
        if not has_g and not has_s:
            raise WorkflowError(
                "Le produit exige une garantie ou une caution : "
                "rattachez-en au moins une avant soumission."
            )

    capacity_message = capacity_blocks_submission(application, reference)
    if capacity_message:
        raise WorkflowError(capacity_message)

    return reference


def capacity_blocks_submission(application, reference):
    """La soumission s'arrête si l'effort du crédit n'est pas couvert."""
    if reference is None:
        return ""
    from .analytics import compute_metrics
    from .models import AnalysisThreshold

    metrics = compute_metrics(
        reference,
        AnalysisThreshold.for_application(application, individual_profile=reference.individual_profile),
        recalculate_installment=True,
    )
    if not metrics["installment_known"]:
        return "L'échéancier du crédit est incalculable. Vérifiez les conditions du prêt avant la soumission."
    if metrics.get("external_calendar_complete") is False:
        return "Inscrivez chaque échéance externe différée dans le service des dettes du plan de trésorerie au mois correspondant."
    if metrics.get("debt_service_known") is False:
        return "Le service des dettes existantes doit être complet et rapproché pour évaluer la capacité."
    if metrics.get("external_service_unverified_rows"):
        rows = ", ".join(str(i) for i in metrics["external_service_unverified_rows"])
        return f"Indiquez la référence du justificatif de service de la dette pour les engagements externes suivants : {rows}."
    if "external_calendar_funded" in metrics and metrics["external_calendar_funded"] is not True:
        return "Rapprochez les échéances du plan et justifiez une trésorerie suffisante pour les règlements externes différés."
    calendar_required = (
        reference.uses_campaign or reference.uses_creation
        or application.purpose_type in {"EQUIPMENT", "REAL_ESTATE"}
        or application.repayment_mechanism in {"IN_FINE", "BULLET"}
    )
    if calendar_required:
        if not metrics.get("forecast_complete"):
            missing = metrics.get("forecast_missing_months") or metrics.get("forecast_incomplete_months") or []
            months = [str(month) for month in missing if month]
            dates = ", ".join(months[:12])
            if len(months) > 12:
                dates += f" et {len(months) - 12} autres"
            return ("Complétez la prévision datée jusqu'à la dernière échéance avec les entrées et sorties "
                    "de chaque mois et le service des dettes existantes s'il y en a, y compris zéro."
                    + (f" Mois à compléter : {dates}." if dates else ""))
        if metrics.get("forecast_service_reconciled") is not True:
            return "Rapprochez le service du crédit de chaque mois du plan avec l'échéancier, épargne obligatoire comprise."
        if application.repayment_mechanism in {"IN_FINE", "BULLET"}:
            if metrics.get("forecast_opening_balance") is None:
                return "Renseignez la trésorerie d'ouverture du plan pour vérifier le remboursement au terme."
            if metrics.get("forecast_calendar_funded") is not True:
                return "La trésorerie du plan ne couvre pas toutes les échéances, y compris le capital à rembourser au terme."
    if metrics.get("flags", {}).get("capacity_ok") is False:
        return (
            "La capacité ne couvre pas l'échéance, l'épargne obligatoire "
            "et les dettes déjà en cours."
        )
    return ""


def _campaign_replaces_turnover(reference):
    if not getattr(reference, "uses_campaign", False):
        return False
    details = reference.analysis_details or {}
    return _dec(details.get("campaign_revenue")) > 0


def _extra_activity_turnover(reference):
    from .analysis_details import iter_complete_extra_activities

    return sum(turnover for turnover, _ in iter_complete_extra_activities(reference.analysis_details))


def _detail_text(reference, key):
    return str((reference.analysis_details or {}).get(key) or "").strip()


def _activity_on_statements(reference):
    details = reference.analysis_details or {}
    basis = details.get("statement_basis")
    if basis == "STATEMENTS":
        return True
    if basis == "RECONSTITUTED":
        return False
    return bool(details.get("financial_statements"))


def _reconstituted_activity(reference):
    """L'épreuve de stock ne vise que l'activité reconstituée, pas les états."""
    if reference.is_corporate:
        return not _activity_on_statements(reference)
    if reference.is_groupement:
        return reference.uses_group_activity and not _activity_on_statements(reference)
    if reference.has_activity_path:
        return not _activity_on_statements(reference)
    return False


def _purpose_test_failures(application, reference, detailed):
    """L'objet du dossier impose l'épreuve. Une épreuve vide bloque la soumission.

    Les formules de taux d'endettement, de DSCR et de retenue ne sont pas modifiées.
    """
    purpose = application.purpose_type or ""
    details = reference.analysis_details or {}
    if purpose == "CONSUMPTION":
        failures = []
        if reference.is_individual and reference.individual_profile in {"SALARIE", "MIXTE"}:
            if max(_dec(reference.salary_income), _dec(reference.net_salary), _dec(reference.pension_income)) <= 0:
                failures.append(
                    "Consommation : renseignez le salaire net ou la pension du demandeur."
                )
        return failures
    if purpose in {"WORKING_CAPITAL", "TREASURY", "STOCK"}:
        failures = []
        from .analysis_details import informal_service_without_goods

        client = getattr(application, "client", None)
        informal_service = (
            getattr(application, "activity_nature", "") == "SERVICE"
            and getattr(application, "tax_regime", "") == "INFORMAL"
            and getattr(client, "client_type", "") == "INDIVIDUAL"
        )
        needs_delay = not informal_service or _dec(reference.activity_receivables) > 0
        if needs_delay and details.get("receivable_delay_days") in (None, ""):
            failures.append(
                "Cet objet exige l'allongement des créances : indiquez le retard clients, y compris zéro s'il n'y en a pas."
            )
        if _reconstituted_activity(reference) and not informal_service_without_goods(application, details):
            from .analysis_details import sales_monthly_total

            dated_sales = sales_monthly_total(details) is not None
            informal_inventory = (
                getattr(application, "tax_regime", "") == "INFORMAL"
                and getattr(client, "client_type", "") == "INDIVIDUAL"
                and reference.is_individual
            )
            sales_known = detailed.get("sales_reconciled") is True or dated_sales
            stock_known = detailed.get("stock_reconciled") is True
            sales_gap = False if informal_inventory else detailed.get("sales_reconciled") is False
            gap = sales_gap or detailed.get("stock_reconciled") is False
            if gap and not _detail_text(reference, "stock_risks"):
                failures.append(
                    "Le stock ou les ventes reconstituées s'écartent du déclaré : expliquez l'écart dans le commentaire sur le stock."
                )
            elif not sales_known and not stock_known and not _detail_text(reference, "stock_risks"):
                failures.append(
                    "L'activité est reconstituée : rapprochez le stock ou les ventes, ou écrivez le commentaire sur le stock."
                )
        return failures
    if purpose in {"EQUIPMENT", "REAL_ESTATE"}:
        if _dec(reference.projected_monthly_inflows) == 0 and _dec(reference.projected_monthly_outflows) == 0:
            return ["Équipement ou immobilier : la prévision de trésorerie est vide. Elle doit couvrir l'échéance."]
        if reference.new_installment is None:
            return ["Équipement ou immobilier : l'échéance n'est pas calculable, la prévision ne peut pas la couvrir."]
        if reference.projected_monthly_surplus < reference.monthly_new_installment:
            return ["Équipement ou immobilier : le solde prévisionnel mensuel ne couvre pas l'échéance."]
        return []
    if purpose == "OTHER":
        if not (reference.comment or "").strip():
            return ["Objet autre : écrivez l'épreuve retenue dans l'avis de synthèse."]
    return []


def refresh_reference_analysis(application):
    """Recalcule l'analyse de référence à partir des conditions actuelles."""
    if application is None or not getattr(application, "pk", None):
        return None
    from .models import FinancialAnalysis

    reference = FinancialAnalysis.reference_for(application)
    if reference is None:
        return None
    reference.save()
    return reference
