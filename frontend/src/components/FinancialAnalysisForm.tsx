import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  Briefcase,
  Building2,
  Calculator,
  ExternalLink,
  Factory,
  FileText,
  Gauge,
  Landmark,
  Leaf,
  Plus,
  ReceiptText,
  Shield,
  Store,
  Trash2,
  UploadCloud,
  Users,
  Wallet,
  type LucideIcon,
} from "lucide-react";
import {
  createContext,
  useContext,
  Children,
  Fragment,
  isValidElement,
  useEffect,
  useMemo,
  useRef,
  useState,
  type ReactNode,
} from "react";
import { Link } from "react-router-dom";

import { api } from "@/api/client";
import { type EffectiveConfiguration } from "@/api/configuration";
import {
  CREDIT_LABELS,
  FINANCE_LABELS,
  type CreditApplication,
  type FinancialAnalysis,
  type AnalysisDetails,
} from "@/api/types";
import { FinancialAnalysisDetails } from "@/components/FinancialAnalysisDetails";
import { completeForecastCalendar, type ForecastMonth } from "@/components/forecastCalendar";
import { PRODUCTION_IDENTITY, productAmount, retainedActivityMargin } from "@/components/productLine";
import { purchaseHistoryReading, purchaseLineAmount } from "@/components/purchaseHistory";
import { ResultPeriodTable } from "@/components/resultPeriods";
import { supplierPaymentReading } from "@/components/supplierPayments";
import { ANALYSIS_GRAINS, readSalesPeriodRows, salesPeriodReading, SALES_APPRECIATIONS, SALES_PERIODS } from "@/components/salesPeriods";
import { activityExpensesFromOperating, OPERATING_CHARGES, operatingChargesExcludingPurchases } from "@/components/operatingCharges";
import { activityBalanceReading, householdPatrimonyTotal, netPatrimony, presentAmount } from "@/components/patrimony";
import { ProductSheetTable } from "@/components/ProductSheetTable";
import { ActivityStatementReading, FinancialStatementsEditor } from "@/components/FinancialStatementsSection";
import {
  groupActivityOpen,
  pathLabel,
  purposeTestText,
  repaymentEvidencePrompt,
  resolveAnalysisPath,
  resolveStatementBasis,
  sectionAllowed,
  type AnalysisPath,
  analysisSectionOrder,
} from "@/components/analysisPath";
import {
  readStatements,
  referenceFieldOverrides,
  referenceStatement,
  statementError,
  type FinancialStatement,
  type StatementPiece,
} from "@/components/financialStatements";
import {
  blankExternalCredit,
  deriveExternalDebt,
  externalMonthlyService,
  identifiesLoan,
  initialExternalCredits,
  type ExternalCredit,
  type DerivedExternalDebt,
} from "@/components/externalCredits";
import { selectedPurchaseMethodCodes, TpeReconstitution, withPurchaseMethods } from "@/components/TpeReconstitution";
import { FinancialAnalysisSupplements } from "@/components/FinancialAnalysisSupplements";
import { formatDate, formatMoney } from "@/components/ui";
import { CollateralSummaryCard } from "@/components/CollateralSummaryCard";
import { CustomFields } from "@/components/CustomFields";

const AnalysisLayoutContext = createContext<{ id: string; visible: boolean }[]>([]);
const AnalysisPathContext = createContext<AnalysisPath>("RECONSTITUTED");
const ProtectedAnalysisSections = createContext<readonly string[]>([]);

const toOptions = (m: Record<string, string>) =>
  Object.entries(m).map(([value, label]) => ({ value, label }));

const NUMERIC_KEYS = [
  // Particulier — revenus
  "salary_income", "spouse_income", "rental_income",
  "other_activity_income", "other_income",
  // Particulier — charges
  "rent_expense", "food_expense", "utilities_expense", "transport_expense",
  "education_expense", "health_expense",
  "tontine_expense", "social_contributions", "family_support_expense",
  // Particulier — stabilité & quotité
  "salary_deductions", "employment_seniority_months",
  "informal_income_weight", "variable_income", "pension_income",
  "other_monthly_obligations", "personal_savings",
  "personal_real_estate_value", "personal_vehicle_value",
  "personal_productive_assets",
  // Cadre de l'analyse
  "bank_statement_months",
  // Entreprise — exploitation
  "turnover", "cogs", "op_rent", "op_salaries", "op_utilities",
  "op_transport", "op_telecom", "op_taxes", "op_maintenance", "op_other",
  "depreciation", "financial_charges", "other_operating_income",
  // Entreprise — bilan
  "stock_value", "receivables", "cash_available", "fixed_assets",
  "supplier_debt", "ongoing_credit_balance", "short_term_debt",
  "cash_in_hand", "bank_balance", "other_current_assets",
  "land_building_value", "equipment_value", "vehicle_value",
  "other_fixed_assets", "tax_social_debt", "other_current_debt",
  "long_term_debt", "shareholder_debt",
  // Entreprise — N-1
  "turnover_prev", "net_result_prev",
  // Trésorerie prévisionnelle
  "projected_monthly_inflows", "projected_monthly_outflows",
  // Commun — endettement existant & consolidé
  "existing_debt_initial_amount", "existing_debt_monthly",
  "active_loans_count", "max_days_late",
  // Historique interne
  "prior_loans_count", "prior_repayment_rate", "prior_max_delay_days",
  // E&S — emplois
  "jobs_created", "jobs_maintained", "jobs_women", "jobs_youth",
  "workforce_count",
  // Activité génératrice de revenus / groupement
  "activity_turnover", "activity_expenses",
  "activity_business_age_months", "activity_sales_days", "activity_purchases",
  "activity_stock_value", "activity_receivables", "activity_cash_available",
  "activity_fixed_assets", "activity_supplier_debt",
  "members_count", "active_contributing_members",
  "collective_contributions", "collective_savings",
  "collective_other_income", "collective_operating_expenses",
  "group_activity_turnover", "group_activity_expenses", "group_age_months",
  "members_with_arrears",
] as const;

type IndividualProfile = "SALARIE" | "INDEPENDANT" | "MIXTE";

const INDIVIDUAL_PROFILES: { value: IndividualProfile; label: string }[] = [
  { value: "SALARIE", label: "Salarié" },
  { value: "INDEPENDANT", label: "Indépendant" },
  { value: "MIXTE", label: "Mixte (salarié + activité)" },
];

function dossierEarningPath(application: CreditApplication): IndividualProfile | "" {
  const value = application.earning_path;
  if (value === "SALARIE" || value === "INDEPENDANT" || value === "MIXTE") return value;
  return "";
}

function contractToEmployment(contract: string | undefined): string {
  if (contract === "CDI" || contract === "CIVIL_SERVANT") return "PERMANENT";
  if (contract === "CDD") return "FIXED_TERM";
  if (contract === "RETIRED") return "RETIRED";
  if (contract === "DAILY") return "DAILY";
  if (contract === "INDEPENDENT" || contract === "OTHER") return "OTHER";
  return "";
}

function monthsSince(iso: string | null | undefined): number | null {
  if (!iso) return null;
  const start = new Date(`${iso.slice(0, 10)}T00:00:00`);
  if (Number.isNaN(start.getTime())) return null;
  const today = new Date();
  let months = (today.getFullYear() - start.getFullYear()) * 12 + (today.getMonth() - start.getMonth());
  if (today.getDate() < start.getDate()) months -= 1;
  return Math.max(0, months);
}

function inferIndividualProfile(
  initial?: FinancialAnalysis,
): IndividualProfile {
  const stored = initial?.individual_profile;
  if (stored === "SALARIE" || stored === "INDEPENDANT" || stored === "MIXTE") {
    return stored;
  }
  const salary = Number(initial?.salary_income || initial?.net_salary || 0);
  const activity =
    Boolean(initial?.has_side_activity) ||
    Number(initial?.activity_turnover || 0) > 0;
  if (salary > 0 && activity) return "MIXTE";
  if (activity) return "INDEPENDANT";
  return "SALARIE";
}

const ES_STR_KEYS = [
  "sector", "sub_sector", "value_chain_position", "market_dynamic",
  "seasonality_level", "competition_intensity", "supplier_dependency",
  "client_concentration", "input_price_sensitivity", "fx_exposure",
  "regulatory_sensitivity", "climate_sensitivity", "sector_risk_level",
  "sector_outlook", "sector_comment",
  "es_category", "permit_reference", "waste_management", "resource_use",
  "chemicals_pesticides", "nuisances_emissions", "working_conditions",
  "occupational_safety", "child_forced_labor_risk", "community_impact",
  "land_resettlement_risk", "es_mitigation_plan", "es_risk_level", "es_comment",
] as const;

const ES_BOOL_KEYS = [
  "exclusion_list_ok", "env_permit_required", "env_permit_obtained",
  "eia_required", "eia_done", "es_regulatory_compliance", "es_action_required",
  "es_insurance",
] as const;

const ES_BOOL_DEFAULTS: Record<string, boolean> = {
  exclusion_list_ok: false,
  es_regulatory_compliance: false,
};

const ANALYSIS_STR_KEYS = [
  "information_quality", "financial_statement_date", "primary_repayment_source",
  "verification_comment", "employment_type", "employer_name", "employer_sector",
  "activity_name",
] as const;

const ANALYSIS_STR_DEFAULTS: Record<string, string> = {
  information_quality: "DECLARED",
};

const ANALYSIS_BOOL_KEYS = [
  "financial_documents_verified", "field_visit_confirmed", "stock_count_verified",
  "cash_position_verified", "salary_paid_through_bank", "salary_verified",
  "activity_is_formal", "activity_records_available", "group_records_verified",
  "collective_savings_locked",
] as const;

const INFORMATION_QUALITY = [
  { value: "DECLARED", label: "Déclarée par le client" },
  { value: "PARTIALLY_VERIFIED", label: "Partiellement vérifiée" },
  { value: "VERIFIED", label: "Vérifiée sur pièces / visite" },
  { value: "AUDITED", label: "Comptes certifiés / audités" },
];

const EMPLOYMENT_TYPES = [
  { value: "PERMANENT", label: "CDI / fonctionnaire" },
  { value: "FIXED_TERM", label: "CDD / contrat à terme" },
  { value: "RETIRED", label: "Retraité" },
  { value: "DAILY", label: "Journalier / intermittent" },
  { value: "OTHER", label: "Autre situation" },
];

type NumericKey = (typeof NUMERIC_KEYS)[number];
type NumericState = Record<NumericKey, string>;

const RECOMMENDATIONS = [
  { value: "FAVORABLE", label: "Favorable" },
  { value: "CONDITIONAL", label: "Favorable sous conditions" },
  { value: "UNFAVORABLE", label: "Défavorable" },
];
const PERIODS = [
  { value: "MONTHLY", label: "Mensuelle" },
  { value: "QUARTERLY", label: "Trimestrielle" },
  { value: "ANNUAL", label: "Annuelle" },
];

const FIELD_LABELS: Record<string, string> = {
  application: "Dossier",
  turnover: "Chiffre d'affaires",
  reference_period: "Période de référence",
  individual_profile: "Profil particulier",
  salary_income: "Salaire net",
  activity_turnover: "CA / recettes activité",
  extra_income: "Revenus ajoutés",
  extra_charges: "Charges ajoutées",
};

function initialAnalysisDetails(initial: FinancialAnalysis | undefined, application: CreditApplication): AnalysisDetails {
  const details: AnalysisDetails = { ...(initial?.analysis_details || {}) };
  if (!initial && application.product_code === "AGRO-CAMP") details.campaign_open = "yes";
  if (application.client_type !== "INDIVIDUAL") return details;
  const copy = (key: string, value: number | null | undefined) => {
    if (details[key] !== undefined || value == null) return;
    details[key] = String(value);
  };
  copy("observed_client_payment_days", application.avg_client_payment_days);
  copy("observed_supplier_payment_days", application.avg_supplier_payment_days);
  return details;
}

function num(v: string | null | undefined): string {
  if (v === null || v === undefined) return "";
  const n = Number(v);
  return n === 0 ? "" : String(v);
}

function buildInitialNumeric(initial?: FinancialAnalysis): NumericState {
  const state = Object.fromEntries(
    NUMERIC_KEYS.map((k) => [k, ""]),
  ) as NumericState;

  if (initial) {
    for (const key of NUMERIC_KEYS) {
      const value = (initial as unknown as Record<string, string | null>)[key];
      state[key] = key === "activity_expenses" && value != null ? String(value) : num(value);
    }
  }
  return state;
}

export interface FinancialAnalysisFormProps {
  mode: "create" | "edit";
  analysisId?: string;
  initial?: FinancialAnalysis;
  application: CreditApplication;
  backTo: string;
  onSaved: () => void;
}

