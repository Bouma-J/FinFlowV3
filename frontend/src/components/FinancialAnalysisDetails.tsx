import type { AnalysisDetails } from "@/api/types";
import { formatMoney } from "@/components/ui";

type Column = { key: string; label: string; type?: string };
export const ANALYSIS_TABLES: Record<string, { label: string; columns: Column[] }> = {
  project_phases: { label: "Financement restant par étape du projet", columns: [
    { key: "milestone", label: "Étape ou tranche" }, { key: "as_of", label: "Date de situation", type: "date" },
    { key: "cost_to_complete", label: "Coût restant à engager", type: "number" },
    { key: "available_cash", label: "Trésorerie disponible, préventes déjà encaissées comprises", type: "number" },
    { key: "committed_undrawn", label: "Financements confirmés encore mobilisables", type: "number" },
    { key: "presales_collected", label: "Pour mémoire, cumul des préventes encaissées", type: "number" },
    { key: "evidence", label: "Justificatif d’avancement ou de financement" },
  ] },
  repayment_evidence: { label: "Justificatifs du financement et du remboursement", columns: [
    { key: "assumption", label: "Flux, apport ou hypothèse vérifiée" },
    { key: "amount", label: "Montant vérifié", type: "number" },
    { key: "source", label: "Pièce, référence ou observation terrain" },
    { key: "observed_on", label: "Date de vérification", type: "date" },
    { key: "expected_on", label: "Date prévue du flux", type: "date" },
  ] },
  products: { label: "Fiches produits / services — période de référence", columns: [
    { key: "nature", label: "Nature : RESOLD, MANUFACTURED ou SERVICE" },
    { key: "name", label: "Produit / service" }, { key: "unit", label: "Unité" },
    { key: "quantity_produced", label: "Quantité produite", type: "number" },
    { key: "quantity", label: "Quantité vendue", type: "number" },
    { key: "quantity_scrapped", label: "Pertes et rebuts", type: "number" },
    { key: "material_cost", label: "Coût des matières", type: "number" },
    { key: "direct_labor", label: "Main-d'œuvre directe", type: "number" },
    { key: "other_production_cost", label: "Autres coûts directs", type: "number" },
    { key: "sale_price", label: "Prix de vente unitaire", type: "number" },
    { key: "unit_cost", label: "Prix d'achat ou coût direct unitaire", type: "number" },
    { key: "comment", label: "Source / observation" },
  ] },
  stocks: { label: "Inventaire et qualité du stock — à la date d'arrêté", columns: [
    { key: "name", label: "Article / catégorie" },
    { key: "quantity", label: "Quantité", type: "number" },
    { key: "unit_cost", label: "Coût unitaire", type: "number" },
    { key: "impaired_value", label: "Dépréciation totale (obsolescence / pertes)", type: "number" },
    { key: "count_date", label: "Date d'inventaire", type: "date" },
    { key: "comment", label: "Propriété, rotation, péremption, gage" },
  ] },
  debts: { label: "Engagements par prêteur — sans double comptage", columns: [
    { key: "lender", label: "Prêteur / institution / tontine" },
    { key: "kind", label: "Nature du concours / garantie donnée" },
    { key: "outstanding", label: "Capital restant dû", type: "number" },
    { key: "monthly_payment", label: "Service mensuel équivalent", type: "number" },
    { key: "arrears", label: "Impayés", type: "number" },
    { key: "maturity", label: "Échéance finale", type: "date" },
    { key: "disbursement_date", label: "Date de déblocage", type: "date" },
    { key: "status", label: "Statut" },
    { key: "behavior", label: "Comportement / retards" },
    { key: "comment", label: "Source, périodicité, refinancement, sûretés" },
  ] },
  sales_observations: { label: "Jours de vente observés et hypothèses", columns: [
    { key: "kind", label: "Observé ou Hypothèse" },
    { key: "label", label: "Jour" },
    { key: "amount", label: "Montant encaissé", type: "number" },
  ] },
  bank_flows: { label: "Flux créditeurs par institution (TMC)", columns: [
    { key: "institution", label: "Institution" },
    { key: "period", label: "Période" },
    { key: "tmc", label: "TMC", type: "number" },
    { key: "balance", label: "Solde à date", type: "number" },
    { key: "average_tmc", label: "TMC mensuel moyen", type: "number" },
  ] },
  references: { label: "Références familiales et professionnelles", columns: [
    { key: "kind", label: "Familiale ou Professionnelle" },
    { key: "name", label: "Prénom et nom" },
    { key: "relationship", label: "Lien / fonction" },
    { key: "phone", label: "Téléphone" },
    { key: "address", label: "Adresse" },
  ] },
  cashflow: { label: "Plan mensuel de trésorerie — inclure les mois creux", columns: [
    { key: "month", label: "Mois", type: "month" },
    { key: "inflows", label: "Encaissements", type: "number" },
    { key: "outflows", label: "Sorties de trésorerie hors dette et investissement", type: "number" },
    { key: "investment", label: "Investissements", type: "number" },
    { key: "existing_service", label: "Service des dettes existantes", type: "number" },
    { key: "new_service", label: "Échéance du nouveau crédit et épargne obligatoire", type: "number" },
    { key: "comment", label: "Hypothèses, saisonnalité, récolte / campagne" },
  ] },
  history: { label: "Historique financier — périodes de même durée", columns: [
    { key: "period", label: "Exercice / période" },
    { key: "turnover", label: "Chiffre d'affaires", type: "number" },
    { key: "net_result", label: "Résultat net", type: "number" },
    { key: "cashflow", label: "Cash-flow", type: "number" },
    { key: "equity", label: "Capitaux propres", type: "number" },
    { key: "comment", label: "Durée, pièces, événements exceptionnels" },
  ] },
};

