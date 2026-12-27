import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Check, Undo2, X } from "lucide-react";
import { useRef, useState } from "react";

import { api } from "@/api/client";
import type { ApprovalTask, Paginated, RejectReason } from "@/api/types";
import { WORKFLOW_LABELS } from "@/api/types";
import { formatMoney } from "@/components/ui";
import { useAuth } from "@/auth/AuthContext";

type Decision = "APPROVED" | "REJECTED" | "RETURNED";
type Opinion = "FAVORABLE" | "FAVORABLE_SOUS_RESERVE" | "DEFAVORABLE";

const CREDIT_OPINIONS: { value: Opinion; label: string }[] = [
  { value: "FAVORABLE", label: WORKFLOW_LABELS.opinion.FAVORABLE },
  {
    value: "FAVORABLE_SOUS_RESERVE",
    label: WORKFLOW_LABELS.opinion.FAVORABLE_SOUS_RESERVE,
  },
  { value: "DEFAVORABLE", label: WORKFLOW_LABELS.opinion.DEFAVORABLE },
];

const PROCESS_OPINIONS: { value: Opinion; label: string }[] = [
  { value: "FAVORABLE", label: WORKFLOW_LABELS.opinion.FAVORABLE },
  { value: "DEFAVORABLE", label: WORKFLOW_LABELS.opinion.DEFAVORABLE },
];

const emptyReserve = { description: "", stage: "APPROVAL", due_date: "", expected_evidence: "", evidence_required: true };

/**
 * Panneau de décision : avis structuré, réserves, montant proposé,
 * motif de rejet et actions (valider / renvoyer / rejeter).
 */
type DecisionPanelProps = {
  task: ApprovalTask;
  onDone?: () => void;
};

export function DecisionPanel(props: DecisionPanelProps) {
  return <DecisionTaskForm key={props.task.id} {...props} />;
}

