// Step provenance and waiting, in words: where a step stands, what stops it, which preconditions hold, and the
// three kinds of fact that must never be read as one (claimed from the report, deployed, tested).
// It renders keys the backend recorded. Nothing here works out a status.
import { useEffect, useState, type ReactNode } from "react";
import type { FlowRecord, PocCheckStatus, StepTrace, TraceBlocker, TracePrecondition } from "@contracts";
import { joinList, t, type MsgKey } from "../i18n";
import { TONE_COLOR, type Tone } from "../lib/palette";

const STATE: Record<StepTrace["waiting"]["state"], { key: MsgKey; tone: Tone }> = {
  done: { key: "wt.done", tone: "ok" }, waiting: { key: "wt.waiting", tone: "muted" }, not_run: { key: "wt.not_run", tone: "muted" }, blocked: { key: "wt.blocked", tone: "warn" },
  failed: { key: "wt.failed", tone: "err" }, not_runnable: { key: "wt.not_runnable", tone: "muted" }, not_planned: { key: "wt.not_planned", tone: "muted" },
};
const JOB_STATES = ["done", "cancelled", "error"];
const BLOCKERS = ["batch_running", "batch_ended", "predecessor", "handover", "handover_not_recorded", "no_deployment", "plan_excludes", "no_plan_host", "not_run_yet", "ambiguous", "unverifiable",
  "ownership", "target_mismatch", "run_blocked", "chain_rule", "no_effect", "not_delivered", "scenario_changed", "evidence_unverified", "not_executable", "validation_only", "no_plan"];
const CARRIED = ["cred", "session", "network", "token", "artifact"];
const carriedText = (c?: string | null) => (c && CARRIED.includes(c) ? t(`poc.carried.${c}` as MsgKey) : t("wt.carried.none"));

/** One blocker as a sentence. An unknown key is shown as the key, never dropped. */
export function blockerText(b: TraceBlocker, name: (id: string) => string, status: (s: PocCheckStatus) => string): string {
  if (!BLOCKERS.includes(b.key)) return b.key;
  return t(`wt.b.${b.key}` as MsgKey, {
    step: b.action_id ? name(b.action_id) : "", status: b.status ? status(b.status) : "", carried: carriedText(b.carried),
    state: b.job_state && JOB_STATES.includes(b.job_state) ? t(`wt.job.${b.job_state}` as MsgKey) : b.job_state ?? "",
  });
}

/** Where a step stands, with its colour and always its words. */
export function WaitingState({ waiting }: { waiting: StepTrace["waiting"] }) {
  const s = STATE[waiting.state] ?? STATE.waiting;
  return <span className="wt-state" data-testid="wt-state" style={{ color: TONE_COLOR[s.tone] }}><i className="sg-dot" style={{ background: TONE_COLOR[s.tone] }} aria-hidden />{t(s.key)}</span>;
}

// Blockers that a list right beside the line already states (the preconditions, or the hand-over table).
export const IN_CHECKLIST = ["predecessor", "handover", "handover_not_recorded", "no_deployment", "plan_excludes", "no_plan_host", "ownership"];
export const HANDOVERS = ["handover", "handover_not_recorded"];

/** State and what stops the step, for a table cell or a row. `omit` leaves out blockers that are stated next to it. */
export function WaitingLine({ waiting, name, status, omit = [], bare = false }: { waiting: StepTrace["waiting"]; name: (id: string) => string; status: (s: PocCheckStatus) => string; omit?: string[]; bare?: boolean }) {
  return (
    <div className="wt-line">
      {/* bare: the state word is already on screen right beside this line; only what stops the step is added. */}
      {!bare && <WaitingState waiting={waiting} />}
      {waiting.blockers.filter((b) => !omit.includes(b.key)).map((b, i) => <div key={i} className="muted" data-testid="wt-blocker">{blockerText(b, name, status)}</div>)}
    </div>
  );
}

