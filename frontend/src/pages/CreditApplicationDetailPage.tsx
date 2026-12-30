import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { CreditDossierMenu } from "@/components/CreditDossierMenu";
import { CreditExposurePanel } from "@/components/CreditExposurePanel";
import {
  ArrowLeft,
  Ban,
  Banknote,
  Briefcase,
  Cable,
  CalendarClock,
  Check,
  CircleDollarSign,
  ChevronDown,
  ClipboardCheck,
  ClipboardList,
  Download,
  FilePenLine,
  FileSignature,
  FileText,
  Gavel,
  GitBranch,
  HandCoins,
  History,
  Landmark,
  LineChart,
  MapPin,
  NotebookPen,
  Paperclip,
  Plus,
  RefreshCw,
  Scale,
  Send,
  ShieldCheck,
  Store,
  Trash2,
  Unlock,
  Upload,
  UserRound,
  Wallet,
  X,
  type LucideIcon,
} from "lucide-react";
import {
  createContext,
  useContext,
  useEffect,
  useState,
  type ComponentProps,
  type KeyboardEvent,
  type ReactNode,
} from "react";
import { Link, useNavigate, useParams } from "react-router-dom";

import { api } from "@/api/client";
import { FinancialAnalysisSummary, FinancialStressComparison } from "@/components/FinancialAnalysisDecision";
import { FinancialAnalysisReadout } from "@/components/FinancialAnalysisReadout";
import { pathLabel, resolveAnalysisPath, resolveStatementBasis, sectionAllowed } from "@/components/analysisPath";
import {
  CLIENT_LABELS,
  CREDIT_LABELS,
  FINANCE_LABELS,
  GUARANTEE_LABELS,
  type ApplicableTemplate,
  type ApprovalTask,
  type ApprovalCondition,
  type Client,
  type CreditApplication,
  type CreditReadiness,
  type CreditSetupState,
  type DationRequest,
  type FieldVisit,
  type FinancialAnalysis,
  type GeneratedContract,
  type Guarantee,
  type GuaranteeFormalizationRequest,
  type GuaranteeReleaseRequest,
  type LoanDetail,
  type Paginated,
  type SuretyEngagement,
  WORKFLOW_LABELS,
} from "@/api/types";
import { useAuth } from "@/auth/AuthContext";
import { ContractSignatories, useContractSignatories } from "@/components/ContractSignatories";
import { hasAnyPerm, hasPerm } from "@/auth/permissions";
import { RestructureRequestPanel } from "@/components/FinancialDecisionPanels";
import {
  PERM_CLIENTS,
  PERM_GUARANTEES,
  PERM_SURETIES,
} from "@/auth/routePerms";
import { PermLink } from "@/components/PermLink";
import { ApprovalConditionsCard } from "@/components/ApprovalConditionsCard";
import { financedShare } from "@/components/financingPlan";
import { CollateralSummaryCard } from "@/components/CollateralSummaryCard";
import { DecisionPanel } from "@/components/DecisionPanel";
import { CbsSettlementPanel } from "@/components/CbsSettlementPanel";
import { RegulatedOfferPanel } from "@/components/RegulatedOfferPanel";
import { CreditGovernancePanel } from "@/components/CreditGovernancePanel";
import { RenewGuaranteesPanel } from "@/components/RenewGuaranteesPanel";
import { SuretyEngagementActions } from "@/components/SuretyEngagementActions";
import { Badge, ErrorState, PaginationBar, Spinner, formatDate, formatMoney } from "@/components/ui";

/** Réponse normalisée de POST …/cbs-situation/ (Perfect crd/situation). */
type CbsCreditSituation = {
  settled?: boolean;
  outstanding?: string;
  days_overdue?: number | null;
  overdue_amount?: string | null;
  currency?: string;
  num_demande?: string;
  ref_demande?: string;
  num_contrat?: string;
  schedule?: Array<Record<string, unknown>>;
  raw?: Record<string, unknown>;
};
interface WorkflowInstance {
  id: string;
  object_id: string;
  status: string;
  current_order: number;
  created_at?: string;
  tasks: {
    id: string;
    step_name: string;
    status: string;
    opinion: string;
    opinion_display: string;
    acted_by_display: string | null;
    decision_comment: string;
    proposed_amount: string | null;
    committee_record?: {
      minutes?: { name: string; version: number; sha256: string; amount: string };
      counts?: { eligible: number; for: number; against: number; abstentions: number };
      participants?: { user: string; name: string; vote: "FOR" | "AGAINST" | "ABSTAIN"; conflict: boolean }[];
    };
  }[];
}

function lbl(map: Record<string, string>, key: string) {
  return map[key] || key || "—";
}

interface TimelineEvent {
  timestamp: string;
  kind: "CREATION" | "WORKFLOW" | "DECISION";
  event: string;
  actor: string | null;
  comment: string;
  step: string | null;
  opinion?: string | null;
}

const TIMELINE_LABELS: Record<string, string> = {
  CREATED: "Création du dossier",
  SUBMITTED: "Soumis au circuit d'approbation",
  RESUBMITTED: "Re-soumis après correction",
  REROUTED: "Montant révisé soumis au circuit compétent",
  SETUP_REVIEWED: "Contrôle final validé",
  RECLASSEMENT_PIECES: "Pièces reclassées à contenu identique",
  SETUP_COMPLEMENTS_REQUESTED: "Compléments demandés par l'administration crédit",
  SETUP_AUTHORIZED: "Mise en place autorisée par l'administration crédit",
  SETUP_AUTHORIZATION_REVOKED: "Autorisation de mise en place retirée",
  SETUP_TRANSMITTED: "Mise en place confirmée",
  SETUP_LOCAL: "Décaissement enregistré dans FinFlow",
  CANCELLED: "Soumission annulée",
  RETURNED_STEP: "Renvoyé à l'étape précédente",
  RETURNED_SUBMITTER: "Renvoyé au soumissionnaire",
  APPROVED: "Étape approuvée",
  REJECTED: "Dossier rejeté",
  RETURNED: "Dossier renvoyé",
};

const TIMELINE_TONE: Record<string, string> = {
  CREATED: "muted",
  SUBMITTED: "info",
  RESUBMITTED: "info",
  REROUTED: "info",
  SETUP_REVIEWED: "info",
  SETUP_COMPLEMENTS_REQUESTED: "warning",
  SETUP_AUTHORIZED: "success",
  SETUP_AUTHORIZATION_REVOKED: "warning",
  SETUP_TRANSMITTED: "success",
  CANCELLED: "warning",
  RETURNED_STEP: "warning",
  RETURNED_SUBMITTER: "warning",
  APPROVED: "success",
  REJECTED: "danger",
  RETURNED: "warning",
};

// Extrait un message lisible d'une erreur API (formats DRF variés).
function extractApiError(e: unknown, fallback: string): string {
  const data = (e as { response?: { data?: unknown } })?.response?.data;
  const errors =
    data && typeof data === "object" && "errors" in data
      ? (data as { errors: unknown }).errors
      : data;
  if (typeof errors === "string") return errors;
  if (Array.isArray(errors)) return errors.filter(Boolean).join(" ");
  if (errors && typeof errors === "object") {
    const parts: string[] = [];
    for (const value of Object.values(errors as Record<string, unknown>)) {
      if (Array.isArray(value)) parts.push(value.filter(Boolean).join(" "));
      else if (value) parts.push(String(value));
    }
    if (parts.length) return parts.join(" ");
  }
  return fallback;
}

const CBS_SITUATION_FALLBACK =
  "Impossible de consulter la situation du crédit pour le moment. Veuillez réessayer ultérieurement.";

/** Masque les détails techniques (HTTP, stack, URL…) côté UI. */
function friendlyCbsSituationError(e: unknown): string {
  const response = (e as { response?: { status?: number } })?.response;
  const status = response?.status;
  if (
    !response ||
    status === 502 ||
    status === 503 ||
    status === 504 ||
    (typeof status === "number" && status >= 500)
  ) {
    return "Le système bancaire est temporairement inaccessible. Veuillez réessayer dans quelques instants.";
  }
  const raw = extractApiError(e, CBS_SITUATION_FALLBACK).trim();
  const low = raw.toLowerCase();
  const technical =
    /https?:\/\//i.test(raw) ||
    /\bhttp\s*\d{3}\b/i.test(raw) ||
    /traceback|exception|stack|timeout|ssl|socket|errno|crd\/|adh\/|gateway|bearer|oauth|client_secret|requests\.|urllib/i.test(
      low,
    );
  if (!raw || technical) return CBS_SITUATION_FALLBACK;
  return raw;
}

function formalizationTone(
  status: string,
): "success" | "warning" | "danger" | "info" | "muted" {
  switch (status) {
    case "COMPLETED":
    case "APPROVED":
      return "success";
    case "REJECTED":
      return "danger";
    case "RETURNED":
      return "warning";
    case "IN_PROGRESS":
    case "IN_APPROVAL":
      return "info";
    default:
      return "muted";
  }
}

const FORMALIZATION_STATUS_LABEL: Record<string, string> = {
  DRAFT: "Formalisation : brouillon",
  IN_PROGRESS: "Formalisation en cours",
  IN_APPROVAL: "Formalisation en validation",
  APPROVED: "Formalisation approuvée",
  RETURNED: "Formalisation retournée",
  REJECTED: "Formalisation rejetée",
  CANCELLED: "Formalisation annulée",
  COMPLETED: "Formalisée",
};

function GuaranteeDossierStatus({ g }: { g: Guarantee }) {
  const formalization = g.formalization;
  if (
    g.status === "RELEASED" ||
    g.status === "REALIZED" ||
    g.status === "TRANSFERRED"
  ) {
    return (
      <span className="guarantee-dossier-status">
        <Badge
          value={g.status}
          label={lbl(GUARANTEE_LABELS.status, g.status)}
        />
      </span>
    );
  }
  if (g.status === "ACTIVE") {
    return (
      <span className="guarantee-dossier-status">
        <Badge
          value="ACTIVE"
          label="Active"
          tone="success"
          title="Formalisation terminée"
        />
      </span>
    );
  }
  if (!formalization) {
    return (
      <span className="guarantee-dossier-status">
        <Badge value="PENDING" label="Non formalisée" tone="muted" />
      </span>
    );
  }
  const showStage =
    !!formalization.legal_stage &&
    formalization.legal_stage !== "NOT_SENT" &&
    formalization.status !== "COMPLETED" &&
    formalization.status !== "CANCELLED" &&
    formalization.status !== "REJECTED";
  return (
    <span className="guarantee-dossier-status">
      <Badge
        value={formalization.status}
        label={
          FORMALIZATION_STATUS_LABEL[formalization.status] ||
          formalization.status_display ||
          formalization.status
        }
        tone={formalizationTone(formalization.status)}
        title="Statut de formalisation"
      />
      {showStage && (
        <em className="muted small">
          {formalization.legal_stage_display || formalization.legal_stage}
        </em>
      )}
    </span>
  );
}

function describeGuarantee(g: Guarantee): string {
  if (g.guarantee_type === "MORTGAGE") {
    return [g.document_number, g.address].filter(Boolean).join(" — ");
  }
  if (g.guarantee_type === "PLEDGE" && g.pledge_category === "VEHICLE") {
    return [g.brand, g.model_name, g.registration].filter(Boolean).join(" ");
  }
  if (g.guarantee_type === "FINANCIAL") {
    const t = g.financial_type
      ? GUARANTEE_LABELS.financial_type[g.financial_type]
      : "";
    return [t, g.account_number].filter(Boolean).join(" — ");
  }
  return "";
}

type DocItem = { label: string; url: string };

const GUARANTEE_DOC_LABELS: Record<string, string> = {
  document_scan: "Scan du document",
  expertise_report_scan: "Rapport d'expertise",
  lease_contract_scan: "Contrat de bail",
  legal_situation_certificate_scan: "Certificat de situation juridique",
  registration_card_scan: "Carte grise",
  mechanical_expertise_scan: "Expertise mécanique",
  technical_inspection_scan: "Visite technique",
  insurance_scan: "Assurance",
  purchase_invoice_scan: "Facture d'achat",
  expertise_certificate_scan: "Certificat d'expertise",
  origin_certificate_scan: "Certificat d'origine / facture",
  pledge_deed_scan: "Acte de nantissement / blocage",
};

function guaranteeDocs(g: Guarantee): DocItem[] {
  const docs: DocItem[] = [];
  for (const [key, label] of Object.entries(GUARANTEE_DOC_LABELS)) {
    const url = (g as unknown as Record<string, unknown>)[key];
    if (typeof url === "string" && url) docs.push({ label, url });
  }
  return docs;
}

function clientDocs(c: Client): DocItem[] {
  const map: [keyof Client, string][] = [
    ["id_document_scan", "Pièce d'identité du client"],
    ["photo", "Photo du client"],
    ["ifu_scan", "IFU"],
    ["rccm_scan", "RCCM"],
    ["manager_id_document_scan", "Pièce d'identité du gérant"],
  ];
  const docs: DocItem[] = [];
  for (const [key, label] of map) {
    const url = c[key];
    if (typeof url === "string" && url) docs.push({ label, url });
  }
  return docs;
}

function DocLink({ label, url }: DocItem) {
  return (
    <a className="doc-chip" href={url} target="_blank" rel="noreferrer">
      <FileText size={15} />
      {label}
    </a>
  );
}

function Row({ term, value }: { term: string; value?: ReactNode }) {
  if (value === null || value === undefined || value === "") return null;
  return (
    <div>
      <dt>{term}</dt>
      <dd>{value}</dd>
    </div>
  );
}

function SubSection({
  icon: Icon,
  title,
  children,
}: {
  icon: LucideIcon;
  title: string;
  children: ReactNode;
}) {
  return (
    <div className="subsection">
      <div className="subsection-title">
        <Icon size={15} />
        {title}
      </div>
      {children}
    </div>
  );
}

// Contexte d'accordéon : permet à chaque ViewSection de savoir si elle est
// dépliée, sans faire descendre les props dans les composants intermédiaires.
const SectionCollapseContext = createContext<{
  isOpen: (id: string) => boolean;
  toggle: (id: string) => void;
} | null>(null);

const DOSSIER_SECTION_ORDER: Record<string, number> = {
  "sec-readiness": 10,
  "sec-client-profile": 20,
  "sec-compliance": 30,
  "sec-applicant": 40,
  "sec-terms": 50,
  "sec-patrimoine": 60,
  "sec-special": 70,
  "sec-financing": 80,
  "sec-schedule": 90,
  "sec-banking": 100,
  "sec-exposure": 110,
  "sec-activity": 120,
  "sec-visits": 130,
  "sec-financial": 140,
  "sec-checklist": 150,
  "sec-documents": 160,
  "sec-aftersales": 170,
  "sec-restructure": 180,
  "sec-contracts": 190,
  "sec-decision": 200,
  "sec-conditions": 210,
  "sec-timeline": 220,
  "sec-workflow": 230,
};

function ViewSection({
  id,
  icon: Icon,
  title,
  description,
  action,
  children,
}: {
  id: string;
  icon: LucideIcon;
  title: string;
  description?: string;
  action?: ReactNode;
  children: ReactNode;
}) {
  const ctx = useContext(SectionCollapseContext);
  const collapsible = !!ctx;
  const open = ctx ? ctx.isOpen(id) : true;
  return (
    <section
      id={id}
      className={`card form-section${collapsible ? " collapsible" : ""}${
        collapsible && !open ? " collapsed" : ""
      }`}
      style={{ order: DOSSIER_SECTION_ORDER[id] ?? 500 }}
    >
      <div
        className="card-title form-section-head"
        {...(collapsible
          ? {
              role: "button",
              tabIndex: 0,
              "aria-expanded": open,
              onClick: () => ctx!.toggle(id),
              onKeyDown: (e: KeyboardEvent) => {
                if (e.key === "Enter" || e.key === " ") {
                  e.preventDefault();
                  ctx!.toggle(id);
                }
              },
            }
          : {})}
      >
        <span className="form-section-icon">
          <Icon size={18} />
        </span>
        <div className="form-section-heading">
          <span className="form-section-title">{title}</span>
          {description && (
            <span className="form-section-desc">{description}</span>
          )}
        </div>
        {action && (
          <div
            className="form-section-action"
            onClick={(e) => e.stopPropagation()}
          >
            {action}
          </div>
        )}
        {collapsible && (
          <ChevronDown size={18} className="form-section-chevron" />
        )}
      </div>
      {open && <div className="card-body">{children}</div>}
    </section>
  );
}

// Scroll-spy : suit la section visible et permet la navigation latérale.
function useScrollSpy(deps: unknown[], initial: string) {
  const [active, setActive] = useState(initial);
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
        if (visible[0]) setActive(visible[0].target.id);
      },
      { rootMargin: "-15% 0px -70% 0px", threshold: [0, 0.25, 0.5, 1] },
    );
    els.forEach((el) => observer.observe(el));
    return () => observer.disconnect();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, deps);
  return [active, setActive] as const;
}

function scrollToSection(id: string) {
  document
    .getElementById(id)
    ?.scrollIntoView({ behavior: "smooth", block: "start" });
}

function mNum(
  metrics: FinancialAnalysis["metrics"] | undefined,
  key: string,
): number | null {
  const v = metrics?.[key];
  return typeof v === "number" && Number.isFinite(v) ? v : null;
}

const ratioFormat = new Intl.NumberFormat("fr-FR", { maximumFractionDigits: 2 });
function fPct(v: number | null): string {
  return v === null ? "—" : `${ratioFormat.format(v)} %`;
}
function fX(v: number | null): string {
  return v === null ? "—" : `${ratioFormat.format(v)} ×`;
}
function fDays(v: number | null): string {
  return v === null ? "—" : `${Math.round(v)} j`;
}
function fRatio(v: number | null): string {
  return v === null ? "—" : ratioFormat.format(v);
}

