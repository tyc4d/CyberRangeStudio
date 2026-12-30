import { useMemo, useRef, useState } from "react";
import { joinList, live, t, type MsgKey } from "../i18n";
import { Link } from "react-router-dom";
import type { CheckStatus, ScenarioIR, ValidationCheck, ValidationReport } from "@contracts";
import { SUBSTITUTE_BASIS, substituteRows, VersionBasisCard } from "../components/VersionBasis";
import { ScenarioGraph, type EdgeState, type HostX, type Overlay, type Tone } from "../components/ScenarioGraph";
import { TONE_COLOR } from "../lib/palette";
import type { PlanX } from "../lib/plan";
import { api } from "../lib/api";
import { useAction, useLoad } from "../lib/hooks";
import { isLegacyReport } from "../lib/report";
import { useScenario } from "../lib/scenario";
import { ApiNotice, Busy, Empty, fmtTime, NextStep, Notice, PageHead, ScenarioGate, StatusPill } from "../components/ui";
import { SubstituteLimit, TargetLine, TargetTag, TraceButton, TraceDialog, TraceQuotes, TraceSection } from "../components/Trace";
import { FlowStages, useFlowProgress } from "../components/Waiting";

type Level = "env_build" | "behavior_repro" | "full_chain";
/** `categories`: the checks listed under a level. `basis`: the ones its verdict is really made from, which is what the count shows. */
const LEVELS: { key: Level; title: string; question: string; categories: ValidationCheck["category"][]; basis: ValidationCheck["category"][] }[] = live(() => [
  { key: "env_build", title: t("rp.l.env"), question: t("rp.l.env.q"), categories: ["service_up", "connectivity", "dependency_present"], basis: ["service_up"] },
  { key: "behavior_repro", title: t("rp.l.behavior"), question: t("rp.l.behavior.q"), categories: ["behavior"], basis: ["behavior"] },
  { key: "full_chain", title: t("rp.l.chain"), question: t("rp.l.chain.q"), categories: ["chain"], basis: ["chain"] },
]);
const CATEGORIES = ["service_up", "version", "connectivity", "dependency_present", "behavior", "chain", "segmentation", "os_identity"];
const categoryLabel = (c: string) => (CATEGORIES.includes(c) ? t(`rp.c.${c}` as MsgKey) : c);

/* ---------- validator sentences in the UI language ----------
 * The validator writes check names, expectations and observations in English. Known sentence shapes are shown in the
 * UI language. The stored text stays available in the row's trace. Unknown text is shown as written, never guessed at. */
const hasCJK = (x: string) => /[\u3400-\u9fff]/.test(x);
type Rule = [RegExp, (m: RegExpMatchArray) => string];
const NAME_RULES: Rule[] = [
  [/^(.+) is running$/, (m) => t("rp.n.running", { x: m[1] })],
  [/^(.+) has the Python runtime$/, (m) => t("rp.n.python", { x: m[1] })],
  [/^(.+) runs the pinned (.+) version$/, (m) => t("rp.n.pinned", { x: m[1], v: m[2] })],
  [/^(.+) reaches (.+)$/, (m) => t("rp.n.reaches", { x: m[1], y: m[2] })],
  [/^(.+) returns a benign service response$/, (m) => t("rp.n.benign", { x: m[1] })],
  [/^(.+) completes the declared path to (.+)$/, (m) => t("rp.n.path", { x: m[1], y: m[2] })],
  [/^unmapped behavior$/, () => t("rp.n.unmapped")],
];
const EXPECT_RULES: Rule[] = [
  [/^container state is running$/, () => t("rp.e.running")],
  [/^Python standard library imports successfully$/, () => t("rp.e.python")],
  [/^one TCP connection to declared service (.+)$/, (m) => t("rp.e.tcp", { svc: m[1] })],
  [/^pg_isready reports accepting connections$/, () => t("rp.e.pg")],
  [/^HTTP GET (\S+) returns status 200 from the pinned web server$/, (m) => t("rp.e.http200", { path: m[1] })],
  [/^HTTP GET (\S+) returns (\S+)$/, (m) => t("rp.e.http", { path: m[1], code: m[2] })],
  [/^HTTP service returns its expected benign response$/, () => t("rp.e.httpBenign")],
  [/^a mapped benign behavior$/, () => t("rp.e.mapped")],
  [/^declared TCP path and its benign service behavior pass$/, () => t("rp.e.chain")],
];
const OBSERVED_RULES: Rule[] = [
  [/^state=(\S+), health=(.+)$/, (m) => t("rp.o.state", { state: m[1], health: m[2] === "no health status" ? t("rp.o.noHealth") : m[2] })],
  [/^container not present in docker compose ps output$/, () => t("rp.o.missing")],
  [/^only declared TCP service ports are probed$/, () => t("rp.o.onlyTcp")],
  [/^source or target container is not running; this path was not probed$/, () => t("rp.o.notRunning")],
  [/^PostgreSQL container is not running$/, () => t("rp.o.pgDown")],
  [/^HTTP behavior was not probed because its path was unavailable$/, () => t("rp.o.httpSkipped")],
  [/^no benign behavior probe exists for the target service$/, () => t("rp.o.noProbe")],
  [/^(.*) \(target name did not resolve; inconclusive\)$/, (m) => t("rp.o.unresolved", { x: m[1] })],
];
/** A validator sentence in the UI language, or null when it is not a known shape. */
function render(text: string, rules: Rule[]): string | null {
  const x = text.trim();
  if (!x || hasCJK(x)) return null;
  for (const [re, f] of rules) { const m = x.match(re); if (m) return f(m); }
  return null;
}
/** A stored sentence in the UI language when its shape is known, else as stored. Null: nothing was stored. */
function localized(text: string | null | undefined, rules: Rule[]): string | null {
  if (text === undefined || text === null || text === "") return null;
  const parts = String(text).split("; ");   // observations joined with "; " (path checks) are rendered part by part
  const tr = parts.map((x) => render(x, rules));
  return tr.every((x) => x === null) ? String(text) : tr.map((x, i) => x ?? parts[i]).join(" · ");
}
function Bi({ text, rules, max }: { text?: string | null; rules: Rule[]; max?: number }) {
  const s = localized(text, rules);
  if (s === null) return <span className="muted">—</span>;
  return <span style={{ overflowWrap: "anywhere" }}>{max && s.length > max ? `${s.slice(0, max)}…` : s}</span>;
}

