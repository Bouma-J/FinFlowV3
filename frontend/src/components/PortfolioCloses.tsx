import { useState } from "react";
import { useMutation, useQuery } from "@tanstack/react-query";
import { api } from "@/api/client";
import { useAuth } from "@/auth/AuthContext";
import { hasPerm } from "@/auth/permissions";
import { formatMoney } from "@/components/ui";
import { apiErrorMessage } from "@/utils/apiError";

type Source = { loans: number; observed: number; principal: string; par_gt_30: string; par_gt_90: string; par_gt_180: string };
type Concentration = {label:string; principal:string; share:string | null};
type Close = {
  id: string; as_of: string; currency: string; version: number; reason: string; ledger_reference: string;
  ledger_principal: string; prepared_by: string; approved_at: string | null;
  summary: { balanced: boolean; missing: number; pending_reconciliation: number; difference: string;
    booked_loss?: string; post_loss_recovery?: string; post_loss_waived?: string; post_loss_remaining?: string;
    unconfirmed_decisions?: {LOSS:number; RESTRUCTURE:number}; sources: Record<string, Source>;
    concentrations?: {sectors:Concentration[]; largest_borrowers:Concentration[]; economic_groups:Concentration[]; unidentified_borrower_principal:string} };
  inventory?: { loan: string; dossier: string; status: string; principal: string | null; source: string; days_overdue: number | null }[];
};
type Page<T> = {results: T[]; next: string | null};
const url = "/reporting/portfolio-closes/";

