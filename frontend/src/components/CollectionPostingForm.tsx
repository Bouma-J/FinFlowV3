import { useMutation, useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { api } from "@/api/client";
import { useAuth } from "@/auth/AuthContext";
import { hasPerm } from "@/auth/permissions";
import { apiErrorMessage } from "@/utils/apiError";

type Props = {
  endpoint: string;
  kind: "LOSS" | "RECOVERY" | "RESTRUCTURE";
  currency: string;
  amount: string;
  onChanged: () => void;
};

export function CollectionPostingForm({ endpoint, kind, currency, amount, onChanged }: Props) {
  const { user, activeTenant } = useAuth();
  const allowed = hasPerm(user, "collections.reconcile_financialposting") && hasPerm(user, "documents.view_document");
  const [open, setOpen] = useState(false);
  const [page, setPage] = useState(1);
  const [documentId, setDocumentId] = useState("");
  const label = kind === "RECOVERY" ? "Rapprocher une récupération de capital" : "Rapprocher l’exécution";
  const docs = useQuery({
    queryKey: ["collection-posting-documents", activeTenant, user?.id, endpoint, page],
    enabled: allowed && open,
    queryFn: async () => (await api.get<{ results: { id: string; name: string; version: number }[]; next: string | null }>(
      endpoint + "/posting-evidence/", { params: { page } },
    )).data,
  });
  const save = useMutation({
    mutationFn: (values: FormData) => api.post(endpoint + (kind === "RECOVERY" ? "/recover/" : "/confirm/"), {
      source: values.get("source"), reference: values.get("reference"), value_date: values.get("day"),
      currency, amount: kind === "RECOVERY" ? values.get("amount") : amount, evidence: documentId,
      terms_matched: values.get("terms_matched") === "on",
    }),
    onSuccess: () => { setOpen(false); setDocumentId(""); onChanged(); },
  });
  if (!allowed) return null;
  if (!open) return <button type="button" className="btn btn-ghost btn-sm" onClick={() => setOpen(true)}>{label}</button>;
  return <form className="form-grid" onSubmit={(event) => {
    event.preventDefault();
    save.mutate(new FormData(event.currentTarget));
  }}>
    <label className="field">Source<select name="source"><option value="LEDGER">Grand livre</option><option value="CBS">CBS</option></select></label>
    <label className="field">Référence de l’écriture<input name="reference" required maxLength={100} /></label>
    <label className="field">Date de valeur<input type="date" name="day" required /></label>
    <label className="field">Capital ({currency})<input type="number" name="amount" defaultValue={kind === "RECOVERY" ? "" : amount}
      readOnly={kind !== "RECOVERY"} min="0.01" step="0.01" required /></label>
    <label className="field">Justificatif du mouvement vérifié<select value={documentId} onChange={e => setDocumentId(e.target.value)} required>
      <option value="">Choisir une pièce du dossier</option>
      {docs.data?.results.map(d => <option key={d.id} value={d.id}>{d.name} · v{d.version}</option>)}
    </select></label>
    {docs.isError && <p role="alert">{apiErrorMessage(docs.error, "Lecture des justificatifs impossible.")}</p>}
    {(page > 1 || docs.data?.next) && <div>
      <button type="button" disabled={page === 1} onClick={() => {setDocumentId(""); setPage(page - 1);}}>Précédent</button>
      <button type="button" disabled={!docs.data?.next} onClick={() => {setDocumentId(""); setPage(page + 1);}}>Suivant</button>
    </div>}
    {kind === "RESTRUCTURE" && <label><input type="checkbox" name="terms_matched" required /> J’ai rapproché le capital, le taux, la durée et chaque échéance avec l’avenant exécuté.</label>}
    {save.isError && <p role="alert">{apiErrorMessage(save.error, "Écriture non rapprochée.")}</p>}
    <div><button type="submit" className="btn btn-primary" disabled={!documentId || save.isPending}>{label}</button>
      <button type="button" className="btn btn-ghost" onClick={() => setOpen(false)}>Fermer</button></div>
  </form>;
}
