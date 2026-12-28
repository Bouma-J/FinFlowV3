"""Présentation des résultats du moteur financier pour le dossier PDF."""

from .dossier_pdf import _date, _kept_rows, _money, _optional_decimal, _quantity_text, _text, _yes


def analysis_profile(item):
    if item.is_groupement:
        return "Groupement"
    if item.is_corporate:
        details = item.analysis_details or {}
        basis = details.get("statement_basis")
        if basis == "STATEMENTS" or (not basis and details.get("financial_statements")):
            return "Entreprise — états financiers établis"
        return "Entreprise — activité reconstituée"
    if item.individual_profile == "INDEPENDANT":
        return "Personne physique — activité génératrice de revenus"
    if item.individual_profile == "MIXTE" or item.has_side_activity:
        return "Personne physique — salaire et activité"
    return "Personne physique — salarié"


def _figure(value, unit):
    number = _optional_decimal(value)
    if number is None:
        return "—"
    if unit in {"%", "×", "j", "/ 100"}:
        sign = "−" if number < 0 else ""
        return f"{sign}{_quantity_text(abs(number))} {unit}"
    return _money(number, unit)


def capacity_section(item, metrics, currency):
    basis = metrics["repayment_capacity_basis"]
    sources = {
        "company_cash_flow": "Trésorerie historique de l’entreprise avant service de la dette",
        "company_prudent": "Minimum entre la trésorerie historique avant dette et le surplus prévisionnel",
        "group_capacity": "Ressources collectives après charges",
        "household_income": "Revenus pondérés du ménage après charges",
        "campaign": "Surplus de campagne mensualisé et autres ressources retenues",
        "creation_forecast": "Excédent prévisionnel de la nouvelle activité",
        "missing_forecast": "Prévision de création manquante",
    }
    rows = [("Base de calcul", sources[basis])]
    fields = []
    if basis == "campaign":
        fields += [("Surplus sur la campagne", "campaign_surplus"), ("Surplus de campagne mensualisé", "campaign_monthly_surplus")]
    if basis in {"creation_forecast", "company_prudent"}:
        rows += [
            ("Encaissements prévisionnels / mois", _money(item.projected_monthly_inflows, currency)),
            ("Décaissements prévisionnels hors dette / mois", _money(item.projected_monthly_outflows, currency)),
        ]
        fields += [("Excédent prévisionnel / mois", "forecast_monthly_surplus")]
    if basis in {"company_prudent", "company_cash_flow"}:
        fields += [("Trésorerie historique avant dette / mois", "cash_before_debt")]
    if basis == "group_capacity":
        fields += [("Recettes collectives / mois", "collective_income"), ("Charges collectives / mois", "collective_charges")]
    if basis == "household_income":
        fields += [("Revenus déclarés / mois", "declared_income"), ("Revenus pondérés / mois", "weighted_income")]
    if basis == "campaign" and item.is_groupement:
        fields += [("Cotisations / mois", "monthly_collective_contributions"),
                   ("Autres recettes collectives / mois", "monthly_collective_other_income"),
                   ("Fonctionnement collectif / mois", "monthly_collective_operating_expenses")]
    if item.is_individual and basis != "missing_forecast":
        fields += [("Charges du ménage / mois", "household_charges_monthly")]
    if basis in {"company_prudent", "creation_forecast", "campaign"}:
        fields += [("Flux retenu avant dette / mois", "repayment_cash_flow")]

    term_loan = metrics.get("cash_effort_basis") == "term_average_with_maturity_check"
    installment = "Nouvelle échéance hors épargne · moyenne mensuelle sur la durée" if term_loan else "Nouvelle échéance maximale hors épargne · équivalent mensuel"
    residual = "Reste à vivre après crédit et épargne" if item.is_individual else "Marge après crédit et épargne"
    fields += [
        ("Service de la dette existante / mois", "existing_debt_monthly"),
        ("Capacité avant nouveau crédit / mois", "repayment_capacity"),
        (installment, "installment"),
        ("Épargne obligatoire mensualisée", "monthly_savings"),
        ("Effort total mensuel, dettes et épargne comprises", "total_cash_effort"),
        (residual + " / mois", "safety_margin"),
    ]
    rows.extend((label, _money(metrics.get(key), currency)) for label, key in fields)
    if metrics.get("average_monthly_cash_payment") is not None:
        rows.append(("Paiement moyen du nouveau crédit sur sa durée, épargne comprise", _money(metrics["average_monthly_cash_payment"], currency)))
    if metrics.get("peak_cash_payment") is not None:
        rows.append((f"Pic de paiement, épargne comprise ({metrics['peak_cash_payment_date']})", _money(metrics["peak_cash_payment"], currency)))
    if term_loan and metrics.get("maturity_cash_payment") is not None:
        rows.append((f"Paiement à l’échéance finale ({metrics['maturity_payment_date']})", _money(metrics["maturity_cash_payment"], currency)))
    installment_amount, savings = metrics.get("installment"), metrics.get("monthly_savings")
    new_effort = installment_amount + savings if installment_amount is not None and savings is not None else None
    highlights = [
        ("Capacité mensuelle avant crédit", _money(metrics.get("repayment_capacity"), currency)),
        ("Effort mensuel du nouveau crédit, épargne comprise", _money(new_effort, currency)),
        (residual, _money(metrics.get("safety_margin"), currency)),
    ]
    if metrics.get("debt_service_known") is False:
        rows.insert(0, ("Statut de la capacité", "Indéterminée. Compléter les échéances des engagements externes et rapprocher le service de la dette."))
    if metrics.get("external_service_unverified_rows"):
        rows.append(("Engagements externes à justifier", ", ".join(map(str, metrics["external_service_unverified_rows"]))))
    return {"title": "Capacité de remboursement", "rows": rows}, highlights


