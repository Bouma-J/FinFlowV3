import type { APIResponse, Browser, Page, Response } from "@playwright/test";
import { expect, test } from "./fixtures";
import { createServer } from "node:http";
import { execFileSync } from "node:child_process";
import { randomUUID } from "node:crypto";
import { mkdir, readFile, writeFile } from "node:fs/promises";
import { join } from "node:path";

const apiBasePath = "/api/v1";

function apiPath(response: Response) {
  return new URL(response.url()).pathname.replace(apiBasePath, "") || "/";
}

function isApiResponse(response: Response, path: string, method = "GET") {
  return apiPath(response) === path && response.request().method() === method;
}

async function openPage(page: Page, path: string) {
  await page.goto(path, { waitUntil: "domcontentloaded" });
}

async function switchSessionUser(page: Page, username: string, password: string) {
  await page.evaluate(() => {
    localStorage.clear();
    sessionStorage.clear();
  });
  await page.reload({ waitUntil: "domcontentloaded" });
  await expect(page).toHaveURL(/\/login/);
  await page.getByPlaceholder("ex. FIL01").fill("FIL01");
  await page.getByPlaceholder("votre identifiant").fill(username);
  await page.getByPlaceholder("••••••••").fill(password);
  const loginResponse = page.waitForResponse((response) =>
    isApiResponse(response, "/auth/token/", "POST"),
  );
  await page.getByRole("button", { name: "Se connecter" }).click();
  expect((await loginResponse).status(), `connexion de ${username}`).toBe(200);
  await expect(page).not.toHaveURL(/\/login/);
}

async function loginDemoAdmin(page: Page) {
  const password = process.env.FINFLOW_SMOKE_PASSWORD;
  test.skip(!password, "Définir FINFLOW_SMOKE_PASSWORD pour lancer le smoke test API.");
  await openPage(page, "/login");
  await page.getByPlaceholder("ex. FIL01").fill("FIL01");
  await page.getByPlaceholder("votre identifiant").fill("fil01_admin");
  await page.getByPlaceholder("••••••••").fill(password!);
  const loginResponse = page.waitForResponse((response) =>
    isApiResponse(response, "/auth/token/", "POST"),
  );
  await page.getByRole("button", { name: "Se connecter" }).click();
  expect((await loginResponse).status(), "connexion de l'administrateur de recette").toBe(200);
  await expect(page).not.toHaveURL(/\/login/);
}

async function browserApiGet<T>(page: Page, path: string): Promise<T> {
  const result = await page.evaluate(async (apiPath) => {
    const access = localStorage.getItem("finflow_access");
    const tenant = localStorage.getItem("finflow_tenant");
    const headers: Record<string, string> = {};
    if (access) headers.Authorization = `Bearer ${access}`;
    if (tenant) headers["X-Tenant-Id"] = tenant;
    const response = await fetch(`/api/v1${apiPath}`, { headers });
    return { status: response.status, data: await response.json() as unknown };
  }, path);
  expect(result.status, `GET ${path}`).toBe(200);
  return result.data as T;
}

test("un lecteur Groupe consulte la consolidation sans droits de stockage ni de sauvegarde", async ({ page }) => {
  test.skip(process.env.FINFLOW_ISOLATED_API_TEST !== "1", "Nécessite des comptes de recette isolés.");
  const username = "lecteur_" + randomUUID().slice(0, 8);
  const password = randomUUID();
  execFileSync(process.env.FINFLOW_SMOKE_PYTHON!, ["manage.py", "shell", "-c", [
    "import os",
    "from django.contrib.auth.models import Permission",
    "from apps.accounts.models import User",
    "reader = User.objects.create_user(username=os.environ['RECIPE_READER'], password=os.environ['RECIPE_PASSWORD'], is_group_level=True)",
    "reader.user_permissions.add(Permission.objects.get(content_type__app_label='reporting', codename='view_dashboard'))",
  ].join("\n")], {
    cwd: join(process.cwd(), "../backend"), windowsHide: true,
    env: { ...process.env, RECIPE_READER: username, RECIPE_PASSWORD: password },
  });
  await openPage(page, "/login");
  await page.getByPlaceholder("ex. FIL01").fill("");
  await page.getByPlaceholder("votre identifiant").fill(username);
  await page.getByPlaceholder("••••••••").fill(password);
  await page.getByRole("button", { name: "Se connecter" }).click();
  const link = page.getByRole("link", { name: "Consolidation Groupe" });
  await expect(link).toBeVisible();
  const loaded = page.waitForResponse(response => isApiResponse(response, "/reporting/group-consolidation/"));
  await link.click();
  expect((await loaded).status()).toBe(200);
  await expect(page.getByText("Vue multi-filiales (crédits, portefeuille, risque)")).toBeVisible();
  await openPage(page, "/admin/consolidation");
  await expect(page.getByText("Vue multi-filiales (crédits, portefeuille, risque)")).toBeVisible();
  await expect.poll(() => new URL(page.url()).pathname).toBe("/consolidation");
  for (const path of ["/admin/stockage", "/admin/sauvegardes"]) {
    await openPage(page, path);
    await expect(page.getByText("Accès réservé aux administrateurs Groupe.")).toBeVisible();
  }
  await switchSessionUser(page, "fil01_admin", process.env.FINFLOW_SMOKE_PASSWORD!);
  await expect(link).toHaveCount(0);
  await openPage(page, "/consolidation");
  await expect(page.getByText("Accès réservé aux utilisateurs Groupe.")).toBeVisible();
});

function connectorReviewer(page: Page) {
  let access = "";
  return async (response: Response | APIResponse, id: string, mustRequireReview = false) => {
    if (mustRequireReview) expect(response.status(), "visa du changement de routage actif").toBe(202);
    if (response.status() === 200) return response.json();
    expect(response.status()).toBe(202);
    const proposal = await response.json();
    expect(proposal).toMatchObject({status: "PENDING"});
    const tenant = (await browserApiGet<{tenant: string}>(page, "/users/me/")).tenant;
    if (!access) {
      const auth = await page.request.post("/api/v1/auth/token/", {data: {
        username: process.env.FINFLOW_GROUP_SMOKE_USERNAME, password: process.env.FINFLOW_GROUP_SMOKE_PASSWORD,
      }});
      expect(auth.status(), "authentification du valideur Groupe de recette").toBe(200);
      access = (await auth.json()).access;
    }
    const decision = await page.request.post(`/api/v1/sensitive-changes/${proposal.id}/decide/`, {
      headers: {Authorization: `Bearer ${access}`, "X-Tenant-Id": tenant},
      data: {approve: true, reason: "Visa indépendant sur le connecteur de recette"},
    });
    expect(decision.status(), "validation pour la filiale du demandeur").toBe(200);
    expect(await decision.json()).toMatchObject({status: "APPROVED", target: id});
    return browserApiGet(page, `/cbs-connectors/${id}/`);
  };
}

test("un impayé en euros conserve sa devise dans le portefeuille, la relance et la fiche", async ({ page }) => {
  test.skip(process.env.FINFLOW_ISOLATED_API_TEST !== "1", "Nécessite un prêt synthétique dans la base de recette.");
  const reference = "EU-" + randomUUID().slice(0, 8);
  execFileSync(process.env.FINFLOW_SMOKE_PYTHON!, ["manage.py", "shell", "-c", [
    "import os",
    "from datetime import date",
    "from apps.accounts.models import User",
    "from apps.catalog.models import CreditProduct",
    "from apps.clients.models import Client",
    "from apps.common.tenancy import tenant_context",
    "from tests.test_collections_api_smoke import _loan_case",
    "agent = User.objects.get(username='fil01_admin')",
    "with tenant_context(agent.tenant_id):",
    "    _, case = _loan_case(agent.tenant, CreditProduct.objects.first(), Client.objects.first(), ref=os.environ['RECIPE_REFERENCE'], principal='125.75', currency='EUR')",
    "    case.assigned_to, case.next_action_date = agent, date(2001, 1, 1)",
    "    case.save(update_fields=['assigned_to', 'next_action_date'])",
  ].join("\n")], {
    cwd: join(process.cwd(), "../backend"), windowsHide: true,
    env: { ...process.env, RECIPE_REFERENCE: reference },
  });
  await loginDemoAdmin(page);
  await openPage(page, "/recouvrement");
  await page.getByPlaceholder("Référence, client, CBS…").fill(reference);
  const row = page.locator(".list-table-region tbody tr").filter({ hasText: reference });
  await expect(row).toContainText("125,75 EUR");
  await expect(page.locator(".collections-aside-card").filter({ hasText: "Prochaines actions" })).toContainText("125,75 EUR");
  await row.click();
  await expect(page.locator("dd").filter({ hasText: /^125,75\s+EUR$/ }).first()).toBeVisible();
});

async function patchConnector(page: Page, id: string, data: Record<string, unknown>) {
  const token = await page.evaluate(() => localStorage.getItem("finflow_access"));
  return page.request.patch(`/api/v1/cbs-connectors/${id}/`, {
    headers: {Authorization: `Bearer ${token}`}, data,
  });
}

function deliveredEmailCode(recipient: string, expectedCount: number) {
  const readTestMailbox = `
import re, sys
from email import policy
from email.parser import BytesParser
from pathlib import Path
codes = []
for path in sorted(Path(sys.argv[1]).glob("*.log"), key=lambda p: p.stat().st_mtime_ns):
    message = BytesParser(policy=policy.default).parsebytes(path.read_bytes())
    if message["To"] and any(to.addr_spec == sys.argv[2] for to in message["To"].addresses):
        body = message.get_body(preferencelist=("plain",))
        match = body and re.search(r"\\b[0-9]{6}\\b", body.get_content())
        if match:
            codes.append(match.group())
if len(codes) != int(sys.argv[3]):
    raise SystemExit("Nombre inattendu de messages MFA dans la boite de recette")
print(codes[-1])
`;
  return execFileSync(process.env.FINFLOW_SMOKE_PYTHON!, ["-c", readTestMailbox,
    process.env.FINFLOW_SMOKE_MAILBOX!, recipient, String(expectedCount),
  ], { encoding: "utf8", windowsHide: true }).trim();
}

async function checkIndividualMfa(page: Page, browser: Browser, method: "TOTP" | "EMAIL") {
  test.skip(process.env.FINFLOW_ISOLATED_API_TEST !== "1", "Nécessite la base de recette isolée.");
  const username = `recette-mfa-${method.toLowerCase()}`;
  const recipient = `${username}@example.test`;
  const password = randomUUID();
  const newPassword = randomUUID();
  await loginDemoAdmin(page);
  const me = await browserApiGet<{ tenant: string }>(page, "/users/me/");
  const agencies = await browserApiGet<{ results: { id: string }[] }>(page, "/agencies/?is_active=true");
  const bearer = await page.evaluate(() => localStorage.getItem("finflow_access"));
  const created = await page.request.post("/api/v1/users/", {
    headers: { Authorization: `Bearer ${bearer}` },
    data: {
      username, tenant: me.tenant, agency: agencies.results[0].id, email: recipient,
      data_scope: "AGENCY", first_name: "Agent", last_name: "A",
      password_delivery: "manual", password, password_confirm: password,
    },
  });
  const createdData = await created.json();
  expect(created.status(), JSON.stringify(createdData.errors)).toBe(201);
  const id = createdData.id;
  await openPage(page, "/admin/utilisateurs");
  const account = page.getByRole("row").filter({ hasText: username });
  await account.getByRole("button", { name: "Modifier" }).click();
  await page.getByLabel("Méthode MFA").selectOption(method);
  await page.getByLabel("Exiger l’authentification à deux facteurs (MFA) pour ce compte").check();
  const updated = page.waitForResponse(r => isApiResponse(r, `/users/${id}/`, "PATCH"));
  await page.getByRole("button", { name: "Enregistrer", exact: true }).click();
  expect((await updated).status()).toBe(200);
  await expect(account).toContainText("Obligatoire, à configurer");

  const holder = await browser.newContext({ baseURL: new URL(page.url()).origin });
  try {
    const signIn = await holder.newPage();
    await openPage(signIn, "/login");
    await signIn.getByPlaceholder("votre identifiant").fill(username);
    await signIn.getByPlaceholder("••••••••").fill(password);
    await signIn.getByRole("button", { name: "Se connecter" }).click();
    const key = signIn.getByLabel(/Ajoutez cette clé/);
    const isEmail = method === "EMAIL";
    const codeField = signIn.getByLabel(isEmail ? /Code reçu par e-mail/ : /Code MFA/);
    await expect(codeField).toBeVisible();
    if (isEmail) {
      await expect(key).toHaveCount(0);
      await expect(signIn.getByRole("button", { name: /Renvoyer le code/ })).toBeDisabled();
    }
    expect(await signIn.evaluate(() => localStorage.getItem("finflow_access"))).toBeNull();
    const secret = isEmail ? "" : await key.inputValue();
    const currentCode = (sequence: number) => isEmail ? deliveredEmailCode(recipient, sequence) : execFileSync(process.env.FINFLOW_SMOKE_PYTHON!, ["-c",
      "import sys, pyotp; print(pyotp.TOTP(sys.stdin.read().strip()).now())",
    ], { input: secret, encoding: "utf8", windowsHide: true }).trim();
    await codeField.fill(currentCode(1));
    await signIn.getByRole("button", { name: isEmail ? "Valider le code" : "Activer et se connecter" }).click();
    await expect(signIn).toHaveURL(/\/changer-mot-de-passe/);
    await signIn.getByLabel(/^Mot de passe temporaire/).fill(password);
    await signIn.getByLabel(/^Nouveau mot de passe/).fill(newPassword);
    await signIn.getByLabel(/^Confirmer le nouveau mot de passe/).fill(newPassword);
    await signIn.getByRole("button", { name: "Enregistrer et continuer" }).click();
    await expect(signIn).not.toHaveURL(/\/changer-mot-de-passe/);
    await openPage(signIn, "/profil");
    await expect(signIn.getByText("Le second facteur est obligatoire pour ce compte.")).toBeVisible();
    await expect(signIn.getByRole("button", { name: "Désactiver le second facteur" })).toHaveCount(0);
    await signIn.evaluate(() => { localStorage.clear(); sessionStorage.clear(); });
    await openPage(signIn, "/login");
    await signIn.getByPlaceholder("votre identifiant").fill(username);
    await signIn.getByPlaceholder("••••••••").fill(newPassword);
    await signIn.getByRole("button", { name: "Se connecter" }).click();
    await expect(codeField).toBeVisible();
    await expect(key).toHaveCount(0);
    expect(await signIn.evaluate(() => localStorage.getItem("finflow_access"))).toBeNull();
    await codeField.fill(currentCode(2));
    await signIn.getByRole("button", { name: "Valider le code" }).click();
    await expect(signIn).not.toHaveURL(/\/login/);
    await page.reload();
    await expect(account).toContainText("Obligatoire, activé");
  } finally {
    await holder.close();
  }
}

