// QA: login -> import -> analysis -> flow -> dependencies -> topology -> IaC -> deploy -> report, by clicking the real UI.
// Nothing is mocked. If the import test fails (for example, no LLM access), it stays FAILED, and the later stages run on
// a SEEDED scenario: a real earlier analysis result (scripts/qa_seed.py). run-log.json states which one was used.
// Needs an isolated local-docker API. Refuses to run when the API reports any other deploy backend.
//   CR_QA_USER, CR_QA_PASS  instructor account    CR_DATA_DIR, CR_VENV  used only for seeding
//   CR_QA_SEED_IR  analysis result to seed        CR_E2E_ARTIFACTS      output folder
import { execFileSync } from "node:child_process";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { expect, test, type Page } from "@playwright/test";
import { relayGets } from "./net-relay";
import zh from "../src/i18n/zh-TW";

type K = keyof typeof zh;
const L = (k: K, v: Record<string, string | number> = {}) => zh[k].replace(/\{(\w+)\}/g, (m, n: string) => (n in v ? String(v[n]) : m));
const esc = (s: string) => s.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
const either = (a: K, b: K) => new RegExp(`^(${esc(L(a))}|${esc(L(b))})$`);

const HERE = path.dirname(fileURLToPath(import.meta.url));
const ROOT = path.resolve(HERE, "../../..");
const OUT = process.env.CR_E2E_ARTIFACTS || path.join(HERE, "artifacts/qa-pipeline");
const LOG = path.join(OUT, "run-log.json");
const REPORT = path.join(ROOT, "fixtures/cti-candidates/equifax-2017-struts-db/report.md");
const SEED_IR = process.env.CR_QA_SEED_IR || path.join(ROOT, "docs/e2e-evidence/_ir.json");

interface Log { scenario_id: string | null; scenario_source: "imported" | "seeded" | null; stages: any[]; console_errors: string[]; failed_api_calls: string[] }
// A failed test restarts the Playwright worker, so the log lives on disk.
const read = (): Log => JSON.parse(fs.readFileSync(LOG, "utf8"));
const update = (f: (l: Log) => void) => { const l = read(); f(l); fs.writeFileSync(LOG, JSON.stringify(l, null, 2)); };

