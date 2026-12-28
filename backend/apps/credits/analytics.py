"""Calculs d'analyse financière approfondie (contre-analyse) et scoring.

Regroupe l'ensemble des indicateurs dérivés (ratios de structure, de rotation,
de liquidité, rentabilité, stress test, quotité cessible) ainsi que la grille
de scoring pondérée. Les seuils utilisés proviennent de la filiale
(``AnalysisThreshold``) et restent donc paramétrables.
"""
from decimal import Decimal, InvalidOperation
from copy import copy

Q2 = Decimal("0.01")


def _dec(value):
    if value is None:
        return Decimal("0")
    try:
        return Decimal(value)
    except (InvalidOperation, TypeError, ValueError):
        return Decimal("0")


def _div(num, den):
    """Division tolérante : renvoie None si dénominateur nul."""
    num, den = _dec(num), _dec(den)
    if den == 0:
        return None
    return num / den


def _q(value):
    if value is None:
        return None
    try:
        return Decimal(value).quantize(Q2)
    except (InvalidOperation, TypeError, ValueError):
        return None


def _pct(num, den):
    r = _div(num, den)
    return r * Decimal("100") if r is not None else None


def _score_high(value, bad, good):
    """0 si <= bad, 100 si >= good, linéaire entre les deux (plus haut = mieux)."""
    if value is None:
        return None
    value, bad, good = _dec(value), _dec(bad), _dec(good)
    if good == bad:
        return Decimal("100") if value >= good else Decimal("0")
    ratio = (value - bad) / (good - bad) * Decimal("100")
    return max(Decimal("0"), min(Decimal("100"), ratio))


def _score_low(value, good, bad):
    """100 si <= good, 0 si >= bad, linéaire entre les deux (plus bas = mieux)."""
    if value is None:
        return None
    value, good, bad = _dec(value), _dec(good), _dec(bad)
    if bad == good:
        return Decimal("100") if value <= good else Decimal("0")
    ratio = (bad - value) / (bad - good) * Decimal("100")
    return max(Decimal("0"), min(Decimal("100"), ratio))


def guarantee_coverage(analysis, thresholds=None):
    """Couverture (%) du crédit par la valeur retenue des garanties ACTIVE."""
    from .collateral import guarantee_coverage_retained

    return guarantee_coverage_retained(analysis, thresholds=thresholds)


def _apply_activity_weight(amount, analysis, weight):
    """Une activité formalisée est retenue en entier. Une perte aussi."""
    amount = _dec(amount)
    if amount < 0 or analysis.activity_is_formal:
        return amount
    return amount * _dec(weight) / Decimal("100")


def _retained_activity(analysis, weight):
    if not analysis.has_side_activity:
        return Decimal("0")
    return _apply_activity_weight(analysis.monthly_activity_net, analysis, weight)


def _weighted_extra_income(analysis, weight):
    """Les lignes libres suivent la même pondération que les autres revenus."""
    from .analysis_details import extra_line_total

    extra = extra_line_total(analysis.analysis_details, "extra_income")
    return extra * analysis.reference_periods_per_year / Decimal("12") * _dec(weight) / Decimal("100")


def _retained_extra_activities(analysis, weight, stress=Decimal("0")):
    """Pondère chaque bénéfice séparément et retient intégralement chaque perte."""
    from .analysis_details import iter_complete_extra_activities

    factor = analysis.reference_periods_per_year / Decimal("12")
    total = Decimal("0")
    for turnover, expenses in iter_complete_extra_activities(analysis.analysis_details):
        turnover *= factor
        expenses *= factor
        stressed_net = turnover - expenses - turnover * stress
        if stressed_net < 0:
            total += stressed_net
        else:
            total += stressed_net * _dec(weight) / Decimal("100")
    return total


def _operating_stress(analysis, th, ppy, campaign):
    """Bases mensuelles des chocs d'achats et d'encaissement de la source retenue."""
    from .analysis_details import detail_amount

    factor = ppy / Decimal("12")
    purchase_pct = detail_amount(analysis, "purchase_stress_pct")
    delay = detail_amount(analysis, "receivable_delay_days")
    purchases = detail_amount(analysis, "stress_monthly_purchases", None)
    credit_sales = detail_amount(analysis, "stress_monthly_credit_sales", None)
    purchase_basis = "entered" if purchases is not None else None
    sales_basis = "entered" if credit_sales is not None else None
    if not analysis.uses_creation and not campaign:
        if analysis.is_corporate:
            if purchases is None:
                purchases = detail_amount(analysis, "period_purchases", None)
                purchase_basis = "period_purchases" if purchases is not None else "cost_of_goods"
                purchases = (purchases if purchases is not None else _dec(analysis.cogs)) * factor
            if credit_sales is None:
                credit_sales, sales_basis = _dec(analysis.turnover) * factor, "turnover_proxy"
        elif analysis.is_individual and analysis.has_side_activity:
            if purchases is None:
                purchases, purchase_basis = _dec(analysis.activity_purchases) * factor, "activity_purchases"
            if credit_sales is None:
                if _dec(analysis.activity_receivables) > 0:
                    credit_sales, sales_basis = _dec(analysis.activity_turnover) * factor, "turnover_proxy"
                else:
                    credit_sales, sales_basis = Decimal("0"), "not_applicable"
        elif not analysis.is_groupement or not analysis.uses_group_activity:
            purchases = credit_sales = Decimal("0")
            purchase_basis = sales_basis = "not_applicable"

    missing = []
    if purchase_pct and purchases is None:
        missing.append("purchases")
    if delay and credit_sales is None:
        missing.append("credit_sales")
    return {
        "revenue_drop_pct": _dec(th.stress_pct),
        "purchase_increase_pct": purchase_pct, "monthly_purchase_base": purchases, "purchase_basis": purchase_basis,
        "monthly_purchase_shock": None if "purchases" in missing else _dec(purchases) * purchase_pct / 100,
        "collection_delay_days": delay, "monthly_credit_sales_base": credit_sales, "credit_sales_basis": sales_basis,
        "collection_shock": None if "credit_sales" in missing else _dec(credit_sales) * delay / 30,
        "missing_bases": missing,
    }


