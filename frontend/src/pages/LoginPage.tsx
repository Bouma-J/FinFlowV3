import { Building2, KeyRound, Lock, LogIn, User } from "lucide-react";
import { useEffect, useState, type FormEvent } from "react";
import {
  Navigate,
  useNavigate,
  useParams,
  useSearchParams,
} from "react-router-dom";

import {
  MfaInvalidError,
  MfaRequiredError,
  useAuth,
} from "@/auth/AuthContext";
import { clearIdleNotice, peekIdleNotice } from "@/auth/idleSession";
import { useEmailMfaTiming, type EmailMfaChallenge } from "@/auth/emailMfa";
import { homePath } from "@/auth/routePerms";
import { MfaEnrollmentKey } from "@/components/MfaEnrollmentKey";
import { MfaEmailFields } from "@/components/MfaEmailFields";
import {
  applyTenantTheme,
  readRememberedLoginTenantCode,
  rememberLoginTenantCode,
  usePublicTenantBranding,
} from "@/hooks/useTenantBranding";

function initialTenantCode(
  routeCode?: string,
  queryCode?: string | null,
): string {
  return (
    (routeCode || "").trim() ||
    (queryCode || "").trim() ||
    readRememberedLoginTenantCode() ||
    ""
  ).toUpperCase();
}

type MfaStep =
  | { kind: "verify" }
  | { kind: "enroll"; secret: string }
  | { kind: "email"; challenge: EmailMfaChallenge };

