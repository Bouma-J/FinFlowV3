import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { CheckCircle, ClipboardCheck } from "lucide-react";
import { useState } from "react";

import { api } from "@/api/client";
import type { ApprovalCondition, Paginated } from "@/api/types";
import { WORKFLOW_LABELS } from "@/api/types";
import { Badge } from "@/components/ui";
import { useAuth } from "@/auth/AuthContext";
import { hasPerm } from "@/auth/permissions";
import { apiErrorMessage } from "@/utils/apiError";

export function ApprovalConditionsCard({
  conditions,
  appId,
}: {
  conditions: ApprovalCondition[];
  appId: string;
}) {
  const qc = useQueryClient();
  const { user } = useAuth();
  const [evidence, setEvidence] = useState<Record<string, string>>({});
  const canViewDocuments = hasPerm(user, "documents.view_document");
  const documents = useQuery({
    queryKey: ["condition-evidence", appId],
    enabled: canViewDocuments && conditions.some((condition) => condition.can_lift),
    queryFn: async () => {
      type Evidence = { id: string; name: string; version: number; verification_status: string; file: string; expiry_date: string | null };
      const found: Evidence[] = [];
      for (let page = 1; ; page++) {
        const { data } = await api.get<Paginated<Evidence>>("/documents/", { params: { object_id: appId, page, page_size: 100 } });
        found.push(...data.results.filter((doc) => doc.file && doc.verification_status !== "REJECTED" && (!doc.expiry_date || doc.expiry_date >= new Date().toISOString().slice(0, 10))));
        if (!data.next) return found;
      }
    },
  });
  const [liftComment, setLiftComment] = useState<Record<string, string>>({});
  const [validateComment, setValidateComment] = useState<Record<string, string>>({});
  const [error, setError] = useState<string | null>(null);

  const lift = useMutation({
    mutationFn: async ({ id, comment }: { id: string; comment: string }) =>
      (await api.post(`/approval-conditions/${id}/lift/`, { comment, evidence_document: evidence[id] || null })).data,
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["approval-conditions", appId] });
      qc.invalidateQueries({ queryKey: ["credit-application", appId] });
      qc.invalidateQueries({ queryKey: ["workflow-instances"] });
      setError(null);
    },
    onError: (error) => setError(apiErrorMessage(error, "Impossible de marquer la réserve comme levée.")),
  });

  const validate = useMutation({
    mutationFn: async ({ id, comment }: { id: string; comment: string }) =>
      (await api.post(`/approval-conditions/${id}/validate/`, { comment })).data,
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["approval-conditions", appId] });
      qc.invalidateQueries({ queryKey: ["credit-application", appId] });
      qc.invalidateQueries({ queryKey: ["workflow-instances"] });
      setError(null);
    },
    onError: (error) => setError(apiErrorMessage(error, "Impossible de valider la levée de la réserve.")),
  });

  const returnLift = useMutation({
    mutationFn: async ({ id, comment }: { id: string; comment: string }) =>
      (await api.post(`/approval-conditions/${id}/return_lift/`, { comment }))
        .data,
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["approval-conditions", appId] });
      qc.invalidateQueries({ queryKey: ["credit-application", appId] });
      qc.invalidateQueries({ queryKey: ["workflow-instances"] });
      setError(null);
    },
    onError: () =>
      setError("Impossible de renvoyer la levée au chargé de dossier."),
  });

  if (conditions.length === 0) return null;

  const previousCycle = (c: ApprovalCondition) => c.is_current_cycle === false || ["RETURNED", "CANCELLED", "REJECTED"].includes(c.cycle_status || "");
  const pending = conditions.filter((c) => c.status !== "VALIDATED" && !previousCycle(c)).length;

  return (
    <div className="conditions-card">
      {pending > 0 && (
        <p className="conditions-alert">
          <ClipboardCheck size={16} />
          {pending} réserve{pending > 1 ? "s" : ""} en cours de traitement.
        </p>
      )}
      {error && <div className="form-error">{error}</div>}
      <ul className="conditions-list">
        {conditions.map((c) => (
          <li key={c.id} className={`condition-row status-${c.status.toLowerCase()}`}>
            <div className="condition-head">
              <strong>{c.description}</strong>
              {previousCycle(c) && <span className="muted small">Ancien circuit</span>}
              <Badge
                value={c.status === "VALIDATED" ? "success" : "warning"}
                label={
                  WORKFLOW_LABELS.condition_status[c.status] || c.status
                }
              />
            </div>
            <p className="muted small">
              Étape : {c.step_name} · Émis par {c.issued_by_display} le{" "}
              {new Date(c.issued_at).toLocaleDateString("fr-FR")}
            </p>
            <p className="muted small">{WORKFLOW_LABELS.condition_stage[c.stage || "APPROVAL"]}
              {c.responsible_display && ` · Responsable : ${c.responsible_display}`}
              {c.due_date && ` · Date limite : ${c.due_date.split("-").reverse().join("/")}`}
            </p>
            {(c.evidence_required || c.expected_evidence) && <p>{c.evidence_required ? "Pièce obligatoire" : "Justificatif indicatif"}{c.expected_evidence && ` · ${c.expected_evidence}`}</p>}
            {c.evidence_document_display && <p>Pièce présentée · {c.evidence_document_display}{c.evidence_version && ` · v${c.evidence_version}`}</p>}
            {c.lifted_by_display && (
              <p className="muted small">
                Levée par {c.lifted_by_display}
                {c.lift_comment && ` — « ${c.lift_comment} »`}
              </p>
            )}
            {c.validated_by_display && (
              <p className="muted small">
                <CheckCircle size={12} /> Validée par {c.validated_by_display}
                {c.validation_comment && ` — « ${c.validation_comment} »`}
              </p>
            )}
            {c.status === "PENDING" && !c.validated_by_display &&
              c.validation_comment && (
                <p className="muted small">
                  Retour de l'émetteur — « {c.validation_comment} »
                </p>
              )}
            {c.can_lift && (
              <div className="condition-action">
                {canViewDocuments && <label className="field"><span>Pièce du dossier présentée à la levée</span>
                  <select value={evidence[c.id] || ""} onChange={(event) => setEvidence({ ...evidence, [c.id]: event.target.value })}>
                    <option value="">{c.evidence_required ? "Choisir une pièce obligatoire" : "Choisir une pièce (facultatif)"}</option>
                    {documents.data?.map((doc) => <option key={doc.id} value={doc.id}>{doc.name} · v{doc.version} · {doc.verification_status === "VERIFIED" ? "Vérifiée" : "À vérifier"}</option>)}
                  </select>
                </label>}
                {documents.isError && <button className="btn btn-ghost btn-sm" type="button" onClick={() => documents.refetch()}>Recharger les pièces</button>}
                <input
                  placeholder="Commentaire de levée…"
                  value={liftComment[c.id] ?? ""}
                  onChange={(e) =>
                    setLiftComment({ ...liftComment, [c.id]: e.target.value })
                  }
                />
                <button
                  className="btn btn-primary btn-sm"
                  disabled={lift.isPending || (c.evidence_required && !evidence[c.id])}
                  onClick={() =>
                    lift.mutate({ id: c.id, comment: liftComment[c.id] ?? "" })
                  }
                >
                  Marquer comme levée
                </button>
              </div>
            )}
            {c.can_validate && (
              <div className="condition-action">
                <input
                  placeholder="Commentaire (validation ou demande de complément)…"
                  value={validateComment[c.id] ?? ""}
                  onChange={(e) =>
                    setValidateComment({ ...validateComment, [c.id]: e.target.value })
                  }
                />
                <button
                  className="btn btn-success btn-sm"
                  disabled={validate.isPending}
                  onClick={() =>
                    validate.mutate({
                      id: c.id,
                      comment: validateComment[c.id] ?? "",
                    })
                  }
                >
                  Confirmer la levée
                </button>
                <button
                  className="btn btn-warning btn-sm"
                  disabled={returnLift.isPending}
                  onClick={() =>
                    returnLift.mutate({
                      id: c.id,
                      comment: validateComment[c.id] ?? "",
                    })
                  }
                  title="Renvoyer au chargé de dossier pour complément"
                >
                  Renvoyer pour complément
                </button>
              </div>
            )}
          </li>
        ))}
      </ul>
    </div>
  );
}
