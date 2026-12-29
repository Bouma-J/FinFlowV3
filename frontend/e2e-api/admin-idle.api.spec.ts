import type { Page } from "@playwright/test";
import { expect, test } from "./fixtures";
import { randomUUID } from "node:crypto";

async function signIn(page: Page) {
  await page.locator("#id_username").fill(process.env.FINFLOW_GROUP_SMOKE_USERNAME!);
  await page.locator("#id_password").fill(process.env.FINFLOW_GROUP_SMOKE_PASSWORD!);
  await page.locator("#login-form [type=submit]").click();
}

test("l’administration technique conserve un formulaire ouvert après inactivité", async ({ page, context, recipeServers }) => {
  test.skip(process.env.FINFLOW_ISOLATED_API_TEST !== "1", "Nécessite la base de recette isolée.");
  test.setTimeout(240_000);
  const base = recipeServers.djangoBaseURL!;
  await page.goto(base + "/django-admin/login/");
  await signIn(page);
  await expect(page).toHaveURL(base + "/django-admin/");
  await page.goto(base + "/django-admin/tenants/agency/add/");
  const code = "R-" + randomUUID().slice(0, 8);
  const form = page.locator("#agency_form");
  await form.locator("#id_tenant").selectOption({ index: 1 });
  await form.locator("#id_code").fill(code);
  await form.locator("#id_name").fill("Recette continuité");
  const oldCsrf = await form.locator("input[name=csrfmiddlewaretoken]").inputValue();
  const dialog = page.getByRole("dialog", { name: "Session verrouillée" });
  await expect(dialog).toBeVisible({ timeout: 155_000 });
  const opened = context.waitForEvent("page");
  await dialog.getByRole("link", { name: "Se reconnecter" }).click();
  const login = await opened;
  await signIn(login);
  await expect(login).toHaveURL(base + "/django-admin/session/confirmed/");
  await login.close();
  await page.bringToFront();
  // La vérification au retour sur l'onglet peut refermer le dialogue avant le clic.
  await page.locator("#admin-session-dialog").evaluate(element => {
    if ((element as HTMLDialogElement).open) element.querySelector("button")?.click();
  });
  await expect(dialog).toBeHidden();
  await expect(form.locator("#id_code")).toHaveValue(code);
  await expect(form.locator("#id_name")).toHaveValue("Recette continuité");
  expect(await form.locator("input[name=csrfmiddlewaretoken]").inputValue() === oldCsrf).toBe(false);
  await form.locator("[name=_save]").click();
  await expect(page).toHaveURL(base + "/django-admin/tenants/agency/");
  await expect(page.getByText(code, { exact: true })).toBeVisible();
});