export function FinancialAnalysisForm({
  mode,
  analysisId,
  initial,
  application,
  backTo,
  onSaved,
}: FinancialAnalysisFormProps) {
  const qc = useQueryClient();
  const [error, setError] = useState<string | null>(null);
  const [details, setDetails] = useState<AnalysisDetails>(() => initialAnalysisDetails(initial, application));
  const [statements, setStatements] = useState<FinancialStatement[]>(() => readStatements(initial?.analysis_details));
  const [statementFiles, setStatementFiles] = useState<Record<string, File>>({});
  const [minimalCashFile, setMinimalCashFile] = useState<File | null>(null);
  const [customFields, setCustomFields] = useState<Record<string, unknown>>((initial as FinancialAnalysis & { custom_fields?: Record<string, unknown> })?.custom_fields || {});
  const detailNumber = (key: string) => (typeof details[key] === "string" ? details[key] : "");
  const detailText = (key: string, label: string) => (
    <label className="field"><span>{label}</span><textarea rows={2}
      value={typeof details[key] === "string" ? details[key] as string : ""}
      onChange={(event) => setDetails((previous) => ({ ...previous, [key]: event.target.value }))}
    /></label>
  );
  const detailTable = (name: string) => <FinancialAnalysisDetails name={name} value={details} onChange={setDetails} />;
  const supplements = (names: string[], required: string[] = []) => <FinancialAnalysisSupplements names={names} value={details} onChange={setDetails} required={required} />;
  const cur = application.currency || "XOF";
  const clientType =
    (initial?.client_type ||
      application.client_type ||
      "INDIVIDUAL") as string;
  const isCorporate = clientType === "CORPORATE";
  const isGroupement = clientType === "PROFESSIONAL";
  const isIndividual = !isCorporate && !isGroupement;

  const [numbers, setNumbers] = useState<NumericState>(() =>
    buildInitialNumeric(initial),
  );
  const [bureau, setBureau] = useState(() => {
    const saved = deriveExternalDebt(initialExternalCredits(initial));
    return { checked: initial?.credit_bureau_checked ?? saved.bureau_checked, date: initial?.credit_bureau_date || saved.bureau_date };
  });
  const [externalCredits, setExternalCredits] = useState<ExternalCredit[]>(() =>
    initialExternalCredits(initial).map((row) => identifiesLoan(row) ? row : { ...row, bureau_checked: "", bureau_date: "" }),
  );
  const [period, setPeriod] = useState(
    initial?.reference_period ||
      (clientType === "CORPORATE" ? "ANNUAL" : "MONTHLY"),
  );
  const [isReference, setIsReference] = useState(
    initial?.is_reference ?? mode === "create",
  );
  const [recommendation, setRecommendation] = useState(
    initial?.recommendation || "",
  );
  const [analysisDate, setAnalysisDate] = useState(
    initial?.analysis_date || "",
  );
  const [comment, setComment] = useState(initial?.comment || "");
  const [cashflowComment, setCashflowComment] = useState(
    initial?.cashflow_comment || "",
  );
  const [incomeCommentOpen, setIncomeCommentOpen] = useState(() => {
    const value = initial?.analysis_details?.household_income_evidence;
    return typeof value === "string" && value.trim() !== "";
  });
  const [strengths, setStrengths] = useState(initial?.strengths || "");
  const [weaknesses, setWeaknesses] = useState(initial?.weaknesses || "");
  const [conditions, setConditions] = useState(
    initial?.recommended_conditions || "",
  );
  const [esStr, setEsStr] = useState<Record<string, string>>(() => {
    const src = initial as unknown as Record<string, string> | undefined;
    const o: Record<string, string> = {};
    for (const k of ES_STR_KEYS) o[k] = src?.[k] ?? "";
    return o;
  });
  const [esBool, setEsBool] = useState<Record<string, boolean>>(() => {
    const src = initial as unknown as Record<string, boolean> | undefined;
    const o: Record<string, boolean> = {};
    for (const k of ES_BOOL_KEYS)
      o[k] = initial ? Boolean(src?.[k]) : (ES_BOOL_DEFAULTS[k] ?? false);
    return o;
  });
  const [analysisStr, setAnalysisStr] = useState<Record<string, string>>(() => {
    const src = initial as unknown as Record<string, string> | undefined;
    const o: Record<string, string> = {};
    for (const k of ANALYSIS_STR_KEYS) {
      o[k] = src?.[k] ?? ANALYSIS_STR_DEFAULTS[k] ?? "";
    }
    return o;
  });
  const [analysisBool, setAnalysisBool] = useState<Record<string, boolean>>(() => {
    const src = initial as unknown as Record<string, boolean> | undefined;
    const o: Record<string, boolean> = {};
    for (const k of ANALYSIS_BOOL_KEYS) o[k] = Boolean(src?.[k]);
    return o;
  });
  const setStr = (k: string) => (v: string) =>
    setEsStr((p) => ({ ...p, [k]: v }));
  const toggle = (k: string) => (v: boolean) =>
    setEsBool((p) => ({ ...p, [k]: v }));
  const setAnalysis = (k: string) => (v: string) =>
    setAnalysisStr((p) => ({ ...p, [k]: v }));
  const toggleAnalysis = (k: string) => (v: boolean) =>
    setAnalysisBool((p) => ({ ...p, [k]: v }));
  const [conclusionFiles, setConclusionFiles] = useState<ConclusionFile[]>([]);
  const dependents = application.dependents_count;

  const dossierProfile = isIndividual ? dossierEarningPath(application) : "";
  const [hasSideActivity, setHasSideActivity] = useState(() => {
    if (dossierProfile) return dossierProfile !== "SALARIE";
    return Boolean((initial as { has_side_activity?: boolean } | undefined)?.has_side_activity);
  });
  const [individualProfile, setIndividualProfile] = useState<IndividualProfile>(
    () => dossierProfile || inferIndividualProfile(initial),
  );
  useEffect(() => {
    if (!dossierProfile) return;
    setIndividualProfile(dossierProfile);
    setHasSideActivity(dossierProfile !== "SALARIE");
  }, [dossierProfile]);
  const configuration = useQuery({
    queryKey: ["credit-configuration", application.id, individualProfile],
    queryFn: async () => (await api.get<EffectiveConfiguration>(`/credit-applications/${application.id}/configuration/`, {
      params: { individual_profile: isIndividual ? individualProfile : "" },
    })).data,
  });
  const calendarKey = JSON.stringify([application.id, analysisId, analysisDate, individualProfile]);
  const liveCalendarKey = useRef(calendarKey);
  liveCalendarKey.current = calendarKey;
  const fillCalendar = useMutation({
    mutationFn: async (key: string) => {
      const response = await api.get<ForecastMonth[]>(`/credit-applications/${application.id}/forecast-calendar/`, {
        params: { analysis_id: analysisId || undefined, analysis_date: analysisDate || undefined,
          individual_profile: isIndividual ? individualProfile : "" },
      });
      return { key, months: response.data };
    },
    onSuccess: ({ key, months }) => {
      if (key !== liveCalendarKey.current) return;
      setDetails((current) => ({
        ...current, cashflow: completeForecastCalendar(Array.isArray(current.cashflow) ? current.cashflow : [], months),
      }));
    },
  });
  const forecastTable = <>
    <button type="button" className="btn btn-secondary" disabled={fillCalendar.isPending}
      onClick={() => fillCalendar.mutate(calendarKey)}>
      {fillCalendar.isPending ? "Chargement de l’échéancier…" : "Compléter les mois et les échéances depuis le dossier"}
    </button>
    {fillCalendar.isError && <p className="form-error" role="alert">L’échéancier est indisponible. Vérifiez les conditions du prêt et la date de l’analyse.</p>}
    {fillCalendar.isSuccess && fillCalendar.data.key === calendarKey && <p className="muted small" role="status">Calendrier complété. Vérifiez les montants déjà saisis et renseignez les flux de chaque mois.</p>}
    {detailTable("cashflow")}
  </>;
  const showSalaryBlock =
    isIndividual &&
    (individualProfile === "SALARIE" || individualProfile === "MIXTE");
  const showActivityBlock =
    isIndividual &&
    (individualProfile === "INDEPENDANT" ||
      individualProfile === "MIXTE" ||
      (individualProfile === "SALARIE" && hasSideActivity));
  const informalActivity = showActivityBlock && application.tax_regime === "INFORMAL";
  const serviceActivity = informalActivity && application.activity_nature === "SERVICE";
  const serviceGoodsOpen = !serviceActivity || details.service_has_goods === "yes";
  const showStabilityBlock = showSalaryBlock;

  useEffect(() => {
    if (application.client_marital_status === "MARRIED") return;
    setNumbers((previous) => (
      previous.spouse_income ? { ...previous, spouse_income: "" } : previous
    ));
  }, [application.client_marital_status]);

  function setProfile(next: IndividualProfile) {
    setIndividualProfile(next);
    if (next === "INDEPENDANT") {
      setNumbers((previous) => ({ ...previous, salary_income: "", salary_deductions: "" }));
    }
    if (next === "INDEPENDANT" || next === "MIXTE") {
      setHasSideActivity(true);
    } else if (next === "SALARIE") {
      // Activité optionnelle : on ne force pas, on conserve le choix utilisateur.
    }
  }

  const [solidarity, setSolidarity] = useState(
    Boolean(
      (initial as { solidarity_commitment?: boolean } | undefined)
        ?.solidarity_commitment,
    ),
  );
  const [activityComment, setActivityComment] = useState(
    (initial as { activity_comment?: string } | undefined)?.activity_comment ||
      "",
  );
  const [groupComment, setGroupComment] = useState(
    (initial as { group_comment?: string } | undefined)?.group_comment || "",
  );

  const groupHasActivity = isGroupement && groupActivityOpen(details, numbers.group_activity_turnover, numbers.group_activity_expenses);
  const enteredAmount = (value: string | undefined) => {
    if (value == null || value.trim() === "") return null;
    const number = Number(value);
    return Number.isFinite(number) ? number : null;
  };
  const contributionParts = [numbers.collective_contributions, numbers.collective_other_income, numbers.collective_operating_expenses].map(enteredAmount);
  const groupContributions = contributionParts.every((item) => item == null) ? null : (contributionParts[0] ?? 0) + (contributionParts[1] ?? 0) - (contributionParts[2] ?? 0);
  const activityParts = [numbers.group_activity_turnover, numbers.group_activity_expenses].map(enteredAmount);
  const groupActivityMargin = !groupHasActivity || activityParts.every((item) => item == null) ? null : (activityParts[0] ?? 0) - (activityParts[1] ?? 0);
  const groupSavings = enteredAmount(numbers.collective_savings);
  const groupRepaymentSource = groupContributions == null && groupActivityMargin == null ? null : (groupContributions ?? 0) + (groupActivityMargin ?? 0);
  const statementBasis = isCorporate || showActivityBlock || isGroupement ? resolveStatementBasis(details as { statement_basis?: unknown; financial_statements?: unknown }) : "RECONSTITUTED";
  const formalDatedActivity = showActivityBlock && !informalActivity && statementBasis !== "STATEMENTS";
  const path = resolveAnalysisPath({
    clientType,
    individualProfile,
    hasSideActivity,
    statementBasis: isCorporate ? statementBasis : "RECONSTITUTED",
  });
  const cycleAllowed = path !== "SALARY";
  const campaignOpen = cycleAllowed && details.campaign_open === "yes";
  const creationOpen = cycleAllowed && details.activity_creation === "yes";
  const campaignAmount = (key: string) => {
    const value = details[key];
    if (typeof value !== "string" && typeof value !== "number") return null;
    if (String(value).trim() === "") return null;
    const number = Number(value);
    return Number.isFinite(number) ? number : null;
  };
  const campaignRevenue = campaignAmount("campaign_revenue");
  const campaignCharges = campaignAmount("campaign_charges");
  const campaignSurplus = campaignRevenue == null && campaignCharges == null ? null : (campaignRevenue ?? 0) - (campaignCharges ?? 0);
  const campaignMonthly = campaignSurplus == null || !application.duration_months ? null : campaignSurplus / application.duration_months;
  const operatingPurpose = application.purpose_type === "WORKING_CAPITAL" || application.purpose_type === "TREASURY" || application.purpose_type === "STOCK";
  const stressNames = [
    ...(cycleAllowed ? ["purchase_stress_pct"] : []),
    ...(cycleAllowed && Number(details.purchase_stress_pct) > 0 ? ["stress_monthly_purchases"] : []),
    ...(cycleAllowed || operatingPurpose ? ["receivable_delay_days"] : []),
    ...(cycleAllowed && Number(details.receivable_delay_days) > 0 ? ["stress_monthly_credit_sales"] : []),
  ];
  const needsStressBase = (creationOpen || campaignOpen || groupHasActivity) &&
    (Number(details.purchase_stress_pct) > 0 || Number(details.receivable_delay_days) > 0);
  const stressInputs = stressNames.length > 0 && <>
    {needsStressBase && <p className="muted small">Pour chiffrer chaque choc demandé, indiquez les achats ou les ventes à crédit du scénario retenu en moyenne par mois. Saisissez zéro si le montant vérifié est nul.</p>}
    {supplements(stressNames, operatingPurpose ? ["receivable_delay_days"] : [])}
  </>;
  const investmentPurpose = application.purpose_type === "EQUIPMENT" || application.purpose_type === "REAL_ESTATE";
  const hasDatedExternalPayment = externalCredits.some((credit) =>
    identifiesLoan(credit) && credit.status !== "CLOSED" && Boolean(credit.next_payment_date),
  );
  const showForecastPlan = path !== "SALARY" || investmentPurpose || hasDatedExternalPayment ||
    ["IN_FINE", "BULLET"].includes(application.repayment_mechanism) || Array.isArray(details.cashflow) && details.cashflow.length > 0;
  const salesWindowStart = detailNumber("analysis_period_start");
  const salesWindowEnd = detailNumber("analysis_period_end");
  const datedSalesOpen = salesPeriodReading(
    readSalesPeriodRows(details.sales_periods),
    detailNumber("analysis_period_mode") || detailNumber("sales_period_mode"),
    salesWindowStart && salesWindowEnd && salesWindowEnd >= salesWindowStart
      ? { start: salesWindowStart, end: salesWindowEnd }
      : undefined,
  ).monthly != null;
  const minimalCashVisible = statementBasis !== "STATEMENTS" && (isCorporate || showActivityBlock || groupHasActivity) && !datedSalesOpen;
  const minimalCashOpen = minimalCashVisible && details.minimal_cash_open === "yes";
  const cashNumber = (key: string) => {
    const value = details[key];
    if (typeof value !== "string" && typeof value !== "number") return null;
    if (String(value).trim() === "") return null;
    const number = Number(value);
    return Number.isFinite(number) ? number : null;
  };
  const minimalOpening = cashNumber("minimal_cash_opening");
  const minimalInflows = cashNumber("minimal_cash_inflows");
  const minimalOutflows = cashNumber("minimal_cash_outflows");
  const minimalClosing = cashNumber("minimal_cash_closing");
  const minimalSurplus = minimalInflows == null && minimalOutflows == null ? null : (minimalInflows ?? 0) - (minimalOutflows ?? 0);
  const minimalTheoretical = minimalOpening == null && minimalInflows == null && minimalOutflows == null ? null : (minimalOpening ?? 0) + (minimalInflows ?? 0) - (minimalOutflows ?? 0);
  const minimalGap = minimalTheoretical == null || minimalClosing == null ? null : minimalClosing - minimalTheoretical;

  const navSections = useMemo(
    () =>
      [
        { id: "fa-params", icon: Gauge, label: "Contexte", show: true },
        { id: "fa-quality", icon: Shield, label: "Fiabilité des données", show: true },
        { id: "fa-debt", icon: Landmark, label: "Endettement", show: true },
        { id: "fa-income", icon: Wallet, label: "Revenus du ménage", show: isIndividual },
        { id: "fa-stock-margin", icon: Store, label: serviceActivity ? "Achats et stock" : "Stock et marge", show: informalActivity },
        { id: "fa-purchases", icon: ReceiptText, label: "Fournisseurs", show: informalActivity && serviceGoodsOpen },
        { id: "fa-sales-calc", icon: Wallet, label: "Ventes", show: informalActivity },
        { id: "fa-operating", icon: ReceiptText, label: "Charges d'exploitation", show: informalActivity },
        { id: "fa-family", icon: Users, label: "Charges familiales", show: informalActivity },
        { id: "fa-simplified-result", icon: Calculator, label: "Résultat et capacité", show: informalActivity },
        { id: "fa-forecast", icon: Wallet, label: "Trésorerie prévisionnelle", show: informalActivity },
        { id: "fa-cash-check", icon: Wallet, label: "Trésorerie depuis l'achat", show: informalActivity && serviceGoodsOpen },
        { id: "fa-prior-year", icon: Gauge, label: "Comparatif N / N-1", show: informalActivity },
        { id: "fa-patrimony", icon: Landmark, label: "Bilan et patrimoine", show: informalActivity },
        { id: "fa-committee", icon: Calculator, label: "Indicateurs du comité", show: informalActivity },
        { id: "fa-stability", icon: Landmark, label: "Stabilité salariale", show: showStabilityBlock },
        { id: "fa-group", icon: Users, label: "Groupement", show: isGroupement },
        { id: "fa-business", icon: Store, label: "Stock et ventes", show: isCorporate || (groupHasActivity && statementBasis !== "STATEMENTS") },
        { id: "fa-statements", icon: FileText, label: "États financiers", show: isCorporate || showActivityBlock || (groupHasActivity && statementBasis === "STATEMENTS") },
        {
          id: "fa-activity",
          icon: Store,
          label:
            individualProfile === "INDEPENDANT"
              ? "Activité"
              : "Activité génératrice de revenus",
          show: isIndividual && !informalActivity && (showActivityBlock || individualProfile === "SALARIE"),
        },
        { id: "fa-exploitation", icon: ReceiptText, label: "Charges et résultat", show: isCorporate },
        { id: "fa-charges", icon: ReceiptText, label: "Charges du ménage", show: isIndividual && !informalActivity },
        { id: "fa-cycle", icon: Briefcase, label: "Campagne et création", show: isCorporate || isGroupement || showActivityBlock },
        { id: "fa-treasury", icon: Wallet, label: "Capacité et retenue", show: !informalActivity },
        { id: "fa-balance", icon: Building2, label: "Bilan reconstitué", show: isCorporate },
        { id: "fa-minimal", icon: UploadCloud, label: "Trésorerie minimale", show: minimalCashVisible },
        { id: "fa-trend", icon: Gauge, label: "Caisse et tendance N-1", show: (isCorporate || showActivityBlock) && !informalActivity },
        { id: "fa-collateral", icon: Shield, label: "Garanties et références", show: true },
        { id: "fa-sector", icon: Factory, label: "Analyse sectorielle", show: isCorporate || isGroupement || showActivityBlock },
        { id: "fa-es", icon: Leaf, label: "Analyse E&S", show: isCorporate || isGroupement || showActivityBlock },
        { id: "fa-custom", icon: FileText, label: "Informations complémentaires", show: !!configuration.data?.forms?.analysis_fields.length },
        { id: "fa-conclusion", icon: Calculator, label: "Conclusion", show: true },
      ].filter((s) => sectionAllowed(s.id, path, configuration.data?.protected_analysis_sections) && (s.show || configuration.data?.protected_analysis_sections?.includes(s.id)) && configuration.data?.forms?.analysis_sections.find((item) => item.id === s.id)?.visible !== false)
       .sort((left, right) => {
         const sections = configuration.data?.forms?.analysis_sections || [];
         return analysisSectionOrder(left.id, sections) - analysisSectionOrder(right.id, sections);
       }),
    [
      isCorporate,
      isIndividual,
      isGroupement,
      individualProfile,
      showActivityBlock,
      informalActivity,
      serviceActivity,
      serviceGoodsOpen,
      showStabilityBlock,
      groupHasActivity,
      statementBasis,
      path,
      minimalCashVisible,
      configuration.data,
    ],
  );

  const [activeSection, setActiveSection] = useState("fa-params");

  useEffect(() => {
    const els = Array.from(
      document.querySelectorAll<HTMLElement>(".form-section"),
    );
    if (els.length === 0) return;
    const observer = new IntersectionObserver(
      (entries) => {
        const visible = entries
          .filter((e) => e.isIntersecting)
          .sort((a, b) => b.intersectionRatio - a.intersectionRatio);
        if (visible[0]) setActiveSection(visible[0].target.id);
      },
      { rootMargin: "-15% 0px -70% 0px", threshold: [0, 0.25, 0.5, 1] },
    );
    els.forEach((el) => observer.observe(el));
    return () => observer.disconnect();
  }, [navSections.length]);

  function scrollToSection(id: string) {
    document
      .getElementById(id)
      ?.scrollIntoView({ behavior: "smooth", block: "start" });
  }

  const set = (key: NumericKey) => (value: string) =>
    setNumbers((prev) => ({ ...prev, [key]: value }));
  const analysisPeriodMode = detailNumber("analysis_period_mode");
  const analysisStart = detailNumber("analysis_period_start");
  const analysisEnd = detailNumber("analysis_period_end");
  const analysisWindow = analysisStart && analysisEnd && analysisEnd >= analysisStart
    ? { start: analysisStart, end: analysisEnd }
    : undefined;
  const periodNote = analysisWindow ? `Période d'analyse : ${formatDate(analysisStart)} – ${formatDate(analysisEnd)}` : undefined;
  const purchaseRows = readPurchaseRows(details);
  const purchaseStart = analysisWindow ? analysisStart : (typeof details.purchase_period_start === "string" ? details.purchase_period_start : "");
  const purchaseEnd = analysisWindow ? analysisEnd : (typeof details.purchase_period_end === "string" ? details.purchase_period_end : "");
  const purchaseReading = purchaseHistoryReading(purchaseRows, purchaseStart, purchaseEnd, analysisPeriodMode);
  const purchaseStored = analysisWindow ? purchaseReading.monthly : purchaseReading.periodTotal;
  function writePurchaseHistory(rows: Record<string, string>[], start: string, end: string) {
    const reading = purchaseHistoryReading(rows, start, end, analysisPeriodMode);
    setDetails((current) => ({
      ...current,
      purchase_history: rows,
      purchase_period_start: start,
      purchase_period_end: end,
      last_purchase_date: reading.latestDate,
      last_purchase_amount: reading.latestAmount,
    }));
    const stored = analysisWindow ? reading.monthly : reading.periodTotal;
    if (stored != null) {
      set("activity_purchases")(stored);
      const detailed = activityExpensesFromOperating(operatingChargesExcludingPurchases(details), stored);
      if (detailed != null) set("activity_expenses")(detailed);
    }
  }
  const salesPeriodMode = analysisPeriodMode || detailNumber("sales_period_mode");
  const salesPeriodRows = readSalesPeriodRows(details.sales_periods);
  const salesPeriods = salesPeriodReading(salesPeriodRows, salesPeriodMode, analysisWindow);
  const collectionPeriodMode = analysisPeriodMode || detailNumber("collection_period_mode");
  function applyAnalysisWindow(start: string, end: string, mode: string) {
    setPeriod("MONTHLY");
    const window = start && end && end >= start ? { start, end } : undefined;
    setDetails((current) => ({
      ...current,
      analysis_period_start: start,
      analysis_period_end: end,
      analysis_period_mode: mode,
      sales_period_mode: mode,
      collection_period_mode: mode,
      ...(window ? { purchase_period_start: start, purchase_period_end: end } : {}),
    }));
    const sales = salesPeriodReading(readSalesPeriodRows(details.sales_periods), mode, window);
    if (sales.monthly != null) set("activity_turnover")(sales.monthly);
    if (!serviceGoodsOpen) return;
    const purchases = purchaseHistoryReading(purchaseRows, window ? start : purchaseStart, window ? end : purchaseEnd, mode);
    const stored = window ? purchases.monthly : purchases.periodTotal;
    if (stored != null) {
      set("activity_purchases")(stored);
      const detailed = activityExpensesFromOperating(operatingChargesExcludingPurchases(details), stored);
      if (detailed != null) set("activity_expenses")(detailed);
    }
  }
  function setServiceGoods(checked: boolean) {
    setDetails((current) => ({ ...current, service_has_goods: checked ? "yes" : "" }));
    if (checked) {
      const stored = analysisWindow ? purchaseReading.monthly : purchaseReading.periodTotal;
      if (stored != null) {
        set("activity_purchases")(stored);
        const detailed = activityExpensesFromOperating(operatingChargesExcludingPurchases(details), stored);
        if (detailed != null) set("activity_expenses")(detailed);
      }
      const total = stockInventoryTotal(readProductRows(details));
      if (total != null) set("activity_stock_value")(total.toFixed(2));
      return;
    }
    const cleared = activityExpensesFromOperating(operatingChargesExcludingPurchases(details), "0");
    const purchases = Number(numbers.activity_purchases || 0);
    const expenses = Number(numbers.activity_expenses || 0);
    set("activity_purchases")("0");
    if (cleared != null) set("activity_expenses")(cleared);
    else if (purchases) set("activity_expenses")(Math.max(0, expenses - purchases).toFixed(2));
  }
  const countedPurchaseInput = serviceGoodsOpen ? numbers.activity_purchases : "0";
  const collectionPeriodRows = readSalesPeriodRows(details.collection_periods);
  function writeSalesPeriods(rows: Record<string, string>[], mode: string) {
    const reading = salesPeriodReading(rows, mode, analysisWindow);
    setDetails((current) => ({ ...current, sales_periods: rows, sales_period_mode: mode }));
    if (reading.monthly != null) set("activity_turnover")(reading.monthly);
    else if (informalActivity) set("activity_turnover")("");
  }
  function writeCollectionPeriods(rows: Record<string, string>[], mode: string) {
    setDetails((current) => ({ ...current, collection_periods: rows, collection_period_mode: mode }));
  }
  const val = (key: NumericKey) => Number(numbers[key] || 0);

  // Récapitulatif calculé en direct (le backend recalcule à l'enregistrement).
  const recap = useMemo(() => {
    // Entreprise
    const advances = isCorporate && statementBasis === "STATEMENTS"
      ? Math.max(0, Number(referenceStatement(statements)?.balance.customer_advances || 0)) : 0;
    const gross = val("turnover") - val("cogs");
    const opex =
      val("op_rent") + val("op_salaries") + val("op_utilities") +
      val("op_transport") + val("op_telecom") + val("op_taxes") +
      val("op_maintenance") + val("op_other");
    const ebe = gross + val("other_operating_income") - opex;
    const extra = (key: string) => Number(details[key] || 0);
    const net = ebe - val("depreciation") - val("financial_charges") - extra("income_tax_expense")
      - extra("provision_expense") + extra("provision_reversal") + extra("exceptional_income") - extra("exceptional_expense");
    const cashFlow = net + val("depreciation") + extra("provision_expense") - extra("provision_reversal");
    const detailedCash = val("cash_in_hand") + val("bank_balance");
    const detailedFixedAssets =
      val("land_building_value") + val("equipment_value") +
      val("vehicle_value") + val("other_fixed_assets");
    const assets =
      val("stock_value") + val("receivables") +
      (details.cash_detail_mode === "DETAIL" ? detailedCash : details.cash_detail_mode === "LEGACY" ? val("cash_available") : detailedCash || val("cash_available")) + val("other_current_assets") +
      (details.fixed_assets_detail_mode === "DETAIL" ? detailedFixedAssets : details.fixed_assets_detail_mode === "LEGACY" ? val("fixed_assets") : detailedFixedAssets || val("fixed_assets"));
    const debts =
      val("supplier_debt") + val("ongoing_credit_balance") +
      val("short_term_debt") + val("tax_social_debt") +
      val("other_current_debt") +
      val("shareholder_debt");
    // Particulier
    const activityCounted =
      individualProfile === "INDEPENDANT" || individualProfile === "MIXTE" || hasSideActivity;
    const outsideActivity = activityCounted ? 0 : val("other_activity_income");
    const householdIncome =
      val("salary_income") + val("spouse_income") + val("rental_income") +
      outsideActivity + val("other_income") +
      val("variable_income") + val("pension_income") +
      completeLineTotal(readMoneyLines(details, "extra_income"));
    const serviceWithoutGoods = informalActivity && application.activity_nature === "SERVICE" && details.service_has_goods !== "yes";
    const operatingOnly = operatingChargesExcludingPurchases(details);
    const countedPurchases = serviceWithoutGoods ? 0 : val("activity_purchases");
    const countedExpenses = serviceWithoutGoods
      ? (operatingOnly != null ? operatingOnly : Math.max(0, val("activity_expenses") - val("activity_purchases")))
      : val("activity_expenses");
    const expensesKnown = numbers.activity_expenses.trim() !== "" || operatingOnly != null;
    const activityPeriodNet = expensesKnown ? val("activity_turnover") - countedExpenses : 0;
    let income = householdIncome;
    if (
      individualProfile === "INDEPENDANT" ||
      individualProfile === "MIXTE" ||
      hasSideActivity
    ) {
      income += activityPeriodNet;
    }
    const charges =
      val("rent_expense") + val("food_expense") + val("utilities_expense") +
      val("transport_expense") + val("education_expense") +
      val("health_expense") +
      val("tontine_expense") + val("social_contributions") +
      val("family_support_expense") + val("other_monthly_obligations") +
      completeLineTotal(readMoneyLines(details, "extra_charges"));
    income += completeActivityNet(readActivityLines(details));
    const monthlyFactor = period === "ANNUAL" ? 1 / 12 : period === "QUARTERLY" ? 1 / 3 : 1;
    const paymentAmounts = externalCredits.filter((row) => identifiesLoan(row) && row.status !== "CLOSED").map(externalMonthlyService);
    const existingInstallments = paymentAmounts.some((item) => item == null)
      ? null
      : paymentAmounts.reduce<number>((total, item) => total + (item ?? 0), 0);
    const typedWeight = numbers.informal_income_weight.trim();
    const thresholdWeight = Number(configuration.data?.thresholds?.informal_income_weight);
    const weight = typedWeight !== "" && Number.isFinite(Number(typedWeight))
      ? Number(typedWeight)
      : Number.isFinite(thresholdWeight) ? thresholdWeight : 70;
    const activityFormal = dossierProfile
      ? Boolean(application.tax_regime && application.tax_regime !== "INFORMAL")
      : analysisBool.activity_is_formal;
    const stableMonthly = (val("salary_income") + val("spouse_income") + val("rental_income") + val("pension_income")) * monthlyFactor;
    const informalMonthly = (
      val("variable_income") + val("other_income") + outsideActivity
      + completeLineTotal(readMoneyLines(details, "extra_income"))
    ) * monthlyFactor;
    let retained = stableMonthly + informalMonthly * weight / 100;
    const activityNet = activityCounted ? activityPeriodNet * monthlyFactor : 0;
    const activityHaircut = activityCounted && !activityFormal && activityNet > 0;
    const mainActivityRetained = activityCounted ? (activityHaircut ? activityNet * weight / 100 : activityNet) : 0;
    if (activityCounted) retained += mainActivityRetained;
    const otherActivities = readActivityLines(details);
    const otherActivityNet = completeActivityNet(otherActivities) * monthlyFactor;
    const otherActivityRetained = completeActivityNet(otherActivities, weight) * monthlyFactor;
    const otherHaircut = otherActivityRetained < otherActivityNet;
    const householdInformalRetained = informalMonthly * weight / 100;
    const hasOtherActivity = readActivityLines(details).some((row) => row.label.trim() !== "" && (row.turnover.trim() !== "" || row.expenses.trim() !== ""));
    retained += otherActivityRetained;
    const activityMonthlyTurnover = val("activity_turnover") * monthlyFactor;
    const activityMonthlyPurchases = countedPurchases * monthlyFactor;
    const activityMonthlyExpenses = countedExpenses * monthlyFactor;
    const activityMonthlyNet = activityPeriodNet * monthlyFactor;
    const activityMargin = expensesKnown && activityMonthlyTurnover !== 0 ? (activityMonthlyNet / activityMonthlyTurnover) * 100 : null;
    const campaignReplacesActivity = campaignOpen && campaignMonthly != null;
    if (campaignReplacesActivity) {
      retained = retained - mainActivityRetained + (campaignMonthly ?? 0);
    }
    const declaredMonthly = income * monthlyFactor;
    const retainedDiffers = Math.abs(declaredMonthly - retained) > 0.5;
    const incomeBeforeCharges = retainedDiffers ? retained : declaredMonthly;
    const disposable = existingInstallments == null ? null : incomeBeforeCharges - charges * monthlyFactor - existingInstallments;
    return {
      gross, opex, ebe, net, cashFlow,
      equity: assets - debts,
       bfr:
         val("stock_value") + val("receivables") + val("other_current_assets") -
         val("supplier_debt") - val("tax_social_debt") - val("other_current_debt") - advances,
      income,
      householdIncome,
      householdMonthly: householdIncome * monthlyFactor,
      chargesExcludingPurchases: activityMonthlyExpenses - activityMonthlyPurchases,
      stableMonthly,
      informalMonthly,
      activityCounted,
      activityInformal: activityCounted && !activityFormal,
      activityMonthlyTurnover,
      activityMonthlyPurchases,
      activityMonthlyExpenses,
      activityMonthlyNet: expensesKnown ? activityMonthlyNet : null,
      expensesKnown,
      activityPeriodNet,
      activityMargin,
      weight,
      mainActivityRetained,
      otherActivityRetained,
      activityHaircut: activityHaircut && !campaignReplacesActivity,
      otherHaircut,
      householdInformalRetained,
      householdHaircut: informalMonthly > 0 && weight !== 100,
      hasOtherActivity,
      existingInstallments,
      incomeBeforeCharges,
      otherActivityMonthly: otherActivityNet,
      familyMonthly: charges * monthlyFactor,
      retained: retainedDiffers ? retained : null,
      charges,
      disposable,
      perCapita:
        disposable !== null && dependents !== null && dependents !== undefined
          ? disposable / (dependents + 1)
          : null,
      surplus: (() => {
        const inflow = enteredAmount(numbers.projected_monthly_inflows);
        const outflow = enteredAmount(numbers.projected_monthly_outflows);
        if (inflow == null && outflow == null) return null;
        return (inflow ?? 0) - (outflow ?? 0);
      })(),
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [numbers, isCorporate, statementBasis, statements, dependents, individualProfile, hasSideActivity, period, details, externalCredits, configuration.data, analysisBool.activity_is_formal, dossierProfile, application.tax_regime, application.activity_nature, informalActivity, campaignOpen, campaignMonthly]);
  const inventoryStock = informalActivity && serviceGoodsOpen ? stockInventoryTotal(readProductRows(details)) : null;
  useEffect(() => {
    if (inventoryStock == null) return;
    const text = inventoryStock.toFixed(2);
    setNumbers((prev) => prev.activity_stock_value === text ? prev : { ...prev, activity_stock_value: text });
  }, [inventoryStock]);
  const datedTurnover = informalActivity ? (salesPeriods.monthly ?? "") : null;
  useEffect(() => {
    if (datedTurnover == null) return;
    setNumbers((prev) => prev.activity_turnover === datedTurnover ? prev : { ...prev, activity_turnover: datedTurnover });
  }, [datedTurnover]);
  const planTotals = planMonthlyTotals(details);
  const historyPrev = lastHistoryPeriod(details);
  const planKey = planTotals ? `${planTotals.inflows}|${planTotals.outflows}` : "";
  const historyKey = historyPrev ? `${historyPrev.turnover ?? ""}|${historyPrev.result ?? ""}` : "";
  useEffect(() => {
    setNumbers((prev) => {
      const updates: Partial<NumericState> = {};
      if (planTotals) {
        if (prev.projected_monthly_inflows !== planTotals.inflows) updates.projected_monthly_inflows = planTotals.inflows;
        if (prev.projected_monthly_outflows !== planTotals.outflows) updates.projected_monthly_outflows = planTotals.outflows;
      }
      if (historyPrev?.turnover != null && prev.turnover_prev !== historyPrev.turnover) updates.turnover_prev = historyPrev.turnover;
      if (historyPrev?.result != null && prev.net_result_prev !== historyPrev.result) updates.net_result_prev = historyPrev.result;
      return Object.keys(updates).length ? { ...prev, ...updates } : prev;
    });
  }, [planKey, historyKey]);
  const recordedInstallment = initial?.new_installment != null && String(initial.new_installment).trim() !== "" && Number.isFinite(Number(initial.new_installment))
    ? Number(initial.new_installment)
    : null;
  const existingMonthly = recap.existingInstallments;
  const incomeBase = creationOpen ? recap.surplus : recap.incomeBeforeCharges;
  const availableBeforeLoan = incomeBase == null || existingMonthly == null ? null : incomeBase - recap.familyMonthly - existingMonthly;
  const monthlyInstallment = presentAmount(initial?.metrics?.installment);
  const debtService = monthlyInstallment == null || existingMonthly == null ? null : monthlyInstallment + existingMonthly;
  const liveDebtRatio = incomeBase != null && incomeBase > 0 && debtService != null ? Math.round(debtService / incomeBase * 10000) / 100 : null;

  const mutation = useMutation({
    mutationFn: async ({ derived, draft }: { derived: DerivedExternalDebt; draft: boolean }) => {
      const fd = new FormData();
      const applied = path === "STATEMENTS" ? referenceFieldOverrides(statements) : { numbers: {}, details: {} };
      const rest = { ...details } as AnalysisDetails & { financial_statements?: unknown; statement_basis?: string };
      delete rest.financial_statements;
      if (!showForecastPlan) delete rest.cashflow;
      if (isCorporate || showActivityBlock || isGroupement) rest.statement_basis = statementBasis;
      else delete rest.statement_basis;
      fd.append("analysis_details", JSON.stringify({
        ...rest,
        ...applied.details,
        external_credits: derived.rows,
        financial_statements: statements,
      }));
      fd.append("custom_fields", JSON.stringify(customFields));
      if (mode === "create") fd.append("application", application.id);
      for (const key of NUMERIC_KEYS) {
        const v = (applied.numbers[key] ?? numbers[key]).trim();
        const nullable = ["employment_seniority_months", "informal_income_weight", "max_days_late", "prior_repayment_rate", "prior_max_delay_days", "jobs_created", "jobs_maintained", "jobs_women", "jobs_youth", "workforce_count", "members_count", "active_contributing_members", "bank_statement_months", "activity_business_age_months", "activity_sales_days", "group_age_months", "members_with_arrears"].includes(key);
        fd.append(key, v || (nullable || key === "activity_expenses" ? "" : "0"));
      }
      if (path === "SALARY" && !showForecastPlan) {
        const factor = period === "ANNUAL" ? 1 / 12 : period === "QUARTERLY" ? 1 / 3 : 1;
        fd.set("projected_monthly_inflows", (recap.income * factor).toFixed(2));
        fd.set("projected_monthly_outflows", (recap.charges * factor).toFixed(2));
      }
      if (showActivityBlock) fd.set("other_activity_income", "0");
      fd.set("existing_debt_initial_amount", derived.initial_amount);
      fd.set("existing_debt_monthly", derived.monthly);
      fd.set("active_loans_count", derived.count);
      fd.set("max_days_late", derived.max_days_late);
      fd.append("reference_period", period);
      fd.append("is_reference", String(isReference));
      fd.append("existing_debt_institution", derived.institution);
      fd.append("cashflow_comment", cashflowComment);
      fd.append("credit_bureau_checked", String(derived.bureau_checked));
      fd.append("credit_bureau_date", derived.bureau_date);
      fd.append("has_payment_incidents", String(derived.incidents));
      fd.append("incidents_comment", derived.comment);
      fd.append("has_side_activity", String(
        individualProfile === "INDEPENDANT" ||
          individualProfile === "MIXTE" ||
          hasSideActivity,
      ));
      if (isIndividual) {
        fd.append("individual_profile", individualProfile);
      }
      fd.append("activity_comment", activityComment);
      fd.append("solidarity_commitment", String(solidarity));
      fd.append("group_comment", groupComment);
      fd.append("strengths", strengths);
      fd.append("weaknesses", weaknesses);
      fd.append("recommended_conditions", conditions);
      for (const k of ES_STR_KEYS) {
        const v = (esStr[k] ?? "").trim();
        fd.append(k, v);
      }
      for (const k of ES_BOOL_KEYS) fd.append(k, String(esBool[k]));
      for (const k of ANALYSIS_STR_KEYS) {
        const v = (analysisStr[k] ?? "").trim();
        fd.append(k, v);
      }
      for (const k of ANALYSIS_BOOL_KEYS) {
        fd.append(k, String(analysisBool[k]));
      }
      if (dossierProfile) {
        fd.set("individual_profile", dossierProfile);
        fd.set("has_side_activity", String(dossierProfile !== "SALARIE"));
        fd.set("employer_name", application.employer_name || "");
        fd.set("employer_sector", application.employer_sector || "");
        fd.set("employment_seniority_months", application.job_seniority_months == null ? "" : String(application.job_seniority_months));
        fd.set("salary_paid_through_bank", String(Boolean(application.salary_domiciliation)));
        if (application.contract_type) fd.set("employment_type", contractToEmployment(application.contract_type));
        if (dossierProfile !== "SALARIE") {
          fd.set("activity_name", application.activity_name || "");
          if (application.tax_regime) fd.set("activity_is_formal", String(application.tax_regime !== "INFORMAL"));
          const age = monthsSince(application.activity_start_date);
          if (age != null) fd.set("activity_business_age_months", String(age));
        }
      }
      fd.append("is_draft", draft ? "true" : "false");
      fd.append("recommendation", recommendation);
      fd.append("analysis_date", analysisDate);
      fd.append("comment", comment);
      for (const row of conclusionFiles) {
        const label = row.label.trim();
        if (!label || !row.file) continue;
        fd.append("document_labels", label);
        fd.append("documents", row.file);
      }
      for (const [key, file] of Object.entries(statementFiles)) {
        const separator = key.indexOf(":");
        fd.append(`statement_file__${key.slice(0, separator)}__${key.slice(separator + 1)}`, file);
      }
      if (minimalCashOpen && minimalCashFile) fd.append("minimal_cash_file", minimalCashFile);
      if (mode === "edit" && analysisId) {
        return (await api.patch(`/financial-analyses/${analysisId}/`, fd)).data;
      }
      return (await api.post("/financial-analyses/", fd)).data;
    },
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["financial-analysis"] });
      qc.invalidateQueries({ queryKey: ["credit-application"] });
      qc.invalidateQueries({ queryKey: ["credit-readiness"] });
      qc.invalidateQueries({ queryKey: ["credit-configuration"] });
      onSaved();
    },
    onError: (e: unknown) => {
      const resp = (e as { response?: { status?: number; data?: unknown } })
        ?.response;
      const data = resp?.data;
      const errors =
        data && typeof data === "object" && "errors" in data
          ? (data as { errors: unknown }).errors
          : data;
      if (errors && typeof errors === "object" && !Array.isArray(errors)) {
        setError(flattenErrors(errors as Record<string, unknown>).join(" · "));
        return;
      }
      const status = resp?.status;
      if (status === 413)
        setError("Les documents joints sont trop volumineux.");
      else if (status && status >= 500)
        setError("Erreur serveur lors de l'enregistrement.");
      else if (!resp)
        setError("Connexion au serveur impossible. Vérifiez votre réseau.");
      else setError("Enregistrement impossible. Vérifiez les champs.");
    },
  });

  function submit(e: { preventDefault: () => void }, draft = false) {
    e.preventDefault();
    const derived = deriveExternalDebt(externalCredits, bureau);
    if (derived.error) {
      setError(derived.error);
      scrollToSection("fa-debt");
      return;
    }
    const statementIssue = path === "STATEMENTS" || (showActivityBlock && statementBasis === "STATEMENTS") || (groupHasActivity && statementBasis === "STATEMENTS") ? statementError(statements) : null;
    if (statementIssue) {
      setError(statementIssue);
      scrollToSection("fa-statements");
      return;
    }
    const fileIssue = conclusionFileError(conclusionFiles);
    if (fileIssue) {
      setError(fileIssue);
      scrollToSection("fa-conclusion");
      return;
    }
    setError(null);
    mutation.mutate({ derived, draft });
  }

  function updateExternalCredit(index: number, patch: Partial<ExternalCredit>) {
    setExternalCredits((rows) => rows.map((row, rowIndex) => rowIndex === index ? { ...row, ...patch } : row));
  }

  return (
    <AnalysisLayoutContext.Provider value={configuration.data?.forms?.analysis_sections || []}>
    <AnalysisPathContext.Provider value={path}>
    <ProtectedAnalysisSections.Provider value={configuration.data?.protected_analysis_sections || []}>
    <form className="credit-form" onSubmit={submit}>
      <aside className="credit-form-nav">
        <div className="credit-form-nav-inner">
          <p className="credit-form-nav-title">Sections</p>
          {navSections.map((s) => (
            <button
              key={s.id}
              type="button"
              className={`credit-nav-item${activeSection === s.id ? " active" : ""}`}
              onClick={() => scrollToSection(s.id)}
            >
              <s.icon size={15} />
              <span>{s.label}</span>
            </button>
          ))}
        </div>
      </aside>

      <AnalysisContent>
        <FormSection
          id="fa-params"
          icon={Gauge}
          title="Contexte de l'analyse"
          description="Période de référence et date de l'analyse."
        >
          <div className={`profile-banner ${isCorporate ? "corp" : "indiv"}`}>
            {isCorporate ? (
              <Store size={16} />
            ) : isGroupement ? (
              <Users size={16} />
            ) : (
              <Briefcase size={16} />
            )}
            <span>
              Profil :{" "}
              <strong>
                {isCorporate
                  ? "Personne morale"
                  : isGroupement
                    ? "Groupement"
                    : "Personne physique"}
              </strong>
              {application.client_display
                ? ` — ${application.client_display}`
                : ""}
            </span>
          </div>
          <p className="profile-banner">Parcours retenu : <strong>{pathLabel(path)}</strong>. Les autres rubriques restent enregistrées et n'alimentent pas les ratios.</p>
          {isCorporate && (
            <Checkbox
              label="Le client dispose d'états financiers établis"
              checked={statementBasis === "STATEMENTS"}
              onChange={(checked) => setDetails((current) => ({ ...current, statement_basis: checked ? "STATEMENTS" : "RECONSTITUTED" }))}
            />
          )}
          {isIndividual && !dossierProfile && individualProfile === "SALARIE" && (
            <Checkbox
              label="Exerce aussi une activité génératrice de revenus"
              checked={hasSideActivity}
              onChange={setHasSideActivity}
            />
          )}
          {isIndividual && dossierProfile && (
            <p className="muted small">Parcours fixé sur le dossier : <strong>{INDIVIDUAL_PROFILES.find((item) => item.value === dossierProfile)?.label}</strong>. Employeur, ancienneté et domiciliation s'y lisent.</p>
          )}
          {isIndividual && !dossierProfile && (
            <Select
              label="Situation professionnelle"
              value={individualProfile}
              onChange={(v) => {
                if (
                  v === "SALARIE" ||
                  v === "INDEPENDANT" ||
                  v === "MIXTE"
                ) {
                  setProfile(v);
                }
              }}
              options={INDIVIDUAL_PROFILES}
            />
          )}
          {informalActivity || formalDatedActivity ? (
            <div className="form-grid two-col">
              <label className="field">
                <span>Début de l&apos;analyse</span>
                <input type="date" value={analysisStart} onChange={(event) => applyAnalysisWindow(event.target.value, analysisEnd, analysisPeriodMode)} />
              </label>
              <label className="field">
                <span>Fin de l&apos;analyse</span>
                <input type="date" value={analysisEnd} onChange={(event) => applyAnalysisWindow(analysisStart, event.target.value, analysisPeriodMode)} />
              </label>
              <Select label="Découpage" value={analysisPeriodMode} onChange={(value) => applyAnalysisWindow(analysisStart, analysisEnd, value)} options={ANALYSIS_GRAINS} />
              <Money label="Date de l'analyse" type="date" value={analysisDate} onChange={setAnalysisDate} />
            </div>
          ) : (
            <div className="form-grid two-col">
              <Select
                label="Période de référence"
                value={period}
                onChange={setPeriod}
                options={PERIODS}
              />
              <Money label="Date de l'analyse" type="date" value={analysisDate} onChange={setAnalysisDate} />
            </div>
          )}
          {isCorporate && (
            <>
              <p className="subsection-label">Mouvements créditeurs du compte dans l&apos;institution</p>
              <div className="finance-recap">
                <RecapItem label="Numéro de compte" value={application.client_account_number?.trim() || "—"} />
              </div>
              <InstitutionFlows
                rows={readInstitutionFlows(details)}
                currency={cur}
                onChange={(rows) => setDetails((current) => ({ ...current, institution_credit_flows: rows }))}
              />
            </>
          )}
          <Checkbox
            label="Analyse de référence du dossier (score, risque, comité)"
            checked={isReference}
            onChange={setIsReference}
          />
          {!informalActivity && !formalDatedActivity && (
            <p className="muted small" style={{ marginBottom: 0 }}>
              {path === "STATEMENTS"
                ? `La mensualisation suit les dates de l’exercice retenu. Si sa durée est inconnue, elle utilise la période du dossier (${FINANCE_LABELS.reference_period[period]}).`
                : `Les revenus et charges d’exploitation sont saisis sur la période (${FINANCE_LABELS.reference_period[period]}). La période par défaut est ${isCorporate ? "annuelle pour une personne morale" : isGroupement ? "mensuelle pour un groupement" : "mensuelle pour une personne physique"}.`}
              {" "}Les bilans et patrimoines sont des soldes à la date d&apos;arrêté. Les mensualités de dettes et prévisions de trésorerie restent mensuelles.
            </p>
          )}
          {detailText("analysis_context_comment", "Autres détails")}
        </FormSection>

        <FormSection
          id="fa-quality"
          icon={Shield}
          title="Fiabilité des informations et contre-analyse"
          description="Source des données, pièces consultées et écarts entre déclaratif, documents et visite."
        >
          <p className="muted small">{repaymentEvidencePrompt(application.product_code, application.purpose_type)}</p>
          {path === "MIXED" && <p className="muted small">Identifiez les prélèvements du ménage sur l’activité et rapprochez les virements internes pour compter chaque revenu une seule fois.</p>}
          {serviceActivity && <p className="muted small">Documentez les jours facturables, le prix moyen, la part du principal client et les encaissements observés.</p>}
          {showStabilityBlock && application.contract_type === "CDD" && application.contract_end_date && application.last_due_date &&
            application.contract_end_date < application.last_due_date && <p className="form-error" role="note">Le contrat de travail prend fin le {formatDate(application.contract_end_date)}, avant la dernière échéance du {formatDate(application.last_due_date)}. Documentez la source de remboursement pour la période restante.</p>}
          {detailTable("repayment_evidence")}
          {(application.product_code === "IMMO-PROMO" || application.purpose_type === "REAL_ESTATE" || details.project_phases?.length
            || configuration.data?.analysis?.required_detail_tables?.includes("project_phases")) ? detailTable("project_phases") : null}
          <div className="form-grid two-col">
            <Select
              label="Niveau de fiabilité retenu"
              value={analysisStr.information_quality}
              onChange={setAnalysis("information_quality")}
              options={informalActivity ? INFORMATION_QUALITY.filter((item) => item.value !== "AUDITED" || analysisStr.information_quality === "AUDITED") : INFORMATION_QUALITY}
            />
            {!informalActivity && (
              <label className="field">
                <span>Date d'arrêté des données financières</span>
                <input
                  type="date"
                  value={analysisStr.financial_statement_date}
                  onChange={(e) => setAnalysis("financial_statement_date")(e.target.value)}
                />
              </label>
            )}
            <Money
              label="Mois de relevés bancaires / mobile money examinés"
              value={numbers.bank_statement_months}
              onChange={set("bank_statement_months")}
            />
            {!informalActivity && (
              <Text
                label="Source principale de remboursement"
                value={analysisStr.primary_repayment_source}
                onChange={setAnalysis("primary_repayment_source")}
              />
            )}
          </div>
          <div className="form-grid two-col">
            {!informalActivity && (
              <Checkbox
                label="Pièces financières vérifiées"
                checked={analysisBool.financial_documents_verified}
                onChange={toggleAnalysis("financial_documents_verified")}
              />
            )}
            <Checkbox
              label="Visite terrain prise en compte"
              checked={analysisBool.field_visit_confirmed}
              onChange={toggleAnalysis("field_visit_confirmed")}
            />
            {!informalActivity && (isCorporate || showActivityBlock) && (
              <Checkbox
                label="Stock vérifié / inventorié"
                checked={analysisBool.stock_count_verified}
                onChange={toggleAnalysis("stock_count_verified")}
              />
            )}
            {!informalActivity && (isCorporate || showActivityBlock) && (
              <Checkbox
                label="Caisse et banques vérifiées"
                checked={analysisBool.cash_position_verified}
                onChange={toggleAnalysis("cash_position_verified")}
              />
            )}
          </div>
          {informalActivity && (
            <fieldset className="field">
              <legend>Documents consultés</legend>
              <div className="form-grid two-col">
                <Checkbox
                  label="Cahier de caisse"
                  checked={analysisBool.activity_records_available}
                  onChange={toggleAnalysis("activity_records_available")}
                />
                <Checkbox
                  label="Cahier de ventes"
                  checked={details.consulted_sales_book === "yes"}
                  onChange={(checked) => setDetails((current) => ({ ...current, consulted_sales_book: checked ? "yes" : "" }))}
                />
                <Checkbox
                  label="Factures de vente"
                  checked={details.consulted_sales_invoices === "yes"}
                  onChange={(checked) => setDetails((current) => ({ ...current, consulted_sales_invoices: checked ? "yes" : "" }))}
                />
                <Checkbox
                  label="Relevés bancaires ou mobile money"
                  checked={details.consulted_bank_statements === "yes"}
                  onChange={(checked) => setDetails((current) => ({ ...current, consulted_bank_statements: checked ? "yes" : "" }))}
                />
                <Checkbox
                  label="Inventaire de stock"
                  checked={analysisBool.stock_count_verified}
                  onChange={toggleAnalysis("stock_count_verified")}
                />
                <Checkbox
                  label="Factures fournisseurs"
                  checked={details.consulted_purchase_invoices === "yes" || (details.consulted_purchase_invoices !== "" && selectedPurchaseMethodCodes(details).includes("INVOICES"))}
                  onChange={(checked) => setDetails((current) => withPurchaseMethods(
                    { ...current, consulted_purchase_invoices: checked ? "yes" : "" },
                    checked ? selectedPurchaseMethodCodes(current) : selectedPurchaseMethodCodes(current).filter((code) => code !== "INVOICES"),
                  ))}
                />
                <Checkbox
                  label="Cahier d'achats"
                  checked={details.consulted_purchase_ledger === "yes" || (details.consulted_purchase_ledger !== "" && selectedPurchaseMethodCodes(details).includes("LEDGER"))}
                  onChange={(checked) => setDetails((current) => withPurchaseMethods(
                    { ...current, consulted_purchase_ledger: checked ? "yes" : "" },
                    checked ? selectedPurchaseMethodCodes(current) : selectedPurchaseMethodCodes(current).filter((code) => code !== "LEDGER"),
                  ))}
                />
                <Checkbox
                  label="Caisse et banques"
                  checked={analysisBool.cash_position_verified}
                  onChange={toggleAnalysis("cash_position_verified")}
                />
              </div>
            </fieldset>
          )}
          <label className="field">
            <span>Écarts constatés, méthodes de reconstitution et réserves</span>
            <textarea
              rows={3}
              value={analysisStr.verification_comment}
              onChange={(e) => setAnalysis("verification_comment")(e.target.value)}
              placeholder="Préciser les éléments déclaratifs, les contrôles effectués et les ajustements retenus."
            />
          </label>
        </FormSection>

      {isCorporate ? (
        <>
          <FormSection id="fa-business" icon={Store} title="Reconstitution de l'activité" description="Produits revendus, produits fabriqués, services, ventes et organisation économique.">
            <ProductSheetTable value={details} onChange={setDetails} currency={cur} />
            {detailText("business_model", "Modèle économique : clientèle, fournisseurs et approvisionnements")}
            {detailText("sales_verification", "Rapprochement du CA : ventes, achats, caisse, banque et mobile money")}
            <TpeReconstitution details={details} onChange={setDetails} currency={cur} part="sales" />
          </FormSection>
          <FormSection
            id="fa-statements"
            icon={FileText}
            title="États financiers établis"
            description="Un exercice par bloc. L'exercice dont la date de fin est la plus récente alimente les ratios. Chaque pièce a son document."
          >
            <p className="muted small">Une case vide reste vide. Les comptes courants d'associés se saisissent dans les autres dettes. La part à plus d'un an vient des notes : si elle est vide, elle ne reste pas sur l'exercice retenu. Le loyer, l'eau, le téléphone et l'entretien séparés sont remis à zéro dès que l'état porte les charges, pour ne pas les compter deux fois.</p>
            <label className="check-row">
              <input
                type="checkbox"
                checked={details.manufactures === "yes"}
                onChange={(event) => setDetails((current) => ({ ...current, manufactures: event.target.checked ? "yes" : "no" }))}
              />
              Cette entreprise fabrique ou transforme
            </label>
            {details.manufactures === "yes" && <div className="product-line">
              <h4>Identité de la production</h4>
              <p className="muted small">Les montants de production sont déjà dans les états : ventes de produits fabriqués, production stockée, achats de matières et stocks. Cette fiche ne les ressaisit pas. La main-d'œuvre est décrite ici ; son montant reste dans les charges de personnel.</p>
              {PRODUCTION_IDENTITY.map((field) => detailText(field.key, field.label))}
            </div>}
            <FinancialStatementsEditor
              statements={statements}
              onChange={setStatements}
              files={statementFiles}
              onFile={(exerciseId: string, piece: StatementPiece, file: File | null) => {
                setStatementFiles((current) => {
                  const next = { ...current };
                  const key = `${exerciseId}:${piece}`;
                  if (file) next[key] = file;
                  else delete next[key];
                  return next;
                });
              }}
              documents={initial?.documents || []}
              currency={cur}
            />
          </FormSection>
          <FormSection
            id="fa-exploitation"
            icon={ReceiptText}
            title="Activité et compte de résultat reconstitué"
            description="Ventes, achats, charges et résultat sur la période de référence."
          >
            {creationOpen && <p className="muted small">Activité en création : ce chiffre d&apos;affaires passé n&apos;est pas exigé. La prévision de trésorerie porte le DSCR.</p>}
            <div className="form-grid two-col">
              <Money label="Chiffre d'affaires" value={numbers.turnover} onChange={set("turnover")} cur={cur} />
              <Money label="Autres produits d'exploitation" value={numbers.other_operating_income} onChange={set("other_operating_income")} cur={cur} />
              <Money label="Coût d'achat des marchandises (CAMV)" value={numbers.cogs} onChange={set("cogs")} cur={cur} />
              <Money label="Loyer" value={numbers.op_rent} onChange={set("op_rent")} cur={cur} />
              <Money label="Salaires" value={numbers.op_salaries} onChange={set("op_salaries")} cur={cur} />
              <Money label="Eau / électricité" value={numbers.op_utilities} onChange={set("op_utilities")} cur={cur} />
              <Money label="Transport / carburant" value={numbers.op_transport} onChange={set("op_transport")} cur={cur} />
              <Money label="Téléphone / internet" value={numbers.op_telecom} onChange={set("op_telecom")} cur={cur} />
              <Money label="Impôts & patente" value={numbers.op_taxes} onChange={set("op_taxes")} cur={cur} />
              <Money label="Entretien" value={numbers.op_maintenance} onChange={set("op_maintenance")} cur={cur} />
              <Money label="Autres charges d'exploitation" value={numbers.op_other} onChange={set("op_other")} cur={cur} />
              <Money label="Amortissements" value={numbers.depreciation} onChange={set("depreciation")} cur={cur} />
              <Money label="Charges financières" value={numbers.financial_charges} onChange={set("financial_charges")} cur={cur} />
            </div>
            <div className="finance-recap">
              <RecapItem label="Marge brute" value={formatMoney(recap.gross, cur)} />
              <RecapItem label="EBE" value={formatMoney(recap.ebe, cur)} />
              <RecapItem label="Résultat net" value={formatMoney(recap.net, cur)} strong />
              <RecapItem label="Cash-flow" value={formatMoney(recap.cashFlow, cur)} />
            </div>
            <details><summary>Compléments comptables et flux disponibles</summary>
              <p className="muted small">Montants sur la période de référence. Les charges fixes et variables décomposent les charges d'exploitation déjà saisies : elles ne sont pas soustraites une seconde fois. Le flux avant dette retire les éléments exceptionnels, la variation du BFR et les investissements de maintien.</p>
              {supplements(["income_tax_expense", "provision_expense", "provision_reversal", "exceptional_income", "exceptional_expense", "fixed_operating_costs", "variable_operating_costs", "bfr_change", "maintenance_investment"])}
            </details>
          </FormSection>

          <FormSection
            id="fa-balance"
            icon={Building2}
            title="Bilan reconstitué"
            description="Actifs d'exploitation, trésorerie, immobilisations et passifs à la date d'arrêté."
          >
            <p className="subsection-label">Actifs courants</p>
            <div className="form-grid two-col">{([ ["cash_detail_mode", "Source de trésorerie"], ["fixed_assets_detail_mode", "Source des immobilisations"] ] as const).map(([key, label]) => <label className="field" key={key}>
              <span>{label}</span><select value={typeof details[key] === "string" ? details[key] : ""} onChange={(event) => setDetails({ ...details, [key]: event.target.value })}>
                <option value="">Historique : détail non nul, sinon agrégat</option><option value="DETAIL">Détail, y compris si vérifié nul</option><option value="LEGACY">Agrégat historique</option>
              </select></label>)}</div>
            {(Number(initial?.cash_available) > 0 || Number(initial?.fixed_assets) > 0) && <div className="form-grid two-col">
              <Money label="Trésorerie globale historique (repli si détail nul)" value={numbers.cash_available} onChange={set("cash_available")} cur={cur} />
              <Money label="Immobilisations globales historiques (repli si détail nul)" value={numbers.fixed_assets} onChange={set("fixed_assets")} cur={cur} />
            </div>}
            <div className="form-grid two-col">
              <Money label="Stock" value={numbers.stock_value} onChange={set("stock_value")} cur={cur} />
              <Money label="Créances clients" value={numbers.receivables} onChange={set("receivables")} cur={cur} />
              <Money label="Caisse" value={numbers.cash_in_hand} onChange={set("cash_in_hand")} cur={cur} />
              <Money label="Solde bancaire disponible" value={numbers.bank_balance} onChange={set("bank_balance")} cur={cur} />
              <Money label="Autres actifs courants" value={numbers.other_current_assets} onChange={set("other_current_assets")} cur={cur} />
            </div>
            <p className="subsection-label">Immobilisations</p>
            <div className="form-grid two-col">
              <Money label="Terrains et bâtiments" value={numbers.land_building_value} onChange={set("land_building_value")} cur={cur} />
              <Money label="Matériel et équipements" value={numbers.equipment_value} onChange={set("equipment_value")} cur={cur} />
              <Money label="Véhicules d'exploitation" value={numbers.vehicle_value} onChange={set("vehicle_value")} cur={cur} />
              <Money label="Autres immobilisations" value={numbers.other_fixed_assets} onChange={set("other_fixed_assets")} cur={cur} />
            </div>
            <p className="subsection-label">Passifs et structure financière</p>
            <div className="form-grid two-col">
              <Money label="Dettes fournisseurs" value={numbers.supplier_debt} onChange={set("supplier_debt")} cur={cur} />
              <Money label="Dettes fiscales et sociales" value={numbers.tax_social_debt} onChange={set("tax_social_debt")} cur={cur} />
              <Money label="Autres dettes d'exploitation" value={numbers.other_current_debt} onChange={set("other_current_debt")} cur={cur} />
              <Money label="Autres dettes court terme, hors fournisseurs, fiscal, social et exploitation" value={numbers.short_term_debt} onChange={set("short_term_debt")} cur={cur} />
              <Money label="Encours financier total (court et long terme)" value={numbers.ongoing_credit_balance} onChange={set("ongoing_credit_balance")} cur={cur} />
              <Money label="Dont part long terme de l'encours financier total" value={numbers.long_term_debt} onChange={set("long_term_debt")} cur={cur} />
              <Money label="Comptes courants d'associés" value={numbers.shareholder_debt} onChange={set("shareholder_debt")} cur={cur} />
            </div>
            <div className="finance-recap">
              <RecapItem label="Capitaux propres" value={formatMoney(recap.equity, cur)} strong />
              <RecapItem label="BFR" value={formatMoney(recap.bfr, cur)} />
            </div>
            {detailText("receivables_quality", "Créances : ancienneté, impayés, concentration, recouvrabilité")}
            {detailText("asset_ownership", "Immobilisations : propriété, valeur nette, état, sûretés")}
            <details><summary>Soldes d'ouverture et rapprochement comptable</summary>
              {supplements(["period_purchases", "opening_stock", "opening_receivables", "opening_supplier_debt", "declared_equity"])}
            </details>
          </FormSection>

        </>
      ) : isGroupement ? (
        <>
        <FormSection
          id="fa-group"
          icon={Users}
          title="Analyse groupement"
          description="Gouvernance, régularité des cotisations, épargne et capacité collective."
        >
          <div className="form-grid two-col">
            <Money
              label="Nombre de membres"
              type="number"
              value={numbers.members_count}
              onChange={set("members_count")}
            />
            <Money
              label="Membres cotisants actifs"
              type="number"
              value={numbers.active_contributing_members}
              onChange={set("active_contributing_members")}
            />
            <Money
              label="Membres en retard de cotisation"
              type="number"
              value={numbers.members_with_arrears}
              onChange={set("members_with_arrears")}
            />
            <Money
              label="Ancienneté du groupement (mois)"
              type="number"
              value={numbers.group_age_months}
              onChange={set("group_age_months")}
            />
            <Money
              label="Cotisations périodiques"
              value={numbers.collective_contributions}
              onChange={set("collective_contributions")}
              cur={cur}
            />
            <Money
              label="Épargne du groupement"
              value={numbers.collective_savings}
              onChange={set("collective_savings")}
              cur={cur}
            />
            <Money
              label="Autres recettes collectives"
              value={numbers.collective_other_income}
              onChange={set("collective_other_income")}
              cur={cur}
            />
            <Money
              label="Charges de fonctionnement"
              value={numbers.collective_operating_expenses}
              onChange={set("collective_operating_expenses")}
              cur={cur}
            />
          </div>
          <div className="form-grid two-col">
            <Text label="Composition du bureau" value={typeof details.group_bureau === "string" ? details.group_bureau : ""} onChange={(value) => setDetails((current) => ({ ...current, group_bureau: value }))} />
            <Text label="Rythme des réunions" value={typeof details.group_meeting_rhythm === "string" ? details.group_meeting_rhythm : ""} onChange={(value) => setDetails((current) => ({ ...current, group_meeting_rhythm: value }))} />
          </div>
          <Checkbox
            label="Règlement intérieur vérifié"
            checked={details.group_rules_verified === "yes"}
            onChange={(checked) => setDetails((current) => ({ ...current, group_rules_verified: checked ? "yes" : "" }))}
          />
          <p className="muted small">Les cotisations, les autres recettes et les charges de fonctionnement forment la source collective. L'épargne est un stock : elle n'est pas un revenu et n'est pas ajoutée aux cotisations.</p>
          {supplements(["largest_contribution", "group_arrears_amount"])}
          <Checkbox
            label="Le groupement a une activité commune, distincte des cotisations"
            checked={groupHasActivity}
            onChange={(checked) => setDetails((current) => ({ ...current, group_has_activity: checked ? "yes" : "no" }))}
          />
          {groupHasActivity && <label className="field">
            <span>Support de l'activité commune</span>
            <select value={statementBasis === "STATEMENTS" ? "STATEMENTS" : "RECONSTITUTED"} onChange={(event) => setDetails((current) => ({ ...current, statement_basis: event.target.value }))}>
              <option value="RECONSTITUTED">Reconstituer l'activité</option>
              <option value="STATEMENTS">États financiers établis ou à constituer</option>
            </select>
          </label>}
          <div className="finance-recap">
            <RecapItem label="Cotisations nettes" value={formatMoney(groupContributions, cur)} />
            <RecapItem label="Marge de l'activité commune" value={groupHasActivity && !campaignOpen ? formatMoney(groupActivityMargin, cur) : "Non retenue"} />
            <RecapItem label="Source de remboursement" value={formatMoney(groupHasActivity && !campaignOpen ? groupRepaymentSource : groupContributions, cur)} strong />
            <RecapItem label="Épargne, hors revenu" value={formatMoney(groupSavings, cur)} />
          </div>
          {campaignOpen && <p className="muted small">La campagne est ouverte. La marge d&apos;activité n&apos;entre pas dans la capacité : le surplus de campagne, réparti sur la durée du crédit, la remplace. Les cotisations nettes restent. L&apos;épargne ne s&apos;ajoute pas.</p>}
          <label className="check-row" style={{ marginTop: "0.75rem" }}>
            <input
              type="checkbox"
              checked={solidarity}
              onChange={(e) => setSolidarity(e.target.checked)}
            />
            Engagement de solidarité entre membres
          </label>
          <div className="form-grid two-col" style={{ marginTop: "0.75rem" }}>
            <Checkbox
              label="Registres, cotisations et épargne vérifiés"
              checked={analysisBool.group_records_verified}
              onChange={toggleAnalysis("group_records_verified")}
            />
            <Checkbox
              label="Épargne collective mobilisable ou nantie"
              checked={analysisBool.collective_savings_locked}
              onChange={toggleAnalysis("collective_savings_locked")}
            />
          </div>
          <label className="field" style={{ marginTop: "0.75rem" }}>
            <span>Commentaire groupement</span>
            <textarea
              rows={3}
              value={groupComment}
              onChange={(e) => setGroupComment(e.target.value)}
            />
          </label>
        </FormSection>
        {groupHasActivity && statementBasis !== "STATEMENTS" && <FormSection
          id="fa-business"
          icon={Store}
          title="Activité commune reconstituée"
          description="Fiches, ventes et charges de l'activité. Les cotisations restent dans le groupement."
        >
          <p className="muted small">Le chiffre d'affaires saisi ici est celui de l'activité commune. Il n'inclut pas les cotisations, les autres recettes ni l'épargne. La marge retenue pour la source est ce chiffre d'affaires moins les charges de l'activité. Les fiches servent à le rapprocher.</p>
          <ProductSheetTable value={details} onChange={setDetails} currency={cur} />
          <TpeReconstitution details={details} onChange={setDetails} currency={cur} part="sales" />
          <TpeReconstitution details={details} onChange={setDetails} currency={cur} part="cash" />
          {detailText("group_activity_description", "Activité commune : ce qui est vendu, à qui, et la saison")}
          <div className="form-grid two-col">
            <Money label="Chiffre d'affaires de l'activité commune" value={numbers.group_activity_turnover} onChange={set("group_activity_turnover")} cur={cur} />
            <Money label="Charges de l'activité commune" value={numbers.group_activity_expenses} onChange={set("group_activity_expenses")} cur={cur} />
          </div>
          <div className="finance-recap">
            <RecapItem label="Marge retenue, hors cotisations" value={formatMoney(groupActivityMargin, cur)} strong />
            <RecapItem label="Marge des fiches" value={retainedActivityMargin(details.products, numbers.group_activity_turnover, numbers.group_activity_expenses).source === "sheet" ? formatMoney(retainedActivityMargin(details.products, numbers.group_activity_turnover, numbers.group_activity_expenses).value, cur) : "—"} />
          </div>
        </FormSection>}
        {groupHasActivity && statementBasis === "STATEMENTS" && <FormSection
          id="fa-statements"
          icon={FileText}
          title="États financiers de l'activité commune"
          description="États établis ou à constituer. Les cotisations et l'épargne restent dans le groupement."
        >
          <p className="muted small">Même pièces que pour l'entreprise : résultat, bilan, flux et notes, un document par pièce. Ces états ne remplacent pas les cotisations et n'ajoutent pas l'épargne au revenu.</p>
          <FinancialStatementsEditor
            statements={statements}
            onChange={setStatements}
            files={statementFiles}
            onFile={(exerciseId: string, piece: StatementPiece, file: File | null) => {
              setStatementFiles((current) => {
                const next = { ...current };
                const key = `${exerciseId}:${piece}`;
                if (file) next[key] = file;
                else delete next[key];
                return next;
              });
            }}
            documents={initial?.documents || []}
            currency={cur}
          />
          <ActivityStatementReading statements={statements} margin={retainedActivityMargin(details.products, numbers.group_activity_turnover, numbers.group_activity_expenses)} currency={cur} audience="group" />
        </FormSection>}
        </>
      ) : (
        <>
          <FormSection
            id="fa-income"
            icon={Wallet}
            title="Revenus du ménage"
            description={[
              individualProfile === "INDEPENDANT"
                ? "Revenus du foyer hors activité principale."
                : showActivityBlock
                  ? "Salaire et autres revenus du foyer, hors recettes de l'activité."
                  : "Ensemble des revenus perçus par le foyer.",
              informalActivity ? periodNote : "",
            ].filter(Boolean).join(" · ")}
          >
            {showSalaryBlock && (
              <Money
                label="Salaire net (demandeur)"
                value={numbers.salary_income}
                onChange={set("salary_income")}
                cur={cur}
              />
            )}
            <div className="form-grid two-col">
              {(application.client_marital_status === "MARRIED" || numbers.spouse_income.trim() !== "") && (
                <Money label="Revenus du conjoint" value={numbers.spouse_income} onChange={set("spouse_income")} cur={cur} />
              )}
              <Money label="Pension" value={numbers.pension_income} onChange={set("pension_income")} cur={cur} />
              <Money label="Loyers / rentes" value={numbers.rental_income} onChange={set("rental_income")} cur={cur} />
              <Money label="Primes / revenus variables" value={numbers.variable_income} onChange={set("variable_income")} cur={cur} />
              {!showActivityBlock && <Money label="Revenus d'activité hors bloc dédié" value={numbers.other_activity_income} onChange={set("other_activity_income")} cur={cur} />}
              <Money label={path === "MIXED" ? "Autres revenus hors virements de l’activité" : "Autres revenus"} value={numbers.other_income} onChange={set("other_income")} cur={cur} />
            </div>
            {path === "MIXED" && <>
              <p className="subsection-label">Rapprochement du ménage sur un même mois</p>
              {supplements(["mixed_household_deposits", "mixed_internal_transfers"])}
              <p className="muted small">Ces mouvements permettent de vérifier les revenus déclarés. Un virement depuis l’activité est déjà représenté par le résultat de cette activité.</p>
            </>}
            <MoneyLines
              rows={readMoneyLines(details, "extra_income")}
              onChange={(rows) => setDetails((current) => ({ ...current, extra_income: rows }))}
              addLabel="Ajouter"
              currency={cur}
            />
            <div className="finance-recap">
              <RecapItem label="Total revenus" value={formatMoney(recap.householdIncome, cur)} strong />
            </div>
            {incomeCommentOpen ? (
              <label className="field">
                <span>Commentaire</span>
                <textarea
                  rows={2}
                  value={typeof details.household_income_evidence === "string" ? details.household_income_evidence : ""}
                  onChange={(event) => setDetails((current) => ({ ...current, household_income_evidence: event.target.value }))}
                />
              </label>
            ) : (
              <button type="button" className="btn btn-ghost" onClick={() => setIncomeCommentOpen(true)}>
                Ajouter un commentaire
              </button>
            )}
          </FormSection>

          {informalActivity && <>
            <FormSection id="fa-stock-margin" icon={Store} title={serviceActivity ? "Achats et stock" : "Inventaire du stock et calcul de la marge"} description={periodNote}>
              {serviceActivity && (
                <Checkbox
                  label="Cette prestation a des achats ou un stock"
                  checked={details.service_has_goods === "yes"}
                  onChange={setServiceGoods}
                />
              )}
              {serviceGoodsOpen && (
                <StockMarginTable
                  rows={readProductRows(details)}
                  onChange={(rows) => {
                    setDetails((current) => ({ ...current, products: rows }));
                    const total = stockInventoryTotal(rows);
                    if (total != null) set("activity_stock_value")(total.toFixed(2));
                  }}
                  currency={cur}
                />
              )}
              {operatingPurpose && !(serviceActivity && !serviceGoodsOpen) && salesPeriods.monthly == null && (
                <label className="field">
                  <span>Commentaire sur l&apos;écart de stock ou de ventes</span>
                  <textarea rows={2} value={typeof details.stock_risks === "string" ? details.stock_risks : ""} onChange={(event) => setDetails((current) => ({ ...current, stock_risks: event.target.value }))} />
                </label>
              )}
            </FormSection>
            {serviceGoodsOpen && <FormSection id="fa-purchases" icon={ReceiptText} title="Fournisseurs et achats" description={periodNote}>
              <p className="subsection-label">Fournisseurs</p>
              <div className="finance-recap">
                <RecapItem label="Approvisionnement" value={application.activity_supply?.trim() || "—"} />
              </div>
              <SupplierTable
                rows={readSupplierRows(details)}
                onChange={(rows) => setDetails((current) => ({ ...current, suppliers: rows }))}
              />
              <div className="form-grid two-col">
                <Select label="Dépendance aux fournisseurs" value={esStr.supplier_dependency} onChange={setStr("supplier_dependency")} options={toOptions(FINANCE_LABELS.risk_level)} />
                <Select label="Sensibilité au prix des intrants" value={esStr.input_price_sensitivity} onChange={setStr("input_price_sensitivity")} options={toOptions(FINANCE_LABELS.risk_level)} />
              </div>
              <p className="subsection-label subsection-split">Historique des achats</p>
              <PurchaseHistory
                rows={purchaseRows}
                start={purchaseStart}
                end={purchaseEnd}
                mode={analysisPeriodMode}
                currency={cur}
                onChange={writePurchaseHistory}
                normalizeToMonth={Boolean(analysisWindow)}
                windowLocked={Boolean(analysisWindow)}
              />
              {purchaseStored == null && (
                <div className="form-grid two-col">
                  <Money label="Achats / approvisionnements de la période" value={numbers.activity_purchases} onChange={(value) => { set("activity_purchases")(value); const detailed = activityExpensesFromOperating(operatingChargesExcludingPurchases(details), value); if (detailed != null) set("activity_expenses")(detailed); }} cur={cur} />
                </div>
              )}
              <p className="subsection-label subsection-split">Paiement fournisseurs</p>
              <SupplierPayments
                rows={readSupplierPaymentRows(details)}
                mode={analysisPeriodMode}
                start={analysisWindow ? analysisStart : ""}
                end={analysisWindow ? analysisEnd : ""}
                currency={cur}
                onChange={(rows) => setDetails((current) => ({ ...current, supplier_payments: rows }))}
              />
              <div className="form-grid two-col">
                <DayField label="Délai moyen paiement fournisseurs (jours)" value={detailNumber("observed_supplier_payment_days")} onChange={(value) => setDetails((current) => ({ ...current, observed_supplier_payment_days: value }))} />
                <Money label="Dettes fournisseurs" value={numbers.activity_supplier_debt} onChange={set("activity_supplier_debt")} cur={cur} />
              </div>
              <TpeReconstitution
                details={details}
                onChange={setDetails}
                currency={cur}
                part="purchases"
                omitLastPurchase
                omitMethods={["INVOICES", "LEDGER"]}
                declaredMonthly={purchaseStored != null ? Number(purchaseStored) : (numbers.activity_purchases.trim() === "" ? null : Number(numbers.activity_purchases))}
              />
              <label className="field">
                <span>Commentaire sur les achats</span>
                <textarea
                  rows={2}
                  value={typeof details.purchase_comment === "string" ? details.purchase_comment : ""}
                  onChange={(event) => setDetails((current) => ({ ...current, purchase_comment: event.target.value }))}
                />
              </label>
            </FormSection>}
            <FormSection id="fa-sales-calc" icon={Wallet} title="Ventes et chiffre d'affaires" description={periodNote}>
              {serviceActivity && <>
                <p className="subsection-label">Recettes mensuelles estimées par les prestations</p>
                {supplements(["service_billable_days", "service_jobs_per_day", "service_unit_price", "service_main_customer_sales"])}
                <p className="muted small">La synthèse rapproche le volume facturable des encaissements renseignés ci-dessous et calcule la part du premier client dans le chiffre d’affaires mensuel déclaré.</p>
              </>}
              <p className="subsection-label">Clientèle</p>
              <div className="finance-recap">
                <RecapItem label="Clientèle" value={application.clientele?.trim() || "—"} />
                <RecapItem label="Zone de chalandise" value={CREDIT_LABELS.catchment_area[application.catchment_area] || "—"} />
              </div>
              <p className="subsection-label subsection-split">Chiffre d&apos;affaires</p>
              <SalesPeriods rows={salesPeriodRows} mode={salesPeriodMode} currency={cur} onChange={writeSalesPeriods} periodLocked bounds={analysisWindow} />
              <p className="subsection-label subsection-split">Encaissements</p>
              <SalesPeriods
                rows={collectionPeriodRows}
                mode={collectionPeriodMode}
                currency={cur}
                onChange={writeCollectionPeriods}
                periodLocked
                bounds={analysisWindow}
                amountLabel="Montant encaissé"
                totalLabel="Total encaissé"
                averageLabel="Encaissement moyen"
                monthlyLabel="Encaissé sur le mois"
              />
              <div className="form-grid two-col">
                <DayField label="Délai moyen paiement clients (jours)" value={detailNumber("observed_client_payment_days")} onChange={(value) => setDetails((current) => ({ ...current, observed_client_payment_days: value }))} />
                <Money label="Créances clients" value={numbers.activity_receivables} onChange={set("activity_receivables")} cur={cur} />
              </div>
              <label className="field">
                <span>Autres détails</span>
                <textarea rows={3} value={typeof details.sales_verification === "string" ? details.sales_verification : ""} onChange={(event) => setDetails((current) => ({ ...current, sales_verification: event.target.value }))} />
              </label>
            </FormSection>
            <FormSection id="fa-operating" icon={ReceiptText} title="Charges d'exploitation du mois" description={periodNote}>
              <div className="form-grid two-col">
                {OPERATING_CHARGES.map((item) => (
                  <Money
                    key={item.key}
                    label={item.label}
                    value={detailNumber(item.key)}
                    onChange={(value) => {
                      const next = { ...details, [item.key]: value };
                      setDetails(next);
                      const detailed = activityExpensesFromOperating(operatingChargesExcludingPurchases(next), countedPurchaseInput);
                      if (detailed != null) set("activity_expenses")(detailed);
                    }}
                    cur={cur}
                  />
                ))}
              </div>
              <MoneyLines
                rows={readMoneyLines(details, "activity_extra_charges")}
                onChange={(rows) => {
                  const next = { ...details, activity_extra_charges: rows };
                  setDetails(next);
                  const detailed = activityExpensesFromOperating(operatingChargesExcludingPurchases(next), countedPurchaseInput);
                  if (detailed != null) set("activity_expenses")(detailed);
                }}
                addLabel="Ajouter une charge"
                currency={cur}
              />
              {operatingChargesExcludingPurchases(details) == null ? (
                <div className="form-grid two-col">
                  <Money label="Charges totales d'activité (achats inclus)" value={numbers.activity_expenses} onChange={set("activity_expenses")} cur={cur} />
                </div>
              ) : (
                <div className="finance-recap">
                  <RecapItem label="Charges hors achats" value={formatMoney(operatingChargesExcludingPurchases(details), cur)} />
                  <RecapItem label="Achats" value={countedPurchaseInput.trim() === "" ? "—" : formatMoney(countedPurchaseInput, cur)} />
                  <RecapItem label="Charges totales, achats inclus" value={formatMoney(activityExpensesFromOperating(operatingChargesExcludingPurchases(details), countedPurchaseInput) ?? numbers.activity_expenses, cur)} strong />
                </div>
              )}
              <label className="field">
                <span>Commentaire activité : charges, prélèvements du ménage et absence de double comptage</span>
                <textarea rows={2} value={activityComment} onChange={(e) => setActivityComment(e.target.value)} />
              </label>
            </FormSection>
            <FormSection id="fa-family" icon={Users} title="Charges familiales du mois" description={periodNote}>
              <div className="form-grid two-col">
                <Money label="Loyer / logement" value={numbers.rent_expense} onChange={set("rent_expense")} cur={cur} />
                <Money label="Alimentation" value={numbers.food_expense} onChange={set("food_expense")} cur={cur} />
                <Money label="Eau / électricité / téléphone" value={numbers.utilities_expense} onChange={set("utilities_expense")} cur={cur} />
                <Money label="Transport" value={numbers.transport_expense} onChange={set("transport_expense")} cur={cur} />
                <Money label="Scolarité / éducation" value={numbers.education_expense} onChange={set("education_expense")} cur={cur} />
                <Money label="Santé" value={numbers.health_expense} onChange={set("health_expense")} cur={cur} />
                <Money label="Tontines / cotisations d'épargne" value={numbers.tontine_expense} onChange={set("tontine_expense")} cur={cur} />
                <Money label="Cotisations sociales / assurances" value={numbers.social_contributions} onChange={set("social_contributions")} cur={cur} />
                <Money label="Soutien familial / transferts" value={numbers.family_support_expense} onChange={set("family_support_expense")} cur={cur} />
                <Money label="Autres obligations récurrentes" value={numbers.other_monthly_obligations} onChange={set("other_monthly_obligations")} cur={cur} />
              </div>
              <MoneyLines rows={readMoneyLines(details, "extra_charges")} onChange={(rows) => setDetails((current) => ({ ...current, extra_charges: rows }))} addLabel="Ajouter une charge" currency={cur} />
              <div className="finance-recap">
                <RecapItem label="Total charges familiales" value={formatMoney(recap.familyMonthly, cur)} strong />
              </div>
            </FormSection>
            <FormSection id="fa-simplified-result" icon={Calculator} title="Compte de résultat du mois et capacité de remboursement" description={periodNote}>
              <ActivityLines rows={readActivityLines(details)} onChange={(rows) => setDetails((current) => ({ ...current, extra_activities: rows }))} currency={cur} canAdd={false} />
              <ResultPeriodTable
                mode={analysisPeriodMode}
                bounds={analysisWindow}
                salesRows={salesPeriodRows}
                collectionRows={collectionPeriodRows}
                purchaseRows={purchaseRows}
                paymentRows={readSupplierPaymentRows(details)}
                includePurchases={serviceGoodsOpen}
                currency={cur}
                monthComparison={analysisPeriodMode === "MONTH" ? {
                  charges: recap.chargesExcludingPurchases,
                  otherActivities: recap.otherActivityMonthly,
                  household: recap.householdMonthly,
                  family: recap.familyMonthly,
                  installments: recap.existingInstallments,
                  weight: recap.weight,
                  activityCounted: recap.activityCounted,
                  activityInformal: recap.activityInformal,
                  stable: recap.stableMonthly,
                  informal: recap.informalMonthly,
                  otherRetained: recap.otherActivityRetained,
                  showHouseholdHaircut: recap.householdHaircut,
                  showOther: recap.hasOtherActivity,
                  otherHaircut: recap.otherHaircut,
                  dependents: dependents ?? null,
                  showCapacity: true,
                } : undefined}
              />
            </FormSection>
            <FormSection id="fa-forecast" icon={Wallet} title="Trésorerie prévisionnelle">
              <ForecastAmounts numbers={numbers} set={set} currency={cur} plan={planTotals} />
              <label className="field">
                <span>Commentaire sur les hypothèses de trésorerie</span>
                <textarea rows={2} value={cashflowComment} onChange={(e) => setCashflowComment(e.target.value)} />
              </label>
              {forecastTable}
              {supplements(["opening_cash_balance"])}
              {stressInputs}
              {investmentPurpose && supplements(["maintenance_investment"])}
            </FormSection>
            {serviceGoodsOpen && <FormSection id="fa-cash-check" icon={Wallet} title="Vérification de la trésorerie à partir de la date du dernier achat" description={periodNote}>
              <TpeReconstitution details={details} onChange={setDetails} currency={cur} part="cash" omitLastPurchase />
            </FormSection>}
            <FormSection id="fa-prior-year" icon={Gauge} title="Étude comparative N / N-1" description="La période analysée face à une période antérieure de même durée.">
              <p className="muted small">
                N reprend le chiffre d&apos;affaires et le résultat déjà calculés
                {analysisWindow ? ` pour la période du ${formatDate(analysisStart)} au ${formatDate(analysisEnd)}` : ""}.
                N-1 est la dernière ligne chiffrée. Saisissez les périodes de la plus ancienne à la plus récente, chacune sur la même durée que N.
              </p>
              <HistorySheet
                rows={readHistoryRows(details)}
                onChange={(rows) => setDetails((current) => ({ ...current, history: rows }))}
              />
              {!historyPrev && (
                <PreviousPeriodAmounts
                  history={null}
                  numbers={numbers}
                  set={set}
                  currency={cur}
                  turnoverLabel="CA de l'activité N-1"
                  resultLabel="Résultat de l'activité N-1"
                />
              )}
              <YearStudy
                currency={cur}
                currentLabel={analysisWindow ? `${formatDate(analysisStart)} – ${formatDate(analysisEnd)}` : "Période analysée"}
                previousLabel={historyPrev?.period.trim() || "N-1"}
                currentTurnover={numbers.activity_turnover}
                currentResult={!recap.expensesKnown || (numbers.activity_turnover.trim() === "" && recap.activityMonthlyExpenses === 0) ? "" : String(recap.activityPeriodNet)}
                previousTurnover={historyPrev ? (historyPrev.turnover ?? "") : numbers.turnover_prev}
                previousResult={historyPrev ? (historyPrev.result ?? "") : numbers.net_result_prev}
                rows={readHistoryRows(details)}
                cashflow={historyPrev?.cashflow ?? null}
                equity={historyPrev?.equity ?? null}
              />
            </FormSection>
            <FormSection id="fa-patrimony" icon={Landmark} title="Comparatif du bilan (patrimoine)" description={periodNote}>
              <PatrimonyComparison
                numbers={numbers}
                details={details}
                currency={cur}
                setNumber={set}
                setDetails={setDetails}
                stockLocked={serviceGoodsOpen && stockInventoryTotal(readProductRows(details)) != null}
              />
            </FormSection>
            <FormSection id="fa-committee" icon={Calculator} title="Indicateurs clés pour le comité de crédit" description={periodNote}>
              <TpeReconstitution details={details} onChange={setDetails} currency={cur} part="safety" />
              <div className="finance-recap">
                <RecapItem label="Résultat de l'activité / mois" value={formatMoney(recap.activityMonthlyNet, cur)} />
                <RecapItem label={creationOpen ? "Surplus prévisionnel retenu / mois" : "Revenus retenus / mois"} value={incomeBase == null ? "—" : formatMoney(incomeBase, cur)} />
                <RecapItem label="Charges familiales / mois" value={formatMoney(recap.familyMonthly, cur)} />
                <RecapItem label="Reste à vivre avant la nouvelle échéance" value={availableBeforeLoan == null ? "—" : formatMoney(availableBeforeLoan, cur)} strong />
                {dependents != null && availableBeforeLoan != null && <RecapItem label={`Reste à vivre par personne avant la nouvelle échéance (${dependents + 1})`} value={formatMoney(availableBeforeLoan / (dependents + 1), cur)} />}
                <RecapItem label="Échéance institution maximale" value={recordedInstallment == null ? "—" : formatMoney(recordedInstallment, cur)} />
                <RecapItem label="Taux d'endettement (%)" value={liveDebtRatio == null ? "—" : new Intl.NumberFormat("fr-FR", { minimumFractionDigits: 2, maximumFractionDigits: 2 }).format(liveDebtRatio)} />
                <RecapItem label="Score enregistré (/100)" value={initial?.internal_score ? initial.internal_score : "—"} />
              </div>
            </FormSection>
          </>}

          {!informalActivity && <FormSection
            id="fa-activity"
            icon={Store}
            title={
              individualProfile === "INDEPENDANT"
                ? "Activité génératrice de revenus"
                : individualProfile === "MIXTE"
                  ? "Activité génératrice de revenus"
                  : "Activité génératrice de revenus (optionnelle)"
            }
            description={
              individualProfile === "INDEPENDANT"
                ? "Activité principale du demandeur (CA et charges)."
                : individualProfile === "MIXTE"
                  ? "Activité exercée en plus du salaire."
                  : "Si le demandeur exerce une activité indépendante en plus du salaire."
            }
          >
            {showActivityBlock && (
              <>
                {formalDatedActivity && (
                  <>
                    <p className="subsection-label">Recettes</p>
                    <SalesPeriods rows={salesPeriodRows} mode={salesPeriodMode} currency={cur} onChange={writeSalesPeriods} periodLocked bounds={analysisWindow} />
                    <p className="subsection-label subsection-split">Encaissements</p>
                    <SalesPeriods
                      rows={collectionPeriodRows}
                      mode={collectionPeriodMode}
                      currency={cur}
                      onChange={writeCollectionPeriods}
                      periodLocked
                      bounds={analysisWindow}
                      amountLabel="Montant encaissé"
                      totalLabel="Total encaissé"
                      averageLabel="Encaissement moyen"
                      monthlyLabel="Encaissé sur le mois"
                    />
                  </>
                )}
                <ProductSheetTable value={details} onChange={setDetails} currency={cur} showIntro={false} />
                <TpeReconstitution details={details} onChange={setDetails} currency={cur} part="sales" omitSales={formalDatedActivity} />
                {detailText("business_model", "Modèle économique : clientèle, fournisseurs et approvisionnements")}
                {detailText(
                  "sales_verification",
                  formalDatedActivity
                    ? "Écart entre les ventes datées, les pièces et les relevés"
                    : "Reconstitution des ventes : recettes journalières, cahier de caisse et mobile money",
                )}
                {creationOpen && <p className="muted small">Activité en création : ces recettes passées ne sont pas exigées. Elles ne sont pas recopiées dans la prévision.</p>}
                <div className="form-grid two-col" style={{ marginTop: "0.75rem" }}>
                  {!dossierProfile && (
                    <Text
                      label="Activité principale / produit ou service"
                      value={analysisStr.activity_name}
                      onChange={setAnalysis("activity_name")}
                    />
                  )}
                  {!dossierProfile && (
                  <Money
                    label="Ancienneté de l'activité (mois)"
                    value={numbers.activity_business_age_months}
                    onChange={set("activity_business_age_months")}
                  />
                  )}
                  {formalDatedActivity && (
                  <Money
                    label="Jours de vente sur la période"
                    value={numbers.activity_sales_days}
                    onChange={set("activity_sales_days")}
                  />
                  )}
                  {!(formalDatedActivity && salesPeriods.monthly != null) && (
                  <Money
                    label="CA / recettes activité"
                    value={numbers.activity_turnover}
                    onChange={set("activity_turnover")}
                    cur={cur}
                  />
                  )}
                  <Money
                    label="Charges totales d'activité (achats inclus)"
                    value={numbers.activity_expenses}
                    onChange={set("activity_expenses")}
                    cur={cur}
                  />
                  <Money
                    label="dont achats / approvisionnements"
                    value={numbers.activity_purchases}
                    onChange={set("activity_purchases")}
                    cur={cur}
                  />
                </div>
                <div className="form-grid two-col">
                  {!dossierProfile && (
                  <Checkbox
                    label="Activité formalisée"
                    checked={analysisBool.activity_is_formal}
                    onChange={toggleAnalysis("activity_is_formal")}
                  />
                  )}
                  <Checkbox
                    label="Cahier de caisse ou pièces d'activité disponibles"
                    checked={analysisBool.activity_records_available}
                    onChange={toggleAnalysis("activity_records_available")}
                  />
                </div>
                <label className="field">
                  <span>Commentaire activité : charges, prélèvements du ménage et absence de double comptage</span>
                  <textarea
                    rows={2}
                    value={activityComment}
                    onChange={(e) => setActivityComment(e.target.value)}
                  />
                </label>
                <ActivityLines
                  rows={readActivityLines(details)}
                  onChange={(rows) => setDetails((current) => ({ ...current, extra_activities: rows }))}
                  currency={cur}
                />
              </>
            )}
          </FormSection>}

          {showActivityBlock && <FormSection
            id="fa-statements"
            icon={FileText}
            title="États financiers de l'activité"
            description="À ajouter quand l'activité a des états, ou quand ils doivent être constitués. Le ménage et l'activité restent."
          >
            <Checkbox
              label="Cette activité a des états financiers, ou ils sont à constituer"
              checked={statementBasis === "STATEMENTS"}
              onChange={(checked) => setDetails((current) => ({ ...current, statement_basis: checked ? "STATEMENTS" : "RECONSTITUTED" }))}
            />
            <p className="muted small">Le compte de résultat, le bilan, le tableau des flux et les notes sont les mêmes que pour l'entreprise. Un document par pièce, plusieurs exercices. L'auteur et la certification distinguent un état reçu d'un état constitué ici. Ces montants ne remplacent ni le salaire, ni le chiffre d'affaires de l'activité, ni les charges du foyer.</p>
            {statementBasis === "STATEMENTS" && <>
              <FinancialStatementsEditor
                statements={statements}
                onChange={setStatements}
                files={statementFiles}
                onFile={(exerciseId: string, piece: StatementPiece, file: File | null) => {
                  setStatementFiles((current) => {
                    const next = { ...current };
                    const key = `${exerciseId}:${piece}`;
                    if (file) next[key] = file;
                    else delete next[key];
                    return next;
                  });
                }}
                documents={initial?.documents || []}
                currency={cur}
              />
              <ActivityStatementReading statements={statements} margin={retainedActivityMargin(details.products, numbers.activity_turnover, numbers.activity_expenses)} currency={cur} />
            </>}
          </FormSection>}

          {!informalActivity && <FormSection
            id="fa-charges"
            icon={ReceiptText}
            title="Charges, obligations et patrimoine du ménage"
            description="Dépenses récurrentes, engagements non bancaires et actifs du foyer."
          >
            <div className="form-grid two-col">
              <Money label="Loyer / logement" value={numbers.rent_expense} onChange={set("rent_expense")} cur={cur} />
              <Money label="Alimentation" value={numbers.food_expense} onChange={set("food_expense")} cur={cur} />
              <Money label="Eau / électricité / téléphone" value={numbers.utilities_expense} onChange={set("utilities_expense")} cur={cur} />
              <Money label="Transport" value={numbers.transport_expense} onChange={set("transport_expense")} cur={cur} />
              <Money label="Scolarité / éducation" value={numbers.education_expense} onChange={set("education_expense")} cur={cur} />
              <Money label="Santé" value={numbers.health_expense} onChange={set("health_expense")} cur={cur} />
              <Money label="Tontines / cotisations d'épargne" value={numbers.tontine_expense} onChange={set("tontine_expense")} cur={cur} />
              <Money label="Cotisations sociales / assurances" value={numbers.social_contributions} onChange={set("social_contributions")} cur={cur} />
              <Money label="Soutien familial / transferts" value={numbers.family_support_expense} onChange={set("family_support_expense")} cur={cur} />
              <Money label="Autres obligations récurrentes" value={numbers.other_monthly_obligations} onChange={set("other_monthly_obligations")} cur={cur} />
            </div>
            <MoneyLines
              rows={readMoneyLines(details, "extra_charges")}
              onChange={(rows) => setDetails((current) => ({ ...current, extra_charges: rows }))}
              addLabel="Ajouter une charge"
              currency={cur}
            />
            <div className="finance-recap">
              {recap.retained != null && <RecapItem label="Revenus retenus après pondération / mois" value={formatMoney(recap.retained, cur)} strong />}
              <RecapItem label="Total charges" value={formatMoney(recap.charges, cur)} />
              <RecapItem label="Reste à vivre mensuel (avant nouvelle échéance)" value={recap.disposable == null ? "Service des dettes à compléter" : formatMoney(recap.disposable, cur)} strong />
              {recap.perCapita !== null && (
                <RecapItem
                  label={`Reste à vivre / personne (${(dependents ?? 0) + 1})`}
                  value={formatMoney(recap.perCapita, cur)}
                />
              )}
            </div>
            <p className="subsection-label">Patrimoine déclaré du ménage</p>
            <div className="form-grid two-col">
              <Money label="Épargne disponible" value={numbers.personal_savings} onChange={set("personal_savings")} cur={cur} />
              <Money label="Valeur immobilière nette" value={numbers.personal_real_estate_value} onChange={set("personal_real_estate_value")} cur={cur} />
              <Money label="Valeur des véhicules" value={numbers.personal_vehicle_value} onChange={set("personal_vehicle_value")} cur={cur} />
              <Money label="Actifs productifs du ménage" value={numbers.personal_productive_assets} onChange={set("personal_productive_assets")} cur={cur} />
            </div>
          </FormSection>}

          {showStabilityBlock && (
          <FormSection
            id="fa-stability"
            icon={Landmark}
            title="Stabilité salariale et quotité cessible"
            description={dossierProfile ? "Retenues à la source et vérification du salaire. Le contrat et l'employeur se lisent sur le dossier." : "Employeur, traçabilité du salaire, ancienneté et retenues à la source."}
          >
            {dossierProfile && <DossierEmployment application={application} />}
            <div className="form-grid two-col">
              {!dossierProfile && <Select label="Type d'emploi" value={analysisStr.employment_type} onChange={setAnalysis("employment_type")} options={EMPLOYMENT_TYPES} />}
              {!dossierProfile && <Text label="Employeur" value={analysisStr.employer_name} onChange={setAnalysis("employer_name")} />}
              {!dossierProfile && <Text label="Secteur de l'employeur" value={analysisStr.employer_sector} onChange={setAnalysis("employer_sector")} />}
              <Money label="Retenues déjà prélevées à la source" value={numbers.salary_deductions} onChange={set("salary_deductions")} cur={cur} />
              {!dossierProfile && <Money label="Ancienneté emploi / activité (mois)" value={numbers.employment_seniority_months} onChange={set("employment_seniority_months")} />}
              <Money label="Pondération revenus informels (%)" value={numbers.informal_income_weight} onChange={set("informal_income_weight")} />
            </div>
            <div className="form-grid two-col">
              {!dossierProfile && <Checkbox label="Salaire domicilié ou traçable en banque" checked={analysisBool.salary_paid_through_bank} onChange={toggleAnalysis("salary_paid_through_bank")} />}
              <Checkbox label="Salaire vérifié sur bulletin ou relevé" checked={analysisBool.salary_verified} onChange={toggleAnalysis("salary_verified")} />
            </div>
            {detailText(
              "employment_outlook",
              dossierProfile
                ? "Régularité de paiement, perspective de retraite et stabilité de l'employeur"
                : "Contrat, échéance du CDD, retraite, régularité de paiement et stabilité de l'employeur",
            )}
          </FormSection>
          )}
        </>
      )}

        <FormSection
          id="fa-debt"
          icon={Landmark}
          title="Endettement dans une autre institution"
          description="Enregistrez la consultation du bureau et indiquez séparément chaque engagement constaté."
        >
        <div className="form-grid two-col">
          <Checkbox label="Centrale des risques / BIC consultée" checked={bureau.checked} onChange={(checked) => setBureau((prev) => ({ ...prev, checked }))} />
          {bureau.checked && <Money label="Date de consultation du BIC" type="date" value={bureau.date} onChange={(date) => setBureau((prev) => ({ ...prev, date }))} />}
        </div>
        <div className="external-credit-list">
          {externalCredits.map((credit, index) => (
            <article className="external-credit" key={index}>
              <div className="external-credit-head">
                <h4>Crédit {index + 1}</h4>
                <button
                  type="button"
                  className="btn btn-ghost btn-sm"
                  onClick={() => setExternalCredits((rows) => rows.filter((_, rowIndex) => rowIndex !== index))}
                >
                  Retirer
                </button>
              </div>
              <div className="form-grid two-col">
                <Text label="Institution de crédit" value={credit.institution} onChange={(value) => updateExternalCredit(index, { institution: value })} />
                <Select label="Situation de l’engagement" value={credit.status} onChange={(value) => updateExternalCredit(index, { status: value as ExternalCredit["status"] })}
                  options={[{ value: "ACTIVE", label: "En cours" }, { value: "CLOSED", label: "Soldé" }]} />
                <Money label="Date d'octroi" type="date" value={credit.grant_date} onChange={(value) => updateExternalCredit(index, { grant_date: value })} />
                <Money label="Date de la dernière échéance" type="date" value={credit.final_due_date} onChange={(value) => updateExternalCredit(index, { final_due_date: value })} />
                <Money label="Montant initial du crédit" value={credit.initial_amount} onChange={(value) => updateExternalCredit(index, { initial_amount: value })} cur={cur} />
                <Select label="Périodicité du versement" value={credit.payment_frequency || "MONTHLY"} onChange={(value) => updateExternalCredit(index, { payment_frequency: value, period_payment: "", monthly_payment: "" })}
                  options={[{value:"WEEKLY",label:"Hebdomadaire"},{value:"FORTNIGHTLY",label:"Tous les 14 jours"},{value:"MONTHLY",label:"Mensuelle"},{value:"QUARTERLY",label:"Trimestrielle"},{value:"SEMIANNUAL",label:"Semestrielle"},{value:"ANNUAL",label:"Annuelle"}]} />
                <Money label={credit.payment_frequency && credit.payment_frequency !== "MONTHLY" ? "Montant par versement" : "Mensualité"} value={credit.payment_frequency ? credit.period_payment : credit.monthly_payment}
                  onChange={(value) => updateExternalCredit(index, credit.payment_frequency ? { period_payment: value } : { monthly_payment: value })} cur={cur} />
                {credit.status !== "CLOSED" && <Text label="Référence du justificatif et motif du différé éventuel" value={credit.service_evidence} onChange={(value) => updateExternalCredit(index, { service_evidence: value })} />}
                {credit.status !== "CLOSED" && (credit.payment_frequency ? credit.period_payment : credit.monthly_payment).trim() !== "" && Number(credit.payment_frequency ? credit.period_payment : credit.monthly_payment) === 0 && <>
                  <Money type="date" label="Prochain règlement dû le" value={credit.next_payment_date} onChange={(value) => updateExternalCredit(index, { next_payment_date: value })} />
                  <Money label="Montant du prochain règlement" value={credit.next_payment_amount} onChange={(value) => updateExternalCredit(index, { next_payment_amount: value })} cur={cur} />
                </>}
                <Money label="Encours restant" value={credit.outstanding} onChange={(value) => updateExternalCredit(index, { outstanding: value })} cur={cur} />
                <Money label="Retard maximum constaté (jours)" value={credit.max_days_late} onChange={(value) => updateExternalCredit(index, { max_days_late: value })} />
              </div>
              <div className="external-credit-checks">
                <Checkbox
                  label="Incidents de paiement recensés"
                  checked={credit.incidents === "yes"}
                  onChange={(checked) => updateExternalCredit(index, { incidents: checked ? "yes" : "no" })}
                />
              </div>
              <label className="field">
                <span>Détails des incidents / engagements externes</span>
                <textarea
                  rows={2}
                  value={credit.incidents_detail}
                  onChange={(event) => updateExternalCredit(index, { incidents_detail: event.target.value })}
                />
              </label>
            </article>
          ))}
        </div>
        <button
          type="button"
          className="btn btn-ghost"
          onClick={() => setExternalCredits((rows) => [...rows, blankExternalCredit()])}
        >
          Ajouter un crédit
        </button>
        </FormSection>

        <FormSection
          id="fa-cycle"
          icon={Briefcase}
          title="Campagne et création"
          description="Deux cases sur l'activité déjà analysée. Ni un nouveau type de client, ni un second compte de résultat."
        >
          <Checkbox
            label="Cette activité suit une campagne (agriculture, élevage ou saison), pas un mois de vente ordinaire"
            checked={campaignOpen}
            onChange={(checked) => setDetails((current) => ({ ...current, campaign_open: checked ? "yes" : "no" }))}
          />
          {campaignOpen && <>
            <p className="muted small">Le surplus est les recettes de la campagne moins ses charges. Il est réparti sur la durée du crédit et remplace le mois de vente ordinaire de cette activité. Les stocks ne sont pas des recettes. Une case vide reste vide ; si une seule des deux sommes est saisie, l&apos;autre compte pour zéro.</p>
            <div className="form-grid two-col">
              <Text label="Nom de la campagne" value={typeof details.campaign_name === "string" ? details.campaign_name : ""} onChange={(value) => setDetails((current) => ({ ...current, campaign_name: value }))} />
              <Text label="Culture, élevage ou transformation" value={typeof details.campaign_production === "string" ? details.campaign_production : ""} onChange={(value) => setDetails((current) => ({ ...current, campaign_production: value }))} />
              <Text label="Surface, cheptel ou volume" value={typeof details.campaign_scale === "string" ? details.campaign_scale : ""} onChange={(value) => setDetails((current) => ({ ...current, campaign_scale: value }))} />
              <Text label="Mois où l'argent entre" value={typeof details.campaign_inflow_months === "string" ? details.campaign_inflow_months : ""} onChange={(value) => setDetails((current) => ({ ...current, campaign_inflow_months: value }))} />
            </div>
            {detailText("campaign_calendar", "Calendrier : quand les intrants sont payés, quand la récolte est vendue, et quels mois restent sans entrée")}
            {detailText("campaign_sales", "Débouchés et prix : acheteurs, marché, prix retenu et ce qui le justifie")}
            {supplements(["campaign_quantity", "campaign_unit_price"])}
            <div className="form-grid two-col">
              <Money label="Stock d'intrants" value={typeof details.campaign_input_stock === "string" ? details.campaign_input_stock : ""} onChange={(value) => setDetails((current) => ({ ...current, campaign_input_stock: value }))} cur={cur} />
              <Money label="Stock de récolte" value={typeof details.campaign_harvest_stock === "string" ? details.campaign_harvest_stock : ""} onChange={(value) => setDetails((current) => ({ ...current, campaign_harvest_stock: value }))} cur={cur} />
              <Money label="Recettes de la campagne" value={typeof details.campaign_revenue === "string" ? details.campaign_revenue : ""} onChange={(value) => setDetails((current) => ({ ...current, campaign_revenue: value }))} cur={cur} />
              <Money label="Charges de la campagne" value={typeof details.campaign_charges === "string" ? details.campaign_charges : ""} onChange={(value) => setDetails((current) => ({ ...current, campaign_charges: value }))} cur={cur} />
            </div>
            {detailText("campaign_comment", "Pertes, invendus, climat, prix et ce qui peut empêcher le surplus d'arriver")}
            <p className="subsection-label">Scénario de rendement, prix et délai</p>
            {supplements(["campaign_yield_loss_pct", "campaign_price_loss_pct", "campaign_delay_days"])}
            <label className="field"><span>Date attendue de l’encaissement principal</span>
              <input type="date" value={detailNumber("campaign_collection_date")} onChange={event =>
                setDetails(current => ({ ...current, campaign_collection_date: event.target.value }))} />
            </label>
            <div className="finance-recap">
              <RecapItem label="Surplus de la campagne" value={formatMoney(campaignSurplus, cur)} />
              <RecapItem label="Durée du crédit" value={application.duration_months ? `${application.duration_months} mois` : "—"} />
              <RecapItem label="Surplus retenu par mois" value={formatMoney(campaignMonthly, cur)} strong />
              <RecapItem label="Stock d'intrants, hors revenu" value={formatMoney(campaignAmount("campaign_input_stock"), cur)} />
              <RecapItem label="Stock de récolte, hors revenu" value={formatMoney(campaignAmount("campaign_harvest_stock"), cur)} />
            </div>
            <p className="muted small">Pour une personne physique, ce surplus mensuel remplace le chiffre d&apos;affaires ordinaire de l&apos;activité, dans la capacité et dans le taux d&apos;endettement. Une autre activité saisie à part reste ajoutée. Pour un groupement, il s&apos;ajoute aux cotisations nettes. L&apos;épargne collective n&apos;est pas ajoutée.</p>
          </>}
          <Checkbox
            label="Activité en création : pas d'historique d'exploitation à exiger"
            checked={creationOpen}
            onChange={(checked) => setDetails((current) => ({ ...current, activity_creation: checked ? "yes" : "no" }))}
          />
          {creationOpen && <>
            <p className="muted small">Le coût du projet, l&apos;apport et la quotité sont ceux du dossier. Ils ne sont pas ressaisis ici. Le chiffre d&apos;affaires passé n&apos;est pas exigé. Le DSCR s&apos;appuie sur les encaissements et les sorties prévisionnels, pas sur cet historique.</p>
            <div className="finance-recap">
              <RecapItem label="Coût total du projet" value={application.project_total_cost == null || application.project_total_cost === "" ? "—" : formatMoney(application.project_total_cost, cur)} />
              <RecapItem label="Apport personnel" value={application.personal_contribution == null || application.personal_contribution === "" ? "—" : formatMoney(application.personal_contribution, cur)} />
              <RecapItem label="Montant du dossier" value={formatMoney(application.amount_proposed || application.amount_requested, cur)} />
              <RecapItem label="Quotité financée" value={application.financed_quota == null || application.financed_quota === "" ? "—" : `${application.financed_quota} %`} />
              <RecapItem label="Date de création de l'activité" value={application.activity_start_date ? formatDate(application.activity_start_date) : "—"} />
            </div>
            {detailText("creation_activity", "Ce qui est créé : activité, investissement, lieu et ce qui existe déjà")}
            {detailText("creation_ramp", "Délai avant les premières recettes, et comment les échéances sont couvertes pendant ce délai")}
            {detailText("creation_assumptions", "Hypothèses de la prévision : volumes, prix, charges et ce qui les rend tenables")}
          </>}
        </FormSection>

        {!informalActivity && <FormSection
          id="fa-treasury"
          icon={Wallet}
          title="Capacité et retenue de prudence"
        >
        {(isCorporate || showActivityBlock) && <TpeReconstitution details={details} onChange={setDetails} currency={cur} part="safety" />}
        {showForecastPlan && <>
          <ForecastAmounts numbers={numbers} set={set} currency={cur} plan={planTotals} />
          <label className="field">
            <span>Commentaire sur les hypothèses de trésorerie</span>
            <textarea
              rows={2}
              value={cashflowComment}
              onChange={(e) => setCashflowComment(e.target.value)}
            />
          </label>
          {forecastTable}
          {supplements(["opening_cash_balance"])}
        </>}
        {stressInputs}
        {investmentPurpose && path !== "RECONSTITUTED" && supplements(["maintenance_investment"])}
        {!(isCorporate || isGroupement || showActivityBlock || configuration.data?.protected_analysis_sections?.includes("fa-sector")) && detailText("seasonality", "Saisonnalité")}
        </FormSection>}

        {minimalCashVisible && <FormSection
          id="fa-minimal"
          icon={UploadCloud}
          title="Trésorerie minimale"
          description="Document court, à part des états financiers et de la reconstitution des ventes."
        >
          <p className="muted small">Une période, un document. Quatre lignes : trésorerie d&apos;ouverture, entrées, sorties, trésorerie de clôture. Ce document ne remplace pas les fiches, la caisse depuis le dernier achat, ni les états. Il n&apos;alimente pas les ratios. Une case vide reste vide.</p>
          <Checkbox
            label="Ce client n'a qu'un suivi de trésorerie minimale"
            checked={minimalCashOpen}
            onChange={(checked) => setDetails((current) => ({ ...current, minimal_cash_open: checked ? "yes" : "no" }))}
          />
          {minimalCashOpen && <>
            <div className="form-grid two-col">
              <Text label="Intitulé de la période" value={typeof details.minimal_cash_label === "string" ? details.minimal_cash_label : ""} onChange={(value) => setDetails((current) => ({ ...current, minimal_cash_label: value }))} />
              <label className="field">
                <span>Début</span>
                <input type="date" value={typeof details.minimal_cash_start === "string" ? details.minimal_cash_start : ""} onChange={(event) => setDetails((current) => ({ ...current, minimal_cash_start: event.target.value }))} />
              </label>
              <label className="field">
                <span>Fin</span>
                <input type="date" value={typeof details.minimal_cash_end === "string" ? details.minimal_cash_end : ""} onChange={(event) => setDetails((current) => ({ ...current, minimal_cash_end: event.target.value }))} />
              </label>
            </div>
            <div className="form-grid two-col">
              <Money label="Trésorerie d'ouverture" value={typeof details.minimal_cash_opening === "string" ? details.minimal_cash_opening : ""} onChange={(value) => setDetails((current) => ({ ...current, minimal_cash_opening: value }))} cur={cur} signed />
              <Money label="Entrées" value={typeof details.minimal_cash_inflows === "string" ? details.minimal_cash_inflows : ""} onChange={(value) => setDetails((current) => ({ ...current, minimal_cash_inflows: value }))} cur={cur} />
              <Money label="Sorties" value={typeof details.minimal_cash_outflows === "string" ? details.minimal_cash_outflows : ""} onChange={(value) => setDetails((current) => ({ ...current, minimal_cash_outflows: value }))} cur={cur} />
              <Money label="Trésorerie de clôture" value={typeof details.minimal_cash_closing === "string" ? details.minimal_cash_closing : ""} onChange={(value) => setDetails((current) => ({ ...current, minimal_cash_closing: value }))} cur={cur} signed />
            </div>
            <div className="finance-recap">
              <RecapItem label="Surplus de la période" value={formatMoney(minimalSurplus, cur)} strong />
              <RecapItem label="Clôture calculée" value={formatMoney(minimalTheoretical, cur)} />
              <RecapItem label="Écart, clôture lue − clôture calculée" value={formatMoney(minimalGap, cur)} />
            </div>
            {minimalGap != null && minimalGap !== 0 && <p className="form-error">L&apos;écart doit être expliqué dans le commentaire avant la soumission du dossier. Il ne corrige pas les lignes.</p>}
            {detailText("minimal_cash_comment", "Commentaire : ce que couvre la période, et l'écart s'il y en a un")}
            <label className="field">
              <span>Document unique de la période</span>
              <input type="file" onChange={(event) => setMinimalCashFile(event.target.files?.[0] ?? null)} />
              {typeof details.minimal_cash_document === "string" && details.minimal_cash_document && <small className="muted">Un document est déjà joint. Un nouveau fichier le remplace.</small>}
            </label>
          </>}
        </FormSection>}

        {!informalActivity && (isCorporate || showActivityBlock) && (
        <FormSection
          id="fa-trend"
          icon={Gauge}
          title="Bilan, caisse et tendance N-1"
          description="Patrimoine, contrôle depuis le dernier achat, puis comparaison avec la période précédente."
        >
          {!isCorporate && (
            <>
              <p className="subsection-label">Bilan de l'activité</p>
              <div className="form-grid two-col">
                <Money label="Stock" value={numbers.activity_stock_value} onChange={set("activity_stock_value")} cur={cur} />
                <Money label="Créances clients" value={numbers.activity_receivables} onChange={set("activity_receivables")} cur={cur} />
                <Money label="Trésorerie de l'activité" value={numbers.activity_cash_available} onChange={set("activity_cash_available")} cur={cur} />
                <Money label="Actifs productifs de l'activité" value={numbers.activity_fixed_assets} onChange={set("activity_fixed_assets")} cur={cur} />
                <Money label="Dettes fournisseurs" value={numbers.activity_supplier_debt} onChange={set("activity_supplier_debt")} cur={cur} />
                <DayField label="Délai moyen paiement clients (jours)" value={detailNumber("observed_client_payment_days")} onChange={(value) => setDetails((current) => ({ ...current, observed_client_payment_days: value }))} />
                <DayField label="Délai moyen paiement fournisseurs (jours)" value={detailNumber("observed_supplier_payment_days")} onChange={(value) => setDetails((current) => ({ ...current, observed_supplier_payment_days: value }))} />
              </div>
            </>
          )}
          <TpeReconstitution details={details} onChange={setDetails} currency={cur} part="cash" />
          <PreviousPeriodAmounts
            history={historyPrev}
            numbers={numbers}
            set={set}
            currency={cur}
            turnoverLabel={isCorporate ? "Chiffre d'affaires N-1" : "CA de l'activité N-1"}
            resultLabel={isCorporate ? "Résultat net N-1" : "Résultat de l'activité N-1"}
          />
          {detailTable("history")}
          <p className="muted small">Les variations sont calculées sur des périodes de même durée. Pour une activité, le bilan ci-dessus est celui de l'exploitation ; le bilan d'entreprise reste dans sa section dédiée.</p>
        </FormSection>
        )}

        <FormSection
          id="fa-collateral"
          icon={Shield}
          title="Garanties et cautions"
          description="Couverture, qualité et formalisation des piliers de sûreté."
        >
          <CollateralSummaryCard
            applicationId={application.id}
            currency={cur}
          />
          {detailTable("references")}
        </FormSection>

        {(isCorporate || isGroupement || showActivityBlock || configuration.data?.protected_analysis_sections?.includes("fa-sector")) && (
        <FormSection
          id="fa-sector"
          icon={Factory}
          title="Analyse sectorielle"
          description="Positionnement, marché et facteurs de risque du secteur (informatif)."
        >
        <div className="form-grid two-col">
          <Select label="Secteur d'activité" value={esStr.sector} onChange={setStr("sector")} options={toOptions(FINANCE_LABELS.sector)} />
          <Text label="Sous-secteur / filière" value={esStr.sub_sector} onChange={setStr("sub_sector")} />
          <Select label="Position dans la chaîne de valeur" value={esStr.value_chain_position} onChange={setStr("value_chain_position")} options={toOptions(FINANCE_LABELS.value_chain_position)} />
          <Select label="Dynamique du marché" value={esStr.market_dynamic} onChange={setStr("market_dynamic")} options={toOptions(FINANCE_LABELS.market_dynamic)} />
          <Select label="Intensité de la saisonnalité" value={esStr.seasonality_level} onChange={setStr("seasonality_level")} options={toOptions(FINANCE_LABELS.risk_level)} />
          <Select label="Intensité concurrentielle" value={esStr.competition_intensity} onChange={setStr("competition_intensity")} options={toOptions(FINANCE_LABELS.risk_level)} />
          {!informalActivity && <Select label="Dépendance aux fournisseurs" value={esStr.supplier_dependency} onChange={setStr("supplier_dependency")} options={toOptions(FINANCE_LABELS.risk_level)} />}
          <Select label="Concentration de la clientèle" value={esStr.client_concentration} onChange={setStr("client_concentration")} options={toOptions(FINANCE_LABELS.risk_level)} />
          {!informalActivity && <Select label="Sensibilité au prix des intrants" value={esStr.input_price_sensitivity} onChange={setStr("input_price_sensitivity")} options={toOptions(FINANCE_LABELS.risk_level)} />}
          <Select label="Exposition aux devises / imports" value={esStr.fx_exposure} onChange={setStr("fx_exposure")} options={toOptions(FINANCE_LABELS.risk_level)} />
          <Select label="Sensibilité réglementaire / fiscale" value={esStr.regulatory_sensitivity} onChange={setStr("regulatory_sensitivity")} options={toOptions(FINANCE_LABELS.risk_level)} />
          <Select label="Sensibilité climatique" value={esStr.climate_sensitivity} onChange={setStr("climate_sensitivity")} options={toOptions(FINANCE_LABELS.risk_level)} />
          <Select label="Niveau de risque sectoriel global" value={esStr.sector_risk_level} onChange={setStr("sector_risk_level")} options={toOptions(FINANCE_LABELS.risk_level)} />
        </div>
        <label className="field">
          <span>Perspectives du secteur</span>
          <textarea rows={2} value={esStr.sector_outlook} onChange={(e) => setStr("sector_outlook")(e.target.value)} />
        </label>
        <label className="field">
          <span>Commentaire sectoriel</span>
          <textarea rows={2} value={esStr.sector_comment} onChange={(e) => setStr("sector_comment")(e.target.value)} />
        </label>
        </FormSection>
        )}

        {(isCorporate || isGroupement || showActivityBlock || configuration.data?.protected_analysis_sections?.includes("fa-es")) && (
        <FormSection
          id="fa-es"
          icon={Leaf}
          title="Analyse environnementale & sociale (E&S)"
          description="Conformité, impacts environnementaux et sociaux (informatif)."
        >
        <div className="form-grid two-col">
          <Select label="Catégorie de risque E&S" value={esStr.es_category} onChange={setStr("es_category")} options={toOptions(FINANCE_LABELS.es_category)} />
          <Text label="Référence de l'autorisation" value={esStr.permit_reference} onChange={setStr("permit_reference")} />
        </div>
        <p className="subsection-label">Conformité & autorisations</p>
        <div className="form-grid two-col">
          <Checkbox label="Activité hors liste d'exclusion" checked={esBool.exclusion_list_ok} onChange={toggle("exclusion_list_ok")} />
          <Checkbox label="Conformité réglementaire E&S" checked={esBool.es_regulatory_compliance} onChange={toggle("es_regulatory_compliance")} />
          <Checkbox label="Autorisation environnementale requise" checked={esBool.env_permit_required} onChange={toggle("env_permit_required")} />
          <Checkbox label="Autorisation obtenue" checked={esBool.env_permit_obtained} onChange={toggle("env_permit_obtained")} />
          <Checkbox label="Étude d'impact (EIE) requise" checked={esBool.eia_required} onChange={toggle("eia_required")} />
          <Checkbox label="Étude d'impact (EIE) réalisée" checked={esBool.eia_done} onChange={toggle("eia_done")} />
        </div>
        <p className="subsection-label">Impacts environnementaux</p>
        <div className="form-grid two-col">
          <Select label="Gestion des déchets / effluents" value={esStr.waste_management} onChange={setStr("waste_management")} options={toOptions(FINANCE_LABELS.quality_level)} />
          <Select label="Usage eau / énergie" value={esStr.resource_use} onChange={setStr("resource_use")} options={toOptions(FINANCE_LABELS.quality_level)} />
          <Select label="Produits chimiques / pesticides" value={esStr.chemicals_pesticides} onChange={setStr("chemicals_pesticides")} options={toOptions(FINANCE_LABELS.quality_level)} />
          <Select label="Nuisances / émissions / pollution" value={esStr.nuisances_emissions} onChange={setStr("nuisances_emissions")} options={toOptions(FINANCE_LABELS.quality_level)} />
        </div>
        <p className="subsection-label">Impacts sociaux</p>
        <div className="form-grid two-col">
          <Select label="Conditions de travail" value={esStr.working_conditions} onChange={setStr("working_conditions")} options={toOptions(FINANCE_LABELS.quality_level)} />
          <Select label="Sécurité & santé au travail" value={esStr.occupational_safety} onChange={setStr("occupational_safety")} options={toOptions(FINANCE_LABELS.quality_level)} />
          <Select label="Risque travail des enfants / forcé" value={esStr.child_forced_labor_risk} onChange={setStr("child_forced_labor_risk")} options={toOptions(FINANCE_LABELS.risk_level)} />
          <Select label="Impact sur les communautés" value={esStr.community_impact} onChange={setStr("community_impact")} options={toOptions(FINANCE_LABELS.quality_level)} />
          <Select label="Enjeux fonciers / réinstallation" value={esStr.land_resettlement_risk} onChange={setStr("land_resettlement_risk")} options={toOptions(FINANCE_LABELS.risk_level)} />
        </div>
        <p className="subsection-label">Emplois & impact social</p>
        <div className="form-grid two-col">
          <Money label="Effectif actuel (nb employés)" value={numbers.workforce_count} onChange={set("workforce_count")} />
          <Money label="Emplois créés" value={numbers.jobs_created} onChange={set("jobs_created")} />
          <Money label="Emplois maintenus" value={numbers.jobs_maintained} onChange={set("jobs_maintained")} />
          <Money label="dont emplois féminins" value={numbers.jobs_women} onChange={set("jobs_women")} />
          <Money label="dont emplois jeunes" value={numbers.jobs_youth} onChange={set("jobs_youth")} />
        </div>
        <p className="subsection-label">Atténuation & synthèse</p>
        <div className="form-grid two-col">
          <Checkbox label="Plan d'action E&S exigé" checked={esBool.es_action_required} onChange={toggle("es_action_required")} />
          <Checkbox label="Assurances E&S (pollution / RC)" checked={esBool.es_insurance} onChange={toggle("es_insurance")} />
          <Select label="Niveau de risque E&S global" value={esStr.es_risk_level} onChange={setStr("es_risk_level")} options={toOptions(FINANCE_LABELS.risk_level)} />
        </div>
        <label className="field">
          <span>Plan d'action / mesures d'atténuation (PGES)</span>
          <textarea rows={2} value={esStr.es_mitigation_plan} onChange={(e) => setStr("es_mitigation_plan")(e.target.value)} />
        </label>
        <label className="field">
          <span>Commentaire E&S</span>
          <textarea rows={2} value={esStr.es_comment} onChange={(e) => setStr("es_comment")(e.target.value)} />
        </label>
        </FormSection>
        )}

        <FormSection
          id="fa-conclusion"
          icon={Calculator}
          title="Conclusion de l'analyste"
          description="Recommandation, synthèse structurée et pièces justificatives."
        >
        <Select
          label="Recommandation (obligatoire pour soumettre)"
          value={recommendation}
          onChange={setRecommendation}
          options={RECOMMENDATIONS}
        />
        <label className="field">
          <span>Points forts</span>
          <textarea
            rows={3}
            value={strengths}
            onChange={(e) => setStrengths(e.target.value)}
            placeholder="Atouts du dossier (capacité, garanties, historique…)"
          />
        </label>
        <label className="field">
          <span>Points de vigilance</span>
          <textarea
            rows={3}
            value={weaknesses}
            onChange={(e) => setWeaknesses(e.target.value)}
            placeholder="Risques identifiés, faiblesses…"
          />
        </label>
        <label className="field">
          <span>Conditions / recommandations proposées</span>
          <textarea
            rows={2}
            value={conditions}
            onChange={(e) => setConditions(e.target.value)}
            placeholder="Garanties additionnelles, plafond, périodicité…"
          />
        </label>
        {application.purpose_type === "OTHER" && <p className="muted small">{purposeTestText("OTHER")}</p>}
        <label className="field">
          <span>Avis / commentaire de synthèse</span>
          <textarea
            rows={4}
            value={comment}
            onChange={(e) => setComment(e.target.value)}
            placeholder={application.purpose_type === "OTHER" ? "Épreuve retenue pour cet objet, et conclusion" : "Conclusion générale de l'analyste…"}
          />
        </label>
        <p className="muted small">
          Le score interne (/100) est calculé automatiquement à partir de la
          grille de notation pondérée (capacité, endettement, structure,
          garanties, historique).
        </p>
        {detailText("monitoring_plan", "Suivi proposé : pièces à actualiser, fréquence des visites, indicateurs et engagements à surveiller")}
        <ConclusionFiles
          existing={initial?.documents}
          rows={conclusionFiles}
          onChange={setConclusionFiles}
        />
        </FormSection>

        {!!configuration.data?.forms?.analysis_fields.length && <FormSection id="fa-custom" icon={FileText} title="Informations complémentaires"><CustomFields definitions={configuration.data.forms.analysis_fields} value={customFields} onChange={setCustomFields} /></FormSection>}
        {error && <div className="form-error" style={{ order: 100000 }}>{error}</div>}
        <div className="credit-form-actions" style={{ order: 100001 }}>
          <Link className="btn btn-ghost" to={backTo}>
            Annuler
          </Link>
          <button type="button" className="btn btn-ghost" disabled={mutation.isPending} onClick={(event) => submit(event, true)}>
            {mutation.isPending ? "Enregistrement…" : "Enregistrer en brouillon"}
          </button>
          <button className="btn btn-primary" disabled={mutation.isPending}>
            {mutation.isPending
              ? "Enregistrement…"
              : mode === "edit" && !initial?.is_draft
                ? "Enregistrer les modifications"
                : "Enregistrer l'analyse"}
          </button>
        </div>
      </AnalysisContent>
    </form>
    </ProtectedAnalysisSections.Provider>
    </AnalysisPathContext.Provider>
    </AnalysisLayoutContext.Provider>
  );
}

