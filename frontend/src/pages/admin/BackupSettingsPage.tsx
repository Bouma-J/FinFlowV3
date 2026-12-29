import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { DatabaseBackup } from "lucide-react";
import { useEffect, useRef, useState } from "react";

import { api } from "@/api/client";
import { Badge, Card, ErrorState, PageHeader, Spinner } from "@/components/ui";
import { apiErrorMessage } from "@/utils/apiError";
import { createRequestId, validServerFolder } from "@/utils/serverLocation";

type BackupConfig = {
  destination_id: string; folder: string; enabled: boolean; frequency: "daily" | "weekly";
  time: string; weekday: number | null; timezone: string; retention_days: number;
};
type Action = "test" | "configure" | "run";
type Status = "queued" | "running" | "failed" | "succeeded";
type BackupState = {
  available: boolean;
  destinations: { id: string; label: string; path: string; kind: "local" | "network"; available: boolean; free_bytes: number | null }[];
  config: BackupConfig | null;
  next_run_at: string | null;
  last_success_at: string | null;
  history: { id: string; status: Status; trigger: "manual" | "scheduled"; destination_id: string; folder: string;
    started_at: string | null; finished_at: string | null; message: string; archive: string | null }[];
  job: { id: string; action: Action; status: Status; message: string; updated_at: string } | null;
};
const endpoint = "/backup-settings/";
const queryKey = ["backup-settings"];
const weekdays = ["Lundi", "Mardi", "Mercredi", "Jeudi", "Vendredi", "Samedi", "Dimanche"];
const actionLabels = { test: "Test de la destination", configure: "Configuration", run: "Sauvegarde complète" };
const statusLabels = { queued: "En attente", running: "En cours", succeeded: "Succès", failed: "Échec" };
const statusTones = { queued: "muted", running: "info", succeeded: "success", failed: "danger" } as const;
const gigabytes = new Intl.NumberFormat("fr", { style: "unit", unit: "gigabyte", maximumFractionDigits: 1 });
const browserZone = Intl.DateTimeFormat().resolvedOptions().timeZone || "UTC";
const initial: BackupConfig = {
  destination_id: "", folder: "", enabled: true, frequency: "daily", time: "02:30",
  weekday: 0, timezone: browserZone, retention_days: 30,
};
const zoneOptions = [...new Set(["UTC", browserZone, ...((Intl as typeof Intl & {
  supportedValuesOf?: (key: "timeZone") => string[];
}).supportedValuesOf?.("timeZone") ?? ["Africa/Dakar", "Africa/Abidjan", "Africa/Douala", "Europe/Paris"])])];

function formatDate(value: string, timezone: string) {
  return new Date(value).toLocaleString("fr", { timeZone: timezone, dateStyle: "short", timeStyle: "short" });
}
function isBusy(job: { status: Status } | null | undefined) {
  return job?.status === "queued" || job?.status === "running";
}
function validZone(zone: string) {
  if (!zone) return false;
  try { Intl.DateTimeFormat("fr", { timeZone: zone }); return true; } catch { return false; }
}

