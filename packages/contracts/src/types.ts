// Shared TypeScript types, hand-aligned with ../schemas/*.json (source of truth).
// If a schema changes, update this file to match and tell the Lead.

export type EpistemicStatus = "supported" | "inferred" | "absent" | "insufficient";
export type Source = "llm" | "user" | "stix" | "program";
/** Who picked an answer: a person ("user", also when absent) or the one-click fill ("machine", a guess). */
export type AnswerOrigin = "user" | "machine" | "web";
/** A page a web lookup cited. */
export interface WebCitation { url: string; title: string }
/** A value a web lookup found: public knowledge about a product, not a report fact. */
export interface WebSuggestion { value: string; statement: string; citations: WebCitation[]; model?: string; retrieved_at: string }
export type RelationKind = "temporal" | "dependency";
export type CheckStatus = "PASS" | "FAIL" | "PARTIAL" | "NOT_TESTED";

export interface Evidence {
  id: string;
  quote: string;
  locator?: { kind?: "paragraph" | "page" | "stix_path"; ref?: string };
  quote_verified?: boolean;
  /** Graded support of the quote against the source: verbatim, strong, keyword/fragment, or none. */
  quote_match?: "exact" | "strong" | "partial" | "none";
  match_score?: number;
  matched_text?: string;
}

export interface Action {
  id: string;
  name: string;
  description?: string;
  attack_technique?: string;
  attack_tactic?: string;
  effect_refs?: string[];
  asset_refs?: string[];
  technique_id?: string;
  tactic_id?: string;
  execution_start?: string;
  execution_end?: string;
  command_ref?: string;
  /** Host the action is launched from, only when the source states it (target_host_ref is where it takes effect). */
  source_host_ref?: string;
  target_host_ref?: string;
  evidence_refs?: string[];
  epistemic_status: EpistemicStatus;
  source: Source;
  /** B4: can this step be built/validated in the current environment? Honest degradation, never faked. */
  reproducibility?: "reproducible" | "substitute_only" | "needs_vm" | "not_reproducible";
  /** Short reason for the reproducibility verdict (which component/runtime is missing). */
  reproducibility_reason?: string;
}

export interface Relation {
  id: string;
  from_action: string;
  to_action: string;
  kind: RelationKind;
  rationale?: string;
  evidence_refs?: string[];
  epistemic_status: EpistemicStatus;
  source: Source;
  /** User ticked "I checked the source, this ordering holds" for an edge with no matching quote. */
  confirmed?: boolean;
  /** Why the program lowered the status (e.g. the quote exists but does not state order or dependency). */
  epistemic_reason?: string;
}

/** User's inventory choice for a service or host; clear removes this object. */
export interface InventoryOverride {
  action: "accept" | "replace" | "version";
  component_id?: string | null;
  version?: string | null;
  at?: string;
}

export interface Host {
  id: string;
  role: string;
  os?: string;
  os_version?: string;
  inventory_override?: InventoryOverride;
  /** Hostname or label the source gives this machine. */
  name?: string;
  network_placement?: string;
  service_refs?: string[];
  epistemic_status?: EpistemicStatus;
  source?: Source;
  /** Per-field provenance for values not from the record's own source: "user" (supplement) or "source_quote". */
  field_sources?: Record<string, "user" | "source_quote">;
  /** Fields whose value came from a machine-filled answer (a guess) or a web lookup. Removed when a person sets the field. */
  field_origins?: Record<string, "machine" | "web">;
  /** Cited pages for the fields marked "web". */
  field_citations?: Record<string, WebCitation[]>;
}

export interface ServiceItem {
  id: string;
  name: string;
  service_kind?: "software" | "network_listener";
  version?: string;
  inventory_override?: InventoryOverride;
  cpe?: string;
  cve?: string[];
  catalogue_component?: string;
  is_substitute?: boolean;
  epistemic_status?: EpistemicStatus;
  source?: Source;
  host_ref?: string;
  port?: number;
  protocol?: "tcp" | "udp";
  /** The catalogue has no component for this software (module 4). */
  no_component?: boolean;
  /** Source words that led module 4 to this product when they are not its name (e.g. "Log4Shell"). */
  matched_text?: string;
  /** How the deployed catalogue release relates to the source: stated, assumed (source gives none) or substituted. */
  version_basis?: "stated" | "assumed" | "substituted";
  /** The catalogue release actually deployed when it is assumed or substituted; `version` holds only stated values. */
  deployed_version?: string;
  /** "user_chosen": a substitute the user picked for a service with no catalogue component. */
  substitute_basis?: "user_chosen";
  substitute_supplement_ref?: string;
  /** Supplement this service was derived from; such services have source "user". */
  supplement_ref?: string;
  /** "machine" or "web" when that supplement was not a person's answer. */
  origin?: AnswerOrigin;
  citations?: WebCitation[];
  field_sources?: Record<string, "user" | "source_quote">;
  /** Fields whose value came from a machine-filled answer (a guess) or a web lookup. Removed when a person sets the field. */
  field_origins?: Record<string, "machine" | "web">;
  /** Cited pages for the fields marked "web". */
  field_citations?: Record<string, WebCitation[]>;
}