function AnalysisContent({ children }: { children: ReactNode }) {
  const sections = useContext(AnalysisLayoutContext);
  const flattened: ReactNode[] = [];
  function flatten(nodes: ReactNode) {
    Children.forEach(nodes, (child) => {
      if (isValidElement<{ children?: ReactNode }>(child) && child.type === Fragment) flatten(child.props.children);
      else if (child != null && child !== false) flattened.push(child);
    });
  }
  flatten(children);
  const sectionId = (child: ReactNode) => isValidElement<{ id?: string }>(child) && child.type === FormSection ? child.props.id : undefined;
  const first = flattened.findIndex((child) => sectionId(child));
  const ordered = flattened.map((child, index) => ({ child, index })).sort((left, right) => {
    const rank = (entry: { child: ReactNode; index: number }) => {
      const id = sectionId(entry.child);
      if (!id) return entry.index < first ? -1000 + entry.index : 10000 + entry.index;
      return analysisSectionOrder(id, sections);
    };
    return rank(left) - rank(right);
  });
  return <div className="credit-form-main stack">{ordered.map(({ child, index }) => <Fragment key={sectionId(child) || `extra-${index}`}>{child}</Fragment>)}</div>;
}

function FormSection({
  id,
  icon: Icon,
  title,
  description,
  children,
}: {
  id: string;
  icon: LucideIcon;
  title: string;
  description?: string;
  children: ReactNode;
}) {
  const sections = useContext(AnalysisLayoutContext);
  const path = useContext(AnalysisPathContext);
  const protectedSections = useContext(ProtectedAnalysisSections);
  if (!sectionAllowed(id, path, protectedSections)) return null;
  const index = sections.findIndex((section) => section.id === id);
  if (index >= 0 && !sections[index].visible) return null;
  return (
    <section id={id} className="card form-section">
      <div className="card-title form-section-head">
        <span className="form-section-icon">
          <Icon size={18} />
        </span>
        <div className="form-section-heading">
          <span className="form-section-title">{title}</span>
          {description && (
            <span className="form-section-desc">{description}</span>
          )}
        </div>
      </div>
      <div className="card-body">{children}</div>
    </section>
  );
}