/** A list of conditions, each met or not, in words. Used for a step's preconditions and for a page's start conditions. */
export function Checklist({ items }: { items: { label: ReactNode; state: "met" | "unmet" | "pending" | "unknown"; note?: ReactNode; action?: ReactNode }[] }) {
  return (
    <ul className="wt-list" data-testid="wt-checklist">
      {items.map((item, i) => (
        <li key={i} data-state={item.state}>
          <span className="wt-mark" aria-hidden>{item.state === "met" ? "✓" : item.state === "pending" ? "…" : item.state === "unknown" ? "?" : "✗"}</span>
          <span className="sr-only">{t(item.state === "met" ? "wt.met" : item.state === "pending" ? "wt.pending" : item.state === "unknown" ? "wt.unknown" : "wt.unmet")}</span>
          <span style={{ flex: 1, minWidth: 0 }}>{item.label}{item.note && <span className="muted"> {item.note}</span>}</span>
          {item.action}
        </li>
      ))}
    </ul>
  );
}

const PRECONDITION: Record<TracePrecondition["kind"], MsgKey> = {
  predecessor: "wt.p.predecessor", handover: "wt.p.handover", target: "wt.p.target", verifier: "wt.p.verifier", ownership: "wt.p.ownership",
};
const DETAIL = ["plan_excludes", "no_plan_host", "verified_at_run", "scenario_record_only", "no_deployment", "verified", "failed", "not_checked", "unknown"];
export function Preconditions({ items, name, status }: { items: TracePrecondition[]; name: (id: string) => string; status: (s: PocCheckStatus) => string }) {
  return (
    <Checklist items={items.map((c) => ({
      state: c.state,
      label: t(PRECONDITION[c.kind], { step: c.action_id ? name(c.action_id) : "", carried: carriedText(c.carried) }),
      note: c.kind === "predecessor" && c.status ? status(c.status)
        : c.kind === "handover" ? t(c.state === "met" ? "wt.h.verified" : c.recorded ? "wt.h.unverified" : "wt.h.notRecorded")
        // The target's detail is the "Deployed" fact shown above the list; it is not said twice.
        : c.kind !== "target" && c.detail && DETAIL.includes(c.detail) ? t(`wt.d.${c.detail}` as MsgKey) : undefined,
    }))} />
  );
}

/** The three kinds of fact about a step, side by side and never merged into one word. */
export function ThreeFacts({ facts }: { facts: StepTrace["facts"] }) {
  const cell = (title: MsgKey, value: string, testid: string) => (
    <div className="wt-fact" data-testid={testid}><div className="k">{t(title)}</div><div>{value}</div></div>
  );
  const inferred = ["supported", "inferred", "insufficient", "absent"].includes(facts.inferred) ? t(`wt.f.i.${facts.inferred}` as MsgKey) : t("wt.f.i.unknown");
  return (
    <div className="wt-facts" data-testid="wt-facts">
      {cell("wt.f.inferred", inferred, "wt-fact-inferred")}
      {cell("wt.f.deployed", t(`wt.d.${facts.deployed}` as MsgKey), "wt-fact-deployed")}
      {cell("wt.f.tested", t(`wt.f.t.${facts.tested}` as MsgKey), "wt-fact-tested")}
    </div>
  );
}