/* A substitute as the report recorded it. The stored "difference" may be a stock sentence (it only restates the
 * names in the row and the limit under the table) and may end with who chose the substitute. Reports made before
 * these were separate fields carry both inside the text, so they are recognised by content. */
type UsedSubstitute = NonNullable<NonNullable<ValidationReport["fidelity"]>["substitutes_used"]>[number];
const STOCK_DIFFERENCE = [
  /^以 .+ 頂替 .+；不會重現原始軟體或其弱點$/, /^deployed as .+ in place of .+; does not reproduce that software or its vulnerabilities$/, // i18n-ignore: matches text the validator stored, not UI text
  /^harmless (Python|local) demo behavior; (it )?does not reproduce .+ vulnerabilit(y|ies)$/, /^無害的.+示範行為；不會重現.+弱點$/, // i18n-ignore: matches text the validator stored, not UI text
];
const BASIS_TAIL = /（依據：([a-z_]+)(；由系統自動補齊，未經人員逐項確認)?）$/; // i18n-ignore: matches text the validator stored, not UI text
function substituteInfo(x: UsedSubstitute): { own?: string; chosen?: string } {
  const raw = x.difference ?? "";
  const tail = raw.match(BASIS_TAIL);
  const sentence = (tail ? raw.slice(0, tail.index) : raw).trim();
  const chosen = x.chosen_by ?? (tail ? (tail[2] ? "machine" : tail[1]) : undefined);
  const stock = x.difference_default ?? STOCK_DIFFERENCE.some((r) => r.test(sentence));
  return { own: stock || !sentence ? undefined : sentence, chosen };
}

const isReport = (x: any): x is ValidationReport => !!x && typeof x === "object" && !!x.levels && Array.isArray(x.checks);

const KINDS = ["service_up", "os_identity", "isolation_gate", "dependency", "version", "connectivity", "liveness", "attack", "path", "segmentation", "action"];
const RESULT_KEYS = ["reproduced", "substitute", "shared", "indirect", "failed", "prerequisite", "none", "not_deployed"];
/** A check's name in the UI language, built from what the check recorded (kind, hosts, port). Older reports have no
 *  kind: their name is shown through the sentence rules, or as the validator wrote it. */
function checkName(c: ValidationCheck, actionName: Map<string, string>): string {
  if (c.kind === "action" && c.action_ref) return t("rp.k.action", { name: actionName.get(c.action_ref) ?? c.action_ref });
  if (c.kind && KINDS.includes(c.kind) && c.kind !== "action" && c.host_ref)
    return t(`rp.k.${c.kind}` as MsgKey, { host: c.host_ref, source: c.source_host_ref ?? "—", port: c.port ?? "—" });
  return render(c.name, NAME_RULES) ?? c.name;
}
/** What a check saw. A step roll-up says why it has its status in the UI language (the validator recorded a key);
 *  any other check shows its saved observation. */