function DossierEmployment({ application }: { application: CreditApplication }) {
  const contract = application.contract_type
    ? CREDIT_LABELS.contract_type[application.contract_type] || application.contract_type
    : "";
  const rows: [string, string][] = [
    ["Profession", application.employment_profession || ""],
    ["Poste occupé", application.job_title || ""],
    ["Employeur", application.employer_name || ""],
    ["Secteur de l'employeur", application.employer_sector || ""],
    ["Type de contrat", contract],
    ["Fin du contrat", application.contract_type === "CDD" && application.contract_end_date ? application.contract_end_date.slice(0, 10).split("-").reverse().join("/") : ""],
    ["Ancienneté dans l'emploi", application.job_seniority_months != null ? `${application.job_seniority_months} mois` : ""],
    ["Ancienneté professionnelle", application.career_seniority_months != null ? `${application.career_seniority_months} mois` : ""],
    ["Domiciliation du salaire", application.employer_name || application.contract_type || application.salary_domiciliation ? (application.salary_domiciliation ? "Oui" : "Non") : ""],
  ].filter((row): row is [string, string] => Boolean(row[1]));
  if (rows.length === 0) return null;
  return (
    <>
      <p className="subsection-label">Déjà indiqué sur le dossier</p>
      <dl className="def-list two">
        {rows.map(([label, value]) => (
          <div key={label}><dt>{label}</dt><dd>{value}</dd></div>
        ))}
      </dl>
    </>
  );
}

