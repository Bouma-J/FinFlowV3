import { useState, type FormEvent } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "@/api/client";
import type { CreditApplication } from "@/api/types";
import { useAuth } from "@/auth/AuthContext";
import { hasPerm } from "@/auth/permissions";
import { apiErrorMessage } from "@/utils/apiError";

type Proof = { id: string; name: string; file_url: string | null; verification_status: string };

export function CbsSettlementPanel({ application }: { application: CreditApplication }) {
  const { user } = useAuth();
  const qc = useQueryClient();
  const [opened, setOpened] = useState(false);
  const [funded, setFunded] = useState(false);
  const [search, setSearch] = useState("");
  const [notice, setNotice] = useState("");
  const canReconcile = hasPerm(user, "credits.authorize_setup_creditapplication") && hasPerm(user, "documents.view_document");
  const proofs = useQuery({
    queryKey: ["settlement-proofs", application.id, search], enabled: opened && canReconcile,
    queryFn: async () => (await api.get<{ results: Proof[] }>("/documents/", {
      params: { object_id: application.id, search, page_size: 100 },
    })).data.results.filter(doc => doc.file_url && doc.verification_status === "VERIFIED"),
  });
  const action = useMutation({
    mutationFn: async (data: FormData) => api.post(`/credit-applications/${application.id}/reconcile-cbs/`, {
      document: data.get("document"), reference: data.get("reference"), operation_date: data.get("operation_date"),
      comment: data.get("comment"), funded,
      ...(funded ? { principal: data.get("principal"), currency: data.get("currency"),
        first_due: data.get("first_due"), maturity: data.get("maturity"), payments: data.get("payments"),
        net_received: data.get("net_received"), fees_charged: data.get("fees_charged"),
        schedule_verified: data.get("schedule_verified") === "on", bank_loan_reference: data.get("bank_loan_reference") } : {}),
    }),
    onSuccess: () => {
      setNotice("Rapprochement enregistré.");
      setOpened(false);
      qc.invalidateQueries({ queryKey: ["credit-application", application.id] });
      qc.invalidateQueries({ queryKey: ["credit-timeline", application.id] });
      qc.invalidateQueries({ queryKey: ["loans"] });
    },
  });
  const submit = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    action.mutate(new FormData(event.currentTarget));
  };
  return <section className="card stack">
    <h3>{application.status_display}</h3>
    <p>{application.settlement_detail}</p>
    {notice && <p role="status">{notice}</p>}
    {canReconcile && <button className="btn btn-ghost" type="button" onClick={() => { setFunded(false); setOpened(!opened); }}>
      {opened ? "Fermer le rapprochement" : "Rapprocher avec le mouvement bancaire"}
    </button>}
    {opened && canReconcile && <form className="stack" onSubmit={submit}>
      <label>Résultat bancaire<select name="outcome" defaultValue="" required onChange={e => setFunded(e.target.value === "FUNDED")}>
        <option value="" disabled>Choisir le résultat constaté</option>
        <option value="FUNDED">Fonds versés</option><option value="FAILED">Absence de versement confirmée</option>
      </select></label>
      {funded && <fieldset className="form-grid two-col"><legend>Conditions constatées sur le relevé bancaire</legend>
        <label>Référence du crédit ou de la demande CBS<input name="bank_loan_reference" maxLength={100}
          required /></label>
        <label>Capital versé<input name="principal" type="number" step="0.01" min="0.01" required /></label>
        <label>Devise<input name="currency" required maxLength={10} /></label>
        <label>Première échéance<input name="first_due" type="date" required /></label>
        <label>Dernière échéance<input name="maturity" type="date" required /></label>
        <label>Net versé au client<input name="net_received" type="number" step="0.01" min="0" required /></label>
        <label>Frais prélevés, taxes incluses<input name="fees_charged" type="number" step="0.01" min="0" required /></label>
        <label><input name="schedule_verified" type="checkbox" required />J’ai rapproché les dates, le capital, les intérêts et l’épargne de chaque échéance avec le justificatif.</label>
        <label>Nombre de paiements<input name="payments" type="number" min="1" step="1" required /></label>
      </fieldset>}
      <label>Référence du mouvement ou du constat bancaire<input name="reference" required maxLength={100} /></label>
      <label>Date du constat ou du versement<input type="date" name="operation_date" required /></label>
      <label>Rechercher un justificatif du dossier<input value={search} onChange={e => setSearch(e.target.value)} /></label>
      <label>Justificatif bancaire vérifié<select name="document" required defaultValue="">
        <option value="" disabled>Choisir une pièce vérifiée</option>
        {proofs.data?.map(doc => <option key={doc.id} value={doc.id}>{doc.name}</option>)}
      </select></label>
      <label>Motif du rapprochement<textarea name="comment" maxLength={2000} required /></label>
      {action.isError && <p role="alert">{apiErrorMessage(action.error, "Le rapprochement a échoué.")}</p>}
      <button className="btn btn-primary" disabled={action.isPending}>Valider le rapprochement</button>
    </form>}
  </section>;
}
