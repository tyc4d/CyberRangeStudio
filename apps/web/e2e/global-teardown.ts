import fs from "node:fs";
import path from "node:path";
import { e2eUser } from "./auth";

export default function globalTeardown() {
  e2eUser("delete");
  fs.rmSync(process.env.CR_E2E_AUTH_STATE!, { force: true });
  try { fs.rmdirSync(path.dirname(process.env.CR_E2E_AUTH_STATE!)); } catch { /* not empty: not only ours */ }
}