function readInstitutionFlows(details: AnalysisDetails): { month: string; amount: string }[] {
  const value = details.institution_credit_flows;
  if (!Array.isArray(value)) return [];
  return value.map((row) => {
    const source = (row ?? {}) as Record<string, unknown>;
    return {
      month: source.month == null ? "" : String(source.month),
      amount: source.amount == null ? "" : String(source.amount),
    };
  });
}

function InstitutionFlows({
  rows,
  currency,
  onChange,
}: {
  rows: { month: string; amount: string }[];
  currency: string;
  onChange: (rows: { month: string; amount: string }[]) => void;
}) {
  return (
    <div className="stack">
      {rows.map((row, index) => (
        <div className="form-grid two-col" key={`${row.month}-${index}`}>
          <label className="field">
            <span>Mois</span>
            <input
              type="month"
              value={row.month}
              onChange={(event) => onChange(rows.map((item, itemIndex) => itemIndex === index ? { ...item, month: event.target.value } : item))}
            />
          </label>
          <Money
            label="Montant créditeur"
            value={row.amount}
            onChange={(value) => onChange(rows.map((item, itemIndex) => itemIndex === index ? { ...item, amount: value } : item))}
            cur={currency}
          />
          <button type="button" className="btn btn-ghost" onClick={() => onChange(rows.filter((_, itemIndex) => itemIndex !== index))}>Retirer</button>
        </div>
      ))}
      <button type="button" className="btn btn-ghost" onClick={() => onChange([...rows, { month: "", amount: "" }])}>Ajouter un mois</button>
    </div>
  );
}