for (const method of ["TOTP", "EMAIL"] as const) {
  test(`MFA individuel ${method} : paramétrage et connexions du titulaire`, async ({ page, browser }) => {
    await checkIndividualMfa(page, browser, method);
  });
}

test("l’inactivité verrouille un dossier en saisie puis rend les champs et la pièce jointe au titulaire", async ({ page }) => {
  test.skip(process.env.FINFLOW_ISOLATED_API_TEST !== "1", "Nécessite le compte administrateur de la base isolée.");
  await loginDemoAdmin(page);
  const me = await browserApiGet<{ id: string; idle_timeout_minutes: number }>(page, "/users/me/");
  await openPage(page, "/admin/utilisateurs");
  const account = page.getByRole("row").filter({ has: page.getByRole("cell", { name: "fil01_admin", exact: true }) });
  await account.getByRole("button", { name: "Modifier" }).click();
  await page.getByLabel("Délai d’inactivité (minutes)").fill("1");
  const updated = page.waitForResponse(response => isApiResponse(response, `/users/${me.id}/`, "PATCH"));
  await page.getByRole("button", { name: "Enregistrer", exact: true }).click();
  expect((await updated).status()).toBe(200);

  const clients = await browserApiGet<{ results: { id: string }[] }>(page, "/clients/?search=CLI-0001");
  await openPage(page, `/dossiers/nouveau?client=${clients.results[0].id}#sec-conditions`);
  const originalUrl = page.url();
  const amount = page.getByLabel("Montant demandé");
  await amount.fill("371000");
  const product = page.getByLabel("Type de crédit");
  await expect(product.locator("option").nth(1)).toBeAttached();
  await product.selectOption({ index: 1 });
  const productId = await product.inputValue();
  const letter = page.getByLabel(/Scan de la lettre de demande/);
  const filename = "demande-recette.png";
  await letter.setInputFiles({
    name: filename, mimeType: "image/png",
    buffer: Buffer.from("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+jP6kAAAAASUVORK5CYII=", "base64"),
  });
  const previous = await page.evaluate(() => ({
    access: localStorage.getItem("finflow_access"), refresh: localStorage.getItem("finflow_refresh"),
  }));
  const resume = page.getByRole("button", { name: "Reprendre ma session" });
  await expect(resume).toBeVisible({ timeout: 85_000 });
  await expect(page).toHaveURL(originalUrl);
  await expect(amount).toBeHidden();
  expect(await page.evaluate(() => localStorage.getItem("finflow_access"))).toBeNull();
  const oldAccess = await page.request.get("/api/v1/users/me/", { headers: { Authorization: `Bearer ${previous.access}` } });
  expect(oldAccess.status()).toBe(401);
  const oldRefresh = await page.request.post("/api/v1/auth/token/refresh/", { data: { refresh: previous.refresh } });
  expect(oldRefresh.status()).toBe(401);

  await page.getByPlaceholder("••••••••").fill(process.env.FINFLOW_SMOKE_PASSWORD!);
  await resume.click();
  await expect(amount).toBeVisible();
  await expect(page).toHaveURL(originalUrl);
  await expect(amount).toHaveValue("371000");
  await expect(product).toHaveValue(productId);
  expect(await letter.evaluate(el => (el as HTMLInputElement).files?.[0]?.name)).toBe(filename);
  const bearer = await page.evaluate(() => localStorage.getItem("finflow_access"));
  expect((await page.request.patch(`/api/v1/users/${me.id}/`, {
    headers: { Authorization: `Bearer ${bearer}` }, data: { idle_timeout_minutes: me.idle_timeout_minutes },
  })).status()).toBe(200);
});

test("création client avec recherche CBS ou saisie manuelle selon le paramétrage", async ({ page }) => {
  test.skip(process.env.FINFLOW_ISOLATED_API_TEST !== "1", "Ce test configure un connecteur dans la filiale de recette temporaire.");
  const review = connectorReviewer(page);
  const code = "E2E-ADH-17";
  let connectorId = "";
  let previousConnectorId = "";
  const calls: string[] = [];
  const cbs = createServer(async (req, res) => {
    const body: Buffer[] = [];
    for await (const chunk of req) body.push(Buffer.from(chunk));
    const input = Buffer.concat(body).toString("utf8");
    calls.push(req.url ?? "");
    res.setHeader("content-type", "application/json");
    if (req.url === "/auth-test" && req.method === "POST" && new URLSearchParams(input).get("username") === "agent-recette") {
      res.end(JSON.stringify({ accessToken: "jeton-recette" }));
    } else if (req.url === "/adherent-test" && req.method === "POST"
        && req.headers.authorization === "Bearer jeton-recette" && JSON.parse(input).codeAdherent === code) {
      res.end(JSON.stringify({
        responseCode: 200, codeAdherent: code, nomAdherent: "Diop Astou", nom: "Diop", prenoms: "Astou",
        dateNaissance: "1990-08-10", numPieceIdentite: "TEST-PIECE-17", dateEtablissementPiece: "2022-05-01",
        dateExpirationPiece: "2099-05-01", telephone: "770000017", ville: "Dakar", adresse: "Adresse CBS", estValide: false,
      }));
    } else {
      res.writeHead(404);
      res.end(JSON.stringify({ responseCode: 404, message: "Adhérent ou opération inconnus" }));
    }
  });
  await new Promise<void>((resolve, reject) => {
    cbs.once("error", reject);
    cbs.listen(0, "127.0.0.1", resolve);
  });
  try {
    const address = cbs.address();
    if (!address || typeof address === "string") throw new Error("Port du CBS de recette introuvable.");
    await loginDemoAdmin(page);
    const active = await browserApiGet<{ results: Array<{ id: string; name: string }> }>(page, "/cbs-connectors/?is_active=true");
    expect(active.results, "la filiale de recette dispose d’un seul connecteur actif").toHaveLength(1);
    const previous = active.results[0];
    await openPage(page, "/admin/connecteurs");
    await page.getByRole("button", { name: "Nouveau connecteur Perfect" }).click();
    await page.getByLabel(/^Nom \*/).fill("Connecteur création clients");
    await page.getByLabel("URL de base Perfect").fill(`http://127.0.0.1:${address.port}`);
    await page.getByLabel("Création des clients").selectOption("CBS");
    await page.getByLabel("Mode de décaissement", { exact: true }).selectOption("LOCAL");
    await page.getByLabel("Utilisateur API").fill("agent-recette");
    await page.getByLabel("Mot de passe API").fill("mot-de-passe-de-recette");
    await page.getByLabel("Authentification", { exact: true }).fill("auth-test");
    await page.getByLabel("Situation adhérent", { exact: true }).fill("adherent-test");
    const saved = page.waitForResponse(r => isApiResponse(r, "/cbs-connectors/", "POST"));
    await page.getByRole("button", { name: "Créer le connecteur Perfect" }).click();
    const connectorResponse = await saved;
    expect(connectorResponse.status()).toBe(201);
    const connector = await connectorResponse.json();
    connectorId = connector.id;
    expect(connector.mapping_rules.disbursement.mode).toBe("LOCAL");
    expect(connector.mapping_rules.disbursement.execution_mode).toBe("LOCAL");
    expect(connector.client_import_mode).toBe("CBS");
    expect(connector.is_active).toBe(false);
    const activate = page.getByRole("row").filter({ hasText: connector.name }).getByRole("button", { name: "Activer", exact: true });
    await expect(activate).toBeDisabled();
    previousConnectorId = previous.id;
    const disabled = page.waitForResponse(r => isApiResponse(r, `/cbs-connectors/${previous.id}/`, "PATCH"));
    await page.getByRole("row").filter({ hasText: previous.name }).getByRole("button", { name: "Désactiver", exact: true }).click();
    expect(await review(await disabled, previous.id)).toMatchObject({is_active: false});
    await page.reload({waitUntil: "domcontentloaded"});
    const enabled = page.waitForResponse(r => isApiResponse(r, `/cbs-connectors/${connector.id}/`, "PATCH"));
    await activate.click();
    const activated = await enabled;
    expect(await review(activated, connector.id, true)).toMatchObject({ id: connector.id, is_active: true });

    async function newClient(expectedMode: "CBS" | null) {
      await openPage(page, "/clients");
      const options = page.waitForResponse(r => isApiResponse(r, "/clients/creation-options/"));
      await page.getByRole("button", { name: "Nouveau client" }).click();
      const response = await options;
      expect(response.status()).toBe(200);
      expect(await response.json()).toMatchObject({ cbs_import_enabled: expectedMode !== null, cbs_mode: expectedMode });
    }
    async function saveClient(path: string) {
      const response = page.waitForResponse(r => isApiResponse(r, path, "POST"));
      await page.getByRole("button", { name: "Enregistrer le client", exact: true }).click();
      const result = await response;
      expect(result.status()).toBe(201);
      return result.json();
    }

    await newClient("CBS");
    await page.getByRole("button", { name: "Saisir manuellement" }).click();
    await page.getByLabel(/^Nom \*/).fill("Manuel connecté");
    const first = await saveClient("/clients/");
    expect(first.last_name).toBe("Manuel connecté");
    expect(first.cbs_client_id).toBe("");
    expect(calls).toEqual([]);

    await newClient("CBS");
    await page.getByRole("button", { name: "Rechercher dans le CBS" }).click();
    await page.getByPlaceholder("A0012345").fill(code);
    await page.getByRole("button", { name: "Rechercher", exact: true }).click();
    await page.getByRole("button", { name: "Compléter la fiche KYC" }).click();
    await expect(page.getByLabel(/^Nom \*/)).toHaveValue("Diop");
    await expect(page.getByLabel("Adresse", { exact: true })).toHaveValue("Adresse CBS");
    await page.getByLabel("Adresse", { exact: true }).fill("Adresse vérifiée");
    const imported = await saveClient("/clients/cbs-import/");
    expect(imported.cbs_client_id).toBe(code);
    expect(imported.address).toBe("Adresse vérifiée");
    expect(imported.kyc_status).toBe("PENDING");
    expect(calls).toContain("/auth-test");
    expect(calls).toContain("/adherent-test");
    const afterImport = calls.length;

    await openPage(page, "/admin/connecteurs");
    await page.getByRole("row").filter({ hasText: "Connecteur création clients" }).getByRole("button", { name: "Modifier", exact: true }).click();
    await page.getByLabel("Création des clients").selectOption("DISABLED");
    const changed = page.waitForResponse(r => isApiResponse(r, `/cbs-connectors/${connector.id}/`, "PATCH"));
    await page.getByRole("button", { name: "Enregistrer", exact: true }).click();
    const update = await changed;
    expect(update.request().postDataJSON()).toEqual({ client_import_mode: "DISABLED" });
    expect(await review(update, connector.id, true)).toMatchObject({client_import_mode: "DISABLED"});
    await newClient(null);
    await page.getByRole("button", { name: "Personne morale", exact: true }).click();
    await expect(page.getByRole("button", { name: "Rechercher dans le CBS" })).toHaveCount(0);
    await page.getByLabel(/^Raison sociale/).fill("Société manuelle");
    const company = await saveClient("/clients/");
    expect(company.company_name).toBe("Société manuelle");
    expect(company.cbs_client_id).toBe("");
    expect(calls).toHaveLength(afterImport);

    await openPage(page, "/admin/connecteurs");
    await page.getByRole("row").filter({ hasText: "Connecteur création clients" }).getByRole("button", { name: "Modifier", exact: true }).click();
    const disbursementMode = page.getByLabel("Mode de décaissement", { exact: true });
    await expect(disbursementMode).toHaveValue("LOCAL");
    await disbursementMode.selectOption("CBS");
    const savedMode = page.waitForResponse(r => isApiResponse(r, `/cbs-connectors/${connector.id}/`, "PATCH"));
    await page.getByRole("button", { name: "Enregistrer", exact: true }).click();
    const modeResponse = await savedMode;
    expect(modeResponse.request().postDataJSON()).toEqual({ mapping_rules: { disbursement: { execution_mode: "CBS" } } });
    const persisted = await review(modeResponse, connector.id, true);
    expect(persisted).toMatchObject({
      client_import_mode: "DISABLED", mapping_rules: { disbursement: { mode: "LOCAL", execution_mode: "CBS" } },
    });
    expect(calls).toHaveLength(afterImport);
  } finally {
    try {
      for (const [id, isActive] of [[connectorId, false], [previousConnectorId, true]] as const) {
        if (!id) continue;
        const before = await browserApiGet<{is_active:boolean}>(page, `/cbs-connectors/${id}/`);
        if (before.is_active === isActive) continue;
        const restored = await patchConnector(page, id, {is_active: isActive});
        expect(await review(restored, id, id===connectorId)).toMatchObject({is_active: isActive});
      }
    } finally {
      await new Promise<void>(resolve => cbs.close(() => resolve()));
    }
  }
});

