import { PagedChoice } from "@/components/PagedChoice";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ArrowLeftRight, Plus } from "lucide-react";
import { useState, type FormEvent } from "react";

import { api } from "@/api/client";
import type {
  Delegation,
  Paginated,
} from "@/api/types";
import { useAuth } from "@/auth/AuthContext";
import { hasPerm } from "@/auth/permissions";
import {
  Badge,
  Card,
  EmptyState,
  PageHeader, PaginationBar,
  Spinner,
  TenantScopeNotice,
} from "@/components/ui";
import { apiErrorMessage } from "@/utils/apiError";

function todayISO() {
  return new Date().toISOString().slice(0, 10);
}

function plusDaysISO(days: number) {
  const d = new Date();
  d.setDate(d.getDate() + days);
  return d.toISOString().slice(0, 10);
}

export function AdminDelegationsPage() {
  const { user, activeTenant } = useAuth();
  const qc = useQueryClient();
  const needsTenant = Boolean(user?.is_group_level && !activeTenant);
  const canAdd = hasPerm(user, "accounts.add_delegation");
  const canChange = hasPerm(user, "accounts.change_delegation");

  const [activeOnly, setActiveOnly] = useState(true);
  const [delegator, setDelegator] = useState("");
  const [delegate, setDelegate] = useState("");
  const [startDate, setStartDate] = useState(todayISO);
  const [endDate, setEndDate] = useState(() => plusDaysISO(7));
  const [reason, setReason] = useState("");
  const [maxAmount, setMaxAmount] = useState("");
  const [product, setProduct] = useState("");
  const [agency, setAgency] = useState("");
  const [stepKind, setStepKind] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [page, setPage] = useState(1);

  const list = useQuery({
    queryKey: ["admin-delegations", activeTenant, activeOnly, page],
    queryFn: async () =>
      (
        await api.get<Paginated<Delegation>>("/delegations/", {
          params: {
            ...(activeOnly ? { is_active: true } : {}),
            ordering: "-start_date",
            page_size: 50, page,
          },
        })
      ).data,
    enabled: !needsTenant,
  });

  const create = useMutation({
    mutationFn: async () =>
      (
        await api.post<Delegation>("/delegations/", {
          delegator,
          delegate,
          start_date: startDate,
          end_date: endDate,
          reason,
          max_amount: maxAmount || null, product: product || null, agency: agency || null, step_kind: stepKind,
          is_active: true,
        })
      ).data,
    onSuccess: () => {
      setError(null);
      setReason("");
      qc.invalidateQueries({ queryKey: ["admin-delegations"] });
    },
    onError: (err: unknown) => {
      setError(apiErrorMessage(err, "Création impossible."));
    },
  });

  const revoke = useMutation({
    mutationFn: async (id: string) =>
      (await api.post<Delegation>(`/delegations/${id}/revoke/`)).data,
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["admin-delegations"] });
    },
  });
  const approve = useMutation({ mutationFn: (id: string) => api.post(`/delegations/${id}/approve/`), onSuccess: () => qc.invalidateQueries({ queryKey: ["admin-delegations"] }), onError: (cause) => setError(apiErrorMessage(cause, "Approbation impossible.")) });

  function onCreate(e: FormEvent) {
    e.preventDefault();
    if (!delegator || !delegate) {
      setError("Choisissez le délégant et le délégataire.");
      return;
    }
    create.mutate();
  }

  if (needsTenant) {
    return (
      <div className="page-shell">
        <PageHeader
          icon={ArrowLeftRight}
          title="Délégations"
          subtitle="Par filiale"
        />
        <TenantScopeNotice />
      </div>
    );
  }

  const rows = list.data?.results ?? [];

  return (
    <div className="page-shell">
      <PageHeader
        icon={ArrowLeftRight}
        title="Délégations"
        subtitle="Absences et remplacements — le délégataire voit les tâches du circuit"
      />

      {canAdd && (
        <Card title="Nouvelle délégation">
          <form className="stack" onSubmit={onCreate}>
            <div className="form-grid two-col">
              <label className="field"><span>Plafond délégué dans la devise du produit ou, sans produit, de la filiale (facultatif)</span><input type="number" min={0} value={maxAmount} onChange={(event) => setMaxAmount(event.target.value)} /></label>
              <PagedChoice endpoint="/credit-products/" label="Produit" empty="Tous les produits" value={product} onChange={setProduct} />
              <PagedChoice endpoint="/agencies/" label="Agence" empty="Toutes les agences autorisées" value={agency} onChange={setAgency} />
              <label className="field"><span>Nature d'acte</span><select value={stepKind} onChange={(event) => setStepKind(event.target.value)}><option value="">Toutes</option><option value="CONSULTATIVE">Avis consultatif</option><option value="DECISIONAL">Décision</option></select></label>
              <PagedChoice endpoint="/users/" label="Délégant" value={delegator} onChange={setDelegator} required />
              <PagedChoice endpoint="/users/" label="Délégataire" value={delegate} onChange={setDelegate} required />
              <label className="field">
                <span>Début *</span>
                <input
                  type="date"
                  value={startDate}
                  onChange={(e) => setStartDate(e.target.value)}
                  required
                />
              </label>
              <label className="field">
                <span>Fin *</span>
                <input
                  type="date"
                  value={endDate}
                  onChange={(e) => setEndDate(e.target.value)}
                  required
                />
              </label>
              <label className="field" style={{ gridColumn: "1 / -1" }}>
                <span>Motif</span>
                <input
                  value={reason}
                  onChange={(e) => setReason(e.target.value)}
                  placeholder="Congé, mission…"
                />
              </label>
            </div>
            {error && <div className="form-error">{error}</div>}
            <button
              className="btn btn-primary btn-sm"
              disabled={create.isPending}
              type="submit"
            >
              <Plus size={14} />
              Créer
            </button>
          </form>
        </Card>
      )}

      <Card title="Liste">
        <label className="checkbox" style={{ marginBottom: 12 }}>
          <input
            type="checkbox"
            checked={activeOnly}
            onChange={(e) => { setActiveOnly(e.target.checked); setPage(1); }}
          />
          <span>Actives seulement</span>
        </label>
        {list.isLoading ? (
          <Spinner />
        ) : rows.length === 0 ? (
          <EmptyState message="Aucune délégation." />
        ) : (
          <table className="table">
            <thead>
              <tr>
                <th>Délégant</th>
                <th>Délégataire</th>
                <th>Période</th>
                <th>Périmètre et motif</th>
                <th>Statut</th>
                <th></th>
              </tr>
            </thead>
            <tbody>
              {rows.map((d) => (
                <tr key={d.id}>
                  <td>{d.delegator_display}</td>
                  <td>{d.delegate_display}</td>
                  <td className="small">
                    {d.start_date} → {d.end_date}
                  </td>
                  <td className="small">{d.reason || "—"}<div>Produit · {d.product_label || d.product || "Tous"}</div><div>Agence · {d.agency_name || d.agency || "Toutes les agences autorisées"}</div><div>Plafond · {d.max_amount != null ? `${d.max_amount} ${d.limit_currency ?? ""}` : "Sans plafond"}</div><div>Acte · {{ CONSULTATIVE: "Avis consultatif", DECISIONAL: "Décision" }[d.step_kind ?? ""] || "Tous"}</div></td>
                  <td>
                    <Badge
                      value={
                        d.is_currently_valid
                          ? "success"
                          : d.is_active
                            ? "warning"
                            : "info"
                      }
                      label={
                        d.status_display || (d.is_currently_valid ? "En cours" : "Inactive")
                      }
                    />
                  </td>
                  <td>
                    {canChange && d.status === "PENDING" && user?.id !== d.delegator && user?.id !== d.delegate && <button className="btn btn-ghost btn-sm" type="button" disabled={approve.isPending} onClick={() => approve.mutate(d.id)}>Approuver</button>}
                    {canChange && d.is_active && (
                      <button
                        type="button"
                        className="btn btn-ghost btn-sm"
                        disabled={revoke.isPending}
                        onClick={() => {
                          if (
                            !window.confirm(
                              `Révoquer la délégation ${d.delegator_display} → ${d.delegate_display} ?`,
                            )
                          ) {
                            return;
                          }
                          revoke.mutate(d.id);
                        }}
                      >
                        Révoquer
                      </button>
                    )}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
        <PaginationBar page={page} count={list.data?.count ?? 0} pageSize={50} onPageChange={setPage} />
      </Card>
    </div>
  );
}