export interface MissingItem {
  id: string;
  field: string;
  category: "host" | "software" | "version" | "network" | "account" | "dependency" | "precondition" | "proprietary" | "other";
  reason: string;
  severity?: "blocker" | "major" | "minor";
  status: "open" | "user_supplied" | "llm_suggested" | "substitute_chosen" | "accepted_unknown";
  resolution?: string;
  resolution_source?: Source;
  resolution_origin?: AnswerOrigin;
  resolution_citations?: WebCitation[];
  web_suggestions?: WebSuggestion[];
  /** When this question was looked up. Without `web_suggestions`: nothing citable was found. */
  web_checked_at?: string;
  /** Where an answer to this question is written in the IR. */
  target?: { collection: "hosts" | "services"; id: string; field: string };
  /** Set when the answer was written to that field. */
  applied_to?: { collection: "hosts" | "services"; id: string; field: string };
  /** Reason the answer was kept as text only and not written to a field. */
  write_back?: string;
  /** Plain-language question for the user, so they need not read the whole report to know what is asked. */
  question?: string;
  /** Which scenario steps / hosts this gap concerns, for grounding (derived from current IR facts, never invented). */
  affects?: string[];
  /** Example answers, to make an abstract field concrete. Examples only — not claims about the report. */
  examples?: string[];
  /** @deprecated single substitute; prefer `suggestions`. */
  suggestion?: string;
  /** Benign substitutes the user can accept in one click. Substitutes, not report facts. */
  suggestions?: string[];
  /** Facts the report DOES give that bound this gap (shown as "原文已知"). Derived from IR, never invented. */
  known?: { field: string; value: unknown; source_ref?: string; epistemic_status?: EpistemicStatus; evidence_refs?: string[] }[];
  /** True when the gap is a choice for the user to make rather than a fact to recover from the report. */
  needs_user_decision?: boolean;
  /** Reliable jump target in the source PDF; only present when the backend is confident. */
  anchor?: { page: number; quote: string; evidence_ref?: string };
}

export interface Indicator {
  id: string;
  type: "ip" | "domain" | "url" | "hash" | "cve";
  value: string;
  source: Source;
  epistemic_status: EpistemicStatus;
  evidence_refs?: string[];
}

export interface CommandItem {
  id: string;
  interpreter: "powershell" | "cmd";
  command: string;
  source: Source;
  epistemic_status: EpistemicStatus;
  evidence_refs?: string[];
}

export interface Supplement {
  id: string;
  text: string;
  targets_missing_item?: string;
  /** "user": added beyond the report. `origin` says whether a person or the one-click fill picked it. */
  source: Source;
  origin?: AnswerOrigin;
  citations?: WebCitation[];
  /** A machine-filled answer that was replaced or taken back. History only; planning ignores it. */
  superseded?: boolean;
  /** When the supplement fills a concrete field, it is written back to this host/service field. */
  host_id?: string;
  service_id?: string;
  field?: string;
  value?: string;
}

export interface EnvHostService { name: string; port: number; protocol?: "tcp" | "udp"; }
export interface VmGuest { os_family?: string; os_release?: string; image_ref?: string; image_digest?: string; cpu?: number; memory_mib?: number; disk_gib?: number; }
export interface EnvHost { id: string; role: string; image_hint?: string; services?: EnvHostService[]; networks: string[]; runtime?: "container" | "vm"; component_mode?: "real" | "substitute" | "unsupported" | "vm"; guest?: VmGuest; }
export interface EnvNetwork { id: string; segment?: string; internal?: boolean; }
export interface EnvConnection { from_host: string; to_host: string; port?: number; protocol?: "tcp" | "udp"; reason?: string; }
export interface EnvAccessRule { from?: string; to?: string; port?: number; action?: "allow" | "deny"; }