def risk_table(item, metrics, thresholds, currency):
    flags = metrics["flags"]
    specs = []
    if item.is_corporate or item.is_groupement or metrics.get("dscr_basis") in {"campaign", "forecast"}:
        specs.append(("Couverture du service de la dette (DSCR)", "global_dscr", "×", "min_dscr", "dscr_ok"))
        if "dscr_stress_ok" in flags:
            specs.append(("DSCR sous stress", "dscr_stress", "×", "min_dscr", "dscr_stress_ok"))
    if item.is_corporate:
        specs += [
            ("Autonomie financière", "financial_autonomy", "%", "min_financial_autonomy", "autonomy_ok"),
            ("Dettes / actif", "solvency_ratio", "%", "max_leverage_ratio", "leverage_ok"),
            ("Dette financière / fonds propres", "gearing", "×", "max_gearing", "gearing_ok"),
            ("Liquidité générale", "current_ratio", "×", "min_current_ratio", "current_ratio_ok"),
            ("Couverture des intérêts", "interest_coverage", "×", "min_interest_coverage", "interest_coverage_ok"),
        ]
    else:
        specs += [
            ("Taux d’endettement", "debt_ratio", "%", "max_debt_ratio", "debt_ratio_ok"),
            ("Taux d’endettement sous stress", "debt_ratio_stress", "%", "max_debt_ratio", "debt_ratio_stress_ok"),
        ]
        if item.is_individual and item.dependents_count is not None:
            specs.append(("Reste à vivre par personne / mois", "disposable_per_capita", currency, "min_living_wage_per_capita", "living_wage_ok"))
        if item.is_individual and item.net_salary and item.individual_profile != "INDEPENDANT":
            specs.append(("Quotité disponible pour la nouvelle échéance", "transferable_quota_available", currency, None, "quota_ok"))
        if item.is_groupement:
            specs += [
                ("Participation des cotisants", "contribution_concentration", "%", None, None),
                ("Membres en retard", "members_arrears_rate", "%", None, None),
                ("Part du principal cotisant", "largest_contributor_share", "%", None, None),
            ]
    specs.append(("Couverture par les garanties réelles après décotes", "guarantee_coverage", "%", "min_guarantee_coverage", "guarantee_ok"))
    rows = []
    for label, key, unit, threshold, flag in specs:
        bound = "—"
        if threshold and flag in flags and not (flag == "living_wage_ok" and not thresholds.min_living_wage_per_capita):
            direction = "≥" if threshold.startswith("min_") else "≤"
            bound = f"{direction} {_figure(getattr(thresholds, threshold), unit)}"
        if flag == "quota_ok" and metrics.get("installment") is not None:
            bound = f"≥ {_money(metrics['installment'], currency)}"
        status = {True: "Respecté", False: "Alerte", None: "Non évalué"}.get(flags.get(flag)) if flag in flags else "—"
        rows.append((label, _figure(metrics.get(key), unit), bound, status))
    return {"title": "Ratios et seuils du dossier", "headers": ["Indicateur", "Valeur", "Seuil", "Contrôle"], "widths": [68, 41, 39, 26], "rows": rows}


