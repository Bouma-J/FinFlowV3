import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { FileSignature, FileUp, PhoneCall, Unlock } from "lucide-react";
import { useState } from "react";

import { api } from "@/api/client";
import type { ContractTemplate, SuretyEngagement } from "@/api/types";
import { useAuth } from "@/auth/AuthContext";
import { hasPerm } from "@/auth/permissions";
import { Badge, formatDate, formatMoney } from "@/components/ui";
import { apiErrorMessage } from "@/utils/apiError";
import { ContractSignatories, useContractSignatories } from "@/components/ContractSignatories";

function errMsg(err: unknown, fallback: string) {
  const data = (err as { response?: { data?: unknown } })?.response?.data;
  if (typeof data === "string") return data;
  if (data && typeof data === "object") {
    const detail = (data as { detail?: unknown }).detail;
    if (typeof detail === "string") return detail;
    const parts = Object.values(data as Record<string, unknown>)
      .flatMap((v) => (Array.isArray(v) ? v : [v]))
      .map(String)
      .filter(Boolean);
    if (parts.length) return parts.join(" · ");
  }
  return fallback;
}

export function SuretyEngagementActions({
  engagement,
  canManage,
  allowContractChanges = true,
  currency,
  invalidateKeys = [],
}: {
  engagement: SuretyEngagement;
  canManage: boolean;
  allowContractChanges?: boolean;
  currency?: string;
  invalidateKeys?: unknown[][];
}) {
  const qc = useQueryClient();
  const { user } = useAuth();
  const canRead = hasPerm(user, "contracts.view_generatedcontract");
  const canChangeContracts = allowContractChanges && hasPerm(user, "credits.view_creditapplication");
  const canUpload = canChangeContracts && hasPerm(user, "contracts.change_generatedcontract");
  const signed = engagement.contract_requires_rectification ?? (engagement.contract_status === "SIGNED");
  const canGenerate = canChangeContracts && hasPerm(user, "contracts.add_generatedcontract") && (!signed || canUpload);
  const [error, setError] = useState<string | null>(null);
  const [signedFile, setSignedFile] = useState<File | null>(null);
  const [signatureDate, setSignatureDate] = useState("");
  const [templateId, setTemplateId] = useState("");
  const [extraValues, setExtraValues] = useState<Record<string, string>>({});
  const mandates = useContractSignatories(engagement.application, canGenerate);
  const suretyMandates = useContractSignatories(engagement.application, canGenerate && engagement.surety_type === "MORAL", engagement.id);
  const [suretySignatoryIds, setSuretySignatoryIds] = useState<string[]>([]);
  const [signatoryIds, setSignatoryIds] = useState<string[]>([]);
  const [reason, setReason] = useState("");
  const [revising, setRevising] = useState(false);

  function invalidate() {
    for (const key of invalidateKeys) {
      qc.invalidateQueries({ queryKey: key });
    }
    qc.invalidateQueries({ queryKey: ["surety"] });
    qc.invalidateQueries({ queryKey: ["surety-engagements"] });
    qc.invalidateQueries({ queryKey: ["sureties"] });
    qc.invalidateQueries({ queryKey: ["credit-readiness"] });
    qc.invalidateQueries({ queryKey: ["collateral-summary"] });
    qc.invalidateQueries({ queryKey: ["generated-contracts"] });
    qc.invalidateQueries({ queryKey: ["credit-application", engagement.application] });
    qc.invalidateQueries({ queryKey: ["contract-templates-applicable", engagement.application] });
    qc.invalidateQueries({ queryKey: ["setup-review", engagement.application] });
  }

  const templates = useQuery({
    queryKey: ["surety-engagement-templates", engagement.id],
    queryFn: async () =>
      (
        await api.get<ContractTemplate[]>(
          `/surety-engagements/${engagement.id}/contract_templates/`,
        )
      ).data,
    enabled: canGenerate && hasPerm(user, "contracts.view_contracttemplate"),
  });
  const selectedTemplateId = engagement.contract_template_id || templateId || templates.data?.[0]?.id;
  const selectedTemplate = templates.data?.find(template => template.id === selectedTemplateId);
  const manualFields = selectedTemplate?.extra_fields ?? [];

  const releaseMut = useMutation({
    mutationFn: async () =>
      (
        await api.post(`/surety-engagements/${engagement.id}/release/`, {
          comment: "Libération",
        })
      ).data,
    onSuccess: () => {
      setError(null);
      invalidate();
    },
    onError: (e) => setError(errMsg(e, "Libération impossible.")),
  });

  const callMut = useMutation({
    mutationFn: async () =>
      (
        await api.post(`/surety-engagements/${engagement.id}/call/`, {
          comment: "Appel en garantie",
        })
      ).data,
    onSuccess: () => {
      setError(null);
      invalidate();
    },
    onError: (e) => setError(errMsg(e, "Appel impossible.")),
  });

  const generateMut = useMutation({
    mutationFn: async () => {
      const res = await api.post(
        `/surety-engagements/${engagement.id}/generate_contract/`,
        {
          template: selectedTemplateId || undefined,
          extra_values: manualFields.length
            ? Object.fromEntries(manualFields.map(field => [field.key, extraValues[field.key] ?? ""]))
            : undefined,
          replaces: engagement.contract_id || undefined,
          signatory_ids: signatoryIds.length ? signatoryIds : undefined,
          surety_signatory_ids: suretySignatoryIds.length ? suretySignatoryIds : undefined,
          revision_reason: signed ? reason.trim() : undefined,
        },
        { validateStatus: (s) => s === 200 || s === 201 || s === 202 },
      );
      return { status: res.status, data: res.data as Record<string, unknown> };
    },
    onSuccess: async (payload) => {
      setError(null);
      setRevising(false);
      setReason("");
      invalidate();
      const taskId =
        typeof payload.data?.task_id === "string"
          ? payload.data.task_id
          : null;
      if (
        (payload.status === 202 || payload.data?.status === "queued") &&
        taskId
      ) {
        try {
          const { pollAsyncTask } = await import("@/utils/pollAsyncTask");
          await pollAsyncTask(taskId, { onTick: invalidate, maxAttempts: 30 });
          invalidate();
        } catch (e) {
          setError(
            e instanceof Error
              ? e.message
              : "Génération du contrat impossible.",
          );
        }
      }
    },
    onError: (e) =>
      setError(apiErrorMessage(e, errMsg(e, "Génération du contrat impossible."))),
  });

  const uploadMut = useMutation({
    mutationFn: async () => {
      const fd = new FormData();
      if (signedFile) fd.append("signed_file", signedFile);
      fd.append("signature_date", signatureDate);
      if (engagement.contract_id) fd.append("contract_id", engagement.contract_id);
      return (
        await api.post(
          `/surety-engagements/${engagement.id}/upload_signed/`,
          fd,
          { headers: { "Content-Type": "multipart/form-data" } },
        )
      ).data;
    },
    onSuccess: () => {
      setSignedFile(null);
      setError(null);
      invalidate();
    },
    onError: (e) => setError(errMsg(e, "Dépôt du scan impossible.")),
  });

  const active = engagement.status === "ACTIVE";
  const called = engagement.status === "CALLED";

  return (
    <div className="surety-engagement-actions">
      <div className="row-actions" style={{ flexWrap: "wrap", gap: 8 }}>
        {engagement.engagement_type_display && (
          <Badge
            value={engagement.engagement_type || "SOLIDAIRE"}
            label={engagement.engagement_type_display}
          />
        )}
        <Badge
          value={engagement.status}
          label={engagement.status_display || engagement.status}
        />
        <span className="num">{formatMoney(engagement.amount, engagement.currency || currency)}</span>
        {engagement.signed_date && (
          <span className="muted small">
            Signé le {formatDate(engagement.signed_date)}
          </span>
        )}
      </div>

      {((engagement.contract_id && (canRead || canUpload)) || canGenerate) && (
        <div style={{ marginTop: 10 }}>
          <p className="muted small" style={{ marginBottom: 6 }}>
            Contrat de cautionnement
            {engagement.contract_template_name
              ? ` — ${engagement.contract_template_name}`
              : ""}
            {engagement.contract_status_display
              ? ` · ${engagement.contract_status_display}`
              : ""}
          </p>
          {canGenerate && <ContractSignatories mandates={mandates.data ?? []} selected={signatoryIds} onChange={setSignatoryIds} />}
          {canGenerate && <ContractSignatories label="Mandataires de la caution pour cet engagement" mandates={suretyMandates.data ?? []} selected={suretySignatoryIds} onChange={setSuretySignatoryIds} />}
          {canGenerate && suretyMandates.isError && <p className="form-error">Le chargement des mandats de la caution a échoué. <button type="button" onClick={() => suretyMandates.refetch()}>Réessayer</button></p>}
          {canGenerate && mandates.isError && <p className="form-error">Le chargement des mandats a échoué. <button type="button" onClick={() => mandates.refetch()}>Réessayer</button></p>}
          {canGenerate && manualFields.map(field => <label key={field.key} className="field">
            <span>{field.label || field.key}{selectedTemplate?.required_variables?.includes(field.key) ? " *" : ""}</span>
            <input type={field.type === "number" ? "number" : field.type === "date" ? "date" : "text"}
              value={extraValues[field.key] ?? ""}
              onChange={event => setExtraValues({ ...extraValues, [field.key]: event.target.value })} />
          </label>)}
          <div className="row-actions" style={{ flexWrap: "wrap", gap: 8 }}>
            {canRead && engagement.contract_file_url && (
              <a
                className="btn btn-ghost btn-sm"
                href={engagement.contract_file_url}
                target="_blank"
                rel="noreferrer"
              >
                <FileSignature size={14} />
                Télécharger
              </a>
            )}
            {canRead && engagement.contract_signed_file_url && (
              <a
                className="btn btn-ghost btn-sm"
                href={engagement.contract_signed_file_url}
                target="_blank"
                rel="noreferrer"
              >
                Scan signé
              </a>
            )}
            {canGenerate && !engagement.contract_id && (
              <>
                {(templates.data?.length ?? 0) > 1 && (
                  <select
                    value={templateId}
                    onChange={(e) => { setTemplateId(e.target.value); setExtraValues({}); }}
                  >
                    <option value="">Modèle par défaut</option>
                    {templates.data?.map((t) => (
                      <option key={t.id} value={t.id}>
                        {t.name}
                      </option>
                    ))}
                  </select>
                )}
                <button
                  type="button"
                  className="btn btn-primary btn-sm"
                  disabled={generateMut.isPending}
                  onClick={() => generateMut.mutate()}
                >
                  <FileSignature size={14} />
                  Générer le contrat
                </button>
              </>
            )}
            {canGenerate && engagement.contract_id && engagement.contract_template_id && !revising && (
              <button
                type="button"
                className="btn btn-ghost btn-sm"
                disabled={generateMut.isPending}
                onClick={() => {
                  if (signed) setRevising(true);
                  else generateMut.mutate();
                }}
              >
                Créer une nouvelle version
              </button>
            )}
          </div>
          {canGenerate && revising && signed && (
            <div className="form-grid" style={{ marginTop: 10 }}>
              <label className="field">
                <span>Motif de rectification de l’acte signé</span>
                <textarea required maxLength={2000} value={reason} onChange={(e) => setReason(e.target.value)} />
              </label>
              <div className="row-actions">
                <button type="button" className="btn btn-ghost btn-sm" onClick={() => setRevising(false)}>Annuler</button>
                <button type="button" className="btn btn-primary btn-sm" disabled={!reason.trim() || generateMut.isPending} onClick={() => generateMut.mutate()}>
                  Générer le contrat
                </button>
              </div>
            </div>
          )}
          {canUpload &&
            engagement.contract_id &&
            !signed &&
            engagement.contract_status === "GENERATED" && (
              <div className="form-grid" style={{ marginTop: 10 }}>
                <label className="field">
                  <span>Date figurant sur l’acte</span><input type="date" value={signatureDate} onChange={(event) => setSignatureDate(event.target.value)} />
                </label><label className="field">
                  <span>Scan signé</span>
                  <input
                    type="file"
                    accept=".pdf,.jpg,.jpeg,.png"
                    onChange={(e) =>
                      setSignedFile(e.target.files?.[0] ?? null)
                    }
                  />
                </label>
                <button
                  type="button"
                  className="btn btn-primary btn-sm"
                  disabled={!signedFile || !signatureDate || uploadMut.isPending}
                  onClick={() => uploadMut.mutate()}
                >
                  <FileUp size={14} />
                  Déposer le signé
                </button>
              </div>
            )}
        </div>
      )}

      {canManage && (active || called) && (
        <div className="row-actions" style={{ marginTop: 10, gap: 8 }}>
          {active && (
            <button
              type="button"
              className="btn btn-ghost btn-sm"
              disabled={callMut.isPending}
              onClick={() => {
                if (
                  !window.confirm(
                    "Marquer cet engagement comme appelé en garantie ?",
                  )
                ) {
                  return;
                }
                callMut.mutate();
              }}
            >
              <PhoneCall size={14} />
              Appeler
            </button>
          )}
          <button
            type="button"
            className="btn btn-ghost btn-sm"
            disabled={releaseMut.isPending}
            onClick={() => {
              if (
                !window.confirm(
                  "Libérer cet engagement ? Le plafond disponible sera recalculé.",
                )
              ) {
                return;
              }
              releaseMut.mutate();
            }}
          >
            <Unlock size={14} />
            Libérer
          </button>
        </div>
      )}

      {error && (
        <div className="form-error" style={{ marginTop: 8 }}>
          {error}
        </div>
      )}
    </div>
  );
}
