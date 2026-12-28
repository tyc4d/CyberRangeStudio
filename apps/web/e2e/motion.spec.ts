// Motion contract for the flow editor, checked in a real browser against a real scenario:
//  - a dependency line is drawn ONCE when it is created and is static afterwards (no looping "traffic" on any line);
//  - loading an existing scenario animates no lines at all;
//  - with prefers-reduced-motion the draw and the entrances are gone, while loading indicators still exist.
// Seeds its own small scenario (no LLM), so it does not depend on what other specs or runs left behind; it never saves.
import { expect, test, type Page } from "@playwright/test";
import { asInstructor } from "./auth";
import { relayGets } from "./net-relay";
import { seedScenario } from "./seed";
import zh from "../src/i18n/zh-TW";

// UI text comes from the zh-TW locale file (the app's default language), so selectors follow the locale keys
// instead of repeating the wording. Roles, labels and test ids stay the anchors.
type K = keyof typeof zh;
/** A message as the page renders it. Placeholders without a value stay as written. */
const L = (k: K, v: Record<string, string | number> = {}) => zh[k].replace(/\{(\w+)\}/g, (m, n: string) => (n in v ? String(v[n]) : m));
const esc = (s: string) => s.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
/** Whole-text pattern for a message whose placeholders are numbers. */
const R = (k: K) => new RegExp(`^${esc(zh[k]).replace(/\\\{\w+\\\}/g, "\\d+")}$`);
/** The longest fixed part of a message whose variable values the test does not know. */
const P = (k: K) => zh[k].split(/\{\w+\}/).map((s) => s.trim()).sort((a, b) => b.length - a.length)[0];

test.beforeEach(async ({ context, baseURL }) => { await relayGets(context, baseURL); });

/** Open the flow editor on a scenario this test seeds itself (4 actions, 3 relations), and wait until the graph has
 *  finished rendering: every relation has its line, and the fit-to-view that follows the first layout has settled.
 *  Counting or dragging before that point raced the render (the old helper picked whichever scenario was newest). */
async function openFlow(page: Page): Promise<void> {
  const id = seedScenario();
  const ir = await (await page.request.get(`/api/scenario/${id}`, asInstructor())).json();
  await page.addInitScript((sid) => localStorage.setItem("cr.scenario", sid), id);
  await page.goto("/flow");
  await expect(page.locator(".react-flow__node")).toHaveCount(ir.actions.length);
  await expect(page.locator(".react-flow__edge")).toHaveCount(ir.relations.length);
  await settled(page);
}

/** The canvas is still: the first node's box is the same on two consecutive reads 150 ms apart. */
async function settled(page: Page) {
  const box = async () => JSON.stringify(await page.locator(".react-flow__node").first().boundingBox());
  let last = "";
  await expect.poll(async () => { const prev = last; last = await box(); await page.waitForTimeout(150); return prev !== "" && prev === (await box()); }, { timeout: 10_000 }).toBe(true);
}

/** Infinite animations currently running on graph lines or nodes. Spinners / progress bars are not graph elements. */
const loopingGraphAnimations = (page: Page) => page.evaluate(() =>
  document.getAnimations().filter((a) => {
    const t = (a.effect as KeyframeEffect | null)?.target as Element | null;
    return !!t?.closest(".react-flow") && a.effect?.getComputedTiming().iterations === Infinity;
  }).length);

