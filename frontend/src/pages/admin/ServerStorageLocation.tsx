import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useRef, useState } from "react";

import { api } from "@/api/client";
import { Card, ErrorState, Spinner } from "@/components/ui";
import { apiErrorMessage } from "@/utils/apiError";
import { createRequestId, validServerFolder } from "@/utils/serverLocation";

type Disk = { id: string; label: string; path: string; available: boolean; free_bytes: number | null };
type MoveStatus = "queued" | "running" | "succeeded" | "failed";
type LocationState = {
  available: boolean;
  current_path: string | null;
  disks: Disk[];
  job: { id: string; disk_id: string; folder: string; status: MoveStatus; message: string; updated_at: string } | null;
};
const endpoint = "/attachment-storage/server-location/";
const queryKey = ["attachment-storage", "server-location"];
const statusText: Record<MoveStatus, string> = {
  queued: "Transfert en attente", running: "Transfert en cours",
  succeeded: "Transfert terminé", failed: "Échec du transfert",
};
const spaceFormat = new Intl.NumberFormat("fr", {
  style: "unit", unit: "gigabyte", maximumFractionDigits: 1,
});

export function ServerStorageLocation() {
  const client = useQueryClient();
  const [diskId, setDiskId] = useState("");
  const [folder, setFolder] = useState("");
  const folderName = folder.normalize("NFC");
  const [confirmed, setConfirmed] = useState(false);
  const attempt = useRef<string | null>(null);
  const state = useQuery({
    queryKey,
    queryFn: async ({ signal }) => (await api.get<LocationState>(endpoint, { signal })).data,
    refetchOnMount: "always",
    refetchInterval: query => {
      const status = query.state.data?.job?.status;
      return status === "queued" || status === "running" ? 2000 : 30_000;
    },
  });
  const move = useMutation({
    mutationFn: async () => {
      attempt.current ??= createRequestId();
      return (await api.post<LocationState>(endpoint, {
        request_id: attempt.current, disk_id: diskId, folder: folderName,
      })).data;
    },
    onSuccess: async (data) => {
      await client.cancelQueries({ queryKey });
      client.setQueryData(queryKey, data);
      setConfirmed(false);
      setFolder("");
      setDiskId("");
      attempt.current = null;
    },
    onError: () => { void client.invalidateQueries({ queryKey }); },
  });
  function changeSelection() {
    setConfirmed(false);
    attempt.current = null;
    move.reset();
  }

  const data = state.data;
  const job = data?.job;
  const busy = job?.status === "queued" || job?.status === "running" || move.isPending;
  const disk = data?.disks?.find(item => item.id === diskId);
  const valid = validServerFolder(folderName);
  const target = disk && valid ? disk.path.replace(/\/$/, "") + "/" + folderName : "";
  const canRequest = !!target && disk?.available && data?.available && target !== data.current_path;
  const requestedDisk = data?.disks?.find(item => item.id === job?.disk_id);

  return <Card title="Disque et dossier du serveur">
    <div className="storage-settings">
      {state.isPending && <Spinner />}
      {state.isError && <ErrorState message={apiErrorMessage(state.error, "Impossible de lire les emplacements du serveur.")}
        onRetry={() => { void state.refetch(); }} />}
      {data?.current_path && <p>Dossier serveur actuel<br /><strong className="storage-path">{data.current_path}</strong></p>}
      {job && <div className={job.status === "failed" ? "notice-warning" : "notice-info"}
        role={job.status === "failed" ? "alert" : "status"}>
        <div>
          <strong>{statusText[job.status]}</strong>
          <p className="storage-path">{requestedDisk?.label || job.disk_id} · {job.folder}</p>
          {job.message && <p>{job.message}</p>}
          {job.updated_at && <small><time dateTime={job.updated_at}>{new Date(job.updated_at).toLocaleString("fr")}</time></small>}
        </div>
      </div>}
      {data && !data.available && <p className="notice-warning">
        {busy ? "L’inventaire des disques est indisponible pendant le suivi de la demande."
          : "La sélection du dossier est indisponible. Le service de gestion des disques doit être actif sur le serveur."}
      </p>}
      {data?.available && !data.disks.some(item => item.available) && <p className="notice-warning">
        Aucun disque autorisé n’est disponible. Faites vérifier les montages du serveur.
      </p>}
      {data?.available && !state.isError && data.disks.some(item => item.available) &&
        <form className="storage-settings" onSubmit={event => {
          event.preventDefault();
          if (confirmed && canRequest && !busy) move.mutate();
        }}>
          <label className="field">
            <span id="server-disk-label">Disque du serveur</span>
            <select aria-labelledby="server-disk-label" value={diskId} disabled={busy} onChange={event => {
              changeSelection(); setDiskId(event.target.value);
            }}>
              <option value="">Choisir un disque</option>
              {data.disks.map(item => <option key={item.id} value={item.id} disabled={!item.available}>
                {item.label} ({item.path}){item.available ? "" : " — indisponible"}
              </option>)}
            </select>
          </label>
          {disk?.free_bytes != null && <p className="muted">Espace disponible sur ce disque : {spaceFormat.format(disk.free_bytes / 1e9)}.</p>}
          <label className="field">
            <span>Dossier sur le disque</span>
            <input value={folder} maxLength={240} autoComplete="off" disabled={!disk?.available || busy}
              placeholder="Pièces de crédit/Archives 2026" aria-describedby="server-folder-help"
              onChange={event => { changeSelection(); setFolder(event.target.value); }} />
          </label>
          <p className="muted" id="server-folder-help">Indiquez un dossier vide ou à créer sous le disque choisi.</p>
          {folder && !valid && <p className="form-error">
            Saisissez de 1 à 8 noms séparés par une barre oblique. Utilisez des lettres, des chiffres, des tirets ou des soulignements.
            Les points et les espaces sont acceptés à l’intérieur du nom. Limites en UTF-8 : 64 octets par nom et 240 pour le chemin.
          </p>}
          {target && <p className="storage-path">Dossier demandé<br /><strong>{target}</strong></p>}
          {target && target === data.current_path && <p className="muted">Ce dossier est déjà utilisé.</p>}
          {canRequest && <label className="checkbox-inline">
            <input type="checkbox" checked={confirmed} disabled={busy} onChange={event => setConfirmed(event.target.checked)} />
            Je confirme le transfert de toutes les pièces stockées sur le serveur et l’interruption temporaire de leur dépôt et de leur lecture.
          </label>}
          <div className="form-actions"><button type="submit" className="btn btn-primary"
            disabled={!canRequest || !confirmed || busy}>
            {move.isPending ? "Envoi de la demande…" : "Transférer les pièces du serveur"}
          </button></div>
        </form>}
      {move.isError && <p className="form-error" role="alert">
        {apiErrorMessage(move.error, "Impossible de confirmer la demande. Vérifiez son état avant de réessayer.")}
      </p>}
    </div>
  </Card>;
}
