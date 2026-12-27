import type { EmailMfaChallenge } from "@/auth/emailMfa";

type Props = {
  challenge: EmailMfaChallenge;
  expired: boolean;
  resendIn: number;
  busy: boolean;
  otp: string;
  onChange: (value: string) => void;
  onResend: () => void;
};

export function MfaEmailFields({ challenge, expired, resendIn, busy, otp, onChange, onResend }: Props) {
  const expiry = new Date(challenge.expiresAt).toLocaleTimeString("fr-FR");
  return (
    <>
      <p role="status">
        {expired
          ? "Ce code a expiré. Demandez un nouveau code."
          : <>Un code à six chiffres a été envoyé à <strong>{challenge.destination}</strong>. Il expire à {expiry}.</>}
      </p>
      <label className="field">
        <span>Code reçu par e-mail</span>
        <input
          value={otp}
          onChange={event => onChange(event.target.value)}
          inputMode="numeric"
          pattern="[0-9]{6}"
          maxLength={6}
          autoComplete="one-time-code"
          disabled={expired}
          readOnly={busy}
          autoFocus
          required
        />
      </label>
      <button type="button" className="btn btn-ghost" disabled={busy || resendIn > 0} onClick={onResend}>
        {resendIn > 0 ? `Renvoyer le code dans ${resendIn} s` : "Renvoyer le code"}
      </button>
    </>
  );
}