test("parcours métier sur l'API de recette isolée", async ({ page }) => {
  // Ce parcours enchaîne le KYC, l'analyse, les décisions de plusieurs agents puis la formalisation.
  test.setTimeout(300_000);
  const password = process.env.FINFLOW_SMOKE_PASSWORD;
  test.skip(!password, "Définir FINFLOW_SMOKE_PASSWORD pour lancer le smoke test API.");

  const username = process.env.FINFLOW_SMOKE_USERNAME || "fil01_admin";
  const apiErrors: string[] = [];
  const pageErrors: string[] = [];
  page.on("response", (response) => {
    if (new URL(response.url()).pathname.startsWith(`${apiBasePath}/`) && response.status() >= 400) {
      apiErrors.push(`${response.request().method()} ${apiPath(response)} → ${response.status()}`);
    }
  });
  page.on("pageerror", (error) => pageErrors.push(error.message));

  await openPage(page, "/login");
  await page.getByPlaceholder("ex. FIL01").fill("FIL01");
  await page.getByPlaceholder("votre identifiant").fill(username);
  await page.getByPlaceholder("••••••••").fill(password!);

  const loginResponse = page.waitForResponse((response) => isApiResponse(response, "/auth/token/", "POST"));
  await page.getByRole("button", { name: "Se connecter" }).click();
  expect((await loginResponse).status()).toBe(200);
  await expect(page).not.toHaveURL(/\/login/);

  const clientsResponse = page.waitForResponse((response) => isApiResponse(response, "/clients/"));
  await openPage(page, "/clients");
  expect((await clientsResponse).status()).toBe(200);
  await expect(page.getByRole("heading", { name: "Clients" })).toBeVisible();

  const searchResponse = page.waitForResponse((response) => {
    return isApiResponse(response, "/clients/")
      && new URL(response.url()).searchParams.get("search") === "CLI-0001";
  });
  await page.getByPlaceholder("Nom, référence, téléphone, pièce, CBS…").fill("CLI-0001");
  const searchedResponse = await searchResponse;
  expect(searchedResponse.status()).toBe(200);
  const searchedClients = await searchedResponse.json() as {
    results: Array<{ id: string; reference: string; display_name: string }>;
  };
  const demoClient = searchedClients.results.find((client) => client.reference === "CLI-0001");
  expect(demoClient, "le client de démonstration doit exister").toBeTruthy();

  await openPage(page, `/clients/${demoClient!.id}/modifier`);
  await expect(page.getByRole("heading", { name: "Modifier — Awa Koné" })).toBeVisible();
  await page.getByLabel("Ville", { exact: true }).fill("Ville intégration temporaire");
  const updateClientResponse = page.waitForResponse((response) =>
    isApiResponse(response, `/clients/${demoClient!.id}/`, "PATCH"),
  );
  const readBackClientResponse = page.waitForResponse((response) =>
    isApiResponse(response, `/clients/${demoClient!.id}/`),
  );
  await page.getByRole("button", { name: "Enregistrer les modifications" }).click();
  const updatedClient = await updateClientResponse;
  expect(updatedClient.status(), "la modification du client doit réussir").toBe(200);
  expect(await updatedClient.json()).toMatchObject({
    id: demoClient!.id, reference: "CLI-0001", city: "Ville intégration temporaire",
  });
  const persistedClient = await readBackClientResponse;
  expect(persistedClient.status(), "le client modifié doit être relisible").toBe(200);
  expect(await persistedClient.json()).toMatchObject({
    id: demoClient!.id, reference: "CLI-0001", city: "Ville intégration temporaire",
  });

  const moduleJourneys = [
    { link: "Dossiers de crédit", heading: "Dossiers de crédit", endpoint: "/credit-applications/" },
    { link: "Mes validations", heading: "Mes validations", endpoint: "/approval-tasks/my_dossiers/" },
    { link: "Prêts", heading: "Prêts", endpoint: "/loans/" },
    { link: "Garanties", heading: "Garanties", endpoint: "/guarantees/" },
    { link: "Recouvrement", heading: "Recouvrement", endpoint: "/collection-cases/" },
    { link: "GED", heading: "GED — Documents", endpoint: "/documents/" },
  ] as const;

  for (const journey of moduleJourneys) {
    const response = page.waitForResponse((item) => isApiResponse(item, journey.endpoint));
    await page.getByRole("link", { name: journey.link, exact: true }).click();
    await expect(page.getByRole("heading", { name: journey.heading, exact: true })).toBeVisible();
    expect((await response).status(), `${journey.endpoint} doit répondre 200`).toBe(200);
  }

  const catalogueResponse = page.waitForResponse((response) =>
    isApiResponse(response, "/configuration-profiles/catalogue/"),
  );
  const profilesResponse = page.waitForResponse((response) =>
    isApiResponse(response, "/configuration-profiles/"),
  );
  await openPage(page, "/admin/configuration");
  await expect(page.getByRole("heading", { name: "Centre de configuration" })).toBeVisible();
  expect((await catalogueResponse).status()).toBe(200);
  expect((await profilesResponse).status()).toBe(200);

  const contextResponse = page.waitForResponse((response) =>
    isApiResponse(response, "/credit-applications/configuration-context/"),
  );
  await openPage(page, "/dossiers/nouveau");
  await expect(page.getByRole("heading", { name: "Nouveau dossier de crédit" })).toBeVisible();
  const clientLookup = page.waitForResponse((response) => {
    return isApiResponse(response, "/clients/")
      && new URL(response.url()).searchParams.get("search") === "CLI-0001";
  });
  await page.getByPlaceholder("Matricule Core Banking, nom, dénomination ou référence…").fill("CLI-0001");
  expect((await clientLookup).status()).toBe(200);
  await page.getByRole("button", { name: /Awa Koné/ }).click();
  const product = page.getByLabel("Type de crédit");
  await expect(product.locator("option").nth(1)).toBeAttached();
  await product.selectOption({ index: 1 });
  expect((await contextResponse).status()).toBe(200);

  await page.getByLabel("Montant demandé").fill("250000");
  await page.getByLabel("Type de besoin").selectOption("CONSUMPTION");
  await page.getByLabel("Durée du crédit (mois)").fill("12");
  const createResponse = page.waitForResponse((response) =>
    isApiResponse(response, "/credit-applications/", "POST"),
  );
  await page.getByRole("button", { name: "Enregistrer le dossier" }).click();
  const createdResponse = await createResponse;
  expect(createdResponse.status(), "le brouillon doit être enregistré en base").toBe(201);
  const createdApplication = await createdResponse.json() as {
    id: string;
    reference: string;
    client: string;
    product: string;
    amount_requested: string;
    status: string;
  };
  expect(createdApplication.id).toBeTruthy();
  expect(createdApplication.reference).toBeTruthy();
  expect(createdApplication.client).toBeTruthy();
  expect(createdApplication.product).toBeTruthy();
  expect(createdApplication.amount_requested).toBe("250000.00");
  expect(createdApplication.status).toBe("DRAFT");

  const readBackResponse = page.waitForResponse((response) =>
    isApiResponse(response, `/credit-applications/${createdApplication.id}/`),
  );
  await openPage(page, `/dossiers/${createdApplication.id}`);
  const persistedResponse = await readBackResponse;
  expect(persistedResponse.status(), "le dossier relu doit exister").toBe(200);
  const persistedApplication = await persistedResponse.json();
  expect(persistedApplication).toMatchObject({
    id: createdApplication.id,
    reference: createdApplication.reference,
    client: createdApplication.client,
    product: createdApplication.product,
    amount_requested: "250000.00",
    status: "DRAFT",
  });
  const readinessSection = page.locator("#sec-readiness");
  await expect(readinessSection.locator(".form-section-title")).toHaveText("Préparation à la soumission");
  await readinessSection.locator(".form-section-head").click();
  await expect(readinessSection.getByText("Analyse financière de référence avec recommandation")).toBeVisible();
  await expect(page.getByRole("button", { name: "Soumettre à validation" })).toBeDisabled();

  const guaranteeNumber = `TF-API-E2E-${Date.now()}`;
  await openPage(page, `/dossiers/${createdApplication.id}/garanties/nouvelle`);
  await expect(page.getByRole("heading", { name: "Ajouter une garantie" })).toBeVisible();
  await page.getByLabel("Type de document").selectOption("LAND_TITLE");
  await page.getByLabel("Numéro du document").fill(guaranteeNumber);
  await page.getByLabel("Date d'établissement").fill("2026-10-25");
  await expect(page.getByLabel("Devise de la garantie")).toHaveValue("XOF");
  await page.getByLabel(/^Valeur expertisée/).fill("250000");
  await page.getByLabel("Date de l'expertise").fill("2026-10-25");
  await page.getByLabel("Nom de l'expert").fill("Expert intégration");

  const createGuaranteeResponse = page.waitForResponse((response) =>
    isApiResponse(response, "/guarantees/", "POST"),
  );
  const guaranteeListResponse = page.waitForResponse((response) =>
    isApiResponse(response, "/guarantees/")
      && new URL(response.url()).searchParams.get("application") === createdApplication.id,
  );
  await page.getByRole("button", { name: "Enregistrer la garantie" }).click();
  const createdGuaranteeResponse = await createGuaranteeResponse;
  expect(createdGuaranteeResponse.status(), "la garantie doit être enregistrée").toBe(201);
  const createdGuarantee = await createdGuaranteeResponse.json() as {
    id: string;
    guarantee_type: string;
    application: string;
    client: string;
    document_number: string;
    expertise_value: string;
  };
  expect(createdGuarantee).toMatchObject({
    guarantee_type: "MORTGAGE",
    application: createdApplication.id,
    client: createdApplication.client,
    document_number: guaranteeNumber,
    expertise_value: "250000.00",
    valuation_currency: "XOF",
  });
  const listedGuarantees = await guaranteeListResponse;
  expect(listedGuarantees.status(), "la garantie doit réapparaître sur le dossier").toBe(200);
  const guaranteeList = await listedGuarantees.json() as {
    results: Array<{ id: string; application: string }>;
  };
  expect(guaranteeList.results).toContainEqual(expect.objectContaining({
    id: createdGuarantee.id,
    application: createdApplication.id,
  }));

  await openPage(page, `/dossiers/${createdApplication.id}/analyse-financiere`);
  await expect(page.getByRole("heading", { name: "Nouvelle analyse financière" })).toBeVisible();
  await page.getByLabel("Date de l'analyse").fill("2026-10-25");
  await page.getByLabel("Salaire net (demandeur)").fill("400000");
  await page.getByLabel("Recommandation (obligatoire pour soumettre)").selectOption("FAVORABLE");

  const createAnalysisResponse = page.waitForResponse((response) =>
    isApiResponse(response, "/financial-analyses/", "POST"),
  );
  const readyAfterAnalysisResponse = page.waitForResponse((response) =>
    isApiResponse(response, `/credit-applications/${createdApplication.id}/readiness/`),
  );
  await page.getByRole("button", { name: "Enregistrer l'analyse" }).click();
  const createdAnalysisResponse = await createAnalysisResponse;
  expect(createdAnalysisResponse.status(), "l'analyse doit être enregistrée").toBe(201);
  const createdAnalysis = await createdAnalysisResponse.json() as {
    id: string;
    application: string;
    recommendation: string;
    salary_income: string;
  };
  expect(createdAnalysis).toMatchObject({
    application: createdApplication.id,
    recommendation: "FAVORABLE",
    salary_income: "400000.00",
  });
  const readyAfterAnalysis = await readyAfterAnalysisResponse;
  expect(readyAfterAnalysis.status(), "les contrôles de readiness doivent se recalculer").toBe(200);
  const readiness = await readyAfterAnalysis.json() as {
    ready: boolean;
    checks: Array<{ key: string; label: string; ok: boolean; blocking: boolean; message: string }>;
  };
  const blockingFailures = readiness.checks
    .filter((check) => check.blocking && !check.ok)
    .map((check) => `${check.key}: ${check.message || check.label}`);
  expect(readiness.ready, `le dossier doit être prêt à soumettre : ${blockingFailures.join(" | ")}`).toBe(true);

  await expect(page).toHaveURL(new RegExp(`/dossiers/${createdApplication.id}$`));
  const financialSection = page.locator("#sec-financial");
  await financialSection.locator('[role="button"][aria-expanded="false"]').click();
  const decision = financialSection.getByRole("region", { name: "Synthèse pour décision" });
  await expect(decision).toBeVisible();
  await expect(decision.getByText("Capacité mensuelle avant le nouveau crédit").locator("..").locator("dd"))
    .toHaveText(/400\s000 XOF/);
  await expect(financialSection.getByRole("region", { name: "Test de résistance" }).getByRole("row", { name: /Taux d’endettement/ })).toBeVisible();
  const evidence = financialSection.getByRole("region", { name: "Détails et justificatifs" });
  await evidence.locator("summary", { hasText: "Revenus du ménage" }).click();
  await expect(evidence.getByText("Salaire net", { exact: true })).toBeVisible();
  const readySection = page.locator("#sec-readiness");
  await expect(readySection.locator(".form-section-title")).toHaveText("Préparation à la soumission");
  await readySection.locator(".form-section-head").click();
  await expect(readySection.getByText("Le dossier peut être soumis au circuit.")).toBeVisible();
  const submitResponse = page.waitForResponse((response) =>
    isApiResponse(response, `/credit-applications/${createdApplication.id}/submit/`, "POST"),
  );
  await page.getByRole("button", { name: "Soumettre à validation" }).click();
  const submittedApplication = await submitResponse;
  expect(submittedApplication.status(), "la soumission au circuit doit réussir").toBe(200);
  expect(await submittedApplication.json()).toMatchObject({
    id: createdApplication.id,
    status: "IN_APPROVAL",
  });
  const workflow = await browserApiGet<{
    results: Array<{
      status: string;
      tasks: Array<{ id: string; status: string; step_kind: string; step_order: number }>;
    }>;
  }>(page, `/workflow-instances/?object_id=${createdApplication.id}`);
  expect(workflow.results).toHaveLength(1);
  expect(workflow.results[0]).toMatchObject({ status: "IN_PROGRESS" });
  const consultantTask = workflow.results[0].tasks.find((task) => task.status === "PENDING" && task.step_order === 1);
  expect(consultantTask?.step_kind).toBe("CONSULTATIVE");

  const simulationResponse = page.waitForResponse((response) =>
    isApiResponse(response, "/credit-applications/simulate/", "POST"),
  );
  await openPage(page, "/simulateur");
  await expect(page.getByRole("heading", { name: "Simulateur d'amortissement" })).toBeVisible();
  await page.getByRole("button", { name: "Simuler l'échéancier" }).click();
  expect((await simulationResponse).status()).toBe(200);
  await expect(page.getByText("Nombre d'échéances")).toBeVisible();

  await switchSessionUser(page, "fil01_analyste", password!);
  const analystQueueResponse = page.waitForResponse((response) =>
    isApiResponse(response, "/approval-tasks/my_dossiers/")
      && new URL(response.url()).searchParams.get("queue") === "actionable",
  );
  await openPage(page, "/taches");
  const analystQueue = await analystQueueResponse;
  expect(analystQueue.status(), "la file de l'analyste doit charger").toBe(200);
  const analystRows = await analystQueue.json() as {
    results: Array<{ id: string; reference: string; is_actionable: boolean; my_step_order: number | null }>;
  };
  const analystRow = analystRows.results.find((row) => row.id === createdApplication.id);
  expect(analystRow, "le dossier doit apparaître dans la file de l'analyste").toMatchObject({
    reference: createdApplication.reference,
    is_actionable: true,
    my_step_order: 1,
  });
  await page.locator(".valid-card").filter({ hasText: createdApplication.reference }).click();
  await expect(page).toHaveURL(new RegExp(`/dossiers/${createdApplication.id}$`));
  await page.locator("#sec-decision").getByLabel("Favorable", { exact: true }).check();
  const analystDecisionResponse = page.waitForResponse((response) =>
    isApiResponse(response, `/approval-tasks/${consultantTask!.id}/decide/`, "POST"),
  );
  await page.getByRole("button", { name: "Valider et transmettre" }).click();
  const analystDecision = await analystDecisionResponse;
  expect(analystDecision.status(), "l'avis consultatif de l'analyste doit être transmis").toBe(200);
  const updatedWorkflow = await analystDecision.json() as {
    status: string;
    current_order: number;
    tasks: Array<{ id: string; status: string; step_order: number; step_kind: string }>;
  };
  const managerTask = updatedWorkflow.tasks.find((task) =>
    task.status === "PENDING" && task.step_kind === "DECISIONAL" && task.step_order === updatedWorkflow.current_order,
  );
  expect(managerTask, `une étape décisionnelle doit prendre le relais : ${JSON.stringify(updatedWorkflow)}`).toBeTruthy();

  await switchSessionUser(page, "fil01_chef", password!);
  const managerQueueResponse = page.waitForResponse((response) =>
    isApiResponse(response, "/approval-tasks/my_dossiers/")
      && new URL(response.url()).searchParams.get("queue") === "actionable",
  );
  await openPage(page, "/taches");
  const managerQueue = await managerQueueResponse;
  expect(managerQueue.status(), "la file du chef d'agence doit charger").toBe(200);
  const managerRows = await managerQueue.json() as {
    results: Array<{ id: string; reference: string; is_actionable: boolean; my_step_order: number | null }>;
  };
  const managerRow = managerRows.results.find((row) => row.id === createdApplication.id);
  expect(managerRow, "le dossier doit apparaître dans la file du chef d'agence").toMatchObject({
    reference: createdApplication.reference,
    is_actionable: true,
    my_step_order: managerTask!.step_order,
  });
  await page.locator(".valid-card").filter({ hasText: createdApplication.reference }).click();
  await expect(page).toHaveURL(new RegExp(`/dossiers/${createdApplication.id}$`));
  await page.locator("#sec-decision").getByLabel("Favorable", { exact: true }).check();
  const managerDecisionResponse = page.waitForResponse((response) =>
    isApiResponse(response, `/approval-tasks/${managerTask!.id}/decide/`, "POST"),
  );
  await page.getByRole("button", { name: "Valider et transmettre" }).click();
  const managerDecision = await managerDecisionResponse;
  expect(managerDecision.status(), "la décision d'agence doit réussir").toBe(200);
  const approvedWorkflow = await managerDecision.json() as {
    status: string;
    tasks: Array<{ status: string; step_order: number }>;
  };
  expect(approvedWorkflow.status).toBe("APPROVED");
  expect(approvedWorkflow.tasks.every((task) => task.status === "APPROVED")).toBe(true);
  const finalApplication = await browserApiGet(page, `/credit-applications/${createdApplication.id}/`);
  expect(finalApplication).toMatchObject({
    id: createdApplication.id,
    status: "APPROVED",
  });

  await switchSessionUser(page, "fil01_admin", password!);
  const formalizationContext = page.waitForResponse((response) =>
    isApiResponse(response, "/guarantee-formalizations/compose-context/"),
  );
  await openPage(page, `/formalisations/nouvelle?client=${createdApplication.client}&application=${createdApplication.id}&guarantee=${createdGuarantee.id}`);
  expect((await formalizationContext).status(), "les garanties du dossier doivent être proposées à la formalisation").toBe(200);
  await expect(page.getByRole("heading", { name: "Nouvelle formalisation" })).toBeVisible();
  await page.getByLabel("Notaire / étude").fill("Étude de recette");
  await page.getByLabel("Réf. dossier notaire").fill("NOT-E2E-001");
  await page.getByLabel("Commentaire").fill("Formalisation interactive de la garantie créée dans le parcours.");
  const createFormalization = page.waitForResponse((response) =>
    isApiResponse(response, "/guarantee-formalizations/", "POST"),
  );
  await page.getByRole("button", { name: "Mettre dans le circuit" }).click();
  const createFormalizationResponse = await createFormalization;
  expect(createFormalizationResponse.status(), "le brouillon de formalisation doit être enregistré").toBe(201);
  const formalization = await createFormalizationResponse.json() as {
    id: string; guarantee: string; status: string;
  };
  expect(formalization).toMatchObject({ guarantee: createdGuarantee.id, status: "DRAFT" });
  await expect(page).toHaveURL(new RegExp(`/formalisations/${formalization.id}$`));

  const startFormalization = page.waitForResponse((response) =>
    isApiResponse(response, `/guarantee-formalizations/${formalization.id}/start/`, "POST"),
  );
  await page.getByRole("button", { name: "Démarrer" }).click();
  expect((await startFormalization).status(), "la formalisation doit passer au suivi juridique").toBe(200);
  const submitFormalization = page.waitForResponse((response) =>
    isApiResponse(response, `/guarantee-formalizations/${formalization.id}/submit/`, "POST"),
  );
  await page.getByRole("button", { name: "Soumettre au circuit" }).click();
  const submittedFormalization = await submitFormalization;
  expect(submittedFormalization.status(), "la formalisation doit rejoindre son circuit de validation").toBe(200);
  expect(await submittedFormalization.json()).toMatchObject({ id: formalization.id, status: "IN_APPROVAL" });

  expect(apiErrors, "réponses API en erreur").toEqual([]);
  expect(pageErrors, "erreurs JavaScript du navigateur").toEqual([]);
});