/** Why the step is in the scenario: what it depends on (with the reason the scenario gives) and what merely came before it. */
export function WhyStep({ why, name }: { why: StepTrace["why"]; name: (id: string) => string }) {
  return (
    <div style={{ display: "flex", flexDirection: "column", gap: 6 }} data-testid="wt-why">
      {why.description && <div>{why.description}</div>}
      {why.depends_on.length > 0 && (
        <div>
          <div className="muted" style={{ fontSize: 13 }}>{t("wt.why.depends")}</div>
          {why.depends_on.map((d, i) => (
            <div key={i} data-testid="wt-depends">
              {name(d.action_id)}{d.carried ? <span className="tag" style={{ marginLeft: 6 }}>{carriedText(d.carried)}</span> : null}
              {!d.cited && <span className="status-PARTIAL" style={{ marginLeft: 6, fontSize: 13 }}>{t("wt.why.uncited")}</span>}
              {d.rationale && <div className="muted" style={{ fontSize: 13 }}>{d.rationale}</div>}
            </div>
          ))}
        </div>
      )}
      {/* Order is shown as order. It is not a precondition, and the chain never treats it as one. */}
      {why.after.length > 0 && <div className="muted" style={{ fontSize: 13 }} data-testid="wt-after">{t("wt.why.after", { steps: joinList(why.after.map(name)) })}</div>}
      {why.depends_on.length === 0 && why.after.length === 0 && <div className="muted" style={{ fontSize: 13 }}>{t("wt.why.first")}</div>}
    </div>
  );
}

/** Read a long request's stage record while it runs, and once more when it ends (to get the stage that failed). */
export function useFlowProgress(read: (() => Promise<FlowRecord>) | null, busy: boolean): FlowRecord | null {
  const [record, setRecord] = useState<FlowRecord | null>(null);
  useEffect(() => {
    if (!read) return;
    let stopped = false;
    const load = () => read().then((r) => { if (!stopped && r && Array.isArray(r.stages)) setRecord(r); }).catch(() => undefined);
    void load();
    if (!busy) return () => { stopped = true; };
    setRecord(null);
    const timer = setInterval(load, 1000);
    return () => { stopped = true; clearInterval(timer); };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [busy]);
  return record;
}

const FLOW_STATE: Record<FlowRecord["stages"][number]["state"], { key: MsgKey; mark: string; css: string }> = {
  done: { key: "fl.s.done", mark: "✓", css: "ok" }, running: { key: "fl.s.running", mark: "▸", css: "running" },   // no second spinner: the elapsed timer beside it moves
  failed: { key: "fl.s.failed", mark: "✗", css: "failed" }, not_reached: { key: "fl.s.not_reached", mark: "–", css: "skipped" },
};
const FLOW_STAGES = ["parse", "analyze", "extract", "synthesis", "review", "context", "build", "check", "store", "precondition", "environment", "probes", "rollup"];
const FLOW_ERRORS = ["source_unreadable", "analysis_refused", "model_call_failed", "result_not_valid", "stored_result_not_valid", "not_deployed", "scenario_missing", "plan_not_deployable", "error"];

/** The stages of a long request, as the server recorded them: finished, in progress, failed, or not reached. No percentage. */
export function FlowStages({ record }: { record: FlowRecord }) {
  if (record.state === "none" || !record.stages.length) return null;
  const label = (id: string) => (FLOW_STAGES.includes(id) ? t(`fl.st.${id}` as MsgKey) : id);
  return (
    <div data-testid="flow-stages" data-state={record.state}>
      <ol className="deploy-steps">
        {record.stages.map((s) => (
          <li key={s.id} data-state={FLOW_STATE[s.state].css} data-stage={s.id} aria-current={s.state === "running" ? "step" : undefined}>
            <span className="deploy-steps__mark" aria-hidden>{FLOW_STATE[s.state].mark}</span>
            <span className="deploy-steps__name">{label(s.id)}</span>
            <span className="deploy-steps__state">{t(FLOW_STATE[s.state].key)}</span>
          </li>
        ))}
      </ol>
      {record.state === "failed" && record.failed_stage && (
        <div className="status-FAIL" style={{ marginTop: 8, fontSize: 14 }} data-testid="flow-failed">
          {t("fl.failedAt", { stage: label(record.failed_stage), reason: t(`fl.e.${FLOW_ERRORS.includes(record.error_code ?? "") ? record.error_code : "error"}` as MsgKey) })}
        </div>
      )}
    </div>
  );
}
