import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { api } from "@/api/client";
import type { Client, Paginated } from "@/api/types";
import { apiErrorMessage } from "@/utils/apiError";
import { PagedChoice } from "./PagedChoice";
import { Card } from "./ui";

const kinds = {
  SCREENING: "Filtrage", CONSENT: "Consentement BIC", REPORT: "Rapport BIC", CORRECTION: "Rectification BIC",
  MEMBER: "Membre du groupement", OWNER: "Bénéficiaire effectif",
};
const outcomes = { CONFIRMED: "Confirmé", REVIEW: "À examiner", WITHDRAWN: "Retiré ou clôturé" };
type Debt = { lender: string; reference: string; monthly_payment: string; currency: string };
type Entry = { id: string; kind: keyof typeof kinds; outcome: keyof typeof outcomes; effective_on: string;
  valid_until: string | null; person_name?: string; client_name: string; client: string; source_reference: string;
  detail: string; evidence_version: number; member_debts: Debt[] | null; solidarity_terms: string };

export function ClientControls({ client, canWrite, canReadProof, canReadCredit, refresh }: {
  client: Client; canWrite: boolean; canReadProof: boolean; canReadCredit: boolean; refresh: () => void;
}) {
  const qc = useQueryClient();
  const [page, setPage] = useState(1);
  const [kind, setKind] = useState<keyof typeof kinds>("SCREENING");
  const [person, setPerson] = useState("");
  const [application, setApplication] = useState("");
  const [evidence, setEvidence] = useState("");
  const [attachment, setAttachment] = useState<"client" | "application">("client");
  const [source, setSource] = useState("");
  const [code, setCode] = useState("");
  const [date, setDate] = useState("");
  const [expiry, setExpiry] = useState("");
  const [detail, setDetail] = useState("");
  const [solidarity, setSolidarity] = useState("");
  const [debts, setDebts] = useState<Debt[]>([]);
  const [confirmedDebts, setConfirmedDebts] = useState(false);
  const [outcome, setOutcome] = useState<keyof typeof outcomes>("CONFIRMED");
  const endpoint = `/clients/${client.id}/controls/`;
  const records = useQuery({
    queryKey: ["client-controls", client.id, page], enabled: canReadProof,
    queryFn: async () => (await api.get<Paginated<Entry>>(endpoint, { params: { page } })).data,
  });
  const needsPerson = kind === "MEMBER" || kind === "OWNER";
  const needsCredit = kind === "REPORT" || kind === "CORRECTION";
  const add = useMutation({
    mutationFn: () => api.post(endpoint, { kind, person: needsPerson ? person : null, application: needsCredit ? application : null,
      evidence, outcome, effective_on: date, valid_until: expiry || null, source_reference: source, detail,
      ...(kind === "MEMBER" ? { solidarity_terms: solidarity, member_debts: debts } : {}) }),
    onSuccess: () => {
      setEvidence(""); setSource(""); setDetail(""); setDebts([]); setConfirmedDebts(false); setSolidarity(""); setPage(1);
      qc.invalidateQueries({ queryKey: ["client-controls", client.id] }); refresh();
    },
  });
  const resolve = useMutation({ mutationFn: () => api.post(`/clients/${client.id}/resolve-reference/`), onSuccess: refresh });
  const reconcile = useMutation({
    mutationFn: () => api.post(`/clients/${client.id}/reconcile-cbs/`, { code_adherent: code.trim() }),
    onSuccess: () => { setCode(""); refresh(); },
  });
  const proofOnApplication = needsCredit && attachment === "application";
  const target = proofOnApplication ? application : client.id;
  return <Card title="Registre de vigilance et de relations">
    {client.reference_under_review && <div role="alert">Ce matricule historique est partagé entre plusieurs fiches.
      {canWrite && <button type="button" disabled={resolve.isPending} onClick={() => resolve.mutate()}>Confirmer cette identité et résoudre son matricule</button>}
      {resolve.isError && apiErrorMessage(resolve.error, "Rapprochement impossible.")}
    </div>}
    {canWrite && client.client_type !== "PROFESSIONAL" && <details><summary>Rapprocher l’identité avec le CBS</summary>
      <form className="form-grid two-col" onSubmit={event => { event.preventDefault(); reconcile.mutate(); }}>
        <label className="field"><span>Matricule CBS à vérifier</span><input required maxLength={60} value={code} onChange={event => setCode(event.target.value)} /></label>
        <button type="submit" disabled={reconcile.isPending}>Vérifier et rattacher</button>
        {reconcile.isError && <p role="alert">{apiErrorMessage(reconcile.error, "Rapprochement impossible.")}</p>}
        {reconcile.isSuccess && <p>Correspondance confirmée par le CBS.</p>}
      </form></details>}
    {records.isError && <p role="alert">{apiErrorMessage(records.error, "Registre indisponible.")}</p>}
    {canReadProof && records.data && <>
      {records.data.count === 0 && <p>Aucun contrôle enregistré.</p>}
      {records.data.results.map(row => <details key={row.id}><summary>{row.effective_on} · {kinds[row.kind]} · {outcomes[row.outcome]}
        {row.person_name && ` · ${row.client === client.id ? row.person_name : row.client_name}`}</summary>
        <p>{row.detail}</p>
        {row.kind === "MEMBER" && <><p>Solidarité · {row.solidarity_terms || "À documenter"}</p>
          {row.member_debts === null ? <p>Autres emprunts non renseignés.</p> : row.member_debts.length === 0 ? <p>Aucun autre emprunt déclaré.</p> :
            <ul>{row.member_debts.map((debt, index) => <li key={index}>{debt.lender} · {debt.reference} · {debt.monthly_payment} {debt.currency} par mois</li>)}</ul>}
        </>}<p>Référence {row.source_reference} · Pièce version {row.evidence_version}{row.valid_until && ` · Valable jusqu’au ${row.valid_until}`}</p>
      </details>)}
      {records.data.previous && <button type="button" onClick={() => setPage(page - 1)}>Précédent</button>}
      {records.data.next && <button type="button" onClick={() => setPage(page + 1)}>Suivant</button>}
    </>}
    {canWrite && canReadProof && <details><summary>Enregistrer un contrôle</summary>
      <form className="form-grid two-col" onSubmit={event => { event.preventDefault(); add.mutate(); }}>
        <label className="field"><span>Nature du contrôle</span><select value={kind} onChange={event => {
          setKind(event.target.value as keyof typeof kinds); setPerson(""); setApplication(""); setAttachment("client"); setEvidence("");
        }}>{(Object.keys(kinds) as (keyof typeof kinds)[]).filter(k =>
          (k !== "MEMBER" || client.client_type === "PROFESSIONAL") && (k !== "OWNER" || client.client_type === "CORPORATE")
          && (!["REPORT", "CORRECTION"].includes(k) || canReadCredit)).map(k => <option key={k} value={k}>{kinds[k]}</option>)}</select></label>
        <label className="field"><span>Résultat</span><select value={outcome} onChange={event => setOutcome(event.target.value as keyof typeof outcomes)}>
          {Object.entries(outcomes).map(([key, label]) => <option key={key} value={key}>{label}</option>)}</select></label>
        {needsPerson && <PagedChoice label="Personne physique" endpoint="/clients/?client_type=INDIVIDUAL&in_scope=1" value={person} onChange={setPerson} required />}
        {kind === "MEMBER" && <fieldset><legend>Solidarité et autres emprunts du membre</legend>
          <label className="field"><span>Étendue de l’engagement selon la pièce signée</span><textarea value={solidarity} required={outcome === "CONFIRMED"}
            maxLength={1600} onChange={event => setSolidarity(event.target.value)} /></label>
          {debts.map((debt, index) => <div key={index} className="form-grid two-col">
            {(["lender", "reference", "monthly_payment", "currency"] as const).map(field => <label key={field} className="field">
              <span>{{ lender: "Prêteur", reference: "Référence du prêt", monthly_payment: "Mensualité", currency: "Devise" }[field]}</span>
              <input required value={debt[field]} type={field === "monthly_payment" ? "number" : "text"} min="0" step="0.01"
                maxLength={field === "currency" ? 3 : 120} pattern={field === "currency" ? "[A-Z]{3}" : undefined}
                onChange={event => setDebts(debts.map((d, i) => i === index ? { ...d, [field]: field === "currency" ? event.target.value.toUpperCase() : event.target.value } : d))} />
            </label>)}<button type="button" onClick={() => setDebts(debts.filter((_, i) => i !== index))}>Retirer cet emprunt</button>
          </div>)}
          <button type="button" disabled={debts.length >= 100} onClick={() => setDebts([...debts, { lender: "", reference: "", monthly_payment: "", currency: "" }])}>Ajouter un emprunt</button>
          {outcome === "CONFIRMED" && <label><input type="checkbox" required checked={confirmedDebts} onChange={event => setConfirmedDebts(event.target.checked)} />
            {debts.length ? "Les emprunts déclarés ont été rapprochés avec le justificatif." : "Le justificatif confirme l’absence d’autre emprunt déclaré."}</label>}
        </fieldset>}
        {needsCredit && <PagedChoice label="Dossier concerné" endpoint={`/credit-applications/?client=${client.id}`} value={application} onChange={id => { setApplication(id); setEvidence(""); }} required />}
        <label className="field"><span>Date du constat</span><input required type="date" value={date} onChange={event => setDate(event.target.value)} /></label>
        <label className="field"><span>Valable jusqu’au</span><input type="date" min={date} value={expiry} onChange={event => setExpiry(event.target.value)} /></label>
        {needsCredit && <label className="field"><span>Emplacement de la preuve</span><select value={attachment} onChange={event => {
          setAttachment(event.target.value as "client" | "application"); setEvidence("");
        }}><option value="client">Fiche client</option><option value="application">Dossier de crédit</option></select></label>}
        {target && <PagedChoice key={target} label="Pièce GED vérifiée" endpoint={`/documents/?object_id=${target}&related_kind=${proofOnApplication ? "CREDIT" : "CLIENT"}&verification_status=VERIFIED`} value={evidence} onChange={setEvidence} required />}
        <label className="field"><span>Référence de la source</span><input required maxLength={180} value={source} onChange={event => setSource(event.target.value)} /></label>
        <label className="field"><span>Constat et suite donnée</span><textarea required maxLength={2400} value={detail} onChange={event => setDetail(event.target.value)} /></label>
        {add.isError && <p role="alert">{apiErrorMessage(add.error, "Enregistrement impossible.")}</p>}
        <button className="btn btn-primary" type="submit" disabled={add.isPending || !evidence}>Enregistrer</button>
      </form></details>}
  </Card>;
}
