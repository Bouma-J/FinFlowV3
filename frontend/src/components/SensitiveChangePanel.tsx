import { useState } from "react";
import type { ReactNode } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "@/api/client";
import type { Paginated } from "@/api/types";
import { useAuth } from "@/auth/AuthContext";
import { hasPerm } from "@/auth/permissions";
import { apiErrorMessage } from "@/utils/apiError";

type Proposal = { id: string; subject: string; requested_by: string; maker_name: string;
  target: string; requested_at: string; summary: Record<string, unknown> };

function describe(value: unknown): ReactNode {
  if (typeof value === "boolean") return value ? "Oui" : "Non";
  if (Array.isArray(value)) return value.length ? <ul>{value.map((v,i) => <li key={i}>{describe(v)}</li>)}</ul> : "Aucun";
  if (value && typeof value === "object") return <dl>{Object.entries(value).map(([k,v]) =>
    <div key={k}><dt>{k.replace(/_/g," ")}</dt><dd>{describe(v)}</dd></div>)}</dl>;
  return String(value ?? "");
}

export function SensitiveChangePanel({ kind }: {kind: "ROLE" | "CONNECTOR" | "ASSIGNMENT" | "ACCESS_REVIEW"}) {
  const { user, activeTenant } = useAuth();
  const qc = useQueryClient();
  const [page, setPage] = useState(1);
  const [reasons, setReasons] = useState<Record<string, string>>({});
  const visible = hasPerm(user, "accounts.view_sensitivechange");
  const proposals = useQuery({
    queryKey: ["sensitive-changes", user?.id, activeTenant, kind, page],
    queryFn: async () => (await api.get<Paginated<Proposal>>("/sensitive-changes/", {
      params: {kind, status: "PENDING", page},
    })).data,
    enabled: visible,
  });
  const decide = useMutation({
    mutationFn: ({id, approve}: {id: string; approve: boolean}) =>
      api.post(`/sensitive-changes/${id}/decide/`, {approve, reason: reasons[id]}),
    onSuccess: () => {
      setPage(1);
      for (const key of ["sensitive-changes", "cbs-connectors", "admin-roles", "admin-role-detail",
                         "admin-users", "client-creation-options", "setup-review", "credit-configuration-context"]) {
        void qc.invalidateQueries({queryKey: [key]});
      }
    },
  });
  if (!visible) return null;
  if (proposals.isError) return <p role="alert">{apiErrorMessage(proposals.error, "Lecture des visas impossible.")}</p>;
  if (!proposals.data?.count) return null;
  return <section className="card" aria-label="Visas indépendants">
    <h3>Modifications en attente de visa ({proposals.data.count})</h3>
    {proposals.data.results.map(item => <article key={item.id} className="form-group">
      <strong>{item.subject}</strong> · {item.maker_name} · {new Date(item.requested_at).toLocaleDateString("fr-FR")}
      <dl>{Object.entries(item.summary).map(([name, value]) => <div key={name}>
        <dt>{name.replace(/_/g, " ")}</dt>
        <dd>{describe(value)}</dd>
      </div>)}</dl>
      {hasPerm(user, "accounts.approve_sensitivechange") && item.requested_by !== user?.id &&
        (kind !== "ASSIGNMENT" || item.target !== user?.id) && <>
          <label>Motif du visa <input maxLength={1000} value={reasons[item.id] ?? ""}
            onChange={e => setReasons({...reasons, [item.id]: e.target.value})}/></label>
          <button type="button" disabled={decide.isPending || !reasons[item.id]?.trim()}
            onClick={() => decide.mutate({id:item.id, approve:true})}>Approuver</button>
          <button type="button" disabled={decide.isPending || !reasons[item.id]?.trim()}
            onClick={() => decide.mutate({id:item.id, approve:false})}>Refuser</button>
        </>}
    </article>)}
    {proposals.data.previous && <button type="button" onClick={() => setPage(page-1)}>Précédent</button>}
    {proposals.data.next && <button type="button" onClick={() => setPage(page+1)}>Suivant</button>}
    {decide.isError && <p role="alert">{apiErrorMessage(decide.error, "Visa impossible.")}</p>}
  </section>;
}

export function AccessReviewPanel() {
  const {user, activeTenant} = useAuth();
  const qc = useQueryClient();
  const [reference, setReference] = useState("");
  const [date, setDate] = useState("");
  const visible = ["accounts.view_sensitivechange", "accounts.view_user", "accounts.view_tenantrole"].every(p => hasPerm(user, p));
  const last = useQuery({
    queryKey:["sensitive-changes", activeTenant, user?.id, "last-review"],
    queryFn: async () => (await api.get<Paginated<Proposal>>("/sensitive-changes/", {
      params:{kind:"ACCESS_REVIEW", status:"APPROVED", page_size:1},
    })).data.results[0] ?? null,
    enabled: visible,
  });
  const prepare = useMutation({
    mutationFn: () => api.post("/sensitive-changes/recertify/", {reference, next_review:date}),
    onSuccess: () => {
      setReference(""); setDate("");
      void qc.invalidateQueries({queryKey:["sensitive-changes"]});
    },
  });
  if (!visible) return null;
  return <details className="card"><summary>Revue périodique des habilitations</summary>
    {last.data && <p>Dernière revue visée · {String(last.data.summary.référence)} · Prochaine revue le {String(last.data.summary.prochaine_revue)}</p>}
    {hasPerm(user, "accounts.add_sensitivechange") && <form onSubmit={e => { e.preventDefault(); prepare.mutate(); }}>
      <label>Référence de la revue <input required maxLength={180} value={reference} onChange={e => setReference(e.target.value)} /></label>
      <label>Prochaine revue <input type="date" required value={date} onChange={e => setDate(e.target.value)}/></label>
      <button disabled={prepare.isPending}>Soumettre les habilitations de la filiale au visa</button>
    </form>}
    {prepare.isError && <p role="alert">{apiErrorMessage(prepare.error, "Préparation de la revue impossible.")}</p>}
    <SensitiveChangePanel kind="ACCESS_REVIEW" />
  </details>;
}