function boolTone(
  v: boolean | null | undefined,
): "ok" | "warn" | undefined {
  if (v === null || v === undefined) return undefined;
  return v ? "ok" : "warn";
}

function ScorePanel({
  breakdown,
}: {
  breakdown: NonNullable<FinancialAnalysis["score_breakdown"]>;
}) {
  const total = breakdown.total ?? 0;
  const cutoffs = breakdown.risk_cutoffs;
  const tone = cutoffs ? (total >= Number(cutoffs[1]) ? "ok" : total >= Number(cutoffs[2]) ? "mid" : "low")
    : total >= 70 ? "ok" : total >= 50 ? "mid" : "low";
  return (
    <div className={`score-panel score-${tone}`}>
      <div className="score-badge">
        <span className="score-value">{Math.round(total)}</span>
        <span className="score-max">/100</span>
      </div>
      <div className="score-bars">
        <p className="muted small">{breakdown.engine === "CUSTOM" ? "Grille configurée" : "Grille historique"} · poids disponible : {breakdown.effective_weight ?? 100}. Le score est une aide à la décision, pas une probabilité de défaut.</p>
        {!!breakdown.missing_metrics?.length && <p className="muted small">Indicateurs manquants : {breakdown.missing_metrics.join(", ")}. {breakdown.missing_data === "ZERO" ? "Ils sont notés zéro." : "Le score utilise les indicateurs disponibles."}</p>}
        {breakdown.components.map((c) => (
          <div key={c.key} className="score-bar-row">
            <span className="score-bar-label">
              {c.label}
              <em>({c.weight}%)</em>
              {c.raw_value != null && <small>Valeur : {c.raw_value} · borne défavorable {c.bad} / favorable {c.good}</small>}
            </span>
            <span className="score-bar-track">
              <span
                className="score-bar-fill"
                style={{ width: `${c.score ?? 0}%` }}
              />
            </span>
            <span className="score-bar-num">
              {c.score === null ? "—" : Math.round(c.score)}
            </span>
          </div>
        ))}
      </div>
    </div>
  );
}

interface DossierSchedule {
  recorded: boolean;
  origin: string | null;
  note: string;
  first_installment: string | null;
  total_interest: string;
  total_savings: string;
  total_repayment: string;
  rows: { number: number; due_date: string; principal: string; interest: string; savings: string; total: string; balance: string }[];
}

function useDossierSchedule(application?: CreditApplication) {
  return useQuery({
    queryKey: ["credit-schedule", application?.id, application?.updated_at ?? application?.status],
    queryFn: async () => (await api.get<DossierSchedule>(`/credit-applications/${application!.id}/schedule/`)).data,
    enabled: !!application,
  });
}

