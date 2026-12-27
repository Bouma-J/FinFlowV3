import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { StrictMode, Suspense, useLayoutEffect, useRef, useState, type ReactNode } from "react";
import { createPortal } from "react-dom";
import { createRoot } from "react-dom/client";
import { BrowserRouter, useLocation, useNavigate } from "react-router-dom";

import App from "@/App";
import { AuthProvider, useAuth } from "@/auth/AuthContext";
import { workspaceElement } from "@/auth/workspaceElement";
import { WORKSPACE_LOCKING, workspaceScope } from "@/auth/idleSession";
import { LoginPage } from "@/pages/LoginPage";
import { ForceChangePasswordPage } from "@/pages/ForceChangePasswordPage";
import { ErrorBoundary } from "@/components/ErrorBoundary";
import "@/styles.css";

function Workspace({ wait, children }: { wait: Promise<void> | null; children: ReactNode }) {
  if (wait) throw wait;
  return children;
}

function SessionApplication() {
  const { sessionExpired, user } = useAuth();
  const location = useLocation();
  const navigate = useNavigate();
  const lastLocation = useRef(location);
  const host = useRef<HTMLDivElement>(null);
  const restorePosition = useRef<(() => void) | null>(null);
  const returning = useRef(false);
  const suspended = useRef<{ wait: Promise<void>; resume: () => void } | null>(null);
  if (sessionExpired) returning.current = true;
  const changePasswordHere = returning.current && Boolean(user?.must_change_password)
    && location.pathname !== "/changer-mot-de-passe";
  const hideWorkspace = sessionExpired || changePasswordHere;
  if (hideWorkspace && !suspended.current) {
    let resume!: () => void;
    const wait = new Promise<void>(resolve => { resume = resolve; });
    suspended.current = { wait, resume };
  }
  if (!hideWorkspace) {
    returning.current = false;
    lastLocation.current = location;
  }
  useLayoutEffect(() => {
    if (hideWorkspace && location.key !== lastLocation.current.key &&
        (location.pathname !== lastLocation.current.pathname || location.search !== lastLocation.current.search ||
          location.hash !== lastLocation.current.hash)) {
      navigate(lastLocation.current, { replace: true, state: lastLocation.current.state });
    }
  }, [location, hideWorkspace, navigate]);
  useLayoutEffect(() => {
    function rememberPosition() {
      if (!workspaceElement.isConnected) return;
      const x = window.scrollX, y = window.scrollY;
      const focused = document.activeElement;
      const containers = Array.from(workspaceElement.querySelectorAll("*"))
        .filter(el => el.scrollTop || el.scrollLeft)
        .map(el => ({ el, top: el.scrollTop, left: el.scrollLeft }));
      const text = focused instanceof HTMLInputElement || focused instanceof HTMLTextAreaElement ? focused : null;
      const start = text?.selectionStart, end = text?.selectionEnd;
      restorePosition.current = () => {
        for (const { el, top, left } of containers) el.scrollTo(left, top);
        window.scrollTo(x, y);
        if (focused instanceof HTMLElement && focused.isConnected) focused.focus({ preventScroll: true });
        if (text?.isConnected && start != null && end != null) text.setSelectionRange(start, end);
      };
    }
    window.addEventListener(WORKSPACE_LOCKING, rememberPosition);
    return () => window.removeEventListener(WORKSPACE_LOCKING, rememberPosition);
  }, []);
  useLayoutEffect(() => {
    if (hideWorkspace) return;
    host.current?.appendChild(workspaceElement);
    suspended.current?.resume();
    suspended.current = null;
    restorePosition.current?.();
    restorePosition.current = null;
    return () => {
      workspaceElement.remove();
    };
  }, [hideWorkspace]);
  const [client] = useState(() => new QueryClient({
    defaultOptions: { queries: { retry: 1, refetchOnWindowFocus: false, staleTime: 30_000 } },
  }));
  return <QueryClientProvider client={client}>
    <div ref={host} style={{ display: "contents" }} />
    {(!sessionExpired || user) && createPortal(
      <Suspense fallback={null}>
        <Workspace wait={hideWorkspace ? suspended.current!.wait : null}><App location={lastLocation.current} /></Workspace>
      </Suspense>, workspaceElement)}
    {sessionExpired && <LoginPage resume />}
    {!sessionExpired && changePasswordHere && <ForceChangePasswordPage resume />}
  </QueryClientProvider>;
}

function ScopedApplication() {
  const { user, activeTenant } = useAuth();
  // Une modification du périmètre ou des droits écarte les anciennes données et le cache.
  return <SessionApplication key={workspaceScope(user, activeTenant)} />;
}

createRoot(document.getElementById("root")!).render(
  <StrictMode>
    <ErrorBoundary>
      <BrowserRouter>
        <AuthProvider>
          <ScopedApplication />
        </AuthProvider>
      </BrowserRouter>
    </ErrorBoundary>
  </StrictMode>,
);
