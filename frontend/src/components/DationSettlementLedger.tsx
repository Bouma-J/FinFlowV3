import { useMutation, useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { api } from "@/api/client";
import type { DationRequest, Paginated } from "@/api/types";
import { useAuth } from "@/auth/AuthContext";
import { hasPerm } from "@/auth/permissions";
import { apiErrorMessage } from "@/utils/apiError";
import { Card } from "./ui";
import { PagedChoice } from "./PagedChoice";

const kinds = { OPENING: "Solde historique du prêt à la décision", TRANSFER: "Transfert du bien et entrée en comptabilité", DISCHARGE: "Extinction comptabilisée de la dette", SALE: "Cession encaissée", CLAIM: "Imputation sur la dette", REFUND: "Restitution au client", RETAIN: "Attribution à l’établissement" };
type Row = { id: string; asset_label: string; kind: keyof typeof kinds; amount: string; currency: string; value_date: string;
  evidence: string; basis: string; evidence_version: number; basis_version: number;
  submitted_by: string; status: "PENDING" | "VERIFIED" | "REJECTED"; reference: string; counterparty: string; justification: string; review_note: string };
type Balance = { transferred: boolean; book_value: string | null; discharged: string; asset: string; label: string; currency: string; valuation: string | null; price: string | null; costs: string | null;
  net: string | null; applied: string; refunded: string; retained: string; reserved: string; available: string | null };
const amount = (value: string | null, currency: string) => value === null ? "—" : `${Number(value).toLocaleString("fr-FR", { minimumFractionDigits: 0, maximumFractionDigits: 2 })} ${currency}`;

export function ReadProof({ id, label }: { id: string; label: string }) {
  const get = useMutation({ mutationFn: async () => (await api.get<{ url: string }>(`/documents/${id}/download/`)).data });
  if (get.data) return <a href={get.data.url} target="_blank" rel="noreferrer">{label}</a>;
  return <span><button type="button" onClick={() => get.mutate()} disabled={get.isPending}>{label}</button>
    {get.isError && <span role="alert">{apiErrorMessage(get.error, "Pièce indisponible.")}</span>}</span>;
}

function ProofPicker({ label, request, asset, value, select }: {
  label: string; request: DationRequest; asset: string; value: string; select: (id: string) => void;
}) {
  const [location, setLocation] = useState("dation");
  const target = location === "dation" ? request.id : location === "asset" ? asset : request.application;
  return <fieldset><legend>{label}</legend><label className="field"><span>Rattachement de la pièce</span>
    <select value={location} onChange={event => { setLocation(event.target.value); select(""); }}>
      <option value="dation">Dation</option><option value="asset">Bien concerné</option>
      {request.application && <option value="application">Dossier de crédit</option>}</select></label>
    {target && <PagedChoice key={target} label={label} endpoint={`/documents/?object_id=${target}&verification_status=VERIFIED`}
      value={value} onChange={select} required />}</fieldset>;
}

export function DationSettlementLedger({ request }: { request: DationRequest }) {
  const { user } = useAuth();
  const endpoint = `/dation-requests/${request.id}/settlements/`;
  const [page, setPage] = useState(1);
  const [asset, setAsset] = useState("");
  const [kind, setKind] = useState<keyof typeof kinds>((request.cbs_raw?.loan_claim ? "TRANSFER" : "OPENING"));
  const [price, setPrice] = useState("");
  const [costs, setCosts] = useState("0");
  const [day, setDay] = useState("");
  const [reference, setReference] = useState("");
  const [counterparty, setCounterparty] = useState("");
  const [reason, setReason] = useState("");
  const [evidence, setEvidence] = useState("");
  const [basis, setBasis] = useState("");
  const [notes, setNotes] = useState<Record<string, string>>({});
  const query = useQuery({ queryKey: ["dation-settlements", request.id, page],
    queryFn: async () => (await api.get<Paginated<Row> & { balances: Balance[] }>(endpoint, { params: { page } })).data });
  const add = useMutation({
    mutationFn: () => api.post(endpoint, { asset, kind, amount: price, costs: kind === "SALE" ? costs : "0", value_date: day,
      currency: request.cbs_currency, reference, counterparty: kind === "REFUND" ? request.client_display : counterparty,
      beneficiary_client: kind === "REFUND" ? request.client : null, justification: reason, evidence, basis }),
    onSuccess: () => { setReference(""); setPrice(""); setCosts("0"); setEvidence(""); setBasis(""); setReason(""); setPage(1); query.refetch(); },
  });
  const decide = useMutation({
    mutationFn: ({ id, approve }: { id: string; approve: boolean }) => api.post(`${endpoint}${id}/review/`, { approve, note: notes[id] }),
    onSuccess: () => query.refetch(),
  });
  const canReadProof = hasPerm(user, "documents.view_document");
  return <Card title="Transfert, extinction de la dette et cession">
    <p>La décision de dation fixe une valorisation. Enregistrez l’acte de transfert et l’écriture d’entrée du bien, puis l’extinction effectivement comptabilisée sur le prêt.</p>
    {query.isError && <p role="alert">{apiErrorMessage(query.error, "Registre indisponible.")}</p>}
    {query.data?.balances.map(b => <details key={b.asset}><summary>{b.label} · Valeur à l’acquisition {amount(b.valuation, b.currency)}</summary>
      <p>{b.transferred ? "Transfert et entrée visés" : "Transfert à justifier"} · Entrée comptable {amount(b.book_value, b.currency)} · Dette éteinte sur pièce {amount(b.discharged, b.currency)}</p>
      <p>Prix encaissé {amount(b.price, b.currency)} · Frais de cession {amount(b.costs, b.currency)} · Produit net {amount(b.net, b.currency)}</p>
      <p>Imputé {amount(b.applied, b.currency)} · Restitué {amount(b.refunded, b.currency)} · Attribué à l’établissement {amount(b.retained, b.currency)}</p>
      <p>Réservé pour visa {amount(b.reserved, b.currency)} · Disponible à répartir {amount(b.available, b.currency)}</p>
    </details>)}
    {query.data?.results.map(r => <details key={r.id}><summary>{r.value_date} · {kinds[r.kind]} · {amount(r.amount, r.currency)} ·
      {{ PENDING: " À viser", VERIFIED: " Rapproché", REJECTED: " Rejeté" }[r.status]}</summary>
      {canReadProof && <p><ReadProof id={r.basis} label={`Acte · version ${r.basis_version}`} /> · <ReadProof id={r.evidence} label={`Justificatif · version ${r.evidence_version}`} /></p>}
      <p>{r.asset_label} · {r.reference} · {r.counterparty}</p><p>{r.justification}</p>{r.review_note && <p>Motif du visa · {r.review_note}</p>}
      {r.status === "PENDING" && r.submitted_by !== user?.id && canReadProof && hasPerm(user, "guarantees.verify_dationsettlement") &&
        <div><label className="field"><span>Motif du visa</span><textarea maxLength={2000} value={notes[r.id] ?? ""}
          onChange={event => setNotes({ ...notes, [r.id]: event.target.value })} /></label>
          {[true, false].map(approve => <button type="button" key={String(approve)} className="btn btn-ghost"
            disabled={!notes[r.id]?.trim() || decide.isPending} onClick={() => decide.mutate({ id: r.id, approve })}>{approve ? "Viser" : "Rejeter"}</button>)}</div>}
    </details>)}
    {decide.isError && <p role="alert">{apiErrorMessage(decide.error, "Visa impossible.")}</p>}
    {query.data?.previous && <button type="button" onClick={() => setPage(page - 1)}>Précédent</button>}
    {query.data?.next && <button type="button" onClick={() => setPage(page + 1)}>Suivant</button>}
    {canReadProof && hasPerm(user, "guarantees.add_dationsettlement") && <details><summary>Déclarer une opération réalisée</summary>
      <form className="form-grid two-col" onSubmit={event => { event.preventDefault(); add.mutate(); }}>
        <label className="field"><span>Bien concerné</span><select required value={asset} onChange={event => { setAsset(event.target.value); setBasis(""); setEvidence(""); }}>
          <option value="">Choisir</option>{request.assets?.map(a => <option key={a.id} value={a.id}>{a.description || a.guarantee_reference || a.id}</option>)}</select></label>
        <label className="field"><span>Nature du mouvement</span><select value={kind} onChange={event => setKind(event.target.value as keyof typeof kinds)}>
          {Object.entries(kinds).map(([k, text]) => <option value={k} key={k}>{text}</option>)}</select></label>
        <label className="field"><span>{kind === "SALE" ? "Prix effectivement encaissé" : "Montant comptabilisé"} ({request.cbs_currency})</span>
          <input required type="number" min="0.01" step="0.01" value={price} onChange={event => setPrice(event.target.value)} /></label>
        {kind === "SALE" && <label className="field"><span>Frais de cession justifiés ({request.cbs_currency})</span><input required type="number" min="0" step="0.01" value={costs} onChange={event => setCosts(event.target.value)} /></label>}
        <label className="field"><span>Date de valeur</span><input required type="date" value={day} onChange={event => setDay(event.target.value)} /></label>
        <label className="field"><span>Référence du mouvement bancaire ou comptable</span><input required maxLength={100} value={reference} onChange={event => setReference(event.target.value)} /></label>
        <label className="field"><span>{kind === "SALE" ? "Acquéreur" : "Bénéficiaire effectif du mouvement"}</span><input required readOnly={kind === "REFUND"} maxLength={180} value={kind === "REFUND" ? request.client_display : counterparty} onChange={event => setCounterparty(event.target.value)} /></label>
        <label className="field"><span>Fondement et modalités de calcul</span><textarea required maxLength={2000} value={reason} onChange={event => setReason(event.target.value)} /></label>
        <ProofPicker label="Acte de transfert, convention ou fondement de l’opération" request={request} asset={asset} value={basis} select={setBasis} />
        <ProofPicker label="Justificatif bancaire ou écriture comptabilisée" request={request} asset={asset} value={evidence} select={setEvidence} />
        {add.isError && <p role="alert">{apiErrorMessage(add.error, "Déclaration impossible.")}</p>}
        <button className="btn btn-primary" disabled={add.isPending || !basis || !evidence}>Soumettre au visa</button>
      </form></details>}
  </Card>;
}