interface FlagPlacementBase { host: string; epistemic_status: "composed"; rationale: string; evidence_refs: string[]; }
/** Where the platform plants the exercise flag. A whitelisted profile; never a flag value or runtime state. */
export type FlagPlacement =
  | (FlagPlacementBase & { kind: "file"; profile: "container-tmp-file-v1"; path: string; mode: string; basis: "exercise_artifact" })
  | (FlagPlacementBase & { kind: "db_row"; profile: "postgres-synthetic-row-v1" | "mysql-synthetic-row-v1" | "mariadb-synthetic-row-v1";
      database: string; table: string; column: string; row_key: number; basis: "source_sensitive_data" });
export type ObjectiveKind = "exfiltration" | "capture_artifact";
export interface EnvObjective {
  id: string;
  kind: ObjectiveKind;
  epistemic_status: "composed";
  target_host?: string;
  target_port?: number;
  target_data?: string;
  /** Instructor wording; may name hosts. */
  description?: string;
  /** Key of the student-facing objective text; that text names no host. */
  student_brief?: ObjectiveKind;
  path?: string[];
  /** A search over the planned connections only. */
  reachable?: boolean;
  related_actions?: string[];
  rationale?: string;
  /** Absent for a student. null means no flag can be planted; see flag_placement_note. */
  flag_placement?: FlagPlacement | null;
  flag_placement_note?: string;
}
/** Runtime state of one lab round's flag. Never part of the Scenario IR. */
export type FlagState = "planned" | "planting" | "planted" | "failed" | "unsupported" | "unknown";

export interface EnvironmentPlan {
  hosts: EnvHost[];
  networks: EnvNetwork[];
  connections?: EnvConnection[];
  access_rules?: EnvAccessRule[];
  objectives?: EnvObjective[];
  scoring_objective_id?: string;
  notes?: string[];
}

export interface Quality {
  quote_verified_rate?: number;
  unsupported_claim_count?: number;
  inferred_count?: number;
  absent_count?: number;
  method?: "single_pass" | "staged" | "staged_review";
  provisional?: boolean;
  /** Which quote grader produced the levels; lets stale scenarios be re-graded on read. */
  grader_version?: string;
}

/** What a plan host deploys. A result on a substitute is never a result on the original product. */
export interface TraceTarget {
  /** helper: a lab tool host (the attacker client); it stands in for nothing. */
  kind: "original" | "substitute" | "helper" | "not_deployed" | "unknown";
  /** Component the plan deploys on the host. */
  deployed?: string;
  /** Software the source names, when a substitute stands in for it. */
  original?: string;
  /** Who picked the substitute: user_chosen, machine or catalogue_substitute. */
  chosen_by?: string;
  version?: string;
  runtime?: string;
  reason?: string;
}

export interface ValidationCheck {
  id: string;
  name: string;
  category: "service_up" | "connectivity" | "dependency_present" | "behavior" | "chain" | "version" | "segmentation" | "os_identity";
  status: CheckStatus;
  expected?: string;
  observed?: string;
  evidence?: string;
  action_ref?: string;
  /** Plan host the check ran against. Absent in reports made before this field existed. */
  host_ref?: string;
  /** Plan host the probe ran from. */
  source_host_ref?: string;
  port?: number;
  protocol?: string;
  /** What host_ref deployed when the check ran. */
  target?: TraceTarget;
  /** What the check is, so the UI can name it from host_ref, source_host_ref and port. */
  kind?: string;
  /** Every step that shares this check; present only when more than one. Then action_ref is absent. */
  action_refs?: string[];
  /** Plan service on the port the check used. */
  service?: { name: string; port: number; protocol: string };
  /** Ids of the attack-probe checks attributed to this step: what an action roll-up rests on. */
  supported_by?: string[];
  /** Ids of connection checks that only show the path to the step's host was open. */
  prerequisites?: string[];
  /** Why an action roll-up has its status: reproduced, substitute, shared, indirect, failed, prerequisite, none, not_deployed. */
  result_key?: string;
}

