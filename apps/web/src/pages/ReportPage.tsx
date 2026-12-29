import { useMemo, useState } from "react";
import { joinList, live, t, type MsgKey } from "../i18n";
import { Link } from "react-router-dom";
import type { CheckStatus, ScenarioIR, ValidationCheck, ValidationReport } from "@contracts";
import { substituteRows, VersionBasisCard } from "../components/VersionBasis";
import { AttackReplay } from "../components/AttackReplay";
import { api } from "../lib/api";
import { useAction, useLoad } from "../lib/hooks";
import { useScenario } from "../lib/scenario";
import { ApiNotice, Busy, Empty, fmtTime, NextStep, Notice, PageHead, ScenarioGate, StatusPill } from "../components/ui";
import { SubstituteLimit, TargetLine, TargetTag, TraceButton, TraceDialog, TraceQuotes, TraceSection } from "../components/Trace";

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
 * UI language. The original text stays available as a tooltip. Unknown text is shown as written, never guessed at. */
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
/** Known sentences in the UI language, with the original as a tooltip. Unknown text is shown unchanged. */
function Bi({ text, rules, raw }: { text?: string | null; rules: Rule[]; raw?: boolean }) {
  if (text === undefined || text === null || text === "") return <span className="muted">—</span>;
  const s = String(text);
  // Observations joined with "; " (chain checks) are rendered part by part.
  const parts = s.split("; ");
  const tr = parts.map((x) => render(x, rules));
  if (tr.every((x) => x === null)) {
    return hasCJK(s) || !raw ? <>{s}</> : <span className="mono" style={{ overflowWrap: "anywhere" }} title={t("rp.raw")}>{s}</span>;
  }
  return <span title={`${t("rp.raw")}: ${s}`}>{tr.map((x, i) => x ?? parts[i]).join(" · ")}</span>;
}

const isReport = (x: any): x is ValidationReport => !!x && typeof x === "object" && !!x.levels && Array.isArray(x.checks);

const KINDS = ["service_up", "os_identity", "isolation_gate", "dependency", "version", "connectivity", "liveness", "attack", "path", "segmentation", "action"];
/** A check's name in the UI language, built from what the check recorded (kind, hosts, port). Older reports have no
 *  kind: their name is shown through the sentence rules, or as the validator wrote it. */
function checkName(c: ValidationCheck, actionName: Map<string, string>): string {
  if (c.kind === "action" && c.action_ref) return t("rp.k.action", { name: actionName.get(c.action_ref) ?? c.action_ref });
  if (c.kind && KINDS.includes(c.kind) && c.kind !== "action" && c.host_ref)
    return t(`rp.k.${c.kind}` as MsgKey, { host: c.host_ref, source: c.source_host_ref ?? "—", port: c.port ?? "—" });
  return render(c.name, NAME_RULES) ?? c.name;
}
/** The steps a check belongs to: one, several (a shared path or probe), or none (an environment check). */
const stepsOf = (c: ValidationCheck) => c.action_refs?.length ? c.action_refs : c.action_ref ? [c.action_ref] : [];

/** What one check ran against and what it saw, as the validator recorded it when the check ran. Nothing here is
 *  read from today's scenario: a report without its own record says so. */
