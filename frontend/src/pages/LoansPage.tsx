import { useQuery } from "@tanstack/react-query";
import { Banknote } from "lucide-react";
import { useState } from "react";
import { useNavigate, useSearchParams } from "react-router-dom";

import { api } from "@/api/client";
import type { Paginated } from "@/api/types";
import { useAuth } from "@/auth/AuthContext";
import { hasPerm } from "@/auth/permissions";
import { LocalLoanStatementForm } from "@/components/LocalLoanStatementForm";
import { LocalFundingPanel } from "@/components/LocalFundingPanel";
import { PERM_COLLECTIONS, PERM_CREDITS } from "@/auth/routePerms";
import { PermLink } from "@/components/PermLink";
import {
  AgencyFilter,
  ClientFilterBanner,
  FilterField,
  FilterSelect,
  ListFilters,
  OfficerFilter,
  ProductFilter,
  SearchInput,
  countActive,
  useClientSearchParam,
} from "@/components/ListFilters";
import {
  Badge,
  DEFAULT_PAGE_SIZE,
  PageHeader,
  PaginationBar,
  QueryStatus,
  TenantScopeNotice,
  formatDate,
  formatMoney,
} from "@/components/ui";

type LoanRow = {
  id: string;
  application: string;
  application_reference: string;
  client_display: string;
  currency: string;
  principal: string;
  interest_rate: string;
  duration_months: number;
  disbursed_at: string;
  first_due_date: string;
  status: string;
  core_banking_reference: string;
  cbs_contract_number: string;
  cbs_disbursement_status: string;
  last_local_statement_on?: string | null;
  local_statement_applicable?: boolean;
  local_funding_verified?: boolean;
  collection_case_id?: string | null;
  collection_stage_display?: string;
};

const STATUS_LABELS: Record<string, string> = {
  ACTIVE: "En cours",
  CBS_REVIEW: "Décaissement à rapprocher",
  CLOSED: "Soldé",
  DEFAULTED: "Défaut",
};

/** Au moins 15 prêts par page ; le surplus se parcourt dans le tableau. */
const LIST_PAGE_SIZE = Math.max(15, DEFAULT_PAGE_SIZE);

