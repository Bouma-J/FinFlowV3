import { spawn } from "node:child_process";
import { setTimeout as delay } from "node:timers/promises";
import { randomBytes } from "node:crypto";
import { existsSync } from "node:fs";
import { mkdtemp, realpath, rm } from "node:fs/promises";
import { tmpdir } from "node:os";
import { dirname, join, resolve, sep } from "node:path";
import { fileURLToPath } from "node:url";

const frontendRoot = resolve(dirname(fileURLToPath(import.meta.url)), "..");
const repositoryRoot = resolve(frontendRoot, "..");
const backendRoot = join(repositoryRoot, "backend");
const venvPython = process.platform === "win32"
  ? join(repositoryRoot, ".venv", "Scripts", "python.exe")
  : join(repositoryRoot, ".venv", "bin", "python");
const python = existsSync(venvPython) ? venvPython : (process.env.PYTHON || "python");
const viteCli = join(frontendRoot, "node_modules", "vite", "bin", "vite.js");
const playwrightCli = join(frontendRoot, "node_modules", "@playwright", "test", "cli.js");

function sqliteUrl(filePath) {
  const normalized = encodeURI(filePath.replaceAll("\\", "/"));
  return process.platform === "win32"
    ? `sqlite:///${normalized}`
    : `sqlite:////${normalized.replace(/^\/+/, "")}`;
}

function runCommand(command, args, options, label) {
  return new Promise((resolvePromise, rejectPromise) => {
    const child = spawn(command, args, {
      cwd: options.cwd,
      env: options.env,
      stdio: "inherit",
      windowsHide: true,
    });
    child.once("error", rejectPromise);
    child.once("exit", (code, signal) => {
      if (code === 0) resolvePromise();
      else rejectPromise(new Error(`${label} a échoué (code=${code}, signal=${signal ?? "aucun"}).`));
    });
  });
}

async function removeIsolatedDirectory(path) {
  const tempRoot = await realpath(tmpdir());
  const target = await realpath(path);
  const relative = target.slice(tempRoot.length);
  if (
    !relative.startsWith(sep)
    || !/^finflow-api-smoke-[a-z0-9]+$/i.test(relative.slice(sep.length))
  ) {
    throw new Error("Refus de supprimer un dossier qui n'est pas un smoke test temporaire.");
  }
  let lastError;
  for (let attempt = 0; attempt < 8; attempt += 1) {
    try {
      await rm(target, {
        recursive: true,
        force: true,
        maxRetries: 4,
        retryDelay: 300,
      });
      return;
    } catch (error) {
      lastError = error;
      if (attempt < 7) await delay(250 * (attempt + 1));
    }
  }
  throw lastError;
}

let isolatedDirectory;
let failed = false;

try {
  if (!existsSync(viteCli) || !existsSync(playwrightCli)) {
    throw new Error("Les dépendances frontend manquent ; exécuter npm install dans frontend/.");
  }

  isolatedDirectory = await mkdtemp(join(tmpdir(), "finflow-api-smoke-"));
  const sqliteFile = join(isolatedDirectory, "finflow.sqlite3");
  const postgresUrl = process.env.FINFLOW_SMOKE_POSTGRES_URL;
  if (postgresUrl) {
    const target = new URL(postgresUrl);
    if (!["postgresql:", "postgres:"].includes(target.protocol) || !/^\/finflow_smoke_[a-z0-9_]+$/.test(target.pathname)) {
      throw new Error("Indiquez une base PostgreSQL dédiée de nom finflow_smoke_… pour le jeu de recette.");
    }
  }
  const mailbox = join(isolatedDirectory, "mail");
  const backendEnv = {
    ...process.env,
    DATABASE_URL: postgresUrl || sqliteUrl(sqliteFile),
    DJANGO_SETTINGS_MODULE: "config.settings.dev",
    DJANGO_SECRET_KEY: randomBytes(48).toString("base64url"),
    DJANGO_ALLOWED_HOSTS: "127.0.0.1,localhost",
    MEDIA_ROOT: join(isolatedDirectory, "media"),
    FINFLOW_STORAGE_AGENT_DIR: join(isolatedDirectory, "agent"),
    FINFLOW_BACKUP_AGENT_DIR: join(isolatedDirectory, "backup-agent"),
    EMAIL_BACKEND: "django.core.mail.backends.filebased.EmailBackend",
    EMAIL_FILE_PATH: mailbox,
    PYTHONUTF8: "1",
  };

  if (postgresUrl) {
    await runCommand(python, ["manage.py", "shell", "-c",
      "from django.db import connection; import sys; sys.exit('La base de recette doit être vide.') if connection.introspection.table_names() else None"],
      {cwd:backendRoot, env:backendEnv}, "Vérification de la base de recette");
  }
  console.log(postgresUrl ? "Migrations de la base PostgreSQL de recette…" : "Migrations de la base SQLite temporaire…");
  await runCommand(python, ["manage.py", "migrate", "--noinput"], { cwd: backendRoot, env: backendEnv }, "Les migrations");
  console.log("Création du jeu de démonstration simulé…");
  await runCommand(
    python,
    ["manage.py", "seed_demo", "--volume", "--count", "20"],
    { cwd: backendRoot, env: backendEnv },
    "Le seed de démonstration",
  );

  const smokeEnv = {
    ...backendEnv,
    FINFLOW_SMOKE_MANAGED_SERVERS: "1",
    FINFLOW_ISOLATED_API_TEST: "1",
    FINFLOW_SMOKE_PYTHON: python,
    FINFLOW_SMOKE_MAILBOX: mailbox,
    FINFLOW_API_TEST_OUTPUT_DIR: join(isolatedDirectory, "playwright-results"),
    FINFLOW_SMOKE_USERNAME: process.env.FINFLOW_SMOKE_USERNAME || "fil01_admin",
    FINFLOW_SMOKE_PASSWORD: process.env.FINFLOW_SMOKE_PASSWORD || "FinFlow2026!",
    FINFLOW_GROUP_SMOKE_USERNAME: process.env.FINFLOW_GROUP_SMOKE_USERNAME || "group_admin",
    FINFLOW_GROUP_SMOKE_PASSWORD: process.env.FINFLOW_GROUP_SMOKE_PASSWORD || "FinFlow2026!",
  };
  await runCommand(
    process.execPath,
    [playwrightCli, "test", "--config=playwright.api.config.ts", ...process.argv.slice(2)],
    { cwd: frontendRoot, env: smokeEnv },
    "Le smoke test Playwright avec l'API",
  );
} catch (error) {
  failed = true;
  console.error(error instanceof Error ? error.message : error);
} finally {
  if (isolatedDirectory) {
    await removeIsolatedDirectory(isolatedDirectory).catch((error) => {
      failed = true;
      console.error(error instanceof Error ? error.message : error);
    });
    if (!failed) console.log("Fichiers de travail temporaires supprimés.");
  }
}

if (failed) process.exitCode = 1;