function CheckTraceBody({ report, check, actionName }: { report: ValidationReport; check: ValidationCheck; actionName: Map<string, string> }) {
  const translated = (check.observed ?? "").split("; ").some((x) => render(x, OBSERVED_RULES) !== null);
  const steps = stepsOf(check);
  const snapshot = new Map((report.steps ?? []).map((s) => [s.action_id, s]));
  const supports = (check.supported_by ?? []).map((id) => report.checks.find((c) => c.id === id)).filter((c): c is ValidationCheck => !!c);
  return (
    <>
      <TraceSection title={t("tr.h.on")}>
        {check.host_ref ? (
          <dl className="kv">
            <dt>{t("tr.host")}</dt><dd className="mono">{check.host_ref}{typeof check.port === "number" ? `:${check.port}` : ""}</dd>
            {check.service && <><dt>{t("tr.service.plan")}</dt><dd>{check.service.name} <span className="mono muted">{check.service.protocol}/{check.service.port}</span></dd></>}
            {check.source_host_ref && <><dt>{t("tr.probeFrom")}</dt><dd className="mono">{check.source_host_ref}</dd></>}
            {/* A check that did not run was only aimed at this host. */}
            <dt>{t(check.status === "NOT_TESTED" ? "tr.runTarget.aimed" : "tr.runTarget.tested")}</dt>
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
      {/* The saved observation is shown once. The stored text is offered below a translated sentence only when the two differ. */}
      <TraceSection title={t("rp.raw")}>
        {!check.observed ? <div className="muted">{t("tr.ev.none")}</div>
          : translated ? <><div><Bi text={check.observed} rules={OBSERVED_RULES} /></div><details style={{ marginTop: 4 }}><summary className="muted" style={{ cursor: "pointer", fontSize: 13 }}>{t("rp.stored")}</summary><pre className="mono" data-testid="trace-evidence-text">{check.observed}</pre></details></>
          : <pre className="mono" data-testid="trace-evidence-text">{check.observed}</pre>}
      </TraceSection>
      {supports.length > 0 && (
        <TraceSection title={t("rp.supported")}>
          <div style={{ display: "flex", flexDirection: "column", gap: 8 }}>
            {supports.map((c) => (
              <div key={c.id}>
                <div className="row" style={{ gap: 8 }}><StatusPill status={c.status} /><span>{checkName(c, actionName)}</span></div>
                {c.observed && <pre className="mono" style={{ marginTop: 4 }}>{c.observed}</pre>}
              </div>
            ))}
          </div>
        </TraceSection>
      )}
    </>
  );
}

function CheckTable({ checks, actionName, onTrace, showCat }: { checks: ValidationCheck[]; actionName: Map<string, string>; onTrace: (c: ValidationCheck) => void; showCat: boolean }) {
  if (checks.length === 0) return <Empty>{t("rp.noChecks")}</Empty>;
  return (
    <div style={{ overflowX: "auto" }}>
      <table className="tbl tbl-stack check-table" style={{ tableLayout: "fixed" }}>
        <colgroup><col style={{ width: 96 }} /><col />{showCat && <col style={{ width: 110 }} />}<col style={{ width: "20%" }} /><col style={{ width: "24%" }} /><col style={{ width: 84 }} /></colgroup>
        <thead><tr><th>{t("rp.col.result")}</th><th>{t("rp.col.check")}</th>{showCat && <th>{t("rp.col.cat")}</th>}<th>{t("rp.col.expected")}</th><th>{t("rp.col.observed")}</th><th><span className="sr-only">{t("tr.open")}</span></th></tr></thead>
        <tbody>
          {checks.map((c) => {
            const steps = stepsOf(c);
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
                <td style={{ fontSize: 13 }} data-label={t("rp.col.expected")}><Bi text={c.expected} rules={EXPECT_RULES} /></td>
                <td style={{ fontSize: 13 }} data-label={t("rp.col.observed")}><Bi text={c.observed} rules={OBSERVED_RULES} raw /></td>
                <td><TraceButton name={checkName(c, actionName)} onClick={() => onTrace(c)} /></td>
              </tr>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}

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
  const run = useAction(async () => {
    const resp = await api.runValidation(ir.id);
    if (isReport(resp)) remote.setData(resp); else await remote.reload(true);
    void reloadIr();
  });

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
  const segFailed = (report?.checks ?? []).filter((c) => c.category === "segmentation" && c.status === "FAIL").length;
  // The substitutes are the report's own list. Say so when today's plan no longer has the same substitute hosts.
  const subsNow = substituteRows(ir).filter((r) => r.original).map((r) => r.hostId).sort().join(",");
  const subsThen = (f?.substitutes_used ?? []).filter((s) => s.real && s.real !== s.substitute).map((s) => s.service_ref ?? "").sort().join(",");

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

      {run.busy && <div className="card"><Busy label={t("rp.busy")} elapsed={run.elapsed} /></div>}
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
          {segFailed > 0 && <Notice kind="err">{t("rp.seg.fail", { n: segFailed })}</Notice>}

          <AttackReplay ir={ir} report={report} />

          <VersionBasisCard ir={ir} context="report" />

          {/* One card per level: its verdict, what the verdict is made from, then the checks. */}
          {LEVELS.map((l, i) => {
            const basis = byLevel.m[l.key].filter((c) => l.basis.includes(c.category));
            return (
              <div key={l.key} className="card flush" data-testid={`level-${l.key}`}>
                <div className="card-head">
                  <span className="muted mono">{i + 1}</span><h2>{l.title}</h2>
                  <div className="right"><StatusPill status={report.levels[l.key]} /></div>
                </div>
                <div style={{ padding: "10px 16px", display: "flex", flexDirection: "column", gap: 4, fontSize: 13 }}>
                  <div className="muted">{l.question}</div>
                  <div className="mono muted">
                    {basis.length === 0 ? t("rp.noLevelChecks") : t("rp.counts", { p: count(basis, "PASS"), pa: count(basis, "PARTIAL"), f: count(basis, "FAIL"), n: count(basis, "NOT_TESTED") })}
                  </div>
                  {l.key === "full_chain" && report.full_chain_capped && <div className="status-PARTIAL" data-testid="chain-capped">{t("rp.chain.capped")}</div>}
                </div>
                <details open={report.levels[l.key] !== "PASS"}>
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
                {/* What stood in for what WHEN THIS RUN WAS MADE, from the report itself. */}
                {f.substitutes_used?.length ? (
                  <div data-testid="report-substitutes">
                    <h3 style={{ marginBottom: 8 }}>{t("rp.subs")}</h3>
                    <div style={{ overflowX: "auto" }}>
                      <table className="tbl tbl-stack">
                        <thead><tr><th>{t("tr.host")}</th><th>{t("rp.col.real")}</th><th>{t("rp.col.sub")}</th><th>{t("rp.col.diff")}</th></tr></thead>
                        <tbody>
                          {f.substitutes_used.map((s, i) => (
                            <tr key={i}>
                              <td className="mono" data-label={t("tr.host")}>{s.service_ref ?? "—"}</td><td data-label={t("rp.col.real")}>{s.real ?? "—"}</td>
                              <td data-label={t("rp.col.sub")}><span className="tag sub">{s.substitute ?? "—"}</span></td><td className="muted" data-label={t("rp.col.diff")}>{s.difference ?? "—"}</td>
                            </tr>
                          ))}
                        </tbody>
                      </table>
                    </div>
                    {subsNow !== subsThen && <div className="status-PARTIAL" style={{ fontSize: 13, marginTop: 6 }}>{t("rp.subs.changed")}</div>}
                  </div>
                ) : null}
              </>
            )}
          </div>
        </>
      )}

      {traced && report && (
        <TraceDialog key={traced.id} title={checkName(traced, actionName)} onClose={() => setTraced(null)} status={<StatusPill status={traced.status} />}>
          <CheckTraceBody report={report} check={traced} actionName={actionName} />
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