function DossierScheduleTable({ query, cur }: { query: ReturnType<typeof useDossierSchedule>; cur: string }) {
  const [showSchedule, setShowSchedule] = useState(false);
  if (query.isLoading) return <p className="muted small">Chargement de l’échéancier…</p>;
  const schedule = query.data;
  if (query.isError || !schedule) return <p role="alert">Échéancier indisponible. <button type="button" className="btn btn-ghost" onClick={() => query.refetch()}>Réessayer</button></p>;
  if (!schedule.rows.length) return <p className="muted small">{schedule.note}</p>;
  return <>
    <div className="metric-grid">
      <Metric
        label="Première échéance hors épargne"
        value={formatMoney(schedule.first_installment, cur)}
      />
      <Metric label="Nombre d'échéances" value={schedule.rows.length} />
      <Metric label="Intérêts totaux" value={formatMoney(schedule.total_interest, cur)} />
      {Number(schedule.total_savings) > 0 && (
        <Metric label="Épargne totale" value={formatMoney(schedule.total_savings, cur)} />
      )}
      <Metric label={Number(schedule.total_savings) > 0 ? "Total à verser, épargne comprise" : "Total à rembourser"} value={formatMoney(schedule.total_repayment, cur)} />
    </div>
    <p className="muted small">
      {schedule.recorded ? "Échéances enregistrées sur le prêt." : "Prévision calculée avec les conditions du dossier."}
      {schedule.origin && ` Date d’effet du calcul : ${formatDate(schedule.origin)}.`}
    </p>
    <button
      className="btn btn-ghost btn-sm"
      onClick={() => setShowSchedule((v) => !v)}
    >
      <CalendarClock size={15} />
      {showSchedule
        ? "Masquer le tableau d'amortissement"
        : "Voir le tableau d'amortissement"}
    </button>
    {showSchedule && (
      <div className="table-scroll" style={{ marginTop: 12 }}>
        <table className="table">
          <thead>
            <tr>
              <th>N°</th>
              <th>Date</th>
              <th className="num">Capital</th>
              <th className="num">Intérêt</th>
              {Number(schedule.total_savings) > 0 && <th className="num">Épargne</th>}
              <th className="num">Montant échéance</th>
              <th className="num">Capital restant</th>
            </tr>
          </thead>
          <tbody>
            {schedule.rows.map((row) => (
              <tr key={row.number}>
                <td>{row.number}</td>
                <td>{formatDate(row.due_date)}</td>
                <td className="num">{formatMoney(row.principal, cur)}</td>
                <td className="num">{formatMoney(row.interest, cur)}</td>
                {Number(schedule.total_savings) > 0 && (
                  <td className="num">{formatMoney(row.savings, cur)}</td>
                )}
                <td className="num">{formatMoney(row.total, cur)}</td>
                <td className="num">{formatMoney(row.balance, cur)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    )}
  </>;
}

function Metric({
  label,
  value,
  tone,
}: {
  label: string;
  value: ReactNode;
  tone?: "ok" | "warn";
}) {
  return (
    <div className={`metric${tone ? ` metric-${tone}` : ""}`}>
      <span className="metric-label">{label}</span>
      <span className="metric-value">{value}</span>
    </div>
  );
}

export function AnalysisDetail({
  analysis,
  currency,
  appId,
  paymentCycle,
  standalone = false,
}: {
  analysis: FinancialAnalysis;
  currency: string;
  appId: string;
  paymentCycle?: { client: number | null; supplier: number | null };
  standalone?: boolean;
}) {
  const qc = useQueryClient();
  const removeAnalysis = useMutation({
    mutationFn: async () => api.delete(`/financial-analyses/${analysis.id}/`),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["financial-analysis", appId] });
    },
  });
  const cur = currency;
  const isCorp = analysis.client_type === "CORPORATE";
  const isGroupement = analysis.client_type === "PROFESSIONAL";
  const path = resolveAnalysisPath({
    clientType: analysis.client_type,
    individualProfile: analysis.individual_profile,
    hasSideActivity: analysis.has_side_activity,
    statementBasis: isCorp ? resolveStatementBasis(analysis.analysis_details) : "RECONSTITUTED",
  });
  const flags = analysis.flags;
  const m = analysis.metrics;
  const statementPeriod = m.statement_period as { start?: string; end?: string } | undefined;
  const periodLabel = path === "STATEMENTS" && statementPeriod?.start && statementPeriod.end
    ? `arrêté du ${formatDate(statementPeriod.start)} au ${formatDate(statementPeriod.end)}`
    : `période déclarée · ${FINANCE_LABELS.reference_period[analysis.reference_period] || analysis.reference_period}`;
  const rl = (v: string) =>
    v ? (FINANCE_LABELS.risk_level[v] ?? v) : undefined;
  const ql = (v: string) =>
    v ? (FINANCE_LABELS.quality_level[v] ?? v) : undefined;
  const hasSector = [
    analysis.sector, analysis.sub_sector, analysis.sector_risk_level, analysis.sector_comment,
    analysis.market_dynamic, analysis.value_chain_position, analysis.sector_outlook,
    analysis.seasonality_level, analysis.competition_intensity, analysis.supplier_dependency,
    analysis.client_concentration, analysis.input_price_sensitivity, analysis.fx_exposure,
    analysis.regulatory_sensitivity, analysis.climate_sensitivity,
  ].some(Boolean);
  const hasES = [
    analysis.es_category, analysis.es_risk_level, analysis.es_comment, analysis.es_mitigation_plan,
    analysis.env_permit_required, analysis.eia_required, analysis.es_action_required, analysis.es_insurance,
    analysis.waste_management, analysis.resource_use, analysis.chemicals_pesticides, analysis.nuisances_emissions,
    analysis.working_conditions, analysis.occupational_safety, analysis.child_forced_labor_risk,
    analysis.community_impact, analysis.land_resettlement_risk, analysis.exclusion_list_ok,
    analysis.es_regulatory_compliance, analysis.jobs_created != null, analysis.jobs_maintained != null,
  ].some(Boolean);

  return (
    <div className="analysis-item">
      <div className="analysis-item-head">
        <div className="analysis-author">
          <UserRound size={15} />
          <div>
            <strong>{analysis.created_by_display || "Auteur inconnu"}</strong>
            {analysis.author_role && (
              <span className="analysis-role">{analysis.author_role}</span>
            )}
            {analysis.is_draft && (
              <Badge value="DRAFT" label="Brouillon" />
            )}
            {analysis.is_reference && (
              <Badge value="REFERENCE" label="Référence" />
            )}
          </div>
        </div>
        <div className="analysis-head-right">
          {analysis.recommendation && (
            <Badge
              value={analysis.recommendation}
              label={
                `Avis enregistré : ${FINANCE_LABELS.recommendation[analysis.recommendation] || analysis.recommendation}`
              }
            />
          )}
          {!standalone && <Link
            className="btn btn-ghost btn-sm"
            to={`/dossiers/${appId}/analyse-financiere/${analysis.id}?lecture=1`}
          >
            <FileText size={14} />
            Consulter
          </Link>}
          {!standalone && analysis.can_edit && (
            <Link
              className="btn btn-ghost btn-sm"
              to={`/dossiers/${appId}/analyse-financiere/${analysis.id}`}
            >
              <FilePenLine size={14} />
              {analysis.is_draft ? "Continuer" : "Modifier"}
            </Link>
          )}
          {!standalone && analysis.can_edit && (
            <button
              type="button"
              className="btn btn-ghost btn-sm"
              disabled={removeAnalysis.isPending}
              onClick={() => {
                if (window.confirm("Supprimer cette analyse financière ?")) removeAnalysis.mutate();
              }}
            >
              <Trash2 size={14} />
              Supprimer
            </button>
          )}
        </div>
      </div>
      {removeAnalysis.isError && <p className="form-error">La suppression n&apos;a pas abouti. Le dossier est peut-être déjà soumis.</p>}

      <p className="muted small" style={{ marginTop: 0 }}>
        {pathLabel(path)}{" "}
        · {periodLabel}
        {analysis.analysis_date
          ? ` · analyse du ${formatDate(analysis.analysis_date)}`
          : ""}
        {` · enregistrée le ${formatDate(analysis.created_at)}`}
      </p>

      <FinancialAnalysisSummary analysis={analysis} currency={cur} />
      <section className="analysis-chapter" aria-label="Calcul de la capacité">
        <h3 className="analysis-chapter-title">Calcul de la capacité de remboursement</h3>
        <FinancialAnalysisReadout analysis={analysis} currency={cur} part="capacity" paymentCycle={paymentCycle} />
      </section>
      <FinancialStressComparison analysis={analysis} currency={cur} />

      <section className="analysis-chapter" aria-label="Détails et justificatifs">
        <h3 className="analysis-chapter-title">Détails et justificatifs</h3>
        {(analysis.strengths ||
          analysis.weaknesses ||
          (typeof analysis.analysis_details?.monitoring_plan === "string" && analysis.analysis_details.monitoring_plan)) && (
          <details className="financial-disclosure">
            <summary>Synthèse structurée</summary>
            {analysis.strengths && (
              <div className="synthesis-block synthesis-ok">
                <strong>Points forts</strong>
                <p className="prose">{analysis.strengths}</p>
              </div>
            )}
            {analysis.weaknesses && (
              <div className="synthesis-block synthesis-warn">
                <strong>Points de vigilance</strong>
                <p className="prose">{analysis.weaknesses}</p>
              </div>
            )}
            {typeof analysis.analysis_details?.monitoring_plan === "string" && analysis.analysis_details.monitoring_plan && (
              <div className="analysis-note">
                <p className="subsection-label">Plan de suivi</p>
                <p className="prose">{analysis.analysis_details.monitoring_plan}</p>
              </div>
            )}
          </details>
        )}

        {analysis.comment && (
          <details className="financial-disclosure">
            <summary>Avis de l'analyste</summary>
            <p className="prose">{analysis.comment}</p>
          </details>
        )}

        <FinancialAnalysisReadout analysis={analysis} currency={cur} part="topics" paymentCycle={paymentCycle} />

        {hasSector && sectionAllowed("fa-sector", path, analysis.protected_analysis_sections) && (
          <details className="financial-disclosure">
            <summary>Analyse sectorielle</summary>
            <dl className="def-list two">
              {analysis.sector && (
                <Row
                  term="Secteur"
                  value={FINANCE_LABELS.sector[analysis.sector] ?? analysis.sector}
                />
              )}
              <Row term="Sous-secteur / filière" value={analysis.sub_sector || undefined} />
              {analysis.value_chain_position && (
                <Row
                  term="Chaîne de valeur"
                  value={
                    FINANCE_LABELS.value_chain_position[
                      analysis.value_chain_position
                    ] ?? analysis.value_chain_position
                  }
                />
              )}
              {analysis.market_dynamic && (
                <Row
                  term="Dynamique du marché"
                  value={
                    FINANCE_LABELS.market_dynamic[analysis.market_dynamic] ??
                    analysis.market_dynamic
                  }
                />
              )}
              <Row term="Saisonnalité" value={rl(analysis.seasonality_level)} />
              <Row term="Concurrence" value={rl(analysis.competition_intensity)} />
              <Row term="Dépendance fournisseurs" value={rl(analysis.supplier_dependency)} />
              <Row term="Concentration clientèle" value={rl(analysis.client_concentration)} />
              <Row term="Sensibilité prix intrants" value={rl(analysis.input_price_sensitivity)} />
              <Row term="Exposition devises / imports" value={rl(analysis.fx_exposure)} />
              <Row term="Sensibilité réglementaire" value={rl(analysis.regulatory_sensitivity)} />
              <Row term="Sensibilité climatique" value={rl(analysis.climate_sensitivity)} />
              <Row term="Risque sectoriel global" value={rl(analysis.sector_risk_level)} />
            </dl>
            {analysis.sector_outlook && (
              <p className="prose">
                <strong>Perspectives : </strong>
                {analysis.sector_outlook}
              </p>
            )}
            {analysis.sector_comment && (
              <p className="prose">{analysis.sector_comment}</p>
            )}
          </details>
        )}

        {hasES && sectionAllowed("fa-es", path, analysis.protected_analysis_sections) && (
          <details className="financial-disclosure">
            <summary>Analyse environnementale & sociale (E&S)</summary>
            <dl className="def-list two">
              {analysis.es_category && (
                <Row
                  term="Catégorie E&S"
                  value={
                    FINANCE_LABELS.es_category[analysis.es_category] ??
                    analysis.es_category
                  }
                />
              )}
              <Row
                term="Liste d'exclusion"
                value={analysis.exclusion_list_ok ? "Conforme" : "Non conforme"}
              />
              <Row
                term="Conformité réglementaire E&S"
                value={analysis.es_regulatory_compliance ? "Oui" : "Non"}
              />
              <Row
                term="Autorisation environnementale"
                value={
                  analysis.env_permit_required
                    ? analysis.env_permit_obtained
                      ? `Obtenue${analysis.permit_reference ? ` (${analysis.permit_reference})` : ""}`
                      : "Requise — non obtenue"
                    : "Non requise"
                }
              />
              <Row
                term="Étude d'impact (EIE)"
                value={
                  analysis.eia_required
                    ? analysis.eia_done
                      ? "Réalisée"
                      : "Requise — non réalisée"
                    : "Non requise"
                }
              />
              <Row term="Gestion des déchets" value={ql(analysis.waste_management)} />
              <Row term="Usage eau / énergie" value={ql(analysis.resource_use)} />
              <Row term="Produits chimiques / pesticides" value={ql(analysis.chemicals_pesticides)} />
              <Row term="Nuisances / pollution" value={ql(analysis.nuisances_emissions)} />
              <Row term="Conditions de travail" value={ql(analysis.working_conditions)} />
              <Row term="Sécurité & santé au travail" value={ql(analysis.occupational_safety)} />
              <Row term="Risque travail enfants / forcé" value={rl(analysis.child_forced_labor_risk)} />
              <Row term="Impact communautés" value={ql(analysis.community_impact)} />
              <Row term="Enjeux fonciers / réinstallation" value={rl(analysis.land_resettlement_risk)} />
              <Row
                term="Emplois créés"
                value={
                  analysis.jobs_created !== null
                    ? `${analysis.jobs_created}${
                        analysis.jobs_women !== null || analysis.jobs_youth !== null
                          ? ` (dont ${analysis.jobs_women ?? 0} F / ${analysis.jobs_youth ?? 0} jeunes)`
                          : ""
                      }`
                    : undefined
                }
              />
              <Row
                term="Emplois maintenus"
                value={
                  analysis.jobs_maintained !== null
                    ? String(analysis.jobs_maintained)
                    : undefined
                }
              />
              <Row
                term="Plan d'action E&S exigé"
                value={analysis.es_action_required ? "Oui" : "Non"}
              />
              <Row
                term="Assurances E&S"
                value={analysis.es_insurance ? "Oui" : "Non"}
              />
              <Row term="Risque E&S global" value={rl(analysis.es_risk_level)} />
            </dl>
            {analysis.es_mitigation_plan && (
              <p className="prose">
                <strong>Plan d'atténuation (PGES) : </strong>
                {analysis.es_mitigation_plan}
              </p>
            )}
            {analysis.es_comment && (
              <p className="prose">{analysis.es_comment}</p>
            )}
          </details>
        )}

        {analysis.documents.length > 0 && (
          <details className="financial-disclosure">
            <summary>Pièces justificatives</summary>
            <div className="doc-row">
              {analysis.documents.map((d) => (
                <DocLink key={d.id} label={d.label || "Document"} url={d.file} />
              ))}
            </div>
          </details>
        )}

        <details className="financial-disclosure">
          <summary>Ratios approfondis et score</summary>
          {analysis.score_breakdown && analysis.score_breakdown.total !== null && analysis.score_breakdown.total !== undefined && (
            <ScorePanel breakdown={analysis.score_breakdown} />
          )}
          {analysis.score_breakdown?.total === null && !!analysis.score_breakdown.missing_metrics?.length && (
            <p className="form-error">Score non calculable : {analysis.score_breakdown.missing_metrics.join(", ")}. Complétez les indicateurs exigés par la grille.</p>
          )}
          <div className="analysis-block">
            <div className="metric-grid">
              {isCorp ? (
                <>
                  <Metric label="DSCR global" value={fX(mNum(m, "global_dscr"))} tone={boolTone(flags?.dscr_ok)} />
                  <Metric label="Couverture charges fin." value={fX(mNum(m, "interest_coverage"))} tone={boolTone(flags?.interest_coverage_ok)} />
                  <Metric label="Autonomie financière" value={fPct(mNum(m, "financial_autonomy"))} tone={boolTone(flags?.autonomy_ok)} />
                  <Metric label="Gearing (dettes fin./CP)" value={fRatio(mNum(m, "gearing"))} tone={boolTone(flags?.gearing_ok)} />
                  <Metric label="Liquidité générale" value={fRatio(mNum(m, "current_ratio"))} tone={boolTone(flags?.current_ratio_ok)} />
                  <Metric label="Liquidité réduite" value={fRatio(mNum(m, "quick_ratio"))} />
                  <Metric label="Fonds de roulement (FR)" value={formatMoney(mNum(m, "working_capital"), cur)} />
                  <Metric label="Besoin en fonds de roulement (BFR)" value={formatMoney(mNum(m, "bfr"), cur)} />
                  <Metric label="Trésorerie nette (TN)" value={formatMoney(mNum(m, "treasury_net"), cur)} />
                  <Metric label="BFR (jours de CA)" value={fDays(mNum(m, "bfr_days"))} />
                  <Metric label="Délai clients (DSO)" value={fDays(mNum(m, "dso_days"))} />
                  <Metric label="Délai fournisseurs (DPO)" value={fDays(mNum(m, "dpo_days"))} />
                  <Metric label="Rotation stocks (DIO)" value={fDays(mNum(m, "dio_days"))} />
                  <Metric label="Rentabilité financière (ROE)" value={fPct(mNum(m, "roe"))} />
                  <Metric label="Rentabilité économique (ROA)" value={fPct(mNum(m, "roa"))} />
                  <Metric label="Seuil rentabilité (ventilation validée)" value={formatMoney(mNum(m, "break_even_turnover"), cur)} />
                  <Metric label="Croissance du CA" value={fPct(mNum(m, "turnover_growth"))} />
                  <Metric label="Croissance du résultat" value={fPct(mNum(m, "result_growth"))} />
                </>
              ) : isGroupement ? (
                <>
                  <Metric label="Taux d'endettement global" value={fPct(mNum(m, "debt_ratio"))} tone={boolTone(flags?.debt_ratio_ok)} />
                  <Metric label="Revenus collectifs historiques" value={formatMoney(mNum(m, "collective_income"), cur)} />
                  <Metric label="Charges collectives" value={formatMoney(mNum(m, "collective_charges"), cur)} />
                  <Metric label="Capacité nette retenue" value={formatMoney(mNum(m, "repayment_capacity"), cur)} tone={boolTone(flags?.capacity_ok)} />
                  <Metric label="Participation des cotisants" value={fPct(mNum(m, "contribution_concentration"))} />
                  <Metric label="Part du principal cotisant" value={fPct(mNum(m, "largest_contributor_share"))} />
                </>
              ) : (
                <>
                  <Metric label="Taux d'endettement global" value={fPct(mNum(m, "debt_ratio"))} tone={boolTone(flags?.debt_ratio_ok)} />
                  <Metric label="Reste à vivre / personne" value={formatMoney(mNum(m, "disposable_per_capita"), cur)} tone={boolTone(flags?.living_wage_ok)} />
                  {Number(analysis.net_salary) > 0 && (
                    <Metric label="Quotité cessible disponible" value={formatMoney(mNum(m, "transferable_quota_available"), cur)} tone={boolTone(flags?.quota_ok)} />
                  )}
                  {mNum(m, "turnover_growth") != null && (
                    <Metric label="Croissance du CA d'activité" value={fPct(mNum(m, "turnover_growth"))} />
                  )}
                  {mNum(m, "result_growth") != null && (
                    <Metric label="Croissance du résultat d'activité" value={fPct(mNum(m, "result_growth"))} />
                  )}
                </>
              )}
              <Metric label="Couverture par garanties" value={fPct(mNum(m, "guarantee_coverage"))} tone={boolTone(flags?.guarantee_ok)} />
            </div>
          </div>
        </details>
        <details className="financial-disclosure">
          <summary>Rapprochements, formules et indicateurs enregistrés</summary>
          <FinancialAnalysisReadout analysis={analysis} currency={cur} part="evidence" paymentCycle={paymentCycle} />
        </details>
      </section>
    </div>
  );
}

function ArchivedFinancialAnalysis(props: ComponentProps<typeof AnalysisDetail>) {
  const [open, setOpen] = useState(false);
  const { analysis } = props;
  return <details className="financial-disclosure" onToggle={event => setOpen(event.currentTarget.open)}>
    <summary>{formatDate(analysis.created_at)} · {analysis.created_by_display || "Auteur inconnu"}
      {analysis.is_draft && " · Brouillon"}
      {analysis.recommendation && ` · ${FINANCE_LABELS.recommendation[analysis.recommendation] || analysis.recommendation}`}
    </summary>
    {open && <AnalysisDetail {...props} />}
  </details>;
}

function FinancialAnalysesSection({
  analyses,
  currency,
  appId,
  canContribute,
  loading,
  error,
  onRetry,
  paymentCycle,
}: {
  analyses: FinancialAnalysis[];
  currency: string;
  appId: string;
  canContribute: boolean;
  loading: boolean;
  error: boolean;
  onRetry: () => void;
  paymentCycle?: { client: number | null; supplier: number | null };
}) {
  const ordered = [...analyses].sort((left, right) =>
    right.created_at.localeCompare(left.created_at)
    || right.id.localeCompare(left.id));
  const primary = ordered.find(a => a.is_reference && !a.is_draft)
    ?? ordered.find(a => !a.is_draft) ?? ordered[0];
  const history = ordered.filter(a => a.id !== primary?.id);
  return (
    <ViewSection
      id="sec-financial"
      icon={LineChart}
      title="Analyses financières"
      description={
        analyses.length > 1
          ? `${analyses.length} analyses réalisées au fil du circuit.`
          : undefined
      }
      action={
        canContribute ? (
          <Link
            className="btn btn-ghost btn-sm"
            to={`/dossiers/${appId}/analyse-financiere`}
          >
            <Plus size={14} />
            Ajouter une analyse
          </Link>
        ) : undefined
      }
    >
      {error ? <div role="alert"><p className="form-error">Impossible de charger les analyses financières.</p><button type="button" className="btn btn-ghost btn-sm" onClick={onRetry}>Réessayer</button></div> : loading ? <p className="muted">Chargement des analyses financières…</p> : !primary ? (
        <p className="muted small">Aucune analyse financière enregistrée.</p>
      ) : (
        <div className="analysis-list">
          <AnalysisDetail key={primary.id} analysis={primary} currency={currency} appId={appId} paymentCycle={paymentCycle} />
          {history.length > 0 && <section aria-label="Autres analyses du dossier">
            <h3 className="analysis-chapter-title">Autres analyses du dossier ({history.length})</h3>
            {history.map(a => <ArchivedFinancialAnalysis key={a.id} analysis={a} currency={currency} appId={appId} paymentCycle={paymentCycle} />)}
          </section>}
        </div>
      )}
    </ViewSection>
  );
}

const VISIT_PLACES = [
  { value: "HOME", label: "Domicile" },
  { value: "ACTIVITY", label: "Lieu d'activité" },
  { value: "GUARANTEE", label: "Bien donné en garantie" },
];
const VISIT_PEOPLE = [
  { value: "CLIENT", label: "Le client" },
  { value: "OTHER", label: "Quelqu'un d'autre" },
  { value: "ABSENT", label: "Personne" },
];
const VISIT_CONCLUSIONS = [
  { value: "COHERENT", label: "Conforme au dossier" },
  { value: "GAP", label: "Écart constaté" },
];

function visitLabel(options: { value: string; label: string }[], value?: string) {
  return options.find((item) => item.value === value)?.label;
}

function FieldVisitsCard({
  appId,
  canAdd,
}: {
  appId: string;
  canAdd: boolean;
}) {
  const qc = useQueryClient();
  const [open, setOpen] = useState(false);
  const [visitDate, setVisitDate] = useState("");
  const [report, setReport] = useState("");
  const [geoCoordinates, setGeoCoordinates] = useState("");
  const [places, setPlaces] = useState<string[]>([]);
  const [personMet, setPersonMet] = useState("");
  const [conclusion, setConclusion] = useState("");
  const [photos, setPhotos] = useState<File[]>([]);
  const [minutes, setMinutes] = useState<File | null>(null);
  const [error, setError] = useState<string | null>(null);

  const { data: visits } = useQuery({
    queryKey: ["field-visits", appId],
    queryFn: async () =>
      (
        await api.get<Paginated<FieldVisit>>("/field-visits/", {
          params: { application: appId },
        })
      ).data,
    enabled: !!appId,
  });

  const addMutation = useMutation({
    mutationFn: async () => {
      const fd = new FormData();
      fd.append("application", appId);
      fd.append("visit_date", visitDate);
      fd.append("report", report);
      fd.append("geo_coordinates", geoCoordinates.trim());
      fd.append("visited_places", JSON.stringify(places));
      fd.append("person_met", personMet);
      fd.append("conclusion", conclusion);
      photos.forEach((file) => fd.append("photos", file));
      if (minutes) fd.append("minutes", minutes);
      return (await api.post("/field-visits/", fd)).data;
    },
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["field-visits", appId] });
      setOpen(false);
      setVisitDate("");
      setReport("");
      setGeoCoordinates("");
      setPlaces([]);
      setPersonMet("");
      setConclusion("");
      setPhotos([]);
      setMinutes(null);
      setError(null);
    },
    onError: () => setError("Enregistrement de la visite impossible."),
  });

  function save() {
    if (!visitDate) {
      setError("La date de visite est obligatoire.");
      return;
    }
    setError(null);
    addMutation.mutate();
  }

  return (
    <ViewSection id="sec-visits" icon={MapPin} title="Visites terrain">
      {visits && visits.results.length > 0 ? (
        <div className="visit-list">
          {visits.results.map((v) => (
            <div key={v.id} className="visit-item">
              <div className="visit-item-head">
                <div className="analysis-author">
                  <UserRound size={15} />
                  <div>
                    <strong>{v.visited_by_display || "Auteur inconnu"}</strong>
                    {v.visitor_role && (
                      <span className="analysis-role">{v.visitor_role}</span>
                    )}
                  </div>
                </div>
                <span className="visit-date">
                  <MapPin size={14} /> {formatDate(v.visit_date)}
                </span>
              </div>
              {(v.visited_places?.length || v.person_met || v.conclusion) && (
                <dl className="def-list two">
                  <Row
                    term="Lieu visité"
                    value={(v.visited_places ?? [])
                      .map((code) => visitLabel(VISIT_PLACES, code) || code)
                      .join(", ") || undefined}
                  />
                  <Row term="Personne rencontrée" value={visitLabel(VISIT_PEOPLE, v.person_met)} />
                  <Row term="Conclusion" value={visitLabel(VISIT_CONCLUSIONS, v.conclusion)} />
                </dl>
              )}
              {v.report && <p className="prose">{v.report}</p>}
              {v.minutes && (
                <a href={v.minutes} target="_blank" rel="noreferrer">
                  <FileText size={14} /> PV de visite
                </a>
              )}
              {v.photos && v.photos.length > 0 && (
                <div className="photo-gallery" style={{ marginTop: 10 }}>
                  {v.photos.map((photo) => (
                    <a key={photo.id} href={photo.image} target="_blank" rel="noreferrer">
                      <img src={photo.image} alt="Photo de la visite" />
                    </a>
                  ))}
                </div>
              )}
              {v.geo_coordinates?.trim() && (
                <a
                  className="muted small"
                  href={`https://maps.google.com/?q=${encodeURIComponent(v.geo_coordinates.trim())}`}
                  target="_blank"
                  rel="noreferrer"
                >
                  <MapPin size={12} /> {v.geo_coordinates.trim()}
                </a>
              )}
            </div>
          ))}
        </div>
      ) : (
        <p className="muted small">Aucune visite terrain enregistrée.</p>
      )}

      {canAdd && !open && (
        <button className="btn btn-ghost btn-sm" onClick={() => setOpen(true)}>
          <Plus size={15} />
          Ajouter une visite
        </button>
      )}

      {canAdd && open && (
        <div className="stack" style={{ marginTop: 12 }}>
          <div className="form-grid two-col">
            <label className="field">
              <span>
                Date de visite <em className="req"> *</em>
              </span>
              <input
                type="date"
                value={visitDate}
                onChange={(e) => setVisitDate(e.target.value)}
              />
            </label>
            <label className="field">
              <span>Coordonnées géographiques</span>
              <input
                value={geoCoordinates}
                onChange={(e) => setGeoCoordinates(e.target.value)}
                placeholder="ex. 5.359952, -4.008256"
              />
            </label>
            <label className="field">
              <span>Personne rencontrée</span>
              <select value={personMet} onChange={(e) => setPersonMet(e.target.value)}>
                <option value="">—</option>
                {VISIT_PEOPLE.map((item) => (
                  <option key={item.value} value={item.value}>{item.label}</option>
                ))}
              </select>
            </label>
            <label className="field">
              <span>Conclusion</span>
              <select value={conclusion} onChange={(e) => setConclusion(e.target.value)}>
                <option value="">—</option>
                {VISIT_CONCLUSIONS.map((item) => (
                  <option key={item.value} value={item.value}>{item.label}</option>
                ))}
              </select>
            </label>
          </div>
          <div className="field">
            <span>Lieu visité</span>
            <div className="checklist">
              {VISIT_PLACES.map((item) => (
                <label className="check-inline" key={item.value}>
                  <input
                    type="checkbox"
                    checked={places.includes(item.value)}
                    onChange={(e) =>
                      setPlaces((prev) =>
                        e.target.checked
                          ? [...prev, item.value]
                          : prev.filter((code) => code !== item.value),
                      )
                    }
                  />
                  <span>{item.label}</span>
                </label>
              ))}
            </div>
          </div>
          <label className="field">
            <span>Compte rendu</span>
            <textarea
              rows={3}
              value={report}
              onChange={(e) => setReport(e.target.value)}
            />
          </label>
          <label className="field">
            <span>PV de visite</span>
            <input
              type="file"
              accept=".pdf,.jpg,.jpeg,.png,.tif,.tiff,application/pdf,image/*"
              onChange={(e) => setMinutes(e.target.files?.[0] ?? null)}
            />
            {minutes && <span className="muted small">{minutes.name}</span>}
          </label>
          <label className="field">
            <span>Photos de la visite</span>
            <input
              type="file"
              accept="image/*"
              multiple
              onChange={(e) => setPhotos([...(e.target.files ?? [])])}
            />
            {photos.length > 0 && (
              <span className="muted small">{photos.map((file) => file.name).join(", ")}</span>
            )}
          </label>
          {error && <div className="form-error">{error}</div>}
          <div className="page-actions">
            <button
              type="button"
              className="btn btn-ghost"
              onClick={() => setOpen(false)}
            >
              Annuler
            </button>
            <button
              type="button"
              className="btn btn-primary"
              onClick={save}
              disabled={addMutation.isPending}
            >
              Enregistrer la visite
            </button>
          </div>
        </div>
      )}
    </ViewSection>
  );
}