export interface ValidationReport {
  scenario_id?: string;
  deployment_id?: string;
  run_at?: string;
  levels: { env_build: CheckStatus; behavior_repro: CheckStatus; full_chain: CheckStatus };
  /** The range as planned when this run was made: hosts, segments, allowed connections, blocked paths. Absent in older reports. */
  topology?: { hosts: EnvHost[]; networks: EnvNetwork[]; connections?: EnvConnection[]; verify_blocked?: { from_host: string; to_host: string; port?: number; protocol?: string; reason?: string }[]; allow_rules?: number };
  /** Rules the levels were judged by. Absent: an older report, whose full_chain did not need the PoC chain validation. */
  criteria_version?: number;
  /** The PoC chain check full_chain rests on, when one was needed. */
  chain_validation?: { checked: boolean; passes?: boolean; checked_at?: string; job_id?: string };
  /** true: module 8 alone would say PASS, but the PoC chain validation did not pass. */
  full_chain_capped?: boolean;
  /** Each step as it stood when this run was made. Absent in older reports. */
  steps?: ({ action_id: string; name?: string } & Partial<StepSnapshot>)[];
  deployed_host_ids?: string[];
  not_deployed?: { host_id?: string; role?: string; reason?: string }[];
  checks: ValidationCheck[];
  fidelity?: {
    reproduced?: string[];
    partial?: string[];
    not_reproduced?: string[];
    not_tested?: string[];
    /** difference_default: the difference is the stock sentence, not one written for this substitute. */
    substitutes_used?: { service_ref?: string; real?: string; substitute?: string; difference?: string; difference_default?: boolean; chosen_by?: string }[];
    summary?: string;
  };
}

export type FlowScope = "incident" | "campaign" | "threat-actor" | "malware" | "emulation-plan" | "attack-tree" | "other";
export interface AttackFlowMetadata { name?: string; scope?: FlowScope; start_refs: string[]; description?: string; }
export interface AttackFlowCondition { id: string; description?: string; on_true_refs?: string[]; on_false_refs?: string[]; pattern?: string; pattern_type?: string; epistemic_status: EpistemicStatus; source: Source; evidence_refs?: string[]; }
export interface AttackFlowOperator { id: string; operator: "AND" | "OR"; effect_refs?: string[]; epistemic_status: EpistemicStatus; source: Source; evidence_refs?: string[]; }
export interface AttackFlowAsset { id: string; name?: string; description?: string; object_ref?: string; epistemic_status: EpistemicStatus; source: Source; evidence_refs?: string[]; }

export interface ScenarioIR {
  schema_version: "1.0";
  id: string;
  name: string;
  created_at?: string;
  updated_at?: string;
  ir_version?: number;
  provenance: { input_kind: "text" | "markdown" | "stix2.1"; input_sha256: string; source_name?: string; source_url?: string };
  evidence?: Evidence[];
  actions: Action[];
  relations: Relation[];
  indicators?: Indicator[];
  commands?: CommandItem[];
  flow?: AttackFlowMetadata;
  conditions?: AttackFlowCondition[];
  operators?: AttackFlowOperator[];
  assets?: AttackFlowAsset[];
  hosts?: Host[];
  services?: ServiceItem[];
  missing_items?: MissingItem[];
  supplements?: Supplement[];
  environment_plan?: EnvironmentPlan;
  quality?: Quality;
  deployments?: unknown[];
  validation?: ValidationReport;
}

// --- Module 9: PoC discovery, exploit validation & environment export ---
// Mirrors packages/contracts/schemas/poc-validation.schema.json.
// PocCheckStatus is CheckStatus plus BLOCKED (ownership/safety hard-stop); kept as a distinct
// name so module 8's CheckStatus and Evidence are untouched.
export type PocCheckStatus = "PASS" | "FAIL" | "PARTIAL" | "BLOCKED" | "NOT_TESTED";

export type PocStrategy = "poc_exec" | "config_check" | "log_check" | "not_executable";

export interface ValidationItem {
  action_id: string;
  target_host_ref?: string;
  service_ref?: string;
  cve?: string;
  attack_technique?: string;
  strategy: PocStrategy;
  poc_required: boolean;
  required_predecessors: string[];
  preconditions: string[];
  expected_evidence: string;
  /** Required when strategy === "not_executable". Such items never become PASS. */
  not_executable_reason?: string;
}

export interface ValidationPlan {
  scenario_id: string;
  generated_at: string;
  items: ValidationItem[];
}

export interface PocRef { commit_sha?: string; release?: string; }

export interface ScoreBreakdown {
  version: number;
  env: number;
  code_available: number;
  source_trust: number;
  exec_cost: number;
}

