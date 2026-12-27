import { useQuery } from "@tanstack/react-query";
import {
  Plus,
  Search,
  TriangleAlert,
  UserRound,
  X,
} from "lucide-react";
import { useState } from "react";
import { useNavigate, useSearchParams } from "react-router-dom";

import { api } from "@/api/client";
import type { Client, Paginated } from "@/api/types";
import { useAuth } from "@/auth/AuthContext";
import { hasPerm } from "@/auth/permissions";
import { ClientCbsImportForm } from "@/components/ClientCbsImportForm";
import { ClientForm } from "@/components/ClientForm";
import {
  AgencyFilter,
  FilterField,
  FilterSelect,
  ListFilters,
  SearchInput,
  countActive,
} from "@/components/ListFilters";
import {
  Badge,
  DEFAULT_PAGE_SIZE,
  PageHeader,
  PaginationBar,
  QueryStatus,
  Spinner,
  TenantScopeNotice,
} from "@/components/ui";

const LIST_PAGE_SIZE = Math.max(15, DEFAULT_PAGE_SIZE);

function typeLabel(t: string) {
  return t === "CORPORATE"
    ? "Personne morale"
    : t === "PROFESSIONAL"
      ? "Groupement"
      : "Personne physique";
}

function ClientCreation({ tenant, onSuccess, onCancel }: {
  tenant: string;
  onSuccess: (client: Client) => void;
  onCancel: () => void;
}) {
  const [method, setMethod] = useState<"cbs" | "manual" | null>(null);
  const options = useQuery({
    queryKey: ["client-creation-options", tenant],
    queryFn: async ({ signal }) => (
      await api.get<{ cbs_import_enabled: boolean; cbs_mode: "CBS" | "LOCAL" | null }>("/clients/creation-options/", { signal })
    ).data,
    staleTime: 0,
  });
  if (options.isPending && method !== "manual") return <Spinner />;
  const cbsAvailable = !options.isError && options.data?.cbs_import_enabled === true;
  return <div className="stack">
    {options.isError && <div className="notice-warning" role="status">
      <TriangleAlert size={18} />
      <span>Impossible de vérifier la disponibilité du CBS. La saisie manuelle est accessible.</span>
      <button type="button" className="btn btn-ghost btn-sm" onClick={() => options.refetch()}>Réessayer</button>
      {method !== "manual" && <button type="button" className="btn btn-ghost btn-sm" onClick={() => setMethod("manual")}>Saisir manuellement</button>}
    </div>}
    {cbsAvailable && <div className="page-actions" role="group" aria-label="Mode de création du client">
      <button type="button" className={method === "cbs" ? "btn btn-primary" : "btn btn-ghost"}
        aria-pressed={method === "cbs"} onClick={() => setMethod("cbs")}>
        <Search size={16} /> {options.data?.cbs_mode === "LOCAL" ? "Rechercher dans le simulateur CBS" : "Rechercher dans le CBS"}
      </button>
      <button type="button" className={method === "manual" ? "btn btn-primary" : "btn btn-ghost"}
        aria-pressed={method === "manual"} onClick={() => setMethod("manual")}>
        <UserRound size={16} /> Saisir manuellement
      </button>
    </div>}
    {cbsAvailable && method === "cbs" && <ClientCbsImportForm onSuccess={onSuccess} onCancel={onCancel} />}
    {(method === "manual" || (options.isSuccess && !cbsAvailable)) && <ClientForm onSuccess={onSuccess} onCancel={onCancel} />}
  </div>;
}

export function ClientsPage() {
  const { user, activeTenant } = useAuth();
  return <ClientDirectory key={[user?.id, activeTenant || user?.tenant].join("/")} />;
}