export function PortfolioCloses() {
  const { user, activeTenant } = useAuth();
  const allowed = hasPerm(user, "reporting.view_portfolioclose") &&
    (user?.is_group_level ? !!activeTenant : user?.data_scope === "TENANT" || user?.is_superuser);
  const [open, setOpen] = useState(false);
  const [page, setPage] = useState(1);
  const [docPage, setDocPage] = useState(1);
  const [detail, setDetail] = useState("");
  const canCreate = hasPerm(user, "reporting.add_portfolioclose");
  const key = [activeTenant, user?.id];
  const list = useQuery({queryKey: ["portfolio-closes", ...key, page], enabled: !!allowed && open,
    queryFn: async () => (await api.get<Page<Close>>(url, {params: {page}})).data});
  const docs = useQuery({queryKey: ["close-documents", ...key, docPage], enabled: !!allowed && open && canCreate,
    queryFn: async () => (await api.get<Page<{id: string; name: string}>>(url+"evidence/", {params: {page:docPage}})).data});
  const snapshot = useQuery({queryKey: ["portfolio-close", ...key, detail], enabled: !!allowed && open && !!detail,
    queryFn: async () => (await api.get<Close>(url+detail+"/")).data});
  const submit = useMutation({
    mutationFn: async (data: FormData) => api.post(url, Object.fromEntries(data.entries())),
    onSuccess: async () => { await list.refetch(); },
  });
  const approve = useMutation({
    mutationFn: (id: string) => api.post(url+id+"/approve/"),
    onSuccess: async () => { await list.refetch(); if (detail) await snapshot.refetch(); },
  });
  if (!allowed) return null;
  return <details className="card" open={open} onToggle={e => setOpen(e.currentTarget.open)}>
    <summary className="card-header">Arrêtés du capital brut par devise</summary>
    {open && <div className="card-body stack">
      {canCreate && <form className="form-grid" onSubmit={e => {e.preventDefault(); submit.mutate(new FormData(e.currentTarget));}}>
        <label className="field">Date d’arrêté<input required name="as_of" type="date" /></label>
        <label className="field">Devise<input required name="currency" pattern="[A-Z]{3}" maxLength={3} /></label>
        <label className="field">Version précédente (0 pour le premier arrêté)<input required name="previous_version" type="number" min="0" step="1" defaultValue="0"/></label>
        <label className="field">Capital brut selon le grand livre<input required name="ledger_principal" type="number" min="0" step="0.01" /></label>
        <label className="field">Référence de la balance<input required name="ledger_reference" maxLength={100} /></label>
        <label className="field">Motif de préparation ou de révision<input required name="reason" maxLength={255} /></label>
        <label className="field">Balance vérifiée en GED<select name="evidence" required key={docPage}>
          <option value="">Choisir une pièce de filiale</option>{docs.data?.results.map(d=><option key={d.id} value={d.id}>{d.name}</option>)}
        </select></label>
        {(docPage>1 || docs.data?.next) && <div><button type="button" disabled={docPage===1} onClick={()=>setDocPage(docPage-1)}>Pièces précédentes</button>
          <button type="button" disabled={!docs.data?.next} onClick={()=>setDocPage(docPage+1)}>Pièces suivantes</button></div>}
        <button className="btn btn-primary" disabled={submit.isPending}>Préparer l’arrêté</button>
      </form>}
      {[list, submit, approve, docs, snapshot].filter(item=>item.isError).map((item, i) =>
        <p key={i} role="alert">{apiErrorMessage(item.error, "L’opération sur l’arrêté a échoué.")}</p>)}
      {list.data?.results.map(c=><article key={c.id}>
        <strong>{c.as_of} · {c.currency} · version {c.version}</strong> · {c.approved_at ? "Visé" : "Préparé"}
        <p>Balance {c.ledger_reference} · {formatMoney(c.ledger_principal,c.currency)} · écart observé {formatMoney(c.summary.difference,c.currency)}
          {" · "}{c.summary.missing} situation(s) absente(s) · {c.summary.pending_reconciliation} mise(s) en place à rapprocher</p>
        {c.summary.booked_loss!=null && <p>Capital radié cumulé {formatMoney(c.summary.booked_loss,c.currency)} · capital récupéré après radiation {formatMoney(c.summary.post_loss_recovery ?? "0",c.currency)}</p>}
        {c.summary.post_loss_waived!=null && <p>Remises juridiques de capital {formatMoney(c.summary.post_loss_waived,c.currency)}
          {" · "}capital restant dû après radiation {formatMoney(c.summary.post_loss_remaining ?? null,c.currency)}</p>}
        {c.summary.unconfirmed_decisions && <p>Autorisations à justifier · {c.summary.unconfirmed_decisions.LOSS} radiation(s) et {c.summary.unconfirmed_decisions.RESTRUCTURE} restructuration(s)</p>}
        {Object.entries(c.summary.sources).map(([source, v])=><p key={source}>
          {source} · {v.observed}/{v.loans} prêt(s) observé(s) · capital {formatMoney(v.principal,c.currency)}
          {" · "}à plus de 30 / 90 / 180 jours : {[v.par_gt_30,v.par_gt_90,v.par_gt_180].map(n=>formatMoney(n,c.currency)).join(" / ")}
        </p>)}
        {c.summary.concentrations && <details><summary>Concentration du capital observé</summary>
          {([["Secteurs à l’accord",c.summary.concentrations.sectors], ["Dix principaux emprunteurs",c.summary.concentrations.largest_borrowers],
              ["Groupes économiques déclarés à l’arrêté",c.summary.concentrations.economic_groups]] as const).map(([label,items]) =>
            items.length>0 && <div key={label}><h4>{label}</h4><ul>{items.map((r,i)=>
              <li key={i}>{r.label === "NON_RENSEIGNE" ? "Secteur non renseigné" : r.label} · {formatMoney(r.principal,c.currency)} · {r.share ?? "—"} %</li>)}</ul></div>)}
          <p>Un emprunteur peut figurer dans plusieurs groupes. Capital sans emprunteur identifié · {formatMoney(c.summary.concentrations.unidentified_borrower_principal,c.currency)}.</p>
        </details>}
        <button type="button" className="btn btn-ghost" onClick={()=>setDetail(detail===c.id ? "" : c.id)}>Inventaire par prêt</button>
        {hasPerm(user,"reporting.approve_portfolioclose") && c.prepared_by!==user?.id && !c.approved_at && c.summary.balanced &&
          <button type="button" className="btn btn-primary" disabled={approve.isPending} onClick={()=>approve.mutate(c.id)}>Viser cette version</button>}
        {detail===c.id && snapshot.data?.inventory && <div className="table-scroll"><table className="table"><thead>
          <tr><th>Dossier</th><th>Statut</th><th>Source</th><th>Capital observé</th><th>Retard en jours</th></tr>
        </thead><tbody>{snapshot.data.inventory.map(r=><tr key={r.loan}><td>{r.dossier}</td><td>{r.status}</td><td>{r.source}</td>
          <td>{r.principal == null ? "Inconnu" : formatMoney(r.principal,c.currency)}</td><td>{r.days_overdue ?? "Inconnu"}</td></tr>)}</tbody></table></div>}
      </article>)}
      {(page>1 || list.data?.next) && <div><button disabled={page===1} onClick={()=>setPage(page-1)}>Précédent</button>
        <button disabled={!list.data?.next} onClick={()=>setPage(page+1)}>Suivant</button></div>}
    </div>}
  </details>;
}
