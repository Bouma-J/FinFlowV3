import { useState, type FormEvent } from "react";
import { api, tokenStore } from "@/api/client";
import { useAuth } from "@/auth/AuthContext";
import {
  emailMfaChallenge,
  useEmailMfaTiming,
  type EmailMfaChallenge,
  type EmailMfaResponse,
} from "@/auth/emailMfa";
import { MfaEnrollmentKey } from "@/components/MfaEnrollmentKey";
import { MfaEmailFields } from "@/components/MfaEmailFields";
import { Card } from "@/components/ui";
import { apiErrorMessage } from "@/utils/apiError";

type SetupStep =
  | { kind: "application"; secret: string }
  | { kind: "email"; challenge: EmailMfaChallenge };

export function ProfileMfa() {
  const { user, refreshUser } = useAuth();
  const [step, setStep] = useState<SetupStep | null>(null);
  const [otp, setOtp] = useState("");
  const [password, setPassword] = useState("");
  const [disabling, setDisabling] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const emailMethod = user?.mfa_method === "EMAIL";
  const emailTiming = useEmailMfaTiming(step?.kind === "email" ? step.challenge : null);
  const awaitingCode = Boolean(step) || (disabling && !emailMethod);

  function clearForm() {
    setStep(null);
    setPassword("");
    setOtp("");
    setDisabling(false);
    setError("");
  }

  async function handleMfa(action: "request" | "confirm") {
    if (busy) return;
    setBusy(true);
    setError("");
    try {
      if (action === "request") {
        const { data } = await api.post<EmailMfaResponse | { secret: string }>(
          disabling ? "/auth/mfa/disable/" : "/auth/mfa/setup/",
          disabling ? { password } : undefined,
        );
        if ("code" in data && data.code === "mfa_email_required") {
          setStep({ kind: "email", challenge: emailMfaChallenge(data) });
        } else if ("secret" in data && data.secret && !emailMethod && !disabling) {
          setStep({ kind: "application", secret: data.secret });
        } else {
          setError("La demande de second facteur a échoué. Réessayez.");
        }
        setOtp("");
        return;
      }
      const { data } = await api.post<{ access?: string; refresh?: string }>(
        disabling ? "/auth/mfa/disable/" : "/auth/mfa/confirm/",
        disabling ? { password, otp } : { otp },
      );
      if (data.access && data.refresh) tokenStore.set(data.access, data.refresh);
      clearForm();
      await refreshUser();
    } catch (cause) {
      setError(apiErrorMessage(cause, "L’opération a échoué. Vérifiez les informations saisies."));
    } finally {
      setBusy(false);
    }
  }

  function submit(event: FormEvent) {
    event.preventDefault();
    if (!emailTiming.expired) void handleMfa(awaitingCode ? "confirm" : "request");
  }

  if (!user) return null;
  const canDisable = user.mfa_enabled && !user.mfa_required;
  const initialAction = emailMethod ? "Envoyer le code par e-mail" : "Configurer le second facteur";
  const confirmAction = disabling ? "Confirmer la désactivation" : "Confirmer l’activation";

  return <Card title="Authentification à deux facteurs">
    <p role="status">{user.mfa_enabled ? "Activée sur ce compte." : user.mfa_reenrollment_pending ? "La nouvelle méthode doit être confirmée." : "Désactivée sur ce compte."}</p>
    <p>{emailMethod ? "Lorsqu’un code est demandé, vous le recevez par e-mail." : "Lorsqu’un code est demandé, ouvrez votre application d’authentification."}</p>
    {user.mfa_required && <p>Le second facteur est obligatoire pour ce compte.</p>}
    {canDisable && !disabling && (
      <button type="button" className="btn btn-ghost" onClick={() => setDisabling(true)}>Désactiver le second facteur</button>
    )}
    {(!user.mfa_enabled || (canDisable && disabling)) && (
      <form className="inline-form" onSubmit={submit}>
        {step?.kind === "application" && <MfaEnrollmentKey secret={step.secret} />}
        {disabling && <label className="field"><span>Mot de passe du compte</span>
          <input type="password" value={password} readOnly={busy || step?.kind === "email"} onChange={e => setPassword(e.target.value)} autoComplete="current-password" required />
        </label>}
        {step?.kind === "email" ? (
          <MfaEmailFields
            challenge={step.challenge}
            {...emailTiming}
            busy={busy}
            otp={otp}
            onChange={setOtp}
            onResend={() => void handleMfa("request")}
          />
        ) : awaitingCode && <label className="field"><span>Code de l’application d’authentification</span>
          <input value={otp} onChange={e => setOtp(e.target.value)} inputMode="numeric" autoComplete="one-time-code" pattern="[0-9]{6}" maxLength={6} required />
        </label>}
        {error && <p className="form-error" role="alert">{error}</p>}
        <div className="row-actions">
          <button className="btn btn-primary" disabled={busy || emailTiming.expired}>{awaitingCode ? confirmAction : initialAction}</button>
          {(step || disabling) && <button type="button" className="btn btn-ghost" disabled={busy} onClick={clearForm}>Annuler</button>}
        </div>
      </form>
    )}
  </Card>;
}