def _cash_payment(row):
    if row.get("total") is not None:
        return _dec(row["total"])
    return _dec(row.get("principal")) + _dec(row.get("interest")) + _dec(row.get("savings"))


def monthly_contract_calendar(schedule, origin):
    """Service exigible par mois civil, y compris les mois sans paiement."""
    if not schedule:
        return {}
    dates = [row["due_date"] for row in schedule]
    first, last = min(dates), max(dates)
    start = first.year * 12 + first.month - 1
    if origin:
        start = min(start, origin.year * 12 + origin.month)
    end = last.year * 12 + last.month - 1
    calendar = {f"{index // 12:04d}-{index % 12 + 1:02d}": Decimal("0") for index in range(start, end + 1)}
    for row in schedule:
        month = row["due_date"].isoformat()[:7]
        calendar[month] += _cash_payment(row)
    return calendar


def compute_metrics(analysis, th, configuration=None, *, recalculate_installment=False):
    """Renvoie l'ensemble des indicateurs dérivés + les drapeaux de conformité."""
    from apps.configuration.services import application_configuration
    configuration = configuration if configuration is not None else application_configuration(analysis.application, individual_profile=analysis.individual_profile)
    refresh_installment = recalculate_installment or (configuration.get("schema_version", 1) >= 3 and not configuration.get("legacy"))
    if refresh_installment or analysis.is_corporate:
        analysis = copy(analysis)
        analysis.apply_statement_inputs()
    if refresh_installment:
        analysis.new_installment = analysis._compute_new_installment(configuration=configuration)
    stress = _dec(th.stress_pct) / Decimal("100")
    ppy = analysis.reference_periods_per_year

    # Toute l'évaluation de capacité est ramenée au mois. L'échéance brute
    # reste disponible séparément pour garder la lecture du contrat.
    installment = _dec(analysis.monthly_new_installment)
    existing = _dec(analysis.existing_debt_monthly)
    global_service = installment + existing
    known_installment = analysis.new_installment is not None
    from .analysis_details import campaign_capacity, detail_amount
    schedule = getattr(analysis, "_financial_schedule", None) or []
    savings = max((_dec(row.get("savings")) for row in schedule), default=Decimal("0"))
    factor = installment / _dec(analysis.new_installment) if _dec(analysis.new_installment) else Decimal("1")
    monthly_savings = savings * factor
    balloon = analysis.application.repayment_mechanism in {"IN_FINE", "BULLET"}
    if balloon and schedule and analysis.application.duration_months:
        monthly_savings = sum((_dec(row.get("savings")) for row in schedule), Decimal("0")) / analysis.application.duration_months
    total_effort = global_service + monthly_savings

    m = {}
    m["installment"] = _q(installment)
    m["contractual_installment"] = _q(analysis.new_installment)
    m["existing_debt_monthly"] = _q(existing)
    m["global_debt_service"] = _q(global_service)
    m["monthly_savings"] = _q(monthly_savings)
    m["calculation_rates"] = getattr(analysis, "_financial_rates", {})
    m["total_cash_effort"] = _q(total_effort)
    m["cash_effort_basis"] = "term_average_with_maturity_check" if balloon else "periodic_installment"
    # L’échéancier est chronologique. Si le pic se répète, afficher sa première date.
    payments = [_cash_payment(row) for row in schedule]
    peak = max(payments, default=None)
    peak_date = schedule[payments.index(peak)].get("due_date") if payments else None
    maturity_date = schedule[-1].get("due_date") if schedule else None
    m["peak_cash_payment"] = _q(peak)
    m["peak_cash_payment_date"] = peak_date.isoformat() if peak_date else None
    m["maturity_cash_payment"] = _q(payments[-1]) if payments else None
    m["maturity_payment_date"] = maturity_date.isoformat() if maturity_date else None
    m["average_monthly_cash_payment"] = _q(sum(payments) / Decimal(analysis.application.duration_months)) if payments and analysis.application.duration_months else None
    m["guarantee_coverage"] = _q(guarantee_coverage(analysis, th))

    campaign = campaign_capacity(analysis)
    scenario = _operating_stress(analysis, th, ppy, campaign)
    m["stress_assumptions"] = {
        key: _q(value) if isinstance(value, Decimal) else value for key, value in scenario.items()
    }
    purchase_shock = _dec(scenario["monthly_purchase_shock"])
    collection_shock = _dec(scenario["collection_shock"])
    flags = {}

    if analysis.is_corporate:
        period = analysis.reference_statement_period
        if period:
            m["statement_period"] = period
        growth_comparable = period is None or period["comparable"] is True
        gross_margin = analysis.gross_margin
        cash_flow = analysis.cash_flow
        monthly_cash_flow = analysis.monthly_cash_flow
        # Pont explicite du résultat vers un flux récurrent avant service dette.
        before_debt = (cash_flow + _dec(analysis.financial_charges)
                       - detail_amount(analysis, "exceptional_income") + detail_amount(analysis, "exceptional_expense")
                       - detail_amount(analysis, "bfr_change") - detail_amount(analysis, "maintenance_investment")) * ppy / Decimal("12")
        annual_turnover = _dec(analysis.turnover) * ppy
        annual_cogs = _dec(analysis.cogs) * ppy
        annual_net = analysis.net_result * ppy

        current_assets = (
            _dec(analysis.stock_value) + _dec(analysis.receivables)
            + analysis.effective_cash_available
            + _dec(analysis.other_current_assets)
        )
        current_liabilities = (
            _dec(analysis.supplier_debt) + _dec(analysis.short_term_debt)
            + _dec(analysis.tax_social_debt) + _dec(analysis.other_current_debt)
            + max(Decimal("0"), _dec(analysis.ongoing_credit_balance) - _dec(analysis.long_term_debt))
        )
        bfr = analysis.bfr
        fr = (
            analysis.equity + _dec(analysis.long_term_debt)
            + _dec(analysis.shareholder_debt)
            - analysis.effective_fixed_assets
        )
        treasury_net = fr - bfr
        has_forecast = (
            _dec(analysis.projected_monthly_inflows) != 0
            or _dec(analysis.projected_monthly_outflows) != 0
        )
        forecast_surplus = analysis.projected_monthly_surplus
        repayment_cash_flow = (
            min(before_debt, forecast_surplus)
            if has_forecast else before_debt
        )
        stressed_cash_flow = before_debt - _dec(analysis.turnover) * ppy / 12 * stress - purchase_shock - collection_shock
        if has_forecast:
            forecast_stress = (_dec(analysis.projected_monthly_inflows) * (1 - stress)
                               - _dec(analysis.projected_monthly_outflows) - purchase_shock - collection_shock)
            stressed_cash_flow = min(stressed_cash_flow, forecast_stress)

        m.update({
            "monthly_cash_flow": _q(monthly_cash_flow),
            "cash_before_debt": _q(before_debt),
            "repayment_capacity": _q(repayment_cash_flow - existing),
            "repayment_capacity_basis": "company_prudent" if has_forecast else "company_cash_flow",
            "annual_cash_flow": _q(cash_flow * ppy),
            "forecast_monthly_surplus": _q(forecast_surplus)
            if has_forecast else None,
            "repayment_cash_flow": _q(repayment_cash_flow),
            "stress_cash_available": _q(stressed_cash_flow),
            "stress_residual": _q(stressed_cash_flow - total_effort),
            "current_assets": _q(current_assets),
            "current_liabilities": _q(current_liabilities),
            "working_capital": _q(fr),
            "bfr": _q(bfr),
            "treasury_net": _q(treasury_net),
            "bfr_days": _q(
                _div(bfr, annual_turnover) * Decimal("360")
                if annual_turnover else None
            ),
            "dso_days": _q(
                _div((_dec(analysis.receivables) + detail_amount(analysis, "opening_receivables", _dec(analysis.receivables))) / 2, annual_turnover) * Decimal("360")
                if annual_turnover else None
            ),
            "dpo_days": _q(
                _div((_dec(analysis.supplier_debt) + detail_amount(analysis, "opening_supplier_debt", _dec(analysis.supplier_debt))) / 2,
                     detail_amount(analysis, "period_purchases", _dec(analysis.cogs)) * ppy) * Decimal("360")
                if detail_amount(analysis, "period_purchases", _dec(analysis.cogs)) > 0 else None
            ),
            "dio_days": _q(
                _div((_dec(analysis.stock_value) + detail_amount(analysis, "opening_stock", _dec(analysis.stock_value))) / 2, annual_cogs) * Decimal("360")
                if annual_cogs else None
            ),
            "current_ratio": _q(_div(current_assets, current_liabilities)),
            "quick_ratio": _q(
                _div(current_assets - _dec(analysis.stock_value),
                     current_liabilities)
            ),
            "financial_autonomy": _q(_pct(analysis.equity, analysis.total_assets)),
            "gearing": _q(_div(_dec(analysis.ongoing_credit_balance), analysis.equity))
            if analysis.equity > 0 else None,
            "solvency_ratio": _q(_pct(analysis.total_debts,
                                        analysis.total_assets)),
            "interest_coverage": _q(_div(analysis.ebe,
                                         _dec(analysis.financial_charges))),
            "roe": _q(_pct(annual_net, analysis.equity)) if analysis.equity > 0 else None,
            "roa": _q(_pct(annual_net, analysis.total_assets)),
            "dscr": _q(_div(repayment_cash_flow, installment)),
            "global_dscr": _q(_div(repayment_cash_flow, global_service)),
            "dscr_stress": _q(_div(stressed_cash_flow, global_service)),
            "turnover_growth": _q(
                _pct(_dec(analysis.turnover) - _dec(analysis.turnover_prev),
                     analysis.turnover_prev)
                if growth_comparable and _dec(analysis.turnover_prev) else None
            ),
            "result_growth": _q(
                _pct(analysis.net_result - _dec(analysis.net_result_prev),
                     abs(_dec(analysis.net_result_prev)))
                if growth_comparable and _dec(analysis.net_result_prev) else None
            ),
            "safety_margin": _q(repayment_cash_flow - total_effort),
            "equity_gap": _q(analysis.equity - detail_amount(analysis, "declared_equity")) if detail_amount(analysis, "declared_equity", None) is not None else None,
        })

        # Point mort (seuil de rentabilité) sur charges fixes / taux de marge.
        gm_rate = _div(gross_margin, analysis.turnover)
        fixed_costs = (
            analysis.total_operating_expenses + _dec(analysis.depreciation)
            + _dec(analysis.financial_charges)
        )
        m["break_even_estimate"] = _q(
            _div(fixed_costs, gm_rate) if gm_rate else None
        )
        fixed = detail_amount(analysis, "fixed_operating_costs", None)
        variable = detail_amount(analysis, "variable_operating_costs", None)
        costs_reconciled = abs(fixed + variable - analysis.total_operating_expenses) <= Decimal("0.01") if fixed is not None and variable is not None else None
        contribution = _dec(analysis.turnover) - _dec(analysis.cogs) - (variable or 0)
        contribution_rate = _div(contribution, analysis.turnover)
        m["fixed_costs_reconciled"] = costs_reconciled
        m["break_even_turnover"] = _q(_div(fixed + _dec(analysis.depreciation) + _dec(analysis.financial_charges), contribution_rate)) if costs_reconciled and contribution_rate and contribution_rate > 0 else None

        flags = {
            "capacity_ok": repayment_cash_flow > 0 and repayment_cash_flow >= total_effort,
            "capacity_stress_ok": stressed_cash_flow > 0 and stressed_cash_flow >= total_effort,
            "dscr_ok": _cmp_ge(m["global_dscr"], th.min_dscr),
            "dscr_stress_ok": _cmp_ge(m["dscr_stress"], th.min_dscr),
            "leverage_ok": _cmp_le(m["solvency_ratio"], th.max_leverage_ratio),
            "gearing_ok": _cmp_le(m["gearing"], th.max_gearing),
            "autonomy_ok": _cmp_ge(m["financial_autonomy"],
                                   th.min_financial_autonomy),
            "current_ratio_ok": _cmp_ge(m["current_ratio"], th.min_current_ratio),
            "interest_coverage_ok": _cmp_ge(m["interest_coverage"],
                                            th.min_interest_coverage),
            "guarantee_ok": _cmp_ge(m["guarantee_coverage"],
                                    th.min_guarantee_coverage),
        }
    elif analysis.is_groupement:
        activity_turnover = _dec(analysis.group_activity_turnover) if analysis.uses_group_activity else Decimal("0")
        activity_expenses = _dec(analysis.group_activity_expenses) if analysis.uses_group_activity else Decimal("0")
        collective_income = (
            _dec(analysis.collective_contributions)
            + _dec(analysis.collective_other_income)
            + activity_turnover
        ) * ppy / Decimal("12")
        collective_charges = (
            _dec(analysis.collective_operating_expenses)
            + activity_expenses
        ) * ppy / Decimal("12")
        net_capacity = analysis.monthly_collective_capacity - existing
        stressed = collective_income * (Decimal("1") - stress) - collection_shock
        stressed_charges = collective_charges + purchase_shock

        m.update({
            "collective_income": _q(collective_income),
            "monthly_collective_contributions": _q(_dec(analysis.collective_contributions) * ppy / 12),
            "collective_charges": _q(collective_charges),
            "collective_capacity": _q(analysis.monthly_collective_capacity),
            "collective_net_capacity": _q(net_capacity),
            "income_positive": collective_income > 0,
            "stress_income_positive": stressed > 0,
            "repayment_capacity": _q(net_capacity),
            "repayment_capacity_basis": "group_capacity",
            "global_dscr": _q(_div(analysis.monthly_collective_capacity, global_service)),
            "debt_ratio": _q(_pct(global_service, collective_income)) if collective_income > 0 else None,
            "debt_ratio_stress": _q(_pct(global_service, stressed)) if stressed > 0 else None,
            "safety_margin": _q(net_capacity - installment - monthly_savings),
            "stress_residual": _q(stressed - stressed_charges - total_effort),
            "members_count": analysis.members_count,
            "active_contributing_members": analysis.active_contributing_members,
            "solidarity_commitment": analysis.solidarity_commitment,
            "members_with_arrears": analysis.members_with_arrears,
        })
        concentration = None
        if analysis.members_count and analysis.active_contributing_members is not None:
            concentration = _pct(
                analysis.active_contributing_members, analysis.members_count
            )
        m["contribution_concentration"] = _q(concentration)
        arrears_rate = None
        if analysis.members_count and analysis.members_with_arrears is not None:
            arrears_rate = _pct(
                analysis.members_with_arrears, analysis.members_count
            )
        m["members_arrears_rate"] = _q(arrears_rate)

        flags = {
            "debt_ratio_ok": _cmp_le(m["debt_ratio"], th.max_debt_ratio) if collective_income > 0 else False,
            "debt_ratio_stress_ok": _cmp_le(
                m["debt_ratio_stress"], th.max_debt_ratio
            ) if stressed > 0 else False,
            "capacity_ok": net_capacity > 0 and net_capacity >= installment + monthly_savings,
            "capacity_stress_ok": stressed - stressed_charges >= total_effort and stressed > stressed_charges,
            "members_ok": bool(
                analysis.members_count and analysis.members_count > 0
            ),
            "solidarity_ok": analysis.solidarity_commitment,
            "contributors_ok": analysis.active_contributing_members > 0 if analysis.active_contributing_members is not None else None,
            "guarantee_ok": _cmp_ge(
                m["guarantee_coverage"], th.min_guarantee_coverage
            ),
        }
    else:
        income = analysis.monthly_total_income
        stable_income = (
            _dec(analysis.salary_income) + _dec(analysis.spouse_income)
            + _dec(analysis.rental_income) + _dec(analysis.pension_income)
        ) * ppy / Decimal("12")
        weight = analysis.informal_income_weight
        weight = _dec(weight) if weight is not None else _dec(th.informal_income_weight)
        outside_activity = Decimal("0") if analysis.has_side_activity else _dec(analysis.other_activity_income)
        weighted_income = stable_income + (
            outside_activity + _dec(analysis.other_income)
            + _dec(analysis.variable_income)
        ) * ppy / Decimal("12") * weight / Decimal("100")
        weighted_income += _weighted_extra_income(analysis, weight)
        extra_retained = _retained_extra_activities(analysis, weight)
        weighted_income += extra_retained
        activity_retained = _retained_activity(analysis, weight)
        weighted_income += activity_retained

        outside_activities = weighted_income - activity_retained - extra_retained
        stressed_income = outside_activities - max(Decimal("0"), outside_activities) * stress
        if analysis.has_side_activity:
            activity_loss = _dec(analysis.activity_turnover) * stress * ppy / 12 + purchase_shock + collection_shock
            activity_stressed = analysis.monthly_activity_net - activity_loss
            stressed_income += _apply_activity_weight(activity_stressed, analysis, weight)
        stressed_income += _retained_extra_activities(analysis, weight, stress)
        frac = _dec(th.transferable_quota_fraction) / Decimal("100")
        monthly_net_salary = _dec(analysis.net_salary) * ppy / Decimal("12")
        monthly_salary_deductions = (
            _dec(analysis.salary_deductions) * ppy / Decimal("12")
        )
        quota_amount = monthly_net_salary * frac
        quota_available = quota_amount - monthly_salary_deductions

        m.update({
            "income_positive": weighted_income > 0,
            "stress_income_positive": stressed_income > 0,
            "income_weight": _q(weight),
            "household_charges_monthly": _q(analysis.monthly_household_charges),
            "declared_disposable_before_loan": _q(analysis.disposable_income),
            "repayment_capacity": _q(weighted_income - analysis.monthly_household_charges - existing),
            "repayment_capacity_basis": "household_income",
            "stress_residual": _q(stressed_income - analysis.monthly_household_charges - total_effort),
            "weighted_income": _q(weighted_income),
            "activity_net": _q(analysis.monthly_activity_net)
            if analysis.has_side_activity and analysis.activity_expenses is not None else None,
            "declared_income": _q(income),
            "residual_after_loan": _q(
                weighted_income - analysis.monthly_household_charges - total_effort
            ),
            "debt_ratio": _q(_pct(global_service, weighted_income)) if weighted_income > 0 else None,
            "debt_ratio_weighted": _q(_pct(global_service, weighted_income)) if weighted_income > 0 else None,
            "debt_ratio_stress": _q(_pct(global_service, stressed_income)) if stressed_income > 0 else None,
            "transferable_quota_amount": _q(quota_amount),
            "transferable_quota_available": _q(quota_available),
            "safety_margin": _q(
                weighted_income - analysis.monthly_household_charges - total_effort
            ),
            "disposable_per_capita": _q(
                _div(
                    weighted_income - analysis.monthly_household_charges - total_effort,
                    Decimal(analysis.dependents_count) + Decimal("1"),
                )
            ) if analysis.dependents_count is not None else None,
        })
        if analysis.has_side_activity and _dec(analysis.turnover_prev):
            m["turnover_growth"] = _q(_pct(
                _dec(analysis.activity_turnover) - _dec(analysis.turnover_prev),
                analysis.turnover_prev,
            ))
        if analysis.has_side_activity and _dec(analysis.net_result_prev):
            m["result_growth"] = _q(_pct(
                analysis.activity_net - _dec(analysis.net_result_prev),
                abs(_dec(analysis.net_result_prev)),
            ))

        flags = {
            "debt_ratio_ok": _cmp_le(m["debt_ratio"], th.max_debt_ratio) if weighted_income > 0 else False,
            "debt_ratio_stress_ok": _cmp_le(m["debt_ratio_stress"],
                                            th.max_debt_ratio) if stressed_income > 0 else False,
            "disposable_ok": weighted_income - analysis.monthly_household_charges - total_effort >= 0 and weighted_income > 0,
            "capacity_ok": weighted_income - analysis.monthly_household_charges >= total_effort and weighted_income > 0,
            "capacity_stress_ok": stressed_income - analysis.monthly_household_charges >= total_effort and stressed_income > 0,
            "living_wage_ok": (
                _cmp_ge(m["disposable_per_capita"], th.min_living_wage_per_capita)
                if _dec(th.min_living_wage_per_capita) > 0 else None
            ),
            "quota_ok": (
                installment <= quota_available
                if monthly_net_salary > 0 else None
            ),
            "guarantee_ok": _cmp_ge(m["guarantee_coverage"],
                                    th.min_guarantee_coverage),
        }

    if not analysis.is_corporate and m.get("income_positive") is False:
        flags["debt_ratio_stress_ok"] = False
    operating_loss = purchase_shock + collection_shock
    _apply_campaign_capacity(m, flags, analysis, th, campaign, operating_loss)
    _apply_creation_dscr(m, flags, analysis, th, operating_loss)
    if scenario["missing_bases"]:
        for key in ("dscr_stress", "debt_ratio_stress", "stress_cash_available", "stress_residual",
                    "stress_income_positive", "debt_ratio_stressed_income"):
            m[key] = None
        for key in ("dscr_stress_ok", "debt_ratio_stress_ok", "capacity_stress_ok"):
            if key in flags:
                flags[key] = None
    if not known_installment:
        for key in ("installment", "monthly_savings", "global_debt_service", "total_cash_effort", "safety_margin", "residual_after_loan", "disposable_per_capita", "debt_ratio", "debt_ratio_weighted", "debt_ratio_stress", "dscr", "global_dscr", "dscr_stress", "stress_residual"):
            m[key] = None
        for key in ("capacity_ok", "disposable_ok", "capacity_stress_ok", "debt_ratio_ok", "debt_ratio_stress_ok", "dscr_ok", "dscr_stress_ok", "living_wage_ok", "quota_ok"):
            if key in flags:
                flags[key] = None
    m["installment_known"] = known_installment
    m["flags"] = flags
    m["information_quality_score"] = _information_quality_score(analysis)
    from .analysis_details import apply_tpe_safety, detail_metrics

    m.update(detail_metrics(analysis))
    apply_tpe_safety(m, analysis)
    if m.get("forecast_rows") and not schedule:
        m["forecast_service_reconciled"] = None
        m["forecast_complete"] = False
    if schedule and (m.get("forecast_rows") or balloon or analysis.uses_campaign or analysis.uses_creation
                     or analysis.application.purpose_type in {"EQUIPMENT", "REAL_ESTATE"}):
        expected = monthly_contract_calendar(schedule, getattr(analysis, "_financial_schedule_origin", None))
        m["forecast_expected_schedule"] = [{"month": month, "new_service": format(due, "f")} for month, due in expected.items()]
        plan_rows = m.get("forecast_rows", [])
        for row in plan_rows:
            row["expected_new_service"] = expected.get(row["month"], Decimal("0"))
            row["service_gap"] = row["new_service"] - row["expected_new_service"]
        missing = sorted(expected.keys() - {row["month"] for row in plan_rows})
        m["forecast_missing_months"] = missing
        m["forecast_complete"] = bool(m.get("forecast_complete")) and not missing
        m["forecast_service_reconciled"] = not missing and all(
            abs(row["service_gap"]) <= Decimal("0.01") for row in plan_rows
        )
        m["forecast_calendar_funded"] = None
        if m["forecast_complete"] and m["forecast_service_reconciled"] and m["forecast_opening_balance"] is not None:
            m["forecast_calendar_funded"] = all(
                row["closing"] >= 0 for row in plan_rows if row["month"] in expected
            )
    if balloon:
        flags["maturity_funding_ok"] = m.get("forecast_calendar_funded")
        if flags["capacity_ok"] is True:
            flags["capacity_ok"] = flags["maturity_funding_ok"]
    if analysis.is_individual and analysis.has_side_activity:
        assets = sum((_dec(getattr(analysis, key)) for key in ("activity_stock_value", "activity_receivables", "activity_cash_available", "activity_fixed_assets")), Decimal("0"))
        m.update({"activity_assets": _q(assets), "activity_working_capital_need": _q(_dec(analysis.activity_stock_value) + _dec(analysis.activity_receivables) - _dec(analysis.activity_supplier_debt)),
                  "activity_net_margin_pct": _q(_pct(analysis.activity_net, analysis.activity_turnover)) if _dec(analysis.activity_turnover) > 0 and analysis.activity_expenses is not None else None})
    dated_external = m.get("external_dated_service") or {}
    if dated_external:
        plan = {row["month"]: row for row in m.get("forecast_rows", [])}
        last_due = getattr(analysis.application, "last_due_date", None)
        applicable = {month: amount for month, amount in dated_external.items()
                      if not last_due or month <= last_due.strftime("%Y-%m")}
        from django.utils import timezone
        from .analysis_details import external_monthly_service
        origin = analysis.analysis_date or (analysis.created_at.date() if analysis.created_at else timezone.localdate())
        source_rows = (analysis.analysis_details or {}).get("external_credits", [])
        overdue = any(str(row["next_payment_date"]) < origin.isoformat() for row in source_rows
                      if row.get("status") != "CLOSED" and row.get("next_payment_date")
                      and external_monthly_service(row) == 0)
        # Une moyenne hebdomadaire/trimestrielle n'est pas une échéance contractuelle datée.
        recurring = sum((external_monthly_service(row) or Decimal("0") for row in source_rows
                         if row.get("status") != "CLOSED" and row.get("payment_frequency")
                         in (None, "", "MONTHLY")), Decimal("0"))
        m["external_calendar_complete"] = all(
            month in plan and plan[month]["existing_service"] >= amount + recurring
            for month, amount in applicable.items()
        ) and not overdue
        if applicable:
            m["external_calendar_funded"] = m.get("forecast_calendar_funded")
    service_known = (analysis.existing_debt_monthly is not None and
                     m.get("debt_service_reconciled", True) is True and
                     m.get("external_calendar_complete", True))
    m["debt_service_known"] = bool(service_known)
    if not service_known:
        for key in ("existing_debt_monthly", "repayment_capacity", "global_debt_service", "total_cash_effort",
                    "safety_margin", "residual_after_loan", "disposable_per_capita", "debt_ratio",
                    "debt_ratio_weighted", "debt_ratio_stress", "global_dscr", "dscr_stress",
                    "stress_residual", "declared_disposable_before_loan", "collective_net_capacity",
                    "tpe_safety_base", "tpe_safety_provision", "tpe_safety_available", "tpe_safety_coverage",
                    "tpe_safety_ok", "forecast_calendar_funded"):
            if key in m:
                m[key] = None
        for key in ("capacity_ok", "capacity_stress_ok", "disposable_ok", "living_wage_ok",
                    "quota_ok", "debt_ratio_ok", "debt_ratio_stress_ok", "dscr_ok", "dscr_stress_ok", "maturity_funding_ok"):
            if key in flags:
                flags[key] = None
    return m