test("écrans de modules accessibles à l'administrateur de groupe", async ({ page }) => {
  const username = process.env.FINFLOW_GROUP_SMOKE_USERNAME;
  const password = process.env.FINFLOW_GROUP_SMOKE_PASSWORD;
  test.skip(!username || !password, "Définir les identifiants de recette groupe pour auditer les modules.");

  const apiErrors: string[] = [];
  const pageErrors: string[] = [];
  page.on("response", (response) => {
    if (new URL(response.url()).pathname.startsWith(`${apiBasePath}/`) && response.status() >= 400) {
      apiErrors.push(`${response.request().method()} ${apiPath(response)} → ${response.status()}`);
    }
  });
  page.on("pageerror", (error) => pageErrors.push(error.message));

  await openPage(page, "/login");
  await page.getByPlaceholder("ex. FIL01").fill("FIL01");
  await page.getByPlaceholder("votre identifiant").fill(username!);
  await page.getByPlaceholder("••••••••").fill(password!);
  const loginResponse = page.waitForResponse((response) => isApiResponse(response, "/auth/token/", "POST"));
  await page.getByRole("button", { name: "Se connecter" }).click();
  expect((await loginResponse).status()).toBe(200);

  const readOnlyModuleRoutes = [
    "/",
    "/profil",
    "/clients",
    "/dossiers",
    "/prets",
    "/taches",
    "/cautions",
    "/garanties",
    "/mains-levees",
    "/dations",
    "/formalisations",
    "/documents",
    "/recouvrement",
    "/admin/filiales",
    "/consolidation",
    "/admin/agences",
    "/admin/utilisateurs",
    "/admin/roles",
    "/admin/produits",
    "/admin/referentiels-metier",
    "/admin/intervenants-juridiques",
    "/admin/circuits",
    "/admin/delegations",
    "/admin/contrats",
    "/admin/connecteurs",
    "/admin/alertes",
    "/admin/politique-credit",
    "/admin/configuration",
    "/admin/stockage",
    "/admin/sauvegardes",
    "/admin/tranches-recouvrement",
    "/admin/regles-escalade",
    "/admin/audit",
    // These legacy/secondary routes have no sidebar entry, so use a full navigation last.
    "/produits",
    "/apres-vente",
  ];
  const moduleIssues: string[] = [];
  const sidebarToggle = page.locator(".sidebar-toggle.desktop-only");
  if (await sidebarToggle.getAttribute("aria-label") === "Déployer le menu") {
    await sidebarToggle.click();
  }
  for (const toggle of await page.locator(".sidebar .nav-group-toggle").all()) {
    if (await toggle.isVisible() && await toggle.getAttribute("aria-expanded") === "false") {
      await toggle.click();
    }
  }
  for (const route of readOnlyModuleRoutes) {
    const routeApiErrorStart = apiErrors.length;
    const routePageErrorStart = pageErrors.length;
    if (route === "/profil") {
      await page.locator(".user-chip").click();
      await page.getByRole("menuitem", { name: "Mon profil" }).click();
    } else {
      const link = page.locator(`.sidebar a.nav-link[href="${route}"]`).first();
      if (await link.count() === 0) {
        // Some routes are legacy entry points or are reached from another module, not the sidebar.
        await openPage(page, route);
      } else {
        await link.click();
      }
    }
    await expect.poll(() => new URL(page.url()).pathname, { message: "Ouverture de " + route }).toBe(route);
    const main = page.locator("main");
    try {
      await expect(main).toBeVisible({ timeout: 5_000 });
      await expect(main).toContainText(/\S/, { timeout: 5_000 });
      await page.waitForLoadState("networkidle", { timeout: 5_000 }).catch(() => undefined);
    } catch {
      moduleIssues.push(`${route}: écran principal absent ou vide`);
      continue;
    }
    const routeApiErrors = apiErrors.slice(routeApiErrorStart);
    const routePageErrors = pageErrors.slice(routePageErrorStart);
    if (routeApiErrors.length > 0) moduleIssues.push(`${route}: ${routeApiErrors.join(", ")}`);
    if (routePageErrors.length > 0) moduleIssues.push(`${route}: JavaScript ${routePageErrors.join(", ")}`);
  }

  expect(
    moduleIssues,
    `écrans ou API en erreur pendant le parcours des modules: ${moduleIssues.join(" | ")}`,
  ).toEqual([]);
  expect(apiErrors, "réponses API en erreur").toEqual([]);
  expect(pageErrors, "erreurs JavaScript du navigateur").toEqual([]);
});

