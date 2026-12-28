// The specs run as a throwaway instructor. global-setup.ts creates it, signs in through the real login endpoint and
// saves the browser session (playwright.config.ts: use.storageState); global-teardown.ts removes the account.
import { execFileSync } from "node:child_process";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const HERE = path.dirname(fileURLToPath(import.meta.url));
const ROOT = path.resolve(HERE, "../../..");
const PYTHON = path.join(process.env.CR_VENV ?? path.join(ROOT, ".venv"), "bin", "python");
export const TOKEN_KEY = "cr.auth.token"; // AUTH_TOKEN_KEY in src/lib/api.ts
export const USER_KEY = "cr.auth.user"; // USER_KEY in src/lib/auth.tsx

export const e2eUser = (action: "create" | "delete") =>
  execFileSync(PYTHON, [path.join(HERE, "e2e-user.py"), action], { stdio: "pipe", timeout: 30_000 });

/** Options for a call the spec itself makes to the API. Deliberately not a global header: that would also be added to
 *  the page's own requests and hide a web app that stopped sending its token. */
export function asInstructor(): { headers: { Authorization: string } } {
  const state = JSON.parse(fs.readFileSync(process.env.CR_E2E_AUTH_STATE!, "utf8"));
  const token = state.origins[0].localStorage.find((x: { name: string }) => x.name === TOKEN_KEY).value;
  return { headers: { Authorization: `Bearer ${token}` } };
}
