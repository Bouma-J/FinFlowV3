import type { AnalysisDetails, FinancialAnalysis } from "@/api/types";

export type YesNo = "" | "yes" | "no";

export type ExternalCredit = {
  status: "" | "ACTIVE" | "CLOSED";
  institution: string;
  grant_date: string;
  final_due_date: string;
  initial_amount: string;
  monthly_payment: string;
  payment_frequency: string;
  period_payment: string;
  next_payment_date: string;
  next_payment_amount: string;
  service_evidence: string;
  outstanding: string;
  max_days_late: string;
  bureau_checked: YesNo;
  bureau_date: string;
  incidents: YesNo;
  incidents_detail: string;
};

export type DerivedExternalDebt = {
  rows: ExternalCredit[];
  error: string;
  institution: string;
  initial_amount: string;
  monthly: string;
  count: string;
  max_days_late: string;
  bureau_checked: boolean;
  bureau_date: string;
  incidents: boolean;
  comment: string;
};

const FIELDS: (keyof ExternalCredit)[] = [
  "status", "institution", "grant_date", "final_due_date", "initial_amount", "monthly_payment",
  "outstanding", "max_days_late", "bureau_checked", "bureau_date", "incidents", "incidents_detail",
  "payment_frequency", "period_payment", "next_payment_date", "next_payment_amount", "service_evidence",
];

export function blankExternalCredit(): ExternalCredit {
  return {
    status: "", institution: "", grant_date: "", final_due_date: "", initial_amount: "",
    monthly_payment: "", outstanding: "", max_days_late: "", bureau_checked: "",
    bureau_date: "", incidents: "", incidents_detail: "",
    payment_frequency: "", period_payment: "", next_payment_date: "", next_payment_amount: "", service_evidence: "",
  };
}

function text(value: unknown) {
  return typeof value === "string" ? value : "";
}

function choice(value: unknown): YesNo {
  return value === "yes" || value === "no" ? value : "";
}

function rowFrom(source: Record<string, string>): ExternalCredit {
  return {
    status: source.status === "CLOSED" || source.status === "ACTIVE" ? source.status : "",
    institution: text(source.institution),
    grant_date: text(source.grant_date),
    final_due_date: text(source.final_due_date),
    initial_amount: text(source.initial_amount),
    monthly_payment: text(source.monthly_payment),
    payment_frequency: text(source.payment_frequency), period_payment: text(source.period_payment),
    next_payment_date: text(source.next_payment_date), next_payment_amount: text(source.next_payment_amount),
    service_evidence: text(source.service_evidence),
    outstanding: text(source.outstanding),
    max_days_late: text(source.max_days_late),
    bureau_checked: choice(source.bureau_checked),
    bureau_date: text(source.bureau_date),
    incidents: choice(source.incidents),
    incidents_detail: text(source.incidents_detail),
  };
}

export function savedExternalCredits(details?: AnalysisDetails): ExternalCredit[] {
  const raw = details?.external_credits;
  if (!Array.isArray(raw)) return [];
  return raw.map((row) => rowFrom(row));
}

export function initialExternalCredits(analysis?: FinancialAnalysis): ExternalCredit[] {
  const saved = savedExternalCredits(analysis?.analysis_details);
  if (saved.length) return saved;
  if (!analysis) return [blankExternalCredit()];
  const institution = analysis.existing_debt_institution || "";
  const initial = Number(analysis.existing_debt_initial_amount) > 0 ? analysis.existing_debt_initial_amount : "";
  const monthly = Number(analysis.existing_debt_monthly) > 0 ? analysis.existing_debt_monthly : "";
  const outstanding = Number(analysis.ongoing_credit_balance) > 0 ? analysis.ongoing_credit_balance : "";
  const delay = analysis.max_days_late ? String(analysis.max_days_late) : "";
  const detail = analysis.incidents_comment || "";
  const hasLegacy = Boolean(
    institution.trim() || initial || monthly || outstanding || delay || detail
    || analysis.credit_bureau_checked || analysis.has_payment_incidents,
  );
  if (!hasLegacy) return [blankExternalCredit()];
  return [{
    ...blankExternalCredit(),
    institution,
    initial_amount: initial,
    monthly_payment: monthly || "",
    outstanding,
    max_days_late: delay,
    bureau_checked: analysis.credit_bureau_checked ? "yes" : "no",
    bureau_date: analysis.credit_bureau_date || "",
    incidents: analysis.has_payment_incidents ? "yes" : "no",
    incidents_detail: detail,
  }];
}

