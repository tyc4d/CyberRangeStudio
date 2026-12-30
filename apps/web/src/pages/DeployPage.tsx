import { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import type { ScenarioIR } from "@contracts";
import { api, type ApiError } from "../lib/api";
import { currentRun, useDeployEvents } from "../lib/deployEvents";
import { useAction, useLoad } from "../lib/hooks";
import { isPlanApproved } from "../lib/plan";
import { useScenario } from "../lib/scenario";
import { ApiNotice, Busy, DataView, Empty, fmtTime, NextStep, Notice, PageHead, ScenarioGate } from "../components/ui";
import { DeployProgress } from "./DeployProgress";
import { FlagRoundsCard } from "../components/FlagState";
import { PlacementPanel } from "./PlacementPanel";
import { Checklist } from "../components/Waiting";
import { getLocale, live, t, type MsgKey } from "../i18n";
import type { EnvConnection, EnvHost, EnvNetwork } from "@contracts";

const POLL_MS = 5000;
/** With live events a poll is only a check for what the events do not carry, such as a container that stops by itself. */
const POLL_LIVE_MS = 30000;

function stateClass(s: string): string {
  const v = s.toLowerCase();
  if (/(fail|error|unhealthy|dead)/.test(v)) return "status-FAIL";
  if (/(running|^up$|healthy|deployed|ready)/.test(v)) return "status-PASS";
  if (/(down|stopped|exited|not_deployed|none|absent)/.test(v)) return "status-NOT_TESTED";
  return "status-PARTIAL";
}

/** The forwarder the platform adds to every deployment that publishes a port. It is not one of the scenario's hosts. */
const GATEWAY = "cr-gateway";

function ContainerTable({ containers, roleOf }: { containers: any[]; roleOf: (svc: string) => string | undefined }) {
  const lab = containers.filter((c) => c?.service !== GATEWAY);
  const gw = containers.filter((c) => c?.service === GATEWAY);
  return (
    <div data-testid="container-table">
      <div className="muted" style={{ fontSize: 13, marginBottom: 6 }}>{t("dp.hostsCount", { n: lab.length })}{gw.length > 0 && <> · {t("dp.platformCount", { n: gw.length })}</>}</div>
      <table className="tbl">
        <thead><tr><th>{t("dp.col.kind")}</th><th>{t("dp.col.name")}</th><th>{t("dp.col.state")}</th><th>{t("dp.col.health")}</th></tr></thead>
        <tbody>
          {[...lab, ...gw].map((c, i) => {
            const isGw = c?.service === GATEWAY;
            return (
              <tr key={c?.id ?? i} data-kind={isGw ? "platform" : "lab"}>
                <td>{isGw
                  ? <span className="tag" title={t("dp.platform.hint")}>{t("dp.platform")}</span>
                  : <span className="tag">{t("dp.scenarioHost")}</span>}</td>
                <td>{isGw ? t("dp.gateway") : roleOf(String(c?.service)) ?? String(c?.service ?? "—")}</td>
                <td><span className={stateClass(String(c?.state ?? ""))}>{String(c?.state ?? "—")}</span>{c?.status && <div className="muted" style={{ fontSize: 12 }}>{String(c.status)}</div>}</td>
                <td className="muted">{c?.health ? String(c.health) : t("dp.noHealth")}</td>
              </tr>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}

/** A failed up/down returns the whole command result (stdout, stderr, audit record, live state), with the same stderr several times over.
 *  Show the cause once, keep the rest folded, so the current status below stays in view. Other errors use the generic notice. */
function CommandFailure({ error, what }: { error: ApiError | null; what: string }) {
  const d = error?.data as any;
  if (d && typeof d === "object" && d.code === "approval_stale") {
    return (
      <Notice kind="err" title={t("dp.approval.staleRejected")}>
        <p style={{ margin: 0 }}>{t("dp.approval.staleRejectedBody")}</p>
        <Link to="/topology"><button className="primary small">{t("dp.n.toTopology")}</button></Link>
      </Notice>
    );
  }
  const cmd = d && typeof d === "object" && !Array.isArray(d) ? d.command_result ?? (typeof d.returncode === "number" ? d : null) : null;
  if (!error || !cmd) return <ApiNotice error={error} what={what} />;
  const stderr = String(cmd.stderr ?? d.error ?? "").trim();
  const cause = recordReason({ stderr, exit_code: cmd.returncode });
  return (
    <Notice kind="err" title={t("dp.failed", { what })}>
      <div data-testid="command-failure">
        <div>{cause ?? t("dp.noCause")}{typeof cmd.returncode === "number" && <span className="muted mono">{t("dp.exitCode", { n: cmd.returncode })}</span>}</div>
        <div className="muted" style={{ fontSize: 13, marginTop: 4 }}>{t("dp.failNote")}</div>
        {stderr && <details style={{ marginTop: 6 }}><summary className="muted" style={{ cursor: "pointer" }}>{t("dp.fullOutput")}</summary><pre className="mono" style={{ margin: "6px 0 0", maxHeight: 240, whiteSpace: "pre-wrap", overflowWrap: "anywhere" }}>{stderr}</pre></details>}
      </div>
    </Notice>
  );
}

/** Why an attempt ended the way it did, from whatever the audit record kept. Tool output is shown as-is, never reworded. */
function recordReason(d: any): string | undefined {
  if (!d || typeof d !== "object") return undefined;
  if (typeof d.reason === "string" && d.reason) return REASON[d.reason] ?? d.reason;
  for (const k of ["error", "stderr"]) {
    const v = typeof d[k] === "string" ? d[k].trim() : "";
    if (v) { const line = v.split("\n").filter(Boolean).pop()!; return REASON[line] ?? line; }
  }
  return typeof d.exit_code === "number" && d.exit_code !== 0 ? t("dp.exit", { n: d.exit_code }) : undefined;
}
/** The command output kept with an attempt, verbatim, for the expandable row detail. */
function recordOutput(d: any): string | undefined {
  if (!d || typeof d !== "object") return undefined;
  const parts = [["stderr", d.stderr], ["stdout", d.stdout]].filter(([, v]) => typeof v === "string" && v.trim()).map(([k, v]) => `[${k}]\n${String(v).trim()}`);
  return parts.length ? parts.join("\n\n") : undefined;
}

// These codes come from topology_approval_state. Translate only known system verdicts;
// unknown messages (including user notes and source text) remain unchanged.
const APPROVAL_MESSAGE: Record<string, MsgKey> = {
  no_plan: "dp.approval.noPlan",
  not_approved: "dp.approval.notApproved",
  approval_metadata_invalid: "dp.approval.metadataInvalid",
  scenario_changed: "dp.approval.scenarioChanged",
  topology_changed: "dp.approval.topologyChanged",
  approved: "dp.approval.approved",
};
type ApprovalGateState = { code?: unknown; approved?: unknown; deployable?: unknown; message?: unknown; versioned?: unknown };
function currentApprovalGate(statusApproval: unknown, preflightApproval: unknown) {
  const states = [statusApproval, preflightApproval].filter((value): value is ApprovalGateState => !!value && typeof value === "object" && !Array.isArray(value));
  const refusal = states.find((state) => state.deployable === false);
  return { states, refusal };
}
function approvalReadConfirmsDeployable(read: { data: unknown; error: unknown; loading: boolean }): boolean {
  if (read.error || read.loading || !read.data || typeof read.data !== "object") return false;
  const approval = (read.data as any).approval;
  return !!approval && typeof approval === "object" && approval.deployable === true;
}
function staleApproval409Blocks(errorCode: unknown, statusRead: { data: unknown; error: unknown; loading: boolean }, preflightRead: { data: unknown; error: unknown; loading: boolean }): boolean {
  return errorCode === "approval_stale" && !approvalReadConfirmsDeployable(statusRead) && !approvalReadConfirmsDeployable(preflightRead);
}
function approvalMessage(value: unknown): string | undefined {
  if (!value || typeof value !== "object") return undefined;
  const state = value as { code?: unknown; message?: unknown; versioned?: unknown };
  if (state.code === "approved" && state.versioned === false) return t("dp.approval.approvedLegacy");
  const key = typeof state.code === "string" ? APPROVAL_MESSAGE[state.code] : undefined;
  return key ? t(key) : typeof state.message === "string" ? state.message : undefined;
}
const REASON: Record<string, string> = live(() => ({
  "topology not approved": t("dp.r.notApproved"),
  "approval stale; topology changed since approval": t("dp.r.stale"),
  "explicit local PoC approval required": t("dp.r.noConsent"),
  "explicit deployment test approval required": t("dp.r.noConsent"),
  "compose file has not been generated": t("dp.r.noFiles"),
}));

// Known runtime preflight refusals (apps/api/app/deploy/backends/proxmox.py), in plain words for the user.
// Anything else gets a generic line. The raw text stays in the collapsed technical details.
const PVE_REASON: [RegExp, MsgKey][] = [
  [/runtime VM quota is exhausted/, "dp.cap.quota"],
  [/memory budget is exhausted/, "dp.cap.memory"],
  [/insufficient node memory/, "dp.cap.nodeMemory"],
  [/insufficient local-lvm space/, "dp.cap.storage"],
  [/worker template 900000 failed/, "dp.cap.template"],
  [/not the approved 9\.2\.x/, "dp.cap.version"],
  [/outside the approved product VMID range/, "dp.cap.unknownVm"],
  [/active \S+ deployment/, "dp.cap.otherBackend"],
];

// Global capacity refusals: they only gate creating a NEW worker VM. Its own running worker occupies the quota.
const PVE_CAPACITY = /runtime VM quota is exhausted|memory budget is exhausted|insufficient node memory|insufficient local-lvm space/;

/** Reason the loaded Proxmox preflight refuses "up", or undefined when "up" is allowed. */
function pveBlockReason(pf: any): { label: string; raw?: string } | undefined {
  const parts = [pf, pf?.capacity, pf?.isolation].filter((x) => x && typeof x === "object");
  const refused = parts.some((x) => x.ok === false || x.state === "unavailable");
  if (!refused) return undefined;
  const raw = parts.map((x) => x.error ?? x.reason).find((v) => typeof v === "string" && v.trim()) as string | undefined;
  // This scenario already owns a running PVE deployment (current_state comes from its own worker VM). The backend's
  // "up" then returns that deployment without a capacity check, so a global capacity refusal must not block it.
  // Conflicts and other failures (template, version, VMID range, unknown) still block.
  const ownedRunning = pf?.current_state === "running";
  if (ownedRunning && raw && PVE_CAPACITY.test(raw)) {
    return pf?.would_change_running_environment === true
      ? { label: t("dp.cap.changed") }
      : undefined;
  }
  const hit = raw ? PVE_REASON.find(([re]) => re.test(raw)) : undefined;
  return { label: hit ? t(hit[1]) : t("dp.cap.noReason"), raw };
}

function Body({ ir }: { ir: ScenarioIR }) {
  const { reload: reloadIr } = useScenario();
  const status = useLoad(() => api.deployStatus(ir.id), [ir.id]);
  const preflight = useLoad(() => api.deployPreflight(ir.id), [ir.id]);
  const health = useLoad(() => api.deployHealth(ir.id), [ir.id]);
  const records = useLoad(() => api.deployRecords(ir.id), [ir.id]);
  const [auto, setAuto] = useState(true);
  const [lastAt, setLastAt] = useState<Date | null>(null);

  // Stages arrive as they happen, also from a run started in another tab. When a run ends, read the new state at once.
  const { events, connected } = useDeployEvents(ir.id, (e) => {
    if (e.type === "run_finished") { void status.reload(true); void health.reload(true); void preflight.reload(true); void records.reload(true); }
    else if (e.type === "stage" && e.status !== "started") void status.reload(true);
  });
  const run = currentRun(events);
  // The text of a failed stage is not on the socket (state and codes only). Read it when a stage says it has one.
  const failedWithText = run?.stages.filter((s) => s.state === "failed" && s.hasDetail).map((s) => s.id).join(",") ?? "";
  const stageText = useLoad(() => (failedWithText ? api.deployStageDetails(ir.id) : Promise.resolve({ details: [] })), [ir.id, run?.runId, failedWithText]);
  const stageDetails = Object.fromEntries((stageText.data?.details ?? []).filter((d) => d.run_id === run?.runId && d.status === "failed").map((d) => [d.stage, d.detail]));

  // Live status: poll while the tab is visible. Stop when the endpoint is not there, to avoid hammering a 404.
  const pollable = auto && status.error?.kind !== "unimplemented";
  useEffect(() => {
    if (!pollable) return;
    // Health is polled too: right after "up" the containers are still "starting", and it must not stay that way on screen.
    const t = setInterval(() => { if (!document.hidden) { void status.reload(true); void health.reload(true); } }, connected ? POLL_LIVE_MS : POLL_MS);
    return () => clearInterval(t);
  }, [pollable, connected, status.reload, health.reload]);
  useEffect(() => { if (status.data && !status.loading) setLastAt(new Date()); }, [status.data, status.loading]);

  const after = async () => { await Promise.all([status.reload(), preflight.reload(), health.reload(true), records.reload(true)]); void reloadIr(); };
  // Refresh even when the action fails: a refused or failed attempt is still written to the audit trail.
  const up = useAction(async () => { try { await api.deployUp(ir.id); } finally { await after(); } });
  const down = useAction(async () => { try { await api.deployDown(ir.id); } finally { await after(); } });
  const busy = up.busy || down.busy;
  const approved = isPlanApproved(ir.environment_plan);
  // Deploying needs a generated compose file. 404 with its own detail = not generated yet (same reading as the IaC page).
  const iac = useLoad(() => api.getIac(ir.id), [ir.id]);
  const iacMissing = !!iac.error && iac.error.status === 404 && iac.error.kind === "error";
  // 409 = the stored plan no longer passes the IaC checks (the API answers with the failing report).
  const iacBlocked = iac.data?.report?.deployable === false || iac.error?.status === 409;

  const s = status.data;
  const pf = preflight.data && typeof preflight.data === "object" ? preflight.data : null;
  const statusApproval = s && typeof s === "object" && !Array.isArray(s) ? (s as any).approval : undefined;
  const preflightApproval = preflight.data && typeof preflight.data === "object" ? (preflight.data as any).approval : undefined;
  const { refusal: approvalRefusal } = currentApprovalGate(statusApproval, preflightApproval);
  const refusalCode = typeof approvalRefusal?.code === "string" ? approvalRefusal.code : undefined;
  const staleApprovalState = approvalRefusal && refusalCode !== "no_plan" && refusalCode !== "not_approved" ? approvalRefusal : undefined;
  const authoritativeApproval = approvalRefusal ?? statusApproval ?? preflightApproval;
  const approvalBackendRefused = !!approvalRefusal;
  const gateRead = statusApproval !== undefined || preflightApproval !== undefined;   // the backend has answered about approval
  const backend = s && typeof s === "object" ? s.backend : pf?.backend;
  const isProxmox = backend === "proxmox" || pf?.backend === "proxmox";
  // Proxmox only: a preflight that loaded (no request error) and explicitly reports not-ready. A failed or pending request
  // is NOT a confirmed refusal and must not be shown as one; the backend still re-checks capacity on "up".
  const pveUnavailable = isProxmox && !!pf && !preflight.error ? pveBlockReason(pf) : undefined;
  const preventiveStaleCopy = t("dp.approval.stalePreventive");
  const staleApprovalRejected = (up.error?.data as any)?.code === "approval_stale";
  const stale409Recovered = staleApprovalRejected && !approvalBackendRefused && !staleApproval409Blocks("approval_stale", status, preflight);
  const upBlock = staleApprovalRejected && !stale409Recovered ? preventiveStaleCopy : approvalBackendRefused
    ? staleApprovalState ? preventiveStaleCopy : t("dp.block.approve")
    : !approved ? t("dp.block.approve") : iacMissing ? t("dp.block.files") : iacBlocked ? t("dp.block.check")
    : pveUnavailable ? t("dp.block.runtime", { reason: pveUnavailable.label }) : undefined;
  const stateRaw = s && typeof s === "object" ? s.state ?? s.status : typeof s === "string" ? s : undefined;
  const state = typeof stateRaw === "string" ? stateRaw : undefined;
  const containers: unknown = s && typeof s === "object" ? s.containers ?? s.services : undefined;
  const placementActual = s && typeof s === "object" ? s.placement : undefined;
  const placementTarget = preflight.data?.isolation?.placement_target ?? preflight.data?.capacity?.placement_target;
  const rest = s && typeof s === "object" && !Array.isArray(s)
    ? Object.fromEntries(Object.entries(s).filter(([k]) => !["state", "status", "containers", "services", "backend", "placement"].includes(k)))
    : null;
  if (rest?.approval && typeof rest.approval === "object") {
    const translated = approvalMessage(rest.approval);
    if (translated) rest.approval = { ...rest.approval, message: translated };
  }
  // The status endpoint answers state=error with this text when no compose file exists. That is "nothing to deploy yet", not a fault.
  const noCompose = (v: any) => !!v && typeof v === "object" && v.error === "compose file has not been generated" && !(Array.isArray(v.containers) && v.containers.length);
  const ACTION: Record<string, string> = { up: t("dp.act.up"), down: t("dp.act.down") };
  const rawRecords: any[] = Array.isArray(records.data?.records) ? records.data.records : [];
  const history = rawRecords.map((r) => ({ id: r.id, action: r.action, state: r.state, at: r.recorded_at, reason: recordReason(r.details), output: recordOutput(r.details) }));
  // Host name for a compose service id, from the approved plan. The gateway is not in the plan: it is platform plumbing.
  const planHosts: EnvHost[] = (ir.environment_plan as any)?.hosts ?? [];
  const planNetworks: EnvNetwork[] = (ir.environment_plan as any)?.networks ?? [];
  const planConnections: EnvConnection[] = (ir.environment_plan as any)?.connections ?? [];
  const planBlocked = (ir.environment_plan as any)?.verify_blocked ?? undefined;
  const planAllowRules: number = ((ir.environment_plan as any)?.access_rules ?? []).filter((r: any) => r?.action === "allow").length;
  const roleOf = (svc: string): string | undefined => planHosts.find((h) => h.id === svc)?.role;
  const liveContainers = Array.isArray(containers) ? containers.length : 0;
  // Nothing was ever generated and nothing is running: a down would only fail and add a failed record.
  const downBlock = iacMissing && liveContainers === 0 && state !== "running" ? t("dp.block.down") : undefined;

  const noPlan = refusalCode === "no_plan" || (!ir.environment_plan && !approvalBackendRefused);
  // Not approved in the plain sense (never approved), as distinct from an approval that went stale.
  const notApprovedPlain = refusalCode === "no_plan" || refusalCode === "not_approved" || (!approved && !approvalBackendRefused);
  const toTopology = <Link to="/topology"><button className="primary small">{t("dp.n.toTopology")}</button></Link>;

  return (
    <div className="page">
      <PageHead title={t("dp.title")} desc={t("dp.desc")}>
        <button className="primary" disabled={busy || !!upBlock} title={upBlock} onClick={() => { if (window.confirm(t("dp.confirmUp"))) void up.run(); }}>{t("dp.act.up")}</button>
        <button className="danger" disabled={busy || !!downBlock} title={downBlock} onClick={() => { if (window.confirm(t("dp.confirmDown"))) void down.run(); }}>{t("dp.act.down")}</button>
      </PageHead>

      {/* What a start needs, each met or not. An unmet one is explained, with its next step, in the notice below it. */}
      {state !== "running" && (
        <div className="card" data-testid="deploy-conditions" style={{ padding: "10px 14px" }}>
          <div className="muted" style={{ fontSize: 13, marginBottom: 4 }}>{t("dp.cond.title")}</div>
          <Checklist items={[
            // The same gate that enables Start: the backend's refusal first, the plan's own mark only when the backend agrees.
            // An unmet row says why and carries its next step; no notice repeats it below.
            noPlan ? { label: t("dp.n.noPlan"), state: "unmet", action: toTopology } : { label: t("dp.cond.plan"), state: "met" },
            notApprovedPlain && !noPlan ? { label: t("dp.n.notApproved"), state: "unmet", action: toTopology }
              : { label: t("dp.cond.approved"), state: noPlan || approvalBackendRefused || staleApprovalRejected || !approved ? "unmet" : gateRead ? "met" : "pending" },
            approved && iacMissing ? { label: t("dp.n.noFiles"), state: "unmet", action: <Link to="/iac"><button className="primary small">{t("dp.n.toFiles")}</button></Link> }
              : { label: t("dp.cond.files"), state: iac.loading ? "pending" : iacMissing || iacBlocked || !!iac.error ? "unmet" : "met" },
            ...(isProxmox ? [{ label: t("dp.cond.runtime"), state: (preflight.loading && !pf ? "pending" : pveUnavailable || preflight.error ? "unmet" : "met") as "met" | "unmet" | "pending" }] : []),
          ]} />
        </div>
      )}
      {staleApprovalState && (!staleApprovalRejected || stale409Recovered) && (
        <Notice kind="warn" title={preventiveStaleCopy} action={<Link to="/topology"><button className="primary small">{t("dp.n.toTopology")}</button></Link>}>
          {approvalMessage(authoritativeApproval) ?? t("dp.approval.stalePreventiveBody")}
        </Notice>
      )}
      {/* With the list on screen its rows say this. The notices are for a running range, where the list is not drawn. */}
      {state === "running" && (noPlan || notApprovedPlain) && (
        <Notice kind="warn" title={noPlan ? t("dp.n.noPlan") : t("dp.n.notApproved")}
          action={<Link to="/topology"><button className="primary small">{t("dp.n.toTopology")}</button></Link>}>
        </Notice>
      )}
      {state === "running" && approved && iacMissing && (
        <Notice kind="warn" title={t("dp.n.noFiles")}
          action={<Link to="/iac"><button className="primary small">{t("dp.n.toFiles")}</button></Link>}>
        </Notice>
      )}
      {approved && iacBlocked && (
        <Notice kind="err" title={t("dp.n.check")}
          action={<Link to="/iac"><button className="small">{t("dp.n.viewReport")}</button></Link>}>
          {t("dp.n.checkBody")}
        </Notice>
      )}
      {isProxmox && pveUnavailable && (
        <Notice kind="err" title={t("dp.n.runtime")} >
          <span data-testid="pve-preflight-block">{pveUnavailable.label}</span>
          <div className="muted" style={{ marginTop: 6 }}>{t("dp.n.runtimeNote")}</div>
          {pveUnavailable.raw && (
            <details className="tech-details"><summary>{t("notice.techDetails")}</summary><div className="mono muted" style={{ overflowWrap: "anywhere" }}>{pveUnavailable.raw}</div></details>
          )}
          <div style={{ marginTop: 8 }}><button className="small" onClick={() => preflight.reload()} disabled={preflight.loading}>{t("dp.n.recheck")}</button></div>
        </Notice>
      )}
      {isProxmox && !pf && preflight.loading && <Notice kind="info">{t("dp.n.checking")}</Notice>}
      {isProxmox && preflight.error && (
        <><ApiNotice error={preflight.error} what={t("dp.n.preflightWhat")} onRetry={() => preflight.reload()} /><div className="muted" style={{ fontSize: 13, marginTop: -8 }}>{t("dp.n.preflightNote")}</div></>
      )}
      {run && <DeployProgress run={run} connected={connected} elapsed={up.busy ? up.elapsed : undefined} details={stageDetails} />}
      {up.busy && !run?.active && <div className="card"><Busy label={t("dp.busyUp")} elapsed={up.elapsed} /></div>}
      {down.busy && <div className="card"><Busy label={t("dp.busyDown")} elapsed={down.elapsed} /></div>}
      {up.error && !(staleApprovalRejected && stale409Recovered) && <CommandFailure error={up.error} what={t("dp.upWhat")} />}
      <CommandFailure error={down.error} what={t("dp.downWhat")} />
      {status.error && <ApiNotice error={status.error} what={t("dp.statusWhat")} onRetry={() => status.reload()} />}

      <PlacementPanel
        hosts={planHosts}
        networks={planNetworks}
        connections={planConnections}
        blocked={planBlocked}
        allowRules={planAllowRules}
        containers={Array.isArray(containers) ? containers : []}
        target={placementTarget}
        actual={placementActual}
        backend={backend}
        state={state}
        statusLoading={status.loading}
        statusError={!!status.error}
      />

      <details className="deploy-more">
        <summary>{t("dp.more")}</summary>
        <div className="deploy-more__content">
      <div className="card flush">
        <div className="card-head">
          <h2>{t("dp.now")}</h2>
          {state && (noCompose(s)
            ? <span className="pill status-NOT_TESTED" data-testid="deploy-state" >{t("dp.notDeployed")}</span>
            : <span className={`pill ${stateClass(state)}`} data-testid="deploy-state">{state}</span>)}
          <div className="right">
            {status.data && lastAt && <span className="muted" style={{ fontSize: 13 }}>{t("dp.updatedAt", { time: lastAt.toLocaleTimeString(getLocale(), { hour12: false }) })}</span>}
            <label className="row muted" style={{ gap: 5, fontSize: 13 }}>
              <input type="checkbox" style={{ width: "auto" }} checked={auto} onChange={(e) => setAuto(e.target.checked)} /> {t("dp.auto")}
            </label>
            <button className="small" onClick={() => status.reload()} disabled={status.loading}>{t("dp.refresh")}</button>
          </div>
        </div>
        <div style={{ padding: 14, display: "flex", flexDirection: "column", gap: 14 }}>
          {status.error && status.data && <div className="muted" style={{ fontSize: 13 }}>{t("dp.stale")}</div>}
          {status.loading && !status.data && !status.error && <Busy label={t("dp.loading")} />}
          {noCompose(s) && <span className="muted" style={{ fontSize: 14 }}>{t("dp.noFilesState")}</span>}
          {status.data !== null && status.data !== undefined && !noCompose(s) && (
            <>
              {containers !== undefined && (
                <div>
                  <h3 style={{ marginBottom: 8 }}>{t("dp.parts")}</h3>
                  {Array.isArray(containers) && containers.length === 0 ? <span className="muted" style={{ fontSize: 14 }}>{t("dp.nothingRunning")}</span>
                    : Array.isArray(containers) ? <ContainerTable containers={containers} roleOf={roleOf} />
                    : <DataView data={containers} />}
                </div>
              )}
              {rest && Object.keys(rest).length > 0 && <DataView data={rest} />}
              {!state && containers === undefined && !rest && <DataView data={s} />}
            </>
          )}
        </div>
      </div>

      <div className="card flush">
        <div className="card-head">
          <h2>{t("dp.health")}</h2>
          {typeof health.data?.state === "string" && (noCompose(health.data)
            ? <span className="pill status-NOT_TESTED" data-testid="health-state">{t("dp.health.notChecked")}</span>
            : <span className={`pill ${stateClass(health.data.state)}`} data-testid="health-state">{health.data.state}</span>)}
          <div className="right">
            {health.loading && <span className="spinner" />}
            <button className="small" onClick={() => health.reload()} disabled={health.loading}>{t("dp.n.recheck")}</button>
          </div>
        </div>
        <div style={{ padding: 14 }}>
          {health.error ? <ApiNotice error={health.error} what={t("dp.health.what")} onRetry={() => health.reload()} />
            : health.loading && !health.data ? <Busy label={t("dp.health.busy")} />
            : health.data === null || health.data === undefined ? <span className="muted">{t("dp.health.none")}</span>
            : noCompose(health.data) ? <span className="muted" style={{ fontSize: 14 }}>{t("dp.health.notDeployed")}</span>
            : <DataView data={health.data} />}
          {health.data && !noCompose(health.data) && !health.error && (
            <div className="muted" style={{ fontSize: 13, marginTop: 10 }}>
              {t("dp.health.note")}
            </div>
          )}
        </div>
      </div>

      <FlagRoundsCard scenarioId={ir.id} refreshKey={rawRecords.length} />

      <div className="card flush">
        <div className="card-head"><h2>{t("dp.records")}</h2><span className="muted" style={{ fontSize: 13 }}>{history.length}</span></div>
        {records.error && records.error.kind !== "unimplemented" ? <div style={{ padding: 14 }}><ApiNotice error={records.error} what={t("dp.recordsWhat")} onRetry={() => records.reload()} /></div>
          : history.length === 0 ? <Empty>{t("dp.noRecords")}</Empty> : (
          <table className="tbl" data-testid="deploy-records">
            <thead><tr><th>{t("dp.col.time")}</th><th>{t("dp.col.action")}</th><th>{t("dp.col.result")}</th><th>{t("dp.col.note")}</th></tr></thead>
            <tbody>
              {history.map((r) => (
                <tr key={r.id}>
                  <td className="nowrap muted">{fmtTime(r.at)}</td>
                  <td>{ACTION[r.action] ?? r.action}</td>
                  <td><span className={stateClass(String(r.state))}>{String(r.state)}</span></td>
                  <td className="muted" style={{ overflowWrap: "anywhere" }}>
                    {r.reason ?? "—"}
                    {r.output && (
                      <details style={{ marginTop: 4 }}>
                        <summary style={{ cursor: "pointer", fontSize: 13 }}>{t("dp.output")}</summary>
                        <pre className="mono" style={{ margin: "6px 0 0", maxHeight: 240, whiteSpace: "pre-wrap", overflowWrap: "anywhere" }}>{r.output}</pre>
                      </details>
                    )}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </div>
        </div>
      </details>

      <NextStep prev={{ to: "/iac", label: t("stage.iac") }} next={{ to: "/report", label: t("stage.report") }} />
    </div>
  );
}

export function DeployPage() {
  const { ir } = useScenario();
  return <ScenarioGate title={t("dp.title")}>{ir && <Body key={ir.id} ir={ir} />}</ScenarioGate>;
}
