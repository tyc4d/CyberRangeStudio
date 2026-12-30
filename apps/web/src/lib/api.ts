import { t } from "../i18n";
// Thin API client. All backend calls go through here. Never touches API keys.
// Endpoint paths other than health/budget/_routers, /scenario/list, /scenario/{id} and /ingest/analyze
// are the frontend's working assumption (see apps/web/README.md). They live only in this file.
import type { FlowRecord,
  AnswerOrigin, ScenarioIR, ValidationReport, InventoryOverride, FlagPlacement, FlagState, ObjectiveKind,
  ValidationPlan, PocManifest, ExecutionResult, ChainValidation, ExportManifest, ScenarioTrace, TraceEvidenceContent,
} from "@contracts";

export interface Budget {
  est_total_usd: number;
  calls: number;
  hard_cap_usd: number;
  stop_new_usd: number;
  note: string;
  by_model: { model: string; calls: number; est_cost_usd: number; input_tokens: number; output_tokens: number }[];
}

export interface AttackInfo { id: string; name: string; tactics: string[]; url: string; description?: string }
export interface ScenarioSummary { id: string; name: string; created_at: string; updated_at: string }
export interface VersionEntry { ir_version: number; note?: string; ts?: string }

/** unimplemented = route not there yet; offline = backend unreachable; auth = not logged in or session ended (401);
 *  error = backend answered with a failure. */
export type ApiErrorKind = "unimplemented" | "offline" | "auth" | "error";

export class ApiError extends Error {
  constructor(
    public status: number,
    public detail: string,
    public method: string,
    public path: string,
    public kind: ApiErrorKind,
    /** Structured error payload (e.g. validation errors, a failed deploy result), when the backend sent one. */
    public data?: unknown,
  ) {
    super(`${status || t("api.networkError")} ${detail}`);
  }
}

export function toApiError(e: unknown): ApiError {
  if (e instanceof ApiError) return e;
  return new ApiError(0, e instanceof Error ? e.message : String(e), "", "", "error");
}

const RETRY_DELAY_MS = 400;

/* ---------- auth token (owned by lib/auth.tsx; kept here so every request can carry it without an import cycle) ---------- */
export const AUTH_TOKEN_KEY = "cr.auth.token";
export function getAuthToken(): string | null {
  try { return localStorage.getItem(AUTH_TOKEN_KEY); } catch { return null; }
}
export function setAuthToken(token: string | null) {
  try { token ? localStorage.setItem(AUTH_TOKEN_KEY, token) : localStorage.removeItem(AUTH_TOKEN_KEY); } catch { /* storage unavailable */ }
}
const authHeader = (): Record<string, string> => {
  const token = getAuthToken();
  return token ? { Authorization: `Bearer ${token}` } : {};
};
/** Called when a request that carried a token gets 401 (session ended), so the auth state can log out. */
let onAuthLost: (() => void) | null = null;
export function setAuthLostHandler(fn: (() => void) | null) { onAuthLost = fn; }

async function req<T>(path: string, init?: RequestInit): Promise<T> {
  const method = init?.method ?? "GET";
  let r: Response;
  const hadToken = !!getAuthToken();
  const send = () => fetch(path, { ...init, headers: { "Content-Type": "application/json", ...authHeader(), ...(init?.headers || {}) } });
  try {
    r = await send();
  } catch (e) {
    // The connection failed before any answer arrived. Browsers cancel in-flight requests when the machine's
    // network interfaces change, which a deploy or teardown on the same host causes (Docker networks come and go).
    // A read is safe to send again once; anything that changes state (POST/PUT/DELETE) is never re-sent.
    if (method !== "GET") throw new ApiError(0, e instanceof Error ? e.message : t("api.offline"), method, path, "offline");
    await new Promise((res) => setTimeout(res, RETRY_DELAY_MS));
    try {
      r = await send();
    } catch (e2) {
      throw new ApiError(0, e2 instanceof Error ? e2.message : t("api.offline"), method, path, "offline");
    }
  }
  const text = await r.text();
  let body: any = undefined;
  let isJson = false;
  if (text) {
    try { body = JSON.parse(text); isJson = true; } catch { /* non-JSON body */ }
  }
  if (!r.ok) {
    const raw = body?.detail ?? body?.message ?? (isJson ? body : text) ?? r.statusText;
    const detail = typeof raw === "string" ? raw : JSON.stringify(raw);
    let kind: ApiErrorKind = "error";
    if (r.status === 401) {
      kind = "auth";
      if (hadToken) onAuthLost?.();
    }
    // FastAPI answers an unknown route with exactly {"detail":"Not Found"}; a real "scenario not found" has its own text.
    else if (r.status === 501 || r.status === 405 || (r.status === 404 && (!isJson || detail === "Not Found"))) kind = "unimplemented";
    // A 5xx without a JSON body comes from the dev proxy / a gateway, i.e. the API process is not reachable.
    // (The API itself uses 502/503 with a JSON detail for real failures such as a failed analysis or deploy.)
    else if (r.status >= 500 && !isJson) kind = "offline";
    throw new ApiError(r.status, detail || r.statusText, method, path, kind, typeof raw === "object" && raw !== null ? raw : undefined);
  }
  return body as T;
}