export interface PocCandidate {
  action_id: string;
  cve?: string;
  source: "github" | "exploitdb" | "nvd" | "vendor";
  source_url: string;
  ref: PocRef;
  product: string;
  version_range: string;
  language: string;
  dependencies: string[];
  preconditions: string[];
  exec_method: "python" | "bash" | "go" | "metasploit" | "http_seq" | "manual";
  license?: string;
  trust: "high" | "medium" | "low" | "unknown";
  last_updated?: string;
  compatibility_score: number;
  score_breakdown: ScoreBreakdown;
}

/** Ranked desc by compatibility_score. */
export interface PocManifest {
  scenario_id: string;
  generated_at: string;
  items: PocCandidate[];
}

export type PocEvidenceKind =
  | "exploit_effect" | "callback" | "file_written" | "shell_output"
  | "state_change" | "log" | "request" | "response";

export interface PocEvidence {
  kind: PocEvidenceKind;
  path: string;
  sha256: string;
  redacted: boolean;
  note?: string;
}

export interface ExecStages {
  started: boolean;
  delivered: boolean;
  responded: boolean;
  vuln_behavior: boolean;
  state_change: boolean;
  action_complete: boolean;
}

export interface ExecutionResult {
  action_id: string;
  poc: { source_url: string; ref: PocRef; sha256: string };
  status: PocCheckStatus;
  stages: ExecStages;
  evidence: PocEvidence[];
  exit_code?: number;
  logs_path: string;
  failure_reason?: string;
  confidence: number;
  target_ownership_verified: boolean;
  payload_sha256: string;
  started_at: string;
  ended_at: string;
}

export interface ChainTransfer {
  from_action: string;
  to_action: string;
  carried: "cred" | "session" | "network" | "token" | "artifact";
  verified: boolean;
  evidence_ref?: string;
}

export interface ChainValidation {
  scenario_id: string;
  objective_reached: boolean;
  passes: boolean;
  transfers: ChainTransfer[];
  order_ok: boolean;
  per_action: { action_id: string; status: PocCheckStatus }[];
}

export interface ExportFile { path: string; sha256: string; generated_by: string; }

export interface ExportManifest {
  scenario_id: string;
  scenario_version: string | number;
  created_at: string;
  files: ExportFile[];
  rebuildable: boolean;
  missing_for_rebuild: string[];
  contains_secrets: false;
}

