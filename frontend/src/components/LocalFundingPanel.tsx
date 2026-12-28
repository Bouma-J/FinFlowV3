import { useState, type FormEvent } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "@/api/client";
import { apiErrorMessage } from "@/utils/apiError";
import { PagedChoice } from "./PagedChoice";
import { formatMoney } from "./ui";

type Loan = { id:string; application:string; application_reference:string; currency:string; principal:string; disbursed_at:string };
type Funding = { state:"PENDING"|"RECONCILED"; requires_terms_document?:boolean; value_date?:string; net_received?:string; fees_charged?:string; source?:"BANK"|"CASH"; ledger_reference?:string; cash_reference?:string };

export function LocalFundingPanel({loan,canPost,close}:{loan:Loan;canPost:boolean;close:()=>void}) {
  const qc = useQueryClient();
  const [movement,setMovement] = useState("");
  const [ledger,setLedger] = useState("");
  const [terms,setTerms] = useState("");
  const endpoint = "/loans/" + loan.id + "/local-funding/";
  const documents = "/documents/?object_id=" + loan.application + "&verification_status=VERIFIED";
  const summary = useQuery({queryKey:["local-funding",loan.id],queryFn:async () => (await api.get<Funding>(endpoint)).data});
  const reconcile = useMutation({mutationFn:(values:Record<string,FormDataEntryValue>) => api.post(endpoint, {
      ...values, ledger_document:ledger,payment_document:movement,...(terms?{terms_document:terms}:{})
    }),onSuccess:() => {
      qc.invalidateQueries({queryKey:["local-funding",loan.id]});qc.invalidateQueries({queryKey:["loans"]});
      qc.invalidateQueries({queryKey:["dashboard"]});
    }});
  function submit(event:FormEvent<HTMLFormElement>) {
    event.preventDefault();
    reconcile.mutate(Object.fromEntries(new FormData(event.currentTarget)));
  }
  return <section className="card stack"><h3>Versement initial local · {loan.application_reference}</h3>
    {summary.isError && <p role="alert">{apiErrorMessage(summary.error,"État du rapprochement indisponible.")}</p>}
    {summary.data?.state === "RECONCILED" && <p>Rapproché au {summary.data.value_date}. Net versé {formatMoney(summary.data.net_received ?? null,loan.currency)}.
      Frais constatés {formatMoney(summary.data.fees_charged ?? null,loan.currency)}.</p>}
    {summary.data?.ledger_reference && <p>{summary.data.source === "CASH" ? "Caisse" : "Banque"} · {summary.data.cash_reference}
      <br />Grand livre · {summary.data.ledger_reference}</p>}
    {summary.data?.state === "PENDING" && <><p>Mise en place enregistrée · rapprochement du versement en attente.</p>
      {canPost && <form className="stack" onSubmit={submit}><div className="form-grid two-col">
        <label>Source du versement<select name="cash_source" required defaultValue=""><option value="">Choisir</option>
          <option value="BANK">Banque</option><option value="CASH">Caisse</option></select></label>
        <label>Référence du mouvement de caisse ou de banque<input name="cash_reference" required maxLength={100} /></label>
        <label>Référence de l’écriture au grand livre<input name="ledger_reference" required maxLength={100} /></label>
        <label>Date de valeur constatée<input type="date" name="value_date" required /></label>
        <label>Devise du mouvement<input name="currency" required minLength={3} maxLength={3} /></label>
        <label>Capital brut comptabilisé<input type="number" name="principal" min="0.01" step="0.01" required /></label>
        <label>Net reçu par le client<input type="number" name="net_received" min="0" step="0.01" required /></label>
        <label>Frais prélevés, taxes comprises<input type="number" name="fees_charged" min="0" step="0.01" required /></label>
      </div><PagedChoice endpoint={documents} label="Justificatif vérifié du versement" value={movement} onChange={setMovement} required />
        <PagedChoice endpoint={documents} label="Justificatif vérifié du grand livre" value={ledger} onChange={setLedger} required />
        {summary.data.requires_terms_document && <PagedChoice endpoint={documents + "&category__code=OFFRE_CREDIT"} label="Conditions signées et vérifiées indiquant le net et les frais historiques" value={terms} onChange={setTerms} required />}
        {reconcile.isError && <p role="alert">{apiErrorMessage(reconcile.error,"Le rapprochement a échoué.")}</p>}
        <button className="btn btn-primary" disabled={reconcile.isPending}>Confirmer le rapprochement sur justificatifs</button>
      </form>}</>}
    <button type="button" className="btn btn-ghost" onClick={close}>Fermer</button>
  </section>;
}
