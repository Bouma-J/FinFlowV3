import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { useSearchParams } from "react-router-dom";
import { api } from "@/api/client";
import { useAuth } from "@/auth/AuthContext";
import { hasPerm } from "@/auth/permissions";
import { apiErrorMessage } from "@/utils/apiError";

const labels: Record<string,string> = {FILED:"Déposée", RECEIVED:"Récépissé délivré", ANSWERED:"Réponse remise",
  APPEALED:"Recours en cours", CLOSED:"Clôturée", RECEIPT:"Récépissé", RESPONSE:"Réponse", APPEAL:"Recours", CLOSE:"Clôture"};
type Row = {id:string; subject:string; status:string; filed_at:string; policy:string|null; claimant_reference:string;
  deadlines: Record<string, {delivered:boolean;late_days:number}|null>;
  receipt_due:string|null; response_due:string|null; created_by:string; events:{kind:string; occurred_at:string; reference:string; note:string}[]};
type Policy = {id:string; reference:string; effective_from:string; approved_at:string|null; prepared_by:string;
  framework:string; receipt_days:number; credit_days:number|null; payment_days:number; response_from_receipt:boolean};
type Page<T> = {results:T[]; next:string|null};
export function ComplaintsPage() {
  const {user, activeTenant} = useAuth();
  const [params] = useSearchParams();
  const [page,setPage] = useState(1);
  const [status,setStatus] = useState("");
  const [policyPage,setPolicyPage] = useState(1);
  const [selected,setSelected] = useState("");
  const [editPolicy,setEditPolicy] = useState<Policy|null>(null);
  const [message,setMessage] = useState("");
  const cache = useQueryClient();
  const can = (p:string) => hasPerm(user, "customer_care."+p);
  const dossier=params.get("dossier") || undefined;
  const list = useQuery({queryKey:["complaints",activeTenant,user?.id,page,status,dossier],enabled:can("view_complaint"),
    queryFn:async()=>(await api.get<Page<Row>>("/complaints/",{params:{page,status,dossier}})).data});
  const policies = useQuery({queryKey:["complaint-policies",activeTenant,user?.id,policyPage],enabled:can("view_complaintpolicy"),
    queryFn:async()=>(await api.get<Page<Policy>>("/complaint-policies/",{params:{page:policyPage}})).data});
  const send = useMutation({mutationFn:({path,data}:{path:string;data:Record<string,unknown>})=>api.post(path,data),
    onSuccess:()=>{setMessage("Enregistré."); void cache.invalidateQueries({queryKey:["complaints"]}); void cache.invalidateQueries({queryKey:["complaint-policies"]});},
    onError:e=>setMessage(apiErrorMessage(e,"Enregistrement impossible."))});
  function submit(form:HTMLFormElement,path:string) {
    const data:Record<string,unknown> = Object.fromEntries(new FormData(form).entries());
    for(const key of ["filed_at","occurred_at"]) if(data[key]) data[key]=new Date(String(data[key])).toISOString();
    if(!data.application) delete data.application;
    if(!data.intake_agency) delete data.intake_agency;
    if("credit_days" in data && !data.credit_days) data.credit_days=null;
    if("framework" in data) data.response_from_receipt=data.response_from_receipt==="yes";
    setMessage(""); send.mutate({path,data},{onSuccess:()=>form.reset()});
  }
  async function download() {
    try {
      const file = await api.get<Blob>("/complaints/export/", {responseType:"blob",params:{status,dossier}});
      const url=URL.createObjectURL(file.data); const a=document.createElement("a");
      a.href=url; a.download="reclamations.csv"; a.click(); URL.revokeObjectURL(url);
    } catch(e) { setMessage(apiErrorMessage(e,"Export impossible.")); }
  }
  return <main className="page-shell stack"><h1>Réclamations clients</h1>
    {message && <p role="status">{message}</p>}
    {list.isError && <p role="alert">{apiErrorMessage(list.error,"Registre indisponible.")}</p>}
    {can("add_complaint") && <details className="card"><summary className="card-header">Enregistrer une réclamation</summary>
      <form className="card-body form-grid" onSubmit={e=>{e.preventDefault();submit(e.currentTarget,"/complaints/");}}>
        <label className="field">Référence du réclamant ou du dossier externe<input name="claimant_reference" maxLength={160} required/></label>
        <label className="field">Dossier de crédit associé (identifiant facultatif)<input name="application" defaultValue={params.get("dossier") ?? ""}/></label>
        {!!user?.agencies_detail?.length && <label className="field">Agence de dépôt pour une réclamation sans dossier<select name="intake_agency">
          <option value="">Agence habituelle</option>{user.agencies_detail.map(a=><option key={a.id} value={a.id}>{a.name}</option>)}
        </select></label>}
        <label className="field">Dépôt effectif<input type="datetime-local" name="filed_at" required/></label>
        <label className="field">Canal<select name="channel"><option value="BRANCH">Agence</option><option value="PHONE">Téléphone</option><option value="MAIL">Courrier ou courriel</option><option value="EXTERNAL">Service externe</option></select></label>
        <label className="field">Service<select name="service"><option value="CREDIT">Crédit</option><option value="PAYMENT">Paiement ou monnaie électronique</option><option value="OTHER">Autre</option></select></label>
        <label className="field">Objet<input name="subject" maxLength={255} required/></label>
        <button className="btn btn-primary" disabled={send.isPending}>Enregistrer le dépôt</button>
      </form></details>}
    {can("view_complaint") && <section className="card"><div className="card-header">
      <label>Statut <select value={status} onChange={e=>{setStatus(e.target.value);setPage(1);}}><option value="">Tous</option>
        {["FILED","RECEIVED","ANSWERED","APPEALED","CLOSED"].map(s=><option key={s} value={s}>{labels[s]}</option>)}</select></label>
      {can("export_complaint") && <button className="btn btn-ghost" onClick={download}>Exporter le registre filtré</button>}</div>
      <div className="card-body stack">{list.data?.results.map(c=><article key={c.id}>
        <strong>{c.subject}</strong> · {labels[c.status]} · {c.claimant_reference}
        <p>Dépôt le {new Date(c.filed_at).toLocaleString("fr-FR")} · {c.policy ? `Limite récépissé ${c.receipt_due} · limite réponse ${c.response_due ?? "à fixer à la remise du récépissé"}` : "Aucune politique approuvée à la date du dépôt"}</p>
        {Object.entries(c.deadlines).map(([step,d])=> d && d.late_days>0 && <p key={step}>{step==="receipt"?"Récépissé":"Réponse"} · {d.delivered?"Remis avec":"En attente depuis"} {d.late_days} jour(s) de retard</p>)}
        {!c.policy && can("respond_complaint") && <button disabled={send.isPending} onClick={()=>send.mutate({path:`/complaints/${c.id}/apply-policy/`,data:{}})}>Rattacher à la politique applicable au dépôt</button>}
        <button className="btn btn-ghost" onClick={()=>setSelected(selected===c.id?"":c.id)}>Historique et traitement</button>
        {selected===c.id && <><ul>{c.events.map(e=><li key={e.kind+e.reference}>{labels[e.kind]} · {new Date(e.occurred_at).toLocaleString("fr-FR")} · {e.reference} · {e.note}</li>)}</ul>
          <form className="form-grid" onSubmit={e=>{e.preventDefault();submit(e.currentTarget,`/complaints/${c.id}/record/`);}}>
            <label className="field">Étape<select required name="kind" defaultValue=""><option value="">Choisir</option>
              {can("add_complaint") && ["FILED","APPEALED"].includes(c.status) && !c.events.some(e=>e.kind==="RECEIPT") && <option value="RECEIPT">Récépissé remis</option>}
              {can("respond_complaint") && c.created_by!==user?.id && c.events.some(e=>e.kind==="RECEIPT") && ["RECEIVED","APPEALED"].includes(c.status) && <option value="RESPONSE">Réponse remise</option>}
              {can("add_complaint") && c.status!=="APPEALED" && <option value="APPEAL">Recours formulé</option>}
              {can("respond_complaint") && c.created_by!==user?.id && c.status==="ANSWERED" && <option value="CLOSE">Clôturer</option>}
            </select></label>
            <label className="field">Date effective<input type="datetime-local" name="occurred_at" required/></label>
            <label className="field">Preuve de remise ou référence externe<input required name="reference" maxLength={160}/></label>
            <label className="field">Suite donnée et voies de recours communiquées<textarea required name="note" maxLength={500}/></label>
            <button className="btn btn-primary" disabled={send.isPending}>Enregistrer l’étape</button>
          </form></>}
      </article>)}
      {list.data?.results.length===0 && <p>Aucune réclamation pour cette sélection.</p>}
      {(page>1 || list.data?.next) && <div><button disabled={page===1} onClick={()=>setPage(page-1)}>Précédent</button><button disabled={!list.data?.next} onClick={()=>setPage(page+1)}>Suivant</button></div>}
    </div></section>}
    {can("view_complaintpolicy") && <details className="card"><summary className="card-header">Politiques de traitement par date d’effet</summary>
      <div className="card-body stack">
        {policies.isError && <p role="alert">{apiErrorMessage(policies.error,"Politiques indisponibles.")}</p>}
        {policies.data?.results.map(p=><p key={p.id}>{p.reference} · {p.effective_from} · {p.approved_at ? "Publiée" : "En attente de visa"}
          {!p.approved_at && p.prepared_by===user?.id && can("add_complaintpolicy") && <button onClick={()=>setEditPolicy(p)}>Corriger</button>}
          {!p.approved_at && p.prepared_by!==user?.id && can("approve_complaintpolicy") && <button onClick={()=>send.mutate({path:`/complaint-policies/${p.id}/approve/`,data:{}})}>Publier</button>}</p>)}
        {(policyPage>1 || policies.data?.next) && <div><button disabled={policyPage===1} onClick={()=>setPolicyPage(policyPage-1)}>Précédent</button><button disabled={!policies.data?.next} onClick={()=>setPolicyPage(policyPage+1)}>Suivant</button></div>}
        {can("add_complaintpolicy") && <form key={editPolicy?.id ?? "new"} className="form-grid" onSubmit={e=>{e.preventDefault();submit(e.currentTarget,editPolicy ? `/complaint-policies/${editPolicy.id}/revise/` : "/complaint-policies/");}}>
          <label className="field">Référence de la procédure<input name="reference" defaultValue={editPolicy?.reference} required/></label>
          <label className="field">En vigueur à partir du<input type="date" name="effective_from" defaultValue={editPolicy?.effective_from} required/></label>
          <label className="field">Régime applicable<select name="framework" defaultValue={editPolicy?.framework}><option value="INTERNAL">Politique de la filiale</option><option value="UMOA_2027">UMOA · circulaire 005-2026/CB/CS</option></select></label>
          <label className="field">Délai du récépissé en jours calendaires<input type="number" min="0" name="receipt_days" defaultValue={editPolicy?.receipt_days} required/></label>
          <label className="field">Délai de réponse crédit en jours (vide pour un mois calendaire)<input type="number" min="0" name="credit_days" defaultValue={editPolicy?.credit_days ?? ""}/></label>
          <label className="field">Délai de réponse paiement en jours calendaires<input type="number" min="0" required name="payment_days" defaultValue={editPolicy?.payment_days}/></label>
          <label className="field">Origine du délai de réponse<select name="response_from_receipt" defaultValue={editPolicy?.response_from_receipt===false ? "no" : "yes"}><option value="yes">Remise du récépissé</option><option value="no">Dépôt initial</option></select></label>
          <button className="btn btn-primary" disabled={send.isPending}>{editPolicy?"Enregistrer les corrections":"Soumettre la politique"}</button>
          {editPolicy && <button type="button" onClick={()=>setEditPolicy(null)}>Nouvelle politique</button>}
        </form>}
      </div></details>}
  </main>;
}