const post = <T,>(path: string, body?: unknown) =>
  req<T>(path, { method: "POST", body: JSON.stringify(body ?? {}) });

/** Backends may return the IR bare or wrapped; accept the common shapes, never invent content. */
export function extractIr(resp: any): ScenarioIR | null {
  for (const c of [resp, resp?.scenario, resp?.ir, resp?.scenario_ir, resp?.result]) {
    if (c && typeof c === "object" && Array.isArray(c.actions) && Array.isArray(c.relations)) return c as ScenarioIR;
  }
  return null;
}
export function extractScenarioId(resp: any): string | null {
  const ir = extractIr(resp);
  const id = ir?.id ?? resp?.scenario_id ?? resp?.id;
  return typeof id === "string" ? id : null;
}

const enc = encodeURIComponent;

/* ---------- inventory (docs/inventory/DESIGN.md, Resolution contract). Route names: reports/inventory/requests/inv-gui.md ---------- */
export type InventoryTier = "have" | "obtainable" | "unavailable";
export type InventoryVersionBasis = "stated" | "assumed" | "substituted" | "user_supplied";
/** Output of app.planner.inventory.resolve, as the backend decided it. The UI renders it; it never re-derives it. */
export interface InventoryResolution {
  tier: InventoryTier;
  component_id: string | null;
  is_substitute: boolean;
  version_basis: InventoryVersionBasis;
  reproduces_cve: string[];
  substitute_of: string | null;
  reason: string;
  needs_question: boolean;
  question?: { field: string; text: string; suggestions: string[] };
}
/** One row of app.planner.inventory.inventory_entries(). */
export interface InventoryEntry {
  id: string;
  name?: string | null;
  kind?: string;
  runtime?: string | null;
  version?: string | null;
  tier: InventoryTier;
  reproduces_cve: string[];
  substitute_for?: { products: string[]; cves: string[]; techniques: string[] };
  obtainability?: { source?: string; pullable?: boolean; est_cost_usd?: number | null; ref?: string; note?: string } | null;
}
/** One extracted component of a scenario and how it resolved. `resolution` is the effective one (after any override). */
export interface InventoryItem {
  ref_kind: "service" | "host";
  ref_id: string;
  name: string;
  version?: string | null;
  cves?: string[];
  attack_technique?: string | null;
  resolution: InventoryResolution;
  /** A cross-product substitute is only a recommendation until the user accepts or replaces it. */
  pending_confirmation?: boolean;
  /** The automatic proposal, when an override changed it (so the UI can show what was replaced). */
  auto_resolution?: InventoryResolution | null;
  override?: InventoryOverride | null;
}
export interface InventoryOverrideRequest {
  ref_id: string;
  /** accept = keep the auto-proposed substitute (user confirmed); replace = use component_id; version = use `version` (user_supplied); clear = drop the override. */
  action: "accept" | "replace" | "version" | "clear";
  component_id?: string;
  version?: string;
}
export interface ScenarioInventory { items: InventoryItem[] }

export type Role = "student" | "instructor";
export interface AuthUser { username: string; role: Role }
export interface LoginResult extends AuthUser { token: string; expires_at?: number }

/* ---------- student lab (/api/student/lab, Phase 4) ---------- */
export type LabState = "none" | "queued" | "provisioning" | "ready" | "stopping" | "error";
export interface LabView {
  state: LabState;
  service_available: boolean;
  lab_id?: string; scenario_id?: string;
  created_at?: number | null; ready_at?: number | null; expires_at?: number | null;
  queue_position?: number | null; stop_reason?: string | null; cleanup_pending?: boolean;
  error_code?: string;
  /** True when the lab is ready and accepts terminal commands. */
  terminal_ready?: boolean;
  target_hint?: { scenario_name?: string | null; targets: string[] };
}
/** One terminal command's result (POST /api/student/lab/exec). Output is capped by the server. */
export interface ExecResult { stdout: string; stderr: string; exitcode: number }