test("publication réelle d'une configuration et application au prochain dossier", async ({ page }) => {
  const groupUsername = process.env.FINFLOW_GROUP_SMOKE_USERNAME;
  const password = process.env.FINFLOW_GROUP_SMOKE_PASSWORD;
  test.skip(!groupUsername || !password, "Définir les identifiants de recette groupe pour auditer la publication.");

  const apiErrors: string[] = [];
  const pageErrors: string[] = [];
  page.on("response", (response) => {
    if (new URL(response.url()).pathname.startsWith(`${apiBasePath}/`) && response.status() >= 400) {
      apiErrors.push(`${response.request().method()} ${apiPath(response)} → ${response.status()}`);
    }
  });
  page.on("pageerror", (error) => pageErrors.push(error.message));

  await openPage(page, "/login");
  await page.getByPlaceholder("ex. FIL01").fill("FIL01");
  await page.getByPlaceholder("votre identifiant").fill(groupUsername!);
  await page.getByPlaceholder("••••••••").fill(password!);
  const groupLogin = page.waitForResponse((response) => isApiResponse(response, "/auth/token/", "POST"));
  await page.getByRole("button", { name: "Se connecter" }).click();
  expect((await groupLogin).status()).toBe(200);
  await expect(page).not.toHaveURL(/\/login/);

  const tenantSwitcher = page.locator(".tenant-switcher");
  await expect(tenantSwitcher).toBeVisible();
  const fil01Option = tenantSwitcher.locator("option").filter({ hasText: "FIL01 —" });
  const tenantId = await fil01Option.getAttribute("value");
  expect(tenantId, "la filiale de recette doit être sélectionnable").toBeTruthy();
  await tenantSwitcher.selectOption(tenantId!);

  const profileCode = `e2e-config-${Date.now()}`;
  await openPage(page, "/admin/configuration");
  await expect(page.getByRole("heading", { name: "Centre de configuration" })).toBeVisible();
  await page.getByRole("button", { name: "Nouveau profil" }).click();
  await page.getByLabel("Code stable").fill(profileCode);
  await page.getByLabel("Intitulé").fill("Profil de recette intégration");
  await page.getByLabel("Motif de modification").fill("Vérification du cycle réel de publication et de son application.");
  await page.getByLabel(/Mois de relevés examinés/).fill("6");
  await page.getByRole("checkbox", { name: "Validité de l'accord" }).check();
  const approvalValidity = page.locator(".field").filter({ hasText: "Validité de l'accord" }).locator('input[type="number"]');
  await approvalValidity.fill("60");

  const createProfile = page.waitForResponse((response) =>
    isApiResponse(response, "/configuration-profiles/", "POST"),
  );
  await page.getByRole("button", { name: "Enregistrer le brouillon" }).click();
  const createProfileResponse = await createProfile;
  expect(createProfileResponse.status(), "le profil doit être créé par l'interface").toBe(201);
  const createdProfile = await createProfileResponse.json() as { id: string; code: string; status: string };
  expect(createdProfile).toMatchObject({ code: profileCode, status: "DRAFT" });

  const preview = page.waitForResponse((response) =>
    isApiResponse(response, `/configuration-profiles/${createdProfile.id}/preview/`, "POST"),
  );
  await page.getByRole("button", { name: "Simuler le profil enregistré" }).click();
  const previewResponse = await preview;
  expect(previewResponse.status(), "l'aperçu doit résoudre les valeurs de la règle").toBe(200);
  const previewBody = await previewResponse.json() as {
    after: {
      analysis: { minimum_bank_statement_months: number };
      policy: { approval_validity_days: number };
      sources: Array<{ code: string }>;
    };
  };
  expect(previewBody.after.analysis.minimum_bank_statement_months).toBe(6);
  expect(previewBody.after.policy.approval_validity_days).toBe(60);
  expect(previewBody.after.sources.map((source) => source.code)).toContain(profileCode);

  const submitProfile = page.waitForResponse((response) =>
    isApiResponse(response, `/configuration-profiles/${createdProfile.id}/submit/`, "POST"),
  );
  await page.getByRole("button", { name: "Soumettre à validation" }).click();
  expect((await submitProfile).status(), "la soumission à validation doit réussir").toBe(200);
  await expect(page.locator(".card-title").filter({ hasText: "Profil de recette intégration — v1 — À valider" })).toBeVisible();

  await switchSessionUser(page, "fil01_admin", password!);
  await openPage(page, "/admin/configuration");
  const profileRow = page.getByRole("row").filter({ hasText: profileCode });
  await expect(profileRow).toBeVisible();
  await profileRow.getByRole("button", { name: "Ouvrir" }).click();
  const publishProfile = page.waitForResponse((response) =>
    isApiResponse(response, `/configuration-profiles/${createdProfile.id}/publish/`, "POST"),
  );
  await page.getByRole("button", { name: "Publier" }).click();
  const publishResponse = await publishProfile;
  expect(publishResponse.status(), "un second acteur habilité doit pouvoir publier le profil").toBe(200);
  expect(await publishResponse.json()).toMatchObject({ id: createdProfile.id, status: "PUBLISHED" });

  const clientLookup = page.waitForResponse((response) => {
    return isApiResponse(response, "/clients/")
      && new URL(response.url()).searchParams.get("search") === "CLI-0001";
  });
  await openPage(page, "/dossiers/nouveau");
  await page.getByPlaceholder("Matricule Core Banking, nom, dénomination ou référence…").fill("CLI-0001");
  expect((await clientLookup).status()).toBe(200);
  await page.getByRole("button", { name: /Awa Koné/ }).click();
  const product = page.getByLabel("Type de crédit");
  const applicationConfiguration = page.waitForResponse((response) =>
    isApiResponse(response, "/credit-applications/configuration-context/"),
  );
  await product.selectOption({ label: "Trésorerie standard" });
  expect((await applicationConfiguration).status(), "les exigences applicables doivent être chargées avant l'enregistrement").toBe(200);
  await page.getByLabel("Montant demandé").fill("250000");
  await page.getByLabel("Durée du crédit (mois)").fill("12");
  const createApplication = page.waitForResponse((response) =>
    isApiResponse(response, "/credit-applications/", "POST"),
  );
  await page.getByRole("button", { name: "Enregistrer le dossier" }).click();
  const applicationResponse = await createApplication;
  expect(applicationResponse.status()).toBe(201);
  const application = await applicationResponse.json() as { id: string; status: string };
  expect(application.status).toBe("DRAFT");

  const readiness = page.waitForResponse((response) =>
    isApiResponse(response, `/credit-applications/${application.id}/readiness/`),
  );
  await openPage(page, `/dossiers/${application.id}`);
  const readinessResponse = await readiness;
  expect(readinessResponse.status()).toBe(200);
  const readinessBody = await readinessResponse.json() as {
    configuration: {
      analysis: { minimum_bank_statement_months: number };
      policy: { approval_validity_days: number };
      sources: Array<{ code: string }>;
    };
  };
  expect(readinessBody.configuration.analysis.minimum_bank_statement_months).toBe(6);
  expect(readinessBody.configuration.policy.approval_validity_days).toBe(60);
  expect(readinessBody.configuration.sources.map((source) => source.code)).toContain(profileCode);

  await openPage(page, `/dossiers/${application.id}/cautions/nouvelle`);
  await page.getByRole("button", { name: "Créer une nouvelle caution" }).click();
  const suretyName = `Caution E2E ${Date.now()}`;
  await page.getByRole("textbox", { name: "Nom *", exact: true }).fill(suretyName);
  await page.getByLabel("Prénom", { exact: true }).fill("Solidaire");
  await expect(page.getByLabel("Devise du plafond")).toHaveValue("XOF");
  await page.getByLabel("Plafond", { exact: true }).fill("200000");
  const createSurety = page.waitForResponse((response) =>
    isApiResponse(response, "/sureties/", "POST"),
  );
  await page.getByRole("button", { name: "Enregistrer la caution" }).click();
  const createSuretyResponse = await createSurety;
  expect(createSuretyResponse.status(), "la caution doit être créée par l'interface").toBe(201);
  const surety = await createSuretyResponse.json() as { id: string; display_name: string; commitment_ceiling: string; ceiling_currency: string };
  expect(surety.display_name).toContain(suretyName);
  expect(surety.commitment_ceiling).toBe("200000.00");
  expect(surety.ceiling_currency).toBe("XOF");

  await page.getByLabel("Montant engagé (XOF)").fill("100000");
  const createEngagement = page.waitForResponse((response) =>
    isApiResponse(response, "/surety-engagements/", "POST"),
  );
  await page.getByRole("button", { name: "Rattacher la caution" }).click();
  const engagementResponse = await createEngagement;
  expect(engagementResponse.status(), "l'engagement doit être rattaché au dossier").toBe(201);
  expect(await engagementResponse.json()).toMatchObject({
    application: application.id,
    surety: surety.id,
    amount: "100000.00",
    engagement_type: "SOLIDAIRE",
  });

  expect(apiErrors, "réponses API en erreur").toEqual([]);
  expect(pageErrors, "erreurs JavaScript du navigateur").toEqual([]);
});

test("suivi de recouvrement : action de relance et promesse enregistrées", async ({ page }) => {
  const apiErrors: string[] = [];
  const pageErrors: string[] = [];
  page.on("response", (response) => {
    if (new URL(response.url()).pathname.startsWith(`${apiBasePath}/`) && response.status() >= 400) {
      apiErrors.push(`${response.request().method()} ${apiPath(response)} → ${response.status()}`);
    }
  });
  page.on("pageerror", (error) => pageErrors.push(error.message));

  await loginDemoAdmin(page);

  const casesResponse = page.waitForResponse((response) => isApiResponse(response, "/collection-cases/"));
  await openPage(page, "/recouvrement");
  expect((await casesResponse).status(), "la liste de recouvrement doit charger").toBe(200);
  await expect(page.getByRole("heading", { name: "Recouvrement", exact: true })).toBeVisible();
  const casesBody = await (await casesResponse).json() as {
    results: Array<{ id: string; application_reference: string; can_operate: boolean }>;
  };
  const operableCase = casesBody.results.find((item) => item.can_operate && item.application_reference);
  expect(operableCase, "un dossier de démonstration doit être accessible à l'administrateur").toBeTruthy();

  const caseDetailResponse = page.waitForResponse((response) =>
    isApiResponse(response, `/collection-cases/${operableCase!.id}/`),
  );
  await page.locator(".list-table-region tbody tr").filter({ hasText: operableCase!.application_reference }).click();
  expect((await caseDetailResponse).status(), "le détail du dossier de recouvrement doit charger").toBe(200);
  const actionsCard = page.locator(".card").filter({
    has: page.locator(".card-title", { hasText: "Historique des actions" }),
  });
  const actionDate = new Date().toISOString().slice(0, 10);
  const followUpDate = new Date(Date.now() + 2 * 24 * 60 * 60 * 1000).toISOString().slice(0, 10);
  const actionResult = `Contact E2E ${Date.now()}`;
  await actionsCard.getByLabel("Date", { exact: true }).fill(actionDate);
  await actionsCard.getByLabel("Résultat", { exact: true }).fill(actionResult);
  await actionsCard.getByLabel("Suivi prévu", { exact: true }).fill(followUpDate);
  await actionsCard.getByLabel("Commentaire", { exact: true }).fill("Relance interactive depuis le dossier de recette.");
  const createAction = page.waitForResponse((response) => isApiResponse(response, "/collection-actions/", "POST"));
  await actionsCard.getByRole("button", { name: "Ajouter l'action" }).click();
  const actionResponse = await createAction;
  expect(actionResponse.status(), "l'action de relance doit être enregistrée").toBe(201);
  const createdAction = await actionResponse.json() as {
    id: string; case: string; action_type: string; result: string; next_follow_up_date: string;
  };
  expect(createdAction).toMatchObject({
    case: operableCase!.id,
    action_type: "CALL",
    result: actionResult,
    next_follow_up_date: followUpDate,
  });

  const promisesCard = page.locator(".card").filter({
    has: page.locator(".card-title", { hasText: "Promesses de paiement" }),
  });
  await promisesCard.getByLabel("Montant", { exact: true }).fill("1000");
  await promisesCard.getByLabel("Date promise", { exact: true }).fill(followUpDate);
  const createPromise = page.waitForResponse((response) => isApiResponse(response, "/payment-promises/", "POST"));
  await promisesCard.getByRole("button", { name: "Enregistrer la promesse" }).click();
  const promiseResponse = await createPromise;
  expect(promiseResponse.status(), "la promesse de paiement doit être enregistrée").toBe(201);
  const createdPromise = await promiseResponse.json() as {
    id: string; case: string; amount: string; promised_date: string; status: string;
  };
  expect(createdPromise).toMatchObject({
    case: operableCase!.id,
    amount: "1000.00",
    promised_date: followUpDate,
    status: "PENDING",
  });

  await openPage(page, `/recouvrement/${operableCase!.id}`);
  const persistedBody = await browserApiGet<{
    actions: Array<{ id: string; result: string }>;
    promises: Array<{ id: string; amount: string }>;
    next_action_date: string;
  }>(page, `/collection-cases/${operableCase!.id}/`);
  expect(persistedBody.actions).toContainEqual(expect.objectContaining({ id: createdAction.id, result: actionResult }));
  expect(persistedBody.promises).toContainEqual(expect.objectContaining({ id: createdPromise.id, amount: "1000.00" }));
  expect(persistedBody.next_action_date).toBe(followUpDate);
  expect(apiErrors, "réponses API en erreur").toEqual([]);
  expect(pageErrors, "erreurs JavaScript du navigateur").toEqual([]);
});