def _set_cash_coverage(m, flags, cash, stressed, th, basis):
    """Mesure tous les ratios de couverture sur le flux retenu avant dette."""
    service = m["global_debt_service"]
    effort = m["total_cash_effort"]
    m.update({
        "dscr_basis": basis, "repayment_cash_flow": _q(cash), "stress_cash_available": _q(stressed),
        "repayment_capacity": _q(cash - m["existing_debt_monthly"]),
        "safety_margin": _q(cash - effort), "stress_residual": _q(stressed - effort),
        "dscr": _q(_div(cash, m["installment"])), "global_dscr": _q(_div(cash, service)),
        "dscr_stress": _q(_div(stressed, service)),
    })
    flags.update({
        "capacity_ok": cash > 0 and cash >= effort, "capacity_stress_ok": stressed > 0 and stressed >= effort,
        "dscr_ok": _cmp_ge(m["global_dscr"], th.min_dscr),
        "dscr_stress_ok": _cmp_ge(m["dscr_stress"], th.min_dscr),
    })


def _set_income_effort(m, flags, analysis, th, income, stressed):
    service = m["global_debt_service"]
    m["debt_ratio_income"] = _q(income)
    m["debt_ratio_stressed_income"] = _q(stressed)
    m["income_positive"] = income > 0
    m["stress_income_positive"] = stressed > 0
    m["debt_ratio"] = _q(_pct(service, income)) if income > 0 else None
    m["debt_ratio_stress"] = _q(_pct(service, stressed)) if stressed > 0 else None
    flags["debt_ratio_ok"] = income > 0 and _cmp_le(m["debt_ratio"], th.max_debt_ratio)
    flags["debt_ratio_stress_ok"] = stressed > 0 and _cmp_le(m["debt_ratio_stress"], th.max_debt_ratio)
    if analysis.is_individual:
        margin = m["safety_margin"]
        m["weighted_income"] = _q(income)
        m["debt_ratio_weighted"] = m["debt_ratio"]
        m["residual_after_loan"] = margin
        flags["disposable_ok"] = income > 0 and margin >= 0
        if analysis.dependents_count is not None:
            m["disposable_per_capita"] = _q(_div(margin, Decimal(analysis.dependents_count) + 1))
            if _dec(th.min_living_wage_per_capita) > 0:
                flags["living_wage_ok"] = _cmp_ge(m["disposable_per_capita"], th.min_living_wage_per_capita)


