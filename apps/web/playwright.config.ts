import crypto from "node:crypto";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { defineConfig } from "@playwright/test";

// Local-only browser e2e. Both servers are loopback; nothing here talks to an external target.
const API_PORT = Number(process.env.CR_E2E_API_PORT ?? 8077);
// A dedicated port: 5173/5174 are often taken by other dev servers on this host, which may serve different code.
const WEB_PORT = Number(process.env.CR_E2E_WEB_PORT ?? 5184);
const API_URL = `http://127.0.0.1:${API_PORT}`;
const WEB_URL = `http://127.0.0.1:${WEB_PORT}`;

// Throwaway instructor for this run (e2e/auth.ts). Set once here; the worker processes inherit it.
process.env.CR_E2E_USER ??= `e2e_${crypto.randomBytes(4).toString("hex")}`;
process.env.CR_E2E_PASS ??= crypto.randomBytes(18).toString("base64url");
process.env.CR_E2E_AUTH_STATE ??= path.join(fs.mkdtempSync(path.join(os.tmpdir(), "cr-e2e-")), "state.json");

export default defineConfig({
  globalSetup: "./e2e/global-setup.ts",
  globalTeardown: "./e2e/global-teardown.ts",
  testDir: "./e2e",
  outputDir: "./e2e/artifacts/test-results",
  timeout: 10 * 60_000,
  expect: { timeout: 15_000 },
  fullyParallel: false,
  workers: 1,
  retries: 0,
  reporter: [
    ["list"],
    ["json", { outputFile: "e2e/artifacts/results.json" }],
    ["html", { outputFolder: "e2e/artifacts/html-report", open: "never" }],
  ],
  use: {
    baseURL: WEB_URL,
    storageState: process.env.CR_E2E_AUTH_STATE,
    browserName: "chromium",
    viewport: { width: 1440, height: 900 },
    locale: "zh-TW",
    trace: "retain-on-failure",
    video: "retain-on-failure",
    screenshot: "only-on-failure",
  },
  webServer: [
    {
      command: "bash e2e/start-api.sh",
      url: `${API_URL}/api/health`,
      reuseExistingServer: true,
      timeout: 60_000,
      stdout: "ignore",
      stderr: "pipe",
    },
    {
      command: `npx vite --host 127.0.0.1 --port ${WEB_PORT} --strictPort`,
      url: WEB_URL,
      // Own dependency cache: node_modules may be a symlink shared with other checkouts' dev servers, and a server
      // started from a different root re-bundles into the shared cache.
      env: { CR_API_URL: API_URL, CR_VITE_CACHE_DIR: process.env.CR_VITE_CACHE_DIR ?? ".vite-cache", CR_VITE_NO_HMR: "1" },
      reuseExistingServer: true,
      timeout: 60_000,
    },
  ],
});
