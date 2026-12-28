// The login page in a real browser: no session shows only the login form; a wrong password is refused; the right one
// opens the instructor shell and survives a reload; logging out ends the session.
import { expect, test } from "@playwright/test";
import { relayGets } from "./net-relay";
import { TOKEN_KEY } from "./auth";
import zh from "../src/i18n/zh-TW";

test.use({ storageState: { cookies: [], origins: [] } });

test("login: no session, wrong password, right password, reload, logout", async ({ page, context, baseURL }) => {
  await relayGets(context, baseURL);
  await page.goto("/deploy");
  const title = page.getByRole("heading", { level: 1, name: zh["login.title"], exact: true });
  await expect(title).toBeVisible();
  await expect(page.getByRole("navigation")).toHaveCount(0);

  const submit = page.getByRole("button", { name: zh["login.submit"], exact: true });
  await page.getByLabel(zh["login.username"], { exact: true }).fill(process.env.CR_E2E_USER!);
  await page.getByLabel(zh["login.password"], { exact: true }).fill("not-the-password");
  await submit.click();
  await expect(page.getByText(zh["login.bad"])).toBeVisible();

  await page.getByLabel(zh["login.password"], { exact: true }).fill(process.env.CR_E2E_PASS!);
  await submit.click();
  await expect(title).toHaveCount(0);
  await expect(page.locator(".app-shell")).toBeVisible();
  await page.reload();
  await expect(page.locator(".app-shell")).toBeVisible();
  await expect(title).toHaveCount(0);

  const token = await page.evaluate((k) => localStorage.getItem(k), TOKEN_KEY);
  await page.getByRole("button", { name: zh["auth.logout"] }).first().click();
  await expect(title).toBeVisible();
  const me = await page.request.get("/api/auth/me", { headers: { Authorization: `Bearer ${token}` } });
  expect(me.status(), "the server ended the session too").toBe(401);
});
