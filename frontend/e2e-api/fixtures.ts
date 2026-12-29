import { expect, test as base } from "@playwright/test";
import { execFile, spawn, type ChildProcess } from "node:child_process";
import { createServer } from "node:net";
import { dirname, join, resolve } from "node:path";
import { setTimeout as delay } from "node:timers/promises";
import { fileURLToPath } from "node:url";
import { promisify } from "node:util";

type RecipeServers = { frontendBaseURL: string; djangoBaseURL?: string };
type Service = { child: ChildProcess; closed: Promise<void>; error?: Error };

const host = "127.0.0.1";
const frontendRoot = resolve(dirname(fileURLToPath(import.meta.url)), "..");
const runFile = promisify(execFile);

async function freePort(): Promise<number> {
  const socket = createServer();
  await new Promise<void>((done, fail) => {
    socket.once("error", fail);
    socket.listen(0, host, done);
  });
  const address = socket.address();
  await new Promise<void>((done, fail) => socket.close(error => error ? fail(error) : done()));
  if (!address || typeof address === "string") throw new Error("Port de recette indisponible.");
  return address.port;
}

function startService(command: string, args: string[], cwd: string, env: NodeJS.ProcessEnv): Service {
  const child = spawn(command, args, { cwd, env, stdio: "inherit", windowsHide: true });
  const service: Service = { child, closed: new Promise(done => child.once("close", () => done())) };
  child.once("error", error => { service.error = error; });
  return service;
}

async function waitForHttp(service: Service, url: string): Promise<void> {
  const deadline = Date.now() + 60_000;
  let reason = "";
  while (Date.now() < deadline) {
    if (service.error) throw service.error;
    if (service.child.exitCode !== null || service.child.signalCode !== null) {
      throw new Error(`Le service de recette s’est arrêté avant de répondre sur ${url}.`);
    }
    try {
      const response = await fetch(url, { signal: AbortSignal.timeout(3000) });
      await response.body?.cancel();
      if (response.ok) return;
      reason = `HTTP ${response.status}`;
    } catch (error) {
      reason = String(error);
    }
    await delay(250);
  }
  throw new Error(`Le service de recette ne répond pas sur ${url} (${reason}).`);
}

async function stopService(service: Service): Promise<void> {
  const { child, closed } = service;
  if (!child.pid || child.exitCode !== null || child.signalCode !== null) return;
  if (process.platform === "win32") {
    // Le lanceur Python du venv Windows démarre un processus enfant.
    try {
      await runFile("taskkill", ["/pid", String(child.pid), "/t", "/f"], { windowsHide: true });
    } catch (error) {
      if (child.exitCode === null && child.signalCode === null) throw error;
    }
    await closed;
    return;
  }
  child.kill("SIGTERM");
  const force = setTimeout(() => child.kill("SIGKILL"), 5000);
  try {
    await closed;
  } finally {
    clearTimeout(force);
  }
}

export const test = base.extend<{ recipeServers: RecipeServers }>({
  recipeServers: async ({}, use) => {
    if (process.env.FINFLOW_SMOKE_MANAGED_SERVERS !== "1") {
      await use({
        frontendBaseURL: process.env.FINFLOW_API_BASE_URL || "http://127.0.0.1:5174",
        djangoBaseURL: process.env.FINFLOW_SMOKE_DJANGO_BASE_URL,
      });
      return;
    }
    const python = process.env.FINFLOW_SMOKE_PYTHON;
    if (!python) throw new Error("L’interpréteur Python de recette est requis.");
    // Les scénarios partagent la base de recette. Un processus Django par scénario
    // isole son cache de limitation de débit tout en appliquant les seuils habituels.
    const apiPort = await freePort();
    const djangoBaseURL = `http://${host}:${apiPort}`;
    const services: Service[] = [];
    try {
      const django = startService(python, ["manage.py", "runserver", `${host}:${apiPort}`, "--noreload"],
        resolve(frontendRoot, "../backend"), process.env);
      services.push(django);
      await waitForHttp(django, djangoBaseURL + "/api/v1/tenants/branding/?code=FIL01");
      const port = await freePort();
      const frontendBaseURL = `http://${host}:${port}`;
      const vite = startService(process.execPath, [join(frontendRoot, "node_modules/vite/bin/vite.js"),
        "--host", host, "--port", String(port), "--strictPort"], frontendRoot,
        { ...process.env, VITE_API_TARGET: djangoBaseURL });
      services.push(vite);
      await waitForHttp(vite, frontendBaseURL + "/login");
      await use({ frontendBaseURL, djangoBaseURL });
    } finally {
      await Promise.all(services.map(stopService));
    }
  },
  baseURL: async ({ recipeServers }, use) => use(recipeServers.frontendBaseURL),
});

export { expect };