/* ---------- exercises + flag scoring (Phase 5). Flag values are never sent back by the API. ---------- */
export type Difficulty = "easy" | "medium" | "hard";
/** "planted": the system plants a different flag in every lab; there is no flag value to type. */
export type FlagSource = "value" | "marker" | "planted";
/** The plan's scoring objective and where its flag goes. Instructor sessions only. */
export interface PlanFlag {
  objective_id: string; kind: ObjectiveKind; description?: string | null; target_host?: string | null;
  flag_placement: FlagPlacement | null; flag_placement_note?: string | null; approved: boolean;
}
export interface Exercise {
  scenario_id: string; title: string; difficulty: Difficulty; description: string;
  flag_set: boolean; flag_source: FlagSource; proof_id?: string | null;
  plan_flag?: PlanFlag | null; auto_created?: boolean;
  created_at?: number; updated_at?: number;
}
/** One lab's flag: runtime state only. The API never sends a flag value with it. */
export interface FlagRound {
  round_id: string; owner_kind: "student" | "instructor"; owner_id: number | null; username?: string | null;
  state: FlagState; placement_verified: boolean; acquisition_verified: boolean | null; error_code: string | null;
  reset_supported: boolean; updated_at?: number | null; ended?: boolean;
}
export interface ExerciseFlagState { scenario_id: string; flag_source: FlagSource; plan_flag: PlanFlag | null; rounds: FlagRound[] }
export interface ExerciseScore { attempts: number; solved: boolean; solved_at?: number | null; last_attempt_at?: number | null }
export interface MyExercise extends ExerciseScore {
  scenario_id: string; title: string; difficulty: Difficulty; description: string;
  /** Planted exercises only: what to look for (no host, no location) and the state of the caller's own lab flag. */
  objective?: { kind: ObjectiveKind }; flag_state?: FlagState;
}
export interface FlagResult { scenario_id: string; correct: boolean; solved: boolean; attempts: number; solved_at?: number | null }

/* ---------- student lab briefing (GET /api/student/lab/brief): mission, attack machine and targets ---------- */
export type LabPort = { port: number; proto: "tcp" | "udp"; service: string; version?: string };
export type LabTarget = {
  id: string; name: string; role: string; ip: string | null;
  ports: LabPort[]; difficulty?: Difficulty; status: "provisioning" | "up" | "down";
};
export type LabBrief = {
  briefing: { title: string; scenario: string; objective: string; difficulty: Difficulty } | null;
  attacker: { kind: "kali"; label: string; access: "web-terminal"; note: string };
  targets: LabTarget[];
  hints?: { step: number; text: string }[];
};

export interface ExerciseMarker { proof_id: string; validated: boolean; objective_reached: boolean }
export interface ProgressRow extends ExerciseScore {
  student_id: number; username: string; scenario_id: string; title: string; difficulty: Difficulty; assigned_at?: number;
  flag_source?: FlagSource; flag_state?: FlagState;
}
/** One student, or explicitly all students of an exercise. */
export type StudentTarget = { student_id: number } | { all: true };
export interface ExerciseInput {
  title?: string; difficulty?: Difficulty; description?: string; flag?: string; seed_from_marker?: boolean; proof_id?: string;
  use_planted_flag?: boolean;
}

