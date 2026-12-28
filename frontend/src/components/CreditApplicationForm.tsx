import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Link } from "react-router-dom";
import {
  Banknote,
  Briefcase,
  ClipboardList,
  ExternalLink,
  FileText,
  History,
  Home,
  Images,
  NotebookPen,
  Paperclip,
  Plus,
  ShieldCheck,
  Store,
  Trash2,
  UploadCloud,
  Users,
  Wallet,
  type LucideIcon,
} from "lucide-react";
import {
  useMemo,
  useState,
  useEffect,
  type FormEvent,
  type ReactNode,
} from "react";

import { api } from "@/api/client";
import { allCbsReferences } from "@/api/cbs";
import type { EffectiveConfiguration } from "@/api/configuration";
import {
  CLIENT_LABELS,
  type Agency,
  type CbsCatalogItem,
  type ChecklistItem,
  type Client,
  type ClientReceivedCredits,
  type CreditApplication,
  type CreditDocument,
  type CreditProduct,
  type ExternalBankAccount,
  type Paginated,
} from "@/api/types";
import {
  ClientAutocomplete,
  clientOptionLabel,
} from "@/components/ClientAutocomplete";
import { useAuth } from "@/auth/AuthContext";
import { formatDate, formatMoney } from "@/components/ui";
import { financedShare } from "@/components/financingPlan";

const PERIODICITY_FALLBACK = [
  { value: "DAILY", label: "Journalier" },
  { value: "WEEKLY", label: "Hebdomadaire" },
  { value: "BIMONTHLY", label: "Bimensuelle" },
  { value: "MONTHLY", label: "Mensuelle" },
  { value: "QUARTERLY", label: "Trimestrielle" },
  { value: "SEMIANNUAL", label: "Semestrielle" },
  { value: "ANNUAL", label: "Annuelle" },
];
const MECHANISM_FALLBACK = [
  { value: "DEGRESSIVE", label: "Amortissement dégressif" },
  { value: "IN_FINE", label: "In fine (capital à terme)" },
  { value: "BULLET", label: "Remboursement unique (bullet)" },
];
const CURRENCIES_FALLBACK = [
  { value: "XOF", label: "F CFA (XOF)" },
  { value: "XAF", label: "F CFA (XAF)" },
  { value: "EUR", label: "Euro (EUR)" },
  { value: "USD", label: "Dollar US (USD)" },
  { value: "GNF", label: "Franc guinéen (GNF)" },
  { value: "MAD", label: "Dirham marocain (MAD)" },
];
const TAX_REGIME = [
  { value: "SYNTHETIC", label: "Impôt synthétique" },
  { value: "REAL", label: "Régime réel" },
  { value: "SPECIFIC_EXEMPTION", label: "Exonérations spécifiques" },
  { value: "INFORMAL", label: "Secteur informel" },
];
const CATCHMENT = [
  { value: "LOCAL", label: "Local" },
  { value: "NATIONAL", label: "National" },
  { value: "EXPORT", label: "Export" },
];
const PREMISES = [
  { value: "OWNER", label: "Propriétaire" },
  { value: "TENANT", label: "Locataire" },
];
const HOUSING = [
  { value: "OWNER", label: "Propriétaire" },
  { value: "TENANT", label: "Locataire" },
  { value: "HOSTED", label: "Hébergé" },
];
const ACTIVITY_PREMISES = [
  ...HOUSING,
  { value: "STALL", label: "Étal ou marché" },
  { value: "ITINERANT", label: "Ambulant, sans local fixe" },
  { value: "FAMILY_LAND", label: "Terre ou exploitation familiale" },
];
const ACTIVITY_NATURE = [
  { value: "TRADE", label: "Commerce" },
  { value: "CRAFT", label: "Transformation ou artisanat" },
  { value: "SERVICE", label: "Service" },
  { value: "AGRICULTURE", label: "Agriculture ou élevage" },
  { value: "OTHER", label: "Autre" },
];
const ACTIVITY_OPERATION = [
  { value: "SOLO", label: "Seul" },
  { value: "FAMILY", label: "Avec une aide familiale" },
  { value: "EMPLOYEES", label: "Avec des salariés" },
];
const ACTIVITY_AUTHORIZATION = [
  { value: "NONE", label: "Aucune" },
  { value: "PATENT", label: "Patente" },
  { value: "STALL_RIGHT", label: "Droit de place" },
  { value: "OTHER", label: "Autre" },
];
const EARNING_PATHS = [
  { value: "SALARIE", label: "Salarié" },
  { value: "INDEPENDANT", label: "Activité" },
  { value: "MIXTE", label: "Les deux" },
];
const MARITAL_REGIMES = [
  { value: "COMMUNITY", label: "Communauté" },
  { value: "SEPARATION", label: "Séparation de biens" },
  { value: "OTHER", label: "Autre" },
];
const YES_NO = [
  { value: "true", label: "Oui" },
  { value: "false", label: "Non" },
];

const TEXT_KEYS = [
  "product", "agency", "currency",
  "amount_requested", "amount_proposed", "interest_rate",
  "fees_rate", "mandatory_savings_rate",
  "periodicity", "duration_months", "first_due_date",
  "repayment_mechanism", "purpose_type", "financing_object", "purpose",
  "project_total_cost", "personal_contribution",
  "verified_contribution", "confirmed_cofinancing", "funding_evidence", "funding_verified_on",
  "activity_start_date", "exact_address", "clientele",
  "tax_regime",
  "avg_client_payment_days", "avg_supplier_payment_days",
  "catchment_area",
  "premises_status",
  "employer_name", "contract_type", "contract_end_date", "dependents_count",
  "earning_path", "marital_regime", "spouse_has_income", "children_count",
  "housing_status", "housing_seniority_months",
  "employer_address", "employer_phone", "employer_sector",
  "employment_profession", "job_title",
  "job_seniority_months", "career_seniority_months",
  "activity_name", "activity_trade", "activity_sector",
  "activity_premises_status", "activity_ifu", "activity_rccm", "activity_ninea",
  "activity_nature", "activity_offer", "activity_operation",
  "activity_supply", "activity_authorization", "activity_authorization_ref",
  "client_account_number", "relationship_start_date",
  "avg_monthly_credit_movements",
  "special_conditions", "suspensive_conditions",
  "beneficial_owner", "pep_details",
] as const;

type TextKey = (typeof TEXT_KEYS)[number];
type TextState = Record<TextKey, string>;

const BOOL_KEYS = [
  "salary_domiciliation",
  "is_pep",
] as const;
type BoolKey = (typeof BOOL_KEYS)[number];
type BoolState = Record<BoolKey, boolean>;

// Champs texte libres où une valeur vide est valide côté backend (blank=True).
const TEXT_ONLY_KEYS = new Set<string>([
  "purpose", "exact_address", "clientele", "activity_offer", "activity_supply", "activity_authorization_ref",
  "activity_ifu", "activity_rccm", "activity_ninea",
  "employer_name", "client_account_number",
  "special_conditions",
  "suspensive_conditions", "beneficial_owner", "pep_details",
]);

const PROFILE_ALWAYS = new Set<TextKey>([
  "earning_path", "marital_regime", "spouse_has_income", "children_count",
  "housing_status", "housing_seniority_months",
  "employer_name", "employer_address", "employer_phone", "employer_sector",
  "employment_profession", "job_title",
  "contract_type", "contract_end_date", "job_seniority_months", "career_seniority_months",
  "activity_name", "activity_trade", "activity_sector",
  "activity_premises_status", "activity_ifu", "activity_rccm", "activity_ninea",
  "activity_nature", "activity_offer", "activity_operation",
  "activity_supply", "activity_authorization", "activity_authorization_ref", "tax_regime", "exact_address",
  "activity_start_date",
]);

const CONTRACT_TYPES = [
  { value: "CDI", label: "CDI" },
  { value: "CDD", label: "CDD" },
  { value: "CIVIL_SERVANT", label: "Fonctionnaire" },
  { value: "DAILY", label: "Journalier" },
  { value: "INDEPENDENT", label: "Indépendant" },
  { value: "RETIRED", label: "Retraité" },
  { value: "OTHER", label: "Autre" },
];
const PURPOSE_TYPES = [
  { value: "WORKING_CAPITAL", label: "Fonds de roulement" },
  { value: "EQUIPMENT", label: "Investissement / équipement" },
  { value: "STOCK", label: "Achat de stock" },
  { value: "REAL_ESTATE", label: "Immobilier" },
  { value: "TREASURY", label: "Trésorerie" },
  { value: "CONSUMPTION", label: "Consommation" },
  { value: "OTHER", label: "Autre" },
];

/** Vision code → PurposeType FinFlow (aligné backend ref_sync._PURPOSE_HINTS) */
const PURPOSE_TYPES_CORPORATE = new Set(
  PURPOSE_TYPES.filter((p) => p.value !== "CONSUMPTION").map((p) => p.value),
);
const PURPOSE_TYPES_INDIVIDUAL = new Set([
  "WORKING_CAPITAL",
  "STOCK",
  "CONSUMPTION",
  "REAL_ESTATE",
  "EQUIPMENT",
  "TREASURY",
  "OTHER",
]);

const CHECKLIST_COMMON = ["Justificatif de domicile"];
function individualChecklist(earningPath: string) {
  return earningPath === "INDEPENDANT" ? [] : ["Attestation de travail"];
}
const CHECKLIST_CORPORATE = [
  "Statuts de la société",
  "PV autorisant l'emprunt",
];
/** Déjà jointes sur la fiche client, dans le prêt ou dans l'analyse. */
const COLLECTED_ELSEWHERE = new Set([
  "pièce d'identité",
  "lettre de demande",
  "relevés bancaires (6 mois)",
  "justificatifs de revenus / bulletins de salaire",
  "rccm",
  "ifu / ninea",
  "états financiers (2 derniers exercices)",
]);