/** Add a new action from the toolbar and pull a dependency line from an existing node onto it. */
async function connectNewDependency(page: Page) {
  await page.getByRole("toolbar", { name: L("fl.tools") }).getByRole("button", { name: L("fl.k.dependency"), exact: true }).click();
  const nodesBefore = await page.locator(".react-flow__node").count();
  const before = await page.locator(".react-flow__edge").count();
  await page.getByRole("toolbar", { name: L("fl.tools") }).getByRole("button", { name: `＋ ${L("fl.addStep")}` }).click();
  // The new node exists and the canvas has stopped moving before the handles are measured for the drag.
  await expect(page.locator(".react-flow__node")).toHaveCount(nodesBefore + 1);
  await settled(page);
  const source = page.locator(".react-flow__node").first().locator(".react-flow__handle.source");
  const target = page.locator(".react-flow__node").last().locator(".react-flow__handle.target");
  const s = (await source.boundingBox())!;
  const t = (await target.boundingBox())!;
  await page.mouse.move(s.x + s.width / 2, s.y + s.height / 2);
  await page.mouse.down();
  await page.mouse.move((s.x + t.x) / 2, (s.y + t.y) / 2, { steps: 6 });
  await page.mouse.move(t.x + t.width / 2, t.y + t.height / 2, { steps: 6 });
  await page.mouse.up();
  await expect(page.locator(".react-flow__edge")).toHaveCount(before + 1);
}

test("依賴連線只在建立時畫一次，之後靜止；既有連線載入時不動", async ({ page }) => {
  await openFlow(page);

  // Existing lines: nothing marked fresh, nothing looping.
  await expect(page.locator(".react-flow__edge.fresh, .react-flow__edge.fresh-fade")).toHaveCount(0);
  expect(await loopingGraphAnimations(page)).toBe(0);

  await connectNewDependency(page);
  const line = page.locator(".react-flow__edge.fresh .react-flow__edge-path").first();
  await expect(line).toHaveAttribute("pathLength", "1");
  const iterations = await line.evaluate((el) => el.getAnimations().map((a) => a.effect?.getComputedTiming().iterations));
  expect(iterations, "the draw runs exactly once").toEqual([1]);
  // After it finishes the line is fully drawn and nothing on the canvas is still moving.
  await expect.poll(() => line.evaluate((el) => getComputedStyle(el).strokeDashoffset)).toBe("0px");
  await expect.poll(() => line.evaluate((el) => el.getAnimations().filter((a) => a.playState === "running").length)).toBe(0);
  expect(await loopingGraphAnimations(page)).toBe(0);

  // The new, unconfirmed dependency is reported by the design check and labelled as unconfirmed, not as done.
  await expect(page.getByTestId("validation-console")).toContainText(L("fl.lv.warn"));
  await expect(page.locator(".edge-label.hold").last()).toHaveText(`${L("fl.k.dependency")} · ${L("fl.unconfirmed")}`);
  await expect(page.getByText(L("fl.unsaved")).first()).toBeVisible();
});

test.describe("prefers-reduced-motion", () => {
  test.use({ reducedMotion: "reduce" });

  test("關閉位移與描繪動畫，但狀態仍可辨識", async ({ page }) => {
    await openFlow(page);
    // Page entrance is a short fade, not a slide.
    // The workspace entrance is opacity-only by design; the context dock is the part that would otherwise slide.
    expect(await page.locator(".context-dock .swap").evaluate((el) => getComputedStyle(el).animationName)).toBe("fade-only");

    await connectNewDependency(page);
    const line = page.locator(".react-flow__edge.fresh .react-flow__edge-path").first();
    expect(await line.evaluate((el) => el.getAnimations().length), "no draw-on animation").toBe(0);
    expect(await line.evaluate((el) => getComputedStyle(el).strokeDashoffset)).toBe("0px");
    // The new node appears without travelling.
    expect(await page.locator(".gnode.fresh").evaluate((el) => getComputedStyle(el).animationName)).toBe("fade-only");

    // Home hero: the GSAP line draw is not registered at all under reduced motion.
    await page.getByRole("navigation", { name: L("shell.workflow") }).getByRole("link", { name: L("stage.home"), exact: true }).click();
    await expect(page.getByTestId("rangeline")).toBeVisible();
    const hero = await page.getByTestId("rangeline").locator(".rail-done").evaluate((el) => getComputedStyle(el).transform);
    expect(["none", "matrix(1, 0, 0, 1, 0, 0)"]).toContain(hero);
  });
});
