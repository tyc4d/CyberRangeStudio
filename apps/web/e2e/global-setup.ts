import fs from "node:fs";
import type { FullConfig } from "@playwright/test";
import { e2eUser, TOKEN_KEY, USER_KEY } from "./auth";

export default async function globalSetup(config: FullConfig) {
  const origin = config.projects[0].use.baseURL!;
  e2eUser("create");
  const username = process.env.CR_E2E_USER!;
  const r = await fetch(`${origin}/api/auth/login`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ username, password: process.env.CR_E2E_PASS }),
  });
  if (!r.ok) {
    e2eUser("delete");
    throw new Error(`e2e login failed: HTTP ${r.status}. If the API was already running, CR_DATA_DIR must be the store it uses.`);
  }
  const { token, role } = await r.json();
  const localStorage = [{ name: TOKEN_KEY, value: token }, { name: USER_KEY, value: JSON.stringify({ username, role }) }];
  fs.writeFileSync(process.env.CR_E2E_AUTH_STATE!, JSON.stringify({ cookies: [], origins: [{ origin, localStorage }] }), { mode: 0o600 });
}
