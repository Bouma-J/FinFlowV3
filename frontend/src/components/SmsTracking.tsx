import { useState } from "react";
import { useMutation, useQuery } from "@tanstack/react-query";
import { api } from "@/api/client";
import { apiErrorMessage } from "@/utils/apiError";
import { useAuth } from "@/auth/AuthContext";

const states: Record<string,string> = {PENDING:"Bordereau préparé", HANDOFF:"Retirer le bordereau", ACCEPTED:"Accepté par le prestataire",
  DELIVERED:"Remis au destinataire", REJECTED:"Rejet définitif confirmé", AMBIGUOUS:"Remise incertaine",
  RETRY:"Reprendre après rejet confirmé", CANCEL:"Annuler avant remise"};
const transitions:Record<string,string[]> = {PENDING:["HANDOFF","CANCEL"], HANDOFF:["ACCEPTED","DELIVERED","REJECTED","AMBIGUOUS"],
  ACCEPTED:["DELIVERED","REJECTED","AMBIGUOUS"], AMBIGUOUS:["ACCEPTED","DELIVERED","REJECTED"], REJECTED:["RETRY"]};
type Dispatch = {dispatch_id:string;label:string;status:string;provider:string;day:string;provider_id:string;
  events: {state:string; reference:string; occurred_at:string}[]};
type List = {results:Dispatch[];next:string|null;phone:string;choice:{granted:boolean;reference:string}|null};

export function SmsTracking({id,enabled,operate}:{id:string;enabled:boolean;operate:boolean}) {
  const {user,activeTenant} = useAuth();
  const [open,setOpen]=useState(false);
  const [page,setPage]=useState(1);
  const [notice,setNotice]=useState("");
  const [payload,setPayload]=useState<{dispatch_id:string;phone:string;message:string;provider:string}|null>(null);
  const list=useQuery({queryKey:["sms-tracking",id,activeTenant,user?.id,page],enabled:open,
    queryFn:async()=>(await api.get<List>(`/collection-cases/${id}/sms-tracking/`,{params:{page}})).data});
  const send=useMutation({mutationFn:async({path,data}:{path:string;data:Record<string,unknown>})=>
      (await api.post(`/collection-cases/${id}/${path}/`,data)).data,
    onSuccess:async result=>{setPayload(result.payload ?? null);setNotice("Enregistré.");await list.refetch();},
    onError:e=>setNotice(apiErrorMessage(e,"Enregistrement impossible."))});
  function save(form:HTMLFormElement,path:string) {
    const data:Record<string,unknown>=Object.fromEntries(new FormData(form).entries());
    if(data.occurred_at) data.occurred_at=new Date(String(data.occurred_at)).toISOString();
    else delete data.occurred_at;
    if(!data.provider_id) delete data.provider_id;
    if("granted" in data) data.granted=data.granted==="true";
    send.mutate({path,data});
  }
  function download() {
    if(!payload) return;
    const url=URL.createObjectURL(new Blob([JSON.stringify(payload,null,2)],{type:"application/json"}));
    const anchor=document.createElement("a"); anchor.href=url;anchor.download=`bordereau-${payload.dispatch_id}.json`;anchor.click();
    setPayload(null);
    setTimeout(()=>URL.revokeObjectURL(url),1000);
  }
  return <details className="card" onToggle={e=>setOpen(e.currentTarget.open)}><summary className="card-header">Suivi des remises SMS</summary>
    {open && <div className="card-body stack">
      {list.isError && <p role="alert">{apiErrorMessage(list.error,"Suivi indisponible.")}</p>}
      {notice && <p role="status">{notice}</p>}
      {payload && <div><p>Bordereau {payload.dispatch_id} à transmettre une seule fois à {payload.provider} par le canal convenu.</p>
        <button type="button" onClick={download}>Télécharger le bordereau</button>
        <button type="button" onClick={()=>setPayload(null)}>Fermer le bordereau</button></div>}
      {list.data && <p>Numéro {list.data.phone || "à renseigner"} · {list.data.choice ? (list.data.choice.granted?"Accord enregistré":"Opposition enregistrée")+" · "+list.data.choice.reference : "Aucun choix de contact enregistré"}</p>}
      {enabled && operate && <form className="form-grid" onSubmit={e=>{e.preventDefault();save(e.currentTarget,"sms-consent");}}>
        <label className="field">Choix du client<select name="granted" defaultValue="" required><option value="">Choisir</option><option value="true">Accord pour ce numéro</option><option value="false">Opposition pour ce numéro</option></select></label>
        <label className="field">Référence de la preuve du choix<input name="reference" maxLength={160} required/></label>
        <button disabled={send.isPending}>Enregistrer le choix</button></form>}
      {list.data?.results.map(row=><article key={row.dispatch_id}><strong>{row.day} · {row.label}</strong><p>{row.provider} · {row.dispatch_id} {row.provider_id && " · "+row.provider_id}</p>
        <ul>{row.events.map(e=><li key={e.state+e.reference}>{states[e.state]} · {new Date(e.occurred_at).toLocaleString("fr-FR")} · {e.reference}</li>)}</ul>
        {operate && transitions[row.status] && <form className="form-grid" onSubmit={e=>{e.preventDefault();save(e.currentTarget,"sms-delivery");}}>
          <input type="hidden" name="dispatch" value={row.dispatch_id}/>
          <label className="field">Opération<select name="state" defaultValue="" required><option value="">Choisir</option>
            {transitions[row.status].filter(s=>enabled || !["HANDOFF","RETRY"].includes(s)).map(s=><option key={s} value={s}>{states[s]}</option>)}</select></label>
          <label className="field">Preuve de remise, d’accusé ou de reprise<input name="reference" maxLength={160} required/></label>
          <label className="field">Identifiant du message chez le prestataire<input name="provider_id" defaultValue={row.provider_id} maxLength={120}/></label>
          <label className="field">Horodatage de l’accusé externe<input name="occurred_at" type="datetime-local" step="1"/></label>
          <button disabled={send.isPending}>Enregistrer l’opération</button>
        </form>}</article>)}
      {list.data?.results.length===0 && <p>Aucun bordereau pour ce dossier.</p>}
      {(page>1 || list.data?.next) && <div><button disabled={page===1} onClick={()=>setPage(page-1)}>Précédent</button><button disabled={!list.data?.next} onClick={()=>setPage(page+1)}>Suivant</button></div>}
    </div>}</details>;
}