def stress_section(item, metrics, currency):
    scenario = metrics.get("stress_assumptions") or {}
    rows = [("Baisse des revenus testée", _figure(scenario.get("revenue_drop_pct"), "%"))]
    sources = {
        "entered": "Montant mensuel renseigné dans l’analyse",
        "period_purchases": "Achats de la période ramenés au mois",
        "cost_of_goods": "Coût des marchandises vendues ramené au mois",
        "activity_purchases": "Achats de l’activité ramenés au mois",
        "turnover_proxy": "Chiffre d’affaires mensualisé utilisé comme estimation",
        "not_applicable": "Sans objet pour ce parcours",
    }
    if scenario.get("purchase_increase_pct"):
        rows.extend([
            ("Hausse des achats testée", _figure(scenario["purchase_increase_pct"], "%")),
            ("Base d’achats mensuelle", _money(scenario.get("monthly_purchase_base"), currency)),
            ("Surcoût mensuel des achats", _money(scenario.get("monthly_purchase_shock"), currency)),
        ])
        rows.extend(_kept_rows([("Origine de la base d’achats", sources.get(scenario.get("purchase_basis")))]))
    if scenario.get("collection_delay_days"):
        rows.extend([
            ("Allongement du délai d’encaissement", _figure(scenario["collection_delay_days"], "j")),
            ("Ventes mensuelles à crédit retenues", _money(scenario.get("monthly_credit_sales_base"), currency)),
            ("Trésorerie immobilisée par le retard", _money(scenario.get("collection_shock"), currency)),
        ])
        rows.extend(_kept_rows([("Origine de la base des ventes à crédit", sources.get(scenario.get("credit_sales_basis")))]))
    missing = {"purchases": "achats mensuels", "credit_sales": "ventes mensuelles à crédit"}
    if scenario.get("missing_bases"):
        rows.append(("Bases du scénario à compléter", ", ".join(missing[key] for key in scenario["missing_bases"])))
    flags = metrics["flags"]
    coverage = {True: "Couvert", False: "Non couvert", None: "Non évalué"}
    rows += [
        ("Couverture de l’effort en situation de base", coverage[flags.get("capacity_ok")]),
        ("Couverture de l’effort sous stress", coverage[flags.get("capacity_stress_ok")]),
        ("Disponible après crédit sous stress / mois", _money(metrics.get("stress_residual"), currency)),
    ]
    details = item.analysis_details or {}
    rows += _kept_rows([("Hypothèses documentées par l’analyste", details.get("stress_assumptions"))])
    return {"title": "Résistance au scénario défavorable", "rows": rows}


