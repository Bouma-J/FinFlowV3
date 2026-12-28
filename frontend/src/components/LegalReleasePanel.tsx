import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useState, type FormEvent } from "react";
import { api } from "@/api/client";
import type { WriteOff } from "@/api/types";
import { useAuth } from "@/auth/AuthContext";
import { hasPerm } from "@/auth/permissions";
import { apiErrorMessage } from "@/utils/apiError";
import { ReadProof } from "./DationSettlementLedger";
import { PagedChoice } from "./PagedChoice";
import { formatMoney } from "./ui";

export function LegalReleasePanel({loss, currency, frozen, onChanged}:{
  loss: WriteOff; currency: string; frozen?:boolean; onChanged:()=>void;
}) {
  const { user } = useAuth();
  const qc = useQueryClient();
  const [open, setOpen] = useState(false);
  const [evidence, setEvidence] = useState("");
  const endpoint = "/write-offs/" + loss.id;
  const canRead = hasPerm(user,"documents.view_document");
  const canSubmit = !frozen && canRead && hasPerm(user,"collections.add_writeoffrelease");
  const canReview = !frozen && canRead && hasPerm(user,"collections.authorize_writeoffrelease");
  const save = useMutation({
    mutationFn: ({path, data}:{path:string; data:Record<string,unknown>}) => api.post(endpoint+path,data),
    onSuccess: () => {
      setEvidence(""); setOpen(false); onChanged();
      qc.invalidateQueries({queryKey:["dashboard"]});
    },
  });
  function submit(event:FormEvent<HTMLFormElement>) {
    event.preventDefault();
    save.mutate({path:"/release/",data:{...Object.fromEntries(new FormData(event.currentTarget)),evidence}});
  }
  return <div className="stack">
    {loss.post_loss && <p>Après radiation · capital encaissé {formatMoney(loss.post_loss.recovered,currency)}
      {" · "}remis par acte {formatMoney(loss.post_loss.waived,currency)}
      {" · "}<strong>restant dû {formatMoney(loss.post_loss.remaining,currency)}</strong></p>}
    {loss.releases?.map(act => <div key={act.id}>
      <p><strong>Acte {act.reference}</strong> · {act.effect_on} · {formatMoney(act.amount,act.currency)}
        {" · "}{({PENDING:"À contrôler", APPROVED:"Remise constatée", REJECTED:"Constat écarté"})[act.status]}</p>
      <p>Signataire et habilitation · {act.authority}</p>
      {canRead && <ReadProof id={act.evidence} label={`Consulter l’acte · version ${act.evidence_version}`} />}
      {act.comment && <p>{act.comment}</p>}
      {act.status === "PENDING" && canReview && act.submitted_by !== user?.id && <form onSubmit={e => {
        e.preventDefault();
        const fields = new FormData(e.currentTarget);
        save.mutate({path:"/review-release/",data:{release:act.id,approve:fields.get("decision")==="approve",comment:fields.get("comment")}});
      }}>
        <label>Décision<select name="decision" required defaultValue=""><option value="">Choisir</option>
          <option value="approve">Constater la remise après examen de l’acte et du pouvoir du signataire</option><option value="reject">Écarter l’acte</option></select></label>
        <label>Motif du contrôle juridique<input name="comment" required maxLength={255} /></label>
        <button type="submit" disabled={save.isPending}>Enregistrer le visa</button>
      </form>}
    </div>)}
    {canSubmit && loss.post_loss && Number(loss.post_loss.remaining)>0 &&
      <button type="button" className="btn btn-ghost btn-sm" onClick={()=>setOpen(!open)}>{open?"Fermer":"Déclarer une remise juridique de capital"}</button>}
    {open && canSubmit && <form className="stack" onSubmit={submit}>
      <label>Référence de l’acte signé<input name="reference" maxLength={100} required /></label>
      <label>Signataire ou organe habilité et référence de sa délégation<input name="authority" maxLength={200} required /></label>
      <label>Date d’effet<input name="effect_on" type="date" required /></label>
      <label>Capital remis<input name="amount" type="number" min="0.01" step="0.01" required /></label>
      <label>Devise de l’acte<input name="currency" required maxLength={3} minLength={3} /></label>
      <PagedChoice label="Acte signé de remise vérifié dans le dossier" endpoint={endpoint+"/release-evidence/"} value={evidence} onChange={setEvidence} required />
      <button type="submit" disabled={save.isPending}>Soumettre au contrôle juridique</button>
    </form>}
    {save.isError && <p role="alert">{apiErrorMessage(save.error,"L’acte n’a pas pu être enregistré.")}</p>}
  </div>;
}