function observedText(c: ValidationCheck): string | null {
  if (c.kind === "action" && c.result_key && RESULT_KEYS.includes(c.result_key))
    return t(`rp.r.${c.result_key}` as MsgKey, { deployed: c.target?.deployed ?? "—", original: c.target?.original ?? t("tr.original.unknown") });
  return localized(c.observed, OBSERVED_RULES);
}
/** The steps a check belongs to: the one step it is attributed to, else the several that share it, else none. */
const stepsOf = (c: ValidationCheck) => c.action_ref ? [c.action_ref] : c.action_refs ?? [];
/** A step roll-up tested the step's target only when a probe attributed to the step ran. An open connection alone,
 *  or no probe at all, leaves the target as the plan's. Any other check tested its host unless it did not run. */
const wasTested = (c: ValidationCheck) =>
  c.kind === "action" ? ["reproduced", "substitute", "failed"].includes(c.result_key ?? "") : c.status !== "NOT_TESTED";

/** What one check ran against and what it saw, as the validator recorded it when the check ran. Nothing here is
 *  read from today's scenario: a report without its own record says so. */
function CheckTraceBody({ report, check, actionName, onOpen }: { report: ValidationReport; check: ValidationCheck; actionName: Map<string, string>; onOpen: (c: ValidationCheck) => void }) {
  const steps = stepsOf(check);
  const snapshot = new Map((report.steps ?? []).map((s) => [s.action_id, s]));
  const byId = (ids?: string[]) => (ids ?? []).map((id) => report.checks.find((c) => c.id === id)).filter((c): c is ValidationCheck => !!c);
  const supports = byId(check.supported_by), prerequisites = byId(check.prerequisites);
  // The scenario service of the step, as recorded with the report. Only a step roll-up is about one scenario service.
  const stepService = check.kind === "action" && check.action_ref ? snapshot.get(check.action_ref)?.service : undefined;
  const shown = observedText(check);
  const stored = check.observed ?? "";
  const linked = (title: string, list: ValidationCheck[]) => list.length > 0 && (
    <TraceSection title={title}>
      <div style={{ display: "flex", flexDirection: "column", gap: 6 }}>
        {list.map((c) => (
          <div key={c.id} className="row" style={{ gap: 8 }}>
            <StatusPill status={c.status} /><span style={{ flex: 1, minWidth: 0 }}>{checkName(c, actionName)}</span>
            <TraceButton name={checkName(c, actionName)} onClick={() => onOpen(c)} />
          </div>
        ))}
      </div>
    </TraceSection>
  );
  return (
    <>
      <TraceSection title={t("tr.h.on")}>
        {check.host_ref ? (
          <dl className="kv">
            {/* The port is said once: with the service when the report recorded one, else with the host. */}
            <dt>{t("tr.host")}</dt><dd className="mono">{check.host_ref}{!check.service && typeof check.port === "number" ? `:${check.port}` : ""}</dd>
            {check.service && <><dt>{t("tr.service.plan")}</dt><dd>{check.service.name} <span className="mono muted">{check.service.protocol}/{check.service.port}</span></dd></>}
            {stepService && <><dt>{t("tr.service")}</dt><dd>{[stepService.name, stepService.version].filter(Boolean).join(" ")}{stepService.cve?.length ? <span className="mono muted"> {stepService.cve.join(", ")}</span> : null}</dd></>}
            {check.source_host_ref && <><dt>{t("tr.probeFrom")}</dt><dd className="mono">{check.source_host_ref}</dd></>}
            <dt>{t(wasTested(check) ? "tr.runTarget.tested" : "tr.runTarget.aimed")}</dt>
            <dd><TargetLine target={check.target} />{!check.target && <span className="muted"> {t("tr.target.unknown.text")}</span>}</dd>
          </dl>
        ) : <div className="muted">{t("tr.check.noHost")}</div>}
        <SubstituteLimit target={check.target} />
      </TraceSection>
      <TraceSection title={t("tr.h.source")} note={steps.length > 1 ? t("rp.sharedBy.note") : undefined}>
        {steps.length === 0 ? <div className="muted">{t("tr.quote.noStep")}</div>
          : !report.steps ? <div className="muted">{t("rp.noSnapshot")}</div>
          : steps.map((id) => (
            <div key={id} style={{ marginBottom: 8 }}>
              {(steps.length > 1 || check.kind !== "action") && <div style={{ marginBottom: 4 }}>{t("rp.forAction", { name: snapshot.get(id)?.name ?? actionName.get(id) ?? id })}</div>}
              <TraceQuotes quotes={snapshot.get(id)?.quotes ?? []} />
            </div>
          ))}
      </TraceSection>
      <TraceSection title={t("tr.h.did")}>
        <div>{categoryLabel(check.category)}</div>
        <div className="muted" style={{ fontSize: 14 }}><Bi text={check.expected} rules={EXPECT_RULES} /></div>
      </TraceSection>
      {/* Shown once. The stored text is offered under the UI-language sentence only when the two really differ. */}
      <TraceSection title={t("rp.raw")}>
        {shown === null ? <div className="muted">{t("tr.ev.none")}</div>
          : shown.trim() === stored.trim() ? <pre className="mono" data-testid="trace-evidence-text">{stored}</pre>
          : <><div data-testid="trace-evidence-text">{shown}</div>{stored && <details style={{ marginTop: 4 }}><summary className="muted" style={{ cursor: "pointer", fontSize: 13 }}>{t("rp.stored")}</summary><pre className="mono">{stored}</pre></details>}</>}
      </TraceSection>
      {linked(t("rp.supported"), supports)}
      {linked(t("rp.prerequisites"), prerequisites)}
    </>
  );
}