def projection_blocks(item, metrics, currency):
    tables = []
    details = item.analysis_details or {}
    monthly = metrics.get("forecast_rows") or []
    info = []
    if monthly or metrics.get("forecast_expected_schedule"):
        info = [
            ("Trésorerie initiale", _money(metrics.get("forecast_opening_balance"), currency)),
            ("Trésorerie cumulée minimale", _money(metrics.get("forecast_lowest_balance"), currency)),
            ("Prévision complète", _yes(metrics.get("forecast_complete"))),
            ("Concordance avec l’échéancier contractuel", _yes(metrics.get("forecast_service_reconciled"))),
            ("Couverture de toutes les échéances", _yes(metrics.get("forecast_calendar_funded"))),
        ]
        for key, label in (("forecast_missing_months", "Mois absents du prévisionnel"), ("forecast_incomplete_months", "Mois au budget incomplet")):
            if metrics.get(key):
                info.append((label, ", ".join(_text(month) for month in metrics[key])))
    if monthly:
        raw = {row.get("month"): row for row in details.get("cashflow") or []}
        rows = []
        for row in monthly:
            entered = raw.get(row["month"], {})
            rows.append((_text(row["month"]), *[_money(entered.get(key), currency) for key in ("inflows", "outflows", "investment", "existing_service", "new_service")],
                         _money(row.get("expected_new_service"), currency), _money(row.get("closing"), currency)))
        tables.append({"title": "Plan mensuel de trésorerie", "headers": ["Mois", "Entrées", "Sorties hors dette", "Invest.", "Dette existante", "Prêt prévu", "Prêt attendu", "Solde final"],
                       "widths": [17, 23, 22, 22, 22, 22, 23, 23], "rows": rows})
        info.append(("Prêt attendu", "Paiement du nouveau crédit selon l’échéancier, épargne obligatoire comprise."))
    phases = metrics.get("project_phase_funding") or []
    if phases:
        rows = []
        for phase, raw in zip(phases, details["project_phases"]):
            rows.append((_text(phase["milestone"]), _text(phase["as_of"]), _money(raw.get("cost_to_complete"), currency),
                         _money(raw.get("available_cash"), currency), _money(raw.get("committed_undrawn"), currency), _money(phase["funding_gap"], currency)))
        tables.append({"title": "Financement des phases du projet", "headers": ["Jalon", "Date", "Coût restant", "Liquidités", "Engagé non tiré", "Besoin résiduel"],
                       "widths": [41, 26, 27, 26, 27, 27], "rows": rows})
    return {"title": "Prévisions et financement", "rows": info}, tables


def decision_blocks(item, currency):
    from apps.configuration.services import application_configuration
    from .analytics import compute_metrics, compute_score
    from .models import AnalysisThreshold

    config = application_configuration(item.application, individual_profile=item.individual_profile)
    th = AnalysisThreshold.for_application(item.application, individual_profile=item.individual_profile)
    metrics = compute_metrics(item, th, configuration=config, recalculate_installment=True)
    score, breakdown = compute_score(item, metrics, th, grid=config.get("scoring", {}).get("grid"))
    capacity, highlights = capacity_section(item, metrics, currency)
    forecast, forecast_tables = projection_blocks(item, metrics, currency)
    forecast["tables"] = forecast_tables
    rules = "Règles de la filiale applicables au dossier"
    if config.get("legacy"):
        rules = "Dossier historique · recalcul indicatif selon les règles disponibles"
    elif config.get("frozen"):
        rules = "Règles conservées à la soumission du dossier"
    scoring = [
        ("Score interne recalculé", _figure(score, "/ 100")),
        ("Indicateurs recalculés à l’export", rules),
    ]
    if breakdown.get("missing_metrics"):
        scoring.append(("Composantes du score sans valeur", ", ".join(breakdown["missing_metrics"])))
    blocks = [
        capacity,
        {"title": "Notation et seuils de décision", "rows": scoring, "tables": [risk_table(item, metrics, th, currency)]},
        stress_section(item, metrics, currency),
        forecast,
    ]
    # Une décision passée et sa simulation courante peuvent légitimement
    # différer. Ne jamais réécrire le constat enregistré au moment de la lecture.
    differences = []
    for label, recorded, current, unit in [
        ("Échéance contractuelle maximale hors épargne", item.new_installment, metrics.get("contractual_installment"), currency),
        ("Capacité mensuelle avant nouveau crédit", item.repayment_capacity, metrics.get("repayment_capacity"), currency),
        ("Dettes / actif" if item.is_corporate else "Taux d’endettement", item.debt_ratio, metrics.get("solvency_ratio" if item.is_corporate else "debt_ratio"), "%"),
        ("DSCR global", item.dscr, metrics.get("global_dscr"), "×"),
        ("Couverture des garanties réelles", item.guarantee_coverage, metrics.get("guarantee_coverage"), "%"),
        ("Score interne", item.internal_score, score, "/ 100"),
    ]:
        if recorded is not None and recorded != current:
            differences.append((label, _figure(recorded, unit), _figure(current, unit)))
    if differences:
        blocks.append({"title": "Indicateurs ayant évolué depuis l’enregistrement", "rows": [("Dernier enregistrement", _date(item.updated_at))],
                       "tables": [{"title": "Comparaison avec l’analyse enregistrée", "headers": ["Indicateur", "Enregistré", "Recalculé"],
                                   "widths": [86, 44, 44], "rows": differences}]})
    return metrics, highlights, blocks