function collectedElsewhere(label: string) {
  return COLLECTED_ELSEWHERE.has(label.trim().toLowerCase());
}

const emptyText = (): TextState =>
  ({
    ...Object.fromEntries(TEXT_KEYS.map((k) => [k, ""])),
    currency: "XOF",
    periodicity: "MONTHLY",
    duration_months: "12",
  }) as TextState;

const FIELD_LABELS: Record<string, string> = {
  client: "Client",
  product: "Type de crédit",
  agency: "Agence",
  currency: "Devise",
  amount_requested: "Montant demandé",
  amount_proposed: "Montant proposé",
  interest_rate: "Taux d'intérêt",
  fees_rate: "Frais de dossier",
  mandatory_savings_rate: "Épargne obligatoire (% du capital à chaque échéance)",
  periodicity: "Périodicité",
  duration_months: "Durée du crédit",
  first_due_date: "Date de première échéance",
  repayment_mechanism: "Mécanisme de remboursement",
  purpose: "Détails de la demande",
  request_letter_scan: "Scan de la lettre de demande",
  activity_start_date: "Date de création",
  exact_address: "Adresse exacte",
  clientele: "Clientèle",
  tax_regime: "Régime fiscal",
  avg_client_payment_days: "Délai moyen paiement clients",
  avg_supplier_payment_days: "Délai moyen paiement fournisseurs",
  catchment_area: "Zone de chalandise",
  premises_status: "Statut d'occupation des locaux",
  purpose_type: "Objet du financement",
  financing_object: "Objet de financement CBS",
  project_total_cost: "Coût total du projet",
  personal_contribution: "Apport personnel",
  employer_name: "Employeur",
  contract_type: "Type de contrat",
  contract_end_date: "Date de fin du contrat",
  dependents_count: "Personnes à charge",
  earning_path: "Parcours",
  marital_regime: "Régime matrimonial",
  spouse_has_income: "Le conjoint a un revenu",
  children_count: "Enfants à charge",
  housing_status: "Statut du logement",
  housing_seniority_months: "Ancienneté dans le logement",
  employer_address: "Adresse de l'employeur",
  employer_phone: "Téléphone de l'employeur",
  employer_sector: "Secteur de l'employeur",
  employment_profession: "Profession",
  job_title: "Poste occupé",
  job_seniority_months: "Ancienneté dans l'emploi",
  career_seniority_months: "Ancienneté professionnelle",
  activity_name: "Nom de l'activité",
  activity_trade: "Métier",
  activity_sector: "Secteur de l'activité",
  activity_premises_status: "Statut du local d'activité",
  activity_ifu: "IFU de l'activité",
  activity_rccm: "RCCM de l'activité",
  activity_ninea: "NINEA",
  activity_nature: "Nature de l'activité",
  activity_offer: "Offre principale",
  activity_operation: "Mode d'exploitation",
  activity_supply: "Approvisionnement",
  activity_authorization: "Autorisation d'exercer",
  activity_authorization_ref: "Référence de l'autorisation",
  spouse_first_name: "Prénom du conjoint",
  spouse_phone: "Téléphone du conjoint",
  spouse_profession: "Profession du conjoint",
  client_account_number: "Numéro de compte",
  relationship_start_date: "Début de la relation",
  avg_monthly_credit_movements: "Mouvements créditeurs mensuels moyens",
  special_conditions: "Conditions particulières",
  suspensive_conditions: "Conditions suspensives",
  beneficial_owner: "Bénéficiaire effectif",
  pep_details: "Explication",
};

const REQUIRED_FIELDS: { key: string; label: string }[] = [
  { key: "client", label: FIELD_LABELS.client },
  { key: "product", label: FIELD_LABELS.product },
  { key: "amount_requested", label: FIELD_LABELS.amount_requested },
  { key: "duration_months", label: FIELD_LABELS.duration_months },
];

const PERIODS_PER_YEAR: Record<string, number> = {
  DAILY: 360,
  WEEKLY: 52,
  BIMONTHLY: 24,
  MONTHLY: 12,
  QUARTERLY: 4,
  SEMIANNUAL: 2,
  ANNUAL: 1,
};

function computeLastDueDate(
  firstDue: string,
  periodicity: string,
  durationMonths: number,
  periodsPerYearMap: Record<string, number> = PERIODS_PER_YEAR,
): string {
  if (!firstDue || !periodicity || !durationMonths) return "";
  const perYear = periodsPerYearMap[periodicity];
  if (!perYear) return "";
  const count = Math.max(1, Math.ceil((durationMonths * perYear) / 12));
  const steps = count - 1;
  const d = new Date(firstDue);
  if (Number.isNaN(d.getTime())) return "";
  if (periodicity === "DAILY") d.setUTCDate(d.getUTCDate() + steps);
  else if (periodicity === "WEEKLY") d.setUTCDate(d.getUTCDate() + steps * 7);
  else if (periodicity === "BIMONTHLY") d.setUTCDate(d.getUTCDate() + steps * 15);
  else {
    const monthsMap: Record<string, number> = {
      MONTHLY: 1,
      QUARTERLY: 3,
      SEMIANNUAL: 6,
      ANNUAL: 12,
    };
    const months = monthsMap[periodicity] ?? Math.max(1, Math.round(12 / perYear));
    const requestedDay = d.getUTCDate();
    d.setUTCDate(1);
    d.setUTCMonth(d.getUTCMonth() + steps * months + 1, 0);
    d.setUTCDate(Math.min(requestedDay, d.getUTCDate()));
  }
  return d.toISOString().slice(0, 10);
}

function textFromApp(app: CreditApplication): TextState {
  const state = emptyText();
  for (const key of TEXT_KEYS) {
    const value = (app as unknown as Record<string, unknown>)[key];
    state[key] = value === null || value === undefined ? "" : String(value);
  }
  state.financing_object = app.financing_object || app.cbs_refs?.financing_object?.id || "";
  return state;
}

type AccountDraft = {
  key: string;
  id: string;
  institution_name: string;
  opened_on: string;
  account_number: string;
  credit_movement_count: string;
  credit_movement_volume: string;
  statement: string;
  file: File | null;
};

function accountDraft(account: ExternalBankAccount): AccountDraft {
  return {
    key: account.id,
    id: account.id,
    institution_name: account.institution_name || "",
    opened_on: account.opened_on || "",
    account_number: account.account_number || "",
    credit_movement_count: account.credit_movement_count == null ? "" : String(account.credit_movement_count),
    credit_movement_volume: account.credit_movement_volume == null ? "" : String(account.credit_movement_volume),
    statement: account.statement || "",
    file: null,
  };
}

function emptyAccount(): AccountDraft {
  return {
    key: `new-${Date.now()}-${Math.random().toString(16).slice(2)}`,
    id: "",
    institution_name: "",
    opened_on: "",
    account_number: "",
    credit_movement_count: "",
    credit_movement_volume: "",
    statement: "",
    file: null,
  };
}

function writeKey() {
  // getRandomValues est aussi disponible sur les installations intranet HTTP.
  return Array.from(crypto.getRandomValues(new Uint8Array(16)), (byte) => byte.toString(16).padStart(2, "0")).join("");
}