function ClientDirectory() {
  const navigate = useNavigate();
  const [searchParams] = useSearchParams();
  const { user, activeTenant } = useAuth();
  const needsTenant = Boolean(user?.is_group_level && !activeTenant);
  const canCreateClient = hasPerm(user, "clients.add_client");
  const [showForm, setShowForm] = useState(false);
  const [page, setPage] = useState(1);
  const [search, setSearch] = useState("");
  const [clientType, setClientType] = useState("");
  const [kycStatus, setKycStatus] = useState(
    () => searchParams.get("kyc_status") ?? "",
  );
  const [agency, setAgency] = useState("");
  const [isActive, setIsActive] = useState("");
  const [createdClient, setCreatedClient] = useState<Client | null>(null);
  const listMode = !(showForm && canCreateClient && !needsTenant);

  function setFilter<T>(setter: (v: T) => void) {
    return (value: T) => {
      setter(value);
      setPage(1);
    };
  }

  const { data, isLoading, isError, refetch } = useQuery({
    queryKey: [
      "clients",
      activeTenant,
      page,
      LIST_PAGE_SIZE,
      search,
      clientType,
      kycStatus,
      agency,
      isActive,
    ],
    queryFn: async () =>
      (
        await api.get<Paginated<Client>>("/clients/", {
          params: {
            page,
            page_size: LIST_PAGE_SIZE,
            ...(search.trim() ? { search: search.trim() } : {}),
            ...(clientType ? { client_type: clientType } : {}),
            ...(kycStatus ? { kyc_status: kycStatus } : {}),
            ...(agency ? { agency } : {}),
            ...(isActive ? { is_active: isActive } : {}),
          },
        })
      ).data,
    enabled: !needsTenant,
  });

  function closeForm() {
    setShowForm(false);
  }

  return (
    <div className={`page-shell${listMode ? " page-shell--list" : ""}`}>
      <div className="list-page-chrome">
        <PageHeader
          icon={UserRound}
          title="Clients"
          subtitle="Personnes physiques, morales et groupements"
          actions={
            canCreateClient ? (
              <button
                className="btn btn-primary"
                onClick={() => {
                  setCreatedClient(null);
                  setShowForm((s) => !s);
                }}
              >
                {showForm ? <X /> : <Plus />}
                {showForm ? "Fermer" : "Nouveau client"}
              </button>
            ) : undefined
          }
        />
        {needsTenant && <TenantScopeNotice />}

        {createdClient && (
          <p className="callout callout-info" role="status">
            Client « {createdClient.display_name} » créé{createdClient.reference && <> · {createdClient.reference}</>}.
            {createdClient.kyc_status === "PENDING" && " Le KYC est en attente de vérification."}
          </p>
        )}

        {showForm && needsTenant && (
          <div className="notice-warning">
            <TriangleAlert size={18} />
            <span>
              Vous êtes connecté au niveau Groupe. Sélectionnez d&apos;abord une
              filiale dans la barre supérieure pour enregistrer un client.
            </span>
          </div>
        )}
      </div>

      {!listMode ? (
        <ClientCreation
          tenant={activeTenant || user?.tenant || ""}
          onSuccess={(client) => {
            closeForm();
            setCreatedClient(client);
          }}
          onCancel={closeForm}
        />
      ) : (
        <>
          <div className="list-page-chrome">
            <ListFilters
              search={
                <SearchInput
                  value={search}
                  onChange={setFilter(setSearch)}
                  placeholder="Nom, référence, téléphone, pièce, CBS…"
                />
              }
              activeCount={countActive(
                search,
                clientType,
                kycStatus,
                agency,
                isActive,
              )}
              onReset={() => {
                setSearch("");
                setClientType("");
                setKycStatus("");
                setAgency("");
                setIsActive("");
                setPage(1);
              }}
            >
              <FilterField label="Type" active={!!clientType}>
                <FilterSelect
                  value={clientType}
                  onChange={setFilter(setClientType)}
                >
                  <option value="">Tous types</option>
                  <option value="INDIVIDUAL">Personne physique</option>
                  <option value="PROFESSIONAL">Groupement</option>
                  <option value="CORPORATE">Personne morale</option>
                </FilterSelect>
              </FilterField>
              <FilterField label="KYC" active={!!kycStatus}>
                <FilterSelect
                  value={kycStatus}
                  onChange={setFilter(setKycStatus)}
                >
                  <option value="">Tous KYC</option>
                  <option value="PENDING">En attente</option>
                  <option value="VALIDATED">Validé</option>
                  <option value="REJECTED">Rejeté</option>
                  <option value="EXPIRED">Expiré</option>
                </FilterSelect>
              </FilterField>
              <AgencyFilter value={agency} onChange={setFilter(setAgency)} />
              <FilterField label="Statut" active={!!isActive}>
                <FilterSelect
                  value={isActive}
                  onChange={setFilter(setIsActive)}
                >
                  <option value="">Actifs et inactifs</option>
                  <option value="true">Actifs</option>
                  <option value="false">Inactifs</option>
                </FilterSelect>
              </FilterField>
            </ListFilters>
          </div>
          <div className="list-table-region">
            <QueryStatus
              isLoading={isLoading}
              isError={isError}
              isEmpty={!data?.results.length}
              emptyMessage="Aucun client ne correspond à ces critères."
              onRetry={() => refetch()}
            >
              <>
                <div className="table-scroll table-scroll--fill">
                  <table className="table card">
                    <thead>
                      <tr>
                        <th>Matricule</th>
                        <th>Nom / Raison sociale</th>
                        <th>Type</th>
                        <th>Téléphone</th>
                        <th>KYC</th>
                      </tr>
                    </thead>
                    <tbody>
                      {(data?.results ?? []).map((c) => (
                        <tr
                          key={c.id}
                          className="row-clickable"
                          onClick={() => navigate(`/clients/${c.id}`)}
                        >
                          <td>
                            <code>{c.reference || "—"}</code>
                          </td>
                          <td>{c.display_name}</td>
                          <td>
                            <Badge
                              value={c.client_type}
                              label={typeLabel(c.client_type)}
                            />
                          </td>
                          <td>{c.phone || "—"}</td>
                          <td>
                            <Badge value={c.kyc_status} />
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
                <PaginationBar
                  page={page}
                  count={data?.count ?? 0}
                  pageSize={LIST_PAGE_SIZE}
                  onPageChange={setPage}
                />
              </>
            </QueryStatus>
          </div>
        </>
      )}
    </div>
  );
}