function RecapItem({
  label,
  value,
  strong,
}: {
  label: string;
  value: string;
  strong?: boolean;
}) {
  return (
    <div className={`recap-item${strong ? " strong" : ""}`}>
      <span className="recap-label">{label}</span>
      <span className="recap-value">{value}</span>
    </div>
  );
}

type MoneyLine = { label: string; amount: string };

function readProductRows(details: AnalysisDetails): Record<string, string>[] {
  const value = details.products;
  if (!Array.isArray(value)) return [];
  return value.map((row) => {
    const source = (row ?? {}) as Record<string, unknown>;
    return Object.fromEntries(Object.entries(source).map(([key, content]) => [key, content == null ? "" : String(content)]));
  });
}

function stockInventoryTotal(rows: Record<string, string>[]): number | null {
  const values = rows.map(stockLine).map((line) => line.value).filter((value): value is number => value != null);
  if (!values.length) return null;
  return Math.round(values.reduce((total, value) => total + value, 0) * 100) / 100;
}

function stockLine(row: Record<string, string>) {
  const quantity = productAmount(row.quantity);
  const purchase = productAmount(row.unit_cost);
  const sale = productAmount(row.sale_price);
  return {
    value: quantity != null && purchase != null ? quantity * purchase : null,
    margin: quantity != null && purchase != null && sale != null ? (sale - purchase) * quantity : null,
    sales: quantity != null && sale != null ? quantity * sale : null,
  };
}

function StockMarginTable({
  rows,
  onChange,
  currency,
}: {
  rows: Record<string, string>[];
  onChange: (rows: Record<string, string>[]) => void;
  currency: string;
}) {
  function update(index: number, key: string, content: string) {
    const next = rows.slice();
    next[index] = { ...next[index], nature: next[index].nature || "RESOLD", [key]: content };
    onChange(next);
  }
  const lines = rows.map(stockLine);
  const values = lines.map((line) => line.value).filter((value): value is number => value != null);
  const margins = lines.flatMap((line) => line.margin != null && line.sales != null ? [[line.margin, line.sales] as const] : []);
  const totalValue = values.length ? values.reduce((total, value) => total + value, 0) : null;
  const totalMargin = margins.length ? margins.reduce((total, pair) => total + pair[0], 0) : null;
  const totalSales = margins.reduce((total, pair) => total + pair[1], 0);
  const marginRate = totalMargin != null && totalSales !== 0 ? (totalMargin / totalSales) * 100 : null;
  return (
    <div className="product-sheet">
      <div className="table-scroll">
        <table className="table">
          <thead>
            <tr>
              <th scope="col">Article / produit</th>
              <th scope="col">Unité de mesure</th>
              <th scope="col">Quantité</th>
              <th scope="col">Prix d&apos;achat</th>
              <th scope="col">Prix de vente</th>
              <th scope="col">Valeur</th>
              <th scope="col">Marge prévisionnelle brute</th>
              <th scope="col" aria-label="Retirer" />
            </tr>
          </thead>
          <tbody>
            {rows.map((row, index) => {
              const line = lines[index];
              return (
                <tr key={index}>
                  <td><input aria-label={`Article, ligne ${index + 1}`} type="text" value={row.name ?? ""} onChange={(event) => update(index, "name", event.target.value)} /></td>
                  <td><input aria-label={`Unité de mesure, ligne ${index + 1}`} type="text" value={row.unit ?? ""} onChange={(event) => update(index, "unit", event.target.value)} /></td>
                  <td><input aria-label={`Quantité, ligne ${index + 1}`} type="number" min={0} step="any" value={row.quantity ?? ""} onChange={(event) => update(index, "quantity", event.target.value)} /></td>
                  <td><input aria-label={`Prix d'achat, ligne ${index + 1}`} type="number" min={0} step="any" value={row.unit_cost ?? ""} onChange={(event) => update(index, "unit_cost", event.target.value)} /></td>
                  <td><input aria-label={`Prix de vente, ligne ${index + 1}`} type="number" min={0} step="any" value={row.sale_price ?? ""} onChange={(event) => update(index, "sale_price", event.target.value)} /></td>
                  <td className="num">{formatMoney(line.value, currency)}</td>
                  <td className="num">{formatMoney(line.margin, currency)}</td>
                  <td>
                    <button type="button" className="btn btn-ghost btn-icon" aria-label={`Retirer la ligne ${index + 1}`} onClick={() => onChange(rows.filter((_, rowIndex) => rowIndex !== index))}>
                      <Trash2 size={16} />
                    </button>
                  </td>
                </tr>
              );
            })}
          </tbody>
          <tfoot>
            <tr>
              <th scope="row" colSpan={5}>Valeur totale du stock</th>
              <td className="num">{formatMoney(totalValue, currency)}</td>
              <td />
              <td />
            </tr>
            <tr>
              <th scope="row" colSpan={5}>Marge prévisionnelle brute totale</th>
              <td />
              <td className="num">{formatMoney(totalMargin, currency)}</td>
              <td />
            </tr>
            <tr>
              <th scope="row" colSpan={5}>Taux de marge prévisionnelle</th>
              <td />
              <td className="num">{marginRate == null ? "—" : `${marginRate.toFixed(2)} %`}</td>
              <td />
            </tr>
          </tfoot>
        </table>
      </div>
      <button type="button" className="btn btn-ghost" onClick={() => onChange([...rows, { nature: "RESOLD", name: "", unit: "", quantity: "", unit_cost: "", sale_price: "" }])}>
        Ajouter
      </button>
    </div>
  );
}

