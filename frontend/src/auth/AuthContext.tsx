import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useRef,
  useState,
  type ReactNode,
} from "react";
import axios from "axios";

import { api, authenticatedProfile, blockWorkspaceRequests, closeSession, revokeSession, SESSION_EXPIRED, tokenStore } from "@/api/client";
import type { CurrentUser } from "@/api/types";
import { emailMfaChallenge, type EmailMfaChallenge, type EmailMfaResponse } from "@/auth/emailMfa";
import {
  clearSessionActivity,
  markIdleLogout,
  applyIdlePolicy, clearIdleNotice, peekIdleNotice, remainingIdleTime, SESSION_OWNER, SIGN_OUT,
  WORKSPACE_LOCKING, workspaceScope, type IdlePolicy,
  touchSessionActivity,
} from "@/auth/idleSession";
import { rememberLoginTenantCode } from "@/hooks/brandingTheme";

export class MfaRequiredError extends Error {
  code = "mfa_required" as const;
  constructor(message = "Code MFA requis.") {
    super(message);
    this.name = "MfaRequiredError";
  }
}

export class MfaInvalidError extends Error {
  code = "mfa_invalid" as const;
  constructor(message = "Code MFA invalide.") {
    super(message);
    this.name = "MfaInvalidError";
  }
}

type LoginResult =
  | { step: "email"; challenge: EmailMfaChallenge }
  | { step: "enrollment"; secret: string }
  | { step: "authenticated"; mustChangePassword: boolean; user: CurrentUser | null };

type LoginResponse =
  | EmailMfaResponse
  | { code: "mfa_enrollment_required"; secret: string }
  | ({ access: string; refresh: string; must_change_password?: boolean } & IdlePolicy);

interface AuthContextValue {
  user: CurrentUser | null;
  loading: boolean;
  login: (
    username: string,
    password: string,
    otp?: string,
  ) => Promise<LoginResult>;
  logout: () => Promise<void>;
  sessionExpired: boolean;
  refreshUser: () => Promise<void>;
  markPasswordChanged: () => void;
  activeTenant: string | null;
  setActiveTenant: (tenantId: string | null) => void;
}

const AuthContext = createContext<AuthContextValue | undefined>(undefined);

function raiseAuthError(err: unknown): never {
  if (axios.isAxiosError(err)) {
    // L'API enveloppe les erreurs sous { success, errors: … }.
    const payload = err.response?.data as
      | { detail?: unknown; code?: string; errors?: { detail?: unknown; code?: string } }
      | undefined;
    const nested = payload?.errors;
    const detail = nested?.detail ?? payload?.detail;
    const code =
      (typeof detail === "object" && detail && "code" in detail
        ? (detail as { code?: string }).code
        : undefined) ||
      nested?.code ||
      payload?.code;
    if (code === "mfa_required" || err.response?.status === 401) {
      if (
        code === "mfa_required" ||
        (typeof detail === "object" &&
          detail &&
          (detail as { code?: string }).code === "mfa_required")
      ) {
        throw new MfaRequiredError(
          typeof detail === "object" && detail && "detail" in detail
            ? String((detail as { detail: string }).detail)
            : "Code MFA requis.",
        );
      }
      if (code === "mfa_invalid") {
        throw new MfaInvalidError();
      }
    }
    if (code === "mfa_invalid") throw new MfaInvalidError();
    const status = err.response?.status;
    if (status === 503 && typeof detail === "string") {
      throw new Error(detail);
    }
    if (status && status >= 500) {
      throw new Error(
        "Le serveur d'authentification a échoué. Réessayez dans un instant.",
      );
    }
    if (status === 429) {
      const wait = Number(err.response?.headers?.["retry-after"]);
      throw new Error(
        Number.isFinite(wait) && wait > 0
          ? `Trop de tentatives. Réessayez dans ${Math.ceil(wait)} s.`
          : "Trop de tentatives. Patientez avant de réessayer.",
      );
    }
    if (status === 401) {
      throw new Error("Identifiants invalides.");
    }
  }
  throw err instanceof Error ? err : new Error("Identifiants invalides.");
}