const CHECK_TONE: Record<string, Tone> = { PASS: "ok", PARTIAL: "warn", FAIL: "err", NOT_TESTED: "muted" };
const STEP_STATE: [keyof NonNullable<ValidationReport["fidelity"]>, Tone, MsgKey][] = [
  ["not_reproduced", "err", "rp.g.failed"], ["reproduced", "ok", "rp.g.reproduced"], ["partial", "warn", "rp.g.partial"], ["not_tested", "muted", "rp.g.nottested"],
];
/** What makes two plans the same range for a reader of a graph: hosts with their components and segments, and paths. */
const topologyKey = (p?: { hosts?: any[]; networks?: any[]; connections?: any[]; verify_blocked?: any[] } | null, allowRules = 0) => JSON.stringify([
  // Segments are part of the range: a renamed segment, or one that is no longer isolated, is a different plan.
  (p?.networks ?? []).map((n) => [n.id, n.segment ?? "", n.internal !== false]).sort(), allowRules,
  (p?.hosts ?? []).map((h) => [h.id, h.role ?? "", h.image_hint ?? "", h.runtime ?? "", h.substitute_for ?? "", [...(h.networks ?? [])].sort()]).sort(),
  (p?.connections ?? []).map((c) => [c.from_host, c.to_host, c.port ?? 0, c.protocol ?? "tcp"]).sort(),
  (p?.verify_blocked ?? []).map((c) => [c.from_host, c.to_host, c.port ?? 0, c.protocol ?? "tcp"]).sort(),
]);

/** The validation result on the range AS THE REPORT RECORDED IT: its hosts, segments, connections and blocked
 *  paths. A host shows the state of the steps the report recorded for it; a line shows the result of the one check
 *  that ran on those two hosts, that port and that protocol. Today's plan is never drawn here, so an old result
 *  cannot land on a host or a line of a later plan. A report with no recorded topology gets no graph. A coloured
 *  line is one check's result. It is never a chain result. */
function ResultGraph({ ir, report, actionName, onTrace }: { ir: ScenarioIR; report: ValidationReport; actionName: Map<string, string>; onTrace: (c: ValidationCheck) => void }) {
  const topology = report.topology;
  const plan = useMemo<PlanX | undefined>(() => (topology ? { hosts: topology.hosts, networks: topology.networks, connections: topology.connections, verify_blocked: topology.verify_blocked } : undefined), [topology]);
  const f = report.fidelity, steps = report.steps;
  const hostState = useMemo(() => (h: HostX): Overlay | undefined => {
    if (!f || !steps) return undefined;
    const mine = new Set(steps.filter((s) => s.host_ref === h.id).map((s) => s.action_id));
    if (mine.size === 0) return { tone: "muted", label: t("rp.g.noStep") };
    // A failed step first, then a reproduced one, then a partial one: the host shows its most telling step.
    const hit = STEP_STATE.find(([bucket]) => ((f[bucket] as string[] | undefined) ?? []).some((id) => mine.has(id)));
    return hit ? { tone: hit[1], label: t(hit[2]) } : { tone: "muted", label: t("rp.g.nottested") };
  }, [f, steps]);
  const edgeState = useMemo<EdgeState>(() => (kind, path) => {
    // The one check of this kind that ran on exactly these two hosts, this port and this protocol.
    const wanted = kind === "allowed" ? "connectivity" : "segmentation";
    const hits = report.checks.filter((c) => c.kind === wanted && c.source_host_ref === path.from_host && c.host_ref === path.to_host
      && c.port === path.port && (c.protocol ?? "tcp") === (path.protocol ?? "tcp"));
    return hits.length === 1 ? { tone: CHECK_TONE[hits[0].status] ?? "muted", label: t(`check.${hits[0].status}` as MsgKey) } : undefined;
  }, [report]);
  if (!plan?.hosts?.length) {
    // An older report: it did not record the range it ran on, so its results cannot be placed on a graph.
    return report.steps || report.criteria_version ? <Notice kind="info"><span data-testid="result-graph-none">{t("rp.g.none")}</span></Notice> : null;
  }
  const today = ir.environment_plan as PlanX | undefined;
  const changed = topologyKey(plan, topology?.allow_rules ?? 0) !== topologyKey(today, (today?.access_rules ?? []).filter((r) => r.action === "allow").length);
  return (
    <div className="card" style={{ display: "flex", flexDirection: "column", gap: 10 }} data-testid="result-graph">
      <h2 style={{ margin: 0 }}>{t("rp.g.title")}</h2>
      {changed && <div className="status-PARTIAL" style={{ fontSize: 13 }} data-testid="result-graph-changed">{t("rp.g.changed")}</div>}
      <ScenarioGraph plan={plan} planKey={`${report.run_at ?? ""}`} allowRules={topology?.allow_rules} hostState={hostState} edgeState={edgeState} stateLegend={t("rp.g.legend")}
        detail={(host) => {
          const checks = report.checks.filter((c) => c.host_ref === host.id);
          return (
            <div style={{ display: "flex", flexDirection: "column", gap: 4 }}>
              <h4 style={{ margin: 0 }}>{t("rp.g.checks", { n: checks.length })}</h4>
              {/* One line per check: its name opens its trace. Status, expected and observed are in the tables below. */}
              {checks.map((c) => (
                <button key={c.id} className="link sg-check" data-testid="trace-open" aria-label={t("tr.open.aria", { name: checkName(c, actionName) })} onClick={() => onTrace(c)}>
                  <i className="sg-dot" style={{ background: TONE_COLOR[CHECK_TONE[c.status] ?? "muted"] }} aria-hidden />{checkName(c, actionName)}
                </button>
              ))}
            </div>
          );
        }} />
    </div>
  );
}