def _apply_campaign_capacity(m, flags, analysis, th, reading, operating_loss):
    """La campagne remplace les flux de l'activité principale."""
    if not reading or reading["campaign_monthly_surplus"] is None:
        return
    m.update(reading)
    m["repayment_capacity_basis"] = "campaign"
    stress = _dec(th.stress_pct) / 100
    details = analysis.analysis_details
    revenue = _dec(details.get("campaign_revenue"))
    charges = _dec(details.get("campaign_charges"))
    months = Decimal(reading["campaign_duration_months"])
    base = (revenue - charges) / months
    stressed = (revenue * (1 - stress) - charges) / months - operating_loss
    household = Decimal("0")
    if analysis.is_groupement:
        factor = analysis.reference_periods_per_year / Decimal("12")
        other_income = _dec(analysis.collective_other_income) * factor
        collective_receipts = _dec(analysis.collective_contributions) * factor + other_income
        expenses = _dec(analysis.collective_operating_expenses) * factor
        m["monthly_collective_other_income"] = _q(other_income)
        m["monthly_collective_operating_expenses"] = _q(expenses)
        base += collective_receipts - expenses
        stressed += collective_receipts * (1 - stress) - expenses
    if analysis.is_individual:
        weight = _dec(analysis.informal_income_weight if analysis.informal_income_weight is not None else th.informal_income_weight)
        extra_activity = _retained_extra_activities(analysis, weight)
        other = m["weighted_income"] - _retained_activity(analysis, weight) - extra_activity
        base += other + extra_activity
        stressed += other - max(Decimal("0"), other) * stress + _retained_extra_activities(analysis, weight, stress)
        household = analysis.monthly_household_charges
    _set_cash_coverage(m, flags, base - household, stressed - household, th, "campaign")
    if not analysis.is_corporate:
        _set_income_effort(m, flags, analysis, th, base, stressed)


