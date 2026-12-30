// Module 9 — PoC discovery, exploit validation & environment export console.
// Five panels (owner prompt §8): PoC Discovery · Validation Execution · Attack Chain Validation ·
// Fidelity Report (five SEPARATE metrics) · Environment Export. Reads real backend data only; derives nothing
// it cannot show evidence for. The GUI never fakes a verdict — BLOCKED / not_executable are shown as themselves.
// Owns only this file plus one additive method group in lib/api.ts and one STAGES entry in App.tsx.
// Interface gaps against the frozen CONTRACT (live-poll/cancel, export download, report shape) are tracked in
// reports/overnight/m9/requests/m9-gui.md; this page degrades honestly where a route is missing.
import { useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import type {
  ChainValidation, ExecutionResult, ExportManifest, PocCandidate, PocCheckStatus,
  ChainWhy, PocEvidenceKind, ScenarioIR, ScenarioTrace, StepSnapshot, StepTrace, TraceEvidenceItem, TracePoc, ValidationItem, ValidationPlan,
} from "@contracts";
import { joinList, t, type MsgKey } from "../i18n";
import { api, ApiError } from "../lib/api";
import { useAction, useLoad } from "../lib/hooks";
import { useScenario } from "../lib/scenario";
import { ApiNotice, Busy, Empty, fmtTime, NextStep, Notice, PageHead, ScenarioGate } from "../components/ui";
import { sameTarget, SubstituteLimit, TargetLine, TargetTag, TraceButton, TraceDialog, TraceQuotes, TraceSection } from "../components/Trace";
import { HANDOVERS, IN_CHECKLIST, Preconditions, ThreeFacts, WaitingLine, WhyStep } from "../components/Waiting";

/* ---------- small shared bits ---------- */

const STATUS_COLOR: Record<PocCheckStatus, string> = {
  PASS: "var(--ok)", FAIL: "var(--err-ink)", PARTIAL: "var(--partial)",
  BLOCKED: "var(--sub)", NOT_TESTED: "var(--text-dim)",
};
const statusLabel = (s: PocCheckStatus) =>
  s === "BLOCKED" ? t("poc.st.BLOCKED") : t(`check.${s}` as MsgKey);

/** Status pill that also understands BLOCKED (not a module-8 CheckStatus, so it needs its own colour). */
function PocPill({ status }: { status?: PocCheckStatus | string }) {
  const s = (status ?? "NOT_TESTED") as PocCheckStatus;
  return <span className="pill" style={{ color: STATUS_COLOR[s] ?? "var(--text-dim)" }}>{statusLabel(s)}</span>;
}

function Bool({ v }: { v?: boolean }) {
  if (v === undefined) return <span className="muted">—</span>;
  return <span className={v ? "status-PASS" : "status-FAIL"}>{v ? "✓" : "✗"}</span>;
}

function Section({ n, title, desc, children }: { n: string; title: string; desc?: string; children: ReactNode }) {
  return (
    <div className="card flush">
      <div className="card-head"><span className="muted mono">{n}</span><h2>{title}</h2></div>
      <div style={{ padding: 16, display: "flex", flexDirection: "column", gap: 12 }}>
        {desc && <p className="desc" style={{ margin: 0, maxWidth: "72ch" }}>{desc}</p>}
        {children}
      </div>
    </div>
  );
}

const STRATEGY: Record<ValidationItem["strategy"], MsgKey> = {
  poc_exec: "poc.strat.poc_exec", config_check: "poc.strat.config_check",
  log_check: "poc.strat.log_check", not_executable: "poc.strat.not_executable",
};
const EVIDENCE_KIND: Record<PocEvidenceKind, MsgKey> = {
  exploit_effect: "poc.ev.exploit_effect", callback: "poc.ev.callback", file_written: "poc.ev.file_written",
  shell_output: "poc.ev.shell_output", state_change: "poc.ev.state_change", log: "poc.ev.log",
  request: "poc.ev.request", response: "poc.ev.response",
};
const CARRIED: Record<ChainValidation["transfers"][number]["carried"], MsgKey> = {
  cred: "poc.carried.cred", session: "poc.carried.session", network: "poc.carried.network",
  token: "poc.carried.token", artifact: "poc.carried.artifact",
};
const STAGE_KEYS: { key: keyof ExecutionResult["stages"]; label: MsgKey }[] = [
  { key: "started", label: "poc.stage.started" },
  { key: "delivered", label: "poc.stage.delivered" },
  { key: "responded", label: "poc.stage.responded" },
  { key: "vuln_behavior", label: "poc.stage.vuln_behavior" },
  { key: "state_change", label: "poc.stage.state_change" },
  { key: "action_complete", label: "poc.stage.action_complete" },
];

/* ---------- 1. PoC discovery ---------- */

/** What the current plan aims a step at. This is the plan, not a test record. */
function PlannedTarget({ step, item }: { step?: StepTrace; item?: ValidationItem }) {
  if (!step) return <span className="mono">{item?.target_host_ref ?? "—"}</span>;
  const host = step.host ? step.host.role || step.host.id : null;
  const service = step.planned.service ? [step.planned.service.name, step.planned.service.version].filter(Boolean).join(" ") : null;
  return (
    <>
      <div>{[host, service].filter(Boolean).join(" · ") || "—"}</div>
      <TargetTag target={step.planned.target} />
    </>
  );
}
const EXPECT: Partial<Record<ValidationItem["strategy"], MsgKey>> = {
  poc_exec: "poc.expect.poc_exec", config_check: "poc.expect.config_check", log_check: "poc.expect.log_check",
};
/** The part of a check's expectation that is about THIS step (the planner's reason), without the sentence every
 *  check of the same kind shares. Shown as the planner wrote it. */
const ownReason = (it: ValidationItem): string | null => {
  if (it.strategy !== "config_check") return null;
  const m = it.expected_evidence.match(/\(.*not a.* exploit\): (.+)$/s);
  return m ? m[1].trim() : null;
};

/** The plan, one row per step. Runnable steps are ticked here; the reason a step cannot run is said once. */
function PlanTable({ plan, actionName, steps, onTrace, selected, onToggle, onAll }: {
  plan: ValidationPlan; actionName: Map<string, string>; steps: Map<string, StepTrace>; onTrace: (id: string) => void;
  selected: Set<string>; onToggle: (id: string) => void; onAll: (on: boolean) => void;
}) {
  const runnable = plan.items.filter((it) => it.strategy === "poc_exec");
  const all = runnable.length > 0 && runnable.every((it) => selected.has(it.action_id));
  const kinds = [...new Set(plan.items.map((it) => it.strategy))].filter((k) => EXPECT[k]);
  return (
    <div style={{ overflowX: "auto" }}>
      {/* The one select-all control sits outside the table, so it is there at every width. */}
      {runnable.length > 1 && <div className="row" style={{ marginBottom: 8 }}><button className="small" data-testid="poc-select-all" onClick={() => onAll(!all)}>{all ? t("poc.exec.selectNone") : t("poc.exec.selectAll")}</button></div>}
      <table className="tbl tbl-stack">
        <thead><tr>
          <th style={{ width: 36 }}><span className="sr-only">{t("poc.exec.selectCol")}</span></th>
          <th>{t("poc.col.action")}</th><th>{t("poc.col.strategy")}</th><th>{t("poc.col.cve")}</th>
          <th>{t("poc.col.target")}</th><th>{t("wt.col")}</th><th><span className="sr-only">{t("tr.open")}</span></th>
        </tr></thead>
        <tbody>
          {plan.items.map((it) => {
            const name = actionName.get(it.action_id) ?? it.action_id;
            return (
              <tr key={it.action_id}>
                <td>{it.strategy === "poc_exec" && <input type="checkbox" aria-label={t("poc.exec.select", { name })} checked={selected.has(it.action_id)} onChange={() => onToggle(it.action_id)} />}</td>
                <td data-label={t("poc.col.action")}>{name}</td>
                <td data-label={t("poc.col.strategy")}>
                  <span className={it.strategy === "not_executable" ? "status-FAIL" : undefined}>{t(STRATEGY[it.strategy])}</span>
                  {/* What is particular to this step: why it cannot run, or the planner's reason for a config check. */}
                  {it.strategy === "not_executable" && it.not_executable_reason && <div className="muted" style={{ fontSize: 14 }}>{it.not_executable_reason}</div>}
                  {ownReason(it) && <div className="muted" style={{ fontSize: 14 }}>{ownReason(it)}</div>}
                </td>
                <td className="mono" data-label={t("poc.col.cve")}>{it.cve ?? "—"}</td>
                <td data-label={t("poc.col.target")}><PlannedTarget step={steps.get(it.action_id)} item={it} /></td>
                {/* Where the step stands now and what stops it: the missing precondition or evidence, by name. */}
                <td data-label={t("wt.col")} style={{ fontSize: 14 }}>{/* "Not executable" is already in the Method column with its reason. */}
                  {steps.get(it.action_id) && !(it.strategy === "not_executable" && !steps.get(it.action_id)!.waiting.blockers.length)
                    ? <WaitingLine waiting={steps.get(it.action_id)!.waiting} name={(id) => actionName.get(id) ?? id} status={statusLabel} /> : "—"}</td>
                <td>{steps.has(it.action_id) && <TraceButton name={name} onClick={() => onTrace(it.action_id)} />}</td>
              </tr>
            );
          })}
        </tbody>
      </table>
      {/* What each kind of check must show, said once for the table instead of in every row. */}
      {kinds.map((k) => <div key={k} className="muted" style={{ fontSize: 13, marginTop: 6 }}>{t(STRATEGY[k])}: {t(EXPECT[k]!)}</div>)}
    </div>
  );
}

const TRUST: Record<PocCandidate["trust"], MsgKey> = {
  high: "poc.trust.high", medium: "poc.trust.medium", low: "poc.trust.low", unknown: "poc.trust.unknown",
};
function CandidateTable({ items, actionName }: { items: PocCandidate[]; actionName: Map<string, string> }) {
  return (
    <div style={{ overflowX: "auto" }}>
      <table className="tbl tbl-stack">
        <thead><tr>
          <th>{t("poc.col.score")}</th><th>{t("poc.col.action")}</th><th>{t("poc.col.cve")}</th>
          <th>{t("poc.col.source")}</th><th>{t("poc.col.product")}</th><th>{t("poc.col.version")}</th>
          <th>{t("poc.col.exec")}</th><th>{t("poc.col.trust")}</th>
        </tr></thead>
        <tbody>
          {items.map((c, i) => (
            <tr key={`${c.action_id}-${i}`}>
              <td className="mono" data-label={t("poc.col.score")}>{Math.round((c.compatibility_score ?? 0) * 100)}%</td>
              <td data-label={t("poc.col.action")}>{actionName.get(c.action_id) ?? c.action_id}</td>
              <td className="mono" data-label={t("poc.col.cve")}>{c.cve ?? "—"}</td>
              <td data-label={t("poc.col.source")}>
                {c.source_url
                  ? <a href={c.source_url} target="_blank" rel="noreferrer noopener">{c.source}</a>
                  : c.source}
                {c.ref?.commit_sha && <div className="mono muted" style={{ fontSize: 14 }}>{c.ref.commit_sha.slice(0, 10)}</div>}
              </td>
              <td data-label={t("poc.col.product")}>{c.product || "—"}</td>
              <td className="mono" data-label={t("poc.col.version")} style={{ fontSize: 14 }}>{c.version_range || "—"}</td>
              <td className="mono" data-label={t("poc.col.exec")}>{c.exec_method}</td>
              <td data-label={t("poc.col.trust")}>{t(TRUST[c.trust] ?? "poc.trust.unknown")}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

/* ---------- 2. Validation execution ---------- */

function Stages({ stages }: { stages?: Partial<ExecutionResult["stages"]> }) {
  return (
    <div className="row" style={{ gap: 6, fontSize: 14 }} aria-label={t("poc.exec.stages")}>
      {STAGE_KEYS.map(({ key, label }) => {
        const on = stages?.[key];
        return (
          <span key={key} className="row" style={{ gap: 4, flexWrap: "nowrap", color: on ? "var(--ok)" : "var(--text-dim)" }}>
            <span aria-hidden>{on ? "●" : "○"}</span><span className="sr-only">{on ? t("poc.stage.on") : t("poc.stage.off")}</span>{t(label)}
          </span>
        );
      })}
    </div>
  );
}

/** A step of a run still in flight: only what the backend reports so far. No verdict is shown before the record is complete. */
function LiveCard({ name, stages }: { name: string; stages?: Partial<ExecutionResult["stages"]> }) {
  return (
    <div className="card" style={{ display: "flex", flexDirection: "column", gap: 10 }}>
      <strong style={{ minWidth: 0, overflowWrap: "anywhere" }}>{name}</strong>
      <Stages stages={stages} />
    </div>
  );
}

/** Hash of a result's own log file: the identity of that one run. */
const logHash = (r: ExecutionResult) => r.evidence?.find((e) => e.kind === "log" && e.path === r.logs_path)?.sha256;
/** The trace entry of exactly this result, or nothing. The two are the same run only when they carry the same log
 *  hash; the same step, or the same times, is not enough. A trace of another batch never labels or opens from this card. */
const pocOf = (r: ExecutionResult, step?: StepTrace) => {
  const h = logHash(r);
  return step?.poc?.state === "run" && !!h && step.poc.log_sha256 === h ? step.poc : undefined;
};
const OWNERSHIP: Record<NonNullable<TracePoc["ownership"]>, { key: MsgKey; cls: string } | null> = {
  verified: { key: "poc.exec.ownership", cls: "muted" }, failed: { key: "poc.exec.ownershipNo", cls: "status-FAIL" },
  not_checked: { key: "poc.exec.ownershipSkipped", cls: "muted" }, unknown: null,
};
/** Why a step did not run, in the UI language when the runner recorded the gate; else the runner's own words. */
function WhyStopped({ poc, reason, actionName }: { poc?: TracePoc; reason?: string; actionName: Map<string, string> }) {
  if (poc?.blocked_by === "predecessor" && poc.unmet_predecessors?.length)
    return <div className="status-PARTIAL" style={{ fontSize: 14 }}>{t("tr.blocked.predecessor", { names: joinList(poc.unmet_predecessors.map((id) => actionName.get(id) ?? id)) })}</div>;
  return reason ? <div className="status-FAIL" style={{ fontSize: 14, overflowWrap: "anywhere" }}>{t("poc.exec.failReason")}: {reason}</div> : null;
}

/** One executed step: the status after the evidence check when this result has one, else the runner's own report, labelled as such. */
function ResultCard({ r, name, step, onTrace, onReload, actionName }: { r: ExecutionResult; name: string; step?: StepTrace; onTrace: () => void; onReload: () => void; actionName: Map<string, string> }) {
  const poc = pocOf(r, step);
  const owner = poc?.ownership ? OWNERSHIP[poc.ownership] : r.target_ownership_verified ? OWNERSHIP.verified : null;
  return (
    <div className="card" style={{ display: "flex", flexDirection: "column", gap: 10 }} data-testid="poc-result">
      <div className="row" style={{ flexWrap: "nowrap" }}>
        <strong style={{ minWidth: 0, overflowWrap: "anywhere" }}>{name}</strong>
        <span style={{ marginLeft: "auto" }} className="row">
          {!poc && <span className="muted" style={{ fontSize: 13 }}>{t("poc.exec.reported")}</span>}
          <PocPill status={poc ? poc.status : r.status} />
        </span>
        {poc && <TraceButton name={name} onClick={onTrace} />}
      </div>
      {/* The trace on hand is for another run of this step (or none). It is not opened from here. */}
      {step && !poc && <div className="row status-PARTIAL" style={{ fontSize: 14 }} data-testid="poc-result-unmatched">{t("tr.card.unmatched")} <button className="small" onClick={onReload}>{t("tr.ev.reload")}</button></div>}
      {poc && poc.reported_status && poc.reported_status !== poc.status && (
        <div className="status-PARTIAL" style={{ fontSize: 14 }}>{t("tr.result.differs", { reported: statusLabel(poc.reported_status), status: statusLabel(poc.status) })}</div>
      )}
      {poc?.tested && poc.recorded?.host_ref && <div style={{ fontSize: 14 }}>{t("tr.ranOn", { host: poc.recorded.host_ref })} <TargetTag target={poc.recorded.target} /></div>}
      <Stages stages={r.stages} />
      <div className="row" style={{ fontSize: 14, gap: 16 }}>
        {owner && <span className={owner.cls}>{t(owner.key)}</span>}
        {typeof r.exit_code === "number" && <span className="muted mono">{t("poc.exec.exit")}: {r.exit_code}</span>}
      </div>
      <WhyStopped poc={poc} reason={r.failure_reason} actionName={actionName} />
    </div>
  );
}

/* ---------- trace: what one step was aimed at, what its run recorded, and the evidence ---------- */

function EvidenceContent({ scenarioId, actionId, runId, item, shownReason, onStale }: {
  scenarioId: string; actionId: string; runId: string; item: TraceEvidenceItem; shownReason?: string; onStale: () => void;
}) {
  const load = useLoad(() => api.poc.traceEvidence(scenarioId, actionId, item.index, runId, item.sha256 ?? ""), [scenarioId, actionId, runId, item.index, item.sha256]);
  const d = load.data;
  // The answer must be for the run, position, kind and file the trace listed. Anything else is another run's file.
  const mine = !!d && d.run_id === runId && d.action_id === actionId && d.index === item.index && d.kind === item.kind && d.sha256 === item.sha256;
  const conflict = load.error?.status === 409;
  // 409 has two meanings: this file cannot be shown at all, or the selected run is no longer this one.
  const unavailable = conflict && /"code":\s*"unavailable"/.test(load.error?.detail ?? "");
  const stale = (conflict && !unavailable) || (!!d && !mine);
  useEffect(() => { if (stale) onStale(); }, [stale]); // eslint-disable-line react-hooks/exhaustive-deps
  if (load.loading) return <div className="muted">{t("tr.ev.loading")}</div>;
  if (unavailable) return <div className="status-FAIL" style={{ fontSize: 14 }}>{t("tr.ev.unreadable")}</div>;
  if (stale) return <div className="status-PARTIAL" style={{ fontSize: 14 }}>{t("tr.ev.otherRun")}</div>;
  if (load.error || !d) return <ApiNotice error={load.error} what={t("tr.ev.what")} onRetry={() => load.reload()} />;
  return (
    <>
      {d.content === "output_excerpt" && <div className="muted" style={{ fontSize: 13 }}>{t("tr.ev.excerpt")}</div>}
      <pre className="mono" data-testid="trace-evidence-text">{d.text || t("tr.ev.empty")}</pre>
      {d.truncated && <div className="muted" style={{ fontSize: 13 }}>{t("tr.ev.truncated")}</div>}
      {d.reason && d.reason !== shownReason && <div className="mono" style={{ fontSize: 13, overflowWrap: "anywhere" }}>{t("tr.ev.reason")}: {d.reason}</div>}
      {d.cleanup && <div className="mono muted" style={{ fontSize: 13, overflowWrap: "anywhere" }}>{t("tr.ev.cleanup")}: {d.cleanup}</div>}
    </>
  );
}

const serviceText = (s?: StepSnapshot["service"]) =>
  s ? <>{[s.name, s.version].filter(Boolean).join(" ")}{s.cve?.length ? <span className="mono muted"> {s.cve.join(", ")}</span> : null}</> : <span className="muted">{t("tr.service.none")}</span>;
const VERIFIED: Record<"effect" | "handover", MsgKey> = { effect: "tr.ev.verified.effect", handover: "tr.ev.verified.handover" };

function StepTraceBody({ scenarioId, step, actionName, onReload }: { scenarioId: string; step: StepTrace; actionName: Map<string, string>; onReload: () => void }) {
  const p = step.poc;
  const run = p?.state === "run" ? p : undefined;
  const rec = run?.recorded ?? undefined;
  const [stale, setStale] = useState(false);
  // One line instead of two only when the run's whole record says the same thing as today's plan:
  // host, product, version, who chose a substitute, and service.
  const same = !!rec && !run?.scenario_changed && rec.host_ref === step.planned.host_ref
    && sameTarget(rec.target, step.planned.target) && (rec.service?.id ?? null) === (step.planned.service?.id ?? null);
  // What the run was aimed at is "tested" only when the payload got there.
  const runLabel: MsgKey = run?.tested ? "tr.runTarget.tested" : run?.ownership === "verified" ? "tr.runTarget.owned" : "tr.runTarget.aimed";
  const name = (id: string) => actionName.get(id) ?? id;
  return (
    <>
      {/* Three kinds of fact, never one word: what the report claims, what is deployed, what was tested. */}
      <ThreeFacts facts={step.facts} />

      <TraceSection title={t("wt.h.why")} note={rec ? (run?.scenario_changed ? t("tr.quote.atRun") : undefined) : run ? t("tr.quote.currentOnly") : undefined}>
        <WhyStep why={step.why} name={name} />
        {/* Quotes of the run when it recorded them; else today's, and labelled as today's. Never today's quote under an old run. */}
        <div style={{ marginTop: 8 }}><TraceQuotes quotes={rec ? rec.quotes : step.planned.quotes} /></div>
      </TraceSection>

      <TraceSection title={t("wt.h.needs")}>
        {/* The list below states each precondition once; the line above it adds only what the list cannot say. */}
        {/* With no run, "Tested: not run" above is the state; only what stops the step is added here. */}
        <WaitingLine waiting={step.waiting} name={name} status={statusLabel} omit={IN_CHECKLIST} bare={!p} />
        <div style={{ marginTop: 6 }}><Preconditions items={step.preconditions} name={name} status={statusLabel} /></div>
      </TraceSection>

      <TraceSection title={t("tr.h.plan")}>
        <dl className="kv">
          <dt>{t("tr.host")}</dt>
          <dd>{step.host ? <>{step.host.role || step.host.id}{step.host.role && step.host.role !== step.host.id ? <span className="muted mono"> {step.host.id}</span> : null}</> : <span className="muted">{t("tr.host.none")}</span>}</dd>
          <dt>{t("tr.service")}</dt><dd>{serviceText(step.planned.service)}</dd>
          <dt>{t("tr.planTarget")}</dt>
          <dd data-testid="trace-plan-target">{step.planned.host_ref ? <><span className="mono">{step.planned.host_ref}</span> <TargetLine target={step.planned.target} /></> : <span className="muted">{t("tr.target.unknown.text")}</span>}</dd>
          <dt>{t("tr.method")}</dt>
          <dd>{step.strategy ? t(STRATEGY[step.strategy]) : "—"}{step.technique ? <span className="mono muted"> {step.technique}</span> : null}
            {step.not_executable_reason && <div className="muted" style={{ fontSize: 14 }}>{step.not_executable_reason}</div>}</dd>
        </dl>
        {/* The plan's own limit and chooser, unless the run below says exactly the same. */}
        {!same && <SubstituteLimit target={step.planned.target} />}
      </TraceSection>

      {/* No run: "Tested: not run" above already says so, and there is nothing else to show. */}
      {p && <TraceSection title={t("tr.h.run")}>
        {!run ? <div className="status-PARTIAL" data-testid="trace-run-target">{t(p.state === "ambiguous" ? "tr.run.ambiguous" : "tr.run.unverifiable")}</div>
          : (
            <div style={{ display: "flex", flexDirection: "column", gap: 6 }}>
              {run.scenario_changed && <div className="status-PARTIAL">{t("tr.run.changed")}</div>}
              <dl className="kv">
                <dt>{t(runLabel)}</dt>
                <dd data-testid="trace-run-target">{!rec ? <span className="muted">{t("tr.run.noRecord")}</span>
                  : same ? t("tr.run.sameAsPlan")
                  : rec.host_ref ? <><span className="mono">{rec.host_ref}</span> <TargetLine target={rec.target} /></> : <span className="muted">{t("tr.target.unknown.text")}</span>}</dd>
                {rec && !same && <><dt>{t("tr.service")}</dt><dd>{serviceText(rec.service)}</dd></>}
                {run.poc_source && <><dt>{t("tr.pocSource")}</dt><dd className="mono" style={{ fontSize: 13 }}>{run.poc_source}</dd></>}
              </dl>
              <SubstituteLimit target={rec ? rec.target : undefined} />
              <div>{run.tested ? t("tr.result.delivered") : t("tr.result.notDelivered")}</div>
              {/* The six stages, readable here too: the result card is on screen only right after a run. */}
              <details><summary className="muted" style={{ cursor: "pointer", fontSize: 13 }}>{t("poc.exec.stages")}</summary><div style={{ marginTop: 6 }}><Stages stages={run.stages} /></div></details>
              {run.reported_status && run.reported_status !== run.status && (
                <div className="status-PARTIAL">{t("tr.result.differs", { reported: statusLabel(run.reported_status), status: statusLabel(run.status) })}</div>
              )}
              <WhyStopped poc={run} reason={run.failure_reason} actionName={actionName} />
              {run.started_at && <div className="muted" style={{ fontSize: 13 }}>{fmtTime(run.started_at)} – {fmtTime(run.ended_at)}</div>}
            </div>
          )}
      </TraceSection>}

      {run && (run.evidence?.length ?? 0) > 0 && (
        <TraceSection title={t("tr.h.evidence")}>
          {/* One reload for the dialog, however many files are affected. */}
          {stale && <Notice kind="warn" action={<button className="small" onClick={onReload}>{t("tr.ev.reload")}</button>}>{t("tr.ev.stale")}</Notice>}
          <div style={{ display: "flex", flexDirection: "column", gap: 10 }}>
            {run.evidence!.map((e) => (
              <div key={e.index} style={{ display: "flex", flexDirection: "column", gap: 4 }}>
                <div className="row" style={{ gap: 6 }}>
                  <span className="tag">{t(EVIDENCE_KIND[e.kind] ?? "poc.ev.log")}</span>
                  {e.verified && <span className="status-PASS" style={{ fontSize: 13 }} data-testid="trace-evidence-verified">{t(VERIFIED[e.verified])}</span>}
                </div>
                {e.readable && run.run_id
                  ? <EvidenceContent scenarioId={scenarioId} actionId={step.action_id} runId={run.run_id} item={e} shownReason={run.failure_reason} onStale={() => setStale(true)} />
                  : <div className="status-FAIL" style={{ fontSize: 14 }}>{t("tr.ev.unreadable")}</div>}
              </div>
            ))}
          </div>
        </TraceSection>
      )}
    </>
  );
}

/* ---------- 3. Attack chain validation ---------- */

/** The chain result, one row per step, in the scenario's own order. Verdicts, hosts, hand-overs and traces all come
 *  from ONE read: the trace, which carries the chain verdict of its own job. No line is drawn between rows; a row
 *  names the steps it needs. */
/** True only when the chain answer and the trace are the same verdict in every part: whole-chain result, order,
 *  each hand-over and each step. Two batches can agree step by step and still differ in a hand-over. */
function sameChain(chain: ChainValidation, trace: ScenarioTrace): boolean {
  const steps = new Map(trace.steps.map((x) => [x.action_id, x.status]));
  const key = (c: Pick<ChainValidation, "passes" | "objective_reached" | "order_ok" | "transfers">) =>
    JSON.stringify([c.passes, c.objective_reached, c.order_ok, (c.transfers ?? []).map((x) => [x.from_action, x.to_action, x.carried, x.verified, x.evidence_ref ?? null])]);
  return key(chain) === key(trace.chain) && chain.per_action.length === steps.size && chain.per_action.every((p) => steps.get(p.action_id) === p.status);
}

/** Why the chain did not pass: every rule of the chain decision that does not hold, as that decision recorded it. */
function ChainReasons({ why, name }: { why: ChainWhy; name: (id: string) => string }) {
  const pair = (p: { from_action: string; to_action: string }) => `${name(p.from_action)} → ${name(p.to_action)}`;
  const pairs = (list: { from_action: string; to_action: string }[]) => joinList(list.map(pair));
  const steps = (list: string[]) => joinList(list.map(name));
  const lines: string[] = [];
  if (why.no_steps) lines.push(t("wt.c.noSteps"));
  if (why.duplicate_step_ids) lines.push(t("wt.c.duplicate"));
  if (why.steps_not_passed.length) lines.push(t("wt.c.steps", { steps: steps(why.steps_not_passed) }));
  if (why.dependencies === 0 && !why.no_steps) lines.push(t("wt.c.noDeps"));
  if (why.unknown_step_dependencies.length) lines.push(t("wt.c.unknownStep", { pairs: pairs(why.unknown_step_dependencies) }));
  if (why.uncited_dependencies.length) lines.push(t("wt.c.uncited", { pairs: pairs(why.uncited_dependencies) }));
  if (why.cyclic_steps.length) lines.push(t("wt.c.cycle", { steps: steps(why.cyclic_steps) }));
  if (why.disconnected_steps.length) lines.push(t("wt.c.disconnected", { steps: steps(why.disconnected_steps) }));
  if (why.undeclared_predecessors.length) lines.push(t("wt.c.undeclared", { pairs: pairs(why.undeclared_predecessors) }));
  if (why.out_of_order.length) lines.push(t("wt.c.order", { pairs: pairs(why.out_of_order) }));
  if (why.no_state_declared.length) lines.push(t("wt.c.noState", { pairs: pairs(why.no_state_declared) }));
  if (why.handovers_unverified.length) lines.push(t("wt.c.unverified", {
    pairs: joinList(why.handovers_unverified.map((h) => `${pair(h)} (${h.carried && h.carried in CARRIED ? t(CARRIED[h.carried as keyof typeof CARRIED]) : h.carried ?? "—"})`)) }));
  // A chain that did not pass always gets a reason. If the record has none, say that; never show nothing.
  if (!lines.length || !why.complete) lines.push(t("wt.c.unrecorded"));
  return (
    <div data-testid="chain-reasons">
      <Notice kind="warn" title={t("wt.c.title")}><ul className="wt-reasons">{lines.map((x, i) => <li key={i}>{x}</li>)}</ul></Notice>
    </div>
  );
}

function ChainRows({ ir, chain, actionName, steps, onTrace }: {
  ir: ScenarioIR; chain: ScenarioTrace["chain"]; actionName: Map<string, string>;
  steps: Map<string, StepTrace>; onTrace: (id: string) => void;
}) {
  return (
    <div style={{ display: "flex", flexDirection: "column", gap: 8 }}>
      {!(chain.passes && chain.objective_reached) && <ChainReasons why={chain.why} name={(id) => actionName.get(id) ?? id} />}
      <h3 style={{ margin: 0 }}>{t("poc.chain.perAction")}</h3>
      {ir.actions.map((a) => {
        const step = steps.get(a.id);
        if (!step) return null;
        const run = step.poc?.state === "run" ? step.poc : undefined;
        // The host of the run when the payload got there; else the planned host, said to be the plan.
        const tested = run?.tested && run.recorded?.host_ref ? run.recorded : undefined;
        return (
          <div key={a.id} className="card" style={{ display: "flex", alignItems: "center", gap: 12, padding: "10px 14px" }} data-testid="chain-row">
            <div style={{ flex: 1, minWidth: 0 }}>
              <div style={{ fontWeight: 600, overflowWrap: "anywhere" }}>{a.name}</div>
              <div className="muted" style={{ fontSize: 14 }}>
                {a.attack_technique || a.technique_id || "—"}
                {tested ? <> · {t("tr.ranOn", { host: tested.host_ref })} <TargetTag target={tested.target} /></>
                  : step.planned.host_ref ? <> · {t("tr.plannedOn", { host: step.planned.host_ref })} <TargetTag target={step.planned.target} /></> : null}
              </div>
              <div style={{ fontSize: 14 }}><WaitingLine waiting={step.waiting} name={(id) => actionName.get(id) ?? id} status={statusLabel} omit={HANDOVERS} /></div>
            </div>
            <PocPill status={step.status} />
            <TraceButton name={a.name} onClick={() => onTrace(a.id)} />
          </div>
        );
      })}

      <h3 style={{ margin: "8px 0 0" }}>{t("poc.chain.transfers")}</h3>
      {chain.transfers?.length ? (
        <div style={{ overflowX: "auto" }}>
          <table className="tbl tbl-stack">
            <thead><tr>
              <th>{t("poc.chain.from")}</th><th>{t("poc.chain.to")}</th>
              <th>{t("poc.chain.carried")}</th><th>{t("poc.chain.verified")}</th>
            </tr></thead>
            <tbody>
              {chain.transfers.map((tr, i) => (
                <tr key={i}>
                  <td data-label={t("poc.chain.from")}>{actionName.get(tr.from_action) ?? tr.from_action}</td>
                  <td data-label={t("poc.chain.to")}>{actionName.get(tr.to_action) ?? tr.to_action}</td>
                  <td data-label={t("poc.chain.carried")}><span className="tag">{t(CARRIED[tr.carried] ?? "poc.carried.artifact")}</span></td>
                  <td data-label={t("poc.chain.verified")}>
                    <span className={tr.verified ? "status-PASS" : "status-FAIL"}>
                      <Bool v={tr.verified} /> {tr.verified ? t("poc.chain.verified") : t("poc.chain.unverified")}
                    </span>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      ) : <div className="muted" style={{ fontSize: 14 }}>{t("poc.chain.noTransfers")}</div>}
    </div>
  );
}

/* ---------- 4. Fidelity report (five separate metrics) ---------- */

function FidelityMetric({ label, hint, n, total }: { label: string; hint: string; n?: number; total?: number }) {
  const has = typeof n === "number" && typeof total === "number";
  return (
    <div className="metric">
      <div className="k">{label}</div>
      <div className={`v ${has ? "" : "na"}`}>{has ? t("poc.fid.of", { n, total }) : "—"}</div>
      <div className="muted" style={{ fontSize: 13, marginTop: 4 }}>{hint}</div>
    </div>
  );
}

/* ---------- 5. Environment export ---------- */

function ExportManifestView({ manifest, bundlePath }: { manifest: ExportManifest; bundlePath?: string }) {
  return (
    <div style={{ display: "flex", flexDirection: "column", gap: 12 }}>
      <h3 style={{ margin: 0 }}>{t("poc.export.manifest")}</h3>
      <div className="row" style={{ gap: 16, fontSize: 14 }}>
        <span className={manifest.rebuildable ? "status-PASS" : "status-FAIL"}>
          <Bool v={manifest.rebuildable} /> {manifest.rebuildable ? t("poc.export.rebuildable") : t("poc.export.notRebuildable")}
        </span>
        <span className="status-PASS"><Bool v={manifest.contains_secrets === false} /> {t("poc.export.secrets")}</span>
        {manifest.scenario_version !== undefined && <span className="muted">{t("poc.export.version")}: {String(manifest.scenario_version)}</span>}
        {manifest.created_at && <span className="muted">{t("poc.export.createdAt")}: {fmtTime(manifest.created_at)}</span>}
      </div>

      {bundlePath && <div className="mono muted" style={{ fontSize: 14, overflowWrap: "anywhere" }}>{t("poc.export.bundlePath")}: {bundlePath}</div>}

      {manifest.missing_for_rebuild?.length ? (
        <Notice kind="warn" title={t("poc.export.missing")}>
          <ul style={{ margin: "4px 0 0", paddingLeft: 18 }}>{manifest.missing_for_rebuild.map((m, i) => <li key={i} className="mono" style={{ fontSize: 14 }}>{m}</li>)}</ul>
        </Notice>
      ) : null}

      {manifest.files?.length ? (
        <div style={{ overflowX: "auto" }}>
          <h3 style={{ margin: "4px 0 8px" }}>{t("poc.export.files")}</h3>
          <table className="tbl tbl-stack">
            <thead><tr><th>{t("poc.col.path")}</th><th>{t("poc.col.sha")}</th><th>{t("poc.col.by")}</th></tr></thead>
            <tbody>
              {manifest.files.map((f, i) => (
                <tr key={i}>
                  <td className="mono" style={{ fontSize: 14, overflowWrap: "anywhere" }} data-label={t("poc.col.path")}>{f.path}</td>
                  <td className="mono muted" style={{ fontSize: 14 }} data-label={t("poc.col.sha")}>{f.sha256 ? `${f.sha256.slice(0, 16)}…` : "—"}</td>
                  <td className="muted" data-label={t("poc.col.by")}>{f.generated_by || "—"}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      ) : null}
    </div>
  );
}

/* ---------- page body ---------- */

// The execute LIFECYCLE is tracked on the IR object (the only handle shared by the execute/chain/report callbacks),
// with two non-enumerable counters so they are never serialized back to the backend:
//   __execStarted — bumped only when an execute begins (a chain/report snapshot read never bumps it);
//   __execDone    — set to __execStarted once that execute settles (success or failure).
// A chain/report snapshot read is kept ONLY if no newer execute has started since it began AND no execute is in
// flight (__execDone === __execStarted). This keeps a snapshot read from invalidating an in-flight execute's
// completion, and keeps an in-flight execute from being overwritten by a stale snapshot. R5-02.
function Body({ ir }: { ir: ScenarioIR & { __execStarted?: number; __execDone?: number } }) {
  const actionName = useMemo(() => new Map(ir.actions.map((a) => [a.id, a.name])), [ir.actions]);

  const [plan, setPlan] = useState<ValidationPlan | null>(null);
  const [candidates, setCandidates] = useState<PocCandidate[] | null>(null);
  const [results, setResults] = useState<ExecutionResult[] | null>(null);
  const [chainResp, setChain] = useState<ChainValidation | null>(null);
  const [report, setReport] = useState<any | null>(null);
  const [trace, setTrace] = useState<ScenarioTrace | null>(null);
  const [traceOpen, setTraceOpen] = useState<string | null>(null);
  const [bundle, setBundle] = useState<{ bundle_path: string; manifest: ExportManifest } | null>(null);

  const [selected, setSelected] = useState<Set<string>>(new Set());
  const [stopped, setStopped] = useState(false);
  const [cancelling, setCancelling] = useState(false);
  // Shape of GET /execute/status (loose; the backend owns it). per_action is any[] so the liveResults map below
  // stays plain JS the review harness can extract and run, without TS annotations inside the expression.
  const [live, setLive] = useState<{ job_state?: string; state?: string; per_action?: any[]; results?: ExecutionResult[]; logs_tail?: string } | null>(null);
  const [format, setFormat] = useState("full");
  const [dlUnavail, setDlUnavail] = useState(false);
  const abortRef = useRef<AbortController | null>(null);

  // The trace is a read of the same job the report reads, so it follows the same rule: a read that began before or
  // during an execute is dropped, never shown over that execute's result.
  const traceAct = useAction(async () => {
    const gs = ir.__execStarted || 0, gd = ir.__execDone || 0;
    const d = await api.poc.trace(ir.id);
    if (gs === gd && (ir.__execStarted || 0) === gs && (ir.__execDone || 0) === gd) setTrace(d);
    return d;
  });
  const steps = useMemo(() => new Map((trace?.steps ?? []).map((x) => [x.action_id, x])), [trace]);
  const openStep = traceOpen ? steps.get(traceOpen) : undefined;
  // The chain answer is used only while it is the same verdict, in every part, as the trace on hand. If another
  // batch ran in between (here or in another tab), the page claims nothing about the chain until it is read again.
  const chain = chainResp && trace && sameChain(chainResp, trace) ? chainResp : null;
  const shownChain = chain && trace ? trace.chain : null;
  const planAct = useAction(async () => { const d = await api.poc.plan(ir.id); setPlan(d); void traceAct.run(); return d; });
  const discoverAct = useAction(async () => { const d = await api.poc.discover(ir.id); setCandidates(d.items ?? []); return d; });
  // A snapshot read is applied only if the execute lifecycle is byte-for-byte unchanged between when it STARTED and
  // when it returned, AND no execute was in flight when it started (gs === gd). This rejects a read that began
  // during an in-flight execute even when it returns after that execute has completed — such a read saw the prior
  // batch and must never overwrite the completed execute's results. R5-02 + R6-02.
  const reportAct = useAction(async () => {
    const gs = ir.__execStarted || 0, gd = ir.__execDone || 0;
    const d = await api.poc.report(ir.id);
    if (gs === gd && (ir.__execStarted || 0) === gs && (ir.__execDone || 0) === gd) setReport(d);
    return d;
  });
  const chainAct = useAction(async () => {
    const gs = ir.__execStarted || 0, gd = ir.__execDone || 0;
    const d = await api.poc.chain(ir.id);
    // A snapshot read never cancels an in-flight execute, and a stale read never overwrites it. The report refresh
    // still fires (its own stamp decides whether to apply) so the request ordering the backend sees is unchanged.
    if (gs === gd && (ir.__execStarted || 0) === gs && (ir.__execDone || 0) === gd) setChain(d);
    void reportAct.run();
    void traceAct.run();
    return d;
  });
  const execAct = useAction(async () => {
    const ctrl = new AbortController();
    abortRef.current = ctrl;
    setStopped(false);
    setCancelling(false);
    setLive(null);
    // Begin a new execute batch. Only an execute bumps __execStarted; chain/report reads never do, so a snapshot
    // read can never invalidate this run's completion. Invalidate raw results, chain and report BEFORE the request
    // so a pending or rejected/aborted rerun cannot leave a stale PASS badge or a wrong unverified count. R4-02 / R5-02.
    const g = (ir.__execStarted || 0) + 1;
    Object.defineProperty(ir, "__execStarted", { value: g, writable: true, enumerable: false, configurable: true });
    setResults(null);
    setChain(null);
    setReport(null);
    setTrace(null);
    setTraceOpen(null);
    try {
      const d = await api.poc.execute(ir.id, Array.from(selected), ctrl.signal);
      // This execute's results (including a BLOCKED with its reason) are always stored unless a NEWER execute has
      // since started. A concurrent chain/report read never blocks this. Mark the run settled first so the report
      // refresh it triggers is allowed to apply. R5-02.
      if (ir.__execStarted === g) {
        Object.defineProperty(ir, "__execDone", { value: g, writable: true, enumerable: false, configurable: true });
        setResults(d);
        void reportAct.run();
        void traceAct.run();
      }
      return d;
    } catch (e) {
      if (ir.__execStarted === g) Object.defineProperty(ir, "__execDone", { value: g, writable: true, enumerable: false, configurable: true });
      throw e;
    }
  });
  const exportAct = useAction(async () => { const d = await api.poc.export(ir.id, format); setBundle(d); setDlUnavail(false); return d; });
  const downloadAct = useAction(async () => {
    const res = await api.poc.exportDownload(ir.id);
    if (!res) { setDlUnavail(true); return; }
    const blob = new Blob([res.data], { type: res.contentType || "application/zip" });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url; a.download = `${ir.id}-range-bundle.zip`;
    document.body.appendChild(a); a.click(); a.remove();
    URL.revokeObjectURL(url);
  });

  // Default selection: every runnable (poc_exec) action, once a plan is loaded.
  const runnable = useMemo(() => (plan?.items ?? []).filter((it) => it.strategy === "poc_exec"), [plan]);
  useEffect(() => { setSelected(new Set(runnable.map((it) => it.action_id))); }, [runnable]);
  const toggle = (id: string) => setSelected((s) => { const n = new Set(s); n.has(id) ? n.delete(id) : n.add(id); return n; });

  // Live status: while a run is in flight, poll the backend job state for per-action stages. Stop polling if the
  // route is absent, to avoid hammering it (same guard the deploy page uses).
  useEffect(() => {
    if (!execAct.busy) return;
    let gone = false;
    const tick = async () => {
      try {
        const s = await api.poc.executeStatus(ir.id);
        if (!gone) setLive(s);
      } catch (e) {
        if (e instanceof ApiError && e.kind === "unimplemented") gone = true;
      }
    };
    void tick();
    const h = setInterval(() => { if (!gone && !document.hidden) void tick(); }, 1500);
    return () => { gone = true; clearInterval(h); };
  }, [execAct.busy, ir.id]);

  // Stop asks the backend to cancel the run, then keeps polling the job status until a TERMINAL state before it
  // announces "stopped". If cancel is rejected or errors, or no terminal state is ever confirmed, it never claims a
  // clean stop — it clears the cancelling flag and lets the honest failure notice surface (owner rule: no faked state).
  const stop = async () => {
    setCancelling(true);
    let accepted = false;
    try {
      const r = await api.poc.executeCancel(ir.id);
      accepted = !!(r && r.cancelled);
    } catch {
      accepted = false;
    }
    // Stop the client wait regardless (the POST may hang); the run itself is ended by the backend cancel.
    abortRef.current?.abort();
    if (!accepted) { setCancelling(false); return; }
    const TERMINAL = ["cancelled", "canceled", "stopped", "terminated", "done", "complete", "completed", "failed", "error", "timeout"];
    // Confirm "stopped" only when the SPECIFIC job(s) this cancel targeted reach a terminal state — identified by
    // the cancel_requested flag the runner sets on them — not when a newer job finishes. Those jobs are done when
    // they are terminal in jobs[] and no longer appear in active_jobs. If the backend exposes no per-job identity
    // (older/compat shape), fall back to the scenario-summary job_state (running while ANY job is active). R4-03.
    let cancelledIds = [];
    if (typeof api.poc.executeStatus === "function") {
      for (let i = 0; i < 40; i++) {
        let s;
        try { s = await api.poc.executeStatus(ir.id); } catch { break; }
        const jobs = (s && s.jobs) || [];
        if (cancelledIds.length === 0) {
          for (const j of jobs) { if (j && j.cancel_requested) { const id = j.job_id || j.id; if (id != null) cancelledIds.push(id); } }
        }
        let done = false;
        if (cancelledIds.length > 0) {
          const active = (s && s.active_jobs) || [];
          done = true;
          for (const id of cancelledIds) {
            let stillActive = false;
            for (const a of active) { if (a && (a.job_id || a.id) === id) { stillActive = true; break; } }
            let terminal = false;
            for (const j of jobs) { if (j && (j.job_id || j.id) === id) { const st = j.state; terminal = typeof st === "string" && TERMINAL.includes(st.toLowerCase()); break; } }
            if (stillActive || !terminal) { done = false; break; }
          }
        } else {
          const st = s && (s.job_state || s.selected_job_state || s.state);
          done = typeof st === "string" && TERMINAL.includes(st.toLowerCase());
        }
        if (done) { setStopped(true); break; }
        await new Promise((res) => setTimeout(res, 1000));
      }
    }
    setCancelling(false);
  };
  // Five SEPARATE fidelity metrics — never merged into one success rate (owner §8 / §11). Derived from the real
  // data the GUI holds; a structured /report payload (report.fidelity) is preferred for scenario fidelity when present.
  const fid = useMemo(() => {
    const items = plan?.items ?? [];
    const planTotal = items.length;
    const deployReady = items.filter((it) => it.strategy !== "not_executable").length;

    const res = results ?? [];
    const vulnPassed = res.filter((r) => r.status === "PASS").length;

    // End-to-end chain is ONE whole-chain verdict, not a per-action PASS ratio: independent per-action passes
    // never make the chain pass. Read chain.passes/objective_reached (review #13) so a failed chain is 0/1, not 2/2.
    const chainReached = !!chain && chain.passes === true && chain.objective_reached === true;
    const chainActions = chain?.per_action ?? [];

    const f = report?.fidelity;

    // One verification rule shared by the scenario-fidelity and unverified metrics. An action is "verified" only by
    // CURRENT valid verification, decided by the chain roll-up first (its per-action verdict is the most current
    // signal): an action the chain covers is verified ONLY if that entry is PASS, so a current BLOCKED/FAIL/PARTIAL
    // overrides a stale report that still lists the action as reproduced. Only when the chain does not cover an
    // action does the fidelity report decide. A raw runner status=='PASS' never counts on its own (it can be
    // invalidated by a later IR change / redeploy / altered artifact), so not-yet-executed, skipped, not_executable,
    // BLOCKED and invalidated actions all stay counted as unverified (owner rule: no manufactured pass).
    // review2 R2-08 + review3 R3-02 + review4 R4-02.
    const reproducedIds = new Set(Array.isArray(f?.reproduced) ? f.reproduced : []);
    const chainStatus = new Map();
    (chain?.per_action ?? []).forEach((p) => chainStatus.set(p.action_id, p.status));
    const universe = planTotal ? items.map((it) => it.action_id) : res.map((r) => r.action_id);
    const verifiedCount = universe.filter((id) => (chainStatus.has(id) ? chainStatus.get(id) === "PASS" : reproducedIds.has(id))).length;
    const unverifiedCount = universe.length - verifiedCount;

    return {
      any: planTotal > 0 || res.length > 0 || chainActions.length > 0,
      deploy: planTotal ? { n: deployReady, total: planTotal } : undefined,
      vuln: res.length ? { n: vulnPassed, total: res.length } : undefined,
      chain: chain ? { n: chainReached ? 1 : 0, total: 1 } : undefined,
      scenario: universe.length ? { n: verifiedCount, total: universe.length } : undefined,
      unverified: universe.length ? { n: unverifiedCount, total: universe.length } : undefined,
    };
  }, [plan, results, chain, report]);

  const runnableIds = runnable.map((it) => it.action_id);
  const liveSteps: { action_id: string; stages?: Partial<ExecutionResult["stages"]> }[] =
    live && Array.isArray(live.per_action) ? live.per_action.filter((p) => p && typeof p.action_id === "string") : [];

  return (
    <div className="page">
      <PageHead title={t("poc.title")} desc={t("poc.desc")} />

      {/* 1. PoC discovery */}
      <Section n="1" title={t("poc.s.discovery")} desc={t("poc.s.discovery.desc")}>
        <div className="row">
          <button className={plan ? "" : "primary"} disabled={planAct.busy} onClick={() => planAct.run()}>
            {plan ? t("poc.plan.rebuild") : t("poc.plan.build")}
          </button>
          <button disabled={discoverAct.busy || !plan} onClick={() => discoverAct.run()}>
            {candidates ? t("poc.discover.rerun") : t("poc.discover.run")}
          </button>
          {plan && <span className="muted" style={{ fontSize: 14 }}>{t("poc.plan.at", { time: fmtTime(plan.generated_at) })}</span>}
        </div>
        {planAct.busy && <div className="card"><Busy label={t("poc.what.plan")} elapsed={planAct.elapsed} /></div>}
        <ApiNotice error={planAct.error} what={t("poc.what.plan")} onRetry={() => planAct.run()} />
        <ApiNotice error={discoverAct.error} what={t("poc.what.discover")} onRetry={() => discoverAct.run()} />
        <ApiNotice error={traceAct.error} what={t("tr.what")} onRetry={() => traceAct.run()} retryDisabled={execAct.busy} />
        {plan ? <PlanTable plan={plan} actionName={actionName} steps={steps} onTrace={setTraceOpen} selected={selected} onToggle={toggle} onAll={(on) => setSelected(new Set(on ? runnableIds : []))} />
          : !planAct.busy && <Empty>{t("poc.plan.none")}</Empty>}
        {candidates && (
          candidates.length
            ? <><div className="muted" style={{ fontSize: 14 }}>{t("poc.discover.count", { n: candidates.length })}</div><CandidateTable items={candidates} actionName={actionName} /></>
            : <Empty>{t("poc.discover.none")}</Empty>
        )}
      </Section>

      {/* 2–4 need a plan; without one the first section already says what to do next. */}
      {plan && (
        <>
          <Section n="2" title={t("poc.s.exec")} desc={t("poc.s.exec.desc")}>
            {runnable.length === 0 ? <div className="muted" style={{ fontSize: 14 }}>{t("poc.exec.noneRunnable")}</div> : (
              <div className="row">
                <button className="primary" disabled={execAct.busy || selected.size === 0}
                  onClick={() => { if (window.confirm(t("poc.exec.confirm"))) void execAct.run(); }}>
                  {results ? t("poc.exec.rerun") : t("poc.exec.run")}
                </button>
                {execAct.busy && <button className="danger" disabled={cancelling} onClick={() => void stop()}>{cancelling ? t("poc.exec.cancelling") : t("poc.exec.stop")}</button>}
                <span className="muted" style={{ fontSize: 14 }}>{t("poc.exec.selected", { n: selected.size })}</span>
              </div>
            )}
            {execAct.busy && (
              <div className="card">
                <Busy label={cancelling ? t("poc.exec.cancelling") : t("poc.exec.busy")} elapsed={execAct.elapsed} />
                {liveSteps.length > 0 && (
                  <div style={{ display: "flex", flexDirection: "column", gap: 10, marginTop: 10 }}>
                    {liveSteps.map((p) => <LiveCard key={p.action_id} name={actionName.get(p.action_id) ?? p.action_id} stages={p.stages} />)}
                  </div>
                )}
              </div>
            )}
            {cancelling && !execAct.busy && <Notice kind="info">{t("poc.exec.cancelling")}</Notice>}
            {stopped && <Notice kind="warn">{t("poc.exec.stopped")}</Notice>}
            {!stopped && !cancelling && <ApiNotice error={execAct.error} what={t("poc.what.execute")} />}
            {results && (
              results.length ? (
                <div style={{ display: "flex", flexDirection: "column", gap: 10 }}>
                  {results.map((r) => <ResultCard key={r.action_id} r={r} name={actionName.get(r.action_id) ?? r.action_id} step={steps.get(r.action_id)} onTrace={() => setTraceOpen(r.action_id)} onReload={() => void traceAct.run()} actionName={actionName} />)}
                </div>
              ) : <Empty>{t("poc.exec.none")}</Empty>
            )}
          </Section>

          <Section n="3" title={t("poc.s.chain")} desc={t("poc.s.chain.desc")}>
            <div className="row">
              {/* A chain snapshot read mid-execute is incompatible: block it while an execute is in flight. R5-02. */}
              <button className={chainResp ? "" : "primary"} disabled={chainAct.busy || execAct.busy} title={execAct.busy ? t("poc.exec.busy") : undefined} onClick={() => chainAct.run()}>
                {chainResp ? t("poc.chain.rerun") : t("poc.chain.run")}
              </button>
              {/* The verdict shown is the trace's own (the same read as the rows), and only when the chain answer
                  agrees with it in every part. Otherwise nothing is claimed about "this batch". */}
              {shownChain && (
                <>
                  {/* order_ok is false for several reasons (no dependency, no quote, a missing run). Only a true value is a statement
                      about order; when it is false the reasons below say which rule does not hold. */}
                  {shownChain.order_ok && <span className="row" style={{ gap: 6, fontSize: 14 }}><Bool v /> {t("poc.chain.order")}</span>}
                  <span className="row" style={{ marginLeft: "auto", gap: 6 }} data-testid="chain-verdict"><span className="muted" style={{ fontSize: 14 }}>{t("poc.chain.passes")}</span>
                    {shownChain.passes && shownChain.objective_reached ? <PocPill status="PASS" /> : <span className="pill" style={{ color: "var(--partial)" }}>{t("poc.chain.notPassed")}</span>}</span>
                </>
              )}
            </div>
            {chainAct.busy && <div className="card"><Busy label={t("poc.what.chain")} elapsed={chainAct.elapsed} /></div>}
            <ApiNotice error={chainAct.error} what={t("poc.what.chain")} onRetry={() => chainAct.run()} retryDisabled={execAct.busy} />
            {chainResp && !chain && !chainAct.busy && !traceAct.busy && (
              <Notice kind="warn" action={<button className="small" onClick={() => chainAct.run()}>{t("tr.ev.reload")}</button>}><span data-testid="chain-mismatch">{t("tr.chain.mismatch")}</span></Notice>
            )}
            {shownChain && <ChainRows ir={ir} chain={shownChain} actionName={actionName} steps={steps} onTrace={setTraceOpen} />}
          </Section>

          <Section n="4" title={t("poc.s.fidelity")}>
            <ApiNotice error={reportAct.error} what={t("poc.what.report")} onRetry={() => reportAct.run()} retryDisabled={execAct.busy} />
            <div style={{ display: "grid", gap: 12, gridTemplateColumns: "repeat(auto-fit, minmax(170px, 1fr))" }}>
              <FidelityMetric label={t("poc.fid.deploy")} hint={t("poc.fid.deploy.hint")} n={fid.deploy?.n} total={fid.deploy?.total} />
              <FidelityMetric label={t("poc.fid.vuln")} hint={t("poc.fid.vuln.hint")} n={fid.vuln?.n} total={fid.vuln?.total} />
              <FidelityMetric label={t("poc.fid.chain")} hint={t("poc.fid.chain.hint")} n={fid.chain?.n} total={fid.chain?.total} />
              <FidelityMetric label={t("poc.fid.scenario")} hint={t("poc.fid.scenario.hint")} n={fid.scenario?.n} total={fid.scenario?.total} />
              <FidelityMetric label={t("poc.fid.unverified")} hint={t("poc.fid.unverified.hint")} n={fid.unverified?.n} total={fid.unverified?.total} />
            </div>
          </Section>
        </>
      )}

      {/* 5. Environment export */}
      <Section n="5" title={t("poc.s.export")} desc={t("poc.s.export.desc")}>
        <div className="row">
          <label className="row" style={{ gap: 8, fontSize: 14 }}>
            <span>{t("poc.export.format")}</span>
            <span className="select">
              <select value={format} onChange={(e) => setFormat(e.target.value)}>
                <option value="full">{t("poc.fmt.full")}</option>
                <option value="iac">{t("poc.fmt.iac")}</option>
                <option value="evidence">{t("poc.fmt.evidence")}</option>
              </select>
            </span>
          </label>
          <button className={bundle ? "" : "primary"} disabled={exportAct.busy} onClick={() => exportAct.run()}>
            {bundle ? t("poc.export.rerun") : t("poc.export.run")}
          </button>
          {bundle && <button disabled={downloadAct.busy} onClick={() => downloadAct.run()}>{t("poc.export.download")}</button>}
        </div>
        <div className="muted" style={{ fontSize: 14 }}>{t("poc.export.formatHint")}</div>
        {exportAct.busy && <div className="card"><Busy label={t("poc.what.export")} elapsed={exportAct.elapsed} /></div>}
        <ApiNotice error={exportAct.error} what={t("poc.what.export")} onRetry={() => exportAct.run()} />
        <ApiNotice error={downloadAct.error} what={t("poc.what.download")} />
        {dlUnavail && <Notice kind="info">{t("poc.export.downloadUnavail")}</Notice>}
        {bundle && <ExportManifestView manifest={bundle.manifest} bundlePath={bundle.bundle_path} />}
      </Section>

      {openStep && (
        <TraceDialog key={`${openStep.action_id}-${openStep.poc?.run_id ?? "none"}`} title={openStep.name} onClose={() => setTraceOpen(null)}
          status={<PocPill status={openStep.status} />}>
          <StepTraceBody scenarioId={ir.id} step={openStep} actionName={actionName} onReload={() => void traceAct.run()} />
        </TraceDialog>
      )}

      <NextStep prev={{ to: "/report", label: t("stage.report") }} />
    </div>
  );
}

export function PocPage() {
  const { ir } = useScenario();
  return <ScenarioGate title={t("poc.title")}>{ir && <Body key={ir.id} ir={ir} />}</ScenarioGate>;
}