function CheckTable({ checks, actionName, onTrace, showCat }: { checks: ValidationCheck[]; actionName: Map<string, string>; onTrace: (c: ValidationCheck) => void; showCat: boolean }) {
  if (checks.length === 0) return <Empty>{t("rp.noChecks")}</Empty>;
  return (
    <div style={{ overflowX: "auto" }}>
      {/* The table keeps a short observation. What was expected and the full saved text are in each row's trace. */}
      <table className="tbl tbl-stack check-table" style={{ tableLayout: "fixed" }}>
        <colgroup><col style={{ width: 96 }} /><col />{showCat && <col style={{ width: 120 }} />}<col style={{ width: "34%" }} /><col style={{ width: 84 }} /></colgroup>
        <thead><tr><th>{t("rp.col.result")}</th><th>{t("rp.col.check")}</th>{showCat && <th>{t("rp.col.cat")}</th>}<th>{t("rp.col.observed")}</th><th><span className="sr-only">{t("tr.open")}</span></th></tr></thead>
        <tbody>
          {checks.map((c) => {
            const steps = stepsOf(c);
            const seen = observedText(c);
            return (
              <tr key={c.id}>
                <td className="nowrap"><StatusPill status={c.status} /></td>
                <td data-label={t("rp.col.check")}>
                  <div>{checkName(c, actionName)}</div>
                  {/* An action roll-up already carries its step's name. A shared check names every step and picks none. */}
                  {c.kind !== "action" && steps.length === 1 && <div className="muted" style={{ fontSize: 13 }}>{t("rp.forAction", { name: actionName.get(steps[0]) ?? steps[0] })}</div>}
                  {steps.length > 1 && <div className="muted" style={{ fontSize: 13 }}>{t("rp.sharedBy", { names: joinList(steps.map((id) => actionName.get(id) ?? id)) })}</div>}
                  {c.host_ref && <div style={{ marginTop: 2 }}><TargetTag target={c.target} /></div>}
                </td>
                {showCat && <td className="nowrap muted" data-label={t("rp.col.cat")}>{categoryLabel(c.category)}</td>}
                <td style={{ fontSize: 13, overflowWrap: "anywhere" }} data-label={t("rp.col.observed")}>{seen === null ? <span className="muted">—</span> : seen.length > 90 ? `${seen.slice(0, 90)}…` : seen}</td>
                <td><TraceButton name={checkName(c, actionName)} onClick={() => onTrace(c)} /></td>
              </tr>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}

/** How many steps ended in one state. A summary only: the step rows are listed once, in the last level. */
function FidelityCount({ title, cls, items }: { title: string; cls: string; items?: string[] }) {
  return <div className="metric"><div className={`k ${cls}`} style={{ fontWeight: 600 }}>{title}</div><div className="v">{items?.length ?? 0}</div></div>;
}

function Body({ ir }: { ir: ScenarioIR }) {
  const { reload: reloadIr } = useScenario();
  // Validation probes a running environment; without one the API refuses (「尚未部署」). Unknown status never blocks the button.
  const deploy = useLoad(() => api.deployStatus(ir.id), [ir.id]);
  const deployState = typeof deploy.data?.state === "string" ? (deploy.data.state as string) : undefined;
  const notDeployed = deployState !== undefined && deployState !== "running";
  const remote = useLoad(() => api.getReport(ir.id), [ir.id]);
  // Each run gets its own id, so this page reads the stages of the run it started and of no other.
  const [progressId, setProgressId] = useState<string | null>(null);
  const run = useAction(async () => {
    const id = Array.from(crypto.getRandomValues(new Uint8Array(16)), (b) => b.toString(16).padStart(2, "0")).join("");
    setProgressId(id);
    const resp = await api.runValidation(ir.id, id);
    if (isReport(resp)) remote.setData(resp); else await remote.reload(true);
    void reloadIr();
  });

  const flow = useFlowProgress(progressId ? () => api.validationProgress(ir.id, progressId) : null, run.busy);

  // Prefer the validation endpoint; fall back to the report stored in the IR (also real backend data).
  const fromRemote = isReport(remote.data) ? remote.data : null;
  const report: ValidationReport | null = fromRemote ?? (isReport(ir.validation) ? ir.validation : null);
  const noReportYet = !!remote.error && remote.error.status === 404 && remote.error.kind === "error";
  // Names for rows come from the report's own record of each step when it has one.
  const actionName = useMemo(() => new Map<string, string>([
    ...ir.actions.map((a) => [a.id, a.name] as [string, string]),
    ...(report?.steps ?? []).filter((s) => s.name).map((s) => [s.action_id, s.name!] as [string, string]),
  ]), [ir.actions, report]);
  const [traced, setTraced] = useState<ValidationCheck | null>(null);
  const chainCard = useRef<HTMLDivElement | null>(null);
  const jumpToSteps = () => {
    const el = chainCard.current;
    if (!el) return;
    el.querySelector("details")?.setAttribute("open", "");
    el.scrollIntoView({ block: "start" });   // no smooth scroll: nothing here animates
  };

  const byLevel = useMemo(() => {
    const m: Record<Level, ValidationCheck[]> = { env_build: [], behavior_repro: [], full_chain: [] };
    const other: ValidationCheck[] = [];
    (report?.checks ?? []).forEach((c) => {
      const lv = LEVELS.find((l) => l.categories.includes(c.category));
      (lv ? m[lv.key] : other).push(c);
    });
    return { m, other };
  }, [report]);
  const count = (cs: ValidationCheck[], s: CheckStatus) => cs.filter((c) => c.status === s).length;
  const f = report?.fidelity;
  const legacy = isLegacyReport(report);
  // Step roll-ups that did not pass, grouped by the reason the validator recorded.
  const stepReasons = useMemo(() => {
    const groups = new Map<string, string[]>();
    (report?.checks ?? []).forEach((c) => {
      if (c.kind !== "action" || c.status === "PASS" || !c.result_key || !RESULT_KEYS.includes(c.result_key) || !c.action_ref) return;
      groups.set(c.result_key, [...(groups.get(c.result_key) ?? []), actionName.get(c.action_ref) ?? c.action_ref]);
    });
    return [...groups];
  }, [report, actionName]);
  const segFailed = (report?.checks ?? []).filter((c) => c.category === "segmentation" && c.status === "FAIL").length;
  // The substitutes are the report's own list. Say so when today's plan differs in ANY host, product or original,
  // also when the report listed none.
  // Differences as this report recorded them. One written for several substitutes is shown once.
  const diffCount = new Map<string, number>();
  const ownDiff = (x: UsedSubstitute) => substituteInfo(x).own;
  const chosenBy = [...new Set((f?.substitutes_used ?? []).map((x) => substituteInfo(x).chosen).filter((c): c is string => !!c))];
  (f?.substitutes_used ?? []).forEach((x) => { const d = ownDiff(x); if (d) diffCount.set(d, (diffCount.get(d) ?? 0) + 1); });
  const sharedDiff = new Set([...diffCount].filter(([, n]) => n > 1).map(([d]) => d));
  const subsNow = substituteRows(ir).filter((r) => r.original).map((r) => `${r.hostId}|${r.image ?? ""}|${r.original}`).sort().join(";");
  const subsThen = (f?.substitutes_used ?? []).filter((s) => s.real).map((s) => `${s.service_ref ?? ""}|${s.substitute ?? ""}|${s.real}`).sort().join(";");

  return (
    <div className="page">
      <PageHead title={t("rp.title")} desc={t("rp.desc")}>
        <button className={report ? "" : "primary"} disabled={run.busy || notDeployed} onClick={() => run.run()}>{report ? t("rp.rerun") : t("rp.run")}</button>
      </PageHead>

      {notDeployed && (
        <Notice kind="warn" title={t("rp.notDeployed.title")}
          action={<Link to="/deploy"><button className="primary small">{t("rp.toDeploy")}</button></Link>}>
          <div>{t("rp.notDeployed.body", { state: deployState })}</div>
          {report && <div>{t("rp.oldReport")}</div>}
        </Notice>
      )}

      {run.busy && <div className="card"><Busy label={t("rp.busy")} elapsed={run.elapsed} />{flow && <div style={{ marginTop: 10 }}><FlowStages record={flow} /></div>}</div>}
      {/* A run that failed: the stage it stopped at, from the server's record of this run. */}
      {!run.busy && run.error && flow?.state === "failed" && <div className="card" data-testid="validation-stopped"><FlowStages record={flow} /></div>}
      <ApiNotice error={run.error} what={t("rp.runWhat")} />
      {remote.error && !noReportYet && <ApiNotice error={remote.error} what={t("rp.readWhat")} onRetry={() => remote.reload()} />}
      {remote.error && !noReportYet && report && <div className="muted" style={{ fontSize: 13, marginTop: -8 }}>{t("rp.savedReport")}</div>}

      {remote.loading && !report ? (
        <div className="card"><Busy label={t("rp.loading")} /></div>
      ) : !report ? (
        !notDeployed && <div className="card"><Empty>{t("rp.empty")}</Empty></div>
      ) : (
        <>
          <div className="muted" style={{ fontSize: 13 }}>
            {t("rp.runAt", { time: fmtTime(report.run_at) })}
          </div>
          {/* A report stored before the full-chain rule changed. Its recorded value is kept and shown as a record. */}
          {legacy && <Notice kind="warn" title={t("rp.legacy.title")}><span data-testid="report-legacy">{t("rp.legacy.body")}</span></Notice>}
          {segFailed > 0 && <Notice kind="err">{t("rp.seg.fail", { n: segFailed })}</Notice>}

          <ResultGraph ir={ir} report={report} actionName={actionName} onTrace={setTraced} />

          {/* The version card reads today's scenario. The report did not record how each version was chosen. */}
          <VersionBasisCard ir={ir} context="report" />

          {/* One card per level: its verdict, what the verdict is made from, then the checks. */}
          {LEVELS.map((l, i) => {
            const basis = byLevel.m[l.key].filter((c) => l.basis.includes(c.category));
            const chain = l.key === "full_chain";
            return (
              <div key={l.key} className="card flush" data-testid={`level-${l.key}`} ref={chain ? chainCard : undefined}>
                <div className="card-head">
                  <span className="muted mono">{i + 1}</span><h2>{l.title}</h2>
                  <div className="right">
                    {chain && legacy
                      ? <span className="tag" data-testid="chain-legacy">{t("rp.legacy.recorded", { status: t(`check.${report.levels[l.key]}` as MsgKey) })}</span>
                      : <StatusPill status={report.levels[l.key]} />}
                  </div>
                </div>
                <div style={{ padding: "10px 16px", display: "flex", flexDirection: "column", gap: 4, fontSize: 13 }}>
                  <div className="muted">{l.question}</div>
                  <div className="mono muted">
                    {basis.length === 0 ? t("rp.noLevelChecks") : t("rp.counts", { p: count(basis, "PASS"), pa: count(basis, "PARTIAL"), f: count(basis, "FAIL"), n: count(basis, "NOT_TESTED") })}
                  </div>
                  {chain && report.full_chain_capped && <div className="status-PARTIAL" data-testid="chain-capped">{t("rp.chain.capped")}</div>}
                  {/* What the steps that did not pass are missing, counted by reason. The table below names each step once. */}
                  {chain && stepReasons.length > 0 && (
                    <ul className="wt-reasons" data-testid="step-reasons">
                      {stepReasons.map(([key, names]) => <li key={key}>{t(`rp.why.${key}` as MsgKey, { n: names.length })}</li>)}
                    </ul>
                  )}
                  {chain && report.chain_validation?.checked && report.chain_validation.passes && (
                    <div className="muted">{t("rp.chain.checkedAt", { time: fmtTime(report.chain_validation.checked_at) })}</div>
                  )}
                </div>
                <details open={report.levels[l.key] !== "PASS" || (chain && legacy)}>
                  <summary style={{ cursor: "pointer", padding: "8px 16px" }}>{t("rp.checks", { n: byLevel.m[l.key].length })}</summary>
                  <CheckTable checks={byLevel.m[l.key]} actionName={actionName} onTrace={setTraced} showCat={l.categories.length > 1} />
                </details>
              </div>
            );
          })}
          {byLevel.other.length > 0 && (
            <div className="card flush">
              <div className="card-head"><h2>{t("rp.other")}</h2></div>
              <CheckTable checks={byLevel.other} actionName={actionName} onTrace={setTraced} showCat />
            </div>
          )}

          <div className="card" style={{ display: "flex", flexDirection: "column", gap: 12 }}>
            <h2 style={{ margin: 0 }}>{t("rp.fidelity")}</h2>
            {!f ? <span className="muted" style={{ fontSize: 14 }}>{t("rp.noFidelity")}</span> : (
              <>
                {report.deployed_host_ids && <div style={{ fontSize: 14 }}>{t("rp.f.hosts", { d: report.deployed_host_ids.length, n: report.not_deployed?.length ?? 0 })}</div>}
                <div className="grid c4">
                  <FidelityCount title={t("rp.f.reproduced")} cls="status-PASS" items={f.reproduced} />
                  <FidelityCount title={t("rp.f.partial")} cls="status-PARTIAL" items={f.partial} />
                  <FidelityCount title={t("rp.f.not")} cls="status-FAIL" items={f.not_reproduced} />
                  <FidelityCount title={t("rp.f.untested")} cls="status-NOT_TESTED" items={f.not_tested} />
                </div>
                <div><button className="small" data-testid="fidelity-steps" onClick={jumpToSteps}>{t("rp.f.steps")}</button></div>
                {/* What stood in for what WHEN THIS RUN WAS MADE, from the report itself. */}
                {f.substitutes_used?.length ? (
                  <div data-testid="report-substitutes">
                    <h3 style={{ marginBottom: 8 }}>{t("rp.subs")}</h3>
                    <div style={{ overflowX: "auto" }}>
                      <table className="tbl tbl-stack">
                        <thead><tr><th>{t("tr.host")}</th><th>{t("rp.col.real")}</th><th>{t("rp.col.sub")}</th><th>{t("sub.who")}</th></tr></thead>
                        <tbody>
                          {f.substitutes_used.map((s, i) => (
                            <tr key={i}>
                              <td className="mono" data-label={t("tr.host")}>{s.service_ref ?? "—"}</td>
                              <td data-label={t("rp.col.real")}>{s.real ?? <span className="muted">{t("tr.original.unknown")}</span>}</td>
                              <td data-label={t("rp.col.sub")}>
                                <span className="tag sub">{s.substitute ?? "—"}</span>
                                {/* A difference recorded for this substitute alone stays with its row. */}
                                {ownDiff(s) && !sharedDiff.has(ownDiff(s)!) && <div className="muted" style={{ fontSize: 13, marginTop: 2 }} data-testid="sub-difference">{ownDiff(s)}</div>}
                              </td>
                              {/* Who chose it, as this report recorded. The automatic fill is never shown as a person's choice. */}
                              <td data-label={t("sub.who")} data-testid="sub-chosen">{(() => { const c = substituteInfo(s).chosen; return c ? SUBSTITUTE_BASIS[c]?.label ?? c : <span className="muted">—</span>; })()}</td>
                            </tr>
                          ))}
                        </tbody>
                      </table>
                    </div>
                    {/* A difference several substitutes share is said once for the table, as recorded; then the common limit. */}
                    {[...sharedDiff].map((d) => <div key={d} className="muted" style={{ fontSize: 13, marginTop: 6 }} data-testid="sub-difference-shared">{d}</div>)}
                    {/* What each kind of choice means, once per kind that occurs in this report. */}
                    {chosenBy.filter((c) => SUBSTITUTE_BASIS[c]).map((c) => <div key={c} className="muted" style={{ fontSize: 13, marginTop: 6 }}><strong>{SUBSTITUTE_BASIS[c].label}</strong> {SUBSTITUTE_BASIS[c].explain}</div>)}
                    <div className="muted" style={{ fontSize: 13, marginTop: 6 }}>{t("sub.noteReport")}</div>
                  </div>
                ) : null}
                {subsNow !== subsThen && <div className="status-PARTIAL" style={{ fontSize: 13 }} data-testid="subs-changed">{t("rp.subs.changed")}</div>}
              </>
            )}
          </div>
        </>
      )}

      {traced && report && (
        <TraceDialog key={traced.id} title={checkName(traced, actionName)} onClose={() => setTraced(null)} status={<StatusPill status={traced.status} />}>
          <CheckTraceBody report={report} check={traced} actionName={actionName} onOpen={setTraced} />
        </TraceDialog>
      )}

      <NextStep prev={{ to: "/deploy", label: t("stage.deploy") }} />
    </div>
  );
}

export function ReportPage() {
  const { ir } = useScenario();
  return <ScenarioGate title={t("rp.title")}>{ir && <Body key={ir.id} ir={ir} />}</ScenarioGate>;
}
