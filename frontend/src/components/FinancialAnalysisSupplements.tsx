import type { AnalysisDetails } from "@/api/types";

export const FINANCIAL_SUPPLEMENTS: Record<string, string> = {
  service_billable_days: "Jours facturables par mois",
  service_jobs_per_day: "Prestations moyennes par jour facturable",
  service_unit_price: "Prix moyen effectivement facturé par prestation",
  service_main_customer_sales: "Chiffre d’affaires mensuel auprès du premier client",
  mixed_household_deposits: "Total des entrées sur les comptes du ménage sur un mois",
  mixed_internal_transfers: "Dont virements et versements provenant de l’activité du ménage",
  campaign_quantity: "Quantité vendable attendue (dans l’unité de production indiquée)",
  campaign_unit_price: "Prix de vente attendu par unité",
  campaign_yield_loss_pct: "Baisse de rendement simulée (%)",
  campaign_price_loss_pct: "Baisse du prix de vente simulée (%)",
  campaign_delay_days: "Retard d’encaissement simulé (jours)",
  largest_contribution: "Cotisations du principal contributeur sur la période de référence",
  group_arrears_amount: "Total des cotisations en retard à la date d’arrêté",
  income_tax_expense: "Impôt sur le résultat",
  provision_expense: "Dotations aux provisions",
  provision_reversal: "Reprises de provisions",
  exceptional_income: "Produits exceptionnels",
  exceptional_expense: "Charges exceptionnelles",
  fixed_operating_costs: "Dont charges d'exploitation fixes",
  variable_operating_costs: "Dont charges d'exploitation variables",
  bfr_change: "Variation du BFR (hausse positive, baisse négative)",
  maintenance_investment: "Investissements de maintien payés sur la période",
  period_purchases: "Achats de la période (base du délai fournisseurs)",
  opening_stock: "Stock au début de la période",
  opening_receivables: "Créances clients au début de la période",
  opening_supplier_debt: "Dettes fournisseurs au début de la période",
  declared_equity: "Capitaux propres déclarés dans les états financiers",
  opening_cash_balance: "Trésorerie disponible à l'ouverture du premier mois prévisionnel",
  purchase_stress_pct: "Hausse des achats sous stress (%)",
  stress_monthly_purchases: "Achats mensuels du scénario retenu, inclus dans les charges",
  stress_monthly_credit_sales: "Ventes mensuelles à crédit exposées au retard du scénario",
  receivable_delay_days: "Retard clients supplémentaire sous stress (jours)",
};

export function FinancialAnalysisSupplements({ names, value, onChange, required = [] }: {
  names: string[]; value: AnalysisDetails; onChange: (next: AnalysisDetails) => void; required?: string[];
}) {
  const must = new Set(required);
  return <div className="form-grid two-col">{names.map((key) => <label className="field" key={key}>
    <span>{FINANCIAL_SUPPLEMENTS[key]}</span>
    <input type="number" step={key === "campaign_delay_days" ? 1 : "any"} min={["bfr_change", "declared_equity", "opening_cash_balance"].includes(key) ? undefined : 0}
      max={key.endsWith("_pct") ? 100 : key === "service_billable_days" ? 31 : undefined}
      value={typeof value[key] === "string" ? value[key] : ""}
      onChange={(event) => onChange({ ...value, [key]: event.target.value })} />
    <small className="muted">{must.has(key) ? "Requis pour l'épreuve de cet objet. Saisir 0 si la valeur vérifiée est nulle." : "Facultatif. Laisser vide si inconnu ; saisir 0 si vérifié nul."}</small>
  </label>)}</div>;
}
