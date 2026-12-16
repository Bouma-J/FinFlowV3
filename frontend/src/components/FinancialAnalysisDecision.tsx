import { CREDIT_LABELS, type FinancialAnalysis } from "@/api/types";
import { financialAnalysisWarnings, financialStressAssumptions } from "@/components/FinancialAnalysisReadout";
import { formatDate, formatMoney } from "@/components/ui";

type Props = { analysis: FinancialAnalysis; currency: string };

function figure(value: unknown) {
  if (typeof value !== "number" && (typeof value !== "string" || !value.trim())) return null;
  const number = Number(value);
  return Number.isFinite(number) ? number : null;
}

function ratio(value: unknown, unit: string) {
  const number = figure(value);
  return number == null ? "—" : `${number.toLocaleString("fr-FR", { maximumFractionDigits: 2 })} ${unit}`;
}

function usesDscr(a: FinancialAnalysis) {
  return a.client_type === "CORPORATE" || ["forecast", "campaign", "missing_forecast"].includes(String(a.metrics.dscr_basis));
}

function RatioThreshold({ value, dscr }: { value: unknown; dscr: boolean }) {
  if (figure(value) == null) return <>Seuil non renseigné</>;
  return <>{dscr ? "Minimum" : "Maximum"} {ratio(value, dscr ? "×" : "%")}</>;
}

function ScenarioValue({ value, outside }: { value: string; outside: boolean }) {
  return <td>{value}{outside && value !== "—" && <small className="financial-breach">Hors seuil</small>}</td>;
}

export function FinancialAnalysisSummary({ analysis: a, currency }: Props) {
  const m = a.metrics;
  const dscr = usesDscr(a);
  const ratioOk = dscr ? a.flags.dscr_ok : a.flags.debt_ratio_ok;
  const threshold = a.thresholds?.[dscr ? "min_dscr" : "max_debt_ratio"];
  const balloon = m.cash_effort_basis === "term_average_with_maturity_check";
  const date = balloon ? m.maturity_payment_date : m.peak_cash_payment_date;
  const context = a.calculation_context;
  const warnings = financialAnalysisWarnings(a, currency);

  return <section className="financial-decision" aria-label="Synthèse pour décision">
    <h3 className="analysis-chapter-title">Synthèse pour décision</h3>
    {context && <p className="muted small">Montant {context.amount_label} · {formatMoney(context.amount, currency)} · {context.duration_months} mois · {CREDIT_LABELS.periodicity[context.periodicity] || context.periodicity} · {CREDIT_LABELS.repayment_mechanism[context.mechanism] || context.mechanism}</p>}
    <dl className="financial-decision-grid">
      <div><dt>Capacité mensuelle avant le nouveau crédit</dt><dd>{formatMoney(figure(m.repayment_capacity), currency)}</dd><small>Dettes existantes déduites</small></div>
      <div><dt>Marge mensuelle après crédit et épargne</dt><dd>{formatMoney(figure(m.safety_margin), currency)}</dd></div>
      <div><dt>{dscr ? "Couverture du service de la dette (DSCR)" : "Taux d’endettement"}</dt>
        <dd>{ratio(m[dscr ? "global_dscr" : "debt_ratio"], dscr ? "×" : "%")}</dd>
        <small><RatioThreshold value={threshold} dscr={dscr} />{ratioOk === false && " · Hors seuil"}</small></div>
      <div><dt>{balloon ? "Paiement au terme, épargne comprise" : "Échéance maximale, épargne comprise"}</dt>
        <dd>{formatMoney(figure(balloon ? m.maturity_cash_payment : m.peak_cash_payment), currency)}</dd>
        <small>{typeof date === "string" ? `Échéance simulée du ${formatDate(date)}` : "Date indisponible"}</small></div>
    </dl>
    {balloon && <p>Effort mensuel moyen du nouveau crédit, épargne comprise · <strong>{formatMoney(figure(m.average_monthly_cash_payment), currency)}</strong></p>}
    {warnings.length > 0 && <div className="financial-decision-alerts" role="note">
      <h4>Alertes pour la décision</h4>
      <ul>{warnings.map(warning => <li key={warning}>{warning}</li>)}</ul>
    </div>}
    {a.recommended_conditions && <div className="analysis-note"><strong>Conditions recommandées</strong><p className="prose">{a.recommended_conditions}</p></div>}
  </section>;
}