def _apply_creation_dscr(m, flags, analysis, th, operating_loss):
    """Le prévisionnel de création prévaut sur les historiques et la campagne lissée."""
    if not analysis.uses_creation:
        return
    if not (_dec(analysis.projected_monthly_inflows) or _dec(analysis.projected_monthly_outflows)):
        m["dscr_basis"] = m["repayment_capacity_basis"] = "missing_forecast"
        for key in ("repayment_capacity", "repayment_cash_flow", "global_dscr", "dscr", "dscr_stress",
                    "stress_residual", "safety_margin", "residual_after_loan", "debt_ratio",
                    "debt_ratio_weighted", "debt_ratio_stress", "disposable_per_capita", "stress_cash_available"):
            m[key] = None
        for key in ("dscr_ok", "dscr_stress_ok", "debt_ratio_ok", "debt_ratio_stress_ok", "disposable_ok", "living_wage_ok"):
            if key in flags:
                flags[key] = None
        flags.update({"capacity_ok": False, "capacity_stress_ok": False})
        return
    surplus = analysis.projected_monthly_surplus
    stress = _dec(th.stress_pct) / 100
    stressed = _dec(analysis.projected_monthly_inflows) * (1 - stress) - _dec(analysis.projected_monthly_outflows) - operating_loss
    household = analysis.monthly_household_charges if analysis.is_individual else Decimal("0")
    m["repayment_capacity_basis"] = "creation_forecast"
    m["forecast_monthly_surplus"] = _q(surplus)
    _set_cash_coverage(m, flags, surplus - household, stressed - household, th, "forecast")
    if not analysis.is_corporate:
        _set_income_effort(m, flags, analysis, th, surplus, stressed)


