import { useState, type FormEvent } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "@/api/client";
import type { Paginated } from "@/api/types";
import { apiErrorMessage } from "@/utils/apiError";

type Loan = { id: string; application: string; application_reference: string; currency: string };
type Proof = { id: string; name: string; verification_status: string };
type Statement = { reference: string; as_of: string; currency: string; principal_balance: string; overdue_amount: string };

export function LocalLoanStatementForm({ loan, close, onSaved, canRead, canPost }: {
  loan: Loan; close: () => void; onSaved: () => void; canRead: boolean; canPost: boolean;
}) {
  const queryClient = useQueryClient();
  const [lookup, setLookup] = useState("");
  const [count, setCount] = useState(0);
  const [page, setPage] = useState(1);
  const history = useQuery({
    queryKey: ["loan-statements", loan.id, page], enabled: canRead,
    queryFn: async () => (await api.get<Paginated<Statement>>(`/loans/${loan.id}/local-statement/`, {
      params: { page, page_size: 5 },
    })).data,
  });
  const proofs = useQuery({
    queryKey: ["loan-statement-proofs", loan.application, lookup], enabled: canPost,
    queryFn: async () => (await api.get<Paginated<Proof>>("/documents/", {
      params: { object_id: loan.application, verification_status: "VERIFIED", search: lookup, page_size: 100 },
    })).data.results.filter(row => row.verification_status === "VERIFIED"),
  });
  const save = useMutation({
    mutationFn: (data: Record<string, unknown>) => api.post(`/loans/${loan.id}/local-statement/`, data),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ["loans"] });
      queryClient.invalidateQueries({ queryKey: ["loan-statements", loan.id] });
      onSaved();
    },
  });
  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const data = new FormData(event.currentTarget);
    save.mutate({
      reference: data.get("reference"), as_of: data.get("as_of"), currency: loan.currency,
      evidence: data.get("evidence"), principal_balance: data.get("principal_balance"),
      total_balance: data.get("total_balance"), overdue_amount: data.get("overdue_amount"),
      oldest_due: data.get("oldest_due") || null,
      movements: Array.from({ length: count }, (_, i) => ({
        reference: data.get(`ref-${i}`), amount: data.get(`amount-${i}`), payment_date: data.get(`date-${i}`),
      })),
    });
  }
  return <section className="card stack"><h3>Relevés de {loan.application_reference}</h3>
    {canRead && <div>
      {history.isError && <p role="alert">Les arrêtés précédents n’ont pas pu être chargés.</p>}
      {history.data?.results.map(s => <p key={s.reference}>{s.as_of} · {s.reference} · Capital restant dû {s.principal_balance} {s.currency} · Impayé {s.overdue_amount} {s.currency}</p>)}
      {history.data?.previous && <button type="button" className="btn btn-ghost" onClick={() => setPage(page - 1)}>Précédents</button>}
      {history.data?.next && <button type="button" className="btn btn-ghost" onClick={() => setPage(page + 1)}>Suivants</button>}
    </div>}
    {canPost && <form className="stack" onSubmit={submit}>
    <fieldset className="form-grid two-col"><legend>Arrêté de caisse ou de banque · {loan.currency}</legend>
      <label>Référence du relevé<input required name="reference" maxLength={100} /></label>
      <label>Date du relevé<input required name="as_of" type="date" /></label>
      <label>Rechercher une pièce vérifiée<input value={lookup} onChange={e => setLookup(e.target.value)} /></label>
      <label>Justificatif du dossier<select name="evidence" required defaultValue=""><option value="">Choisir une pièce</option>
        {proofs.data?.map(p => <option key={p.id} value={p.id}>{p.name}</option>)}</select></label>
      <label>Capital restant dû<input name="principal_balance" type="number" step="0.01" min="0" required /></label>
      <label>Solde total dû<input name="total_balance" type="number" step="0.01" min="0" required /></label>
      <label>Montant en retard<input name="overdue_amount" type="number" step="0.01" min="0" required /></label>
      <label>Première échéance impayée<input name="oldest_due" type="date" /></label>
    </fieldset>
    {Array.from({ length: count }, (_, i) => <fieldset key={i} className="form-grid"><legend>Versement {i + 1}</legend>
      <label>Référence du mouvement<input required maxLength={100} name={`ref-${i}`} /></label>
      <label>Date de paiement<input required type="date" name={`date-${i}`} /></label>
      <label>Montant à imputer<input required type="number" min="0.01" step="0.01" name={`amount-${i}`} /></label>
    </fieldset>)}
    <div className="actions">
      <button className="btn btn-ghost" type="button" onClick={() => setCount(count + 1)}>Ajouter un versement du relevé</button>
      {count > 0 && <button type="button" className="btn btn-ghost" onClick={() => setCount(count - 1)}>Retirer le dernier versement</button>}
    </div>
    {proofs.isError && <p role="alert">La liste des justificatifs n’a pas pu être chargée.</p>}
    {save.isError && <p role="alert">{apiErrorMessage(save.error, "Le rapprochement a échoué.")}</p>}
    <div className="actions"><button className="btn btn-primary" disabled={save.isPending}>Valider le rapprochement</button></div>
    </form>}
    <div><button className="btn btn-ghost" type="button" onClick={close}>Fermer</button></div>
  </section>;
}