function filled(row: ExternalCredit) {
  return FIELDS.some((key) => row[key].trim() !== "");
}

export function identifiesLoan(row: ExternalCredit) {
  return Boolean(row.institution.trim() || row.grant_date || row.final_due_date
    || [row.initial_amount, row.monthly_payment, row.period_payment, row.outstanding].some((amount) => Number(amount) > 0));
}

const annualPayments: Record<string, number> = { WEEKLY: 52, FORTNIGHTLY: 26, MONTHLY: 12, QUARTERLY: 4, SEMIANNUAL: 2, ANNUAL: 1 };

export function externalMonthlyService(row: ExternalCredit): number | null {
  const value = row.payment_frequency ? row.period_payment : row.monthly_payment;
  if (!value.trim()) return null;
  const times = row.payment_frequency ? annualPayments[row.payment_frequency] : 12;
  const amount = Number(value);
  if (!times || !Number.isFinite(amount) || amount < 0) return null;
  if (amount === 0 && !(row.service_evidence.trim() && row.next_payment_date && Number(row.next_payment_amount) > 0)) return null;
  return Math.round(amount * times / 12 * 100) / 100;
}

function money(value: number) {
  return (Math.round(value * 100) / 100).toFixed(2);
}

export function deriveExternalDebt(rows: ExternalCredit[], bureau?: { checked: boolean; date: string }): DerivedExternalDebt {
  const kept = rows.filter(filled);
  let error = "";
  kept.forEach((row, index) => {
    if (error) return;
    const number = index + 1;
    if (row.status && !identifiesLoan(row)) {
      error = `Engagement ${number} : indiquez le prêteur, une date de crédit ou un montant pour identifier le crédit.`;
    } else if (!bureau && row.bureau_checked === "yes" && !row.bureau_date) {
      error = `Crédit ${number} : indiquez la date de consultation de la centrale des risques.`;
    } else if (row.grant_date && row.final_due_date && row.final_due_date < row.grant_date) {
      error = `Crédit ${number} : la dernière échéance est antérieure à la date d'octroi.`;
    } else if (row.next_payment_date && ((row.grant_date && row.next_payment_date < row.grant_date) ||
               (row.final_due_date && row.next_payment_date > row.final_due_date))) {
      error = `Crédit ${number} : le prochain règlement doit se situer dans la durée du crédit externe.`;
    } else if (row.max_days_late.trim() && !/^\d+$/.test(row.max_days_late.trim())) {
      error = `Crédit ${number} : le retard maximum se saisit en jours entiers.`;
    }
  });
  const active = kept.filter((row) => identifiesLoan(row) && row.status !== "CLOSED");
  const sum = (key: "initial_amount" | "monthly_payment") => active.reduce((total, row) => total + (Number(row[key]) || 0), 0);
  const delays = kept.map((row) => row.max_days_late.trim()).filter((value) => /^\d+$/.test(value)).map(Number);
  const dates = kept.filter((row) => row.bureau_checked === "yes").map((row) => row.bureau_date).filter(Boolean).sort();
  return {
    rows: kept,
    error: bureau?.checked && !bureau.date ? "Indiquez la date de consultation du BIC." : error,
    institution: active.map((row) => row.institution.trim()).filter(Boolean).join(" ; ").slice(0, 200),
    initial_amount: money(sum("initial_amount")),
    monthly: active.some((row) => externalMonthlyService(row) === null) ? "" :
      money(active.reduce((total, row) => total + (externalMonthlyService(row) ?? 0), 0)),
    count: String(active.length),
    max_days_late: delays.length ? String(Math.max(...delays)) : "",
    bureau_checked: bureau ? bureau.checked : kept.some((row) => row.bureau_checked === "yes"),
    bureau_date: bureau ? (bureau.checked ? bureau.date : "") : dates[dates.length - 1] || "",
    incidents: kept.some((row) => row.incidents === "yes"),
    comment: kept.map((row) => {
      const detail = row.incidents_detail.trim();
      if (!detail) return "";
      const name = row.institution.trim();
      return name ? `${name} — ${detail}` : detail;
    }).filter(Boolean).join("\n\n"),
  };
}