def _cmp_ge(value, threshold):
    if value is None:
        return None
    return _dec(value) >= _dec(threshold)


def _cmp_le(value, threshold):
    if value is None:
        return None
    return _dec(value) <= _dec(threshold)


def _history_score(analysis):
    """Score historique (0-100) : incidents, taux de remboursement, retards."""
    if (not analysis.has_payment_incidents and analysis.prior_repayment_rate is None
            and analysis.prior_max_delay_days is None and analysis.max_days_late is None):
        return None
    score = Decimal("100")
    if analysis.has_payment_incidents:
        score -= Decimal("40")
    rate = analysis.prior_repayment_rate
    if rate is not None:
        # Un taux < 100 % pénalise proportionnellement.
        score = min(score, _dec(rate))
    delay = max(analysis.prior_max_delay_days or 0, analysis.max_days_late or 0)
    if delay:
        score -= min(Decimal("40"), _dec(delay))
    return max(Decimal("0"), min(Decimal("100"), score))


def _information_quality_score(analysis):
    """Apprécie la traçabilité sans transformer une pièce manquante en refus.

    Les coefficients restent internes et le score est un outil d'aide à la
    décision : l'établissement conserve ses seuils et son jugement de crédit.
    """
    base = {
        "DECLARED": Decimal("30"),
        "PARTIALLY_VERIFIED": Decimal("55"),
        "VERIFIED": Decimal("80"),
        "AUDITED": Decimal("100"),
    }.get(getattr(analysis, "information_quality", ""), Decimal("30"))
    application = getattr(analysis, "application", None)
    if (
        getattr(application, "tax_regime", "") == "INFORMAL"
        and getattr(analysis, "is_individual", False)
        and (getattr(analysis, "has_side_activity", False) or getattr(analysis, "individual_profile", "") in {"INDEPENDANT", "MIXTE"})
    ):
        return min(Decimal("100"), base)
    checks = [
        getattr(analysis, "financial_documents_verified", False),
        getattr(analysis, "field_visit_confirmed", False),
    ]
    if analysis.is_corporate or analysis.has_side_activity:
        checks.extend([
            getattr(analysis, "stock_count_verified", False),
            getattr(analysis, "cash_position_verified", False),
        ])
    if checks:
        base = max(base, Decimal(sum(bool(value) for value in checks))
                   / Decimal(len(checks)) * Decimal("100"))
    return min(Decimal("100"), base)