test("le navigateur transmet la planification des sauvegardes à l’API et relit la configuration confirmée", async ({ page }) => {
  test.skip(process.env.FINFLOW_ISOLATED_API_TEST !== "1" || !process.env.FINFLOW_BACKUP_AGENT_DIR,
    "Requiert le dossier d’échange isolé de la recette.");
  const root = process.env.FINFLOW_BACKUP_AGENT_DIR!;
  await mkdir(join(root, "requests"), { recursive: true });
  await mkdir(join(root, "results"), { recursive: true });
  const now = new Date().toISOString();
  const report = { updated_at: now, config: null, history: [], last_success_at: null, next_run_at: null };
  await writeFile(join(root, "inventory.json"), JSON.stringify({ updated_at: now, destinations: [
    { id: "partage", kind: "network", path: "/mnt/partage", label: "Archives", available: true, free_bytes: 6e9 },
  ] }));
  await writeFile(join(root, "state.json"), JSON.stringify(report));
  await loginDemoAdmin(page);
  await openPage(page, "/admin/sauvegardes");
  await expect(page.getByText("Accès réservé aux administrateurs Groupe.")).toBeVisible();
  await switchSessionUser(page, process.env.FINFLOW_GROUP_SMOKE_USERNAME!, process.env.FINFLOW_GROUP_SMOKE_PASSWORD!);
  await openPage(page, "/admin/configuration");
  await page.locator("main").getByRole("link", { name: "Sauvegardes" }).click();
  await page.getByLabel("Destination de sauvegarde").selectOption("partage");
  await page.getByLabel("Sous-dossier").fill("FinFlow/Crédits");
  await page.getByLabel("Conservation (jours)").fill("42");
  await page.getByLabel("Fuseau horaire").fill("UTC");
  const submit = page.waitForResponse(response => isApiResponse(response, "/backup-settings/", "PUT"));
  await page.getByRole("button", { name: "Enregistrer la configuration" }).click();
  const response = await submit;
  expect(response.status(), await response.text()).toBe(202);
  const { job } = await response.json();
  const published = JSON.parse(await readFile(join(root, "requests", job.id + ".json"), "utf8"));
  expect(published).toMatchObject({ id: job.id, action: "configure", config: {
    destination_id: "partage", folder: "FinFlow/Crédits", frequency: "daily", retention_days: 42, timezone: "UTC", enabled: true,
  } });
  // La recette de l'interface simule uniquement la confirmation du service Ubuntu.
  await writeFile(join(root, "state.json"), JSON.stringify({ ...report, config: published.config, next_run_at: now }));
  await writeFile(join(root, "results", job.id + ".json"), JSON.stringify({
    id: job.id, status: "succeeded", message: "Paramètres de sauvegarde enregistrés.", updated_at: now,
  }));
  await expect(page.getByRole("status").filter({ hasText: "Paramètres de sauvegarde enregistrés." })).toBeVisible();
  await page.reload({ waitUntil: "domcontentloaded" });
  await expect(page.getByLabel("Sous-dossier")).toHaveValue("FinFlow/Crédits");
  await expect(page.getByLabel("Conservation (jours)")).toHaveValue("42");
  await expect(page.getByRole("button", { name: "Sauvegarder maintenant" })).toBeEnabled();
});

test("le changement de disque serveur transmet la demande et restitue le résultat après reconnexion", async ({ page }) => {
  test.skip(process.env.FINFLOW_ISOLATED_API_TEST !== "1" || process.env.FINFLOW_SMOKE_DISK_MOVE !== "1"
    || process.env.STORAGE_BACKEND !== "s3", "Requiert la file isolée de recette et un MinIO serveur.");
  const root = process.env.FINFLOW_STORAGE_AGENT_DIR!;
  await mkdir(join(root, "requests"), { recursive: true });
  await mkdir(join(root, "results"), { recursive: true });
  const inventory = (current_path: string) => writeFile(join(root, "inventory.json"), JSON.stringify({
    current_path, updated_at: new Date().toISOString(),
    disks: [{ id: "pieces", label: "Disque des pièces", path: "/mnt/data", available: true, free_bytes: 40e9 }],
  }));
  await inventory("/srv/finflow/minio");
  await loginDemoAdmin(page);
  await switchSessionUser(page, process.env.FINFLOW_GROUP_SMOKE_USERNAME!, process.env.FINFLOW_GROUP_SMOKE_PASSWORD!);
  await openPage(page, "/admin/stockage");
  await page.getByLabel("Disque du serveur").selectOption("pieces");
  await page.getByLabel("Dossier sur le disque").fill("Pièces de crédit/Archives 2026");
  await page.getByRole("checkbox", { name: /Je confirme le transfert/ }).check();
  const created = page.waitForResponse(response => isApiResponse(response, "/attachment-storage/server-location/", "POST"));
  await page.getByRole("button", { name: "Transférer les pièces du serveur" }).click();
  const response = await created;
  expect(response.status(), await response.text()).toBe(202);
  const { job } = await response.json();
  const published = JSON.parse(await readFile(join(root, "requests", job.id + ".json"), "utf8"));
  expect(published).toMatchObject({ id: job.id, disk_id: "pieces", folder: "Pièces de crédit/Archives 2026" });
  await page.reload({ waitUntil: "domcontentloaded" });
  await expect(page.getByText("Transfert en attente", { exact: true })).toBeVisible();
  await inventory("/mnt/data/Pièces de crédit/Archives 2026");
  // Le simulateur produit les mêmes résultats que l'agent de déplacement du serveur.
  await writeFile(join(root, "results", job.id + ".json"), JSON.stringify({
    id: job.id, status: "succeeded", message: "Copie vérifiée.", updated_at: new Date().toISOString(),
  }));
  await expect(page.getByText("Transfert terminé", { exact: true })).toBeVisible();
  await expect(page.getByText("/mnt/data/Pièces de crédit/Archives 2026", { exact: true })).toBeVisible();
  await switchSessionUser(page, process.env.FINFLOW_GROUP_SMOKE_USERNAME!, process.env.FINFLOW_GROUP_SMOKE_PASSWORD!);
  await openPage(page, "/admin/stockage");
  await expect(page.getByText("/mnt/data/Pièces de crédit/Archives 2026", { exact: true })).toBeVisible();
});

test("stockage MinIO sur serveur et NAS : activer, déposer et relire depuis le dossier et la GED", async ({ page }) => {
  test.skip(process.env.FINFLOW_ISOLATED_API_TEST !== "1" || !process.env.FINFLOW_NAS_S3_ENDPOINT_URL,
    "Nécessite une base isolée et deux destinations MinIO de recette.");
  await loginDemoAdmin(page);
  const token = await page.evaluate(() => localStorage.getItem("finflow_access"));
  const headers = { Authorization: "Bearer " + token };
  const { results } = await browserApiGet<{ results: { id: string; reference: string }[] }>(
    page, "/credit-applications/?status=DRAFT");
  const dossier = results[0];
  expect(dossier, "dossier de crédit de recette").toBeTruthy();
  await switchSessionUser(page, process.env.FINFLOW_GROUP_SMOKE_USERNAME!, process.env.FINFLOW_GROUP_SMOKE_PASSWORD!);
  await openPage(page, "/admin/configuration");
  await page.locator("main").getByRole("link", { name: "Stockage des pièces jointes" }).click();
  const destination = page.getByRole("combobox", { name: "Destination des pièces jointes" });
  const activate = page.getByRole("button", { name: "Activer cette destination" });
  await expect(destination).toHaveValue("server");
  const pieces: { id: string; label: string; key: string; content: Buffer; publicHost?: string }[] = [];
  for (const target of ["server", "nas", "server"]) {
    await destination.selectOption(target);
    const probe = page.waitForResponse(r => isApiResponse(r, "/attachment-storage/test/", "POST"));
    await page.getByRole("button", { name: "Tester le dépôt et la relecture" }).click();
    expect((await probe).status()).toBe(200);
    await expect(page.getByRole("status").filter({ hasText: "Dépôt et relecture vérifiés" })).toBeVisible({ timeout: 25_000 });
    if (pieces.length) {
      const saved = page.waitForResponse(r => isApiResponse(r, "/attachment-storage/", "PUT"));
      await activate.click();
      expect((await saved).status()).toBe(200);
    }
    await page.reload({ waitUntil: "domcontentloaded" });
    await expect(destination).toHaveValue(target);
    if (pieces.length < 2) {
      const label = "Recette stockage " + target + " " + randomUUID();
      const file = { name: target + ".pdf", mimeType: "application/pdf",
        buffer: Buffer.from("%PDF-1.4\n% " + label + "\n%%EOF\n") };
      const upload = await page.request.post("/api/v1/credit-documents/", {
        headers, multipart: { application: dossier.id, label, file },
      });
      expect(upload.status(), await upload.text()).toBe(201);
      const { id } = await upload.json();
      const publicHost = target === "nas" ? new URL(process.env.FINFLOW_NAS_S3_PUBLIC_ENDPOINT_URL!).host
        : process.env.AWS_S3_CUSTOM_DOMAIN;
      pieces.push({ id, label, content: file.buffer, publicHost,
        key: "/credits/FIL01/" + dossier.reference + "/pieces-jointes/" + id + "/" + file.name });
    }
    for (const piece of pieces) {
      const document = await page.request.get("/api/v1/credit-documents/" + piece.id + "/", { headers });
      const ged = await page.request.get("/api/v1/documents/", { headers, params: { search: piece.label } });
      expect(document.status()).toBe(200);
      expect(ged.status()).toBe(200);
      const row = (await ged.json()).results.find((item: { name: string }) => item.name === piece.label);
      expect(row, "pièce visible dans la GED").toBeTruthy();
      for (const link of [(await document.json()).file, row.file_url]) {
        const url = new URL(link);
        if (piece.publicHost) expect(url.host).toBe(piece.publicHost);
        expect(decodeURIComponent(url.pathname)).toContain(piece.key);
        const readback = await page.request.get(link);
        expect(readback.status()).toBe(200);
        expect(await readback.body()).toEqual(piece.content);
      }
    }
  }
});

test("classement documentaire : relire la même pièce depuis le brouillon et la GED", async ({ page, context }) => {
  test.skip(process.env.FINFLOW_ISOLATED_API_TEST !== "1", "Nécessite un dossier de la base isolée.");
  await loginDemoAdmin(page);
  const drafts = await browserApiGet<{ results: { id: string; reference: string; status: string }[] }>(
    page, "/credit-applications/?status=DRAFT",
  );
  const dossier = drafts.results.find(item => item.status === "DRAFT");
  if (!dossier) throw new Error("Le jeu de recette doit contenir un dossier de crédit en brouillon.");

  const label = `Justificatif de classement ${randomUUID()}`;
  const file = {
    name: "justificatif.png", mimeType: "image/png",
    buffer: Buffer.from("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+jP6kAAAAASUVORK5CYII=", "base64"),
  };
  const bearer = await page.evaluate(() => localStorage.getItem("finflow_access"));
  const upload = await page.request.post("/api/v1/credit-documents/", {
    headers: { Authorization: `Bearer ${bearer}` }, multipart: { application: dossier.id, label, file },
  });
  expect(upload.status(), await upload.text()).toBe(201);
  const piece = await upload.json();
  const key = `/credits/FIL01/${dossier.reference}/pieces-jointes/${piece.id}/${file.name}`;

  async function checkVisibleDocument(click: () => Promise<void>) {
    const opened = context.waitForEvent("page");
    await click();
    const tab = await opened;
    await tab.waitForURL(url => decodeURIComponent(url.pathname).endsWith(key));
    const response = await tab.request.get(tab.url());
    expect(response.status()).toBe(200);
    expect(await response.body()).toEqual(file.buffer);
    await tab.close();
  }

  await openPage(page, `/dossiers/${dossier.id}#sec-documents`);
  const section = page.locator("#sec-documents");
  const heading = section.getByRole("button", { name: "Fichiers déjà joints" });
  if (await heading.getAttribute("aria-expanded") === "false") await heading.click();
  await checkVisibleDocument(() => section.getByRole("link", { name: label }).click());
  await openPage(page, "/documents");
  await page.getByPlaceholder("Nom de fichier, catégorie, déposant…").fill(label);
  const row = page.getByRole("row").filter({ has: page.getByRole("cell", { name: label }) });
  await expect(row.getByRole("link", { name: dossier.reference })).toHaveAttribute("href", `/dossiers/${dossier.id}`);
  await checkVisibleDocument(() => row.getByText(label, { exact: true }).click());
});

