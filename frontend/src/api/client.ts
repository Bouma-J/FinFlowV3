import axios, {
  AxiosError,
  type AxiosInstance,
  type InternalAxiosRequestConfig,
} from "axios";
import type { CurrentUser } from "@/api/types";

const BASE_URL = import.meta.env.VITE_API_BASE_URL || "/api/v1";

const ACCESS_KEY = "finflow_access";
const REFRESH_KEY = "finflow_refresh";
const TENANT_KEY = "finflow_tenant";

export const tokenStore = {
  getAccess: () => localStorage.getItem(ACCESS_KEY),
  getRefresh: () => localStorage.getItem(REFRESH_KEY),
  getTenant: () => localStorage.getItem(TENANT_KEY),
  set: (access: string, refresh: string) => {
    localStorage.setItem(ACCESS_KEY, access);
    localStorage.setItem(REFRESH_KEY, refresh);
  },
  setAccess: (access: string) => localStorage.setItem(ACCESS_KEY, access),
  setTenant: (tenantId: string | null) => {
    if (tenantId) localStorage.setItem(TENANT_KEY, tenantId);
    else localStorage.removeItem(TENANT_KEY);
  },
  clear: () => {
    localStorage.removeItem(ACCESS_KEY);
    localStorage.removeItem(REFRESH_KEY);
    localStorage.removeItem(TENANT_KEY);
  },
  clearTokens: () => {
    localStorage.removeItem(ACCESS_KEY);
    localStorage.removeItem(REFRESH_KEY);
  },
};

export const api: AxiosInstance = axios.create({ baseURL: BASE_URL });
export const SESSION_EXPIRED = "finflow:session-expired";
let locked = false;
let waitingForLogin: Promise<boolean> | undefined;
let finishLogin: ((resume: boolean) => void) | undefined;

export function blockWorkspaceRequests(value: boolean, resumeReads = false) {
  locked = value;
  if (value) {
    waitingForLogin ??= new Promise(resolve => { finishLogin = resolve; });
  } else {
    finishLogin?.(resumeReads);
    waitingForLogin = undefined;
    finishLogin = undefined;
  }
}

// La reprise vérifie l'identité avant de publier les nouveaux jetons aux autres onglets.
export async function authenticatedProfile(access: string) {
  const { data } = await axios.get<CurrentUser>(`${BASE_URL}/users/me/`, {
    headers: { Authorization: `Bearer ${access}` },
  });
  return data;
}

export function revokeSession(access: string) {
  return axios.post(`${BASE_URL}/auth/session/lock/`, {}, {
    headers: { Authorization: `Bearer ${access}` },
  }).catch(() => undefined);
}

export function closeSession(access: string, refresh: string) {
  return axios.post(`${BASE_URL}/auth/logout/`, { refresh }, {
    headers: { Authorization: `Bearer ${access}` },
  }).catch(() => undefined);
}

api.interceptors.request.use(async (config: InternalAxiosRequestConfig) => {
  if (config.url === "/auth/token/" || config.url === "/tenants/branding/") return config;
  if (locked && (config.method !== "get" || !(await waitingForLogin))) {
    throw new axios.CanceledError("Session verrouillée.");
  }
  const token = tokenStore.getAccess();
  if (token) config.headers.Authorization = `Bearer ${token}`;
  const tenant = tokenStore.getTenant();
  // En-tête permettant à un utilisateur Groupe de cibler une filiale
  if (tenant) config.headers["X-Tenant-Id"] = tenant;
  return config;
});

let refreshing: Promise<string> | null = null;

async function refreshAccessToken(): Promise<string> {
  const refresh = tokenStore.getRefresh();
  if (!refresh) throw new Error("Aucun jeton de rafraîchissement.");
  const { data } = await axios.post(`${BASE_URL}/auth/token/refresh/`, {
    refresh,
  });
  if (locked || tokenStore.getRefresh() !== refresh) throw new axios.CanceledError("Session remplacée.");
  if (data.refresh) {
    tokenStore.set(data.access, data.refresh);
  } else {
    tokenStore.setAccess(data.access);
  }
  return data.access;
}

api.interceptors.response.use(
  (response) => response,
  async (error: AxiosError) => {
    const original = error.config as InternalAxiosRequestConfig & {
      _retry?: boolean;
    };
    if (locked && !axios.isCancel(error) && original?.method === "get" && original.url !== "/tenants/branding/") {
      return api(original);
    }
    if (
      error.response?.status === 401 &&
      original &&
      !original._retry &&
      original.url !== "/auth/token/" &&
      !original.url?.includes("/auth/logout/") &&
      !locked && original.headers.Authorization === `Bearer ${tokenStore.getAccess()}` &&
      tokenStore.getRefresh()
    ) {
      original._retry = true;
      const access = tokenStore.getAccess();
      const body = error.response?.data as { errors?: {code?: string}; code?: string } | undefined;
      if ((body?.errors?.code ?? body?.code) === "session_idle_expired") {
        window.dispatchEvent(new Event(SESSION_EXPIRED));
        if (locked && original.method === "get") return api(original);
        return Promise.reject(error);
      }
      try {
        refreshing = refreshing ?? refreshAccessToken();
        const newToken = await refreshing;
        refreshing = null;
        original.headers.Authorization = `Bearer ${newToken}`;
        return api(original);
      } catch (e) {
        refreshing = null;
        if (axios.isAxiosError(e) && e.response?.status === 401 && tokenStore.getAccess() === access) {
          window.dispatchEvent(new Event(SESSION_EXPIRED));
          if (locked && original.method === "get") return api(original);
        }
        return Promise.reject(e);
      }
    }
    return Promise.reject(error);
  },
);