export function CreditApplicationForm({
  initial,
  defaultClientId,
  onCreated,
  onCancel,
}: {
  initial?: CreditApplication;
  defaultClientId?: string;
  onCreated: (app: CreditApplication) => void;
  onCancel: () => void;
}) {
  const qc = useQueryClient();
  const { user, activeTenant } = useAuth();
  const isEdit = !!initial;
  const [client, setClient] = useState(initial?.client ?? defaultClientId ?? "");
  const [text, setText] = useState<TextState>(
    initial ? textFromApp(initial) : emptyText(),
  );
  const [bools, setBools] = useState<BoolState>(() => {
    const src = initial as unknown as Record<string, unknown> | undefined;
    return Object.fromEntries(
      BOOL_KEYS.map((k) => [k, Boolean(src?.[k])]),
    ) as BoolState;
  });
  const [checklist, setChecklist] = useState<ChecklistItem[]>(
    (initial?.document_checklist ?? []).filter((item) => !collectedElsewhere(item.label)),
  );
  const [newItem, setNewItem] = useState("");
  const [letter, setLetter] = useState<File | null>(null);
  const [registrationScans, setRegistrationScans] = useState<{
    activity_ifu_scan: File | null;
    activity_rccm_scan: File | null;
    activity_ninea_scan: File | null;
  }>({ activity_ifu_scan: null, activity_rccm_scan: null, activity_ninea_scan: null });
  const [stockPhotos, setStockPhotos] = useState<File[]>([]);
  // Scans en attente d'envoi, indexés par libellé de pièce.
  const [pendingFiles, setPendingFiles] = useState<Record<string, File>>({});
  const [savedApplication, setSavedApplication] = useState<CreditApplication | null>(null);
  const [submissionKey] = useState(writeKey);
  const [uploadKeys] = useState(() => new Map<string, { file: File; key: string }>());
  // Pièces déjà scannées (mode édition), indexées par libellé.
  const [documents, setDocuments] = useState<CreditDocument[]>(
    initial?.documents ?? [],
  );
  const [externalAccounts, setExternalAccounts] = useState(() =>
    (initial?.external_accounts ?? []).map(accountDraft),
  );
  const [extraFees, setExtraFees] = useState<
    { key: string; label: string; mode: "PERCENT" | "AMOUNT"; value: string }[]
  >(() =>
    (initial?.extra_fees ?? []).map((f, i) => ({
      key: f.id || `fee-${i}`,
      label: f.label,
      mode: f.mode === "PERCENT" ? "PERCENT" : "AMOUNT",
      value: f.value ?? "",
    })),
  );
  const [error, setError] = useState<string | null>(null);

  const docByLabel = useMemo(() => {
    const map: Record<string, CreditDocument> = {};
    for (const doc of documents) if (doc.label) map[doc.label] = doc;
    return map;
  }, [documents]);

  const { data: products } = useQuery({
    queryKey: ["credit-products"],
    queryFn: async () =>
      (await api.get<Paginated<CreditProduct>>("/credit-products/")).data,
  });

  const { data: agencies } = useQuery({
    queryKey: ["agencies"],
    queryFn: async () =>
      (await api.get<Paginated<Agency>>("/agencies/", { params: { page_size: 100 } }))
        .data,
  });

  const { data: periodicities } = useQuery({
    queryKey: ["loan-periodicities", activeTenant],
    queryFn: async () =>
      (
        await api.get<Paginated<CbsCatalogItem>>("/loan-periodicities/", {
          params: { is_active: true, page_size: 100 },
        })
      ).data,
  });

  const { data: repaymentMethods } = useQuery({
    queryKey: ["repayment-methods", activeTenant],
    queryFn: async () =>
      (
        await api.get<Paginated<CbsCatalogItem>>("/repayment-methods/", {
          params: { is_active: true, page_size: 100 },
        })
      ).data,
  });

  const { data: currencies } = useQuery({
    queryKey: ["currencies", activeTenant],
    queryFn: async () =>
      (
        await api.get<Paginated<CbsCatalogItem>>("/currencies/", {
          params: { is_active: true, page_size: 100 },
        })
      ).data,
  });

  const financingObjectsQuery = useQuery({
    queryKey: ["financing-objects", activeTenant],
    queryFn: () => allCbsReferences<CbsCatalogItem>("/financing-objects/", { is_active: true }),
  });
  const financingObjects = financingObjectsQuery.data ?? [];
  const financingObjectOptions = useMemo(
    () => financingObjects
      .filter((row) => row.cbs_code.trim())
      .map((row) => ({ value: row.id, label: `${row.label} — ${row.cbs_code}` })),
    [financingObjects],
  );

  const periodicityOptions = useMemo(() => {
    const rows = periodicities?.results ?? [];
    if (!rows.length) return PERIODICITY_FALLBACK;
    return rows.map((r) => ({
      value: r.code,
      label: r.cbs_code ? `${r.label} (${r.cbs_code})` : r.label,
    }));
  }, [periodicities]);

  const mechanismOptions = useMemo(() => {
    const rows = repaymentMethods?.results ?? [];
    if (!rows.length) return MECHANISM_FALLBACK;
    return rows.map((r) => ({
      value: r.code,
      label: r.label,
    }));
  }, [repaymentMethods]);

  const currencyOptions = useMemo(() => {
    const rows = currencies?.results ?? [];
    if (!rows.length) return CURRENCIES_FALLBACK;
    return rows.map((r) => ({
      value: r.code,
      label: r.cbs_code ? `${r.label} (${r.cbs_code})` : r.label,
    }));
  }, [currencies]);

  const periodsPerYear = useMemo(() => {
    const map: Record<string, number> = { ...PERIODS_PER_YEAR };
    for (const row of periodicities?.results ?? []) {
      if (row.periods_per_year) map[row.code] = row.periods_per_year;
    }
    return map;
  }, [periodicities]);

  const selectedClientQuery = useQuery({
    queryKey: ["client", client],
    enabled: !!client,
    queryFn: async () => (await api.get<Client>(`/clients/${client}/`)).data,
  });
  const selectedClient = selectedClientQuery.data;
  const [spouse, setSpouse] = useState({ first: "", phone: "", profession: "" });
  const [spouseClientId, setSpouseClientId] = useState("");
  useEffect(() => {
    if (!selectedClient || selectedClient.id === spouseClientId) return;
    setSpouse({
      first: selectedClient.spouse_first_name || "",
      phone: selectedClient.spouse_phone || "",
      profession: selectedClient.spouse_profession || "",
    });
    setSpouseClientId(selectedClient.id);
  }, [selectedClient, spouseClientId]);

  const clientType = selectedClient?.client_type ?? initial?.client_type;
  const isCorporate = clientType === "CORPORATE";
  const isGroupement = clientType === "PROFESSIONAL";
  const isLegalEntity = isCorporate || isGroupement;
  const isIndividual = clientType === "INDIVIDUAL";
  const showTypedSections = !!clientType;
  const configuration = useQuery({
    queryKey: ["credit-configuration-context", initial?.id, text.product, text.agency, clientType],
    enabled: !!text.product && !!clientType,
    queryFn: async () => {
      const unchangedContext = initial?.id && text.product === initial.product && (text.agency || "") === (initial.agency || "") && client === initial.client;
      return (await api.get<EffectiveConfiguration>(unchangedContext ? `/credit-applications/${initial.id}/configuration/` : "/credit-applications/configuration-context/", {
        params: unchangedContext ? {} : { product: text.product, agency: text.agency, client_type: clientType },
      })).data;
    },
  });

  const purposeOptions = useMemo(() => {
    const allowed = isLegalEntity
      ? PURPOSE_TYPES_CORPORATE
      : isIndividual
        ? PURPOSE_TYPES_INDIVIDUAL
        : null;
    return PURPOSE_TYPES.filter((p) => !allowed || allowed.has(p.value));
  }, [isLegalEntity, isIndividual]);

  const canPickAgency =
    user?.is_group_level || user?.data_scope === "TENANT";

  // Sections de navigation, filtrées selon le type de client.
  const navSections = useMemo(
    () =>
      [
        { id: "sec-conditions", icon: Banknote, label: "Conditions du crédit", show: true },
        { id: "sec-financing", icon: Wallet, label: "Plan de financement", show: showTypedSections },
        { id: "sec-activity", icon: Store, label: isGroupement ? "Activité du groupement" : "Activité de l'entreprise", show: showTypedSections && isLegalEntity },
        { id: "sec-market", icon: Users, label: "Environnement commercial", show: showTypedSections && isLegalEntity },
        { id: "sec-applicant", icon: Briefcase, label: "Profil du demandeur", show: showTypedSections && isIndividual },
        { id: "sec-banking", icon: History, label: "Comptes hors institution", show: showTypedSections },
        { id: "sec-compliance", icon: ShieldCheck, label: "Conformité (LBC-FT)", show: showTypedSections },
        { id: "sec-special", icon: NotebookPen, label: "Conditions particulières", show: showTypedSections },
        { id: "sec-documents", icon: ClipboardList, label: "Pièces à réunir", show: showTypedSections },
      ].filter((s) => s.show),
    [showTypedSections, isLegalEntity, isIndividual, isGroupement],
  );

  const [activeSection, setActiveSection] = useState("sec-conditions");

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

  useEffect(() => {
    if (!isEdit && user?.agency && !text.agency) {
      setText((prev) => ({ ...prev, agency: user.agency! }));
    }
  }, [isEdit, user?.agency, text.agency]);

  useEffect(() => {
    if (isEdit || !clientType) return;
    const labels = [
      ...CHECKLIST_COMMON,
      ...(isLegalEntity ? CHECKLIST_CORPORATE : individualChecklist(text.earning_path)),
    ];
    setChecklist((prev) =>
      labels.map((label) => {
        const existing = prev.find((item) => item.label === label);
        return { label, provided: existing?.provided ?? false };
      }),
    );
  }, [isEdit, clientType, isLegalEntity, text.earning_path]);

  useEffect(() => {
    if (text.earning_path !== "INDEPENDANT") return;
    setChecklist((prev) => prev.filter((item) => item.label !== "Attestation de travail"));
  }, [text.earning_path]);

  function loadDefaultChecklist() {
    const labels = [
      ...CHECKLIST_COMMON,
      ...(isLegalEntity ? CHECKLIST_CORPORATE : individualChecklist(text.earning_path)),
    ];
    setChecklist((prev) => {
      const existing = new Set(prev.map((i) => i.label));
      const added = labels
        .filter((l) => !existing.has(l))
        .map((label) => ({ label, provided: false }));
      return [...prev, ...added];
    });
  }

  function addChecklistItem() {
    const label = newItem.trim();
    if (!label) return;
    if (collectedElsewhere(label)) {
      setError("Cette pièce est déjà jointe ailleurs dans le dossier.");
      return;
    }
    setChecklist((prev) => [...prev, { label, provided: false }]);
    setNewItem("");
  }

  function attachScan(label: string, file: File | null) {
    setPendingFiles((prev) => {
      const next = { ...prev };
      if (file) next[label] = file;
      else delete next[label];
      return next;
    });
    if (file) {
      setChecklist((prev) =>
        prev.map((it) => (it.label === label ? { ...it, provided: true } : it)),
      );
    }
  }

  function removeExistingDoc(doc: CreditDocument) {
    setDocuments((prev) => prev.filter((d) => d.id !== doc.id));
    api.delete(`/credit-documents/${doc.id}/`).catch(() => {
      // En cas d'échec, on recharge la liste réelle depuis le serveur.
      qc.invalidateQueries({ queryKey: ["credit-application", initial?.id] });
    });
  }

  const lastDue = useMemo(
    () =>
      computeLastDueDate(
        text.first_due_date,
        text.periodicity,
        Number(text.duration_months),
        periodsPerYear,
      ),
    [text.first_due_date, text.periodicity, text.duration_months, periodsPerYear],
  );

  async function uploadDocuments(app: CreditApplication) {
    for (const [label, file] of Object.entries(pendingFiles)) {
      let attempt = uploadKeys.get(label);
      if (!attempt || attempt.file !== file) {
        attempt = { file, key: writeKey() };
        uploadKeys.set(label, attempt);
      }
      const fd = new FormData();
      fd.append("application", app.id);
      fd.append("label", label);
      fd.append("file", file);
      const { data } = await api.post<CreditDocument>("/credit-documents/", fd, {
        headers: { "Idempotency-Key": attempt.key },
      });
      setDocuments((previous) => [...previous.filter((doc) => doc.id !== data.id), data]);
      setPendingFiles((previous) => {
        const remaining = { ...previous };
        delete remaining[label];
        return remaining;
      });
    }
    return app;
  }

  function openSavedApplication(app: CreditApplication) {
    qc.invalidateQueries({ queryKey: ["credit-applications"] });
    qc.invalidateQueries({ queryKey: ["credit-application", app.id] });
    qc.invalidateQueries({ queryKey: ["client", client] });
    onCreated(app);
  }

  const mutation = useMutation({
    mutationFn: async () => {
      if (savedApplication) return uploadDocuments(savedApplication);
      const fd = new FormData();
      fd.append("client", client);
      for (const key of TEXT_KEYS) {
        if (PROFILE_ALWAYS.has(key)) continue;
        let value = text[key].trim();
        if (key === "pep_details" && !bools.is_pep) value = "";
        if (key === "beneficial_owner" && !isLegalEntity) value = "";
        // Champs texte : on autorise l'effacement en édition ; les champs
        // numériques/date vides ne sont pas envoyés (évite les erreurs).
        if (value) fd.append(key, value);
        else if (isEdit && (TEXT_ONLY_KEYS.has(key) || ["verified_contribution", "confirmed_cofinancing", "funding_evidence", "funding_verified_on"].includes(key))) fd.append(key, "");
      }
      for (const key of PROFILE_ALWAYS) {
        const hideContractEnd = key === "contract_end_date" && text.contract_type !== "CDD";
        const hideAuthorizationRef = key === "activity_authorization_ref" && !["PATENT", "STALL_RIGHT", "OTHER"].includes(text.activity_authorization);
        const hideRegistration = ["activity_ifu", "activity_rccm", "activity_ninea"].includes(key) && text.tax_regime === "INFORMAL";
        const value = hideContractEnd || hideAuthorizationRef || hideRegistration ? "" : text[key].trim();
        fd.append(key, value);
      }
      if (isIndividual) {
        fd.append("spouse_first_name", spouse.first.trim());
        fd.append("spouse_phone", spouse.phone.trim());
        fd.append("spouse_profession", spouse.profession.trim());
      }
      if (isEdit && !text.financing_object) fd.set("financing_object", "");
      for (const key of BOOL_KEYS) {
        fd.append(key, bools[key] ? "true" : "false");
      }
      fd.append("document_checklist", JSON.stringify(checklist));
      fd.append(
        "extra_fees",
        JSON.stringify(
          extraFees
            .filter((f) => f.label.trim() && f.value.trim())
            .map((f) => ({
              label: f.label.trim(),
              mode: f.mode,
              value: f.value.trim(),
            })),
        ),
      );
      fd.append(
        "external_accounts",
        JSON.stringify(
          externalAccounts.map((row) => ({
            id: row.id,
            institution_name: row.institution_name.trim(),
            opened_on: row.opened_on,
            account_number: row.account_number.trim(),
            credit_movement_count: row.credit_movement_count.trim(),
            credit_movement_volume: row.credit_movement_volume.trim(),
            remove_statement: false,
          })),
        ),
      );
      externalAccounts.forEach((row, index) => {
        if (row.file) fd.append(`external_statement__${index}`, row.file);
      });
      if (letter) fd.append("request_letter_scan", letter);
      if (text.tax_regime !== "INFORMAL") {
        (["activity_ifu_scan", "activity_rccm_scan", "activity_ninea_scan"] as const).forEach((key) => {
          const file = registrationScans[key];
          if (file) fd.append(key, file);
        });
      }
      for (const photo of stockPhotos) fd.append("stock_photos", photo);
      const options = { headers: { "Idempotency-Key": submissionKey } };
      const app = isEdit
        ? (
            await api.patch<CreditApplication>(
              `/credit-applications/${initial!.id}/`,
              fd,
              options,
            )
          ).data
        : (await api.post<CreditApplication>("/credit-applications/", fd, options)).data;
      setSavedApplication(app);
      return uploadDocuments(app);
    },
    onSuccess: (app) => {
      setPendingFiles({});
      openSavedApplication(app);
    },
    onError: (e: unknown) => {
      const resp = (
        e as { response?: { status?: number; data?: unknown } }
      )?.response;
      const data = resp?.data;
      const errors =
        data && typeof data === "object" && "errors" in data
          ? (data as { errors: unknown }).errors
          : data;
      // Erreurs de validation champ par champ (objet clé -> messages).
      if (
        errors &&
        typeof errors === "object" &&
        !Array.isArray(errors)
      ) {
        setError(
          Object.entries(errors as Record<string, unknown>)
            .map(([k, v]) => {
              const label = FIELD_LABELS[k] ?? k;
              const msg = Array.isArray(v) ? v.join(", ") : String(v);
              return `${label} : ${msg}`;
            })
            .join(" · "),
        );
        return;
      }
      // Réponses non-JSON (nginx, erreurs serveur) : message contextualisé.
      const status = resp?.status;
      if (status === 413) {
        setError(
          "Les fichiers joints sont trop volumineux. Réduisez leur taille (photos/scan) puis réessayez.",
        );
      } else if (status && status >= 500) {
        setError(
          "Erreur serveur lors de l'enregistrement. Réessayez ou contactez l'administrateur.",
        );
      } else if (!resp) {
        setError("Connexion au serveur impossible. Vérifiez votre réseau.");
      } else {
        setError(
          isEdit
            ? "Modification impossible. Vérifiez les champs."
            : "Création impossible. Vérifiez les champs requis.",
        );
      }
    },
  });

  const set = (key: TextKey) => (value: string) =>
    setText((prev) => ({ ...prev, [key]: value }));
  const setBool = (key: BoolKey) => (value: boolean) =>
    setBools((prev) => ({ ...prev, [key]: value }));
  const updateAccount = (key: string, patch: Partial<AccountDraft>) =>
    setExternalAccounts((prev) => prev.map((row) => (row.key === key ? { ...row, ...patch } : row)));

  function submit(e: FormEvent) {
    e.preventDefault();
    const missing = REQUIRED_FIELDS.filter(({ key }) =>
      key === "client" ? !client : !text[key as TextKey]?.trim(),
    ).map(({ label }) => label);
    if (missing.length > 0) {
      setError(
        `Veuillez renseigner ${
          missing.length > 1 ? "les champs obligatoires" : "le champ obligatoire"
        } : ${missing.join(", ")}.`,
      );
      return;
    }
    if (client && !clientType) {
      setError(selectedClientQuery.isError
        ? "Impossible de charger le profil du client. Rechargez-le avant de créer le dossier."
        : "Chargement du profil du client en cours. Réessayez dans un instant.");
      return;
    }
    if (text.product && client && (
      configuration.isLoading || configuration.isError || !configuration.data
    )) {
      setError(configuration.isError
        ? "Impossible de charger les exigences du dossier. Réessayez avant l’enregistrement."
        : "Chargement des exigences du dossier en cours. Réessayez dans un instant.");
      return;
    }
    if (configuration.data?.financing_object_required) {
      if (financingObjectsQuery.isLoading) {
        setError("Chargement du référentiel des objets de financement en cours. Réessayez dans un instant.");
        return;
      }
      if (financingObjectsQuery.isError) {
        setError("Impossible de charger le référentiel des objets de financement. Réessayez avant l’enregistrement.");
        return;
      }
      if (financingObjectOptions.length === 0) {
        setError("Le connecteur est en mode CBS, mais aucun objet de financement CBS actif avec un code importé n’est disponible. L’administrateur doit charger le référentiel avant la création.");
        return;
      }
      if (!text.financing_object) {
        setError("Sélectionnez l’objet de financement CBS exact pour cette demande.");
        return;
      }
    }
    setError(null);
    mutation.mutate();
  }

  if (savedApplication) {
    return (
      <div className="card"><div className="card-body stack">
        <strong>Dossier {savedApplication.reference} enregistré</strong>
        {Object.entries(pendingFiles).map(([label, file]) => (
          <label className="field" key={label}>
            <span>{label} — {file.name}</span>
            <input type="file" accept="image/*,application/pdf" disabled={mutation.isPending}
              aria-label={`Remplacer le fichier pour ${label}`}
              onChange={(e) => { if (e.target.files?.[0]) attachScan(label, e.target.files[0]); }} />
          </label>
        ))}
        {error && <div className="form-error" role="alert">{error}</div>}
        <div className="credit-form-actions">
          <button type="button" className="btn btn-ghost" disabled={mutation.isPending}
            onClick={() => openSavedApplication(savedApplication)}>Ouvrir le dossier</button>
          <button type="button" className="btn btn-primary" disabled={mutation.isPending}
            onClick={() => { setError(null); mutation.mutate(); }}>
            {mutation.isPending ? "Dépôt en cours…" : "Reprendre le dépôt des pièces"}
          </button>
        </div>
      </div></div>
    );
  }

  return (
    <form className="credit-form" onSubmit={submit} noValidate>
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

      <div className="credit-form-main stack">
        {configuration.data && <div className="card"><div className="card-body">
          <strong>Exigences applicables à la demande</strong>
          <p className="muted">{configuration.data.sources.map((source) => `${source.name} v${source.version}`).join(" → ") || "Politique de la filiale"}.
            Le profil salarié, indépendant ou mixte précisera les exigences lors de l'analyse financière.</p>
        </div></div>}
        <FormSection
          id="sec-conditions"
          icon={Banknote}
          title="Conditions du crédit"
          description="Client, produit et paramètres financiers de la demande."
        >
          <label className="field">
            <span>
              Client <em className="req"> *</em>
            </span>
            <ClientAutocomplete
              activeOnly
              value={client}
              onChange={(id) => setClient(id)}
              required
              initialLabel={
                selectedClient ? clientOptionLabel(selectedClient) : undefined
              }
            />
          </label>
          {!client && (
            <p className="muted small" style={{ marginTop: 0 }}>
              Sélectionnez un client pour afficher les sections adaptées au
              profil (particulier, groupement ou entreprise).
            </p>
          )}
          {showTypedSections && (
            <div
              className={`profile-banner ${isLegalEntity ? "corp" : "indiv"}`}
            >
              {isCorporate ? (
                <Store size={16} />
              ) : isGroupement ? (
                <Users size={16} />
              ) : (
                <Briefcase size={16} />
              )}
              <span>
                Profil détecté :{" "}
                <strong>
                  {isCorporate
                    ? "Entreprise"
                    : isGroupement
                      ? "Groupement"
                      : "Particulier"}
                </strong>
                {selectedClient?.display_name
                  ? ` — ${selectedClient.display_name}`
                  : ""}
              </span>
            </div>
          )}
          {client && <ClientCreditHistory clientId={client} excludeId={initial?.id} />}
          <div className="form-grid two-col">
            <Select label="Type de crédit" value={text.product} onChange={set("product")} options={products?.results.map((p) => ({ value: p.id, label: p.label })) ?? []} required />
            {canPickAgency ? (
              <Select
                label="Agence"
                value={text.agency}
                onChange={set("agency")}
                options={
                  agencies?.results.map((a) => ({
                    value: a.id,
                    label: a.name,
                  })) ?? []
                }
              />
            ) : (
              <label className="field">
                <span>Agence</span>
                <input
                  value={
                    agencies?.results.find((a) => a.id === text.agency)?.name ??
                    "—"
                  }
                  readOnly
                  className="readonly"
                />
              </label>
            )}
            <Text label="Montant demandé" type="number" value={text.amount_requested} onChange={set("amount_requested")} required />
            <Text label="Montant proposé" type="number" value={text.amount_proposed} onChange={set("amount_proposed")} />
            <Select label="Devise" value={text.currency} onChange={set("currency")} options={currencyOptions} placeholder={null} />
            <Text label="Taux d'intérêt (%) — annuel" type="number" value={text.interest_rate} onChange={set("interest_rate")} />
            <Text label="Frais de dossier (%)" type="number" value={text.fees_rate} onChange={set("fees_rate")} />
            <Text label="Épargne obligatoire (% du capital à chaque échéance)" type="number" value={text.mandatory_savings_rate} onChange={set("mandatory_savings_rate")} />
            {configuration.data?.pricing.tariff.engine === "CONFIGURED" && <p className="muted small" style={{ gridColumn: "1 / -1" }}>
              Barème {configuration.data.pricing.tariff.currency} : les taux laissés vides sont déterminés par le produit et la tranche de montant / durée, puis fixés à la soumission. {configuration.data.pricing.tariff.charges.length} frais complémentaires configurés s'ajoutent automatiquement au détail des frais. Les taux non négociables et les plafonds sont contrôlés avant soumission.
              {!configuration.data.pricing.tariff.allow_manual_fees && " Les frais manuels sont interdits ; retirez les lignes manuelles existantes avant de soumettre."}
            </p>}
            <div className="field" style={{ gridColumn: "1 / -1" }}>
              <div
                style={{
                  display: "flex",
                  justifyContent: "space-between",
                  alignItems: "center",
                  marginBottom: 8,
                }}
              >
                <span style={{ fontWeight: 600 }}>Autres frais</span>
                <button
                  type="button"
                  className="btn btn-ghost btn-sm"
                  disabled={extraFees.length >= 100 || (configuration.data?.pricing.tariff.engine === "CONFIGURED" && !configuration.data.pricing.tariff.allow_manual_fees)}
                  onClick={() =>
                    setExtraFees((prev) => [
                      ...prev,
                      {
                        key: `${Date.now()}-${prev.length}`,
                        label: "",
                        mode: "AMOUNT" as const,
                        value: "",
                      },
                    ])
                  }
                >
                  <Plus size={14} />
                  Ajouter un frais
                </button>
              </div>
              <p className="muted small" style={{ marginTop: 0 }}>
                Le pourcentage s’applique sur le montant proposé / accordé.
                Les prélèvements sont réalisés dans le CBS. Fin Flow transmet le montant accordé et présente le détail des frais.
              </p>
              {extraFees.length === 0 ? (
                <p className="muted small">Aucun frais additionnel.</p>
              ) : (
                <div className="extra-fees-list">
                  {extraFees.map((fee, idx) => (
                    <div key={fee.key} className="extra-fee-row">
                      <label className="field">
                        <span>Intitulé</span>
                        <input
                          value={fee.label}
                          onChange={(e) => {
                            const v = e.target.value;
                            setExtraFees((prev) =>
                              prev.map((f, i) =>
                                i === idx ? { ...f, label: v } : f,
                              ),
                            );
                          }}
                          placeholder="Ex. commission, assurance…"
                          required
                        />
                      </label>
                      <label className="field">
                        <span>Type</span>
                        <select
                          value={fee.mode}
                          onChange={(e) => {
                            const v = e.target.value as "PERCENT" | "AMOUNT";
                            setExtraFees((prev) =>
                              prev.map((f, i) =>
                                i === idx ? { ...f, mode: v } : f,
                              ),
                            );
                          }}
                        >
                          <option value="AMOUNT">Montant</option>
                          <option value="PERCENT">Pourcentage (%)</option>
                        </select>
                      </label>
                      <label className="field">
                        <span>
                          {fee.mode === "PERCENT" ? "Taux (%)" : "Montant"}
                        </span>
                        <input
                          type="number"
                          min={0}
                          step="0.001"
                          value={fee.value}
                          onChange={(e) => {
                            const v = e.target.value;
                            setExtraFees((prev) =>
                              prev.map((f, i) =>
                                i === idx ? { ...f, value: v } : f,
                              ),
                            );
                          }}
                          required
                        />
                      </label>
                      <button
                        type="button"
                        className="btn btn-ghost btn-sm"
                        onClick={() =>
                          setExtraFees((prev) =>
                            prev.filter((_, i) => i !== idx),
                          )
                        }
                        aria-label="Retirer"
                      >
                        <Trash2 size={14} />
                      </button>
                    </div>
                  ))}
                </div>
              )}
            </div>
            <Select label="Périodicité" value={text.periodicity} onChange={set("periodicity")} options={periodicityOptions} placeholder={null} />
            <Text label="Durée du crédit (mois)" type="number" value={text.duration_months} onChange={set("duration_months")} required />
            <Text label="Date de première échéance" type="date" value={text.first_due_date} onChange={set("first_due_date")} />
            <label className="field">
              <span>Date de dernière échéance (auto)</span>
              <input value={lastDue || "—"} readOnly className="readonly" />
            </label>
            <Select label="Mécanisme de remboursement" value={text.repayment_mechanism} onChange={set("repayment_mechanism")} options={mechanismOptions} />
            <Select
              label="Type de besoin (obligatoire à la soumission)"
              value={text.purpose_type}
              onChange={set("purpose_type")}
              options={purposeOptions}
            />
            <Select
              label="Objet de financement CBS exact"
              required={configuration.data?.financing_object_required === true}
              value={text.financing_object}
              onChange={set("financing_object")}
              options={financingObjectOptions}
            />
            {configuration.isError && <p className="form-error" role="alert">
              Impossible de déterminer les exigences CBS du dossier.
              <button type="button" className="btn btn-ghost btn-sm" onClick={() => configuration.refetch()}>Réessayer</button>
            </p>}
            {configuration.data?.financing_object_required && financingObjectsQuery.isLoading && <p className="muted" role="status">Chargement du référentiel CBS des objets de financement…</p>}
            {configuration.data?.financing_object_required && financingObjectsQuery.isError && <p className="form-error" role="alert">
              Référentiel des objets de financement impossible à charger.
              <button type="button" className="btn btn-ghost btn-sm" onClick={() => financingObjectsQuery.refetch()}>Réessayer</button>
            </p>}
            {configuration.data?.financing_object_required && !financingObjectsQuery.isLoading && !financingObjectsQuery.isError && financingObjectOptions.length === 0 && <p className="form-error" role="alert">Le connecteur est en mode CBS, mais aucun objet de financement actif avec un code CBS importé n’est disponible. L’administrateur doit charger le référentiel.</p>}
            {configuration.data && !configuration.data.financing_object_required && !financingObjectsQuery.isLoading && !financingObjectsQuery.isError && financingObjectOptions.length === 0 && <p className="muted" role="status">Aucun objet CBS n’est importé. Le champ est facultatif dans la configuration actuelle ; l’administrateur devra charger le référentiel avant toute activation du mode CBS réel.</p>}
          </div>
          <label className="field">
            <span>Détails de la demande</span>
            <textarea rows={3} value={text.purpose} onChange={(e) => set("purpose")(e.target.value)} />
          </label>
          <FileField label="Scan de la lettre de demande" file={letter} onChange={setLetter} accept="image/*,application/pdf" />
        </FormSection>

        {showTypedSections && (
          <FormSection
            id="sec-financing"
            icon={Wallet}
            title="Plan de financement"
            description={
              isLegalEntity
                ? isGroupement
                  ? "Coût du projet et apport du groupement."
                  : "Coût du projet et apport de l'entreprise."
                : "Coût du besoin et apport personnel du demandeur."
            }
          >
            <div className="form-grid two-col">
              <Text
                label={isLegalEntity ? "Coût total du projet" : "Coût total du besoin"}
                type="number"
                value={text.project_total_cost}
                onChange={set("project_total_cost")}
              />
              <Text
                label={
                  isGroupement
                    ? "Apport du groupement"
                    : isCorporate
                      ? "Apport de l'entreprise"
                      : "Apport personnel"
                }
                type="number"
                value={text.personal_contribution}
                onChange={set("personal_contribution")}
              />
              <label className="field">
                <span>Part demandée du coût total</span>
                <input value={financedShare(text.amount_requested, text.project_total_cost)} readOnly className="readonly" />
              </label>
              <label className="field">
                <span>Part proposée du coût total</span>
                <input value={financedShare(text.amount_proposed, text.project_total_cost)} readOnly className="readonly" />
              </label>
              <Text label="Apport propre vérifié" type="number" value={text.verified_contribution} onChange={set("verified_contribution")} />
              <Text label="Autres financements confirmés" type="number" value={text.confirmed_cofinancing} onChange={set("confirmed_cofinancing")} />
              <Text label="Origine des fonds et référence du justificatif" value={text.funding_evidence} onChange={set("funding_evidence")} />
              <Text label="Date de vérification des fonds" type="date" value={text.funding_verified_on} onChange={set("funding_verified_on")} />
            </div>
          </FormSection>
        )}

        {showTypedSections && isLegalEntity && (
          <FormSection
            id="sec-activity"
            icon={Store}
            title={isGroupement ? "Activité du groupement" : "Activité de l'entreprise"}
            description="Contexte opérationnel. Le diagnostic sectoriel et l'effectif se saisissent dans l'analyse financière."
          >
            <div className="form-grid two-col">
              <Text label="Date de création" type="date" value={text.activity_start_date} onChange={set("activity_start_date")} />
              <Text label="Adresse de l'établissement" value={text.exact_address} onChange={set("exact_address")} />
              <Text label="Clientèle" value={text.clientele} onChange={set("clientele")} />
              <Select label="Régime fiscal" value={text.tax_regime} onChange={set("tax_regime")} options={TAX_REGIME} />
              <Select label="Statut d'occupation des locaux" value={text.premises_status} onChange={set("premises_status")} options={PREMISES} />
              <Text label="Délai moyen paiement clients (jours)" type="number" value={text.avg_client_payment_days} onChange={set("avg_client_payment_days")} />
              <Text label="Délai moyen paiement fournisseurs (jours)" type="number" value={text.avg_supplier_payment_days} onChange={set("avg_supplier_payment_days")} />
            </div>
            <MultiFileField label="Photos du stock" files={stockPhotos} onChange={setStockPhotos} />
            <p className="muted small" style={{ marginBottom: 0 }}>
              Secteur, saisonnalité, concurrence, effectif et chiffres
              (CA, marge, bilan) : saisis dans l&apos;analyse financière.
            </p>
          </FormSection>
        )}

        {showTypedSections && isLegalEntity && (
          <FormSection
            id="sec-market"
            icon={Users}
            title="Environnement commercial"
            description="Zone de chalandise. Concurrence et fournisseurs : analyse financière."
          >
            <div className="form-grid two-col">
              <Select label="Zone de chalandise" value={text.catchment_area} onChange={set("catchment_area")} options={CATCHMENT} />
            </div>
          </FormSection>
        )}

        {showTypedSections && isIndividual && (
          <FormSection
            id="sec-applicant"
            icon={Briefcase}
            title="Profil du demandeur"
            description="La personne vient de la fiche client. Ici : le foyer, le logement et la façon de gagner sa vie. Les montants restent dans l'analyse."
          >
            <div className="subsection-label">
              <Users size={14} /> Identité
            </div>
            <div className="form-grid two-col">
              <ReadOnly label="Civilité" value={labelOf(CLIENT_LABELS.civility, selectedClient?.civility)} />
              <ReadOnly label="Nom" value={selectedClient?.last_name} />
              <ReadOnly label="Prénom" value={selectedClient?.first_name} />
              <ReadOnly label="Date de naissance" value={showDate(selectedClient?.birth_date)} />
              <ReadOnly label="Pays de naissance" value={selectedClient?.birth_country} />
              <ReadOnly label="Ville ou commune de naissance" value={selectedClient?.birth_city} />
              <ReadOnly label="Nationalité" value={selectedClient?.nationality} />
              <ReadOnly label="Profession" value={selectedClient?.profession} />
              <ReadOnly label="Téléphone" value={selectedClient?.phone} />
              <ReadOnly label="E-mail" value={selectedClient?.email} />
              <ReadOnly label="Adresse" value={[selectedClient?.address, selectedClient?.city].filter(Boolean).join(", ")} />
              <ReadOnly
                label="Pièce d'identité"
                value={[labelOf(CLIENT_LABELS.id_document_type, selectedClient?.id_document_type), selectedClient?.national_id].filter(Boolean).join(" · ")}
              />
              <ReadOnly label="Établie le" value={showDate(selectedClient?.id_document_issue_date)} />
              <ReadOnly label="Expire le" value={showDate(selectedClient?.id_document_expiry_date)} />
            </div>
            <p className="muted small">Ces informations viennent de l'import du client. Une correction se fait dans le CBS.</p>

            <div className="subsection-label">
              <Users size={14} /> Foyer
            </div>
            <div className="form-grid two-col">
              <ReadOnly label="Situation matrimoniale" value={labelOf(CLIENT_LABELS.marital_status, selectedClient?.marital_status)} />
              {selectedClient?.marital_status === "MARRIED" && (
                <>
                  <Select label="Régime matrimonial" value={text.marital_regime} onChange={set("marital_regime")} options={MARITAL_REGIMES} />
                  <ReadOnly label="Nom du conjoint" value={selectedClient.spouse_last_name} />
                  <Text label="Prénom du conjoint" value={spouse.first} onChange={(value) => setSpouse((prev) => ({ ...prev, first: value }))} />
                  <Text label="Téléphone du conjoint" value={spouse.phone} onChange={(value) => setSpouse((prev) => ({ ...prev, phone: value }))} />
                  <Text label="Profession du conjoint" value={spouse.profession} onChange={(value) => setSpouse((prev) => ({ ...prev, profession: value }))} />
                  <Select label="Le conjoint a un revenu" value={text.spouse_has_income} onChange={set("spouse_has_income")} options={YES_NO} />
                </>
              )}
              <Text label="Enfants à charge" type="number" value={text.children_count} onChange={set("children_count")} />
              <Text label="Personnes à charge" type="number" value={text.dependents_count} onChange={set("dependents_count")} />
            </div>

            <div className="subsection-label">
              <Home size={14} /> Logement
            </div>
            <div className="form-grid two-col">
              <Select label="Statut du logement" value={text.housing_status} onChange={set("housing_status")} options={HOUSING} />
              <Text label="Ancienneté dans le logement (mois)" type="number" value={text.housing_seniority_months} onChange={set("housing_seniority_months")} />
              <ReadOnly label="Adresse du domicile" value={[selectedClient?.address, selectedClient?.city].filter(Boolean).join(", ")} />
            </div>

            <div className="subsection-label">
              <Briefcase size={14} /> Parcours
            </div>
            <div className="form-grid two-col">
              <Select label="Le client est" value={text.earning_path} onChange={set("earning_path")} options={EARNING_PATHS} />
              {(text.earning_path === "SALARIE" || text.earning_path === "INDEPENDANT" || text.earning_path === "MIXTE") && (
                <Text label="Ancienneté professionnelle totale (mois)" type="number" value={text.career_seniority_months} onChange={set("career_seniority_months")} />
              )}
            </div>

            {(text.earning_path === "SALARIE" || text.earning_path === "MIXTE") && (
              <>
                <div className="subsection-label">
                  <Briefcase size={14} /> Emploi
                </div>
                <div className="form-grid two-col">
                  <Text label="Profession" value={text.employment_profession} onChange={set("employment_profession")} />
                  <Text label="Poste occupé" value={text.job_title} onChange={set("job_title")} />
                  <Text label="Employeur" value={text.employer_name} onChange={set("employer_name")} />
                  <Text label="Adresse de l'employeur" value={text.employer_address} onChange={set("employer_address")} />
                  <Text label="Téléphone de l'employeur" value={text.employer_phone} onChange={set("employer_phone")} />
                  <Text label="Secteur de l'employeur" value={text.employer_sector} onChange={set("employer_sector")} />
                  <Select
                    label="Type de contrat"
                    value={text.contract_type}
                    onChange={(value) => {
                      set("contract_type")(value);
                      if (value !== "CDD") set("contract_end_date")("");
                    }}
                    options={CONTRACT_TYPES}
                  />
                  {text.contract_type === "CDD" && (
                    <Text label="Date de fin du contrat" type="date" value={text.contract_end_date} onChange={set("contract_end_date")} />
                  )}
                  <Text label="Ancienneté dans cet emploi (mois)" type="number" value={text.job_seniority_months} onChange={set("job_seniority_months")} />
                </div>
                <Check label="Domiciliation du salaire dans l'institution" checked={bools.salary_domiciliation} onChange={setBool("salary_domiciliation")} />
              </>
            )}

            {(text.earning_path === "INDEPENDANT" || text.earning_path === "MIXTE") && (
              <>
                <div className="subsection-label">
                  <Store size={14} /> Activité
                </div>
                <div className="form-grid two-col">
                  <Text label="Nom de l'activité" value={text.activity_name} onChange={set("activity_name")} />
                  <Text label="Métier" value={text.activity_trade} onChange={set("activity_trade")} />
                  <Select label="Nature de l'activité" value={text.activity_nature} onChange={set("activity_nature")} options={ACTIVITY_NATURE} />
                  <Text label="Offre principale" value={text.activity_offer} onChange={set("activity_offer")} />
                  <Text label="Secteur de l'activité" value={text.activity_sector} onChange={set("activity_sector")} />
                  <Text label="Date de début" type="date" value={text.activity_start_date} onChange={set("activity_start_date")} />
                  <Select
                    label="Régime fiscal"
                    value={text.tax_regime}
                    onChange={(value) => {
                      set("tax_regime")(value);
                      if (value === "INFORMAL") {
                        set("activity_ifu")("");
                        set("activity_rccm")("");
                        set("activity_ninea")("");
                        setRegistrationScans({ activity_ifu_scan: null, activity_rccm_scan: null, activity_ninea_scan: null });
                      }
                    }}
                    options={TAX_REGIME}
                  />
                  <Text label="Adresse du lieu d'activité" value={text.exact_address} onChange={set("exact_address")} />
                  <Select label="Statut du local d'activité" value={text.activity_premises_status} onChange={set("activity_premises_status")} options={ACTIVITY_PREMISES} />
                  <Select label="Mode d'exploitation" value={text.activity_operation} onChange={set("activity_operation")} options={ACTIVITY_OPERATION} />
                  <Text label="Clientèle" value={text.clientele} onChange={set("clientele")} />
                  <Select label="Zone de chalandise" value={text.catchment_area} onChange={set("catchment_area")} options={CATCHMENT} />
                  <Text label="Approvisionnement" value={text.activity_supply} onChange={set("activity_supply")} />
                  <Select
                    label="Autorisation d'exercer"
                    value={text.activity_authorization}
                    onChange={(value) => {
                      set("activity_authorization")(value);
                      if (value !== "PATENT" && value !== "STALL_RIGHT" && value !== "OTHER") {
                        set("activity_authorization_ref")("");
                      }
                    }}
                    options={ACTIVITY_AUTHORIZATION}
                  />
                  {(text.activity_authorization === "PATENT" || text.activity_authorization === "STALL_RIGHT" || text.activity_authorization === "OTHER") && (
                    <Text label="Référence de l'autorisation" value={text.activity_authorization_ref} onChange={set("activity_authorization_ref")} />
                  )}
                  {text.tax_regime !== "INFORMAL" && (
                    <>
                      <Text label="IFU de l'activité" value={text.activity_ifu} onChange={set("activity_ifu")} />
                      <FileField label="Fichier IFU" file={registrationScans.activity_ifu_scan} currentUrl={initial?.activity_ifu_scan} onChange={(file) => setRegistrationScans((current) => ({ ...current, activity_ifu_scan: file }))} accept="image/*,application/pdf" />
                      <Text label="RCCM de l'activité" value={text.activity_rccm} onChange={set("activity_rccm")} />
                      <FileField label="Fichier RCCM" file={registrationScans.activity_rccm_scan} currentUrl={initial?.activity_rccm_scan} onChange={(file) => setRegistrationScans((current) => ({ ...current, activity_rccm_scan: file }))} accept="image/*,application/pdf" />
                      <Text label="NINEA" value={text.activity_ninea} onChange={set("activity_ninea")} />
                      <FileField label="Fichier NINEA" file={registrationScans.activity_ninea_scan} currentUrl={initial?.activity_ninea_scan} onChange={(file) => setRegistrationScans((current) => ({ ...current, activity_ninea_scan: file }))} accept="image/*,application/pdf" />
                    </>
                  )}
                </div>
                <MultiFileField label="Photos du stock" files={stockPhotos} onChange={setStockPhotos} />
              </>
            )}
          </FormSection>
        )}

        {showTypedSections && (
          <FormSection
            id="sec-banking"
            icon={History}
            title="Comptes hors institution"
            description="Comptes tenus dans une autre banque. Le compte de cette institution vient de la fiche client."
          >
            {externalAccounts.length === 0 && (
              <p className="muted small">Aucun compte hors institution.</p>
            )}
            {externalAccounts.map((row, index) => (
              <div className="stack" key={row.key}>
                <div className="doc-row">
                  <span className="subsection-label">Compte {index + 1}</span>
                  <button
                    type="button"
                    className="btn btn-ghost btn-icon"
                    onClick={() => setExternalAccounts((prev) => prev.filter((item) => item.key !== row.key))}
                    aria-label="Retirer le compte"
                  >
                    <Trash2 size={15} />
                  </button>
                </div>
                <div className="form-grid two-col">
                  <Text
                    label="Nom de l'institution"
                    value={row.institution_name}
                    onChange={(value) => updateAccount(row.key, { institution_name: value })}
                  />
                  <Text
                    label="Date d'ouverture"
                    type="date"
                    value={row.opened_on}
                    onChange={(value) => updateAccount(row.key, { opened_on: value })}
                  />
                  <Text
                    label="Numéro de compte"
                    value={row.account_number}
                    onChange={(value) => updateAccount(row.key, { account_number: value })}
                  />
                  <Text
                    label="Mouvements créditeurs sur 3 mois"
                    type="number"
                    value={row.credit_movement_count}
                    onChange={(value) => updateAccount(row.key, { credit_movement_count: value })}
                  />
                  <Text
                    label="Volume des mouvements créditeurs"
                    type="number"
                    value={row.credit_movement_volume}
                    onChange={(value) => updateAccount(row.key, { credit_movement_volume: value })}
                  />
                  <label className="field">
                    <span>Relevé de compte</span>
                    {row.statement && !row.file ? (
                      <a className="doc-chip" href={row.statement} target="_blank" rel="noreferrer">
                        <ExternalLink size={14} /> Voir le relevé
                      </a>
                    ) : null}
                    <input
                      type="file"
                      accept="image/*,application/pdf"
                      onChange={(event) => updateAccount(row.key, { file: event.target.files?.[0] ?? null })}
                    />
                    {row.file ? <span className="muted small">{row.file.name}</span> : null}
                  </label>
                </div>
              </div>
            ))}
            <button
              type="button"
              className="btn btn-ghost"
              onClick={() => setExternalAccounts((prev) => [...prev, emptyAccount()])}
            >
              <Plus size={15} /> Ajouter un compte
            </button>
          </FormSection>
        )}

        {showTypedSections && (
          <FormSection
            id="sec-compliance"
            icon={ShieldCheck}
            title="Conformité (LBC-FT)"
            description="Personne politiquement exposée. Pour une personne morale, le bénéficiaire effectif."
          >
            {isLegalEntity && (
              <Text label="Bénéficiaire effectif" value={text.beneficial_owner} onChange={set("beneficial_owner")} />
            )}
            <Check
              label="Personne politiquement exposée (PPE)"
              checked={bools.is_pep}
              onChange={(value) => {
                setBool("is_pep")(value);
                if (!value) set("pep_details")("");
              }}
            />
            {bools.is_pep && (
              <label className="field">
                <span>Explication</span>
                <textarea
                  rows={2}
                  value={text.pep_details}
                  onChange={(e) => set("pep_details")(e.target.value)}
                  placeholder="Fonction, lien et pays"
                />
              </label>
            )}
          </FormSection>
        )}

        {showTypedSections && (
          <FormSection
            id="sec-special"
            icon={NotebookPen}
            title="Conditions particulières"
            description="Clauses spécifiques et conditions préalables à la mise en place."
          >
            <label className="field">
              <span>Conditions particulières</span>
              <textarea rows={2} value={text.special_conditions} onChange={(e) => set("special_conditions")(e.target.value)} />
            </label>
            <label className="field">
              <span>Conditions suspensives (avant mise en place)</span>
              <textarea rows={2} value={text.suspensive_conditions} onChange={(e) => set("suspensive_conditions")(e.target.value)} />
            </label>
          </FormSection>
        )}

        {showTypedSections && (
          <FormSection
            id="sec-documents"
            icon={ClipboardList}
            title="Pièces à réunir"
            description="Uniquement les pièces qui n'ont pas encore de fichier. Un scan déjà versé apparaît dans Fichiers déjà joints."
          >
            <div className="checklist">
              {checklist.filter((item) => !docByLabel[item.label]).length === 0 && (
                <p className="muted small">
                  {checklist.length === 0
                    ? "Aucune pièce listée pour le moment."
                    : "Toutes les pièces listées sont déjà jointes."}
                </p>
              )}
              {checklist.map((item, idx) => {
                if (docByLabel[item.label]) return null;
                const pending = pendingFiles[item.label];
                return (
                  <div className="checklist-row" key={`${item.label}-${idx}`}>
                    <span>{item.label}</span>
                    <div className="checklist-doc">
                      {pending ? (
                        <>
                          <span className="doc-chip">
                            <FileText size={14} />
                            {pending.name}
                          </span>
                          <button
                            type="button"
                            className="btn btn-ghost btn-icon"
                            onClick={() => attachScan(item.label, null)}
                            aria-label="Retirer le scan"
                          >
                            <Trash2 size={15} />
                          </button>
                        </>
                      ) : (
                        <label className="scan-btn">
                          <Paperclip size={14} />
                          Joindre un scan
                          <input
                            type="file"
                            accept="image/*,application/pdf"
                            onChange={(e) =>
                              attachScan(item.label, e.target.files?.[0] ?? null)
                            }
                          />
                        </label>
                      )}
                    </div>
                    <button
                      type="button"
                      className="btn btn-ghost btn-icon"
                      onClick={() =>
                        setChecklist((prev) => prev.filter((_, i) => i !== idx))
                      }
                      aria-label="Supprimer la pièce"
                    >
                      <Trash2 size={15} />
                    </button>
                  </div>
                );
              })}
            </div>
            {checklist.some((item) => docByLabel[item.label]) && (
              <div className="stack" style={{ marginTop: 12 }}>
                <span className="muted small">Déjà jointes</span>
                <div className="checklist">
                  {checklist.map((item, idx) => {
                    const existingDoc = docByLabel[item.label];
                    if (!existingDoc) return null;
                    return (
                      <div className="checklist-row" key={`done-${item.label}-${idx}`}>
                        <span>{item.label}</span>
                        <div className="checklist-doc">
                          <a
                            className="doc-chip"
                            href={existingDoc.file}
                            target="_blank"
                            rel="noreferrer"
                          >
                            <ExternalLink size={14} />
                            Voir le scan
                          </a>
                          <button
                            type="button"
                            className="btn btn-ghost btn-icon"
                            onClick={() => removeExistingDoc(existingDoc)}
                            aria-label="Retirer le scan"
                          >
                            <Trash2 size={15} />
                          </button>
                        </div>
                      </div>
                    );
                  })}
                </div>
              </div>
            )}
            <div className="checklist-add">
              <input
                value={newItem}
                placeholder="Ajouter une pièce…"
                onChange={(e) => setNewItem(e.target.value)}
                onKeyDown={(e) => {
                  if (e.key === "Enter") {
                    e.preventDefault();
                    addChecklistItem();
                  }
                }}
              />
              <button type="button" className="btn btn-ghost" onClick={addChecklistItem}>
                Ajouter
              </button>
              <button type="button" className="btn btn-ghost" onClick={loadDefaultChecklist}>
                Liste type{" "}
                {isGroupement
                  ? "groupement"
                  : isCorporate
                    ? "entreprise"
                    : "particulier"}
              </button>
            </div>
          </FormSection>
        )}

        {error && <div className="form-error">{error}</div>}
        <div className="credit-form-actions">
          <button type="button" className="btn btn-ghost" onClick={onCancel}>
            Annuler
          </button>
          <button className="btn btn-primary" disabled={mutation.isPending}>
            {mutation.isPending
              ? "Enregistrement…"
              : isEdit
                ? "Enregistrer les modifications"
                : "Enregistrer le dossier"}
          </button>
        </div>
      </div>
    </form>
  );
}