async function stage(page: Page, name: string, body: () => Promise<string | void>) {
  const t0 = Date.now();
  await test.step(name, async () => {
    let error: string | undefined, note: string | void;
    try { note = await body(); } catch (e) { error = (e instanceof Error ? e.message : String(e)).replace(/\u001b\[\d+m/g, ""); }
    const shot = `screenshots/${name}${error ? "-FAILED" : ""}.png`;
    await page.screenshot({ path: path.join(OUT, shot), fullPage: true, animations: "disabled",
      style: "html, body, #root, .app-shell { height: auto !important; min-height: 100vh; overflow: visible !important; } .main:not(:has(> .workspace)) { overflow: visible !important; }" }).catch(() => {});
    update((l) => l.stages.push({ stage: name, status: error ? "failed" : "passed", ms: Date.now() - t0, screenshot: shot, ...(note ? { note } : {}), ...(error ? { error } : {}) }));
    if (error) throw new Error(error);
  });
}

const link = (page: Page, k: K) => page.getByRole("navigation", { name: L("shell.workflow") }).getByRole("link", { name: L(k) });
const h1 = (page: Page, k: K) => page.getByRole("heading", { level: 1, name: L(k), exact: true });
const noErrors = (page: Page) => expect(page.locator(".notice.err")).toHaveCount(0);

test.beforeAll(async ({ baseURL }, info) => {
  if (!/^http:\/\/(127\.0\.0\.1|localhost)(:\d+)?$/.test(baseURL ?? "")) throw new Error(`localhost only, got ${baseURL}`);
  if (info.workerIndex === 0) {
    fs.mkdirSync(path.join(OUT, "screenshots"), { recursive: true });
    fs.writeFileSync(LOG, JSON.stringify({ scenario_id: null, scenario_source: null, stages: [], console_errors: [], failed_api_calls: [] }));
  }
});

test.beforeEach(async ({ page, context, baseURL }) => {
  await relayGets(context, baseURL);
  page.on("console", (m) => { if (m.type() === "error") update((l) => l.console_errors.push(m.text())); });
  page.on("pageerror", (e) => update((l) => l.console_errors.push(`pageerror: ${e.message}`)));
  page.on("response", (r) => { if (r.url().includes("/api/") && r.status() >= 400) update((l) => l.failed_api_calls.push(`${r.status()} ${r.request().method()} ${new URL(r.url()).pathname}`)); });
  page.on("dialog", (d) => void d.accept());
  await page.goto("/");
  await page.getByLabel(L("login.username")).fill(process.env.CR_QA_USER ?? "");
  await page.getByLabel(L("login.password")).fill(process.env.CR_QA_PASS ?? "");
  await page.getByRole("button", { name: L("login.submit") }).click();
  await expect(page.getByRole("navigation", { name: L("shell.workflow") })).toBeVisible();
});

test("import and analysis", async ({ page }) => {
  await stage(page, "01-import", async () => {
    await page.getByRole("button", { name: `＋ ${L("home.new")}` }).click();
    await expect(h1(page, "imp.title")).toBeVisible();
    await page.locator('input[type="file"]').setInputFiles(REPORT);
    await expect(page.getByLabel(L("imp.kind"))).toHaveValue("markdown");
    await page.getByLabel(L("imp.name")).fill("qa-eval browser import");
    await expect(page.getByRole("button", { name: L("imp.start") })).toBeEnabled();
  });
  await stage(page, "02-analysis", async () => {
    const answer = page.waitForResponse((r) => r.url().endsWith("/api/ingest/analyze"), { timeout: 240_000 });
    await page.getByRole("button", { name: L("imp.start") }).click();
    const r = await answer;
    expect(r.status(), `analyze answered: ${r.ok() ? "" : (await r.text()).slice(0, 300)}`).toBe(200);
    await expect(h1(page, "an.title")).toBeVisible();
    const id = await page.evaluate(() => localStorage.getItem("cr.scenario"));
    const ir = await (await page.request.get(`/api/scenario/${id}`)).json();
    expect(ir.actions.length).toBeGreaterThan(0);
    await noErrors(page);
    update((l) => { l.scenario_id = id; l.scenario_source = "imported"; });
    return `${ir.actions.length} actions, ${ir.hosts.length} hosts, ${ir.services.length} services`;
  });
});

test("flow to report", async ({ page }) => {
  if (!read().scenario_id) {
    const id = execFileSync(path.join(process.env.CR_VENV ?? path.join(ROOT, ".venv"), "bin/python"), [path.join(ROOT, "scripts/qa_seed.py"), SEED_IR]).toString().trim();
    update((l) => { l.scenario_id = id; l.scenario_source = "seeded"; });
  }
  const id = read().scenario_id!;
  const pre = await (await page.request.get(`/api/deploy/${id}/preflight`)).json();
  if (pre.backend && pre.backend !== "local-docker") throw new Error(`refusing to run: deploy backend is ${pre.backend}`);
  await page.evaluate((x) => localStorage.setItem("cr.scenario", x), id);
  await page.reload();
  const scenario = async () => (await page.request.get(`/api/scenario/${id}`)).json();

  await stage(page, "03-analysis-view", async () => {
    await link(page, "stage.analysis").click();
    await expect(h1(page, "an.title")).toBeVisible();
    const ir = await scenario();
    await expect(page.getByText(ir.actions[0].name).first()).toBeVisible();
    await noErrors(page);
    return `${read().scenario_source}: ${ir.actions.length} actions, ${ir.hosts.length} hosts`;
  });
  await stage(page, "04-flow", async () => {
    await link(page, "stage.flow").click();
    await expect(page.locator(".react-flow__node").first()).toBeVisible();
    const bar = page.getByTestId("dep-confirm-bar");
    if (await bar.isVisible()) {
      const all = bar.getByRole("button", { name: L("fl.confirmAll") });
      if (await all.isVisible()) {
        await all.click();
        await page.getByPlaceholder(L("fl.notePh")).fill("qa-eval");
        await page.getByRole("button", { name: L("fl.save"), exact: true }).click();
        await expect(page.getByText(L("fl.saved"))).toBeVisible();
      }
    }
    await noErrors(page);
    return `${await page.locator(".react-flow__node").count()} nodes`;
  });
  await stage(page, "05-dependencies", async () => {
    await link(page, "stage.deps").click();
    await expect(h1(page, "dep.title")).toBeVisible();
    await page.getByRole("button", { name: either("dep.run", "dep.rerun") }).click();
    await expect(page.getByRole("button", { name: L("dep.rerun"), exact: true })).toBeEnabled({ timeout: 60_000 });
    await noErrors(page);
  });
  await stage(page, "06-topology", async () => {
    await link(page, "stage.topology").click();
    await page.getByRole("button", { name: either("tp.plan", "tp.replan") }).click();
    await expect(page.getByTestId("approval-state")).toHaveText(L("tp.notApproved"), { timeout: 60_000 });
    await expect(page.locator(".react-flow__node").first()).toBeVisible();
    await noErrors(page);
    const hosts = (await scenario()).environment_plan.hosts.filter((h: any) => h.id !== "attacker");
    expect(hosts.length, "topology has several victim hosts").toBeGreaterThan(1);
    return `victim hosts: ${hosts.map((h: any) => `${h.id} (${h.role})`).join(", ")}`;
  });
  await stage(page, "07-iac", async () => {
    await link(page, "stage.iac").click();
    await expect(h1(page, "iac.title")).toBeVisible();
    await page.getByRole("button", { name: either("iac.gen", "iac.regen") }).click();
    await expect(page.locator("pre.code")).toContainText("services:", { timeout: 60_000 });
    await noErrors(page);
  });
  await stage(page, "08-approve", async () => {
    await link(page, "stage.topology").click();
    await page.getByRole("button", { name: L("tp.approve") }).click();
    await expect(h1(page, "iac.title")).toBeVisible();
    await link(page, "stage.topology").click();
    await expect(page.getByTestId("approval-state")).toHaveText(L("tp.approved"));
  });
  try {
    await stage(page, "09-deploy", async () => {
      await link(page, "stage.deploy").click();
      const up = page.getByRole("button", { name: L("dp.act.up"), exact: true });
      await expect(up).toBeEnabled();
      await up.click();
      await expect(page.getByText(L("dp.busyUp"))).toBeVisible();
      await expect(page.getByText(L("dp.busyUp"))).toBeHidden({ timeout: 360_000 });
      await noErrors(page);
      await expect.poll(async () => (await (await page.request.get(`/api/deploy/${id}/status`)).json()).state, { timeout: 60_000 }).toBe("running");
      await expect.poll(async () => (await (await page.request.get(`/api/deploy/${id}/health`)).json()).state, { timeout: 120_000 }).toBe("healthy");
      return execFileSync("docker", ["ps", "--filter", `name=cr-demo-${id}`, "--format", "{{.Names}}"]).toString().trim().split("\n").join(", ");
    });
    await stage(page, "10-report", async () => {
      await link(page, "stage.report").click();
      await expect(h1(page, "rp.title")).toBeVisible();
      await page.getByRole("button", { name: either("rp.run", "rp.rerun") }).click();
      await expect(page.getByRole("button", { name: L("rp.rerun"), exact: true })).toBeEnabled({ timeout: 180_000 });
      await noErrors(page);
      const report = await (await page.request.get(`/api/validate/${id}/report`)).json();
      const deployed = report.deployed_host_ids.filter((h: string) => h !== "attacker");
      const left = (report.not_deployed ?? []).map((h: any) => h.host_id);
      expect(deployed.length, "at least one victim host is deployed and checked").toBeGreaterThan(0);
      expect(deployed.length + left.length, "report covers several victim hosts").toBeGreaterThan(1);
      for (const h of [...deployed, ...left]) await expect(page.locator("main")).toContainText(new RegExp(`\\b${h}\\b`));
      for (const k of ["rp.l.env", "rp.l.behavior", "rp.l.chain", "rp.fidelity"] as K[]) await expect(page.getByRole("heading", { name: L(k), exact: true }).first()).toBeVisible();
      return `levels ${JSON.stringify(report.levels)}; ${report.checks.length} checks; deployed ${deployed.join(", ")}; listed as not deployed ${left.join(", ") || "none"}`;
    });
  } finally {
    await stage(page, "11-teardown", async () => {
      await link(page, "stage.deploy").click();
      const down = page.getByRole("button", { name: L("dp.act.down"), exact: true });
      await expect(down).toBeEnabled({ timeout: 30_000 });
      await down.click();
      await expect.poll(() => execFileSync("docker", ["ps", "-a", "--filter", `name=cr-demo-${id}`, "--format", "{{.Names}}"]).toString().trim(), { timeout: 180_000 }).toBe("");
      await noErrors(page);
    });
  }
});
