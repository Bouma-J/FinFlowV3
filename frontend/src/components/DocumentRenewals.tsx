import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "@/api/client";
import type { Paginated } from "@/api/types";
import { useAuth } from "@/auth/AuthContext";
import { formatDate, PaginationBar } from "./ui";
import { apiErrorMessage } from "@/utils/apiError";

type Renewal = {
  id: string; name: string; due_date: string; mandatory: boolean; can_claim: boolean;
  owner: string | null; owner_name: string; acknowledged_at: string | null; completed_at: string | null;
};
type Proof = { id: string; name: string; version: number; expiry_date: string };

function RenewalAction({ row }: { row: Renewal }) {
  const [choose, setChoose] = useState(false);
  const [replacement, setReplacement] = useState("");
  const { user, activeTenant } = useAuth();
  const qc = useQueryClient();
  const base = `/documents/renewals/${row.id}`;
  const proofs = useQuery({ queryKey: ["renewal-proofs", activeTenant, row.id], enabled: choose,
    queryFn: async () => (await api.get<Proof[]>(base + "/candidates/")).data });
  const save = useMutation({
    mutationFn: (proof?: string) => api.post(base + "/handle/", proof ? { replacement: proof } : {}),
    onSuccess: () => { setChoose(false); qc.invalidateQueries({ queryKey: ["document-renewals"] }); },
  });
  if (row.completed_at) return null;
  return <div>
    {row.can_claim &&
      <button type="button" className="btn btn-ghost btn-sm" disabled={save.isPending} onClick={() => save.mutate(undefined)}>Prendre en charge</button>}
    {row.owner === user?.id && <button type="button" className="btn btn-ghost btn-sm" onClick={() => setChoose(!choose)}>Associer la pièce renouvelée</button>}
    {choose && (proofs.isLoading ? "Chargement…" : proofs.isError ? "Lecture des pièces impossible." : proofs.data?.length ?
      <label>Pièce vérifiée
        <select aria-label="Pièce vérifiée" value={replacement} onChange={e => setReplacement(e.target.value)}>
          <option value="">Choisir</option>
          {proofs.data.map(p => <option key={p.id} value={p.id}>{p.name} · v{p.version} · {formatDate(p.expiry_date)}</option>)}
        </select>
        <button type="button" className="btn btn-primary btn-sm" disabled={!replacement || save.isPending} onClick={() => save.mutate(replacement)}>Clôturer</button>
      </label> : <p>Déposez et faites vérifier une pièce valide du même dossier.</p>)}
    {save.isError && <p role="alert">{apiErrorMessage(save.error, "Mise à jour impossible.")}</p>}
  </div>;
}

export function DocumentRenewals({ canAct }: { canAct: boolean }) {
  const [open, setOpen] = useState(false);
  const [mine, setMine] = useState(false);
  const [completed, setCompleted] = useState(false);
  const [page, setPage] = useState(1);
  const { activeTenant } = useAuth();
  const rows = useQuery({ queryKey: ["document-renewals", activeTenant, mine, completed, page], enabled: open,
    queryFn: async () => (await api.get<Paginated<Renewal>>("/documents/renewals/", {
      params: { page, page_size: 25, mine: mine ? 1 : undefined, status: completed ? "completed" : "open" },
    })).data });
  return <details onToggle={e => setOpen(e.currentTarget.open)}>
    <summary>Pièces à renouveler</summary>
    {open && <>
      <label><input type="checkbox" checked={mine} onChange={e => { setMine(e.target.checked); setPage(1); }} />À ma charge</label>
      <label><input type="checkbox" checked={completed} onChange={e => { setCompleted(e.target.checked); setPage(1); }} />Afficher les renouvellements clôturés</label>
      {rows.isLoading ? <p>Chargement…</p> : rows.isError ? <p role="alert">Lecture des renouvellements impossible.</p> :
        rows.data?.results.length ? <table className="table"><thead><tr><th>Pièce</th><th>Échéance</th><th>Responsable</th><th>Suivi</th></tr></thead>
          <tbody>{rows.data.results.map(row => <tr key={row.id}><td>{row.name}{row.mandatory && <small> · Obligatoire</small>}</td>
            <td>{formatDate(row.due_date)}</td><td>{row.owner_name || "À attribuer"}</td>
            <td>{row.completed_at ? "Clôturé" : row.acknowledged_at ? "Pris en charge" : "À traiter"}
              {canAct && <RenewalAction row={row} />}</td></tr>)}</tbody></table> : <p>Aucune pièce pour cette sélection.</p>}
      <PaginationBar page={page} pageSize={25} count={rows.data?.count ?? 0} onPageChange={setPage} />
    </>}
  </details>;
}