export function LoansPage() {
  const navigate = useNavigate();
  const [searchParams] = useSearchParams();
  const { user, activeTenant } = useAuth();
  const needsTenant = Boolean(user?.is_group_level && !activeTenant);
  const { clientFilter, clearClientFilter } = useClientSearchParam();
  const [page, setPage] = useState(1);
  const [status, setStatus] = useState(() => searchParams.get("status") ?? "");
  const [search, setSearch] = useState("");
  const [missingStatement, setMissingStatement] = useState(() => searchParams.get("local_funding") || "");
  const [currency, setCurrency] = useState(() => searchParams.get("currency") || "");
  const [fundingLoan, setFundingLoan] = useState<{ row:LoanRow; scope:typeof activeTenant } | null>(null);
  const [selectedLoan, setSelectedLoan] = useState<{ row: LoanRow; scope: typeof activeTenant } | null>(null);
  const [notice, setNotice] = useState("");
  const [product, setProduct] = useState("");
  const [agency, setAgency] = useState("");
  const [gestionnaire, setGestionnaire] = useState("");
  const [disbursedAfter, setDisbursedAfter] = useState("");
  const [disbursedBefore, setDisbursedBefore] = useState("");

  function setFilter<T>(setter: (v: T) => void) {
    return (value: T) => {
      setter(value);
      setPage(1);
    };
  }

  const list = useQuery({
    queryKey: [
      "loans",
      activeTenant,
      page,
      LIST_PAGE_SIZE,
      status,
      search,
      product,
      agency,
      gestionnaire,
      disbursedAfter,
      disbursedBefore,
      missingStatement,
      currency,
      clientFilter,
    ],
    queryFn: async () =>
      (
        await api.get<Paginated<LoanRow>>("/loans/", {
          params: {
            page,
            page_size: LIST_PAGE_SIZE,
            ...(status ? { status } : {}),
            ...(search.trim() ? { search: search.trim() } : {}),
            ...(product ? { product } : {}),
            ...(currency ? { currency } : {}),
            ...(agency ? { agency } : {}),
            ...(gestionnaire ? { gestionnaire } : {}),
            ...(disbursedAfter ? { disbursed_after: disbursedAfter } : {}),
            ...(disbursedBefore ? { disbursed_before: disbursedBefore } : {}),
            ...(clientFilter ? { client: clientFilter } : {}),
            ...(missingStatement === "missing" ? {local_observation:"missing"} : missingStatement ? {local_funding:missingStatement} : {}),
          },
        })
      ).data,
    enabled: !needsTenant,
  });

  return (
    <div className="page-shell page-shell--list">
      <div className="list-page-chrome">
        <PageHeader
          icon={Banknote}
          title="Prêts"
          subtitle="Prêts mis en place et références CBS"
        />
        {needsTenant && <TenantScopeNotice />}
        {notice && <p role="status">{notice}</p>}
        {fundingLoan && fundingLoan.scope === activeTenant && <LocalFundingPanel key={fundingLoan.row.id} loan={fundingLoan.row}
          canPost={hasPerm(user,"collections.reconcile_financialposting") && hasPerm(user,"documents.view_document")} close={() => setFundingLoan(null)} />}
        {selectedLoan && selectedLoan.scope === activeTenant && <LocalLoanStatementForm key={selectedLoan.row.id}
          canRead={hasPerm(user, "collections.view_repayment")}
          canPost={selectedLoan.row.status === "ACTIVE" && hasPerm(user, "collections.add_repayment") && hasPerm(user, "documents.view_document")}
          loan={selectedLoan.row} close={() => setSelectedLoan(null)} onSaved={() => {
            setNotice("Relevé rapproché. La situation du prêt a été actualisée.");
            setSelectedLoan(null);
          }} />}

        <ListFilters
          search={
            <SearchInput
              value={search}
              onChange={setFilter(setSearch)}
              placeholder="Réf. dossier, client, CBS…"
            />
          }
          activeCount={countActive(
            search,
            gestionnaire,
            status,
            product,
            agency,
            disbursedAfter,
            disbursedBefore,
            missingStatement,
            currency,
            clientFilter,
          )}
          onReset={() => {
            setSearch("");
            setGestionnaire("");
            setStatus("");
            setProduct("");
            setAgency("");
            setDisbursedAfter("");
            setDisbursedBefore("");
            setMissingStatement("");
            setCurrency("");
            setPage(1);
            if (clientFilter) clearClientFilter();
          }}
        >
          <OfficerFilter
            value={gestionnaire}
            onChange={setFilter(setGestionnaire)}
          />
          <FilterField label="Statut" active={!!status}>
            <FilterSelect value={status} onChange={setFilter(setStatus)}>
              <option value="">Tous statuts</option>
              <option value="ACTIVE">En cours</option>
              <option value="CBS_REVIEW">Décaissement à rapprocher</option>
              <option value="CLOSED">Soldé</option>
              <option value="DEFAULTED">Défaut</option>
            </FilterSelect>
          </FilterField>
          <ProductFilter value={product} onChange={setFilter(setProduct)} />
          <FilterField label="Devise" active={!!currency}>
            <input value={currency} maxLength={3} placeholder="Code ISO" onChange={e => setFilter(setCurrency)(e.target.value.toUpperCase())} />
          </FilterField>
          <FilterField label="Rapprochement local" active={!!missingStatement}>
            <FilterSelect value={missingStatement} onChange={setFilter(setMissingStatement)}>
              <option value="">Tous les prêts</option>
              <option value="missing">Prêts locaux sans arrêté du jour</option>
              <option value="pending">Versement initial local à rapprocher</option>
              <option value="reconciled">Versement initial local rapproché</option>
            </FilterSelect>
          </FilterField>
          <AgencyFilter value={agency} onChange={setFilter(setAgency)} />
          <FilterField label="Mis en place du" active={!!disbursedAfter}>
            <input
              type="date"
              value={disbursedAfter}
              onChange={(e) => setFilter(setDisbursedAfter)(e.target.value)}
            />
          </FilterField>
          <FilterField label="jusqu'au" active={!!disbursedBefore}>
            <input
              type="date"
              value={disbursedBefore}
              onChange={(e) => setFilter(setDisbursedBefore)(e.target.value)}
            />
          </FilterField>
        </ListFilters>
        <ClientFilterBanner clientId={clientFilter} onClear={() => { clearClientFilter(); setPage(1); }} />
      </div>

      <div className="list-table-region">
        <QueryStatus
          isLoading={list.isLoading}
          isError={list.isError}
          isEmpty={!list.data?.results.length}
          emptyMessage="Aucun prêt pour cette filiale."
          onRetry={() => list.refetch()}
        >
          <>
            <div className="table-scroll table-scroll--fill">
              <table className="table card">
                <thead>
                  <tr>
                    <th>Dossier</th>
                    <th>Client</th>
                    <th className="num">Capital</th>
                    <th>Durée</th>
                    <th>Mis en place</th>
                    <th>Statut</th>
                    <th>Décaissement</th>
                    <th>Recouvrement</th>
                  </tr>
                </thead>
                <tbody>
                  {(list.data?.results ?? []).map((loan) => (
                    <tr
                      key={loan.id}
                      className="row-clickable"
                      onClick={() => navigate(`/dossiers/${loan.application}`)}
                    >
                      <td>
                        <PermLink
                          user={user}
                          anyOf={PERM_CREDITS}
                          to={`/dossiers/${loan.application}`}
                          onClick={(e) => e.stopPropagation()}
                        >
                          {loan.application_reference ||
                            loan.application.slice(0, 8)}
                        </PermLink>
                      </td>
                      <td>{loan.client_display || "—"}</td>
                      <td className="num">
                        {formatMoney(loan.principal, loan.currency)}
                      </td>
                      <td>{loan.duration_months} mois</td>
                      <td>{formatDate(loan.disbursed_at)}</td>
                      <td>
                        <Badge
                          value={loan.status}
                          label={STATUS_LABELS[loan.status] ?? loan.status}
                        />
                      </td>
                      <td className="muted small">
                        {loan.cbs_disbursement_status === "LOCAL" ? "Enregistré dans FinFlow" : loan.cbs_contract_number ||
                          loan.core_banking_reference ||
                          loan.cbs_disbursement_status ||
                          "—"}
                        {loan.local_statement_applicable && <>
                          <button type="button" className="btn btn-ghost btn-sm" onClick={event => {
                            event.stopPropagation(); setFundingLoan({row:loan,scope:activeTenant});
                          }}>{loan.local_funding_verified ? "Versement initial rapproché" : "Versement initial à rapprocher"}</button>
                          <div>{loan.last_local_statement_on ? `Dernier arrêté du ${formatDate(loan.last_local_statement_on)}` : "Situation inconnue"}</div>
                          {(hasPerm(user, "collections.view_repayment") || (loan.status === "ACTIVE" && hasPerm(user, "collections.add_repayment") && hasPerm(user, "documents.view_document"))) &&
                            <button type="button" className="btn btn-ghost btn-sm" onClick={event => {
                              event.stopPropagation(); setNotice(""); setSelectedLoan({ row: loan, scope: activeTenant });
                            }}>{loan.status === "ACTIVE" && hasPerm(user, "collections.add_repayment") && hasPerm(user, "documents.view_document")
                              ? "Rapprocher un relevé" : "Consulter les relevés"}</button>}
                        </>}
                      </td>
                      <td>
                        {loan.collection_case_id ? (
                          <PermLink
                            user={user}
                            anyOf={PERM_COLLECTIONS}
                            to={`/recouvrement/${loan.collection_case_id}`}
                            onClick={(e) => e.stopPropagation()}
                          >
                            {loan.collection_stage_display || "Dossier"}
                          </PermLink>
                        ) : (
                          <span className="muted">—</span>
                        )}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
            <PaginationBar
              page={page}
              count={list.data?.count ?? 0}
              pageSize={LIST_PAGE_SIZE}
              onPageChange={setPage}
            />
          </>
        </QueryStatus>
      </div>
    </div>
  );
}