test("GED : renouveler une pièce échue sur la base de recette", async ({ page }) => {
  test.skip(process.env.FINFLOW_ISOLATED_API_TEST !== "1", "Recette sur base isolée uniquement.");
  await loginDemoAdmin(page);
  const headers = await page.evaluate(() => ({
    Authorization: `Bearer ${localStorage.getItem("finflow_access")}`,
    "X-Tenant-Id": localStorage.getItem("finflow_tenant") || "",
  }));
  const name = `Attestation recette ${Date.now()}`;
  const category = await page.request.post("/api/v1/document-categories/", { headers,
    data: { code: `REC${Date.now()}`, label: name, tracks_expiry: true } });
  expect(category.status(), await category.text()).toBe(201);
  const file = (v: number) => ({ name: `attestation-${v}.pdf`, mimeType: "application/pdf",
    buffer: Buffer.from(`%PDF-1.4\n1 0 obj << /Type /Catalog >> endobj\n% version ${v}\n%%EOF`) });
  const uploaded = await page.request.post("/api/v1/documents/", { headers, multipart: {
    category: (await category.json()).id, name, expiry_date: "2020-01-01", file: file(1),
  }});
  expect(uploaded.status(), await uploaded.text()).toBe(201);
  const id = (await uploaded.json()).id;
  await openPage(page, "/documents");
  await page.getByText("Pièces à renouveler", { exact: true }).click();
  const row = page.locator("details").filter({ has: page.getByText("Pièces à renouveler", { exact: true }) }).getByRole("row").filter({ has: page.getByRole("cell", { name, exact: true }) });
  await row.getByRole("button", { name: "Prendre en charge" }).click();
  const updated = await page.request.patch(`/api/v1/documents/${id}/`, { headers, multipart: {
    expiry_date: "2099-01-01", file: file(2),
  }});
  expect(updated.status(), await updated.text()).toBe(200);
  const verified = await page.request.post(`/api/v1/documents/${id}/verify/`, { headers,
    data: { status: "VERIFIED", comment: "Nouvelle preuve de recette" } });
  expect(verified.status(), await verified.text()).toBe(200);
  await row.getByRole("button", { name: "Associer la pièce renouvelée" }).click();
  await row.getByLabel("Pièce vérifiée").selectOption(id);
  await row.getByRole("button", { name: "Clôturer", exact: true }).click();
  await expect(row).toHaveCount(0);
  await page.getByLabel("Afficher les renouvellements clôturés").check();
  await expect(row).toContainText("Clôturé");
});

test("GED : filtrer les pièces et enregistrer leur vérification documentaire", async ({ page }) => {
  const password = process.env.FINFLOW_SMOKE_PASSWORD;
  test.skip(!password, "Définir FINFLOW_SMOKE_PASSWORD pour lancer le smoke test API.");

  const apiErrors: string[] = [];
  const pageErrors: string[] = [];
  page.on("response", (response) => {
    if (new URL(response.url()).pathname.startsWith(`${apiBasePath}/`) && response.status() >= 400) {
      apiErrors.push(`${response.request().method()} ${apiPath(response)} → ${response.status()}`);
    }
  });
  page.on("pageerror", (error) => pageErrors.push(error.message));

  await openPage(page, "/login");
  await page.getByPlaceholder("ex. FIL01").fill("FIL01");
  await page.getByPlaceholder("votre identifiant").fill("fil01_admin");
  await page.getByPlaceholder("••••••••").fill(password!);
  const loginResponse = page.waitForResponse((response) => isApiResponse(response, "/auth/token/", "POST"));
  await page.getByRole("button", { name: "Se connecter" }).click();
  expect((await loginResponse).status()).toBe(200);
  await expect(page).not.toHaveURL(/\/login/);

  const documentsResponse = page.waitForResponse((response) => isApiResponse(response, "/documents/"));
  await openPage(page, "/documents");
  expect((await documentsResponse).status(), "la GED doit charger ses documents").toBe(200);
  await expect(page.getByRole("heading", { name: "GED — Documents" })).toBeVisible();
  const documents = await (await documentsResponse).json() as {
    results: Array<{ id: string; name: string; file_url: string | null; expiry_date: string | null; verification_status: string }>;
  };
  const pendingDocument = documents.results.find((document) =>
    document.verification_status === "PENDING"
    && Boolean(document.file_url)
    && (!document.expiry_date || document.expiry_date >= new Date().toISOString().slice(0, 10)),
  );
  expect(pendingDocument, "une pièce non expirée doit pouvoir être vérifiée").toBeTruthy();

  const documentRow = page.getByRole("row").filter({ hasText: pendingDocument!.name });
  await expect(documentRow).toBeVisible();
  const verificationComment = `Contrôle GED E2E ${Date.now()}`;
  await documentRow.getByLabel("Commentaire de vérification").fill(verificationComment);
  const verifyDocument = page.waitForResponse((response) =>
    isApiResponse(response, `/documents/${pendingDocument!.id}/verify/`, "POST"),
  );
  await documentRow.getByRole("button", { name: "Vérifier" }).click();
  const verifyResponse = await verifyDocument;
  expect(verifyResponse.status(), "la vérification de la pièce doit être enregistrée").toBe(200);
  expect(await verifyResponse.json()).toMatchObject({
    id: pendingDocument!.id,
    verification_status: "VERIFIED",
    verification_comment: verificationComment,
  });

  const refreshedDocuments = page.waitForResponse((response) => isApiResponse(response, "/documents/"));
  await page.reload({ waitUntil: "domcontentloaded" });
  const refreshedResponse = await refreshedDocuments;
  expect(refreshedResponse.status(), "la GED doit relire la pièce après rechargement").toBe(200);
  const refreshedBody = await refreshedResponse.json() as {
    results: Array<{ id: string; verification_status: string; verification_comment: string }>;
  };
  expect(refreshedBody.results).toContainEqual(expect.objectContaining({
    id: pendingDocument!.id,
    verification_status: "VERIFIED",
    verification_comment: verificationComment,
  }));
  await expect(documentRow.getByText("Vérifié", { exact: true })).toBeVisible();
  expect(apiErrors, "réponses API en erreur").toEqual([]);
  expect(pageErrors, "erreurs JavaScript du navigateur").toEqual([]);
});

test("RBAC : un profil lecteur consulte la GED sans pouvoir vérifier une pièce", async ({ page }) => {
  const password = process.env.FINFLOW_SMOKE_PASSWORD;
  test.skip(!password, "Définir FINFLOW_SMOKE_PASSWORD pour lancer le smoke test API.");

  await openPage(page, "/login");
  await page.getByPlaceholder("ex. FIL01").fill("FIL01");
  await page.getByPlaceholder("votre identifiant").fill("fil01_lecteur");
  await page.getByPlaceholder("••••••••").fill(password!);
  const loginResponse = page.waitForResponse((response) => isApiResponse(response, "/auth/token/", "POST"));
  await page.getByRole("button", { name: "Se connecter" }).click();
  const authenticated = await loginResponse;
  expect(authenticated.status(), "le profil lecteur doit pouvoir se connecter").toBe(200);
  const authBody = await authenticated.json() as { access: string };
  await expect(page).not.toHaveURL(/\/login/);

  const documentsResponse = page.waitForResponse((response) => isApiResponse(response, "/documents/"));
  await openPage(page, "/documents");
  expect((await documentsResponse).status(), "le lecteur doit pouvoir consulter la GED").toBe(200);
  const documents = await (await documentsResponse).json() as {
    results: Array<{ id: string; verification_status: string }>;
  };
  const pendingDocument = documents.results.find((document) => document.verification_status === "PENDING");
  expect(pendingDocument, "le jeu de recette doit contenir une pièce en attente").toBeTruthy();
  await expect(page.getByLabel("Commentaire de vérification")).toHaveCount(0);
  await expect(page.getByRole("button", { name: "Vérifier" })).toHaveCount(0);

  const deniedWrite = await page.request.post(
    new URL(`/api/v1/documents/${pendingDocument!.id}/verify/`, page.url()).toString(),
    {
      headers: { Authorization: `Bearer ${authBody.access}` },
      data: { status: "VERIFIED", comment: "Tentative non autorisée du profil lecteur." },
    },
  );
  expect(deniedWrite.status(), "l'API doit refuser la vérification au profil lecteur").toBe(403);
});

test("main levée : création, dépôt de la demande, génération de l'acte et soumission", async ({ page }) => {
  await loginDemoAdmin(page);
  const apiErrors: string[] = [];
  const pageErrors: string[] = [];
  page.on("response", (response) => {
    if (new URL(response.url()).pathname.startsWith(`${apiBasePath}/`) && response.status() >= 400) {
      apiErrors.push(`${response.request().method()} ${apiPath(response)} → ${response.status()}`);
    }
  });
  page.on("pageerror", (error) => pageErrors.push(error.message));

  type ReleaseContext = {
    client_id: string;
    cbs_client_id: string;
    guarantees: Array<{
      id: string;
      application: string | null;
      status: string;
      process_busy: unknown;
    }>;
    credits: Array<{
      application_id: string;
      loan_id: string | null;
      cbs_loan_reference: string;
      cbs_settled: boolean | null;
    }>;
  };
  const guaranteeList = await browserApiGet<{
    results: Array<{
      id: string;
      client: string;
      application: string | null;
      status: string;
      process_busy: unknown;
    }>;
  }>(page, "/guarantees/?status=ACTIVE&page_size=200");
  const contextByClient = new Map<string, ReleaseContext>();
  let selected: {
    clientId: string;
    applicationId: string;
    guaranteeId: string;
  } | null = null;

  for (const guarantee of guaranteeList.results) {
    if (guarantee.status !== "ACTIVE" || guarantee.process_busy) continue;
    let context = contextByClient.get(guarantee.client);
    if (!context) {
      context = await browserApiGet<ReleaseContext>(
        page,
        `/guarantee-releases/client-context/?client=${encodeURIComponent(guarantee.client)}`,
      );
      contextByClient.set(guarantee.client, context);
    }
    const availableGuarantee = context.guarantees.find(
      (candidate) => candidate.id === guarantee.id && !candidate.process_busy,
    );
    if (!availableGuarantee || !context.cbs_client_id) continue;
    const credit = context.credits.find(
      (candidate) =>
        candidate.cbs_settled === true
        && Boolean(candidate.cbs_loan_reference)
        && (!availableGuarantee.application
          || candidate.application_id === availableGuarantee.application),
    );
    if (!credit) continue;
    selected = {
      clientId: guarantee.client,
      applicationId: credit.application_id,
      guaranteeId: guarantee.id,
    };
    break;
  }
  expect(selected, "la recette doit fournir une garantie active libre et un crédit soldé simulé").toBeTruthy();

  const contextResponse = page.waitForResponse((response) =>
    isApiResponse(response, "/guarantee-releases/client-context/")
      && new URL(response.url()).searchParams.get("client") === selected!.clientId,
  );
  await openPage(
    page,
    `/mains-levees/nouvelle?client=${selected!.clientId}&application=${selected!.applicationId}&guarantee=${selected!.guaranteeId}`,
  );
  expect((await contextResponse).status(), "le contexte de composition doit se charger").toBe(200);
  await expect(page.getByRole("heading", { name: "Nouvelle main levée" })).toBeVisible();
  const createResponsePromise = page.waitForResponse((response) =>
    isApiResponse(response, "/guarantee-releases/", "POST"),
  );
  await page.getByRole("button", { name: "Créer le brouillon" }).click();
  const createResponse = await createResponsePromise;
  expect(createResponse.status(), "le brouillon de main levée doit être créé").toBe(201);
  const created = await createResponse.json() as { id: string; status: string; has_client_demande: boolean };
  expect(created.id).toBeTruthy();
  expect(created.status).toBe("DRAFT");
  expect(created.has_client_demande).toBe(false);

  await page.getByLabel("Fichier demande").setInputFiles({
    name: "demande-client-e2e.pdf",
    mimeType: "application/pdf",
    buffer: Buffer.from("%PDF-1.4\n% recette isolée\n%%EOF\n"),
  });
  const uploadResponsePromise = page.waitForResponse((response) =>
    isApiResponse(response, `/guarantee-releases/${created.id}/documents/`, "POST"),
  );
  await page.getByRole("button", { name: "Charger la demande" }).click();
  const uploadResponse = await uploadResponsePromise;
  expect(uploadResponse.status(), "la demande client doit être jointe").toBe(201);

  const generateResponsePromise = page.waitForResponse((response) =>
    isApiResponse(response, `/guarantee-releases/${created.id}/generate-acte/`, "POST"),
  );
  await page.getByRole("button", { name: "Générer l'acte" }).click();
  const generateResponse = await generateResponsePromise;
  expect(generateResponse.status(), "l'acte doit être généré").toBe(200);
  expect(await generateResponse.json()).toMatchObject({
    id: created.id,
    has_generated_acte: true,
  });

  const submitResponsePromise = page.waitForResponse((response) =>
    isApiResponse(response, `/guarantee-releases/${created.id}/submit/`, "POST"),
  );
  await page.getByRole("button", { name: "Soumettre au circuit" }).click();
  const submitResponse = await submitResponsePromise;
  expect(submitResponse.status(), "la main levée doit démarrer son circuit").toBe(200);
  expect(await submitResponse.json()).toMatchObject({
    id: created.id,
    status: "IN_APPROVAL",
  });

  const persisted = await browserApiGet<{ id: string; status: string; has_client_demande: boolean; has_generated_acte: boolean }>(
    page,
    `/guarantee-releases/${created.id}/`,
  );
  expect(persisted).toMatchObject({
    id: created.id,
    status: "IN_APPROVAL",
    has_client_demande: true,
    has_generated_acte: true,
  });
  expect(apiErrors, "réponses API en erreur").toEqual([]);
  expect(pageErrors, "erreurs JavaScript du navigateur").toEqual([]);
});