const PURCHASE_KEYS = ["date", "product", "supplier", "quantity", "unit", "unit_price", "start", "end", "amount"] as const;

function readPurchaseRows(details: AnalysisDetails): Record<string, string>[] {
  const value = details.purchase_history;
  if (!Array.isArray(value)) return [];
  return value.map((row) => {
    const source = (row ?? {}) as Record<string, unknown>;
    return Object.fromEntries(PURCHASE_KEYS.map((key) => [key, source[key] == null ? "" : String(source[key])]));
  });
}

const BALANCE_ROWS = [
  { label: "Stock", currentKey: "activity_stock_value", previousKey: "activity_stock_prev", readOnly: false },
  { label: "Créances clients", currentKey: "activity_receivables", previousKey: "activity_receivables_prev", readOnly: true },
  { label: "Trésorerie de l'activité", currentKey: "activity_cash_available", previousKey: "activity_cash_prev", readOnly: false },
  { label: "Actifs productifs", currentKey: "activity_fixed_assets", previousKey: "activity_fixed_assets_prev", readOnly: false },
  { label: "Dettes fournisseurs", currentKey: "activity_supplier_debt", previousKey: "activity_supplier_debt_prev", readOnly: true },
] as const;

function detailValue(details: AnalysisDetails, key: string): string {
  const value = details[key];
  return typeof value === "string" ? value : "";
}

function lineVariation(current: unknown, previous: unknown): number | null {
  const now = presentAmount(current);
  const before = presentAmount(previous);
  if (now == null || before == null) return null;
  return Math.round((now - before) * 100) / 100;
}

function yearGap(current: string, previous: string): number | null {
  const now = presentAmount(current);
  const before = presentAmount(previous);
  if (now == null || before == null) return null;
  return Math.round((now - before) * 100) / 100;
}

function yearRate(current: string, previous: string, absoluteBase: boolean): number | null {
  const now = presentAmount(current);
  const before = presentAmount(previous);
  if (now == null || before == null || before === 0) return null;
  const base = absoluteBase ? Math.abs(before) : before;
  if (base === 0) return null;
  return Math.round(((now - before) / base) * 10000) / 100;
}

function percentText(value: number | null): string {
  if (value == null) return "—";
  return `${new Intl.NumberFormat("fr-FR", { minimumFractionDigits: 2, maximumFractionDigits: 2 }).format(value)} %`;
}