function receivedCreditSummary(data: ClientReceivedCredits): string {
  const pending = data.awaiting_reconciliation_count
    ? ` · Décaissements à rapprocher : ${data.awaiting_reconciliation_count}` : "";
  if (data.received_count === 0) {
    return "Aucun crédit mis en place pour ce client." + pending;
  }
  const parts = [
    data.active_count ? `${data.active_count} en cours` : "",
    data.settled_count ? `${data.settled_count} soldé${data.settled_count > 1 ? "s" : ""}` : "",
    data.defaulted_count ? `${data.defaulted_count} en défaut` : "",
  ].filter(Boolean);
  const count = `${data.received_count} crédit${data.received_count > 1 ? "s" : ""} déjà mis en place`;
  return (parts.length ? `${count} : ${parts.join(", ")}.` : `${count}.`) + pending;
}

function ClientCreditHistory({ clientId, excludeId }: { clientId: string; excludeId?: string }) {
  const { user, activeTenant } = useAuth();
  const history = useQuery({
    queryKey: ["client-received-credits", activeTenant || user?.tenant, clientId, excludeId || ""],
    enabled: Boolean(clientId),
    queryFn: async () => (await api.get<ClientReceivedCredits>("/credit-applications/client-credits/", {
      params: { client: clientId, exclude: excludeId || undefined },
    })).data,
  });
  if (history.isLoading) {
    return <p className="muted small">Vérification des crédits déjà accordés à ce client…</p>;
  }
  if (history.isError || !history.data || !Array.isArray(history.data.credits)) {
    return <p className="form-error">La vérification des crédits déjà accordés n&apos;a pas abouti. Le dossier peut continuer, puis la vérification sera relancée.</p>;
  }
  const data = history.data;
  const openLabel = data.open_request_count
    ? `${data.open_request_count} autre${data.open_request_count > 1 ? "s" : ""} dossier${data.open_request_count > 1 ? "s" : ""} ${data.open_request_count > 1 ? "sont" : "est"} encore ouvert${data.open_request_count > 1 ? "s" : ""}, sans mise en place.`
    : "";
  return (
    <div className="stack">
      <p className="subsection-label">Crédits déjà accordés</p>
      <p className="muted small">{receivedCreditSummary(data)}{openLabel ? ` ${openLabel}` : ""} Chaque crédit qui a une référence est relu dans le système bancaire.</p>
      <div className="form-actions">
        <Link className="btn btn-ghost" to={`/prets?client=${encodeURIComponent(clientId)}&status=ACTIVE`} target="_blank" rel="noreferrer">
          Voir les crédits en cours
        </Link>
        <Link className="btn btn-ghost" to={`/dossiers?client=${encodeURIComponent(clientId)}`} target="_blank" rel="noreferrer">
          Voir les autres dossiers
        </Link>
      </div>
      {!!data.credits.length && (
        <div className="table-scroll result-period-table">
          <table className="table">
            <thead>
              <tr>
                <th scope="col">Dossier</th>
                <th scope="col">Produit</th>
                <th scope="col">Montant</th>
                <th scope="col">Mise en place</th>
                <th scope="col">Situation locale</th>
                <th scope="col">Système bancaire</th>
              </tr>
            </thead>
            <tbody>
              {data.credits.map((credit) => (
                <tr key={credit.application_id}>
                  <th scope="row">
                    <Link to={`/dossiers/${credit.application_id}`} target="_blank" rel="noreferrer">
                      {credit.application_reference || "Ouvrir le dossier"}
                    </Link>
                  </th>
                  <td>{credit.product_label || "—"}</td>
                  <td className="num">{formatMoney(credit.amount, credit.currency)}</td>
                  <td>{credit.disbursed_at ? formatDate(credit.disbursed_at) : credit.application_status_display}</td>
                  <td>{credit.loan_status_display || credit.application_status_display}</td>
                  <td>
                    {credit.cbs_status_label}
                    {credit.local_statement && ` · Solde au ${formatDate(credit.local_statement.as_of)} : ${formatMoney(credit.local_statement.total_balance, credit.currency)}`}
                    {credit.cbs_outstanding != null && credit.cbs_outstanding !== "" ? ` · encours ${formatMoney(credit.cbs_outstanding, credit.cbs_currency || credit.currency)}` : ""}
                    {credit.cbs_error ? ` · ${credit.cbs_error}` : ""}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </div>
  );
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

function showDate(value: string | null | undefined) {
  if (!value) return "";
  const [year, month, day] = value.slice(0, 10).split("-");
  if (!year || !month || !day) return value;
  return `${day}/${month}/${year}`;
}

function labelOf(map: Record<string, string>, key: string | null | undefined) {
  if (!key) return "";
  return map[key] || key;
}

function ReadOnly({ label, value }: { label: string; value?: string | null }) {
  if (!value) return null;
  return (
    <label className="field">
      <span>{label}</span>
      <input value={value} readOnly className="readonly" />
    </label>
  );
}

function Text({
  label,
  value,
  onChange,
  type = "text",
  required,
}: {
  label: string;
  value: string;
  onChange: (v: string) => void;
  type?: string;
  required?: boolean;
}) {
  return (
    <label className="field">
      <span>
        {label}
        {required && <em className="req"> *</em>}
      </span>
      <input
        type={type}
        value={value}
        onChange={(e) => onChange(e.target.value)}
        required={required}
      />
    </label>
  );
}

function Check({
  label,
  checked,
  onChange,
}: {
  label: string;
  checked: boolean;
  onChange: (v: boolean) => void;
}) {
  return (
    <label className="check-inline field">
      <input
        type="checkbox"
        checked={checked}
        onChange={(e) => onChange(e.target.checked)}
      />
      <span>{label}</span>
    </label>
  );
}

function Select({
  label,
  value,
  onChange,
  options,
  placeholder = "— Sélectionner —",
  required,
}: {
  label: string;
  value: string;
  onChange: (v: string) => void;
  options: { value: string; label: string }[];
  placeholder?: string | null;
  required?: boolean;
}) {
  return (
    <label className="field">
      <span>
        {label}
        {required && <em className="req"> *</em>}
      </span>
      <select required={required} value={value} onChange={(e) => onChange(e.target.value)}>
        {placeholder !== null && <option value="">{placeholder}</option>}
        {options.map((o) => (
          <option key={o.value} value={o.value}>
            {o.label}
          </option>
        ))}
      </select>
    </label>
  );
}

function FileField({
  label,
  file,
  onChange,
  accept,
  currentUrl,
}: {
  label: string;
  file: File | null;
  onChange: (f: File | null) => void;
  accept?: string;
  currentUrl?: string | null;
}) {
  return (
    <label className="field file-field">
      <span>{label}</span>
      <div className={`file-drop${file || currentUrl ? " has-file" : ""}`}>
        <UploadCloud size={18} />
        <span className="file-name">{file ? file.name : currentUrl ? "Remplacer le fichier joint" : "Choisir un fichier…"}</span>
        <input type="file" accept={accept} onChange={(e) => onChange(e.target.files?.[0] ?? null)} />
      </div>
      {currentUrl && !file && (
        <a href={currentUrl} target="_blank" rel="noreferrer">Voir le fichier joint</a>
      )}
    </label>
  );
}

function MultiFileField({
  label,
  files,
  onChange,
}: {
  label: string;
  files: File[];
  onChange: (f: File[]) => void;
}) {
  return (
    <label className="field file-field">
      <span>
        <Images size={14} style={{ verticalAlign: "-2px", marginRight: 4 }} />
        {label}
      </span>
      <div className={`file-drop${files.length ? " has-file" : ""}`}>
        <UploadCloud size={18} />
        <span className="file-name">
          {files.length
            ? `${files.length} photo(s) sélectionnée(s)`
            : "Ajouter des photos…"}
        </span>
        <input
          type="file"
          accept="image/*"
          multiple
          onChange={(e) => onChange(Array.from(e.target.files ?? []))}
        />
      </div>
    </label>
  );
}