export function FinancialStressComparison({ analysis: a, currency }: Props) {
  const m = a.metrics;
  const dscr = usesDscr(a);
  const assumptions = financialStressAssumptions(a, currency);
  const rows: { month: string; closing: unknown }[] = Array.isArray(m.forecast_rows) ? m.forecast_rows : [];
  const low = figure(m.forecast_lowest_balance);
  const lowRow = low == null ? undefined : rows.find(row => figure(row.closing) === low);
  const endMonth = typeof m.maturity_payment_date === "string" ? m.maturity_payment_date.slice(0, 7) : null;
  const endRow = rows.find(row => row.month === endMonth);
  const unreconciled = m.forecast_service_reconciled === false;
  const showCalendar = m.cash_effort_basis === "term_average_with_maturity_check" || m.dscr_basis === "campaign" || rows.length > 0;
  const note = a.analysis_details?.stress_assumptions;
  return <section className="analysis-chapter" aria-label="Test de résistance">
    <h3 className="analysis-chapter-title">Test de résistance</h3>
    {assumptions.length > 0 && <ul className="financial-assumptions">{assumptions.map(item => <li key={item}>{item}</li>)}</ul>}
    <div className="table-scroll"><table className="table financial-comparison">
      <thead><tr><th scope="col">Indicateur</th><th scope="col">Scénario de base</th><th scope="col">Sous stress</th><th scope="col">Seuil</th></tr></thead>
      <tbody>
        {dscr && <tr>
          <th scope="row">DSCR</th>
          <ScenarioValue value={ratio(m.global_dscr, "×")} outside={a.flags.dscr_ok === false} />
          <ScenarioValue value={ratio(m.dscr_stress, "×")} outside={a.flags.dscr_stress_ok === false} />
          <td><RatioThreshold dscr value={a.thresholds?.min_dscr} /></td>
        </tr>}
        {a.client_type !== "CORPORATE" && <tr>
          <th scope="row">Taux d’endettement</th>
          <ScenarioValue value={ratio(m.debt_ratio, "%")} outside={a.flags.debt_ratio_ok === false} />
          <ScenarioValue value={ratio(m.debt_ratio_stress, "%")} outside={a.flags.debt_ratio_stress_ok === false} />
          <td><RatioThreshold dscr={false} value={a.thresholds?.max_debt_ratio} /></td>
        </tr>}
        <tr><th scope="row">Marge mensuelle après crédit et épargne</th>
          <ScenarioValue value={formatMoney(figure(m.safety_margin), currency)} outside={(figure(m.safety_margin) ?? 0) < 0} />
          <ScenarioValue value={formatMoney(figure(m.stress_residual), currency)} outside={(figure(m.stress_residual) ?? 0) < 0} />
          <td>≥ {formatMoney(0, currency)}</td>
        </tr>
      </tbody>
    </table></div>
    {showCalendar && <div className="analysis-note">
      <strong>Calendrier de trésorerie prévisionnel</strong>
      {unreconciled && <p>Les soldes ci-dessous proviennent du plan avant rapprochement avec l’échéancier. La couverture du crédit reste à établir.</p>}
      {lowRow && <p>Solde de clôture le plus bas sur la période renseignée · {lowRow.month} · {formatMoney(low, currency)}</p>}
      {endMonth && <p>Solde de clôture du mois de la dernière échéance · {endMonth} · {formatMoney(figure(endRow?.closing), currency)}</p>}
      {m.forecast_calendar_funded === true ? <p>Les soldes prévus couvrent l’échéancier rapproché sur toute la durée.</p>
        : m.forecast_calendar_funded === false ? <p>Un solde de clôture devient négatif sur la durée du crédit.</p>
        : !unreconciled && <p>Couverture à confirmer sur un calendrier complet et rapproché de l’échéancier.</p>}
    </div>}
    {typeof note === "string" && note.trim() && <div className="analysis-note"><strong>Hypothèses de l’analyste</strong><p className="prose">{note}</p></div>}
  </section>;
}