export function AuthProvider({ children }: { children: ReactNode }) {
  const [user, setUser] = useState<CurrentUser | null>(null);
  const [sessionExpired, setSessionExpired] = useState(false);
  const [loading, setLoading] = useState(true);
  const [activeTenant, setActiveTenantState] = useState<string | null>(
    tokenStore.getTenant(),
  );

  const applyUserTenant = useCallback((data: CurrentUser) => {
    // Filiale : la filiale de l'utilisateur est le scope unique — l'envoyer
    // systématiquement en X-Tenant-Id (même si le middleware JWT ne l'a pas vu).
    if (!data.is_group_level && data.tenant) {
      tokenStore.setTenant(data.tenant);
      setActiveTenantState(data.tenant);
      if (data.tenant_branding?.code) {
        rememberLoginTenantCode(data.tenant_branding.code);
      }
    }
  }, []);

  const frozen = useRef(false);
  const currentUser = useRef(user);
  currentUser.current = user;
  const currentScope = useRef("");
  currentScope.current = workspaceScope(user, activeTenant);
  const generation = useRef(0);

  const discardWorkspace = useCallback(() => {
    generation.current++;
    frozen.current = false;
    blockWorkspaceRequests(false);
    for (const key of Object.keys(sessionStorage)) {
      if (key.startsWith("finflow-guarantee-draft:")) sessionStorage.removeItem(key);
    }
    setUser(null);
    setActiveTenantState(null);
    setSessionExpired(false);
    setLoading(false);
  }, []);

  const expireForInactivity = useCallback((revoke = true) => {
    if (frozen.current) return;
    generation.current++;
    frozen.current = true;
    window.dispatchEvent(new Event(WORKSPACE_LOCKING));
    blockWorkspaceRequests(true);
    const access = tokenStore.getAccess();
    markIdleLogout();
    tokenStore.clearTokens();
    setSessionExpired(true);
    setLoading(false);
    if (access && revoke) void revokeSession(access);
  }, []);

  const loadProfile = useCallback(async () => {
    const stamp = generation.current;
    try {
      const { data } = await api.get<CurrentUser & IdlePolicy>("/users/me/");
      if (generation.current !== stamp || frozen.current) return;
      localStorage.setItem(SESSION_OWNER, data.id);
      applyIdlePolicy(data);
      setUser(data);
      applyUserTenant(data);
    } catch {
      if (generation.current === stamp && !frozen.current && !currentUser.current) {
        expireForInactivity(false);
      }
    } finally {
      setLoading(false);
    }
  }, [applyUserTenant, expireForInactivity]);

  const refreshUser = loadProfile;
  const markPasswordChanged = useCallback(() => {
    setUser(prev => prev ? { ...prev, must_change_password: false } : prev);
  }, []);

  const logout = useCallback(async () => {
    const access = tokenStore.getAccess();
    const refresh = tokenStore.getRefresh();
    const closing = access && refresh ? closeSession(access, refresh) : null;
    clearIdleNotice();
    localStorage.removeItem(SESSION_OWNER);
    localStorage.setItem(SIGN_OUT, crypto.randomUUID ? crypto.randomUUID() : String(Date.now()));
    tokenStore.clear();
    clearSessionActivity();
    discardWorkspace();
    await closing;
  }, [discardWorkspace]);

  useEffect(() => {
    const expire = () => expireForInactivity();
    window.addEventListener(SESSION_EXPIRED, expire);
    if (peekIdleNotice() || (tokenStore.getAccess() && remainingIdleTime() <= 0)) {
      expireForInactivity();
    } else if (tokenStore.getAccess()) {
      if (!localStorage.getItem("finflow_last_activity")) touchSessionActivity();
      void loadProfile();
    } else {
      setLoading(false);
    }
    return () => window.removeEventListener(SESSION_EXPIRED, expire);
  }, [expireForInactivity, loadProfile]);

  const login = useCallback(
    async (username: string, password: string, otp?: string): Promise<LoginResult> => {
      const stamp = generation.current;
      try {
        const body: Record<string, string> = { username, password };
        if (otp) body.otp = otp;
        const { data } = await api.post<LoginResponse>("/auth/token/", body);
        if (stamp !== generation.current) throw new Error("La session a changé. Recommencez la connexion.");
        if ("code" in data) {
          if (data.code === "mfa_email_required") {
            return { step: "email", challenge: emailMfaChallenge(data) };
          }
          if (data.code === "mfa_enrollment_required" && data.secret) {
            return { step: "enrollment", secret: data.secret };
          }
          throw new Error("L’initialisation du second facteur a échoué. Recommencez la connexion.");
        }
        if (!data.access || !data.refresh) throw new Error("La session n’a pas pu être ouverte.");
        const profile = await authenticatedProfile(data.access);
        const owner = currentUser.current?.id ?? localStorage.getItem(SESSION_OWNER);
        if (stamp !== generation.current || (frozen.current && owner && profile.id !== owner)) {
          void revokeSession(data.access);
          throw new Error("Utilisez le compte d’origine pour reprendre le travail en cours.");
        }
        localStorage.setItem(SESSION_OWNER, profile.id);
        clearIdleNotice();
        clearSessionActivity();
        applyIdlePolicy(data);
        applyIdlePolicy(profile);
        touchSessionActivity();
        frozen.current = false;
        const tenant = profile.is_group_level ? tokenStore.getTenant() : profile.tenant;
        blockWorkspaceRequests(false, currentScope.current === workspaceScope(profile, tenant));
        tokenStore.set(data.access, data.refresh);
        setUser(profile);
        setActiveTenantState(tenant);
        applyUserTenant(profile);
        setLoading(false);
        setSessionExpired(false);
        return {
          step: "authenticated",
          mustChangePassword: Boolean(data.must_change_password ?? profile.must_change_password),
          user: profile,
        };
      } catch (err) {
        return raiseAuthError(err);
      }
    },
    [applyUserTenant],
  );

  useEffect(() => {
    if (!user || sessionExpired) return;
    let pending = false;
    let inFlight = false;
    let nextSend = 0;
    let wrote = 0;
    const stamp = generation.current;
    const checkExpiry = () => {
      if (remainingIdleTime() <= 0) expireForInactivity();
      return frozen.current;
    };
    const send = async () => {
      if (checkExpiry() || !pending || inFlight || Date.now() < nextSend) return;
      pending = false;
      inFlight = true;
      nextSend = Date.now() + 8_000;
      try {
        const { data } = await api.post<IdlePolicy>("/auth/session/activity/", {});
        if (generation.current === stamp && !frozen.current) applyIdlePolicy(data);
      } catch {
        // Une requête périodique ou une erreur réseau ne prolonge jamais le délai serveur.
      } finally {
        inFlight = false;
      }
    };
    const activity = (event: Event) => {
      if (!event.isTrusted) return;
      if (checkExpiry()) {
        event.stopImmediatePropagation();
        if (event.cancelable) event.preventDefault();
        return;
      }
      if (Date.now() - wrote >= 750) {
        touchSessionActivity();
        wrote = Date.now();
      }
      pending = true;
      void send();
    };
    const events = ["pointerdown", "pointermove", "keydown", "wheel", "touchstart", "input"] as const;
    for (const event of events) window.addEventListener(event, activity, { capture: true, passive: false });
    const timer = window.setInterval(() => { if (!checkExpiry()) void send(); }, 1000);
    const visible = () => { if (document.visibilityState === "visible") checkExpiry(); };
    document.addEventListener("visibilitychange", visible);
    window.addEventListener("pageshow", visible);
    return () => {
      for (const event of events) window.removeEventListener(event, activity, true);
      window.clearInterval(timer);
      document.removeEventListener("visibilitychange", visible);
      window.removeEventListener("pageshow", visible);
    };
  }, [user?.id, sessionExpired, expireForInactivity]);

  useEffect(() => {
    const onStorage = (event: StorageEvent) => {
      if (event.key === SIGN_OUT || event.key === null) {
        discardWorkspace();
        return;
      }
      if (peekIdleNotice()) {
        expireForInactivity(false);
        return;
      }
      if (event.key === "finflow_tenant" && !frozen.current) setActiveTenantState(tokenStore.getTenant());
      if (event.key !== "finflow_access") return;
      const access = tokenStore.getAccess();
      if (!access) {
        if (!frozen.current) discardWorkspace();
        return;
      }
      const original = currentUser.current?.id;
      const owner = localStorage.getItem(SESSION_OWNER);
      if (!frozen.current && original && original === owner) return; // rotation du jeton
      // Un autre compte ne reçoit jamais l'écran ni les requêtes du titulaire précédent.
      if (original && owner !== original) {
        discardWorkspace();
        window.location.replace("/login");
        return;
      }
      const stamp = generation.current;
      void authenticatedProfile(access).then(profile => {
        if (stamp !== generation.current || access !== tokenStore.getAccess()) return;
        if (original && profile.id !== original) {
          discardWorkspace();
          window.location.replace("/login");
          return;
        }
        frozen.current = false;
        const tenant = profile.is_group_level ? tokenStore.getTenant() : profile.tenant;
        blockWorkspaceRequests(false, currentScope.current === workspaceScope(profile, tenant));
        applyIdlePolicy(profile);
        setSessionExpired(false);
        setUser(profile);
        setActiveTenantState(tokenStore.getTenant());
        applyUserTenant(profile);
      }).catch(() => { if (access === tokenStore.getAccess()) expireForInactivity(false); });
    };
    window.addEventListener("storage", onStorage);
    return () => window.removeEventListener("storage", onStorage);
  }, [applyUserTenant, discardWorkspace, expireForInactivity]);

  const setActiveTenant = useCallback((tenantId: string | null) => {
    tokenStore.setTenant(tenantId);
    setActiveTenantState(tenantId);
  }, []);

  const value = useMemo(
    () => ({
      user,
      loading,
      login,
      logout,
      sessionExpired,
      refreshUser,
      markPasswordChanged,
      activeTenant,
      setActiveTenant,
    }),
    [
      user,
      loading,
      login,
      logout,
      sessionExpired,
      refreshUser,
      markPasswordChanged,
      activeTenant,
      setActiveTenant,
    ],
  );

  return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>;
}

// eslint-disable-next-line react-refresh/only-export-components
export function useAuth() {
  const ctx = useContext(AuthContext);
  if (!ctx) throw new Error("useAuth doit être utilisé dans un AuthProvider.");
  return ctx;
}
