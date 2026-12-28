import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "@/api/client";
import type { CreditApplication, PricingQuote } from "@/api/types";
import { useAuth } from "@/auth/AuthContext";
import { hasPerm } from "@/auth/permissions";
import { apiErrorMessage } from "@/utils/apiError";
import { PagedChoice } from "./PagedChoice";
import { PricingQuoteSummary } from "./PricingQuoteSummary";

export function RegulatedOfferPanel({ application }: { application: CreditApplication }) {
  const { user } = useAuth();
  const qc = useQueryClient();
  const now = new Date();
  const today = new Date(now.getTime() - now.getTimezoneOffset() * 60000).toISOString().slice(0, 10);
  const [funding, setFunding] = useState(today);
  const [received, setReceived] = useState(today);
  const [doc, setDoc] = useState("");
  const base = "/credit-applications/" + application.id;
  const preview = useQuery({
    queryKey: ["regulated-offer", application.id, funding], enabled: Boolean(funding),
    queryFn: async () => (await api.get<{ quote: PricingQuote; received_on: string | null; recorded?:boolean }>(base + "/offer-quote/",
      { params: { funding_on: funding } })).data,
  });
  const offer = preview.data?.quote.regulated_offer;
  const record = useMutation({
    mutationFn: () => api.post(base + "/offer-receipt/", {
      document: doc, received_on: received, funding_on: funding, fingerprint: offer?.fingerprint,
    }),
    onSuccess: () => qc.invalidateQueries({ queryKey: ["regulated-offer", application.id] }),
  });
  const mayRecord = hasPerm(user, "credits.change_creditapplication") && hasPerm(user, "documents.view_document")
    && ["APPROVED","CONTRACT_GENERATED","DISBURSEMENT_PENDING"].includes(application.status);
  return <section className="card stack"><h3>Offre de crédit et preuve de remise</h3>
    {preview.data?.recorded ? <p>Conditions remises pour la mise en place du {offer?.as_of}.</p> :
      <label className="field">Date prévue de mise en place<input type="date" value={funding} onChange={e => setFunding(e.target.value)} /></label>}
    {preview.isError && <p role="alert">{apiErrorMessage(preview.error, "L’offre n’a pas pu être chargée.")}</p>}
    {preview.data && <PricingQuoteSummary quote={preview.data.quote} />}
    {preview.data?.received_on && <p role="status">Remise au client enregistrée le {preview.data.received_on}.</p>}
    {mayRecord && offer && !preview.data?.received_on && !preview.data?.quote.failures.length && <form className="stack"
      onSubmit={event => { event.preventDefault(); record.mutate(); }}>
      <label className="field">Date réelle de remise au client<input type="date" required value={received} max={today} onChange={e => setReceived(e.target.value)} /></label>
      <PagedChoice endpoint={"/documents/?object_id=" + application.id + "&category__code=OFFRE_CREDIT&verification_status=VERIFIED"}
        label="Offre signée ou récépissé vérifié" required value={doc} onChange={setDoc} />
      <button className="btn btn-primary" disabled={record.isPending}>Enregistrer la remise de ces conditions</button>
      {record.isError && <p role="alert">{apiErrorMessage(record.error, "La remise n’a pas pu être enregistrée.")}</p>}
    </form>}
  </section>;
}