def compute_score(analysis, m, th, *, grid=None):
    """Grille de scoring pondérée → (score /100, détail par composante)."""
    from .scoring import compute_custom_score, scoring_grid

    if m.get("debt_service_known") is False:
        return None, {"total": None, "complete": False, "components": [],
                      "missing_metrics": ["Service des dettes existantes à justifier"]}

    grid = grid if grid is not None else scoring_grid(analysis)
    if grid["engine"] == "CUSTOM":
        return compute_custom_score(analysis, m, grid)
    parts = []

    guarantee_s = _score_high(
        m.get("guarantee_coverage"),
        bad=Decimal("50"),
        good=_dec(th.min_guarantee_coverage) * Decimal("1.2"),
    )
    history_s = _history_score(analysis)

    if analysis.is_corporate:
        capacity_s = _score_high(m.get("global_dscr"), bad=Decimal("1"),
                                 good=_dec(th.min_dscr) * Decimal("1.6"))
        debt_s = _score_low(m.get("gearing"), good=Decimal("0.5"),
                            bad=_dec(th.max_gearing))
        if analysis.equity <= 0:
            debt_s = Decimal("0")
        autonomy_s = _score_high(m.get("financial_autonomy"), bad=Decimal("0"),
                                 good=_dec(th.min_financial_autonomy) * Decimal("2"))
        liquidity_s = _score_high(m.get("current_ratio"), bad=Decimal("0.5"),
                                  good=_dec(th.min_current_ratio) * Decimal("1.5"))
        structure_s = _avg([autonomy_s, liquidity_s])
        parts = [
            ("capacity", "Capacité de remboursement (DSCR)", capacity_s, 30),
            ("debt", "Endettement / gearing", debt_s, 20),
            ("structure", "Structure financière", structure_s, 20),
            ("guarantee", "Garanties réelles", guarantee_s, 15),
            ("history", "Historique de remboursement", history_s, 15),
        ]
    elif analysis.is_groupement:
        capacity_s = _score_low(
            m.get("debt_ratio"),
            good=_dec(th.max_debt_ratio) * Decimal("0.5"),
            bad=_dec(th.max_debt_ratio) * Decimal("1.25"),
        )
        debt_s = _score_low(
            m.get("debt_ratio_stress"),
            good=_dec(th.max_debt_ratio) * Decimal("0.6"),
            bad=_dec(th.max_debt_ratio) * Decimal("1.4"),
        )
        solidarity_s = (
            Decimal("100") if analysis.solidarity_commitment else Decimal("40")
        )
        concentration = m.get("contribution_concentration")
        concentration_s = _score_high(
            concentration, bad=Decimal("20"), good=Decimal("80")
        )
        arrears_s = _score_low(
            m.get("members_arrears_rate"), good=Decimal("0"), bad=Decimal("25")
        )
        structure_s = _avg([solidarity_s, concentration_s, arrears_s])
        parts = [
            ("capacity", "Capacité collective", capacity_s, 35),
            ("debt", "Effort collectif sous stress", debt_s, 20),
            ("structure", "Solidarité & cotisations", structure_s, 15),
            ("guarantee", "Garanties réelles", guarantee_s, 15),
            ("history", "Historique de remboursement", history_s, 15),
        ]
    else:
        capacity_s = _score_low(m.get("debt_ratio"),
                                good=_dec(th.max_debt_ratio) * Decimal("0.5"),
                                bad=_dec(th.max_debt_ratio) * Decimal("1.25"))
        debt_s = _score_low(m.get("debt_ratio_stress"),
                            good=_dec(th.max_debt_ratio) * Decimal("0.6"),
                            bad=_dec(th.max_debt_ratio) * Decimal("1.4"))
        # Stabilité : quotité respectée + ancienneté.
        quota_ok = m.get("flags", {}).get("quota_ok")
        stability_s = Decimal("60")
        if quota_ok is True:
            stability_s = Decimal("100")
        elif quota_ok is False:
            stability_s = Decimal("20")
        if analysis.individual_profile == "INDEPENDANT":
            seniority_points = [analysis.activity_business_age_months]
        elif analysis.individual_profile == "MIXTE":
            seniority_points = [
                analysis.employment_seniority_months,
                analysis.activity_business_age_months,
            ]
        else:
            seniority_points = [analysis.employment_seniority_months]
        known_seniority = [value for value in seniority_points if value is not None]
        seniority = (
            sum((Decimal(value) for value in known_seniority), Decimal("0"))
            / Decimal(len(known_seniority))
            if known_seniority
            else None
        )
        if seniority is not None:
            stability_s = _avg([
                stability_s,
                _score_high(seniority, bad=Decimal("0"), good=Decimal("24")),
            ])
        parts = [
            ("capacity", "Taux d'effort / reste à vivre", capacity_s, 35),
            ("debt", "Endettement sous stress", debt_s, 20),
            ("stability", "Stabilité & quotité", stability_s, 15),
            ("guarantee", "Garanties réelles", guarantee_s, 15),
            ("history", "Historique de remboursement", history_s, 15),
        ]

    total_weight = Decimal("0")
    # Un taux d'effort faible ne remplace pas la couverture effective du prêt.
    if not analysis.is_corporate and (m.get("income_positive") is False or m.get("flags", {}).get("capacity_ok") is False):
        parts = [(key, label, Decimal("0") if key == "capacity" else value, weight)
                 for key, label, value, weight in parts]
    if not analysis.is_corporate and (m.get("stress_income_positive") is False or m.get("flags", {}).get("capacity_stress_ok") is False):
        parts = [(key, label, Decimal("0") if key == "debt" else value, weight)
                 for key, label, value, weight in parts]
    weighted = Decimal("0")
    breakdown = []
    for key, label, value, weight in parts:
        w = Decimal(weight)
        if value is None:
            breakdown.append({
                "key": key, "label": label, "score": None, "weight": weight,
            })
            continue
        total_weight += w
        weighted += _dec(value) * w
        breakdown.append({
            "key": key, "label": label,
            "score": float(_dec(value).quantize(Q2)), "weight": weight,
        })

    score = (weighted / total_weight) if total_weight else None
    return (_q(score), {"total": float(_q(score)) if score is not None else None,
                        "components": breakdown, "engine": "LEGACY", "risk_cutoffs": grid["risk_cutoffs"],
                        "missing_data": "RENORMALIZE", "missing_metrics": [part["label"] for part in breakdown if part["score"] is None],
                        "effective_weight": float(total_weight)})


def _avg(values):
    vals = [v for v in values if v is not None]
    if not vals:
        return None
    return sum(vals, Decimal("0")) / Decimal(len(vals))