export const api = {
  // student-platform labs: a student acts only on their own lab.
  student: {
    lab: () => req<LabView>("/api/student/lab"),
    getLabBrief: () => req<LabBrief>("/api/student/lab/brief"),
    start: () => post<LabView>("/api/student/lab/start"),
    stop: () => post<LabView>("/api/student/lab/stop"),
    exec: (command: string) => post<ExecResult>("/api/student/lab/exec", { command }),
    exercise: () => req<{ exercise: MyExercise | null }>("/api/student/exercise"),
    submitFlag: (value: string) => post<FlagResult>("/api/student/flag", { value }),
  },
  // Phase 5 instructor exercise catalog, assignment and progress.
  exercises: {
    list: () => req<{ exercises: Exercise[] }>("/api/instructor/exercises"),
    save: (scenarioId: string, body: ExerciseInput) =>
      req<Exercise>(`/api/instructor/exercises/${enc(scenarioId)}`, { method: "PUT", body: JSON.stringify(body) }),
    markers: (scenarioId: string) => req<{ markers: ExerciseMarker[] }>(`/api/instructor/exercises/${enc(scenarioId)}/marker`),
    /** Placement (from the plan) and the flag state of each lab. No flag value. */
    flagState: (scenarioId: string) => req<ExerciseFlagState>(`/api/instructor/exercises/${enc(scenarioId)}/flag`),
    assign: (scenarioId: string, studentIds: number[]) =>
      post<{ scenario_id: string; assigned: unknown[] }>(`/api/instructor/exercises/${enc(scenarioId)}/assign`, { student_ids: studentIds }),
    /** Deletes the exercise, its assignments and its recorded attempts. The scenario stays. */
    remove: (scenarioId: string) =>
      req<{ scenario_id: string; deleted: boolean; assignments: number; submissions: number }>(
        `/api/instructor/exercises/${enc(scenarioId)}`, { method: "DELETE" }),
    unassign: (scenarioId: string, target: StudentTarget) =>
      post<{ scenario_id: string; removed: number }>(`/api/instructor/exercises/${enc(scenarioId)}/unassign`, target),
    resetProgress: (scenarioId: string, target: StudentTarget) =>
      post<{ scenario_id: string; removed: number }>(`/api/instructor/exercises/${enc(scenarioId)}/reset`, target),
    students: () => req<{ students: { id: number; username: string }[] }>("/api/instructor/students"),
    progress: () => req<{ progress: ProgressRow[] }>("/api/instructor/progress"),
  },
  // student-platform auth & identity (/api/auth). Instructor-only routes answer 403 for students.
  auth: {
    login: (username: string, password: string) => post<LoginResult>("/api/auth/login", { username, password }),
    me: () => req<AuthUser>("/api/auth/me"),
    logout: () => post<{ ok: boolean }>("/api/auth/logout"),
    createUser: (body: { username: string; password: string; role?: Role }) =>
      post<{ id: number; username: string; role: Role }>("/api/auth/users", body),
    assign: (body: { scenario_id: string; student_id?: number; username?: string }) =>
      post<{ id: number; student_id: number; scenario_id: string }>("/api/auth/assign", body),
    setFlag: (scenario_id: string, value: string) =>
      post<{ scenario_id: string; updated_at: number }>("/api/auth/flag", { scenario_id, value }),
  },

  health: () => req<{ status: string }>("/api/health"),
  budget: () => req<Budget>("/api/budget"),
  routers: () => req<Record<string, string>>("/api/_routers"),

  // scenarios (module 3 store)
  listScenarios: () => req<ScenarioSummary[]>("/api/scenario/list"),
  deleteScenario: (id: string) => req<{ deleted: string }>(`/api/scenario/${enc(id)}`, { method: "DELETE" }),
  getScenario: (id: string) => req<any>(`/api/scenario/${enc(id)}`),
  saveScenario: (id: string, ir: ScenarioIR, note: string) =>
    req<any>(`/api/scenario/${enc(id)}`, { method: "PUT", body: JSON.stringify({ ir, note }) }),
  listVersions: (id: string) => req<VersionEntry[]>(`/api/scenario/${enc(id)}/versions`),
  /** Official MITRE ATT&CK info for the technique ids this scenario uses (reference enrichment). */
  getAttack: (id: string) =>
    req<{ meta: { source?: string; downloaded?: string; count?: number }; techniques: Record<string, AttackInfo> }>(
      `/api/scenario/${enc(id)}/attack`,
    ),
  /** Original imported report, kept verbatim for review. 404 (unimplemented) when none was stored. */
  getSource: (id: string) =>
    req<{ input_kind: string; source_name: string | null; content: string; sha256: string; chars: number }>(
      `/api/scenario/${enc(id)}/source`,
    ),
  /** Original uploaded file (PDF) bytes for the viewer. Resolves null when the scenario has none (404). */
  getSourceFile: async (id: string): Promise<{ data: ArrayBuffer; contentType: string } | null> => {
    const path = `/api/scenario/${enc(id)}/source/file`;
    let r: Response;
    try {
      r = await fetch(path, { headers: authHeader() });
    } catch (e) {
      throw new ApiError(0, e instanceof Error ? e.message : t("api.offline"), "GET", path, "offline");
    }
    if (r.status === 404) return null;
    if (!r.ok) throw new ApiError(r.status, r.statusText, "GET", path, r.status >= 500 ? "offline" : "error");
    return { data: await r.arrayBuffer(), contentType: r.headers.get("content-type") ?? "" };
  },

  // module 1-2 ingest / supplement
  analyzeProgress: (progressId: string) => req<FlowRecord>(`/api/ingest/analyze/progress/${enc(progressId)}`),
  /** The stages of ONE validation run: the one started with this progress id. */
  validationProgress: (id: string, progressId: string) => req<FlowRecord>(`/api/validate/${enc(id)}/progress/${enc(progressId)}`),
  /** The text of failed deployment stages. The events socket carries state and codes only. */
  deployStageDetails: (id: string) => req<{ details: { run_id: string; stage: string; status: string; detail: string }[] }>(`/api/deploy/${enc(id)}/stage-details`),
  analyze: (body: { input_kind: string; content: string; method?: string; name?: string; upload_token?: string; progress_id?: string }) =>
    post<any>("/api/ingest/analyze", body),
  /** Upload a file (PDF/text/STIX) and get its readable text back for review. Does not analyze or store. */
  extract: async (file: File) => {
    const fd = new FormData();
    fd.append("file", file);
    let r: Response;
    try {
      // No Content-Type header: the browser sets the multipart boundary itself.
      r = await fetch("/api/ingest/extract", { method: "POST", body: fd, headers: authHeader() });
    } catch (e) {
      throw new ApiError(0, e instanceof Error ? e.message : t("api.offline"), "POST", "/api/ingest/extract", "offline");
    }
    const text = await r.text();
    let body: any; try { body = text ? JSON.parse(text) : undefined; } catch { /* non-JSON */ }
    if (!r.ok) {
      const detail = typeof body?.detail === "string" ? body.detail : text || r.statusText;
      throw new ApiError(r.status, detail, "POST", "/api/ingest/extract", r.status === 501 ? "unimplemented" : "error");
    }
    return body as { input_kind: string; content: string; source_name: string; filename: string; chars: number; sha256: string; upload_token?: string };
  },
  supplement: (id: string, body: { text: string; targets_missing_item?: string; status?: string; origin?: AnswerOrigin; only_if_open?: boolean }) =>
    // `missing_item_id` duplicates `targets_missing_item` for backends that named the field that way.
    post<any>(`/api/ingest/${enc(id)}/supplement`, { ...body, ...(body.targets_missing_item ? { missing_item_id: body.targets_missing_item } : {}) }),

  /** Look up open gaps that a public source can answer. Saves suggestions with their sources; answers nothing. */
  webSuggestions: (id: string) => post<{ enabled: boolean; checked: number; found: number; failed: number; remaining: number; scenario?: ScenarioIR }>(`/api/ingest/${enc(id)}/web-suggestions`),

  /** Take back a machine-filled answer: the item is open again and what the answer wrote is undone. */
  reopenSupplement: (id: string, itemId: string) => post<any>(`/api/ingest/${enc(id)}/supplement/${enc(itemId)}/reopen`),

  // module 4-5 planning
  analyzeDependencies: (id: string) => post<any>(`/api/planning/${enc(id)}/dependencies`),
  catalogue: () => req<any>("/api/planning/catalogue"),
  planTopology: (id: string) => post<any>(`/api/planning/${enc(id)}/topology`),
  /** Human approval gate: deploy/up answers 409 until the current topology is approved. Returns the updated environment_plan. */
  approveTopology: (id: string, note?: string) =>
    post<any>(`/api/planning/${enc(id)}/topology/approve`, { approved: true, approved_by: "user", ...(note ? { note } : {}) }),

  // inventory: what the platform can stand up, and how each extracted component resolved against it
  /** Every inventory entry with its tier (have / obtainable / unavailable). */
  inventory: () => req<{ entries: InventoryEntry[] }>("/api/planning/inventory"),
  /** Per-component resolution for this scenario (services and hosts), including any user override. */
  scenarioInventory: (id: string) => req<ScenarioInventory>(`/api/planning/${enc(id)}/inventory`),
  /** Accept / replace / version-supply / clear for one component. Returns the new items and, when the IR changed, the scenario. */
  overrideInventory: (id: string, body: InventoryOverrideRequest) =>
    post<ScenarioInventory & { scenario?: unknown }>(`/api/planning/${enc(id)}/inventory/override`, body),

  // module 6 IaC
  getIac: (id: string) => req<any>(`/api/iac/${enc(id)}`),
  generateIac: (id: string) => post<any>(`/api/iac/${enc(id)}/generate`),

  // module 7 deploy
  /** `test_approved` is the backend's explicit-approval gate; callers must only invoke this after the user confirms. */
  deployUp: (id: string) => post<any>(`/api/deploy/${enc(id)}/up`, { test_approved: true }),
  deployDown: (id: string) => post<any>(`/api/deploy/${enc(id)}/down`),
  deployStatus: (id: string) => req<any>(`/api/deploy/${enc(id)}/status`),
  deployPreflight: (id: string) => req<any>(`/api/deploy/${enc(id)}/preflight`),
  deployHealth: (id: string) => req<any>(`/api/deploy/${enc(id)}/health`),
  /** Audit trail of up/down attempts (including refused ones), newest first. */
  deployRecords: (id: string) => req<any>(`/api/deploy/${enc(id)}/records`),

  // module 8 validation
  getReport: (id: string) => req<ValidationReport | any>(`/api/validate/${enc(id)}/report`),
  runValidation: (id: string, progressId?: string) => post<ValidationReport | any>(`/api/validate/${enc(id)}/run${progressId ? `?progress_id=${enc(progressId)}` : ""}`),

  // module 9 — PoC discovery, exploit validation & environment export (CONTRACT.md §HTTP API, prefix /api/poc).
  // All six frozen routes. The /report response shape is not yet a @contracts type (m9-chain owns it), so it is
  // typed loosely; the GUI derives its five separate fidelity metrics defensively. See requests/m9-gui.md.
  poc: {
    plan: (id: string) => post<ValidationPlan>(`/api/poc/${enc(id)}/plan`),
    discover: (id: string) => post<PocManifest>(`/api/poc/${enc(id)}/discover`),
    /** Real, ownership-gated payload execution. `signal` also aborts the client wait if the backend is unreachable. */
    execute: (id: string, actionIds?: string[], signal?: AbortSignal) =>
      req<ExecutionResult[]>(`/api/poc/${enc(id)}/execute`, {
        method: "POST",
        body: JSON.stringify(actionIds && actionIds.length ? { action_ids: actionIds } : {}),
        signal,
      }),
    /** Live job state while a run is in flight: job state + per-action stages, for the GUI to poll. */
    executeStatus: (id: string) => req<any>(`/api/poc/${enc(id)}/execute/status`),
    /** Ask the backend to cancel the in-flight run (cancel flag + finally-kill + cleanup). */
    executeCancel: (id: string) => post<any>(`/api/poc/${enc(id)}/execute/cancel`),
    chain: (id: string) => post<ChainValidation>(`/api/poc/${enc(id)}/chain`),
    report: (id: string) => req<any>(`/api/poc/${enc(id)}/report`),
    /** Per step: host, service, original or substitute target, source quotes, the selected run and its evidence list. */
    trace: (id: string) => req<ScenarioTrace>(`/api/poc/${enc(id)}/trace`),
    /** Content of one evidence file, for exactly the run and file hash the trace listed. 409 when a newer run replaced it. */
    traceEvidence: (id: string, actionId: string, index: number, runId: string, sha256: string) =>
      req<TraceEvidenceContent>(`/api/poc/${enc(id)}/trace/evidence?action_id=${enc(actionId)}&index=${index}&run_id=${enc(runId)}&sha256=${enc(sha256)}`),
    /** `format` is additive (CONTRACT has no field yet; a backend may ignore it). */
    export: (id: string, format?: string) =>
      post<{ bundle_path: string; manifest: ExportManifest }>(`/api/poc/${enc(id)}/export`, format ? { format } : {}),
    /** Fetch the built ZIP bytes. No frozen route yet (see requests/m9-gui.md); resolves null on 404/501. */
    exportDownload: async (id: string): Promise<{ data: ArrayBuffer; contentType: string } | null> => {
      const path = `/api/poc/${enc(id)}/export/download`;
      let r: Response;
      try {
        r = await fetch(path, { headers: authHeader() });
      } catch (e) {
        throw new ApiError(0, e instanceof Error ? e.message : t("api.offline"), "GET", path, "offline");
      }
      if (r.status === 404 || r.status === 501) return null;
      if (!r.ok) throw new ApiError(r.status, r.statusText, "GET", path, r.status >= 500 ? "offline" : "error");
      return { data: await r.arrayBuffer(), contentType: r.headers.get("content-type") ?? "" };
    },
  },
};