test("dation : situation individuelle du prêt, création d'un bien et soumission au circuit", async ({ page }) => {
  test.skip(process.env.FINFLOW_ISOLATED_API_TEST !== "1", "Ce test configure le connecteur temporaire de la filiale de recette.");
  await loginDemoAdmin(page);
  const review = connectorReviewer(page);
  const apiErrors: string[] = [];
  const pageErrors: string[] = [];
  page.on("response", (response) => {
    if (new URL(response.url()).pathname.startsWith(`${apiBasePath}/`) && response.status() >= 400) {
      apiErrors.push(`${response.request().method()} ${apiPath(response)} → ${response.status()}`);
    }
  });
  page.on("pageerror", (error) => pageErrors.push(error.message));

  const apps = await browserApiGet<{ results: Array<{ id: string; reference: string; currency: string; client: string }> }>(
    page, "/credit-applications/?status=DISBURSED&search=DEMO-CR-DISB-1",
  );
  const app = apps.results.find(item => item.reference === "DEMO-CR-DISB-1");
  expect(app, "le dossier de crédit décaissé doit exister dans la filiale de recette").toBeTruthy();
  const client = await browserApiGet<{id: string; cbs_client_id: string}>(page, `/clients/${app!.client}/`);
  const loans = await browserApiGet<{results: Array<{id: string; core_banking_reference: string; currency: string}>}>(
    page, `/loans/?application=${app!.id}&status=ACTIVE`,
  );
  expect(loans.results).toHaveLength(1);
  const loan = loans.results[0];
  const reference = loan.core_banking_reference;
  expect(reference).toBeTruthy();
  expect(client.cbs_client_id).toBeTruthy();
  expect(loan.currency).toBe(app!.currency);
  const loanClaim = {source: "CBS", loan_id: loan.id, client_id: client.id, reference, currency: loan.currency};
  const date = new Date().toISOString().slice(0, 10);
  const calls: string[] = [];
  const bank = createServer(async (req, res) => {
    const chunks: Buffer[] = [];
    for await (const chunk of req) chunks.push(Buffer.from(chunk));
    const body = JSON.parse(Buffer.concat(chunks).toString("utf8") || "{}");
    res.setHeader("content-type", "application/json");
    if (req.method !== "POST" || req.url !== "/situation-pret" || body.refDemande !== reference
        || body.codeAdherent !== client.cbs_client_id || req.headers.authorization !== "Bearer dation-recette") {
      res.writeHead(404);
      return res.end(JSON.stringify({responseCode: 404}));
    }
    calls.push(body.refDemande);
    res.end(JSON.stringify({responseCode: 200, codeAdherent: client.cbs_client_id, encoursTotalClient: "9000000", datas: [
      {refDemande: "AUTRE-PRET", encours: "7500000", devise: loan.currency, dateSituation: date},
      {refDemande: reference, encours: "1500000", devise: loan.currency, dateSituation: date},
    ]}));
  });
  const previous = await browserApiGet<{results: Array<{id: string}>}>(page, "/cbs-connectors/?is_active=true");
  expect(previous.results).toHaveLength(1);
  const originalId = previous.results[0].id;
  let temporaryId = "";
  let originalDisabled = false;
  let temporaryActive = false;
  await new Promise<void>((resolve, reject) => {
    bank.once("error", reject);
    bank.listen(0, "127.0.0.1", resolve);
  });
  try {
    const address = bank.address();
    if (!address || typeof address === "string") throw new Error("Adresse de la banque de recette indisponible.");
    const access = await page.evaluate(() => localStorage.getItem("finflow_access"));
    const createdConnector = await page.request.post("/api/v1/cbs-connectors/", {
      headers: {Authorization: `Bearer ${access}`},
      data: {name: `Recette dation ${randomUUID()}`, protocol: "REST", is_active: false,
        base_url: `http://127.0.0.1:${address.port}`, auth_config: {access_token: "dation-recette"},
        mapping_rules: {force_simulate: false, disbursement: {mode: "CBS", execution_mode: "LOCAL"},
          endpoints: {crd_situation: "situation-pret"}}},
    });
    expect(createdConnector.status()).toBe(201);
    temporaryId = (await createdConnector.json()).id;
    expect(await review(await patchConnector(page, originalId, {is_active: false}), originalId)).toMatchObject({is_active: false});
    originalDisabled = true;
    expect(await review(await patchConnector(page, temporaryId, {is_active: true}), temporaryId, true)).toMatchObject({is_active: true});
    temporaryActive = true;
    await openPage(page, `/dations/nouvelle?client=${client.id}`);
    await expect(page.getByRole("heading", { name: "Nouvelle dation en paiement" })).toBeVisible();
    const previewPromise = page.waitForResponse((response) =>
      isApiResponse(response, "/dation-requests/preview-cbs/")
        && new URL(response.url()).searchParams.get("application") === app!.id,
    );
    await page.getByRole("combobox", {name: "Dossier du prêt visé *", exact: true}).selectOption(app!.id);
    const preview = await previewPromise;
    expect(preview.status(), "la situation individuelle du prêt doit être consultable").toBe(200);
    expect(await preview.json()).toMatchObject({currency: loan.currency, total_outstanding: "1500000",
      loan_reference: reference, cbs_client_id: client.cbs_client_id, checked_at: date, source: "CBS"});
    await expect(page.locator(".dation-coverage").getByText(reference, {exact: true})).toBeVisible();
    const assetsSection = page.locator(".form-section").filter({ hasText: "3. Biens additionnels" });
    await assetsSection.getByRole("button", { name: "Ajouter", exact: true }).click();
    const assetDescription = `Bien recette ${Date.now()}`;
    await assetsSection.getByLabel("Description du bien").fill(assetDescription);
    await assetsSection.getByLabel("Valeur retenue").fill("1750000");

    const createResponsePromise = page.waitForResponse((response) =>
      isApiResponse(response, "/dation-requests/", "POST"),
    );
    await page.getByRole("button", { name: "Créer le brouillon" }).click();
    const createResponse = await createResponsePromise;
    expect(createResponse.status(), "le brouillon de dation doit être créé").toBe(201);
    const created = await createResponse.json() as {
      id: string;
      status: string;
      assets: Array<{ description: string; value: string }>;
    };
    expect(created).toMatchObject({status: "DRAFT", application: app!.id, cbs_currency: loan.currency,
      cbs_total_outstanding: "1500000.00", cbs_raw: {loan_claim: loanClaim}});
    expect(created.assets).toContainEqual(expect.objectContaining({
      description: assetDescription,
      value: "1750000.00",
    }));

    const submitResponsePromise = page.waitForResponse((response) =>
      isApiResponse(response, `/dation-requests/${created.id}/submit/`, "POST"),
    );
    await page.getByRole("button", { name: "Soumettre au circuit" }).click();
    const submitResponse = await submitResponsePromise;
    expect(submitResponse.status(), "la dation doit démarrer son circuit").toBe(200);
    expect(await submitResponse.json()).toMatchObject({ id: created.id, status: "IN_APPROVAL" });

    const persisted = await browserApiGet<{ id: string; status: string; assets: Array<{ description: string }> }>(
      page,
      `/dation-requests/${created.id}/`,
    );
    expect(persisted).toMatchObject({status: "IN_APPROVAL", application: app!.id,
      cbs_total_outstanding: "1500000.00", cbs_raw: {loan_claim: loanClaim}});
    expect(persisted.assets).toContainEqual(expect.objectContaining({ description: assetDescription }));
    expect(calls.length, "relecture du prêt à l’aperçu, à la création et à la soumission").toBeGreaterThanOrEqual(3);
    expect(apiErrors, "réponses API en erreur").toEqual([]);
    expect(pageErrors, "erreurs JavaScript du navigateur").toEqual([]);
  } finally {
    try {
      if (temporaryActive) await review(await patchConnector(page, temporaryId, {is_active: false}), temporaryId);
      if (originalDisabled) await review(await patchConnector(page, originalId, {is_active: true}), originalId);
    } finally {
      await new Promise<void>(resolve => bank.close(() => resolve()));
    }
  }
});

test("contentieux : création depuis le recouvrement et persistance d'un événement juridique", async ({ page }) => {
  await loginDemoAdmin(page);
  const apiErrors: string[] = [];
  const pageErrors: string[] = [];
  page.on("response", (response) => {
    if (new URL(response.url()).pathname.startsWith(`${apiBasePath}/`) && response.status() >= 400) {
      apiErrors.push(`${response.request().method()} ${apiPath(response)} → ${response.status()}`);
    }
  });
  page.on("pageerror", (error) => pageErrors.push(error.message));

  const collectionCases = await browserApiGet<{
    results: Array<{ id: string; can_operate: boolean }>;
  }>(page, "/collection-cases/?open=1&page_size=200");
  const collectionCase = collectionCases.results.find((item) => item.can_operate);
  expect(collectionCase, "un dossier de recouvrement ouvert et opérable doit être disponible").toBeTruthy();

  const caseResponsePromise = page.waitForResponse((response) =>
    isApiResponse(response, `/collection-cases/${collectionCase!.id}/`),
  );
  await openPage(page, `/recouvrement/${collectionCase!.id}`);
  expect((await caseResponsePromise).status(), "la fiche recouvrement doit se charger").toBe(200);
  await expect(page.getByRole("button", { name: "Nouvelle procédure" })).toBeVisible();

  const createResponsePromise = page.waitForResponse((response) =>
    isApiResponse(response, "/litigations/", "POST"),
  );
  await page.getByRole("button", { name: "Nouvelle procédure" }).click();
  const createResponse = await createResponsePromise;
  expect(createResponse.status(), "la procédure doit être créée depuis le recouvrement").toBe(201);
  const litigation = await createResponse.json() as { id: string; case: string; status: string; events: unknown[] };
  expect(litigation).toMatchObject({ case: collectionCase!.id, status: "PRE_LITIGATION", events: [] });

  await expect(page.getByRole("heading", { name: "Procédure contentieuse" })).toBeVisible();
  const eventForm = page.locator("form").filter({
    has: page.getByRole("button", { name: "Ajouter", exact: true }),
  }).first();
  const eventDate = new Date(Date.now() + 7 * 24 * 60 * 60 * 1000).toISOString().slice(0, 10);
  const eventComment = `Audience de recette ${Date.now()}`;
  await eventForm.getByLabel("Date").fill(eventDate);
  await eventForm.getByLabel("Heure").fill("10:30");
  await eventForm.getByLabel("Lieu").fill("Tribunal de recette");
  await eventForm.getByLabel("Commentaire").fill(eventComment);
  const eventResponsePromise = page.waitForResponse((response) =>
    isApiResponse(response, `/litigations/${litigation.id}/events/`, "POST"),
  );
  await eventForm.getByRole("button", { name: "Ajouter", exact: true }).click();
  const eventResponse = await eventResponsePromise;
  expect(eventResponse.status(), "l'événement doit être enregistré").toBe(201);
  const event = await eventResponse.json() as {
    id: string;
    event_type: string;
    event_date: string;
    event_time: string;
    location: string;
    comment: string;
  };
  expect(event).toMatchObject({
    event_type: "HEARING",
    event_date: eventDate,
    event_time: "10:30:00",
    location: "Tribunal de recette",
    comment: eventComment,
  });

  const persistedPromise = page.waitForResponse((response) =>
    isApiResponse(response, `/litigations/${litigation.id}/`),
  );
  await page.reload({ waitUntil: "domcontentloaded" });
  const persistedResponse = await persistedPromise;
  expect(persistedResponse.status(), "la procédure et son agenda doivent être relisibles").toBe(200);
  const persisted = await persistedResponse.json() as {
    events: Array<{ id: string; comment: string; location: string }>;
  };
  expect(persisted.events).toContainEqual(expect.objectContaining({
    id: event.id,
    comment: eventComment,
    location: "Tribunal de recette",
  }));
  expect(apiErrors, "réponses API en erreur").toEqual([]);
  expect(pageErrors, "erreurs JavaScript du navigateur").toEqual([]);
});