export function FinancialAnalysisDetails({ name, value, onChange, currency = "XOF", expanded = false }: {
  name: string;
  value: AnalysisDetails;
  onChange?: (next: AnalysisDetails) => void;
  currency?: string;
  expanded?: boolean;
}) {
  const schema = ANALYSIS_TABLES[name];
  const source = value[name];
  const rows = Array.isArray(source) ? source : [];
  if (!onChange && !rows.length) return null;
  if (!onChange) {
    const display = (content: unknown, column: Column) => {
      if (content == null || content === "") return "—";
      if (column.type === "number") {
        const number = Number(content);
        return Number.isFinite(number) ? column.key === "quantity" ? number.toLocaleString("fr-FR") : formatMoney(number, currency) : "—";
      }
      if (column.type === "date") return new Date(`${content}T00:00:00`).toLocaleDateString("fr-FR");
      return String(content);
    };
    const table = <div className="table-scroll"><table className="table"><caption>{schema.label}</caption><thead><tr>{schema.columns.map((column) => <th scope="col" key={column.key}>{column.label}</th>)}</tr></thead>
      <tbody>{rows.map((row, index) => <tr key={index}>{schema.columns.map((column) => <td key={column.key}>{display(row[column.key], column)}</td>)}</tr>)}</tbody>
    </table></div>;
    if (expanded) return table;
    return <details className="subsection"><summary className="subsection-title">{schema.label} ({rows.length})</summary>{table}</details>;
  }
  function update(index: number, key: string, content: string) {
    onChange?.({ ...value, [name]: rows.map((row, i) => i === index ? { ...row, [key]: content } : row) });
  }
  return <div className="stack">
    <p className="subsection-label">{schema.label}</p>
    {rows.map((row, index) => <div className="stack" key={index}>
      <p className="muted small">Ligne {index + 1}</p>
      <div className="form-grid two-col">
        {schema.columns.map((column) => <label className="field" key={column.key}>
          <span>{column.label}</span>
          <input
            type={column.type || "text"}
            step={column.type === "number" ? "any" : undefined}
            value={row[column.key] ?? ""}
            onChange={(event) => update(index, column.key, event.target.value)}
          />
        </label>)}
      </div>
      <button type="button" className="btn btn-ghost" onClick={() => onChange({ ...value, [name]: rows.filter((_, i) => i !== index) })}>Retirer la ligne</button>
    </div>)}
    {rows.length < (name === "cashflow" ? 1200 : 120) && <button type="button" className="btn btn-ghost" onClick={() => onChange({ ...value, [name]: [...rows, {}] })}>Ajouter une ligne</button>}
  </div>;
}