// --- Traceability (GET /api/poc/{id}/trace). Instructor only, read-only; it decides no verdict. ---
export interface TraceQuote {
  id: string;
  /** false: the step cites this id but the scenario has no such quote. */
  found: boolean;
  quote?: string;
  locator?: { kind?: string; ref?: string };
  quote_match?: "exact" | "strong" | "partial" | "none";
  match_level?: string;
  quote_verified?: boolean;
}
/** What one step is (or was) aimed at: plan host, what that host deploys, scenario service, source quotes. */
export interface StepSnapshot {
  host_ref: string | null;
  target: TraceTarget;
  service: { id: string; name: string; version?: string; cve?: string[] } | null;
  quotes: TraceQuote[];
  scenario_version?: number | string;
}
export interface TraceEvidenceItem {
  index: number;
  kind: PocEvidenceKind;
  /** The run's own log binds the file and its bytes match the recorded hash. */
  readable: boolean;
  /** What the existing rules verified with this file. A readable file alone proves nothing. */
  verified: "effect" | "handover" | null;
  sha256?: string;
}
export interface TracePoc {
  /** run: one run is selected. ambiguous: more than one attempt. unverifiable: a stored row cannot be checked. */
  state: "run" | "ambiguous" | "unverifiable";
  /** Status after the chain's evidence checks for the current job. */
  status: PocCheckStatus;
  /** Status the runner wrote at the time. */
  reported_status?: PocCheckStatus;
  run_id?: string;
  job_id?: string;
  /** Hash of this run's own log file. A result row with the same log hash is this run; any other is not. */
  log_sha256?: string | null;
  /** verified / failed / not_checked (a predecessor stopped the step first) / unknown (not recorded). */
  ownership?: "verified" | "failed" | "not_checked" | "unknown";
  /** true only when the payload reached the target. */
  tested?: boolean;
  stages?: ExecutionResult["stages"];
  /** The scenario was edited after this run. */
  scenario_changed?: boolean;
  /** As written into the run's own hashed log. null: the run has no such record. */
  recorded?: StepSnapshot | null;
  blocked_by?: "ownership" | "predecessor";
  unmet_predecessors?: string[];
  started_at?: string;
  ended_at?: string;
  failure_reason?: string;
  exit_code?: number;
  poc_source?: string;
  evidence?: TraceEvidenceItem[];
}
export interface StepTrace {
  action_id: string;
  name: string;
  technique?: string;
  host?: { id: string; role?: string };
  /** The current plan: what a run of this step would be aimed at. Not a test record. */
  planned: StepSnapshot;
  strategy?: PocStrategy;
  not_executable_reason?: string;
  required_predecessors: string[];
  /** The chain's verdict for this step, in the same job as `poc`. */
  status: PocCheckStatus;
  /** null: the current job holds nothing for this step. */
  poc: TracePoc | null;
  /** Why the step is in the scenario. `depends_on` are declared dependencies; `after` is order only, never a precondition. */
  why: {
    epistemic_status?: EpistemicStatus; source?: Source; description?: string;
    quotes_found: number; quotes_missing: number;
    depends_on: { action_id: string; relation_id?: string | null; cited: boolean; epistemic_status?: EpistemicStatus | null; rationale?: string; carried?: string }[];
    after: string[];
  };
  /** What each step this one depends on handed over, as the chain judged it for the current job. */
  received: { from_action: string; carried: string | null; recorded: boolean; verified: boolean; has_evidence?: boolean }[];
  /** Three kinds of fact, never merged: claimed from the report, deployed, tested. */
  facts: { inferred: string; deployed: "plan_excludes" | "no_plan_host" | "verified_at_run" | "scenario_record_only" | "no_deployment"; tested: "not_run" | "ambiguous" | "unverifiable" | "tested" | "not_delivered" };
  preconditions: TracePrecondition[];
  /** Where the step stands and what stops it. */
  /** `waiting` only while the batch is recorded as pending or running; `not_run` when nothing is in progress. */
  waiting: { state: "done" | "waiting" | "not_run" | "blocked" | "failed" | "not_runnable" | "not_planned"; blockers: TraceBlocker[] };
}
export interface TracePrecondition {
  kind: "predecessor" | "handover" | "target" | "verifier" | "ownership";
  /** `unknown`: no record confirms it and none denies it. */
  state: "met" | "unmet" | "unknown";
  action_id?: string; status?: PocCheckStatus; carried?: string | null; recorded?: boolean; detail?: string;
}
export interface TraceBlocker { key: string; action_id?: string; status?: PocCheckStatus; carried?: string | null; job_state?: string }
type StepPair = { from_action: string; to_action: string };
/** Each rule of the chain decision with what makes it not hold. The chain passes exactly when all are empty or false. */
export interface ChainWhy {
  no_steps: boolean; duplicate_step_ids: boolean; dependencies: number;
  steps_not_passed: string[]; cyclic_steps: string[]; disconnected_steps: string[];
  unknown_step_dependencies: StepPair[]; uncited_dependencies: StepPair[]; undeclared_predecessors: StepPair[];
  /** From the recorded run times only. */
  out_of_order: StepPair[];
  no_state_declared: StepPair[];
  handovers_unverified: (StepPair & { carried?: string })[];
  /** The reasons account for the verdict. */
  complete: boolean;
}
/** Stages a long request reached (analysis, validation). `not_reached` is never shown as done. */
export interface FlowRecord {
  state: "none" | "running" | "done" | "failed";
  stages: { id: string; state: "done" | "running" | "failed" | "not_reached" }[];
  failed_stage?: string; error_code?: string; started_at?: string; ended_at?: string;
}
export interface ScenarioTrace {
  scenario_id: string;
  generated_at: string;
  scenario_version?: number | string;
  job?: { id: string; state: string };
  /** The chain verdict of this same read: header and rows of a chain view come from here, with the steps. */
  chain: Pick<ChainValidation, "passes" | "objective_reached" | "order_ok" | "transfers"> & { why: ChainWhy };
  /** A deployment of this scenario is recorded as running (from the deployment record; nothing is inspected). */
  deployment_recorded: boolean;
  steps: StepTrace[];
}
export interface TraceEvidenceContent {
  scenario_id: string;
  action_id: string;
  run_id: string;
  job_id: string;
  index: number;
  kind: PocEvidenceKind;
  /** Hash and size of the whole file. */
  sha256?: string;
  size: number;
  /** file: the text is the file. output_excerpt: the text is the target's output taken from the run log. */
  content: "file" | "output_excerpt";
  reason?: string;
  cleanup?: string;
  truncated: boolean;
  text: string;
}
