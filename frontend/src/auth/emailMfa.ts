import { useEffect, useState } from "react";

export type EmailMfaResponse = {
  code: "mfa_email_required";
  destination: string;
  expires_in: number;
  resend_after: number;
};

export type EmailMfaChallenge = {
  destination: string;
  expiresAt: number;
  resendAt: number;
};

export function emailMfaChallenge(data: EmailMfaResponse): EmailMfaChallenge {
  if (!data.destination || !Number.isFinite(data.expires_in) || !Number.isFinite(data.resend_after)) {
    throw new Error("La demande de code par e-mail a échoué. Réessayez.");
  }
  const now = Date.now();
  return {
    destination: data.destination,
    expiresAt: now + data.expires_in * 1000,
    resendAt: now + data.resend_after * 1000,
  };
}

export function useEmailMfaTiming(challenge: EmailMfaChallenge | null) {
  const [now, setNow] = useState(Date.now);
  useEffect(() => {
    if (!challenge) return;
    const timer = window.setInterval(() => {
      const time = Date.now();
      setNow(time);
      if (time >= Math.max(challenge.expiresAt, challenge.resendAt)) window.clearInterval(timer);
    }, 1000);
    setNow(Date.now());
    return () => window.clearInterval(timer);
  }, [challenge]);
  return {
    expired: Boolean(challenge && now >= challenge.expiresAt),
    resendIn: challenge ? Math.max(0, Math.ceil((challenge.resendAt - now) / 1000)) : 0,
  };
}