function PatrimonyComparison({
  numbers, details, currency, setNumber, setDetails, stockLocked = false,
}: {
  numbers: NumericState;
  details: AnalysisDetails;
  currency: string;
  setNumber: (key: NumericKey) => (value: string) => void;
  setDetails: (value: AnalysisDetails | ((current: AnalysisDetails) => AnalysisDetails)) => void;
  stockLocked?: boolean;
}) {
  const current = {
    stock: numbers.activity_stock_value,
    receivables: numbers.activity_receivables,
    cash: numbers.activity_cash_available,
    fixed: numbers.activity_fixed_assets,
    debt: numbers.activity_supplier_debt,
  };
  const previous = {
    stock: detailValue(details, "activity_stock_prev"),
    receivables: detailValue(details, "activity_receivables_prev"),
    cash: detailValue(details, "activity_cash_prev"),
    fixed: detailValue(details, "activity_fixed_assets_prev"),
    debt: detailValue(details, "activity_supplier_debt_prev"),
  };
  const reading = activityBalanceReading(current, previous);
  const household = householdPatrimonyTotal(details as Record<string, unknown>, [
    numbers.personal_savings, numbers.personal_real_estate_value,
    numbers.personal_vehicle_value, numbers.personal_productive_assets,
  ]);
  const combined = netPatrimony(reading.net, household);
  return (
    <>
      <p className="subsection-label">Bilan de l&apos;activité</p>
      <p className="muted small">Les créances et les dettes fournisseurs de la colonne N viennent des sections Ventes et Fournisseurs. Le stock d&apos;inventaire est repris tel quel. Seul N-1 se saisit ici, avec la trésorerie et les actifs productifs.</p>
      <div className="table-scroll">
        <table className="table">
          <thead>
            <tr>
              <th scope="col">Poste</th>
              <th scope="col">N</th>
              <th scope="col">N-1</th>
              <th scope="col">Variation</th>
            </tr>
          </thead>
          <tbody>
            {BALANCE_ROWS.map((row) => (
              <tr key={row.currentKey}>
                <th scope="row">{row.label}</th>
                <td>
                  {row.readOnly || (stockLocked && row.currentKey === "activity_stock_value") ? formatMoney(presentAmount(numbers[row.currentKey]), currency) : (
                    <input aria-label={`${row.label}, N`} type="number" min={0} step="any" value={numbers[row.currentKey]} onChange={(event) => setNumber(row.currentKey)(event.target.value)} />
                  )}
                </td>
                <td>
                  <input aria-label={`${row.label}, N-1`} type="number" min={0} step="any" value={detailValue(details, row.previousKey)} onChange={(event) => setDetails((next) => ({ ...next, [row.previousKey]: event.target.value }))} />
                </td>
                <td className="num">{formatMoney(lineVariation(numbers[row.currentKey], detailValue(details, row.previousKey)), currency)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <div className="finance-recap">
        <RecapItem label="Actif N" value={formatMoney(reading.assets, currency)} />
        <RecapItem label="Actif N-1" value={formatMoney(reading.assetsPrev, currency)} />
        <RecapItem label="Variation de l'actif" value={formatMoney(reading.assetsVariation, currency)} />
        <RecapItem label="Variation de l'actif (%)" value={percentText(reading.assetsRate)} />
        <RecapItem label="Délai clients" value={detailValue(details, "observed_client_payment_days").trim() === "" ? "—" : `${detailValue(details, "observed_client_payment_days")} jours`} />
        <RecapItem label="Délai fournisseurs" value={detailValue(details, "observed_supplier_payment_days").trim() === "" ? "—" : `${detailValue(details, "observed_supplier_payment_days")} jours`} />
        <RecapItem label="BFR N" value={formatMoney(reading.bfr, currency)} />
        <RecapItem label="BFR N-1" value={formatMoney(reading.bfrPrev, currency)} />
        <RecapItem label="Variation du BFR" value={formatMoney(reading.bfrVariation, currency)} />
        <RecapItem label="Situation nette N" value={formatMoney(reading.net, currency)} strong />
        <RecapItem label="Situation nette N-1" value={formatMoney(reading.netPrev, currency)} />
      </div>
      <p className="subsection-label subsection-split">Patrimoine du ménage</p>
      <div className="form-grid two-col">
        <Money label="Épargne disponible" value={numbers.personal_savings} onChange={setNumber("personal_savings")} cur={currency} />
        <Money label="Valeur immobilière nette" value={numbers.personal_real_estate_value} onChange={setNumber("personal_real_estate_value")} cur={currency} />
        <Money label="Valeur des véhicules" value={numbers.personal_vehicle_value} onChange={setNumber("personal_vehicle_value")} cur={currency} />
        <Money label="Actifs productifs du ménage" value={numbers.personal_productive_assets} onChange={setNumber("personal_productive_assets")} cur={currency} />
      </div>
      <MoneyLines
        rows={readMoneyLines(details, "household_assets")}
        onChange={(rows) => setDetails((next) => ({ ...next, household_assets: rows }))}
        addLabel="Ajouter un bien"
        currency={currency}
      />
      <div className="finance-recap">
        <RecapItem label="Total du ménage" value={formatMoney(household, currency)} />
        <RecapItem label="Patrimoine net" value={formatMoney(combined, currency)} strong />
      </div>
      <label className="field">
        <span>Autres détails</span>
        <textarea rows={3} value={detailValue(details, "patrimony_comment")} onChange={(event) => setDetails((next) => ({ ...next, patrimony_comment: event.target.value }))} />
      </label>
    </>
  );
}

function SalesPeriods({
  rows,
  mode,
  currency,
  onChange,
  amountLabel = "Chiffre d'affaires",
  totalLabel = "Chiffre d'affaires total",
  averageLabel = "CA moyen",
  monthlyLabel = "CA du mois",
  periodLocked = false,
  bounds,
}: {
  rows: Record<string, string>[];
  mode: string;
  currency: string;
  onChange: (rows: Record<string, string>[], mode: string) => void;
  amountLabel?: string;
  totalLabel?: string;
  averageLabel?: string;
  monthlyLabel?: string;
  periodLocked?: boolean;
  bounds?: { start: string; end: string };
}) {
  function update(index: number, key: string, content: string) {
    const next = rows.slice();
    next[index] = { ...next[index], [key]: content };
    onChange(next, mode);
  }
  const blank = { date: "", start: "", end: "", amount: "", appreciation: "" };
  const daily = mode === "DAY";
  const reading = salesPeriodReading(rows, mode, bounds);
  const span = (line: { start: string; end: string; amount: string } | null) => (
    line ? `${daily ? formatDate(line.start) : `${formatDate(line.start)} – ${formatDate(line.end)}`} · ${formatMoney(line.amount, currency)}` : "—"
  );
  const indicators = [
    { label: "Nombre de périodes", value: reading.count == null ? "—" : String(reading.count) },
    { label: totalLabel, value: reading.total == null ? "—" : formatMoney(reading.total, currency) },
    { label: averageLabel, value: reading.average == null ? "—" : formatMoney(reading.average, currency) },
    { label: "Jours couverts", value: reading.days == null ? "—" : String(reading.days) },
    { label: monthlyLabel, value: reading.monthly == null ? "—" : formatMoney(reading.monthly, currency) },
    { label: "Période la plus élevée", value: span(reading.high) },
    { label: "Période la plus faible", value: span(reading.low) },
    { label: "Appréciation dominante", value: reading.appreciation || "—" },
  ];
  const labelSpan = daily ? 1 : 2;
  return (
    <div className="product-sheet sales-periods">
      {!periodLocked && (
        <div className="form-grid two-col">
          <Select label="Période" value={mode} onChange={(value) => onChange(rows, value)} options={SALES_PERIODS} />
        </div>
      )}
      <div className="table-scroll">
            <table className="table">
              <thead>
                <tr>
                  {daily ? <th scope="col">Date</th> : <><th scope="col">Date de début</th><th scope="col">Date de fin</th></>}
                  <th scope="col">{amountLabel}</th>
                  <th scope="col">Appréciation</th>
                  <th scope="col" aria-label="Retirer" />
                </tr>
              </thead>
              <tbody>
                {rows.map((row, index) => (
                  <tr key={index}>
                    {daily ? (
                      <td><input aria-label={`Date, ligne ${index + 1}`} type="date" value={row.date ?? ""} onChange={(event) => update(index, "date", event.target.value)} /></td>
                    ) : (
                      <>
                        <td><input aria-label={`Date de début, ligne ${index + 1}`} type="date" value={row.start ?? ""} onChange={(event) => update(index, "start", event.target.value)} /></td>
                        <td><input aria-label={`Date de fin, ligne ${index + 1}`} type="date" value={row.end ?? ""} onChange={(event) => update(index, "end", event.target.value)} /></td>
                      </>
                    )}
                    <td><input aria-label={`${amountLabel}, ligne ${index + 1}`} type="number" min={0} step="any" value={row.amount ?? ""} onChange={(event) => update(index, "amount", event.target.value)} /></td>
                    <td>
                      <select aria-label={`Appréciation, ligne ${index + 1}`} value={row.appreciation ?? ""} onChange={(event) => update(index, "appreciation", event.target.value)}>
                        <option value="">—</option>
                        {SALES_APPRECIATIONS.map((item) => <option key={item.value} value={item.value}>{item.label}</option>)}
                      </select>
                    </td>
                    <td>
                      <button type="button" className="btn btn-ghost btn-icon" aria-label={`Retirer la ligne ${index + 1}`} onClick={() => onChange(rows.filter((_, rowIndex) => rowIndex !== index), mode)}>
                        <Trash2 size={16} />
                      </button>
                    </td>
                  </tr>
                ))}
              </tbody>
              <tfoot>
                {indicators.map((indicator) => (
                  <tr key={indicator.label}>
                    <th scope="row" colSpan={labelSpan}>{indicator.label}</th>
                    <td className="num" colSpan={2}>{indicator.value}</td>
                    <td />
                  </tr>
                ))}
              </tfoot>
            </table>
          </div>
      <button type="button" className="btn btn-ghost sales-periods-add" onClick={() => onChange([...rows, blank], mode)}>Ajouter</button>
    </div>
  );
}

function PurchaseHistory({
  rows,
  start,
  end,
  mode,
  currency,
  onChange,
  normalizeToMonth = false,
  windowLocked = false,
}: {
  rows: Record<string, string>[];
  start: string;
  end: string;
  mode: string;
  currency: string;
  onChange: (rows: Record<string, string>[], start: string, end: string) => void;
  normalizeToMonth?: boolean;
  windowLocked?: boolean;
}) {
  const periodMode = mode === "WEEK" || mode === "MONTH";
  function update(index: number, key: string, content: string) {
    const next = rows.slice();
    next[index] = { ...next[index], [key]: content };
    onChange(next, start, end);
  }
  const blank = { date: "", product: "", supplier: "", quantity: "", unit: "", unit_price: "", start: "", end: "", amount: "" };
  const reading = purchaseHistoryReading(rows, start, end, mode);
  const indicators: { label: string; value: string }[] = periodMode ? [
    { label: "Achats de la période", value: reading.periodTotal == null ? "—" : formatMoney(reading.periodTotal, currency) },
    ...(normalizeToMonth ? [{ label: "Achats du mois", value: reading.monthly == null ? "—" : formatMoney(reading.monthly, currency) }] : []),
    { label: "Nombre de périodes", value: reading.count == null ? "—" : String(reading.count) },
    { label: "Montant moyen de la période", value: reading.average == null ? "—" : formatMoney(reading.average, currency) },
    { label: "Dernière période", value: reading.periodLastDate ? `${formatDate(reading.periodLastDate)} · ${formatMoney(reading.periodLastAmount, currency)}` : "—" },
  ] : [
    { label: "Achats de la période", value: reading.periodTotal == null ? "—" : formatMoney(reading.periodTotal, currency) },
    ...(normalizeToMonth ? [{ label: "Achats du mois", value: reading.monthly == null ? "—" : formatMoney(reading.monthly, currency) }] : []),
    { label: "Nombre d'achats", value: reading.count == null ? "—" : String(reading.count) },
    { label: "Achat moyen", value: reading.average == null ? "—" : formatMoney(reading.average, currency) },
    { label: "Approvisionnements par mois", value: reading.perMonth ?? "—" },
    { label: "Dernier achat de la période", value: reading.periodLastDate ? `${formatDate(reading.periodLastDate)} · ${formatMoney(reading.periodLastAmount, currency)}` : "—" },
    { label: "Nombre de fournisseurs", value: reading.supplierCount == null ? "—" : String(reading.supplierCount) },
    { label: "Principal fournisseur", value: reading.mainSupplier ? `${reading.mainSupplier}${reading.mainShare == null ? "" : ` · ${reading.mainShare} %`}` : "—" },
  ];
  return (
    <div className="product-sheet">
      {!windowLocked && (
        <div className="form-grid two-col">
          <label className="field">
            <span>Début de la période</span>
            <input type="date" value={start} onChange={(event) => onChange(rows, event.target.value, end)} />
          </label>
          <label className="field">
            <span>Fin de la période</span>
            <input type="date" value={end} onChange={(event) => onChange(rows, start, event.target.value)} />
          </label>
        </div>
      )}
      <div className="table-scroll">
        <table className="table">
          <thead>
            <tr>
              {periodMode ? (
                <>
                  <th scope="col">Début</th>
                  <th scope="col">Fin</th>
                  <th scope="col">Montant des achats</th>
                </>
              ) : (
                <>
                  <th scope="col">Date</th>
                  <th scope="col">Produit</th>
                  <th scope="col">Fournisseur</th>
                  <th scope="col">Quantité</th>
                  <th scope="col">Unité</th>
                  <th scope="col">Prix unitaire</th>
                  <th scope="col">Montant</th>
                </>
              )}
              <th scope="col" aria-label="Retirer" />
            </tr>
          </thead>
          <tbody>
            {rows.map((row, index) => (
              <tr key={index}>
                {periodMode ? (
                  <>
                    <td><input aria-label={`Début de l'achat, ligne ${index + 1}`} type="date" value={row.start ?? ""} onChange={(event) => update(index, "start", event.target.value)} /></td>
                    <td><input aria-label={`Fin de l'achat, ligne ${index + 1}`} type="date" value={row.end ?? ""} onChange={(event) => update(index, "end", event.target.value)} /></td>
                    <td><input aria-label={`Montant des achats, ligne ${index + 1}`} type="number" min={0} step="any" value={row.amount ?? ""} onChange={(event) => update(index, "amount", event.target.value)} /></td>
                  </>
                ) : (
                  <>
                    <td><input aria-label={`Date d'achat, ligne ${index + 1}`} type="date" value={row.date ?? ""} onChange={(event) => update(index, "date", event.target.value)} /></td>
                    <td><input aria-label={`Produit acheté, ligne ${index + 1}`} type="text" value={row.product ?? ""} onChange={(event) => update(index, "product", event.target.value)} /></td>
                    <td><input aria-label={`Fournisseur de l'achat, ligne ${index + 1}`} type="text" value={row.supplier ?? ""} onChange={(event) => update(index, "supplier", event.target.value)} /></td>
                    <td><input aria-label={`Quantité achetée, ligne ${index + 1}`} type="number" min={0} step="any" value={row.quantity ?? ""} onChange={(event) => update(index, "quantity", event.target.value)} /></td>
                    <td><input aria-label={`Unité, ligne ${index + 1}`} type="text" value={row.unit ?? ""} onChange={(event) => update(index, "unit", event.target.value)} /></td>
                    <td><input aria-label={`Prix unitaire, ligne ${index + 1}`} type="number" min={0} step="any" value={row.unit_price ?? ""} onChange={(event) => update(index, "unit_price", event.target.value)} /></td>
                    <td className="num">{formatMoney(purchaseLineAmount(row), currency)}</td>
                  </>
                )}
                <td>
                  <button type="button" className="btn btn-ghost btn-icon" aria-label={`Retirer la ligne ${index + 1}`} onClick={() => onChange(rows.filter((_, rowIndex) => rowIndex !== index), start, end)}>
                    <Trash2 size={16} />
                  </button>
                </td>
              </tr>
            ))}
          </tbody>
          <tfoot>
            {indicators.map((indicator) => (
              <tr key={indicator.label}>
                <th scope="row" colSpan={periodMode ? 2 : 6}>{indicator.label}</th>
                <td className="num">{indicator.value}</td>
                <td />
              </tr>
            ))}
          </tfoot>
        </table>
      </div>
      <button type="button" className="btn btn-ghost" onClick={() => onChange([...rows, blank], start, end)}>Ajouter</button>
    </div>
  );
}

const SUPPLIER_PAYMENT_KEYS = ["date", "supplier", "amount", "payment_mode", "start", "end", "period_amount"] as const;

function readSupplierPaymentRows(details: AnalysisDetails): Record<string, string>[] {
  const value = details.supplier_payments;
  if (!Array.isArray(value)) return [];
  return value.map((row) => {
    const source = (row ?? {}) as Record<string, unknown>;
    return Object.fromEntries(SUPPLIER_PAYMENT_KEYS.map((key) => [key, source[key] == null ? "" : String(source[key])]));
  });
}

function SupplierPayments({
  rows,
  mode,
  start,
  end,
  currency,
  onChange,
}: {
  rows: Record<string, string>[];
  mode: string;
  start: string;
  end: string;
  currency: string;
  onChange: (rows: Record<string, string>[]) => void;
}) {
  const periodMode = mode === "WEEK" || mode === "MONTH";
  function update(index: number, key: string, content: string) {
    const next = rows.slice();
    next[index] = { ...next[index], [key]: content };
    onChange(next);
  }
  const blank = { date: "", supplier: "", amount: "", payment_mode: "", start: "", end: "", period_amount: "" };
  const reading = supplierPaymentReading(rows, mode, start, end);
  const indicators = periodMode ? [
    { label: "Total payé", value: reading.total == null ? "—" : formatMoney(reading.total, currency) },
    { label: "Nombre de périodes", value: reading.count == null ? "—" : String(reading.count) },
    { label: "Montant moyen de la période", value: reading.average == null ? "—" : formatMoney(reading.average, currency) },
    { label: "Dernière période", value: reading.lastDate ? `${formatDate(reading.lastDate)} · ${formatMoney(reading.lastAmount, currency)}` : "—" },
  ] : [
    { label: "Total payé", value: reading.total == null ? "—" : formatMoney(reading.total, currency) },
    { label: "Nombre de paiements", value: reading.count == null ? "—" : String(reading.count) },
    { label: "Paiement moyen", value: reading.average == null ? "—" : formatMoney(reading.average, currency) },
    { label: "Dernier paiement", value: reading.lastDate ? `${formatDate(reading.lastDate)} · ${formatMoney(reading.lastAmount, currency)}` : "—" },
  ];
  return (
    <div className="product-sheet">
      <div className="table-scroll">
        <table className="table">
          <thead>
            <tr>
              {periodMode ? (
                <>
                  <th scope="col">Début</th>
                  <th scope="col">Fin</th>
                  <th scope="col">Montant des paiements</th>
                </>
              ) : (
                <>
                  <th scope="col">Date</th>
                  <th scope="col">Fournisseur</th>
                  <th scope="col">Montant</th>
                  <th scope="col">Mode de paiement</th>
                </>
              )}
              <th scope="col" aria-label="Retirer" />
            </tr>
          </thead>
          <tbody>
            {rows.map((row, index) => (
              <tr key={index}>
                {periodMode ? (
                  <>
                    <td><input aria-label={`Début du paiement, ligne ${index + 1}`} type="date" value={row.start ?? ""} onChange={(event) => update(index, "start", event.target.value)} /></td>
                    <td><input aria-label={`Fin du paiement, ligne ${index + 1}`} type="date" value={row.end ?? ""} onChange={(event) => update(index, "end", event.target.value)} /></td>
                    <td><input aria-label={`Montant des paiements, ligne ${index + 1}`} type="number" min={0} step="any" value={row.period_amount ?? ""} onChange={(event) => update(index, "period_amount", event.target.value)} /></td>
                  </>
                ) : (
                  <>
                    <td><input aria-label={`Date du paiement, ligne ${index + 1}`} type="date" value={row.date ?? ""} onChange={(event) => update(index, "date", event.target.value)} /></td>
                    <td><input aria-label={`Fournisseur payé, ligne ${index + 1}`} type="text" value={row.supplier ?? ""} onChange={(event) => update(index, "supplier", event.target.value)} /></td>
                    <td><input aria-label={`Montant payé, ligne ${index + 1}`} type="number" min={0} step="any" value={row.amount ?? ""} onChange={(event) => update(index, "amount", event.target.value)} /></td>
                    <td>
                      <select aria-label={`Mode de paiement, ligne ${index + 1}`} value={row.payment_mode ?? ""} onChange={(event) => update(index, "payment_mode", event.target.value)}>
                        <option value="">—</option>
                        <option value="CASH">Espèces</option>
                        <option value="MOBILE">Mobile Money</option>
                        <option value="TRANSFER">Virement</option>
                        <option value="CHEQUE">Chèque</option>
                      </select>
                    </td>
                  </>
                )}
                <td>
                  <button type="button" className="btn btn-ghost btn-icon" aria-label={`Retirer le paiement ${index + 1}`} onClick={() => onChange(rows.filter((_, rowIndex) => rowIndex !== index))}>
                    <Trash2 size={16} />
                  </button>
                </td>
              </tr>
            ))}
          </tbody>
          <tfoot>
            {indicators.map((indicator) => (
              <tr key={indicator.label}>
                <th scope="row" colSpan={2}>{indicator.label}</th>
                <td className="num" colSpan={periodMode ? 1 : 2}>{indicator.value}</td>
                <td />
              </tr>
            ))}
          </tfoot>
        </table>
      </div>
      <button type="button" className="btn btn-ghost" onClick={() => onChange([...rows, blank])}>Ajouter</button>
    </div>
  );
}

const SUPPLIER_KEYS = ["name", "place", "product", "share", "amount", "payment_mode", "delay_days"] as const;

function readSupplierRows(details: AnalysisDetails): Record<string, string>[] {
  const value = details.suppliers;
  if (!Array.isArray(value)) return [];
  return value.map((row) => {
    const source = (row ?? {}) as Record<string, unknown>;
    return Object.fromEntries(SUPPLIER_KEYS.map((key) => [key, source[key] == null ? "" : String(source[key])]));
  });
}

function SupplierTable({
  rows,
  onChange,
}: {
  rows: Record<string, string>[];
  onChange: (rows: Record<string, string>[]) => void;
}) {
  function update(index: number, key: string, content: string) {
    const next = rows.slice();
    next[index] = { ...next[index], [key]: content };
    onChange(next);
  }
  const blank = { name: "", place: "", product: "", share: "", amount: "", payment_mode: "", delay_days: "" };
  return (
    <div className="product-sheet">
      <div className="table-scroll">
        <table className="table">
          <thead>
            <tr>
              <th scope="col">Fournisseur</th>
              <th scope="col">Lieu</th>
              <th scope="col">Produit principal</th>
              <th scope="col">Part (%)</th>
              <th scope="col">Montant</th>
              <th scope="col">Paiement</th>
              <th scope="col">Délai (jours)</th>
              <th scope="col" aria-label="Retirer" />
            </tr>
          </thead>
          <tbody>
            {rows.map((row, index) => (
              <tr key={index}>
                <td><input aria-label={`Fournisseur, ligne ${index + 1}`} type="text" value={row.name ?? ""} onChange={(event) => update(index, "name", event.target.value)} /></td>
                <td><input aria-label={`Lieu, ligne ${index + 1}`} type="text" value={row.place ?? ""} onChange={(event) => update(index, "place", event.target.value)} /></td>
                <td><input aria-label={`Produit principal, ligne ${index + 1}`} type="text" value={row.product ?? ""} onChange={(event) => update(index, "product", event.target.value)} /></td>
                <td><input aria-label={`Part, ligne ${index + 1}`} type="number" min={0} max={100} step="any" value={row.share ?? ""} onChange={(event) => update(index, "share", event.target.value)} /></td>
                <td><input aria-label={`Montant, ligne ${index + 1}`} type="number" min={0} step="any" value={row.amount ?? ""} onChange={(event) => update(index, "amount", event.target.value)} /></td>
                <td>
                  <select aria-label={`Paiement, ligne ${index + 1}`} value={row.payment_mode ?? ""} onChange={(event) => update(index, "payment_mode", event.target.value)}>
                    <option value="">—</option>
                    <option value="CASH">Comptant</option>
                    <option value="CREDIT">À crédit</option>
                  </select>
                </td>
                <td><input aria-label={`Délai, ligne ${index + 1}`} type="number" min={0} step={1} value={row.delay_days ?? ""} onChange={(event) => update(index, "delay_days", event.target.value)} /></td>
                <td>
                  <button type="button" className="btn btn-ghost btn-icon" aria-label={`Retirer la ligne ${index + 1}`} onClick={() => onChange(rows.filter((_, rowIndex) => rowIndex !== index))}>
                    <Trash2 size={16} />
                  </button>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <button type="button" className="btn btn-ghost" onClick={() => onChange([...rows, blank])}>Ajouter</button>
    </div>
  );
}

function readMoneyLines(details: AnalysisDetails, key: string): MoneyLine[] {
  const value = details[key];
  if (!Array.isArray(value)) return [];
  return value.map((row) => ({
    label: String(row.label ?? ""),
    amount: row.amount == null ? "" : String(row.amount),
  }));
}

type ActivityLine = { label: string; turnover: string; expenses: string };

function readActivityLines(details: AnalysisDetails): ActivityLine[] {
  const value = details.extra_activities;
  if (!Array.isArray(value)) return [];
  return value.map((row) => ({
    label: String(row.label ?? ""),
    turnover: row.turnover == null ? "" : String(row.turnover),
    expenses: row.expenses == null ? "" : String(row.expenses),
  }));
}

function completeActivityNet(rows: ActivityLine[], positiveWeight = 100) {
  return rows.reduce((sum, row) => {
    if (!row.label.trim() || row.turnover.trim() === "" || row.expenses.trim() === "") return sum;
    const turnover = Number(row.turnover);
    const expenses = Number(row.expenses);
    if (!Number.isFinite(turnover) || !Number.isFinite(expenses)) return sum;
    const net = turnover - expenses;
    return sum + (net > 0 ? net * positiveWeight / 100 : net);
  }, 0);
}

function ActivityLines({
  rows,
  onChange,
  currency,
  canAdd = true,
}: {
  rows: ActivityLine[];
  onChange: (rows: ActivityLine[]) => void;
  currency: string;
  canAdd?: boolean;
}) {
  if (!canAdd && rows.length === 0) return null;
  return (
    <div className="stack" style={{ marginTop: "0.75rem" }}>
      <p className="subsection-label">Autre activité</p>
      {rows.length > 0 && <p className="muted small">Indiquez les recettes et les charges de chaque activité. Saisissez zéro si le montant est nul.</p>}
      {rows.map((row, index) => (
        <div
          key={index}
          className="form-grid"
          style={{ gridTemplateColumns: "minmax(0, 1fr) 180px 180px auto", alignItems: "end" }}
        >
          <label className="field">
            <span>Libellé</span>
            <input
              value={row.label}
              onChange={(event) => {
                const next = rows.slice();
                next[index] = { ...row, label: event.target.value };
                onChange(next);
              }}
            />
          </label>
          <Money
            label="Recettes"
            value={row.turnover}
            onChange={(turnover) => {
              const next = rows.slice();
              next[index] = { ...row, turnover };
              onChange(next);
            }}
            cur={currency}
          />
          <Money
            label="Charges"
            value={row.expenses}
            onChange={(expenses) => {
              const next = rows.slice();
              next[index] = { ...row, expenses };
              onChange(next);
            }}
            cur={currency}
          />
          <button
            type="button"
            className="btn btn-ghost btn-icon"
            aria-label="Retirer l'activité"
            onClick={() => onChange(rows.filter((_, item) => item !== index))}
          >
            <Trash2 size={16} />
          </button>
        </div>
      ))}
      {canAdd && (
        <button
          type="button"
          className="btn btn-ghost"
          onClick={() => onChange([...rows, { label: "", turnover: "", expenses: "" }])}
        >
          Ajouter une activité
        </button>
      )}
    </div>
  );
}

function completeLineTotal(rows: MoneyLine[]) {
  return rows.reduce((sum, row) => {
    if (!row.label.trim() || row.amount.trim() === "") return sum;
    const amount = Number(row.amount);
    return Number.isFinite(amount) ? sum + amount : sum;
  }, 0);
}

function flattenErrors(errors: Record<string, unknown>, prefix = ""): string[] {
  return Object.entries(errors).flatMap(([key, value]) => {
    const label = prefix
      ? `${prefix} — ${FIELD_LABELS[key] ?? key}`
      : (FIELD_LABELS[key] ?? key);
    if (Array.isArray(value)) return [`${label} : ${value.join(", ")}`];
    if (value && typeof value === "object") {
      return flattenErrors(value as Record<string, unknown>, label);
    }
    return [`${label} : ${String(value)}`];
  });
}

function MoneyLines({
  rows,
  onChange,
  addLabel,
  currency,
}: {
  rows: MoneyLine[];
  onChange: (rows: MoneyLine[]) => void;
  addLabel: string;
  currency: string;
}) {
  return (
    <div className="stack" style={{ marginTop: "0.75rem" }}>
      {rows.map((row, index) => (
        <div
          key={index}
          className="form-grid"
          style={{ gridTemplateColumns: "minmax(0, 1fr) 180px auto", alignItems: "end" }}
        >
          <label className="field">
            <span>Libellé</span>
            <input
              value={row.label}
              onChange={(event) => {
                const next = rows.slice();
                next[index] = { ...row, label: event.target.value };
                onChange(next);
              }}
            />
          </label>
          <Money
            label="Montant"
            value={row.amount}
            onChange={(amount) => {
              const next = rows.slice();
              next[index] = { ...row, amount };
              onChange(next);
            }}
            cur={currency}
          />
          <button
            type="button"
            className="btn btn-ghost btn-icon"
            aria-label="Retirer la ligne"
            onClick={() => onChange(rows.filter((_, item) => item !== index))}
          >
            <Trash2 size={16} />
          </button>
        </div>
      ))}
      <button
        type="button"
        className="btn btn-ghost btn-sm"
        onClick={() => onChange([...rows, { label: "", amount: "" }])}
      >
        <Plus size={16} /> {addLabel}
      </button>
    </div>
  );
}

function Money({
  label,
  value,
  onChange,
  type = "number",
  signed = false,
}: {
  label: string;
  value: string;
  onChange: (v: string) => void;
  type?: string;
  cur?: string;
  signed?: boolean;
}) {
  return (
    <label className="field">
      <span>{label}</span>
      <input
        type={type}
        min={type === "number" && !signed ? 0 : undefined}
        step={type === "number" ? "any" : undefined}
        value={value}
        onChange={(e) => onChange(e.target.value)}
      />
    </label>
  );
}

function DayField({
  label,
  value,
  onChange,
}: {
  label: string;
  value: string;
  onChange: (value: string) => void;
}) {
  return (
    <label className="field">
      <span>{label}</span>
      <input type="number" min={0} step={1} value={value} onChange={(event) => onChange(event.target.value)} />
    </label>
  );
}

function Text({
  label,
  value,
  onChange,
}: {
  label: string;
  value: string;
  onChange: (v: string) => void;
}) {
  return (
    <label className="field">
      <span>{label}</span>
      <input
        type="text"
        value={value}
        onChange={(e) => onChange(e.target.value)}
      />
    </label>
  );
}

function Checkbox({
  label,
  checked,
  onChange,
}: {
  label: string;
  checked: boolean;
  onChange: (v: boolean) => void;
}) {
  return (
    <label className="field checkbox-field">
      <span className="checkbox-inline">
        <input
          type="checkbox"
          checked={checked}
          onChange={(e) => onChange(e.target.checked)}
        />
        {label}
      </span>
    </label>
  );
}

function Select({
  label,
  value,
  onChange,
  options,
}: {
  label: string;
  value: string;
  onChange: (v: string) => void;
  options: { value: string; label: string }[];
}) {
  return (
    <label className="field">
      <span>{label}</span>
      <select value={value} onChange={(e) => onChange(e.target.value)}>
        <option value="">— Sélectionner —</option>
        {options.map((o) => (
          <option key={o.value} value={o.value}>
            {o.label}
          </option>
        ))}
      </select>
    </label>
  );
}

type ConclusionFile = { label: string; file: File | null };

function conclusionFileError(rows: ConclusionFile[]): string | null {
  for (let index = 0; index < rows.length; index += 1) {
    const label = rows[index].label.trim();
    const hasFile = Boolean(rows[index].file);
    if (!label && !hasFile) continue;
    if (!label || !hasFile) return `Ligne ${index + 1} : indiquez le libellé et le fichier.`;
  }
  return null;
}

function ConclusionFiles({
  existing,
  rows,
  onChange,
}: {
  existing?: FinancialAnalysis["documents"];
  rows: ConclusionFile[];
  onChange: (next: ConclusionFile[]) => void;
}) {
  return (
    <div className="stack" style={{ marginTop: "0.75rem" }}>
      {!!existing?.length && (
        <div className="doc-row">
          {existing.map((document) => (
            <a key={document.id} className="doc-chip" href={document.file} target="_blank" rel="noreferrer">
              <ExternalLink size={13} />
              {document.label || "Document"}
            </a>
          ))}
        </div>
      )}
      {rows.map((row, index) => (
        <div
          key={index}
          className="form-grid"
          style={{ gridTemplateColumns: "minmax(0, 1fr) minmax(0, 1fr) auto", alignItems: "end" }}
        >
          <label className="field">
            <span>Libellé</span>
            <input
              value={row.label}
              onChange={(event) => {
                const next = rows.slice();
                next[index] = { ...row, label: event.target.value };
                onChange(next);
              }}
            />
          </label>
          <label className="field">
            <span>Scan</span>
            <input
              type="file"
              accept="image/*,application/pdf"
              onChange={(event) => {
                const next = rows.slice();
                next[index] = { ...row, file: event.target.files?.[0] ?? null };
                onChange(next);
              }}
            />
            {row.file && <em className="muted small">{row.file.name}</em>}
          </label>
          <button
            type="button"
            className="btn btn-ghost btn-icon"
            aria-label="Retirer la ligne"
            onClick={() => onChange(rows.filter((_, item) => item !== index))}
          >
            <Trash2 size={16} />
          </button>
        </div>
      ))}
      <button
        type="button"
        className="btn btn-ghost btn-sm"
        onClick={() => onChange([...rows, { label: "", file: null }])}
      >
        <Plus size={16} /> Ajouter un fichier
      </button>
    </div>
  );
}

function moneyText(value: unknown): string | null {
  if (value == null || String(value).trim() === "") return null;
  const number = Number(value);
  if (!Number.isFinite(number)) return null;
  return (Math.round(number * 100) / 100).toFixed(2);
}

function planMonthlyTotals(details: AnalysisDetails): { inflows: string; outflows: string } | null {
  const rows = details.cashflow;
  if (!Array.isArray(rows)) return null;
  const usable = rows.filter((row) => {
    const source = (row ?? {}) as Record<string, unknown>;
    return ["inflows", "outflows", "investment"].some((key) => String(source[key] ?? "").trim() !== "");
  });
  if (!usable.length) return null;
  const average = (keys: string[]) => {
    const total = usable.reduce((sum, row) => {
      const source = (row ?? {}) as Record<string, unknown>;
      return sum + keys.reduce((part, key) => {
        const raw = String(source[key] ?? "").trim();
        const number = raw === "" ? 0 : Number(raw);
        return part + (Number.isFinite(number) ? number : 0);
      }, 0);
    }, 0);
    return (Math.round((total / usable.length) * 100) / 100).toFixed(2);
  };
  return { inflows: average(["inflows"]), outflows: average(["outflows", "investment"]) };
}

function lastHistoryPeriod(details: AnalysisDetails): {
  turnover: string | null;
  result: string | null;
  period: string;
  cashflow: string | null;
  equity: string | null;
} | null {
  const filled = readHistoryRows(details).filter((row) => row.turnover.trim() !== "" || row.net_result.trim() !== "");
  if (!filled.length) return null;
  const last = filled[filled.length - 1];
  const turnover = moneyText(last.turnover);
  const result = moneyText(last.net_result);
  if (turnover == null && result == null) return null;
  return {
    turnover,
    result,
    period: last.period,
    cashflow: moneyText(last.cashflow),
    equity: moneyText(last.equity),
  };
}

function ForecastAmounts({ numbers, set, currency, plan }: {
  numbers: NumericState;
  set: (key: NumericKey) => (value: string) => void;
  currency: string;
  plan: { inflows: string; outflows: string } | null;
}) {
  const inflow = plan ? Number(plan.inflows) : Number(numbers.projected_monthly_inflows);
  const outflow = plan ? Number(plan.outflows) : Number(numbers.projected_monthly_outflows);
  const inflowKnown = Number.isFinite(inflow) && (plan != null || numbers.projected_monthly_inflows.trim() !== "");
  const outflowKnown = Number.isFinite(outflow) && (plan != null || numbers.projected_monthly_outflows.trim() !== "");
  const surplus = !inflowKnown && !outflowKnown ? null : (inflowKnown ? inflow : 0) - (outflowKnown ? outflow : 0);
  return (
    <>
      {plan ? (
        <div className="finance-recap">
          <RecapItem label="Encaissements mensuels, moyenne du plan" value={formatMoney(plan.inflows, currency)} />
          <RecapItem label="Sorties mensuelles hors dette, moyenne du plan" value={formatMoney(plan.outflows, currency)} />
        </div>
      ) : (
        <div className="form-grid two-col">
          <Money label="Encaissements prévisionnels mensuels" value={numbers.projected_monthly_inflows} onChange={set("projected_monthly_inflows")} cur={currency} />
          <Money label="Sorties de trésorerie prévisionnelles mensuelles" value={numbers.projected_monthly_outflows} onChange={set("projected_monthly_outflows")} cur={currency} />
        </div>
      )}
      <div className="finance-recap">
        <RecapItem label="Solde de trésorerie prévisionnel mensuel" value={formatMoney(surplus, currency)} strong />
      </div>
      {plan && <p className="muted small">Le plan mensuel est la seule saisie. Les deux totaux en sont la moyenne. Le service de la dette n&apos;y est pas remis : il est déjà dans les crédits en cours.</p>}
    </>
  );
}

const HISTORY_KEYS = ["period", "turnover", "net_result", "cashflow", "equity", "comment"] as const;

function readHistoryRows(details: AnalysisDetails): Record<(typeof HISTORY_KEYS)[number], string>[] {
  const value = details.history;
  if (!Array.isArray(value)) return [];
  return value.map((row) => {
    const source = (row ?? {}) as Record<string, unknown>;
    return {
      period: source.period == null ? "" : String(source.period),
      turnover: source.turnover == null ? "" : String(source.turnover),
      net_result: source.net_result == null ? "" : String(source.net_result),
      cashflow: source.cashflow == null ? "" : String(source.cashflow),
      equity: source.equity == null ? "" : String(source.equity),
      comment: source.comment == null ? "" : String(source.comment),
    };
  });
}

function HistorySheet({
  rows,
  onChange,
}: {
  rows: Record<(typeof HISTORY_KEYS)[number], string>[];
  onChange: (rows: Record<(typeof HISTORY_KEYS)[number], string>[]) => void;
}) {
  const blank = { period: "", turnover: "", net_result: "", cashflow: "", equity: "", comment: "" };
  function update(index: number, key: (typeof HISTORY_KEYS)[number], value: string) {
    const next = rows.slice();
    next[index] = { ...next[index], [key]: value };
    onChange(next);
  }
  return (
    <div className="product-sheet sales-periods">
      <p className="subsection-label">Périodes antérieures</p>
      <div className="table-scroll result-period-table">
        <table className="table">
          <thead>
            <tr>
              <th scope="col">Période</th>
              <th scope="col">Chiffre d&apos;affaires</th>
              <th scope="col">Résultat</th>
              <th scope="col">Cash-flow</th>
              <th scope="col">Capitaux propres</th>
              <th scope="col">Commentaire</th>
              <th scope="col" aria-label="Retirer" />
            </tr>
          </thead>
          <tbody>
            {rows.map((row, index) => (
              <tr key={index}>
                <td><input aria-label={`Période, ligne ${index + 1}`} value={row.period} onChange={(event) => update(index, "period", event.target.value)} /></td>
                <td><input aria-label={`Chiffre d'affaires, ligne ${index + 1}`} type="number" min={0} step="any" value={row.turnover} onChange={(event) => update(index, "turnover", event.target.value)} /></td>
                <td><input aria-label={`Résultat, ligne ${index + 1}`} type="number" step="any" value={row.net_result} onChange={(event) => update(index, "net_result", event.target.value)} /></td>
                <td><input aria-label={`Cash-flow, ligne ${index + 1}`} type="number" step="any" value={row.cashflow} onChange={(event) => update(index, "cashflow", event.target.value)} /></td>
                <td><input aria-label={`Capitaux propres, ligne ${index + 1}`} type="number" step="any" value={row.equity} onChange={(event) => update(index, "equity", event.target.value)} /></td>
                <td><input aria-label={`Commentaire, ligne ${index + 1}`} value={row.comment} onChange={(event) => update(index, "comment", event.target.value)} /></td>
                <td>
                  <button type="button" className="btn btn-ghost btn-icon" aria-label={`Retirer la période ${index + 1}`} onClick={() => onChange(rows.filter((_, rowIndex) => rowIndex !== index))}>
                    <Trash2 size={16} />
                  </button>
                </td>
              </tr>
            ))}
            {!rows.length && (
              <tr>
                <td colSpan={7}>Aucune période antérieure. Ajoutez le mois ou la campagne comparable.</td>
              </tr>
            )}
          </tbody>
        </table>
      </div>
      <button type="button" className="btn btn-ghost sales-periods-add" onClick={() => onChange([...rows, blank])}>Ajouter une période</button>
    </div>
  );
}

function marginRate(result: string, turnover: string): number | null {
  const net = presentAmount(result);
  const sales = presentAmount(turnover);
  if (net == null || sales == null || sales === 0) return null;
  return Math.round((net / sales) * 10000) / 100;
}

function signedMeasure(value: number | null, unit: "%" | "pts"): string {
  if (value == null) return "—";
  const text = new Intl.NumberFormat("fr-FR", { signDisplay: "exceptZero", minimumFractionDigits: 2, maximumFractionDigits: 2 }).format(value);
  return `${text} ${unit}`;
}

function movementSentence(rate: number | null, subject: string): string | null {
  if (rate == null) return null;
  if (rate > 0.5) return `${subject} progresse de ${percentText(rate)}.`;
  if (rate < -0.5) return `${subject} recule de ${percentText(Math.abs(rate))}.`;
  return `${subject} est stable.`;
}

function YearStudy({
  currency,
  currentLabel,
  previousLabel,
  currentTurnover,
  currentResult,
  previousTurnover,
  previousResult,
  rows,
  cashflow,
  equity,
}: {
  currency: string;
  currentLabel: string;
  previousLabel: string;
  currentTurnover: string;
  currentResult: string;
  previousTurnover: string;
  previousResult: string;
  rows: Record<(typeof HISTORY_KEYS)[number], string>[];
  cashflow: string | null;
  equity: string | null;
}) {
  const turnoverRate = yearRate(currentTurnover, previousTurnover, false);
  const resultRate = yearRate(currentResult, previousResult, true);
  const marginNow = marginRate(currentResult, currentTurnover);
  const marginBefore = marginRate(previousResult, previousTurnover);
  const marginGap = marginNow == null || marginBefore == null ? null : Math.round((marginNow - marginBefore) * 100) / 100;
  const previousKnown = presentAmount(previousTurnover) != null || presentAmount(previousResult) != null;
  const currentKnown = presentAmount(currentTurnover) != null || presentAmount(currentResult) != null;
  const moneyRows = [
    { label: "Chiffre d'affaires", current: currentTurnover, previous: previousTurnover, rate: turnoverRate },
    { label: "Résultat de l'activité", current: currentResult, previous: previousResult, rate: resultRate },
  ];
  const filled = rows.filter((row) => row.turnover.trim() !== "" || row.net_result.trim() !== "");
  let priorTurnover: string | null = null;
  let priorResult: string | null = null;
  const trend = filled.map((row) => {
    const line = {
      period: row.period.trim() || "Période",
      turnover: row.turnover,
      result: row.net_result,
      turnoverRate: priorTurnover == null ? null : yearRate(row.turnover, priorTurnover, false),
      resultRate: priorResult == null ? null : yearRate(row.net_result, priorResult, true),
    };
    priorTurnover = row.turnover.trim() === "" ? priorTurnover : row.turnover;
    priorResult = row.net_result.trim() === "" ? priorResult : row.net_result;
    return line;
  });
  const reading = (() => {
    if (!previousKnown) return "Ajoutez le chiffre d'affaires et le résultat d'une période de même durée. La comparaison se calcule ensuite.";
    if (!currentKnown) return "N-1 est saisi. Le chiffre d'affaires de la période analysée viendra des ventes datées.";
    const sentences = [
      movementSentence(turnoverRate, "Le chiffre d'affaires"),
      movementSentence(resultRate, "Le résultat"),
    ].filter((sentence): sentence is string => sentence != null);
    if (marginNow != null && marginBefore != null && marginGap != null) {
      sentences.push(`La marge sur chiffre d'affaires passe de ${percentText(marginBefore)} à ${percentText(marginNow)} (${signedMeasure(marginGap, "pts")}).`);
      if (turnoverRate != null && turnoverRate > 0 && marginGap <= -5) {
        sentences.push("Le volume augmente et la marge se contracte d'au moins 5 points : le prix de vente, les achats et les prélèvements du ménage sont à revoir.");
      }
    }
    return sentences.join(" ");
  })();
  return (
    <>
      {trend.length > 1 && (
        <>
          <p className="subsection-label subsection-split">Trajectoire des périodes saisies</p>
          <div className="table-scroll result-period-table">
            <table className="table">
              <thead>
                <tr>
                  <th scope="col">Période</th>
                  <th scope="col">Chiffre d&apos;affaires</th>
                  <th scope="col">Variation</th>
                  <th scope="col">Résultat</th>
                  <th scope="col">Variation</th>
                </tr>
              </thead>
              <tbody>
                {trend.map((line, index) => (
                  <tr key={`${line.period}-${index}`}>
                    <th scope="row">{line.period}</th>
                    <td className="num">{formatMoney(presentAmount(line.turnover), currency)}</td>
                    <td className="num">{signedMeasure(line.turnoverRate, "%")}</td>
                    <td className="num">{formatMoney(presentAmount(line.result), currency)}</td>
                    <td className="num">{signedMeasure(line.resultRate, "%")}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </>
      )}
      <p className="subsection-label subsection-split">Période analysée face à N-1</p>
      <div className="table-scroll result-period-table">
        <table className="table">
          <thead>
            <tr>
              <th scope="col">Poste</th>
              <th scope="col">{currentLabel}</th>
              <th scope="col">{previousLabel}</th>
              <th scope="col">Écart</th>
              <th scope="col">Variation</th>
            </tr>
          </thead>
          <tbody>
            {moneyRows.map((row) => (
              <tr key={row.label}>
                <th scope="row">{row.label}</th>
                <td className="num">{formatMoney(presentAmount(row.current), currency)}</td>
                <td className="num">{formatMoney(presentAmount(row.previous), currency)}</td>
                <td className="num">{formatMoney(yearGap(row.current, row.previous), currency)}</td>
                <td className="num">{signedMeasure(row.rate, "%")}</td>
              </tr>
            ))}
            <tr>
              <th scope="row">Marge sur chiffre d&apos;affaires</th>
              <td className="num">{percentText(marginNow)}</td>
              <td className="num">{percentText(marginBefore)}</td>
              <td className="num">{signedMeasure(marginGap, "pts")}</td>
              <td className="num">{marginGap == null ? "—" : "en points"}</td>
            </tr>
          </tbody>
        </table>
      </div>
      <p className="muted small">{reading}</p>
      {(cashflow || equity) && (
        <>
          <div className="finance-recap">
            {cashflow && <RecapItem label="Cash-flow N-1" value={formatMoney(cashflow, currency)} />}
            {equity && <RecapItem label="Capitaux propres N-1" value={formatMoney(equity, currency)} />}
          </div>
          <p className="muted small">Ces deux montants décrivent N-1. La trésorerie et le patrimoine de la période analysée restent dans leurs sections.</p>
        </>
      )}
    </>
  );
}

function PreviousPeriodAmounts({ history, numbers, set, currency, turnoverLabel, resultLabel }: {
  history: { turnover: string | null; result: string | null } | null;
  numbers: NumericState;
  set: (key: NumericKey) => (value: string) => void;
  currency: string;
  turnoverLabel: string;
  resultLabel: string;
}) {
  if (history) {
    return (
      <>
        <div className="finance-recap">
          <RecapItem label={turnoverLabel} value={formatMoney(history.turnover, currency)} />
          <RecapItem label={resultLabel} value={formatMoney(history.result, currency)} />
        </div>
        <p className="muted small">Ces montants sont la dernière ligne chiffrée de l&apos;historique. Ils ne se ressaisissent pas à côté.</p>
      </>
    );
  }
  return (
    <div className="form-grid two-col">
      <Money label={turnoverLabel} value={numbers.turnover_prev} onChange={set("turnover_prev")} cur={currency} />
      <Money label={resultLabel} value={numbers.net_result_prev} onChange={set("net_result_prev")} cur={currency} signed />
    </div>
  );
}