export function LoginPage({ resume = false }: { resume?: boolean }) {
  const { user, login, logout } = useAuth();
  const navigate = useNavigate();
  const { tenantCode: routeCode } = useParams<{ tenantCode?: string }>();
  const [searchParams] = useSearchParams();
  const [tenantCode, setTenantCode] = useState(() =>
    initialTenantCode(routeCode, searchParams.get("filiale")),
  );
  const [username, setUsername] = useState(resume ? user?.username ?? "" : "");
  const [password, setPassword] = useState("");
  const [otp, setOtp] = useState("");
  const [mfaStep, setMfaStep] = useState<MfaStep | null>(null);
  const emailTiming = useEmailMfaTiming(mfaStep?.kind === "email" ? mfaStep.challenge : null);
  const [error, setError] = useState<string | null>(null);
  const [idleNotice] = useState(peekIdleNotice);
  const [submitting, setSubmitting] = useState(false);

  const {
    branding,
    logoUrl,
    tenantName,
    tenantCode: resolvedCode,
    notFound,
  } = usePublicTenantBranding(tenantCode);

  useEffect(() => {
    if (!tenantCode.trim()) {
      applyTenantTheme(null);
    }
  }, [tenantCode]);

  useEffect(() => {
    if (routeCode && routeCode.trim().toUpperCase() !== tenantCode) {
      setTenantCode(routeCode.trim().toUpperCase());
    }
  }, [routeCode]); // eslint-disable-line react-hooks/exhaustive-deps

  if (user && !resume) {
    return (
      <Navigate
        to={user.must_change_password ? "/changer-mot-de-passe" : homePath(user)}
        replace
      />
    );
  }

  async function authenticate(code?: string) {
    if (submitting) return;
    setError(null);
    if (!resume) clearIdleNotice();
    setSubmitting(true);
    try {
      if (resolvedCode) {
        rememberLoginTenantCode(resolvedCode);
      } else if (tenantCode.trim()) {
        rememberLoginTenantCode(tenantCode);
      }
      const result = await login(username, password, code);
      if (result.step === "email") {
        setMfaStep({ kind: "email", challenge: result.challenge });
        setOtp("");
        return;
      }
      if (result.step === "enrollment") {
        setMfaStep({ kind: "enroll", secret: result.secret });
        setOtp("");
        return;
      }
      if (resume) return;
      navigate(
        result.mustChangePassword
          ? "/changer-mot-de-passe"
          : homePath(result.user),
        { replace: true },
      );
    } catch (err) {
      if (err instanceof MfaRequiredError) {
        setMfaStep({ kind: "verify" });
        setOtp("");
        setError(null);
      } else if (err instanceof MfaInvalidError) {
        setOtp("");
        setError(mfaStep?.kind === "email" ? "Code invalide ou expiré. Vérifiez le dernier e-mail reçu." : "Code MFA invalide.");
      } else {
        setError(
          err instanceof Error ? err.message : "Identifiants invalides.",
        );
        if (mfaStep?.kind !== "email") setMfaStep(null);
        setOtp("");
      }
    } finally {
      setSubmitting(false);
    }
  }

  function handleSubmit(event: FormEvent) {
    event.preventDefault();
    if (!emailTiming.expired) void authenticate(mfaStep ? otp : undefined);
  }

  const subtitle = branding
    ? `Connexion — ${tenantName}`
    : "Gestion des dossiers de crédit — Thuin Tech";
  const mfaAction = mfaStep?.kind === "enroll" ? "Activer et se connecter" : "Valider le code";

  return (
    <div className="login-screen">
      <div className="login-card">
        <div className="login-brand">
          <img
            src={logoUrl}
            alt={branding ? tenantName : "Thuin Tech"}
            className={branding?.logo_url ? "has-tenant-logo" : undefined}
          />
          <h1>FIN_FLOW</h1>
          <p>{subtitle}</p>
          {resolvedCode && (
            <span className="login-tenant-chip">{resolvedCode}</span>
          )}
        </div>
        {(idleNotice || resume) && (
          <div className="notice-warning" role="status">Session expirée. Reconnectez-vous pour reprendre votre travail.</div>
        )}
        <form onSubmit={handleSubmit} className="login-form">
          {!mfaStep ? (
            <>
              {!resume && <label className="field">
                <span>Code filiale</span>
                <div className="input-icon">
                  <Building2 />
                  <input
                    value={tenantCode}
                    onChange={(e) =>
                      setTenantCode(e.target.value.toUpperCase())
                    }
                    onBlur={() => {
                      const code = tenantCode.trim().toUpperCase();
                      setTenantCode(code);
                      if (code) rememberLoginTenantCode(code);
                    }}
                    placeholder="ex. FIL01"
                    autoComplete="organization"
                  />
                </div>
                <span className="field-hint">
                  Adapte le logo et les couleurs à votre filiale. Laissez vide
                  pour la charte Groupe / Thuin Tech.
                </span>
                {notFound && tenantCode.trim() && (
                  <span className="field-hint login-branding-warn">
                    Filiale introuvable ou inactive — charte par défaut affichée.
                  </span>
                )}
              </label>}
              <label className="field">
                <span>Identifiant</span>
                <div className="input-icon">
                  <User />
                  <input
                    value={username}
                    readOnly={submitting || (resume && Boolean(user?.username))}
                    autoComplete="username"
                    onChange={(e) => setUsername(e.target.value)}
                    placeholder="votre identifiant"
                    autoFocus={!tenantCode}
                    required
                  />
                </div>
              </label>
              <label className="field">
                <span>Mot de passe</span>
                <div className="input-icon">
                  <Lock />
                  <input
                    type="password"
                    value={password}
                    readOnly={submitting}
                    autoComplete="current-password"
                    autoFocus={resume}
                    onChange={(e) => setPassword(e.target.value)}
                    placeholder="••••••••"
                    required
                  />
                </div>
              </label>
            </>
          ) : mfaStep.kind === "email" ? (
            <MfaEmailFields
              challenge={mfaStep.challenge}
              {...emailTiming}
              busy={submitting}
              otp={otp}
              onChange={setOtp}
              onResend={() => void authenticate()}
            />
          ) : (
            <>
              {mfaStep.kind === "enroll" && (
                <>
                  <p>Votre compte exige un second facteur. Configurez votre application, puis saisissez son code à six chiffres.</p>
                  <MfaEnrollmentKey secret={mfaStep.secret} />
                </>
              )}
              <label className="field">
                <span>Code MFA (application d’authentification)</span>
                <div className="input-icon">
                  <KeyRound />
                  <input
                    value={otp}
                    onChange={(e) => setOtp(e.target.value)}
                    placeholder="123456"
                    inputMode="numeric"
                    pattern="[0-9]{6}"
                    maxLength={6}
                    autoComplete="one-time-code"
                    autoFocus
                    required
                  />
                </div>
              </label>
            </>
          )}
          {error && <div className="form-error" role="alert">{error}</div>}
          <button className="btn btn-primary btn-block" disabled={submitting || emailTiming.expired}>
            <LogIn />
            {submitting ? "Connexion…" : mfaStep ? mfaAction : resume ? "Reprendre ma session" : "Se connecter"}
          </button>
          {mfaStep && (
            <button
              type="button"
              disabled={submitting}
              className="btn btn-ghost btn-block"
              onClick={() => {
                setMfaStep(null);
                setOtp("");
                setPassword("");
                setError(null);
              }}
            >
              Retour
            </button>
          )}
        </form>
        {resume && <button type="button" className="btn btn-ghost btn-block" disabled={submitting}
          onClick={() => { void logout(); navigate("/login", { replace: true }); }}>
          Quitter et changer de compte
        </button>}
      </div>
    </div>
  );
}
