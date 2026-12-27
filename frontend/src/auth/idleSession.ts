import type { CurrentUser } from "@/api/types";

/** Les données de travail restent en mémoire. Seules les indications de session sont partagées. */
const ACTIVITY = "finflow_last_activity";
const DEADLINE = "finflow_idle_expires_at";
const NOTICE = "finflow_idle_notice";
export const SIGN_OUT = "finflow_signed_out";
export const SESSION_OWNER = "finflow_session_owner";
export const WORKSPACE_LOCKING = "finflow:workspace-locking";

export type IdlePolicy = {
  idle_timeout_minutes?: number;
  idle_expires_at?: string | null;
  idle_remaining_ms?: number | null;
};

export function workspaceScope(user: CurrentUser | null, tenant: string | null) {
  return JSON.stringify([user?.id, tenant, user?.tenant, user?.data_scope, user?.agency,
    user?.agencies_detail?.map(a => a.id).sort(), user?.is_staff, user?.is_superuser, user?.is_group_level,
    user?.permissions?.slice().sort(), user?.capabilities?.slice().sort(), user?.roles?.slice().sort()]);
}

export function applyIdlePolicy(policy: IdlePolicy) {
  if (typeof policy.idle_timeout_minutes === "number" && policy.idle_timeout_minutes >= 1) {
    localStorage.setItem("finflow_idle_minutes", String(policy.idle_timeout_minutes));
  }
  const ttl = policy.idle_remaining_ms;
  const expires = typeof ttl === "number" && Number.isFinite(ttl)
    ? Date.now() + Math.max(0, ttl)
    : Date.parse(policy.idle_expires_at ?? "");
  if (Number.isFinite(expires)) localStorage.setItem(DEADLINE, String(expires));
}

export function touchSessionActivity() {
  localStorage.setItem(ACTIVITY, String(Date.now()));
}

export function remainingIdleTime() {
  const then = Number(localStorage.getItem(ACTIVITY)) || Date.now();
  const minutes = Number(localStorage.getItem("finflow_idle_minutes")) || 2;
  const server = Number(localStorage.getItem(DEADLINE)) || Infinity;
  return Math.min(then + minutes * 60_000, server) - Date.now();
}

export function clearSessionActivity() {
  for (const key of [ACTIVITY, DEADLINE, "finflow_idle_minutes"]) localStorage.removeItem(key);
}

export function markIdleLogout() { localStorage.setItem(NOTICE, "1"); }
export function peekIdleNotice() { return localStorage.getItem(NOTICE) === "1"; }
export function clearIdleNotice() { localStorage.removeItem(NOTICE); }