export function BackupSettingsPage() {
  const client = useQueryClient();
  const [draft, setDraft] = useState<BackupConfig | null>(null);
  const [runConfirmed, setRunConfirmed] = useState(false);
  const attempt = useRef<{ signature: string; id: string } | null>(null);
  const state = useQuery({
    queryKey, queryFn: async ({ signal }) => (await api.get<BackupState>(endpoint, { signal })).data,
    refetchInterval: ({ state }) => {
      if (state.status === "error") return 15000;
      const current = state.data?.job;
      if (current?.status === "queued" || (isBusy(current) && current?.action !== "run")) return 2000;
      if (isBusy(current) || state.data?.history.some(isBusy)) return 15000;
      return 60000;
    },
    retry: 1,
  });
  const data = state.data;
  const saved = data?.config;
  const form = draft ?? saved ?? initial;
  const config = { ...form, folder: form.folder.normalize("NFC"), timezone: form.timezone.trim(),
    weekday: form.frequency === "weekly" ? (form.weekday ?? 0) : form.weekday };
  const job = data?.job;
  const mutation = useMutation({
    mutationFn: async ({ action, payload }: { action: Action; payload: object }) => {
      const signature = JSON.stringify([action, payload]);
      if (attempt.current?.signature !== signature) attempt.current = { signature, id: createRequestId() };
      const body = { ...payload, request_id: attempt.current.id };
      return action === "configure"
        ? (await api.put<BackupState>(endpoint, body)).data
        : (await api.post<BackupState>(endpoint + action + "/", body)).data;
    },
    onSuccess: async result => {
      await client.cancelQueries({ queryKey });
      client.setQueryData(queryKey, result);
      setRunConfirmed(false);
    },
    onError: () => { void client.invalidateQueries({ queryKey }); },
  });
  useEffect(() => {
    if (job && job.id === attempt.current?.id && !isBusy(job)) {
      if (job.action === "configure" && job.status === "succeeded") setDraft(null);
      attempt.current = null;
    }
  }, [job]);
  function edit<K extends keyof BackupConfig>(key: K, value: BackupConfig[K]) {
    setDraft({ ...form, [key]: value });
    setRunConfirmed(false);
    mutation.reset();
  }
  const destination = data?.destinations.find(d => d.id === config.destination_id);
  const folderValid = !config.folder || validServerFolder(config.folder);
  const targetValid = !!destination?.available && folderValid;
  const targetPath = destination && folderValid
    ? (config.folder ? `${destination.path.replace(/\/$/, "")}/${config.folder}` : destination.path)
    : "";
  const backupRunning = (job?.action === "run" && job.status === "running") || data?.history.some(row => row.status === "running");
  const busy = mutation.isPending || isBusy(job) || data?.history.some(isBusy);
  const canDisable = saved?.enabled && !config.enabled && saved.destination_id === config.destination_id && saved.folder === config.folder;
  const valid = (canDisable || targetValid) && validZone(config.timezone) && /^([01]\d|2[0-3]):[0-5]\d$/.test(config.time)
    && Number.isInteger(config.retention_days) && config.retention_days >= 1 && config.retention_days <= 3650;
  const dirty = !saved || (Object.keys(initial) as (keyof BackupConfig)[]).some(k => config[k] !== saved[k]);
  const readOnly = !!busy || !data?.available || state.isError;
  const timezone = saved?.timezone && validZone(saved.timezone) ? saved.timezone : browserZone;

  return <div className="page-shell">
    <PageHeader icon={DatabaseBackup} title="Sauvegardes" subtitle="Base de données, pièces du serveur et du NAS, et configuration de toutes les filiales." />
    {state.isPending && <Spinner />}
    {state.isError && !data && <ErrorState message={apiErrorMessage(state.error, "Impossible de charger les sauvegardes.")}
      onRetry={() => { void state.refetch(); }} />}
    {data && <>
      <Card title="Suivi des sauvegardes">
        <dl className="backup-summary">
          <div><dt>Planification</dt><dd>{saved ? (saved.enabled ? "Activée" : "Désactivée") : (data.available ? "À configurer" : "État inconnu")}</dd></div>
          <div><dt>Dernière sauvegarde réussie</dt><dd>{data.last_success_at ? formatDate(data.last_success_at, timezone) : (data.available ? "Aucune enregistrée" : "Indisponible")}</dd></div>
          <div><dt>Prochaine sauvegarde</dt><dd>{data.next_run_at ? formatDate(data.next_run_at, timezone) : (saved ? "Aucune programmée" : "Voir la planification du serveur")}</dd></div>
        </dl>
        {!saved && <p className="muted">Sur les installations Ubuntu équipées de la sauvegarde quotidienne à 02 h 30, cet horaire reste en vigueur jusqu’à l’enregistrement de la première configuration.</p>}
        <p className="muted">Heures affichées dans le fuseau {timezone}.</p>
        {(state.isError || !data.available) && (backupRunning
          ? <p role="status" className="notice-info">Sauvegarde en cours d’après le dernier état reçu. En attente d’une nouvelle confirmation du serveur.</p>
          : <p role="alert" className="notice-warning">Le service de sauvegarde est indisponible. Les informations affichées correspondent au dernier état reçu.</p>)}
        {job && <p className={job.status === "failed" ? "notice-warning" : "notice-info"} role={job.status === "failed" ? "alert" : "status"}>
          Dernière opération{job.updated_at && ` du ${formatDate(job.updated_at, timezone)}`} · {actionLabels[job.action]} · {statusLabels[job.status]}. {job.message}
        </p>}
        {mutation.isError && <p role="alert" className="form-error">{apiErrorMessage(mutation.error, "Réponse du serveur indisponible. Vérifiez l’état de la demande avant de réessayer.")}</p>}
      </Card>
      <Card title="Destination et calendrier">
        <form onSubmit={e => { e.preventDefault(); if (valid && dirty && !readOnly) mutation.mutate({ action: "configure", payload: config }); }}>
          <fieldset className="backup-fields" disabled={readOnly}>
            <div className="form-grid two-col">
              <label className="field"><span id="backup-target">Destination de sauvegarde</span>
                <select aria-labelledby="backup-target" value={config.destination_id} onChange={e => edit("destination_id", e.target.value)}>
                  <option value="">Choisir une destination</option>
                  {config.destination_id && !destination && <option value={config.destination_id} disabled>{config.destination_id} (indisponible)</option>}
                  {data.destinations.map(d => <option key={d.id} value={d.id} disabled={!d.available}>
                    {d.kind === "local" ? "Serveur" : "NAS / réseau"} · {d.label}{d.available ? "" : " (indisponible)"}
                  </option>)}
                </select>
              </label>
              <label className="field"><span>Sous-dossier (facultatif)</span><input value={form.folder} maxLength={240}
                placeholder="Sauvegardes FinFlow" onChange={e => edit("folder", e.target.value)} /></label>
            </div>
            {targetPath && <p className="storage-path">Dossier de sauvegarde <strong>{targetPath}</strong>
              {destination?.available && destination.free_bytes != null && ` · Espace libre : ${gigabytes.format(destination.free_bytes / 1e9)}`}
            </p>}
            {!folderValid && <p className="form-error">Saisissez un chemin relatif, par exemple Archives/FinFlow.</p>}
            {data.available && !data.destinations.some(d => d.available)
              ? <p className="notice-warning">Aucune destination accessible. Vérifiez les montages et les dossiers de sauvegarde autorisés sur le serveur.</p>
              : !data.destinations.some(d => d.kind === "network" && d.available) && <p className="muted">Pour faire apparaître un NAS, montez son partage SMB ou NFS sur le serveur, par exemple sous /mnt, avec les droits d’écriture pour la sauvegarde.</p>}
            <button type="button" className="btn btn-ghost" disabled={!targetValid}
              onClick={() => mutation.mutate({ action: "test", payload: { destination_id: config.destination_id, folder: config.folder } })}>
              Tester la destination
            </button>
            <label className="checkbox-inline"><input type="checkbox" checked={form.enabled} onChange={e => edit("enabled", e.target.checked)} />Activer les sauvegardes automatiques</label>
            <div className="form-grid">
              <label className="field"><span id="backup-frequency">Fréquence</span><select aria-labelledby="backup-frequency" value={form.frequency}
                onChange={e => edit("frequency", e.target.value as BackupConfig["frequency"])}>
                <option value="daily">Chaque jour</option><option value="weekly">Chaque semaine</option>
              </select></label>
              {form.frequency === "weekly" && <label className="field"><span id="backup-weekday">Jour de la semaine</span>
                <select aria-labelledby="backup-weekday" value={form.weekday ?? 0} onChange={e => edit("weekday", Number(e.target.value))}>
                  {weekdays.map((day, i) => <option key={day} value={i}>{day}</option>)}
                </select></label>}
              <label className="field"><span>Heure de démarrage</span><input type="time" value={form.time} required onChange={e => edit("time", e.target.value)} /></label>
              <label className="field"><span>Fuseau horaire</span><input list="backup-timezones" value={form.timezone} required onChange={e => edit("timezone", e.target.value)} /></label>
              <datalist id="backup-timezones">{zoneOptions.map(zone => <option key={zone} value={zone} />)}</datalist>
              <label className="field"><span>Conservation (jours)</span><input type="number" min="1" max="3650" step="1" required value={form.retention_days || ""}
                onChange={e => edit("retention_days", Number(e.target.value))} /></label>
            </div>
            {!validZone(config.timezone) && <p className="form-error">Indiquez un fuseau horaire valide, par exemple Africa/Dakar.</p>}
            <p className="muted">Après une sauvegarde réussie, FinFlow supprime ses archives arrivées à expiration dans le dossier utilisé.</p>
            <p className="muted">Pendant une sauvegarde complète, FinFlow interrompt temporairement les accès pour copier un ensemble cohérent de données et de pièces.</p>
            <div className="form-actions"><button className="btn btn-primary" disabled={!valid || !dirty} type="submit">Enregistrer la configuration</button></div>
          </fieldset>
        </form>
      </Card>
      <Card title="Historique des sauvegardes">
        {saved && <div className="backup-run">
          {runConfirmed ? <>
            <p>La sauvegarde complète utilise la destination enregistrée et interrompt temporairement les accès à FinFlow.</p>
            <button type="button" className="btn btn-primary" disabled={readOnly || dirty} onClick={() => mutation.mutate({ action: "run", payload: {} })}>Confirmer le lancement</button>
            <button type="button" className="btn btn-ghost" onClick={() => setRunConfirmed(false)}>Annuler</button>
          </> : <button type="button" className="btn btn-ghost" disabled={readOnly || dirty || !destination?.available}
            onClick={() => setRunConfirmed(true)}>Sauvegarder maintenant</button>}
        </div>}
        {data.history.length === 0 ? <p className="muted">Aucune sauvegarde enregistrée.</p> : <div className="table-scroll"><table className="table">
          <thead><tr><th>Début</th><th>Fin</th><th>Déclenchement</th><th>Destination</th><th>Résultat</th><th>Archive et détail</th></tr></thead>
          <tbody>{data.history.map(row => <tr key={row.id}>
            <td>{row.started_at ? formatDate(row.started_at, timezone) : "—"}</td><td>{row.finished_at ? formatDate(row.finished_at, timezone) : "—"}</td>
            <td>{row.trigger === "scheduled" ? "Planifié" : "Manuel"}</td>
            <td className="storage-path">{data.destinations.find(d => d.id === row.destination_id)?.label || row.destination_id}{row.folder && " / " + row.folder}</td>
            <td><Badge value={row.status} label={statusLabels[row.status]} tone={statusTones[row.status]} /></td>
            <td className="storage-path">
              {row.archive && <div>{row.archive}</div>}
              {row.message || (!row.archive && "—")}
            </td>
          </tr>)}</tbody>
        </table></div>}
      </Card>
    </>}
  </div>;
}