function DecisionTaskForm({ task, onDone }: DecisionPanelProps) {
  const qc = useQueryClient();
  const { user, activeTenant } = useAuth();
  const [participants, setParticipants] = useState<{ user: string; vote: string; conflict: boolean }[]>([]);
  const colleagues = useQuery({ queryKey: ["committee-participants", task.id], enabled: Boolean(task.is_committee), queryFn: async () => (await api.get<{ id: string; display_name: string }[]>(`/approval-tasks/${task.id}/committee_participants/`)).data });
  const [comment, setComment] = useState("");
  const [amount, setAmount] = useState("");
  const [minutesId, setMinutesId] = useState("");
  const [opinion, setOpinion] = useState<Opinion | "">("");
  const [divergenceReason, setDivergenceReason] = useState("");
  const nextReserve = useRef(1);
  const [reserves, setReserves] = useState([{ id: 0, ...emptyReserve }]);
  function editReserve<K extends keyof typeof emptyReserve>(id: number, field: K, value: (typeof emptyReserve)[K]) {
    setReserves((rows) => rows.map((row) => row.id === id ? { ...row, [field]: value } : row));
  }
  const [rejectReasonId, setRejectReasonId] = useState("");
  const [error, setError] = useState<string | null>(null);

  const isDecisional = task.step_kind === "DECISIONAL";
  const isCredit =
    task.target_meta?.kind === "CREDIT" || Boolean(task.application);
  const opinions = isCredit ? CREDIT_OPINIONS : PROCESS_OPINIONS;
  const needsMinutes = isCredit && task.is_committee && task.committee_pv_required !== false;
  const minutes = useQuery({
    queryKey: ["committee-minutes", task.id],
    enabled: Boolean(needsMinutes),
    queryFn: async () => (await api.get<{ id: string; name: string; version: number }[]>(
      `/approval-tasks/${task.id}/committee_minutes/`,
    )).data,
  });
  const selectedMinutes = minutesId || (minutes.data?.length === 1 ? minutes.data[0].id : "");

  const { data: rejectReasons } = useQuery({
    queryKey: ["reject-reasons", activeTenant || user?.tenant],
    queryFn: async () => {
      const reasons: RejectReason[] = [];
      for (let page = 1; ; page++) {
        const { data } = await api.get<Paginated<RejectReason>>("/reject-reasons/", { params: { is_active: true, page, page_size: 100 } });
        reasons.push(...data.results);
        if (!data.next) return reasons;
      }
    },
  });

  const appli = isCredit ? task.application : undefined;
  const cur = appli?.currency ?? "XOF";
  const currentProposed = appli?.amount_proposed ?? appli?.amount_requested ?? "";

  const decide = useMutation({
    mutationFn: async ({
      decision,
      returnToSubmitter = false,
    }: {
      decision: Decision;
      returnToSubmitter?: boolean;
    }) => {
      const payload: Record<string, unknown> = { decision, comment };
      if (needsMinutes && decision === "APPROVED" && selectedMinutes) payload.committee_minutes_id = selectedMinutes;
      if (task.is_committee && participants.length) payload.committee_record = { participants };
      if (opinion) payload.opinion = opinion;
      if (isCredit && decision === "REJECTED" && opinion && opinion !== "DEFAVORABLE") {
        payload.opinion_divergence_reason = divergenceReason.trim();
      }
      if (isCredit && decision === "APPROVED" && amount) {
        payload.proposed_amount = amount;
      }
      if (decision === "REJECTED" && rejectReasonId) {
        payload.reject_reason = rejectReasonId;
      }
      if (decision === "RETURNED" && returnToSubmitter) {
        payload.return_to_submitter = true;
      }
      if (isCredit && decision === "APPROVED" && opinion === "FAVORABLE_SOUS_RESERVE") {
        payload.reserves = reserves.map(({ description, stage, due_date, expected_evidence, evidence_required }) => ({
          description: description.trim(), stage, due_date: due_date || null, expected_evidence, evidence_required: Boolean(expected_evidence.trim()) && evidence_required,
        }));
      }
      return (await api.post(`/approval-tasks/${task.id}/decide/`, payload)).data;
    },
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["my-pending-tasks"] });
      qc.invalidateQueries({ queryKey: ["my-dossiers"] });
      qc.invalidateQueries({ queryKey: ["credit-applications"] });
      qc.invalidateQueries({ queryKey: ["credit-application"] });
      qc.invalidateQueries({ queryKey: ["workflow-instances"] });
      qc.invalidateQueries({ queryKey: ["approval-conditions"] });
      qc.invalidateQueries({ queryKey: ["guarantee-releases"] });
      qc.invalidateQueries({ queryKey: ["guarantee-release"] });
      qc.invalidateQueries({ queryKey: ["dation-requests"] });
      qc.invalidateQueries({ queryKey: ["dation-request"] });
      qc.invalidateQueries({ queryKey: ["guarantees"] });
      onDone?.();
    },
    onError: (e: unknown) => {
      const data = (e as { response?: { data?: unknown } })?.response?.data;
      const raw =
        data && typeof data === "object" && "errors" in data
          ? (data as { errors: unknown }).errors
          : data;
      let msg = "Décision impossible. Réessayez.";
      if (typeof raw === "string") msg = raw;
      else if (Array.isArray(raw)) msg = raw.map(String).join(" · ");
      else if (raw && typeof raw === "object") {
        msg = Object.values(raw as Record<string, unknown>)
          .map((v) => (Array.isArray(v) ? v.join(", ") : String(v)))
          .join(" · ");
      }
      setError(msg);
    },
  });

  function act(decision: Decision, returnToSubmitter = false) {
    setError(null);
    if (task.is_committee && decision !== "RETURNED" && task.committee_record_required && !participants.length) {
      setError("Renseignez les participants et les votes du comité.");
      return;
    }

    if (decision === "APPROVED") {
      if (!opinion) {
        setError("Veuillez sélectionner un avis.");
        return;
      }
      if (
        isCredit &&
        opinion === "FAVORABLE_SOUS_RESERVE" &&
        (!reserves.length || reserves.some((row) => !row.description.trim()))
      ) {
        setError("Les réserves sont obligatoires pour un avis favorable sous réserve.");
        return;
      }
      if (opinion === "DEFAVORABLE" && isDecisional) {
        setError(
          "Un avis défavorable à une étape décisionnelle doit conduire à un rejet ou un renvoi."
        );
        return;
      }
    }

    if (task.authority_exception && !comment.trim()) {
      setError("Motivez l’intervention exceptionnelle dans le commentaire de décision.");
      return;
    }
    if (decision === "REJECTED") {
      if (!comment.trim()) {
        setError("Un commentaire détaillé est requis pour rejeter le dossier.");
        return;
      }
      if (!rejectReasonId) {
        setError("Veuillez sélectionner un motif de rejet.");
        return;
      }
      if (isCredit && opinion && opinion !== "DEFAVORABLE" && !divergenceReason.trim()) {
        setError("Justifiez séparément le rejet malgré votre avis favorable.");
        return;
      }
    }

    if (decision === "RETURNED" && !comment.trim()) {
      setError("Merci d'indiquer un commentaire expliquant le retour.");
      return;
    }

    decide.mutate({ decision, returnToSubmitter });
  }

  return (
    <div className="decision-panel">
      {task.is_committee && <div className="stack">
        <p className="subsection-label">Comité : quorum {task.committee_quorum ?? 1} hors conflits d'intérêts</p>
        <p className="muted small">Retranscrire les présences et votes du comité.</p>
        {needsMinutes && <div>
          <label className="field"><span>Procès-verbal de cette séance</span>
            <select value={selectedMinutes} onChange={(event) => setMinutesId(event.target.value)}>
              <option value="">Sélectionner le PV</option>
              {minutes.data?.map((doc) => <option key={doc.id} value={doc.id}>{doc.name} · v{doc.version}</option>)}
            </select>
          </label>
          {minutes.isError ? <p className="form-error">Chargement des procès-verbaux impossible.</p>
            : minutes.data?.length === 0 && <p className="muted small">Déposez le PV de cette séance au dossier, puis actualisez la liste.</p>}
          <button className="btn btn-ghost btn-sm" type="button" onClick={() => minutes.refetch()}>Actualiser les PV</button>
        </div>}
        <p className="muted small">{task.committee_majority === "QUALIFIED" ? `Majorité qualifiée : au moins ${task.committee_majority_numerator}/${task.committee_majority_denominator}` : task.committee_majority === "UNANIMOUS" ? "Unanimité" : "Majorité stricte : plus de la moitié"} · Abstentions {task.committee_abstentions === "EXCLUDE" ? "exclues" : "incluses"} dans la base de calcul. Les personnes en conflit ne comptent ni dans le quorum ni dans la majorité.</p>
        {participants.map((participant, index) => <div className="form-grid two-col" key={index}>
          <label className="field"><span>Participant</span><select value={participant.user} onChange={(event) => setParticipants(participants.map((row, i) => i === index ? { ...row, user: event.target.value } : row))}><option value="">Choisir</option>{colleagues.data?.map((person) => <option key={person.id} value={person.id}>{person.display_name}{person.id === user?.id ? " (vous)" : ""}</option>)}</select></label>
          <label className="field"><span>Vote</span><select value={participant.vote} onChange={(event) => setParticipants(participants.map((row, i) => i === index ? { ...row, vote: event.target.value } : row))}><option value="FOR">Pour</option><option value="AGAINST">Contre</option><option value="ABSTAIN">Abstention</option></select></label>
          <label className="checkbox"><input type="checkbox" checked={participant.conflict} onChange={(event) => setParticipants(participants.map((row, i) => i === index ? { ...row, conflict: event.target.checked, vote: event.target.checked ? "ABSTAIN" : row.vote } : row))} /><span>Conflit d'intérêts déclaré</span></label>
          <button type="button" className="btn btn-ghost" onClick={() => setParticipants(participants.filter((_, i) => i !== index))}>Retirer</button>
        </div>)}
        <button type="button" className="btn btn-ghost" onClick={() => setParticipants([...participants, { user: "", vote: "FOR", conflict: false }])}>Ajouter un participant</button>
        {colleagues.isError && <p className="form-error">Chargement des participants habilités impossible. <button type="button" className="btn btn-ghost btn-sm" onClick={() => colleagues.refetch()}>Réessayer</button></p>}
      </div>}
      {appli && (
        <div className="task-amounts">
          <span>
            Demandé : <strong>{formatMoney(appli.amount_requested, cur)}</strong>
          </span>
          <span>
            Proposé (étape préc.) :{" "}
            <strong>
              {appli.amount_proposed
                ? formatMoney(appli.amount_proposed, cur)
                : "—"}
            </strong>
          </span>
        </div>
      )}

      <fieldset className="opinion-fieldset">
        <legend>Avis *</legend>
        <div className="opinion-radios">
          {opinions.map((o) => (
            <label key={o.value} className="opinion-radio">
              <input
                type="radio"
                name={`opinion-${task.id}`}
                value={o.value}
                checked={opinion === o.value}
                onChange={() => setOpinion(o.value)}
              />
              <span>{o.label}</span>
            </label>
          ))}
        </div>
        {opinion === "DEFAVORABLE" && !isDecisional && (
          <p className="muted small">
            Étape consultative : vous pouvez transmettre malgré un avis défavorable.
          </p>
        )}
        {opinion === "DEFAVORABLE" && isDecisional && (
          <p className="form-error small">
            Étape décisionnelle : utilisez « Rejeter » ou « Renvoyer », pas « Valider ».
          </p>
        )}
      </fieldset>

      {isCredit && opinion === "FAVORABLE_SOUS_RESERVE" && (
        <div className="stack">
          {reserves.map((row) => <fieldset key={row.id}>
            <legend>Réserve</legend>
            <label className="field"><span>Condition *</span>
              <textarea value={row.description} onChange={(event) => editReserve(row.id, "description", event.target.value)} />
            </label>
            <div className="form-grid two-col">
              <label className="field"><span>Stade de contrôle</span><select value={row.stage} onChange={(event) => editReserve(row.id, "stage", event.target.value)}>
                {Object.entries(WORKFLOW_LABELS.condition_stage).map(([value, label]) => <option key={value} value={value}>{label}</option>)}
              </select></label>
              <label className="field"><span>Date limite</span><input type="date" value={row.due_date} onChange={(event) => editReserve(row.id, "due_date", event.target.value)} /></label>
            </div>
            <label className="field"><span>Justificatif attendu</span><input maxLength={500} value={row.expected_evidence} onChange={(event) => editReserve(row.id, "expected_evidence", event.target.value)} /></label>
            {row.expected_evidence.trim() && <label><input type="checkbox" checked={row.evidence_required} onChange={(event) => editReserve(row.id, "evidence_required", event.target.checked)} /> Pièce obligatoire pour lever la réserve</label>}
            {reserves.length > 1 && <button type="button" className="btn btn-ghost btn-sm" onClick={() => setReserves(reserves.filter((item) => item.id !== row.id))}>Retirer la réserve</button>}
          </fieldset>)}
          <button type="button" className="btn btn-ghost btn-sm" onClick={() => setReserves([...reserves, { id: nextReserve.current++, ...emptyReserve }])}>Ajouter une réserve</button>
        </div>
      )}

      <div className="form-grid two-col">
        {isCredit ? (
          <label className="field">
            <span>Montant proposé (en cas de validation)</span>
            <input
              type="number"
              min={0.01}
              step="0.01"
              placeholder={String(currentProposed)}
              value={amount}
              onChange={(e) => setAmount(e.target.value)}
            />
            {amount && Number(amount) !== Number(currentProposed) && (
              <small>Si le montant relève d’un autre circuit, les avis seront repris dans le circuit compétent.</small>
            )}
          </label>
        ) : (
          <div />
        )}
        <label className="field">
          <span>Motif de rejet (si rejet)</span>
          <select
            value={rejectReasonId}
            onChange={(e) => setRejectReasonId(e.target.value)}
          >
            <option value="">— choisir —</option>
            {rejectReasons?.map((r) => (
              <option key={r.id} value={r.id}>
                {r.label}
              </option>
            ))}
          </select>
        </label>
      </div>

      {task.authority_exception && <p className="muted small">Intervention exceptionnelle ({task.authority_exception}). Le motif sera conservé dans l’historique du dossier.</p>}
      <textarea
        className="task-comment"
        placeholder="Commentaire (motivation de la décision)…"
        value={comment}
        onChange={(e) => setComment(e.target.value)}
      />

      {error && <div className="form-error">{error}</div>}

      {isCredit && rejectReasonId && opinion && opinion !== "DEFAVORABLE" && (
        <label className="field">
          <span>Justification du rejet malgré votre avis favorable</span>
          <textarea value={divergenceReason} maxLength={2000} onChange={(e) => setDivergenceReason(e.target.value)} />
        </label>
      )}
      <div className="task-actions">
        <button
          className="btn btn-success btn-sm"
          disabled={decide.isPending || (opinion === "DEFAVORABLE" && isDecisional)}
          onClick={() => act("APPROVED")}
        >
          <Check />
          Valider et transmettre
        </button>
        {task.allow_return && (
          <button
            className="btn btn-warning btn-sm"
            disabled={decide.isPending}
            onClick={() => act("RETURNED")}
          >
            <Undo2 />
            Retourner à l'étape précédente
          </button>
        )}
        {task.allow_return && (
          <button
            className="btn btn-warning btn-sm"
            disabled={decide.isPending}
            onClick={() => act("RETURNED", true)}
            title="Renvoyer directement au soumissionnaire pour correction"
          >
            <Undo2 />
            Renvoyer au soumissionnaire
          </button>
        )}
        <button
          className="btn btn-danger btn-sm"
          disabled={decide.isPending}
          onClick={() => act("REJECTED")}
        >
          <X />
          Rejeter
        </button>
      </div>
    </div>
  );
}