function TemplateRow({
  item,
  appId,
  canGenerate,
  canUpload,
  onDone,
}: {
  item: ApplicableTemplate;
  appId: string;
  canGenerate: boolean;
  canUpload: boolean;
  onDone: () => void;
}) {
  const tpl = item.template;
  const [openForm, setOpenForm] = useState(false);
  const [values, setValues] = useState<Record<string, string>>({});
  const [reason, setReason] = useState("");
  const signed = item.generated_contract_requires_rectification ?? (item.generated_contract_status === "SIGNED");
  const canRevise = canGenerate && (!signed || canUpload);
  const mandates = useContractSignatories(appId, canRevise);
  const [signatoryIds, setSignatoryIds] = useState<string[]>([]);
  const [error, setError] = useState<string | null>(null);

  const generate = useMutation({
    mutationFn: async () => {
      const res = await api.post(
        "/generated-contracts/generate/",
        {
          application: appId,
          template: tpl.id,
          extra_values: values,
          signatory_ids: signatoryIds,
          replaces: item.generated_contract_id || undefined,
          revision_reason: signed ? reason.trim() : undefined,
        },
        { validateStatus: (s) => s === 200 || s === 201 || s === 202 },
      );
      return { status: res.status, data: res.data as Record<string, unknown> };
    },
    onSuccess: async (payload) => {
      setError(null);
      setOpenForm(false);
      setReason("");
      onDone();
      const taskId =
        typeof payload.data?.task_id === "string"
          ? payload.data.task_id
          : null;
      if (
        (payload.status === 202 || payload.data?.status === "queued") &&
        taskId
      ) {
        try {
          const { pollAsyncTask } = await import("@/utils/pollAsyncTask");
          await pollAsyncTask(taskId, { onTick: onDone, maxAttempts: 30 });
          onDone();
        } catch (e) {
          setError(
            e instanceof Error
              ? e.message
              : "La génération du contrat a échoué.",
          );
        }
      }
    },
    onError: (e) =>
      setError(extractApiError(e, "La génération du contrat a échoué.")),
  });

  const hasExtra = (tpl.extra_fields?.length ?? 0) > 0;

  function trigger() {
    if (hasExtra || signed || !mandates.isSuccess || mandates.data.length) {
      setOpenForm(true);
      return;
    }
    generate.mutate();
  }

  return (
    <div className="contract-template-row">
      <div className="contract-template-info">
        <span className="contract-template-icon">
          <FileText size={16} />
        </span>
        <div>
          <strong>{tpl.name}</strong>
          <div className="contract-template-badges">
            {tpl.category_display && (
              <span className="chip chip-muted">{tpl.category_display}</span>
            )}
            {tpl.is_required && (
              <span className="chip chip-warn">Obligatoire</span>
            )}
            {item.generated && (
              <span className="chip chip-ok">Généré</span>
            )}
          </div>
        </div>
      </div>
      {canRevise && (
        <button
          type="button"
          className="btn btn-ghost btn-sm"
          onClick={trigger}
          disabled={generate.isPending}
        >
          <FileSignature size={14} />
          {item.generated ? "Créer une nouvelle version" : "Générer"}
        </button>
      )}
      {canRevise && openForm && (
        <div className="contract-extra-form">
          {mandates.isError && <p className="form-error">Le chargement des mandats a échoué. <button type="button" onClick={() => mandates.refetch()}>Réessayer</button></p>}
          <ContractSignatories mandates={mandates.data ?? []} selected={signatoryIds} onChange={setSignatoryIds} />
          {signed && (
            <label className="field">
              <span>Motif de rectification de l’acte signé</span>
              <textarea required maxLength={2000} value={reason} onChange={(e) => setReason(e.target.value)} />
            </label>
          )}
          {tpl.extra_fields.map((f) => (
            <label key={f.key} className="field">
              <span>{f.label || f.key}</span>
              <input
                type={f.type === "number" ? "number" : f.type === "date" ? "date" : "text"}
                value={values[f.key] ?? ""}
                onChange={(e) =>
                  setValues((v) => ({ ...v, [f.key]: e.target.value }))
                }
              />
            </label>
          ))}
          <div className="page-actions">
            <button
              type="button"
              className="btn btn-ghost btn-sm"
              onClick={() => setOpenForm(false)}
            >
              Annuler
            </button>
            <button
              type="button"
              className="btn btn-primary btn-sm"
              onClick={() => generate.mutate()}
              disabled={generate.isPending || (signed && !reason.trim())}
            >
              Générer le contrat
            </button>
          </div>
        </div>
      )}
      {error && <div className="form-error">{error}</div>}
    </div>
  );
}

function GeneratedContractRow({
  contract,
  canUpload,
  onDone,
}: {
  contract: GeneratedContract;
  canUpload: boolean;
  onDone: () => void;
}) {
  const [error, setError] = useState<string | null>(null);

  const [signatureDate, setSignatureDate] = useState("");
  const uploadSigned = useMutation({
    mutationFn: async (file: File) => {
      const fd = new FormData();
      fd.append("signed_file", file);
      fd.append("signature_date", signatureDate);
      return (
        await api.post(
          `/generated-contracts/${contract.id}/upload_signed/`,
          fd,
          { headers: { "Content-Type": "multipart/form-data" } },
        )
      ).data;
    },
    onSuccess: () => {
      setError(null);
      onDone();
    },
    onError: (e) =>
      setError(extractApiError(e, "L'import du contrat signé a échoué.")),
  });

  return (
    <div className="generated-contract-row">
      <div className="contract-template-info">
        <span className="contract-template-icon">
          <FileSignature size={16} />
        </span>
        <div>
          <strong>{contract.template_name}</strong>
          <div className="contract-template-badges">
            <Badge value={contract.status} label={contract.status_display} />
            {contract.created_by_name && (
              <span className="muted small">par {contract.created_by_name}</span>
            )}
            <span className="muted small">{formatDate(contract.created_at)}</span>
          </div>
          {contract.revision_reason && <p className="muted small">Motif de rectification : {contract.revision_reason}</p>}
        </div>
      </div>
      <div className="row-actions">
        {contract.file && (
          <a
            className="btn btn-ghost btn-sm"
            href={contract.file}
            target="_blank"
            rel="noreferrer"
          >
            <Download size={14} />
            Télécharger
          </a>
        )}
        {contract.signed_at && <span className="muted small">{contract.signature_date ? `Signé le ${formatDate(contract.signature_date)} · ` : "Date de signature à confirmer · "}Reçu le {formatDate(contract.signed_at)}</span>}
        {contract.signed_file && (
          <a
            className="btn btn-ghost btn-sm"
            href={contract.signed_file}
            target="_blank"
            rel="noreferrer"
          >
            <FileText size={14} />
            Version signée
          </a>
        )}
        {canUpload && contract.status === "GENERATED" && !contract.signed_file && !contract.signed_at && (
          <><label className="field">Date figurant sur l’acte<input type="date" value={signatureDate} onChange={e => setSignatureDate(e.target.value)} /></label>
          <label className="btn btn-ghost btn-sm" style={{ cursor: "pointer" }}>
            <Upload size={14} />
            Importer signé
            <input
              type="file"
              accept=".pdf,.jpg,.jpeg,.png"
              disabled={!signatureDate || uploadSigned.isPending}
              hidden
              onChange={(e) => {
                const file = e.target.files?.[0];
                e.target.value = "";
                if (file) uploadSigned.mutate(file);
              }}
            />
          </label></>
        )}
      </div>
      {error && <div className="form-error">{error}</div>}
    </div>
  );
}

function ContractsSection({
  appId,
  canGenerate,
  canUpload,
  canViewContracts,
  canViewTemplates,
}: {
  appId: string;
  canGenerate: boolean;
  canUpload: boolean;
  canViewContracts: boolean;
  canViewTemplates: boolean;
}) {
  const qc = useQueryClient();
  const [page, setPage] = useState(1);

  const { data: applicable, isError: templateError, isLoading: loadingTemplates } = useQuery({
    queryKey: ["contract-templates-applicable", appId],
    queryFn: async () =>
      (
        await api.get<ApplicableTemplate[]>("/contract-templates/applicable/", {
          params: { application: appId },
        })
      ).data,
    enabled: !!appId && canViewTemplates,
  });

  const { data: generated, isError: contractError, isLoading: loadingContracts } = useQuery({
    queryKey: ["generated-contracts", appId, page],
    queryFn: async () =>
      (
        await api.get<Paginated<GeneratedContract>>("/generated-contracts/", {
          params: { application: appId, page },
        })
      ).data,
    enabled: !!appId && canViewContracts,
  });

  function refresh() {
    qc.invalidateQueries({ queryKey: ["contract-templates-applicable", appId] });
    qc.invalidateQueries({ queryKey: ["generated-contracts", appId] });
    qc.invalidateQueries({ queryKey: ["credit-application", appId] });
    qc.invalidateQueries({ queryKey: ["surety-engagements", appId] });
    qc.invalidateQueries({ queryKey: ["surety"] });
    qc.invalidateQueries({ queryKey: ["credit-readiness", appId] });
    qc.invalidateQueries({ queryKey: ["setup-review", appId] });
  }

  const templates = applicable ?? [];
  const contracts = generated?.results ?? [];

  return (
    <ViewSection
      id="sec-contracts"
      icon={FileSignature}
      title="Contrats"
      description="Génération des contrats à signer avant mise en place."
    >
      {canViewTemplates && <SubSection icon={FileText} title="Modèles disponibles">
        {templateError ? <p className="form-error">Impossible de charger les modèles applicables.</p>
        : loadingTemplates ? <Spinner /> : templates.length === 0 ? (
          <p className="muted small">
            Aucun modèle de contrat applicable. Configurez les modèles de la
            filiale dans « Administration → Contrats ».
          </p>
        ) : (
          <div className="contract-template-list">
            {templates.map((t) => (
              <TemplateRow
                key={`${t.template.id}-${t.generated_contract_id || ""}`}
                item={t}
                appId={appId}
                canGenerate={canGenerate}
                canUpload={canUpload}
                onDone={refresh}
              />
            ))}
          </div>
        )}
      </SubSection>}

      {canViewContracts && <SubSection icon={FileSignature} title="Contrats générés">
        {contractError ? <p className="form-error">Impossible de charger les contrats du dossier.</p>
        : loadingContracts ? <Spinner /> : contracts.length === 0 ? (
          <p className="muted small">Aucun contrat généré pour l'instant.</p>
        ) : (
          <div className="contract-template-list">
            {contracts.map((c) => (
              <GeneratedContractRow
                key={c.id}
                contract={c}
                canUpload={canUpload}
                onDone={refresh}
              />
            ))}
          </div>
        )}
        {generated?.next || generated?.previous ? (
          <PaginationBar page={page} count={generated.count} onPageChange={setPage} />
        ) : null}
      </SubSection>}
    </ViewSection>
  );
}

