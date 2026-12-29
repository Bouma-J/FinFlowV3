import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { HardDrive } from "lucide-react";
import { useState } from "react";

import { api } from "@/api/client";
import { Card, ErrorState, PageHeader, Spinner } from "@/components/ui";
import { apiErrorMessage } from "@/utils/apiError";
import { ServerStorageLocation } from "./ServerStorageLocation";

type Destination = "server" | "nas";
type StorageSettings = {
  active_destination: Destination;
  destinations: { key: Destination; configured: boolean }[];
};
const labels: Record<Destination, string> = { server: "Serveur FinFlow", nas: "NAS" };
const locations: Record<Destination, string> = { server: "sur le serveur FinFlow", nas: "sur le NAS" };
const endpoint = "/attachment-storage/";
const queryKey = ["attachment-storage"];

class PublicReadError extends Error {}

async function verifyStorage(destination: Destination) {
  const { data } = await api.post<{
    destination: Destination; success: boolean; read_url: string; read_prefix: string;
  }>(endpoint + "test/", { destination });
  try {
    if (!data.success || data.destination !== destination || !data.read_url || !/^[0-9a-f]{16}$/.test(data.read_prefix)) {
      throw new Error();
    }
    const response = await fetch(data.read_url, {
      credentials: "omit", referrerPolicy: "no-referrer", cache: "no-store", signal: AbortSignal.timeout(15000),
    });
    if (response.ok) {
      const proof = await response.text();
      if (/^[0-9a-f]{64}$/.test(proof) && proof.startsWith(data.read_prefix)) return proof;
    }
  } catch {
    // Les navigateurs masquent les détails des erreurs réseau et de partage entre origines.
  }
  throw new PublicReadError("Le serveur a testé le stockage, mais ce navigateur n’a pas pu relire le fichier témoin. Vérifiez l’adresse publique de MinIO et l’accès depuis ce poste.");
}

function storageError(error: unknown, fallback: string) {
  return error instanceof PublicReadError ? error.message : apiErrorMessage(error, fallback);
}

export function AttachmentStoragePage() {
  const client = useQueryClient();
  const [choice, setChoice] = useState<Destination | null>(null);
  const settings = useQuery({
    queryKey,
    queryFn: async () => (await api.get<StorageSettings>(endpoint)).data,
  });
  const probe = useMutation({
    mutationFn: async (destination: Destination) => {
      await verifyStorage(destination);
      return destination;
    },
  });
  const save = useMutation({
    mutationFn: async (destination: Destination) => {
      const proof = await verifyStorage(destination);
      return (await api.put<StorageSettings>(endpoint, { destination, read_proof: proof })).data;
    },
    onSuccess: (data) => {
      client.setQueryData(queryKey, data);
      setChoice(null);
      probe.reset();
    },
    onError: () => {
      probe.reset();
      void client.invalidateQueries({ queryKey });
    },
  });

  const active = settings.data?.active_destination;
  const selected = choice ?? active;
  const configured = settings.data?.destinations.find(({ key }) => key === selected)?.configured;
  const busy = probe.isPending || save.isPending;
  const verified = probe.isSuccess && probe.data === selected;

  return <div className="page-shell">
    <PageHeader icon={HardDrive} title="Stockage des pièces jointes"
      subtitle="Paramètres de stockage pour toutes les filiales" />
    {settings.isLoading && <Spinner />}
    {settings.isError && <ErrorState message={apiErrorMessage(settings.error, "Impossible de lire le réglage du stockage.")}
      onRetry={() => { void settings.refetch(); }} />}
    {settings.isSuccess && active && selected && <Card title="Destination des nouveaux dépôts">
      <div className="storage-settings">
        <p>Les nouveaux dépôts sont stockés <strong>{locations[active]}</strong>.</p>
        <p className="muted">Après un changement entre serveur et NAS, les pièces déjà déposées restent accessibles à leur emplacement d’origine. Les pièces de crédit sont classées par filiale, référence de crédit et rubrique sur les deux destinations.</p>
        <label className="field">
          <span>Destination des pièces jointes</span>
          <select value={selected} disabled={busy} onChange={event => {
            setChoice(event.target.value as Destination);
            probe.reset();
            save.reset();
          }}>
            {settings.data.destinations.map(({ key, configured }) => (
              <option key={key} value={key} disabled={!configured}>
                {labels[key]}{configured ? "" : " (à configurer)"}
              </option>
            ))}
          </select>
        </label>
        {!settings.data.destinations.some(item => item.configured)
          ? <p className="notice-warning">Aucune destination MinIO n’est configurée pour cette installation. Faites préparer au moins un emplacement par l’équipe qui exploite le serveur.</p>
          : settings.data.destinations.some(({ key, configured }) => key === "nas" && !configured) &&
            <p className="notice-warning">Pour activer le NAS, faites d’abord raccorder son espace de stockage à MinIO par l’équipe qui exploite le serveur.</p>}
        <p className="muted">Le test vérifie le dépôt dans MinIO et la relecture depuis le serveur et depuis ce navigateur.</p>
        <div className="form-actions">
          <button type="button" className="btn btn-ghost" disabled={busy || !configured}
            onClick={() => { save.reset(); probe.mutate(selected); }}>
            {probe.isPending ? "Test en cours…" : "Tester le dépôt et la relecture"}
          </button>
          <button type="button" className="btn btn-primary" disabled={busy || !configured || selected === active || !verified}
            onClick={() => save.mutate(selected)}>
            {save.isPending ? "Activation en cours…" : "Activer cette destination"}
          </button>
        </div>
        {verified && <p className="form-success" role="status">Dépôt et relecture vérifiés {locations[selected]}.</p>}
        {save.isSuccess && <p className="form-success" role="status">Destination enregistrée. Les nouveaux dépôts seront stockés {locations[save.data.active_destination]}.</p>}
        {probe.isError && <p className="form-error" role="alert">{storageError(probe.error, "Le test a échoué. Vérifiez la disponibilité du stockage puis réessayez.")}</p>}
        {save.isError && <p className="form-error" role="alert">{storageError(save.error, "Impossible de confirmer l’activation. Vérifiez la destination active puis relancez le test.")}</p>}
      </div>
    </Card>}
    <ServerStorageLocation />
  </div>;
}