export function CreditApplicationDetailPage() {
  const { id } = useParams<{ id: string }>();
  const navigate = useNavigate();
  const qc = useQueryClient();
  const { user, activeTenant } = useAuth();
  const [actionError, setActionError] = useState<string | null>(null);
  const [cbsSituationOpen, setCbsSituationOpen] = useState(false);
  const [cbsSituation, setCbsSituation] = useState<CbsCreditSituation | null>(
    null,
  );
  const [cbsSituationError, setCbsSituationError] = useState<string | null>(
    null,
  );

  const { data: app, isLoading, isError, refetch } = useQuery({
    queryKey: ["credit-application", id],
    queryFn: async () =>
      (await api.get<CreditApplication>(`/credit-applications/${id}/`)).data,
    enabled: !!id,
  });

  const { data: readiness } = useQuery({
    queryKey: ["credit-readiness", id],
    queryFn: async () =>
      (
        await api.get<CreditReadiness>(
          `/credit-applications/${id}/readiness/`,
        )
      ).data,
    enabled: !!id,
  });

  const { data: setupGate } = useQuery({
    queryKey: ["setup-review", id],
    queryFn: async () => (await api.get<CreditSetupState>(`/credit-applications/${id}/setup-review/`)).data,
    enabled: !!id && !!app && ["APPROVED", "CONTRACT_GENERATED", "DISBURSEMENT_PENDING"].includes(app.status),
  });

  const { data: guarantees } = useQuery({
    queryKey: ["guarantees", id],
    queryFn: async () =>
      (
        await api.get<Paginated<Guarantee>>("/guarantees/", {
          params: { application: id },
        })
      ).data,
    enabled: !!id,
  });

  const { data: engagements } = useQuery({
    queryKey: ["surety-engagements", id],
    queryFn: async () =>
      (
        await api.get<Paginated<SuretyEngagement>>("/surety-engagements/", {
          params: { application: id },
        })
      ).data,
    enabled: !!id,
  });

  const canViewDations = hasPerm(user, "guarantees.view_dationrequest");
  const canViewFormalizations = hasPerm(
    user,
    "guarantees.view_guaranteeformalizationrequest",
  );
  const canViewReleases = hasPerm(
    user,
    "guarantees.view_guaranteereleaserequest",
  );

  const { data: dations } = useQuery({
    queryKey: ["dation-requests", id],
    queryFn: async () =>
      (
        await api.get<Paginated<DationRequest>>("/dation-requests/", {
          params: { application: id },
        })
      ).data,
    enabled: !!id && canViewDations,
  });

  const { data: formalizations } = useQuery({
    queryKey: ["guarantee-formalizations", id],
    queryFn: async () =>
      (
        await api.get<Paginated<GuaranteeFormalizationRequest>>(
          "/guarantee-formalizations/",
          { params: { application: id } },
        )
      ).data,
    enabled: !!id && canViewFormalizations,
  });

  const { data: releases } = useQuery({
    queryKey: ["guarantee-releases", id],
    queryFn: async () =>
      (
        await api.get<Paginated<GuaranteeReleaseRequest>>(
          "/guarantee-releases/",
          { params: { application: id } },
        )
      ).data,
    enabled: !!id && canViewReleases,
  });

  const { data: client, isError: clientError, refetch: refetchClient } = useQuery({
    queryKey: ["client", app?.client],
    queryFn: async () =>
      (await api.get<Client>(`/clients/${app!.client}/`)).data,
    enabled: !!app?.client,
  });

  const scheduleQuery = useDossierSchedule(app);
  const installmentRows = scheduleQuery.data?.rows;
  const { data: loan } = useQuery({
    queryKey: ["loan", app?.loan_id],
    queryFn: async () =>
      (await api.get<LoanDetail>(`/loans/${app!.loan_id}/`)).data,
    enabled: !!app?.loan_id,
  });

  const { data: financials, isLoading: financialLoading, isError: financialError, refetch: refetchFinancials } = useQuery({
    queryKey: ["financial-analysis", id],
    queryFn: async ({ signal }) => {
      const results = new Map<string, FinancialAnalysis>();
      for (let page = 1; ; page++) {
        const { data } = await api.get<Paginated<FinancialAnalysis>>("/financial-analyses/", {
          params: { application: id, page, page_size: 100 }, signal,
        });
        for (const analysis of data.results) results.set(analysis.id, analysis);
        if (!data.next) return { results: [...results.values()] };
      }
    },
    enabled: !!id,
  });

  const { data: instances, isLoading: workflowLoading, isError: workflowError, refetch: refetchWorkflow } = useQuery({
    queryKey: ["workflow-instances", id],
    queryFn: async () =>
      {
        const results: WorkflowInstance[] = [];
        let page = 1;
        while (true) {
          const { data } = await api.get<Paginated<WorkflowInstance>>("/workflow-instances/", { params: { object_id: id, page, page_size: 100 } });
          results.push(...data.results);
          if (!data.next) return { results };
          page++;
        }
      },
    enabled: !!id && hasPerm(user, "workflow.view_workflowinstance"),
  });

  const { data: myTasks } = useQuery({
    queryKey: ["my-pending-tasks", activeTenant || user?.tenant, user?.id, id],
    queryFn: async () =>
      (await api.get<Paginated<ApprovalTask>>("/approval-tasks/my_pending/", { params: { application: id } }))
        .data,
    enabled: !!id && hasPerm(user, "workflow.view_approvaltask"),
  });

  const { data: conditions } = useQuery({
    queryKey: ["approval-conditions", id],
    queryFn: async () =>
      (
        await api.get<Paginated<ApprovalCondition>>("/approval-conditions/", {
          params: { application: id },
        })
      ).data,
    enabled: !!id,
  });

  const { data: timeline } = useQuery({
    queryKey: ["credit-timeline", id],
    queryFn: async () =>
      (
        await api.get<{ results: TimelineEvent[] }>(
          `/credit-applications/${id}/timeline/`,
        )
      ).data,
    enabled: !!id,
  });

  const submitMutation = useMutation({
    mutationFn: async () =>
      (await api.post(`/credit-applications/${id}/submit/`)).data,
    onSuccess: () => {
      setActionError(null);
      qc.invalidateQueries({ queryKey: ["credit-application", id] });
      qc.invalidateQueries({ queryKey: ["workflow-instances"] });
      qc.invalidateQueries({ queryKey: ["credit-timeline", id] });
      qc.invalidateQueries({ queryKey: ["credit-readiness", id] });
    },
    onError: (e) =>
      setActionError(
        extractApiError(
          e,
          "La soumission a échoué. Vérifiez qu'un circuit d'approbation actif " +
            "couvre ce dossier, puis réessayez.",
        ),
      ),
  });

  const cancelDossierMutation = useMutation({
    mutationFn: async () =>
      (await api.post(`/credit-applications/${id}/cancel/`)).data,
    onSuccess: () => {
      setActionError(null);
      qc.invalidateQueries({ queryKey: ["credit-application", id] });
      qc.invalidateQueries({ queryKey: ["workflow-instances"] });
      qc.invalidateQueries({ queryKey: ["credit-timeline", id] });
    },
    onError: (e) =>
      setActionError(
        extractApiError(e, "L'annulation formelle du dossier a échoué."),
      ),
  });

  const disburseMutation = useMutation({
    mutationFn: async (expectedMode: CreditSetupState["disbursement_mode"]) =>
      (await api.post(`/credit-applications/${id}/disburse/`, { expected_mode: expectedMode })).data,
    onSuccess: () => {
      setActionError(null);
      qc.invalidateQueries({ queryKey: ["credit-application", id] });
      qc.invalidateQueries({ queryKey: ["credit-timeline", id] });
      qc.invalidateQueries({ queryKey: ["loans"] });
    },
    onError: (e) => {
      setActionError(extractApiError(e, "Le décaissement a échoué."));
      qc.invalidateQueries({ queryKey: ["credit-application", id] });
      qc.invalidateQueries({ queryKey: ["setup-review", id] });
    },
  });

  const requestDisburseMutation = useMutation({
    mutationFn: async () =>
      (await api.post(`/credit-applications/${id}/request-disburse/`)).data,
    onSuccess: () => {
      setActionError(null);
      qc.invalidateQueries({ queryKey: ["credit-application", id] });
    },
    onError: (e) =>
      setActionError(
        extractApiError(e, "La demande de mise en place a échoué."),
      ),
  });

  const cancelDisburseRequestMutation = useMutation({
    mutationFn: async () =>
      (
        await api.post(`/credit-applications/${id}/cancel-disburse-request/`)
      ).data,
    onSuccess: () => {
      setActionError(null);
      qc.invalidateQueries({ queryKey: ["credit-application", id] });
    },
    onError: (e) =>
      setActionError(
        extractApiError(e, "L'annulation de la demande a échoué."),
      ),
  });

  const cancelMutation = useMutation({
    mutationFn: async () =>
      (await api.post(`/credit-applications/${id}/cancel_submission/`)).data,
    onSuccess: () => {
      setActionError(null);
      qc.invalidateQueries({ queryKey: ["credit-application", id] });
      qc.invalidateQueries({ queryKey: ["workflow-instances"] });
      qc.invalidateQueries({ queryKey: ["credit-timeline", id] });
    },
    onError: (e) =>
      setActionError(
        extractApiError(e, "L'annulation de la soumission a échoué."),
      ),
  });

  const cbsSituationMutation = useMutation({
    mutationFn: async () =>
      (
        await api.post<CbsCreditSituation>(
          `/credit-applications/${id}/cbs-situation/`,
        )
      ).data,
    onSuccess: (data) => {
      setCbsSituation(data);
      setCbsSituationError(null);
      setActionError(null);
    },
    onError: (e) => {
      setCbsSituationError(friendlyCbsSituationError(e));
    },
  });

  function openCbsSituationModal() {
    setCbsSituationOpen(true);
    setCbsSituationError(null);
    cbsSituationMutation.mutate();
  }

  function closeCbsSituationModal() {
    setCbsSituationOpen(false);
    setCbsSituationError(null);
  }

  const deleteMutation = useMutation({
    mutationFn: async () => api.delete(`/credit-applications/${id}/`),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["credit-applications"] });
      navigate("/dossiers");
    },
    onError: (e) =>
      setActionError(extractApiError(e, "La suppression a échoué.")),
  });

  const [activeSection, setActiveSection] = useScrollSpy(
    [app?.id, app?.status],
    "sec-client-profile",
  );

  // Les principales informations de décision sont ouvertes à l'arrivée.
  const [openSections, setOpenSections] = useState<Set<string>>(
    () => new Set(["sec-client-profile", "sec-activity", "sec-applicant", "sec-terms"]),
  );

  useEffect(() => {
    const hasDecisionTask = !!myTasks?.results.some(
      (t) => t.application?.id === id,
    );
    if (!hasDecisionTask) return;
    setOpenSections((prev) => {
      if (prev.has("sec-decision")) return prev;
      return new Set(prev).add("sec-decision");
    });
  }, [myTasks, id]);

  if (isLoading) return <Spinner />;
  if (isError || !app) {
    return (
      <ErrorState
        message="Impossible de charger le dossier de crédit."
        onRetry={() => refetch()}
      />
    );
  }

  // Un dossier peut avoir plusieurs instances (cycles renvoyés/annulés puis
  // re-soumis) : on privilégie le cycle actif, sinon le plus récent.
  const appInstances = (instances?.results ?? []).filter(
    (i) => i.object_id === app.id,
  );
  const instance =
    appInstances.find((i) =>
      ["IN_PROGRESS", "AWAITING_CONDITIONS"].includes(i.status),
    ) ??
    [...appInstances].sort((a, b) =>
      (b.created_at ?? "").localeCompare(a.created_at ?? ""),
    )[0];
  const myTask =
    myTasks?.results.find((t) => t.application?.id === app.id) ?? null;
  const analyses = financials?.results ?? [];

  const uid = user?.id;
  const isSuper = !!user?.is_superuser;
  const isFilialeAdmin = !!user?.capabilities?.includes("tenant_admin");
  const actsAsOwner = isSuper || isFilialeAdmin;
  const canChangeCredit = hasPerm(user, "credits.change_creditapplication");
  const canDeleteCredit = hasPerm(user, "credits.delete_creditapplication");
  const canAddContract = hasPerm(user, "contracts.add_generatedcontract");
  const canUploadContract = hasPerm(user, "contracts.change_generatedcontract");
  const canViewContracts = hasPerm(user, "contracts.view_generatedcontract");
  const canViewTemplates = hasPerm(user, "contracts.view_contracttemplate");
  const canAddGuarantee = hasPerm(user, "guarantees.add_guarantee");
  const canViewGuarantees = hasAnyPerm(user, PERM_GUARANTEES);
  const canAddSurety = hasPerm(user, "sureties.add_suretyengagement");
  const canViewSureties = hasAnyPerm(user, PERM_SURETIES);
  const canManageSuretyEng = hasPerm(user, "sureties.change_suretyengagement");
  const canViewCollections = hasPerm(user, "collections.view_collectioncase");
  const canProposeRestructure = hasPerm(user, "collections.add_loanrestructure");
  const canDecideRestructure = hasPerm(
    user,
    "collections.change_loanrestructure",
  );
  const showRestructure = Boolean(
    loan &&
      (canProposeRestructure ||
        canDecideRestructure ||
        (loan.restructures?.length ?? 0) > 0),
  );
  const showAfterSales =
    (dations?.results.length ?? 0) > 0 ||
    (formalizations?.results.length ?? 0) > 0 ||
    (releases?.results.length ?? 0) > 0;
  // Soumission et suppression : créateur du dossier, ou administrateur filiale.
  const isCreator = actsAsOwner || (!!uid && app.created_by === uid);
  // L'annulation de soumission reste réservée au soumetteur, ou à l'administrateur filiale.
  const isSubmitter =
    actsAsOwner ||
    (!!uid &&
      (app.submitted_by === uid ||
        (!app.submitted_by && app.created_by === uid)));

  // Une étape a déjà statué (approbation, renvoi ou rejet) sur le dossier.
  const aStepActed = !!instance?.tasks?.some((t) =>
    ["APPROVED", "RETURNED", "REJECTED"].includes(t.status),
  );

  const editableStatus = ["DRAFT", "RETURNED"].includes(app.status);
  const canSubmit = editableStatus && isCreator && canChangeCredit;
  // Édition des champs du dossier : créateur seul (Analyste/Comité = analyses).
  const canEdit = editableStatus && canChangeCredit && isCreator;
  // L'annulation n'est possible que tant qu'aucune étape n'a agi (sauf super-admin).
  const canCancel =
    app.status === "IN_APPROVAL" &&
    isSubmitter &&
    canChangeCredit &&
    (actsAsOwner || !aStepActed);
  const collateralStatuses = [
    "DRAFT",
    "RETURNED",
    "APPROVED",
    "CONTRACT_GENERATED",
    "DISBURSEMENT_PENDING",
    ...(readiness?.policy.allow_collateral_during_approval
      ? (["IN_APPROVAL", "SUBMITTED"] as const)
      : []),
  ];
  const canAttachCollateral = collateralStatuses.includes(app.status);
  const canCancelDossier =
    !!readiness?.policy.enable_cancel_status &&
    isCreator &&
    canChangeCredit &&
    !["DISBURSED", "CLOSED", "CANCELLED"].includes(app.status);
  const readyForDisburse = ["APPROVED", "CONTRACT_GENERATED"].includes(
    app.status,
  );
  const setupMode = setupGate?.disbursement_mode;
  const executedMode = app.setup_authorization?.executed_mode;
  const locallyDisbursed = app.loan_disbursement_status === "LOCAL" || executedMode === "LOCAL";
  const localSetup = locallyDisbursed || (!app.loan_id && (setupMode ?? app.cbs_refs?.execution_mode) === "LOCAL");
  const canDisburse =
    setupGate?.can_transmit === true &&
    !!setupMode && setupMode !== "UNCONFIGURED" &&
    (readyForDisburse || app.status === "DISBURSEMENT_PENDING") &&
    (!(readiness?.policy.require_setup_request || readiness?.policy.require_setup_four_eyes) || app.status === "DISBURSEMENT_PENDING") &&
    (!readiness?.policy.require_setup_four_eyes || (!!app.disbursement_requested_by && app.disbursement_requested_by !== user?.id)) &&
    hasPerm(user, "credits.disburse_creditapplication");
  const canRequestDisburse =
    readyForDisburse &&
    setupGate?.authorization_valid === true &&
    hasPerm(user, "credits.initiate_disburse_creditapplication");
  const canCancelDisburseRequest =
    app.status === "DISBURSEMENT_PENDING" &&
    (hasPerm(user, "credits.initiate_disburse_creditapplication") ||
      hasPerm(user, "credits.disburse_creditapplication"));
  const showContracts = (canViewContracts || canViewTemplates) && [
    "APPROVED",
    "CONTRACT_GENERATED",
    "DISBURSEMENT_PENDING",
    "DISBURSED",
    "CLOSED",
  ].includes(app.status);
  const canGenerateContracts =
    canAddContract &&
    ["APPROVED", "CONTRACT_GENERATED", "DISBURSEMENT_PENDING"].includes(
      app.status,
    );
  // Suppression réservée au créateur et uniquement sur un brouillon non soumis.
  const canDelete = isCreator && canDeleteCredit && app.status === "DRAFT";
  const canContributeAnalysis = app.can_add_financial_analysis === true;
  const continuableDraft = [...(financials?.results ?? [])]
    .filter((item) => item.is_draft && item.can_edit)
    .sort((left, right) => String(right.updated_at).localeCompare(String(left.updated_at)))[0];
  const canContributeVisit = app.can_add_field_visit === true;
  const cur = app.currency;


  const showActivity = app.client_type !== "INDIVIDUAL" && !!(
    app.activity_start_date ||
    app.exact_address ||
    app.clientele ||
    app.tax_regime ||
    app.avg_client_payment_days != null ||
    app.avg_supplier_payment_days != null ||
    app.catchment_area ||
    (app.stock_photos && app.stock_photos.length > 0)
  );
  const showApplicant = app.client_type === "INDIVIDUAL" || !!(
    app.employer_name ||
    app.contract_type ||
    app.dependents_count != null ||
    app.salary_domiciliation ||
    app.earning_path ||
    app.housing_status ||
    app.children_count != null
  );
  const showBanking = (app.external_accounts?.length ?? 0) > 0;
  const showSpecial = !!(app.special_conditions || app.suspensive_conditions);
  const showCompliance = !!(
    (app.client_type !== "INDIVIDUAL" && app.beneficial_owner) ||
    app.is_pep
  );
  const hasChecklist = !!(
    app.document_checklist && app.document_checklist.length > 0
  );
  const hasConditions = (conditions?.results.length ?? 0) > 0;

  const showSetup = !!(
    app.cbs_refs ||
    (app.fees_breakdown && app.fees_breakdown.lines.length > 0) ||
    app.cbs_demande_number ||
    app.cbs_demande_ref ||
    app.cbs_contract_number ||
    app.cbs_operation_date
  );
  const navSections = [
    { id: "sec-readiness", icon: ClipboardCheck, label: "Préparation à la soumission", show: Boolean(canSubmit && readiness?.show_checklist && editableStatus) },
    { id: "sec-client-profile", icon: UserRound, label: "Profil client", show: true },
    { id: "sec-compliance", icon: ShieldCheck, label: "Conformité (LBC-FT)", show: showCompliance },
    { id: "sec-applicant", icon: Briefcase, label: "Profil du demandeur", show: showApplicant },
    { id: "sec-terms", icon: Banknote, label: "Caractéristiques du prêt", show: true },
    { id: "sec-patrimoine", icon: Landmark, label: "Garanties et cautions", show: true },
    { id: "sec-special", icon: NotebookPen, label: "Conditions particulières", show: showSpecial },
    { id: "sec-financing", icon: Wallet, label: "Plan de financement", show: true },
    { id: "sec-schedule", icon: CalendarClock, label: "Échéancier", show: true },
    { id: "sec-banking", icon: History, label: "Comptes hors institution", show: showBanking },
    { id: "sec-exposure", icon: Wallet, label: "Engagements", show: hasPerm(user, "credits.view_creditexposureobservation") },
    { id: "sec-activity", icon: Store, label: "Activité", show: showActivity },
    { id: "sec-visits", icon: MapPin, label: "Visites terrain", show: true },
    { id: "sec-financial", icon: LineChart, label: "Analyse financière", show: true },
    { id: "sec-checklist", icon: ClipboardList, label: "Pièces à réunir", show: hasChecklist },
    { id: "sec-documents", icon: Paperclip, label: "Fichiers déjà joints", show: true },
    { id: "sec-aftersales", icon: Scale, label: "Après-vente", show: showAfterSales, group: "Suite" },
    { id: "sec-restructure", icon: RefreshCw, label: "Restructuration", show: showRestructure, group: "Suite" },
    { id: "sec-contracts", icon: FileSignature, label: "Contrats", show: showContracts, group: "Suite" },
    { id: "sec-decision", icon: Gavel, label: "Décision à rendre", show: !!myTask, group: "Décision" },
    { id: "sec-conditions", icon: ClipboardCheck, label: "Réserves", show: hasConditions, group: "Décision" },
    { id: "sec-timeline", icon: History, label: "Historique et audit", show: true, group: "Décision" },
    { id: "sec-workflow", icon: GitBranch, label: "Circuit d'approbation", show: true, group: "Décision" },
  ].filter((s) => s.show);

  const collapseCtx = {
    isOpen: (sid: string) => openSections.has(sid),
    toggle: (sid: string) =>
      setOpenSections((prev) => {
        const next = new Set(prev);
        if (next.has(sid)) next.delete(sid);
        else next.add(sid);
        return next;
      }),
  };
  const openAllSections = () =>
    setOpenSections(new Set(navSections.map((s) => s.id)));
  const closeAllSections = () => setOpenSections(new Set());
  const allOpen = navSections.every((s) => openSections.has(s.id));

  function goToSection(sid: string) {
    setActiveSection(sid);
    setOpenSections((prev) => new Set(prev).add(sid));
    // Laisse le contenu se déplier avant de défiler vers l'en-tête.
    setTimeout(() => scrollToSection(sid), 60);
  }

  function cancelSubmission() {
    if (
      window.confirm(
        "Annuler la soumission ? Le dossier repassera en brouillon et le circuit d'approbation en cours sera annulé.",
      )
    ) {
      cancelMutation.mutate();
    }
  }

  function deleteApplication() {
    if (
      window.confirm(
        "Supprimer définitivement ce dossier ? Cette action est irréversible.",
      )
    ) {
      deleteMutation.mutate();
    }
  }

  return (
    <div className="page-shell dossier-page detail-banner-page">
      <div className="credit-hero">
        <div className="credit-hero-main">
          <div className="credit-hero-top">
            <div className="credit-hero-info">
              <span className="credit-hero-icon">
                <FileText size={26} />
              </span>
              <div className="credit-hero-text">
                <h2 className="credit-hero-name">
                  <PermLink
                    user={user}
                    anyOf={PERM_CLIENTS}
                    className="link-inline"
                    to={`/clients/${app.client}`}
                  >
                    {app.client_display}
                  </PermLink>
                </h2>
                <p className="credit-hero-ref">
                  Dossier <code>{app.reference || app.id.slice(0, 8)}</code>
                  {app.product_label && (
                    <span className="muted"> · {app.product_label}</span>
                  )}
                </p>
                <div className="credit-hero-meta">
                  <Badge value={app.status} label={app.status_display} />
                  {app.agency_display && (
                    <span className="muted">{app.agency_display}</span>
                  )}
                </div>
                {app.post_loss && <p>Capital radié {formatMoney(app.post_loss.booked,app.currency)}
                  {" · "}encaissé {formatMoney(app.post_loss.recovered,app.currency)}
                  {" · "}remis par acte {formatMoney(app.post_loss.waived,app.currency)}
                  {" · "}<strong>restant dû après radiation {formatMoney(app.post_loss.remaining,app.currency)}</strong></p>}
              </div>
            </div>

            <div className="credit-hero-actions">
              {hasPerm(user, "customer_care.view_complaint") && <Link className="btn btn-banner" to={`/reclamations?dossier=${app.id}`}>Réclamations</Link>}
              <Link className="btn btn-banner" to="/dossiers">
                <ArrowLeft size={15} />
                Retour
              </Link>
              {!locallyDisbursed && (app.cbs_demande_ref ||
                app.cbs_contract_number ||
                app.status === "DISBURSED" ||
                app.status === "CLOSED") && (
                <button
                  type="button"
                  className="btn btn-banner"
                  onClick={openCbsSituationModal}
                  title="Consulter la situation crédit via Perfect crd/situation"
                >
                  <Landmark size={15} />
                  Situation crédit CBS
                </button>
              )}
              {canViewCollections && app.collection_case_id && (
                <Link
                  className="btn btn-banner"
                  to={`/recouvrement/${app.collection_case_id}`}
                >
                  <CircleDollarSign size={15} />
                  Recouvrement
                  {app.collection_stage_display
                    ? ` · ${app.collection_stage_display}`
                    : ""}
                </Link>
              )}
              {canEdit && (
                <Link
                  className="btn btn-banner"
                  to={`/dossiers/${id}/modifier`}
                >
                  <FilePenLine size={15} />
                  Modifier
                </Link>
              )}
              {canContributeAnalysis && continuableDraft && (
                <Link
                  className="btn btn-banner"
                  to={`/dossiers/${id}/analyse-financiere/${continuableDraft.id}`}
                >
                  <LineChart size={15} />
                  Continuer le brouillon
                </Link>
              )}
              {canContributeAnalysis && !continuableDraft && (
                <Link
                  className="btn btn-banner"
                  to={`/dossiers/${id}/analyse-financiere`}
                >
                  <LineChart size={15} />
                  Ajouter une analyse
                </Link>
              )}
              {canCancel && (
                <button
                  type="button"
                  className="btn btn-banner btn-banner-danger"
                  onClick={cancelSubmission}
                  disabled={cancelMutation.isPending}
                >
                  <Ban size={15} />
                  Annuler la soumission
                </button>
              )}
              {canSubmit && (
                <button
                  type="button"
                  className="btn btn-banner btn-banner-primary"
                  onClick={() => submitMutation.mutate()}
                  disabled={
                    submitMutation.isPending ||
                    (readiness?.show_checklist === true &&
                      readiness.ready === false)
                  }
                  title={
                    readiness?.show_checklist && !readiness.ready
                      ? "Complétez la checklist de readiness avant de soumettre"
                      : undefined
                  }
                >
                  <Send size={15} />
                  Soumettre à validation
                </button>
              )}
              {canCancelDossier && (
                <button
                  type="button"
                  className="btn btn-banner btn-banner-danger"
                  onClick={() => {
                    if (
                      window.confirm(
                        "Annuler définitivement ce dossier (statut Annulé) ?",
                      )
                    ) {
                      cancelDossierMutation.mutate();
                    }
                  }}
                  disabled={cancelDossierMutation.isPending}
                >
                  <Ban size={15} />
                  Annuler le dossier
                </button>
              )}
              {canRequestDisburse && (
                <button
                  type="button"
                  className="btn btn-banner btn-banner-primary"
                  onClick={() => requestDisburseMutation.mutate()}
                  disabled={requestDisburseMutation.isPending}
                >
                  <Wallet size={15} />
                  Demander la mise en place
                </button>
              )}
              {canDisburse && (
                <button
                  type="button"
                  className="btn btn-banner btn-banner-primary"
                  onClick={() => disburseMutation.mutate(setupMode)}
                  disabled={disburseMutation.isPending}
                >
                  <Wallet size={15} />
                  {setupMode === "LOCAL" ? "Enregistrer le décaissement local" : setupMode === "SIMULATED" ? "Simuler le décaissement" : "Transmettre au CBS"}
                </button>
              )}
              {canCancelDisburseRequest && (
                <button
                  type="button"
                  className="btn btn-banner"
                  onClick={() => cancelDisburseRequestMutation.mutate()}
                  disabled={cancelDisburseRequestMutation.isPending}
                >
                  Annuler la demande
                </button>
              )}
              {canDelete && (
                <button
                  type="button"
                  className="btn btn-banner btn-banner-danger"
                  onClick={deleteApplication}
                  disabled={deleteMutation.isPending}
                >
                  <Trash2 size={15} />
                  Supprimer
                </button>
              )}
              <CreditDossierMenu
                applicationId={app.id}
                reference={app.reference || app.id.slice(0, 8)}
              />
            </div>
          </div>
        </div>
      </div>

      {actionError && (
        <div className="form-error" style={{ marginBottom: 0 }}>
          {actionError}
        </div>
      )}

      {cbsSituationOpen && (
        <div
          className="modal-backdrop modal-backdrop--top"
          role="presentation"
          onClick={closeCbsSituationModal}
        >
          <div
            className="modal-card modal-card--xl cbs-situation-modal"
            role="dialog"
            aria-modal="true"
            aria-labelledby="cbs-situation-title"
            onClick={(e) => e.stopPropagation()}
          >
            <header className="cbs-situation-modal__header">
              <div>
                <h3 id="cbs-situation-title">
                  <Landmark size={18} />
                  Situation du crédit
                </h3>
                <p className="muted small" style={{ margin: "4px 0 0" }}>
                  Dossier <code>{app.reference}</code>
                  {app.client_display ? ` · ${app.client_display}` : ""}
                </p>
              </div>
              <button
                type="button"
                className="btn btn-ghost btn-sm"
                onClick={closeCbsSituationModal}
                aria-label="Fermer"
              >
                Fermer
              </button>
            </header>

            <div className="cbs-situation-modal__body">
              {cbsSituationMutation.isPending && !cbsSituation && (
                <div className="cbs-situation-modal__loading">
                  <Spinner />
                  <p className="muted">Chargement de la situation du crédit…</p>
                </div>
              )}

              {cbsSituationError && (
                <div className="form-error" style={{ marginBottom: 12 }}>
                  {cbsSituationError}
                </div>
              )}

              {cbsSituation && (
                <>
                  <dl className="def-list two">
                    <Row
                      term="N° demande (numDemande)"
                      value={cbsSituation.num_demande || "—"}
                    />
                    <Row
                      term="Réf. demande (refDemande)"
                      value={cbsSituation.ref_demande || "—"}
                    />
                    <Row
                      term="N° contrat (numContrat)"
                      value={cbsSituation.num_contrat || "—"}
                    />
                    <Row
                      term="Soldé"
                      value={
                        cbsSituation.settled === true
                          ? "Oui"
                          : cbsSituation.settled === false
                            ? "Non"
                            : "—"
                      }
                    />
                    <Row
                      term="Encours"
                      value={formatMoney(
                        cbsSituation.outstanding ?? null,
                        cbsSituation.currency || app.currency || "XOF",
                      )}
                    />
                    <Row
                      term="Retard (jours)"
                      value={
                        cbsSituation.days_overdue != null
                          ? String(cbsSituation.days_overdue)
                          : "Non confirmé"
                      }
                    />
                    <Row
                      term="Montant en retard"
                      value={cbsSituation.overdue_amount == null ? "Non confirmé" : formatMoney(
                        cbsSituation.overdue_amount,
                        cbsSituation.currency || app.currency || "XOF",
                      )}
                    />
                    <Row
                      term="Devise CBS"
                      value={cbsSituation.currency || "—"}
                    />
                  </dl>

                  <h4 className="section-subtitle" style={{ marginTop: 16 }}>
                    Échéancier CBS
                  </h4>
                  {(cbsSituation.schedule?.length ?? 0) === 0 ? (
                    <p className="muted small">
                      Aucune échéance renvoyée par le CBS.
                    </p>
                  ) : (
                    <div className="table-scroll table-scroll--rows-20">
                      <table className="table">
                        <thead>
                          <tr>
                            <th>#</th>
                            <th>Date</th>
                            <th className="num">Capital</th>
                            <th className="num">Intérêt</th>
                            <th className="num">Total</th>
                            <th>Statut</th>
                          </tr>
                        </thead>
                        <tbody>
                          {(cbsSituation.schedule ?? []).map((row, idx) => {
                            const cur =
                              cbsSituation.currency || app.currency || "XOF";
                            return (
                              <tr key={idx}>
                                <td>{String(row.echeance ?? idx + 1)}</td>
                                <td>{String(row.date ?? "—")}</td>
                                <td className="num">
                                  {formatMoney(
                                    row.montantCapital != null
                                      ? String(row.montantCapital)
                                      : null,
                                    cur,
                                  )}
                                </td>
                                <td className="num">
                                  {formatMoney(
                                    row.montantInteret != null
                                      ? String(row.montantInteret)
                                      : null,
                                    cur,
                                  )}
                                </td>
                                <td className="num">
                                  {formatMoney(
                                    row.montantTotal != null
                                      ? String(row.montantTotal)
                                      : null,
                                    cur,
                                  )}
                                </td>
                                <td>{String(row.statut ?? "—")}</td>
                              </tr>
                            );
                          })}
                        </tbody>
                      </table>
                    </div>
                  )}
                </>
              )}
            </div>

            <footer className="cbs-situation-modal__footer">
              <button
                type="button"
                className="btn btn-ghost btn-sm"
                onClick={closeCbsSituationModal}
              >
                Fermer
              </button>
              <button
                type="button"
                className="btn btn-primary btn-sm"
                disabled={cbsSituationMutation.isPending}
                onClick={() => cbsSituationMutation.mutate()}
              >
                <RefreshCw size={14} />
                {cbsSituationMutation.isPending
                  ? "Actualisation…"
                  : "Actualiser"}
              </button>
            </footer>
          </div>
        </div>
      )}

      <div className="credit-form">
        <aside className="credit-form-nav">
          <div className="credit-form-nav-inner">
            <p className="credit-form-nav-title">Navigation</p>
            {navSections.map((s, idx) => {
              const prevGroup = idx > 0 ? navSections[idx - 1].group : null;
              const showGroup = s.group && s.group !== prevGroup;
              return (
                <div key={s.id}>
                  {showGroup && (
                    <p className="credit-nav-group">{s.group}</p>
                  )}
                  <button
                    type="button"
                    className={`credit-nav-item${activeSection === s.id ? " active" : ""}${
                      openSections.has(s.id) ? " open" : ""
                    }`}
                    onClick={() => goToSection(s.id)}
                  >
                    <s.icon size={16} />
                    <span>{s.label}</span>
                  </button>
                </div>
              );
            })}
            <button
              type="button"
              className="btn btn-ghost btn-sm credit-nav-toggle-all"
              onClick={allOpen ? closeAllSections : openAllSections}
            >
              {allOpen ? "Tout replier" : "Tout déplier"}
            </button>
          </div>
        </aside>

        <SectionCollapseContext.Provider value={collapseCtx}>
        <div className="credit-form-main stack">
          {["CBS_PENDING", "CBS_REVIEW", "CBS_DECLINED"].includes(app.status) &&
            <CbsSettlementPanel application={app} />}
          <CreditGovernancePanel applicationId={app.id} status={app.status} />
          {app.pricing_quote?.regulated_offer_enabled && <RegulatedOfferPanel application={app} />}
          <ViewSection
            id="sec-client-profile"
            icon={UserRound}
            title="Profil & conformité client"
            description="Identité, coordonnées et état KYC tels qu’enregistrés dans la fiche client."
            action={
              <PermLink
                user={user}
                anyOf={PERM_CLIENTS}
                fallback={null}
                className="btn btn-ghost btn-sm"
                to={`/clients/${app.client}`}
              >
                Ouvrir la fiche client
              </PermLink>
            }
          >
            {clientError ? (
              <div role="alert">
                <p className="form-error">Impossible de charger le profil client. Les informations de conformité sont indisponibles.</p>
                <button type="button" className="btn btn-ghost btn-sm" onClick={() => void refetchClient()}>Réessayer</button>
              </div>
            ) : !client ? (
              <p className="muted small">Chargement du profil client…</p>
            ) : (
              <>
                <div className="checklist-badges">
                  <Badge
                    value={client.kyc_status}
                    label={
                      ({
                        PENDING: "KYC en attente",
                        VALIDATED: "KYC validé",
                        REJECTED: "KYC rejeté",
                        EXPIRED: "KYC expiré",
                      } as Record<string, string>)[client.kyc_status] || client.kyc_status
                    }
                  />
                  <Badge
                    value={client.is_active ? "ACTIVE" : "INACTIVE"}
                    label={client.is_active ? "Client actif" : "Client inactif"}
                  />
                </div>
                <dl className="def-list two">
                  <Row term="Référence client" value={client.reference} />
                  <Row term="Nom du client" value={client.display_name} />
                  <Row term="Type de client" value={CLIENT_LABELS.client_type[client.client_type]} />
                  <Row term="Téléphone" value={client.phone} />
                  <Row term="E-mail" value={client.email} />
                  <Row term="Adresse" value={[client.address, client.city].filter(Boolean).join(", ")} />
                  {client.client_type === "INDIVIDUAL" ? (
                    <>
                      <Row term="Nationalité" value={client.nationality} />
                      <Row term="Date de naissance" value={client.birth_date ? formatDate(client.birth_date) : undefined} />
                      <Row term="Profession" value={client.profession} />
                      <Row term="Situation matrimoniale" value={CLIENT_LABELS.marital_status[client.marital_status]} />
                      <Row term="Pièce d’identité" value={[CLIENT_LABELS.id_document_type[client.id_document_type] || client.id_document_type, client.national_id].filter(Boolean).join(" · ")} />
                      <Row term="Validité de la pièce" value={client.id_document_expiry_date ? formatDate(client.id_document_expiry_date) : undefined} />
                    </>
                  ) : (
                    <>
                      <Row term="Raison sociale" value={client.company_name || client.display_name} />
                      <Row term="Forme juridique" value={CLIENT_LABELS.legal_form[client.legal_form] || client.legal_form} />
                      <Row term="IFU" value={client.ifu} />
                      <Row term="RCCM" value={client.rccm} />
                      <Row term="Dirigeant" value={[client.manager_first_name, client.manager_last_name].filter(Boolean).join(" ")} />
                      <Row term="Fonction du dirigeant" value={client.manager_position} />
                      <Row term="Téléphone du dirigeant" value={client.manager_phone} />
                      <Row term="Validité de la pièce du dirigeant" value={client.manager_id_document_expiry_date ? formatDate(client.manager_id_document_expiry_date) : undefined} />
                    </>
                  )}
                  <Row term="KYC validé le" value={client.kyc_validated_at ? formatDate(client.kyc_validated_at) : undefined} />
                  {client.agency === app.agency && <Row term="Agence de rattachement" value={app.agency_display || undefined} />}
                </dl>
                {client.kyc_status !== "VALIDATED" && (
                  <p className="form-error" role="status">
                    Le statut KYC du client est « {({ PENDING: "en attente", REJECTED: "rejeté", EXPIRED: "expiré" } as Record<string, string>)[client.kyc_status] || client.kyc_status} ». Vérifiez la conformité avant décision.
                  </p>
                )}
              </>
            )}
          </ViewSection>
          {myTask && (
            <ViewSection
              id="sec-decision"
              icon={Gavel}
              title={`Décision — ${myTask.step_name}`}
              description="Vous êtes habilité à statuer sur cette étape."
            >
              <p className="muted small" style={{ marginTop: 0 }}>
                Consultez ci-dessous l'ensemble du dossier, des garanties, des
                cautions et des documents, puis validez, retournez ou rejetez le
                dossier.
              </p>
              <DecisionPanel task={myTask} />
            </ViewSection>
          )}

          {hasConditions && (
            <ViewSection
              id="sec-conditions"
              icon={ClipboardCheck}
              title="Réserves d'approbation"
            >
              <ApprovalConditionsCard
                conditions={conditions!.results}
                appId={app.id}
              />
            </ViewSection>
          )}

          {canSubmit && readiness?.show_checklist && (
            <ViewSection
              id="sec-readiness"
              icon={ClipboardCheck}
              title="Préparation à la soumission"
              description="Contrôles selon la politique d'instruction de la filiale."
            >
              <ul className="readiness-list">
                {readiness.checks.map((c) => (
                  <li
                    key={c.key}
                    className={`readiness-item${c.ok ? " ok" : c.blocking ? " blocking" : " warn"}`}
                  >
                    <span className="readiness-mark">
                      {c.ok ? <Check size={14} /> : <X size={14} />}
                    </span>
                    <div>
                      <strong>{c.label}</strong>
                      {!c.ok && c.message && (
                        <p className="muted small">{c.message}</p>
                      )}
                      {!c.blocking && !c.ok && (
                        <span className="muted small">{c.key === "cbs_mapping" ? "Bloquant avant autorisation de mise en place" : "Alerte (non bloquant)"}</span>
                      )}
                    </div>
                  </li>
                ))}
              </ul>
              <p className={`muted small${readiness.ready ? "" : " readiness-block-hint"}`}>
                {readiness.ready
                  ? "Le dossier peut être soumis au circuit."
                  : "Corrigez les points bloquants avant de soumettre."}
              </p>
            </ViewSection>
          )}

          <ViewSection
            id="sec-terms"
            icon={Banknote}
            title="Caractéristiques du prêt"
          >
            <dl className="def-list two">
            <Row term="Montant demandé" value={formatMoney(app.amount_requested, cur)} />
            <Row term="Montant proposé" value={app.amount_proposed && formatMoney(app.amount_proposed, cur)} />
            <Row term="Montant accordé" value={app.amount_approved && formatMoney(app.amount_approved, cur)} />
            <Row term="Devise" value={app.currency_label || app.currency} />
            <Row term="Taux d'intérêt" value={app.interest_rate && `${app.interest_rate} %`} />
            <Row
              term="Épargne obligatoire"
              value={
                app.mandatory_savings_rate
                  ? `${app.mandatory_savings_rate} % du capital à chaque échéance, hors ratios`
                  : undefined
              }
            />
            <Row
              term="Périodicité"
              value={
                app.periodicity_label ||
                lbl(CREDIT_LABELS.periodicity, app.periodicity)
              }
            />
            <Row term="Durée" value={`${app.duration_months} mois`} />
            <Row term="Première échéance" value={installmentRows?.length ? formatDate(installmentRows[0].due_date) : undefined} />
            <Row term="Dernière échéance" value={installmentRows?.length ? formatDate(installmentRows[installmentRows.length - 1].due_date) : undefined} />
            <Row
              term="Mécanisme"
              value={
                app.repayment_mechanism_label ||
                (app.repayment_mechanism &&
                  lbl(
                    CREDIT_LABELS.repayment_mechanism,
                    app.repayment_mechanism,
                  ))
              }
            />
            <Row term="Objet du financement" value={app.purpose_type && lbl(CREDIT_LABELS.purpose_type, app.purpose_type)} />
            {(!localSetup || app.cbs_refs?.financing_object?.label) && <Row term="Objet de financement CBS exact" value={app.cbs_refs?.financing_object?.label ? `${app.cbs_refs.financing_object.label} (${app.cbs_refs.financing_object.cbs_code})` : "À sélectionner"} />}
            {locallyDisbursed && <Row term="Décaissement" value="Enregistré dans FinFlow uniquement" />}
            {executedMode === "CBS" && <Row term="Décaissement" value="Confirmé par le CBS" />}
            {executedMode === "SIMULATED" && <Row term="Décaissement" value="Simulation de démonstration" />}
            <Row term="Niveau de risque (circuit)" value={app.risk_level ?? undefined} />
          </dl>
          {app.purpose && (
            <SubSection icon={FileText} title="Détails de la demande">
              <p className="prose">{app.purpose}</p>
            </SubSection>
          )}
          {app.request_letter_scan && (
            <div className="doc-row">
              <a className="doc-chip" href={app.request_letter_scan} target="_blank" rel="noreferrer">
                <FileText size={15} />
                Lettre de demande
              </a>
            </div>
          )}
          {showSetup && (
          <>
          {app.cbs_refs && !localSetup && (
            <details className="subsection"><summary className="subsection-title">Informations de transmission au CBS</summary>
              <dl className="def-list two">
                <Row
                  term="Périodicité"
                  value={
                    app.cbs_refs.periodicity?.label ||
                    app.periodicity_label ||
                    "—"
                  }
                />
                <Row
                  term="Type de crédit"
                  value={app.product_label || "—"}
                />
                <Row term="Produit de crédit CBS" value={app.cbs_refs.product_cbs_code || "Produit crédit à configurer"} />
                <Row term="Référence de remboursement CBS" value={app.cbs_refs.product_repayment_cbs_code || "Référence CBS à renseigner"} />
                <Row
                  term="Mécanisme de remboursement"
                  value={
                    app.cbs_refs.repayment_method?.label ||
                    app.repayment_mechanism_label ||
                    "—"
                  }
                />
                <Row
                  term="Devise transmise"
                  value={
                    app.cbs_refs.currency?.cbs_code || app.currency || "—"
                  }
                />
                <Row
                  term="Gestionnaire"
                  value={
                    app.submitted_by_display ||
                    app.created_by_display ||
                    "—"
                  }
                />
                <Row
                  term="Adhérent CBS"
                  value={app.cbs_refs.client_adherent_id || "—"}
                />
                <Row
                  term="Agence"
                  value={app.agency_display || "—"}
                />
              </dl>
              {!!app.cbs_refs.warnings?.length && <div className="form-error"><strong>Correspondances à compléter avant mise en place</strong><ul>{app.cbs_refs.warnings.map((message) => <li key={message}>{message}</li>)}</ul></div>}
            </details>
          )}
          {(app.cbs_demande_number ||
            app.cbs_demande_ref ||
            app.cbs_contract_number ||
            app.cbs_operation_date) && (
            <SubSection icon={Cable} title="Références CBS (mise en place)">
              <dl className="def-list two">
                <Row
                  term="N° demande (numDemande)"
                  value={app.cbs_demande_number || "—"}
                />
                <Row
                  term="Réf. demande (refDemande)"
                  value={app.cbs_demande_ref || "—"}
                />
                <Row
                  term="N° contrat (numContrat)"
                  value={app.cbs_contract_number || "—"}
                />
                <Row
                  term="Date opération"
                  value={
                    app.cbs_operation_date
                      ? formatDate(app.cbs_operation_date)
                      : "—"
                  }
                />
              </dl>
            </SubSection>
          )}
          {app.fees_breakdown && app.fees_breakdown.lines.length > 0 && (
            <SubSection icon={Wallet} title="Frais">
              <p className="muted small" style={{ marginTop: 0 }}>
                Les % s’appliquent sur le montant de référence
                {app.fees_breakdown.base_amount
                  ? ` (${formatMoney(app.fees_breakdown.base_amount, cur)})`
                  : ""}
                . Le montant net après frais est indicatif. Pour un décaissement via le CBS, vérifiez la concordance des frais avec les conditions du CBS.
              </p>
              <div className="fees-breakdown">
                <table className="table">
                  <thead>
                    <tr>
                      <th>Intitulé</th>
                      <th>Base</th>
                      <th className="num">Montant</th>
                    </tr>
                  </thead>
                  <tbody>
                    {app.fees_breakdown.lines.map((line, idx) => (
                      <tr key={line.id || `fee-${idx}`}>
                        <td>{line.label}{line.tax_amount != null && Number(line.tax_amount) > 0 && <span className="muted small"> · dont taxe {formatMoney(line.tax_amount, cur)}</span>}</td>
                        <td>
                          {line.mode === "PERCENT"
                            ? `${line.value} %`
                            : formatMoney(line.value, cur)}
                        </td>
                        <td className="num">
                          {line.amount != null
                            ? formatMoney(line.amount, cur)
                            : "—"}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                  {(app.fees_breakdown.total != null ||
                    app.fees_breakdown.net_after_fees != null) && (
                    <tfoot>
                      {app.fees_breakdown.total != null && (
                        <tr>
                          <td colSpan={2}>
                            <strong>Total des frais{app.pricing_quote?.engine === "CONFIGURED" ? ", taxes sur frais comprises" : ""}</strong>
                          </td>
                          <td className="num">
                            <strong>
                              {formatMoney(app.fees_breakdown.total, cur)}
                            </strong>
                          </td>
                        </tr>
                      )}
                      {app.fees_breakdown.net_after_fees != null && (
                        <tr>
                          <td colSpan={2}>
                            Net indicatif après frais
                          </td>
                          <td className="num">
                            {formatMoney(app.fees_breakdown.net_after_fees, cur)}
                          </td>
                        </tr>
                      )}
                    </tfoot>
                  )}
                </table>
              </div>
            </SubSection>
          )}
          </>
          )}
          </ViewSection>

          <ViewSection id="sec-financing" icon={Wallet} title="Plan de financement">
            {(app.project_total_cost != null || app.personal_contribution != null || app.verified_contribution != null || app.confirmed_cofinancing != null || app.financed_quota) ? (
              <dl className="def-list two">
                <Row term="Coût total du projet" value={Number(app.project_total_cost) > 0 ? formatMoney(app.project_total_cost!, cur) : undefined} />
                <Row term="Apport personnel" value={Number(app.personal_contribution) > 0 ? formatMoney(app.personal_contribution!, cur) : undefined} />
                <Row term="Part demandée du coût total" value={financedShare(app.amount_requested, app.project_total_cost)} />
                <Row term="Part proposée du coût total" value={financedShare(app.amount_proposed, app.project_total_cost)} />
                <Row term="Part accordée du coût total" value={financedShare(app.amount_approved, app.project_total_cost)} />
                <Row term="Crédit net après frais (indicatif)" value={formatMoney(app.fees_breakdown?.net_after_fees ?? null, cur)} />
                <Row term="Apport propre vérifié" value={formatMoney(app.verified_contribution ?? null, cur)} />
                <Row term="Autres financements confirmés" value={formatMoney(app.confirmed_cofinancing ?? null, cur)} />
                <Row term="Preuve des fonds" value={app.funding_evidence || undefined} />
                <Row term="Fonds vérifiés le" value={app.funding_verified_on ? formatDate(app.funding_verified_on) : undefined} />
                <Row term="Besoin restant après crédit net et ressources confirmées" value={app.financing_summary?.funding_gap == null ? "À établir" : formatMoney(app.financing_summary.funding_gap, cur)} />
              </dl>
            ) : (
              <p className="muted small">Coût du projet, apport et quotité financée non renseignés.</p>
            )}
          </ViewSection>


          <FinancialAnalysesSection
            analyses={analyses}
            currency={cur}
            appId={app.id}
            canContribute={canContributeAnalysis}
            loading={financialLoading}
            error={financialError}
            onRetry={() => void refetchFinancials()}
            paymentCycle={app.client_type === "INDIVIDUAL" ? { client: app.avg_client_payment_days, supplier: app.avg_supplier_payment_days } : undefined}
          />

          {hasPerm(user, "credits.view_creditexposureobservation") && <ViewSection
            id="sec-exposure"
            icon={Wallet}
            title="Engagements et relations économiques"
            description="Endettement global du client et relations économiques déclarées."
          >
            <CreditExposurePanel key={app.id} applicationId={app.id} clientId={app.client} currency={app.currency} />
          </ViewSection>}

          {showActivity && (
          <ViewSection
            id="sec-activity"
            icon={Store}
            title="Activité et environnement commercial"
          >
          <dl className="def-list two">
            <Row term="Date de création" value={app.activity_start_date && formatDate(app.activity_start_date)} />
            <Row term="Adresse exacte" value={app.exact_address} />
            <Row term="Clientèle" value={app.clientele} />
            <Row term="Régime fiscal" value={app.tax_regime && lbl(CREDIT_LABELS.tax_regime, app.tax_regime)} />
            <Row term="Délai paiement clients" value={app.avg_client_payment_days != null ? `${app.avg_client_payment_days} j` : undefined} />
            <Row term="Délai paiement fournisseurs" value={app.avg_supplier_payment_days != null ? `${app.avg_supplier_payment_days} j` : undefined} />
            <Row term="Zone de chalandise" value={app.catchment_area && lbl(CREDIT_LABELS.catchment_area, app.catchment_area)} />
          </dl>
          {app.stock_photos && app.stock_photos.length > 0 && (
            <SubSection icon={Store} title="Photos du stock">
              <div className="photo-gallery">
                {app.stock_photos.map((p) => (
                  <a key={p.id} href={p.image} target="_blank" rel="noreferrer">
                    <img src={p.image} alt={p.caption || "Photo du stock"} />
                  </a>
                ))}
              </div>
            </SubSection>
          )}
          </ViewSection>
          )}

          <ViewSection
            id="sec-patrimoine"
            icon={Landmark}
            title="Patrimoine, garanties et cautions"
            description="Piliers collatéral d'instruction : garanties réelles et cautions."
          >
          <CollateralSummaryCard
            applicationId={app.id}
            currency={cur}
            embedded
          />
          <dl className="def-list two">
            <Row term="Occupation des locaux" value={app.premises_status && lbl(CREDIT_LABELS.premises_status, app.premises_status)} />
          </dl>

          <SubSection icon={ShieldCheck} title="Garanties">
            {canAttachCollateral && canAddGuarantee && (
              <RenewGuaranteesPanel
                applicationId={id!}
                currency={cur}
                enabled={!!id && canAttachCollateral && canAddGuarantee}
              />
            )}
            {guarantees && guarantees.results.length > 0 ? (
              <ul className="link-list">
                {guarantees.results.map((g) => (
                  <li
                    key={g.id}
                    className={canViewGuarantees ? "row-clickable" : undefined}
                    onClick={
                      canViewGuarantees
                        ? () => navigate(`/dossiers/${id}/garanties/${g.id}`)
                        : undefined
                    }
                  >
                    <span>
                      <ShieldCheck size={14} /> {g.type_display}
                      {g.guarantee_type === "PLEDGE" && g.pledge_category && (
                        <em className="muted small">
                          {" "}
                          — {GUARANTEE_LABELS.pledge_category[g.pledge_category]}
                        </em>
                      )}
                      {describeGuarantee(g) && (
                        <em className="muted small"> · {describeGuarantee(g)}</em>
                      )}
                      {g.renewed_from_reference && (
                        <em className="muted small">
                          {" "}
                          · reconduite depuis {g.renewed_from_reference}
                        </em>
                      )}
                      {g.belongs_to_applicant === false && (
                        <em className="muted small">
                          {" "}
                          · bien hors client
                          {g.surety_display ? ` (${g.surety_display})` : ""}
                        </em>
                      )}
                    </span>
                    <span className="muted">
                      {formatMoney(g.current_value, g.valuation_currency || "devise à confirmer")}
                      {g.guarantee_type === "MORTGAGE" && g.ltv_ratio && (
                        <> · Valeur à considérer / crédit {(Number(g.ltv_ratio) * 100).toFixed(0)} %</>
                      )}
                    </span>
                    <GuaranteeDossierStatus g={g} />
                  </li>
                ))}
              </ul>
            ) : (
              <p className="muted small">Aucune garantie rattachée.</p>
            )}
            {canAttachCollateral && canAddGuarantee && (
              <Link
                className="btn btn-ghost btn-sm"
                to={`/dossiers/${id}/garanties/nouvelle`}
              >
                <Plus size={15} />
                Ajouter une garantie
              </Link>
            )}
          </SubSection>

          <SubSection icon={HandCoins} title="Cautions">
            {engagements && engagements.results.length > 0 ? (
              <ul className="link-list stacked">
                {engagements.results.map((e) => (
                  <li
                    key={e.id}
                    style={{ flexDirection: "column", alignItems: "stretch" }}
                  >
                    <div
                      className={canViewSureties ? "row-clickable" : undefined}
                      style={{
                        display: "flex",
                        justifyContent: "space-between",
                        gap: 12,
                        cursor: canViewSureties ? "pointer" : "default",
                      }}
                      onClick={
                        canViewSureties
                          ? () =>
                              navigate(`/dossiers/${id}/cautions/${e.surety}`)
                          : undefined
                      }
                    >
                      <span>
                        <HandCoins size={14} /> {e.surety_display}
                        {e.engagement_type_display ? (
                          <em className="muted small">
                            {" "}
                            · {e.engagement_type_display}
                          </em>
                        ) : null}
                      </span>
                      <Badge
                        value={e.status}
                        label={e.status_display || e.status}
                      />
                    </div>
                    <SuretyEngagementActions
                      key={e.contract_id || e.id}
                      engagement={e}
                      canManage={canManageSuretyEng}
                      currency={cur}
                      invalidateKeys={[
                        ["surety-engagements", id],
                        ["credit-application", id],
                        ["credit-readiness", id],
                        ["generated-contracts", id],
                      ]}
                    />
                  </li>
                ))}
              </ul>
            ) : (
              <p className="muted small">Aucune caution rattachée.</p>
            )}
            {canAttachCollateral && canAddSurety && (
              <Link
                className="btn btn-ghost btn-sm"
                to={`/dossiers/${id}/cautions/nouvelle`}
              >
                <Plus size={15} />
                Ajouter une caution
              </Link>
            )}
          </SubSection>
          </ViewSection>

          {showAfterSales && (
          <ViewSection
            id="sec-aftersales"
            icon={Scale}
            title="Après-vente"
            description="Dations, formalisations et mains levées rattachées à ce dossier."
          >
            {canViewDations && dations && dations.results.length > 0 && (
              <SubSection icon={CircleDollarSign} title="Dations">
                <ul className="link-list">
                  {dations.results.map((d) => (
                    <li
                      key={d.id}
                      className="row-clickable"
                      onClick={() => navigate(`/dations/${d.id}`)}
                    >
                      <span>
                        <CircleDollarSign size={14} />{" "}
                        {d.reference || "Dation"}
                      </span>
                      <span className="muted small">
                        {formatDate(d.created_at)}
                      </span>
                      <Badge
                        value={d.status}
                        label={d.status_display || d.status}
                      />
                    </li>
                  ))}
                </ul>
              </SubSection>
            )}

            {canViewFormalizations &&
              formalizations &&
              formalizations.results.length > 0 && (
              <SubSection icon={FileSignature} title="Formalisations">
                <ul className="link-list">
                  {formalizations.results.map((f) => (
                    <li
                      key={f.id}
                      className="row-clickable"
                      onClick={() => navigate(`/formalisations/${f.id}`)}
                    >
                      <span>
                        <FileSignature size={14} />{" "}
                        {f.reference || "Formalisation"}
                        {f.guarantee_reference ? (
                          <em className="muted small">
                            {" "}
                            · {f.guarantee_reference}
                          </em>
                        ) : null}
                      </span>
                      <span className="muted small">
                        {f.legal_stage_display || f.legal_stage}
                      </span>
                      <Badge
                        value={f.status}
                        label={f.status_display || f.status}
                      />
                    </li>
                  ))}
                </ul>
              </SubSection>
            )}

            {canViewReleases && releases && releases.results.length > 0 && (
              <SubSection icon={Unlock} title="Mains levées">
                <ul className="link-list">
                  {releases.results.map((r) => (
                    <li
                      key={r.id}
                      className="row-clickable"
                      onClick={() => navigate(`/mains-levees/${r.id}`)}
                    >
                      <span>
                        <Unlock size={14} /> {r.reference || "Main levée"}
                        {r.guarantee_reference ? (
                          <em className="muted small">
                            {" "}
                            · {r.guarantee_reference}
                          </em>
                        ) : null}
                      </span>
                      <span className="muted small">
                        {formatDate(r.created_at)}
                      </span>
                      <Badge
                        value={r.status}
                        label={r.status_display || r.status}
                      />
                    </li>
                  ))}
                </ul>
              </SubSection>
            )}
          </ViewSection>
          )}

          {showRestructure && loan && (
          <ViewSection
            id="sec-restructure"
            icon={RefreshCw}
            title="Restructuration"
            description="Analyse d'une demande client ou interne. Perfect n'a pas d'API : l'échéancier CBS n'est pas modifié."
          >
            <RestructureRequestPanel
              origin="LOAN"
              loanId={loan.id}
              caseId={loan.collection_case_id}
              currency={loan.currency || cur}
              outstanding={loan.outstanding_principal}
              currentDuration={loan.duration_months}
              currentRate={loan.interest_rate}
              restructures={loan.restructures || []}
              canPropose={canProposeRestructure && loan.status === "ACTIVE"}
              canDecide={canDecideRestructure}
              frozen={loan.financial_ops_frozen}
              frozenReason={loan.financial_ops_frozen_reason}
              loanActive={loan.status === "ACTIVE"}
              currentUserId={uid}
              onChanged={() => {
                qc.invalidateQueries({ queryKey: ["loan", app.loan_id] });
                qc.invalidateQueries({ queryKey: ["credit-application", id] });
              }}
              onError={(msg) => setActionError(msg || null)}
              onSuccess={() => setActionError(null)}
            />
          </ViewSection>
          )}

          {showApplicant && (
          <ViewSection
            id="sec-applicant"
            icon={Briefcase}
            title="Profil du demandeur"
          >
            <dl className="def-list two">
              <Row term="Civilité" value={client?.civility ? lbl(CLIENT_LABELS.civility, client.civility) : undefined} />
              <Row term="Nom" value={client?.last_name} />
              <Row term="Prénom" value={client?.first_name} />
              <Row term="Date de naissance" value={client?.birth_date && formatDate(client.birth_date)} />
              <Row term="Pays de naissance" value={client?.birth_country} />
              <Row term="Ville ou commune de naissance" value={client?.birth_city} />
              <Row term="Nationalité" value={client?.nationality} />
              <Row term="Profession" value={client?.profession} />
              <Row term="Téléphone" value={client?.phone} />
              <Row term="E-mail" value={client?.email} />
              <Row term="Adresse" value={[client?.address, client?.city].filter(Boolean).join(", ")} />
              <Row term="Pièce d'identité" value={client?.national_id} />
              <Row term="Situation matrimoniale" value={client?.marital_status ? lbl(CLIENT_LABELS.marital_status, client.marital_status) : undefined} />
              <Row term="Régime matrimonial" value={app.marital_regime && lbl(CREDIT_LABELS.marital_regime, app.marital_regime)} />
              <Row term="Conjoint" value={[client?.spouse_last_name, client?.spouse_first_name].filter(Boolean).join(" ")} />
              <Row term="Téléphone du conjoint" value={client?.spouse_phone} />
              <Row term="Profession du conjoint" value={client?.spouse_profession} />
              <Row term="Le conjoint a un revenu" value={app.spouse_has_income == null ? undefined : app.spouse_has_income ? "Oui" : "Non"} />
              <Row term="Enfants à charge" value={app.children_count ?? undefined} />
              <Row term="Personnes à charge" value={app.dependents_count ?? undefined} />
              <Row term="Logement" value={app.housing_status && lbl(CREDIT_LABELS.housing_status, app.housing_status)} />
              <Row term="Ancienneté dans le logement (mois)" value={app.housing_seniority_months ?? undefined} />
              <Row term="Parcours" value={app.earning_path && lbl(CREDIT_LABELS.earning_path, app.earning_path)} />
              <Row term="Profession" value={app.employment_profession} />
              <Row term="Poste occupé" value={app.job_title} />
              <Row term="Employeur" value={app.employer_name} />
              <Row term="Adresse de l'employeur" value={app.employer_address} />
              <Row term="Téléphone de l'employeur" value={app.employer_phone} />
              <Row term="Secteur de l'employeur" value={app.employer_sector} />
              <Row term="Type de contrat" value={app.contract_type && lbl(CREDIT_LABELS.contract_type, app.contract_type)} />
              <Row term="Date de fin du contrat" value={app.contract_type === "CDD" && app.contract_end_date ? formatDate(app.contract_end_date) : undefined} />
              <Row term="Ancienneté dans l'emploi (mois)" value={app.job_seniority_months ?? undefined} />
              <Row term="Ancienneté professionnelle (mois)" value={app.career_seniority_months ?? undefined} />
              <Row term="Domiciliation du salaire" value={app.salary_domiciliation ? "Oui" : undefined} />
              <Row term="Activité" value={app.activity_name} />
              <Row term="Métier" value={app.activity_trade} />
              <Row term="Nature de l'activité" value={app.activity_nature && lbl(CREDIT_LABELS.activity_nature, app.activity_nature)} />
              <Row term="Offre principale" value={app.activity_offer} />
              <Row term="Secteur de l'activité" value={app.activity_sector} />
              <Row term="Mode d'exploitation" value={app.activity_operation && lbl(CREDIT_LABELS.activity_operation, app.activity_operation)} />
              <Row term="Approvisionnement" value={app.activity_supply} />
              <Row term="Autorisation d'exercer" value={app.activity_authorization && lbl(CREDIT_LABELS.activity_authorization, app.activity_authorization)} />
              <Row term="Référence de l'autorisation" value={app.activity_authorization_ref} />
              <Row term="Début de l'activité" value={app.activity_start_date && formatDate(app.activity_start_date)} />
              <Row term="Régime fiscal" value={app.tax_regime && lbl(CREDIT_LABELS.tax_regime, app.tax_regime)} />
              <Row term="Adresse de l'activité" value={app.exact_address} />
              <Row term="Local de l'activité" value={app.activity_premises_status && lbl(CREDIT_LABELS.activity_premises_status, app.activity_premises_status)} />
              <Row term="IFU de l'activité" value={app.tax_regime === "INFORMAL" ? undefined : app.activity_ifu} />
              <Row term="RCCM de l'activité" value={app.tax_regime === "INFORMAL" ? undefined : app.activity_rccm} />
              <Row term="NINEA" value={app.tax_regime === "INFORMAL" ? undefined : app.activity_ninea} />
            </dl>
            {app.tax_regime !== "INFORMAL" && (app.activity_ifu_scan || app.activity_rccm_scan || app.activity_ninea_scan) && (
              <div className="doc-row">
                {app.activity_ifu_scan && <DocLink label="Fichier IFU" url={app.activity_ifu_scan} />}
                {app.activity_rccm_scan && <DocLink label="Fichier RCCM" url={app.activity_rccm_scan} />}
                {app.activity_ninea_scan && <DocLink label="Fichier NINEA" url={app.activity_ninea_scan} />}
              </div>
            )}
            <dl className="def-list two">
              <Row term="Clientèle" value={app.clientele} />
              <Row term="Zone de chalandise" value={app.catchment_area && lbl(CREDIT_LABELS.catchment_area, app.catchment_area)} />
            </dl>
            {app.client_type === "INDIVIDUAL" && (app.stock_photos?.length ?? 0) > 0 && (
              <SubSection icon={Store} title="Photos du stock">
                <div className="photo-gallery">
                  {app.stock_photos!.map((p) => (
                    <a key={p.id} href={p.image} target="_blank" rel="noreferrer">
                      <img src={p.image} alt={p.caption || "Photo du stock"} />
                    </a>
                  ))}
                </div>
              </SubSection>
            )}
          </ViewSection>
          )}

          {showBanking && (
          <ViewSection
            id="sec-banking"
            icon={History}
            title="Comptes hors institution"
          >
            {(app.external_accounts ?? []).map((account, index) => (
              <SubSection key={account.id} icon={History} title={account.institution_name || `Compte ${index + 1}`}>
                <dl className="def-list two">
                  <Row term="Date d'ouverture" value={account.opened_on ? formatDate(account.opened_on) : undefined} />
                  <Row term="Numéro de compte" value={account.account_number} />
                  <Row term="Mouvements créditeurs sur 3 mois" value={account.credit_movement_count ?? undefined} />
                  <Row term="Volume des mouvements créditeurs" value={account.credit_movement_volume ? formatMoney(account.credit_movement_volume, cur) : undefined} />
                  <Row term="Relevé de compte" value={account.statement ? <a href={account.statement} target="_blank" rel="noreferrer">Voir le relevé</a> : undefined} />
                </dl>
              </SubSection>
            ))}
          </ViewSection>
          )}

          {showSpecial && (
          <ViewSection
            id="sec-special"
            icon={NotebookPen}
            title="Conditions particulières"
          >
            {app.special_conditions && (
              <SubSection icon={NotebookPen} title="Conditions particulières">
                <p className="prose">{app.special_conditions}</p>
              </SubSection>
            )}
            {app.suspensive_conditions && (
              <SubSection icon={NotebookPen} title="Conditions suspensives">
                <p className="prose">{app.suspensive_conditions}</p>
              </SubSection>
            )}
          </ViewSection>
          )}

          {showCompliance && (
          <ViewSection
            id="sec-compliance"
            icon={ShieldCheck}
            title="Conformité (LBC-FT)"
          >
            <dl className="def-list two">
              {app.client_type !== "INDIVIDUAL" && (
                <Row term="Bénéficiaire effectif" value={app.beneficial_owner} />
              )}
              <Row term="Personne politiquement exposée (PPE)" value={app.is_pep ? "Oui" : undefined} />
            </dl>
            {app.is_pep && app.pep_details ? <p className="prose">{app.pep_details}</p> : null}
          </ViewSection>
          )}

          <ViewSection id="sec-schedule" icon={CalendarClock} title={app.loan_id ? "Échéancier du prêt" : "Échéancier prévisionnel"}>
            <DossierScheduleTable query={scheduleQuery} cur={cur} />
          </ViewSection>

          <FieldVisitsCard appId={app.id} canAdd={canContributeVisit} />

          {hasChecklist && (
          <ViewSection
            id="sec-checklist"
            icon={ClipboardList}
            title="Pièces à réunir"
          >
            {(() => {
              const attached = new Set(
                (app.documents ?? []).map((doc) => doc.label).filter(Boolean),
              );
              const remaining = app.document_checklist.filter(
                (item) => !attached.has(item.label),
              );
              if (remaining.length === 0) {
                return (
                  <p className="muted small">Toutes les pièces listées sont déjà jointes.</p>
                );
              }
              return (
                <div className="checklist-badges">
                  {remaining.map((item, idx) => (
                    <span key={`${item.label}-${idx}`} className="doc-badge missing">
                      <X size={13} />
                      {item.label}
                    </span>
                  ))}
                </div>
              );
            })()}
          </ViewSection>
          )}

          <ViewSection
            id="sec-documents"
            icon={Paperclip}
            title="Fichiers déjà joints"
          >
          {(app.documents?.length ?? 0) > 0 && (
            <SubSection icon={ClipboardList} title="Pièces réunies">
              <div className="doc-row">
                {app.documents!.map((doc) => (
                  <DocLink
                    key={doc.id}
                    label={doc.label || "Pièce"}
                    url={doc.file}
                  />
                ))}
              </div>
            </SubSection>
          )}

          <SubSection icon={FileText} title="Dossier de prêt">
            {app.request_letter_scan || (app.stock_photos?.length ?? 0) > 0 || (app.tax_regime !== "INFORMAL" && (app.activity_ifu_scan || app.activity_rccm_scan || app.activity_ninea_scan)) ? (
              <>
                <div className="doc-row">
                  {app.request_letter_scan && (
                    <DocLink
                      label="Lettre de demande"
                      url={app.request_letter_scan}
                    />
                  )}
                  {app.tax_regime !== "INFORMAL" && app.activity_ifu_scan && <DocLink label="Fichier IFU" url={app.activity_ifu_scan} />}
                  {app.tax_regime !== "INFORMAL" && app.activity_rccm_scan && <DocLink label="Fichier RCCM" url={app.activity_rccm_scan} />}
                  {app.tax_regime !== "INFORMAL" && app.activity_ninea_scan && <DocLink label="Fichier NINEA" url={app.activity_ninea_scan} />}
                </div>
                {app.stock_photos && app.stock_photos.length > 0 && (
                  <div className="photo-gallery" style={{ marginTop: 10 }}>
                    {app.stock_photos.map((p) => (
                      <a key={p.id} href={p.image} target="_blank" rel="noreferrer">
                        <img src={p.image} alt={p.caption || "Photo du stock"} />
                      </a>
                    ))}
                  </div>
                )}
              </>
            ) : (
              <p className="muted small">Aucun document.</p>
            )}
          </SubSection>

          {client && clientDocs(client).length > 0 && (
            <SubSection icon={UserRound} title={`Client — ${client.display_name}`}>
              <div className="doc-row">
                {clientDocs(client).map((d) => (
                  <DocLink key={d.label} label={d.label} url={d.url} />
                ))}
              </div>
            </SubSection>
          )}

          {guarantees?.results.map((g) => {
            const docs = guaranteeDocs(g);
            const photos = g.photos ?? [];
            if (docs.length === 0 && photos.length === 0) return null;
            return (
              <SubSection
                key={g.id}
                icon={ShieldCheck}
                title={`Garantie — ${g.type_display}`}
              >
                <div className="doc-row">
                  {docs.map((d) => (
                    <DocLink key={d.label} label={d.label} url={d.url} />
                  ))}
                  {canViewGuarantees && (
                    <Link
                      className="doc-chip ghost"
                      to={`/dossiers/${id}/garanties/${g.id}`}
                    >
                      <ShieldCheck size={15} />
                      Voir la garantie
                    </Link>
                  )}
                </div>
                {photos.length > 0 && (
                  <div className="photo-gallery" style={{ marginTop: 10 }}>
                    {photos.map((p) => (
                      <a key={p.id} href={p.image} target="_blank" rel="noreferrer">
                        <img src={p.image} alt={p.caption || "Photo"} />
                      </a>
                    ))}
                  </div>
                )}
              </SubSection>
            );
          })}

          {engagements?.results.map((e) => {
            const docs: DocItem[] = [];
            if (e.surety_id_document_scan)
              docs.push({
                label: "Pièce d'identité",
                url: e.surety_id_document_scan,
              });
            if (e.surety_photo)
              docs.push({ label: "Photo", url: e.surety_photo });
            if (docs.length === 0) return null;
            return (
              <SubSection
                key={e.id}
                icon={HandCoins}
                title={`Caution — ${e.surety_display}`}
              >
                <div className="doc-row">
                  {docs.map((d) => (
                    <DocLink key={d.label} label={d.label} url={d.url} />
                  ))}
                </div>
              </SubSection>
            );
          })}
          </ViewSection>

          {showContracts && (
            <ContractsSection
              key={app.id}
              appId={app.id}
              canGenerate={canGenerateContracts}
              canUpload={canUploadContract}
              canViewContracts={canViewContracts}
              canViewTemplates={canViewTemplates}
            />
          )}

          <ViewSection
            id="sec-workflow"
            icon={GitBranch}
            title="Circuit d'approbation"
          >
          {!hasPerm(user, "workflow.view_workflowinstance") ? (
            <p className="muted small">Vous n'êtes pas habilité à consulter le détail du circuit.</p>
          ) : workflowLoading ? (
            <p className="muted small">Chargement du circuit…</p>
          ) : workflowError ? (
            <div role="alert"><p className="form-error">Impossible de charger le circuit d'approbation.</p><button type="button" className="btn btn-ghost btn-sm" onClick={() => void refetchWorkflow()}>Réessayer</button></div>
          ) : !instance ? (
            app.status === "DRAFT" ? <p className="muted small">Dossier non encore soumis.</p>
              : <p className="form-error" role="alert">Aucun historique de circuit disponible pour ce dossier au statut « {app.status_display || app.status} ». La traçabilité du circuit est à vérifier ; aucune étape de validation ne peut être déduite de ce seul statut.</p>
          ) : (
            <>
              <p className="muted small" style={{ marginTop: 0 }}>
                État :{" "}
                <Badge
                  value={instance.status}
                  label={
                    WORKFLOW_LABELS.instance_status[instance.status] ||
                    instance.status
                  }
                />
              </p>
              {[instance, ...appInstances.filter((cycle) => cycle.id !== instance.id)].map((cycle) => (
              <details key={cycle.id} open={cycle.id === instance.id}>
                <summary>{cycle.id === instance.id ? "Étapes du circuit" : "Ancien circuit"}{cycle.created_at && ` du ${formatDate(cycle.created_at)}`} · {WORKFLOW_LABELS.instance_status[cycle.status] || cycle.status}</summary>
                <ol className="workflow-steps">
                {cycle.tasks.map((t) => (
                  <li key={t.id}>
                    <div className="workflow-step-line">
                      <span>{t.step_name}</span>
                      <Badge value={t.status} />
                      {t.opinion && (
                        <span className="muted small">
                          {" "}
                          · {t.opinion_display || WORKFLOW_LABELS.opinion[t.opinion]}
                        </span>
                      )}
                      {t.acted_by_display && (
                        <span className="muted small">
                          {" "}
                          par {t.acted_by_display}
                        </span>
                      )}
                      {t.proposed_amount && (
                        <span className="muted small">
                          {" "}
                          · montant proposé {formatMoney(t.proposed_amount, cur)}
                        </span>
                      )}
                    </div>
                    {t.decision_comment && (
                      <p className="workflow-step-comment">
                        « {t.decision_comment} »
                      </p>
                    )}
                    {t.committee_record?.counts && (
                      <p className="muted small">
                        Votes hors conflits · {t.committee_record.counts.for} pour · {t.committee_record.counts.against} contre · {t.committee_record.counts.abstentions} abstention(s)
                      </p>
                    )}
                    {Boolean(t.committee_record?.participants?.length) && <details>
                      <summary>Présences et votes consignés</summary>
                      <ul>{t.committee_record?.participants?.map((participant) => <li key={participant.user}>
                        {participant.name} · {{ FOR: "Pour", AGAINST: "Contre", ABSTAIN: "Abstention" }[participant.vote]}
                        {participant.conflict && " · conflit d’intérêts déclaré"}
                      </li>)}</ul>
                    </details>}
                    {t.committee_record?.minutes && (
                      <details>
                        <summary>PV de séance · {t.committee_record.minutes.name} · v{t.committee_record.minutes.version}</summary>
                        <p className="muted small">Montant examiné · {formatMoney(t.committee_record.minutes.amount, cur)}</p>
                        <p className="muted small">Empreinte SHA-256 · <code>{t.committee_record.minutes.sha256}</code></p>
                      </details>
                    )}
                  </li>
                ))}
              </ol>
              </details>
              ))}
            </>
          )}
          </ViewSection>

          <ViewSection
            id="sec-timeline"
            icon={History}
            title="Historique & piste d'audit"
            description="Chronologie des évènements clés du dossier."
          >
            {!timeline || timeline.results.length === 0 ? (
              <p className="muted small">Aucun évènement enregistré.</p>
            ) : (
              <ul className="audit-timeline">
                {timeline.results.map((ev, i) => {
                  const tone = TIMELINE_TONE[ev.event] ?? "muted";
                  const label = TIMELINE_LABELS[ev.event] ?? ev.event;
                  return (
                    <li key={`${ev.timestamp}-${i}`} className="audit-item">
                      <span className={`audit-dot dot-${tone}`} />
                      <div className="audit-body">
                        <div className="audit-head">
                          <span className="audit-label">
                            {label}
                            {ev.step && (
                              <span className="muted"> · {ev.step}</span>
                            )}
                          </span>
                          <span className="audit-time">
                            {formatDate(ev.timestamp)}
                          </span>
                        </div>
                        <div className="audit-meta">
                          {ev.actor && <span>par {ev.actor}</span>}
                          {ev.opinion && (
                            <span>
                              {" "}
                              ·{" "}
                              {WORKFLOW_LABELS.opinion[ev.opinion] ?? ev.opinion}
                            </span>
                          )}
                        </div>
                        {ev.comment && (
                          <p className="audit-comment">« {ev.comment} »</p>
                        )}
                      </div>
                    </li>
                  );
                })}
              </ul>
            )}
          </ViewSection>
        </div>
        </SectionCollapseContext.Provider>
      </div>
    </div>
  );
}
